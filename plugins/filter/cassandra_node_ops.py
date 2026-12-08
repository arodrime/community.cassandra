# Copyright: Contributors to the community.cassandra collection
# GNU General Public License v3.0+ (see COPYING or https://www.gnu.org/licenses/gpl-3.0.txt)
"""The node operations (start_nodes, stop_nodes, restart_nodes): which nodes, in which batches, whether they
may go down, and whether a node that is down may be started.

The nodes: the cluster's nodes --limit keeps (Ansible patterns: names, groups, '!node9'); no --limit, every node of
the cluster, said on the plan. cassandra_node_batches: the batches, by cassandra_parallel:

  one (the default)   one node at a time
  rack                the nodes of a rack together, rack by rack
  dc                  the nodes of a datacenter together
  all                 every node at once
  node_per_dc         one node of each datacenter together
  rack_per_dc         one rack of each datacenter together

  (one node of each rack together is not offered: two replicas of a range down)

The cluster's health and the impact decide, the same for the three:

  the cluster                    the operation                       outcome
  every node UN (start_nodes:    a batch LOCAL_QUORUM survives       goes on, no question
    its targets aside)
  every node UN                  dc, all, or a batch that takes      a WARNING says the impact, then the
                                   LOCAL_QUORUM away (RF 1 or 2:       question (cassandra_operation_confirm:
                                   a single replica down)              false goes on)
  a node down or not reached     any                                 REFUSED: the nodes down said; way out:
    that the run does not act                                          start_nodes them first, or
    on                                                                 cassandra_force (then judged as above,
                                                                       those nodes counted down)

cassandra_down_plan: stop_nodes and restart_nodes, whether their batches may go down (cassandra_can_go_down:
the replicas of a range a batch takes down against what LOCAL_QUORUM can lose; stop_nodes judges its whole
target, its nodes staying down); a node the ring does not have is never forced.

cassandra_start_diagnosis: what a node's unit, system.log, kernel log, crash files and disks say -> why it is
down. cassandra_start_plan: the targets, their diagnosis and the ring -> what start_nodes starts, its screen, or
its refusal:

  found on a target                                       outcome
  not reached over ssh                                    REFUSED
  not in the ring read                                    REFUSED (way out: reset_node, add_node)
  a Cassandra JVM runs, the ring sees it not UN           REFUSED (a hung node, not a start)
  no JVM, the ring sees its address UN                    REFUSED (the inventory's address?)
  a JVM runs, UN                                          nothing to start, said
  last served longer before the last node to serve than  REFUSED (deleted data would come back;
    the gc_grace_seconds of its tables (the lag: a node    way out: replace_node, or
    up, the down time; a whole-cluster outage, the        cassandra_gc_grace_checked)
    others' last served time)
  a disk full (under 1 GiB or 1% free) or read-only       REFUSED until fixed
  a cause in its logs since its last start (OOM, a JVM    REFUSED, unless the node is in
    crash file, a corrupt SSTable, a commitlog replay       cassandra_crash_checked (read and fixed:
    error, a startup exception)                             started once, the cause a WARNING)
  down longer than max_hint_window                        WARNING; NEXT: the repair to run
  down since a time not known                             WARNING
  another node of the cluster down (DN, D?)               REFUSED unless cassandra_force (way out:
                                                            start_nodes them first, or force)
  another node of the cluster joining, leaving, moving    WARNING (not this run's business)
"""
from __future__ import absolute_import, division, print_function
__metaclass__ = type

import json
import re
import textwrap

from ansible.module_utils.parsing.convert_bool import boolean
from ansible_collections.community.cassandra.plugins.filter.cassandra_can_go_down import SOFT_SIMPLE
from ansible_collections.community.cassandra.plugins.filter.cassandra_can_go_down import cassandra_can_go_down as _can_go_down
from ansible_collections.community.cassandra.plugins.filter.cassandra_output import cassandra_command, cassandra_refused
from ansible_collections.community.cassandra.plugins.module_utils.nodetool_status import compressed_address as _ip
from ansible_collections.community.cassandra.plugins.plugin_utils import cassandra_output as out

PARALLELS = ("one", "rack", "dc", "all", "node_per_dc", "rack_per_dc")
_WIDTH = 79
_QUESTION = 61  # (a question, its " Answer yes or no:" after it: 79 columns)
# a disk with less free than this refuses a start (a compaction, a flush need room)
MIN_FREE_KB = 1024 * 1024
MIN_FREE_PERCENT = 1
# the replication not read (cqlsh failed), on the node it was asked of
_NOT_READ = "the keyspaces' replication is not read (cqlsh on %s failed): whether these nodes can go down is not known"
# systemd's Result of the unit -> how it ended
_RESULTS = {"oom-kill": "killed by the OOM killer", "success": "stopped", "timeout": "timed out",
            "watchdog": "killed by its watchdog", "start-limit-hit": "restarted too often"}
_SIGNALS = {"1": "HUP", "2": "INT", "6": "ABRT", "9": "KILL", "11": "SEGV", "15": "TERM"}
# system.log lines since its last start that say why it went down: (pattern, what it is)
_LOG_CAUSES = (
    # (the error itself: never a JVM option naming it, -XX:+HeapDumpOnOutOfMemoryError in the JVM Arguments line)
    (re.compile(r"java\.lang\.OutOfMemoryError|(?<![\w+])OutOfMemoryError:"), "out of memory"),
    (re.compile(r"CorruptSSTableException|CorruptBlockException"), "a corrupt SSTable"),
    (re.compile(r"\bFSError\b|FSReadError|FSWriteError"), "a disk error"),
    (re.compile(r"CommitLogReplayException"), "a commitlog replay error"),
    (re.compile(r"Exception encountered during startup"), "a startup error"),
    (re.compile(r"No space left on device"), "a disk full"),
    (re.compile(r"Read-only file system"), "a read-only disk"),
)
# the kernel's line of the process it killed ("Killed process 4242 (java)"), its monotonic time first
_KERNEL_OOM = re.compile(r"^\[\s*(?P<mono>\d+(?:\.\d+)?)\]\s*(?P<text>.*Killed process \d+ \(java\).*)$")


def _command(operation, args, extra):
    return cassandra_command(operation, extra=extra, **dict(args or {}))


def _refusal(operation, cluster, why, way_out):
    """REFUSED  <operation>  <cluster>  nothing was changed, Why: lines (each fact on its lines, its next ones under
    its text), WAY OUT lines (commands indented)."""
    lines = []
    for i, line in enumerate(why):
        first = ("Why:  " if i == 0 else "      ") + line
        hang = " " * (max(len(first) - len(first.lstrip(" ")), 6) + 2)  # (its next lines 2 further in than its text)
        lines += textwrap.wrap(first, width=_WIDTH - 2, subsequent_indent=hang, break_long_words=False,
                               break_on_hyphens=False, drop_whitespace=True) if len(first) > _WIDTH - 2 else [first]
    lines += way_out
    return cassandra_refused("  ".join(x for x in (operation, str(cluster or "")) if x), lines)


_HOW = {"one": "one node at a time", "rack": "one rack at a time", "dc": "one datacenter at a time",
        "all": "every node at once", "node_per_dc": "one node of each datacenter at a time",
        "rack_per_dc": "one rack of each datacenter at a time"}


def _place(racks, host):
    return (list(racks.get(host) or ["", ""]) + ["", ""])[:2]


def _grouped(targets, racks, key):
    """The targets grouped by key(dc, rack), the groups in the order their first target comes."""
    groups, order = {}, []
    for h in targets:
        k = key(*_place(racks, h))
        if k not in groups:
            groups[k] = []
            order.append(k)
        groups[k].append(h)
    return [groups[k] for k in order]


def _interleaved(lists):
    """[[a1, a2], [b1]] -> [a1 + b1, a2]: the i-th item of each list together (each item a list)."""
    return [sum((lst[i] for lst in lists if i < len(lst)), []) for i in range(max([len(x) for x in lists] or [0]))]


def _batches(targets, racks, parallel):
    if parallel == "one":
        return [[h] for h in targets]
    if parallel == "all":
        return [list(targets)] if targets else []
    if parallel in ("rack", "dc"):
        return _grouped(targets, racks, (lambda dc, rack: (dc, rack)) if parallel == "rack" else (lambda dc, rack: dc))
    by_dc = _grouped(targets, racks, lambda dc, rack: dc)
    if parallel == "node_per_dc":
        return _interleaved([[[h] for h in dc_nodes] for dc_nodes in by_dc])
    return _interleaved([_grouped(dc_nodes, racks, lambda dc, rack: rack) for dc_nodes in by_dc])  # rack_per_dc


def cassandra_node_batches(targets, racks, parallel="one", seeds=None, operation="start_nodes", cluster="",
                           command_args=None, hosts=None, limit=""):
    """The batches of a node operation (start_nodes, stop_nodes, restart_nodes). targets: the nodes of the run
    (the cluster's nodes --limit keeps, inventory order); racks: {host: [dc, rack]} (cassandra_host_racks);
    parallel: cassandra_parallel (PARALLELS); seeds: the seed hosts, first (a node starting finds a seed up; None:
    the inventory's order); hosts: every node of the cluster (the scope said: the whole cluster or the nodes of
    --limit); command_args: the run's command (_cassandra_run_command_args), limit: its --limit, for the way out.
    -> {"refusal": [lines] or [], "targets": [hosts], "batches": [[hosts]], "how": "one node at a time",
    "scope": "every node of the cluster (no --limit)" | "n1, n2 (--limit)", "extra": {cassandra_parallel, for a
    command that runs it again}}.
    e.g. (["n1", "n2", "n3"], {"n1": ["dc1", "r1"], "n2": ["dc1", "r2"], "n3": ["dc2", "r1"]}, "node_per_dc")
    -> batches [["n1", "n3"], ["n2"]]."""
    targets = [str(h) for h in targets or []]
    racks = dict(racks or {})
    parallel = str(parallel if parallel not in (None, "") else "one").strip()
    args = dict(command_args or {})
    result = {"refusal": [], "targets": [], "batches": [], "how": "", "scope": "", "extra": {}}
    if parallel not in PARALLELS:
        why = ["cassandra_parallel is %s: not one of" % parallel, ", ".join(PARALLELS)]
        result["refusal"] = _refusal(operation, cluster, why, [
            "WAY OUT  one node at a time (the default):", "  " + _command(operation, dict(args, limit=limit), {})])
        return result
    if seeds is not None:
        seeds = set(str(s) for s in seeds)
        targets = [h for h in targets if h in seeds] + [h for h in targets if h not in seeds]
    everything = hosts is not None and set(str(h) for h in hosts) <= set(targets)
    result.update(targets=targets, batches=_batches(targets, racks, parallel), how=_HOW[parallel],
                  extra={"cassandra_parallel": parallel} if parallel != "one" else {},
                  scope="every node of the cluster (no --limit)" if everything and not limit
                  else "every node of the cluster" if everything
                  else "%s (--limit)" % out.nodes(targets))
    return result


def cassandra_node_ops_given(given, operation="start_nodes", cluster="", command_args=None, limit=""):
    """The other playbooks' target variables given to a node operation, whose nodes are --limit's: given, {name:
    value} (cassandra_target_nodes, _dc, _rack, rolling_restart's cassandra_rolling_mode) -> the REFUSED
    block, [] when none is given (a node operation never runs on the whole cluster because its target was ignored).
    e.g. ({"cassandra_target_nodes": "node3"}) -> REFUSED, the way out with --limit node3."""
    given = dict((k, v) for k, v in (given or {}).items() if v not in (None, "", False) and str(v).strip())
    if not given:
        return []
    args = dict(command_args or {})
    why, way_out = [], []
    nodes = given.get("cassandra_target_nodes")
    for name in sorted(given):
        why.append("-e %s=%s: not read by %s, its nodes are --limit's" % (name, given[name], operation)
                   if name != "cassandra_rolling_mode" else
                   "-e cassandra_rolling_mode=%s: rolling_restart's, %s takes cassandra_parallel" % (
                       given[name], operation))
    extra = {"cassandra_parallel": "rack"} if given.get("cassandra_rolling_mode") == "rack" else {}
    if nodes:
        way_out = ["WAY OUT  those nodes with --limit:", "  " + _command(operation, dict(args, limit=str(nodes)), extra)]
    elif set(given) & set(("cassandra_target_dc", "cassandra_target_rack")):
        way_out = ["WAY OUT  --limit with the nodes of that datacenter or rack (their group, or their names):",
                   "  " + _command(operation, dict(args, limit="NODES"), extra)]
    elif not limit and operation == "stop_nodes":  # (without --limit: every node stopped, left down)
        way_out = ["WAY OUT  without it, --limit with the nodes to stop:",
                   "  " + _command(operation, dict(args, limit="NODES"), extra)]
    else:
        way_out = ["WAY OUT  without it%s:" % (" (every node: no --limit)" if not limit else ""),
                   "  " + _command(operation, dict(args, limit=limit or None), extra)]
    return _refusal(operation, cluster, why, way_out)


# --- can they go down (stop_nodes, restart_nodes) ------------------------------------------------------------


def _impact(batches, by_address, ring_addresses, hosts, down=()):
    """What the batches take out, each down in turn with the nodes down already (down: their addresses): the
    cluster, the datacenters left with no node up (", one at a time" when several batches do it), else ""."""
    gone = set(_ip(str(a)) for a in down)
    down_hosts = set(h for h, a in ring_addresses.items() if _ip(str(a or "")) in gone)
    dcs = {}
    for address, entry in by_address.items():
        dcs.setdefault(str(entry.get("dc", "")), set()).add(address)
    whole, by = [], 0
    for batch in batches:
        if hosts and set(hosts) <= set(batch) | down_hosts:
            return "the whole cluster is unavailable"
        mine = set(_ip(str(ring_addresses.get(h) or "")) for h in batch) | gone
        found = [dc for dc, addresses in sorted(dcs.items()) if addresses and addresses <= mine and dc not in whole]
        whole, by = whole + found, by + (1 if found else 0)
    if whole:
        return "%s %s unavailable%s" % ("datacenter " + whole[0] if len(whole) == 1 else "datacenters "
                                        + ", ".join(sorted(whole)), "is" if len(whole) == 1 else "are",
                                        ", one at a time" if by > 1 else "")
    return ""


def cassandra_down_plan(batches, keyspaces, ring, ring_addresses, operation="restart_nodes", parallel="one",
                        how="", scope="", force=False, reboot=False, keyspaces_read=True, seen_from="", asked=None,
                        names=None, seeds=None, hosts=None, cluster="", command_args=None, limit="", resume=False,
                        cqlsh_on=None):
    """Whether stop_nodes or restart_nodes may run, and its screen. batches: cassandra_node_batches' (each one goes
    down at once: restart_nodes brings it back before the next; stop_nodes leaves each down, so its whole target is
    judged at once); keyspaces: cassandra_keyspaces' {name: {rf}} (keyspaces_read false: cqlsh failed); ring:
    cassandra_status's cluster_status read from seen_from ({}: no node answered; asked: the nodes asked);
    ring_addresses: {host: the address the ring knows it by}; force: cassandra_force (goes on with nodes down
    that the run does not act on, or the replication not read; a node the ring does not have never does); reboot:
    cassandra_reboot; seeds: the seeds' hosts; hosts: every node of the cluster; names: {address: host};
    command_args, limit: the run's command and --limit (the way outs); resume: cassandra_rolling_resume
    (restart_nodes' only: see the table); cqlsh_on: the nodes cqlsh was tried on (the replication not read).
    -> {"refusal": [lines], "batches": [[hosts]] (stop: the nodes already down left out), "skipped": [hosts
    already down], "down": [addresses down before the run it does not act on: its health checks expect them
    down], "resumed": [a resume's hosts the interrupted run left down: its first batch's], "resumed_down": [their
    addresses: that batch's health checks expect them down], "screen": the cassandra_screen spec, "question": ""
    (the danger tier's: see the module's table)}.

      found                                      outcome
      no node answered nodetool status           REFUSED (never forced)
      a target not in the ring                   REFUSED (never forced)
      a target joining, leaving or moving        REFUSED (never forced)
      restart: a target DN                       REFUSED: start_nodes (a resume: the DN targets of its first
                                                   batch that has one are the interrupted run's: that batch
                                                   first, as cassandra_parallel made it, those nodes counted
                                                   in it, not against the later batches)
      stop: a target DN                          left out, said (nothing to stop)
      another node DN or D? (stop: its own        REFUSED, cassandra_force goes on (those nodes counted
        targets aside, left out)                   down by each batch's judgement)
      the replication not read (cqlsh)           REFUSED, cassandra_force goes on (then a WARNING and the
                                                   question: the impact not known)
      a batch (stop: every target) more          a WARNING says the impact, then the question
        replicas down than LOCAL_QUORUM allows,
        a single replica of RF 1 or 2, or
        parallel dc or all
    """
    stop = operation == "stop_nodes"
    asked_cql = out.nodes(cqlsh_on) if cqlsh_on else seen_from or "the nodes"
    entries = _ring_entries(ring)
    names = dict((_ip(str(a)), h) for a, h in (names or {}).items())
    addresses = dict((h, _ip(str(a))) for h, a in (ring_addresses or {}).items())
    for h, a in addresses.items():
        names.setdefault(a, h)
    force = boolean(force if force not in (None, "") else False, strict=False)
    reboot = boolean(reboot if reboot not in (None, "") else False, strict=False)
    # (a resume is restart_nodes': stop_nodes has nothing to resume, it runs again)
    resume = boolean(resume if resume not in (None, "") else False, strict=False) and not stop
    keyspaces_read = keyspaces_read not in (False, "False", "false", 0, "0")
    args = dict(command_args or {})
    run = dict(args, limit=limit or None)  # (this run's command again: its --limit kept)
    hosts = [str(h) for h in hosts or []]
    targets = [h for b in batches or [] for h in b]
    # this run's own options, said again by its ways out
    again = dict({"cassandra_parallel": parallel} if parallel != "one" else {},
                 **dict({"cassandra_reboot": "true"} if reboot else {}, **({"cassandra_rolling_resume": "true"} if resume else {})))
    # a resume: the nodes found DN of the first batch that has one are the interrupted run's, restarted first
    down_targets = [[h for h in b if _state(entries.get(addresses.get(h), {})) in ("DN", "D?")] for b in batches or []]
    resumed = next((d for d in down_targets if d), []) if resume else []
    result = {"refusal": [], "batches": [], "skipped": [], "down": [], "resumed": [], "resumed_down": [], "screen": {},
              "question": ""}
    hard, risks, warnings, skipped, rows, dn_targets = [], [], [], [], [], []
    way_out = []

    def leave_out(step, host):
        """The way out that leaves host out of --limit: only when the run has other targets, and not a resume (its
        progress file is its --limit's)."""
        if [t for t in targets if t != host] and not resume:
            way_out.append((step, _command(operation, dict(args, limit=_without(limit, host)), again)))

    if not entries:
        hard.append("the ring is not read: nodetool status answered on none of %s" % out.nodes(asked or [])
                    if asked else "the ring is not read: no node to read it from")
        way_out.append(("check JMX on the nodes (nodetool status), then run again:", _command(operation, run, again)))
    for host in targets if entries else []:
        address = addresses.get(host, "")
        entry = entries.get(address)
        if entry is None:
            hard.append("%s (%s) is not in the ring read from %s" % (host, address or "address not known", seen_from))
            way_out.append(("%s: fix its address in the inventory (cassandra_listen_address), then run"
                            " again:" % host, _command(operation, run, again)))
            leave_out("or leave it out:", host)
            continue
        state = _state(entry)
        rows.append({"title": "%s  %s  %s / %s" % (host, address, entry.get("dc"), entry.get("rack")), "row": state})
        if state == "UN":
            continue
        if state in ("DN", "D?") and stop:
            skipped.append(host)
            rows[-1]["row"] = "%s: already down, nothing to stop" % state
        elif host in resumed:
            rows[-1]["row"] = "%s: stopped by the interrupted run, restarted first" % state
        elif state in ("DN", "D?"):
            hard.append("%s is %s: %s restarts running nodes" % (host, state, operation))
            dn_targets.append(host)  # (started together with the other nodes down, below)
        else:
            hard.append("%s is %s: an operation runs on it (joining, leaving or moving)" % (host, state))
            way_out.append(("%s: wait until it ends, then run again:" % host, _command(operation, run, again)))
    batches = [[h for h in b if h not in skipped] for b in batches or []]
    # (a resume: the interrupted batch first, whole, its down nodes the ones the runtime resumes, node_operation.yml)
    batches = [b for b in batches if set(b) & set(resumed)] + [b for b in batches if not set(b) & set(resumed)]
    batches = [b for b in batches if b]
    result.update(resumed=list(resumed), resumed_down=[addresses[h] for h in resumed if h in addresses])
    acted = [addresses.get(h) for b in batches for h in b]
    # the nodes down before the run that it does not act on: counted by each batch's judgement, expected down by
    # the health checks (a resume's own down nodes are acted on: restarted first, not counted for the later batches)
    down_before = sorted(a for a, e in entries.items() if _state(e).startswith("D") and a not in acted)
    result["down"] = down_before
    seed_addresses = [addresses[h] for h in seeds or [] if h in addresses]
    judged = [[h for h in targets if h not in skipped]] if stop else batches
    # an unhealthy cluster: a node down before the run that the run does not act on (stop_nodes' own targets
    # already down: its run again; a resume's interrupted batch: acted on); stopped unless cassandra_force
    unhealthy = [a for a in down_before if a not in [addresses.get(h) for h in skipped]]
    # (the hosts whose address is not known here, their facts not read under --limit: a node down they may be)
    unresolved = [h for h in hosts if not addresses.get(h)]

    def start_first(down, staying, text):
        """The steps that start the nodes down in one start_nodes run (it refuses a run that leaves one down; the
        nodes left down meanwhile, forced): by name; a name not known here (the other nodes' facts not read under
        --limit), every node down (no --limit); a ring node the inventory does not have, by hand."""
        named = [names.get(a, a) for a in down]
        inventory, foreign = [n for n in named if n in hosts], [n for n in named if n not in hosts]
        if foreign and unresolved:
            inventory, foreign, limit = named, [], ",".join("!" + h for h in staying) or None
            what = "every node down"
        else:
            limit, what = ",".join(inventory), "it" if len(inventory) == 1 else "them"
        steps = [("start %s by hand (not in the inventory):" % ", ".join(foreign), "")] if foreign else []
        left = staying + foreign
        return steps + ([(text % what + (" (%s staying down)" % ", ".join(left) if left else "") + ":", _command(
            "start_nodes", dict(args, limit=limit), {"cassandra_force": "true"} if left else {}))] if inventory else [])

    if dn_targets:
        # restart: its targets down, started with every other node down; forced: those left as they are
        hard += ["%s is %s: the cluster is not healthy" % (_who(a, names), _state(entries[a]))
                 for a in ([] if force else unhealthy)]
        way_out += start_first([addresses.get(h) for h in dn_targets] + ([] if force else unhealthy),
                               resumed + ([names.get(a, a) for a in unhealthy] if force else []), "start %s") + [
            ("then run again:", _command(operation, run, dict(again, **({"cassandra_force": "true"} if force else {}))))]
        if resume:  # (nodes left down in a later batch: the interrupted run's batches were others)
            way_out.append(("or, if the interrupted run used another cassandra_parallel (PARALLEL), resume with it:",
                            _command(operation, run, dict(again, cassandra_parallel="PARALLEL"))))
    if entries and not hard and not force and (unhealthy or not keyspaces_read):
        hard += ["%s is %s: the cluster is not healthy" % (_who(a, names), _state(entries[a]))
                 for a in unhealthy]
        # (the nodes this run leaves down meanwhile, its own)
        staying = [names.get(a, a) for a in down_before if a not in unhealthy] + list(resumed)
        if unhealthy:
            way_out += start_first(unhealthy, staying, "start %s first") + [
                ("then run again:", _command(operation, run, again))]
        if not keyspaces_read:
            # (the resume's own nodes down: a fact that may explain cqlsh failing, not a cause checked)
            hard += ["%s %s down: stopped by the interrupted run" % (out.nodes(resumed), "are" if len(resumed) > 1
                                                                      else "is")] if resumed else []
            hard.append(_NOT_READ % asked_cql)
            way_out.append(("check cqlsh on %s, then run again:" % asked_cql,
                            _command(operation, run, again)))
        way_out.append(("or go on%s:" % ((" with it down" if len(unhealthy) == 1 else " with them down")
                                         if unhealthy else ""),
                        _command(operation, run, dict(again, cassandra_force="true"))))
    elif entries and not hard and not keyspaces_read:
        risks.append(_NOT_READ % asked_cql)
    elif entries and not hard:
        for batch in judged:
            verdict = _can_go_down(keyspaces or {}, ring, [addresses[h] for h in batch if h in addresses],
                                   down=down_before, seeds=seed_addresses if seeds is not None else None, names=names)
            hard += [p for p in verdict["hard"] if p not in hard]
            # (more replicas down than LOCAL_QUORUM can lose, or the single replica of RF 1 or 2: the danger tier;
            # a stock SimpleStrategy keyspace, a seed: a note)
            # (LOCAL_QUORUM failing already, fewer nodes in the DC than it needs: the run changes nothing, a note)
            risky = verdict["problems"] + [r["text"] for r in verdict["rows"] if r["outcome"] == "warning"
                                           and r["keyspace"] not in SOFT_SIMPLE and r["tolerated"] >= 0]
            risks += [r for r in risky if r not in risks]
            warnings += [w for w in verdict["warnings"] if w not in warnings and w not in risks]
    if hard:
        result["refusal"] = _refusal(operation, cluster, hard, _way_out_lines(way_out))
        return result

    result.update(batches=batches, skipped=skipped)
    acting = [h for b in batches for h in b]
    shown = []
    if force and unhealthy:
        shown.append({"label": "cassandra_force", "text": "goes on with %s down" % ", ".join(
            names.get(a, a) for a in unhealthy)})
    shown += [{"label": "replicas", "each": warnings}] if warnings else []
    # (another node joining, leaving or moving: its pending ranges count in each write's replicas)
    moving = ["%s is %s: writes need its pending replicas too" % (_who(a, names), _state(e))
              for a, e in sorted(entries.items()) if _state(e) in ("UJ", "UL", "UM") and a not in acted]
    shown += [{"label": "ring", "each": moving}] if moving else []
    # the danger tier: a batch that takes LOCAL_QUORUM away, a datacenter or every node at once -> a WARNING that
    # says it, then the question (cassandra_operation_confirm: false goes on)
    if acting and (risks or parallel in ("dc", "all")):
        whole = _impact(judged, entries, addresses, hosts, down_before)
        size = max(len(b) for b in judged)
        already = ", %s down already" % ", ".join(names.get(a, a) for a in down_before) if down_before else ""
        # (stop_nodes: its nodes stay down, together whatever cassandra_parallel)
        shown.append({"label": "quorum", "text": ["%s down %s%s: %s" % (
            out.plural(size, "node"), "together" if stop else "at once", already,
            whole or ("reads and writes at LOCAL_QUORUM can fail" if risks else "no keyspace loses LOCAL_QUORUM"))]
            + risks})
        result["question"] = _question("Stop" if stop else "Restart" if not reboot else "Reboot", acting,
                                       how or _HOW[parallel])
    what = ("Drains each node, stops Cassandra%s; they stay down until start_nodes" % (
        ", then reboots the host (Cassandra kept from starting at boot)" if reboot else "") if stop else
        "Drains each node, %s, waits until it is UN; the cluster checked before and after each batch; stops at"
        " the first problem" % ("reboots its host" if reboot else "restarts Cassandra"))
    result["screen"] = {
        "operation": operation,
        "summary": "%s of %s" % (out.nodes([h for b in batches for h in b]) or "no node", cluster),
        "intro": ["%s, %s." % (what, how), "target: %s" % scope, "the ring read from %s" % seen_from],
        "blocks": rows,
        "warnings": shown,
    }
    return result


def _who(address, names):
    """A ring address as said: its inventory name and the address, or the address alone when the inventory has
    no node for it."""
    name = names.get(address, address)
    return "%s (%s)" % (name, address) if name != address else address


def _where(address, entry, names):
    """A ring node as said with its place: "node2 (10.0.0.2, dc1 / r1)", or "10.0.0.2 (dc1 / r1)" when no host
    here gives that address (the other nodes' facts are not read under --limit)."""
    place = "%s / %s" % (entry.get("dc"), entry.get("rack"))
    return "%s (%s, %s)" % (names[address], address, place) if address in names else "%s (%s)" % (address, place)


def _question(verb, hosts, how):
    """The question, within _QUESTION columns (" Answer yes or no:" after it fits 79): the nodes named, else
    counted, else the parallelism left to the screen above it."""
    for question in ("%s %s, %s?" % (verb, out.nodes(hosts), how),
                     "%s %s, %s?" % (verb, out.plural(len(hosts), "node"), how)):
        if len(question) <= _QUESTION:
            return question
    return "%s %s?" % (verb, out.plural(len(hosts), "node"))


def _without(limit, host):
    """--limit with host left out: "n1,n2" -> "n1,n2,!n3"; none: "all,!n3"."""
    limit = ",".join(limit) if isinstance(limit, (list, tuple)) else str(limit or "")
    return "%s,!%s" % (limit or "all", host)


# --- why a node is down ---------------------------------------------------------------------------------------

# systemd's ActiveState of a unit whose JVM may still run (being started or stopped)
_ACTIVE = ("active", "activating", "deactivating", "reloading")


def _properties(text):
    props = {}
    for line in str(text or "").splitlines():
        key, sep, value = line.partition("=")
        if sep:
            props[key.strip()] = value.strip()
    return props


def _probe(text):
    """The probe's lines ("<key> <value>") -> {key: [values]}."""
    found = {}
    for line in str(text or "").splitlines():
        key, dummy, value = line.strip().partition(" ")
        if key:
            found.setdefault(key, []).append(value.strip())
    return found


def _float(value, default=0.0):
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def _how(props):
    """How the unit ended, from systemd: "killed by signal KILL", "exited with status 1"..."""
    if props.get("LoadState") == "not-found":
        return "no cassandra unit"
    result = props.get("Result", "")
    status = props.get("ExecMainStatus", "")
    if result in ("signal", "core-dump"):
        return "killed by signal %s" % _SIGNALS.get(status, status)
    if result == "exit-code":
        return "exited with status %s" % status
    return _RESULTS.get(result, result)


def _short(text, room=70):
    text = re.sub(r"\s+", " ", str(text)).strip()
    return text if len(text) <= room else text[:room - 3] + "..."


def _first(p, key):
    return _float((p.get(key) or [""])[0])


def cassandra_start_diagnosis(show, jvm_rc, probe, min_free_kb=MIN_FREE_KB, min_free_percent=MIN_FREE_PERCENT):
    """Why a node is down. show: systemctl show cassandra's output (LoadState, ActiveState, Result, ExecMainStatus,
    ExecMainPID, ExecMainStartTimestampMonotonic, InactiveEnterTimestampMonotonic); jvm_rc: pgrep's rc for a
    Cassandra JVM (0: one runs, 1: none, another: not known); probe: start_probe.sh's lines (uptime, now, log_last,
    log_start, served_until, log_missing, log <line>, kernel <line>, file <mtime> <path>, jvm <pid> <seconds>, df
    <free kB> <size kB> <dir>, ro <dir>).
    -> {"running": True, False or None (not known), "jvm": "pid 123, up 2m00s" (each JVM found; "" none),
    "active", "how": how the unit ended, "stopped": its unit stopped it (systemctl stop), "now", "served_until": when
    it last served (the last line of its last run that served; 0 not known), "down_for": seconds since then (None:
    not known), "silent_for": seconds since its system.log's last line (None: none read), "down_unit": seconds since
    its unit stopped (this boot), "log_missing": the system.log path not found, "evidence": [why it went down, since
    its last start], "unknown_time": [crash files of a time not known], "disk": [a disk it cannot start on]}."""
    props = _properties(show)
    p = _probe(probe)
    uptime, now = _first(p, "uptime"), _first(p, "now")
    started = _float(props.get("ExecMainStartTimestampMonotonic")) / 1e6
    inactive = _float(props.get("InactiveEnterTimestampMonotonic")) / 1e6
    active = props.get("ActiveState", "")
    rc = str(jvm_rc)
    running = True if rc == "0" or active in _ACTIVE else False if rc == "1" else None
    jvm = [line.split() for line in p.get("jvm") or [] if len(line.split()) >= 2]
    served, last = _first(p, "served_until"), _first(p, "log_last")
    before, since = _first(p, "served_before_start"), _first(p, "down_since_before")
    down_for = int(max(now - served, 0)) if served > 0 and now > 0 and not running else None
    # no run that served in what was read, but a start: at least since its last line before that start (those lines
    # may be a failed run's too: its last serving was before them; a later failed start never counts), else since
    # the first line read (a start); a lower bound, never a time it served
    down_kind = "served" if down_for is not None else ""
    if down_for is None and (before or since) > 0 and now > 0 and not running:
        down_for, down_kind = int(max(now - (before or since), 0)), "at_least"
    silent_for = int(max(now - last, 0)) if last > 0 and now > 0 and not running and not (before or since) else None
    down_unit = None
    if not running and inactive > 0 and uptime > 0 and inactive >= started:
        down_unit = int(uptime - inactive)
    # its last start: systemd's (this boot), else its system.log's last startup line
    start_epoch = now - uptime + started if started > 0 and uptime > 0 and now > 0 else _first(p, "log_start")
    evidence, unknown_time = [], []
    if props.get("Result") == "oom-kill":
        evidence.append("systemd: killed by the OOM killer")
    pid = props.get("ExecMainPID", "0")
    for line in p.get("kernel") or []:
        m = _KERNEL_OOM.match(line)
        if m and _float(m.group("mono")) >= started and (pid in ("", "0") or "process %s " % pid in m.group("text")):
            evidence.append("kernel: " + _short(m.group("text").split("kernel: ", 1)[-1]))
    for line in p.get("log") or []:
        for pattern, what in _LOG_CAUSES:
            if pattern.search(line):
                message = line.split(" - ", 1)[1] if " - " in line else line  # (after the level, thread, time, class)
                evidence.append("system.log: %s: %s" % (what, _short(message, 50)))
                break
    for line in p.get("file") or []:
        mtime, dummy, path = line.partition(" ")
        what = "a JVM crash file" if "hs_err" in path else "a heap dump"
        if not path.strip():
            continue
        if not start_epoch:
            unknown_time.append("%s, of a time not known: %s" % (what, path.strip()))
        elif _float(mtime) >= start_epoch:
            evidence.append("%s: %s" % (what, path.strip()))
    disk = []
    for line in p.get("df") or []:
        parts = line.split(None, 2)  # (the dir last: a space in its name kept)
        if len(parts) == 3:
            free, size = _float(parts[0]), _float(parts[1])
            if free < min_free_kb or (size and free * 100 < size * min_free_percent):
                disk.append("%s: %s free of %s" % ((parts[2],) + out.sizes(free * 1024, size * 1024)))
    disk += ["%s: read-only" % d for d in p.get("ro") or []]
    return {"running": running, "jvm": ", ".join("pid %s, up %s" % (j[0], out.duration(j[1])) for j in jvm),
            "active": active,
            "how": _how(props) if not running else "", "stopped": props.get("Result") == "success", "now": int(now),
            "served_until": int(served) if down_kind == "served" else 0, "down_for": down_for,
            "down_kind": down_kind, "silent_for": silent_for, "down_unit": down_unit,
            "log_missing": (p.get("log_missing") or [""])[0], "evidence": evidence,
            "unknown_time": unknown_time, "disk": disk, "read": True}


# --- the plan ------------------------------------------------------------------------------------------------

def parse_duration(value, default=0):
    """A Cassandra duration ("3h", "10800000ms", "180m", "2d", or a number of ms) -> seconds."""
    m = re.match(r"^\s*(\d+(?:\.\d+)?)\s*(ms|s|m|h|d|us|ns)?\s*$", str(value if value is not None else ""))
    if not m:
        return default
    factor = {"ns": 1e-9, "us": 1e-6, "ms": 1e-3, "s": 1, "m": 60, "h": 3600, "d": 86400, None: 1e-3}[m.group(2)]
    return int(float(m.group(1)) * factor)


# the keyspaces whose tables' gc_grace_seconds do not bound a node's down time (local, virtual, traces, repair
# history); system_auth's do
_GC_GRACE_SKIPPED = ("system", "system_schema", "system_traces", "system_distributed", "system_views",
                     "system_virtual_schema")
GC_GRACE_DEFAULT = 864000


def cassandra_gc_grace(stdout):
    """cqlsh's JSON rows of SELECT JSON keyspace_name, table_name (or view_name), gc_grace_seconds FROM
    system_schema.tables (and .views) -> {"seconds": the smallest above 0 of the tables and views outside the
    system keyspaces (system_auth's counted), "said": where it comes from, "tables": [[seconds, "ks.t"]] smallest
    first, "read": whether a row was read}; nothing read: the default 10 days, said so. A table at 0 (TTL-only
    data, no hints) does not count. e.g. a row of ks.t at 3600 -> {"seconds": 3600, "said": " (ks.t)", ...}."""
    tables, zero = [], []
    for line in str(stdout or "").splitlines():
        line = line.strip()
        if not line.startswith("{"):
            continue
        try:
            row = json.loads(line)
        except ValueError:
            continue
        seconds = out.number(row.get("gc_grace_seconds"), 0)
        name = "%s.%s" % (row.get("keyspace_name"), row.get("table_name") or row.get("view_name"))
        if row.get("keyspace_name") in _GC_GRACE_SKIPPED:
            continue
        if seconds <= 0:
            zero.append(name)
            continue
        tables.append([int(seconds), name])
    tables.sort()
    if not tables:
        return {"seconds": GC_GRACE_DEFAULT, "said": " (no table above 0: the default)" if zero else " (not read: the default)",
                "tables": [], "zero": sorted(zero),
                "read": bool(zero)}
    return {"seconds": tables[0][0], "said": " (%s)" % tables[0][1], "tables": tables, "zero": sorted(zero),
            "read": True}


def _ring_entries(ring):
    entries = {}
    for dc in sorted(ring or {}):
        entry = ring[dc]
        if isinstance(entry, dict):
            for n in entry.get("nodes") or []:
                entries[_ip(str(n.get("address")))] = dict(n, dc=dc)
    return entries


def _state(entry):
    return "%s%s" % (entry.get("status", "?"), entry.get("state", "?"))


def _unknown_state(ring_text, address):
    """Whether nodetool status prints address (in any spelling: it prints IPv6 in full) with a state it does not
    know ("?N"): its parser leaves such a row out."""
    for m in re.finditer(r"(?m)^\?\S?\s+(\S+)\s", str(ring_text or "")):
        if address and _ip(m.group(1)) == address:
            return True
    return False


def _resolved(given, targets, names):
    """cassandra_crash_checked or cassandra_gc_grace_checked as given (names or addresses, comma-separated) ->
    (the targets it names, the names that are no target)."""
    if isinstance(given, str):
        given = given.split(",")
    found, wrong = set(), []
    for item in [str(h).strip() for h in given or [] if str(h).strip()]:
        host = item if item in targets else names.get(_ip(item))
        if host in targets:
            found.add(host)
        else:
            wrong.append(item)
    return found, wrong


def _past(tables, seconds):
    """The tables of gc_grace_seconds under seconds, said: "app.events (1h00m), app.orders (10d00h)", 3 at most."""
    under = [t for t in tables or [] if t[0] < seconds]
    said = ", ".join("%s (%s)" % (t[1], out.duration(t[0])) for t in under[:3])
    return said + (" and %d more" % (len(under) - 3) if len(under) > 3 else "")


def _down(diag):
    """How long a node is down, as known: (seconds, how) since it last served ("served"), since its last line
    before a start ("before_start": no run that served read), at least since the first line read ("at_least": a
    start), since its system.log's last line ("silent": no start read either), since its unit stopped ("unit"), else
    (None, "")."""
    if diag.get("down_for") is not None and diag.get("down_kind"):
        return out.number(diag["down_for"], 0), diag["down_kind"]
    for key, how in (("down_for", "served"), ("silent_for", "silent"), ("down_unit", "unit")):
        if diag.get(key) is not None:
            return out.number(diag[key], 0), how
    return None, ""


def _down_said(seconds, how):
    return {"served": "down %s", "silent": "no system.log line for %s", "at_least": "down at least %s",
            "unit": "stopped %s ago (its unit)"}.get(how, "down %s") % out.duration(seconds)


def _merged_warnings(warnings):
    """The warnings with the same text for several nodes said once, their nodes as its label."""
    merged, order = {}, []
    for w in warnings:
        key = repr(w.get("text")) if "each" not in w else None
        if key and key in merged and w.get("label") not in ("", None):
            merged[key]["hosts"].append(w["label"])
            continue
        entry = dict(w, hosts=[w.get("label")])
        if key:
            merged[key] = entry
        order.append(entry)
    return [dict((k, v) for k, v in dict(e, label=out.nodes(e["hosts"]) if len(e["hosts"]) > 1 else e.get("label")).items()
                 if k != "hosts") for e in order]


def _java_form(address):
    """An address as nodetool (Java) prints it: IPv6 in full, its groups without leading zeros
    (2001:db8::3 -> 2001:db8:0:0:0:0:0:3); another text as it is."""
    try:
        import ipaddress
        ip = ipaddress.ip_address(u"%s" % address)
    except ValueError:
        return address
    if ip.version != 6:
        return address
    return ":".join("%x" % int(g, 16) for g in ip.exploded.split(":"))


def _replace_items(host, address, seeds, args):
    """The ways a node past gc_grace comes back without its old data, as TODO items: a seed out of cassandra_seeds
    first (replace_node refuses a seed), then its replacement by itself, emptied first."""
    items = []
    if host in seeds:
        items.append({"text": "take it out of cassandra_seeds in the inventory (replace_node refuses a seed), then:",
                      "command": _command("change_seeds", args, {})})
    items.append({"text": "replace it by itself, emptied first (its data comes back from the other replicas only:"
                          " RF 2 or more in its datacenter):",
                  "command": _command("replace_node", args, {"cassandra_target_nodes": host,
                                                             "cassandra_replace_address": address,
                                                             "cassandra_replace_node_reset": "true"})})
    return items


def _replace_steps(past_gc, seeds, operation, args, extra, run=None):
    """The way out of the nodes past gc_grace, in the owner's order: each replaced by itself, emptied first (a seed
    out of cassandra_seeds first), or by another host, or, its deletes known safe to come back, started anyway. One
    node: its commands; several: each command once, NODE and ADDRESS for the nodes listed under it."""
    if not past_gc:
        return []
    one = len(past_gc) == 1
    node, address = past_gc[0] if one else ("NODE", "ADDRESS")
    who = node if one else "each node listed"
    steps = []
    seeded = [h for h, a in past_gc if h in seeds]
    if seeded:
        steps.append(("%s: take %s out of cassandra_seeds in the inventory (replace_node refuses a seed), then:"
                      % (", ".join(seeded), "it" if len(seeded) == 1 else "them"), _command("change_seeds", args, {})))
    steps.append(("%s: do not start it with its data: replace it by itself, emptied first (its data comes back from"
                  " the other replicas only: RF 2 or more in its datacenter):" % who, _command(
                      "replace_node", args, {"cassandra_target_nodes": node, "cassandra_replace_address": address,
                                             "cassandra_replace_node_reset": "true"})))
    steps.append(("%s: or replace it by another host (NEW_NODE, blank, in the cluster's group; %s out of the"
                  " inventory):" % (who, "it" if one else "each"), _command(
                      "replace_node", args, {"cassandra_target_nodes": "NEW_NODE",
                                             "cassandra_replace_address": address})))
    names = ",".join(h for h, a in past_gc)
    steps.append(("%s: or, %s deletes known safe to come back, start %s anyway:" % (
        node if one else names.replace(",", ", "), "its" if one else "their", "it" if one else "them"),
        _command(operation, run or args, dict(extra, cassandra_gc_grace_checked=names))))
    if not one:
        steps[:0] = [("\t%s  %s" % (h, a), "") for h, a in past_gc]
    return steps


def cassandra_start_plan(targets, diagnoses, ring, ring_addresses, hint_window=10800, gc_grace=864000,
                         gc_grace_said="", crash_checked=None, unreached=None, batches=None, parallel="one",
                         operation="start_nodes", cluster="", scope="", how="", extra=None, command_args=None,
                         limit="",
                         seen_from="", names=None, gc_grace_tables=None, gc_grace_read=True, gc_grace_checked=None,
                         ring_text="", asked=None, all_addresses=None, hosts=None, gc_grace_zero=None, seeds=None,
                         force=False):
    """What start_nodes does. targets: the hosts (in order); hosts: every node of the cluster; diagnoses: {host:
    cassandra_start_diagnosis}; ring: cassandra_status's cluster_status, read from seen_from ({} when no node
    answered; ring_text: its nodetool status output; asked: the nodes asked); ring_addresses: {host: the address the
    ring knows it by}; all_addresses: every node's (the addresses a start may find in any state when the ring is not
    read); hint_window, gc_grace: seconds (gc_grace: the tables' smallest gc_grace_seconds, gc_grace_said: which,
    gc_grace_tables: [[seconds, table]], gc_grace_zero: the tables at 0, gc_grace_read: false: the default);
    crash_checked, gc_grace_checked: the targets the operator read the crash of, or accepts past gc_grace (names or
    addresses); unreached: targets not reached over ssh; batches: the targets' batches (cassandra_node_batches);
    names: {address: host}; force: cassandra_force (goes on with other nodes down).

    Past gc_grace is judged on the lag: how long before the latest node to serve this one last served. A node up
    (UN in the ring, or a target whose JVM runs) serves now: the lag is the node's down time. No node up and every
    node of the cluster a target with its last served time read (a whole-cluster outage): the lag from the last of
    them. Else, the node's down time. Its down time not read: a warning, and a repair advised.
    -> {"refusal": [lines], "start": [hosts], "batches": [[hosts]], "already": [hosts UN], "screen": the
    cassandra_screen spec, "question", "next": [the repairs to run once UN, as TODO items], "addresses": [every
    address a start may find in any state], "down_hosts": [the other nodes not UN], "nothing": [lines]}."""
    entries = _ring_entries(ring)
    seeds = set(seeds or [])
    names = dict((_ip(str(a)), h) for a, h in (names or {}).items())
    hint_window, gc_grace = int(_float(hint_window)), int(_float(gc_grace))  # (text before ansible-core 2.19)
    gc_grace_read = gc_grace_read not in (False, "False", "false", 0, "0")
    crash_ok, crash_wrong = _resolved(crash_checked, targets, names)
    gc_ok, gc_wrong = _resolved(gc_grace_checked, targets, names)
    unreached = set(unreached or [])
    args = dict(command_args or {})
    run = dict(args, limit=limit or None)  # (this run's command again: its --limit kept)
    at_once = how or _HOW.get(parallel, parallel)  # (how many start together)
    extra = dict(extra or {})
    again = _command(operation, run, extra)
    mine = set(_ip(str(ring_addresses.get(h) or "")) for h in targets)
    running = [h for h in targets if (diagnoses.get(h) or {}).get("running")]
    up = running or any(_state(e)[0] == "U" for e in entries.values())
    # (a time it served only: a lower bound, "at_least", never feeds the lag)
    served = dict((h, out.number((diagnoses.get(h) or {}).get("served_until"), 0)
                   if (diagnoses.get(h) or {}).get("down_kind", "served") in ("served", "") else 0) for h in targets)
    # (a whole-cluster outage: judged on the nodes whose last served time is read; the others left down)
    whole = not up and set(hosts or []) <= set(targets) and bool(hosts) and any(served.values())
    latest = max(served.values()) if whole else 0
    why, rows, warnings, start, already, repairs = [], [], [], [], [], []
    way_out = []  # [(what to do, the command or "")], each once
    crashed, past_gc, lagging, forgiven = [], [], [], []

    def refuse(line, step="", command=""):
        why.append(line)
        if step and (step, command) not in way_out:
            way_out.append((step, command))

    for wrong, var, ok in ((crash_wrong, "cassandra_crash_checked", crash_ok),
                           (gc_wrong, "cassandra_gc_grace_checked", gc_ok)):
        if wrong:
            fixed = dict(extra, **({var: ",".join(h for h in targets if h in ok)} if ok else {}))
            refuse("%s names %s: not a node this run starts" % (var, ", ".join(wrong)),
                   "%s: only the nodes this run starts:" % var, _command(operation, run, fixed))
    for host in targets:
        address = _ip(str(ring_addresses.get(host) or ""))
        entry = entries.get(address)
        diag = diagnoses.get(host) or {}
        place = "%s / %s" % (entry.get("dc"), entry.get("rack")) if entry else ""
        if host in unreached:
            refuse("%s is not reached over ssh" % host, "%s: reach it over ssh, then run again:" % host, again)
            continue
        if not diag.get("read"):
            refuse("%s: no result of its start checks (a task failed or was skipped on it above)" % host,
                   "%s: fix what failed on it above, then run again:" % host, again)
            continue
        if not address:
            refuse("%s: the address the ring knows it by is not known (no broadcast_address, no listen address,"
                   " no default IPv4 fact)" % host,
                   "%s: set its cassandra_listen_address in the inventory, then run again:" % host, again)
            continue
        if diag.get("running") is None:
            refuse("%s: whether a Cassandra JVM runs there is not read (pgrep failed)" % host,
                   "%s: fix what failed on it above, then run again:" % host, again)
            continue
        if diag.get("running") and not diag.get("jvm"):
            refuse("%s: its unit is %s, no Cassandra JVM found" % (host, diag.get("active") or "running"),
                   "%s: wait, or stop its unit (sudo systemctl stop cassandra on it), then run again:" % host,
                   again)
            continue
        if not entries:  # (no ring read: each target judged on its own reads)
            if diag.get("running"):
                refuse("%s: a Cassandra JVM runs (%s), nodetool status on it does not answer" % (host, diag.get("jvm")),
                       "%s: check its JMX (nodetool status on it), then run again:" % host, again)
                continue
            entry = {"status": "D", "state": "?", "dc": "?", "rack": "?"}
            place = "ring not read"
        elif entry is None:
            if _unknown_state(ring_text, address):
                refuse("%s (%s): nodetool status on %s shows its state as ? (not known)" % (host, address, seen_from),
                       "%s: check nodetool status on a running node, then run again:" % host, again)
            else:
                refuse("%s (%s) is not in the ring read from %s" % (host, address, seen_from),
                       "%s: a node out of the ring must not start with its old data: empty it, then add it" % host,
                       _command("reset_node", args, {"cassandra_target_nodes": host}))
                way_out.append(("%s: then:" % host, _command("add_node", args, {"cassandra_target_nodes": host})))
            continue
        state = _state(entry) if entries else "down"
        if diag.get("running"):
            if state == "UN":
                already.append(host)
                rows.append({"title": "%s  %s  %s" % (host, address, place), "row": "UN: nothing to start"})
            elif state[0] == "U":
                refuse("%s: a Cassandra JVM runs (%s), the ring sees it %s" % (host, diag.get("jvm"), state),
                       "%s: an operation runs on it (joining, leaving or moving): wait until it ends, then run"
                       " again:" % host, again)
            else:
                refuse("%s: a Cassandra JVM runs (%s), the ring sees it %s" % (host, diag.get("jvm"), state),
                       "%s: wait (a JVM just started replays its commitlog first), or stop it (sudo systemctl stop"
                       " cassandra on it), then run again:" % host, again)
            continue
        if state.startswith("U"):
            refuse("%s: no Cassandra runs there, the ring sees %s %s" % (host, address, state),
                   "%s: fix the address the inventory gives it (cassandra_listen_address, or"
                   " cassandra_extra_settings.broadcast_address), then run again:" % host, again)
            continue
        down, how_known = _down(diag)
        refused = len(why)
        raw = str(entry.get("address") or address) if entries else _java_form(address)  # (as nodetool prints it)
        lag = (latest - served[host]) if whole and served[host] else None if whole else down
        # whole-cluster outage: a node past the limit (gc_grace_seconds; not read, nothing being up: max_hint_window),
        # or whose last served time is not read, stays down, the others start
        bound = gc_grace if gc_grace_read else hint_window
        if whole and lag is None and host not in gc_ok:
            lagging.append((host, raw))
            warnings.append({"label": host, "text": "%s, when it last served is not read: not started; once the"
                                                    " others are UN (TODO)" % (_down_said(down, how_known) if down
                                                                               is not None else "down")})
            continue
        if whole and bound and lag > bound and host not in gc_ok:
            lagging.append((host, raw))
            warnings.append({"label": host, "text": "last served %s before the last node to serve, past %s: not"
                             " started; once the others are UN (TODO)" % (out.duration(lag), (
                                 "the gc_grace_seconds of %s" % (_past(gc_grace_tables, lag) or out.duration(gc_grace))
                                 if gc_grace_read else "max_hint_window %s" % out.duration(hint_window)))})
            continue
        if host not in gc_ok and not gc_grace_read and (lag is None or (hint_window and lag > hint_window)):
            refuse("%s: %s, and the tables' gc_grace_seconds are not read (cqlsh)" % (
                host, _down_said(down, how_known) if down is not None else "when it last served is not known"))
            past_gc.append((host, raw))
        elif lag is not None and gc_grace and lag > gc_grace and host not in gc_ok:
            refuse("%s: %s, past the gc_grace_seconds of %s%s" % (
                host, _down_said(down, how_known), _past(gc_grace_tables, lag) or out.duration(gc_grace),
                gc_grace_said if not _past(gc_grace_tables, lag) else ""))
            past_gc.append((host, raw))
        if down is not None and gc_grace and down > gc_grace and host not in gc_ok:
            # (said once for all the nodes so: their down times are on their rows)
            warnings.append({"label": host, "text": "down past gc_grace_seconds, as every node: started (no node"
                                                    " served meanwhile, none purged a delete)"})
            forgiven.append(host)
        elif host in gc_ok and down is not None and gc_grace and down > gc_grace:
            warnings.append({"label": host, "text": "past gc_grace_seconds, started (cassandra_gc_grace_checked)"})
        if diag.get("log_missing") and host not in crash_ok:
            refuse("%s: %s not found: why it went down is not read" % (host, diag["log_missing"]))
            crashed.append(host)
        for d in diag.get("disk") or []:
            refuse("%s: disk %s" % (host, d), "%s: free the disk or fix the mount, then run again:" % host, again)
        evidence = diag.get("evidence") or []
        if evidence and host not in crash_ok:
            seen = "stopped by its unit; found" if diag.get("stopped") else "found"
            refuse("%s: since its last start, %s:" % (host, seen))
            why.extend("  " + e for e in evidence)
            crashed.append(host)
        if len(why) > refused:
            continue
        if evidence or (diag.get("log_missing") and host in crash_ok):
            warnings.append({"label": host, "text": ["started once, its crash read (cassandra_crash_checked):"]
                             + (evidence or ["%s not found" % diag["log_missing"]])})
        for e in diag.get("unknown_time") or []:
            warnings.append({"label": host, "text": e})
        said = _down_said(down, how_known) if down is not None else ""
        shown = said if state == "down" and said else "%s, %s" % (state, said) if said else state
        how = diag.get("how") or ""
        rows.append({"title": "%s  %s  %s" % (host, address, place), "row": shown + (" (%s)" % how if how else "")})
        deadline = (" within %s (gc_grace_seconds %s)" % (out.duration(gc_grace - lag), out.duration(gc_grace))
                    if lag is not None and gc_grace and lag < gc_grace else "")
        if down is None or how_known in ("unit", "at_least"):
            # (past gc_grace, a repair would spread the deletes it brings back: checked first)
            caveat = (" (check it was down less than gc_grace_seconds, %s, before repairing it)"
                      % out.duration(gc_grace))
            warnings.append({"label": host, "text": "when it last served is not read (its system.log does not say):"
                                                    " repair it once UN (NEXT)"})
            repairs.append((host, caveat))
        elif hint_window and lag > hint_window:
            warnings.append({"label": host, "text": "%s, past max_hint_window %s: repair it once UN%s (NEXT)"
                             % (_down_said(down, how_known), out.duration(hint_window), deadline)})
            repairs.append((host, deadline))
        start.append(host)

    result = {"refusal": [], "start": start, "already": already, "next": [], "nothing": [], "down_hosts": [], "question": "",
              "addresses": sorted(set(entries) | set(_ip(str(a)) for a in all_addresses or []))
              if not entries else sorted(entries),
              "batches": [[h for h in b if h in start] for b in batches or [[h] for h in start]]}
    result["batches"] = [b for b in result["batches"] if b]
    # an unhealthy cluster: a node down that this run does not start; stopped unless cassandra_force
    force = boolean(force if force not in (None, "") else False, strict=False)
    down_others = [a for a, e in sorted(entries.items()) if _state(e).startswith("D") and a not in mine]
    if down_others and not force and (start or why):
        others_names = [names.get(a, a) for a in down_others]
        why += ["%s is %s: the cluster is not healthy" % (_who(a, names), _state(entries[a]))
                for a in down_others]
        # (one run starts them all: start_nodes refuses a run that leaves one of them down; their names not known
        # here, the addresses known being the targets': every node down, no --limit)
        unresolved = [h for h in hosts or [] if not _ip(str(ring_addresses.get(h) or ""))]
        if set(others_names) <= set(hosts or []):
            way_out.append(("start %s with this run:" % ("it" if len(others_names) == 1 else "them"),
                            _command(operation, dict(args, limit=",".join(targets + others_names)), extra)))
        elif unresolved:
            way_out.append(("start every node down (no --limit):", _command(operation, args, extra)))
        else:
            way_out.append(("start %s first, then run again:" % ", ".join(others_names), again))
        way_out.append(("or go on with %s down:" % ("it" if len(others_names) == 1 else "them"),
                        _command(operation, run, dict(extra, cassandra_force="true"))))
    if why:
        way_out += _replace_steps(past_gc, seeds, operation, args, extra, run)
        if crashed:
            crashed = list(dict.fromkeys(crashed))
            way_out.append(("%s: read why, fix it, then start it once:" % ", ".join(crashed), _command(
                operation, run, dict(extra, cassandra_crash_checked=",".join(crashed)))))
        result["refusal"] = _refusal(operation, cluster, why, _way_out_lines(way_out))
        result.update(start=[], batches=[])  # (refused: nothing starts)
        return result

    if not gc_grace_read:
        warnings.append({"label": "gc_grace_seconds",
                         "text": "not read (cqlsh): the default %s is assumed" % out.duration(gc_grace)})
    if gc_grace_zero:
        warnings.append({"label": "gc_grace_seconds 0", "text": "not counted: %s" % ", ".join(gc_grace_zero)})
    if not hint_window:
        warnings.append({"label": "max_hint_window", "text": "not read: no node checked against it"})
    others = []
    for address, entry in sorted(entries.items()):
        if _state(entry) != "UN" and address not in mine:
            # (a host pattern: an address no host here gives is no host, left out)
            result["down_hosts"] += [names[address]] if address in names else []
            others.append("%s is %s" % (_where(address, entry, names), _state(entry)))
    if force and down_others:
        warnings.append({"label": "cassandra_force", "text": "goes on with %s down" % ", ".join(
            names.get(a, a) for a in down_others)})
    if others:
        warnings.append({"label": "not started by this run", "each": others})
    warnings = _merged_warnings(warnings)
    result["next"] = [{"text": "repair %s%s, on it:" % (h, d), "command": "nodetool repair --full"}
                      for h, d in repairs]
    for host, address in lagging:  # (whole-cluster outage: once the others are UN)
        items = (_replace_items(host, address, seeds, args) if gc_grace_read else [
            {"text": "start it (its gc_grace_seconds then read, its ways out said):",
             "command": _command(operation, dict(args, limit=host), {})}])
        result["next"] += [dict(i, text="%s, once the others are UN: %s" % (host, i["text"])) for i in items]
    result["lagging"] = [h for h, a in lagging]
    # (forgiven in a whole-cluster outage: a resume, some nodes then up, keeps that verdict)
    result["forgiven"] = forgiven
    asked = list(asked or [])
    read = ("the ring read from %s" % seen_from if entries else
            "the ring not read: nodetool status answered on none of %s" % out.nodes(asked) if asked else
            "the ring not read: no node to read it from runs Cassandra")
    result["screen"] = {
        "operation": operation,
        "summary": "%s of %s" % (out.nodes(start), cluster),
        "intro": ["%s: starts each node, waits until it is UN, then checks the cluster" % at_once.capitalize(),
                  "target: %s" % scope, read],
        "blocks": rows,
        "warnings": warnings,
    }
    # (asked only when every node starts at once: any other parallelism starts what the checks let through)
    if parallel == "all" and start:
        result["screen"]["warnings"] = warnings + [{"label": "every node at once", "text": "%s start at the"
                                                    " same time" % out.plural(len(start), "node")}]
        result["question"] = _question("Start", start, "every node at once")
    if not start:
        result["nothing"] = ["NOTHING TO DO  %s  %s" % (operation, cluster)] + [
            "  %s  %s" % (r["title"].split("  ")[0], r["row"]) for r in rows] + [
            out.WARNING + "%s: %s" % (w["label"], t) for w in warnings
            for t in (w["each"] if "each" in w else [w["text"]] if isinstance(w["text"], str) else w["text"][:1])]
    return result


def _way_out_lines(way_out):
    """[(step, command)] -> WAY OUT and its steps (numbered when several, each naming its node); a command several
    steps share said once, under the last of them."""
    order = []
    for step, command in way_out:
        if (step, command) not in order:
            order.append((step, command))
    # the steps of one command together, in the order their commands first come
    commands = list(dict.fromkeys(c for s, c in order))
    grouped = [(s, c) for command in commands for s, c in order if c == command]
    rows = [s[1:] for s, c in grouped if s.startswith("\t")]  # (a list said under WAY OUT, not a step)
    grouped = [(s, c) for s, c in grouped if not s.startswith("\t")]
    lines = ["WAY OUT"] + ["  " + r for r in rows] if rows or len(grouped) > 1 else []
    width = len(str(len(grouped)))
    for i, (step, command) in enumerate(grouped):
        last = i + 1 == len(grouped) or grouped[i + 1][1] != command
        if len(grouped) == 1 and not rows:
            head, indent = "WAY OUT  ", "  "
        else:
            head, indent = "  %*d. " % (width, i + 1), " " * (width + 4)
        lines += [head + step]
        lines += [indent + command] if command and last else []
    return lines


def cassandra_ring_addresses(hosts, hostvars):
    """{host: the address the ring knows it by}: its broadcast_address, else what node_facts.yml worked out
    (_cassandra_preflight.ring_address: its listen address, else its default IPv4); none known: left out."""
    found = {}
    for h in hosts or []:
        v = hostvars.get(h) or {}
        extra = v.get("cassandra_extra_settings") or {}
        pre = v.get("_cassandra_preflight") or {}
        for value in (extra.get("broadcast_address") if isinstance(extra, dict) else "", pre.get("ring_address")):
            if value and str(value) not in ("localhost",):
                found[h] = _ip(str(value))
                break
    return found


def cassandra_start_done(ring, targets, ring_addresses, names=None, command="", repairs=None, left=None):
    """After start_nodes: the other nodes not UN in the last ring read -> WARNING lines, each node once; a node DN
    the inventory names with the command that starts it; then what is left to do (one thing: NEXT, several: a
    numbered TODO). ring: cassandra_status's cluster_status; command: start_nodes without --limit (added here);
    left: the nodes the plan left down on purpose (a whole-cluster outage's lagging ones: their own TODO in repairs),
    not said again."""
    entries = _ring_entries(ring)
    mine = set(_ip(str(ring_addresses.get(h) or "")) for h in targets or [])
    names = dict((_ip(str(a)), h) for a, h in (names or {}).items())
    lines, down = [], []
    for address, entry in sorted(entries.items()):
        host = names.get(address, "")
        if address in mine or _state(entry) == "UN" or (host and host in (left or [])):
            continue
        lines.append(out.WARNING + "%s is %s, not started by this run" % (_where(address, entry, names),
                                                                           _state(entry)))
        if host and _state(entry) == "DN":
            down.append(host)
    items = []
    if down:
        items.append({"text": "start %s:" % out.nodes(down), "command": "%s --limit %s" % (command, ",".join(down))})
    items += list(repairs or [])
    lines = out.fit(lines, _WIDTH)
    if items:
        lines += ([""] if lines else []) + out.todo(items, width=_WIDTH)
    return lines


def cassandra_checked_extra(checked, failed=""):
    """The resume command's acknowledgements: checked, {variable: its value as given} (cassandra_crash_checked,
    cassandra_gc_grace_checked), failed: a node whose start failed (its startup error said by the stop, read before
    the resume: added to cassandra_crash_checked) -> {variable: "node,node"}, the empty ones left out.
    e.g. ({"cassandra_crash_checked": "n2", "cassandra_gc_grace_checked": ""}, "n3")
    -> {"cassandra_crash_checked": "n2,n3"}."""
    extra = {}
    for name, value in sorted((checked or {}).items()):
        items = [str(v).strip() for v in (value.split(",") if isinstance(value, str) else value or [])]
        if name == "cassandra_crash_checked" and failed:
            items.append(str(failed))
        items = [i for i in dict.fromkeys(items) if i]
        if items:
            extra[name] = ",".join(items)
    return extra


class FilterModule(object):
    def filters(self):
        return {"cassandra_node_batches": cassandra_node_batches,
                "cassandra_node_ops_given": cassandra_node_ops_given,
                "cassandra_down_plan": cassandra_down_plan,
                "cassandra_start_diagnosis": cassandra_start_diagnosis,
                "cassandra_start_plan": cassandra_start_plan,
                "cassandra_ring_addresses": cassandra_ring_addresses,
                "cassandra_start_done": cassandra_start_done,
                "cassandra_gc_grace": cassandra_gc_grace,
                "cassandra_checked_extra": cassandra_checked_extra,
                "cassandra_duration_seconds": parse_duration}

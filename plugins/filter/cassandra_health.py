# Copyright: Contributors to the community.cassandra collection
# GNU General Public License v3.0+ (see COPYING or https://www.gnu.org/licenses/gpl-3.0.txt)
"""cassandra_health_findings: the problems found by the cluster health check
(roles/cassandra_operation/tasks/cluster_health.yml), as data, for cassandra_health_report:
the health_check playbook's report, a line per problem (each one once,
whatever node saw it), the verdict first.
cassandra_health_sentences: the findings as readable sentences.
cassandra_health_wait_line: the progress line of the wait for nodes down to
come back.
cassandra_leaving_state: where a node given to decommission_node stands.
cassandra_removal_state: where a dead node given to remove_dead_node stands.
cassandra_removal_force_target: the node to run removenode force on.
cassandra_health_lost_lines: the way out of cluster_health.yml's stop for a node down that is lost for good."""

from __future__ import absolute_import, division, print_function
__metaclass__ = type

import re
import textwrap

from ansible_collections.community.cassandra.plugins.plugin_utils import cassandra_output as out
from ansible_collections.community.cassandra.plugins.module_utils.nodetool_cmd_objects import JMX_CAUSES
from ansible_collections.community.cassandra.plugins.module_utils.nodetool_status import (
    address_part, compressed_address as _ip, same_address)

# the width of a progress line: rewritten in place, it must hold on one line of an 80-column terminal
WAIT_WIDTH = 79


def _by_ip(names):
    """{address: name} by one spelling of each address, the first given winning (cassandra_host_addresses
    puts what hosts listen on first)."""
    by_ip = {}
    for address, name in (names or {}).items():
        by_ip.setdefault(_ip(address), name)
    return by_ip


def _nodes(cluster_status):
    return [n for dc in cluster_status.values() for n in dc.get("nodes", [])]


def _error(result):
    msg = result.get("msg", "unreachable")
    stderr = (result.get("stderr") or "").strip()
    # nodetool's own error line, else the last one (not a Java stack trace line)
    lines = [line.strip() for line in stderr.splitlines() if line.strip()]
    said = [line for line in lines if line.startswith("error:")] or [
        line for line in lines if not line.startswith(("at ", "-- StackTrace --", "..."))][-1:]
    line = said[0] if said else ""
    if msg.startswith(("nodetool gets no answer from JMX", "nodetool can't reach JMX")):
        return msg  # (version_error: nodetool's line said already, in words)
    return "%s (%s)" % (msg, line) if line and line not in msg and line.replace("error:", "").strip() not in msg else msg


def _unasked(result):
    """A check that could not ask nodetool (it failed with a message, no answer)."""
    return "is_up" not in result and bool(result.get("msg"))


def cassandra_health_findings(views, expected, node, gossip=None, binary=None, netstats=None, schema=None, ports=None,
                              down_ok=None, joining_ok=None, leaving_ok=None, names=None, mixed_versions=False, target="",
                              any_ok=None):
    """views: [{'from': host, 'result': cassandra_status result}]; the others
    are this node's registered results (ports: a wait_for loop over
    {'name', 'host', 'port'} items). down_ok: addresses expected down (a dead
    node being replaced). joining_ok: addresses expected up and joining (a
    bootstrap still running). leaving_ok: addresses expected up and leaving (a
    decommission still running). any_ok: addresses not judged, whatever
    their state (UN, DN, UJ, UL, UM...). names: {address: inventory name}
    (cassandra_host_addresses), a node of the ring named by it. The problems as
    [{kind, text (its sentence), ...}]: kind state (address, name (None
    when no host has it), dc, rack, state, seen_from), count (ring, expected, seen_from), nodetool (on, error), port
    (name, port, on, host), gossip, cql, streams (on), netstats (on, error),
    schema (msg); and warning (what, msg): not a problem, said as such (a
    schema disagreement while an upgrade mixes versions: mixed_versions, the
    target version the nodes agree again on).
    e.g. (the same) -> [{kind: "state", address: "10.0.0.4", dc: "dc1", rack: "r1", state: "DN", seen_from: "node1", text:
    "node4 (10.0.0.4, r1) is DN, seen from node1"}]."""
    return (_ring_findings(views, expected, _by_ip(names), down_ok, joining_ok, leaving_ok, any_ok)
            + _port_findings(ports, node) + _check_findings(views, node, gossip, binary) + _netstats_findings(netstats, node)
            + _schema_findings(schema, mixed_versions, target))


def _expected_state(n, down_ok, joining_ok, leaving_ok, any_ok):
    """A node of the ring in a state the run expects: down (being replaced), joining or leaving (still running),
    or any state (not judged)."""
    state, address = n["status"] + n["state"], _ip(n["address"])  # (nodetool prints IPv6 in full: compared compressed)
    return (address in any_ok or (n["status"] == "D" and address in down_ok) or (state == "UJ" and address in joining_ok)
            or (state == "UL" and address in leaving_ok))


def _ring_findings(views, expected, names, down_ok, joining_ok, leaving_ok, any_ok):
    """Each view of the ring: nodetool status failed, a node not UN (not expected so), a ring of another size."""
    down_ok, joining_ok, leaving_ok, any_ok = (set(_ip(str(a)) for a in given or [])
                                               for given in (down_ok, joining_ok, leaving_ok, any_ok))
    found = []
    for view in views:
        result = view["result"]
        if not result.get("cluster_status"):
            found.append({"kind": "nodetool", "on": view["from"], "error": _error(result),
                          "text": "nodetool status failed on %s: %s" % (view["from"], _error(result))})
            continue
        nodes = [(dc, n) for dc, value in result["cluster_status"].items() for n in value.get("nodes", [])]
        for dc, n in nodes:
            if (n["status"] != "U" or n["state"] != "N") and not _expected_state(n, down_ok, joining_ok, leaving_ok, any_ok):
                # by its inventory name when it has one: "node4 (10.0.0.4, rack1) is DN"
                name = names.get(_ip(n["address"]))
                where = ("%s, %s" % (n["address"], n["rack"])) if name else n["rack"]
                found.append({"kind": "state", "address": n["address"], "name": name, "dc": dc, "rack": n["rack"],
                              "state": n["status"] + n["state"], "seen_from": view["from"],
                              "text": "%s (%s) is %s%s, seen from %s" % (
                                  name or n["address"], where, n["status"], n["state"], view["from"])})
        if len(nodes) != int(expected):
            found.append({"kind": "count", "ring": len(nodes), "expected": int(expected), "seen_from": view["from"],
                          "text": "the ring has %d nodes, the inventory %d (seen from %s): a node is missing from the ring, "
                                  "or the inventory is incomplete" % (len(nodes), int(expected), view["from"])})
    return found


def _port_findings(ports, node):
    found = []
    for port in (ports or {}).get("results", []):
        if port.get("failed"):
            item = port["item"]
            found.append({"kind": "port", "name": item["name"], "port": item["port"], "on": node, "host": item["host"],
                          "text": "%s port %s is not answering on %s (%s)" % (item["name"], item["port"], node, item["host"])})
    return found


def _check_findings(views, node, gossip, binary):
    """This node's gossip and native transport: not running, or not asked."""
    found = []
    # a check that could not ask: when nodetool status failed on this node too (e.g. a JMX login refused), that
    # failure says it; else its own failure (not "not running": not known)
    node_failed = any(view["from"] == node and not view["result"].get("cluster_status") for view in views)
    for check, what in ((gossip, "gossip"), (binary, "native transport (CQL)")):
        if check is not None and _unasked(check) and not node_failed:
            found.append({"kind": "check", "what": what, "on": node, "error": _error(check),
                          "text": "the %s check failed on %s: %s" % (what, node, _error(check))})
    if gossip is not None and not gossip.get("is_up") and not _unasked(gossip):
        found.append({"kind": "gossip", "on": node, "text": "gossip is not running on %s" % node})
    if binary is not None and not binary.get("is_up") and not _unasked(binary):
        found.append({"kind": "cql", "on": node, "text": "the native transport (CQL) is not running on %s" % node})
    return found


def _netstats_findings(netstats, node):
    if netstats is None:
        return []
    if netstats.get("failed") or "streaming" not in netstats:
        return [{"kind": "netstats", "on": node, "error": _error(netstats),
                 "text": "nodetool netstats failed on %s: %s" % (node, _error(netstats))}]
    if netstats["streaming"]:
        return [{"kind": "streams", "on": node, "text": "streams in progress on %s (nodetool netstats)" % node}]
    return []


def _schema_disagrees(schema):
    """cassandra_schema's agreed: the play reads it with failed_when false, which clears failed. unreachable: Ansible's
    (the peer not reached, said by its own finding); the nodes describecluster lists UNREACHABLE are the module's
    unreachable_nodes, not counted by it: the others disagreeing, or its nodetool error, still said here."""
    return schema is not None and not schema.get("unreachable") and (
        schema.get("failed") or schema.get("agreed") is False
        or ("agreed" not in schema and "schema_status" not in schema and bool(schema.get("msg")) and not schema.get("skipped")))


def _schema_findings(schema, mixed_versions, target):
    if not _schema_disagrees(schema):
        return []
    msg = schema.get("msg", "")
    if mixed_versions and not msg.startswith("nodetool error"):
        return [{"kind": "warning", "what": "schema", "msg": msg,
                 "text": "schema versions differ: expected while the versions are mixed, agreed again once every node "
                         "runs %s" % (target or "the same version")}]
    return [{"kind": "schema", "msg": msg, "text": "schema disagreement: %s" % msg}]


# A nodetool failure a restart explains, as nodetool_cmd_objects.version_error says it: JMX refused (not up
# yet) or not answering in time (too busy). Not the ones that do not go away waiting: a login refused, nodetool
# missing, a JMX over SSL it can't speak, nodetool version failed (and a wrong JMX port: the node is seen up).
_PASSING = re.compile(r"^nodetool gets no answer from JMX on \S* ?\((%s)\):" % "|".join(
    re.escape(cause) for dummy, cause, dummy2 in JMX_CAUSES[:2]))


def cassandra_health_waiting(findings, names=None):
    """The findings a wait may see go (cluster_health.yml waits while there is one): a node down (DN, DL, DJ,
    DM: restarting, stopped meanwhile), a port, gossip or the native transport of this node not up yet (just
    restarted), a nodetool status that failed with JMX not answering (refused, timed out) on a node another
    one sees down (names: {address: inventory name}); each one once, whatever view saw it. The others (a ring
    of another size, streams, a schema disagreement, nodetool failing on a node seen up...) are not waited
    for: alone, they stop the run at once; with one of these, at the end of the wait.
    Input: cassandra_health_findings' result; output: the findings kept. e.g. [<10.0.0.4 DN>, <the ring has 3
    nodes, the inventory 4>] -> [<10.0.0.4 DN>]."""
    findings = findings or []
    down = set((names or {}).get(f.get("address"), f.get("address")) for f in findings
               if f.get("kind") == "state" and str(f.get("state", ""))[:1] == "D")
    kept, seen = [], set()
    for f in findings:
        key = (f.get("kind"), f.get("address") or "%s %s" % (f.get("on"), f.get("port")))
        if key in seen:
            continue
        if (f.get("kind") == "state" and str(f.get("state", ""))[:1] == "D") or f.get("kind") in ("port", "gossip", "cql") or (
                f.get("kind") == "nodetool" and f.get("on") in down and _PASSING.search(str(f.get("error", "")))):
            seen.add(key)
            kept.append(f)
    return kept


def cassandra_health_wait_line(waiting, names=None, waited=0, timeout=0, index=0, steps=0, node="", operation="",
                               done=False):
    """The progress line of the wait for waiting (cassandra_health_waiting's): "[2/5] node2  restart  waiting
    node4 is DN, waiting for it to come back  1m30s/10m"; names: {address: inventory name} (a node without one is
    its address); waited, timeout: seconds; done: the line once nothing is waited for any more ("[2/5] node2
    restart  all back after 1m40s"). Past 79 columns (WAIT_WIDTH: the line is rewritten in place), the nodes down
    said shorter, the first form that fits, else the last: "node4 is DN, node5 is DN", "node4 is DN and 1 more not
    UN", "2 nodes not UN" (the other parts of the line as they are).
    e.g. ([<10.0.0.4 DN>], names={"10.0.0.4": "node4"}, waited=90, timeout=600, index=2, steps=5, node="node2",
    operation="restart") -> "[2/5] node2  restart  waiting  node4 is DN, waiting for it to come back  1m30s/10m"."""
    head = out.step_head(index, steps, node, operation)
    if done:
        return "  ".join(x for x in [head, "all back after %s" % out.duration(waited)] if x)
    waiting = waiting or []
    parts = []
    downs = ["%s is %s" % ((names or {}).get(f["address"], f["address"]), f["state"]) for f in waiting
             if f.get("kind") == "state"]
    if downs:
        parts.append("%s, waiting for %s to come back" % (", ".join(downs), "it" if len(downs) == 1 else "them"))
    parts += ["the %s port %s on %s does not answer yet" % (f["name"], f["port"], f["on"])
              for f in waiting if f.get("kind") == "port"]
    parts += ["%s on %s is not running yet" % ("gossip" if f["kind"] == "gossip" else "the native transport (CQL)", f["on"])
              for f in waiting if f.get("kind") in ("gossip", "cql")]
    for f in waiting:
        if f.get("kind") == "nodetool":
            cause = _PASSING.search(str(f.get("error", "")))
            parts.append("nodetool status on %s does not answer%s" % (f["on"], " (JMX: %s)" % cause.group(1) if cause else ""))
    line = out.wait_line(head, "; ".join(parts), waited, timeout)
    # rewritten in place: one line of an 80-column terminal; past it, the nodes down said shorter (the stop lists
    # them all), the first form that fits: without "waiting for ... to come back", then the first node and how
    # many more, then their count
    if len(line) > WAIT_WIDTH and downs:
        shorter = [", ".join(downs)]
        if len(downs) > 1:
            shorter += ["%s and %d more not UN" % (downs[0], len(downs) - 1), "%d nodes not UN" % len(downs)]
        for said in shorter:
            line = out.wait_line(head, "; ".join([said] + parts[1:]), waited, timeout)
            if len(line) <= WAIT_WIDTH:
                break
    return line


def cassandra_health_sentences(findings):
    """cassandra_health_findings' result -> the problems as sentences (the warnings left out), a node seen in
    the same state from several nodes said once.
    e.g. [<node4 DN seen from node2>, <node4 DN seen from node1>] -> ["node4 (10.0.0.4, r1) is DN, seen from
    node1 and node2"]."""
    said, seen = [], {}  # seen: (address, state) -> (its place in said, its sentence before "seen from", viewers)
    for f in findings or []:
        if f.get("kind") == "warning":
            continue
        if f.get("kind") != "state":
            said.append(f["text"])
            continue
        key = (f["address"], f["state"])
        if key not in seen:
            seen[key] = (len(said), f["text"].rsplit(", seen from ", 1)[0], set())
            said.append(None)
        seen[key][2].add(f["seen_from"])
    for at, text, who in seen.values():
        names = out.nodes(who)
        said[at] = "%s, seen from %s" % (text, names.replace(", ", " and ") if len(who) == 2 else names)
    return said


def _lost_guess(names, found, unreachable, ring):
    """{address: name}, the findings of the hosts checked, the hosts not reached, the ring a node saw -> (the
    address, "host?") of an unreachable host known by no address (no facts, no ansible_host, no listen address)
    taken for the one node of the ring no host has, down; None: never a guess between several, nor with a ring
    of another size than the inventory's."""
    unnamed = sorted(set(_ip(n["address"]) for dc in (ring or {}).values() for n in dc.get("nodes", [])
                         if _ip(n["address"]) not in names))
    down = set(_ip(f["address"]) for f in found if f.get("kind") == "state" and f["state"].startswith("D"))
    addressed = set(name for address, name in names.items() if address != name)
    lost = [h for h in unreachable if h not in addressed]
    if len(unnamed) == 1 and unnamed[0] in down and len(lost) == 1 and not any(f.get("kind") == "count" for f in found):
        return unnamed[0], lost[0] + "?"
    return None


def _finding_row(f, names):
    """A finding (cassandra_health_findings'), {address: name} -> (label, key: the same problem seen by several
    nodes has the same, text, who saw it or where: None for none). A text with %s gets the nodes there."""
    kind = f.get("kind")
    if kind == "state":
        name = names.get(_ip(f["address"]))
        return "ring", ("state", f["address"], f["state"]), "%s%s (%s) %s" % (
            (name + " ") if name else "", f["address"], f["rack"], f["state"]), f["seen_from"]
    if kind == "count":
        return ("ring", ("count", f["ring"], f["expected"]), "%d members, inventory %d" % (f["ring"], f["expected"]),
                f["seen_from"])
    if kind == "nodetool":
        return "nodetool", ("nodetool", f["error"]), "status failed on %s: " + str(f["error"]), f["on"]
    if kind == "port":
        return "ports", ("port", f["name"], f["port"]), "%s %s not answering on" % (f["name"], f["port"]), f["on"]
    if kind == "gossip":
        return "gossip", ("gossip",), "not running on", f["on"]
    if kind == "cql":
        return "CQL", ("cql",), "native transport not running on", f["on"]
    if kind == "streams":
        return "streams", ("streams",), "in progress on", f["on"]
    if kind == "netstats":
        return "netstats", ("netstats", f["error"]), "failed on %s: " + str(f["error"]), f["on"]
    if kind == "check":
        return ("nodetool", ("check", f["what"], f["error"]), "%s check failed on %%s: %s" % (f["what"], f["error"]),
                f["on"])
    if kind == "schema":
        return "schema", ("schema", f["msg"]), "disagreement: %s" % f["msg"], None
    if kind == "clocks":  # health_check's CLOCKS block (cassandra_clock_health): its key carries the way out
        return "clocks", ("clocks", f["text"], f.get("command", "")), f["text"], None
    return "other", ("other", f.get("text")), f.get("text", ""), None


def _problem_lines(rows, seen):
    """The problems' keys in order, {key: [label, text, who]} -> a line per problem, with the nodes that saw it."""
    lines = []
    width = max([len(seen[k][0]) for k in rows] or [0]) + 1
    for key in rows:
        label, text, who = seen[key]
        if key[0] in ("state", "count"):
            text += "   seen from %s" % out.nodes(who)
        elif key[0] in ("nodetool", "netstats", "check"):
            text = text.replace("%s", out.nodes(who), 1)
        elif who:
            text += " " + out.nodes(who)
        lines.append("  %s  %s" % ((label + ":").ljust(width), text))
    return lines


def _report_todo(rows, names, unreachable, absent, counted, topology_command):
    """The problems' keys, {address: name}, the hosts not reached, the hosts marked absent, whether the ring was
    counted, the command that removes them -> the WAY OUT items (a node down and not reached: one item)."""
    todo = []
    down = [names.get(_ip(k[1]), k[1]) for k in rows if k[0] == "state" and k[2].startswith("D")]
    # a node down and not reached: one thing to do, its server first
    both = [h + "?" if h + "?" in down else h for h in unreachable if h in down or h + "?" in down]  # a guess said so
    down = [d for d in down if d not in both]
    if down:
        todo.append("start Cassandra on %s (its server first if it is down); a node that can't be recovered: "
                    "replace_node" % ", ".join(down))
    if both:
        # a guess (host?) named by its host, the ring line above says the guess
        todo.append("bring %s back (not reached over SSH, %s in the ring): its server first, then Cassandra, then"
                    " run this again; a node that can't be recovered: replace_node"
                    % (out.nodes([h.rstrip("?") for h in both]),
                       "taken for the node down" if any(h.endswith("?") for h in both) else "down"))
    if absent and counted and topology_command:
        todo.append({"text": "remove %s from the ring" % out.nodes(absent), "command": topology_command})
    others = [h for h in unreachable if h not in both and h + "?" not in both]
    if others:
        todo.append("reach %s over SSH, then run this again" % out.nodes(others))
    if any(k[0] == "streams" for k in rows):
        todo.append("wait for the streams to end (nodetool netstats), then run this again")
    clocks = [k for k in rows if k[0] == "clocks"]
    if clocks:
        todo.append({"text": "bring the clocks in sync with sync_clocks (--check first shows what it would do and changes"
                             " nothing)", "command": clocks[0][2].replace(" --check", "")})
    return todo


def cassandra_health_report(findings, cluster, hosts, unreachable=None, absent=None, names=None, members=None,
                            topology_command="", ring=None, settings=None):
    """The health_check report. findings: {host: its
    cassandra_health_findings, the clocks finding of cassandra_clock_health
    among them} for the hosts checked; hosts: every host of
    the run; unreachable: the ones Ansible did not reach (or whose check
    did not run); absent: the hosts marked cassandra_node_state: absent;
    names: {address: inventory name}; members: the ring's size as a node
    saw it; topology_command: the command that removes the absent nodes;
    ring: the cluster_status a node saw (an unreachable host known by no
    address is taken for the one node of that ring no host has, when it is
    down: "node3?"); settings: the lines of cassandra_suspicious_settings
    (the settings that weaken the cluster, two lines each), a SETTINGS TO REVIEW
    block of their own after the nodes' state, no problem.
    Each problem once, with every node that saw it. Returns {healthy,
    problems (count), lines}: "HEALTHY  my_cluster  6 nodes  6 UN, schema
    agreed, no streams, ports open" or "NOT HEALTHY  my_cluster  6 nodes
    checked, 2 problems", a line per problem, then a TODO (a node down
    and not reached: one item), then SETTINGS TO REVIEW.
    e.g. ({node1: [<10.0.0.4 DN>]}, "my_cluster", ["node1", "node4"], unreachable=["node4"]) -> {healthy: False,
    problems: 2, lines: ["NOT HEALTHY  my_cluster  1 node checked, 2 problems", "  ring:  node4 10.0.0.4 (r1) DN   seen
    from node1", "  ssh:   not reached by Ansible: node4", "TODO", "  1. bring node4 back (not reached over SSH, down
    in the ring): ..."]}."""
    names = _by_ip(names)  # nodetool prints IPv6 uncompressed
    unreachable = [h for h in hosts if h in (unreachable or [])]
    checked = [h for h in hosts if h not in unreachable]
    rows, seen = [], {}
    found = [f for host in checked for f in (findings or {}).get(host) or [] if f.get("kind") != "warning"]
    guess = _lost_guess(names, found, unreachable, ring)
    if guess:
        names[guess[0]] = guess[1]

    def add(label, key, text, who=None):
        if key not in seen:
            seen[key] = [label, text, []]
            rows.append(key)
        if who and who not in seen[key][2]:
            seen[key][2].append(who)

    for f in found:
        add(*_finding_row(f, names))
    for host in unreachable:
        add("ssh", ("ssh",), "not reached by Ansible:", host)

    lines = _problem_lines(rows, seen)
    counted = any(k[0] == "count" for k in rows)
    absent = list(absent or [])
    if absent and counted:
        lines.append("  not counted, marked cassandra_node_state: absent: %s" % out.nodes(absent))
    block = ["", "SETTINGS TO REVIEW"] + _review_lines(settings) if settings else []
    if not rows:
        size = out.number(members, len(hosts))  # (text before ansible-core 2.19, '' for none)
        return {"healthy": True, "problems": 0, "lines": [
            "HEALTHY  %s  %s  %d UN, schema agreed, no streams, ports open" % (
                cluster, out.plural(len(hosts), "node"), size)] + block}
    todo = _report_todo(rows, names, unreachable, absent, counted, topology_command)
    head = "NOT HEALTHY  %s  %s checked, %s" % (cluster, out.plural(len(checked), "node"), out.plural(len(rows), "problem"))
    return {"healthy": False, "problems": len(rows), "lines": [head] + lines + out.todo(todo, title="WAY OUT") + block}


def _review_lines(settings):
    """The SETTINGS TO REVIEW rows (cassandra_suspicious_settings': a finding, what to do under it, 2 columns in)
    within 79 columns: each indented 2 more, its next lines 4 further in than its first (never at the column of
    the line under it)."""
    lines = []
    for line in settings:
        indent = "  " + " " * (len(line) - len(line.lstrip()))
        lines += textwrap.wrap(line.strip(), 79, initial_indent=indent, subsequent_indent=indent + "    ",
                               break_long_words=False, break_on_hyphens=False) or [indent.rstrip()]
    return lines


def _ring_node(cluster_status, address):
    return next((n for n in _nodes(cluster_status or {}) if n["address"] == address), None)


def cassandra_leaving_state(netstats, ring, address):
    """netstats: this node's cassandra_netstats result; ring: cassandra_status
    result from a node that stays; address: this node's address in the ring.
    Returns {'state', 'in_ring', 'reason'}. state: 'normal' (not leaving: the
    usual checks decide), 'leaving' (a decommission in progress, to wait for;
    in_ring false once it has announced it left), 'decommissioned' (gone from
    the ring, Cassandra running or not: to stop and disable), 'failed' (an
    operator's job, reason says why).
    e.g. ({mode: "LEAVING"}, <a ring with 10.0.0.1 UN>, "10.0.0.1") -> {state: "leaving", in_ring: True, reason: ""}."""
    mode = (netstats or {}).get("mode") or ""
    if not (ring or {}).get("cluster_status"):
        return {"state": "normal", "in_ring": True, "reason": ""}  # the health check reports it
    seen = _ring_node(ring["cluster_status"], address)
    in_ring = seen is not None
    if mode == "LEAVING":
        return {"state": "leaving", "in_ring": in_ring, "reason": ""}
    if mode == "DECOMMISSIONED" and not in_ring:
        return {"state": "decommissioned", "in_ring": False, "reason": ""}
    if mode == "DECOMMISSIONED":
        return {"state": "failed", "in_ring": True, "reason": (
            "Mode DECOMMISSIONED but still %s%s in the ring: wait a minute (the other nodes drop it after about 30s)"
            " and run this again; if it stays, check nodetool status and gossipinfo on the other nodes."
            % (seen["status"], seen["state"]))}
    if mode == "DECOMMISSION_FAILED":
        return {"state": "failed", "in_ring": in_ring, "reason": (
            "its decommission failed (Mode DECOMMISSION_FAILED): see why in its system.log. Once fixed, nodetool"
            " decommission on it resumes it (the ranges already streamed are skipped), or restart Cassandra on it"
            " to cancel it (it comes back UN) and run decommission_node again.")}
    stopped = "Connection refused" in "%s %s" % ((netstats or {}).get("msg") or "", (netstats or {}).get("stderr") or "")
    down = [n for n in _nodes(ring["cluster_status"]) if n["status"] == "D"]
    if not in_ring and not mode and stopped and not down:
        # decommissioned and stopped since: what is left is to keep it stopped. Not
        # when a node is down: it may be this one, known by another address
        return {"state": "decommissioned", "in_ring": False, "reason": (
            "not in the ring and its nodetool does not answer (%s)" % _error(netstats or {}))}
    return {"state": "normal", "in_ring": in_ring, "reason": ""}


def _same_address(field, address):
    """True when a nodetool field ("/10.0.0.4", "host/10.0.0.4", "10.0.0.4:7000",
    "[0:0:0:0:0:0:0:4]:7000", an IPv6 address in full with a port and no brackets: 0:0:0:0:0:0:0:4:7000) is
    address, however IPv6 is written."""
    peer = field.strip().rsplit("/", 1)[-1]
    if peer.count(":") == 8:  # 8 groups, then the port
        peer = peer.rsplit(":", 1)[0]
    return same_address(address_part(peer), address)


def _gossip_removing(gossip, address):
    """True when nodetool gossipinfo shows the node at address being removed
    (STATUS removing,<host id>). The other nodes' nodetool status shows it DN,
    only the coordinator shows it DL."""
    block, found = [], False
    for line in (gossip or "").splitlines():
        if line and not line[0].isspace():  # "/10.0.0.4", "host/10.0.0.4" or "/10.0.0.4:7000"
            if found:
                break
            found = _same_address(line, address)
        elif found:
            block.append(line)
    return any(re.match(r"\s*STATUS(?:_WITH_PORT)?:\d+:removing,", line) for line in block)


def _ring_tokens(ring_text, address):
    """The tokens nodetool ring lists for address: its rows start with the
    address and end with the token."""
    tokens = []
    for line in (ring_text or "").splitlines():
        fields = line.split()
        if len(fields) >= 2 and _same_address(fields[0], address):
            tokens.append(fields[-1])
    return tokens


def _hosts(names):
    return "%s %s" % (", ".join(names), "is" if len(names) == 1 else "are")


def cassandra_removal_state(ring, address, removal_status, gossip="", tokens=""):
    """ring: cassandra_status result; address: the dead node's;
    removal_status: {host: stdout of nodetool removenode status on it} for
    every node of the run ('' when it did not answer). Only the node coordinating a
    removal says "Removing token (<one of the removed node's tokens>)" and shows
    the node DL; the others show it DN, their gossip (gossip: nodetool
    gossipinfo output) says "removing". tokens: nodetool ring output, to tell
    whose removal a coordinator runs.
    Returns {'state', 'on', 'reason'}. state: 'absent' (not in the ring:
    nothing to do), 'resume' (one node, 'on', is removing this node: wait for
    it), 'busy' (a node is removing another node, or one it can't tell,
    several are removing, or other nodes are leaving: reason says which),
    'orphan' (being removed but no node of the run is coordinating it:
    elsewhere, or its coordinator restarted), 'unknown' (no ring) or 'start'.
    e.g. (<a ring with 10.0.0.4 DN>, "10.0.0.4", {node1: ""}) -> {state: "start", on: "", reason: ""}; "10.0.0.9"
    (not in the ring) -> {state: "absent", on: "", reason: ""}."""
    if not (ring or {}).get("cluster_status"):
        return {"state": "unknown", "on": "", "reason": ""}
    nodes = _nodes(ring["cluster_status"])
    dead = next((n for n in nodes if n["address"] == address), None)
    if dead is None:
        return {"state": "absent", "on": "", "reason": ""}
    others_leaving = [n["address"] for n in nodes if n["state"] == "L" and n["address"] != address]
    removing = {}
    for host, status in (removal_status or {}).items():
        match = re.search(r"Removing token \(([^)]*)\)", status or "")
        if match:
            removing[host] = match.group(1).strip()
    dead_tokens = set(_ring_tokens(tokens, address))
    ours = sorted(h for h in removing if removing[h] in dead_tokens)
    theirs = sorted(h for h in removing if h not in ours)
    if len(ours) == 1 and not theirs and not others_leaving:
        return {"state": "resume", "on": ours[0], "reason": ""}
    reason = ""
    if theirs and dead_tokens:
        reason = "%s removing another node (token %s, not one of %s's)" % (
            _hosts(theirs), ", ".join(sorted(set(removing[h] for h in theirs))), address)
    elif theirs:
        reason = "%s removing a node, and nodetool ring did not list %s's tokens to tell which" % (_hosts(theirs), address)
    elif len(ours) > 1:
        reason = "%s all removing %s" % (_hosts(ours), address)
    elif ours:
        reason = "%s removing %s, but other nodes are leaving too (%s)" % (_hosts(ours), address, ", ".join(others_leaving))
    if removing:
        return {"state": "busy", "on": ", ".join(sorted(removing)), "reason": reason}
    if dead["status"] == "D" and (dead["state"] == "L" or _gossip_removing(gossip, address)):
        return {"state": "orphan", "on": "", "reason": ""}
    return {"state": "start", "on": "", "reason": ""}


def cassandra_removal_force_target(rings, address, removal):
    """Where remove_dead_node runs nodetool removenode force. It finishes
    every removal or leave the node it runs on knows of (the nodes it shows
    L), and nothing on a node that does not show the dead node DL (only the
    coordinator of a removal does). rings: {host: cassandra_status result read
    on it}, in the order of the run; removal: cassandra_removal_state's.
    Returns {'on': the host, 'reason': ''} or {'on': '', 'reason': why not}.
    e.g. ({node1: <a ring where node1 shows 10.0.0.4 DL>}, "10.0.0.4", {state: "orphan"}) -> {on: "node1",
    reason: ""}."""
    removal = removal or {}
    if removal.get("state") == "busy":
        return {"on": "", "reason": "%s: removenode force would finish that too. Wait for it (nodetool removenode"
                                    " status), then run this again." % removal.get("reason", "")}
    views = []
    for host, result in (rings or {}).items():
        cluster_status = (result or {}).get("cluster_status")
        if cluster_status:
            dead = _ring_node(cluster_status, address)
            others = [n["address"] for n in _nodes(cluster_status) if n["state"] == "L" and n["address"] != address]
            views.append((host, dead, others))
    if removal.get("state") == "resume":
        candidates = [v for v in views if v[0] == removal["on"]]
        if not candidates:
            return {"on": "", "reason": "%s is removing %s, but its ring could not be read (nodetool status):"
                                        " run this again." % (removal["on"], address)}
    else:
        candidates = [v for v in views if v[1] and v[1]["status"] + v[1]["state"] == "DL"]
    if candidates:
        host, dead, others = candidates[0]
        if others:
            return {"on": "", "reason": "Other nodes are leaving as %s sees them (%s): removenode force there would"
                                        " finish those too. Wait for them, then run this again." % (host, ", ".join(others))}
        return {"on": host, "reason": ""}
    seen = sorted(set(v[1]["status"] + v[1]["state"] for v in views if v[1]))
    if "UL" in seen:
        return {"on": "", "reason": "%s is UL: a live node leaving (decommission), not a removal; nothing forced." % address}
    if removal.get("state") == "orphan":
        return {"on": "", "reason": (
            "%s is being removed (gossip), but no node of this run is removing it or shows it DL, and removenode"
            " force finishes only what the node it runs on knows. If its coordinator is outside this run, run"
            " nodetool removenode force there. If the coordinator restarted, the removal is over: start a new one"
            " with -e cassandra_dead_node_new_removal=true (method removenode)." % address)}
    return {"on": "", "reason": "%s is %s: no removal of it is in progress, run removenode first (the default"
                                " method)." % (address, "/".join(seen) or "not readable in the ring")}


_DOWN = re.compile(r" is D[NLJM],")


def cassandra_health_lost_lines(problems, group, command_args):
    """The problems of a cluster check, the cluster's group (where replace_node wants the new host), the run's
    command arguments (inventory, default_inventory, hosts, cwd) -> for each node down they name, what to do if it
    is lost for good: the full commands with the conditions their playbooks state, replace_node first,
    remove_dead_node last. A node by its name and address ("n4 (10.0.0.4, r1) is DN, ..."): that address; one no
    host is known by ("10.0.0.4 (r1) is DN, ..."): its name is the address.
    e.g. (["n4 (10.0.0.4, r1) is DN, seen from n1"], "prod", {}) -> ["IF n4 IS LOST FOR GOOD", "replace it:
    NEW_NODE (a blank host) in prod, n4 out of the inventory", ..., "  ansible-playbook
    community.cassandra.remove_dead_node -e cassandra_target_nodes=10.0.0.4"]."""
    # (here, not at the top: the module_utils unit tests import this module without the controller's Display)
    from ansible_collections.community.cassandra.plugins.filter.cassandra_output import cassandra_command
    lines = []
    down = [str(p) for p in problems or [] if _DOWN.search(str(p))]
    # each node once (one view DN, the other DL: two problems), ignoring case, as the way out's _down
    # (cluster_health.yml: | unique) names them
    for name in out.unique_ignoring_case([re.sub(r" \(.*$", "", p) for p in down]):
        p = next(p for p in down if re.sub(r" \(.*$", "", p) == name)
        found = re.findall(r"^\S+ \(([^,)]+),", p)
        address = found[0] if found else name
        lines += ["IF %s IS LOST FOR GOOD" % name,
                  "replace it: NEW_NODE (a blank host) in %s, %s out of the inventory" % (group, name),
                  "(a seed: out of cassandra_seeds first, with change_seeds)",
                  "  " + cassandra_command("replace_node", extra=["-e cassandra_target_nodes=NEW_NODE",
                                                                  "-e cassandra_replace_address=" + address],
                                           **(command_args or {})),
                  "last resort, no replacement: %s out of the inventory first; the other replicas rebuild its data"
                  " (removenode)" % name,
                  "  " + cassandra_command("remove_dead_node", extra=["-e cassandra_target_nodes=" + address],
                                           **(command_args or {}))]
    return lines


class FilterModule(object):
    def filters(self):
        return {"cassandra_health_sentences": cassandra_health_sentences,
                "cassandra_health_lost_lines": cassandra_health_lost_lines,
                "cassandra_health_findings": cassandra_health_findings,
                "cassandra_health_waiting": cassandra_health_waiting,
                "cassandra_health_wait_line": cassandra_health_wait_line,
                "cassandra_health_report": cassandra_health_report,
                "cassandra_leaving_state": cassandra_leaving_state,
                "cassandra_removal_state": cassandra_removal_state,
                "cassandra_removal_force_target": cassandra_removal_force_target}

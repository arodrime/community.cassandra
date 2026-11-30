# Copyright: Contributors to the community.cassandra collection
# GNU General Public License v3.0+ (see COPYING or https://www.gnu.org/licenses/gpl-3.0.txt)
"""What apply_config finds besides the config files (plugin_utils cassandra_apply_config_coverage: the
categories).

cassandra_apply_config_version: the inventory's version and the one a node runs -> the change, if any, and its
    category (an upgrade: a procedure of its own; older: refused).
cassandra_apply_config_ring: the nodes of the run, the hosts marked absent, the ring -> the hosts topology has to add
    or remove (a procedure of its own), the ring's nodes the inventory does not have (said).
cassandra_apply_config_token: a joined node's inventory token, its cassandra.yaml one and the ring's -> why it is
    refused ('' when it is not).
cassandra_apply_config_unit: what the running Cassandra got from its unit and what the role's unit gives -> the
    differences (a restart for them).
cassandra_apply_config_stops: the nodes' stops -> the lines of the refusal (why, then the commands).
cassandra_described_versions: nodetool describecluster's output -> {address: version}.
cassandra_package_state: the read of a node's Cassandra package -> the version installed, or the package left half done.
cassandra_package_unfinished, cassandra_package_unfinished_refusal: a package left half done -> why, its way out; the
    refusal of the nodes a run restarts or starts with one (apply_config, rolling_restart, update_java, upgrade).
"""

from __future__ import absolute_import, division, print_function
__metaclass__ = type

import re

from ansible.module_utils.parsing.convert_bool import boolean
from ansible_collections.community.cassandra.plugins.filter.cassandra_import import cassandra_unit_environment
from ansible_collections.community.cassandra.plugins.plugin_utils import cassandra_output as output
from ansible_collections.community.cassandra.plugins.plugin_utils.cassandra_secrets import MASK
from ansible_collections.community.cassandra.plugins.plugin_utils import cassandra_patch_notes as patch_notes
from ansible_collections.community.cassandra.plugins.plugin_utils.cassandra_apply_config_coverage import (
    PROCEDURE, RESTART)

# The category of a version change, by its kind: a newer release of the same series is a package and a restart (B:
# in the node's one restart, plugin_utils cassandra_patch_notes says what it refuses to start with); a new series is
# an upgrade (sstables, phases: C); an older release a procedure too (Cassandra does not go back by itself: C)
VERSION_CATEGORY = {"series": PROCEDURE, "release": RESTART, "older": PROCEDURE}


def cassandra_apply_config_version(series, package_version, running, settings=None, allow_unknown=False, installed="",
                                   unfinished=""):
    """The inventory's series (cassandra_version, '50x'), its version (cassandra_package_version, '' for any of the
    series) and the version the node runs ('' unknown: nothing said) -> {} when it is the same, else {kind: series
    (another series), release (a newer release of the series), older (below the one it runs), category
    (VERSION_CATEGORY), running, wanted}; a release also has refused (why the new release would not start with the
    node's settings: cassandra_patch_notes.refusals, settings as it takes them), unknown (newer than the notes know,
    and not allow_unknown: -e cassandra_allow_unknown_patch=true) and notes (the releases crossed).
    e.g. ("50x", "", "4.1.5") -> {kind: "series", category: "C", running: "4.1.5", wanted: "5.0"};
    ("41x", "4.1.12", "4.1.11") -> {kind: "release", category: "B", running: "4.1.11", wanted: "4.1.12", refused: [],
    unknown: False, notes: []}.
    installed: the version of the node's package ('' not read): a release also has installed (that one, else running:
    the release kept until its restart window, which has nothing to install when it is the wanted one); a package
    newer than the wanted release (updated by other means since Cassandra started) is refused, before any change.
    unfinished: what was read of a package left half done ("" none): rpm -q's lines of two packages ("installed 5.0.8,
    installed 5.0.9"), or dpkg's state and version ("half-configured 5.0.9"): a release has it (unfinished), refused
    before any change (its update would start from a package state nobody chose)."""
    now = patch_notes.numbers(running, partial=True)
    if not now:
        return {}
    want = patch_notes.numbers(package_version, partial=True)
    m = re.match(r"^(\d)(\d)x$", str(series or ""))
    wanted_series = (int(m.group(1)), int(m.group(2))) if m else None
    shown = str(package_version).strip() if want else ("%d.%d" % wanted_series if wanted_series else str(series))
    if want and wanted_series and want[:2] != wanted_series:  # (a release of another series than cassandra_version's)
        shown = "%s (cassandra_version %s)" % (shown, series)
    # an older series, whatever the release asked: Cassandra does not go back to it either
    older_series = bool(wanted_series and wanted_series < now[:2])
    kind = ""
    if want and want < now or older_series:
        kind = "older"
    elif wanted_series and wanted_series != now[:2]:
        kind = "series"
    elif want and want != now:
        kind = "release"
    if not kind:
        return {}
    out = {"kind": kind, "category": VERSION_CATEGORY[kind], "running": str(running).strip(), "wanted": shown}
    if older_series:  # (the way back names the series it runs too)
        out["series"] = "%d%dx" % now[:2]
    if kind == "release":
        on_disk = patch_notes.numbers(installed)
        out.update(refused=patch_notes.refusals(series, shown, settings or {}),
                   unknown=not patch_notes.known(series, shown) and not boolean(allow_unknown, strict=False),
                   notes=patch_notes.notes(series, running, shown),
                   installed="%d.%d.%d" % on_disk if on_disk else out["running"])
        if unfinished:  # (refused: said with its way out, cassandra_package_unfinished)
            out["unfinished"] = str(unfinished)
        if on_disk and on_disk > want:
            out["refused"] = out["refused"] + [
                "its package is Cassandra %s, newer than the inventory's %s: this run does not go back to an older"
                " package. Set cassandra_package_version to %s (its restart then runs it),"
                " or install %s by hand" % (out["installed"], shown, out["installed"], shown)]
    return out


# dpkg's states of a package whose files are in place and configured (a trigger owed to another package aside): a
# usable install; those of a dpkg run interrupted (unpacked, or configured in part): left half done
_DPKG_USABLE = ("installed", "triggers-pending", "triggers-awaited")
_DPKG_UNFINISHED = ("half-installed", "unpacked", "half-configured")
# what cassandra_install writes around a dpkg run: the package's scripts do not start or restart Cassandra
# the config files Ansible wrote kept without a question (as the apt module that cassandra_install runs does)
APT_CONFOLD = "-o Dpkg::Options::=--force-confdef -o Dpkg::Options::=--force-confold"
POLICY_RC_D = ["printf '#!/bin/sh\\nexit 101\\n' > /usr/sbin/policy-rc.d", "chmod 755 /usr/sbin/policy-rc.d"]


def cassandra_package_state(lines):
    """The read of a node's Cassandra package, a line per package (rpm -q --qf 'installed %{VERSION}\\n' cassandra:
    "installed 5.0.8"; dpkg-query -f '${db:Status-Status} ${Version}' cassandra: "half-configured 5.0.9") ->
    {installed: its version ('' none, or not fully installed), unfinished: what was read of a package left half done
    (two rpm packages: "installed 5.0.8, installed 5.0.9"; "half-configured 5.0.9"), else ''}. A dpkg package with a
    trigger pending (triggers-pending, triggers-awaited) is installed."""
    lines = [str(x).strip() for x in lines or [] if str(x).strip()]
    if len(lines) > 1:
        return {"installed": "", "unfinished": ", ".join(lines)}
    words = lines[0].split() if lines else []
    if len(words) == 2 and words[0] in _DPKG_USABLE:
        return {"installed": words[1], "unfinished": ""}
    if len(words) == 2 and words[0] in _DPKG_UNFINISHED:
        return {"installed": "", "unfinished": lines[0]}
    return {"installed": "", "unfinished": ""}


def cassandra_package_unfinished(unfinished, node=""):
    """A package left half done (cassandra_package_state's unfinished; '' none) on node -> {why: what was read, way_out:
    [what to do on node, then each command on a line of its own (4 spaces in)]}, {} for none. The Debian package's
    scripts start or restart Cassandra: the commands keep them from it, as cassandra_install does (policy-rc.d); a
    held package is reinstalled all the same, at the version dpkg has."""
    parts = [p for p in str(unfinished or "").split(", ") if p]
    if not parts:
        return {}
    on = "on %s, " % node if node else ""
    if len(parts) > 1:  # (rpm -q: "installed X" per package)
        return {"why": "rpm -q cassandra lists %d packages (%s): a transaction left half done"
                       % (len(parts), ", ".join(x.split(" ")[-1] for x in parts)),
                "way_out": [on + "remove the older package by hand, then check the files of the one left:",
                            "    dnf remove --duplicates cassandra", "    rpm -V cassandra",
                            # (a line of its own: never cut between the command's words)
                            "(yum: package-cleanup --cleandupes in place of the dnf command)"]}
    state, version = (parts[0].split(" ", 1) + [""])[:2]
    guard = ", with a policy-rc.d keeping its scripts from starting Cassandra (as cassandra_install does; one there already:" \
            " keep it, leave out the first two commands and the last):"
    if state == "half-installed":  # (dpkg: an unpack interrupted)
        why, do, command = "its unpack was interrupted", "reinstall it by hand", \
            "apt-get install --reinstall --allow-change-held-packages %s cassandra=%s" % (APT_CONFOLD, version)
    else:
        why, do, command = "its configuration was not finished", "finish it by hand", "dpkg --force-confdef --force-confold --configure -a"
    return {"why": "its Cassandra package is %s (dpkg): %s" % (parts[0], why),
            "way_out": [on + do + guard] + ["    " + x for x in POLICY_RC_D + [command, "rm /usr/sbin/policy-rc.d"]]}


def cassandra_package_unfinished_refusal(nodes):
    """nodes: [{name, unfinished: cassandra_package_state's, what: what the run does to it (restart, start)}] -> the
    lines of the refusal before any change (each node's fact, then each one's way out, then the run again: the same
    command, a resume's too), [] when no package is left half done."""
    lines, ways = [], []
    for n in nodes or []:
        found = cassandra_package_unfinished(n.get("unfinished"), n.get("name", ""))
        if found:
            lines.append("%s: %s; its %s would run Cassandra from that state."
                         % (n.get("name", ""), found["why"], n.get("what") or "restart"))
            ways += found["way_out"]
    return lines + ways + ["then run the same command again."] if lines else []


def cassandra_described_versions(text):
    """nodetool describecluster's output -> {address: version} from its "Database versions:" section
    ("    4.1.5: [10.0.0.1:7000, 10.0.0.2:7000]"); {} when it has none (an older nodetool)."""
    section = (str(text or "") + "\n").split("Database versions:", 1)
    out = {}
    if len(section) < 2:
        return out
    for line in section[1].split("\n\n")[0].splitlines():
        m = re.match(r"^\s*([0-9][^:\s]*):\s*\[(.*)\]\s*$", line)
        if not m:
            continue
        for node in m.group(2).split(","):
            node = node.strip()  # (an address with its port: "10.0.0.1:7000", "[2001:db8::1]:7000")
            address = node.rsplit(":", 1)[0] if node.count(":") == 1 or node.startswith("[") else node
            address = address.strip("[]")
            if address:
                out[address] = m.group(1)
    return out


# an address (IPv4, IPv6), not a name
_ADDRESS = re.compile(r"^(\d{1,3}(\.\d{1,3}){3}|[0-9A-Fa-f:]*:[0-9A-Fa-f:.]*)$")


def cassandra_apply_config_ring(nodes, absent, known, ring):
    """nodes: the nodes of the run [{name, address}] (address: the one the ring shows); absent: the hosts marked
    cassandra_node_state: absent [{name, addresses}] (any address it may have); known: each host of the
    inventory's cluster, its addresses and names ([[...]]); ring: cassandra_status' cluster_status (none: no node
    running, nothing judged) -> {add: the nodes not in the ring, remove: the hosts marked absent still in it,
    unknown: the ring's addresses no host has, none when there are no more than the hosts with no address (left
    out by --limit, reached by name: they may be theirs)}. Adding or removing a node is topology's (a procedure of
    its own); a ring node the inventory lacks is said, as topology says it (it refuses only when it has steps to
    do)."""
    if not ring:
        return {"add": [], "remove": [], "unknown": []}
    addresses = set()
    for info in ring.values():
        addresses.update(str(n.get("address")) for n in (info or {}).get("nodes") or [])
    add = [str(n["name"]) for n in nodes or [] if str(n.get("address") or "") not in addresses]
    remove = [str(h["name"]) for h in absent or [] if set(str(a) for a in h.get("addresses") or []) & addresses]
    gone = [list(h.get("addresses") or []) for h in absent or []]
    unread = sum(1 for host in known or [] if host not in gone and not any(_ADDRESS.match(str(a)) for a in host))
    known = set(str(a) for host in known or [] for a in host)
    unknown = sorted(a for a in addresses if a not in known)
    return {"add": add, "remove": remove, "unknown": unknown if len(unknown) > unread else []}


def _tokens(value):
    return sorted(t.strip() for t in str(value or "").split(",") if t.strip())


def cassandra_apply_config_token(inventory, live, owned):
    """A joined node: its cassandra_initial_token in the inventory, the one of its cassandra.yaml, the tokens it owns
    in the ring ([]: not in it; None: the ring read and failed) -> '' when apply_config may write it, else why it is
    refused. Cassandra reads
    initial_token at a node's first start only: writing the tokens it owns (after move_node) or nothing new is fine;
    another token would be a wrong record, and moving a node is move_node's."""
    want = _tokens(inventory)
    if not want or want == _tokens(live):
        return ""
    if owned is None:  # the ring read and failed: not known to be the token it owns
        now = ",".join(_tokens(live))
        return ("cassandra_initial_token %s is not the one of its cassandra.yaml (%s), and the ring's tokens could not be"
                " read to tell whether it owns it: Cassandra reads initial_token at a node's first start only. Run"
                " again once nodetool ring answers, or set cassandra_initial_token to %s"
                % (",".join(want), now or "none", now or "''"))
    if not owned or want == _tokens(",".join(owned)):
        return ""
    shown = ", ".join(owned) if len(owned) <= 3 else "%d tokens" % len(owned)
    return ("cassandra_initial_token %s is not the token it owns in the ring (%s): Cassandra reads initial_token at a"
            " node's first start only. To move it: move_node; else set cassandra_initial_token to its token, or remove"
            " it" % (",".join(want), shown))


_LIMITS = {"nofile": "Max open files", "nproc": "Max processes", "memlock": "Max locked memory",
           "as": "Max address space"}
_UNITS = {"K": 1, "M": 2, "G": 3, "T": 4, "P": 5, "E": 6}


def _limit(value, in_bytes):
    """A limit as systemd takes it (infinity, 65536, 64K, '1024:2048') or /proc/<pid>/limits shows it (unlimited)
    -> (soft, hard) comparable: 'unlimited' or an integer."""
    def one(v):
        v = str(v).strip()
        if v.lower() in ("infinity", "unlimited"):
            return "unlimited"
        m = re.match(r"^(\d+)([KMGTPE])?$", v, re.I)
        if not m:
            return v
        return int(m.group(1)) * (1024 ** _UNITS[m.group(2).upper()] if m.group(2) and in_bytes else 1)
    parts = str(value).split(":", 1)
    return (one(parts[0]), one(parts[-1]))


def _proc_limits(text):
    """/proc/<pid>/limits -> {name: (soft, hard)} of the limits the unit sets."""
    out = {}
    for key, label in _LIMITS.items():
        m = re.search(r"(?m)^%s\s+(\S+)\s+(\S+)" % re.escape(label), str(text or ""))
        if m:
            out[key] = ("unlimited" if m.group(1) == "unlimited" else int(m.group(1)) if m.group(1).isdigit() else m.group(1),
                        "unlimited" if m.group(2) == "unlimited" else int(m.group(2)) if m.group(2).isdigit() else m.group(2))
    return out


# what bin/cassandra (and cassandra.in.sh) set or extend before the JVM starts: compared as the unit has them
REWRITTEN = ("JVM_OPTS", "CLASSPATH", "CASSANDRA_CONF", "CASSANDRA_HOME")


def _unit_newer(running):
    """True when the newest of the unit file and its drop-ins (unit_mtime, seconds) is later than the JVM's start."""
    try:
        return float(running.get("unit_mtime")) > float(running.get("start"))
    except (TypeError, ValueError):
        return False


def _lower(value, cap):
    """The lower of a limit and the cap over it ('unlimited' above any number)."""
    if cap == "unlimited" or not isinstance(cap, int):
        return value
    return cap if value == "unlimited" or (isinstance(value, int) and value > cap) else value


def cassandra_apply_config_unit(running, wanted):
    """What the running Cassandra got from its unit and what the role's unit gives at its next start -> [{item,
    before, after}] of what differs (empty: the unit changes nothing for it, whatever its file says).
    running: {user, group, limits: /proc/<pid>/limits, environment: systemctl show -p Environment --value, environ:
    /proc/<pid>/environ (NUL-separated: the values the JVM runs with, but REWRITTEN's; used only when unit_mtime, the
    newest mtime of the unit file and its drop-ins, is later than start, the JVM's start), ceiling:
    /proc/1/limits in a container, the most its systemd may give (a limit above it compared at it)} (read on the
    node; none read: nothing compared); wanted: {user, group, limits: {nofile, nproc, memlock, as} (none: the
    unit sets none, the package's init script), environment: {name: value}}. The environment compared is the unit's
    (what the unit sets), not all of the JVM's (bin/cassandra adds its own)."""
    running, wanted = dict(running or {}), dict(wanted or {})
    if not running:
        return []
    changes = []
    for key in ("user", "group"):
        have, want = str(running.get(key) or ""), str(wanted.get(key) or "")
        if have and want and have != want:
            changes.append({"item": "unit " + ("User" if key == "user" else "Group"), "before": have, "after": want})
    limits = _proc_limits(running.get("limits"))
    ceiling = _proc_limits(running.get("ceiling"))  # (what systemd itself may give: a container's cap)
    for key, value in sorted((wanted.get("limits") or {}).items()):
        if key in limits and value not in (None, ""):
            want = _limit(value, key in ("memlock", "as"))
            capped = tuple(_lower(w, ceiling[key][1]) for w in want) if key in ceiling else want
            if limits[key] not in (want, capped):  # (a privileged container's systemd raises past its own cap)
                shown = "%s" % limits[key][0] if limits[key][0] == limits[key][1] else "%s:%s" % limits[key]
                cap = " (%s: the host's cap)" % ceiling[key][1] if capped != want else ""
                changes.append({"item": "unit Limit%s" % key.upper(), "before": shown, "after": str(value) + cap})
    have = cassandra_unit_environment(running.get("environment") or "")
    want = dict((str(k), str(v)) for k, v in (wanted.get("environment") or {}).items())
    if running.get("environ") and _unit_newer(running):
        # the JVM's own, only when its unit file or a drop-in was written after its start (a unit reloaded since is
        # not what it runs); else the unit's: the scripts give some names a value of their own (cassandra-env.sh's
        # JMX_PORT, bin/cassandra's LD_PRELOAD), which the JVM's environment keeps whatever the unit says
        jvm = dict(e.split("=", 1) for e in str(running["environ"]).split("\0") if "=" in e)
        for name in set(have) | set(want):
            if name not in REWRITTEN:
                if name in jvm:
                    have[name] = jvm[name]
                else:
                    have.pop(name, None)
    for name in sorted(set(have) | set(want)):
        if have.get(name) != want.get(name):
            changes.append(dict({"item": "unit Environment %s" % name}, **_env_shown(name, have.get(name), want.get(name))))
    return changes


def _env_shown(name, before, after):
    """A unit Environment variable's two values (None: absent) as the plan and the run report show them: a secret
    masked (its name, or one inside its value: JVM_EXTRA_OPTS=-D...Password=), two secrets that differ said so."""
    shown = dict((side, "absent" if value is None else output.shown(name, value))
                 for side, value in (("before", before), ("after", after)))
    if shown["before"] == shown["after"] == MASK:
        shown["after"] = MASK + " (another)"
    return shown


def cassandra_apply_config_stops(nodes, ring=None, commands=None):
    """nodes: [{name, series, version: cassandra_apply_config_version's, token: cassandra_apply_config_token's}]; ring:
    cassandra_apply_config_ring's; commands: {upgrade, topology_check, topology} (the full command lines) -> the
    lines of the refusal (one fact per line, then the commands, each on a line of its own), [] when nothing stops
    the run. A procedure (C) gives the command to run; an impossible change (D) says why."""
    commands = commands or {}
    lines = []
    by_change = {}
    for n in nodes or []:
        v = n.get("version") or {}
        if v.get("kind"):
            by_change.setdefault((v["kind"], v.get("running"), v.get("wanted")), []).append(n)
    upgrade = unknown = False
    package_ways = []
    for (kind, running, wanted), group in sorted(by_change.items(), key=lambda x: x[0]):
        names = ", ".join(str(n["name"]) for n in group)
        v = group[0]["version"]
        if kind == "older":
            back = "cassandra_package_version to %s, the release it runs" % running
            if v.get("series"):
                back = "cassandra_version to %s and cassandra_package_version to %s, the series and release it runs" \
                    % (v["series"], running)
            lines.append("%s: runs Cassandra %s, the inventory asks for %s: Cassandra does not go back to an older"
                         " release by itself (what the newer one wrote may not be read). Set %s."
                         % (names, running, wanted, back))
        elif kind == "series":
            lines.append("%s: runs Cassandra %s, the inventory asks for %s: another series is an upgrade, a procedure"
                         " of its own (one node at a time, its own checks)." % (names, running, wanted))
            upgrade = True
        else:
            for why in sorted(set(w for n in group for w in n["version"].get("refused") or [])):
                # (the nodes that have it: a node's own package state is not its group's)
                who = ", ".join(str(n["name"]) for n in group if why in (n["version"].get("refused") or []))
                lines.append("%s: %s (now %s)." % (who, why, running))
            for n in group:  # (a node's own package state, its own way out)
                found = cassandra_package_unfinished(n["version"].get("unfinished"), str(n["name"]))
                if found:
                    lines.append("%s: %s; its update would start from it (now %s)." % (n["name"], found["why"], running))
                    package_ways += found["way_out"]
            if v.get("unknown"):
                lines.append("%s: Cassandra %s is newer than the releases the collection's notes cover (up to %s): read"
                             " its NEWS.txt (what it refuses to start with, the defaults it changes)."
                             % (names, wanted, patch_notes.KNOWN.get(group[0].get("series"), "?")))
                unknown = True
    ring = ring or {}
    if ring.get("add"):
        lines.append("%s: in the inventory, not in the ring: adding a node is topology's (it bootstraps it)."
                     % ", ".join(ring["add"]))
    if ring.get("remove"):
        lines.append("%s: marked cassandra_node_state: absent, still in the ring: removing a node is topology's (it"
                     " decommissions it)." % ", ".join(ring["remove"]))
    for n in nodes or []:
        if n.get("token"):
            lines.append("%s: %s." % (n["name"], n["token"]))
    if not lines:
        return []
    ways = list(package_ways)
    if upgrade and commands.get("upgrade"):
        ways += ["the upgrade, its first phase (it changes nothing):", "    " + commands["upgrade"]]
    if unknown:
        ways += ["once read, to go on with that release:", "    -e cassandra_allow_unknown_patch=true"]
    if (ring.get("add") or ring.get("remove")) and commands.get("topology"):
        ways += ["the nodes to add or remove, the plan (changing nothing), then the run:",
                 "    " + commands.get("topology_check", ""), "    " + commands["topology"]]
    return lines + ways + ["then run apply_config again."]


class FilterModule(object):
    def filters(self):
        return {
            "cassandra_apply_config_version": cassandra_apply_config_version,
            "cassandra_described_versions": cassandra_described_versions,
            "cassandra_apply_config_ring": cassandra_apply_config_ring,
            "cassandra_apply_config_token": cassandra_apply_config_token,
            "cassandra_apply_config_unit": cassandra_apply_config_unit,
            "cassandra_apply_config_stops": cassandra_apply_config_stops,
            "cassandra_package_state": cassandra_package_state,
            "cassandra_package_unfinished": cassandra_package_unfinished,
            "cassandra_package_unfinished_refusal": cassandra_package_unfinished_refusal,
        }

# Copyright: Contributors to the community.cassandra collection
# GNU General Public License v3.0+ (see COPYING or https://www.gnu.org/licenses/gpl-3.0.txt)
"""drift's WORTH A LOOK: what works but deserves a look, each finding with its nodes, why and what to do.

The findings: the settings cassandra_suspicious finds in the inventory (health_check's SETTINGS TO REVIEW too: a
heap too small, no authentication on a reachable address, a JVM option set twice...), and what the nodes run beside
their settings, read on them as import_cluster reads it (playbooks/templates/import_os_tuning.sh.j2, cassandra_os):
transparent huge pages on, a large read-ahead on the data SSDs (set by tuned or not), a unit's Restart= other than
the inventory's cassandra_service_restart, Medusa installed and not set up. Each with its id: a node keeps it on
purpose with that id in cassandra_settings_kept_on_purpose. And a log dir of logback.xml the account Cassandra runs
as cannot write in, found by apply_config's compare (no id: apply_config refuses it).

The section, in the change format's style (plugin_utils/cassandra_changes.py), one fact per line, the nodes in the
short form of the screens' node lists:

    WORTH A LOOK  prod  2 findings

      heap 512M (cassandra_heap_size)
        nodes:   all (3 nodes)
        why:     too small, Cassandra needs 2G to 31G (under 32G)
        to do:   set cassandra_heap_size, then apply_config (nodes added later get
                 it too)
        id:      heap_size

      transparent huge pages enabled always
        nodes:   n1, n3 (2 nodes)
        why:     Cassandra wants them off (never), as cassandra_linux sets them
        to do:   the inventory gives cassandra_linux_thp_enabled: never: the next
                 apply_config sets it
        id:      thp

      to keep a finding as it is: add its id to cassandra_settings_kept_on_purpose
"""

from __future__ import absolute_import, division, print_function
__metaclass__ = type

import re
import textwrap
from collections import namedtuple

from ansible_collections.community.cassandra.plugins.filter.cassandra_import_nodes import RESTART_DOES
from ansible_collections.community.cassandra.plugins.filter.cassandra_log_dirs import (
    FILES, log_dir_commands, log_dir_lost, log_dir_what)
from ansible_collections.community.cassandra.plugins.filter.cassandra_os import cassandra_os_import
from ansible_collections.community.cassandra.plugins.filter.cassandra_suspicious import KEPT, kept_ids as _kept, suspicious
from ansible_collections.community.cassandra.plugins.plugin_utils.cassandra_roles import role_file

# a finding: what (the setting and its value), its nodes, why it matters and what to do (a fact each), the id that
# keeps it on purpose ('' : none)
Finding = namedtuple("Finding", "what nodes why todo id")

# --- what the nodes run beside their settings (the lines of cassandra_os_import) ---------------------------------

# the lines drift's read adds to the OS script's records: key=value
_READ_KEYS = re.compile(r"^(unit_restart|medusa_bin|medusa_ini)=(.*)$")


def node_read(name, lines, facts=None):
    """What drift's read printed on a node (the OS script's records, then unit_restart=, medusa_bin=, medusa_ini=),
    its facts (a container: its THP the host's) -> {name, os: cassandra_os_import's, unit: {restart}, medusa:
    {install, ini}} (os_findings' node)."""
    found = dict(m.groups() for m in map(_READ_KEYS.match, lines or []) if m)
    records = [line for line in lines or [] if not _READ_KEYS.match(line)]
    return {"name": name, "os": cassandra_os_import("\n".join(records), {"facts": facts or {}}),
            "unit": {"restart": found.get("unit_restart", "")},
            "medusa": {"install": bool(found.get("medusa_bin")), "ini": found.get("medusa_ini") == "yes"}}


_THP_ON = re.compile(r"^THP now: enabled (always|madvise)\b")
_THP_BY = re.compile(r"^THP set by (.+) \(not executable\)$")
_READAHEAD = re.compile(r"^(?:device|disk) .*, SSD\): read_ahead_kb (\d+)")  # (a label may hold parentheses)
_TUNED_DISK = re.compile(r"^tuned (\S+) \[disk\]: readahead=>?(\d+)")
_TUNED_PROFILE = re.compile(r"^tuned: profile (\S+)")
READAHEAD_MOST = 64  # KB: more on a data SSD is said (cassandra_linux writes 4)


def restart_finding(n):
    """A node whose unit's Restart= is not the one the inventory gives cassandra_service_restart -> (finding, why,
    what to do); None when they are the same, or the unit was not read."""
    restart = str((n.get("unit") or {}).get("restart") or "")
    default = role_file("cassandra_service").get("cassandra_service_restart", "no")
    ours = str((n.get("vars") or {}).get("cassandra_service_restart", default))
    if not restart or restart == ours:
        return None
    does = ["Restart=%s: %s" % (v, RESTART_DOES.get(v, "see systemd.service(5)")) for v in (restart, ours)]
    kept = not _bool((n.get("vars") or {}).get("cassandra_service_unit_manage"))
    return ("Restart=%s in Cassandra's systemd unit, cassandra_service_restart: %s in the inventory" % (restart, ours),
            ["systemd, not Ansible, restarts Cassandra, by the unit's Restart="] + does,
            ["this node keeps its own unit (cassandra_service_unit_manage: false): cassandra_service_restart does not"
             " change it" if kept else "the next run of cassandra_service writes Restart=%s in the unit" % ours])


def _bool(value, default=True):
    """A boolean variable as the roles read it (| bool), default when not set."""
    return default if value is None else str(value).strip().lower() in ("true", "yes", "1", "on")


def _thp_todo(n, thp):
    """What to do about THP on (thp: what the node has): Ansible leaves it (cassandra_linux_manage: false), else what
    the inventory gives (the same as the node: kept; another: the next apply_config sets it)."""
    node_vars = n.get("vars") or {}
    if not _bool(node_vars.get("cassandra_linux_manage")):
        return ["Ansible leaves the OS settings of these nodes (cassandra_linux_manage: false): change it on them by"
                " hand, or set cassandra_linux_manage: true and cassandra_linux_thp_enabled: never, then apply_config"]
    wanted = str(node_vars.get("cassandra_linux_thp_enabled", role_file("cassandra_linux")["cassandra_linux_thp_enabled"]))
    if wanted == "kernel":
        return ["the inventory leaves it to the kernel (cassandra_linux_thp_enabled: kernel)",
                "to change it: cassandra_linux_thp_enabled: never, then apply_config"]
    if wanted == thp:
        return ["the inventory keeps it as these nodes have it (cassandra_linux_thp_enabled: %s)" % thp,
                "to change it: cassandra_linux_thp_enabled: never, then apply_config"]
    return ["the inventory gives cassandra_linux_thp_enabled: %s: the next apply_config sets it" % wanted] + (
        [] if wanted == "never" else ["to turn them off: cassandra_linux_thp_enabled: never"])


def _readahead_todo(n, ahead):
    """What to do about a large read-ahead (ahead: the node's, KB): Ansible leaves it (the OS or the disks not
    managed, cassandra_data_readahead_kb: kernel), else what the inventory gives (the same: kept; another: set by the
    next apply_config)."""
    node_vars = n.get("vars") or {}
    if not _bool(node_vars.get("cassandra_linux_manage")):
        return ["Ansible leaves the OS settings of these nodes (cassandra_linux_manage: false): change it on them by"
                " hand, or set cassandra_linux_manage: true, then apply_config"]
    if not _bool(node_vars.get("cassandra_data_disk_tuning")):
        return ["Ansible leaves the data disks of these nodes (cassandra_data_disk_tuning: false)",
                "to change it: cassandra_data_disk_tuning: true and cassandra_data_readahead_kb: 4, then apply_config"]
    wanted = str(node_vars.get("cassandra_data_readahead_kb", role_file("cassandra_linux")["cassandra_data_readahead_kb"]))
    if wanted == "kernel":
        return ["the inventory leaves it to the kernel (cassandra_data_readahead_kb: kernel)",
                "to change it: cassandra_data_readahead_kb: 4, then apply_config"]
    if [str(a) for a in ahead] == [wanted]:
        return ["the inventory keeps it as these nodes have it (cassandra_data_readahead_kb: %s)" % wanted,
                "to change it: cassandra_data_readahead_kb: 4, then apply_config"]
    return ["the inventory gives cassandra_data_readahead_kb: %s: the next apply_config sets it" % wanted] + (
        [] if not wanted.isdigit() or int(wanted) <= READAHEAD_MOST else ["to change it: cassandra_data_readahead_kb: 4"])


def os_findings(nodes):
    """nodes: [{name, os: {lines}, vars: {the inventory's variables}, unit: {restart}, medusa: {install, ini}}] ->
    [(id, finding, [nodes], [why], [what to do])], the same finding on several nodes once: transparent huge pages
    on, a large read-ahead on the data SSDs, a unit's Restart= other than the inventory's, Medusa installed and not
    set up. What to do compares what the node has with what the inventory gives it."""
    found = {}

    def add(row, text, why, todo, name):
        found.setdefault((row, text, tuple(why), tuple(todo)), []).append(name)

    for n in nodes:
        lines = (n.get("os") or {}).get("lines") or []
        thp = next((m.group(1) for m in map(_THP_ON.match, lines) if m), "")
        if thp:
            script = next((m.group(1) for m in map(_THP_BY.match, lines) if m), "")
            add("thp", "transparent huge pages enabled %s%s" % (
                thp, ", set by %s, which is not executable" % script if script else ""),
                ["Cassandra wants them off (never), as cassandra_linux sets them"], _thp_todo(n, thp), n["name"])
        ahead = sorted(set(int(m.group(1)) for m in map(_READAHEAD.match, lines) if m and int(m.group(1)) > READAHEAD_MOST))
        if ahead:
            tuned = next((m for m in map(_TUNED_DISK.match, lines) if m), None)
            profile = next((m.group(1) for m in map(_TUNED_PROFILE.match, lines) if m), "")
            add("data_readahead", "read-ahead %s KB on the data SSDs (cassandra_linux: 4)%s" % (
                "/".join(str(a) for a in ahead),
                ", and tuned (profile %s) sets readahead=>%s at each start" % (profile, tuned.group(2))
                if tuned and profile else ""),
                ["a large read-ahead fills the page cache with data no read asked for"],
                (["tuned sets it again at each start: give tuned a profile of your own without it"] if tuned else [])
                + _readahead_todo(n, ahead), n["name"])
        restart = restart_finding(n)
        if restart:
            add("unit_restart", restart[0], restart[1], restart[2], n["name"])
        medusa = n.get("medusa") or {}
        if medusa.get("install") and not medusa.get("ini"):
            add("medusa_not_set_up", "Medusa installed, no /etc/medusa/medusa.ini",
                ["it is not set up there"],
                ["nothing to do if the backups are made another way",
                 "to set it up: cassandra_medusa (cassandra_medusa_enabled: true)"], n["name"])
    return [(row, text, members, list(why), list(todo)) for (row, text, why, todo), members in found.items()]


def log_dir_findings(logs, values=None):
    """logs: {node: the log dirs its account cannot write in (cassandra_log_dirs_unwritable's, noted by apply_config's
    compare, with that account)}; values: {node: its inventory variables} (the account when a note has none:
    cassandra_service_user, else cassandra_user) -> [Finding], the same dir and account on several nodes once."""
    defaults = role_file("cassandra_config")
    found, order = {}, []
    for name, entries in (logs or {}).items():
        mine = (values or {}).get(name) or {}
        for entry in entries or []:
            user = str(entry.get("user") or mine.get("cassandra_service_user",
                                                     mine.get("cassandra_user", defaults["cassandra_user"])))
            group = str(entry.get("group") or mine.get("cassandra_service_group",
                                                       mine.get("cassandra_group", defaults["cassandra_group"])))
            key = (entry["variable"], entry["path"], bool(entry["exists"]), entry["tried"], user, group,
                   bool(entry.get("dir", True)))
            if key not in found:
                order.append(key)
            found.setdefault(key, []).append(name)
    out = []
    for key in order:
        entry = {"variable": key[0], "path": key[1], "exists": key[2], "tried": key[3], "dir": key[6]}
        user, group = key[4], key[5]
        # (the commands within the room of a "to do:" line, which they are never wrapped in: lines())
        commands = log_dir_commands([entry], user, group, width=TODO_ROOM)
        set_it = "set %s to a dir %s can write in" % (entry["variable"], user)
        out.append(Finding(
            log_dir_what(entry, user), found[key], [log_dir_lost([entry])],
            (["make it a dir of %s on these nodes:" % user] + commands + ["or " + set_it] if commands else [set_it])
            + ["a running Cassandra whose logback.xml stays as it is writes %s there only after its next restart"
               % FILES[entry["variable"]],
               "until the dir is fixed, apply_config refuses a run that changes logback.xml"], ""))
    return out


# --- the settings (cassandra_suspicious) -------------------------------------------------------------------------

# a finding's fix made in the inventory, which apply_config writes to the nodes
_BY_APPLY_CONFIG = re.compile(r"^(set |remove cassandra_|remove it from cassandra_jvm|lower cassandra_|change -Xmx in"
                              r" cassandra_jvm)")


def _split(text):
    """A finding of cassandra_suspicious without its nodes -> (what, why): at its first ": " outside parentheses
    ("batch_size_fail_threshold 1MiB (Cassandra's default: 50KiB): why")."""
    depth = 0
    for i, c in enumerate(text):
        depth += {"(": 1, ")": -1}.get(c, 0)
        if depth == 0 and text.startswith(": ", i):
            return text[:i], text[i + 2:]
    return text, ""


def _facts(text):
    """A text of several facts ("a; b (c; d)") -> [a fact each]: split at each "; " outside parentheses."""
    found, depth, start = [], 0, 0
    for i, c in enumerate(text):
        depth += {"(": 1, ")": -1}.get(c, 0)
        if depth == 0 and text.startswith("; ", i):
            found.append(text[start:i])
            start = i + 2
    found.append(text[start:])
    return [f for f in (t.strip() for t in found) if f]


def findings(values, facts=None, nodes=None, logs=None):
    """values: {node: its inventory variables}; facts: {node: {memtotal_mb}} (the heap checks read the RAM); nodes:
    [{name, os: {lines}, unit: {restart}}] what was read on the nodes (none: not read); logs: {node: the log dirs its
    account cannot write in} -> [Finding], the settings first (in cassandra_suspicious' order), then what the nodes
    run, then the log dirs."""
    with_facts = dict((name, dict(mine, ansible_facts=dict((facts or {}).get(name) or {})))
                      for name, mine in (values or {}).items())
    found = []
    for row, names, text, fix in suspicious(with_facts):  # (the ring not read: no replace flag check)
        what, why = _split(re.sub(r" (?:on|for) \{nodes\}|^\{nodes\}: ", "", text))
        todo = _facts(fix.rstrip("."))
        # (an inventory change apply_config writes: who gets it; not authentication, a procedure of its own)
        if _BY_APPLY_CONFIG.match(todo[-1]) and "apply_config" not in todo[-1] and row != "allow_all_authenticator":
            todo[-1] += ", then apply_config" + ("" if todo[-1].startswith("remove") else " (nodes added later get it too)")
        found.append(Finding(what, names, _facts(why.rstrip(".")), todo, row))
    for row, text, members, why, todo in os_findings([dict(n, vars=(values or {}).get(n["name"]) or {})
                                                      for n in nodes or []]):
        members = [m for m in members if row not in _kept(((values or {}).get(m) or {}))]
        if members:
            found.append(Finding(text, members, why, todo, row))
    return found + log_dir_findings(logs, values)


LABEL = 9  # the room of a fact's label ("nodes:   ")
TODO_ROOM = 79 - 4 - LABEL  # a "to do:" line's room on the screen, under its indent and label


def _wrap(text, width, first, then):
    """text on lines of width, the first from first, the next ones from then (a word longer than the room whole)."""
    return textwrap.wrap(text, width, initial_indent=first, subsequent_indent=then, break_long_words=False,
                         break_on_hyphens=False) or [first.rstrip()]


def lines(found, who, width=79, indent="  "):
    """WORTH A LOOK's lines under its heading: each finding (what; nodes, why, to do and its id, a fact a line),
    how to keep one on purpose -> [line]. who: a node list as the screen says it ("all (3 nodes)", "n1 (1 node)";
    not the change format's "group N": another section's groups are other sets of nodes)."""
    result = []
    for f in found:
        result += [" "] + _wrap(f.what, width, indent, indent)
        rows = [("nodes:", [who(f.nodes)]), ("why:", f.why), ("to do:", f.todo)] + (
            [("id:", [f.id])] if f.id else [])
        for label, texts in rows:
            for i, text in enumerate(texts):
                lead = indent + "  " + (label if i == 0 else "").ljust(LABEL)
                # (a command laid out already, each line but the last ending " \\": as it is, it pastes)
                result += [lead + text] if text.endswith(" \\") or text.startswith(("(umask ", "chown ", "chmod ", "  ")) \
                    else _wrap(text, width, lead, " " * len(lead))
    if any(f.id for f in found):
        result += [" "] + _wrap("to keep a finding as it is: add its id to %s" % KEPT, width, indent, indent + "  ")
    return result

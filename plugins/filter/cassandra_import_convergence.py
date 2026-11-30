# Copyright: Contributors to the community.cassandra collection
# GNU General Public License v3.0+ (see COPYING or https://www.gnu.org/licenses/gpl-3.0.txt)
"""How far an imported cluster is from one group, every setting in group_vars (import_cluster).

cassandra_import_convergence: the import's layout -> the lines of the CONVERGENCE section of report.txt (under FOR
    INFO): how many settings every node shares, each other one with its values and
    their nodes, what to do to give every node the value most of them have (the files to edit, how many nodes
    change, whether apply_config restarts them, the command to check it), and the files the nodes keep as edited
    by hand (import_keep_hand_edits): what differs from the template, which variable would carry it.
    Read only: from what the import found; secrets never shown.
"""

from __future__ import absolute_import, division, print_function
__metaclass__ = type

import functools
import os
import re

from ansible.module_utils.parsing.convert_bool import boolean

from ansible_collections.community.cassandra.plugins.filter.cassandra_apply_config import FILES, THEN
from ansible_collections.community.cassandra.plugins.plugin_utils.cassandra_import_common import (
    KEEP, ROLE, SERIES, undefined_name)
from ansible_collections.community.cassandra.plugins.plugin_utils.cassandra_import_files import template_vars
from ansible_collections.community.cassandra.plugins.plugin_utils.cassandra_import_layout import (
    group_chains, hand_edits_kept, JAVA_DEFAULT)
from ansible_collections.community.cassandra.plugins.filter.cassandra_import_report import (
    ARROW_RIGHT, COLLECTION_DEFAULT, DASH, NOT_COUNTED, REPORT_WIDTH, aligned_rows, alike, empty_on_own_row,
    fill_text, plain_default, report_sections, unbreakable, unread_by, who_text)
from ansible_collections.community.cassandra.plugins.plugin_utils import cassandra_output as out
from ansible_collections.community.cassandra.plugins.plugin_utils.cassandra_secrets import mask
from ansible_collections.community.cassandra.plugins.plugin_utils.cassandra_roles import role_file

# the files cassandra_config writes from its series' templates: a change in one is a restart (apply_config's rule);
# the JMX files' templates are not a series' (cassandra_jmx_users: setting_kind)
TEMPLATES = tuple(f for f in FILES if not f.startswith("jmxremote."))
# an owner, group or mode only: apply_config writes them without a restart (Cassandra reads them when it starts)
PERMS = ("cassandra_config_user", "cassandra_config_group", "cassandra_config_mode", "cassandra_config_public_mode",
         "cassandra_config_file_permissions")
# the Prometheus exporter's: the ones of its agent's option and of what it reads at start (a restart), the others
EXPORTER_RESTART = tuple("cassandra_prometheus_exporter_" + k for k in (
    "enabled", "version", "dir", "port", "address", "config_file", "tls_keystore", "tls_keystore_password",
    "tls_certificate_alias", "username", "password"))
EXPORTER_LIVE = ("cassandra_prometheus_exporter_config", "cassandra_prometheus_exporter_url",
                 "cassandra_prometheus_exporter_checksum")
# where the node keeps its data (or its config): another value is a move by hand, not a config change
MOVES = ("cassandra_conf_dir", "cassandra_data_dir", "cassandra_data_file_directories",
         "cassandra_commitlog_dir", "cassandra_hints_dir", "cassandra_saved_caches_dir", "cassandra_cdc_raw_dir")
# the logins the playbooks use (nodetool, cqlsh), not written to the nodes: the nodes' own first
LOGINS = ("cassandra_jmx_username", "cassandra_jmx_password", "cassandra_jmx_password_file", "cassandra_cql_username",
          "cassandra_cql_password")
# sized for the node's machine: one value only where the machines are alike
HARDWARE = ("cassandra_heap_size", "cassandra_heap_newsize", "cassandra_max_direct_memory_size")
# what a node runs: the newest for all, by an upgrade, never down
VERSIONS = ("cassandra_version", "cassandra_package_version", "cassandra_java_version", "cassandra_medusa_version",
            "cassandra_dsbulk_version")
# cluster-wide switches: node by node, a cluster split or clients locked out without their procedure (an *_optional
# step first)
SWITCHES = ("cassandra_internode_encryption", "cassandra_client_encryption_enabled", "cassandra_authenticator",
            "cassandra_authorizer", "cassandra_role_manager", "cassandra_network_authorizer",
            "cassandra_cidr_authorizer_class_name", "cassandra_tde_enabled")
LIMIT_MOST = 10  # a check --limit to the nodes that change, up to this many (more: the whole cluster)
# what a change does, by kind: (the order of the actions, the safest first; what the report says; apply_config
# --check --diff shows it)
KINDS = {"none": (0, THEN["none"][0], True),
         "os": (0, "%s (cassandra_linux, applied live)" % THEN["os"][0], True),
         "restart": (1, THEN["restart"][0], True),
         # (apply_config syncs the clock with Cassandra stopped: a step of it under a running Cassandra could reorder
         # its writes)
         "timesync": (1, "then restart (apply_config starts time sync in the node's restart window, Cassandra"
                         " stopped, as a clock step must not happen under it)", True),
         "seeds": (1, "no restart (change_seeds applies it live)", True),
         # apply_config's proof: logback reads logback.xml again (scan="true", the role's file and the node's)
         "logback": (0, "no restart (logback reads logback.xml again; a node's file without scan=\"true\", or"
                        " written since Cassandra started: a restart)", True),
         # apply_config's rule: jmxremote.password is read at each JMX login, jmxremote.access at start
         "jmx": (1, "then restart for a user or a right (jmxremote.access, read at start); passwords only: no restart"
                    " (jmxremote.password, read at each JMX login)", True),
         "switch": (2, "then restart, node by node: a cluster-wide switch, its procedure first (its *_optional"
                       " step, then the switch)", True),
         "keystore": (2, "then restart, which fails unless the file on the node matches it: check it there first",
                      True),
         "unknown": (3, "restart unknown (apply_config does not write it)", False),
         "login": (4, "none on the nodes: the playbooks' login, which the nodes must accept first (their"
                      " jmxremote.password, cassandra_jmx_users; their CQL role)", False),
         # (a newer release of the series, another Java: apply_config, in the node's one restart)
         "release": (1, "then restart (apply_config updates the package in it), never down", True),
         "java": (1, "then restart (apply_config moves the Java in it, as update_java)", True),
         "tool": (0, "no restart (apply_config installs it, live), never down", True),
         "version": (5, "an upgrade (upgrade, its preflight phase first), never down", False),
         "move": (5, "moved by hand first, the node stopped (apply_config would restart it on the new path): a data"
                  " move, for an experienced operator", True)}


def setting_kind(key):
    """What apply_config does after writing key on a running node: none (an owner or mode), os (cassandra_linux's,
    live), restart (a config file), jmx (the JMX users: a restart unless only passwords change), keystore (a config
    file naming a keystore), seeds (change_seeds' live reload), logback (logback.xml only: read again by logback),
    login (the playbooks' own), move (where its data is), unknown (not its own)."""
    if key in PERMS:
        return "none"
    if key == "cassandra_seeds":
        return "seeds"
    if key in MOVES:
        return "move"
    if key in LOGINS:
        return "login"
    if key in VERSIONS:
        return {"cassandra_version": "version", "cassandra_package_version": "release",
                "cassandra_java_version": "java"}.get(key, "tool")
    if key in SWITCHES:
        return "switch"
    if key == "cassandra_linux_timesync":  # (synced in the node's restart window: apply_config restarts it)
        return "timesync"
    if key == "cassandra_rpm_conf_alternative":  # (apply_config moves the config to it, then restarts)
        return "restart"
    if key.startswith("cassandra_linux_") or key in ("cassandra_data_readahead_kb", "cassandra_data_disk_tuning",
                                                     "cassandra_data_scheduler", "cassandra_data_lvm_readahead"):
        return "os"
    if key in ("cassandra_config_template_snippets", "cassandra_config_template_overrides"):  # (a config file's text)
        return "restart"
    if key == "cassandra_jmx_users":  # (jmxremote.password and .access, whose templates are not a series')
        return "jmx"
    if key in EXPORTER_RESTART:  # (the agent's option ends jvm-server.options; its HTTPS and login: read at start)
        return "restart"
    if key in EXPORTER_LIVE:  # its rules reloaded at its next scrape; the same jar
        return "none"
    files = [name for name in TEMPLATES if key in template_vars(name)]
    if files == ["logback.xml"]:  # (no other file: apply_config's proof, logback.xml read again by logback)
        return "logback"
    if files:
        return "keystore" if re.search(r"keystore|truststore", key) else "restart"
    return "unknown"


_ABSENT = object()


def _leaf(key, path, value):
    """The value of path (key, or key.sub.sub of a dict) in key's value, _ABSENT when it has none."""
    return dict(out.leaves(key, value)).get(path, _ABSENT)


def _shared(layout, path):
    """A file of yours above the cluster's groups (group_vars/all, a group of several clusters): every cluster of the
    inventory dir reads it, never edited for this one (group_vars/<cluster>/ wins over it)."""
    parts = path.split("/")
    if parts[0] != "group_vars":
        return False
    group = re.sub(r"\.(ya?ml|json)$", "", parts[1])
    return group not in set(g for chain in group_chains(layout.get("hosts") or {}).values() for g in chain)


def _places(layout, key, path=None, target=_ABSENT, same=False):
    """Where the inventory keeps key below the cluster's group (for a sub-key path, the cluster's group too): [the
    group_vars and host_vars dirs, your files there (not a shared one: _shared); the layout's real(kind, owner, key):
    the files themselves, drift's]; path and target: only the ones whose value of path is not target (same: is
    target), an empty dict left out of a sub-key's places."""
    cluster = layout["cluster_group"]

    def has(value):  # (a node's {} of such a dict: not changed by a sub-key's change, never a place of one)
        return path is None or path == key or value != {} or not empty_on_own_row(key)

    def other(variables):
        return key in (variables or {}) and has(variables[key]) and (
            path is None or (_leaf(key, path, variables[key]) == target) == same)

    # (a sub-key: the cluster's own dict too, when it is not the one most nodes have)
    groups = sorted(g for g, v in (layout.get("group_vars") or {}).items() if (g != cluster or path) and other(v))
    hosts = [h for h, v in (layout.get("host_vars") or {}).items() if other(v)]
    yours = set(v[key]["path"] for v in (layout.get("from_yours") or {}).values()
                if key in v and not _shared(layout, v[key]["path"]) and has(v[key]["value"])
                and (path is None or (_leaf(key, path, v[key]["value"]) == target) == same))
    if not same:  # (and the ones whose value the import wrote over for these nodes: theirs would win once removed)
        yours |= set(y["path"] for y in layout.get("yours") or [] if y["key"] == key and not _shared(layout, y["path"])
                     and (path is None or _leaf(key, path, y["yours"]) != target))
    yours = sorted(yours)
    if layout.get("real"):  # (drift: the inventory's own files, as they are named, not the import's layout)
        return [f for kind, owners in (("group_vars", groups), ("host_vars", hosts)) for o in sorted(owners)
                for f in layout["real"](kind, o, key)] + ["yours: %s" % p for p in sorted(yours)]
    places = []
    if len(groups) <= 2:
        places += ["group_vars/%s/" % g for g in groups]
    else:
        places.append("group_vars of %d groups (%s)" % (len(groups), ", ".join(groups)))
    if len(hosts) == 1:
        places.append("host_vars/%s/" % hosts[0])
    elif hosts:
        places.append("host_vars of %s (%s)" % (out.plural(len(hosts), "node"), out.full_list(hosts)))
    return places + ["yours: %s" % p for p in yours]


def _value_of(layout, node, key):
    """A node's value of key, from the import or from your files (_ABSENT: the collection's default)."""
    if key in (node.get("vars") or {}):
        return node["vars"][key]
    mine = (layout.get("from_yours") or {}).get(node["name"]) or {}
    return mine[key]["value"] if key in mine else _ABSENT


def _version(text):
    """A version's order: its numbers, a pre-release (4.0~beta1, 4.1-rc2) before its release; a text without one
    (the collection's default) last."""
    found = re.match(r"^(?:\d+:)?(\d+(?:\.\d+)*)(.*)$", str(text))  # (a package's epoch left out)
    if not found:
        return ([], 0, [])
    rest = found.group(2)
    pieces = [(0, int(t), "") if t.isdigit() else (1, 0, t) for t in re.findall(r"\d+|\D+", rest)]
    return ([int(p) for p in found.group(1).split(".")], 0 if re.search(r"(?i)~|alpha|beta|rc|pre", rest) else 1,
            pieces)


def _common(values, names):
    """values: [(text, [nodes])] of a setting: one value, on every node read (names)."""
    return len(values) == 1 and sorted(values[0][1]) == sorted(names)


def _unread(key, changing):
    """The jvm<N>-server.options key is written in when no changing node's Java reads it (bin/cassandra reads
    jvm-server.options and its Java's file only: no restart, as apply_config's proof) -> "Java 11 does not read
    jvm8-server.options"; "" otherwise."""
    files = [name for name in TEMPLATES if key in template_vars(name)]
    if not changing or len(files) != 1 or not re.match(r"^jvm\d+-server\.options$", files[0]):
        return ""
    majors = set(unread_by(n, files[0]) for n in changing)
    return "" if "" in majors else "Java %s does not read %s" % ("/".join(sorted(majors)), files[0])


def setting_items(layout, data, read):
    """The settings the read nodes do not all share -> [{name, key, values: [(text, [nodes])] most nodes first,
    target, raw (its value), changing: [nodes], without: [the changing nodes without the variable], kind, rank,
    unmanaged: [the changing nodes cassandra_linux leaves as they are]}], the safest change first, then the fewest
    nodes; and how many settings are counted."""
    items, counted = [], 0
    names = [n["name"] for n in read]
    for path, values in data["settings"]:
        key = data["variable"][path]
        if key in NOT_COUNTED or (path == key and any(p.startswith(key + ".") for p in data["variable"])):
            continue  # (a dict empty on some node: its sub-keys' rows say what differs)
        counted += 1
        values = sorted(values, key=lambda v: (-len(v[1]), str(v[0])))
        if key in VERSIONS:  # (the newest first, whatever the count)
            values = sorted(values, key=lambda v: _version(v[0]), reverse=True)
        # (the nodes of its rows: a node's {} is left out of its sub-keys', which do not change it)
        listed = [m for dummy, members in values for m in members]
        if _common(values, [m for m in names if m in listed]):
            continue
        target, keeping = values[0]
        tie = len(values) > 1 and len(values[1][1]) == len(keeping) and key not in VERSIONS
        first = next(n for n in read if n["name"] == keeping[0])
        value = _value_of(layout, first, key)
        changing = [n for n in read if n["name"] in listed and n["name"] not in keeping]
        kind = setting_kind(key)
        if kind == "release" and len(set(tuple(_version(v[0])[0][:2]) for v in values if _version(v[0])[0])) > 1:
            kind = "version"  # (a release of another series among them: an upgrade, not apply_config's update)
        items.append({"name": path, "key": key, "values": values, "target": target, "kind": kind, "tie": tie,
                      "raw": _ABSENT if value is _ABSENT else _leaf(key, path, value),
                      "changing": [n["name"] for n in changing],
                      "without": [n["name"] for n in changing if _value_of(layout, n, key) is _ABSENT],
                      "dicts": [_value_of(layout, n, key) for n in changing],
                      "unmanaged": [n["name"] for n in changing
                                    if (n.get("keep") or {}).get("cassandra_linux_manage") is False]})
        kind = items[-1]["kind"]
        items[-1]["unread"] = _unread(key, changing) if kind == "restart" else ""
        items[-1]["rank"] = 0 if items[-1]["unread"] else \
            max(KINDS[kind][0], KINDS["unknown"][0] if key in HARDWARE else 0)
    items.sort(key=lambda i: (i["rank"], len(i["changing"]), i["name"]))
    return items, counted


def _edit_file(line):
    """The file a hand edit's head line names ("cassandra.yaml, line 12:", "cassandra-rackdc.properties: dc") and
    the rest of it."""
    head = re.split(r"[:,]", line, maxsplit=1)
    return head[0], head[1] if len(head) > 1 else ""


def _blocks(lines):
    """A file's hand edit lines -> [(where, [removed lines], [added lines])]: a block per "<file>, line N:" or
    "<file>: <key>" head (where: "line N", the key), a note on its own line as where alone."""
    blocks = []
    for line in lines:
        if not line.startswith(" "):
            blocks.append((_edit_file(line)[1].strip().rstrip(":"), [], []))
        elif blocks and line.strip().startswith("- "):
            blocks[-1][1].append(line.lstrip()[2:])
        elif blocks and line.strip().startswith("+ "):
            blocks[-1][2].append(line.lstrip()[2:])
    # (masked a block at a time: a secret's YAML block value is on the lines under its key)
    return [(where, mask("\n".join(removed)).split("\n") if removed else [],
             mask("\n".join(added)).split("\n") if added else []) for where, removed, added in blocks]


_EXPR = re.compile(r"\{\{.*?\}\}")
_TOGGLE = re.compile(r"^\{\{[^}]*\}\}")  # a line written commented out or not: {{ '' if x else '# ' }}line
# the lines added after a line (cassandra_log_levels', a snippet's of cassandra_config_template_snippets, the JVM
# options of cassandra_jvm*_extra_options): not that line's value
_APPENDED = re.compile(r"(?:\{\{ \('\\n' ~ [^{}]*\}\})+$")
_LINES = {}


def _template_lines(name):
    """The lines of the cassandra_config templates of file name (every series) that a variable writes -> [(the text
    before its value, the text after it, its variable)], the longest first."""
    if name not in _LINES:
        found = set()
        for series in SERIES.values():
            path = os.path.join(ROLE, "templates", series, name + ".j2")
            if not os.path.exists(path):
                continue
            with open(path) as f:
                for line in f.read().split("\n"):
                    line = _APPENDED.sub("", _TOGGLE.sub("", line).strip())
                    first = _EXPR.search(line)
                    used = re.search(r"\b(cassandra_\w+)", first.group(0)) if first else None
                    if used and len(line[:first.start()].strip()) >= 3:
                        last = list(_EXPR.finditer(line))[-1]
                        found.add((line[:first.start()], line[last.end():], used.group(1)))
        _LINES[name] = sorted(found, key=lambda f: (-len(f[0]), f))
    return _LINES[name]


def _carry(name, line):
    """The variable that would write a hand edit's added line in the file name, and the value it would take:
    (variable, value), (None, None) when no variable does (a comment: no effect)."""
    text = line.strip()
    if not text or text.startswith(("#", "<!--")):
        return None, None
    matches = [(before, after, variable) for before, after, variable in _template_lines(name)
               if text.startswith(before.strip()) and (not after.strip() or text.endswith(after.strip()))]
    if matches:
        before, after, dummy = matches[0]
        variables = sorted(set(v for b, a, v in matches if b == before))
        value = text[len(before.strip()):len(text) - len(after.strip()) if after.strip() else None].strip()
        return " or ".join(variables), value.strip("'\"")
    options = re.match(r"^jvm(\d*)-server\.options$", name)
    if options and text.startswith("-"):
        heap = re.match(r"^-Xm([xsn])(\S+)$", text)
        if heap:
            return "cassandra_heap_newsize" if heap.group(1) == "n" else "cassandra_heap_size", heap.group(2)
        return "cassandra_jvm%s_extra_options" % options.group(1), "[%s] (if no other line of the file sets it)" % text
    if name == "cassandra-env.sh":
        option = re.match(r"""^JVM_OPTS=["']\$JVM_OPTS (-\S+?)["']$""", text)
        return ("cassandra_jvm_extra_options", "[%s]" % option.group(1)) if option else (None, None)
    if name == "cassandra-rackdc.properties":
        key = re.match(r"^(prefer_local|dc|rack)\s*=\s*(.*)$", text)
        if key:
            return {"prefer_local": "cassandra_prefer_local", "dc": "cassandra_rackdc_dc",
                    "rack": "cassandra_rackdc_rack"}[key.group(1)], key.group(2)
    if name == "cassandra.yaml":
        key = re.match(r"^([a-z0-9_]+)\s*:\s*(.*)$", text)
        if key and not re.search(r"(?m)^#?\s*%s\s*:" % key.group(1), _template_text(name)):
            return "cassandra_extra_settings", "{%s: %s}" % (key.group(1), key.group(2))
    return None, None


@functools.lru_cache(maxsize=None)
def _template_text(name):
    """The cassandra_config templates of file name, every series, as one text."""
    texts = []
    for series in SERIES.values():
        path = os.path.join(ROLE, "templates", series, name + ".j2")
        if os.path.exists(path):
            with open(path) as f:
                texts.append(f.read())
    return "\n".join(texts)


OWN_ADDRESS = "<its address>"  # a node's own address in its hand edits


def _with_yours(read, layout):
    """The nodes read, their variables with the values one of your files gives as they have them (left out of
    theirs: the layout's from_yours)."""
    mine = layout.get("from_yours") or {}
    return [dict(n, vars=dict(dict((k, v["value"]) for k, v in (mine.get(n["name"]) or {}).items()),
                              **(n.get("vars") or {}))) for n in read]


def _kept_files(read):
    """The config files the nodes keep as edited by hand (cassandra_config_keep_files) -> [(file, [(its edit lines,
    [nodes], the major of the Java they run when it does not read the file, else "")])], the same edits on several
    nodes once."""
    found, order = {}, []
    for n in read:
        kept, dummy = hand_edits_kept(n)
        per_file = {}
        current = None
        for line in kept:
            if not line.startswith(" "):
                current = _edit_file(line)[0]
            per_file.setdefault(current, []).append(line)  # (masked by _blocks, a block at a time)
        address = str(n.get("address") or "")
        for f in (n.get("keep") or {}).get("cassandra_config_keep_files") or []:
            if f not in found:
                found[f] = []
                order.append(f)
            # (the node's own address read as such: the same edit on every node, each with its address, is one)
            lines = tuple(re.sub(r"(?<![\w.:-])%s(?![\w:-]|\.\d)" % re.escape(address), OWN_ADDRESS, line)
                          if address else line for line in per_file.get(f) or ())
            unread = unread_by(n, f)
            entry = next((e for e in found[f] if e[0] == lines and e[2] == unread), None)
            if entry is None:
                found[f].append((lines, [n["name"]], unread))
            else:
                entry[1].append(n["name"])
    return [(f, found[f]) for f in order]


def _kept_parts(kept):
    """_kept_files' files, each split by the Java its nodes run: the variants of the nodes that read it, then those of
    the nodes whose Java does not read it, by its major -> [(file, [(edit lines, [nodes])], "" or the major)]."""
    parts = []
    for name, variants in kept:
        for java in sorted(set(v[2] for v in variants)):
            parts.append((name, [(edits, members) for edits, members, unread in variants if unread == java], java))
    return parts


def values_text(item, who):
    """2 on dc1 (84 nodes); 1 on db101..db105 (5 nodes); 6 on db113 (1 node)."""
    return "; ".join("%s on %s" % (unbreakable(named_value(text)), who(nodes)) for text, nodes in item["values"])


def then_text(item):
    """3 nodes change, then restart; why to take care, too."""
    count = len(item["changing"])
    then = "no restart (%s)" % item["unread"] if item.get("unread") else KINDS[item["kind"]][1]
    text = "%s %s, %s" % (out.plural(count, "node"), "changes" if count == 1 else "change", then)
    if item["key"] in HARDWARE:
        text += "; sized for the machine: one value only where the machines are alike, else keep it per group"
    if item["kind"] == "os" and item["unmanaged"]:
        text += "; not on %s (cassandra_linux_manage: false: left as it is)" % out.full_list(item["unmanaged"])
    return text


def named_value(text):
    """A value as the convergence names it: a secret by its number, a node without it as such, a file of the
    inventory by its path there."""
    text = re.sub(r"[\r\n]+", " ", str(text))  # (a line of its own would be read as another one)
    text = text.replace("{{ inventory_dir }}/", "")
    return {COLLECTION_DEFAULT: "default", "(not set)": "not set"}.get(text, text)


def check_command(nodes, kind, inventory, hosts, cwd):
    """The command that shows what a change does before it is made: apply_config --check --diff, --limit to the nodes
    that change when they are LIMIT_MOST at most; change_seeds --check for the seeds (every node, its own rule)."""
    playbook, extra = ("change_seeds", ["--check"]) if kind == "seeds" else ("apply_config", ["--check", "--diff"])
    limit = nodes if 0 < len(nodes) <= LIMIT_MOST and kind != "seeds" else None
    return out.command(playbook, inventory=inventory or None, hosts=hosts or None, limit=limit, extra=extra, cwd=cwd)


def _rest_is_default(key, name, values):
    """A dict variable whose collection default is plain (plain_default), one of its sub-keys (name, its path), the
    nodes' values of the variable -> whether every node's dict has the default's other sub-keys, at the default's
    values, and no other: without that sub-key, each one is the collection's default (the dict can go)."""
    others = dict((path, v[1]) for path, v in plain_default(key).items() if path != name)
    for value in values:
        if not isinstance(value, dict):
            return False
        mine = dict((path, v) for path, v in out.leaves(key, value) if path != name)
        if set(mine) != set(others) or not all(alike(v, others[path]) for path, v in mine.items()):
            return False
    return True


def action_text(item, layout):
    """-> 2 for all: the value most nodes have, where to write it: a variable in the cluster's group_vars, removed
    from the files that keep it below; a sub-key of a dict set in the files that keep another value of it (the
    dict whole in the cluster's group_vars for the nodes without it)."""
    cluster = layout["cluster_group"]
    target = item["target"]
    sub = item["name"][len(item["key"]) + 1:] if item["name"] != item["key"] else ""
    secret = target.startswith("(in secrets.yml")
    # (a secret too: main.yml sets the variable, its value is the vault_ variable of the secrets.yml next to it)
    where = "group_vars/%s/main.yml" % cluster
    if layout.get("real"):  # (drift: the cluster group's file that sets it, else the one the layout names)
        where = (layout["real"]("group_vars", cluster, item["key"]) or [layout["where"]["secret" if secret else "main"]])[0]
    value = target
    if secret:
        source = _places(layout, item["key"], item["name"], item["raw"], same=True) or [where]
        value = "%s (its value in %s)" % (named_value(target), re.sub(r"/main\.yml$", "/secrets.yml", source[0]))
    mine = layout.get("from_yours") or {}
    shared = sorted(set(mine[n][item["key"]]["path"] for n in item["changing"]
                        if item["key"] in mine.get(n, {}) and _shared(layout, mine[n][item["key"]]["path"])))
    if not sub:
        places = ", ".join(_places(layout, item["key"]))
        if item["raw"] is _ABSENT:
            what = "remove %s from %s" % (item["key"], places) if places else ""
            if shared:
                what += "%sset it to the collection's default in %s (yours: %s sets it, for every cluster of the" \
                        " inventory)" % ("; " if what else "", where, ", ".join(shared))
        elif places and item["key"] in ((layout.get("group_vars") or {}).get(cluster) or {}) \
                and layout["group_vars"][cluster][item["key"]] == item["raw"]:  # (the most common there already)
            what = "already in %s: remove %s from %s" % (where, item["key"], places)
        else:
            what = "%s: %s in %s%s" % (item["key"], value, where, ", removed from %s" % places if places else "")
    elif item["raw"] is _ABSENT and item["target"] == COLLECTION_DEFAULT \
            and item["name"] in (plain_default(item["key"]) or {}):
        # (a dict such as cassandra_linux_limits is written as given, never merged with the collection's default:
        # the default's value of the sub-key written in it, or the dict removed when the rest of it is the default's)
        default_value = plain_default(item["key"])[item["name"]][1]
        places = ", ".join(_places(layout, item["key"], item["name"], default_value)) or "the inventory"
        if _rest_is_default(item["key"], item["name"], item["dicts"]):
            what = "remove %s from %s (the rest of it is the collection's default)" % (item["key"], places)
        else:
            what = "%s: %s (the collection's default) in %s in %s" % (sub, named_value(default_value), item["key"], places)
    else:
        places = ", ".join(_places(layout, item["key"], item["name"], item["raw"]))
        if item["raw"] is _ABSENT:
            what = "remove %s from %s in %s" % (sub, item["key"], places or "the inventory")
        else:
            what = "%s: %s in %s in %s" % (sub, value, item["key"], places) if places else ""
            # nodes on the collection's default, or on a shared file of yours: the whole dict in the cluster's group
            alone = len(item["without"]) + len([n for n in item["changing"] if item["key"] in mine.get(n, {})
                                                and _shared(layout, mine[n][item["key"]]["path"])])
            if alone:
                source = _places(layout, item["key"], item["name"], item["raw"], same=True)
                what += "%sthe whole %s in %s, its other keys too (as in %s), with %s: %s (%s%s)" % (
                    "; " if what else "", item["key"], where, source[0] if source else "the nodes that have it",
                    sub, value, out.plural(alone, "node"),
                    " on yours: %s, which every cluster of the inventory reads" % ", ".join(shared) if shared
                    else " on the collection's default")
    tie = " (a tie: any of these values will do)" if item["tie"] else ""
    return "%s %s for all%s: %s" % (ARROW_RIGHT, named_value(target), tie, what)


def _kept_lines(kept, layout, read, who, width, inventory, hosts, cwd):
    """The report's lines on the files kept as edited by hand: each one's nodes, its edits by variant, the variable
    that would carry each and its value, and how to give the file back to the roles."""
    lines = []
    everyone = sorted(n["name"] for n in read)
    for name, variants, java in _kept_parts(kept):
        nodes = [n for dummy, members in variants for n in members]
        several = ", %d variants" % len(variants) if len(variants) > 1 else ""
        lines += fill_text("%s   kept on %s%s" % (name, who(nodes), several), width, "  ", "    ")
        if java:
            # (bin/cassandra passes the options of its Java's file only: these edits do not reach the JVM)
            lines += fill_text("not read by the Java %s runs (observed: Java %s)" % (
                "the node" if len(nodes) == 1 else "these nodes", java), width, "    ", "  ")
            lines += fill_text("its edits have no effect on the running JVM: no variable carries them", width, "    ")
            lines += fill_text("%s to give it back to the roles: take %s out of cassandra_config_keep_files (%s):"
                               " apply_config writes the role's (the same Java options; whether the node restarts: its WHAT HAPPENS);"
                               " check first: %s" % (
                                   ARROW_RIGHT, name, "host_vars/%s/" % nodes[0] if len(nodes) == 1 else
                                   "host_vars of %s (%s)" % (out.plural(len(nodes), "node"), out.full_list(nodes)),
                                   unbreakable(check_command(nodes, "restart", inventory, hosts, cwd))),
                               width, "    ", "  ")
            continue
        carried, loose = set(), 0
        for i, (edits, members) in enumerate(variants):
            blocks = _blocks(edits)
            if len(variants) > 1:
                lines += fill_text("variant %d on %s:" % (i + 1, who(members)), width, "    ", "  ")
            if not blocks:
                lines += fill_text("no edit read (kept by the inventory)", width, "      ")
            for where, removed, added in blocks:
                carries = []
                for line in added:
                    variable, value = _carry(name, line)
                    if variable:
                        carried.add(variable)
                        carries.append("%s: %s" % (variable, value) if value is not None else variable)
                    elif not line.strip().startswith(("#", "<!--")):
                        loose += 1
                        carries.append("no variable")
                if removed and not added:
                    loose += 1
                    carries.append("no variable (a line taken out)")
                text = "%s:  %s" % (where or "note", "   ".join(["- " + r for r in removed] + ["+ " + a for a in added]))
                lines += fill_text("%s   %s %s" % (text, ARROW_RIGHT, "; ".join(carries) or "no effect (a comment)"),
                                   width, "      ", "    ")
        alone = "host_vars/%s/" % nodes[0] if len(nodes) == 1 else \
            "host_vars of %s (%s)" % (out.plural(len(nodes), "node"), out.full_list(nodes))
        if carried & set(NOT_COUNTED) or len(variants) > 1:  # (a node's own: its rack, its DC; values per variant)
            place = alone
        elif sorted(nodes) == everyone:
            place = "group_vars/%s/" % layout["cluster_group"]
        else:
            place = "%s (in group_vars/%s/ instead, the %s get them too)" % (
                alone, layout["cluster_group"], out.plural(len(everyone) - len(nodes), "other node"))
        how = ("set %s in %s%s" % (", ".join(sorted(carried)), place,
                                   "; undo the edits no variable carries on the nodes, or keep the file" if loose else "")
               if carried else "no variable carries these edits: undo them on the nodes, or keep the file")
        lines += fill_text("%s to give it back to the roles: %s; then take %s out of cassandra_config_keep_files (%s):"
                           " apply_config writes it; check first: %s (what its diff still shows, whether the node restarts,"
                           " the roles would revert)" % (ARROW_RIGHT, how, name,
                                                         "the same host_vars" if place.startswith(alone) else alone,
                                                         unbreakable(check_command(nodes, "restart", inventory, hosts, cwd))),
                           width, "    ", "  ")
    return lines


def kept_plan(layout, inventory="", hosts="", cwd=None):
    """How to give each file kept by hand back to the roles, as steps an operator follows (the short report) ->
    [{file, nodes, set: [(variable, its value: the same on every node, or "<each node's own address>"), the
    variables that would write the edits], per_node: [(variable, {node: value})], already: [the variables the
    inventory or the collection's default already give these values], loose: the edits no variable carries, check:
    the apply_config --check --diff of these nodes, unread: the major of the Java these nodes run when it does not
    read the file (its edits carried by no variable: they have no effect), else ""}]."""
    read = [n for n in layout.get("nodes") or [] if boolean(n.get("read", False), strict=False)]
    by_name = dict((n["name"], n) for n in read)
    defaults = {}
    for role in ("cassandra_config", "cassandra_service"):
        defaults.update(role_file(role) or {})
    plans = []
    for name, variants, java in _kept_parts(_kept_files(_with_yours(read, layout))):
        nodes = [m for dummy, members in variants for m in members]
        if java:
            plans.append({"file": name, "nodes": nodes, "set": [], "per_node": [], "already": [], "loose": 0,
                          "unread": java, "check": check_command(nodes, "restart", inventory, hosts, cwd)})
            continue
        values, loose = {}, 0  # {variable: {node: value}}
        for edits, members in variants:
            for dummy, removed, added in _blocks(edits):
                for line in added:
                    variable, value = _carry(name, line)
                    if variable and value is not None and " or " not in variable:
                        for m in members:
                            values.setdefault(variable, {})[m] = value
                    elif not variable and not line.strip().startswith(("#", "<!--")):
                        loose += 1
                if removed and not added:
                    loose += 1
        same, per_node, already = [], [], []
        for variable, found in sorted(values.items()):
            given = [str((by_name[m].get("vars") or {}).get(variable, defaults.get(variable, ""))) for m in found]
            if all(g == str(v).replace(OWN_ADDRESS, str(by_name[m].get("address") or ""))
                   for g, (m, v) in zip(given, found.items())):
                already.append(variable)
            elif all(str(v) == OWN_ADDRESS for v in found.values()):
                per_node.append((variable, "<each node's own address>"))
            elif len(set(found.values())) == 1 and len(found) == len(nodes):
                same.append((variable, list(found.values())[0]))
            else:
                per_node.append((variable, ", ".join("%s on %s" % (v, m) for m, v in sorted(found.items()))))
        plans.append({"file": name, "nodes": nodes, "set": same, "per_node": per_node, "already": already,
                      "loose": loose, "unread": "", "check": check_command(nodes, "restart", inventory, hosts, cwd)})
    return plans


def cassandra_import_convergence(layout, self_check=None, inventory="", hosts="", cwd=None, width=None,
                                 self_check_ok=True):
    """layout: cassandra_inventory_layout's (over your files); self_check: {node: {differences, notes}}; inventory,
    hosts, cwd: the next commands' -i, -e cassandra_hosts and current dir (cassandra_import_report's); width: the
    lines fit in it (REPORT_WIDTH by default); self_check_ok: false, the inventory does not reproduce the nodes yet
    (nothing said done) -> the lines of the CONVERGENCE section of the report (under FOR INFO), [] when no node was
    read: how many settings every node shares, each other one with its values and nodes, what to do to give every
    node the value most of them have, and the files kept by hand.
    A setting is one row of SETTINGS (a dict one per sub-key); the addresses and the settings a node keeps for life
    are not counted. An error of its own is a line saying so (its message hidden: values), never the import's
    failure (the section is output only).
    e.g. -> ["CONVERGENCE \u2014 towards one group, every setting in group_vars/big/", "  4 of 11 settings have the
    same value on every node, 7 differ, ...", ...]."""
    try:
        return _convergence(layout, self_check, inventory, hosts, cwd, width, boolean(self_check_ok, strict=False))
    except Exception as exc:  # pylint: disable=broad-except
        if undefined_name(exc):
            raise
        return ["CONVERGENCE  not worked out (%s in cassandra_import_convergence; the inventory and the rest of the"
                " report are not affected)" % type(exc).__name__]


def _score(items, counted, kept, self_check_ok, cluster, unread):
    """The score: the settings common to all nodes of the counted ones, how many differ, the files kept by hand,
    the nodes not read -> text."""
    score = "%d of %d settings have the same value on every node" % (counted - len(items), counted)
    if items:
        score += ", %d differ" % len(items)
    if kept:
        score += ", %s kept by hand" % out.plural(len(kept), "file")
    if not items and not kept and self_check_ok:
        score += ": every setting is in group_vars/%s/, nothing to converge" % cluster
    if unread:
        score += " (%s not read: not counted)" % out.plural(unread, "node")
    return score


def _report_head(score, items, layout, data, read, width, self_check_ok):
    """The head of the report's section: its title, the score (with the node values to change), the self-check
    first, the settings not counted, the *_manage switches in host_vars -> [line]."""
    cluster = layout["cluster_group"]
    nodes = layout.get("nodes") or []
    lines = ["CONVERGENCE %s towards one group, every setting in group_vars/%s/" % (DASH, cluster)]
    if items:
        score += "; %s to change, on %s" % (out.plural(sum(len(i["changing"]) for i in items), "node value"),
                                            out.plural(len(set(n for i in items for n in i["changing"])), "node"))
    lines += fill_text(score, width, "  ", "  ")
    if not self_check_ok:
        lines += fill_text("The self-check first (SELF-CHECK above): the inventory does not reproduce the nodes yet, what"
                           " follows is from what the nodes have", width, "  ", "  ")
    names = [n["name"] for n in read]
    left = sorted(set(data["variable"][p] for p, values in data["settings"]
                      if data["variable"][p] in NOT_COUNTED and not _common(values, names)))
    if left:
        lines += fill_text("Not counted, per node by nature or kept by each node for life: %s" % ", ".join(left),
                           width, "  ", "  ")
    # (the system java kept in the cluster's group_vars is not in host_vars)
    grouped = JAVA_DEFAULT in ((layout.get("group_vars") or {}).get(cluster) or {})
    switches = sorted(set(k for n in nodes for k in n.get("keep") or {}
                          if k in KEEP and not (grouped and k == JAVA_DEFAULT)))
    if switches:
        lines += fill_text("Also in host_vars: %s (LEFT AS IT IS above)" % ", ".join("%s: false" % k for k in switches),
                           width, "  ", "  ")
    return lines


def _differ_lines(items, layout, who, width, inventory, hosts, cwd):
    """SETTINGS THAT DIFFER (the report): each setting's values and nodes, the action that converges it, what then
    happens and its check -> [line]."""
    lines = ["", "  SETTINGS THAT DIFFER %s the safest change first, then the fewest nodes" % DASH]
    lines += fill_text("Each one: edit the files it names, review it with its check, run that without --check, then"
                       " import again: once every node has the value, the import keeps it in group_vars/%s/ and the"
                       " line goes away." % layout["cluster_group"], width, "  ", "  ")
    for item in items:
        lines += aligned_rows([(item["name"], values_text(item, who))], "  ", width)
        lines += fill_text(action_text(item, layout), width, "      ", "  ")
        # (a file of yours named: it reaches other nodes too, the whole cluster checked)
        reach = [] if any(p.startswith("yours: ") for p in _places(layout, item["key"])) else item["changing"]
        check = unbreakable(check_command(reach, item["kind"], inventory, hosts, cwd)) if KINDS[item["kind"]][2] \
            else "none, apply_config does not show it"
        lines += fill_text("%s; check: %s" % (then_text(item), check), width, "      ", "  ")
    return lines


def _convergence(layout, self_check, inventory, hosts, cwd, width, self_check_ok):
    """cassandra_import_convergence's work (self_check_ok a bool), its errors left to it -> [line]."""
    width = int(width) if width else REPORT_WIDTH
    nodes = layout.get("nodes") or []
    read = [n for n in nodes if boolean(n.get("read", False), strict=False)]
    if not read:
        return []
    data = report_sections(layout, self_check)

    def who(members):
        return who_text(members, data["everyone"], data["groups"])

    items, counted = setting_items(layout, data, read)
    kept = _kept_files(_with_yours(read, layout))
    score = _score(items, counted, kept, self_check_ok, layout["cluster_group"], len(nodes) - len(read))
    lines = _report_head(score, items, layout, data, read, width, self_check_ok)
    if items:
        lines += _differ_lines(items, layout, who, width, inventory, hosts, cwd)
    if kept:
        lines += ["", "  KEPT BY HAND %s cassandra_config_keep_files: left as their node has them" % DASH]
        lines += _kept_lines(kept, layout, read, who, width, inventory, hosts, cwd)
    return [line.rstrip() for line in lines]


class FilterModule(object):
    def filters(self):
        return {"cassandra_import_convergence": cassandra_import_convergence}

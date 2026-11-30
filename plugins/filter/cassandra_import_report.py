# Copyright: Contributors to the community.cassandra collection
# GNU General Public License v3.0+ (see COPYING or https://www.gnu.org/licenses/gpl-3.0.txt)
"""The report of an import (import_cluster), and the screen that ends it.

cassandra_import_report: the import's outcome -> the lines of report.txt, with details true of
    report.details.txt, with screen true the end of the run. report.txt by urgency: a head (the verdict and its
    counts), TODO (numbered steps, each with the command to copy and what to check after), WORTH A LOOK, HAND
    EDITS, DIFFERENT ON SOME NODES, LEFT AS THE NODES HAVE THEM (each entry: what and on which nodes, then what
    to do, step by step), WHAT TO DO NEXT. report.details.txt: what the report is, its words, where the settings
    go, FOR INFO (nothing to do), the DETAILS (the lines every node has once, then each node's own). Node lists
    in their shortest exact form, with their count: "all (12 nodes)", "dc1 - n3 + n9 (6 nodes)". A long value
    summarised ("20 lines (first: ...)"), whole in the files written. Secrets never shown.
cassandra_import_self_check_advice: the end of the run on a failed self-check: why the inventory does not reproduce
    the nodes yet, what differs by what the import establishes of its cause, each setting in its file's own words
    with both values, the ways out with their options (report.txt has the same under TODO, report.details.txt
    each difference as the self-check found it).
"""

from __future__ import absolute_import, division, print_function
__metaclass__ = type

import ast
import functools
import json
import os
import re
import textwrap
from collections import namedtuple

import jinja2
import jinja2.sandbox
from ansible.module_utils.parsing.convert_bool import boolean
from ansible.plugins.filter import core as ansible_filters
from ansible.plugins.filter.core import to_bool

from ansible_collections.community.cassandra.plugins.plugin_utils.cassandra_import_read import IDENTITY
from ansible_collections.community.cassandra.plugins.plugin_utils.cassandra_import_common import (
    KEEP, value_shown, values_hidden)
from ansible_collections.community.cassandra.plugins.plugin_utils.cassandra_import_files import (
    KEPT_PART_WORDS, KEPT_PARTS, KEPT_PARTS_VAR, keep_parts_option)
from ansible_collections.community.cassandra.plugins.plugin_utils.cassandra_import_layout import (
    MISSING, group_chains, hand_edits_kept, NODE_LEVEL, NOT_READ, PER_NODE, resolved, roles_defaults, roles_vars, templated,
    vars_sort_key)
from ansible_collections.community.cassandra.plugins.filter.cassandra_import_nodes import CONFIG_FILE, RESTART_DOES
from ansible_collections.community.cassandra.plugins.filter.cassandra_os import NO_EFFECT_NOTE
from ansible_collections.community.cassandra.plugins.filter.cassandra_suspicious import (
    LINES as SUSPICIOUS_LINES, REPLACE, finding_lines, suspicious)
from ansible_collections.community.cassandra.plugins.filter.cassandra_output import terminal_width
from ansible_collections.community.cassandra.plugins.plugin_utils import cassandra_build
from ansible_collections.community.cassandra.plugins.plugin_utils import cassandra_changes as changes
from ansible_collections.community.cassandra.plugins.plugin_utils import cassandra_jvm_options as jvm
from ansible_collections.community.cassandra.plugins.plugin_utils import cassandra_differences as differences
from ansible_collections.community.cassandra.plugins.plugin_utils import cassandra_output as out
from ansible_collections.community.cassandra.plugins.plugin_utils.cassandra_secrets import MASK, file_mode, hidden, mask
from ansible_collections.community.cassandra.plugins.plugin_utils.cassandra_roles import role_file

# shown in the head, or the ring's (dc and rack): not among the settings
_NOT_SETTINGS = ("cassandra_cluster_name", "cassandra_dc", "cassandra_rack", KEPT_PARTS_VAR)
# where a node keeps its data: another value is a move of the data by hand
DATA_DIRS = ("cassandra_data_file_directories", "cassandra_commitlog_dir", "cassandra_hints_dir",
             "cassandra_saved_caches_dir", "cassandra_data_dir", "cassandra_conf_dir")
# a value per node by nature (an address): never "differs between nodes"
PER_NODE_KEYS = tuple(PER_NODE) + tuple(NODE_LEVEL) + ("cassandra_rackdc_dc",)
# per node by nature, or kept by each node for life (a node added later gets the group's): not counted in the
# convergence
NOT_COUNTED = PER_NODE_KEYS + tuple(k for k in IDENTITY if k != "cassandra_seeds")
# what FOR INFO calls each *_manage: false
KEEP_SHORT = {"cassandra_repository_manage": "repositories", "cassandra_cqlsh_python_manage": "cqlsh python",
              "cassandra_linux_manage": "OS settings", "cassandra_service_unit_manage": "unit",
              "cassandra_java_set_default": "system java", "cassandra_firewall_manage": "firewall"}
DASH = u"—"
ARROW_RIGHT = u"→"
FEW = 3  # a group in a node list has this many nodes outside the list at most ("dc1 - n3 + n9")
LONG = 60  # a value longer than this is summarised (whole in the files written)

# What a setting or a file is for, in plain words: said the first time the report names it (the reader may be new to
# Cassandra). A sub-key (cassandra_extra_settings.x) by its variable's.
WORDS = {
    "cassandra_version": "the Cassandra release series",
    "cassandra_num_tokens": "how many slices of the data each node owns",
    "cassandra_seeds": "the nodes a starting node contacts first to join the cluster",
    "cassandra_max_heap_size": "the memory Java gives Cassandra",
    "cassandra_heap_size": "the memory Java gives Cassandra",
    "cassandra_heap_newsize": "the part of that memory for short-lived objects",
    "cassandra_concurrent_reads": "how many reads a node runs at once",
    "cassandra_concurrent_writes": "how many writes a node runs at once",
    "concurrent_writes": "how many writes a node runs at once",
    "concurrent_reads": "how many reads a node runs at once",
    "cassandra_listen_address": "the address the nodes talk to each other on",
    "cassandra_rpc_address": "the address clients connect to",
    "cassandra_broadcast_rpc_address": "the address told to clients",
    "cassandra_broadcast_address": "the address told to the other nodes",
    "cassandra_endpoint_snitch": "how a node learns its data center and rack",
    "cassandra_authenticator": "how clients prove who they are",
    "cassandra_authorizer": "what each client may do",
    "cassandra_jmx_password": "the password nodetool logs in with",
    "cassandra_jmx_username": "the user nodetool logs in as",
    "cassandra_jmx_users": "the users nodetool may log in as",
    "cassandra_config_user": "the owner of the config files",
    "cassandra_config_group": "the group of the config files",
    "cassandra_config_file_permissions": "who may read each config file",
    "cassandra_extra_settings": "cassandra.yaml settings without a variable of their own",
    "cassandra_linux_limits": "the OS limits of the Cassandra user: open files, locked memory, processes",
    "cassandra_linux_sysctl": "kernel settings",
    "cassandra_data_file_directories": "where the data files are",
    "cassandra_commitlog_dir": "where the commit log (the write journal) is",
    "cassandra_medusa_extra_settings": "settings of Medusa, the backup tool",
    "cassandra_medusa_nodetool_host": "the address Medusa reaches nodetool at",
    "cassandra_jvm_extra_options": "extra Java options",
    "cassandra_jvm8_extra_options": "extra Java options for Java 8",
    "cassandra_jvm11_extra_options": "extra Java options for Java 11",
    "cassandra_jvm17_extra_options": "extra Java options for Java 17",
    "cassandra_config_template_snippets": "your template pieces added to logback.xml or cassandra-env.sh",
    "cassandra_log_audit_file": "audit events in their own file, audit/audit.log",
    "cassandra_log_audit_dir": "the dir of the audit file",
    "cassandra_log_system_dir": "the dir of system.log",
    "cassandra_log_debug_dir": "the dir of debug.log",
    "cassandra_logback_root_extra_refs": "appenders the root logger also writes to",
    "cassandra_log_levels": "loggers' levels",
    "cassandra_log_pattern": "the pattern of the log lines",
    "cassandra_log_cql_table": "the logs in the system_views.system_logs table too",
    "cassandra.yaml": "Cassandra's main settings file",
    "cassandra-env.sh": "the script that sets Java's options when Cassandra starts",
    "logback.xml": "the logging settings",
    "cassandra-rackdc.properties": "the node's data center and rack",
    "jvm-server.options": "Java's options",
    "jvm8-server.options": "Java's options, Java 8 only",
    "jvm11-server.options": "Java's options, Java 11 only",
    "jvm17-server.options": "Java's options, Java 17 and later",
}


def _compress(names):
    """node1, node2, node3, web -> node1..node3, web (three or more in a row)."""
    text = out.nodes(names)
    return re.sub(r"^\d+ nodes: ", "", text)


def _plain(value):
    """A value as the report shows it: a short list on one line, a longer one a line per item (summarised when
    shown: _short), an empty one '' and a null (empty)."""
    if value is None:
        return "(empty)"
    if value == "":
        return "''"
    if isinstance(value, list) and all(not isinstance(v, (dict, list)) for v in value):
        items = [str(v) for v in value]
        joined = ", ".join(items)
        return joined if len(items) <= 3 and len(joined) <= LONG else "\n".join(items)
    if isinstance(value, (dict, list)):
        return json.dumps(value, sort_keys=True, default=str)
    return str(value)


def _short(text, name=""):
    """A value as one short text: a list of lines "20 lines (first: ...)" (name: its setting, "values" for a list
    other than lines), a file of the inventory by its path there, a long text cut ("..."); the whole of it is in the
    files written."""
    text = re.sub(r"^\{\{ inventory_dir \}\}/", "", str(text))
    if "\n" in text:
        items = text.split("\n")
        what = "lines" if re.search(r"(_lines|_options)$", name.split(".")[0]) else "values"
        return "%d %s (first: %s)" % (len(items), what, cut_text(items[0], 40))
    return cut_text(text, LONG)


def named_groups(nodes):
    """The groups a node list may be said by: each DC (when there are several) and each rack of several nodes that is
    not its whole DC, "dc1/r1" -> [(label, [nodes])]."""
    dcs, racks = {}, {}
    for n in nodes:
        dc = str(n.get("dc") or "?")
        dcs.setdefault(dc, []).append(n["name"])
        racks.setdefault((dc, str(n.get("rack") or "?")), []).append(n["name"])
    groups = sorted(dcs.items()) if len(dcs) > 1 else []
    groups += [("%s/%s" % key, members) for key, members in sorted(racks.items())
               if len(members) > 1 and len(members) < len(dcs[key[0]])]
    return groups


def node_list(members, everyone, groups=(), full=True):
    """The shortest exact form of a node list, its count after it: "all (12 nodes)", "all - n4 (11 nodes)",
    "dc1 + n7 (7 nodes)", "dc1 - n3 + n9 (6 nodes)", "dc2 + dc3 - n4 (..)" by the groups (named_groups'; a group
    taken when it has FEW nodes at most outside the list), else the names (full: every one, else ranges)."""
    names = _sorted(set(str(n) for n in members))
    chosen, every = set(names), set(str(n) for n in everyone or [])
    count = " (%s)" % out.plural(len(names), "node")
    if every and chosen == every:
        return "all" + count
    sets = [(label, set(m)) for label, m in groups or [] if set(m) != every]

    def form(labels, minus, plus):
        return " + ".join(labels) + "".join(" - %s" % n for n in _sorted(minus)) + "".join(
            " + %s" % n for n in _sorted(plus))

    forms = [out.full_list(names) if full else _compress(names)]
    if every and chosen <= every:
        forms.append(form(["all"], every - chosen, ()))
    base, labels = set(), []  # the groups mostly in the list, the largest first
    for label, members_of in sorted(sets, key=lambda s: -len(s[1])):
        if not members_of & base and len(members_of - chosen) <= FEW and len(members_of & chosen) > len(
                members_of - chosen):
            base |= members_of
            labels.append(label)
    if labels:
        forms.append(form(labels, base - chosen, chosen - base))
    others, gone, out_labels = every - chosen, set(), []  # all but some groups
    for label, members_of in sorted(sets, key=lambda s: -len(s[1])):
        if members_of <= others and not members_of & gone:
            gone |= members_of
            out_labels.append(label)
    if every and out_labels and chosen <= every:
        forms.append("all - " + " - ".join(out_labels) + "".join(" - %s" % n for n in _sorted(others - gone)))
    return min(forms, key=len) + count


def _sorted(names):
    return sorted(names, key=lambda n: [int(p) if p.isdigit() else p for p in re.split(r"(\d+)", n)])


def who_text(nodes, everyone, groups=None, full=True):
    """The nodes of a row (node_list)."""
    return node_list(nodes, everyone, groups, full)


def _by_value(pairs):
    """[(node, name, value text)] -> [(name, [(value text, [nodes])])], in the order the names come."""
    order, found = [], {}
    for node, name, text in pairs:
        if name not in found:
            order.append(name)
            found[name] = {}
        members = found[name].setdefault(text, [])
        if node not in members:  # (a node's two edits of the same setting: the node once)
            members.append(node)
    return [(name, list(found[name].items())) for name in order]


_SETTING = re.compile(r"^\s*(-D[^=\s]+|-X\S+?(?==|$)|[\w.-]+)\s*[:=]?\s*(.*)$")


def _edits(node):
    """A node's hand edits the roles would revert -> [(file, setting, value text)], one per block of lines: a block
    that sets one setting (setting: its name), a note on a file of its own (setting None, its text), or other
    lines (setting "", its lines as the value)."""
    dummy, edits = hand_edits_kept(node)
    found, head, plus, minus = [], None, [], []

    def flush():
        if head is None:
            return
        file_name = re.split(r"[:,]", head, maxsplit=1)[0]
        setting = _SETTING.match(plus[0]) if len(plus) == 1 else None
        if setting and setting.group(1):
            value = setting.group(2) or "present"
            found.append((file_name, setting.group(1), value_shown(setting.group(1), value)))
        elif plus:
            found.append((file_name, "", " / ".join(plus)))
        elif minus:
            found.append((file_name, "", "removed: " + " / ".join(minus)))
        else:  # a line of its own (e.g. jmxremote.password's users not imported)
            found.append((file_name, None, head.split(":", 1)[1].strip() if ":" in head else head))

    for line in edits:
        if not line.startswith(" "):
            flush()
            head, plus, minus = line, [], []
        elif line.strip().startswith("+ "):
            plus.append(line.strip()[2:])
        elif line.strip().startswith("- "):
            minus.append(line.strip()[2:])
        elif head is None:
            head = line
    flush()
    return found


def _its_address(text, address):
    """text with the node's own address in it as <its address> (the same edit on every node, each its own address)."""
    if not address:
        return text
    return re.sub(r"(?<![\w.:-])%s(?![\w:-]|\.\d)" % re.escape(address), "<its address>", text)


def _hand_edit_rows(read):
    """The HAND EDITS of the nodes read -> [(node, name, value text)]: a setting by its name ("cassandra.yaml
    concurrent_writes") and its value; a file's other edits counted, the same ones on the same nodes ("logback.xml":
    "10 edits"; another set of edits as many: "10 edits (variant 2)"); a note on a file as it is. A node's own
    address in them: <its address>."""
    pairs, variants, files = [], {}, []
    for n in read:
        blocks = {}
        for f, setting, text in _edits(n):
            text = _its_address(text, n.get("address"))
            if setting == "":
                blocks.setdefault(f, []).append(text)
                if f not in files:
                    files.append(f)
            else:
                pairs.append((n["name"], "%s %s" % (f, setting) if setting else f, text))
        for f, texts in blocks.items():
            variants.setdefault(f, []).append((n["name"], tuple(texts)))
    for f in files:
        kinds = []
        for name, texts in variants[f]:
            if texts not in kinds:
                kinds.append(texts)
        for name, texts in variants[f]:
            alike = [k for k in kinds if len(k) == len(texts)]  # as many edits: numbered
            text = out.plural(len(texts), "edit")
            if len(alike) > 1:
                text += " (variant %d)" % (alike.index(texts) + 1)
            pairs.append((name, f, text))
    return pairs


def _os_pair(line):
    for sep in (" = ", ": "):
        if sep in line:
            name, value = line.split(sep, 1)
            return name, value
    return line, "present"


def _paths(paths):
    """Paths, host_vars/<node>/<file> counted when there are more than 3 of a file: "host_vars/<node>/main.yml of 85
    nodes"."""
    per_file, order = {}, []
    for p in paths:
        parts = p.split("/")
        key = ("host_vars/<node>/" + "/".join(parts[2:])) if len(parts) > 2 and parts[0] == "host_vars" else p
        if key not in per_file:
            per_file[key] = []
            order.append(key)
        per_file[key].append(p)
    return ", ".join(("%s of %d nodes" % (key, len(per_file[key]))) if len(per_file[key]) > 3
                     else ", ".join(per_file[key]) for key in order)


def _not_settings(read):
    """[((keys, release), [nodes])]: the cassandra.yaml keys the nodes' Cassandra rejects (not imported), the nodes
    with the same ones together."""
    groups = []
    for n in read:
        found = n.get("not_settings") or {}
        if found.get("keys"):
            what = (tuple(str(k) for k in found["keys"]), str(found.get("release") or "?"))
            entry = next((g for g in groups if g[0] == what), None)
            if entry is None:
                groups.append((what, [n["name"]]))
            else:
                entry[1].append(n["name"])
    return groups


def _jvm_warnings(read):
    """[(warning, [nodes])]: the JVM options worth a look (cassandra_config_import's jvm_warnings), the nodes with
    the same one together."""
    groups = []
    for n in read:
        for text in n.get("jvm_warnings") or []:
            entry = next((g for g in groups if g[0] == text), None)
            if entry is None:
                groups.append((text, [n["name"]]))
            elif n["name"] not in entry[1]:
                entry[1].append(n["name"])
    return groups


def _what_changes(changed, removed, changes):
    """ (3 new files; changed: a, b; removed: c), '' when not known."""
    if changed is None:
        return ""
    existed = set((changes or {}).get("existed") or [])
    new = [p for p in changed if p not in existed]
    parts = ([out.plural(len(new), "new file")] if new else []) + (
        ["changed: " + _paths(p for p in changed if p in existed)] if len(new) < len(changed) else []) + (
        ["removed: " + _paths(removed)] if removed else [])
    return " (%s)" % "; ".join(parts) if parts else ""


def _restyled(changed, changes, written="written again"):
    """The sentence on the import's files written again in this release's layout, '' for none."""
    restyled = [p for p in (changes or {}).get("restyled") or [] if p in (changed or [])]
    if not restyled:
        return ""
    return (" %s %s in this release's layout (secrets as vault_* variables, lists indented)."
            % (out.plural(len(restyled), "file"), written))


REPORT_WIDTH = 160  # report.txt's


def _leaves(key, value, keys=()):
    """A variable's value as one setting per sub-key (a dict's), with the keys on the way -> [(path, [keys],
    value)]: cassandra_extra_settings.sstable.selected_format, [sstable, selected_format]."""
    if isinstance(value, dict) and value:
        found = []
        for k, v in value.items():
            found += _leaves("%s.%s" % (key, k), v, keys + (str(k),))
        return found
    return [(key, list(keys), value)]


def _is_secret(key, keys, value):
    """A setting's value is a secret: by the variable's own name, or a sub-key's name (never a file's name with a mode
    as its value: cassandra_config_file_permissions' jmxremote.password: 0400)."""
    return hidden(key, value) or any(hidden(k, value) for k in keys if not file_mode(k, value))


def plain_default(key):
    """A dict variable's collection default when it is plain (no template) -> {path: (keys, value)} as _leaves gives
    it, else None."""
    value = roles_defaults().get(key)
    if not isinstance(value, dict) or not value:
        return None
    leaves = _leaves(key, value)
    if any(templated(v) for dummy, dummy2, v in leaves):
        return None
    return dict((path, (names, v)) for path, names, v in leaves)


def empty_on_own_row(key):
    """A dict variable whose collection default is plain (cassandra_linux_limits): a node's {} (none of the default's
    sub-keys, as import writes it for files not the role's) is said on the variable's own row only, never in its
    sub-keys' rows nor among their places (a change of a sub-key does not reach that node)."""
    return plain_default(key) is not None


def alike(a, b):
    """Two leaf values alike as a file of the roles writes them: 1048575 and "1048575"; case kept (the role writes
    "Unlimited" and "unlimited" as two different lines)."""
    return json.dumps(a, sort_keys=True, default=str).strip('"') == json.dumps(b, sort_keys=True, default=str).strip('"')


COLLECTION_DEFAULT = "(collection's default)"  # a node's value that is the collection's default
OWN_KEYS = "(its own keys, below)"  # a dict variable's own row: a node that sets it, by sub-key


def _settings_pairs(read, keys, from_yours):
    """The SETTINGS of the nodes read -> ([(node, setting, value text)], {setting: its variable}): a dict value one
    setting per sub-key (cassandra_extra_settings.sstable.selected_format), "(not set)" on a node whose dict has
    not that key; a secret "(in secrets.yml)", a second value of it "(in secrets.yml, value 2)". A dict whose
    collection default is known: its sub-keys compared with the default's on the nodes that leave it to the
    collection (only the ones that differ said; a sub-key of the default a node's dict leaves out, said); a node's
    empty dict ({}: none of the default's sub-keys) said once, on the variable's own row, never on its sub-keys'
    rows (empty_on_own_row); a node with a dict of its own, on that row: OWN_KEYS."""
    pairs, secrets, variable = [], {}, {}
    for key in keys:
        found, paths, empty = {}, [], set()
        default = plain_default(key)
        for n in read:
            mine = (n.get("vars") or {})
            if key not in mine and key in from_yours.get(n["name"], {}):  # left to a file of yours
                mine = {key: from_yours[n["name"]][key]["value"]}
            if key in mine:
                if mine[key] == {}:
                    empty.add(n["name"])
                found[n["name"]] = dict((path, (names, value)) for path, names, value in _leaves(key, mine[key]))
                for path in found[n["name"]]:
                    if path not in paths:
                        paths.append(path)
        # (some nodes leave the dict to the collection: each sub-key against the default's, one a dict drops too)
        compared = default is not None and len(found) < len(read) and len(empty) < len(found)
        if compared:
            paths += [path for path in default if path not in paths]
        for path in paths:
            if compared and path in default and all(path in mine and alike(mine[path][1], default[path][1])
                                                    for name, mine in found.items() if name not in empty):
                continue  # (the default's value on every node, set or not: no difference)
            variable[path] = key
            for n in read:
                if n["name"] in empty and path != key and default is not None:
                    continue  # (said once, on the variable's own row: empty_on_own_row)
                if n["name"] not in found:
                    text = COLLECTION_DEFAULT
                elif path == key and path not in found[n["name"]]:
                    text = OWN_KEYS  # (a dict of its own, next to another node's {})
                elif path not in found[n["name"]]:
                    text = "(not set)"
                else:
                    names, value = found[n["name"]][path]
                    if _is_secret(key, names, value):
                        seen = secrets.setdefault(path, [])
                        marker = json.dumps(value, sort_keys=True, default=str)
                        if marker not in seen:
                            seen.append(marker)
                        text = "(in secrets.yml)" if seen.index(marker) == 0 else \
                            "(in secrets.yml, value %d)" % (seen.index(marker) + 1)
                    else:
                        text = _plain(value)
                pairs.append((n["name"], path, text))
    return pairs, variable


def _host_dirs(with_vars, full):
    """The host_vars written: one dir, a short list, else their count."""
    if not with_vars:
        return ""
    if len(with_vars) == 1:
        return "host_vars/%s/" % with_vars[0]
    listed = out.full_list(with_vars) if full else _compress(with_vars)
    return "host_vars/<node>/ (%s)" % listed if len(listed) <= 40 else "host_vars/<node>/ of %d nodes" % len(with_vars)


def cut_text(text, room):
    text = str(text)
    return text if not room or len(text) <= room else text[:room - 3].rstrip() + "..."


def name_column(names, most=40):
    """The column of names (their texts right of it): the longest, at most most wide (a longer one pushes its text)."""
    return max([len(name) for name in names if len(name) <= most] or [0]) + 3


# (not cassandra_output's flow and laid_out: those lay a line out where the callback prints it, the ops callback's
# help only; these lines are laid out here, the same under any callback and in report.txt)
def aligned_rows(rows, indent, width, column=None):
    """[(name, text)] -> lines: the names in a column (name_column's by default), the texts on over lines under their
    column when longer than width."""
    column = column or name_column([name for name, dummy in rows])
    lines = []
    for name, text in rows:
        head = indent + name.ljust(column) if len(name) < column else indent + name + "   "
        hang = " " * (len(indent) + column)
        if not width or len(head) + len(text) <= width:
            lines.append((head + text).replace(out.NBSP, " ").rstrip())
            continue
        wrapped = textwrap.wrap(text, max(20, width - len(head)), break_long_words=False, break_on_hyphens=False)
        lines.append((head + (wrapped[0] if wrapped else "")).replace(out.NBSP, " ").rstrip())
        lines += fill_text(" ".join(wrapped[1:]), width, hang)
    return lines


def unbreakable(text):
    """text never cut by fill_text and aligned_rows (a command, an option and its value)."""
    return text.replace(" ", out.NBSP)


def fill_text(text, width, hang, more=""):
    """text on lines of width, from column hang, its next lines more further in (a word longer than the room stays
    whole)."""
    if not text:
        return []
    return [line.replace(out.NBSP, " ") for line in textwrap.wrap(
        text, max(20, width), initial_indent=hang, subsequent_indent=hang + more, break_long_words=False,
        break_on_hyphens=False) or [hang + text]]


def unread_by(node, name):
    """The major of the Java node runs when name is a jvm<N>-server.options it does not read (bin/cassandra reads
    jvm-server.options and the one of its Java only) -> "11"; "" when it reads it, or when that is not known."""
    if not re.match(r"^jvm\d+-server\.options$", name):
        return ""
    series = str((node.get("vars") or {}).get("cassandra_version") or "")
    java = str((node.get("versions") or {}).get("java") or "")
    read = jvm.options_file(series, java)
    return str(jvm.java_major(java)) if read and read != name else ""


def _keep_option(layout, *names):
    """The one -e import_keep_hand_edits for the way out: what this import keeps already (its nodes' kept config files
    and parts) and names, merged -> "-e import_keep_hand_edits=logback.xml,os,unit" (unbreakable)."""
    files, parts = [], []
    for n in layout.get("nodes") or []:
        keep = n.get("keep") or {}
        files += [f for f in keep.get("cassandra_config_keep_files") or [] if f not in files]
        parts += [p for p in keep.get(KEPT_PARTS_VAR) or [] if p not in parts]
    files += [f for f in names if f not in KEPT_PARTS and f not in files]
    parts += [p for p in names if p in KEPT_PARTS and p not in parts]
    if "true" in files:
        files = ["true"]
    return unbreakable("-e import_keep_hand_edits=" + ",".join(files + [p for p in KEPT_PARTS if p in parts]))


# --- a failed self-check, as the stop and the report show it -----------------------------------------------------
# (each difference read by cassandra_differences: its file, the setting in the file's own words, each side's value)

# the kinds of differences, by what the import establishes of their cause, in the order shown
_HAND, _UNREAD_FILE, _YOURS, _PARTS, _LAYOUT, _OTHER = "hand", "unread file", "yours", "parts", "layout", "other"
_ORDER = (_HAND, _UNREAD_FILE, _YOURS, _PARTS, _LAYOUT, _OTHER)
# a file's own attributes: not its content, never kept by import_keep_hand_edits
_FILE_ATTRIBUTES = ("owner", "group", "mode", "owner:group mode", "the file")
# the part (import_keep_hand_edits) of a difference outside the config files: by its role or file, else
# (cassandra_linux) by what it names
_PART_OF_FILE = {differences.PARTS["cassandra_firewall"]: "firewall", differences.PARTS["cassandra_repository"]: "repo",
                 differences.PARTS["cassandra_install"]: "cqlsh", "cassandra.service": "unit"}
_OS_PARTS = ((("time sync", "chrony"), "timesync"),
             (("read_ahead_kb", "IO scheduler", "LVM read-ahead", "/etc/udev/", "tuned profiles", "data devices"), "disks"),
             (("transparent_hugepage", "/etc/systemd/system/disable-thp", "disable-thp"), "thp"),
             ("swap", "swap"), ("sysctl", "sysctl"),
             (("limits", "/etc/security/", "the block earlier versions"), "limits"))
SCREEN_MOST = 100  # the stop's lines at most (the ops callback's rules)
SELF_CHECK_WIDTH = 100  # the report's SELF-CHECK section
VALUE_LABELS = ("Node", "Ansible")  # each side's value, in a column
_TAKE = ("take the change (apply_config writes it; its plan says what restarts)", "-e import_strict=false")


def _hand_files(read):
    """{node: the config files with hand edits import_keep_hand_edits would keep as the node has them}."""
    files_of = {}
    for n in read:
        kept = (n.get("keep") or {}).get("cassandra_config_keep_files") or []
        heads = [re.split(r"[:,]", line, maxsplit=1)[0] for line in n.get("hand_edits") or []
                 if not line.startswith(" ")]
        files_of[n["name"]] = set(f for f in heads if CONFIG_FILE.match(f) and f not in kept)
    return files_of


def _letters(text):
    return re.sub(r"[^a-z0-9]", "", str(text).lower())


def _winner(name, setting, theirs_win):
    """The file of yours that still wins for a node's setting ({node, key, path} of the layout's theirs_win): the
    variable named as the setting, or its last part (cassandra_concurrent_reads: concurrent_reads,
    cassandra_service_limit_nofile: [Service] LimitNOFILE), else None."""
    names = set([_letters(setting), _letters(re.split(r"[.\]]", setting)[-1])]) - set([""])
    return next((w for w in theirs_win or []
                 if w["node"] == name and _letters(re.sub(r"^cassandra_", "", w["key"])) in names), None)


def _real(name):
    """The file a difference is in (the heap's: cassandra-env.sh, where import_keep_hand_edits keeps it)."""
    return "cassandra-env.sh" if name == differences.HEAP_FILE else name


def _kind(finding, node, hand_files, winner):
    """What the import establishes of a difference's cause (see _ORDER)."""
    real = _real(finding.file)
    if finding.sentence == differences.LAYOUT:
        return _LAYOUT
    if real in hand_files and finding.where not in _FILE_ATTRIBUTES:
        return _UNREAD_FILE if unread_by(node, real) else _HAND
    if winner:
        return _YOURS
    return _PARTS if finding.file in differences.PARTS.values() or finding.file == "cassandra.service" else _OTHER


@values_hidden
def _self_check_items(read, self_check, theirs_win=None):
    """The self-check differences -> [{kind, file, where, node, ansible, sentence, nodes, lines: [(node, its
    difference as the self-check says it)], wins: {node: its theirs_win entry}}], one per setting and values (or
    sentence) of the same kind, with the nodes that have it, in the order of _ORDER: a node's own address in its
    values as <its address>, a secret's values masked."""
    hand_files = _hand_files(read)
    by_name = dict((n["name"], n) for n in read)
    items, found = [], {}
    for name, c in sorted((self_check or {}).items()):
        address = (by_name.get(name) or {}).get("address")
        for d in c.get("differences") or []:
            for f in differences.read(d):
                winner = _winner(name, f.where, theirs_win) if f.where and f.sentence is None else None
                kind = _kind(f, by_name.get(name) or {}, hand_files.get(name, ()), winner)
                shown = [None if v is None else _its_address(v, address) for v in (f.node, f.ansible)]
                if f.where and any(hidden(f.where, v) for v in shown if v not in (None, differences.ABSENT)):
                    shown = [v if v in (None, differences.ABSENT, differences.PRESENT) else MASK for v in shown]
                key = (kind, f.file, f.where) + tuple(None if v is None else mask(v) for v in shown) + (
                    None if f.sentence is None else mask(_its_address(f.sentence, address)),)
                if key not in found:
                    found[key] = dict(zip(("kind", "file", "where", "node", "ansible", "sentence"), key),
                                      nodes=[], lines=[], wins={})
                    items.append(found[key])
                item = found[key]
                if name not in item["nodes"]:
                    item["nodes"].append(name)
                if (name, mask(d)) not in item["lines"]:
                    item["lines"].append((name, mask(d)))
                if winner:
                    item["wins"][name] = winner
    return sorted(items, key=lambda i: _ORDER.index(i["kind"]))


def _groups(items):
    """Items -> [(file, nodes, [items])]: one per file and set of nodes, in the order they come."""
    groups = []
    for item in items:
        nodes = _sorted(item["nodes"])
        entry = next((g for g in groups if g[0] == item["file"] and g[1] == nodes), None)
        if entry is None:
            groups.append((item["file"], nodes, [item]))
        else:
            entry[2].append(item)
    return groups


def _counted(items, word="setting"):
    """How many settings the items are: one per file and setting (a sentence one each)."""
    return out.plural(len(set((i["file"], i["where"] or i["sentence"]) for i in items)), word)


def _value_lines(label, text, width, suffix=""):
    """A side's value under its setting: its label in a column, the value wrapped under itself (never cut), a
    suffix after it (or under it when it does not fit)."""
    head = "      %s" % label.ljust(max(len(v) for v in VALUE_LABELS) + 2)
    room = max(20, width - len(head))
    lines = []
    for part in str(text).split("\n"):
        lines += textwrap.wrap(part, room, break_long_words=True, break_on_hyphens=False) or [part]
    lines = [(head if i == 0 else " " * len(head)) + line for i, line in enumerate(lines)]
    if suffix:
        if len(lines[-1]) + 3 + len(suffix) <= width:
            lines[-1] += "   " + suffix
        else:
            lines += fill_text(suffix, width, " " * len(head))
    return lines


def _suffix(layout, item):
    """What a file of yours gives instead, after Ansible's value: (cassandra_concurrent_reads = 16); its file in the
    way out."""
    shown = []
    for w in item["wins"].values():
        mine = next((y for y in layout.get("yours") or [] if y["node"] == w["node"] and y["key"] == w["key"]), None)
        text = "%s, in %s" % (w["key"], w["path"]) if mine is None or "yours" not in mine else "%s = %s" % (
            w["key"], value_shown(w["key"], mine["yours"], _plain))
        if text not in shown:
            shown.append(text)
    return "(%s)" % "; ".join(shown) if shown else ""


def _group_lines(layout, group, who, width):
    """A file and its nodes, then each setting that differs and its two values -> [line]."""
    name, nodes, items = group
    listed = re.sub(r" \(\d+ nodes?\)$", "", who(nodes))
    head = "%s %s %s    %s" % (unbreakable(name or "?"), DASH, unbreakable(out.plural(len(nodes), "node")), listed)
    lines = fill_text(head, width, "  ", "      ")
    for item in items:
        if item["sentence"] is not None and item["kind"] == _LAYOUT:
            continue  # (the section says it)
        if item["sentence"] is not None:
            lines += fill_text(item["sentence"], width, "    ", "  ")
            continue
        lines.append("    " + item["where"])
        lines += _value_lines(VALUE_LABELS[0], item["node"], width)
        lines += _value_lines(VALUE_LABELS[1], item["ansible"], width, _suffix(layout, item))
    return lines


def _ways_out(rows, width, review=""):
    """To pass: what to do, the option for it in a column (on its own line when it does not fit); under the row of
    -e import_strict=false, the command that reviews the change before applying it (review)."""
    column = max(len(text) for text, option in rows) + 2
    aligned = all(4 + column + len(option) <= width for text, option in rows if option)
    lines = ["  To pass:"]
    for text, option in rows:
        option = option.replace(out.NBSP, " ")
        if option and aligned:
            lines.append("    " + text.ljust(column) + option)
        else:
            lines += fill_text(text, width, "    ", "  ") + (["      " + option] if option else [])
        if review and option == _TAKE[1]:
            lines += ["      then review it before applying:"] + command_lines(review, width, "        ")
    return lines


def command_lines(command, width, indent):
    """A command to paste at indent: on one line when it fits, else cut between two arguments (an option and its
    value together), each line but the last ending with a backslash, the next ones 4 columns further in."""
    lines, line = [], indent
    words = out.command_words(command)
    for i, word in enumerate(words):
        if line.strip() and len(line) + 1 + len(word) + (2 if i < len(words) - 1 else 0) > width:
            lines.append(line + " \\")
            line = indent + "    "
        line += (" " if line.strip() else "") + word
    return lines + [line]


def _with_moved(read, f, members):
    """The files to keep for the hand edits of f on these nodes: f, and cassandra-env.sh with a JVM options file
    when cassandra-env.sh's lines were moved to variables (a JVM file kept, nothing of it is moved: they would be
    lost) -> [file]."""
    moved = [n for n in read if n["name"] in members and (n.get("moved") or n.get("rewritten"))]
    if moved and re.match(r"^jvm\d*-server\.options$", f):
        return ["cassandra-env.sh", f]
    return [f]


def _section(layout, kind, items, read, who, width, review=""):
    """A kind of differences: what it means and what apply_config would do, the files and their nodes with what
    differs, the ways out with their options -> [line]."""
    them = "it" if len(set((i["file"], i["where"] or i["sentence"]) for i in items)) == 1 else "them"
    nodes = []
    for i in items:
        nodes += [n for n in i["nodes"] if n not in nodes]
    files = []
    for i in items:
        files += [f for f in _with_moved(read, _real(i["file"]), i["nodes"]) if f not in files]
    has = "has" if them == "it" else "have"
    these = "this node" if len(nodes) == 1 else "these nodes"
    if kind == _HAND:
        said = "%s on %s %s no inventory variable: apply_config would change %s." % (
            _counted(items), these, has, them)
        rows = [("keep %s as %s %s" % (", ".join(files), these, _have(nodes, files)),
                 _keep_option(layout, *files)), _TAKE]
    elif kind == _UNREAD_FILE:
        majors = sorted(set(unread_by(n, f) for n in read if n["name"] in nodes for f in files) - set([""]))
        said = ("%s in %s, which Java %s on %s does not read: no effect while %s that Java, but apply_config"
                " would change %s." % (_counted(items), ", ".join(files), " and ".join(majors), these,
                                       "it runs" if len(nodes) == 1 else "they run", them))
        rows = [("keep %s as %s %s" % (", ".join(files), these, _have(nodes, files)), _keep_option(layout, *files)),
                ("or undo the edits on %s, then import again" % these, ""), _TAKE]
    elif kind == _YOURS:
        said = "%s: a file of yours gives another value: apply_config would write it." % _counted(items)
        rows = []
        for (path, key), shown in sorted(_yours_values(layout, items).items()):
            rows.append(("in %s: %s: %s, or remove that line, then import again" % (
                path, key, shown[0] if len(shown) == 1 and shown[0] is not None else "the node's value"), ""))
        rows.append(_TAKE)
    elif kind == _PARTS:
        parts = [p for p in KEPT_PARTS if p in set(_part_of(i) for i in items)]
        said = "%s outside the config files: the roles would change %s." % (_counted(items), them)
        # (a part in words may be plural, "the kernel settings": no pronoun for it)
        rows = [("keep %s as on %s" % (_part_words(parts), these),
                 _keep_option(layout, *parts)), ("take the change (the roles make it)", "-e import_strict=false")]
    elif kind == _LAYOUT:
        said = "%s: the same settings in another layout (no effect); apply_config would rewrite %s." % (
            _counted(items, "file"), them)
        rows = [("take the change (apply_config rewrites %s)" % them, "-e import_strict=false")]
    else:
        said = "%s that the import does not explain:" % _counted(items, "other difference")
        rows = [("change %s as the inventory has %s, then import again" % (these, "it" if len(nodes) == 1 else "them"),
                 ""), _TAKE]
    lines = fill_text(said, width, "  ") + [""]
    for group in _groups(items):
        lines += _group_lines(layout, group, who, width) + [""]
    return lines + _ways_out(rows, width, review)


def _have(nodes, things):
    """this node has it, these nodes have them..."""
    return "%s %s" % ("has" if len(nodes) == 1 else "have", "it" if len(things) == 1 else "them")


def _yours_values(layout, items):
    """{(your file, its variable): [the nodes' values]} of the differences a file of yours makes."""
    yours = {}
    for item in items:
        for w in item["wins"].values():
            found = next((y["value"] for y in layout.get("yours") or []
                          if y["node"] == w["node"] and y["key"] == w["key"]), None)
            shown = None if found is None else value_shown(w["key"], found, _plain)
            entry = yours.setdefault((w["path"], w["key"]), [])
            if shown not in entry:
                entry.append(shown)
    return yours


def _part_of(item):
    """The part (import_keep_hand_edits) a difference of the roles' parts belongs to: the finest one."""
    if item["file"] in _PART_OF_FILE:
        return _PART_OF_FILE[item["file"]]
    setting = item["where"] or ""
    return next((part for start, part in _OS_PARTS if setting.startswith(start)), "os")


def _differing(items):
    """The nodes the items are on."""
    nodes = []
    for i in items:
        nodes += [n for n in i["nodes"] if n not in nodes]
    return nodes


def _self_check_lines(layout, self_check, who, width, report_file="", error="", allow_unread=False, cwd=None,
                      inventory="", hosts=""):
    """A failed self-check -> (its verdict, [blocks of lines]): the differences by what the import establishes of
    their cause, each kind with what it means, its files and nodes, what differs, its ways out; the nodes not read;
    where the evidence is (report_file: report.txt, its details next to it); inventory, hosts: the review command's
    (apply_config --check --diff, under -e import_strict=false)."""
    nodes = layout.get("nodes") or []
    read = [n for n in nodes if boolean(n.get("read", False), strict=False)]
    unread = [n for n in nodes if n not in read] if not allow_unread or not read else []
    items = _self_check_items(read, self_check, layout.get("theirs_win"))
    differing = _differing(items)
    if differing:
        verdict = "the inventory does not reproduce %s yet" % out.plural(len(differing), "node")
    elif error:
        verdict = "it could not run"
    elif unread:
        verdict = "no node read" if not read else "%s not read, so not checked" % out.plural(len(unread), "node")
    else:
        verdict = "nothing says the inventory reproduces the nodes"
    blocks = []
    debug = "-e import_debug=true"
    review = out.command("apply_config", inventory=inventory or None, hosts=hosts or layout.get("cluster_group"),
                         extra=["--check", "--diff"], cwd=cwd)
    if error:
        blocks.append(fill_text(error[0].upper() + error[1:], width, "  ", "  ") + [""] + _ways_out(
            [("see the error (it may show passwords), fix it, then import again", debug)], width))
    kinds = [kind for kind in _ORDER if any(i["kind"] == kind for i in items)]
    # (several problems below, each with its own count of nodes: how they make the total, under the verdict)
    counted = [len(g[1]) for kind in kinds for g in _groups([i for i in items if i["kind"] == kind])]
    if len(counted) > 1 and len(differing) > 1:
        blocks.append(fill_text("%s nodes, counted by problem below" % " + ".join(str(c) for c in counted)
                                if sum(counted) == len(differing) else "some nodes in more than one problem below",
                                width, "  ", "  "))
    for kind in kinds:  # (the review command once: in the last kind's ways out)
        mine = [i for i in items if i["kind"] == kind]
        blocks.append(_section(layout, kind, mine, read, who, width, review if kind == kinds[-1] else ""))
    if unread:
        rows = [("start Cassandra or fix the access there, then import again", "")]
        if read:
            rows.append(("accept %s unchecked" % ("it" if len(unread) == 1 else "them"), "-e import_allow_unread=true"))
        names = ", ".join("%s (%s)" % (n["name"], n.get("reason") or "reason not recorded") for n in unread)
        said = "%s not read, so not checked: %s." % (out.plural(len(unread), "node"), names)
        blocks.append(fill_text(said, width, "  ", "  ") + [""] + _ways_out(rows, width))
    if not blocks:
        blocks.append(_ways_out([("import again to see what failed (it may show passwords)", debug)], width))
    evidence = []
    if report_file and items:
        details = re.sub(r"\.txt$", "", report_file) + ".details.txt"
        evidence = fill_text("Evidence (full paths, lines): %s" % unbreakable(
            "%s, SELF-CHECK" % out.path_from(details, cwd)), width, "  ", "  ")
    return verdict, blocks, evidence


@values_hidden
def cassandra_import_self_check_advice(layout, self_check, report_file="", error="", allow_unread=False, check=False,
                                       inventory="", hosts="", cwd=None, width=None):
    """layout: cassandra_inventory_layout's; self_check: {node: {differences, notes}}; report_file: the report
    (report.check.txt under --check); error: why the self-check could not run ('' : it ran); allow_unread:
    import_allow_unread (the nodes not read pass); check: --check; inventory, hosts: the review command's
    (apply_config --check --diff, under -e import_strict=false); cwd: paths from it; width: the lines fit in it (the
    terminal's by default, SCREEN_MOST at most) ->
    the lines of the run's stop on a failed self-check: "SELF-CHECK FAILED — the inventory does not reproduce 4
    nodes yet", then each kind of differences (what it means, its files and nodes, what differs, To pass: the
    options), what was written, where the evidence is; node lists by node_list (ranges). Blank lines between them.
    Secrets never shown."""
    width = int(width) if width else min(terminal_width(), SCREEN_MOST)
    data = report_sections(layout, self_check)  # (the report's node lists)
    groups, everyone = data["groups"], data["everyone"]
    verdict, blocks, evidence = _self_check_lines(
        layout, self_check, lambda m: who_text(m, everyone, groups, False), width, report_file=report_file, error=error,
        allow_unread=boolean(allow_unread, strict=False), cwd=cwd, inventory=inventory, hosts=hosts)
    lines = fill_text("SELF-CHECK FAILED %s %s" % (DASH, verdict), width, "", "  ")
    for i, block in enumerate(blocks):
        lines += ([] if i == 0 else [""]) + block
    return lines + [""] + fill_text("--check: the inventory not written" if boolean(check, strict=False)
                                    else "The inventory: written for inspection only, marked NOT VALID",
                                    width, "  ", "  ") + evidence


def report_sections(layout, self_check):
    """The data of the report's sections and the groups node lists are said by (the same for the screen, the report
    and the stop on a failed self-check): {settings, variable, edits, kept, left_groups, tuning, check_items,
    groups, everyone}."""
    nodes = layout.get("nodes") or []
    read = [n for n in nodes if boolean(n.get("read", False), strict=False)]
    from_yours = layout.get("from_yours") or {}
    keys = sorted({k for n in read for k in n.get("vars") or {} if k not in _NOT_SETTINGS}, key=vars_sort_key)
    pairs, variable = _settings_pairs(read, keys, from_yours)
    kept, left_groups, kept_parts = [], {}, {}
    for n in nodes:
        order = list(KEEP_SHORT)
        parts = list((n.get("keep") or {}).get(KEPT_PARTS_VAR) or [])
        if parts:
            kept_parts.setdefault(tuple(parts), []).append(n["name"])
        # (the switches of the parts kept by hand: said with them)
        by_hand = set(k for part in parts for k in KEPT_PARTS.get(part, {})) | set([KEPT_PARTS_VAR])
        for k, v in sorted((n.get("keep") or {}).items(),
                           key=lambda kv: (order.index(kv[0]) if kv[0] in order else 99, kv[0])):
            if k in by_hand:
                continue
            if k == "cassandra_config_keep_files":
                kept += [(n["name"], f) for f in v]
            elif k in KEEP:
                left_groups.setdefault(KEEP_SHORT.get(k, k), []).append(n["name"])
            else:
                left_groups.setdefault("%s: %s" % (k, _plain(v)), []).append(n["name"])
    tuning = _by_value([(n["name"],) + _os_pair(line) for n in read
                        for line in (n.get("os") or {}).get("lines") or []])
    return {"settings": _by_value(pairs), "variable": variable, "edits": _by_value(_hand_edit_rows(read)),
            "kept": kept, "left_groups": left_groups, "kept_parts": kept_parts, "tuning": tuning,
            "check_items": _self_check_items(read, self_check, layout.get("theirs_win")),
            # ("all" is every node of the cluster: a list of the nodes read says "all - n4" when n4 was not read)
            "groups": named_groups(nodes), "everyone": [n["name"] for n in nodes]}


# what every section of the report reads (built once by cassandra_import_report, with keywords):
# - layout: cassandra_inventory_layout's;
# - read, unread: its nodes read and not read; names: the names of those read; everyone: the name of every node;
# - groups: the groups a list of nodes is said by (named_groups); chains: {host: its groups, outermost first};
# - full: every node named in a list of nodes (the report; the screen shortens them); width: of the lines;
# - screen: the end of the run, not report.txt; check: --check; cwd: the paths are shown relative to it;
# - yours: the values of yours that differ;
# - said: the words already said in plain words (a set filled as the report goes, _say);
# - report_name: report.txt's path as shown; inventory, hosts: the -i and -e cassandra_hosts of the next commands;
# - when: the time the run started, as the head line shows it ('': not given); build: the "made by:" label ('').
_Report = namedtuple("_Report", "layout read unread names everyone groups chains full width screen check cwd"
                                " yours said report_name inventory hosts when build")


def _who(report, members, full=None):
    """The nodes members, in their shortest exact form (node_list)."""
    return node_list(members, report.everyone, report.groups, report.full if full is None else full)


def _say(report, name):
    """A setting or a file named, what it is for after it the first time (WORDS): "cassandra_num_tokens (how many
    slices of the data each node owns)"."""
    key = name.split(".")[0] if name.startswith("cassandra_") else name
    words = WORDS.get(key)
    if not words or key in report.said:
        return name
    report.said.add(key)
    return "%s (%s)" % (name, words)


def _place_of(report, key, node):
    """Where the inventory keeps key for the node: "host_vars", the path of a file of yours, "group_vars/<group>"
    (its most specific level that has it), "" when none."""
    layout = report.layout
    from_yours = layout.get("from_yours") or {}
    if key in (layout.get("host_vars") or {}).get(node, {}):
        return "host_vars"
    if key in from_yours.get(node, {}):
        return from_yours[node][key]["path"]
    return next(("group_vars/%s" % g for g in reversed(report.chains.get(node, []))
                 if key in (layout.get("group_vars") or {}).get(g, {})), "")


def _placed(report, key, members):
    """Where the inventory keeps key for these nodes (their most specific level that has it) -> text."""
    found = []
    for m in members:
        place = _place_of(report, key, m)
        if place and place not in found:
            found.append(place)
    groups_vars = [f for f in found if f.startswith("group_vars/")]
    if len(groups_vars) > 2:  # one per rack...: counted
        found = [f for f in found if f not in groups_vars[1:]]
        found[found.index(groups_vars[0])] = "group_vars/<group>/main.yml of %d groups" % len(groups_vars)
    # (the files: host_vars/<node>/main.yml of these nodes, group_vars/<group>/main.yml)
    return ", ".join("host_vars/<node>/main.yml" if f == "host_vars" else f + "/main.yml"
                     if f.startswith("group_vars/") and "/" not in f[len("group_vars/"):] else f for f in found)


def _inventory_changes(changes):
    """What changes in the inventory dir: changes (None: not known) -> (changed, removed, same: nothing changes),
    changed and removed None when not known."""
    changed = removed = None
    if changes is not None:
        changed, removed = list(changes.get("changed") or []), list(changes.get("removed") or [])
    return changed, removed, changed == [] and removed == []


# --- TODO: numbered steps -------------------------------------------------------------------------------------

# a step: what to do, why (in plain words), the command to copy ('' : none), what to check after
_Step = namedtuple("_Step", "title why run then")


def _todo_steps(report, allow_unread, self_check_ok, self_check_error, check_items, secrets_clear, leftovers,
                inventory_dir, more, in_git, strict=False):
    """The TODO steps, the most urgent first: the nodes not read, the settings their Cassandra rejects, the self-check
    that failed, your files that still win, the secrets written in clear, the files of an earlier import of an
    unknown cluster, the playbook's own (more: the CQL login) -> [_Step]. Paths from the current dir; the import
    command again with the report's inventory and hosts (as the next playbooks are run)."""
    again = unbreakable(out.command("import_cluster", inventory=report.inventory or None, hosts=report.hosts or None,
                                    extra=["-e import_force=true"], cwd=report.cwd))
    steps = _unread_step(report, again) if report.unread and not allow_unread else []
    steps += _not_settings_steps(report)
    if not self_check_ok and (self_check_error or check_items):
        steps.append(_self_check_step(report, self_check_error, check_items, strict))
    if report.layout.get("theirs_win"):
        steps.append(_Step(
            "Fix your own files that still win over the import",
            "Ansible would apply their value, not the node's: %s" % ", ".join(sorted(
                {"%s: %s (%s)" % (w["node"], w["key"], w["path"]) for w in report.layout["theirs_win"]})),
            "rename or fix them, then import again: %s" % again, "the next import no longer lists them"))
    if secrets_clear:
        steps.append(_secrets_step(report, secrets_clear, inventory_dir))
    if leftovers.get("unsure"):
        paths = " ".join(out.path_from(os.path.join(inventory_dir, f), report.cwd) for f in leftovers["unsure"])
        git = out.in_git_work_tree(inventory_dir) if in_git is None else in_git
        steps.append(_Step(
            "Is %s an old node of this cluster?" % ", ".join(leftovers["unsure"]),
            "an earlier import wrote it, for a cluster this import cannot tell. If it is an old node of this cluster,"
            " remove it; if not, leave it",
            unbreakable("%s %s" % ("git rm" if git else "rm", paths)),
            "the next import no longer lists it"))
    return steps + [_playbook_step(report, text) for text in more]


def _unread_step(report, again):
    """The TODO step of the nodes the import could not read -> [_Step]."""
    names = [n["name"] for n in report.unread]
    them = "it" if len(names) == 1 else "them"
    return [_Step(
        "Let the import read %s, then import again" % _who(report, names),
        "the import could not read %s (%s): the inventory has no settings of %s, and a playbook run on %s would"
        " give %s the cluster's settings, not %s own. Start Cassandra there, or fix how Ansible reaches %s" % (
            them, "; ".join("%s: %s" % (n["name"], n.get("reason") or "reason not recorded") for n in report.unread),
            them, them, them, "its" if len(names) == 1 else "their", them),
        again,
        "the head of the new report says every node was read (to import without %s instead, add %s)" % (
            them, unbreakable("-e import_allow_unread=true")))]


def _not_settings_steps(report):
    """A TODO step per group of settings their Cassandra rejects (the same keys and release) -> [_Step]."""
    steps = []
    for (keys, release), members in _not_settings(report.read):
        one = len(keys) == 1
        steps.append(_Step(
            "Remove %s from cassandra.yaml on %s" % (", ".join(keys), _who(report, members)),
            "Cassandra %s does not know %s. It runs fine now, but would not start again with %s after a restart; the"
            " import left %s out of the inventory" % (release, "this setting" if one else "these settings",
                                                      "it" if one else "them", "it" if one else "them"),
            "on each of these nodes, delete the %s %s from cassandra.yaml (in the config directory DETAILS names)" % (
                "line" if one else "lines", ", ".join(keys)),
            "the next import no longer lists %s" % ("it" if one else "them")))
    return steps


def _self_check_step(report, self_check_error, check_items, strict):
    """The TODO step of the self-check that failed -> _Step."""
    where = "SELF-CHECK, right below" if not report.screen else \
        "the SELF-CHECK FAILED block at the end of the run" if strict else "%s, SELF-CHECK" % report.report_name
    return _Step(
        "Make the self-check pass",
        self_check_error or "the inventory does not reproduce %s yet; what differs and why: %s" % (
            out.plural(len(_differing(check_items)), "node"), where),
        "choose one of the ways out it gives (To pass)" if check_items else "what %s says" % where,
        "the head of the next report says self-check passed")


def _secrets_step(report, secrets_clear, inventory_dir):
    """The TODO step of the passwords files written in clear text -> _Step."""
    paths = " ".join(out.path_from(os.path.join(inventory_dir, f), report.cwd) for f in secrets_clear)
    return _Step(
        "Encrypt the passwords file%s" % ("" if len(secrets_clear) == 1 else "s"),
        "%s in clear text there. ansible-vault asks for a new password (keep it safe): every playbook run on"
        " this inventory needs it from then on (--ask-vault-pass)" % (
            "the run without --check writes the passwords read on the nodes" if report.check
            else "the passwords read on the nodes are written"),
        unbreakable("ansible-vault encrypt %s" % paths),
        "%s shows $ANSIBLE_VAULT;1.1;AES256" % unbreakable("head -1 %s" % paths.split(" ", maxsplit=1)[0]))


def _playbook_step(report, text):
    """A step of the playbook's own (more): a text, or a step {title, why, run, then} (why, run: a text or rows); in
    its texts {nodes:<name>} is the step's nodes[name] in their short form, {command:<name>} its commands[name]
    ({playbook, extra}) as the next playbooks are run, never cut -> _Step."""
    if not isinstance(text, dict):
        return _Step(str(text), "", "", "")

    def field(step, key):
        value = step.get(key) or ""
        rows = [str(v) for v in value] if isinstance(value, list) else [str(value)]
        for name, members in (step.get("nodes") or {}).items():
            rows = [r.replace("{nodes:%s}" % name, _who(report, list(members))) for r in rows]
        for name, spec in (step.get("commands") or {}).items():
            command = unbreakable(out.command(spec.get("playbook"), inventory=report.inventory or None, hosts=report.hosts or None,
                                              extra=spec.get("extra") or [], cwd=report.cwd))
            rows = [r.replace("{command:%s}" % name, command) for r in rows]
        return rows if isinstance(value, list) else rows[0]
    return _Step(*[field(text, k) for k in _Step._fields])


# --- TODO steps of the playbook's own (todo, the "more" above): cqlsh, the CQL login ----------------------------

CQLSH_SPLIT = "cassandra_cqlsh_command "  # (the start of the read's error when it does not split: its quoting)


def cassandra_import_cqlsh_todo(nodes, hostvars, keep_hand_edits=False):
    """The import's nodes, hostvars, import_keep_hand_edits -> the TODO steps of the nodes whose cqlsh does not
    start (import_cluster_cqlsh_error, seen at the read): one to make it start (two ways out), one to fix a
    cassandra_cqlsh_command that does not split; [] when it starts everywhere. Node lists as {nodes:<key>}: broken,
    kept (cqlsh kept as it is by import_keep_hand_edits), quoting, and e1, e2... the nodes of each error."""
    errors = {}
    broken, kept, quoting = [], [], []
    for name in sorted((str(node["name"]) for node in nodes), key=str.lower):
        error = hostvars[name].get("import_cluster_cqlsh_error", "") if name in hostvars else ""
        if not error:
            continue
        errors[name] = error
        if re.match(CQLSH_SPLIT, error):
            quoting.append(name)
        else:
            broken.append(name)
            if "cqlsh" in keep_parts_option(keep_hand_edits):
                kept.append(name)
    nodes_of = {"broken": broken, "kept": kept, "quoting": quoting}
    rows = []
    for i, error in enumerate(out.unique_ignoring_case([errors[name] for name in broken + quoting]), 1):
        nodes_of["e%d" % i] = [name for name in broken + quoting if errors[name] == error]
        rows.append("{nodes:e%d}: %s" % (i, error))
    steps = []
    if broken:
        keep_again = ("import again without cqlsh in import_keep_hand_edits (this import keeps it as it is on"
                      " {nodes:kept}: cassandra_cqlsh_python_manage false), then " if kept else "")
        steps.append({
            "title": "Make cqlsh start on {nodes:broken}", "nodes": nodes_of,
            "commands": {"create": {"playbook": "create_cluster", "extra": ["--check", "--diff"]}},
            "why": [row for row in rows if not re.search(": " + CQLSH_SPLIT, row)]
            + ["the playbooks that read the schema run cqlsh (cassandra_cqlsh_command, as root)"],
            "run": ["a cqlsh installed elsewhere on the nodes (e.g. a virtualenv): set cassandra_cqlsh_command: <its full"
                    " path> in group_vars (the playbooks run it as root: a file only root can write)",
                    "no other cqlsh: " + keep_again + "run {command:create}, then the same without --check --diff: on a"
                    " running cluster it installs what is missing (a Python cqlsh runs with, the cqlshlib of the package"
                    " linked into it) and writes what differs from the inventory (its --check --diff above shows it)"],
            "then": "as root on those nodes, cassandra_cqlsh_command with --version starts; the next import has no such"
                    " step"})
    if quoting:
        steps.append({
            "title": "Fix cassandra_cqlsh_command for {nodes:quoting}", "nodes": nodes_of,
            "why": [row for row in rows if re.search(": " + CQLSH_SPLIT, row)],
            "run": "fix its quoting or give it a value: it is split as a shell splits words (shlex), the first word the"
                   " program",
            "then": "the next import has no such step"})
    return steps


def cassandra_import_cql_todo(login, cql_on, own, cluster_group, read_from, check_mode, confirm=True):
    """What is left to do about the CQL login (TODO texts, [] for none). login: cassandra_cql_login (state: ok,
    refused, unchecked, not_asked, none; asked: typed at this run; user, password, why); cql_on: CQL authentication on
    a node read; own: {user, password} an earlier import of this cluster wrote; cluster_group; read_from: the node it
    was checked on; check_mode; confirm: cassandra_operation_confirm."""
    state = login.get("state", "")
    asked = login.get("asked", False)
    set_it = ("set cassandra_cql_username and cassandra_cql_password (the password vaulted) in group_vars/%s/ (this"
              " import wrote it)" % cluster_group)
    if cql_on and own["user"] and not asked \
            and (login.get("user", "") != own["user"] or login.get("password", "") != own["password"]):
        return ["CQL login: the one given (cassandra_cql_username %s, %s) is not the one the import keeps in group_vars/%s/"
                " (kept): remove it there to use yours only" % (login.get("user", ""), state, cluster_group)]
    if not cql_on or state == "ok":
        return []
    if state == "refused" and not asked:
        where = ("the import keeps them (group_vars/%s/), or remove them there and import again on a terminal"
                 % cluster_group if login["user"] == own["user"] and login["password"] == own["password"]
                 else "you set them")
        return ["CQL login refused by %s (cassandra_cql_username %s): fix cassandra_cql_username and"
                " cassandra_cql_password where %s" % (read_from, login["user"], where)]
    if state == "refused":
        return ["CQL login: 3 logins refused by %s, none written: import again, or %s" % (read_from, set_it)]
    if state == "unchecked":
        return ["CQL login %s not checked (%s)%s: check it with cqlsh"
                % (login["user"], login["why"], ", written as typed" if login["asked"] else "")]
    if check_mode:
        return ["CQL login: asked at the real import (authentication is on), then written to the inventory (password"
                " in secrets.yml)"]
    if state == "not_asked" and to_bool(confirm):
        return ["CQL login: asked at the import that passes the self-check (authentication is on), then written to"
                " the inventory (password in secrets.yml)"]
    how = ("none typed: import again to type one" if state == "none"
           else "not asked (cassandra_operation_confirm false): import again without it, on a terminal"
           if state == "not_asked" else "import again on a terminal, it asks for it")
    return ["CQL authentication is on and no CQL login is set (the operations that read the replication need one): "
            "%s, or %s" % (how, set_it)]


def _step_lines(number, step, width):
    """A TODO step: its title, why (rows: one each), what to run (several ways out: a row each, (a), (b)...), what
    to check."""
    lines = fill_text("%d. %s" % (number, step.title), width, "  ", "   ")
    whys = [("", text) for text in (step.why if isinstance(step.why, list) else [step.why])]
    runs = [("run:    ", step.run)] if not isinstance(step.run, list) else [
        ("run:    " if i == 0 else " " * 8, "(%s) %s" % ("abcdefgh"[i], text)) for i, text in enumerate(step.run)]
    for label, text in whys + runs + [("check:  ", step.then)]:
        if text:
            lines += fill_text(label + text, width, "     ", " " * (len(label) + (4 if text.startswith("(") else 0)))
    return lines


# --- TO REVIEW: entries of two lines ---------------------------------------------------------------------------

# a kind of TO REVIEW entries: its name in the head's counts (singular, plural), its title, what it means
_Kind = namedtuple("_Kind", "one many title about")
HAND = _Kind("hand-edit entry", "hand-edit entries", "Hand edits",  # (an entry may count several edits: "10 edits")
             "lines changed by hand in a config file that no inventory variable carries; apply_config (the playbook"
             " that writes the config files) would put the file back as the collection writes it (nothing changes on"
             " the nodes until it runs)")
KEPT = _Kind("file left as is", "files left as is", "Files left as is",
             "config files Ansible leaves as each node has them (cassandra_config_keep_files); their hand edits stay,"
             " and a change of the inventory does not reach them")
MOVED = _Kind("hand edit moved", "hand edits moved", "Hand edits moved to variables",
              "lines added by hand to cassandra-env.sh or a jvm options file that now come from variables; Java gets the"
              " same options, but"
              " the next apply_config rewrites the file (whether the node restarts: apply_config --check, WHAT"
              " HAPPENS)")
TO_CHECK = _Kind("thing worth a look", "things worth a look", "Worth a look",
                 "values that work but deserve a look; each says why and what to do")
DIFFERS = _Kind("setting that differs between nodes", "settings that differ between nodes",
                "Settings that differ between nodes",
                "the nodes do not all have the same value; often on purpose (machines of other sizes), sometimes a"
                " leftover")
UNREAD = _Kind("node not read", "nodes not read", "Nodes not read",
               "accepted as they are (import_allow_unread): their settings are not in the inventory")


def _entry(report, what, members, todo):
    """An entry: what and on which nodes, then what to do -> [two lines] (a longer text goes on, further in)."""
    who = _who(report, members) if members else ""
    lines = fill_text("%s   %s" % (what, unbreakable(who) if len(who) <= 40 else who) if members else what,
                      report.width, "    ", "  ")
    return lines + (fill_text(todo, report.width, "      ") if todo else []) + [""]  # (a blank line between entries)


# the files that take your own template or a piece of it (cassandra_config_template_overrides, _snippets)
SNIPPET_FILES = ("cassandra-env.sh", "logback.xml")


def _hand_entries(report, edits, check_items, below):
    """Hand edits: one entry per file, its nodes, then what differs (the self-check's settings and values, else the
    edit's setting and value, or its count); below: the self-check's lines are in this output already (then
    named, not shown again); then the ways to keep, carry or drop them, once -> (how many entries, [line])."""
    files, replace = _hand_by_file(report, edits)
    lines = []
    for what, members in replace:
        lines += _entry(report, what, members, "a replace flag: remove it, see Settings to review")
    where = "SELF-CHECK, under TODO" if not report.screen else "the SELF-CHECK FAILED block, at the end of the run"
    for f, members, texts in files:
        found = [i for i in check_items if i["kind"] in (_HAND, _UNREAD_FILE) and _real(i["file"]) == f]
        lines += fill_text("%s    %s" % (_say(report, f), unbreakable(re.sub(r" \(\d+ nodes?\)$", "", _who(report, members)))),
                           report.width, "    ", "    ")
        if found and below:
            lines += fill_text("%s no variable carries: %s" % (_counted(found), where), report.width, "      ")
        elif found:
            for group in _groups(found):
                lines += ["  " + line for line in _group_lines(report.layout, group, lambda m: _who(report, m),
                                                               report.width)[1:]]
        else:
            for text, nodes in texts:
                lines += fill_text("%s   %s" % (text, unbreakable(_who(report, nodes))) if len(texts) > 1 else text,
                                   report.width, "      ", "  ")
        lines.append("")
    if files:
        lines += _hand_ways_out(report, files)
    return len(files) + len(replace), lines


def _hand_by_file(report, edits):
    """The hand edits by file: [(file, its nodes, [(setting: value, its nodes)])], and the replace flags apart
    (never to keep: under Settings to review) [(what, its nodes)]."""
    files, replace = [], []
    for name, values in edits:
        f, dummy, setting = name.partition(" ")
        for text, members in values:
            if REPLACE.search(text):  # (never to keep: under Settings to review)
                replace.append(("%s %s: %s" % (_say(report, f), setting, _short(text)) if setting else
                                "%s: %s" % (_say(report, f), _short(text)), members))
                continue
            entry = next((e for e in files if e[0] == f), None)
            if entry is None:
                entry = (f, [], [])
                files.append(entry)
            entry[1].extend(m for m in members if m not in entry[1])
            entry[2].append(("%s: %s" % (setting, _short(text)) if setting else _short(text), members))
    return files, replace


def _hand_ways_out(report, files):
    """Under the hand edits, once: how to keep them, carry them in the inventory or drop them -> [line]."""
    names = [g for f, members, dummy in files for g in _with_moved(report.read, f, members)]
    snippets = [f for f, dummy, dummy2 in files if f in SNIPPET_FILES]
    everyone = set(m for dummy, members, dummy2 in files for m in members)
    lines = _ways_out([("to keep them as %s %s them" % ("this node" if len(everyone) == 1 else "the nodes",
                                                        "has" if len(everyone) == 1 else "have"),
                        _keep_option(report.layout, *names))], report.width)[1:]
    names_of = [f for f, dummy, dummy2 in files]
    ways = []
    if snippets:
        ways.append("a template piece for the end of %s%s (cassandra_config_template_snippets), or your own"
                    " template of the file (cassandra_config_template_overrides)" % (
                        " or ".join(snippets), " or for appenders before <root>" if "logback.xml" in snippets else ""))
    if any(re.match(r"^jvm\d*-server\.options$", f) for f in names_of):
        ways.append("cassandra_jvm*_extra_options for a JVM option")
    if "cassandra.yaml" in names_of:
        ways.append("cassandra_extra_settings for a cassandra.yaml setting")
    ways = ways or ["a variable of yours, or your own template of the file (cassandra_config_template_overrides)"]
    lines += fill_text("to carry them in the inventory instead: %s; then import again" % "; ".join(ways),
                       report.width, "    ", "  ")
    lines += fill_text("to drop them: undo them on %s, then import again" % (
        "this node" if len(everyone) == 1 else "the nodes"), report.width, "    ", "  ")
    lines += fill_text("their lines, node by node: %s, DETAILS" % unbreakable(
        re.sub(r"\.txt$", "", report.report_name) + ".details.txt"), report.width, "    ", "  ")
    lines.append("")
    return lines


def _hand_extra(report):
    """Under the hand edits: the layout-only ones counted, why cassandra-env.sh's lines stay hand edits."""
    lines = []
    layout_only = sum(len(n.get("normalized") or []) + len(n.get("comments") or []) for n in report.read)
    if layout_only:
        lines += fill_text("also %s of the layout only (spacing, order, comments): no effect, listed under DETAILS"
                           % out.plural(layout_only, "edit"), report.width, "    ")
    not_moved = {}
    for n in report.read:
        if n.get("not_moved"):
            not_moved.setdefault(n["not_moved"], []).append(n["name"])
    for why, members in sorted(not_moved.items()):
        lines += _entry(report, "cassandra-env.sh JVM_OPTS lines and heap, not moved to variables", members, why)
    return lines


def _kept_entries(report, kept):
    """Files left as is: one entry per file, its nodes, then how to give it back to Ansible, step by step (the
    variables that carry its edits and where they go; the line to remove; the check; the run) -> [line]."""
    from ansible_collections.community.cassandra.plugins.filter.cassandra_import_convergence import kept_plan
    cluster = report.layout["cluster_group"]
    entries = []
    for plan in kept_plan(report.layout, report.inventory, report.hosts, report.cwd):
        nodes, name = plan["nodes"], plan["file"]
        entries += fill_text("%s   %s" % (_say(report, name), unbreakable(_who(report, nodes))), report.width, "    ",
                             "  ")
        if report.screen:  # (the steps in report.txt)
            continue
        everyone = sorted(nodes) == sorted(report.names)
        hosts = "host_vars/%s/main.yml" % nodes[0] if len(nodes) == 1 else \
            "host_vars/<node>/main.yml of %s" % out.plural(len(nodes), "node")
        if plan.get("unread"):
            # (bin/cassandra passes on the options of its Java's file only)
            entries += fill_text("not read by the Java %s runs (observed: Java %s)" % (
                nodes[0] if len(nodes) == 1 else "these nodes", plan["unread"]), report.width, "      ", "  ")
            entries += fill_text("its edits have no effect on the running JVM: no variable carries them", report.width,
                                 "      ", "  ")
        elif plan["loose"] and not plan["set"] and not plan["per_node"]:
            entries += fill_text("%s that no variable carries (each under DETAILS): Ansible leaves the file as each"
                                 " node has it; nothing to do while they are wanted" % out.plural(plan["loose"], "edit"),
                                 report.width, "      ", "  ")
            entries += [""]
            continue
        steps = []
        if plan["loose"]:
            steps.append("undo on the nodes the %s no variable carries (each under DETAILS), or keep the file as it is"
                         % out.plural(plan["loose"], "edit"))
        if plan["set"]:
            steps.append("in %s: %s" % ("group_vars/%s/main.yml" % cluster if everyone else hosts,
                                        ", ".join("%s: %s" % (k, v) for k, v in plan["set"])))
        for variable, value in plan["per_node"]:
            steps.append("in %s: %s: %s" % (hosts, variable, value))
        steps.append("in %s: remove %s from cassandra_config_keep_files" % (hosts, name))
        steps.append("check: %s %s what its diff still shows, Ansible would undo"
                     % (unbreakable(plan["check"]), ARROW_RIGHT))
        steps.append("the same without --check: it writes %s%s; the restarts: its WHAT HAPPENS" % (
            name, " (the same Java options: their Java does not read it)" if plan.get("unread") else ""))
        entries += fill_text("to give it back to Ansible%s:" % (
            " (%s: already given)" % ", ".join(plan["already"]) if plan["already"] else ""), report.width, "      ", "  ")
        for i, step in enumerate(steps):
            entries += fill_text("%d. %s" % (i + 1, step), report.width, "        ", "   ")
        entries += [""]
    return entries


# what the import's *_install: false (and the hold) mean: a package the nodes do not have, not a part Ansible leaves
INSTALLED = {"cassandra_install_tools: False": "cassandra-tools", "cassandra_install_jemalloc: False": "jemalloc",
             "cassandra_dsbulk_install: False": "DSBulk"}


def _left_kind(label):
    """A label of left_groups -> managed (a KEEP switch, *_manage: false: left as the node has it), installed (a
    *_install: false: a package the nodes do not have, not installed), hold (cassandra_package_hold: false), value
    (another variable, set to what the node has: cassandra_log_dir: /x)."""
    if label in INSTALLED:
        return "installed"
    if label.startswith("cassandra_package_hold"):
        return "hold"
    return "managed" if label in KEEP or label in KEEP_SHORT.values() else "value"


def _part_words(parts):
    """The parts kept, in words: "the kernel settings and the firewall", "swap, time sync and the firewall"."""
    words = [KEPT_PART_WORDS[p] for p in parts]
    return " and ".join([", ".join(words[:-1]), words[-1]] if len(words) > 1 else words)


def _kept_parts_lines(report):
    """The parts import_keep_hand_edits kept as the nodes have them, one entry per set of parts and nodes: what the
    roles leave, how to give them to Ansible."""
    lines = []
    for parts, members in sorted(report_sections(report.layout, {})["kept_parts"].items()):
        option = unbreakable("import_keep_hand_edits=" + ",".join(parts))
        lines += fill_text("%s (%s)   %s" % (", ".join(parts), option, unbreakable(_who(report, members))),
                           report.width, "    ", "  ")
        lines += fill_text("the roles leave %s as they are; to give %s to Ansible: import again without %s in"
                           " import_keep_hand_edits (the self-check then says what the roles would change)" % (
                               _part_words(parts), "them" if len(parts) > 1 else "it",
                               "them" if len(parts) > 1 else "it"),
                           report.width, "      ", "  ")
    return lines


def _no_effect_lines(report, self_check):
    """What the roles would write on the nodes with no effect on their values (the self-check's notes "no effect"):
    apply_config says it changed them; one line per file or value and its nodes."""
    found = {}
    for name, check in sorted((self_check or {}).items()):
        for note in check.get("notes") or []:
            if note.endswith(NO_EFFECT_NOTE):
                found.setdefault(note[:-len(NO_EFFECT_NOTE)], []).append(name)
    width = min(report.width, SYNC_WIDTH)  # (one fact per line, its nodes on the next one)
    return [line for text, members in found.items()
            for line in fill_text(text, width, "    ", "  ") + fill_text(_who(report, members), width, "      ", "  ")]


def _left_alone_lines(report):
    """What Ansible leaves as each node has it (the *_manage: false the import wrote), one line per set of nodes;
    apart, the packages it does not install there because the nodes have none (*_install: false), and a hold."""
    by_nodes = {}
    for label, members in report_sections(report.layout, {})["left_groups"].items():
        if not label.startswith("cassandra_config_keep_files"):
            by_nodes.setdefault((_left_kind(label), tuple(sorted(members))), []).append(INSTALLED.get(label, label))
    said = {"managed": "not managed by Ansible here: %s",
            "installed": "not installed by Ansible here, as these nodes have none (true installs it): %s",
            "hold": "the packages not held by Ansible here (apt): %s",
            "value": "set to what these nodes have: %s"}
    order = ["managed", "installed", "hold", "value"]
    return [line for (kind, members), labels in sorted(by_nodes.items(), key=lambda kv: order.index(kv[0][0]))
            for line in fill_text("%s   %s" % (said[kind] % ", ".join(labels), unbreakable(_who(report, list(members)))),
                                  report.width, "    ", "  ")]


def _moved_entries(report):
    moved = _by_value([(n["name"],) + tuple(line.split(" -> ", 1)) for n in report.read
                       for line in n.get("moved") or [] if " -> " in line])
    entries = []
    for where, values in moved:
        for variable, members in values:
            files = sorted(set(f for n in report.read if n["name"] in members for f in n.get("rewritten") or []))
            entries += _entry(report, "%s -> %s" % (where, variable), members,
                              "nothing to do now; the next apply_config rewrites %s in the collection's layout (same"
                              " Java options; whether the nodes restart: apply_config --check, WHAT HAPPENS)"
                              % (", ".join(files) or "cassandra-env.sh"))
    javas = sorted(set(v for n in report.read for line in n.get("moved") or [] if " -> " in line
                       for v in re.findall(r"\bcassandra_jvm\d+_extra_options\b", line.split(" -> ", 1)[1])))
    if javas:
        entries += fill_text("%s: read by that Java only; after update_java, move them to the new Java's"
                             % ", ".join(javas), report.width, "    ")
    return entries


# a finding's fix made in the inventory, which apply_config writes to the nodes
_BY_APPLY_CONFIG = re.compile(r"^(set |remove cassandra_|lower cassandra_|change -Xmx in cassandra_jvm)")


def _to_check_entries(report):
    """Settings to review: the suspicious ones, the JVM options worth a look, the values of yours kept as found, what
    was not compared -> (how many, [entry lines])."""
    layout, read = report.layout, report.read
    entries, count = [], 0
    found = suspicious(dict((n["name"], dict(n.get("vars") or {}, **{SUSPICIOUS_LINES: [
        e[4:] for e in n.get("hand_edits") or [] if e.startswith("  + ")]})) for n in read), [n["name"] for n in read])
    for row, names, text, fix in found:  # (an entry as the others: what, its nodes after it, then what to do)
        count += 1
        dummy, todo = finding_lines(row, names, text, fix)
        if report.screen:  # (how to keep it on purpose: report.txt)
            todo = todo.split("; kept on purpose: ")[0]
        todo = todo.strip()
        if _BY_APPLY_CONFIG.match(todo) and "cassandra_authenticator" not in todo:  # (who gets the change: these nodes too, not only the ones added later)
            who = "these nodes change at their next apply_config" if todo.startswith("remove ") \
                else "these nodes get it at their next apply_config, nodes added later too"
            todo = todo.replace("; kept on purpose: ", "; %s; kept on purpose: " % who, 1) \
                if "; kept on purpose: " in todo else todo + "; " + who
        entries += _entry(report, text.replace(" on {nodes}", "").replace("{nodes}", "these nodes"), names,
                          todo.strip())
    for text, members, todo in _os_findings(report):
        count += 1
        entries += _entry(report, text, members, todo)
    for text, members in _jvm_warnings(read):
        count += 1
        option, sep, rest = text.partition("): ")
        entries += _entry(report, option + ")" if sep else text, members, rest)
    for (key, yours), values in _yours_rows(report):
        for value, members in values:
            count += 1
            entries += _entry(report, "%s: %s, yours: %s" % (_say(report, key), value, yours), members,
                              "kept as the nodes have it (in %s); to apply yours, delete it there, then apply_config"
                              % (_placed(report, key, members) or "?"))
    for path, name in layout.get("removed_in_yours") or []:
        count += 1
        entries += _entry(report, "%s in %s (yours): no longer read" % (name, path), None,
                          "the import wrote these lines in snippets (cassandra_config_template_snippets): remove %s"
                          " from %s; the playbooks refuse it until then" % (name, path))
    if layout.get("not_compared"):
        count += 1
        entries += _entry(report, "not compared with the nodes: %s" % ", ".join(layout["not_compared"]), None,
                          "your files set them with a template the import cannot work out, or a vaulted value, or"
                          " their default is not known here: check them on the nodes yourself")
    if layout.get("unread_files"):
        count += 1
        entries += _entry(report, "your vaulted files not read: %s" % ", ".join(layout["unread_files"]), None,
                          "no vault password was given, so their values are not compared with the nodes: import"
                          " again with --ask-vault-pass")
    return count, entries


_THP_ON = re.compile(r"^THP now: enabled (always|madvise)\b")
_THP_BY = re.compile(r"^THP set by (.+) \(not executable\)$")
_READAHEAD = re.compile(r"^(?:device|disk) .*, SSD\): read_ahead_kb (\d+)")  # (a label may hold parentheses)
_TUNED_DISK = re.compile(r"^tuned (\S+) \[disk\]: readahead=>?(\d+)")
_TUNED_PROFILE = re.compile(r"^tuned: profile (\S+)")
READAHEAD_MOST = 64  # KB: more on a data SSD is said (cassandra_linux writes 4)


def _restart_finding(n, from_yours=None):
    """A node whose unit's Restart= is not the one the inventory gives cassandra_service_restart -> (finding, what
    to do); None when they are the same (the import carries the node's), or the unit was not read. from_yours: the
    layout's (a value one of your files gives as the node has it: not in its variables)."""
    restart = str((n.get("unit") or {}).get("restart") or "")
    default = role_file("cassandra_service").get("cassandra_service_restart", "no")
    yours = ((from_yours or {}).get(n["name"]) or {}).get("cassandra_service_restart") or {}
    ours = str((n.get("vars") or {}).get("cassandra_service_restart", yours.get("value", default)))
    if not restart or restart == ours:
        return None
    does = "; ".join("Restart=%s: %s" % (v, RESTART_DOES.get(v, "see systemd.service(5)")) for v in (restart, ours))
    kept = "cassandra_service_unit_manage" in (n.get("keep") or {})
    return ("Restart=%s in Cassandra's systemd unit, cassandra_service_restart: %s in the inventory" % (restart, ours),
            "systemd, not Ansible, restarts Cassandra, by the unit's Restart=; %s; %s" % (
                does, "this node keeps its own unit (cassandra_service_unit_manage: false): cassandra_service_restart"
                      " does not change it" if kept else
                "the next run of cassandra_service writes Restart=%s in the unit" % ours))


def _os_findings(report):
    """What the import observed on the nodes that is worth a look, beyond their settings: transparent huge pages
    on, a large read-ahead on the data SSDs, a unit's Restart= other than the inventory's, Medusa installed and not
    set up -> [(finding, [nodes], what to do)], the same finding on several nodes once."""
    found = {}

    def add(text, todo, name):
        found.setdefault((text, todo), []).append(name)

    for n in report.read:
        lines = (n.get("os") or {}).get("lines") or []
        # (cassandra_linux_manage: false, a node not read or kept by you: Ansible leaves its OS settings; else the
        # import wrote what the node has, kept by cassandra_linux)
        left = "cassandra_linux_manage" in (n.get("keep") or {})
        node_vars = n.get("vars") or {}

        def who(variable, value):
            if left:
                return ("; these nodes: Ansible leaves their OS settings (cassandra_linux_manage: false), change it on"
                        " them by hand; nodes added later: cassandra_linux sets it")
            if variable in node_vars or variable in (n.get("keep") or {}):
                return ("; the inventory keeps it as these nodes have it (%s), nodes added later too; to change it:"
                        " %s, then apply_config" % (variable, value))
            return "; these nodes get it at their next run of cassandra_linux, nodes added later too"
        thp = next((m.group(1) for m in map(_THP_ON.match, lines) if m), "")
        if thp:
            script = next((m.group(1) for m in map(_THP_BY.match, lines) if m), "")
            add("transparent huge pages enabled %s%s" % (
                thp, ", set by %s, which is not executable" % script if script else ""),
                "Cassandra wants them off (never), as cassandra_linux sets them"
                + who("cassandra_linux_thp_enabled", "cassandra_linux_thp_enabled: never"), n["name"])
        ahead = sorted(set(int(m.group(1)) for m in map(_READAHEAD.match, lines) if m and int(m.group(1)) > READAHEAD_MOST))
        if ahead:
            tuned = next((m for m in map(_TUNED_DISK.match, lines) if m), None)
            profile = next((m.group(1) for m in map(_TUNED_PROFILE.match, lines) if m), "")
            add("read-ahead %s KB on the data SSDs (cassandra_linux: 4)%s" % (
                "/".join(str(a) for a in ahead),
                ", and tuned (profile %s) sets readahead=>%s at each start" % (profile, tuned.group(2))
                if tuned and profile else ""),
                "a large read-ahead fills the page cache with data no read asked for" + (
                    "; tuned would set it again: a tuned profile of your own without it" if tuned else "")
                + who("cassandra_data_readahead_kb" if "cassandra_data_readahead_kb" in node_vars
                      else "cassandra_data_disk_tuning", "cassandra_data_readahead_kb: 4"),
                n["name"])
        restart = _restart_finding(n, report.layout.get("from_yours"))
        if restart:
            add(restart[0], restart[1], n["name"])
        medusa = n.get("medusa") or {}
        if medusa.get("install") and not medusa.get("ini"):
            add("Medusa installed, no /etc/medusa/medusa.ini: it is not set up there",
                "nothing to do if the backups are made another way; cassandra_medusa sets it up", n["name"])
    return [(text, members, todo) for (text, todo), members in found.items()]


def _yours_rows(report):
    """The values of yours a node does not have -> [((key, "value (file)"), [(the node's value, [nodes])])]."""
    def yours_text(y):
        return "%s (%s)" % (SECRET if hidden(y["key"], y["yours"]) else _short(_plain(y["yours"])),
                            y["path"])
    return _by_value([(y["node"], (y["key"], yours_text(y)), "(in secrets.yml)" if hidden(y["key"], y["value"])
                       else _short(_plain(y["value"]))) for y in report.yours])


def _differs(report, settings):
    """The settings whose value differs between the nodes read (not one per node by nature, nor one of yours: under
    Settings to review) -> [(setting, [(value, [nodes])])], most nodes first."""
    yours = set(y["key"] for y in report.yours)
    return [(path, sorted(values, key=lambda v: (-len(v[1]), v[0]))) for path, values in settings
            if len(values) > 1 and _variable(path) not in PER_NODE_KEYS + tuple(yours)]


def _variable(path):
    return path.split(".")[0]


def _places(report):
    """{node: "dc1/rack1"} of the nodes read: the groups of nodes said by them."""
    return dict((n["name"], "%s/%s" % (n["dc"], n.get("rack") or "?")) for n in report.layout.get("nodes") or []
                if n.get("dc"))


def _where_word(place):
    """Where the import writes a value for a node, in a word: host_vars, the group of its group_vars, a file of
    yours by its name."""
    return place[len("group_vars/"):] if place.startswith("group_vars/") else os.path.basename(place) or "default"


def _differs_table(report, differs):
    """The settings that differ in the change format (plugin_utils/cassandra_changes.py): value (the nodes' one, the
    import writes it as it is; the collection's default's on the nodes that leave it to it) | where (host_vars, a
    group, a file of yours, default) | nodes, then the groups of nodes; on the screen, a value per node (more than 5
    nodes with one of their own) one row."""
    groups, rows = changes.Groups(report.everyone, _places(report)), []
    for path, values in differs:
        own = [(v, m) for v, m in values if len(m) == 1 and v not in (COLLECTION_DEFAULT, "(not set)")]
        own = own if report.screen and len(own) > 5 else []
        shown = []
        for value, members in values:
            if (value, members) not in own:  # (the nodes on the collection's default: its value)
                found = _defaults_of(report, path, members) if value == COLLECTION_DEFAULT else [(value, members)]
                shown += [(_shown_value(v, path), m) for v, m in found]
        if own:
            shown.append(("%d values, one per node (each in the report)" % len(own), [n for dummy, m in own for n in m]))
        for i, (value, members) in enumerate(shown):
            where = sorted(set(_where_word(_place_of(report, _variable(path), m)) for m in members))
            where = where[0] if len(where) == 1 else "%d places" % len(where)  # (each: the report's "set in")
            rows.append(changes.Row(path if i == 0 else "", [value, where], groups.label(members)))
        line = changes.line_of(_variable(path))[1]
        rows[-1].lines = [("", line)] if line else []
    return changes.screen(("value", "where", "nodes"), rows, groups, min(report.width, changes.WIDTH), "    ",
                          plain=(1,))


NOT_KNOWN = "(no default)"  # a variable the collection gives no default
NODE_FACTS = "(from node facts)"  # a default made of the node's facts: worked out on the node
RUN_VARS = "(set during run)"  # a default made of what a run works out (a Java tarball's entry)
WHY_NOT_KNOWN = (NOT_KNOWN, NODE_FACTS, RUN_VARS)
SECRET = "(a secret)"  # a secret's default, never shown


@functools.lru_cache(maxsize=None)
def _display_env():
    """A sandbox with Ansible's core filters (| bool...), for the screen's defaults only."""
    env = jinja2.sandbox.SandboxedEnvironment(undefined=jinja2.StrictUndefined)
    env.filters.update(ansible_filters.FilterModule().filters())
    return env


def _shown_default(key, values):
    """key's collection default on a node with values, as the screen says it: the import's (resolved), else its
    templates rendered with Ansible's core filters (| bool), for the screen only (where the import writes a value is
    resolved's, left as it is) -> the value, or why it is not known here (NOT_KNOWN, NODE_FACTS, RUN_VARS)."""
    value = resolved(key, values, roles_defaults())
    if value is not MISSING:
        return value
    if key not in roles_defaults():
        return NOT_KNOWN
    value, known = roles_defaults()[key], dict(roles_vars(), **dict(roles_defaults(), **values))
    for dummy in range(5):  # (a default made of other ones)
        if not templated(value):
            return value
        try:
            value = _display_env().from_string(value).render(**known)
        except jinja2.UndefinedError as e:
            return NODE_FACTS if "ansible_facts" in str(e) else RUN_VARS
        except Exception:  # pylint: disable=broad-except
            return RUN_VARS
        try:
            value = ast.literal_eval(value)  # ("True" -> True, as Ansible's templating)
        except (ValueError, SyntaxError):
            pass
    return RUN_VARS


def _made_of(key):
    """The names key's collection default is made of, through the defaults and roles' vars it is made of (every word
    of their templates: a few too many never hurt)."""
    known, names, todo = dict(roles_vars(), **roles_defaults()), set(), [key]
    while todo:
        for name in set(re.findall(r"[A-Za-z_]\w*", json.dumps(known.get(todo.pop()), default=str))) - names:
            names.add(name)
            if name in known:
                todo.append(name)
    return sorted(names)


def _defaults_of(report, path, members):
    """The collection's default of a setting on members, nodes that leave it to the collection, as the report shows
    a value -> [(text, [nodes])]: a dict's sub-key the default dict's, a default made of other variables worked out
    with each node's (_shown_default: why, when it cannot be worked out here); SECRET for a secret's."""
    key, found, worked = _variable(path), {}, {}
    sub = (plain_default(key) or {}).get(path)
    nodes = dict((n["name"], n) for n in report.read)
    yours = report.layout.get("from_yours") or {}
    for m in members:
        if sub is not None:
            value = sub[1]
        else:
            mine = dict((k, v["value"]) for k, v in (yours.get(m) or {}).items())
            mine.update(nodes[m].get("vars") or {})
            # (worked out once per set of values of the names its default is made of)
            alike = json.dumps([mine.get(name) for name in _made_of(key)], default=str)
            if alike not in worked:
                worked[alike] = _shown_default(key, mine)
            value = worked[alike]
            if path != key and value not in WHY_NOT_KNOWN:  # (a sub-key of a dict made of other variables)
                value = dict((p, v) for p, dummy, v in _leaves(key, value)).get(path, NOT_KNOWN)
        if value not in WHY_NOT_KNOWN:
            value = SECRET if _is_secret(key, path.split(".")[1:], value) else _plain(value)
        found.setdefault(value, []).append(m)
    return list(found.items())


def _differs_entries(report, differs):
    """Each setting that differs: the table of their values (_differs_table); in the report, then for each where its
    values are set and how to give every node one."""
    if not differs:
        return []
    entries = _differs_table(report, differs) + [""]
    if report.screen:  # (where each is set and how to give one value: in report.txt)
        return entries
    plans = _differs_plans(report)
    for path, values in differs:
        places = []
        for dummy, members in values:
            for place in (_placed(report, _variable(path), members) or "").split(", "):
                if place and place not in places:
                    places.append(place)
        if any(v.startswith("(in secrets.yml") for v, dummy in values):
            # (a secret: main.yml sets the variable, or a node's own value alone is in its secrets.yml: the dir)
            places = [p.replace("/main.yml", "/") for p in places]
        moving = " Changing it moves data: a task for an experienced operator." if _variable(path) in DATA_DIRS else ""
        entries.append("    %s" % _say(report, path))
        entries += fill_text("set in %s.%s" % (", ".join(places) or "the collection's default", moving),
                             report.width, "      ")
        step = plans.get(path)
        if step:
            entries += fill_text("to give every node %s: %s" % (step[0], step[1]), report.width, "      ", "  ")
            entries += fill_text("then %s" % step[2], report.width, "      ", "  ")
        entries += [""]
    return entries


_ACTION = re.compile(r"^\u2192 (.*?) for all(?: \(a tie[^)]*\))?: (.*)$")


def _differs_plans(report):
    """How to give every node one value, per setting that differs (the convergence's way, said as steps) ->
    {path: (the value, what to change, what then happens and its check)}."""
    from ansible_collections.community.cassandra.plugins.filter import cassandra_import_convergence as conv
    data = report_sections(report.layout, {})
    items, dummy = conv.setting_items(report.layout, data, report.read)
    plans = {}
    for item in items:
        m = _ACTION.match(conv.action_text(item, report.layout))
        if not m or not m.group(2):
            continue
        check = "check first: %s" % unbreakable(conv.check_command(
            item["changing"], item["kind"], report.inventory, report.hosts, report.cwd)) \
            if conv.KINDS[item["kind"]][2] else "no check (apply_config does not show it)"
        value = conv.named_value(m.group(1))
        # (a dict's key a node does not set: the file gets what it would without the dict, the collection's default)
        plans[item["name"]] = ("the collection's default" if value in ("default", "not set") else value, m.group(2),
                               "%s; %s" % (conv.then_text(item), check))
    return plans


def _where_lines(report, settings):
    """WHERE THE SETTINGS GO: each file of the inventory and how many settings it holds (host_vars: with how many
    nodes); your own files (the values the import leaves to them) with their settings named -> [line]."""
    keys, nodes, yours = {}, {}, {}
    for path, values in settings:
        for dummy, members in values:
            for m in members:
                place = _place_of(report, _variable(path), m)
                if not place:
                    continue
                if place.startswith("group_vars/") and "/" not in place[len("group_vars/"):]:
                    place += "/main.yml"
                elif place == "host_vars":
                    place = "host_vars/<node>/main.yml"
                else:  # (a file of yours)
                    yours.setdefault(place, set()).add(_variable(path))
                    continue
                keys.setdefault(place, set()).add(_variable(path))
                nodes.setdefault(place, set()).add(m)
    rows = [("    %s" % place, out.plural(len(found), "setting") + (
        " (%s)" % out.plural(len(nodes[place]), "node") if place.startswith("host_vars") else ""))
        for place, found in sorted(keys.items(), key=lambda x: (x[0].startswith("host_vars"), x[0]))]
    rows += [("    %s (yours)" % path, "%s: %s" % (out.plural(len(found), "setting"), ", ".join(sorted(found))))
             for path, found in sorted(yours.items())]
    if not rows:
        return []
    room = max(len(a) for a, dummy in rows) + 2
    return [line for a, b in rows for line in fill_text(a.ljust(room) + b, report.width, "", " " * (room + 2))]


def _review_blocks(report, data, differs, allow_unread, look=None, below=False):
    """TO REVIEW: [(kind, how many, its entry lines)], the kinds with entries only; look: more things worth a look,
    [(what, what to do)] (the run's own: an inventory not read); below: the self-check's differences are shown in this
    output (report.txt's SELF-CHECK, the stop at the end of the run)."""
    count, hand = _hand_entries(report, data["edits"], data["check_items"], below)
    blocks = [(HAND, count, hand + _hand_extra(report)),
              (KEPT, len(set(f for dummy, f in data["kept"])), _kept_entries(report, data["kept"])),
              (MOVED, len(_by_value([(n["name"], line, "") for n in report.read for line in n.get("moved") or []
                                     if " -> " in line])), _moved_entries(report))]
    count, entries = _to_check_entries(report)
    for what, todo in look or []:
        count += 1
        entries += _entry(report, what, None, todo)
    blocks.append((TO_CHECK, count, entries))
    blocks.append((DIFFERS, len(differs), _differs_entries(report, differs)))
    if report.unread and allow_unread:
        blocks.append((UNREAD, len(report.unread), _entry(
            report, ", ".join("%s (%s)" % (n["name"], n.get("reason") or "reason not recorded") for n in report.unread),
            None, "to have them in the inventory: start Cassandra there (or fix the access), then import again")))
    return [(kind, n, lines) for kind, n, lines in blocks if lines and n]


# --- FOR INFO --------------------------------------------------------------------------------------------------

SERIES_SHOWN = {"40x": "4.0.x", "41x": "4.1.x", "50x": "5.0.x"}


def _shown_value(text, path):
    """A value as the report shows it: _short, a series as its version (41x: 4.1.x)."""
    return SERIES_SHOWN.get(text, _short(text, path)) if path == "cassandra_version" else _short(text, path)


def _value_rows(report, settings):
    """FOR INFO's table: the settings every node read has the same value of, the ones per node by nature (a row
    "(a value per node)" when most have their own), each with what it is for the first time -> [line]."""
    entries = []
    for path, values in settings:
        if len(values) > 1 and _variable(path) not in PER_NODE_KEYS:
            continue  # (under TO REVIEW)
        if len(values) > 5 and all(len(m) == 1 for dummy, m in values):
            rows = [("(a value per node)", _who(report, [n for dummy, m in values for n in m]), "in host_vars")]
        else:  # (a template: each node gets its own value from it)
            rows = [(_shown_value(text, path), _who(report, members), "a template, worked out on each node"
                     if "{{" in text else "") for text, members in values]
        words = _say(report, path)
        if words != path:
            first = rows[0]
            rows[0] = (first[0], first[1], (first[2] + "  " if first[2] else "") + words[len(path) + 1:])
        entries.append((path, rows))
    return out.settings_lines(entries, indent="    ", width=report.width)


def _info_blocks(report, data, leftovers, convergence):
    """FOR INFO: [(title, lines)], the ones with lines only."""
    blocks = [("Settings that are not the collection's default (the same on every node, or one per node by nature;"
               " the ones that differ are in %s)" % os.path.basename(report.report_name), _value_rows(report, data["settings"]))]
    blocks.append(("Versions", _versions_lines(report)))
    if convergence:
        blocks.append(("Convergence: how close the nodes are to sharing every setting",
                       ["  " + line if line else "" for line in convergence[1:]]))
    for kind, title in (("managed", "Parts Ansible leaves as each node has them (*_manage: false)"),
                        ("installed", "Packages Ansible does not install, as these nodes have none (*_install: false)"),
                        ("hold", "Packages Ansible does not hold (apt), as these nodes have them not held"),
                        ("value", "Variables set to what each node has")):
        by_nodes = []
        for label, members in data["left_groups"].items():
            if _left_kind(label) != kind:
                continue
            entry = next((e for e in by_nodes if e[1] == sorted(members)), None)
            if entry is None:
                by_nodes.append([[label], sorted(members)])
            else:
                entry[0].append(label)
        blocks.append((title, [line for labels, members in by_nodes for line in fill_text(
            "%s   %s" % (", ".join(labels), _who(report, members)), report.width, "    ", "    ")]))
    if data["tuning"]:
        # (each value whole, on over lines: two disk groups cut alike could not be told apart)
        blocks.append(("OS tuning: the live value of each setting (and the collection's)", out.settings_lines(
            [(name, [(text, _who(report, members), "") for text, members in values])
             for name, values in data["tuning"]], indent="    ", width=report.width)))
    cleanup = _by_value([(n["name"], ": ".join(line.split(": ", 2)[:2]), line.split(": ", 2)[2])
                         for n in report.read for line in n.get("cleanup") or [] if line.count(": ") >= 2])
    blocks.append(("Java options the running Java does not use (left out of the lines moved, else left as they are)",
                   [line for name, values in cleanup for text, members in values
                    for line in _entry(report, name, members, text)]))
    files = []
    for key, what in (("stale", "removed (an earlier import's, not written again)"),
                      ("replaced", "replaced (without the import's first line; the old one kept as <file>.<date>~)"),
                      ("kept", "kept as they are (not the import's)")):
        if leftovers.get(key):
            files += fill_text("%s%s: %s" % ("would be " if report.check else "", what, ", ".join(leftovers[key])),
                               report.width, "    ", "  ")
    blocks.append(("Files of an earlier import", files))
    blocks.append(("Not read from the nodes, so not in the inventory (your group_vars/all may set them)",
                   fill_text(", ".join(NOT_READ), report.width, "    ")))
    return [(title, lines) for title, lines in blocks if lines]


def _versions_lines(report):
    """Cassandra, Java and the OS of the nodes read, the same ones together -> [line]."""
    found = {}
    for n in report.read:
        v = n.get("versions") or {}
        text = "Cassandra %s, Java %s, %s" % (v.get("cassandra") or "?", v.get("java") or "?", v.get("os") or "OS ?")
        found.setdefault(text, []).append(n["name"])
    if not any(n.get("versions") for n in report.read):
        return []
    return [line for text, members in found.items() for line in fill_text(
        "%s   %s" % (text, unbreakable(_who(report, members))), report.width, "    ", "    ")]


# --- the head, what to do next, the details --------------------------------------------------------------------

# the details' section of the diffs of the files the next apply_config rewrites (the self-check's writes)
WRITES_DIFFS = "REWRITES OF THE NEXT APPLY_CONFIG"


def _writes(report, self_check):
    """What the next apply_config writes on the nodes read with no effect on the values (the self-check's writes: the
    files it creates or rewrites, the ones it adds its header line to), the same on several nodes once ->
    [(file, what, why, [node])]: the files rewritten or created, the header lines, then the unit."""
    found = {}
    for name in report.names:
        for w in ((self_check or {}).get(name) or {}).get("writes") or []:
            order = {"header": 1, "unit": 2}.get(w["what"], 0)  # (the files written, the header lines, the unit last)
            found.setdefault((order, w["file"], w["what"], tuple(w["why"])), []).append(name)
    return [(f, what, list(why), members) for (dummy, f, what, why), members in sorted(found.items())]


def _writes_diff_lines(report, self_check):
    """The details' section of the files the next apply_config rewrites with no effect: the groups of nodes, then each
    file's diff once per group of nodes with the same one (plugin_utils/cassandra_changes.py) -> [line]; none when the
    self-check found differences (a file rewritten then may carry them: SELF-CHECK says them)."""
    if any(check.get("differences") for check in (self_check or {}).values()):
        return []
    groups, lines = changes.Groups(report.names, _places(report)), []
    files = sorted(set(w["file"] for name in report.names
                       for w in ((self_check or {}).get(name) or {}).get("writes") or [] if w["what"] != "header"))
    for f in files:
        diffs = [(name, w["diff"]) for name in report.names for w in ((self_check or {}).get(name) or {}).get(
            "writes") or [] if w["what"] != "header" and w["file"] == f]
        for members, diff in changes.same_diffs(diffs):
            lines += [""] + (changes.diff_lines(groups.counted(members), f, diff) if diff else [
                "same diff on %s" % groups.counted(members), "(%s: its diff not shown, passwords)" % f])
    return ["", "%s  (their diffs)" % WRITES_DIFFS, ""] + groups.lines() + lines if lines else []


# the unit the next apply_config writes (cassandra_service): at the node's next restart, apply_config's note says
UNIT_AT_RESTART = "written at its next restart (apply_config's note)"


def _writes_rows(report, writes):
    """The rows of _writes, one fact each: a file with what it gets and why, then its nodes when not all the nodes
    read -> [(file, text)]."""
    rows = []
    for f, what, why, members in writes:
        rows.append((f, "header line added" if what == "header" else UNIT_AT_RESTART if what == "unit"
                     else "%s: %s" % (what, ", ".join(why))))
        rows += [("", "on %s" % out.nodes(members))] if len(members) < len(report.names) else []
    return rows


# a JVM outside its unit's control group (import_running.sh's jvm_untrusted): the fact, and where apply_config says
# what it does about it (its WARNING, with its way out, when the config needs a restart there)
OUTSIDE_UNIT = "Cassandra on %s runs outside its cassandra unit's control group"
OUTSIDE_UNIT_THEN = ("a restart by apply_config is refused there; apply_config --check says if one is needed (WARNING"
                     " with the way out)")


def _outside_unit_lines(report, width):
    """The nodes read whose Cassandra runs outside its unit -> [line] (the fact, then where apply_config says more)."""
    names = [n["name"] for n in report.read if n.get("outside_unit")]
    if not names:
        return []
    return fill_text(OUTSIDE_UNIT % out.nodes(names), width, "    ", "  ") + fill_text(
        OUTSIDE_UNIT_THEN, width, "      ", "  ")


# the head's answer to "is Ansible in sync with the cluster?" (the ops callback colours it, the rows under it the
# same: yes green, not all verified orange, no red): its line, then one fact per row, within 79 columns
SYNC = "in sync with Ansible: "
SYNC_WIDTH = 79


def _sync_lines(report, data, self_check, self_check_error):
    """Whether applying the inventory changes the cluster: no (the self-check's differences: how many settings on
    how many nodes), not all verified (nodes not read, parts or files kept by hand, a self-check that did not run:
    what, on how many nodes, a row each), else yes; with yes or not all verified, what the next apply_config
    writes with no effect (_next_writes_lines) -> [line].
    e.g. ["  in sync with Ansible: yes", "    the next apply_config:",
          "      jvm-server.options     rewritten: heap placement", ...]."""
    width = min(report.width, SYNC_WIDTH)

    def said(answer, rows=()):
        lines = ["  " + SYNC + answer]
        for row in rows:
            lines += fill_text(row, width, "    ", "  ")
        return lines
    differing = dict((name, len(check.get("differences") or [])) for name, check in (self_check or {}).items()
                     if check.get("differences"))
    if differing:
        return said("no", ["apply_config would change %s on %s" % (
            unbreakable(out.plural(sum(differing.values()), "setting")), unbreakable(out.plural(len(differing), "node")))]) \
            + _outside_unit_lines(report, width)
    gaps = []
    if self_check_error:
        gaps.append("the self-check did not run")
    if report.unread:
        gaps.append("%s not read (%s)" % (unbreakable(out.plural(len(report.unread), "node")),
                                          out.nodes([n["name"] for n in report.unread])))
    for parts, members in sorted(data["kept_parts"].items()):
        gaps += ["%s kept by hand on %s" % (part, unbreakable(out.plural(len(members), "node"))) for part in parts]
    kept = {}
    for name, f in data["kept"]:
        kept.setdefault(f, set()).add(name)
    for f, members in sorted(kept.items()):
        gaps.append("%s left as is on %s" % (f, unbreakable(out.plural(len(members), "node"))))
    for label, members in sorted(data["left_groups"].items()):  # (*_manage: false: Ansible leaves it alone)
        if not label.startswith("cassandra_config_keep_files") and _left_kind(label) == "managed":
            gaps.append("%s not managed by Ansible on %s" % (INSTALLED.get(label, label),
                                                             unbreakable(out.plural(len(members), "node"))))
    lines = said("not all verified", gaps) if gaps else said("yes")
    return lines + _next_writes_lines(report, self_check, width) + _outside_unit_lines(report, width)


def _next_writes_lines(report, self_check, width):
    """Under in sync with Ansible (yes, not all verified): what the next apply_config writes with no effect, a row
    each (_writes_rows), where their diffs are, the other rewrites with no effect (the self-check's notes) ->
    [line]."""
    others = sorted(set(note[:-len(NO_EFFECT_NOTE)].split(": ")[1] if note.count(": ") > 1
                        else note[:-len(NO_EFFECT_NOTE)]
                        for check in (self_check or {}).values() for note in check.get("notes") or []
                        if note.endswith(NO_EFFECT_NOTE)))
    lines = []
    writes = _writes(report, self_check)
    if writes or others:
        lines.append("    the next apply_config:")
        if report.unread:  # (what it does on a node not read is not known)
            lines += fill_text("on the nodes read: %s" % out.nodes(report.names), width, "      ", "  ")
        lines += aligned_rows(_writes_rows(report, writes), "      ", width)
    if writes:
        details = re.sub(r"\.txt$", "", report.report_name) + ".details.txt"
        # (the section's title not here: alone on a line of its own once wrapped; it heads the diffs in that file)
        lines += fill_text("their diffs: %s" % unbreakable(details), width, "      ", "  ")
    if others:
        lines += fill_text("rewrites %s with no effect" % out.plural(len(others), "other item" if writes else "item"),
                           width, "      ", "  ")
    return lines


def _head_lines(report, cluster, hosts_file, report_file, self_check_ok, same, steps, reviews, sync=()):
    """The head, a paragraph per subject, a short line then one fact per row: the verdict with its counts, in sync
    with Ansible or not (sync), the self-check, the files written, where the report is and what made it -> [line].
    e.g. ["IMPORT c1  3 nodes", "  2 entries to act on", "  1 TODO", "  1 thing worth a look", "",
          "  in sync with Ansible: no", "    apply_config would change 1 setting on 1 node", "",
          "  self-check not passed yet: TODO step 1", "", "  written:", "    inventories/c1.yml", "    group_vars/c1*/"]."""
    acted = len(steps) + sum(n for dummy, n, dummy2 in reviews)
    counts = (["%d TODO" % len(steps)] if steps else []) + [
        "%d %s" % (n, kind.one if n == 1 else kind.many) for kind, n, dummy in reviews]
    nodes = out.plural(len(report.read) + len(report.unread), "node") + (
        " (%d read)" % len(report.read) if report.unread else "")
    verdict = "%s to %s" % (out.plural(acted, "entry", "entries"), "act on" if steps else "review") if acted \
        else "nothing to act on"
    lines = fill_text("IMPORT %s  %s%s" % (cluster, report.when + "  " if report.when else "", nodes), report.width,
                      "", "  ")
    lines += ["  " + count for count in [verdict] + counts]
    if report.check:
        lines.append("  --check: inventory not written")
    lines += [""] + list(sync) + [""]
    check_step = next((i + 1 for i, step in enumerate(steps) if step.title == "Make the self-check pass"), None)
    lines += ["  self-check passed", "    every node read: its settings are in the inventory"] \
        if self_check_ok else ["  self-check not passed yet: TODO step %d" % check_step] if check_step \
        else ["  self-check not passed yet", "    the inventory does not reproduce the nodes"]
    with_vars = sorted(h for h, v in (report.layout.get("host_vars") or {}).items() if v)
    lines += ["", "  %s" % ("unchanged:" if same else "would write:" if report.check else "written:")] + [
        "    " + path for path in [out.path_from(hosts_file, report.cwd), "group_vars/%s*/" % cluster]
        + ([_host_dirs(with_vars, report.full)] if with_vars else [])]
    about = ([] if report.screen else ["  report:  %s" % out.path_from(report_file, report.cwd)]) + _made_by(report)
    return lines + ([""] + about if about else [])


def _made_by(report):
    """The head's line naming the collection's version and commit that made the report (none: not asked)."""
    return ["  made by:  %s" % report.build] if report.build else []


def _about_lines(report, cluster):
    """What this report is, in 3 lines, then the words it uses."""
    lines = ["WHAT THIS REPORT IS"] + [line for text in (
        "  import_cluster read the nodes (the Cassandra servers) of %s and %s an Ansible inventory for them;"
        " nothing on the nodes was changed." % (cluster, "worked out (--check: not written)" if report.check
                                                else "wrote"),
        "  %s says what to do and what is worth a look; this file holds the rest: the settings, the convergence,"
        " the OS, what was read on each node." % os.path.basename(report.report_name),
        "  The cluster keeps running as it is while you read: nothing here is urgent for it.")
        for line in fill_text(text.strip(), report.width, "  ")]
    lines += ["", "WORDS"]
    for word, meaning in WORDS_USED:
        lines += fill_text("%s  %s" % (word, meaning), report.width, "  ", "    ")
    return lines


# the words of the report, in plain words
WORDS_USED = (
    ("inventory", "the files that describe the nodes to Ansible: group_vars/<group>/ for a group of nodes,"
                  " host_vars/<node>/ for one node"),
    ("dc1, dc1/r1", "a data center (a group of nodes that holds its own copy of the data), a rack in it"),
    ("all - n4, dc1 + n7", "node lists: every node but n4; the nodes of dc1 and n7 too; the count follows"),
    ("self-check", "the import works out the files the inventory would write on each node and compares them with"
                   " the node's own"),
    ("apply_config", "the playbook that writes the config files from the inventory"),
    ("-e name=value", "an option: add it to the import command"),
)


# the section of the files apply_config rewrites with no effect (the self-check's notes)
REWRITES = "APPLY_CONFIG WILL REWRITE (no effect)"


# the nodes read the next step's check names (--limit), when some were not read
LIMIT_READ = 10
# what the files listed under "the next apply_config" leave out: apply_config --check shows them
NOT_LISTED = "other roles' items, e.g. Medusa, packages, the JMX users, the unit's changes since Cassandra started"


def _apply_config_expects(writes, rewrites, unread=False):
    """What apply_config --check --diff shows on the nodes imported (unread: on the nodes read, the others not
    covered): the config files the head lists under "the next apply_config" (writes, _writes'), the rewrites with no
    effect (rewrites); whether a node restarts is its own to say -> text."""
    on = "on the nodes read (the others not covered): " if unread else ""
    unit = [w for w in writes if w[1] == "unit"]
    writes = [w for w in writes if w[1] != "unit"]  # (written at a restart: apply_config's note, not WOULD CHANGE)
    if not writes:  # (the same scope: the config files)
        return on + ("only the rewrites under %s" % REWRITES if rewrites else "every node up to date in its config"
                     " files") + (" (cassandra.service: %s)" % UNIT_AT_RESTART if unit else "") + (
            " (%s: apply_config --check shows them)" % NOT_LISTED)
    return on + "WOULD CHANGE: the %s listed above%s (%s: not listed, apply_config --check shows them); whether a" \
        " node restarts: apply_config --check says it (WHAT HAPPENS)" % (
            out.plural(len(set(w[0] for w in writes)), "config file"),
            ", and the rewrites under %s" % REWRITES if rewrites else "", NOT_LISTED)


def _next_lines(report, steps, reviews, self_check_ok, inventory_dir, in_git, changes, changed, removed, same, writes,
                rewrites=False):
    """WHAT TO DO NEXT: the next steps, numbered, each command on a line of its own under its step, what it should
    show under it -> [line]. "none of it stops you" only when the self-check passed."""
    items = []  # (text, [(command, expected)])
    if steps:
        items.append(("Do the TODO steps above, in their order, then import again: the head should say nothing to"
                      " act on, or things to review only.", []))
    if reviews:
        items.append(("Read the sections above: each entry says what to do%s." % (
            "; none of it stops you from using the inventory" if self_check_ok else ""), []))
    if report.check and not same:
        items.append(("Write the inventory: the same command without --check%s.%s"
                      % (_what_changes(changed, removed, changes),
                         _restyled(changed, changes, "would be written again")), []))
    if self_check_ok and not report.check and not same:
        git = out.in_git_work_tree(inventory_dir) if in_git is None else in_git
        items.append((("Review the files written, then keep them: %s." % unbreakable("git diff && git commit") if git
                       else "Review the files written in %s." % out.path_from(inventory_dir, report.cwd))
                      + _restyled(changed, changes), []))
    if self_check_ok:
        # (the nodes read only, when some were not: what the import compared; named up to LIMIT_READ of them, else
        # the expected line says the others are not covered)
        limit = report.names if report.unread and len(report.names) <= LIMIT_READ else None
        apply_check = out.command("apply_config", inventory=report.inventory or None, hosts=report.hosts or None,
                                  limit=limit, extra=["--check", "--diff"], cwd=report.cwd)
        topology = out.command("topology", inventory=report.inventory or None, hosts=report.hosts or None, extra=["--check"],
                               cwd=report.cwd)
        items.append(("Check that the inventory changes nothing on the nodes (both commands only look):",
                      [(apply_check, _apply_config_expects(writes, rewrites, bool(report.unread))),
                       (topology, "nothing to do")]))
    if not items:
        items.append(("Nothing: the inventory matches the nodes.", []))
    lines = ["WHAT TO DO NEXT"]
    for i, (text, commands) in enumerate(items):
        lines += fill_text("%d. %s" % (i + 1, text), report.width, "  ", "   ")
        for command, expected in commands:
            lines += command_lines(command, report.width, "       ")
            lines += fill_text("expected:  %s" % expected, report.width, "     ", "           ")
    return lines


def _details_lines(layout, self_check):
    """DETAILS: where everything above came from, line by line: the self-check's notes, the layout's report ->
    [line]."""
    lines = ["DETAILS: what the import read on each node"]
    for name, c in sorted((self_check or {}).items()):
        lines += ["  %s: %s" % (name, note) for note in c.get("notes") or []]
    addresses = dict((n["name"], n.get("address") or "") for n in layout.get("nodes") or [])
    return lines + ["  " + line if line else "" for line in _grouped(layout.get("report") or "", addresses)]


def _indent(line):
    return len(line) - len(line.lstrip())


def _grouped(text, addresses=None):
    """The layout's report with its node blocks ("== n3" and the lines under it) grouped: the lines every node has
    once, under "== n1, n2.. (N nodes): what every one has", then each node's own lines only, under the lines they
    belong to (a node's name in its lines read as <node>, its address, addresses: {name: address}, as <its
    address>) -> [line]. One node, or none: as it is."""
    lines = text.split("\n")
    starts = [i for i, line in enumerate(lines) if re.match(r"^\s*== \S+\s*$", line)]
    if len(starts) < 2:
        return lines
    ends = starts[1:] + [next((i for i in range(starts[-1] + 1, len(lines))
                               if lines[i].strip() and _indent(lines[i]) <= _indent(lines[starts[-1]])), len(lines))]
    blocks = []
    for start, end in zip(starts, ends):
        name = lines[start].strip()[3:].strip()
        body = [re.sub(r"(?<![\w.-])%s(?![\w.-])" % re.escape(name), "<node>", line) for line in lines[start + 1:end]]
        address = (addresses or {}).get(name) or ""
        if address and address != name:
            body = [_its_address(line, address) for line in body]
        while body and not body[-1].strip():
            body.pop()
        blocks.append((name, body))
    shared = [line for line in blocks[0][1] if line.strip() and all(line in b for dummy, b in blocks[1:])]
    head = lines[starts[0]][:_indent(lines[starts[0]])]
    names = [name for name, dummy in blocks]
    out_lines = lines[:starts[0]] + ["%s== %s (%d nodes): what every one has" % (head, ", ".join(names), len(names))]
    out_lines += shared
    for name, body in blocks:
        own = [i for i, line in enumerate(body) if line.strip() and line not in shared]
        if not own:
            continue
        keep = set(own)
        for i in own:  # (the lines it belongs to: each less indented line above it)
            level = _indent(body[i])
            for j in range(i - 1, -1, -1):
                if body[j].strip() and _indent(body[j]) < level:
                    keep.add(j)
                    level = _indent(body[j])
        out_lines += ["", "%s== %s: its own" % (head, name)] + [body[i] for i in sorted(keep)]
    return out_lines + ([""] if lines[ends[-1]:ends[-1] + 1] not in ([], [""]) else []) + lines[ends[-1]:]


# a section's heading: capitals from column 0, then what it holds ("FOR INFO  in the report: ...", "WHERE ...  (...)",
# "DETAILS: ...", "CONVERGENCE — ...")
SECTION = re.compile(r"^([A-Z][A-Z-]+(?: [A-Z-]+)*)(?:$|  \((.*)\)$|  (.*)$| — (.*)$|: (.*)$)")


def _ruled(lines, width, screen):
    """Each section after the first line: its title in a rule of = (==== TO REVIEW ====...), what it holds on the
    line under it, to tell the sections apart at a glance; the rule as wide as the longest line, 100 at most (never
    wider than the text). In the report two blank lines above it and one under it. On the screen, the ops callback
    draws it as its heavy rule, and the blank lines inside a section are " ": blank there, where an empty line is a
    light rule (one is left above the screen's last line, the report's name) -> [line]."""
    room = min(width, 100, max(len(line) for line in lines))
    ruled = []
    for i, line in enumerate(lines):
        heading = SECTION.match(line) if i else None
        if heading:
            while ruled and not ruled[-1].strip():
                ruled.pop()
            title = "==== %s " % heading.group(1)
            ruled += [" ", title + "=" * max(4, room - len(title)), " "] if screen else \
                ["", "", title + "=" * max(4, room - len(title)), ""]
            about = next((g for g in heading.groups()[1:] if g), "")
            ruled += fill_text(about[:1].upper() + about[1:], width, "  ", "  ")
            continue
        if screen and not line and i + 1 < len(lines) and not lines[i + 1].startswith(("report: ", "details: ")):
            line = " "
        ruled.append(line)
    return ruled


def cassandra_import_report(layout, written, report_file, self_check, self_check_ok, secrets_clear=None,
                            leftovers=None, check=False, inventory="", hosts="", allow_unread=False, screen=False,
                            self_check_error="", cwd=None, in_git=None, changes=None, todo=None, width=None,
                            strict=False, convergence=None, shareable=False, details=False, look=None,
                            run_time=None, build=False):
    """layout: cassandra_inventory_layout's (its nodes); written: [the hosts file, the inventory dir];
    report_file: where report.txt goes (report.check.txt under --check); self_check: {node: {differences, notes}};
    self_check_ok; secrets_clear: the secrets.yml files written in clear; leftovers: cassandra_inventory_leftovers';
    check: --check; inventory: the -i of the next commands ('' : ansible.cfg's); hosts: their -e cassandra_hosts
    ('' when the inventory holds this cluster alone); allow_unread: import_allow_unread; screen: the end
    of the run (report.txt shorter: the differences and the files kept without their steps); cwd:
    paths shown relative to it; in_git: the inventory dir is in a git work tree (None: looked for); changes: what
    the run wrote or would write, {changed: [the files written that change], removed: [the files removed],
    existed: [the files there before]}, paths in the inventory dir (None: not known); todo: more TODO steps (the
    CQL login); width: the lines fit in it (default: the terminal's for the screen, REPORT_WIDTH for the report);
    strict: import_strict (the run stops on a failed self-check, its ways out below the
    screen); convergence: the lines of the CONVERGENCE section (cassandra_import_convergence's), under FOR INFO;
    shareable: import_report_shareable (the screen names the copy too); details: the lines of
    report.details.txt instead (the settings, versions, convergence, OS, what was read on each node); look: more
    WORTH A LOOK entries, [(what, what to do)] (the configured inventory a -i <node>, run did not read); run_time:
    when the run started (epoch seconds), on the head line with its date and zone (a report rewritten by a run
    that found the same says so: its time is new); build: true for a line of the head with the collection's version
    and the git commit it was built from ("made by:", cassandra_build.label; the playbook's calls give it, false by
    default: no git or galaxy.yml read). Returns the lines.
    e.g. -> ["IMPORT big_cluster  88 nodes", "  3 entries to review", "  3 hand-edit entries", "", ...]."""
    cluster = layout["cluster_group"]
    nodes = layout.get("nodes") or []
    read = [n for n in nodes if boolean(n.get("read", False), strict=False)]
    leftovers = leftovers or {}
    hosts_file, inventory_dir = written
    allow_unread = boolean(allow_unread, strict=False)
    width = int(width) if width else (terminal_width() if screen else REPORT_WIDTH)
    data = report_sections(layout, self_check)
    yours = layout.get("yours") or []
    report = _Report(layout=layout, read=read, unread=[n for n in nodes if n not in read],
                     names=[n["name"] for n in read], everyone=data["everyone"], groups=data["groups"],
                     chains=group_chains(layout.get("hosts") or {}), full=not screen, width=width, screen=screen,
                     check=check, cwd=cwd, yours=yours, said=set(), report_name=out.path_from(report_file, cwd),
                     inventory=inventory, hosts=hosts,
                     when=out.clock(float(run_time), now=0) if run_time not in (None, "") else "",
                     build=cassandra_build.label() if boolean(build, strict=False) else "")
    changed, removed, same = _inventory_changes(changes)

    if boolean(details, strict=False):
        return _finished(_details_report(report, data, layout, self_check, leftovers, convergence, cluster), width,
                         False)
    steps = _todo_steps(report, allow_unread, self_check_ok, self_check_error, data["check_items"], secrets_clear,
                        leftovers, inventory_dir, list(todo or []), in_git, boolean(strict, strict=False))
    differs = _differs(report, data["settings"])
    reviews = _review_blocks(report, data, differs, allow_unread, look,
                             below=not self_check_ok and (not screen or boolean(strict, strict=False)))
    sync = _sync_lines(report, data, self_check, self_check_error)
    lines = _head_lines(report, cluster, hosts_file, report_file, self_check_ok, same, steps, reviews, sync)
    if steps:
        lines += ["", "TODO"]
        for i, step in enumerate(steps):
            lines += _step_lines(i + 1, step, width)
        if not self_check_ok and not screen:
            lines += [""] + _self_check_section(report, self_check, report_file, self_check_error, allow_unread)
    blocks = dict((kind, entries) for kind, dummy, entries in reviews)
    if TO_CHECK in blocks:
        lines += ["", "WORTH A LOOK"] + blocks[TO_CHECK]
    hand = [kind for kind in (HAND, MOVED) if kind in blocks]
    if hand:
        lines += ["", "HAND EDITS"]
        for kind in hand:
            lines += fill_text("%s: %s" % (kind.title, kind.about), width, "  ") + blocks[kind]
    if DIFFERS in blocks:
        lines += ["", "DIFFERENT ON SOME NODES"] + blocks[DIFFERS]
        if screen:
            lines += fill_text("where each value is set, and how to give every node one: %s"
                               % out.path_from(report_file, cwd), width, "  ", "  ")
    by_hand = _kept_parts_lines(report)
    if by_hand:
        lines += ["", "KEPT BY HAND (your choice)"] + by_hand
    rewrites = _no_effect_lines(report, self_check)
    if rewrites:
        lines += ["", REWRITES] + rewrites
    left = _left_alone_lines(report)
    if KEPT in blocks or left:
        lines += ["", "LEFT AS THE NODES HAVE THEM"] + blocks.get(KEPT, []) + left
        if screen and KEPT in blocks:
            lines += [""] + fill_text("how to give a file back to Ansible, step by step: %s"
                                      % out.path_from(report_file, cwd), width, "  ", "  ")
    if UNREAD in blocks:
        lines += ["", "NODES NOT READ"] + blocks[UNREAD]
    lines += [""] + _next_lines(report, steps, reviews, self_check_ok, inventory_dir, in_git, changes, changed,
                                removed, same, _writes(report, self_check), rewrites=bool(rewrites))
    details_file = re.sub(r"\.txt$", "", report_file) + ".details.txt"
    if screen:
        lines += ["", "details: %s" % out.path_from(details_file, cwd),
                  "report: %s" % out.path_from(report_file, cwd)]
        if boolean(shareable, strict=False):
            lines.append("a copy to share (names, addresses and secrets replaced; check it before sharing): %s"
                         % out.path_from(re.sub(r"\.txt$", "", report_file) + ".shareable.txt", cwd))
    else:
        lines += ["", "details (the settings, the convergence, the OS, each node): %s"
                  % out.path_from(details_file, cwd)]
    return _finished(lines, width, screen)


def _finished(lines, width, screen):
    """The lines as written: no trailing space, one blank line at most, each section ruled, no blank line last."""
    lines = [line.rstrip() for line in lines]
    lines = [line for i, line in enumerate(lines) if line or not i or lines[i - 1]]  # (one blank line at most)
    lines = _ruled(lines, width, screen)
    while lines and not lines[-1]:
        lines.pop()
    return lines


def _details_report(report, data, layout, self_check, leftovers, convergence, cluster):
    """report.details.txt: what the report is and its words, where the settings go, the settings, versions,
    convergence and OS (FOR INFO), then what was read on each node (DETAILS) -> [line]."""
    lines = ["IMPORT %s%s  %sthe details of %s" % (
        cluster, " (--check, inventory not written)" if report.check else "", report.when + "  " if report.when else "",
        os.path.basename(report.report_name))] + _made_by(report) + [""] + _about_lines(report, cluster)
    evidence = _evidence_lines(report, self_check)
    if evidence:  # (what the stop and report.txt's SELF-CHECK show, as the self-check found it)
        lines += ["", "SELF-CHECK  (each difference as the self-check found it: full paths, both values as written; the"
                  " hand edits' lines: DETAILS)"] + evidence
    where = _where_lines(report, data["settings"])
    if where:
        lines += ["", "WHERE THE SETTINGS GO  (the inventory's files; a value set in yours is not written again)"] + where
    lines += ["", "FOR INFO"]
    for title, entries in _info_blocks(report, data, leftovers, convergence):
        lines += fill_text(title, report.width, "  ") + entries
    return lines + _writes_diff_lines(report, self_check) + [""] + _details_lines(layout, self_check)


def _self_check_section(report, self_check, report_file, self_check_error, allow_unread):
    """SELF-CHECK (of a failed one, under TODO): the stop's lines, the node lists whole -> [line]."""
    verdict, blocks, evidence = _self_check_lines(
        report.layout, self_check, lambda m: _who(report, m), min(report.width, SELF_CHECK_WIDTH),
        report_file=report_file, error=self_check_error, allow_unread=allow_unread, cwd=report.cwd,
        inventory=report.inventory, hosts=report.hosts)
    lines = ["  SELF-CHECK %s %s" % (DASH, verdict)]
    for block in blocks + [evidence]:
        lines += ["  " + line if line else "" for line in block] + [""]
    return lines[:-1]


def _evidence_lines(report, self_check):
    """SELF-CHECK in report.details.txt: each difference as the self-check found it (a file's full paths, each
    side's value as written), under the nodes that have it, one heading per set of nodes -> [line]."""
    found = []
    for name, check in sorted((self_check or {}).items()):
        for d in check.get("differences") or []:
            entry = next((e for e in found if e[0] == mask(d)), None)
            if entry is None:
                found.append((mask(d), [name]))
            elif name not in entry[1]:
                entry[1].append(name)
    by_nodes = []
    for d, members in found:
        entry = next((e for e in by_nodes if e[0] == members), None)
        if entry is None:
            by_nodes.append((members, [d]))
        else:
            entry[1].append(d)
    lines = []
    for members, texts in by_nodes:
        lines += fill_text(_who(report, members), report.width, "  ")
        for d in texts:
            lines += fill_text(d, report.width, "    ", "  ")
    return lines


class FilterModule(object):
    def filters(self):
        return {"cassandra_import_report": cassandra_import_report,
                "cassandra_import_self_check_advice": cassandra_import_self_check_advice,
                "cassandra_import_cqlsh_todo": cassandra_import_cqlsh_todo,
                "cassandra_import_cql_todo": cassandra_import_cql_todo}

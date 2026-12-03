# Copyright: Contributors to the community.cassandra collection
# GNU General Public License v3.0+ (see COPYING or https://www.gnu.org/licenses/gpl-3.0.txt)
"""How far a cluster is from stock, and whether its nodes are alike (the drift playbook). Read only.

cassandra_drift_values: hostvars, nodes -> {node: {variable: value}}: the variables of the roles' defaults the
    inventory sets on each node, as Ansible resolves them (read before any other play of the run sets a fact).
cassandra_drift_sections: those values -> the lines of OFF STOCK (a table of every setting whose value on a node is
    not the collection's default: its value, the default, its nodes; the files kept by hand apart), BETWEEN NODES
    (the settings not the same on every node, as import_cluster's convergence says them, a version's newest first;
    on the screen, the grep that finds where the inventory's files set each one) and FIXES. No file is named: where a
    value is set is Ansible's precedence. The defaults made of other variables are resolved per node as the import
    resolves them (cassandra_import_layout's resolved); secrets are never shown.
cassandra_drift_sync: the nodes as apply_config's compare left them (drift's IN SYNC) -> its lines: in sync, or
    what differs on each node and the command that shows it all.
"""

from __future__ import absolute_import, division, print_function
__metaclass__ = type

import difflib
import functools
import os
import re
import shlex

from ansible.module_utils.parsing.convert_bool import boolean

from ansible_collections.community.cassandra.plugins.filter.cassandra_apply_config import NOT_RUNNING, THEN, not_running
from ansible_collections.community.cassandra.plugins.plugin_utils.cassandra_import_common import (
    MISSING, as_bool, bool_read_settings)
from ansible_collections.community.cassandra.plugins.plugin_utils.cassandra_import_layout import (
    resolved, roles_defaults)
from ansible_collections.community.cassandra.plugins.filter.cassandra_import_convergence import (
    HARDWARE, KINDS, VERSIONS, named_value, setting_items)
from ansible_collections.community.cassandra.plugins.filter.cassandra_import_report import (
    COLLECTION_DEFAULT, DASH, NOT_COUNTED, REPORT_WIDTH, aligned_rows, fill_text, named_groups,
    report_sections, who_text)
from ansible_collections.community.cassandra.plugins.filter.cassandra_output import terminal_width
from ansible_collections.community.cassandra.plugins.plugin_utils import cassandra_build
from ansible_collections.community.cassandra.plugins.plugin_utils import cassandra_changes as changes
from ansible_collections.community.cassandra.plugins.plugin_utils import cassandra_drift_fix as fix
from ansible_collections.community.cassandra.plugins.plugin_utils import cassandra_output as out
from ansible_collections.community.cassandra.plugins.plugin_utils import cassandra_worth_a_look as look
from ansible_collections.community.cassandra.plugins.plugin_utils.cassandra_secrets import MASK, mask, mask_lines
from ansible_collections.community.cassandra.plugins.plugin_utils.cassandra_apply_config_coverage import (
    IMPOSSIBLE, NOT_A_SETTING, category)
from ansible_collections.community.cassandra.plugins.plugin_utils.cassandra_roles import role_file

KEEP_FILES = "cassandra_config_keep_files"
EMPTY = "(empty)"  # a value set to nothing (YAML's null, ~), on every screen and in the report
UNKNOWN = "not known here"  # a default made of the node's facts, or of a filter the import does not render
ELLIPSIS = u"…"


def _plain(value):
    """A value as Ansible gives it (its own string, list and dict types, a vaulted string) -> plain Python."""
    if isinstance(value, dict):
        return dict((str(k), _plain(v)) for k, v in value.items())
    if isinstance(value, (list, tuple)):
        return [_plain(v) for v in value]
    if isinstance(value, (bool, int, float)) or value is None:
        return value
    return str(value)


# read with the roles' variables though no role's: the playbooks' switch the settings checks read (Medusa's)
SWITCHES_READ = ("cassandra_medusa_enabled",)


def cassandra_drift_values(hostvars, nodes):
    """hostvars; nodes: the cluster's nodes -> {node: {variable: value}}: each variable of the roles' defaults (and
    SWITCHES_READ) that the node's variables have (the inventory, -e), as Ansible resolves it; one whose template
    cannot be resolved here (a fact of the node) as its text. Read on the controller, no node contacted."""
    keys = sorted(set(roles_defaults()) | set(SWITCHES_READ))
    found = {}
    for name in nodes or []:
        mine = {}
        try:
            v = hostvars[name]
        except Exception:  # pylint: disable=broad-except
            v = {}
        for key in keys:
            try:
                if key not in v:
                    continue
                mine[key] = _plain(v[key])
            except Exception:  # pylint: disable=broad-except  # an undefined in its template: its text
                mine[key] = "(not resolved here)"
        found[str(name)] = mine
    return found


def _as_the_roles_read(values):
    """Each node's values as the roles read them: a setting the roles read with Ansible's bool filter
    (bool_read_settings: their sources say it) as that filter reads it (as_bool: "true", "no", 1...); a value it
    would not read as a boolean ("y", " true") as it is. The others as they are (a number's text, "64", is that
    number already where drift compares: _same, the convergence's). One rule for every section and count."""
    read = bool_read_settings()
    return dict((name, dict((k, as_bool(v) if k in read else v) for k, v in mine.items()))
                for name, mine in values.items())


def _same(a, b):
    """Two values alike as the roles use them: a dict or a list item by item, "8" and 8, "true" and True."""
    if isinstance(a, dict) and isinstance(b, dict):
        return sorted(a) == sorted(b) and all(_same(a[k], b[k]) for k in a)
    if isinstance(a, (list, tuple)) and isinstance(b, (list, tuple)):
        return len(a) == len(b) and all(_same(x, y) for x, y in zip(a, b))
    if isinstance(a, (dict, list, tuple)) or isinstance(b, (dict, list, tuple)):
        return False
    return str(a).strip().lower() == str(b).strip().lower()


@functools.lru_cache(maxsize=None)
def _role_vars():
    """The roles' vars/main.yml (what some defaults are made of: the log patterns of each series...)."""
    found = {}
    for role in sorted(os.listdir(os.path.join(os.path.dirname(__file__), "..", "..", "roles"))):
        try:
            found.update(role_file(role, "vars") or {})
        except (IOError, OSError):
            continue
    return found


def _stock(key, values, name, facts):
    """The collection's default of key on node name, resolved as the import resolves it (with the node's other
    variables, its name and its facts when known) -> its value, MISSING when not known here."""
    context = dict(_role_vars())  # (a copy: the cached one never changed)
    context.update((k, v) for k, v in values.items() if k != key)
    context["inventory_hostname"] = name
    if facts:
        context["ansible_facts"] = facts
    return resolved(key, context, roles_defaults())


def _kept(values):
    """The files kept as edited by hand (cassandra_config_keep_files) -> [(file, [nodes])]."""
    found = {}
    for name, mine in values.items():
        for f in mine.get(KEEP_FILES) or []:
            found.setdefault(str(f), []).append(name)
    return sorted(found.items())


def _rows(values, facts):
    """Every setting a node has off its default (values: Ansible's, cassandra_drift_values') -> ({path: {key, values:
    {node: value}, stock: {node: value}}}, {node: {variable: value}} the variables off their default on each node,
    [the variables set that are not node settings], [the ones per node by nature]). Where a value is set is
    Ansible's precedence: never modelled here."""
    rows, drift, other, per_node = {}, {}, set(), set()
    for name, mine in sorted(values.items()):
        drift[name] = {}
        for key, value in sorted(mine.items()):
            if key == KEEP_FILES or key in SWITCHES_READ:
                continue
            cat = category(key)
            if cat and cat[0] == NOT_A_SETTING:
                other.add(key)
                continue
            stock = _stock(key, mine, name, facts.get(name))
            if stock is not MISSING and _same(value, stock):
                continue
            if key in NOT_COUNTED or cat and cat[0] == IMPOSSIBLE:  # (its dc and rack too)
                per_node.add(key)
                continue
            drift[name][key] = value
            if stock is MISSING:
                pairs = [(key, value, MISSING)]
            else:
                ours, theirs = dict(out.leaves(key, value)), dict(out.leaves(key, stock))
                if len(ours) == 1 and key in ours or len(theirs) == 1 and key in theirs:
                    pairs = [(key, value, stock)]
                else:
                    pairs = [(p, ours.get(p, MISSING), theirs.get(p, MISSING)) for p in
                             list(ours) + [p for p in theirs if p not in ours] if not _same(ours.get(p), theirs.get(p))
                             or (p in ours) != (p in theirs)]
            for path, mine_value, stock_value in pairs:
                row = rows.setdefault(path, {"key": key, "values": {}, "stock": {}})
                row["values"][name] = mine_value
                row["stock"][name] = stock_value
    return rows, drift, sorted(other), sorted(per_node)


def _shown(key, value):
    if value is MISSING:
        return "not set"
    if value is None:
        return EMPTY
    text = out.shown(key, value)
    return '""' if text == "" else text


def _grouped(row, key, which):
    """{node: value} -> [(shown value, [nodes])], the most nodes first; secrets that differ told apart without their
    value: ****, **** (value 2)."""
    groups, secrets = {}, []
    for name in sorted(row[which]):
        value = row[which][name]
        text = _shown(key, value)
        if text == MASK:
            marker = repr(_plain(value))
            if marker not in secrets:
                secrets.append(marker)
            text += " (value %d)" % (secrets.index(marker) + 1) if secrets.index(marker) else ""
        groups.setdefault(text, []).append(name)
    return sorted(groups.items(), key=lambda g: (-len(g[1]), g[0]))


# where the inventory's files set a setting: the grep that finds it (-R: through links, as Ansible reads them), and
# what it does not see
GREP_NOTE = "not seen: -e, vars plugins, inventory plugins or scripts, vaulted files"


def _grep(keys, commands):
    """The command that finds where the inventory's files set keys (one, or several: -E 'a|b'): in the -i sources,
    and the group_vars and host_vars next to a source file (Ansible's names for them; a source dir: all of it)."""
    if not commands["paths"]:
        return "none: the inventory is a host list, no file"
    paths = " ".join(shlex.quote(_from_cwd(p, commands["cwd"])) for p in commands["paths"])
    keys = sorted(set(keys))
    return "grep -Rnw%s %s %s" % ("E" if len(keys) > 1 else "", shlex.quote("|".join(keys)), paths)


def _from_cwd(path, cwd):
    """A path as a command run from cwd names it: relative under cwd, else as it is."""
    rel = os.path.relpath(str(path), str(cwd)) if cwd else str(path)
    return rel if cwd and not rel.startswith("..") else str(path)


def _places(nodes, everyone):
    """{node: "dc1/rack1"} of the nodes whose DC is known: the groups of nodes said by them."""
    return dict((n, "/".join(str(p) for p in (nodes[n].get("dc"), nodes[n].get("rack")) if p)) for n in everyone
                if (nodes.get(n) or {}).get("dc"))


def _heading(section, cluster, said):
    """A section's first lines, as on the screen: ["OFF STOCK  prod  3 inventory settings ..."]; longer than
    SCREEN_WIDTH (a long cluster name): what it says on the next lines, 2 columns in."""
    line = "  ".join(w for w in (section, str(cluster or ""), said) if w)
    if len(line) <= SCREEN_WIDTH or not said:
        return [line]
    return ["  ".join(w for w in (section, str(cluster or "")) if w)] + fill_text(said, SCREEN_WIDTH, "  ", "  ")


def _stock_lines(rows, other, per_node, kept, who, nodes, everyone, width, cluster=""):
    """OFF STOCK's lines (drift_details and the report): a table of each setting the inventory gives a node off the
    default, its value there, the default and the nodes (plugin_utils/cassandra_changes.py), then the variables not
    counted, the files kept by hand."""
    nodes_off = sorted(set(n for row in rows.values() for n in row["values"]))
    lines = _heading("OFF STOCK", cluster, _stock_said(rows))
    if rows:
        lines += fill_text("the inventory's values, on %s" % out.plural(len(nodes_off), "node"), width, "  ",
                           "  ") + [" "]
        groups, table = changes.Groups(everyone, _places(nodes, everyone)), []
        for path in sorted(rows):
            row = rows[path]
            for i, (text, members) in enumerate(_grouped(row, path, "values")):
                stock = row["stock"]
                defaults = _grouped({"stock": dict((m, stock[m]) for m in members)}, path, "stock")
                default = UNKNOWN if all(stock[m] is MISSING for m in members) and path == row["key"] else \
                    defaults[0][0] if len(defaults) == 1 else "one per node"
                table.append(changes.Row(path if i == 0 else "", [_secret_text(text), _secret_text(default)],
                                         groups.label(members)))
        lines += changes.screen(("inventory", "default", "nodes"), table, groups, min(width, SCREEN_WIDTH), "  ")
    if per_node:
        lines += [" "] + fill_text("Not counted, per node by nature or kept by each node for life: %s"
                                   % ", ".join(per_node), width, "  ", "  ")
    if other:
        lines += [" "] + fill_text("Also set, not settings of the nodes (how the roles and playbooks work): %s"
                                   % ", ".join(other), width, "  ", "  ")
    if kept:
        lines += [" ", "  KEPT BY HAND %s %s: Ansible does not manage these files" % (DASH, KEEP_FILES)]
        lines += aligned_rows([(f, "kept on %s" % who(members)) for f, members in kept], "  ", width)
        lines += fill_text("their settings are whatever the file on the node says, not the inventory's: give one back"
                           " to the roles by taking it out of %s (apply_config then writes it from the template and"
                           " restarts the node)" % KEEP_FILES, width, "  ", "  ")
    return lines


def _secret_text(text):
    """A secret as the convergence names it, "(in secrets.yml, value 2)", as drift shows it: "**** (value 2)" (the
    inventory's secrets need not be in a secrets.yml)."""
    space = r"[\s%s]" % out.NBSP  # (kept on one line: unbreakable's)
    return re.sub(r"\(in%ssecrets\.yml(?:,%s(value%s\d+))?\)" % (space, space, space),
                  lambda m: MASK + (out.NBSP + "(%s)" % m.group(1) if m.group(1) else ""), text)


# a setting whose default is no value drift knows: "" (cassandra_package_version) keeps the release each node runs
RUNNING = "(each node's running release)"


def _shown_values(item, at_default):
    """An item's values as the screens say them (Ansible's effective values: each node's own variable or its own
    default), each tagged "(default)" when every node of it is on its own default ("default on 2 of them": some);
    a version's newest first (the convergence's order of real values), its nodes below the newest the ones changing
    (never down; RUNNING apart) -> the item."""
    shown, running = [], []
    for text, members in item["values"]:
        if item["key"] == "cassandra_package_version" and str(text) in ("", '""', "''"):
            running += members  # (the release each node runs: no value to rank, no node to change)
            continue
        on_default = [m for m in members if m in at_default]
        tag = " (default)" if len(on_default) == len(members) else \
            " (default on %d of them)" % len(on_default) if on_default else ""
        # (a node without the variable: its default not known here, made of its facts or a filter)
        said = UNKNOWN if text in (COLLECTION_DEFAULT, "(not set)") else _yaml_text(named_value(text))
        shown.append((said + tag, members, text))
    values = [(text, members) for text, members, dummy in shown] + ([(RUNNING, running)] if running else [])
    changing = item["changing"]
    if item["key"] in VERSIONS:
        changing = [n for dummy, members, dummy2 in shown[1:] for n in members]
    return dict(item, values=values, changing=changing, tie=item.get("tie") and item["key"] not in VERSIONS,
                newest=item["key"] in VERSIONS and not running)  # (a running release: which is newest not known)


def _between_items(values, drift, nodes, cluster, everyone, unmanaged, stock_of):
    """BETWEEN NODES' items: the settings not the same on every node, import_cluster's convergence over each node's
    effective value (its own variable, or its own default: stock_of(node, key)) of every setting off the default
    somewhere (drift): split only where the effective values differ -> [{name, key, values: [(text, nodes)] the most
    nodes first, tie, changing, kind}], their values as the screens say them."""
    keys = sorted(set(k for mine in drift.values() for k in mine))
    effective = {}
    for name in everyone:
        mine = values.get(name) or {}
        effective[name] = dict((k, mine[k] if k in mine else stock_of(name, k)) for k in keys)
        effective[name] = dict((k, v) for k, v in effective[name].items() if v is not MISSING)
    layout = {"cluster_group": cluster, "from_yours": {}, "yours": [],
              "nodes": [{"name": n, "read": True, "vars": effective[n], "hand_edits": [],
                         "dc": (nodes.get(n) or {}).get("dc"), "rack": (nodes.get(n) or {}).get("rack"),
                         "keep": {"cassandra_linux_manage": False} if unmanaged.get(n) else {}}
                        for n in everyone]}
    data = report_sections(layout, None)
    items, dummy = setting_items(layout, data, layout["nodes"])
    # (raw and dicts: for the convergence's action_text only, never read here; a node without the value there is a
    # Python marker, which Ansible cannot store: left out, the items plain data)
    items = [dict((k, v) for k, v in i.items() if k not in ("raw", "dicts")) for i in items]
    return [_shown_values(i, set(n for n in everyone if i["key"] not in (drift.get(n) or {}))) for i in items]


def _grep_paths(sources, cwd):
    """What the grep reads: each -i source (absolute), and the group_vars and host_vars dirs next to a source file
    when there; each once."""
    found = []
    for source in sources or []:
        if "," in str(source) and not os.path.exists(str(source)):  # (-i db1,db2,: a host list, no file)
            continue
        path = os.path.expanduser(str(source))
        path = os.path.normpath(path if os.path.isabs(path) else os.path.join(str(cwd or os.getcwd()), path))
        near = [] if os.path.isdir(path) else [os.path.join(os.path.dirname(path), d) for d in ("group_vars", "host_vars")]
        found += [p for p in [path] + [d for d in near if os.path.isdir(d)] if p not in found]
    return found


def _commands(inventory, default_inventory, hosts, cwd):
    """What the screens' commands need: the -i (none when it is ansible.cfg's), the cluster's group, the dir they
    are run from, the paths the grep reads."""
    paths = _grep_paths(inventory or ([default_inventory] if default_inventory else []), cwd)
    if default_inventory and out.same_sources(inventory, default_inventory):
        inventory = None
    return {"inventory": inventory or None, "hosts": hosts or None, "cwd": cwd, "paths": paths}


def _read(values, nodes, cluster, facts):
    """cassandra_drift_sections' values, nodes, cluster, facts -> (the values as the roles read them, {node: its
    info}, [nodes], _rows' four, BETWEEN NODES' items)."""
    nodes = [dict(n) for n in nodes or []]
    by_name = dict((str(n["name"]), n) for n in nodes)
    everyone = [str(n["name"]) for n in nodes]
    values = _as_the_roles_read(dict((str(k), dict(v or {})) for k, v in (values or {}).items() if str(k) in by_name))
    facts = dict(facts or {})
    unmanaged = dict((n, as_bool(values.get(n, {}).get("cassandra_linux_manage", True)) is False) for n in everyone)

    def stock_of(node, key):
        return _stock(key, values.get(node) or {}, node, facts.get(node))

    rows, drift, other, per_node = _rows(values, facts)
    items = _between_items(values, drift, by_name, cluster, everyone, unmanaged, stock_of)
    return values, by_name, everyone, rows, drift, other, per_node, items


def cassandra_drift_differ(values, nodes, cluster="", facts=None):
    """cassandra_drift_sections' values, nodes, cluster, facts -> BETWEEN NODES' settings alone (drift_fix's), no
    section laid out."""
    return _read(values, nodes, cluster, facts)[-1]


def cassandra_drift_sections(values, nodes, cluster="", facts=None, inventory=None, default_inventory=None, hosts="",
                             cwd=None, width=None, reads=None):
    """values: cassandra_drift_values' (Ansible's values of each node); nodes: [{name, dc, rack}] in the inventory's
    order; cluster: the cluster's group; facts: {node: its facts} when the nodes were read (a default made of them
    resolved); inventory, default_inventory, hosts, cwd: the commands' (cassandra_command's; the inventory's dirs:
    the grep's); width: the lines' ("terminal": the screen's, SCREEN_WIDTH at most, the values cut; default the
    report's); reads: {node: the lines drift's OS read printed on it} (None: the nodes not read) ->
    {stock: [OFF STOCK's lines: the table setting, inventory, default, nodes], between: [BETWEEN NODES' lines],
    look: [WORTH A LOOK's lines], fixes: [FIXES' lines: the hand edits of each setting that differs], differ:
    [BETWEEN NODES' settings, cassandra_drift_differ's], screen: {nodes, between, stock, next: the screen's blocks
    (cassandra_drift_screen)}, counts: {stock, between, kept, look}, said: the counts in words (the report's
    verdict, the nodes' apart)}. Secrets shown ****. No file is named: where a value is set is Ansible's precedence,
    the grep finds the files."""
    width = min(SCREEN_WIDTH, terminal_width()) if width == "terminal" else int(width) if width else REPORT_WIDTH
    values, by_name, everyone, rows, dummy, other, per_node, items = _read(values, nodes, cluster, facts)
    commands = _commands(inventory, default_inventory, hosts, cwd)
    groups = named_groups([{"name": n, "dc": by_name[n].get("dc"), "rack": by_name[n].get("rack")} for n in everyone])

    def who(members):
        return who_text(members, everyone, groups)

    kept = _kept(values)
    stock = _stock_lines(rows, other, per_node, kept, who, by_name, everyone, width, cluster)
    table = min(width, SCREEN_WIDTH)  # (the change format's tables: SCREEN_WIDTH at most, in the report too)
    between = _between_block(items, by_name, everyone, table, commands, cluster)
    found = look.findings(values, facts, None if reads is None else [
        look.node_read(n, reads[n], (facts or {}).get(n)) for n in everyone if n in reads])
    worth = _look_block(found, everyone, reads, who, cluster)  # (WORTH A LOOK)
    screen = {"nodes": len(everyone), "stock": _stock_screen(rows, kept, who, width, cluster),
              "between": _between_block(items, by_name, everyone, table, commands, cluster, BETWEEN_SHOWN),
              "next": _next(items, commands)}
    # (a blank line inside a section: a space, as on the screen; an empty one is a rule there)
    return {"stock": [line.rstrip() or " " for line in stock], "between": [line.rstrip() or " " for line in between],
            "look": worth, "fixes": _fix_guide(items, commands, width), "screen": screen, "differ": items,
            "counts": {"stock": len(rows), "between": len(items), "kept": len(kept), "look": len(found)},
            "said": _counts_said(len(rows), len(items), len(kept), len(found))}


def _counts_said(stock, between, kept, look):
    """The report's verdict but the nodes': "19 settings off stock, 2 differ between nodes, 1 file kept by hand, 6
    worth a look", "at stock, nodes alike"."""
    said = [out.plural(stock, "setting") + " off stock" if stock else "at stock",
            out.plural(between, "differs", "differ") + " between nodes" if between else "nodes alike"]
    if kept:
        said.append(out.plural(kept, "file") + " kept by hand")
    if look:
        said.append("%d worth a look" % look)
    return ", ".join(said)


def _look_block(found, everyone, reads, who, cluster=""):
    """WORTH A LOOK (plugin_utils/cassandra_worth_a_look.py): what works but deserves a look, on the screen and in
    the report alike (SCREEN_WIDTH); reads None: the nodes not read, the settings only."""
    said = out.plural(len(found), "finding") if found else "none"
    lines = _heading("WORTH A LOOK", cluster, said)
    if reads is None:
        lines += ["  the settings only: the nodes were not read (-e drift_nodes=false)"]
    elif len(reads) < len(everyone):
        lines += fill_text("the settings only on %s: not read (the run's output says why)" % out.nodes(
            [n for n in everyone if n not in reads]), SCREEN_WIDTH, "  ", "  ")
    return [line.rstrip() or " " for line in lines + look.lines(found, who, SCREEN_WIDTH)]


def _sync_rows(nodes, stops):
    """apply_config's compare of each node (cassandra_drift_sync's nodes) -> ([(what, [nodes])] the nodes not in sync
    first, how many nodes differ from the inventory, how many were not compared)."""
    order, rows = [], {}
    off = unseen = 0
    for node in nodes or []:
        if not boolean(node.get("compared", True), strict=False):
            unseen += 1
            # (it stops before its compare: none made; else what was seen: no result of the compare for it)
            text = "not compared (apply_config stops first)" if stops else \
                "not compared: the compare gave no result for %s"
            if text not in rows:
                order.append(text)
            rows.setdefault(text, []).append(str(node.get("name")))
            continue
        # (the unit file, or the drop-in of the package's init script, that differs from the role's: by its name; one
        # apply_config writes only at the node's next restart, nothing else to do: said so, the node in sync)
        units = [u for u in node.get("unit") or [] if u]
        files = list(node.get("files") or []) + units
        parts = [", ".join(files)] if files else []
        if node.get("os"):
            parts.append("OS settings: %s" % ", ".join(str(i) for i in node["os"]))
        if node.get("medusa"):
            parts.append("Medusa")
        parts += sorted(set(str(i.get("section", "")) for i in (node.get("extras") or []) + (node.get("restart") or [])
                            if i.get("section") and not (i["section"] == "cassandra unit" and node.get("unit"))))
        todo = boolean(node.get("todo", False), strict=False) or bool(parts)
        later = units and parts == [", ".join(units)] and not boolean(node.get("todo", False), strict=False)
        if later:
            text = "in sync; %s written at its next restart (no effect now)" % ", ".join(units)
        elif todo:
            off += 1
            then = THEN.get(str(node.get("then") or "none"), ("no restart",))[0]
            text = "%s; %s" % ("; ".join(parts) or "its config files", then)
        else:  # (a node not running: its files compared, said so)
            text = "in sync" + (", " + NOT_RUNNING if not_running(node) else "")
        if text not in rows:
            order.append(text)
        rows.setdefault(text, []).append(str(node.get("name")))
    said = [(text % ("it" if len(rows[text]) == 1 else "them") if "%s" in text else text, rows[text])
            for text in sorted(order, key=lambda t: t.startswith("in sync"))]  # (for it, for them)
    return said, off, unseen


def cassandra_drift_sync(nodes, stops=None, command="", screen=False, refused=None):
    """nodes: [{name, compared (false: the compare left it no facts, unreachable or failed there: "not compared",
    never in sync), todo, then, files: [the config files that differ], os: [the OS settings], medusa: [Medusa's],
    extras: [{section}] (the repository, packages, firewall), restart: [{section}] (its Java, Cassandra's package,
    its unit), unit: [the unit files that differ from the role's, by name]}] as apply_config's compare left them;
    stops: apply_config's stops before any change (a procedure of
    its own: its lines); refused: its refusals once compared (a package file its source does not give: their
    lines, the way out last); command: apply_config --check --diff's; screen: the screen's block (IN SYNC, or NOT IN SYNC
    and how many nodes differ; the nodes in sync not listed when every node is) -> IN SYNC's lines.
    e.g. ([{name: db1, todo: True, then: restart, files: [cassandra.yaml]}, {name: db2}]) -> ["IN SYNC — ...",
    "  db1  cassandra.yaml; then restart", "  db2  in sync", ...]."""
    rows, off, unseen = _sync_rows(nodes, stops)
    alike = not off and not unseen and not stops and not refused
    state = _state(off, unseen, stops or refused, len(nodes or [])).upper()
    if not screen:  # (the report's section: its state, then the same rows)
        lines = ["%s %s the nodes against the inventory (apply_config's compare, nothing changed)" % (state, DASH)]
    else:
        lines = ["IN SYNC" if alike else "%s  %s" % (state, cassandra_drift_verdict(nodes, stops, refused=refused))]
        rows = [(text, members) for text, members in rows if not alike or text != "in sync"]
    for text, members in rows:  # (on the screen: SCREEN_WIDTH, a long file list on the next lines)
        nodes = out.nodes(members)  # (a long list wraps under its start, after the nodes)
        lines += fill_text("%s  %s" % (nodes, text), SCREEN_WIDTH, "  ", " " * min(len(nodes) + 2, 24)) if screen else [
            "  %s  %s" % (out.nodes(members), text)]
    if alike:
        count = len(nodes or [])
        lines.append("  %s the inventory: apply_config has nothing to apply" % (
            "every node matches" if not screen else "the node matches" if count == 1 else "all %d nodes match" % count))
    if stops:
        lines.append("  apply_config would stop before any change (a procedure of its own first):")
        lines += ["    %s" % line for line in stops]
    if refused:
        lines.append("  apply_config would stop before any change:")
        lines += out.fit(["    %s" % line for line in refused], SCREEN_WIDTH)
    if off and command:
        lines += ["  the settings themselves, before and after (changing nothing):", "    " + command]
    if unseen and not stops:
        lines.append("  WAY OUT  run drift again, then look at the run's output above for %s"
                     % ("it" if unseen == 1 else "them"))
    return lines


def _state(off, unseen, stops, count=0):
    """The verdict in a word or two: in sync, not in sync, not all compared (every node compared is in sync), none
    compared (count: the nodes)."""
    if unseen and not off and not stops:
        return "none compared" if unseen == count else "not all compared"
    return "not in sync" if off or unseen or stops else "in sync"


def cassandra_drift_verdict(nodes, stops=None, compared=True, refused=None):
    """cassandra_drift_sync's nodes, stops and refused; compared: false when no node was read (-e drift_nodes=false) -> the
    verdict on them: "in sync", "2 nodes differ from the inventory", "1 node not compared"..."""
    if not boolean(compared, strict=False):
        return "nodes not checked"
    dummy, off, unseen = _sync_rows(nodes, stops)
    said = []
    if off:
        said.append("%s from the inventory" % out.plural(off, "node differs", "nodes differ"))
    elif stops or refused:  # (its stop said under the title, once)
        said.append("apply_config would stop before any change")
    if unseen:
        said.append("%s not compared" % out.plural(unseen, "node"))
    return ", ".join(said) or "in sync"


# --- the screen: the verdict first, IN SYNC, BETWEEN NODES, OFF STOCK in a line (its table with -e
# drift_details=true, and in the report) ------------------------------------------------------------------------------

SCREEN_WIDTH = 79  # the most a line of the screen takes, whatever the terminal (a command apart)
BETWEEN_SHOWN = 10  # the settings BETWEEN NODES names on the screen at most
COLUMNS_MOST = 3  # value groups BETWEEN NODES puts in columns at most (more: each setting, then its values)
VALUES_SHOWN = 3  # the values of a setting BETWEEN NODES names on the screen at most (no table)


def _stock_said(rows):
    return out.plural(len(rows), "inventory setting") + " not at the default" if rows else \
        "none: the inventory gives every node the collection's default"


def _between_said(items):
    return out.plural(len(items), "setting differs", "settings differ") + " in the inventory"


BETWEEN_NONE = "none: the inventory gives every node the same value of every setting"


def _stock_screen(rows, kept, who, width, cluster=""):
    """OFF STOCK on the screen: how many settings, in a line (the table: drift_details and the report); the files
    kept by hand."""
    lines = _heading("OFF STOCK", cluster, _stock_said(rows) + (" (in the report)" if rows else ""))
    return lines + [line for name, members in kept for line in fill_text(
        "kept by hand (%s): %s on %s" % (KEEP_FILES, name, who(members)), width, "  ", "  ")]


def _command(commands, name, extra=None):
    """A collection playbook's command line, as a screen's own line (4 columns in), with the run's -i and group."""
    return "    " + out.command(name, inventory=commands["inventory"], hosts=commands["hosts"], extra=extra,
                                cwd=commands["cwd"])


def _next(items, commands):
    """NEXT: drift_fix --check when a setting that differs is one it may align (its --check says which it does:
    the others by hand, BETWEEN NODES' grep); the cluster's health: health_check's."""
    lines = ["NEXT"]
    if any(not fix.left_why(item) for item in items):
        lines += ["  give the nodes one value, in the inventory (what it would write):",
                  _command(commands, "drift_fix", ["--check"])]
    return lines + ["  the cluster's health, live:", _command(commands, "health_check")]


def _yaml_text(text):
    """A boolean as YAML writes it (true, false), as the screen's other values say it; None (YAML's null, ~) as
    EMPTY."""
    return {"True": "true", "False": "false", "None": EMPTY}.get(text, text)


def _between_value(text):
    """A value of a setting that differs as _shown_values says it (its secrets as drift says them)."""
    return _secret_text(text)


def _between_table(items, nodes, everyone, width, indent="", shown=None):
    """BETWEEN NODES' table (plugin_utils/cassandra_changes.py): a column per group of nodes when every setting
    splits the nodes the same way into COLUMNS_MOST groups at most (no direction: group 1 | group 2), else a row
    per value of each setting (VALUES_SHOWN at most with shown); then the groups -> [line]."""
    groups = changes.Groups(everyone, _places(nodes, everyone))
    splits = set(frozenset(frozenset(members) for dummy, members in item["values"]) for item in items)
    columns = [frozenset(members) for dummy, members in items[0]["values"]]
    rows = []

    def value(text):
        return _secret_text(text).replace(out.NBSP, " ")

    def file_line(item):
        return [("", changes.line_of(item["key"])[1])] if changes.line_of(item["key"])[1] else []
    if len(splits) == 1 and len(columns) <= COLUMNS_MOST and any(len(c) > 1 for c in columns):
        labels = [groups.label(c) for c in columns]
        for item in items[:shown]:
            cells = dict((frozenset(members), value(text)) for text, members in item["values"])
            rows.append(changes.Row(item["name"], [cells[c] for c in columns], "", file_line(item)))
        head = labels + [""]
    else:
        for item in items[:shown]:
            values = item["values"][:VALUES_SHOWN] if shown else item["values"]
            rows += [changes.Row(item["name"] if i == 0 else "", [value(text)], groups.label(members))
                     for i, (text, members) in enumerate(values)]
            if len(values) < len(item["values"]):
                rows.append(changes.Row("", ["(%d more: report)" % (len(item["values"]) - len(values))]))
            rows[-1].lines = file_line(item)
        head = ["inventory", "nodes"]
    return changes.screen(head, rows, groups, width, indent)


def _between_block(items, nodes, everyone, width, commands, cluster="", shown=None):
    """BETWEEN NODES: the cluster, the table of the settings (shown: that many at most, the screen's), the grep that
    finds where the inventory's files set each one, the command that shows an edit's effect."""
    if not items:
        return _heading("BETWEEN NODES", cluster, BETWEEN_NONE)
    lines = _heading("BETWEEN NODES", cluster, _between_said(items)) + [" "]
    lines += _between_table(items, nodes, everyone, width, "  ", shown)
    if shown and len(items) > shown:
        lines += [" ", "  %d more: see BETWEEN NODES in the report" % (len(items) - shown)]
    lines += [" ", "  where it is set:"] + ["    " + _grep([item["key"]], commands) for item in items[:shown]]
    check = out.command("apply_config", inventory=commands["inventory"], hosts=commands["hosts"],
                        extra=["--check", "--diff"], cwd=commands["cwd"])
    return lines + fill_text("(%s; no line found: the default applies)" % GREP_NOTE, width, "      ", "  ") + [
        " ", "  after an inventory edit:", "    " + check]


# --- FIXES: the hand edits that give every node one value of a setting that differs ---------------------------------

def _fix_guide(items, commands, width):
    """FIXES' lines (the report): each setting that differs (BETWEEN NODES' items), its values as Ansible gives them
    to the nodes (the newest first for a version), a word of care; then the command that finds where the
    inventory's files set them, and how to check the edits. Where a value comes from is Ansible's to say
    (precedence, -e, plugins): not modelled."""
    if not items:
        return []
    lines = ["FIXES  by hand: to give every node one value, edit where the inventory sets it"]
    for item in items:
        lines.append("  " + item["name"])
        for i, (text, members) in enumerate(item["values"]):
            newest = "newest: " if i == 0 and item.get("newest") else ""
            lines += fill_text("%s%s on %s" % (newest, _between_value(text),
                                               out.nodes(members)), width, "    ", "  ")
        lines += [line for care in _care(item) for line in fill_text("take care: " + care, width, "    ", "  ")]
    keys = sorted(set(item["key"] for item in items))
    check = out.command("apply_config", inventory=commands["inventory"], hosts=commands["hosts"],
                        extra=["--check", "--diff"], cwd=commands["cwd"])
    return lines + ["  where: " + _grep(keys, commands)] + fill_text("(%s)" % GREP_NOTE, width, "    ", "  ") + [
        "  then: review the edits (git diff in a git repository), then", "    " + check]


def _care(item):
    """What to take care of before giving every node one value of item's setting: not an edit apply_config makes
    alone (a data move, a cluster-wide switch, an upgrade, a keystore), a value sized for the machine, a version a
    node never goes down -> [texts]. (The playbooks' logins are no node setting: never between nodes.)"""
    found = []
    if item.get("kind") in ("move", "switch", "version", "keystore"):
        found.append(KINDS[item["kind"]][1])
    elif item.get("kind") in ("release", "java", "tool"):
        found.append("a node never goes down a version")
    if item["key"] in HARDWARE:
        found.append("sized for the machine: one value only where the machines are alike")
    return found


def cassandra_drift_screen(sections, nodes=None, stops=None, command="", cluster="", compared=True, details=False,
                           refused=None):
    """sections: cassandra_drift_sections' at the screen's width; nodes, stops, command, refused: cassandra_drift_sync's;
    compared: false when no node was read (-e drift_nodes=false); details: BETWEEN NODES with what changing costs and
    OFF STOCK's table (the report's sections), else OFF STOCK in a line -> the screen's lines: DRIFT, the cluster, its
    nodes and the verdict; IN SYNC (or NOT IN SYNC); BETWEEN NODES; WORTH A LOOK; OFF STOCK."""
    screen = sections["screen"]
    compared = boolean(compared, strict=False)
    # (the state in a word or two: the block under it says how many nodes differ, how many were not compared)
    state = _state(*_sync_rows(nodes, stops)[1:], stops=stops or refused, count=len(nodes or [])) if compared \
        else "not checked"
    lines = ["DRIFT  %s  %s  %s" % (cluster, out.plural(screen["nodes"], "node"), state),
             "  made by:  %s" % cassandra_build.label(), ""]
    if compared:
        lines += cassandra_drift_sync(nodes, stops, command, screen=True, refused=refused)
    else:
        lines += ["NOT CHECKED  the nodes", "  -e drift_nodes=false: the inventory alone, no node contacted"]
    # (the screen's sections, or the report's with details; what deserves a look: health_check's; a rule last,
    # above the report's name)
    shown = [sections["between"], sections["stock"]] if boolean(details, strict=False) else [screen["between"],
                                                                                             screen["stock"]]
    return lines + [""] + shown[0] + [""] + sections["look"] + [""] + shown[1] + [""] + screen["next"] + [""]


# --- drift_fix's screen (the change format: plugin_utils/cassandra_changes.py) ---------------------------------------

def _fix_table(aligned, items, nodes, width):
    """The settings drift_fix aligns: a row per value that changes (now, the inventory's after the fix, its
    nodes), the groups."""
    everyone = sorted(set(n for item in items for dummy, members in item["values"] for n in members))
    groups, rows = changes.Groups(everyone, _places(nodes, everyone)), []
    keys = set(a["key"] for a in aligned)
    for item in [i for i in items if i["key"] in keys]:
        for dummy, members in item["values"]:  # (groups numbered as drift numbers them: its order)
            groups.label(members)
        top = _secret_text(item["values"][0][0])
        line = changes.line_of(item["key"])[1]
        for i, (text, members) in enumerate(item["values"][1:]):
            rows.append(changes.Row(item["name"] if i == 0 else "", [_secret_text(text), top], groups.label(members),
                                    [("", line)] if line and i == len(item["values"]) - 2 else []))
    return changes.screen((changes.NOW, changes.INVENTORY, "nodes"), rows, groups, width, "  ")


def _fix_files(files, diff, width):
    """The files drift_fix writes: each with how many variables it sets and takes out; diff: each one's unified
    diff (its secrets ****), never cut."""
    rows = []
    for f in files:
        before, after = fix.top_keys(f["before"] or "") or {}, fix.top_keys(f["after"]) or {}
        set_ = [k for k in after if k not in before or not fix.same(before[k], after[k])]
        out_ = [k for k in before if k not in after]
        rows.append((f["path"], ", ".join(w for w in (
            out.plural(len(set_), "variable") + " set" if set_ else "",
            out.plural(len(out_), "variable") + " taken out" if out_ else "", "a new file" if f.get("new") else "",
            "file removed (only import_cluster's comments were left)" if f.get("gone") else "") if w)))
    lines = aligned_rows(rows, "  ", width)
    if diff:
        for f in files:
            # (each whole text masked first: a secret's lines away from its key's masked too)
            before, after = (mask_lines((text or "").splitlines()) for text in (f["before"], f["after"]))
            body = list(difflib.unified_diff(before, after, lineterm="", n=2))[2:]
            lines += [" "] + ["  " + line for line in changes.diff_lines("", f["path"], body)[1:]]
    return lines


# what to do on each kind of stop of the cassandra_drift_fix lookup (its "stop"); values: a grep per setting too
FIX_WAY_OUT = {
    "layout": "run it with -i naming one inventory dir (a hosts file and its group_vars and host_vars, or a dir"
              " of them), or edit by hand where these find each setting, then run drift:",
    "file": "change that file (its rights, its layout) or edit by hand where these find each setting, then run"
            " drift_fix again:",
    "values": "edit by hand where these find each setting, then run drift:",
    "content": "run it with -i the whole dir (below), move that file out of the dir, or edit by hand where"
               " these find each setting, then run drift:",
    "read": "correct what Ansible says above, then run drift_fix again",
    "error": "edit by hand where these find each setting, then run drift (the error above is drift_fix's own)",
    "size": "give -i an inventory dir of the cluster's own (fewer files), or edit by hand where these find each"
            " setting, then run drift:"}
FIX_SHOWN = 10  # the reasons a refusal lists at most


def _on_disk(root, path):
    """A file's text as it is now (None: no file, or not read)."""
    try:
        with open(os.path.join(str(root), str(path)), "rb") as f:
            return f.read().decode("utf-8")
    except (IOError, OSError, UnicodeDecodeError):
        return None


def cassandra_drift_fix_changed(files, root, cluster=""):
    """drift_fix's files (the lookup's), its dir -> the lines of its stop when a file's text is no longer the one
    it read (by hand, another run: never written over), [] when none."""
    changed = [f["path"] for f in files or [] if _on_disk(root, f["path"]) != f["before"]]
    if not changed:
        return []
    return _heading("REFUSED  drift_fix", cluster, "nothing was written") + [
        "  changed since this run read them:"] + ["    " + p for p in changed] + [
        "  WAY OUT  run drift_fix again (it reads the files as they are now)"]


def cassandra_drift_fix_failed(files, root, cluster=""):
    """After a write that failed: the lines of its FAILED block, the files written (as the fix has them now) and
    the others, its WAY OUT."""
    done = [f["path"] for f in files or [] if _on_disk(root, f["path"]) == (None if f.get("gone") else f["after"])]
    left = [f["path"] for f in files or [] if f["path"] not in done]
    lines = ["FAILED  drift_fix  %s  a file could not be written" % cluster, "  written:" + ("" if done else " none")]
    lines += ["    " + p for p in done] + ["  not written:"] + ["    " + p for p in left]
    return lines + ["  (the write's own error is hidden: the files hold secrets)",
                    "  WAY OUT  check the files not written, then run drift_fix again (it reads",
                    "           the files as they are now)"]


def cassandra_drift_fix_screen(result, items, nodes=None, cluster="", check=False, diff=False, inventory=None,
                               default_inventory=None, hosts="", cwd=None, width=None):
    """result: the cassandra_drift_fix lookup's (files, aligned, left, refused, stop, git); items: BETWEEN NODES'
    (cassandra_drift_differ's); nodes: [{name, dc, rack}]; check: --check (nothing written); diff: the files' diffs
    too (--diff; the report always); inventory..cwd: the commands' (cassandra_command's) -> the lines: DRIFT FIX
    (or REFUSED, NOTHING TO DO), the settings aligned (the change format), the files, the settings left to a hand edit, NEXT."""
    width = min(SCREEN_WIDTH, int(width or SCREEN_WIDTH))
    commands = _commands(inventory, default_inventory, hosts, cwd)
    by_name = dict((str(n["name"]), dict(n)) for n in nodes or [])
    files, aligned, left = result.get("files") or [], result.get("aligned") or [], result.get("left") or []
    if result.get("refused"):
        lines = _heading("REFUSED  drift_fix", cluster, "nothing was written") + ["  what stops it:"]
        lines += [part for why in result["refused"][:FIX_SHOWN] for part in fill_text(mask(why), width, "    ", "  ")]
        if len(result["refused"]) > FIX_SHOWN:
            lines.append("    (%d more)" % (len(result["refused"]) - FIX_SHOWN))
        stop = result.get("stop") or "values"
        lines += fill_text("WAY OUT  " + FIX_WAY_OUT[stop], width, "  ", "         ")
        if stop == "content" and result.get("dir"):  # (the whole dir: its every inventory read, then checked)
            lines += ["    " + out.command("drift_fix", inventory=_from_cwd(result["dir"], commands["cwd"]),
                                           hosts=cluster, extra=["--check"])]
        greps = [] if stop == "read" else [i for i in items if i["key"] in set(a["key"] for a in aligned)] or [
            i for i in items if not fix.left_why(i)]
        return lines + ["    " + _grep([i["key"]], commands) for i in greps[:BETWEEN_SHOWN]]
    if not files:
        lines = _heading("NOTHING TO DO  drift_fix", cluster, "no setting differs between nodes" if not items else
                         "nothing to write" if not left else "no setting it aligns")
    else:
        lines = _heading("DRIFT FIX", cluster, "--check: nothing written" if check else
                         "the inventory written, no node changed") + ["  made by:  %s" % cassandra_build.label(), ""]
        lines += ["%s  %s on the value most nodes have" % (
            "WOULD ALIGN" if check else "ALIGNED", out.plural(len(aligned), "setting")), " "]
        lines += _fix_table(aligned, items, by_name, width) + [""]
        lines += ["%s  %s of the inventory, never a node" % (
            "WOULD WRITE" if check else "WRITTEN", out.plural(len(files), "file")), " "]
        lines += _fix_files(files, diff, width)
        if not diff:
            lines += [" ", "  the edits line by line: --diff, and the report"]
    if left:
        lines += ["", "LEFT AS THEY ARE  %s, to edit by hand if at all" % out.plural(len(left), "setting")]
        for name, why in left:
            key = next((i["key"] for i in items if i["name"] == name), name)
            lines += [" ", "  " + name] + fill_text(why, width, "    ", "  ") + ["    " + _grep([key], commands)]
    if not files:
        return lines
    status = (result.get("git") or {}).get("lines") or []
    if status and not check:  # (observed: git status before the write)
        more = ["  (%d more)" % (len(status) - FIX_SHOWN)] if len(status) > FIX_SHOWN else []
        lines += ["", "WARNING  not committed in git before the fix (??: untracked, not in git diff):"]
        lines += ["  " + line for line in status[:FIX_SHOWN]] + more
    lines += ["", "NEXT"]
    if check:
        lines += ["  write it (the same command without --check):", _command(commands, "drift_fix")]
    elif (result.get("git") or {}).get("rc") == 0:
        lines += ["  review the edits:", "    git diff"]
    else:  # (observed: git status gave no status there, or no git)
        rc = (result.get("git") or {}).get("rc")
        lines += ["  review the edits: the report has them (no git status of the inventory dir%s)" % (
            ": rc %s" % rc if rc is not None else "")]
    return lines + ["  then, what apply_config would change on the nodes:",
                    _command(commands, "apply_config", ["--check", "--diff"]), ""]


class FilterModule(object):
    def filters(self):
        return {"cassandra_drift_values": cassandra_drift_values,
                "cassandra_drift_sections": cassandra_drift_sections,
                "cassandra_drift_sync": cassandra_drift_sync, "cassandra_drift_verdict": cassandra_drift_verdict,
                "cassandra_drift_screen": cassandra_drift_screen, "cassandra_drift_differ": cassandra_drift_differ,
                "cassandra_drift_fix_screen": cassandra_drift_fix_screen,
                "cassandra_drift_fix_changed": cassandra_drift_fix_changed,
                "cassandra_drift_fix_failed": cassandra_drift_fix_failed}

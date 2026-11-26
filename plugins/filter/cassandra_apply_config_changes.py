# Copyright: Contributors to the community.cassandra collection
# GNU General Public License v3.0+ (see COPYING or https://www.gnu.org/licenses/gpl-3.0.txt)
"""apply_config's view of what changes on the nodes: WILL CHANGE (a real run, before its question) or WOULD CHANGE
(--check, in its recap), in the change format of every screen (plugin_utils/cassandra_changes.py): a table of what
changes (the inventory variable, the real line of the file under it, its value now and the inventory's, the group of
nodes), the groups of nodes, the long values; with --diff each file's unified diff once per group of nodes with the
same one (DIFF_LINES lines at most, the rest in the .diff file), else the .diff file named.
The .diff file (cassandra_apply_config_diff_text): the groups, then every file's unified diff, once per group of
nodes with the same one. Secrets are masked in both (the role's diffs are). cassandra_apply_config_diff_warning: the
WARNING of a .diff file not written."""

from __future__ import absolute_import, division, print_function
__metaclass__ = type

import re

from ansible_collections.community.cassandra.plugins.filter import cassandra_apply_config as ac
from ansible_collections.community.cassandra.plugins.plugin_utils import cassandra_changes as changes
from ansible_collections.community.cassandra.plugins.plugin_utils import cassandra_output as out
from ansible_collections.community.cassandra.plugins.plugin_utils.cassandra_secrets import mask

WILL, WOULD = "WILL CHANGE", "WOULD CHANGE"
WIDTH = changes.WIDTH
COLUMNS = (changes.NOW, changes.INVENTORY, "nodes")
# the lines of a diff shown on screen (--diff), the rest in the .diff file
DIFF_LINES = 20
LAYOUT = "(comments, layout)"  # a file's lines that change no setting
LOOSE = "(no variable)"  # lines of a file no variable writes, removed or added together (an XML element)
HEADER = 'header "# Managed by Ansible"'
_XML_COMMENT = re.compile(r"<!--.*?-->", re.S)


def _in_comments(lines):
    """The indexes of an XML file's lines inside a comment (a setting written there is none)."""
    text, found, at = "\n".join(lines), set(), 0
    starts = [0]
    for line in lines:
        at += len(line) + 1
        starts.append(at)
    for m in _XML_COMMENT.finditer(text):
        found.update(i for i in range(len(lines)) if starts[i] < m.end() and starts[i + 1] > m.start())
    return found


def _value(key, setting, read):
    """A setting's value as the table says it: absent; a line written under a true variable: true when there; the
    variable's value in a line the template puts one in (read); a line of one form: present."""
    variable, switch, value = read
    if setting is None:
        return "false" if switch and not switch[1] else "true" if switch else ac.ABSENT
    if setting[0] is None and switch:
        return "false" if switch[1] else "true"
    if setting[0] is None:
        return ac.PRESENT if value is None else value
    return ac._shown_value(key, setting)


def _file_line(key, setting, yaml_file):
    """A setting's line in the file as the table shows it under its variable (masked; a YAML key as key: value)."""
    if yaml_file or setting[2] is None:
        return "%s: %s" % (key.rsplit(".", 1)[-1], ac._shown_value(key, setting))
    return mask(setting[2]).replace("\r", "\\r")


_HUNK = re.compile(r"^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@")


def _touched(diff):
    """The indexes of the lines a unified diff removes from the live file, and of the ones it writes in the new one
    -> (removed, added)."""
    removed, added, old, new = set(), set(), None, None
    for line in ac._lines(diff):
        hunk = _HUNK.match(line)
        if hunk:  # (an empty side starts after its line)
            old = int(hunk.group(1)) - (hunk.group(2) != "0")
            new = int(hunk.group(3)) - (hunk.group(4) != "0")
        elif old is not None and line[:1] in (" ", "-"):
            removed.update([old] if line[:1] == "-" else [])
            old += 1
            new += line[:1] == " "
        elif old is not None and line[:1] == "+":
            added.add(new)
            new += 1
    return removed, added


def _spans(settings, size):
    """{the index of a YAML key's line: the index of the next key's} (the last: the file's end)."""
    starts = sorted(set(v[1] for v in settings.values()))
    return dict(zip(starts, starts[1:] + [size]))


def _file_rows(name, node):
    """One node's changes in one file -> [(variable or key, now, inventory, [(mark, line, its value in it)])]; its
    other changed
    lines (comments, blank lines, a line moved, a line inside an XML comment) as one row, LAYOUT."""
    per_node, new_file, unread = ac._node_settings(name, [node])
    if new_file:
        return [("(the whole file)", ac.ABSENT, "written", [])]
    if unread:
        return [("(not read, or changed since it was compared: run apply_config again)", "", "", [])]
    if node["name"] not in per_node or name not in node["diffs"]:
        return []
    before, after, (secrets, secret_lines) = per_node[node["name"]]
    yaml_file = name.endswith((".yaml", ".yml"))
    removed, added = _touched(node["diffs"][name])
    live = ac._masked(node["texts"][name])
    new = ac._patched(live, node["diffs"][name])[0]
    # (a line inside an XML comment is no setting; the lines of a YAML key run to the next key: its value's)
    hidden = (_in_comments(live), _in_comments(new)) if name.endswith(".xml") else (set(), set())
    spans = [_spans(before, len(live)), _spans(after, len(new))] if yaml_file else [{}, {}]
    rows = []
    for key in list(after) + [k for k in before if k not in after]:
        a, b = before.get(key), after.get(key)
        if not ac._key_changed(key, before, after, secrets, secret_lines, yaml_file) or \
                (a and a[1] in hidden[0]) or (b and b[1] in hidden[1]):
            continue
        for lines, setting, span in ((removed, a, spans[0]), (added, b, spans[1])):
            if setting:
                lines.difference_update(range(setting[1], span.get(setting[1], setting[1] + 1)))
        read = changes.variable_of(name, (a or b)[2] or "", key if yaml_file else None)
        now, inventory = ac._change(_value(key, a, read), _value(key, b, read))
        # (each line with the value its column shows, when the line holds it: the table names both alike)
        lines = [(mark, text, value if value and value in text else None)
                 for mark, v, value in (("-", a, now), ("+", b, inventory)) if v is not None
                 for text in [_file_line(key, v, yaml_file)]]
        name_of = read[0] or (key if yaml_file or (a or b)[2] is None else mask(key))
        # (a line of the file read whole, its value changed: its old line removed, its new one added, one row)
        other = next((r for r in rows if r[0] == name_of and read[0] and (r[2] == ac.ABSENT) != (inventory == ac.ABSENT)
                      and len(r[3]) == 1 and len(lines) == 1), None)
        if other:
            rows[rows.index(other)] = (name_of, other[1] if b else now, inventory if b else other[2],
                                       sorted(other[3] + lines, key=lambda line: line[0] != "-"))
        else:
            rows.append((name_of, now, inventory, lines))
    # (a line removed and added the same: at another place, no setting changes)
    moved = set(r[3][0][1] for r in rows if [line[0] for line in r[3]] == ["-"]) & set(
        r[3][0][1] for r in rows if [line[0] for line in r[3]] == ["+"])
    kept = [r for r in rows if not (len(r[3]) == 1 and r[3][0][1] in moved)]
    return _loose(kept, yaml_file) + ([(LAYOUT, "", "", [])] if removed or added or len(kept) < len(rows) else [])


def _loose(rows, yaml_file):
    """The rows of whole lines no variable writes, removed (or added) one after the other: one row, each of its
    lines with its own mark (a multi-line XML element: never its first line alone)."""
    if yaml_file:
        return rows
    found = []
    for row in rows:
        whole = not row[0].startswith("cassandra_") and len(row[3]) == 1 and row[3][0][1] == row[0]
        if whole and found and found[-1][0] == LOOSE and found[-1][3][-1][0] == row[3][0][0]:
            found[-1] = found[-1][:3] + (found[-1][3] + row[3],)
        elif whole:
            found.append((LOOSE, row[1], row[2], list(row[3])))
        else:
            found.append(row)
    return found


def _sections(node):
    """A node's changes -> [(section, (name, now, inventory, lines))] in the order of the view: each file, its
    owner and mode, a directory, Medusa, the other sections, the OS settings."""
    found = []
    for name in sorted(set(node["diffs"]) | set(node["wholes"]) | set(node["perms"]) | set(node["headers"]),
                       key=ac._order):
        if name in node["wholes"]:
            found.append((name, ("(whole file: secrets)", node["wholes"][name], "written", [])))
        elif name in node["diffs"]:
            found += [(name, row) for row in _file_rows(name, node)]
        if name in node["perms"]:
            found.append((name, ("owner:group mode",) + tuple(node["perms"][name]) + ([],)))
        if name in node["headers"]:
            found.append((name, (HEADER, ac.ABSENT, "added", [])))
    for name, (before, after) in sorted(node["dirs"].items()):
        found.append((name, ("owner:group mode", before, after, [])))
    for name, before, after in node["other"]:
        found.append((name, ("points to" if name.startswith("/") else "state", before, after, [])))
    found += [(ac.MEDUSA_SECTION, (i, b, a, [])) for i, b, a in node["medusa"]]
    for section, title in ac.EXTRA_SECTIONS.items():
        found += [(title, (i, b, a, [])) for s, i, b, a in node["extra"] if s == section]
    for item, b, a in node["os"]:  # (a read-ahead in KB)
        label, unit = ac._os_setting(item)
        found.append(("OS settings", (label, (unit or str)(b), (unit or str)(a), [])))
    return found


def _diff_body(diff):
    """A file's unified diff from its first hunk (the header lines of the tool left out)."""
    lines = ac._lines(diff)
    at = next((i for i, line in enumerate(lines) if line.startswith("@@")), len(lines))
    return lines[at:]


def _places(hostvars, names):
    """{node: "dc1/rack1"} of the nodes whose DC is known: their groups of nodes said by them."""
    found = {}
    for name in names:
        mine = (hostvars or {}).get(name) or {}
        if mine.get("cassandra_dc"):
            found[name] = "%s/%s" % (mine["cassandra_dc"], mine.get("cassandra_rack") or "?")
    return found


def _view(nodes, hostvars=None):
    """The nodes -> (the table's rows, the groups, the long values, [(file, label, diff lines)], the nodes changed):
    a row per change and set of nodes with it, the sections (files) in the view's order."""
    prepared = [ac._prepare(n) for n in nodes or []]
    names = [n["name"] for n in prepared]
    groups, named = changes.Groups(names, _places(hostvars, names)), changes.Named()
    found, order = {}, []
    for node in prepared:
        for section, row in _sections(node):
            key = (section, row[0], row[1], row[2], tuple(row[3]))
            if key not in found:
                order.append(key)
            found.setdefault(key, []).append(node["name"])
    sections = sorted(set(k[0] for k in order), key=lambda s: (ac._order(s), [k[0] for k in order].index(s)))
    rows = []
    for section in sections:
        rows.append(changes.Row(section, []))
        rows += [changes.Row(key[1], key[2:4], groups.label(found[key]), key[4]) for key in order if key[0] == section]
    diffs = []
    for name in sorted(set(f for n in prepared for f in n["diffs"]), key=ac._order):
        for members, body in changes.same_diffs([(n["name"], _diff_body(n["diffs"][name])) for n in prepared
                                                 if name in n["diffs"]]):
            diffs.append((name, groups.counted(members), body))
    return rows, groups, named, diffs, set(n for members in found.values() for n in members)


def cassandra_apply_config_changes(nodes, check=False, width="terminal", show_diff=False, diff_file="", margin=0,
                                   cwd=None, hostvars=None, cluster=""):
    """nodes: the nodes' compare data (cassandra_apply_config's _prepare); hostvars: their DC and rack -> the view's
    lines: its title
    (WILL CHANGE, WOULD CHANGE under check; the cluster, what changes, on how many nodes), then the change table, the groups of
    nodes, the long values; [] when nothing changes.
    show_diff (--diff): each file's unified diff, once per group of nodes with the same one, DIFF_LINES at most (the
    rest: the .diff file, diff_file); without, a last line names diff_file. width: the lines fit in it ("terminal":
    the terminal's, WIDTH at most), margin columns less (the caller's indent); a diff line is never cut.
    cwd: diff_file said from it when it is under it."""
    diff_file = out.path_from(diff_file, cwd) if diff_file and cwd else diff_file
    width = min(ac._width(width, margin), WIDTH - margin) if str(width) == "terminal" else ac._width(width, margin)
    width = width or WIDTH
    rows, groups, named, diffs, changed = _view(nodes, hostvars)
    if not rows:
        return []
    sections = [r.name for r in rows if not r.cells]
    what = ", ".join(sections) if len(sections) <= 2 else out.plural(len(sections), "item")
    lines = ["  ".join(w for w in (WOULD if check else WILL, str(cluster or ""), what,
                                   out.plural(len(changed), "node")) if w)]
    lines += [" "] + changes.screen(COLUMNS, rows, groups, named, width)
    if show_diff:
        for name, label, body in diffs:
            lines += [" "] + changes.diff_lines(label, name, body, DIFF_LINES, diff_file or "")
    # (the .diff file is written only when a file has a diff: not for header lines or OS settings alone)
    if diff_file and diffs and not show_diff:
        lines += [" "] + _naming(["full diff:"], diff_file, width)
    return lines


def _cut_words(text, width, hang):
    """text in lines of width, the next ones from hang; a word longer than a line (a path in an error) cut after a
    /, else where the line ends -> [line]."""
    lines, line = [], ""
    for word in text.split(" "):
        while True:
            fits = len(line) + bool(line) + len(word) <= width
            if fits or (line.strip() and len(hang) + len(word) <= width):
                if not fits:
                    lines.append(line)
                    line = hang
                line += (" " if line.strip() else "") + word
                break
            room = width - len(line) - (1 if line.strip() else 0)
            cut = word.rfind("/", 0, room) + 1 or room  # (after a / that fits, else where the line ends)
            if cut <= 0 or room < 10:
                lines.append(line)
                line = hang
                continue
            lines.append(line + (" " if line.strip() else "") + word[:cut])
            line, word = hang, word[cut:]
    return lines + ([line] if line.strip() else [])


def _naming(words, path, width):
    """The lines of words then a path (a .diff file), in width: the path on the next line when it does not fit
    there, cut after a / when it does not fit a line alone (indented 2 more), a name longer than a line cut where
    the line ends -> [line]."""
    head = words[0]
    if len(head) + 1 + len(path) <= width:
        return [head + " " + path]
    indent = " " * (len(head) - len(head.lstrip()) + 2)
    room = max(10, width - len(indent))
    # (a part longer than a line alone: cut where the line ends)
    parts = [p[i:i + room] for p in re.findall(r"[^/]*/|[^/]+$", path) for i in range(0, len(p), room)]
    lines, line = [head], indent
    for part in parts:
        if len(line) + len(part) > width and line.strip():
            lines.append(line)
            line = indent
        line += part
    return lines + [line]


def cassandra_apply_config_diff_warning(error, path, width=WIDTH):
    """The WARNING of a .diff file not written: the error as observed, then the file's path on lines of its own
    (cut after a /, _naming), then where another dir is set; every line in width -> [line]."""
    return _cut_words("WARNING  the files' diffs of this run were not written: %s" % (error or "no error said"),
                      int(width), "  ") + _naming(["  the file:"], str(path), int(width)) + [
        "  cassandra_run_report_dir can name another dir"]


def cassandra_apply_config_diff_text(nodes, cluster="", check=False, asked=True, hostvars=None):
    """nodes, hostvars: as cassandra_apply_config_changes takes them -> the text of the .diff file: the groups of nodes as the
    screen names them, then every file's unified diff (masked as the role's), once per group of nodes with the same
    one; "" when no file has one."""
    dummy, groups, dummy2, diffs, dummy3 = _view(nodes, hostvars)
    if not diffs:
        return ""
    head = "%s: the files' diffs (%s), secrets masked" % (
        " ".join(w for w in ("apply_config", "--check" if check else "", str(cluster or "")) if w),
        "what a real run would write" if check else "what this run writes once you answer yes" if asked
        else "what this run writes")
    text = [head, ""] + [line.rstrip() for line in groups.lines()]
    for name, label, body in diffs:
        text += [""] + changes.diff_lines(label, name, body)
    return "\n".join(text)


class FilterModule(object):
    def filters(self):
        return {
            "cassandra_apply_config_changes": cassandra_apply_config_changes,
            "cassandra_apply_config_diff_text": cassandra_apply_config_diff_text,
            "cassandra_apply_config_diff_warning": cassandra_apply_config_diff_warning,
        }

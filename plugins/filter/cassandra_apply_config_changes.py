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

WILL, WOULD = "WILL CHANGE", "WOULD CHANGE"
WIDTH = changes.WIDTH
COLUMNS = (changes.NOW, changes.INVENTORY, "nodes")
# the lines of a diff shown on screen (--diff), the rest in the .diff file
DIFF_LINES = 20
LAYOUT = "(comments, layout)"  # a file's lines that change no setting
LOOSE = "(no variable)"  # lines of a file no variable writes, removed or added together (an XML element)
HEADER = 'header "# Managed by Ansible"'
_YAML_COMMENT = re.compile(r"(^|\s)#.*$")
_LEADING = re.compile(r"^[\s(]*(cassandra_\w+)")  # (an expression that writes a variable's value: "x if y else z")


def _active(name, lines):
    """Each line's text outside comments (an XML comment over several lines too; a # line of the other files; a
    YAML comment after a value), spaces and tabs at its ends left out ("": a comment, a blank line)."""
    if name.endswith(".xml"):
        found, inside = [], False
        for line in lines:
            kept, at = "", 0
            while at < len(line):
                end = line.find("-->", at) if inside else line.find("<!--", at)
                if end < 0:
                    kept += "" if inside else line[at:]
                    break
                kept += "" if inside else line[at:end]
                at, inside = end + (3 if inside else 4), not inside
            found.append(kept.strip(" \t"))
        return found
    if name.endswith((".yaml", ".yml")):
        return [_YAML_COMMENT.sub("", line).strip(" \t") for line in lines]
    return ["" if line.lstrip().startswith("#") else line.strip(" \t") for line in lines]


def _content(name, lines):
    """A file's lines that are no comment, spaces and tabs inside them made one: two files with the same change no
    setting (comments, layout)."""
    return [re.sub(r"[ \t]+", " ", line) for line in _active(name, lines) if line]


def _blocks(diff, same=None):
    """A unified diff -> [([live line indexes removed], [new line indexes added])], one per run of changed lines;
    same: a list given gets the (live, new) indexes of the lines it keeps, the ones out of its hunks too."""
    blocks, old, new, block = [], None, None, None
    for line in ac._lines(diff):
        hunk = _HUNK.match(line)
        if hunk:  # (an empty side starts after its line)
            start = int(hunk.group(1)) - (hunk.group(2) != "0")
            if same is not None:  # (the lines between two hunks: kept)
                at = (old, new) if old is not None else (0, 0)
                same.extend((at[0] + k, at[1] + k) for k in range(start - at[0]))
            old, new = start, int(hunk.group(3)) - (hunk.group(4) != "0")
            block = None
        elif old is not None and line[:1] in ("-", "+"):
            if block is None:
                block = ([], [])
                blocks.append(block)
            if line[:1] == "-":
                block[0].append(old)
                old += 1
            else:
                block[1].append(new)
                new += 1
        elif old is not None and line[:1] == " ":
            if same is not None:
                same.append((old, new))
            old, new, block = old + 1, new + 1, None
    return blocks


def _said(w, groups, active):
    """The value a line says of its template's variable: true/false for a line written when it is true (its text
    outside comments: there or not), the value in it, else there or not."""
    if not active:  # (the value of a line not there: absent; a line written when true: false)
        return ("false" if not w.switch[1] else "true") if w.switch and not w.group else ac.ABSENT
    if w.group:
        return groups[w.group - 1] or "(empty)"
    return ("true" if not w.switch[1] else "false") if w.switch else ac.PRESENT


def _pair_row(name, w, before, after):
    """A line of the file and the line the inventory writes there (before, after: (text, active text) or None), both
    from the same template line w -> (variable, now, inventory, lines), or None when the change is in comments."""
    if not (before and before[1]) and not (after and after[1]):
        return None
    lines = [(mark, side[0].strip(" \t").replace("\r", "\\r")) for mark, side in (("-", before), ("+", after)) if side]
    if before and after and before[1] and after[1]:
        groups = [w.pattern.match(side[0]).groups() for side in (before, after)]
        changed = [i for i in range(len(groups[0])) if groups[0][i] != groups[1][i]]
        # (each changed value's variable: the one an expression writes the value of, else all of its own)
        names = set(v for i in changed for v in (_LEADING.findall(w.expressions[i])[:1]
                                                 or changes._variables(w.expressions[i])))
        if before[0] == after[0] and ac.MASK in before[0]:  # (a secret the inventory changes: masked both sides)
            return w.variables[0], ac.MASK, ac.OTHER_SECRET, lines
        if len(names) != 1:
            return LOOSE, "", "", lines  # (no change of a value, or of several: the lines as they are)
        i = changed[0]
        flags = [changes.switched(w.expressions[i], g[i]) for g in groups]
        if all(flags):
            return flags[0][0], flags[0][1], flags[1][1], lines
        values = [g[i] or "(empty)" for g in groups]
        return names.pop(), values[0], values[1], [line + (value,) for line, value in zip(lines, values)]
    groups = [w.pattern.match(side[0]).groups() if side else () for side in (before, after)]
    said = [_said(w, g, bool(side and side[1])) for side, g in zip((before, after), groups)]
    variable = w.switch[0] if w.switch and not w.group else w.variables[0]
    return variable, said[0], said[1], [line + ((value,) if w.group else ()) for line, value in zip(lines, [
        v for v, side in zip(said, (before, after)) if side])]


def _text_rows(name, live, new, diff):
    """The changes of a file read by its lines (not YAML): each line the diff changes, outside comments, with its
    -/+; a line with the template's variable when that is certain (its template line is the only one it matches in
    its XML appender, the one value that changes in it), else as it is (LOOSE) -> [(variable, now, inventory,
    lines)]; the lines changed in comments alone, LAYOUT."""
    active = (_active(name, live), _active(name, new))
    places = (changes.contexts(name, live), changes.contexts(name, new))
    rows, quiet, kept = [], False, []
    blocks = _blocks(diff, kept)
    old = max([0] + [i + 1 for i, j in kept] + [i + 1 for b in blocks for i in b[0]])
    at = max([0] + [j + 1 for i, j in kept] + [j + 1 for b in blocks for j in b[1]])
    kept += [(old + k, at + k) for k in range(min(len(live) - old, len(new) - at))]  # (after the last hunk)
    # (a line the diff keeps, put in or out of an XML comment around it: a change of its own)
    blocks += [([i], [j]) for i, j in kept if j < len(new) and active[0][i] != active[1][j]]
    for removed, added in blocks:
        sides = [[(i, (lines[i], active[k][i]), changes.attribute(name, lines[i], places[k][i])) for i in indexes]
                 for k, (lines, indexes) in enumerate(((live, removed), (new, added)))]
        loose, used = [], set()
        for i, before, w in sides[0]:
            match = next((j for j, after, x in sides[1] if j not in used and w and x and
                          (x.pattern.pattern, x.variables, x.context) == (w.pattern.pattern, w.variables, w.context)), None)
            after = next((side for j, side, x in sides[1] if j == match), None)
            used.update([match] if match is not None else [])
            row = _pair_row(name, w, before, after) if w else None
            if row and row[0] == LOOSE:
                loose += row[3]
            elif row:
                rows.append(row)
            elif before[1]:
                loose.append(("-", before[0].strip(" \t")))
            quiet = quiet or (not before[1] and row is None)
        for j, after, x in sides[1]:
            if j in used:
                continue
            row = _pair_row(name, x, None, after) if x else None
            if row:
                rows.append(row)
            elif after[1]:
                loose.append(("+", after[0].strip(" \t")))
            quiet = quiet or not after[1]
        if loose:  # (a secret the inventory changes: the same **** both sides, said so)
            masked = ac.MASK in " ".join(t for m, t in loose if m == "-") and \
                sorted(t for m, t in loose if m == "-") == sorted(t for m, t in loose if m == "+")
            rows.append((LOOSE, ac.MASK if masked else "", ac.OTHER_SECRET if masked else "", loose))
    return rows + ([(LAYOUT, "", "", [])] if quiet or not rows else [])


def _value(key, setting):
    """A YAML key's value as the table says it: absent, or its value."""
    return ac.ABSENT if setting is None else ac._shown_value(key, setting)


def _file_line(key, setting):
    """A YAML key's line as the table shows it under its variable (masked): key: value."""
    return "%s: %s" % (key.rsplit(".", 1)[-1], ac._shown_value(key, setting))


_HUNK = re.compile(r"^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@")


def _touched(diff):
    """The indexes of the lines a unified diff removes from the live file, and of the ones it writes in the new one
    -> (removed, added)."""
    removed, added = set(), set()
    for gone, came in _blocks(diff):
        removed.update(gone)
        added.update(came)
    return removed, added


def _spans(settings, size):
    """{the index of a YAML key's line: the index of the next key's} (the last: the file's end)."""
    starts = sorted(set(v[1] for v in settings.values()))
    return dict(zip(starts, starts[1:] + [size]))


def _file_rows(name, node):
    """One node's changes in one file -> [(variable or key, now, inventory, [(mark, line, its value in it)])]: the
    whole file new or not read; LAYOUT alone when the files are the same once comments, blank lines, spaces and
    tabs are left out; else every line that changes outside comments (_text_rows; a YAML file by its keys, its other
    changed lines as they are)."""
    per_node, new_file, unread = ac._node_settings(name, [node])
    if new_file:
        return [("(the whole file)", ac.ABSENT, "written", [])]
    if unread:
        return [("(not read, or changed since it was compared: run apply_config again)", "", "", [])]
    if node["name"] not in per_node or name not in node["diffs"]:
        return []
    live = ac._masked(node["texts"][name])
    new = ac._patched(live, node["diffs"][name])[0]
    before, after, (secrets, secret_lines) = per_node[node["name"]]
    if not secrets and _content(name, live) == _content(name, new):  # (a secret written: the same **** both sides)
        return [(LAYOUT, "", "", [])]
    if not name.endswith((".yaml", ".yml")):
        return _loose(_text_rows(name, live, new, node["diffs"][name]))
    removed, added = _touched(node["diffs"][name])
    spans = [_spans(before, len(live)), _spans(after, len(new))]
    rows = []
    for key in list(after) + [k for k in before if k not in after]:
        a, b = before.get(key), after.get(key)
        if not ac._key_changed(key, before, after, secrets, secret_lines, True):
            continue
        for lines, setting, span in ((removed, a, spans[0]), (added, b, spans[1])):
            if setting:
                lines.difference_update(range(setting[1], span.get(setting[1], setting[1] + 1)))
        read = changes.variable_of(name, "", key)
        now, inventory = ac._change(_value(key, a), _value(key, b))
        # (each line with the value its column shows, when the line holds it: the table names both alike)
        lines = [(mark, text, value if value and value in text else None)
                 for mark, v, value in (("-", a, now), ("+", b, inventory)) if v is not None
                 for text in [_file_line(key, v)]]
        rows.append((read[0] or key, now, inventory, lines))
    # (the other lines: comments, blank lines, a line kept at another place; any other change as it is)
    gone = [live[i].strip() for i in sorted(removed) if _active(name, [live[i]])[0]]
    came = [new[i].strip() for i in sorted(added) if _active(name, [new[i]])[0]]
    if sorted(_content(name, gone)) != sorted(_content(name, came)):
        rows.append((LOOSE, "", "", [("-", t) for t in gone] + [("+", t) for t in came]))
    elif removed or added:
        rows.append((LAYOUT, "", "", []))
    return rows


def _loose(rows):
    """The rows of lines no certain variable writes, one after the other: one row, each line with its own mark."""
    found = []
    for row in rows:
        if row[0] == LOOSE and found and found[-1][0] == LOOSE:
            found[-1] = found[-1][:3] + (found[-1][3] + row[3],)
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

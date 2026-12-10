# Copyright: Contributors to the community.cassandra collection
# GNU General Public License v3.0+ (see COPYING or https://www.gnu.org/licenses/gpl-3.0.txt)
"""apply_config's view of what changes on the nodes: WILL CHANGE (a real run, before its question) or WOULD CHANGE
(--check, in its recap), in the change format of every screen (plugin_utils/cassandra_changes.py): a table of what
changes (the inventory variable, the real line of the file under it, its value now and the inventory's, the group of
nodes), the groups of nodes; in a real run and with --diff each file's unified diff once per group of nodes with the
same one (DIFF_BLOCKS a file, the biggest groups first, DIFF_LINES each: the rest in the .diff file), the .diff file
named. cassandra_config_diffs: the cassandra_config role's view of its diffs before its question, the same way.
The .diff file (cassandra_apply_config_diff_text): the groups, then every file's unified diff, once per group of
nodes with the same one. Secrets are masked in both (the role's diffs are). cassandra_apply_config_diff_warning: the
WARNING of a .diff file not written. cassandra_apply_config_written_after: the WARNING of the files written after
Cassandra started, once for the run."""

from __future__ import absolute_import, division, print_function
__metaclass__ = type

import base64
import re

from ansible_collections.community.cassandra.plugins.filter import cassandra_apply_config as ac
from ansible_collections.community.cassandra.plugins.filter import cassandra_storage_mode as storage_mode
from ansible_collections.community.cassandra.plugins.plugin_utils import cassandra_changes as changes
from ansible_collections.community.cassandra.plugins.plugin_utils import cassandra_output as out

WILL, WOULD = "WILL CHANGE", "WOULD CHANGE"
WIDTH = changes.WIDTH
COLUMNS = (changes.NOW, changes.INVENTORY, "nodes")
# on a screen, the diffs of a file (the biggest groups of nodes first) and the lines of each: the rest in the .diff file
DIFF_BLOCKS, DIFF_LINES = 3, 20
LAYOUT = "(comments, layout)"  # a file's lines that change no setting
LOOSE = "(no variable)"  # lines of a file no variable writes, removed or added together (an XML element)
HEADER = 'header "# Managed by Ansible"'
_LEADING = re.compile(r"^[\s(]*(cassandra_\w+)")  # (an expression that writes a variable's value: "x if y else z")
LINE_ENDINGS = "line endings (CRLF)"  # lines that differ by their "\r" alone: one row
NO_LINE = "(no line)"  # the side of a line removed, or added: no such line there


def _uncommented(line, marks="#"):
    """A line without its comment: from a mark that starts it or follows a space or a tab, outside quotes."""
    quote = None
    for at, char in enumerate(line):
        if quote:
            quote = None if char == quote else quote
        elif char in "'\"":
            quote = char
        elif char in marks and (at == 0 or line[at - 1] in " \t" or not line[:at].strip()):
            return line[:at]
    return line


def _comment_lines(name, lines):
    """The indexes of a file's lines that are a whole-line comment by the file's own rule: its first character other
    than a space a # (a properties file's a ! too); not a line of a YAML block value, nor one of cassandra-env.sh
    inside a quoted string, a here-document or after a line ending with a backslash (a properties file's too)."""
    found, block, quote, heredoc, going = set(), None, None, None, False
    for i, raw in enumerate(lines):
        line = raw.rstrip("\r")
        text = line.lstrip(" \t")
        indent = len(line) - len(text)
        if name.endswith((".yaml", ".yml")):
            if block is not None and (not text or indent > block):
                continue  # (a line of a block value "key: |": its text)
            block = indent if re.search(r":\s*[|>][-+0-9]*\s*(#.*)?$", line) else None
            found.update([i] if text.startswith("#") else [])
            continue
        if name.endswith(".sh"):
            if heredoc:
                heredoc = None if text == heredoc else heredoc
                continue
            if not (quote or going) and text.startswith("#"):
                found.add(i)
                continue
            # (a masked secret took the rest of its line, its closing quote too: closed)
            quote = None if ac.MASK in line else _quote_after(line, quote)
            opened = re.search(r"<<-?\s*['\"]?(\w+)['\"]?", _uncommented(line)) if not quote else None
            heredoc = opened.group(1) if opened else None
            going = line.endswith("\\")
            continue
        marks = "#!" if name.endswith(".properties") else "#"
        if text[:1] in marks and text and not going:
            found.add(i)
        going = name.endswith(".properties") and line.endswith("\\") and i not in found
    return found


def _quote_after(line, quote):
    """The quote a shell line leaves open (None: none), from the one open before it."""
    at = 0
    while at < len(line):
        char = line[at]
        if quote:
            if char == quote:
                quote = None
            elif char == "\\" and quote == '"':
                at += 1
        elif char == "\\":
            at += 1
        elif char in "'\"":
            quote = char
        elif char == "#" and (at == 0 or line[at - 1] in " \t"):
            break
        at += 1
    return quote


def _active(name, lines):
    """Each line as it counts: "" for a blank line, a whole-line comment (_comment_lines) or an XML line inside a
    comment; else an XML line's text outside its comments (CDATA kept), any other line as it is but its "\r"."""
    if name.endswith(".xml"):
        return _xml_active(lines)
    comments = _comment_lines(name, lines)
    return ["" if i in comments or not line.strip(" \t\r") else line.rstrip("\r") for i, line in enumerate(lines)]


def _xml_active(lines):
    """Each XML line's text outside comments (a CDATA section's text kept, a quoted attribute value's too: a "<!--"
    in it opens no comment), spaces, tabs and its "\r" at its ends left out."""
    found, inside = [], None  # (inside: what ends where the scan is: "-->" a comment, "]]>" a CDATA, ">" a tag)
    quote = None  # (in a tag: the quote of the attribute value the scan is in)
    for line in lines:
        kept, at = [], 0
        while at < len(line):
            if inside in ("-->", "]]>"):
                end = line.find(inside, at)
                stop = len(line) if end < 0 else end + len(inside)
                kept += [line[at:stop]] if inside == "]]>" else []
                at, inside = stop, inside if end < 0 else None
            elif inside == ">":
                char = line[at]
                quote = (None if char == quote else quote) if quote else char if char in "'\"" else None
                inside = None if char == ">" and not quote else inside
                kept.append(char)
                at += 1
            elif line.startswith("<!--", at):
                at, inside = at + 4, "-->"
            elif line.startswith("<![CDATA[", at):
                kept.append("<![CDATA[")
                at, inside = at + 9, "]]>"
            else:
                inside = ">" if line[at] == "<" else None
                kept.append(line[at])
                at += 1
        found.append("".join(kept).strip(" \t\r"))
    return found


def _content(name, lines):
    """A file's lines as they count, the blank ones and the whole-line comments left out (an XML line: whole): two
    files with the same ones change no setting (comments, layout)."""
    return [line.rstrip("\r") for line, active in zip(lines, _active(name, lines)) if active]


def _same_yaml(live, new):
    """Whether two YAML files read the same (either one not YAML: no)."""
    import yaml
    try:
        return yaml.safe_load("\n".join(live)) == yaml.safe_load("\n".join(new))
    except yaml.YAMLError:
        return False


def _endings(live, new):
    """The row of lines that differ by their "\r" alone, [] when none do."""
    crlf = [sum(1 for line in lines if line.endswith("\r")) for lines in (live, new)]
    if crlf[0] == crlf[1]:
        return []
    said = ["%s CRLF" % out.plural(n, "line") if n else "LF" for n in crlf]
    return [(LINE_ENDINGS, said[0], said[1], [])]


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


def _value_variable(expression):
    """The variable an expression writes the value of, when that is certain: "x", "x if y else z"; None for a chain of
    defaults ("x | default(y)": which one is set is not known here), or no value."""
    variables = changes._variables(expression)
    if "default(" in expression and len(variables) > 1:
        return None
    found = _LEADING.findall(expression)
    return found[0] if found else (variables[0] if len(variables) == 1 else None)


def _said(w, groups, active):
    """The value a line says of its template's variable: true/false for a line written when it is true (its text
    outside comments: there or not), the value in it, else there or not; NO_LINE for a value line not there."""
    if not active:
        return ("false" if not w.switch[1] else "true") if w.switch and not w.group else NO_LINE
    if w.group:
        return groups[w.group - 1] or "(empty)"
    return ("true" if not w.switch[1] else "false") if w.switch else ac.PRESENT


def _pair_row(w, before, after):
    """A line of the file and the line the inventory writes there (before, after: (text, active text, the text the
    template line matches) or None), both from the same template line w -> [(variable, now, inventory, lines)]: a
    row per value that changes in the line, each of its own variable (its value, or the condition that writes it:
    "'.zip' if x | bool else ''"), the lines under the last; LOOSE when a variable is not certain; [] when the
    change is in comments."""
    if not (before and before[1]) and not (after and after[1]):
        return []
    lines = [(mark, side[0].strip(" \t\r")) for mark, side in (("-", before), ("+", after)) if side]
    if before and after and before[1] and after[1]:
        groups = [w.pattern.match(side[2]).groups() for side in (before, after)]
        changed = [i for i in range(len(groups[0])) if groups[0][i] != groups[1][i]]
        # (each changed value's variable: the one an expression writes the value of, else all of its own)
        names = set(_value_variable(w.expressions[i]) for i in changed)
        if before[2] == after[2] and ac.MASK in before[2]:  # (a secret the inventory changes: masked both sides)
            return [(w.variables[0], ac.MASK, ac.OTHER_SECRET, lines)]
        if not names or None in names:
            return [(LOOSE, "", "", lines)]  # (no change of a value, or a variable not certain: the lines as they are)
        rows = []
        for i in changed:
            flags = [changes.switched(w.expressions[i], g[i]) for g in groups]
            values = [f[1] for f in flags] if all(flags) else [g[i] or "(empty)" for g in groups]
            row = (flags[0][0] if all(flags) else _value_variable(w.expressions[i]), values[0], values[1])
            rows += [row] if row not in rows else []  # (a variable written twice in the line: its value once)
        if len(rows) != len(names):  # (a variable with two values in the line: not one value to say)
            return [(LOOSE, "", "", lines)]
        return [row + ([],) for row in rows[:-1]] + [rows[-1] + (lines,)]
    variable = w.switch[0] if w.switch and not w.group else _value_variable(w.expressions[w.group - 1]) \
        if w.group else w.variables[0]
    if variable is None:
        return [(LOOSE, "", "", lines)]
    groups = [w.pattern.match(side[2]).groups() if side else () for side in (before, after)]
    said = [_said(w, g, bool(side and side[1])) for side, g in zip((before, after), groups)]
    return [(variable, said[0], said[1], lines)]


def _bare(live, new, removed, added):
    """A run's removed and added lines without the ones that differ by their "\r" alone (LINE_ENDINGS)."""
    left, kept = list(added), []
    for i in removed:
        j = next((j for j in left if new[j] != live[i] and new[j].rstrip("\r") == live[i].rstrip("\r")), None)
        if j is None:
            kept.append(i)
        else:
            left.remove(j)
    return kept, left


def _reindented(active, removed, added):
    """A run's removed and added lines without the ones whose active text (_active: an XML line's without its
    comments and the spaces and tabs around it; any other line's as it is) is the same, each paired with the one at
    its place (as many lines removed as added); only when that text starts with "<" and ends with ">" (a line of
    element text: logback reads its spaces) -> (removed, added, whether some were left out: LAYOUT)."""
    if len(removed) != len(added):
        return removed, added, False
    pairs = list(zip(removed, added))
    kept = [(i, j) for i, j in pairs
            if not (active[0][i] == active[1][j] and active[0][i][:1] == "<" and active[0][i][-1:] == ">")]
    return [i for i, j in kept], [j for i, j in kept], len(kept) < len(pairs)


def _read(name, line, active, context):
    """A line's template line, when certain, and the text it matches -> (Written or None, text): the line as it is
    (but its "\r"), else an XML line's text outside its comments, a shell line's without its comment (the value
    of a row whose variable is certain); a line of two JVM options: none."""
    line = line.rstrip("\r")
    if name.endswith(".options") and (len(line.split()) > 1 or line[:1] in " \t"):
        return None, line  # (two options on a line; an indented one, which bin/cassandra leaves out)
    texts = [line, active] if name.endswith(".xml") else [_uncommented(line).rstrip(" \t"), line] \
        if name.endswith(".sh") else [line]
    for text in texts:
        w = changes.attribute(name, text, context) if text else None
        if w:
            return w, text
    return None, line


def _text_rows(name, live, new, diff):
    """The changes of a file read by its lines (not YAML): each line the diff changes, outside comments, with its
    -/+; a run of changed lines with the template's variables when they are certain (each line's template line the
    only one it matches in its XML appender, the one value that changes in it), else its lines as they are (LOOSE);
    lines that differ by their "\r" alone: LINE_ENDINGS -> [(variable, now, inventory, lines)]; the lines changed
    in comments alone, LAYOUT."""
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
        removed, added, moved = _reindented(active, *_bare(live, new, removed, added))
        quiet = quiet or moved
        sides = [[(i, (lines[i], active[k][i], text), w) for i in indexes
                  for w, text in [_read(name, lines[i], active[k][i], places[k][i])]]
                 for k, (lines, indexes) in enumerate(((live, removed), (new, added)))]
        if any(side[1] and not w for i, side, w in sides[0] + sides[1]):  # (a line of no certain variable: all as is)
            # (each line as it is, its leading spaces and tabs too: a difference in them seen)
            loose = [(mark, side[0].rstrip("\r")) for mark, k in (("-", 0), ("+", 1)) for i, side, w in sides[k]
                     if side[1]]
            quiet = quiet or any(not side[1] for i, side, w in sides[0] + sides[1])
        else:
            loose, used = [], set()
            quiet = quiet or any(not w for i, side, w in sides[0] + sides[1])  # (comment lines of no variable)
            sides = [[s for s in side if s[2]] for side in sides]
            for i, before, w in sides[0]:
                key = (w.pattern.pattern, w.variables, w.context)
                same = [(j, after) for j, after, x in sides[1] if j not in used
                        and (x.pattern.pattern, x.variables, x.context) == key]
                # (a line there paired with a line there first: "-Xmx8G" with "-Xmx8G", not with "#-Xmx8G")
                after = next((p for p in same if bool(p[1][1]) == bool(before[1])), same[0] if same else None)
                used.update([after[0]] if after else [])
                found = _pair_row(w, before, after[1] if after else None)
                loose += [line for row in found if row[0] == LOOSE for line in row[3]]
                rows += [row for row in found if row[0] != LOOSE]
                quiet = quiet or not found
            for j, after, x in sides[1]:
                if j not in used:
                    found = _pair_row(x, None, after)
                    loose += [line for row in found if row[0] == LOOSE for line in row[3]]
                    rows += [row for row in found if row[0] != LOOSE]
                    quiet = quiet or not found
        if loose:  # (a secret the inventory changes: the same **** both sides, said so)
            masked = ac.MASK in " ".join(t for m, t in loose if m == "-") and \
                sorted(t for m, t in loose if m == "-") == sorted(t for m, t in loose if m == "+")
            rows.append((LOOSE, ac.MASK if masked else "", ac.OTHER_SECRET if masked else "", loose))
    return _merged(rows) + _endings(live, new) + ([(LAYOUT, "", "", [])] if quiet or not rows else [])


def _merged(rows):
    """Rows with the same variable, value now and inventory's as one, at the first one's place, their lines together
    (a dir in two lines of an appender: one row); the rows of no certain variable as they are."""
    merged, at = [], {}
    for row in rows:
        if row[0] == LOOSE or row[:3] not in at:
            at.setdefault(row[:3], len(merged))
            merged.append((row[0], row[1], row[2], list(row[3])))
        else:
            merged[at[row[:3]]][3].extend(row[3])
    return merged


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
    whole file new or not read; LAYOUT alone for a file the role writes for its comments and layout alone (its
    settings the same as the role reads them: node["layouts"]), or when the files are the same once comments, blank lines, spaces and
    tabs are left out; else every line that changes outside comments (_text_rows; a YAML file by its keys, its other
    changed lines as they are)."""
    if name in node.get("layouts", ()):  # (the same settings, read as the role reads them: no setting row)
        return [(LAYOUT, "", "", [])]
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
    yaml_file = name.endswith((".yaml", ".yml"))
    # (a secret written: the same **** both sides; YAML: its indentation is meaning, both files read the same too)
    if not secrets and _content(name, live) == _content(name, new) and (not yaml_file or _same_yaml(live, new)):
        others = [line.rstrip("\r") for line in live] != [line.rstrip("\r") for line in new]
        return _endings(live, new) + ([(LAYOUT, "", "", [])] if others or not _endings(live, new) else [])
    if not yaml_file:
        return _loose(_text_rows(name, live, new, node["diffs"][name]))
    removed, added = _touched(node["diffs"][name])
    spans = [_spans(before, len(live)), _spans(after, len(new))]
    docs = _parsed_yaml(live), _parsed_yaml(new)
    rows = []
    for key in list(after) + [k for k in before if k not in after]:
        a, b = before.get(key), after.get(key)
        if not ac._key_changed(key, before, after, secrets, secret_lines, True):
            continue
        said = (_value(key, a), _value(key, b))
        # (a key said by its lines only when YAML reads the same values from both files: flow style, anchors and
        # aliases, a key quoted or there twice: its lines as they are)
        if not all(doc is not _BROKEN and (_yaml_value(doc, key) == value or ac.MASK in value
                                           and _yaml_value(doc, key) != ac.ABSENT) for doc, value in zip(docs, said)):
            continue  # (a secret: its key there, its value not read here)
        for lines, setting, span in ((removed, a, spans[0]), (added, b, spans[1])):
            if setting:
                lines.difference_update(range(setting[1], span.get(setting[1], setting[1] + 1)))
        read = changes.variable_of(name, "", key)
        now, inventory = ac._change(*said)
        lines = [(mark, _file_line(key, v)) for mark, v in (("-", a), ("+", b)) if v is not None]
        rows.append((read[0] or key, now, inventory, lines))
    # (the other lines that change: a blank line, a whole-line comment no change; any other as it is)
    active = _active(name, live), _active(name, new)
    gone, came = _bare(live, new, sorted(removed), sorted(added))
    loose = [("-", live[i].rstrip("\r")) for i in gone if active[0][i]] + [
        ("+", new[j].rstrip("\r")) for j in came if active[1][j]]  # (as they are: an indentation seen)
    masked = ac.MASK in " ".join(t for m, t in loose) and sorted(t for m, t in loose if m == "-") == sorted(
        t for m, t in loose if m == "+")  # (a secret the inventory changes: the same **** both sides)
    rows += [(LOOSE, ac.MASK if masked else "", ac.OTHER_SECRET if masked else "", loose)] if loose else []
    rows += [(LAYOUT, "", "", [])] if any(not active[0][i] for i in gone) or any(not active[1][j] for j in came) \
        or not rows else []
    return rows + _endings(live, new)


_BROKEN = object()  # (a file YAML does not read)


_MASKED_VALUE = re.compile(r"^(\s*(?:-\s+)?(?:[^\s'\"#][^:]*:\s+)?)\*\*\*\*(?=\s*(?:#.*)?$)")


def _parsed_yaml(lines):
    """A masked YAML file as YAML reads it (a **** value quoted: no alias), _BROKEN when YAML does not read it."""
    import yaml
    try:
        kept = [line for line in lines if line.strip(" \t\r") != ac.MASK]  # (a secret's lines: its value)
        return yaml.safe_load("\n".join(_MASKED_VALUE.sub(r'\1"****"', line.rstrip("\r")) for line in kept))
    except yaml.YAMLError:
        return _BROKEN


def _yaml_value(doc, path):
    """The value of a key path (_yaml_settings': "a.b", the items of a list of mappings looked into) as the table
    says it, None when not one value."""
    found = [doc]
    for part in path.split("."):
        nxt = []
        for value in found:
            for item in (value if isinstance(value, list) else [value]):
                if isinstance(item, dict) and part in item:
                    nxt.append(item[part])
        found = nxt
    if not found:
        return ac.ABSENT
    if len(found) > 1:
        return None
    value = found[0]
    leaf = path.rsplit(".", 1)[-1]
    if isinstance(value, list) and all(not isinstance(v, (dict, list)) for v in value):
        return ", ".join(_scalar(leaf, v) for v in value)
    return None if isinstance(value, (dict, list)) else _scalar(leaf, value)


def _scalar(key, value):
    if value is None or value == "":
        return "(empty)"
    return ac._one_line(out.shown(key, value if not isinstance(value, bool) else str(value).lower()))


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
    """The nodes -> (the table's rows, the groups, [(file, label, diff lines)], the nodes changed):
    a row per change and set of nodes with it, the sections (files) in the view's order."""
    prepared = [ac._prepare(n) for n in nodes or []]
    names = [n["name"] for n in prepared]
    groups = changes.Groups(names, _places(hostvars, names))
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
    diffs = _same_diffs([(n["name"], n["diffs"]) for n in prepared])
    return rows, groups, diffs, set(n for members in found.values() for n in members)


def _same_diffs(named, first=None):
    """[(node, {file: its diff})] -> [(file, nodes, diff lines)]: each file's diffs (the files in the view's order),
    the nodes with the same one together, the groups with a node of first (the nodes asked about) first, then the
    biggest group of nodes first."""
    found = []
    for name in sorted(set(f for dummy, diffs in named for f in diffs), key=ac._order):
        same = changes.same_diffs([(node, _diff_body(diffs[name])) for node, diffs in named if name in diffs])
        found += [(name, members, body) for members, body in sorted(
            same, key=lambda s: (not set(s[0]) & set(first or ()), -len(s[0])))]
    return found


def cassandra_config_role_diffs(shown, compared=None, rendered=None):
    """shown: the cassandra_config role's previews of its files that change (_cassandra_config_shown), compared: the
    live files it read {file: base64 content, None when unreadable}, rendered: the new files {file: text} -> {file:
    its diff}, logback.xml's with each line of a secret of logback's own masked as apply_config masks it (the node
    masks a secret's key only; cassandra_apply_config's _logback_masked) from the live file: the one the role read
    (a node that is not blank, cassandra_config_normalize false), else the one the diff and the new file give back
    (_live_from), else told from the diff's own lines."""
    found = {}
    for preview in shown or []:
        name, diff = str(preview["cassandra_config_file"]), str(preview.get("stdout") or "")
        if name == "logback.xml":
            try:
                live = ac._lines(base64.b64decode((compared or {}).get(name) or "").decode("utf-8", "replace"))
            except (TypeError, ValueError):
                live = None  # (as apply_config skips a live file it cannot decode)
            live = live or _live_from(diff, (rendered or {}).get(name))
            if live:
                diffs = {name: diff}
                ac._logback_masked({name: live}, diffs)
                diff = diffs[name]
            else:
                diff = _logback_masked(diff)
        found[name] = diff
    return found


def _live_from(diff, new):
    """The live file's lines the unified diff of it to new (a text) gives back: new's lines between the hunks and as
    their context, the diff's own - lines (masked by the node); None without new or when the diff does not fit it."""
    if not new or not diff:
        return None
    lines, live, at = ac._lines(new), [], 0
    for line in ac._lines(diff):
        hunk = re.match(r"^@@ -\d+(?:,\d+)? \+(\d+)(?:,(\d+))? @@", line)
        if hunk:
            start = int(hunk.group(1)) - (hunk.group(2) != "0")  # (an empty side's hunk starts after its line)
            if start < at or start > len(lines):
                return None
            live, at = live + lines[at:start], start
        elif line[:1] == "-" and not line.startswith("--- "):
            live.append(line[1:])
        elif line[:1] in " +" and not line.startswith("+++ "):
            if at >= len(lines) or (line[:1] == " " and lines[at].rstrip("\r") != line[1:].rstrip("\r")
                                    and "****" not in line):
                return None  # (not the new file this diff was made to)
            live += [lines[at]] if line[:1] == " " else []
            at += 1
    return live + lines[at:]


def _logback_masked(diff):
    """logback.xml's diff with each line of a secret of logback's own masked as apply_config masks it
    (cassandra_apply_config's _logback_secret_lines: <property name="db.password" value="...">, a <password>
    element's text on a line of its own), told from each side's lines in the diff."""
    lines = ac._lines(diff)
    hidden = set()  # (told from both sides as read, then masked)
    for side in "-+":
        at = [i for i, line in enumerate(lines) if line[:1] in (" ", side) and not line.startswith(("---", "+++"))]
        hidden.update(at[k] for k in ac._logback_secret_lines([lines[i][1:] for i in at]))
    return "\n".join(line[:1] + ac._masked_logback_line(line[1:]) if i in hidden else line
                     for i, line in enumerate(lines))


def _labelled(diffs, groups, every=False):
    """diffs (_same_diffs) -> [(file, label, diff lines, how many diffs of the file are left out after it: on its
    last one shown, else 0)]: the first DIFF_BLOCKS of each file, numbered first (a group is the same group N on
    the screen and in the .diff file), then with every the others (none left out)."""
    ranked, count = [], {}  # (each diff's place in its file; how many the file has)
    for name, members, body in diffs:
        count[name] = count.get(name, 0) + 1
        ranked.append((name, members, body, count[name]))
    for name, members, body, at in ranked:  # (the shown ones numbered first)
        if at <= DIFF_BLOCKS:
            groups.label(members)
    return [(name, groups.counted(members), body, count[name] - at if at == DIFF_BLOCKS and not every else 0)
            for name, members, body, at in ranked if every or at <= DIFF_BLOCKS]


def _rest(words, where, width):
    """The line that says where the rest is: "(<words>: <where>)" in width (_naming), "(<words>)" without where."""
    return _naming(["(%s:" % words], "%s)" % where, width) if where else ["(%s)" % words]


def _diff_screen(diffs, where, width):
    """The diffs on a screen (_labelled): each with DIFF_LINES of its lines at most, then the line that says how
    many other diffs of the file are left out; the rest where (the .diff file) -> [line]."""
    lines = []
    for name, label, body, left in diffs:
        lines += [" "] + changes.diff_lines(label, name, body[:DIFF_LINES])
        if len(body) > DIFF_LINES:
            lines += _rest("%d more lines" % (len(body) - DIFF_LINES), where, width)
        if left:
            lines += [" "] + _rest("%s more %s of %s" % (left, "diff" if left == 1 else "diffs", name), where, width)
    return lines


def cassandra_apply_config_changes(nodes, check=False, width="terminal", show_diff=False, diff_file="", margin=0,
                                   cwd=None, hostvars=None, cluster=""):
    """nodes: the nodes' compare data (cassandra_apply_config's _prepare); hostvars: their DC and rack -> the view's
    lines: its title (WILL CHANGE, WOULD CHANGE under check; the cluster, what changes, on how many nodes), then the
    change table, the groups of nodes; [] when nothing changes.
    show_diff (a real run, --diff): each file's unified diff once per group of nodes with the same one, DIFF_BLOCKS
    a file at most (the biggest groups first) and DIFF_LINES each, the rest said to be in the .diff file
    (diff_file). A last line names diff_file in a real run, and under check when the diffs are not shown.
    width: the lines fit in it ("terminal": the terminal's, WIDTH at most), margin columns less (the caller's
    indent); a diff line is never cut. cwd: diff_file said from it when it is under it."""
    diff_file = out.path_from(diff_file, cwd) if diff_file and cwd else diff_file
    width = min(ac._width(width, margin), WIDTH - margin) if str(width) == "terminal" else ac._width(width, margin)
    width = width or WIDTH
    rows, groups, diffs, changed = _view(nodes, hostvars)
    if not rows:
        return []
    shown = _labelled(diffs, groups) if show_diff else []  # (labelled before the groups are listed)
    sections = [r.name for r in rows if not r.cells]
    what = ", ".join(sections) if len(sections) <= 2 else out.plural(len(sections), "item")
    lines = ["  ".join(w for w in (WOULD if check else WILL, str(cluster or ""), what,
                                   out.plural(len(changed), "node")) if w)]
    lines += [" "] + changes.screen(COLUMNS, rows, groups, width) + _diff_screen(shown, diff_file, width)
    # (the .diff file is written only when a file has a diff: not for header lines or OS settings alone)
    if diff_file and diffs and not (check and show_diff):
        lines += [" "] + _naming(["full diff:"], diff_file, width)
    return lines


def cassandra_config_diffs(diffs, hostvars=None, check=False, every=False, width="terminal", asked=()):
    """diffs: {node: {file: its masked diff}} of the nodes of a batch (cassandra_config_role_diffs), hostvars: their
    DC and rack -> the role's view of them, as apply_config's: its title (WILL CHANGE, WOULD CHANGE under check), the
    groups of nodes, each file's diff once per group of nodes with the same one (those with a node of asked, the
    question's, first), DIFF_BLOCKS a file and DIFF_LINES each at most (every: all of them, whole: -v); [] when no
    node has one."""
    width = min(ac._width(width), WIDTH) if str(width) == "terminal" else ac._width(width)
    width = width or WIDTH
    named = [(str(node), dict(files)) for node, files in (diffs or {}).items() if files]
    if not named:
        return []
    groups = changes.Groups(list(diffs), _places(hostvars, [node for node, dummy in named]))
    shown = _labelled(_same_diffs(named, asked), groups, every)
    files = sorted(set(f for dummy, files in named for f in files), key=ac._order)
    what = ", ".join(files) if len(files) <= 2 else out.plural(len(files), "file")
    lines = ["%s  %s  %s" % (WOULD if check else WILL, what, out.plural(len(named), "node"))]
    if groups.sets:  # (a group of every node: "all", not listed)
        lines += [" "] + groups.lines(width)
    if every:
        return lines + [line for name, label, body, dummy in shown
                        for line in [" "] + changes.diff_lines(label, name, body)]
    return lines + _diff_screen(shown, "-v shows them", width)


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
    dummy, groups, diffs, dummy2 = _view(nodes, hostvars)
    if not diffs:
        return ""
    head = "%s: the files' diffs (%s), secrets masked" % (
        " ".join(w for w in ("apply_config", "--check" if check else "", str(cluster or "")) if w),
        "what a real run would write" if check else "what this run writes once you answer yes" if asked
        else "what this run writes")
    shown = _labelled(diffs, groups, every=True)
    text = [head, ""] + [line.rstrip() for line in groups.lines()]
    for name, label, body, dummy in shown:
        text += [""] + changes.diff_lines(label, name, body)
    return "\n".join(text)


def _written_after(node, mine):
    """A node's files written after Cassandra started, with no record of the ones it started with
    (cassandra_config_unknown_files), but 5.0's cassandra.yaml when Cassandra runs an earlier
    storage_compatibility_mode than it has (restarted). Its series as preflight recorded it (_cassandra_preflight: a
    role default is not in hostvars)."""
    files = [str(f) for f in mine.get("cassandra_config_unknown_files") or []]
    series = (mine.get("_cassandra_preflight") or {}).get("cassandra_version") or mine.get("cassandra_version")
    if series == "50x" and storage_mode.cassandra_storage_mode_ahead({
            "inventory_hostname": node,
            "cassandra_storage_mode_read": mine.get("cassandra_storage_mode_read") or {},
            "cassandra_storage_mode_cql": mine.get("cassandra_storage_mode_cql") or {},
            "cassandra_storage_mode_running": mine.get("cassandra_storage_mode_running") or ""}):
        files = [f for f in files if f != "cassandra.yaml"]
    return files


def cassandra_apply_config_written_after(nodes, hostvars):
    """The nodes, their hostvars -> the lines of one WARNING for the run of the files written after Cassandra started,
    with no record of the ones it started with (_written_after): a row per file, "all" when every node of the run has
    it, else its nodes counted, then their names a row each (node1..node6: a range); logback.xml's condition
    (logback rereads it only if the file Cassandra started with had scan="true", not known here); what applies them.
    No "group N": the plan's change table numbers its own groups. [] when none."""
    found, every = {}, [str(n) for n in nodes or []]
    for node in every:
        for name in _written_after(node, (hostvars or {}).get(node) or {}):
            found.setdefault(name, []).append(node)
    if not found:
        return []
    room = max(len(name) for name in found)
    rows = []
    for name in sorted(found):
        if len(every) > 1 and set(found[name]) == set(every):
            rows.append("    %s   all" % name.ljust(room))
        else:
            rows.append("    %s   %s" % (name.ljust(room), out.plural(len(found[name]), "node")))
            rows += ["      " + row for row in out.range_rows(found[name])]
    if "logback.xml" in found:
        rows.append('  logback.xml: logback rereads it if Cassandra started with scan="true"')
    return (["WARNING  files written after Cassandra started, not by the roles",
             "  no record of the files Cassandra started with: it may run other settings"]
            + rows + ["  No restart is planned for them alone; rolling_restart applies them."])


class FilterModule(object):
    def filters(self):
        return {
            "cassandra_apply_config_changes": cassandra_apply_config_changes,
            "cassandra_apply_config_written_after": cassandra_apply_config_written_after,
            "cassandra_apply_config_diff_text": cassandra_apply_config_diff_text,
            "cassandra_apply_config_diff_warning": cassandra_apply_config_diff_warning,
            "cassandra_config_diffs": cassandra_config_diffs,
            "cassandra_config_role_diffs": cassandra_config_role_diffs,
        }

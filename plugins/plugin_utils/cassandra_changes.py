# Copyright: Contributors to the community.cassandra collection
# GNU General Public License v3.0+ (see COPYING or https://www.gnu.org/licenses/gpl-3.0.txt)
"""One way to show changes, on every screen that shows them (apply_config, drift, import_cluster), so that the
operator learns it once:

    variable / line in the file          now            inventory      nodes

    logback.xml
      cassandra_log_jmx_configurator     true           false          group 1
        - <jmxConfigurator />
      cassandra_log_pattern              (below)        (below)        group 2
        - <pattern>%-5level [%thread] %date{"yyyy-MM-dd'T'HH:mm:ss,SSS", UTC}
          %F:%L - %msg%n</pattern>
        + <pattern>%-5level [%thread] %date{ISO8601} %F:%L - %msg%n</pattern>
      cassandra_tuned_profiles           (below)        cassandra      group 1
        now (group 1): virtual-guest cassandra-disks cassandra-network-latency

    group 1 (17)   dc1/rack1   n1      n2      n3      n4
                               n5      ...
    group 2  (7)   dc1/rack3   n18     n19     n20     n21
                               n22     n23     n24

- table: the inventory variable first, the real line of the file under it (- the node's, + the inventory's), the
  values in columns (now | inventory | nodes on apply_config, group 1 | group 2 on drift, value | where | nodes
  on import_cluster); a value too long for its column whole under its row, its row named ("now (group 1):
  <value>"), or in the line of the file under it that carries it; never a name for it, never cut (a word longer
  than a line: whole, past the width);
- node groups: each set of nodes once, "group N", its nodes in fixed-width columns by DC/rack (Groups);
- file diffs: one unified diff per group of nodes with exactly the same one (same_diffs, diff_lines), never cut.
Lines of WIDTH columns at most but a diff's own lines. Plain text: the ops callback colours the now (red) and
inventory (green) columns of a table under its head line, a long value under its row by its column (now:
red, inventory: green), and the - (red) and + (green) lines of the file lines and
the diffs (Ansible's COLOR_DIFF_REMOVE and COLOR_DIFF_ADD); a report gets the same text, no colour.
"""

from __future__ import absolute_import, division, print_function
__metaclass__ = type

import functools
import os
import re
import textwrap

from ansible_collections.community.cassandra.plugins.plugin_utils.cassandra_template_lines import branches, parts

WIDTH = 79
HEAD = "variable / line in the file"
NOW, INVENTORY = "now", "inventory"
PER_LINE = 4  # node names per line in a group
WHOLE_FROM = 50  # from this many nodes in the run, a group's whole DC or rack said by its name ("dc1  all 36 nodes")
NAME_MOST = 34  # a longer variable: its values on the next line
GAP = "  "


def _natural(name):
    return [int(part) if part.isdigit() else part for part in re.split(r"(\d+)", str(name))]


# --- node groups ---------------------------------------------------------------------------------------------------

class Groups(object):
    """The sets of nodes a screen names, each once and numbered in the order asked ("group 1"), all of them "all".
    places: {node: "dc1/rack1"} (none: no place column)."""

    def __init__(self, everyone, places=None):
        self.everyone = [str(n) for n in everyone or []]
        self.places = dict((str(k), str(v)) for k, v in (places or {}).items() if v)
        self.sets = []

    def label(self, members):
        """The name of a set of nodes: "all" for every node of the run (more than one), else "group N"."""
        members = sorted(set(str(m) for m in members), key=_natural)
        if len(self.everyone) > 1 and set(members) == set(self.everyone):
            return "all"
        if members not in self.sets:
            self.sets.append(members)
        return "group %d" % (self.sets.index(members) + 1)

    def counted(self, members):
        """label with its count: "group 1 (17)", "all (24)"."""
        return "%s (%d)" % (self.label(members), len(set(members)))

    def _by_place(self, members):
        """[(place, its nodes in members)] by DC/rack; from WHOLE_FROM nodes in the run, a whole DC or rack (more
        than PER_LINE nodes) by its name alone, its nodes counted: ("dc1", ["all 36 nodes"])."""
        found, every = {}, {}
        for name in members:
            found.setdefault(self.places.get(name, ""), []).append(name)
        if len(self.everyone) < WHOLE_FROM:
            return sorted(found.items(), key=lambda p: _natural(p[0]))
        for name in self.everyone:
            place = self.places.get(name, "")
            for at in (place, place.split("/")[0] + "/"):
                every.setdefault(at, set()).add(name)
        whole = {}
        for place, names in sorted(found.items(), key=lambda p: _natural(p[0])):
            dc = place.split("/")[0] + "/"
            if place and set(n for p, ns in found.items() if p.startswith(dc) for n in ns) == every[dc] and \
                    len(every[dc]) > PER_LINE:
                whole[dc[:-1]] = ["all %d nodes" % len(every[dc])]
            elif place and set(names) == every[place] and len(names) > PER_LINE:
                whole[place] = ["all %d nodes" % len(names)]
            else:
                whole[place] = names
        return sorted(whole.items(), key=lambda p: _natural(p[0]))

    def lines(self, width=WIDTH, indent=""):
        """Each group: its label and count, then its nodes by DC/rack in fixed-width columns (PER_LINE a line at
        most, fewer when they do not fit in width), every group aligned the same."""
        if not self.sets:
            return []
        heads = ["group %d" % (i + 1) for i in range(len(self.sets))]
        counts = ["(%d)" % len(s) for s in self.sets]
        head_room = max(len(h) for h in heads) + 1 + max(len(c) for c in counts)
        place_room = max([len(p) for p in self.places.values()] + [0])
        cell = max(len(n) for s in self.sets for n in s) + 2  # (a whole DC or rack: its words take more)
        lead = len(indent) + head_room + 3 + (place_room + 3 if place_room else 0)
        per_line = max(1, min(PER_LINE, (width - lead + 2) // cell))
        lines = []
        for head, count, members in zip(heads, counts, self.sets):
            first = indent + (head + " " * (head_room - len(head) - len(count)) + count).ljust(head_room) + "   "
            for at, (place, names) in enumerate(self._by_place(members)):
                start = first if at == 0 else " " * len(first)
                if place_room:
                    start += place.ljust(place_room) + "   "
                rows = [names[i:i + per_line] for i in range(0, len(names), per_line)] if not names[0].startswith(
                    "all ") else [names]
                for i, row in enumerate(rows):
                    lines.append(((start if i == 0 else " " * lead) + "".join(n.ljust(cell) for n in row)).rstrip())
        return lines


# --- the table -----------------------------------------------------------------------------------------------------

class Row(object):
    """A row of a change table: name (the variable, else what changes: a key, a file's owner; "": the next value of
    the row above), cells (a value per value column, as it is: table puts a long one under the row), last (the last
    column: a group, a place), lines [(mark, text)] the real lines of the file under it ("-": the node's, its value
    the first column's, "+": the inventory's, the second column's, "": a line as is)."""

    def __init__(self, name, cells, last="", lines=()):
        self.name, self.cells, self.last, self.lines = str(name), [str(c) for c in cells], str(last), list(lines)


TAGGED = re.compile(r"^(.*?)( \(default(?: on \d+ of them)?\))?$", re.S)
BELOW = "(below)"  # a value too long for its column: whole under its row
GLUE = u"\u00a0"  # (a space wrapped never at)


def wrapped(head, text, width, hang=None):
    """text after head on lines of width at most, its next lines from hang (head's width by default); a line break
    of it kept; a word longer than the room whole on a line of its own, past the width (never cut); a lone - or +
    kept with the word before it (a next line never starts as a line of the file: "- <pattern>")."""
    hang = " " * len(head) if hang is None else hang
    if "\n" not in str(text) and len(head) + len(str(text)) <= width:
        return [(head + str(text)).rstrip()]
    lines = []
    for part in str(text).split("\n"):
        start = hang if lines else head
        lines += textwrap.wrap(re.sub(r" ([-+])(?= )", GLUE + r"\1", part), max(width, len(start) + 20),
                               initial_indent=start, subsequent_indent=hang, break_long_words=False,
                               break_on_hyphens=False) or [start.rstrip()]
    return [line.replace(GLUE, " ").rstrip() for line in lines]


def table(columns, rows, width=WIDTH, indent="", plain=()):
    """The lines of a change table: its head (HEAD, then columns), a blank line, each row (a section's title: a row
    without cells, a file's name, a blank line above it; its rows 2 columns further in), its file lines under it
    (a blank line between two variables when one has some). The names' room first (NAME_MOST at most), the values'
    the rest (_rooms); a value too long for its room (never in the columns of plain, their indexes) or over lines:
    BELOW in its column, whole under the row ("now (group 1): <value>", wrapped), unless a line of the file under
    it carries it; a name too long for its column its values on the next line, in their columns; a line of the
    file longer than the width wrapped, never cut."""
    if not rows:
        return []
    values = len(columns) - 1
    deep = 2 if any(not r.cells for r in rows) else 0  # (the rows under a section's title)
    base, least = len(indent) + deep, len(HEAD) - deep
    last = max([len(columns[-1])] + [len(r.last) for r in rows])
    names = max(least, min(NAME_MOST, max(len(r.name) for r in rows if r.cells)))  # (the names' room first)
    room = _rooms(columns, rows, plain, width - base - names - len(GAP) * (values + 1) - last)
    cells = dict((id(r), [c if i in plain else _shown(c, room[i]) for i, c in enumerate(r.cells)]) for r in rows)
    rooms = [max([len(columns[i])] + [len(cells[id(r)][i]) for r in rows if r.cells]) for i in range(values)]
    name_room = max(least, min(NAME_MOST, max(len(r.name) for r in rows if r.cells),
                               width - base - len(GAP) * (values + 1) - sum(rooms) - last))
    start = base + name_room + len(GAP)

    def values_of(texts, after):
        return GAP.join(c.ljust(rooms[i]) for i, c in enumerate(texts)) + GAP + after

    lines = [(indent + HEAD.ljust(deep + name_room) + GAP + values_of(columns[:-1], columns[-1])).rstrip(), " "]
    # each variable's rows (its first row named, the next ones its other values): whether it has lines below it
    below, at = [False] * len(rows), 0
    for i, row in enumerate(rows):
        at = i if row.name or not row.cells else at
        below[at] = below[at] or bool(row.lines) or BELOW in " ".join(cells[id(row)])
    above = False  # (the variable above has lines below it)
    for i, row in enumerate(rows):
        if not row.cells:  # a section's title (a file)
            lines += ([" "] if lines[-1] != " " else []) + [indent + row.name]
            above = False
            continue
        lead = indent + " " * deep
        if row.name and (above or below[i]) and i and rows[i - 1].cells:
            lines.append(" ")  # (air between two variables when one has lines below it)
        above = below[i] if row.name else above
        if len(row.name) <= name_room:
            lines.append((lead + row.name.ljust(name_room) + GAP + values_of(cells[id(row)], row.last)).rstrip())
        else:
            lines += [lead + row.name, (" " * start + values_of(cells[id(row)], row.last)).rstrip()]
        lines += _below_lines(row, cells[id(row)], columns, lead, width)
    return lines


def _shown(text, room):
    """A value as its column shows it: as it is when it fits in room on one line (or BELOW would take more), else
    BELOW (its tag kept)."""
    value, tag = TAGGED.match(text).groups()
    below = BELOW + (tag or "")
    return text if "\n" not in value and (len(text) <= room or len(text) <= len(below)) else below


def _rooms(columns, rows, plain, free):
    """{column: its room} of free columns for the value columns: a column of plain its widest value; the others as
    wide as their head at least (8), then widened to their values that fit in what is left, the one that takes the
    fewest columns first."""
    # (each text weighed once, as _shown weighs it: its length, BELOW's in its place, whether it can be inline)
    sizes = dict((i, [(len(t), len(BELOW + (TAGGED.match(t).group(2) or "")), "\n" not in TAGGED.match(t).group(1))
                      for t in set(r.cells[i] for r in rows if i < len(r.cells))]) for i in range(len(columns) - 1))
    room = dict((i, max([len(columns[i])] + [n for n, dummy, dummy2 in sizes[i]])) for i in plain)
    room.update((i, max(8, len(columns[i]))) for i in sizes if i not in plain)

    def shown(i, n, below, inline):
        return n if inline and (n <= room[i] or n <= below) else below
    while True:
        taken = dict((i, max([len(columns[i])] + [shown(i, *size) for size in sizes[i]])) for i in room)
        spare = free - sum(taken.values())
        wider = [(n - taken[i], i, n) for i in room if i not in plain for n, below, inline in sizes[i]
                 if inline and shown(i, n, below, inline) != n and n - taken[i] <= spare]
        if not wider:
            return room
        dummy, column, size = min(wider)
        room[column] = size


def _below_lines(row, cells, columns, lead, width):
    """A row's lines under it: each value its column says BELOW, whole, by its column and its row's last column
    ("now (group 2): <value>"), but one a line of the file
    of its side carries ("- <pattern>...</pattern>"); then its lines of the file (their next lines under the
    text of a marked one). Wrapped at width, never cut."""
    sides = {"-": 0, "+": 1}
    carried = set(sides[mark] for mark, text in row.lines if sides.get(mark, len(row.cells)) < len(row.cells)
                  and TAGGED.match(row.cells[sides[mark]]).group(1) in text)
    lines = []
    for i, text in enumerate(cells):
        if text.startswith(BELOW) and i not in carried:
            label = columns[i] + (" (%s)" % row.last if row.last else "")  # (its row named: "now (group 2)")
            lines += wrapped("%s  %s: " % (lead, label), TAGGED.match(row.cells[i]).group(1), width)
    for mark, text in row.lines:
        lines += wrapped(lead + "  " + (mark + " " if mark else ""), text, width, lead + "    ")
    return lines


def screen(columns, rows, groups, width=WIDTH, indent="", plain=()):
    """A change table, then its node groups, a blank line between them -> [line]."""
    lines = table(columns, rows, width, indent, plain)
    block = groups.lines(width, indent)
    return lines + ([" "] + block if block else [])


# --- file diffs ----------------------------------------------------------------------------------------------------

def same_diffs(diffs):
    """[(node, diff lines)] -> [(nodes, diff lines)]: the nodes with exactly the same diff together, in order."""
    found = []
    for node, body in diffs:
        body = list(body)
        group = next((g for g in found if g[1] == body), None)
        if group:
            group[0].append(node)
        else:
            found.append(([node], body))
    return found


def diff_lines(label, name, body, most=None, more=""):
    """A file's diff for a group of nodes: "same diff on group 1 (17)", the unified diff's headers (the node's file
    now, the inventory's), its lines as they are (never cut: a long one goes past the width); most: its lines at
    most, more: what says where the rest is ("reports/c/x.diff")."""
    lines = ["same diff on %s" % label, "--- %s (now)" % name, "+++ %s (inventory)" % name]
    lines += [line.expandtabs() for line in (body[:most] if most else body)]
    if most and len(body) > most:
        lines.append("(%d more lines%s)" % (len(body) - most, ": " + more if more else ""))
    return lines


# --- the line of the file a variable writes ------------------------------------------------------------------------

TEMPLATES = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "roles", "cassandra_config",
                         "templates")
_EXPRESSION = re.compile(r"\{\{-?(.*?)-?\}\}")
_TAG = re.compile(r"\{%-?(.*?)-?%\}")
_VARIABLE = re.compile(r"\bcassandra_\w+")
# an expression that writes a variable's value: no condition, or the variable first ("{{ x if y else '4G' }}")
_VALUE = re.compile(r"^(?!.*\bif\b)|^[\s(-]*cassandra_\w+")
_SWITCH = re.compile(r"\bif\s+(not\s+)?(cassandra_\w+)(?:\s*\|\s*bool)?\s*(?:$|else\b)")
_YAML_KEY = re.compile(r"^( *)(- +)?([A-Za-z0-9_][\w.\-/]*)[ \t]*:(?:[ \t]+(.*?))?[ \t]*$")
PLACEHOLDER = u"\x00"


class Written(object):
    """A line a template writes: its pattern (a regular expression of its fixed text, a value where the template
    puts one), its shape ("<pattern>{{ cassandra_log_pattern }}</pattern>"), its variables (the first: the one the line is said by), the
    group of the pattern that holds its value (None: none), the switch that writes the line (its variable is true:
    (variable, whether "not" turns it)), its YAML key path, the XML appender it is in (context), and for each group
    of the pattern its expression's variables (expressions)."""

    def __init__(self, text, variables, switch, path, context=""):
        parts = _EXPRESSION.split(_TAG.sub("", text))
        fixed = parts[::2]
        self.context, self.expressions = context, [e.strip() for e in parts[1::2]]
        self.group = next((i + 1 for i, e in enumerate(parts[1::2]) if variables[:1] and variables[0] in e
                           and _VALUE.match(e)), None)
        self.size = len("".join(fixed).replace(" ", ""))
        words = [r"\s+".join(re.escape(w) for w in f.split()) for f in fixed]
        self.pattern = re.compile(r"\s*" + "(.*?)".join(words) + r"\s*$")
        # (the line as the template writes it: its variable's value where it goes, the rest of its Jinja left out)
        self.shape = "".join(f + ("{{ %s }}" % variables[0] if i + 1 == self.group else "")
                             for i, f in enumerate(fixed)).strip()
        self.variables, self.switch, self.path = variables, switch, path


def _variables(text):
    return list(dict.fromkeys(_VARIABLE.findall(text)))


def _indent(line):
    return len(line) - len(line.lstrip(" "))


def _lines_read(head, tail):
    """A line of a template and the blocks after it (cassandra_template_lines.parts) -> the lines written() reads: a
    block with an else as one line (_one_liner); the blocks' lines as they are, but the ones indented under the line
    (part of it, as the audit logger's parameters under its entry)."""
    line = _one_liner("".join(head)) if len(head) > 1 else head[0]
    return [line] + [t for t in tail if t.startswith("{") or _indent(t) <= _indent(line)]


def _one_liner(block):
    """A block with an else (folded) as the line written() reads: its branch that writes a value, behind a toggle on
    its condition ("{{ '' if x else '# ' }}key: {{ x }}": the stock line commented out is still that key's line)."""
    alternatives = branches(block)
    conditions, text = next((b for b in alternatives if "{{" in b[1]), alternatives[0])
    condition, holds = conditions[0] if conditions else alternatives[0][0][0]
    if not holds:
        condition = condition[4:] if condition.startswith("not ") else "not " + condition
    return "{{ '' if %s else '# ' }}%s" % (condition, text)


@functools.lru_cache(maxsize=None)
def written(name):
    """The lines the role's templates of a file write (every version's), the most fixed text first -> [Written]
    (a line of fixed text only too, its variables []: a line of the file that matches it comes from no variable)."""
    found = []
    for series in sorted(os.listdir(TEMPLATES)):
        path = os.path.join(TEMPLATES, series, name + ".j2")
        if not os.path.isfile(path):
            continue
        with open(path, encoding="utf-8") as f:
            text = f.read()
        under, stack, context = [], [], ""  # the {% if %} tags the line is under; the YAML keys above it
        for raw in [line for head, tail in parts(text.split("\n")) for line in _lines_read(head, tail)]:
            line = raw.strip()
            if line.startswith("{%") and not _EXPRESSION.sub("", _TAG.sub("", line)).strip():  # tags alone
                for tag in _TAG.findall(line):
                    word = tag.strip().split(" ", 1)[0]
                    if word == "if":
                        under.append(tag)
                    elif word == "elif" and under:
                        under[-1] = tag
                    elif word == "endif" and under:
                        under.pop()
                continue
            if not line or line.startswith("#") or (line.startswith("<!--") and "{{" not in line):
                continue
            keys = None
            key = _YAML_KEY.match(_EXPRESSION.sub(PLACEHOLDER, raw)) if name.endswith(".yaml") else None
            if key:
                column = len(key.group(1)) + len(key.group(2) or "")
                while stack and stack[-1][0] >= column:
                    stack.pop()
                stack.append((column, key.group(3)))
                keys = ".".join(k for dummy, k in stack)
            # (the variables of its values first, then of its conditions: "-Xmx{{ heap }}" under "{{ '#' if x }}")
            expressions = _EXPRESSION.findall(line)
            own = _variables(" ".join([e for e in expressions if _VALUE.match(e)] + expressions + _TAG.findall(line)))
            outer = next((tag for tag in reversed(under) if _VARIABLE.search(tag)), "")
            inline = next((m for e in _EXPRESSION.findall(line) for m in [_SWITCH.search(e)] if m), None)
            switch = inline or (None if own else _SWITCH.search(outer.strip() + " else"))
            variables = own or _variables(outer)[:1]
            if re.match(r"^</[\w.:-]+>$", _EXPRESSION.sub("", _TAG.sub("", line)).strip()):
                variables = []  # (a closing tag alone: the end of any element, no variable's line)
            switch = (switch.group(2), bool(switch.group(1))) if switch and switch.group(2) in variables[:1] else None
            opened = _APPENDER.search(_EXPRESSION.sub("", raw))
            context = opened.group(1) if opened else context
            w = Written(line, variables, switch, keys, context if name.endswith(".xml") else "")
            if w.size >= 3:
                found.append(w)
            if "</appender>" in raw or (opened and _EXPRESSION.sub("", raw).rstrip().endswith("/>")):
                context = ""
    return sorted(found, key=lambda w: -w.size)


_APPENDER = re.compile(r'<appender\s+name="([^"]+)"')


def contexts(name, lines):
    """The XML appender each line of a file is in ("" outside one; any other file: all "")."""
    found, context = [], ""
    for line in lines:
        opened = _APPENDER.search(line) if name.endswith(".xml") else None
        context = opened.group(1) if opened else context
        found.append(context)
        if name.endswith(".xml") and ("</appender>" in line or (opened and line.rstrip().endswith("/>"))):
            context = ""
    return found


def attribute(name, line, context=""):
    """The template line a line of a file comes from, when it is certain: every template line it matches (in the
    same XML appender) writes the same variables -> Written, None when none or several do (a shared line: no
    guess)."""
    found = [w for w in written(name) if w.pattern.match(line) and (not name.endswith(".xml") or w.context == context)]
    if not found or len(set(tuple(w.variables) for w in found)) > 1 or not found[0].variables:
        return None
    return found[0]


_LITERALS = re.compile(r"^'([^']*)'\s+if\s+(not\s+)?(cassandra_\w+)(?:\s*\|\s*bool)?\s+else\s+'([^']*)'$")


def switched(expression, text):
    """An expression "'a' if x | bool else 'b'" and the text it wrote -> (x, "true" or "false"), None for another
    expression or text."""
    m = _LITERALS.match(expression)
    if not m or text not in (m.group(1), m.group(4)):
        return None
    return m.group(3), "true" if (text == m.group(1)) != bool(m.group(2)) else "false"


def variable_of(name, line, key=None):
    """The variable a line of a file comes from (key: its YAML path in cassandra.yaml) -> (variable, the switch that
    writes the line: (variable, inverted) or None, the variable's value in the line when the template puts one
    value in it, else None); (None, None, None) when no template line matches."""
    if key is not None:
        mine = [w for w in written(name) if w.path == key]
        if mine and len(set(tuple(w.variables) for w in mine)) == 1 and mine[0].variables:
            return mine[0].variables[0], mine[0].switch, None
        return None, None, None  # (no template key, or several variables write it: no guess)
    w = attribute(name, line)
    found = w.pattern.match(line) if w else None
    return (w.variables[0], w.switch, found.group(w.group) if w.group else None) if w else (None, None, None)


@functools.lru_cache(maxsize=None)
def line_of(variable):
    """The line of a file a variable writes, as its template writes it ("<pattern>{{ cassandra_log_pattern
    }}</pattern>", "<jmxConfigurator />" for a line written when it is true), its file first ("logback.xml"); (None,
    None) when no template writes it on a line of its own."""
    for name in ("cassandra.yaml", "cassandra-env.sh", "jvm-server.options", "jvm11-server.options",
                 "jvm17-server.options", "cassandra-rackdc.properties", "logback.xml"):
        # (a line that writes its value, or that it writes when true)
        mine = [w for w in written(name) if w.variables[:1] == [variable] and (w.group or w.switch)]
        if mine:  # (the least fixed text: the line itself, not a line it is put in)
            w = min(mine, key=lambda w: w.size)
            return name, w.shape
    return None, None

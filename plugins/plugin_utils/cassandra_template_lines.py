# Copyright: Contributors to the community.cassandra collection
# GNU General Public License v3.0+ (see COPYING or https://www.gnu.org/licenses/gpl-3.0.txt)
"""The lines a cassandra_config template writes, one per line of the file, for the code that reads a template's
source (the import, the change screens, tools/gen_templates.py). Pure Python, no Ansible.

A template writes a setting on a condition with plain Jinja blocks, their tags at the start of their lines:

    {% if cassandra_file_cache_size %}
    file_cache_size: {{ cassandra_file_cache_size }}
    {% else %}
    # file_cache_size: 512MiB
    {% endif %}

fold() gives the template's logical lines, one per line it writes:
- a block with an else (one line in each branch) is one line: its lines joined, its tags kept
  ("{% if x %}key: {{ x }}{% else %}# key: 3{% endif %}");
- any other block (no else, a {% for %}, a {% set %}, a {# comment #}) writes lines after the line above it, or
  none: it goes at the end of that line, each of its lines after a newline.
The folded text, rendered without trim_blocks (the newline after a tag line already gone), gives what the template
gives with trim_blocks, as Ansible renders it (but the file's last newline when a block ends the file). branches()
gives a logical line's alternatives.
"""

from __future__ import absolute_import, division, print_function
__metaclass__ = type

import re

_OPEN = re.compile(r"\{%-?\s*(if|for|macro)\b")
_CLOSE = re.compile(r"\{%-?\s*end(if|for|macro)\b")
_BRANCH = re.compile(r"^\{%-?\s*(elif|else)\b")
_TAG = re.compile(r"\{%-?\s*(if|elif|else|endif)\b\s*(.*?)\s*-?%\}")


def _depth(line):
    return len(_OPEN.findall(line)) - len(_CLOSE.findall(line))


def parts(lines):
    """[(head, tail)]: per line of the file, its source lines (a line, or a block with an else) and the blocks
    after it (fold's rules)."""
    out, block, depth = [], None, 0
    for line in lines:
        if block is None and not line.startswith(("{%", "{#")):
            out.append(([line], []))
            continue
        block = (block or []) + [line]
        depth += _depth(line)
        if depth > 0:
            continue
        inner, alternative = 0, False
        for b in block:  # (an else of this block, not of one inside it)
            alternative = alternative or (inner == 1 and bool(_BRANCH.match(b)))
            inner += _depth(b)
        if alternative:
            # (tags and lines in turn: one line in each branch, no block inside)
            if len(block) % 2 == 0 or any(b.startswith(("{%", "{#")) != (i % 2 == 0) for i, b in enumerate(block)):
                raise ValueError("a block with an else writes one line in each branch: %r" % block[0])
            out.append((block, []))
        elif out:
            out[-1][1].extend(block)
        else:
            out.extend(([b], []) for b in block)  # (nothing above it: its lines as they are)
        block = None
    if block:
        out.extend(([b], []) for b in block)  # (an unclosed block: as it is, Jinja says what is wrong)
    return out


def groups(lines):
    """A template's source lines grouped by the line of the file they write -> [[source line]]."""
    return [head + tail for head, tail in parts(lines)]


def fold(lines):
    """A template's source lines -> its logical lines, one per line it writes (see the module's doc)."""
    return ["".join(head) + "".join(t if t.startswith(("{%", "{#")) else "\n" + t for t in tail)
            for head, tail in parts(lines)]


def added(line):
    """A logical line -> (the line itself, the blocks after it: the lines they add, or "")."""
    at = len(line)
    if line.startswith("{%"):  # (a block with an else: up to its endif)
        depth = 0
        for tag in _TAG.finditer(line):
            depth += {"if": 1, "endif": -1}.get(tag.group(1), 0)
            if not depth:
                at = tag.end()
                break
    else:
        at = min([i for i in (line.find("{%"), line.find("{#")) if i >= 0] or [at])
    return line[:at], line[at:]


def branches(line):
    """A logical line's alternatives -> [(conditions, text)]: a plain line [([], line)]; a block with an else one
    per branch, its conditions [(condition, True or False)] (its own true, the ones before it false). The lines
    blocks add after it are left out (added)."""
    line = added(line)[0]
    if not line.startswith("{%"):
        return [([], line)]
    tags = list(_TAG.finditer(line))
    out, before = [], []
    for tag, after in zip(tags, tags[1:]):
        word, condition = tag.group(1), tag.group(2)
        out.append((before + ([(condition, True)] if word != "else" else []), line[tag.end():after.start()]))
        before = before + [(condition, False)]
    return out


def added_lines(line):
    """The lines the blocks after a logical line may add, their tags left out (cassandra.yaml's auto_bootstrap)."""
    text = re.sub(r"\{%.*?%\}|\{#.*?#\}", "", added(line)[1])
    return text.split("\n")[1:]


# a cassandra.yaml line's top-level key, active (maybe behind a {{ toggle }})
TOP_KEY = re.compile(r"^(?:\{\{[^}]*\}\})?([a-z0-9_]+):")


def top_key(line):
    """The active top-level key a template line writes (in any branch of a block), None if none."""
    return next((m.group(1) for dummy, text in branches(line) for m in [TOP_KEY.match(text)] if m), None)


def yaml_keys(text):
    """A cassandra.yaml template's text -> (the top-level keys it writes, in a branch of a block or behind a toggle
    too; those it writes whatever its variables: the same key active in every branch, no toggle before it; {key:
    the first variable of its first line, None if none})."""
    keys, always, variables = [], [], {}
    try:
        logical = fold(text.split("\n"))
    except ValueError:  # (your own template, a block of several lines in a branch: read line by line)
        logical = text.split("\n")
    for line in logical:
        # (each with the line it is in: the logical line, or a line a block adds)
        found = [(TOP_KEY.match(t), added(line)[0]) for dummy, t in branches(line)]
        found += [(TOP_KEY.match(t), t) for t in added_lines(line)]
        for m, text in [(m, text) for m, text in found if m]:
            keys.append(m.group(1))
            variables.setdefault(m.group(1), next(iter(re.findall(r"\bcassandra_\w+", text)), None))
        plain = [re.match(r"^([a-z0-9_]+):", t) for dummy, t in branches(line)]
        if all(plain) and len(set(m.group(1) for m in plain)) == 1:
            always.append(plain[0].group(1))
        always += [m.group(1) for t in added_lines(line) for m in [re.match(r"^([a-z0-9_]+):", t)] if m]
    return keys, always, variables


def templated(line):
    """Whether a logical line holds Jinja (a value or a condition)."""
    return "{{" in line or "{%" in line

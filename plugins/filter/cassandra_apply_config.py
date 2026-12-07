# Copyright: Contributors to the community.cassandra collection
# GNU General Public License v3.0+ (see COPYING or https://www.gnu.org/licenses/gpl-3.0.txt)
"""What apply_config shows: the settings that differ, then what each node gets.

The settings that differ (_prepare, _node_settings, _key_changed): the nodes' compare data, as
    cassandra_apply_config_changes shows them (WILL CHANGE, WOULD CHANGE).
cassandra_apply_config_outcomes: the nodes -> what each one gets, grouped
    ("node2, node4  would apply, then restart"), their notes under them but
    the warnings.
cassandra_apply_config_warnings: the nodes -> their warnings, for the plan
    (each one once, with the nodes it is for).
cassandra_apply_config_recap: the end of apply_config: a verdict line, then
    under --check the settings that differ and the outcomes, after a real run
    the outcomes (its plan showed the settings, before its question).
cassandra_apply_config_nodes: the nodes as the outcomes and the recap take them, from their variables.
cassandra_apply_config_ring_unknown: the ring's nodes no host of the inventory has, said once.
cassandra_apply_config_down_ok: the other nodes the health checks of
    apply_config let be down while a node is done (their ring addresses).
cassandra_apply_config_no_return: the nodes whose storage_compatibility_mode
    moves to NONE (5.0's point of no return).
"""

from __future__ import absolute_import, division, print_function
__metaclass__ = type

import base64
import bisect
import hashlib
import re
import shlex
import textwrap
import xml.etree.ElementTree as ET
from collections import OrderedDict

from ansible.module_utils.parsing.convert_bool import boolean
from ansible_collections.community.cassandra.plugins.filter import cassandra_jvm_args as jvm_args
from ansible_collections.community.cassandra.plugins.plugin_utils import cassandra_config_read as config_read
from ansible_collections.community.cassandra.plugins.plugin_utils.cassandra_import_files import _secret_words
from ansible_collections.community.cassandra.plugins.plugin_utils.cassandra_import_read import earlier_env
from ansible_collections.community.cassandra.plugins.filter.cassandra_output import terminal_width
from ansible_collections.community.cassandra.plugins.filter.cassandra_permissions import stat_fields
from ansible_collections.community.cassandra.plugins.filter.cassandra_settings import DEFAULT_WHEN_ABSENT, BOOLS
from ansible_collections.community.cassandra.plugins.plugin_utils import cassandra_output as out
from ansible_collections.community.cassandra.plugins.plugin_utils import cassandra_prometheus as prometheus
from ansible_collections.community.cassandra.plugins.plugin_utils.cassandra_secrets import MASK

# the order of the files in the view (the role's own); any other after them
FILES = ("cassandra.yaml", "cassandra-env.sh", "jvm-server.options", "jvm8-server.options", "jvm11-server.options",
         "jvm17-server.options", "cassandra-rackdc.properties", "logback.xml", "jmxremote.password", "jmxremote.access")
# the masking of cassandra_config's diff (its "Diff them against the live files" task): the live lines get it too,
# so that a line the diff masked compares with the live one
_HUNK = re.compile(r"^@@ -(\d+)(?:,(\d+))? \+\d+(?:,\d+)? @@")
_YAML_KEY = re.compile(r"^( *)(- +)?([A-Za-z0-9_][\w.\-/]*)[ \t]*:(?:[ \t]+(.*?))?[ \t]*$")
_YAML_ITEM = re.compile(r"^( *)- +(.*?)[ \t]*$")
_ASSIGN = re.compile(r"^(?:export[ \t]+)?([A-Za-z_][\w.\-]*)[ \t]*=(.*)$")
_HEAP = re.compile(r"^(-X(?:mx|ms|mn|ss))(.+)$")
_PERMS = " (owner:group mode)"
ABSENT = "absent"
PRESENT = "present"  # a line of one form (a JVM option): there or not
# a device-mapper device's kernel name after its stable one in an OS item ("read_ahead_kb vg-lv (dm-3)"): dm-N
# differs from node to node, the item is the same setting (said with -v)
_DM_KNAME = re.compile(r" \(dm-\d+\)$")

# what follows the write, by cassandra_apply_config_then: (--check, real run)
THEN = {"restart": ("then restart", "restarted"), "start": ("then start", "started"),
        "write": ("left stopped", "left stopped"), "none": ("no restart", "no restart"),
        "os": ("no restart", "no restart")}
# what a node gets, in the plan before the question (a real run)
PLANNED = {"restart": "write + restart", "start": "write + start", "write": "write, left stopped",
           "none": "write, no restart", "os": "OS settings, live"}
# said in the plan only, before the question
_WHY = {"start": "Cassandra not running: started once written (down over max_hint_window? repair it)",
        "write": "Cassandra stopped: left stopped, reads its config when it starts",
        "os": "no restart"}
# a node whose Cassandra is not running (cassandra_apply_config_then write or start), said with its outcome
NOT_RUNNING = "Cassandra not running"


def not_running(node):
    """Whether a node's Cassandra is not running (its then: write, left stopped; start, started once written)."""
    return str(node.get("then")) in ("write", "start")


_WRITTEN_BACK = " written back as the running Cassandra started with "  # (apply_config's note)
# apply_config's notes: a restart pending (said before the run: not after a restart or start of this run), the
# read-ahead set live with no restart (the recap's NEXT says how to take it)
_PENDING = "restart pending ("
# the reason a node whose files only get the role's header line is not restarted (apply_config's _header_added)
HEADER_ADDED = "the role's header line added: a comment, no setting changes"
# and one whose files only get the role's text for their comments and layout (apply_config's _header_added)
LAYOUT_ONLY = "comments and layout rewritten: no setting changes"
# Medusa's changes (cassandra_medusa_enabled): a section of the view, and the reason a node is not restarted for them
MEDUSA_SECTION = "Medusa (no restart)"
MEDUSA_LIVE = "Medusa: not read by Cassandra"
# what apply_config covers besides the files and the OS settings (apply_config.yml: cassandra_apply_config_restart_items
# and cassandra_apply_config_extras): a section each, in this order, with what it needs
EXTRA_SECTIONS = OrderedDict([("Java", "Java (restart)"), ("Cassandra", "Cassandra package (restart)"),
                              ("cassandra unit", "cassandra unit (restart)"), ("Repository", "Repository (no restart)"),
                              ("Packages", "Packages (no restart)"), ("Firewall", "Firewall (no restart)"),
                              ("AxonOps", "AxonOps agent (no restart)")])
EXTRAS_LIVE = "the repository, packages, firewall: not read by Cassandra"
AXONOPS_LIVE = "the AxonOps agent: a new Java agent package loads at the next restart of Cassandra"
EXTRAS_AXONOPS_LIVE = EXTRAS_LIVE + "; " + AXONOPS_LIVE
READ_AHEAD_LIVE = "read-ahead set live: the files Cassandra has open keep the old one until it restarts"


def _lines(text):
    """A file's lines as the role's diff splits them, without their "\\n" (a "\\r" kept: bash reads it)."""
    return [line[:-1] if line.endswith("\n") else line for line in str(text).splitlines(True)]


def _patched(live, diff):
    """live: the live file's lines; diff: the role's unified diff of it -> (the
    new file's lines, the indexes of the ones the diff adds), or None when the
    diff does not fit the live file (changed since it was compared)."""
    new, added, at = [], set(), 0
    hunk = False
    for line in _lines(diff):
        match = _HUNK.match(line)
        if match:
            start, count = int(match.group(1)), match.group(2)
            start = start if count == "0" else start - 1  # an empty hunk inserts after its line
            if start < at or start > len(live):
                return None
            new.extend(live[at:start])
            at, hunk = start, True
            continue
        if not hunk or not line:
            continue  # the ---/+++ headers
        mark, body = line[0], line[1:]
        # (a "\r" aside: the command module strips the one ending the diff)
        if mark in " -" and (at >= len(live) or live[at].rstrip("\r") != body.rstrip("\r")):
            return None  # the live file is no longer the one compared
        if mark == " ":
            new.append(live[at])
            at += 1
        elif mark == "-":
            at += 1
        elif mark == "+":
            added.add(len(new))
            new.append(body)
    return new + live[at:], added


def _unquote(value):
    """A YAML scalar's text: its quotes undone, a trailing comment dropped."""
    value = value.strip()
    quoted = re.match(r"'((?:[^']|'')*)'|\"((?:[^\"\\]|\\.)*)\"", value)
    if quoted:
        return quoted.group(1).replace("''", "'") if quoted.group(1) is not None else quoted.group(2)
    value = re.sub(r"(^|[ \t]+)#.*$", "", value)  # "key:  # a comment": no value, its children below
    return "" if re.match(r"^[&!]\S*$", value) else value  # an anchor or a tag alone: no value either


def _yaml_settings(lines):
    """cassandra.yaml's lines -> {path: [value, line index]}: a nested key as
    parent.key (the "- " of a list of mappings as indentation), a list of
    scalars as one value "a, b", the lines more indented than a key with a
    value part of it (a block value "key: |", a PEM key, a value that goes on
    over lines); no YAML parser (a masked "****" is no valid YAML), comments
    and blank lines left out."""
    found, stack, parents, value_of, last = {}, [], set(), None, None
    for index, raw in enumerate(lines):
        line = raw.rstrip("\r")
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        if line.strip() == MASK and last and found[last][0] == "":
            found[last][0] = MASK  # the value under a secret's key (a mapping, a list), masked
            continue
        if value_of and len(line) - len(line.lstrip(" ")) > value_of[0]:
            value = found[value_of[1]][0]
            found[value_of[1]][0] = (value + "\n" if value else "") + line.strip()
            continue
        value_of = None
        key = _YAML_KEY.match(line)
        if key:
            column = len(key.group(1)) + len(key.group(2) or "")
            while stack and stack[-1][0] >= column:
                stack.pop()
            path = ".".join([k for c, k in stack] + [key.group(3)])
            if stack:
                parents.add(".".join(k for c, k in stack))
            name, n = path, 1
            while name in found:  # the same key in another item of a list
                n += 1
                name = "%s[%d]" % (path, n)
            value = _unquote(key.group(4) or "")
            found[name] = ["" if re.match(r"^[|>][-+0-9]*$", value) else value, index]  # a block: its lines
            last = name
            stack.append((column, name.rsplit(".", 1)[-1] if "." in name else name))
            if value:  # a block indicator too: its lines are its value
                value_of = (column, name)
            continue
        item = _YAML_ITEM.match(line)
        if item:
            while stack and stack[-1][0] > len(item.group(1)):
                stack.pop()
            if stack:
                path = ".".join(k for c, k in stack)
                if path in found:
                    value = found[path][0]
                    found[path][0] = (value + ", " if value else "") + _unquote(item.group(2))
    return dict((k, v) for k, v in found.items() if not (k in parents and v[0] == ""))


def _line_settings(lines, name):
    """The lines of a JVM options file, cassandra-env.sh, a properties file
    (any other file: its lines) -> {key: [value, line index, line]}: an option
    -Dname=value or -XX:Name=value by its name, -Xmx4G by -Xmx, NAME=value by
    NAME; a key found twice, and any other line, by the whole line (value
    None: there or not)."""
    entries = []
    for index, raw in enumerate(lines):
        line = raw.strip(" \t")
        if not line.strip() or line.startswith("#") or line.startswith("<!--"):
            continue
        key, value = line, None
        if name.endswith(".options"):
            heap = _HEAP.match(line)
            if heap:
                key, value = heap.group(1), heap.group(2)
            elif "=" in line:
                key, value = line.split("=", 1)
        elif not name.endswith(".xml"):
            assign = _ASSIGN.match(line)
            if assign:
                key, value = assign.group(1), assign.group(2)
                if name.endswith(".properties"):
                    value = value.strip()
        entries.append([key, value, index, line])
    counts = {}
    for entry in entries:
        counts[entry[0]] = counts.get(entry[0], 0) + 1
    found = {}
    for key, value, index, line in entries:
        if counts[key] > 1 or value is None:
            key, value = line, None
        found.setdefault(key, [value, index, line])
    return found


def _settings(name, lines):
    if name.endswith((".yaml", ".yml")):
        return dict((k, [v[0], v[1], None]) for k, v in _yaml_settings(lines).items())
    return _line_settings(lines, name)


def _secrets_written(lines, written):
    """The new file's (masked) lines, the indexes of the ones the diff writes -> the indexes of the lines whose
    secret it writes: a line with a masked value, or the key line above a line of a secret's value (****
    alone, the lines of a YAML block, a quote going on)."""
    found = set()
    for i in written:
        if lines[i].strip() == MASK:
            while i > 0 and lines[i].strip() in (MASK, ""):
                i -= 1
            found.add(i)
        elif MASK in re.sub(r"(^|\s)#.*$", "", lines[i]):  # (not one in a comment)
            found.add(i)
    return found


def _masked(lines):
    """A file's lines masked as the role's diff masks them (a secret's value on several lines too)."""
    return config_read.masked(lines)


def _live_texts(node):
    """{file name: its live lines} from the node's slurp results."""
    texts = {}
    for result in node.get("live") or []:
        name = str(result.get("item") or result.get("cassandra_apply_config_file") or "").rsplit("/", 1)[-1]
        if name and result.get("content") is not None:
            try:
                texts[name] = _lines(base64.b64decode(result["content"]).decode("utf-8", "replace"))
            except (TypeError, ValueError):
                continue
    return texts


def _stats(results, key):
    """stat loop results -> {key of the item: "owner:group mode"}, existing ones only."""
    found = {}
    for result in results or []:
        st = result.get("stat") or {}
        if not st.get("exists"):
            continue
        name = key(result)
        if name:
            p = stat_fields(st)
            found[name] = "%s:%s %s" % (p["owner"], p["group"], p["mode"])
    return found


def _file_key(result):
    return str(result.get("cassandra_config_file") or "").rsplit("/", 1)[-1]


def _dir_key(result):
    item = result.get("item")
    return "%s %s" % (item[0], item[1]) if isinstance(item, (list, tuple)) and len(item) == 2 else ""


def _order(name):
    return (FILES.index(name) if name in FILES else len(FILES), name)


def _one_line(text):
    """A value on one line: a "\\r" said, a value over several lines (a
    certificate) as its first line, its count of lines and a digest of it."""
    text = text.replace("\r", "\\r")
    if "\n" not in text:
        return text
    digest = hashlib.sha256(text.encode("utf-8", "replace")).hexdigest()[:8]
    return "%s ... (%d lines, %s)" % (text.split("\n", 1)[0], text.count("\n") + 1, digest)


# a masked value the inventory changes (the same **** on both sides): the inventory's side says it differs
OTHER_SECRET = MASK + " (another)"


def _change(live, target):
    """A node's live value and the inventory's -> (the node's, the inventory's) as the table says them, with the
    fixed words absent, present, (empty): ("3h", "6h"), ("absent", "6h"), a key the inventory drops ("6h",
    "absent"); a line of one form there or not: ("absent", "present"); a masked value the diff writes: ("****",
    "**** (another)")."""
    if live == target or (live == PRESENT and target == PRESENT):  # a masked value: a secret in it changed
        return (MASK if live == PRESENT else live), OTHER_SECRET
    return live, target


def _default_when_absent(key, a, b):
    """One side without the key, the other with Cassandra's default for it (DEFAULT_WHEN_ABSENT): the same setting."""
    if key not in DEFAULT_WHEN_ABSENT or (a is None) == (b is None):
        return False
    value = (a if a is not None else b)[0]
    return BOOLS.get(str(value).lower()) == DEFAULT_WHEN_ABSENT[key]


def _node_settings(name, nodes):
    """One file, the nodes -> ({node: (settings before, settings after, (the secret lines written, their texts))}
    of the nodes whose live file was read, [(node, diff)] of the ones it is new on, [(node, diff)] of the ones
    whose live file was not read or no longer fits their diff)."""
    per_node, new_file, unread = {}, [], []
    for node in nodes:
        live = node["texts"].get(name)
        diff = node["diffs"].get(name)
        if diff is None:
            if live is not None:
                settings = _settings(name, _masked(live))
                per_node[node["name"]] = (settings, settings, (set(), set()))
            continue
        if live is None:  # not there (the diff writes it whole), or not read
            (new_file if re.search(r"(?m)^@@ -0,0 ", diff) else unread).append((node["name"], diff))
            continue
        patched = _patched(_masked(live), diff)
        if patched is None:
            unread.append((node["name"], diff))
            continue
        before, after = _settings(name, _masked(live)), _settings(name, patched[0])
        secrets = _secrets_written(patched[0], patched[1])
        per_node[node["name"]] = (before, after, (secrets, set(patched[0][i].strip(" \t") for i in secrets)))
    return per_node, new_file, unread


def _key_changed(key, before, after, secrets, secret_lines, yaml_file):
    """A key, a node's settings before and after, the secret lines written (and their texts), whether the file is
    YAML -> whether the key changes there."""
    a, b = before.get(key), after.get(key)
    # a masked value the diff writes (on its key's line or the lines of its value): changed, the same
    # **** on both sides
    # (a line written twice: by its text, its key gives its first line)
    secret = b is not None and a is not None and (b[1] in secrets or (b[2] is not None and b[2] in secret_lines))
    if yaml_file and _default_when_absent(key, a, b):
        return False  # (auto_bootstrap: true written or not: Cassandra's default either way)
    return (a is None) != (b is None) or (a is not None and (a[0], a[2]) != (b[0], b[2])) or secret


def _shown_value(key, v):
    """A key, its setting (value, line, text; None: absent) -> its value as the view shows it."""
    if v is None:
        return ABSENT
    value = v[0] if v[0] is not None else v[2]
    return _one_line(out.shown(key, value)) if value != "" else "(empty)"


def _kb(value):
    """A read-ahead in KB: "4096" -> "4096 KB"; another word (auto, none) as it is."""
    return "%s KB" % value if re.match(r"^\d+$", str(value)) else str(value)


def _sectors_kb(value):
    """An LVM read-ahead in 512-byte sectors, in KB as the others: "8192" -> "4096 KB"."""
    return _kb(int(value) // 2) if re.match(r"^\d+$", str(value)) else str(value)


def _os_setting(name):
    """An OS item's name and the unit of its values: read-ahead in KB (LVM's sectors too), else as they are."""
    m = re.match(r"^LVM read-ahead (.*) \(sectors\)$", name)
    if m:
        return "LVM read-ahead %s" % m.group(1), _sectors_kb
    m = re.match(r"^read_ahead_kb (.*)$", name)
    if m:
        return "read-ahead %s" % m.group(1), _kb
    return name, None


def _prepare(node, verbose=False):
    """A node's compare data -> its diffs, owner/mode changes, directory
    changes and other items by name, its live files and stats."""
    diffs, perms, dirs, other, wholes, headers, layouts = {}, {}, {}, [], {}, [], []
    for item in node.get("items") or []:
        name = str(item.get("item") or "")
        if item.get("header"):  # the role's header line added to a file left as it is (no setting)
            headers.append(name.rsplit("/", 1)[-1])
        elif item.get("whole"):  # a file written whole, no diff shown (the JMX files: passwords)
            wholes[name.rsplit("/", 1)[-1]] = str(item.get("before") or "")
        elif item.get("dir"):
            dirs["%s %s" % (item["dir"], item.get("path"))] = (item.get("before"), item.get("after"))
        elif "diff" in item:
            diffs[name.rsplit("/", 1)[-1]] = str(item["diff"] or "")
            if item.get("layout"):  # the role's text written for its comments and layout alone (the same settings)
                layouts.append(name.rsplit("/", 1)[-1])
        elif name.endswith(_PERMS):
            perms[name[:-len(_PERMS)].rsplit("/", 1)[-1]] = (item.get("before"), item.get("after"))
        else:  # the RPM conf dir alternative, or nothing installed yet
            other.append((name, str(item.get("before") or "(none)"), str(item.get("after") or "")))
    texts = _live_texts(node)
    _logback_masked(texts, diffs)
    return {"name": str(node.get("name")), "diffs": diffs, "perms": perms, "dirs": dirs, "other": other, "wholes": wholes,
            "headers": headers, "layouts": layouts,
            "medusa": [(str(i.get("item")), "absent" if i.get("before") is None else str(i.get("before")),
                        str(i.get("after"))) for i in node.get("medusa") or []],
            "extra": [(str(i.get("section")), str(i.get("item")), "absent" if i.get("before") is None else str(i.get("before")),
                       str(i.get("after"))) for i in node.get("extra") or []],
            "texts": texts, "stats": _stats(node.get("stats"), _file_key),
            "dir_stats": _stats(node.get("dir_stats"), _dir_key),
            "os": [(("service " if i.get("service") else "") + _os_item(i.get("item"), verbose),
                    "unknown" if i.get("before") is None else str(i.get("before")), str(i.get("after")))
                   for i in node.get("os") or []]}


# logback.xml's markup, read leniently (a file XML does not take, a value masked by the node, a comment's text):
# a comment's marks (its text read as the rest), a CDATA section, a declaration, a closing tag, a start tag
_LOGBACK_TOKEN = re.compile(r"<!--|-->|<!\[CDATA\[.*?\]\]>|<[?!][^<>]*>|</\s*([\w:.-]+)\s*>"
                            r"|<([\w:.-]+)(?:[^<>\"']|\"[^\"<]*\"|'[^'<]*')*>", re.S)
# what names no secret: a logger's name, a class (org.apache.cassandra.auth.PasswordAuthenticator)
_LOGBACK_NO_SECRET = re.compile(r"""(<logger\b(?:[^<>"']|"[^"]*"|'[^']*')*?\bname\s*=\s*|\bclass\s*=\s*)"""
                                r"""("[^"]*"|'[^']*')""")


def _logback_secret(text):
    """True when logback.xml's text may hold a secret, as the import tells one (import_files' _secret_words), a
    logger's name and a class left out."""
    return _secret_words(_LOGBACK_NO_SECRET.sub(r'\1""', text))


def _logback_secret_lines(lines):
    """The indexes of logback.xml's lines that may hold a secret (_logback_secret), in a comment too: each such
    line, every line of such a tag (<property name="db.password" over two lines), every line of an element of such
    a name (<password> and its text on lines of their own; never closed: its text, up to the next mark) -> set."""
    text = "\n".join(line.rstrip("\r") for line in lines)
    starts = [0]
    for line in lines:
        starts.append(starts[-1] + len(line.rstrip("\r")) + 1)
    found = set(i for i, line in enumerate(lines) if _logback_secret(line))
    opened, text_from = [], None  # (name, its line); the line of an element of such a name, its text after it
    commented = noted = False  # (in a comment; the element of text_from opened in one)
    secret = None  # (its name)
    for token in _LOGBACK_TOKEN.finditer(text):
        first, last = bisect.bisect_right(starts, token.start()) - 1, bisect.bisect_right(starts, token.end() - 1) - 1
        closed, name = token.group(1), token.group(2)
        commented = token.group(0) == "<!--" or (commented and token.group(0) != "-->")
        # (its text up to the next tag, a comment or a CDATA section between: never closed, it holds the secret
        # all the same; opened in a comment, up to the comment's end or its own closing tag)
        ends = (token.group(0) == "-->" or closed == secret) if noted else (name or closed) and not commented
        if text_from is not None and ends:
            found.update(range(text_from, first + 1))
            text_from = None
        if name:
            if _secret_words(name) and not token.group(0).endswith("/>"):
                text_from, noted, secret = last, commented, name
            if _logback_secret(token.group(0)):
                found.update(range(first, last + 1))
            if not token.group(0).endswith("/>"):
                opened.append((name, first))
        elif closed and closed in [n for n, dummy in opened]:  # (an element never closed: none)
            while opened[-1][0] != closed:
                opened.pop()
            name, at = opened.pop()
            if _secret_words(name):
                found.update(range(at, last + 1))
    if text_from is not None:  # (its text up to the end of the file)
        found.update(range(text_from, len(lines)))
    return found


def _masked_logback_line(line):
    """A logback.xml line that holds a secret -> its indent and ****, the comment it opens or closes kept (the lines
    after it in a comment or not, as they were)."""
    if not line.strip():
        return line
    opens = line.lstrip().startswith("<!--") or line.rfind("<!--") > line.rfind("-->")
    closes = line.rfind("-->") > line.rfind("<!--")
    return line[:len(line) - len(line.lstrip())] + ("<!-- " if opens else "") + MASK + (" -->" if closes else "")


def _logback_masked(texts, diffs):
    """logback.xml's live lines and diff with each line of a secret of logback's own (_logback_secret_lines) masked
    (_masked_logback_line), told from the live file as read (its lines the node masked too) and from the new one;
    the diff's live lines made the live ones masked so, its new lines masked so: both read alike."""
    live, diff = texts.get("logback.xml"), diffs.get("logback.xml")
    if live is None and not diff:
        return
    live = live or []
    node = _masked(live)  # (as the node masked them: each line it changed masked whole here)
    hidden = _logback_secret_lines(live) | set(i for i, line in enumerate(live) if node[i] != line)
    diff_lines = _lines(diff or "")
    for dummy in range(2):  # (a kept line of a secret of the new file: masked on both sides, then once more)
        shown = _masked([_masked_logback_line(line) if i in hidden else line for i, line in enumerate(live)])
        out, at, to, new, raw = [], None, None, {}, []  # (raw: the new file, its kept lines as read)
        for line in diff_lines:
            numbers = re.match(r"^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@", line)
            if numbers:  # (an empty side's hunk starts after its line)
                start = int(numbers.group(1)) - (numbers.group(2) != "0")
                raw += live[(at or 0):start]  # (the lines between two hunks: kept)
                at, to = start, int(numbers.group(3)) - (numbers.group(4) != "0")
            elif at is not None and line[:1] in (" ", "-", "+"):
                if line[:1] in " +":
                    raw.append(live[at] if line[:1] == " " and at < len(live) else line[1:])
                    new[to] = at if line[:1] == " " else None
                if line[:1] in " -" and at < len(shown):
                    line = line[:1] + shown[at]
                at, to = at + (line[:1] in " -"), to + (line[:1] in " +")
            out.append(line)
        raw += live[at:] if at is not None else []
        came = _logback_secret_lines(raw)
        kept = set(new[k] for k in came if new.get(k) is not None) - hidden
        hidden |= kept
        if not kept:
            break
    to = None
    for k, line in enumerate(out):
        numbers = re.match(r"^@@ -\d+(?:,\d+)? \+(\d+)(?:,(\d+))? @@", line)
        if numbers:
            to = int(numbers.group(1)) - (numbers.group(2) != "0")
        elif to is not None and line[:1] in (" ", "+"):
            if line[:1] == "+" and to in came:
                out[k] = "+" + _masked_logback_line(line[1:])
            to += 1
    if texts.get("logback.xml") is not None:
        texts["logback.xml"] = shown
    if diff:
        diffs["logback.xml"] = "\n".join(out) + ("\n" if diff.endswith("\n") else "")


def _os_item(item, verbose=False):
    """An OS item's name in the view: a device-mapper device by its stable name (its dm-N with verbose)."""
    item = str(item or "")
    return item if verbose else _DM_KNAME.sub("", item)


def _outcome(node, check, plan):
    """(what a node gets, its tally word)"""
    os_only = bool(node.get("os") and not node.get("todo"))  # the OS settings alone, applied live
    done_key = "os_done" if os_only else "done"
    todo_done = bool(node.get("todo") or os_only) and bool(plan or node.get(done_key))
    # Cassandra not running there ("no restart" or "up to date" said nothing of it)
    stopped = not_running(node)
    if todo_done and os_only and stopped:  # (its OS settings applied, nothing started)
        word = "would apply" if check else "will apply" if plan else "applied"
        if plan and not check:  # (the plan's words, as "OS settings, live (no restart)" of a running node)
            return "OS settings, live (left stopped)", word
        return "%s, left stopped" % word, word
    if todo_done:
        then = "os" if os_only else node.get("then")
        word = "would apply" if check else "will apply" if plan else "applied"  # (plan: before a real run's question)
        said = THEN.get(then, ("", ""))[0 if check else 1]
        text = word + (", " + said if said else "")
        if then == "restart":  # (the tally names the most disruptive effect)
            word = "would restart" if check else "will restart" if plan else "restarted"
        if plan and not check:  # the plan's own words: "write + restart", "write, no restart"
            text = PLANNED.get(then, word)
        steps = node.get("steps") if (plan or check) and then in ("restart", "start") else None
        if steps:  # what a real run does, in its order (apply_config.yml's _steps): its intentions, no outcome
            text = ("would " if check else "") + ", ".join(steps)
        elif then == "restart" and node.get("why"):  # not for new settings alone: a restart for this too
            text += " (%s)" % node["why"]
        # a file written back as the running Cassandra started with it: its note says why, not "an owner... only"
        written_back = any(_WRITTEN_BACK in str(n) for n in node.get("notes") or [])
        # its own reasons, when given (what its next restart changes: said under it, _later)
        kept_running = [r for r in node.get("kept_running") or [] if not _later(r)] if then == "none" else None
        # the files written proven to change nothing for the running Cassandra: said in the --check recap and in the
        # recap of a real run too
        proven = [r for r in kept_running or [] if _proven(r)]
        if (plan or check) and kept_running:  # (all its own reasons, a proof among them or not)
            text += " (%s)" % "; ".join(kept_running)
        elif proven:  # (the recap of a real run)
            text = "applied, not restarted (%s)" % "; ".join(proven)
        elif check and os_only:  # (as the plan's "OS settings, live")
            text += " (OS settings, live)"
        elif (plan or check) and then == "none" and not written_back:  # (no reason of its own)
            text += " (%s)" % KEEPS
        elif plan and then == "write" and node.get("unit_failed"):  # not stopped on purpose: this run does not start it
            text += " (its cassandra unit failed: left as it is)"
        elif plan and then in _WHY and not (then == "none" and written_back):
            text += " (%s)" % _WHY[then]
        return text, word
    result = str(node.get("result") or "nothing to apply")
    if node.get("os_done") and not check and "OS settings" not in result:  # its config not done: its OS settings were
        result += ", its OS settings applied"
    if "FAILED" in result:
        return result, "failed"
    # (not done: the run stopped before it, never "not reached", which is said of a host Ansible does not reach)
    for word in ("nothing to apply", "not done", "not in this run", "skipped"):
        if word in result:
            if word == "nothing to apply":
                return ("up to date, " + NOT_RUNNING if stopped else "up to date"), "up to date"
            return result, word
    return result, "not touched"


_RANK = {"would restart": 0, "will restart": 0, "restarted": 0, "would apply": 1, "will apply": 1, "applied": 1,
         "failed": 2}


def _width(width, margin=0):
    """The width the lines fit in, margin columns less (None: no limit)."""
    if str(width) == "terminal":
        return terminal_width() - margin
    return int(width) - margin if width else None


def _grouped(nodes, check=False, plan=False, width=None):
    """(the outcome lines, nodes with the same outcome and notes on one line;
    {tally word: count}); width: the lines fit in it."""
    width = _width(width)
    groups, order, counts, rank = {}, [], {}, {}
    for node in nodes or []:
        text, word = _outcome(node, check, plan)
        counts[word] = counts.get(word, 0) + 1
        later = [r for r in node.get("kept_running") or [] if _later(r)] if node.get("then") == "none" else []
        key = (text, tuple("  " + str(n) for n in list(node.get("notes") or []) + later if not out.is_warning(n)))
        if key not in groups:
            groups[key] = []
            order.append(key)
            rank[key] = _RANK.get(word, len(_RANK))
        groups[key].append(str(node["name"]))
    lines = []
    every = [str(n["name"]) for n in nodes or []]
    # (every node of the run, more than 5 (a list counted then): "all 12 nodes", its list said nowhere else)
    names = dict((key, "all %d nodes" % len(every) if len(every) > 5 and sorted(groups[key]) == sorted(every)
                  else out.nodes(groups[key])) for key in order)
    column = max(len(n) for n in names.values()) if names else 0
    column = column if column <= 30 else 0  # (the outcomes in a column, unless a list is long)
    for key in sorted(order, key=lambda k: rank[k]):  # the nodes changed first, then failed, then the others
        first = "%s  " % names[key].ljust(column)
        room = (width or 0) - len(first)
        # a long outcome goes on under its own column (the nodes' column left clear), when that leaves room enough
        row = (textwrap.wrap(key[0], width, initial_indent=first, subsequent_indent=" " * len(first),
                             break_long_words=False, break_on_hyphens=False) if column and room >= 30 else [])
        lines += (row or out.fit([first + key[0]], width)) + out.fit(list(key[1]), width)
    return lines, dict(sorted(counts.items(), key=lambda c: _RANK.get(c[0], len(_RANK))))


def cassandra_apply_config_outcomes(nodes, check=False, plan=False, width=None, margin=0):
    """nodes: [{name, todo, done, os, os_done, then, result, notes, kept_running, unit_failed}] in inventory order ->
    what each one gets, the nodes with the same outcome on one line
    ("node2, node4  would apply, then restart"), its notes under it. plan:
    before the run (every node to do "will apply", "would apply" under check,
    with why it is not restarted: kept_running, its reasons, else the usual one; a node left stopped whose unit
    failed, unit_failed, is not "stopped on purpose"). width: the lines fit in it ("terminal": the terminal's), margin
    columns kept for the caller's indent (the plan's: 2).
    e.g. ([{name: node1, todo: False}, {name: node2, todo: True, done: True, then: restart}], check=True) ->
    ["node2  would apply, then restart", "node1  nothing to apply"]."""
    return _grouped(nodes, check, plan, _width(width, margin))[0]


# the section of what the run does to each node (a real run: before its question; --check: in its recap)
HAPPENS = "WHAT HAPPENS"
# why a node written with no restart is not restarted when it has no reason of its own (kept_running)
KEEPS = "the running Cassandra keeps what it read until its next restart"


def _happens_facts(nodes):
    """How the run goes, observed from its plan: the nodes written at once (no restart, a Cassandra stopped left so)
    and the ones restarted or started one node at a time -> [line]."""
    todo = [n for n in nodes or [] if n.get("todo") or n.get("os")]
    every = [str(n["name"]) for n in nodes or []]
    serial = [str(n["name"]) for n in todo if n.get("then") in ("restart", "start") or n.get("firewall")]
    at_once = [str(n["name"]) for n in todo if str(n["name"]) not in serial]
    restarts = [str(n["name"]) for n in todo if n.get("then") == "restart"]
    starts = [str(n["name"]) for n in todo if n.get("then") == "start"]
    stopped = [str(n["name"]) for n in todo if n.get("then") == "write"]
    lines = []
    if at_once:
        lines.append("at once: %s" % out.nodes(at_once, all_nodes=every))
    if serial:
        lines.append("one node at a time, the cluster checked before and after each: %s" % out.nodes(serial, all_nodes=every))
    if restarts:  # (the plan's tense: what a run does, not what it did)
        lines.append("Cassandra restart: %s" % out.nodes(restarts, all_nodes=every))
    if starts:
        lines.append("Cassandra start (not running now): %s" % out.nodes(starts, all_nodes=every))
    if stopped:
        lines.append("Cassandra stopped, left stopped: %s" % out.nodes(stopped, all_nodes=every))
    # (why a node done at once is not restarted: on its own line, its own reason, KEEPS when it has none)
    return lines


def cassandra_apply_config_happens(nodes, check=False, width=None, margin=0):
    """WHAT HAPPENS: how the run goes (_happens_facts), a blank line, then what each node gets
    (cassandra_apply_config_outcomes) -> [line]; [] when nothing is to do."""
    facts = _happens_facts(nodes)
    if not facts:
        return []
    width = _view_width(width, margin)
    return out.fit(facts, width) + [" "] + _grouped(nodes, check, plan=not check, width=width)[0]


# the width of the plan's views (WILL CHANGE, WHAT HAPPENS): the terminal's, VIEW_WIDTH at most
VIEW_WIDTH = 79


def _view_width(width, margin=0):
    """_width, VIEW_WIDTH at most for the terminal's (as cassandra_apply_config_changes')."""
    return min(_width(width, margin), VIEW_WIDTH - margin) if str(width) == "terminal" else _width(width, margin)


PLAN_WIDTH = 79  # the plan's lines at most (cassandra_screen's)


def cassandra_apply_config_warnings(nodes, blocks=False):
    """The WARNING notes of the nodes, for the plan's warnings (said there
    only, not under each node): [{label: the nodes, text}], one per text,
    the nodes with it together, in the order they come; blocks: a text of
    several lines as the plan lays it out ([its first line, {pre: the
    others as they are}], a block of its own).
    e.g. [{name: node2, notes: ["WARNING  node2's data dirs belong to root"]}, ...] -> [{label: "node2", text:
    "node2's data dirs belong to root"}]."""
    by_text, order = {}, []
    for node in nodes or []:
        for note in node.get("notes") or []:
            if out.is_warning(note):
                text = out.warning_text(note)
                if text not in by_text:
                    by_text[text] = []
                    order.append(text)
                if str(node["name"]) not in by_text[text]:
                    by_text[text].append(str(node["name"]))
    if blocks:  # (the next lines as they are, under the warning's text: fitted to its room)
        room = PLAN_WIDTH - len(out.WARNING)
        return [dict({"label": out.nodes(by_text[t]),
                      "text": t.split("\n")[:1] + [{"pre": out.fit(t.split("\n")[1:], room)}], "block": True}
                     if "\n" in t else {"label": out.nodes(by_text[t]), "text": t}) for t in order]
    return [{"label": out.nodes(by_text[t]), "text": t} for t in order]


def cassandra_apply_config_no_return(nodes):
    """nodes: as cassandra_apply_config_diff takes them -> the names of the nodes whose cassandra.yaml moves
    storage_compatibility_mode to NONE (5.0: the point of no return), in their order.
    e.g. node1 live with storage_compatibility_mode: UPGRADING, the inventory's NONE -> ["node1"]."""
    found = []
    for node in nodes or []:
        prepared = _prepare(node)
        per_node = _node_settings("cassandra.yaml", [prepared])[0]
        if prepared["name"] not in per_node:
            continue
        before, after = per_node[prepared["name"]][:2]
        old, new = before.get("storage_compatibility_mode"), after.get("storage_compatibility_mode")
        if new is not None and str(new[0]).strip("'\"") == "NONE" and (old is None or str(old[0]).strip("'\"") != "NONE"):
            found.append(prepared["name"])
    return found


def _after_run(node):
    """The node as the recap tells it: no "restart pending" note once this run restarted or started it."""
    if not (node.get("done") and node.get("then") in ("restart", "start")):
        return node
    return dict(node, notes=[n for n in node.get("notes") or [] if not str(n).startswith(_PENDING)])


def _read_ahead_todo(nodes, restart_command, width=None):
    """The NEXT of the nodes whose read-ahead was set live (their OS settings
    applied, Cassandra not restarted): the rolling restart that lets Cassandra
    read its open files with it, optional. [] when none, or no command. Its
    text fits in width, the command stays on one line (to paste)."""
    live = [str(n["name"]) for n in nodes if n.get("os_done") and READ_AHEAD_LIVE in (n.get("notes") or [])]
    if not live or not restart_command:
        return []
    lines = out.todo(width=None, items=[{
        "text": "optional, when convenient: restart %s so that Cassandra reads the files it has open with the new"
                " read-ahead (one node at a time; the new files use it already)" % out.nodes(live),
        "command": "%s --limit %s" % (restart_command, shlex.quote(",".join(live)))}])
    return [""] + out.fit(lines[:-1], width) + lines[-1:]


def _recap_verdict(counts, check, cluster, seconds):
    """The outcomes counted, --check, the cluster, the run's seconds -> the recap's verdict line: "CHECK
    apply_config  my_cluster  1 would restart, 1 would apply, 3 up to date  12s" (DONE, FAILED when a node failed),
    the restarts first."""
    verdict = "CHECK" if check else ("FAILED" if counts.get("failed") else "DONE")
    said = ", ".join("%d %s" % (n, word) for word, n in counts.items()) or "no node"
    if seconds is not None:
        said += "  %s" % out.duration(seconds)
    return "  ".join(x for x in (verdict, "apply_config", str(cluster or ""), said) if x)


def _recap_warnings(nodes, check, refused, planned, width, more=None):
    """The nodes, --check, the refusal, the nodes whose warnings the plan showed, the width -> the recap's warning
    lines: how many the plan showed above (and for which nodes), then the others' (no plan: all of them, the
    refusal too)."""
    planned = [str(n) for n in planned] if planned else None  # (none: no plan; a template renders it "" or None)
    seen = [n for n in nodes or [] if planned is not None and str(n["name"]) in planned]  # their warnings in the plan
    others = [n for n in nodes or [] if n not in seen]
    count = len(cassandra_apply_config_warnings(seen)) + (1 if check and refused and planned is not None else 0)
    warned = [n["name"] for n in seen if any(out.is_warning(x) for x in n.get("notes") or [])]
    also = "the refusal" if check and refused and planned is not None else ""
    lines = [""] + out.warnings_above(count, names=warned, also=also) if count else []
    texts = ["%s: %s" % (w["label"], w["text"]) for w in cassandra_apply_config_warnings(others)]
    texts += ["%s: %s" % (w["label"], w["text"]) if w.get("label") else w["text"] for w in more or [] if w.get("text")]
    if check and refused and planned is None:
        texts.append(["a real run is refused, before changing anything: %s" % refused[0]] + list(refused[1:]))
    return lines + ([""] + out.fit(out.warning_lines(texts), _width(width)) if texts else [])


def cassandra_apply_config_recap(nodes, check=False, cluster="", seconds=None, diff=None, refused=None, planned=None, width=None,
                                 restart_command="", more=None):
    """nodes: [{name, todo, done, os, os_done, then, result, notes}] in inventory order:
    todo, whether the node had config to apply; os, whether its OS settings
    differ; os_done, whether the OS play ran on it; done, whether its turn
    ended well (node_operation's cassandra_op_done); then, its
    cassandra_apply_config_then; result, its cassandra_op_result (said as is
    when not done: skipped, not reached, ...); notes, more lines (a restart
    pending, data dirs another account owns), said whatever the outcome.
    diff: the lines of cassandra_apply_config_diff. Line 1, the verdict as
    the other operations' recaps: "CHECK  apply_config  my_cluster  2 would
    apply, 3 nothing to apply (12s)" (DONE, FAILED when a node failed).
    Under check, then the settings that differ (no question was asked: the
    plan did not show them), a blank line, the outcomes; after a real run
    the outcomes only (its plan showed the settings before its question).
    refused: under check, [why a real run is refused, the way out] (a node not
    running while others are to restart). planned: the nodes whose warnings
    the plan showed (None: no plan): a line says how many are above, and for
    which nodes; the others' warnings (no plan: all of them, refused too) are
    said here, last. width: the outcome lines and the warnings fit in it
    ("terminal": the terminal's; the diff is laid out already).
    restart_command: the rolling_restart command of this cluster (as the run
    named it, no --limit): after a real run that went well, a NEXT with it,
    for the nodes whose read-ahead was set live (none under a FAILED recap). more: other warnings to say with the nodes' ([{label, text}], an empty text
    left out: the plan's own, under --check where no plan is shown).
    Under check, the plan said once: the verdict, "nothing was changed (--check)", DIFFERENCES FOUND (the diff's
    table: what was observed), WOULD DO (each node's outcome in a real run), the warnings.
    e.g. (those nodes, check=True, cluster="my_cluster", seconds=12, diff=<the diff's lines>) ->
    ["CHECK  apply_config  my_cluster  1 would apply, 1 nothing to apply (12s)", "", <the diff's lines>, "",
    "node2  would apply, then restart", "node1  nothing to apply", "", "WARNING  node2: node2's data dirs belong to root"]."""
    nodes = list(nodes or []) if check else [_after_run(n) for n in nodes or []]
    lines, counts = _grouped(nodes, check, width=_view_width(width, 2) if check else width)
    shown = [_recap_verdict(counts, check, cluster, out.number(seconds))]  # (text before ansible-core 2.19)
    if check:  # the plan, once: what changes (the files), then what happens to each node
        shown += ["  nothing was changed (--check)"]
        # what would change (cassandra_apply_config_changes: its title first), then how a real run would go
        shown += (["", diff[0]] + ["  " + line if line else "" for line in diff[1:]] if diff else [])
        facts = _happens_facts(nodes)
        # (nothing happens: no WHAT HAPPENS, each node's line under the verdict; a blank line, " ", between its two
        # blocks, as the plan's)
        facts = out.fit(facts, _view_width(width, 2)) + [" "] if facts else []
        lines = (["", HAPPENS] if facts else []) + ["  " + line if line.strip() else line for line in facts + lines]
    lines = lines + _recap_warnings(nodes, check, refused, planned, width, more)
    # (an optional restart is no NEXT after a FAILED run: its stop said what to do first)
    after = [] if check or counts.get("failed") else _read_ahead_todo(nodes, restart_command, _width(width))
    return shown + lines + after


def cassandra_apply_config_nodes(hosts, hostvars, ran=None):
    """hosts (in their order), hostvars -> [{name, todo, os, why, steps, then, result, notes, kept_running,
    unit_failed, os_done, done}] from their cassandra_apply_config_* variables, as cassandra_apply_config_outcomes
    and cassandra_apply_config_recap take them. ran: the hosts of the run (the recap): a node with no result is
    "not done (the run stopped before it)", or "not in this run (--limit)" when not in it; none (the plan): "nothing
    to apply"."""
    out = []
    for name in hosts or []:
        v = hostvars[name]
        if ran is None:
            result = "nothing to apply"
        else:
            result = "not done (the run stopped before it)" if name in ran else "not in this run (--limit)"
        out.append({"name": name, "todo": boolean(v.get("cassandra_apply_config_todo", False), strict=False),
                    "os": len(v.get("cassandra_apply_config_os") or []) > 0,
                    # (a firewall change: one node at a time, the cluster checked around each)
                    "firewall": any(str(e.get("section")) == "Firewall" for e in v.get("cassandra_apply_config_extras") or []),
                    "why": v.get("cassandra_apply_config_restart_why", ""),
                    "steps": v.get("cassandra_apply_config_steps") or [],
                    "then": v.get("cassandra_apply_config_then", ""),
                    "result": v.get("cassandra_op_result", result),
                    "notes": v.get("cassandra_apply_config_notes") or [],
                    "kept_running": v.get("cassandra_apply_config_kept_running") or [],
                    "unit_failed": boolean(v.get("cassandra_apply_config_unit_failed", False), strict=False),
                    "os_done": v.get("cassandra_apply_config_os_done", False),
                    "done": v.get("cassandra_op_done", False)})
    return out


def cassandra_apply_config_ring_unknown(ring):
    """The ring against the inventory (cassandra_apply_config_ring's) -> the sentence on its nodes no host of the
    inventory has ('' when none): left as they are."""
    unknown = list((ring or {}).get("unknown") or [])
    if not unknown:
        return ""
    return ("has %s, which no host of the inventory has: left as %s (topology --check shows the ring against the"
            " inventory)" % (", ".join(unknown), "it is" if len(unknown) == 1 else "they are"))


def cassandra_apply_config_down_ok(nodes, hostvars, host, then, check, batch=False):
    """nodes: the cluster's nodes, in the order apply_config does them; hostvars; host: the node done now; then: its
    cassandra_apply_config_then; check: --check; batch: the nodes done at once (its first play), else one at a time.
    -> the ring addresses of the other nodes planned (cassandra_apply_config_then) to be started (start) or left
    stopped (write), which may be down. One at a time, a start node only until its turn (or when it is not to do,
    or under --check: the nodes before it were not started), and none before a restart, which waits for every
    other node up (except under --check). At once: a write node not before a restart (except under --check)."""
    out = []
    for name in nodes:
        v = hostvars[name]
        if name == host or "cassandra_apply_config_then" not in v:
            continue
        other = v["cassandra_apply_config_then"]
        if batch:
            down = other == "start" or (other == "write" and (then != "restart" or check))
        else:
            later = other == "start" and (nodes.index(name) > nodes.index(host) or check
                                          or not boolean(v.get("cassandra_apply_config_todo", False), strict=False))
            down = later or (other == "write" and then != "restart")
        if down:
            out.append(v["_cassandra_preflight"]["ring_address"])
    return out if batch or then != "restart" or check else []


def _flag(value):
    return boolean(value if value is not None else False, strict=False)


def cassandra_apply_config_view(hosts, hostvars):
    """hosts (the compare play's), hostvars -> {host: what apply_config's later steps read of it}, each host's
    variables read once (on ansible-core 2.16 each read of hostvars[host] builds all of them, its facts too): its
    plan (cassandra_apply_config_then, _todo, _marked, _unit_failed), whether a disk setting waits for its restart
    window (disks_window), whether its JMX password file is written first (jmx_password), the data disk warnings
    the plan said (disk_warned), its ring address, dc and rack (_cassandra_preflight's, else the inventory's dc and
    rack), under the names cassandra_apply_config_down_ok reads. Names, addresses and words of the plan only."""
    view = {}
    for host in hosts or []:
        v = hostvars[host]
        pre = v.get("_cassandra_preflight") or {}
        notes = v.get("cassandra_apply_config_notes") or []
        warned = "WARNING  data disks: "
        view[host] = {
            "cassandra_apply_config_then": v.get("cassandra_apply_config_then") or "",
            "cassandra_apply_config_todo": _flag(v.get("cassandra_apply_config_todo")),
            "cassandra_apply_config_marked": _flag(v.get("cassandra_apply_config_marked")),
            "cassandra_apply_config_unit_failed": _flag(v.get("cassandra_apply_config_unit_failed")),
            "disks_window": len(v.get("cassandra_apply_config_disks_window") or []) > 0,
            "jmx_password": "jmxremote.password" in [c.get("file") for c in v.get("_cassandra_config_jmx_changes") or []],
            "disk_warned": [str(n)[len(warned):] for n in notes if str(n).startswith(warned)],
            "_cassandra_preflight": {"ring_address": pre.get("ring_address", ""),
                                     "cassandra_dc": pre.get("cassandra_dc", v.get("cassandra_dc", "")),
                                     "cassandra_rack": pre.get("cassandra_rack", v.get("cassandra_rack", ""))}}
    return view


def cassandra_apply_config_down_ok_all(view, nodes, check):
    """view (cassandra_apply_config_view's), nodes: the cluster's nodes in the order apply_config does them; check:
    --check -> {"batch": {host: down_ok}, "serial": {host: down_ok}}: cassandra_apply_config_down_ok of each node
    of the view, at once and one at a time, worked out once for the run."""
    nodes = [n for n in nodes or [] if n in view]
    out = {"batch": {}, "serial": {}}
    for host in nodes:
        for mode in ("batch", "serial"):
            out[mode][host] = cassandra_apply_config_down_ok(nodes, view, host, view[host]["cassandra_apply_config_then"],
                                                             check, batch=mode == "batch")
    return out


# the reasons said for a node not restarted, the files written proven to change nothing for it
# (cassandra_apply_config_no_effect): its JVM gets the same arguments from them, a JVM options file its Java does not
# read, logback.xml read again by logback
SAME_JVM_ARGUMENTS = "the same JVM arguments"
# (with an option the next start adds, said under the node: no contradiction with it)
SAME_JVM_ARGUMENTS_BUT = "the same JVM arguments, but for the next restart's option below"
NOT_READ_BY_JAVA = "%s not read by Java %s"
LOGBACK_SCANS = "logback rereads logback.xml: its scan"
# the node's lines in the JMX branch of cassandra-env.sh its JVM does not run (dormant: no effect), which the role's
# file, as stock, does not have
DORMANT_BRANCH = "cassandra-env.sh as stock: %s of the %s JMX branch it does not run dropped, LOCAL_JMX=%s"
# an option the files written give the JVM at its next start, apart from the proof (jvm_args.jvm_args_compared, its
# own words on its effect): said under the node, not among the reasons
NEXT_RESTART = "next restart: %s"


def _later(reason):
    """Whether reason is a NEXT_RESTART line."""
    return str(reason).startswith(NEXT_RESTART % "")


def _proven(reason):
    """Whether reason (a node's, why it is not restarted) is one of cassandra_apply_config_no_effect's, or the role's
    header line added or comments and layout rewritten (no setting changes), Medusa's changes, the repository,
    packages and firewall (not read by Cassandra), the AxonOps agent: said in the recap too."""
    return reason in (SAME_JVM_ARGUMENTS, SAME_JVM_ARGUMENTS_BUT, LOGBACK_SCANS, HEADER_ADDED, LAYOUT_ONLY, MEDUSA_LIVE,
                      EXTRAS_LIVE, AXONOPS_LIVE, EXTRAS_AXONOPS_LIVE) or bool(
        re.match("^%s$" % (re.escape(NOT_READ_BY_JAVA) % (r"\S+", r"\S+")), reason)) or bool(
        re.match("^%s$" % (re.escape(DORMANT_BRANCH) % (r"\d+ lines?", r"\w+", r"\w+")), reason))


def _scans(text):
    """Whether logback.xml has logback read it again while Cassandra runs: scan="true" on its <configuration> (as
    logback reads it: trimmed, any case); a file that does not parse proves nothing (False)."""
    try:
        root = ET.fromstring(text or "")
    except ET.ParseError:
        return False
    return root.tag.rsplit("}", 1)[-1] == "configuration" and (root.get("scan") or "").strip().lower() == "true"


def cassandra_apply_config_no_effect(changed, live, new, cmdline="", series="", java="", environ=None, newer=None,
                                     facts=None, heapdump_before=""):
    """Whether the running Cassandra needs no restart for the files apply_config writes, proven file by file with the
    import self-check's proofs -> [the reasons, said in the plan, then the NEXT_RESTART lines: an option the JVM gets
    at its next start, no effect now, said under the node]; [] (a restart, as for any change) when one is not.
    changed: the files written; live, new: {file: text} as the node has them and as written (every file of the JVM's:
    cassandra-env.sh, jvm-server.options and the one of its Java, changed or not); cmdline: the running JVM's
    /proc/<pid>/cmdline; series; java: the version of the running Java; environ: the environment cassandra-env.sh gets
    ({name: value}: its unit's, systemctl show -p Environment, as the import reads it; JVM_EXTRA_OPTS and MX4J_* as
    the JVM has them, whatever set them); newer: the files written since that JVM started, or with no record of what
    it started with (what it read then is not known); facts: the node's ansible_facts, to read its cassandra-env.sh as
    an earlier series' stock file, as the import does (none: not read so); heapdump_before: the cassandra.in.sh files
    naming CASSANDRA_HEAPDUMP_DIR (set before cassandra-env.sh, unseen in the JVM's environment). The next start gets
    the same environment:
    apply_config writes no unit (a change of it is cassandra_service's, told pending by the record of the start).
    The proofs: the JVM's files give the JVM the same arguments (bin/cassandra emulated, cassandra_jvm_args_same,
    against the running JVM's, the options the environment adds carried, a plain CASSANDRA_HEAPDUMP_DIR read as the
    import reads it); a jvm<N>-server.options the running Java does not read; logback.xml read again by logback
    (scan="true" on the root of the node's file, unchanged since the start, and of the new one). Anything else, or a
    proof that cannot be made (no Java, no cmdline): []."""
    changed = [str(f) for f in changed or []]
    live, new, environ = dict(live or {}), dict(new or {}), dict(environ or {})
    if not changed:
        return []
    read = jvm_args.options_file(series, java) if java else None
    reasons, jvm_files = [], []
    for name in changed:
        other_java = re.match(r"^jvm(\d+)-server\.options$", name)
        if name == "logback.xml":
            # (written since the JVM started, scan may not be what logback read then: it scans only if it was)
            if name in (newer or []) or not (_scans(live.get(name)) and _scans(new.get(name))):
                return []
            reasons.append(LOGBACK_SCANS)
        elif name in (jvm_args.ENV, jvm_args.COMMON) or other_java:
            if not read:
                return []  # (the Java not known: which file it reads is not)
            if other_java and name != read:
                reasons.append(NOT_READ_BY_JAVA % (name, jvm_args.jvm.java_major(java)))
            else:
                jvm_files.append(name)
        else:
            return []
    if jvm_files:
        # (Cassandra's jar on its classpath, when it has it: a JVM of another series than the inventory's, the
        # package upgraded under it, is not emulated with this one's files)
        jar = re.search(r"apache-cassandra-(\d+)\.(\d+)\.", cmdline or "")
        if jar and "%s%sx" % jar.groups() != series:
            return []
        group = [jvm_args.ENV, jvm_args.COMMON, read]
        if not cmdline or set(newer or []) & set(group) \
                or not all(f in live and (f in new or f not in changed) for f in group):
            return []
        role = dict((f, new[f] if f in changed else live[f]) for f in group)
        node = dict((f, live[f]) for f in group)
        # (the Prometheus exporter's block, if ... fi: the line it runs, as the import reads it)
        node[jvm_args.ENV] = prometheus.block_as_line(node[jvm_args.ENV], cmdline)
        if series in ("40x", "41x"):  # (a plain CASSANDRA_HEAPDUMP_DIR: as the import reads it)
            node[jvm_args.ENV] = jvm_args.heap_dump_dir_as_role(node[jvm_args.ENV], environ, cmdline, heapdump_before)[0]
        earlier = None
        if facts:  # (a 4.x stock cassandra-env.sh on 5.0, kept on upgrade: as the import reads it)
            earlier = earlier_env(series, node[jvm_args.ENV], role[jvm_args.ENV], facts)
        same, dummy, later = jvm_args.jvm_args_compared(cmdline, node, role, series, java, environ, environ,
                                                        earlier=earlier["text"] if earlier else None)
        if not same:
            return []
        reasons.insert(0, SAME_JVM_ARGUMENTS_BUT if later else SAME_JVM_ARGUMENTS)
        # (the node's lines in the JMX branch its JVM does not run: dropped, said as such)
        dummy, dormant, runs = jvm_args.without_jmx_branch_not_run(node[jvm_args.ENV], role[jvm_args.ENV], environ, cmdline)
        if dormant:
            reasons.insert(0, DORMANT_BRANCH % (out.plural(dormant, "line"), "remote" if runs == "local" else "local",
                                                "yes" if runs == "local" else "no"))
        reasons += [NEXT_RESTART % change for change in later]
    return reasons


class FilterModule(object):
    def filters(self):
        return {
            "cassandra_apply_config_outcomes": cassandra_apply_config_outcomes,
            "cassandra_apply_config_happens": cassandra_apply_config_happens,
            "cassandra_apply_config_recap": cassandra_apply_config_recap,
            "cassandra_apply_config_warnings": cassandra_apply_config_warnings,
            "cassandra_apply_config_nodes": cassandra_apply_config_nodes,
            "cassandra_apply_config_ring_unknown": cassandra_apply_config_ring_unknown,
            "cassandra_apply_config_down_ok": cassandra_apply_config_down_ok,
            "cassandra_apply_config_down_ok_all": cassandra_apply_config_down_ok_all,
            "cassandra_apply_config_view": cassandra_apply_config_view,
            "cassandra_apply_config_no_return": cassandra_apply_config_no_return,
            "cassandra_apply_config_no_effect": cassandra_apply_config_no_effect,
        }

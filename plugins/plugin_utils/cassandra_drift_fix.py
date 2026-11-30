# Copyright: Contributors to the community.cassandra collection
# GNU General Public License v3.0+ (see COPYING or https://www.gnu.org/licenses/gpl-3.0.txt)
"""drift_fix: give every node of the cluster the value most of its nodes have of each setting drift's BETWEEN NODES
shows, in the inventory's vars files only (never a node).

The edits are simple: the value in the cluster's group_vars (none when most nodes are on the default), the variable
taken out of the cluster's host_vars and of the groups whose hosts are all the cluster's. Where Ansible reads a value
is never modelled: Ansible itself is the judge. The run's inventory is read again from a copy of its dir
with the edits made, and nothing is written unless the only values that change are the aligned settings on the
cluster's hosts, each to its one value. "Most" is the value the most nodes have (no tie), not always more than half.

left_why(item) -> why drift_fix leaves a setting to a hand edit ("" when it aligns it); plan(...) -> the edits;
apply(...) -> each file's text before and after; changes(before, after, targets, hosts) -> what Ansible would give
otherwise than asked.
"""

from __future__ import absolute_import, division, print_function
__metaclass__ = type

import hashlib
import os
import re

import yaml

from ansible_collections.community.cassandra.plugins.plugin_utils import cassandra_import_files as files
from ansible_collections.community.cassandra.plugins.plugin_utils.cassandra_secrets import MASK, hidden

VAULT = "$ANSIBLE_VAULT"
ABSENT = object()  # (a variable no vars file sets: the collection's default)
# what apply_config makes alone, on a running node: an owner or mode, the OS settings, a config file (then a restart),
# the clock, logback.xml (cassandra_import_convergence's kinds); the others are an operator's procedure
ALIGNED_KINDS = ("none", "os", "restart", "timesync", "logback")
KIND_WHY = {"version": "an upgrade, never down: the upgrade playbook", "release": "a release, never down",
            "java": "a Java version, never down: update_java", "tool": "a tool's version, never down",
            "move": "a data move, by hand first", "switch": "a cluster-wide switch, with its procedure",
            "keystore": "a keystore that must match the file on each node", "seeds": "the seeds: change_seeds",
            "jmx": "the JMX users", "login": "the playbooks' own login", "unknown": "not a setting apply_config writes"}
# a node's own choice, as import_cluster keeps it: the time source (none: another one), besides the *_manage switches
OWN_SWITCHES = ("cassandra_linux_timesync",)
HARDWARE_WHY = "sized for the machine: one value only where the machines are alike"
# never compared: where the inventory is (the copy's path differs), omit's placeholder (one per read on 2.16), the
# groups' host lists (their order differs from a read to the next; a vars edit never changes them)
NOT_COMPARED = ("inventory_dir", "inventory_file", "omit", "groups")
_TEMPLATE = re.compile(r"\{\{|\{%|\{#")
_TOP = re.compile(r"""^(['"]?)([A-Za-z_][\w.-]*)\1\s*:(?:\s|$)""")  # a top-level variable of a vars file


def left_why(item):
    """item: a setting of BETWEEN NODES (cassandra_drift's: name, key, values [(text, nodes)] the most nodes first,
    tie, kind) -> why drift_fix leaves it to a hand edit, "" when it aligns it. Read from the item alone: the values
    themselves are checked by plan."""
    from ansible_collections.community.cassandra.plugins.filter.cassandra_import_convergence import HARDWARE
    from ansible_collections.community.cassandra.plugins.filter.cassandra_import_report import NOT_COUNTED
    from ansible_collections.community.cassandra.plugins.plugin_utils.cassandra_apply_config_coverage import (
        IMPOSSIBLE, category)

    if item["name"] != item["key"]:
        return "a key of the dict %s: the whole dict by hand" % item["key"]
    if item.get("tie"):
        return "a tie: as many nodes on each value"
    if item["key"] in HARDWARE:
        return HARDWARE_WHY
    if item["key"] == "cassandra_storage_compatibility_mode":
        return "a one-way mode, a step at a time: the storage_mode procedure"
    if item["key"].endswith("_manage") or item["key"] in OWN_SWITCHES:
        return "a switch of the node's own (whether Ansible manages it there)"
    if item["key"] in NOT_COUNTED or (category(item["key"]) or ("",))[0] == IMPOSSIBLE:
        return "per node by nature"
    if item.get("kind") not in ALIGNED_KINDS:
        return KIND_WHY.get(item.get("kind"), "not a setting apply_config writes")
    if any(MASK in str(text) or "secrets.yml" in str(text) for text, dummy in item["values"]):
        return "a secret"
    return ""


def _is_vault(value):
    """An inline !vault value as Ansible reads it (its type on ansible-core 2.16 and 2.19+)."""
    return type(value).__name__ in ("AnsibleVaultEncryptedUnicode", "EncryptedString")


def _plain(value):
    """A value as Ansible read it (its own text, dict and list types) -> plain YAML types; a vaulted value
    (!vault) as None: never copied."""
    if _is_vault(value):
        return None
    if isinstance(value, dict):
        return dict((str(k), _plain(v)) for k, v in value.items())
    if isinstance(value, (list, tuple)):
        return [_plain(v) for v in value]
    if value is None:
        return None
    for kind in (bool, int, float):  # (ansible-core 2.19+: tagged subclasses, which YAML cannot write)
        if isinstance(value, kind):
            return kind(value)
    return _text(value)


def _text(value):
    """A text as plain str (Ansible's own text types: an unsafe one's str() is itself, YAML cannot write it)."""
    return str.__str__(value) if isinstance(value, str) else str(value)


def _vaulted(value):
    """Whether value is or holds an inline !vault value."""
    if _is_vault(value):
        return True
    if isinstance(value, dict):
        return any(_vaulted(v) for v in value.values())
    if isinstance(value, (list, tuple)):
        return any(_vaulted(v) for v in value)
    return False


def same(a, b):
    """Two values as Ansible gives them, alike: the same types (true is not 1, "8" not 8), item by item; a vaulted
    one by its ciphertext."""
    if a is ABSENT or b is ABSENT:
        return a is b
    secret = [getattr(v, "_ciphertext", None) for v in (a, b)]
    if any(s is not None for s in secret):
        return secret[0] == secret[1]
    if isinstance(a, dict) and isinstance(b, dict):
        return sorted(map(str, a)) == sorted(map(str, b)) and all(same(a[k], b[k]) for k in a)
    if isinstance(a, (list, tuple)) and isinstance(b, (list, tuple)):
        return len(a) == len(b) and all(same(x, y) for x, y in zip(a, b))
    kinds = [bool if isinstance(v, bool) else (int, float) if isinstance(v, (int, float)) else
             str if isinstance(v, str) else type(v) for v in (a, b)]
    return kinds[0] == kinds[1] and (str(a) == str(b) if kinds[0] is str else a == b)


# --- the edits ------------------------------------------------------------------------------------------------------

def target(item, before):
    """The value most nodes have of item's setting as their vars files write it (before: {host: Ansible's raw
    variables}) -> (value, ABSENT, or None and why not)."""
    members = item["values"][0][1]
    found = [before.get(n, {}).get(item["key"], ABSENT) for n in members]
    written = [v for v in found if v is not ABSENT]
    if not written:
        return ABSENT, ""
    if any(not same(v, written[0]) for v in written):
        return None, "the nodes with the value most have write it differently"
    value = written[0]
    if _vaulted(value) or hidden(item["key"], _plain(value)):
        return None, "a secret"
    if _TEMPLATE.search(repr(_plain(value))):
        return None, "a template ({{ }}): its text is not its value on another node"
    return _plain(value), ""


def cluster_file(sets, cluster_files, cluster, new=None):
    """Where the cluster's value goes: the last of the cluster's vars files that sets it (the one Ansible reads
    last), else its main.yml, else its first file, else a new group_vars/<cluster>/main.yml; never a file named for
    secrets or vaulted."""
    mine = [p for p in cluster_files if not re.search(r"(?i)(secret|vault)", os.path.basename(p))]
    if not mine and any(not p.startswith("group_vars/%s/" % cluster) for p in cluster_files):
        return None  # (a new group_vars/<cluster>/ beside a group_vars/<cluster>.yml: Ansible reads one of them)
    candidates = [p for p in reversed(mine) if p in sets] + [p for p in mine if p.endswith("/main.yml")] + mine
    return candidates[0] if candidates else new or "group_vars/%s/main.yml" % cluster


def plan(items, before, found, cluster, new=None):
    """items: BETWEEN NODES' that left_why aligns; before: {host: Ansible's raw variables}; found: {kind: [(path,
    {its top-level variables}, vaulted)]} for kind cluster (the cluster group's vars files, in the order Ansible
    reads them), below (the groups of the cluster's hosts only), host (the cluster's host_vars); new: the file
    to create when the cluster has none (cluster_file's) -> {edits: [{path,
    key, value, or remove: true}], targets: {key: value or ABSENT}, left: [(name, why)]}."""
    edits, targets, left = [], {}, []
    every = [f for kind in ("cluster", "below", "host") for f in found.get(kind, [])]
    vaulted = set(p for p, dummy, locked in every if locked)
    for item in items:
        key = item["key"]
        value, why = target(item, before)
        sets = [p for p, data, dummy in every if key in data]
        where = None if why or value is ABSENT else cluster_file(sets, [p for p, dummy, dummy2 in found.get(
            "cluster", [])], cluster, new)
        if not why and value is not ABSENT and where is None:
            why = "the cluster's vars files are named for secrets: edit it by hand"
        if not why and (set(sets) | set([where])) & vaulted:
            why = "set in a vaulted file: %s" % ", ".join(sorted((set(sets) | set([where])) & vaulted))
        if why:
            left.append((item["name"], why))
            continue
        targets[key] = value
        if where:
            edits.append({"path": where, "key": key, "value": value})
        edits += [{"path": p, "key": key, "remove": True} for p in sets if p != where]
    return {"edits": edits, "targets": targets, "left": left}


def changes(before, after, targets, hosts):
    """before, after: {host: Ansible's raw variables} of every host of the inventory, read from the files as they
    are and from a copy with the edits; targets: plan's; hosts: the cluster's -> [(host, variable, what)]: each value
    that would not be as asked (a target's on the cluster's hosts, any other value as it was)."""
    found = []
    for host in sorted(set(before) | set(after)):
        if host not in before or host not in after:  # (a vars file read as an inventory's: its host gone)
            found.append((host, "", "no longer a host of the inventory"))
            continue
        mine, now = before[host], after[host]
        for key in sorted(set(mine) | set(now)):
            if key in NOT_COMPARED:
                continue
            want = targets[key] if key in targets and host in hosts else mine.get(key, ABSENT)
            if not same(now.get(key, ABSENT), want):
                found.append((host, key, "would change too" if key not in targets or host not in hosts else
                              "would still not get the value most nodes have"))
    return found


# --- the edits, made in the files' text -----------------------------------------------------------------------------

class _Loader(yaml.SafeLoader):  # pylint: disable=too-many-ancestors
    """A vars file's own text: a tagged value (!vault, !unsafe) as (its tag, its text), never decrypted."""


_Loader.add_multi_constructor("!", lambda loader, suffix, node: (
    "!" + suffix, loader.construct_scalar(node) if isinstance(node, yaml.ScalarNode) else repr(node.value)))


def top_keys(text):
    """A vars file's text -> {its top-level variables: value}, None when it is no YAML mapping (vaulted too)."""
    if text.lstrip().startswith(VAULT):
        return None
    try:
        data = yaml.load(text, Loader=_Loader) if text.strip() else {}  # nosec B506: the loader builds no object
    except yaml.YAMLError:
        return None
    return data if isinstance(data, dict) else ({} if data is None else None)


def _blocks(lines):
    """A vars file's lines -> [[key, first line, end]]: each top-level variable, from its line to its last value line
    (the blank and comment lines at column 0 after it left to what follows)."""
    found = [[m.group(2), i, None] for i, m in ((i, _TOP.match(line)) for i, line in enumerate(lines)) if m]
    for j, block in enumerate(found):
        end = found[j + 1][1] if j + 1 < len(found) else len(lines)
        while end > block[1] + 1 and (not lines[end - 1].strip() or lines[end - 1].startswith("#")
                                      or lines[end - 1].strip() in ("---", "...")):
            end -= 1
        block[2] = end
    return found


def _dumped(key, value):
    """key: value as import_cluster writes it (its dumper, its order of a dict's keys) -> [lines]."""
    key = _text(key)
    return yaml.dump({key: value}, Dumper=files.Dumper, default_flow_style=False,
                     sort_keys=key not in files.KEEP_ORDER).rstrip("\n").split("\n")


def _rank(key):
    """Where import_cluster writes key: its block's rank in BLOCKS, then its rank in the block."""
    title = files.block_title(key)
    titles = [t for t, dummy in files.BLOCKS]
    order = dict(files.BLOCKS).get(title, [])
    return (titles.index(title) if title in titles else len(titles),
            (order.index(key), "") if key in order else (len(order), key))


def _place(lines, key):
    """Where a new key goes in a file import_cluster wrote: in its block (its comment line, "# Logging
    (logback.xml)"), before the first variable that comes after it there; no such block: a new one, before the
    first block that comes after it -> (the line index, the lines to insert before the key's own)."""
    title = "# " + files.block_title(key)
    tops = [(i, m.group(2)) for i, m in ((i, _TOP.match(line)) for i, line in enumerate(lines)) if m]
    if title in lines:
        start = lines.index(title)
        end = next((i for i in range(start + 1, len(lines)) if not lines[i].strip()), len(lines))
        after = [i for i, k in tops if start < i < end and _rank(k) > _rank(key)]
        return (after[0] if after else end), []
    later = [i for i, line in enumerate(lines) if line.startswith("# ") and i + 1 < len(lines)
             and _TOP.match(lines[i + 1]) and _rank(_TOP.match(lines[i + 1]).group(2))[0] > _rank(key)[0]]
    if later:
        return later[0], [title]
    while lines and not lines[-1].strip():
        lines.pop()  # (edited's own list: the blank lines at the end, before the new block)
    return len(lines), ["", title]


def edited(text, key, value):
    """A vars file's text with key set to value (ABSENT: taken out), its other lines as they are -> the text, or why
    it cannot be edited so (text starting "cannot"). In a file import_cluster wrote, a new key where it writes it
    (its block), so that the next import finds it as it would write it."""
    lines = text.split("\n") if text else []
    blocks = [b for b in _blocks(lines) if b[0] == key]
    if len(blocks) > 1:
        return "cannot: %s is there %d times" % (key, len(blocks))
    if value is ABSENT:
        if not blocks:
            return "cannot: %s is not a top-level line of it" % key
        start = blocks[0][1]
        lines[start:blocks[0][2]] = []
        # (in import_cluster's file, a block left with no variable: its title out too, as the import writes it)
        title = start - 1
        if files.written_for(text) is not None and title >= 0 and lines[title].startswith("# ") and \
                files.written_for(lines[title]) is None and \
                (start >= len(lines) or not lines[start].strip()) and not _TOP.match(lines[title]):
            del lines[title]
            if title < len(lines) and not lines[title].strip():  # (and one blank line beside it)
                del lines[title]
            elif title and not lines[title - 1].strip():
                del lines[title - 1]
        return "\n".join(lines)
    new = _dumped(key, value)
    if blocks:
        lines[blocks[0][1]:blocks[0][2]] = new
    elif files.written_for(text) is not None:
        at, head = _place(lines, key)
        extra = [""] if head and head[0] != "" else []  # (a new block before another: a blank line between)
        lines[at:at] = head + new + extra
        if not lines[-1] == "":
            lines.append("")
    else:
        while lines and not lines[-1].strip():
            lines.pop()
        end = [lines.pop()] if lines and lines[-1].rstrip() == "..." else []  # (the document's end, kept last)
        lines += new + end + [""]
    return "\n".join(lines)


def _refusal(path, full, root):
    """Why drift_fix does not write the file full (path in the inventory dir root): a link (it would write
    elsewhere), a file or dir this user cannot write -> text, "" when it can."""
    real = os.path.realpath(full)
    if real != os.path.join(os.path.realpath(root), os.path.normpath(path)):
        return "%s: a symbolic link (to %s): edit that file by hand" % (path, real)
    if os.path.exists(full):  # (its dir too: a file is written through a new file there, then renamed)
        if not os.access(full, os.W_OK):
            return "%s: not writable by this user" % path
        return "" if os.access(os.path.dirname(full), os.W_OK | os.X_OK) else "%s: its dir is not writable by this" \
            " user" % path
    parent = os.path.dirname(full)
    if not os.path.isdir(parent):
        return "%s: a new file, its dir %s/ is not there: make it (mkdir -p), then run drift_fix again" % (
            path, os.path.relpath(parent, root))
    return "" if os.access(parent, os.W_OK | os.X_OK) else "%s: its dir is not writable by this user" % path


def apply(edits, root):
    """edits: plan's (in their order); root: the inventory dir -> ([{path, before (None: a new file), after,
    checksum (the sha1 of the file read, None: none), gone (to remove: import_cluster's, no variable left)}], [why a
    file cannot be edited]). A value a file has already
    is left as it is (its line and comment too); each edit must change that variable and nothing else."""
    texts, sums, order, refused = {}, {}, [], []
    for edit in edits:
        path = edit["path"]
        if path not in texts:
            texts[path], sums[path] = None, None
            order.append(path)
            if not os.path.lexists(os.path.join(root, path)):
                continue  # (a new file)
            try:
                with open(os.path.join(root, path), "rb") as f:
                    data = f.read()
                if data.startswith(b"\xef\xbb\xbf") or b"\r\n" in data:
                    refused.append("%s: a byte order mark (BOM) or CRLF line ends: save it without, with LF ends"
                                   % path)
                    continue
                texts[path], sums[path] = data.decode("utf-8"), hashlib.sha1(data).hexdigest()  # nosec B324
            except (IOError, OSError, UnicodeDecodeError) as e:
                refused.append("%s: cannot be read as UTF-8 text (%s)" % (path, getattr(e, "strerror", None) or e))
    after = dict(texts)
    for edit in edits:
        path, key = edit["path"], edit["key"]
        value = ABSENT if edit.get("remove") else edit["value"]
        text = after[path]
        if text is None and os.path.lexists(os.path.join(root, path)):
            continue  # (refused above: it cannot be read)
        before = top_keys(text or "")
        if before is None:
            refused.append("%s: not a YAML mapping drift_fix can read" % path)
            continue
        if value is not ABSENT and key in before and same(before[key], value):
            continue  # (the file has that value already: its line kept, a comment on it too)
        new = edited(text or "", key, value)
        if new.startswith("cannot: "):
            refused.append("%s: %s" % (path, new[len("cannot: "):]))
            continue
        expected = dict(before)
        if value is ABSENT:
            expected.pop(key, None)
        else:
            expected[key] = value
        read = top_keys(new)
        if read is None or set(read) != set(expected) or not all(same(read[k], expected[k]) for k in expected):
            refused.append("%s: read back after a line edit of %s, it differs beyond %s: edit it by hand"
                           % (path, key, key))
            continue
        after[path] = new
    changed = [p for p in order if after[p] != texts[p]]
    refused += [why for why in (_refusal(p, os.path.join(root, p), root) for p in changed) if why]
    if refused:
        return [], refused
    # (a file import_cluster wrote, no variable left in it: removed, as the next import would remove it)
    return [{"path": p, "before": texts[p], "after": after[p], "checksum": sums[p],
             "gone": texts[p] is not None and top_keys(after[p]) == {} and files.written_for(after[p]) is not None}
            for p in changed], []

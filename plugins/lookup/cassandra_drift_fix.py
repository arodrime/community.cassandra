# Copyright: Contributors to the community.cassandra collection
# GNU General Public License v3.0+ (see COPYING or https://www.gnu.org/licenses/gpl-3.0.txt)
from __future__ import absolute_import, division, print_function
__metaclass__ = type

DOCUMENTATION = r"""
name: cassandra_drift_fix
author: Alain Rodriguez (@arodrime)
short_description: Works out drift_fix's edits of the inventory, checked by Ansible itself
version_added: "3.0.0"
description:
  - The drift_fix playbook's own lookup, not meant for other use. Writes nothing in the inventory.
  - For each setting of drift's BETWEEN NODES that drift_fix aligns, the edits of the inventory's vars files that
    give every host of the cluster the value most nodes have.
  - The inventory dir is then read again by Ansible from a temporary copy with the edits made (its own parsers,
    vars plugins and the run's vault secrets; every inventory file of the dir, not the run's alone), and every value
    of every host compared with the dir as it is. The edits are refused unless the only values that change are the
    aligned settings, on the cluster's hosts (the run's inventory's).
options:
  _terms:
    description: drift's BETWEEN NODES items, when O(nodes) is not given.
    required: false
  cluster:
    description: The cluster's group.
    type: str
    required: true
  nodes:
    description: The cluster's nodes; their values are read from the run's hostvars and BETWEEN NODES worked out
      as drift does (the drift_fix playbook gives them).
    type: list
    elements: str
"""

RETURN = r"""
_raw:
  description:
    - "A dict: dir: the inventory dir; files: [{path (from dir), before, after, checksum, new, first, gone}] to
      write (first: the files that get a value; gone: to remove); aligned: [{name, key}]; left: [[name, why]];
      refused: [lines] (nothing to write then); stop: what stopped it (layout, content, size, file, values, read,
      error); differ: BETWEEN NODES' items; info: [{name, dc, rack}] of the nodes; git: {rc, lines} of git status
      in dir (None: no file to write)."
  type: list
  elements: dict
"""

import os
import re
import shutil
import subprocess
import tempfile

from ansible import constants as C
from ansible.errors import AnsibleError
from ansible.inventory.manager import InventoryManager
from ansible.plugins.lookup import LookupBase
from ansible.vars.manager import VariableManager

from ansible_collections.community.cassandra.plugins.plugin_utils import cassandra_drift_fix as fix
from ansible_collections.community.cassandra.plugins.plugin_utils import cassandra_output as out
from ansible_collections.community.cassandra.plugins.plugin_utils.cassandra_secrets import mask


COPY_MOST = 5000  # the files of an inventory dir drift_fix copies at most (its check of the edits)
COPY_BYTES = 64 << 20  # and their bytes


# what Ansible's read of an inventory dir leaves out: a hidden name, the vars dirs, at any depth (its IGNORED_ALWAYS)
_SKIPPED = re.compile(r"^(\..*|host_vars|group_vars|vars_plugins)$")
_INI_SECTION = re.compile(r"^\s*\[[^\]]+\]\s*$", re.M)


def _left_out(rel):
    """Whether Ansible's read of the dir leaves the file rel out (a hidden name, a vars dir, an ignored extension or
    pattern of the run's config)."""
    parts = rel.split(os.sep)
    return any(_SKIPPED.match(p) for p in parts) or parts[-1].endswith(tuple(C.INVENTORY_IGNORE_EXTS)) or any(
        re.search(p, parts[-1]) for p in C.INVENTORY_IGNORE_PATTERNS or [])


def _reads_as_inventory(path):
    """Whether a file reads as an inventory: an INI section line, or YAML naming all, hosts, children or plugin at
    its top."""
    try:
        with open(path, "rb") as f:
            text = f.read(1 << 20).decode("utf-8", "replace")
    except (IOError, OSError):
        return False
    data = fix.top_keys(text)
    return bool(_INI_SECTION.search(text)) or isinstance(data, dict) and bool(
        set(map(str, data)) & set(("all", "hosts", "children", "plugin")))


def layout_refusals(root, sources=()):
    """The inventory dir root, as drift_fix reads it again (every inventory in it, Ansible's own parsers, and the
    run's sources) -> [its files, .git left out, its links to dirs listed, not followed], or (stop, why) drift_fix
    does not: an executable file Ansible reads (it would run it, an inventory script), an inventory plugin's config (it
    would query its source again), a file Ansible's read of the dir leaves out that reads as an inventory (its
    hosts not checked), too many files to copy."""
    walked = []
    for top, dirs, names in os.walk(root):
        dirs[:] = [d for d in dirs if d != ".git"]
        links = [os.path.join(top, d) for d in dirs if os.path.islink(os.path.join(top, d))]
        walked += [os.path.join(top, n) for n in names] + links
    mine = set(os.path.realpath(s) for s in sources)
    for path in walked:
        rel = os.path.relpath(path, root)
        parts = rel.split(os.sep)
        if "group_vars" in parts or "host_vars" in parts or not os.path.isfile(path):
            continue  # (vars files: read, never run; a link to a dir: refused by linked when edited through)
        if _left_out(rel):
            if os.path.realpath(path) not in mine and _reads_as_inventory(path):
                return "content", "%s reads as an inventory that Ansible's read of the dir leaves out: drift_fix cannot check" \
                       " its hosts (move it out of the dir)" % rel
            continue
        if os.access(path, os.X_OK):
            return "content", "%s is executable: reading the dir, Ansible would run it, an inventory script (chmod -x it, or" \
                   " move it out of the dir)" % rel
        if path.endswith((".yml", ".yaml")) and "plugin" in (fix.top_keys(_text(path)) or {}):
            return "content", "%s is an inventory plugin's config: reading the dir, Ansible would query its source (move it" \
                   " out of the dir)" % rel
    size = sum(os.lstat(p).st_size for p in walked)
    if len(walked) > COPY_MOST or size > COPY_BYTES:
        return "size", "the inventory dir %s holds %d files: drift_fix copies it to check its edits, %d files and %s at" \
               " most" % (root, len(walked), COPY_MOST, out.size(COPY_BYTES))
    return walked


def _text(path):
    try:
        with open(path, "rb") as f:
            return f.read(1 << 20).decode("utf-8", "replace")
    except (IOError, OSError):
        return ""


def _first_line(error):
    """An error's first line, its secrets masked (Ansible's YAML errors quote the line they stop at)."""
    return mask(str(error).strip().split("\n", 1)[0])


def _outward_links_kept(root, mirror):
    """The copy's relative links to a place out of the dir made absolute: read where the dir's own read them."""
    for top, dirs, names in os.walk(mirror):
        for name in names + dirs:
            path = os.path.join(top, name)
            if os.path.islink(path) and not os.path.isabs(os.readlink(path)):
                real = os.path.realpath(os.path.join(root, os.path.relpath(path, mirror)))
                if not real.startswith(os.path.realpath(root) + os.sep):
                    os.remove(path)
                    os.symlink(real, path)


def linked(walked, root, written):
    """[why not]: a link in the dir to a file drift_fix writes, or to a dir that holds one (the link's readers
    would get the edit: Ansible's check of the copy reads the link's target as it is)."""
    found = []
    for path in walked:
        if not os.path.islink(path):
            continue
        real = os.path.realpath(path)
        for f in written:
            edited = os.path.realpath(os.path.join(root, f["path"]))
            if edited == real or edited.startswith(real + os.sep):
                found.append("%s: a link to %s, which drift_fix would edit: edit them by hand" % (
                    os.path.relpath(path, root), f["path"]))
    return found


def inventory_dir(sources):
    """The run's inventory sources (absolute) -> (the one dir they are in, "") or ("", why not)."""
    dirs = set()
    for source in sources or []:
        if not os.path.exists(source):
            return "", "%s: no such file or dir" % source
        dirs.add(source if os.path.isdir(source) else os.path.dirname(source))
    if len(dirs) != 1:
        return "", "%s inventory dirs: drift_fix edits one" % (len(dirs) or "no")
    return dirs.pop(), ""


def raw_vars(sources, loader):
    """-> ({host: its variables as Ansible reads them from the inventory (its files, group_vars, host_vars, vars
    plugins), raw (no template rendered)} of every host, the inventory)."""
    inventory = InventoryManager(loader=loader, sources=sources)
    manager = VariableManager(loader=loader, inventory=inventory)
    found = {}
    for host in inventory.get_hosts():
        found[host.name] = manager.get_vars(host=host, include_hostvars=False)
    return found, inventory


class LookupModule(LookupBase):
    def _files(self, root, sub, name):
        """The vars files Ansible reads for a group or host name in root/sub -> [(path from root, {its top-level
        variables}, vaulted)]; a vaulted one read with the run's vault secrets."""
        found = []
        for path in self._loader.find_vars_files(os.path.join(root, sub), name):
            with open(path, "rb") as f:
                text = f.read().decode("utf-8", "replace")
            vaulted = text.lstrip().startswith(fix.VAULT)
            data = self._loader.load_from_file(path) if vaulted else fix.top_keys(text)
            found.append((os.path.relpath(path, root), data if isinstance(data, dict) else {}, vaulted))
        return found

    def run(self, terms, variables=None, **kwargs):
        try:
            return self._run(terms, variables, **kwargs)
        except Exception as e:  # pylint: disable=broad-except  # (a stop with its screen, never a hidden failure)
            return [{"files": [], "aligned": [], "left": [], "dir": "", "stop": "error", "differ": [], "info": [],
                     "git": None,
                     "refused": ["drift_fix could not work out the fix: %s" % _first_line(e)]}]

    def _run(self, terms, variables=None, **kwargs):
        cluster = str(kwargs.get("cluster") or "")
        variables = variables or {}
        if "nodes" in kwargs:  # (the playbook: the nodes' values read here, BETWEEN NODES as drift shows it)
            from ansible_collections.community.cassandra.plugins.filter.cassandra_drift import (
                cassandra_drift_differ, cassandra_drift_values)
            values = cassandra_drift_values(variables.get("hostvars") or {}, kwargs["nodes"])
            info = [{"name": n, "dc": values[n].get("cassandra_dc", "dc1"),
                     "rack": values[n].get("cassandra_rack", "rack1")} for n in values]
            items = cassandra_drift_differ(values, info, cluster)
        else:  # (query() gives a list term as its items; a list in a list from Python)
            items, info = list(terms[0]) if len(terms) == 1 and isinstance(terms[0], list) else list(terms), []
        result = dict(self._fix(items, cluster, variables), differ=items, info=info)
        result["git"] = self._git(result["dir"]) if result["files"] else None
        return [result]

    @staticmethod
    def _git(root):
        """git status in the inventory dir (read only) -> {rc, lines: its porcelain lines}, rc None: no git."""
        try:
            done = subprocess.run(["git", "-C", root, "status", "--porcelain", "--", "."], capture_output=True,
                                  text=True, check=False, timeout=60)
        except (OSError, subprocess.SubprocessError):
            return {"rc": None, "lines": []}
        return {"rc": done.returncode, "lines": done.stdout.splitlines() if done.returncode == 0 else []}

    def _fix(self, items, cluster, variables):
        result = {"files": [], "aligned": [], "left": [], "refused": [], "stop": "", "dir": ""}
        left, aligned = [], []
        for item in items:
            why = fix.left_why(item)
            if why:
                left.append((item["name"], why))
            else:
                aligned.append(item)
        sources = list(variables.get("ansible_inventory_sources") or [])
        root, why = inventory_dir(sources)
        result.update(dir=root, left=left)
        if why and aligned:
            return dict(result, refused=["the inventory: " + why], stop="layout")
        if not aligned:
            return result
        # the cluster's hosts: the run's inventory's; Ansible's values: every inventory of the dir (another file
        # there reads the same group_vars and host_vars: its hosts must keep every value)
        try:
            hosts = sorted(h.name for h in InventoryManager(loader=self._loader, sources=sources).get_hosts(cluster))
            walked = layout_refusals(root, sources)
            if isinstance(walked, tuple):
                return dict(result, stop=walked[0], refused=[walked[1]])
            whole = [root] + [s for s in sources if os.path.isfile(s)]  # (a source the dir's read leaves out too)
            before, inventory = raw_vars(whole, self._loader)
            mine = raw_vars(sources, self._loader)[0]
            below = sorted(g.name for g in inventory.groups.values() if g.name not in ("all", "ungrouped", cluster)
                           and g.get_hosts() and set(h.name for h in g.get_hosts()) <= set(hosts))
            files = {"cluster": self._files(root, "group_vars", cluster),
                     "below": [f for g in below for f in self._files(root, "group_vars", g)],
                     "host": [f for h in hosts for f in self._files(root, "host_vars", h)]}
        except (AnsibleError, IOError, OSError) as e:
            return dict(result, stop="read", refused=["Ansible could not read the inventory dir: " + _first_line(e)])
        # (no file of the cluster's yet: group_vars/<cluster>/main.yml when that dir is there, else <cluster>.yml)
        new = "group_vars/%s/main.yml" % cluster if os.path.isdir(os.path.join(root, "group_vars", cluster)) else \
            "group_vars/%s.yml" % cluster
        # (a setting Ansible would not give every host its one value, set where drift_fix edits nothing: left to a
        # hand edit, the others worked out again; any other value that would change: nothing written)
        while True:
            planned = fix.plan(aligned, mine, files, cluster, new=new)
            written, refused = fix.apply(planned["edits"], root)
            refused += linked(walked, root, written)
            if refused:
                return dict(result, left=left + planned["left"], refused=refused, stop="file", aligned=aligned)
            problems = self._judged(root, (whole, sources), written, (before, mine), planned["targets"], hosts)
            # (any other value, or a host out of the cluster: nothing written)
            if any(key not in planned["targets"] or h not in hosts for h, key, dummy in problems):
                return dict(result, left=left + planned["left"], aligned=aligned,
                            stop="read" if any(not h and not k for h, k, dummy in problems) else "values",
                            refused=["  ".join(w for w in p if w) for p in problems])
            missed = sorted(set(key for dummy, key, dummy2 in problems))
            if not missed:
                break
            left += [(i["name"], "Ansible would still give %s another value: set where drift_fix edits nothing"
                      % ", ".join(sorted(set(h for h, k, dummy in problems if k == i["key"]))))
                     for i in aligned if i["key"] in missed]
            aligned = [i for i in aligned if i["key"] not in missed]
        setting = set(e["path"] for e in planned["edits"] if not e.get("remove"))
        for f in written:  # (first: a file that gets a value, written before the others lose theirs)
            f.update(new=f["before"] is None, first=f["path"] in setting)
        return dict(result, files=written, left=left + planned["left"], aligned=[
            {"name": i["name"], "key": i["key"]} for i in aligned if i["key"] in planned["targets"]])

    def _judged(self, root, read, written, before, targets, hosts):
        """Ansible's values with the edits made, on a copy of the inventory dir (its .git left out, its links
        as links), read twice: read, (every inventory of the dir and the run's sources, the run's sources); before:
        those two reads of the dir as it is -> [(host, variable, what)] each value that would not be as asked (changes'), in either."""
        whole, mine = before
        if not written:  # (no edit: Ansible's values as they are must be the targets already)
            return fix.changes(whole, whole, targets, hosts) + fix.changes(mine, mine, targets, hosts)
        copy = tempfile.mkdtemp(prefix="drift_fix-")
        try:
            mirror = os.path.join(copy, "inventory")
            # (a link copied as a link: where it points is read as Ansible reads it; never written, apply refuses)
            shutil.copytree(root, mirror, symlinks=True, ignore=shutil.ignore_patterns(".git"))
            _outward_links_kept(root, mirror)
            for f in written:
                path = os.path.join(mirror, f["path"])
                if f["gone"]:
                    os.remove(path)
                    continue
                if not os.path.isdir(os.path.dirname(path)):
                    os.makedirs(os.path.dirname(path))
                with open(path, "w", encoding="utf-8") as out:
                    out.write(f["after"])
            after, after_mine = (raw_vars([os.path.join(mirror, os.path.relpath(s, root)) for s in r], self._loader)[0]
                                 for r in read)
        except shutil.Error as e:  # (copytree's: [(source, copy, why)] of the files it could not copy)
            return [("", "", "could not copy %s: %s" % (e.args[0][0][0], e.args[0][0][2]))]
        except (AnsibleError, IOError, OSError) as e:
            return [("", "", "Ansible could not read the inventory with the edits: %s" % _first_line(e))]
        finally:
            shutil.rmtree(copy, ignore_errors=True)
        return sorted(set(fix.changes(whole, after, targets, hosts) + fix.changes(mine, after_mine, targets, hosts)))

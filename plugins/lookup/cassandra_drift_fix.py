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
  - The run's inventory is then read again by Ansible from a temporary copy of its dir with the edits made (its
    own parsers, vars plugins and the run's vault secrets), and every value of every host compared with the
    inventory as it is. The edits are refused unless the only values that change are the aligned settings, on the
    cluster's hosts. A dir that holds a file out of the run's inventory but the known ones (README, ansible.cfg,
    requirements.yml, .gitignore, a linter's config; another inventory would read the same vars files unchecked),
    or a file of the run's that Ansible would run or whose source it would query again, is refused.
  - Not checked, another inventory out of the dir whose group_vars or host_vars is a link into it.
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


def _left_out(rel):
    """Whether Ansible's read of the dir leaves the file rel out (a hidden name, a vars dir, an ignored extension or
    pattern of the run's config)."""
    parts = rel.split(os.sep)
    return any(_SKIPPED.match(p) for p in parts) or parts[-1].endswith(tuple(C.INVENTORY_IGNORE_EXTS)) or any(
        re.search(p, parts[-1]) for p in C.INVENTORY_IGNORE_PATTERNS or [])


# the files an inventory dir may hold that are no inventory, by name (any other file Ansible's read of the run's
# inventory does not take in stops drift_fix: it could be another inventory reading the same vars files, unchecked)
NOT_INVENTORIES = re.compile(r"^(readme|license|changelog|notes)(\.\w+)?$|\.(md|rst)$|^ansible\.cfg$|"
                             r"^requirements\.ya?ml$|^\.(git|gitignore|gitattributes|gitmodules|DS_Store|editorconfig|"
                             r"pre-commit-config\.yaml)$|^\.(yamllint|ansible-lint)(\.ya?ml)?$", re.I)


def _walk(root):
    """The files under root, .git and .cassandra_progress (the rolling runs' progress files, left by a run stopped
    half way) left out, its links to dirs followed once (a loop never), COPY_MOST + 1 at most -> [path]."""
    found, seen = [], set()
    for top, dirs, names in os.walk(root, followlinks=True):
        if len(found) > COPY_MOST:
            break
        real = os.path.realpath(top)
        if real in seen:
            dirs[:] = []
            continue
        seen.add(real)
        dirs[:] = [d for d in dirs if d not in (".git", ".cassandra_progress")]
        links = [os.path.join(top, d) for d in dirs if os.path.islink(os.path.join(top, d))]
        found += [os.path.join(top, n) for n in names] + links
    return found


def layout_refusals(root, sources=()):
    """The inventory dir root and the run's sources in it -> [its files (and links to dirs), .git left out], or
    (stop, why) drift_fix does not edit it. Ansible reads the run's sources alone to check the edits: a file the
    run reads (a source, or a file of a source dir Ansible's read keeps) must not be one Ansible would run again or
    whose source it would query again (an executable, an inventory plugin's config); any other file but the ones
    NOT_INVENTORIES names stops it (it could be another inventory reading the same group_vars and host_vars,
    unchecked); too many files to copy too."""
    walked = _walk(root)
    named = set(os.path.realpath(s) for s in sources)
    whole = os.path.realpath(root) in named
    for path in walked:
        rel = os.path.relpath(path, root)
        parts = rel.split(os.sep)
        if "group_vars" in parts or "host_vars" in parts or not os.path.isfile(path):
            continue  # (vars files: read as vars, never run)
        if os.path.realpath(path) in named or whole and not _left_out(rel):
            if os.access(path, os.X_OK):
                return "content", "%s is executable: checking the edits, Ansible would run it again (an inventory" \
                                  " script: chmod -x it, or edit by hand)" % rel
            text = _text(path)
            if path.endswith((".yml", ".yaml")) and (text.lstrip().startswith(fix.VAULT) or
                                                     "plugin" in (fix.top_keys(text) or {})):
                return "content", "%s is an inventory plugin's config, or vaulted: checking the edits, Ansible" \
                                  " would query its source again (edit by hand)" % rel
        elif not NOT_INVENTORIES.search(os.path.basename(path)):
            return "content", "%s is not in the run's inventory: drift_fix checks the run's alone, and another" \
                              " inventory would read the same group_vars and host_vars (-i the whole dir, move it" \
                              " out, or edit by hand)" % rel
    if len(walked) > COPY_MOST or sum(os.lstat(p).st_size for p in walked) > COPY_BYTES:
        return "size", "the inventory dir %s holds %d files: drift_fix copies it to check its edits, %d files and" \
                       " %s at most" % (root, len(walked), COPY_MOST, out.size(COPY_BYTES))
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
        # Ansible's values and the cluster's hosts: the run's inventory's (another inventory in the dir, which would
        # read the same vars files unchecked, stops it: layout_refusals)
        try:
            walked = layout_refusals(root, sources)
            if isinstance(walked, tuple):
                return dict(result, stop=walked[0], refused=[walked[1]])
            before, inventory = raw_vars(sources, self._loader)
            hosts = sorted(h.name for h in inventory.get_hosts(cluster))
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
            planned = fix.plan(aligned, before, files, cluster, new=new)
            written, refused = fix.apply(planned["edits"], root)
            refused += linked(walked, root, written)
            if refused:
                return dict(result, left=left + planned["left"], refused=refused, stop="file", aligned=aligned)
            problems = self._judged(root, sources, written, before, planned["targets"], hosts)
            # (any other value, or a host out of the cluster: nothing written)
            if any(key not in planned["targets"] or h not in hosts for h, key, dummy in problems):
                return dict(result, left=left + planned["left"], aligned=aligned,
                            stop=("file" if any(w.startswith("could not copy") for dummy, dummy2, w in problems)
                                  else "error" if any(not h and not k for h, k, dummy in problems) else "values"),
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

    def _judged(self, root, sources, written, before, targets, hosts):
        """Ansible's values with the edits made, from a copy of the inventory dir (its .git left out, its links as
        links, a relative one out of the dir made absolute), its read of the run's sources (before: of the dir as
        it is) -> [(host, variable, what)] each value that would not be as asked (changes')."""
        if not written:  # (no edit: Ansible's values as they are must be the targets already)
            return fix.changes(before, before, targets, hosts)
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
                with open(path, "w", encoding="utf-8") as out_file:
                    out_file.write(f["after"])
            after = raw_vars([os.path.join(mirror, os.path.relpath(s, root)) for s in sources], self._loader)[0]
        except shutil.Error as e:  # (copytree's: [(source, copy, why)] of the files it could not copy)
            return [("", "", "could not copy %s: %s" % (os.path.relpath(e.args[0][0][0], root), e.args[0][0][2]))]
        except (AnsibleError, IOError, OSError) as e:
            return [("", "", "Ansible could not read the inventory with the edits: %s" % _first_line(e))]
        finally:
            shutil.rmtree(copy, ignore_errors=True)
        return fix.changes(before, after, targets, hosts)

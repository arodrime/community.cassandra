# Copyright: Contributors to the community.cassandra collection
# GNU General Public License v3.0+ (see COPYING or https://www.gnu.org/licenses/gpl-3.0.txt)
from __future__ import absolute_import, division, print_function
__metaclass__ = type

DOCUMENTATION = r"""
name: cassandra_drift_fix
author: Contributors to the community.cassandra collection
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
    description: drift's BETWEEN NODES items (the drift_fix playbook gives them).
    required: true
  cluster:
    description: The cluster's group.
    type: str
    required: true
"""

RETURN = r"""
_raw:
  description:
    - "A dict: dir: the inventory dir; files: [{path (from dir), before, after, checksum, new, first, gone}] to
      write (first: the files that get a value; gone: to remove); aligned: [{name, key}]; left: [[name, why]];
      refused: [lines] (nothing to write then) and stop: what stopped it (layout, file, values, read)."
  type: list
  elements: dict
"""

import os
import shutil
import tempfile

from ansible.errors import AnsibleError
from ansible.inventory.manager import InventoryManager
from ansible.plugins.lookup import LookupBase
from ansible.vars.manager import VariableManager

from ansible_collections.community.cassandra.plugins.plugin_utils import cassandra_drift_fix as fix
from ansible_collections.community.cassandra.plugins.plugin_utils.cassandra_secrets import mask


COPY_MOST = 5000  # the files of an inventory dir drift_fix copies at most (its check of the edits)
COPY_BYTES = 64 << 20  # and their bytes


def layout_refusals(root):
    """The inventory dir root, as drift_fix reads it again (every inventory in it, Ansible's own parsers) -> [its
    files, .git left out], or why drift_fix does not: an executable file (Ansible would run it, as an inventory
    script), an inventory plugin's config (it would query its source again), too many files to copy. Its links
    to dirs are in the list, not followed."""
    walked = []
    for top, dirs, names in os.walk(root):
        dirs[:] = [d for d in dirs if d != ".git"]
        walked += [os.path.join(top, n) for n in names] + [os.path.join(top, d) for d in dirs
                                                              if os.path.islink(os.path.join(top, d))]
    for path in walked:
        rel = os.path.relpath(path, root)
        if rel.startswith(("group_vars", "host_vars")):  # (vars files: read, never run)
            continue
        if os.path.isfile(path) and os.access(path, os.X_OK):
            return "%s is executable: reading the dir, Ansible would run it (an inventory script)" % rel
        if path.endswith((".yml", ".yaml")) and _plugin_config(path):
            return "%s is an inventory plugin's config: reading the dir, Ansible would query its source" % rel
    size = sum(os.lstat(p).st_size for p in walked)
    if len(walked) > COPY_MOST or size > COPY_BYTES:
        return "the inventory dir %s holds %d files, %d MiB: drift_fix copies it to check its edits, %d files or" \
               " %d MiB at most" % (root, len(walked), size >> 20, COPY_MOST, COPY_BYTES >> 20)
    return walked


def _first_line(error):
    """An error's first line, its secrets masked (Ansible's YAML errors quote the line they stop at)."""
    return mask(str(error).strip().split("\n")[0])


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


def _plugin_config(path):
    """Whether a YAML file names an inventory plugin (its first line "plugin: <name>", as Ansible's own ones)."""
    try:
        with open(path, "rb") as f:
            return any(line.startswith(b"plugin:") for line in f.read(4096).splitlines())
    except (IOError, OSError):
        return False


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
            return "", "%s: no file (a host list?)" % source
        dirs.add(source if os.path.isdir(source) else os.path.dirname(source))
    if len(dirs) != 1:
        return "", "%s inventory dirs: drift_fix edits one" % (len(dirs) or "no")
    return dirs.pop(), ""


def raw_vars(sources, loader):
    """{host: its variables as Ansible reads them from the inventory (its files, group_vars, host_vars, vars
    plugins), raw (no template rendered)} of every host."""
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
            return [{"files": [], "aligned": [], "left": [], "dir": "", "stop": "read",
                     "refused": ["drift_fix could not work out the fix: %s" % _first_line(e)]}]

    def _run(self, terms, variables=None, **kwargs):
        cluster = str(kwargs.get("cluster") or "")
        # (query() gives a list term as its items; a list in a list from Python)
        items = list(terms[0]) if len(terms) == 1 and isinstance(terms[0], list) else list(terms)
        result = {"files": [], "aligned": [], "left": [], "refused": [], "stop": "", "dir": ""}
        left, aligned = [], []
        for item in items:
            why = fix.left_why(item)
            if why:
                left.append((item["name"], why))
            else:
                aligned.append(item)
        sources = list((variables or {}).get("ansible_inventory_sources") or [])
        root, why = inventory_dir(sources)
        result.update(dir=root, left=left)
        if why and aligned:
            return [dict(result, refused=["the inventory: " + why], stop="layout")]
        if not aligned:
            return [result]
        # the cluster's hosts: the run's inventory's; Ansible's values: every inventory of the dir (another file
        # there reads the same group_vars and host_vars: its hosts must keep every value)
        try:
            hosts = sorted(h.name for h in InventoryManager(loader=self._loader, sources=sources).get_hosts(cluster))
            walked = layout_refusals(root)
            if isinstance(walked, str):
                return [dict(result, stop="layout", refused=[walked])]
            before, inventory = raw_vars([root], self._loader)
            mine = raw_vars(sources, self._loader)[0]
            below = sorted(g.name for g in inventory.groups.values() if g.name not in ("all", "ungrouped", cluster)
                           and g.get_hosts() and set(h.name for h in g.get_hosts()) <= set(hosts))
            files = {"cluster": self._files(root, "group_vars", cluster),
                     "below": [f for g in below for f in self._files(root, "group_vars", g)],
                     "host": [f for h in hosts for f in self._files(root, "host_vars", h)]}
        except (AnsibleError, IOError, OSError) as e:
            return [dict(result, stop="read", refused=["Ansible could not read the inventory dir: %s" % _first_line(e)])]
        # (a setting Ansible would not give every host its one value, set where drift_fix edits nothing: left to a
        # hand edit, the others worked out again; any other value that would change: nothing written)
        while True:
            planned = fix.plan(aligned, mine, files, cluster)
            written, refused = fix.apply(planned["edits"], root)
            refused += linked(walked, root, written)
            if refused:
                return [dict(result, left=left + planned["left"], refused=refused, stop="file", aligned=aligned)]
            problems = self._judged(root, sources, written, (before, mine), planned["targets"], hosts)
            if any(key not in planned["targets"] for dummy, key, dummy2 in problems):
                return [dict(result, left=left + planned["left"], aligned=aligned,
                             stop="read" if any(not h and not k for h, k, dummy in problems) else "values",
                             refused=["  ".join(w for w in p if w) for p in problems])]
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
        return [dict(result, files=written, left=left + planned["left"], aligned=[
            {"name": i["name"], "key": i["key"]} for i in aligned if i["key"] in planned["targets"]])]

    def _judged(self, root, sources, written, before, targets, hosts):
        """Ansible's values with the edits made, on a copy of the inventory dir (its .git left out, its links
        as links), read twice: every inventory of the dir, and the run's own sources; before: those two reads of the
        dir as it is -> [(host, variable, what)] each value that would not be as asked (changes'), in either."""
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
            after = raw_vars([mirror], self._loader)[0]
            after_mine = raw_vars([os.path.join(mirror, os.path.relpath(s, root)) for s in sources], self._loader)[0]
        except shutil.Error as e:  # (copytree's: [(source, copy, why)] of the files it could not copy)
            return [("", "", "could not copy %s: %s" % (e.args[0][0][0], e.args[0][0][2]))]
        except (AnsibleError, IOError, OSError) as e:
            return [("", "", "Ansible could not read the inventory with the edits: %s" % _first_line(e))]
        finally:
            shutil.rmtree(copy, ignore_errors=True)
        return sorted(set(fix.changes(whole, after, targets, hosts) + fix.changes(mine, after_mine, targets, hosts)))

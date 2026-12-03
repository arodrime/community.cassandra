# Copyright: Contributors to the community.cassandra collection
# GNU General Public License v3.0+ (see COPYING or https://www.gnu.org/licenses/gpl-3.0.txt)
"""The installed packages of a few names, read with one command (rpm -q, dpkg-query -W) instead of
package_facts: package_facts puts every package of the node in its facts, which Ansible copies again for each
task (seconds per task with a real server's packages). cassandra_package_query: the command (argv) for the
names; cassandra_installed_packages: its output as package_facts gives these names (name -> its installed versions).
And what a source does not give (a package file, dsbulk, the exporter's jar, a Java tarball, a release), noted by
apply_config's compare (_cassandra_source_missing) and said by cassandra_source_missing_stop."""

from __future__ import absolute_import, division, print_function
__metaclass__ = type

import re

from ansible.errors import AnsibleFilterError

from ansible_collections.community.cassandra.plugins.filter.cassandra_url import cassandra_url_masked
from ansible_collections.community.cassandra.plugins.plugin_utils import cassandra_output as out

# one line per installed package, the same fields for both: state, name, version, release, epoch, arch
_RPM = ["rpm", "-q", "--qf", "installed\t%{NAME}\t%{VERSION}\t%{RELEASE}\t%{EPOCH}\t%{ARCH}\n"]
_DPKG = ["dpkg-query", "-W", "-f=${db:Status-Status}\t${Package}\t${Version}\t\t\t${Architecture}\n"]
# dpkg's states of a package that is not installed (removed, its config files left); the others
# (installed, but also half-installed, unpacked, half-configured, triggers-*) count as installed, as
# package_facts counts them
_NOT_INSTALLED = ("not-installed", "config-files")
# a name not installed, as rpm -q (its output) and dpkg-query -W (its errors) say it
_RPM_ABSENT = re.compile(r"package \S+ is not installed$")
_DPKG_ABSENT = re.compile(r"dpkg-query: no packages found matching ")
# a warning rpm or dpkg-query prints with an answer all the same
_WARNING = re.compile(r"(dpkg-query: )?warning: ", re.I)


def cassandra_package_query(names, os_family):
    """names (a name or a list, lists flattened; empty ones dropped), the node's os_family -> the argv that
    reads them, e.g. (["cassandra"], "RedHat") -> ["rpm", "-q", "--qf", "...", "cassandra"]. A name
    with a version (java-17-openjdk-headless-17.0.9) reads that package as rpm -q does."""
    flat = []
    for name in names if isinstance(names, (list, tuple)) else [names]:
        for n in name if isinstance(name, (list, tuple)) else [name]:
            if n and str(n) not in flat:
                flat.append(str(n))
    return (_DPKG if os_family == "Debian" else _RPM) + flat


def cassandra_installed_packages(read):
    """The registered result of cassandra_package_query's command (or its output) -> {name: [{name, version,
    release, epoch, arch}, ...]} for the names installed (Debian: name, version, arch), as package_facts gives
    them; the names not installed left out ("package x is not installed", a dpkg state of a removed package,
    "no packages found matching x"). A result skipped (not read) -> {}. Fails, as package_facts would, when the
    command failed with nothing of that, or with an error that is neither (no rpm or dpkg-query, a database
    that can't be read)."""
    if not isinstance(read, dict):
        read = {"stdout": read, "rc": 0}
    if "stdout" not in read and "rc" not in read:
        return {}
    packages = {}
    understood = 0
    for line in str(read.get("stdout") or "").splitlines():
        fields = line.split("\t")
        if len(fields) != 6 or not fields[1]:
            understood += bool(_RPM_ABSENT.match(line))
            continue
        understood += 1
        state, name, version, release, epoch, arch = fields
        if state in _NOT_INSTALLED:
            continue
        package = {"name": name, "version": version, "arch": arch}
        if release:  # rpm (a dpkg line has none)
            package.update(release=release, epoch=None if epoch == "(none)" else epoch)
        packages.setdefault(name, []).append(package)
    errors = [line for line in str(read.get("stderr") or "").splitlines() if line.strip()]
    understood += len([line for line in errors if _DPKG_ABSENT.match(line)])
    # an error that is neither a name not installed nor a warning (an rpm database error...): the answer may
    # leave out installed packages
    unexplained = [line for line in errors if not _DPKG_ABSENT.match(line) and not _WARNING.match(line)]
    if read.get("rc", 0) != 0 and (not understood or unexplained):
        raise AnsibleFilterError("the installed packages could not be read: %s"
                                 % (str(read.get("stderr") or read.get("msg") or "").strip() or "rc %s" % read.get("rc")))
    return packages


# the uri module's message on a status it was not asked for: what follows it is what the request got
_STATUS_SAID = re.compile(r"^Status code was -?[0-9]+ and not \[[^]]*\]: ")


def cassandra_package_files_missing(checked, url, tools_file=""):
    """The registered loop of the check of the package files (uri with Range bytes=0-0, failed_when false, a file
    each), cassandra_install_url, the file of cassandra-tools ("" when not to install new: cassandra_install_tools
    false, or the tools installed in another release, which tools false would leave as they are) -> [{file, url, status, said,
    tools}] for each file the source did not give (a status other than 200 or 206): its URL and what the request
    said masked (status -1: no answer), tools: true for cassandra-tools' file. Skipped: []."""
    base = str(url or "").rstrip("/")
    missing = []
    for result in (checked or {}).get("results") or []:
        if result.get("skipped") or "item" not in result:
            continue
        status = int(result.get("status", -1) or -1)
        if status in (200, 206):
            continue
        file = str(result["item"])
        said = _STATUS_SAID.sub("", str(result.get("msg") or "")).strip().rstrip(".") or "nothing said"
        missing.append({"file": file, "url": cassandra_url_masked(base + "/" + file), "status": status,
                        "said": cassandra_url_masked(said), "tools": bool(tools_file) and file == tools_file})
    return missing


def cassandra_download_missing(failed, file, url, fix):
    """A download that failed under apply_config's compare (ansible_failed_result of get_url, check mode: a HEAD
    request), what it is (e.g. "dsbulk 1.11.0"), its URL (the result's own first: the one that failed, a checksum
    URL read first), the way out (without ", then run again.") -> [the entry of _cassandra_source_missing]: its URL
    and what the request said masked; status 0 when get_url gave none (no answer, or an error of its own, e.g. a
    checksum not found)."""
    failed = failed or {}
    status = int(failed.get("status_code", 0) or 0)
    said = str(failed.get("response") or failed.get("msg") or "nothing said")
    said = re.sub(r"^HTTP Error [0-9]+: ", "", said).strip().rstrip(".")
    entry = {"file": str(file), "url": cassandra_url_masked(failed.get("url") or url), "status": status,
             "said": cassandra_url_masked(said), "fix": str(fix)}
    if status > 0 and entry["url"] != cassandra_url_masked(url):  # (its checksum's URL, read first)
        entry["answer"] = "the source answered HTTP %d for its checksum:" % status
    return [entry]


def _answer(entry):
    if entry.get("answer"):
        return entry["answer"]
    if entry.get("status", 0) > 0:
        return "the source answered HTTP %d for it:" % entry["status"]
    if entry.get("status") == -1:  # (uri: no answer)
        return "no answer from the source for it (%s):" % entry["said"]
    return "the check of it failed (%s):" % entry["said"]


def cassandra_source_missing_stop(nodes, hostvars, unchanged=False):
    """The nodes, their hostvars (_cassandra_source_missing: what the source does not give, noted by apply_config's
    compare: cassandra_package_files_missing's, cassandra_download_missing's, or {file, answer, fix}) -> the lines
    that say it, a fact each: what and the nodes, the answer, its URL; then (unchanged) that their packages were not
    changed; the WAY OUT last (a package file's, else the entry's fix, {nodes} in it the nodes of its line; several:
    one a line); an answer with no URL said once for the lines that follow with the same one. None missing: []. e.g.
    ["cassandra-tools-5.0.2-1.noarch.rpm to install on node1..node9", "the source answered HTTP 404 for it:",
     "  https://repo.example.com/cassandra/cassandra-tools-5.0.2-1.noarch.rpm",
     "WAY OUT  put that file there, or set cassandra_install_tools: false in the inventory to leave the tools out,"
     " then run again."]"""
    found, order = {}, []
    for node in nodes or []:
        for entry in (hostvars.get(node) or {}).get("_cassandra_source_missing") or []:
            key = (entry["file"], entry.get("url", ""), _answer(entry), bool(entry.get("tools")),
                   entry.get("status") == 404, entry.get("fix"))
            if key not in found:
                order.append(key)
            found.setdefault(key, []).append(str(node))
    if not order:
        return []
    lines, said = [], None
    for key in order:
        file, url, answer = key[:3]
        lines.append("%s to install on %s" % (file, out.nodes(found[key])))
        # (an answer with no URL under it said once for the lines that follow with the same one)
        lines += ([answer] if url or answer != said else []) + (["  " + url] if url else [])
        said = None if url else answer
    if unchanged:
        lines.append("%s Cassandra packages were not changed." % ("Its" if len(set(nodes or [])) == 1 else "Their"))
    others = []
    for key in order:  # ({nodes} in a fix: the nodes of its line)
        fix = key[5] if key[5] is None else key[5].replace("{nodes}", out.nodes(found[key]))
        if fix is not None and fix not in others:
            others.append(fix)
    fixes = []
    # the package files' (no fix of their own): named when other things are missing too
    files = [k for k in order if k[5] is None]
    if files:
        names = sorted(set(k[0] for k in files))
        some = ("that file" if len(names) == 1 else "those files") if not others else (
            names[0] if len(names) == 1 else "those package files")
        put = ("put %s there" % some) if all(k[4] for k in files) else (
            "make the source give %s (cassandra_install_url, cassandra_install_username and cassandra_install_password)"
            % some)
        # (the tools left out get the run through only when their file is the one missing)
        tools = ", or set cassandra_install_tools: false in the inventory to leave the tools out" if all(
            k[3] for k in files) else ""
        fixes.append(put + tools)
    fixes += others
    if len(fixes) == 1:
        return lines + ["WAY OUT  %s, then run again." % fixes[0]]
    # (several: one fix a line)
    return lines + ["WAY OUT  each of these, then run again:"] + ["  " + fix for fix in fixes]


class FilterModule(object):
    def filters(self):
        return {"cassandra_package_query": cassandra_package_query,
                "cassandra_installed_packages": cassandra_installed_packages,
                "cassandra_package_files_missing": cassandra_package_files_missing,
                "cassandra_download_missing": cassandra_download_missing,
                "cassandra_source_missing_stop": cassandra_source_missing_stop}

from __future__ import (absolute_import, division, print_function)
__metaclass__ = type

# The installed packages of a few names, read with rpm -q or dpkg-query -W (not package_facts, which puts every
# package of the node in its facts, copied again for each task): given as package_facts gives them.

import shutil
import subprocess

import pytest

from ansible.errors import AnsibleFilterError

from ansible_collections.community.cassandra.plugins.filter.cassandra_packages import (
    cassandra_package_query, cassandra_installed_packages, cassandra_package_files_missing,
    cassandra_source_missing_stop, cassandra_download_missing)


def test_the_command_reads_the_names_given():
    rpm = cassandra_package_query(["cassandra", ["cassandra-tools", ""], "cassandra"], "RedHat")
    assert rpm[:3] == ["rpm", "-q", "--qf"] and rpm[4:] == ["cassandra", "cassandra-tools"]
    deb = cassandra_package_query("libjemalloc2", "Debian")
    assert deb[:2] == ["dpkg-query", "-W"] and deb[3:] == ["libjemalloc2"]


def test_rpm_as_package_facts_gives_them():
    out = ("installed\tcassandra\t5.0.9\t1\t(none)\tnoarch\n"
           "package jemalloc is not installed\n"
           "installed\tkernel-core\t5.14.0\t503.el9\t(none)\tx86_64\n"
           "installed\tkernel-core\t5.14.0\t570.el9\t(none)\tx86_64\n"
           "installed\tjava-17-openjdk-headless\t17.0.13.0.11\t4.el9\t1\tx86_64\n")
    assert cassandra_installed_packages({"rc": 1, "stdout": out, "stderr": ""}) == {
        "cassandra": [{"name": "cassandra", "version": "5.0.9", "release": "1", "epoch": None, "arch": "noarch"}],
        "kernel-core": [{"name": "kernel-core", "version": "5.14.0", "release": "503.el9", "epoch": None, "arch": "x86_64"},
                        {"name": "kernel-core", "version": "5.14.0", "release": "570.el9", "epoch": None, "arch": "x86_64"}],
        "java-17-openjdk-headless": [{"name": "java-17-openjdk-headless", "version": "17.0.13.0.11", "release": "4.el9",
                                      "epoch": "1", "arch": "x86_64"}]}


def test_dpkg_the_installed_ones_only():
    out = ("installed\tcassandra\t5.0.9\t\t\tall\n"
           "config-files\tjemalloc\t3.6.0-11\t\t\tamd64\n"  # removed, its config files left: not installed
           "half-configured\tlibjemalloc2\t5.3.0-2\t\t\tamd64\n")
    err = "dpkg-query: no packages found matching python3.11\n"
    assert cassandra_installed_packages({"rc": 1, "stdout": out, "stderr": err}) == {
        "cassandra": [{"name": "cassandra", "version": "5.0.9", "arch": "all"}],
        "libjemalloc2": [{"name": "libjemalloc2", "version": "5.3.0-2", "arch": "amd64"}]}
    assert cassandra_installed_packages({"rc": 1, "stdout": "", "stderr": err}) == {}  # none installed


def test_not_read():
    assert cassandra_installed_packages({"skipped": True, "changed": False}) == {}
    assert cassandra_installed_packages({}) == {}
    assert cassandra_installed_packages("installed\ttar\t1.34\t\t\tamd64") == {
        "tar": [{"name": "tar", "version": "1.34", "arch": "amd64"}]}
    for failed in ({"rc": 2, "stdout": "", "stderr": "", "msg": "[Errno 2] No such file or directory: b'rpm'"},
                   {"rc": 1, "stdout": "", "stderr": "error: cannot open Packages database in /var/lib/rpm"}):
        with pytest.raises(AnsibleFilterError, match="the installed packages could not be read: .*(rpm|database)"):
            cassandra_installed_packages(failed)


def test_an_error_beside_a_package_not_installed_fails():
    # rc 1 for the absent name, but also an rpm database error: some installed ones may be missing from stdout
    read = {"rc": 1, "stdout": "package cassandra-tools is not installed\n",
            "stderr": "error: rpmdbNextIterator: skipping h#     412 blob size(4280): BAD, 8 + 16 * il(70) + dl(3168)\n"}
    with pytest.raises(AnsibleFilterError, match="could not be read: error: rpmdbNextIterator"):
        cassandra_installed_packages(read)
    # a warning beside it: an answer all the same
    read = {"rc": 1, "stdout": "installed\tcassandra\t5.0.6\t1\t(none)\tnoarch\npackage cassandra-tools is not installed\n",
            "stderr": "warning: Found bdb_ro Packages database while attempting sqlite backend: using bdb_ro backend.\n"}
    assert list(cassandra_installed_packages(read)) == ["cassandra"]
    read = {"rc": 1, "stdout": "", "stderr": "dpkg-query: no packages found matching cassandra-tools\n"}
    assert cassandra_installed_packages(read) == {}


@pytest.mark.skipif(not shutil.which("dpkg-query"), reason="no dpkg-query here")
def test_the_real_dpkg_query():
    argv = cassandra_package_query(["dpkg", "zzfake-not-a-package"], "Debian")
    done = subprocess.run(argv, stdout=subprocess.PIPE, stderr=subprocess.PIPE, universal_newlines=True, check=False)
    found = cassandra_installed_packages({"rc": done.returncode, "stdout": done.stdout, "stderr": done.stderr})
    assert list(found) == ["dpkg"] and found["dpkg"][0]["version"]


def test_the_reads_run_in_english():
    # a name not installed is known by rpm's and dpkg-query's English words: the tasks run them with LC_ALL=C;
    # translated, nothing is understood and the read fails rather than taking every name for missing
    with pytest.raises(AnsibleFilterError):
        cassandra_installed_packages({"rc": 1, "stdout": "le paquet chrony n'est pas installé", "stderr": ""})


# --- cassandra_install_method packages: a file the source does not give (seen on 9 nodes: drift died on the raw
# 404 of cassandra-tools' file, no report) -------------------------------------------------------------------------

URL = "https://repo.example.com/cassandra/"
TOOLS = "cassandra-tools-5.0.2-1.noarch.rpm"


def _checked(*results):
    return {"results": [dict(r, item=r["item"]) for r in results]}


def test_the_files_the_source_does_not_give():
    checked = _checked({"item": "cassandra-5.0.2-1.noarch.rpm", "status": 206},
                       {"item": TOOLS, "status": 404, "msg": "Status code was 404 and not [200, 206]: HTTP Error 404"},
                       {"item": "other-5.0.2-1.noarch.rpm", "status": 200},
                       {"item": "x.rpm", "skipped": True})
    assert cassandra_package_files_missing(checked, URL, TOOLS) == [
        {"file": TOOLS, "url": "https://repo.example.com/cassandra/" + TOOLS, "status": 404,
         "said": "HTTP Error 404", "tools": True}]
    # skipped as a whole (nothing to install), or every file there
    assert cassandra_package_files_missing({"skipped": True}, URL) == []
    assert cassandra_package_files_missing(_checked({"item": TOOLS, "status": 200}), URL, TOOLS) == []


def test_no_answer_and_a_login_in_the_url_are_said_masked():
    said = "Status code was -1 and not [200, 206]: Request failed: <urlopen error [Errno 111] Connection refused>"
    missing = cassandra_package_files_missing(
        _checked({"item": "cassandra-5.0.2-1.noarch.rpm", "status": -1, "msg": said}),
        "https://u:s3cret@repo.example.com/c?sig=abc", "")
    assert missing == [{"file": "cassandra-5.0.2-1.noarch.rpm", "url": "https://****@repo.example.com/c?****",
                        "status": -1, "said": "Request failed: <urlopen error [Errno 111] Connection refused>",
                        "tools": False}]
    assert "s3cret" not in str(missing) and "sig=abc" not in str(missing)


def _hostvars(nodes, *entries):
    return dict((n, {"_cassandra_source_missing": list(entries)}) for n in nodes)


def _missing(file=TOOLS, status=404, tools=True, said="HTTP Error 404"):
    return {"file": file, "url": "https://repo.example.com/cassandra/" + file, "status": status, "said": said,
            "tools": tools}


def test_the_stop_names_the_nodes_the_file_the_answer_and_the_way_out():
    nodes = ["node%d.example.com" % i for i in range(1, 10)]
    assert cassandra_source_missing_stop(nodes, _hostvars(nodes, _missing())) == [
        "%s to install on 9 nodes: node1.example.com..node9.example.com" % TOOLS,
        "the source answered HTTP 404 for it:",
        "  https://repo.example.com/cassandra/" + TOOLS,
        "WAY OUT  put that file there, or set cassandra_install_tools: false in the inventory to leave the tools out,"
        " then run again."]
    # none missing: no line
    assert cassandra_source_missing_stop(nodes, dict((n, {}) for n in nodes)) == []
    assert cassandra_source_missing_stop(nodes, _hostvars(nodes)) == []


def test_the_stop_of_one_node_says_its_packages_were_not_changed():
    hostvars = _hostvars(["node1.example.com"], _missing(file="cassandra-5.0.2-1.noarch.rpm", tools=False))
    assert cassandra_source_missing_stop(["node1.example.com"], hostvars, unchanged=True) == [
        "cassandra-5.0.2-1.noarch.rpm to install on node1.example.com",
        "the source answered HTTP 404 for it:",
        "  https://repo.example.com/cassandra/cassandra-5.0.2-1.noarch.rpm",
        "Its Cassandra packages were not changed.",
        "WAY OUT  put that file there, then run again."]


def test_another_answer_than_404_points_at_the_url_and_its_credentials():
    hostvars = dict(_hostvars(["db1"], _missing(), _missing(file="cassandra-5.0.2-1.noarch.rpm", tools=False)),
                    db2=_hostvars(["db2"], _missing(status=-1, said="timed out"))["db2"])
    lines = cassandra_source_missing_stop(["db1", "db2"], hostvars, unchanged=True)
    assert lines == [
        "%s to install on db1" % TOOLS, "the source answered HTTP 404 for it:",
        "  https://repo.example.com/cassandra/" + TOOLS,
        "cassandra-5.0.2-1.noarch.rpm to install on db1", "the source answered HTTP 404 for it:",
        "  https://repo.example.com/cassandra/cassandra-5.0.2-1.noarch.rpm",
        "%s to install on db2" % TOOLS, "no answer from the source for it (timed out):",
        "  https://repo.example.com/cassandra/" + TOOLS,
        "Their Cassandra packages were not changed.",
        "WAY OUT  make the source give those files (cassandra_install_url, cassandra_install_username and"
        " cassandra_install_password), then run again."]
    # (audit: the tools left out do not get the run through while another file is missing too)


# --- the same record for the other downloads apply_config's compare checks (dsbulk, the exporter's jar, a Java
# tarball: get_url's HEAD under check mode) and a release the repository lacks: every node failed there, drift
# ended with no report ----------------------------------------------------------------------------------------------

DSBULK_FIX = "check cassandra_dsbulk_url and cassandra_dsbulk_checksum (or set cassandra_dsbulk_install to false)"


def test_a_failed_download_is_noted_its_url_and_words_masked():
    failed = {"failed": True, "msg": "Request failed", "status_code": 404, "response": "HTTP Error 404: Not Found"}
    assert cassandra_download_missing(failed, "dsbulk 1.11.0", "https://u:s3cret@repo.example.com/d.tar.gz?sig=x",
                                      DSBULK_FIX) == [
        {"file": "dsbulk 1.11.0", "url": "https://****@repo.example.com/d.tar.gz?****", "status": 404,
         "said": "Not Found", "fix": DSBULK_FIX}]
    # no status (get_url: no answer, or an error of its own): its words, masked
    said = cassandra_download_missing({"msg": "Unable to find a checksum for file 'd.tar.gz' in"
                                              " 'https://u:s3cret@repo.example.com/SUMS'."}, "dsbulk 1.11.0",
                                      "https://repo.example.com/d.tar.gz", DSBULK_FIX)[0]
    assert said["status"] == 0 and said["said"] == (
        "Unable to find a checksum for file 'd.tar.gz' in 'https://****@repo.example.com/SUMS'")
    assert cassandra_download_missing(None, "x", "", "f")[0]["said"] == "nothing said"
    # (a checksum given as a URL is read first: its URL is the one that failed, said as such)
    sums = cassandra_download_missing({"status_code": 404, "url": "https://u:********@repo.example.com/SUMS?x=1"},
                                      "dsbulk 1.11.0", "https://repo.example.com/d.tar.gz", DSBULK_FIX)[0]
    assert sums["url"] == "https://****@repo.example.com/SUMS?****"
    assert cassandra_source_missing_stop(["db1"], {"db1": {"_cassandra_source_missing": [sums]}})[:3] == [
        "dsbulk 1.11.0 to install on db1", "the source answered HTTP 404 for its checksum:",
        "  https://****@repo.example.com/SUMS?****"]
    # its own URL, the login masked by get_url: the answer for it
    own = cassandra_download_missing({"status_code": 404, "url": "https://u:********@repo.example.com/d.tar.gz"},
                                     "dsbulk 1.11.0", "https://u:pw@repo.example.com/d.tar.gz", DSBULK_FIX)[0]
    assert "answer" not in own and own["url"] == "https://****@repo.example.com/d.tar.gz"


def test_each_thing_missing_says_its_own_way_out_in_one_line():
    nodes = ["node1.example.com", "node2.example.com", "node3.example.com"]
    dsbulk = cassandra_download_missing({"status_code": 404}, "dsbulk 1.11.0",
                                        "https://repo.example.com/dsbulk-1.11.0.tar.gz", DSBULK_FIX)[0]
    jar = cassandra_download_missing({"msg": "Request failed: <urlopen error timed out>"}, "jmx.jar",
                                     "https://repo.example.com/jmx.jar", "put the jar there")[0]
    release = {"file": "Cassandra 5.0.9", "answer": "dnf did not list it: nothing listed.",
               "fix": "add that release to the repository"}
    hostvars = dict((n, {"_cassandra_source_missing": [dsbulk, _missing(), release]}) for n in nodes)
    hostvars["node3.example.com"]["_cassandra_source_missing"].append(jar)
    assert cassandra_source_missing_stop(nodes, hostvars) == [
        "dsbulk 1.11.0 to install on node1.example.com..node3.example.com",
        "the source answered HTTP 404 for it:",
        "  https://repo.example.com/dsbulk-1.11.0.tar.gz",
        "%s to install on node1.example.com..node3.example.com" % TOOLS,
        "the source answered HTTP 404 for it:",
        "  https://repo.example.com/cassandra/" + TOOLS,
        "Cassandra 5.0.9 to install on node1.example.com..node3.example.com",
        "dnf did not list it: nothing listed.",
        "jmx.jar to install on node3.example.com",
        "the check of it failed (Request failed: <urlopen error timed out>):",
        "  https://repo.example.com/jmx.jar",
        "WAY OUT  each of these, then run again:",
        "  put %s there, or set cassandra_install_tools: false in the inventory to leave the tools out" % TOOLS,
        "  " + DSBULK_FIX, "  add that release to the repository", "  put the jar there"]
    # one of them alone: its way out alone, the same fix said once for every node
    hostvars = dict((n, {"_cassandra_source_missing": [dsbulk]}) for n in nodes)
    assert cassandra_source_missing_stop(nodes, hostvars)[-1] == "WAY OUT  %s, then run again." % DSBULK_FIX
    # the same fix for two answers (a 404 on one node, no answer on another): said once
    hostvars["node3.example.com"] = {"_cassandra_source_missing": [dict(dsbulk, status=0, said="timed out")]}
    lines = cassandra_source_missing_stop(nodes, hostvars)
    assert lines[3:5] == ["dsbulk 1.11.0 to install on node3.example.com", "the check of it failed (timed out):"]
    assert lines[-1] == "WAY OUT  %s, then run again." % DSBULK_FIX


def test_drift_says_a_refusal_on_nodes_otherwise_in_sync():
    # (audit B2: a Java tarball or the exporter's jar a source does not give on nodes that match: "IN SYNC ... nothing
    # to apply" then "apply_config would stop" contradicted each other)
    from ansible_collections.community.cassandra.plugins.filter.cassandra_drift import (
        cassandra_drift_sync, cassandra_drift_verdict)
    nodes = [{"name": "node%d.example.com" % i, "compared": True} for i in (1, 2, 3)]
    refused = ["the Java 17 tarball to install on node1.example.com..node3.example.com",
               "WAY OUT  check that URL, then run again."]
    lines = cassandra_drift_sync(nodes, [], "CMD", screen=True, refused=refused)
    assert lines[0] == "NOT IN SYNC  apply_config would stop before any change"
    assert not [x for x in lines if "nothing to apply" in x] and "    " + refused[0] in lines
    assert cassandra_drift_verdict(nodes, [], refused=refused) == "apply_config would stop before any change"
    assert cassandra_drift_sync(nodes, [], "CMD", screen=True)[0] == "IN SYNC"


def test_each_line_says_its_own_answer():
    # (audit: an answer said once for the lines after it left the nodes of those lines with no reason)
    release = {"answer": "dnf did not list it: nothing listed.", "fix": "add that release to the repository"}
    hostvars = {"node1": {"_cassandra_source_missing": [dict(release, file="Cassandra 5.0.2")]},
                "node2": {"_cassandra_source_missing": [dict(release, file="Cassandra 5.0.3")]}}
    assert cassandra_source_missing_stop(["node1", "node2"], hostvars) == [
        "Cassandra 5.0.2 to install on node1", "dnf did not list it: nothing listed.",
        "Cassandra 5.0.3 to install on node2", "dnf did not list it: nothing listed.",
        "WAY OUT  add that release to the repository, then run again."]

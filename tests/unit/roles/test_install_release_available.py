from __future__ import (absolute_import, division, print_function)
__metaclass__ = type

# cassandra_install, another release of an installed node (upgrade, apply_config): the release looked for in the
# repository first; missing, a stop with the package manager's words and the way out, before any change (else dnf
# or apt failed later, under --check at "Install Cassandra Packages", its reason dropped).

import subprocess

import pytest

from ansible_collections.community.cassandra.tests.unit.playbooks.test_apply_config_permissions import (
    find, load, render, with_task_vars)

TASKS = load("roles", "cassandra_install", "tasks", "release_check.yml")
LOOK = find(TASKS, "Look for the release in the repository")
MISSING = find(TASKS, "The release is not in the repository")
STOP = find(TASKS, "Stop when the release is not in the repository")
NOTE = find(TASKS, "Note the release the repository does not give")
BASE = {"_cassandra_install_upgrade": True, "_cassandra_install_check": False, "cassandra_package_version": "4.1.12", "cassandra_offline": False,
        "cassandra_install_method": "repository", "_cassandra_install_before": {"cassandra": [{"version": "4.1.11"}]},
        "ansible_facts": {"os_family": "RedHat"}, "inventory_hostname": "n1", "_cassandra_java_home": ""}


@pytest.mark.parametrize("changes, looked", [
    ({}, True),
    ({"_cassandra_install_before": {"cassandra": [{"version": "4.1.12"}]}}, False),  # installed already
    ({"_cassandra_install_before": {"cassandra": [{"version": "4.1.12-1"}]}}, False),
    ({"_cassandra_install_upgrade": False}, False),  # not the version's change: refused elsewhere
    ({"_cassandra_install_before": {}}, False),  # a new node
    ({"cassandra_offline": True}, False),
    ({"cassandra_install_method": "packages"}, False),
    # the plan, this run changing the repository: not judged on the one there now (the window reads the new one)
    ({"_cassandra_install_check": True, "_cassandra_repository_items": [{"item": "baseurl"}]}, False),
    ({"_cassandra_install_check": True, "_cassandra_repository_items": []}, True),
])
def test_the_release_is_looked_for_on_a_change_of_release(changes, looked):
    variables = dict(BASE, **changes)
    assert all(render("{{ %s }}" % w, variables) for w in LOOK["when"]) is looked
    assert LOOK["check_mode"] is False and LOOK["failed_when"] is False  # (in the plan, under --check)


def _said(**variables):
    variables = with_task_vars(STOP, with_task_vars(MISSING, dict(BASE, **variables)))
    return render(STOP["ansible.builtin.fail"]["msg"], variables).split("\n")


def test_a_missing_release_stops_with_the_package_manager_s_words():
    # one fact per line; only what is sure: the package unchanged (the window, the upgrade stopped Cassandra and may
    # have written the repository before: never "nothing was changed")
    assert _said(cassandra_install_release={"rc": 1, "stdout": "Error: No matching Packages to list",
                                            "stdout_lines": ["Error: No matching Packages to list"]}) == [
        "n1: dnf did not list Cassandra 4.1.12: Error: No matching Packages to list.",
        "Its Cassandra package was not changed.",
        "WAY OUT  set cassandra_package_version to a release it lists (dnf --showduplicates list cassandra there), or"
        " add that release to the repository, then run again."]
    assert "cassandra_install_release.rc | default(0) != 0" in MISSING["when"]
    # (cassandra.yml runs them before the install)
    names = [t.get("name") for t in load("roles", "cassandra_install", "tasks", "cassandra.yml")]
    assert names.index("Check the release is in the repository") < names.index("Install Cassandra Packages")
    assert find(load("roles", "cassandra_install", "tasks", "cassandra.yml"), "Check the release is in the repository")[
        "ansible.builtin.import_tasks"] == "release_check.yml"
    # the repository file written by this run (package_update: cassandra_repository first): said
    said = _said(cassandra_install_release={"rc": 1, "stdout_lines": []}, _cassandra_repository_items=[{"item": "baseurl"}])
    assert said[:2] == ["n1: dnf did not list Cassandra 4.1.12: nothing listed.",
                        "Its Cassandra package was not changed; its repository file was written by this run."]


def test_apply_config_s_compare_notes_a_missing_release_refused_before_any_change():
    # e2e: apply_config --check said dnf's words as a bare "fatal" per node; then a REFUSED block per node, which
    # ended drift with no report when every node lacked it: noted by the compare (_cassandra_compare), refused once
    # by apply_config with the other things a source does not give, said by drift
    plan = [p for p in load("playbooks", "apply_config.yml") if p.get("name") == "Find what each node needs"][0]
    compare = find(plan["tasks"], "Compare the repository, the packages and the firewall")
    assert compare["vars"]["_cassandra_compare"] is True
    listed = {"rc": 1, "stdout": "Error: No matching Packages to list", "stdout_lines": ["Error: No matching Packages to list"]}
    variables = with_task_vars(MISSING, dict(BASE, cassandra_install_release=listed, _cassandra_install_check=True,
                                             _cassandra_compare=True))
    assert render("{{ %s }}" % NOTE["when"], variables) and not render("{{ %s }}" % STOP["when"], variables)
    noted = render(NOTE["ansible.builtin.set_fact"]["_cassandra_source_missing"], variables)
    assert noted == [{"file": "Cassandra 4.1.12", "answer": "dnf did not list it: Error: No matching Packages to list.",
                      "fix": "set cassandra_package_version to a release it lists (dnf --showduplicates list cassandra"
                             " there), or add that release to the repository"}]
    refuse = find(plan["tasks"], "Refuse what a source does not give, and log dirs Cassandra cannot write in")
    nodes = ["n1", "n2", "n3"]
    hostvars = dict((n, {"_cassandra_source_missing": noted}) for n in nodes)
    hostvars["localhost"] = {"_cassandra_cluster_shown": "zorglub"}
    msg = render(refuse["ansible.builtin.fail"]["msg"], with_task_vars(refuse, {"ansible_play_hosts": nodes,
                                                                                "hostvars": hostvars}))
    assert msg.split("\n") == [
        "REFUSED  apply_config  zorglub  nothing was changed",
        "  Cassandra 4.1.12 to install on n1..n3",
        "  dnf did not list it: Error: No matching Packages to list.",
        "  WAY OUT  set cassandra_package_version to a release it lists (dnf",
        "    --showduplicates list cassandra there), or add that release to the",
        "    repository, then run again."]
    # (the install not compared there: the package module under check mode would fail on the missing release)
    install = find(load("roles", "cassandra_install", "tasks", "cassandra.yml"), "Install Cassandra Packages")
    runs = {"cassandra_offline": False, "_cassandra_install_check": True, "cassandra_install_method": "repository",
            "cassandra_install_available": {"rc": 0}, "_cassandra_install_upgrade": True, "_cassandra_repository_items": []}
    for release, run in (({"rc": 1}, False), ({"skipped": True}, True), ({"rc": 0}, True)):
        assert all(render("{{ %s }}" % w, dict(runs, cassandra_install_release=release)) for w in install["when"]) is run
    # any other run: the stop, the release's words on the node's line
    variables["_cassandra_compare"] = False
    assert not render("{{ %s }}" % NOTE["when"], variables) and render("{{ %s }}" % STOP["when"], variables)


def test_a_repository_dnf_cannot_read_is_not_said_missing_the_release():
    out = ("Error: Failed to download metadata for repo 'cassandra-41x': Cannot download repomd.xml: Curl error (7):"
           " Couldn't connect to server")
    said = _said(cassandra_install_release={"rc": 1, "stdout": out, "stdout_lines": [out]})
    assert said == ["n1: dnf did not list Cassandra 4.1.12 (it could not read a repository): " + out + ".",
                    "Its Cassandra package was not changed.",
                    "WAY OUT  make that repository answer on the node, then run again."]


def test_the_check_honours_the_excludes_the_install_honours():
    # (versionlock or excludepkgs on cassandra: the package module refuses the release; dnf download, with
    # cassandra_java_home, ignores them)
    def shell(**more):
        variables = with_task_vars(LOOK, dict(BASE, cassandra_repository_manage=False, cassandra_version="41x", **more))
        return " ".join(render(LOOK["ansible.builtin.shell"], variables).split())

    # (the list as the install sees it first; the exclusions lifted only to tell an excluded release apart)
    assert shell().startswith("dnf -q --showduplicates list available cassandra-4.1.12 2>&1 ||")
    assert shell(_cassandra_java_home="/opt/x/jdk") == \
        "dnf -q --showduplicates list available --disableexcludes=all cassandra-4.1.12 2>&1"


def test_dnf_reads_the_role_s_repository_alone():
    variables = dict(BASE, cassandra_repository_manage=True, cassandra_version="41x")
    shell = render(LOOK["ansible.builtin.shell"], with_task_vars(LOOK, variables))
    assert "--disablerepo='*' --enablerepo=cassandra-41x cassandra-4.1.12" in " ".join(shell.split())
    variables = dict(BASE, cassandra_repository_manage=False, cassandra_version="41x")
    shell = render(LOOK["ansible.builtin.shell"], with_task_vars(LOOK, variables))
    assert "--enablerepo" not in shell


def _listed(tmp_path, excluded, **variables):
    """The look-up's shell run against a dnf that has cassandra-4.1.12, behind an exclusion or not."""
    variables = with_task_vars(LOOK, dict(BASE, cassandra_version="41x", cassandra_repository_manage=True, **variables))
    shell = render(LOOK["ansible.builtin.shell"], variables)
    dnf = tmp_path / "dnf"
    dnf.write_text('#!/bin/sh\ncase "$*" in *--disableexcludes=all*) echo "cassandra.noarch 4.1.12-1 cassandra-41x";'
                   ' exit 0;; esac\n%s\n' % ('echo "Error: No matching Packages to list"; exit 1' if excluded else
                                             'echo "cassandra.noarch 4.1.12-1 cassandra-41x"'))
    dnf.chmod(0o755)
    return subprocess.run(["sh", "-c", shell], capture_output=True, text=True, check=False, env={"PATH": "%s:/usr/bin:/bin" % tmp_path})


def test_a_release_the_node_excludes_is_said_excluded(tmp_path):
    # (versionlock or excludepkgs: the install refuses it; "add it to the repository" would send the operator the
    # wrong way)
    run = _listed(tmp_path, excluded=True)
    assert run.returncode == 1 and run.stdout.splitlines() == [
        "Error: No matching Packages to list",
        "cassandra-4.1.12 is in the repository, excluded on this node (dnf excludepkgs or versionlock)"]
    said = _said(cassandra_install_release={"rc": 1, "stdout": run.stdout, "stdout_lines": run.stdout.splitlines()})
    assert said[2] == ("WAY OUT  lift the exclusion of cassandra on the node (excludepkgs in dnf.conf or the repository"
                       " file, or dnf versionlock delete cassandra), then run again.")
    assert _listed(tmp_path, excluded=False).returncode == 0


def test_the_plan_does_not_install_another_release_from_a_repository_this_run_rewrites():
    # e2e: the repository re-pointed together with cassandra_package_version (the old one lacks the release): the
    # plan's install, under check mode, read the repository on disk and failed ("No package cassandra-5.0.9
    # available"); apply_config looks for the release once that repository is written, before the stop
    install = find(load("roles", "cassandra_install", "tasks", "cassandra.yml"), "Install Cassandra Packages")
    base = {"cassandra_offline": False, "_cassandra_install_check": True, "cassandra_install_method": "repository",
            "cassandra_install_available": {"rc": 0}, "_cassandra_install_upgrade": True,
            "_cassandra_repository_items": [{"item": "baseurl"}]}
    for changes, runs in (({}, False), ({"_cassandra_repository_items": []}, True), ({"_cassandra_install_upgrade": False}, True),
                          ({"_cassandra_install_check": False}, True)):
        assert all(render("{{ %s }}" % w, dict(base, **changes)) for w in install["when"]) is runs, changes

from __future__ import (absolute_import, division, print_function)
__metaclass__ = type

# RHEL 8, ansible-core 2.19, the modules run by /bin/python3.12 (discovered): drift (apply_config's compare, check
# mode) died on the package module of "Install what Cassandra needs besides Java" ("Could not import the dnf python
# module using /bin/python3.12": EL 8 has the dnf bindings for its python3.6 only), there because the python3
# package (3.6) was not installed. What Cassandra needs besides Java (needs.yml): python3 but on EL 8; under check
# mode noted as packages to install, no package module run; where the dnf module does not load: noted by
# apply_config's compare (refused before any change, drift says it), else a stop with why and the way out (the
# owner: no dnf command instead of the module).

import os
import re
import subprocess

import pytest
import yaml

from ansible_collections.community.cassandra.tests.unit.helpers import LOCAL, render, run_playbook
from ansible_collections.community.cassandra.tests.unit.task_files import load_tasks

TOP = os.path.join(os.path.dirname(__file__), "..", "..", "..")
TASKS = os.path.join(TOP, "roles", "cassandra_install", "tasks")


def _needs(major):
    with open(os.path.join(TOP, "roles", "cassandra_install", "vars", "main.yml"), encoding="utf-8") as f:
        needs = yaml.safe_load(f)["_cassandra_install_needs"]
    return render(needs, ansible_facts={"distribution_major_version": major})


def test_python3_is_needed_but_on_el8():
    # (EL 8's python3 is 3.6: no module of ansible-core 2.17+ runs on it, its package can move the python3
    # alternative; cqlsh_python.yml picks the Python cqlsh runs with)
    assert _needs("8") == ["procps-ng", "shadow-utils"]
    assert _needs("9") == _needs("10") == ["procps-ng", "shadow-utils", "python3"]


def test_both_package_ways_install_them_through_needs_yml():
    for name in ("packages.yml", "packages_no_java.yml"):
        with open(os.path.join(TASKS, name), encoding="utf-8") as f:
            text = f.read()
        assert "include_tasks: needs.yml" in text and "[procps-ng, python3, shadow-utils]" not in text, name


def _run(tmp_path, check, compare=False, before=None, dnf_rc=1):
    """needs.yml on localhost, the dnf module said not to load (as on EL 8 under python3.12)."""
    variables = {"_cassandra_install_check": check, "_cassandra_install_before": before or {"procps-ng": [{}]},
                 "_cassandra_install_needs": ["procps-ng", "shadow-utils"], "_cassandra_compare": compare,
                 "_cassandra_install_python_least": "3.8",
                 "cassandra_install_dnf_module": {"rc": dnf_rc, "stdout_lines": [
                     "/usr/bin/python3.12", "/usr/libexec/platform-python", "/usr/bin/python3"]}}
    play = [{"hosts": "localhost", "gather_facts": False, "vars": variables,
             "tasks": load_tasks(os.path.join(TASKS, "needs.yml")) + [{
                 "name": "Show the notes", "ansible.builtin.debug": {
                     "msg": "{{ [_cassandra_install_items | default([]), _cassandra_source_missing | default([])]"
                            " | to_json }}"}}]}]
    (tmp_path / "play.yml").write_text(yaml.safe_dump(play))
    args = ["-i", "localhost,"] + LOCAL + [str(tmp_path / "play.yml")] + (["--check"] if check else [])
    return run_playbook(args, {"ANSIBLE_INVENTORY_UNPARSED_WARNING": "0"}, cwd=tmp_path)


@pytest.mark.playbook
def test_the_compare_notes_them_and_runs_no_package_module(tmp_path):
    rc, out = _run(tmp_path, check=True, compare=True)
    assert rc == 0, out
    install = out.split("TASK [Install what Cassandra needs besides Java] *")[-1].split("TASK")[0]
    assert "skipping" in install and "ok:" not in install and "changed:" not in install, out
    notes = out.split("Show the notes")[1]
    assert '\\"item\\": \\"package shadow-utils\\", \\"before\\": \\"absent\\", \\"after\\": \\"to install\\"' in notes, out
    assert "package procps-ng" not in notes  # (installed)
    # apply_config refuses it before any change, drift says it (the record of what it cannot get)
    assert ('\\"file\\": \\"package shadow-utils\\", \\"fix\\": \\"on {nodes}: dnf install shadow-utils\\",'
            ' \\"answer\\": \\"no Python the dnf module runs with there (with the dnf bindings, 3.8 or'
            ' later)\\"') in notes, out


@pytest.mark.playbook
@pytest.mark.parametrize("check", [False, True])
def test_any_other_run_stops_before_the_packages_with_why_and_the_way_out(tmp_path, check):
    rc, out = _run(tmp_path, check=check)
    assert rc != 0, out
    msg = [x for x in out.splitlines() if x.startswith("fatal:")][0]
    assert msg.split('"msg": "')[1].rstrip('"}').split("\\n") == [
        "localhost: to install:", "  shadow-utils",
        "no Python the dnf module runs with here (with the dnf bindings, 3.8 or later);", "  tried:",
        "  /usr/bin/python3.12", "  /usr/libexec/platform-python", "  /usr/bin/python3",
        "Its Cassandra packages were not changed.",
        "WAY OUT  install them on the node: dnf install shadow-utils, then run again."], out
    assert "Show the notes" not in out
    # (noted only under check mode; the compare's record only by the compare)
    assert re.search(r"TASK \[Note what Cassandra needs that the dnf module cannot install\] \**\nskipping", out), out
    if not check:
        assert re.search(r"TASK \[Note what Cassandra needs besides Java \(check mode\)\] \**\nskipping", out), out


@pytest.mark.playbook
def test_check_mode_where_the_dnf_module_loads_notes_them_and_goes_on(tmp_path):
    rc, out = _run(tmp_path, check=True, dnf_rc=0)
    assert rc == 0, out
    assert re.search(r"TASK \[Stop where the dnf module cannot install what Cassandra needs\] \**\nskipping", out), out
    assert "package shadow-utils" in out.split("Show the notes")[1] and "dnf module does not load" not in out


def test_the_package_module_runs_only_in_a_real_run():
    block = load_tasks(os.path.join(TASKS, "needs.yml"))[0]["block"]
    module = [t for t in block if "ansible.builtin.package" in t][0]
    assert module["when"] == "not _cassandra_install_check"
    assert not [t for t in block if "ansible.builtin.command" in t or "ansible.builtin.shell" in t]


def _probe(tmp_path, modules_python_ok):
    """install.yml's look for a Python the dnf module runs with, run by sh: the modules' Python a fake one."""
    install = load_tasks(os.path.join(TASKS, "install.yml"))
    probe = [t for t in install if t.get("name") == "Look for a Python the dnf module runs with"][0]
    fake = tmp_path / "python3.12"
    fake.write_text("#!/bin/sh\nexit %d\n" % (0 if modules_python_ok else 1))
    fake.chmod(0o755)
    variables = {"ansible_facts": {"python": {"executable": str(fake)}}, "_cassandra_install_python_least": "3.8"}
    variables["_pythons"] = render(probe["vars"]["_pythons"], **variables)
    variables["_least"] = render(probe["vars"]["_least"], **variables)
    shell = render(probe["ansible.builtin.shell"], **variables)
    return probe, subprocess.run(["sh", "-c", shell], capture_output=True, text=True, check=False)


def test_the_dnf_module_is_looked_for_as_it_looks_for_a_python(tmp_path):
    # (the modules' Python first, then platform-python and /usr/bin/python3, the oldest Python this ansible-core
    # runs: EL 9 with a python3.12 for the modules has its dnf in /usr/bin/python3 (3.9), which the module uses)
    probe, run = _probe(tmp_path, modules_python_ok=True)
    assert run.returncode == 0, run
    # (the modules' Python one of the others, e.g. platform-python under ansible-core 2.16: tried once)
    assert render(probe["vars"]["_pythons"], ansible_facts={"python": {"executable": "/usr/libexec/platform-python"}}) == [
        "/usr/libexec/platform-python", "/usr/bin/python3"]
    assert probe["check_mode"] is False and probe["failed_when"] is False
    assert probe["when"] == "ansible_facts['pkg_mgr'] | default('') == 'dnf'"  # (yum, dnf5: not this module)
    assert "sys.version_info < (3, 8)" in render(probe["ansible.builtin.shell"], _pythons=[], _least="3, 8")
    with open(os.path.join(TOP, "roles", "cassandra_install", "vars", "main.yml"), encoding="utf-8") as f:
        least = yaml.safe_load(f)["_cassandra_install_python_least"]
    for version, oldest in (("2.16.19", "3.6"), ("2.17.0", "3.7"), ("2.19.4", "3.8"), ("2.20.0", "3.9"), ("2.21.1", "3.9")):
        assert render(least, ansible_version={"full": version}) == oldest
    assert render(probe["vars"]["_least"], _cassandra_install_python_least="3.9") == "3, 9"
    # none fit (the dev box's /usr/bin/python3 has no dnf): the Pythons tried said
    if not os.path.exists("/usr/libexec/platform-python"):
        (tmp_path / "none").mkdir()
        probe, run = _probe(tmp_path / "none", modules_python_ok=False)
        assert run.returncode == 1 and run.stdout.splitlines() == [
            str(tmp_path / "none" / "python3.12"), "/usr/libexec/platform-python", "/usr/bin/python3"], run


def test_the_compare_reaches_the_package_files_and_needs_where_the_dnf_module_cannot_run():
    # (audit A1: the block of the Cassandra packages, packages.yml and packages_no_java.yml in it, still run
    # under check mode: their notes and the compare's record made)
    block = [t for t in load_tasks(os.path.join(TASKS, "cassandra.yml")) if t.get("name") == "Install Cassandra Packages"
             and "block" in t][0]
    variables = {"cassandra_offline": False, "_cassandra_install_check": True, "cassandra_install_method": "packages",
                 "_cassandra_install_upgrade": False, "cassandra_install_dnf_module": {"rc": 1},
                 "_cassandra_install_module_ok": False}
    assert all(render("{{ %s }}" % w, **variables) for w in block["when"])


def test_no_package_module_under_check_mode_where_the_dnf_module_cannot_run():
    with open(os.path.join(TOP, "roles", "cassandra_install", "vars", "main.yml"), encoding="utf-8") as f:
        ok = yaml.safe_load(f)["_cassandra_install_module_ok"]
    for check, rc, runs in ((True, 1, False), (True, 0, True), (False, 1, True)):
        assert render(ok, _cassandra_install_check=check, cassandra_install_dnf_module={"rc": rc}) is runs
    # every package module call of the role but needs.yml's (not run under check mode at all) is guarded, by
    # itself or by a block of package module calls only (a wider block would skip needs.yml and the package files'
    # check under check mode: audit A1)
    unguarded, todo = [], [(t, False) for t in load_tasks(os.path.join(TASKS, "main.yml"))]
    while todo:
        task, guarded = todo.pop(0)
        inner = task.get("block", []) + task.get("rescue", []) + task.get("always", [])
        mine = "_cassandra_install_module_ok" in yaml.safe_dump(task.get("when", ""))
        assert not mine or not inner or all("ansible.builtin.package" in t or "ansible.builtin.fail" in t
                                            for t in inner), task["name"]
        guarded = guarded or mine
        todo += [(t, guarded) for t in inner]
        if "ansible.builtin.package" in task and not guarded and task["name"] != "Install what Cassandra needs besides Java":
            unguarded.append(task["name"])
    assert unguarded == [], unguarded


def test_no_version_read_where_the_dnf_module_cannot_run():
    report = load_tasks(os.path.join(TASKS, "report.yml"))
    # report.yml under check mode: no dnf list where it does not load; the packages said to install
    dnf = [t for t in report if t.get("name") == "Look up candidate versions (check mode, RedHat)"][0]
    assert "cassandra_install_dnf_module.rc | default(0) == 0" in " ".join(dnf["when"])
    keep = [t for t in report if t.get("name") == "Keep the packages to install with no version read"][0]
    assert render(keep["ansible.builtin.set_fact"]["_cassandra_install_candidates"], _cassandra_install_new=[
        "jemalloc", "cassandra-tools"], _cassandra_install_candidates={"cassandra-tools": "5.0.9"}) == {
        "jemalloc": "to install", "cassandra-tools": "5.0.9"}


def test_the_refusal_names_each_package_once_with_its_nodes():
    # (audit: one fix per node set split a package over lines, its way out naming no package)
    from ansible_collections.community.cassandra.plugins.filter.cassandra_packages import cassandra_source_missing_stop
    rendered = {}
    with open(os.path.join(TASKS, "needs.yml"), encoding="utf-8") as f:
        note = [t for t in yaml.safe_load(f)[0]["block"]
                if t["name"] == "Note what Cassandra needs that the dnf module cannot install"][0]
    for node, needed in (("node1", ["procps-ng", "shadow-utils"]), ("node2", ["shadow-utils"]), ("node3", ["shadow-utils"])):
        record = []
        for item in needed:
            record = render(note["ansible.builtin.set_fact"]["_cassandra_source_missing"], item=item,
                            _cassandra_source_missing=record, _cassandra_install_python_least="3.8")
        rendered[node] = {"_cassandra_source_missing": record}
    assert cassandra_source_missing_stop(["node1", "node2", "node3"], rendered) == [
        "package procps-ng to install on node1",
        "no Python the dnf module runs with there (with the dnf bindings, 3.8 or later)",
        "package shadow-utils to install on node1..node3",
        "no Python the dnf module runs with there (with the dnf bindings, 3.8 or later)",
        "WAY OUT  each of these, then run again:",
        "  on node1: dnf install procps-ng",
        "  on node1..node3: dnf install shadow-utils"]
    # one node, one package: its own way out
    assert cassandra_source_missing_stop(["node2"], rendered)[-1] == (
        "WAY OUT  on node2: dnf install shadow-utils, then run again.")

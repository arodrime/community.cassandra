from __future__ import (absolute_import, division, print_function)
__metaclass__ = type

# A package installed already is not installed again: no package manager
# call, which reads the metadata of every repository and fails when a mirror
# is down though nothing is to install (add_node on nodes with python3.11
# already there). A package given with its version is never skipped.

import os

import pytest

from ansible_collections.community.cassandra.tests.unit.task_files import load_tasks
from ansible_collections.community.cassandra.tests.unit.helpers import templar_for, trust_as_template

ROLES = os.path.join(os.path.dirname(__file__), "..", "..", "..", "roles")


def tasks(role, name):
    todo = load_tasks(os.path.join(ROLES, role, "tasks", name))
    while todo:
        task = todo.pop(0)
        todo = list(task.get("block", [])) + list(task.get("rescue", [])) + list(task.get("always", [])) + todo
        yield task


def task(role, file, name):
    """The task (not a block of that name)."""
    return next(t for t in tasks(role, file) if t.get("name") == name and "block" not in t)


def runs(role, file, name, **variables):
    found = task(role, file, name)
    conditions = found.get("when", [])
    conditions = conditions if isinstance(conditions, list) else [conditions]
    variables.update(dict((k, v) for k, v in (found.get("vars") or {}).items() if k not in variables))
    variables = dict((k, trust_as_template(v) if isinstance(v, str) else v) for k, v in variables.items())
    templar = templar_for(variables)
    return all(templar.template(trust_as_template("{{ %s }}" % c)) is True or
               str(templar.template(trust_as_template("{{ %s }}" % c))) == "True" for c in conditions)


INSTALL = {"cassandra_install_java": True, "_cassandra_java_home": "", "cassandra_offline": False,
           "cassandra_cqlsh_python_manage": True, "cassandra_install_jemalloc": True, "cassandra_check_mode": False,
           "ansible_check_mode": False, "_cassandra_install_check": False, "cassandra_cqlsh_python_repo_uri": "", "cassandra_install_method": "repository",
           "_cassandra_install_module_ok": True,  # (no check mode)
           "ansible_facts": {"os_family": "RedHat", "distribution": "RedHat"}, "cassandra_package_version": ""}
EL8 = {"python3.11": [{"version": "3.11.13"}], "java-11-openjdk-headless": [{"version": "11.0.25"}],
       "cassandra": [{"version": "4.1.5"}], "cassandra-tools": [{"version": "4.1.5"}], "jemalloc": [{"version": "5.2"}],
       "tar": [{}], "gzip": [{}], "procps-ng": [{}], "python3": [{}], "shadow-utils": [{}]}


@pytest.mark.parametrize("name, extra", [
    ("Install python3.11", {}),
    ("Install Java", {"cassandra_java_package": "java-11-openjdk-headless"}),
    ("Install Cassandra Packages", {"_cassandra_install_names": ["cassandra", "cassandra-tools"],
                                    "_cassandra_install_upgrade": False}),
    ("Look up jemalloc in the enabled repos (RedHat)", {}),
    ("Install jemalloc", {"cassandra_jemalloc_query": {"stdout": "jemalloc-5.2"}}),
])
def test_installed_packages_need_no_package_manager_call(name, extra):
    variables = dict(INSTALL, **extra)
    assert runs("cassandra_install", "install.yml", name, _cassandra_install_before={}, **dict(variables))
    assert not runs("cassandra_install", "install.yml", name, _cassandra_install_before=EL8, **dict(variables))


def test_a_version_given_is_never_skipped():
    variables = dict(INSTALL, _cassandra_install_names=["cassandra-4.1.6", "cassandra-tools-4.1.6"],
                     _cassandra_install_upgrade=False)
    assert runs("cassandra_install", "install.yml", "Install Cassandra Packages", _cassandra_install_before=EL8, **variables)
    variables = dict(INSTALL, cassandra_java_package="java-11-openjdk-headless-11.0.26")
    assert runs("cassandra_install", "install.yml", "Install Java", _cassandra_install_before=EL8, **variables)


def test_the_other_install_tasks():
    for role, file, name, extra in (
            ("cassandra_install", "java_tarball.yml", "Install tar", {}),
            ("cassandra_install", "dsbulk.yml", "Install tar and gzip (unarchive needs them)", {})):
        assert runs(role, file, name, _cassandra_install_before={}, **dict(INSTALL, **extra)), name
        assert not runs(role, file, name, _cassandra_install_before=EL8, **dict(INSTALL, **extra)), name
    # what Cassandra needs besides Java (needs.yml, packages.yml and packages_no_java.yml): its block, on what is
    # not installed
    needs = load_tasks(os.path.join(ROLES, "cassandra_install", "tasks", "needs.yml"))[0]
    for before, run in (({}, True), (EL8, False)):
        variables = dict(INSTALL, _cassandra_install_before=before,
                         _cassandra_install_needs=["procps-ng", "shadow-utils", "python3"])
        variables["_needed"] = templar_for(variables).template(trust_as_template(needs["vars"]["_needed"]))
        assert templar_for(variables).template(trust_as_template("{{ %s }}" % needs["when"])) is run
    linux = {"cassandra_linux_timesync": True, "cassandra_offline": False, "_cassandra_timesync_pkg": "chrony"}
    assert runs("cassandra_linux", "timesync.yml", "Install time sync package", cassandra_timesync_read=read(), **linux)
    assert not runs("cassandra_linux", "timesync.yml", "Install time sync package", cassandra_timesync_read=read("chrony"),
                    **linux)
    firewall = {"cassandra_offline": False, "firewall_packages": ["python-firewall", "firewalld"]}
    assert runs("cassandra_firewall", "firewall.yml", "Ensure firewall package is installed", cassandra_firewall_read=read(),
                **firewall)
    assert runs("cassandra_firewall", "firewall.yml", "Ensure firewall package is installed",
                cassandra_firewall_read=read("firewalld"), **firewall)  # its Python bindings missing
    assert not runs("cassandra_firewall", "firewall.yml", "Ensure firewall package is installed",
                    cassandra_firewall_read=read("firewalld", "python3-firewall"), **firewall)
    assert not runs("cassandra_firewall", "firewall.yml", "Ensure firewall package is installed",
                    cassandra_firewall_read=read("ufw"), cassandra_offline=False, firewall_packages=["ufw"])
    medusa = {"cassandra_offline": False, "_cassandra_medusa_python_pending": False,
              "_cassandra_medusa_packages": ["python3.11", "python3.11-pip"]}
    assert runs("cassandra_medusa", "main.yml", "Install them", cassandra_medusa_packages_read=read("python3.11"), **medusa)
    assert not runs("cassandra_medusa", "main.yml", "Install them",
                    cassandra_medusa_packages_read=read("python3.11", "python3.11-pip"), **medusa)


def read(*names):
    """The registered result of a read of the installed packages (cassandra_package_query on RedHat): names installed."""
    return {"rc": 0, "stdout": "\n".join("installed\t%s\t1.0\t1.el9\t(none)\tx86_64" % n for n in names)}

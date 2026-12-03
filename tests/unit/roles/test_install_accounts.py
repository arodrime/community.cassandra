from __future__ import (absolute_import, division, print_function)
__metaclass__ = type

# cassandra_user_uid / cassandra_group_gid create the user / group with that id before Java and the packages; an id
# that differs from the one there is refused (never changed); with or without them, the preflight (--check and
# apply_config's compare too) refuses a user or a group absent that nothing in the run creates (e.g. a site's group
# on fresh nodes, which used to fail the real run in cassandra_axonops). Read with getent (a directory's count).

import grp
import json
import os

import pytest
import yaml

from ansible_collections.community.cassandra.plugins.filter.cassandra_accounts import cassandra_accounts_lookups
from ansible_collections.community.cassandra.tests.unit.helpers import (LOCAL, fake_command, path_with, render_as_given,
                                                                       run_playbook, trusted)
from ansible_collections.community.cassandra.tests.unit.task_files import load_tasks

TOP = os.path.join(os.path.dirname(__file__), "..", "..", "..")
TASKS = os.path.join(TOP, "roles", "cassandra_install", "tasks")
MINE = grp.getgrgid(os.getgid()).gr_name  # a group the box has (the user module looks for it itself)

# getent as the node answers: FAKE_DB holds "<db> <key> <entry>" lines; dpkg-query says FAKE_PKG of cassandra;
# groupadd and useradd write their arguments to FAKE_LOG
GETENT = """#!/bin/sh
[ "$2" = "--" ] && set -- "$1" "$3"
awk -v db="$1" -v key="$2" '$1 == db && $2 == key { print $3; found = 1 } END { exit !found ? 2 : 0 }' "$FAKE_DB"
"""
DPKG = """#!/bin/sh
printf '%s' "$FAKE_PKG"
"""
LOGGED = """#!/bin/sh
echo "$(basename "$0") $*" >> "$FAKE_LOG"
"""

PREFLIGHT_REFUSAL = "Refuse a user or a group Cassandra cannot run with"


def _preflight_refusal():
    with open(os.path.join(TOP, "playbooks", "preflight.yml"), encoding="utf-8") as f:
        play = yaml.safe_load(f)[1]
    return [t for t in play["tasks"] if t.get("name") == PREFLIGHT_REFUSAL][0]


def _run(tmp_path, hosts, tasks, check=False, **variables):
    """tasks on hosts (each {name: (its getent lines, the package installed)}), local, the fakes first on the PATH."""
    bin_dir = tmp_path / "bin"
    fake_command(bin_dir, "getent", GETENT)
    fake_command(bin_dir, "dpkg-query", DPKG)
    for name in ("groupadd", "useradd", "groupmod", "usermod"):
        fake_command(bin_dir, name, LOGGED)
    inventory = {"all": {"hosts": {}}}
    for host, (entries, package) in hosts.items():
        (tmp_path / (host + ".db")).write_text("".join("%s\n" % e for e in entries))
        inventory["all"]["hosts"][host] = {"fake_db": str(tmp_path / (host + ".db")),
                                           "fake_pkg": "installed" if package else "",
                                           "ansible_connection": "local"}
    (tmp_path / "inventory.yml").write_text(yaml.safe_dump(inventory))
    play = [{"hosts": "all", "gather_facts": False,
             "environment": {"FAKE_DB": "{{ fake_db }}", "FAKE_PKG": "{{ fake_pkg }}", "FAKE_LOG": str(tmp_path / "log"),
                             "PATH": path_with(bin_dir)},
             "vars": dict({"cassandra_user_uid": "", "cassandra_group_gid": "", "ansible_facts": {"os_family": "Debian"},
                           "_cassandra_install_check": check}, **variables),
             "tasks": tasks + [{"name": "Show the notes", "ansible.builtin.debug": {
                 "msg": "{{ _cassandra_install_items | default([]) | to_json }}"}}]}]
    (tmp_path / "play.yml").write_text(yaml.safe_dump(play))
    rc, out = run_playbook(["-i", str(tmp_path / "inventory.yml")] + LOCAL + [str(tmp_path / "play.yml")]
                           + (["--check"] if check else []), {"ANSIBLE_INVENTORY_UNPARSED_WARNING": "0"}, cwd=tmp_path)
    log = (tmp_path / "log").read_text().splitlines() if (tmp_path / "log").exists() else []
    return rc, out, log


def _role_vars():
    with open(os.path.join(TOP, "roles", "cassandra_install", "vars", "main.yml"), encoding="utf-8") as f:
        role_vars = yaml.safe_load(f)
    return dict((k, role_vars[k]) for k in ("_cassandra_install_accounts", "_cassandra_install_service_user",
                                            "_cassandra_install_service_group"))


def _preflight(tmp_path, hosts, **variables):
    read = [{"name": "Read", "ansible.builtin.include_tasks": os.path.join(TASKS, "accounts_read.yml")}]
    return _run(tmp_path, hosts, read + [_preflight_refusal()], **dict(_role_vars(), **variables))


def _accounts(tmp_path, hosts, check=False, **variables):
    return _run(tmp_path, hosts, load_tasks(os.path.join(TASKS, "accounts.yml")), check=check,
                **dict(_role_vars(), **variables))


def _msg(out):
    line = [x for x in out.splitlines() if x.startswith("fatal:")][0]
    return json.loads(line.split(" => ", 1)[1])["msg"].split("\n")


ROOT = "passwd root root:x:0:0:root:/root:/bin/bash"
CASSANDRA = "passwd cassandra cassandra:x:999:999:Cassandra:/var/lib/cassandra:/usr/sbin/nologin"


@pytest.mark.playbook
def test_a_group_absent_that_nothing_creates_is_refused_on_every_node_at_once(tmp_path):
    # (the prod case: the group of the site absent on fresh nodes, cassandra_group_gid unset)
    hosts = dict(("node%d" % i, ([ROOT], False)) for i in (1, 2, 3))
    rc, out, log = _preflight(tmp_path, hosts, cassandra_group="sitegrp")
    assert rc != 0, out
    assert _msg(out) == [
        "REFUSED  users and groups  nothing was changed",
        "  group sitegrp (cassandra_group) is not on node1..node3",
        "  nothing in this run creates it",
        "  the Cassandra package creates the group cassandra only",
        "  WAY OUT  set cassandra_group_gid (the collection then creates it with that",
        "    gid), create group sitegrp on node1..node3, or set cassandra_group to a",
        "    group the nodes have, then run again."], out
    assert log == []


@pytest.mark.playbook
def test_the_package_user_and_group_absent_before_the_package_go_through(tmp_path):
    rc, out, log = _preflight(tmp_path, {"node1": ([ROOT], False)})
    assert rc == 0 and PREFLIGHT_REFUSAL in out, out
    assert "skipping: [node1]" in out.split(PREFLIGHT_REFUSAL)[1].split("TASK")[0], out


@pytest.mark.playbook
def test_the_package_group_absent_once_the_package_is_installed_is_refused(tmp_path):
    rc, out, log = _preflight(tmp_path, {"node1": ([ROOT, CASSANDRA], True)})
    assert rc != 0, out
    assert _msg(out)[1:4] == ["  group cassandra (cassandra_group) is not on node1", "  nothing in this run creates it",
                              "  the Cassandra package is installed there"], out


@pytest.mark.playbook
def test_a_directory_group_counts_and_the_axonops_group_is_read(tmp_path):
    # (getent answers from the directory as from /etc/group: the fake is getent itself, no file read)
    entries = [ROOT, CASSANDRA, "group sitegrp sitegrp:*:4000:", "group cassandra cassandra:x:999:"]
    rc, out, log = _preflight(tmp_path, {"node1": (entries, True)}, cassandra_group="sitegrp",
                              cassandra_axonops_enabled=True, cassandra_axonops_cassandra_group="agents")
    assert rc != 0, out
    assert _msg(out)[1:] == [
        "  group agents (cassandra_axonops_cassandra_group) is not on node1",
        "  nothing in this run creates it",
        "  the Cassandra package is installed there",
        "  WAY OUT  create group agents on node1, or set",
        "    cassandra_axonops_cassandra_group to a group the nodes have, then run",
        "    again."], out
    rc, out, log = _preflight(tmp_path, {"node1": (entries, True)}, cassandra_group="sitegrp",
                              cassandra_axonops_enabled=True)
    assert rc == 0, out


@pytest.mark.playbook
def test_an_id_other_than_the_one_there_is_refused_and_nothing_changed(tmp_path):
    entries = [ROOT, CASSANDRA, "group sitegrp sitegrp:x:4001:"]
    hosts = {"node1": (entries, True), "node2": (entries, True)}
    rc, out, log = _preflight(tmp_path, hosts, cassandra_group="sitegrp", cassandra_group_gid=4000)
    assert rc != 0, out
    assert _msg(out)[1:] == [
        "  group sitegrp (cassandra_group) has gid 4001 on node1, node2",
        "  cassandra_group_gid asks for 4000",
        "  an existing gid is never changed: files are owned by it",
        '  WAY OUT  set cassandra_group_gid to "4001" (the gid it has), or to "" (no gid',
        "    asked: each node keeps the one it has), then run again."], out
    # the role on its own: the same stop, before Java and the packages, nothing run
    rc, out, log = _accounts(tmp_path, {"node1": (entries, True)}, cassandra_group="sitegrp", cassandra_group_gid=4000)
    assert rc != 0, out
    assert _msg(out)[:3] == ["group sitegrp (cassandra_group) has gid 4001 on node1", "cassandra_group_gid asks for 4000",
                             "an existing gid is never changed: files are owned by it"], out
    assert "Its Cassandra packages were not changed." in _msg(out), out
    assert log == []


@pytest.mark.playbook
def test_a_group_absent_with_its_gid_is_created_with_it(tmp_path):
    rc, out, log = _preflight(tmp_path, {"node1": ([ROOT], False)}, cassandra_group="sitegrp", cassandra_group_gid="4000")
    assert rc == 0, out
    rc, out, log = _accounts(tmp_path, {"node1": ([ROOT], False)}, cassandra_group="sitegrp", cassandra_group_gid="4000")
    assert rc == 0, out
    assert [x for x in log if x.startswith("groupadd")] == ["groupadd -g 4000 -r sitegrp"], log
    assert not [x for x in log if x.startswith("useradd")], log
    assert '\\"item\\": \\"group sitegrp\\", \\"before\\": \\"absent\\", \\"after\\": \\"gid 4000\\"' in out, out


@pytest.mark.playbook
def test_check_mode_notes_them_and_creates_nothing(tmp_path):
    rc, out, log = _accounts(tmp_path, {"node1": ([ROOT], False)}, check=True, cassandra_group="sitegrp",
                             cassandra_group_gid="4000", cassandra_user_uid="4001")
    assert rc == 0, out
    assert log == []
    notes = out.split("Show the notes")[1]
    assert '\\"item\\": \\"group sitegrp\\", \\"before\\": \\"absent\\", \\"after\\": \\"gid 4000\\"' in notes, out
    assert ('\\"item\\": \\"user cassandra\\", \\"before\\": \\"absent\\", \\"after\\": \\"uid 4001, group sitegrp\\"'
            in notes), out


@pytest.mark.playbook
def test_a_user_absent_with_its_uid_is_created_as_the_package_would(tmp_path):
    # (its group the box has: the user module looks for it itself)
    entries = [ROOT, "group %s %s:x:%d:" % (MINE, MINE, os.getgid())]
    rc, out, log = _accounts(tmp_path, {"node1": (entries, False)}, cassandra_group=MINE, cassandra_user="cassandra-t",
                             cassandra_user_uid="4001")
    assert rc == 0, out
    useradd = [x for x in log if x.startswith("useradd")]
    assert len(useradd) == 1, log
    words = useradd[0].split()
    for flag, value in (("-u", "4001"), ("-g", MINE), ("-d", "/var/lib/cassandra"), ("-s", "/usr/sbin/nologin"),
                        ("-c", "Cassandra")):
        assert words[words.index(flag) + 1] == value, useradd
    assert "-r" in words and "-M" in words and words[-1] == "cassandra-t", useradd
    assert not [x for x in log if x.startswith("groupadd")], log


@pytest.mark.playbook
def test_an_id_another_has_is_refused(tmp_path):
    entries = [ROOT, "group 4000 others:x:4000:"]  # (getent group <gid>)
    rc, out, log = _preflight(tmp_path, {"node1": (entries, False)}, cassandra_group="sitegrp", cassandra_group_gid="4000")
    assert rc != 0, out
    assert _msg(out)[1:] == [
        "  group sitegrp (cassandra_group) is not on node1",
        "  gid 4000 (cassandra_group_gid) is already used by group others there",
        "  WAY OUT  set cassandra_group_gid to a gid free on every node, then run again."], out


def test_the_accounts_come_before_java_and_the_packages():
    with open(os.path.join(TASKS, "install.yml"), encoding="utf-8") as f:
        names = [t["name"] for t in yaml.safe_load(f)]
    assert (names.index("The user and the group Cassandra runs as")
            < names.index("Java, the package or a tarball, as the default java")
            < names.index("Cassandra's packages and jemalloc")), names
    # after the change list is reset (its items kept)
    assert names.index("Forget what an earlier run of the role found") < names.index(
        "The user and the group Cassandra runs as")
    tasks = load_tasks(os.path.join(TASKS, "accounts.yml"))
    for name in ("Create the group", "Create the user"):
        task = [t for t in tasks if t["name"] == name][0]
        assert task["when"] == "not _cassandra_install_check", name


def test_the_preflight_reads_them_on_every_node_before_any_change():
    with open(os.path.join(TOP, "playbooks", "preflight.yml"), encoding="utf-8") as f:
        play = yaml.safe_load(f)[1]
    task = _preflight_refusal()
    assert task["run_once"] is True and task["any_errors_fatal"] is True
    names = [t.get("name") for t in play["tasks"]]
    assert names.index("Read the users and groups Cassandra runs with") < names.index(PREFLIGHT_REFUSAL)


def test_the_accounts_read_are_the_ones_the_roles_use():
    def read(**variables):
        role_vars = _role_vars()
        variables = dict(role_vars, cassandra_user_uid="", cassandra_group_gid="", **variables)
        accounts = render_as_given("{{ _cassandra_install_accounts }}", trusted(variables))
        return [k for k in cassandra_accounts_lookups(accounts)]
    assert read(cassandra_user="dbsvc", cassandra_axonops_enabled=True) == [
        "passwd:dbsvc", "passwd:root", "group:cassandra"]
    assert read(cassandra_axonops_enabled=True, cassandra_axonops_cassandra_user="agent",
                cassandra_axonops_cassandra_group="agents") == [
        "passwd:cassandra", "passwd:root", "passwd:agent", "group:cassandra", "group:agents"]
    assert read(cassandra_group="dba", cassandra_medusa_enabled=True, cassandra_medusa_config_group="backup") == [
        "passwd:cassandra", "passwd:root", "group:dba", "group:backup"]
    # off: not read; the service and config ones default to cassandra_user / cassandra_group
    assert read(cassandra_axonops_cassandra_group="agents", cassandra_medusa_config_user="m") == [
        "passwd:cassandra", "passwd:root", "group:cassandra"]
    assert read(cassandra_service_group="svc", cassandra_config_group="cfg") == [
        "passwd:cassandra", "passwd:root", "group:cassandra", "group:svc", "group:cfg"]

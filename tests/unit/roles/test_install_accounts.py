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
from ansible_collections.community.cassandra.tests.unit.helpers import (
    LOCAL, fake_command, path_with, render_as_given, render_with, run_playbook, trusted)
from ansible_collections.community.cassandra.tests.unit.task_files import find_task, load_tasks

TOP = os.path.join(os.path.dirname(__file__), "..", "..", "..")
TASKS = os.path.join(TOP, "roles", "cassandra_install", "tasks")
MINE = grp.getgrgid(os.getgid()).gr_name  # a group the box has (the user module looks for it itself)

# getent as the node answers: FAKE_DB holds "<db> <key> <entry>" lines, "dir" after one from a directory (getent -s
# files leaves it out); id -G answers the "id <user> <gid,...>" lines; dpkg-query says FAKE_PKG of cassandra;
# groupadd and useradd write their arguments to FAKE_LOG
GETENT = """#!/bin/sh
files=no
[ "$1" = "-s" ] && { files=yes; shift 2; }
[ "$2" = "--" ] && set -- "$1" "$3"
awk -v db="$1" -v key="$2" -v files="$files" '$1 == db && $2 == key && !(files == "yes" && $4 == "dir") {
  print $3; found = 1 } END { exit !found ? 2 : 0 }' "$FAKE_DB"
"""
ID = """#!/bin/sh
[ "$2" = "--" ] && set -- "$1" "$3"
awk -v key="$2" '$1 == "id" && $2 == key { gsub(",", " ", $3); print $3; found = 1 } END { exit !found }' "$FAKE_DB"
"""
DPKG = """#!/bin/sh
printf '%s' "$FAKE_PKG"
"""
LOGGED = """#!/bin/sh
echo "$(basename "$0") $*" >> "$FAKE_LOG"
"""

PREFLIGHT_REFUSAL = "Refuse a user or a group Cassandra cannot run with"
# what the playbooks write as the users and groups (_cassandra_preflight_writes, as they set it)
ADD_NODE = {"core": "all", "axonops": "new", "medusa": "new"}  # (add_datacenter, replace_node, topology)
APPLY_CONFIG = {"core": "all", "axonops": "all", "medusa": "all"}  # (no apply_only; create_cluster too)
PREFLIGHT_WARNING = "Warn about the users and groups the run does not refuse"


def _preflight_task(name):
    with open(os.path.join(TOP, "playbooks", "preflight.yml"), encoding="utf-8") as f:
        play = yaml.safe_load(f)[1]
    return [t for t in play["tasks"] if t.get("name") == name][0]


def _preflight_refusal():
    return _preflight_task(PREFLIGHT_REFUSAL)


def _run(tmp_path, hosts, tasks, check=False, **variables):
    """tasks on hosts (each {name: (its getent lines, the package installed)}), local, the fakes first on the PATH."""
    bin_dir = tmp_path / "bin"
    fake_command(bin_dir, "getent", GETENT)
    fake_command(bin_dir, "id", ID)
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


def _preflight(tmp_path, hosts, warning=False, check=False, **variables):
    """The preflight's read and refusal (warning: its WARNING too, as a debug of its lines)."""
    read = [{"name": "Read", "ansible.builtin.include_tasks": os.path.join(TASKS, "accounts_read.yml")}]
    tasks = read + [_preflight_refusal()]
    if warning:
        task = _preflight_task(PREFLIGHT_WARNING)
        tasks.append({"name": PREFLIGHT_WARNING, "ansible.builtin.debug": {"msg": "{{ _accounts_warned }}"}, "run_once": True,
                      "when": task["when"], "vars": {"_accounts_warned": task["vars"]["_accounts_warned"]}})
    return _run(tmp_path, hosts, tasks, check=check, **dict(_role_vars(), **variables))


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
    rc, out, log = _preflight(tmp_path, hosts, cassandra_group="sitegrp", _cassandra_preflight_installs=True,
                              _cassandra_preflight_writes=ADD_NODE)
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


def _warned(out):
    said = out.split(PREFLIGHT_WARNING)[1].split("TASK")[0]
    return json.loads(said.split(" => ", 1)[1].split("\n\n")[0])["msg"] if " => " in said else []


@pytest.mark.playbook
def test_a_group_absent_is_refused_where_the_run_writes_as_it_even_with_the_package(tmp_path):
    # (audit: a file's group that does not exist fails its write, --check too: apply_config confirmed, then failed on
    # chgrp; refused before any change wherever the run writes the config, on every node)
    hosts = dict(("node%d" % i, ([ROOT, CASSANDRA, "group cassandra cassandra:x:999:"], True)) for i in (1, 2, 3))
    for writes in (APPLY_CONFIG, ADD_NODE, {"core": "all"}):  # (apply_config, add_node, upgrade)
        for check in (False, True):
            rc, out, log = _preflight(tmp_path, hosts, check=check, cassandra_config_group="dba",
                                      _cassandra_preflight_writes=writes)
            assert rc != 0, out
            assert _msg(out) == [
                "REFUSED  users and groups  nothing was changed",
                "  group dba (cassandra_config_group) is not on node1..node3",
                "  nothing in this run creates it",
                "  the Cassandra package is installed there",
                "  WAY OUT  create group dba on node1..node3, or set cassandra_config_group to a",
                "    group the nodes have, then run again."], out
    # the role on its own: the same stop, nothing written
    rc, out, log = _accounts(tmp_path, {"node1": ([ROOT, CASSANDRA], True)}, cassandra_group="sitegrp")
    assert rc != 0 and _msg(out)[0] == "group sitegrp (cassandra_group) is not on node1" and log == [], out


@pytest.mark.playbook
def test_an_axonops_group_absent_is_refused_where_its_role_runs(tmp_path):
    # (audit: apply_config with AxonOps on: the role's user module failed "Group ... does not exist" mid-run)
    entries = [ROOT, CASSANDRA, "group cassandra cassandra:x:999:"]
    hosts = {"node1": (entries, True), "node2": (entries, True)}
    for check in (False, True):
        rc, out, log = _preflight(tmp_path, hosts, check=check, cassandra_axonops_enabled=True,
                                  cassandra_axonops_cassandra_group="agents", _cassandra_preflight_writes=APPLY_CONFIG)
        assert rc != 0, out
        assert _msg(out)[1] == "  group agents (cassandra_axonops_cassandra_group) is not on node1, node2", out
    # apply_only without axonops (its part ''), or a playbook that does not run the role: not even a WARNING
    for writes in ({"core": "all", "axonops": "", "medusa": ""}, {}):
        rc, out, log = _preflight(tmp_path, hosts, warning=True, cassandra_axonops_enabled=True,
                                  cassandra_axonops_cassandra_group="agents", _cassandra_preflight_writes=writes)
        assert rc == 0 and _warned(out) == [], out
    # add_node: refused on the node it installs; the others (the package there): a WARNING
    hosts["node3"] = ([ROOT], False)
    rc, out, log = _preflight(tmp_path, hosts, warning=True, cassandra_axonops_enabled=True,
                              cassandra_axonops_cassandra_group="agents", _cassandra_preflight_writes=ADD_NODE)
    assert rc != 0 and _msg(out)[1] == "  group agents (cassandra_axonops_cassandra_group) is not on node3", out


@pytest.mark.playbook
def test_a_group_absent_is_only_a_warning_where_the_run_writes_nothing(tmp_path):
    # (rolling_restart, stop_rack, decommission_node...: Cassandra's own only, its service runs as them)
    hosts = dict(("node%d" % i, ([ROOT, CASSANDRA], True)) for i in (1, 2, 3))
    rc, out, log = _preflight(tmp_path, hosts, warning=True, cassandra_axonops_enabled=True,
                              cassandra_axonops_cassandra_group="agents")
    assert rc == 0, out
    assert _warned(out) == [
        "WARNING  group cassandra (cassandra_group) is not on node1..node3",
        "         nothing in this run creates it",
        "         the Cassandra package is installed there",
        "         create group cassandra on node1..node3, or set cassandra_group to a",
        "           group the nodes have"], out
    # fresh nodes: a WARNING too, no id offered (nothing creates it there)
    hosts = dict(("node%d" % i, ([ROOT], False)) for i in (1, 2, 3))
    rc, out, log = _preflight(tmp_path, hosts, warning=True, cassandra_group="sitegrp")
    assert rc == 0 and _warned(out)[0] == "WARNING  group sitegrp (cassandra_group) is not on node1..node3", out
    assert not [x for x in _warned(out) if "cassandra_group_gid" in x], out


@pytest.mark.playbook
def test_a_directory_group_counts_and_the_axonops_group_is_read(tmp_path):
    # (getent answers from the directory as from /etc/group: the fake is getent itself, no file read)
    entries = [ROOT, CASSANDRA, "group sitegrp sitegrp:*:4000:axonops dir", "group cassandra cassandra:x:999:"]
    rc, out, log = _preflight(tmp_path, {"node1": (entries, False)}, cassandra_group="sitegrp",
                              cassandra_axonops_enabled=True, cassandra_axonops_cassandra_group="agents",
                              _cassandra_preflight_installs=True,
                              _cassandra_preflight_writes=ADD_NODE)
    assert rc != 0, out
    assert _msg(out)[1:] == [
        "  group agents (cassandra_axonops_cassandra_group) is not on node1",
        "  nothing in this run creates it",
        "  the Cassandra package creates the group cassandra only",
        "  WAY OUT  create group agents on node1, or set",
        "    cassandra_axonops_cassandra_group to a group the nodes have, then run",
        "    again."], out
    # (axonops in the directory's group already: nothing for usermod to do)
    rc, out, log = _preflight(tmp_path, {"node1": (entries, True)}, cassandra_group="sitegrp",
                              cassandra_axonops_enabled=True)
    assert rc == 0, out


@pytest.mark.playbook
def test_a_directory_group_axonops_is_not_in_is_refused_with_axonops_on(tmp_path):
    # (usermod changes /etc/group only: the AxonOps role's join of axonops to it never holds)
    entries = [ROOT, CASSANDRA, "group sitegrp sitegrp:*:2000: dir"]
    hosts = dict(("node%d" % i, (entries, i != 3)) for i in (1, 2, 3))  # (node3 a new node: the same)
    # apply_config: it runs the AxonOps role on every node
    rc, out, log = _preflight(tmp_path, hosts, cassandra_group="sitegrp", cassandra_axonops_enabled=True,
                              _cassandra_preflight_writes=APPLY_CONFIG)
    assert rc != 0, out
    assert _msg(out) == [
        "REFUSED  users and groups  nothing was changed",
        "  group sitegrp (cassandra_axonops_cassandra_group) is not in /etc/group on",
        "    node1..node3",
        "  getent finds it in another source than /etc/group",
        "  user axonops is not in group sitegrp there",
        "  the AxonOps role adds it with usermod: local users and groups only",
        "  WAY OUT  copy group sitegrp into /etc/group on node1..node3 (getent group",
        "    sitegrp >> /etc/group, then grpconv), or set",
        "    cassandra_axonops_cassandra_group to a group of /etc/group, then run again."], out
    # the playbooks that install (add_node...): on the nodes they install only (without the package yet)
    rc, out, log = _preflight(tmp_path, hosts, cassandra_group="sitegrp", cassandra_axonops_enabled=True,
                              _cassandra_preflight_installs=True,
                              _cassandra_preflight_writes=ADD_NODE)
    assert rc != 0, out
    assert _msg(out)[1:3] == ["  group sitegrp (cassandra_axonops_cassandra_group) is not in /etc/group on",
                              "    node3"], out
    rc, out, log = _preflight(tmp_path, dict((n, (entries, True)) for n in hosts), cassandra_group="sitegrp",
                              cassandra_axonops_enabled=True, _cassandra_preflight_installs=True,
                              _cassandra_preflight_writes=ADD_NODE)
    assert rc == 0, out
    # a playbook that does not run it (rolling_restart, stop_rack...), or AxonOps off: nothing refused
    rc, out, log = _preflight(tmp_path, hosts, cassandra_group="sitegrp", cassandra_axonops_enabled=True)
    assert rc == 0, out
    rc, out, log = _preflight(tmp_path, hosts, cassandra_group="sitegrp", _cassandra_preflight_writes=APPLY_CONFIG)
    assert rc == 0, out
    # axonops in it (its groups, as id -G says them): nothing for usermod to do
    entries.append("id axonops 998,2000")
    rc, out, log = _preflight(tmp_path, hosts, cassandra_group="sitegrp", cassandra_axonops_enabled=True,
                              _cassandra_preflight_writes=APPLY_CONFIG)
    assert rc == 0, out
    # axonops in its member list only, id -G without it (a local user under SSSD): what a process gets counts
    entries[2:] = ["group sitegrp sitegrp:*:2000:axonops dir", "id axonops 998"]
    rc, out, log = _preflight(tmp_path, hosts, cassandra_group="sitegrp", cassandra_axonops_enabled=True,
                              _cassandra_preflight_writes=APPLY_CONFIG)
    assert rc != 0 and "  user axonops is not in group sitegrp there" in _msg(out), out
    # (axonops not there yet, a fresh node: its member list counts)
    del entries[3]
    rc, out, log = _preflight(tmp_path, hosts, cassandra_group="sitegrp", cassandra_axonops_enabled=True,
                              _cassandra_preflight_writes=APPLY_CONFIG)
    assert rc == 0, out


@pytest.mark.playbook
def test_a_directory_user_not_in_the_axonops_group_is_refused_with_axonops_on(tmp_path):
    user = "passwd dbsvc dbsvc:*:2001:2000::/home/dbsvc:/bin/sh dir"
    entries = [ROOT, user, "group cassandra cassandra:x:999:"]
    rc, out, log = _preflight(tmp_path, {"node1": (entries, False)}, cassandra_user="dbsvc",
                              cassandra_axonops_enabled=True, _cassandra_preflight_installs=True,
                              _cassandra_preflight_writes=ADD_NODE)
    assert rc != 0, out
    assert _msg(out)[1:] == [
        "  user dbsvc (cassandra_axonops_cassandra_user) is not in /etc/passwd on node1",
        "  getent finds it in another source than /etc/passwd",
        "  user dbsvc is not in group axonops there",
        "  the AxonOps role adds it with usermod: local users and groups only",
        "  WAY OUT  create group axonops on node1 with dbsvc in it (groupadd -r axonops,",
        "    then gpasswd -a dbsvc axonops), or set cassandra_axonops_cassandra_user to",
        "    a user of /etc/passwd, then run again."], out
    # the group axonops there (axon-agent installed): gpasswd
    entries.append("group axonops axonops:x:998:")
    rc, out, log = _preflight(tmp_path, {"node1": (entries, True)}, cassandra_user="dbsvc",
                              cassandra_axonops_enabled=True, _cassandra_preflight_writes=APPLY_CONFIG)
    assert rc != 0, out
    assert _msg(out)[-3:] == [
        "  WAY OUT  add dbsvc to group axonops on node1 (gpasswd -a dbsvc axonops), or",
        "    set cassandra_axonops_cassandra_user to a user of /etc/passwd, then run",
        "    again."], out
    # dbsvc in it (gpasswd done: id -G says it): nothing for usermod to do
    entries.append("id dbsvc 2000,998")
    rc, out, log = _preflight(tmp_path, {"node1": (entries, True)}, cassandra_user="dbsvc",
                              cassandra_axonops_enabled=True, _cassandra_preflight_writes=APPLY_CONFIG)
    assert rc == 0, out


@pytest.mark.playbook
def test_an_id_other_than_the_one_there_is_refused_by_a_playbook_that_installs(tmp_path):
    # (create_cluster, add_node...: _cassandra_preflight_installs, on the nodes without the package yet)
    entries = [ROOT, CASSANDRA, "group sitegrp sitegrp:x:4001:"]
    hosts = {"node1": (entries, False), "node2": (entries, False)}
    rc, out, log = _preflight(tmp_path, hosts, cassandra_group="sitegrp", cassandra_group_gid=4000,
                              _cassandra_preflight_installs=True,
                              _cassandra_preflight_writes=ADD_NODE)
    assert rc != 0, out
    assert _msg(out)[1:] == [
        "  group sitegrp (cassandra_group) has gid 4001 on node1, node2",
        "  cassandra_group_gid asks for 4000",
        "  an existing gid is never changed: files are owned by it",
        '  WAY OUT  set cassandra_group_gid to "4001" (the gid it has), or to "" (no gid',
        "    asked: each node keeps the one it has), then run again."], out
    # the role on its own, on a node it installs: the same stop, before Java and the packages, nothing run
    rc, out, log = _accounts(tmp_path, {"node1": (entries, False)}, cassandra_group="sitegrp", cassandra_group_gid=4000)
    assert rc != 0, out
    assert _msg(out)[:3] == ["group sitegrp (cassandra_group) has gid 4001 on node1", "cassandra_group_gid asks for 4000",
                             "an existing gid is never changed: files are owned by it"], out
    assert "Its Cassandra packages were not changed." in _msg(out), out
    assert log == []


@pytest.mark.playbook
def test_an_id_other_than_the_one_there_is_only_a_warning_elsewhere(tmp_path):
    # (apply_config, drift, upgrade...: no _cassandra_preflight_installs; a playbook that installs, on a node that has
    # the package: nothing is created there)
    entries = [ROOT, CASSANDRA, "group sitegrp sitegrp:x:4001:"]
    hosts = dict(("node%d" % i, (entries, True)) for i in (1, 2, 3))
    warning = [
        "WARNING  group sitegrp (cassandra_group) has gid 4001 on node1..node3",
        "         cassandra_group_gid asks for 4000",
        "         an existing gid is never changed: each node keeps the one it has",
        '         set cassandra_group_gid to "4001" (the gid it has), or to "" (no gid',
        '           asked)']
    for installs in (False, True):
        rc, out, log = _preflight(tmp_path, hosts, warning=True, cassandra_group="sitegrp", cassandra_group_gid=4000,
                                  _cassandra_preflight_installs=installs)
        assert rc == 0, out
        said = out.split(PREFLIGHT_WARNING)[1].split("TASK")[0]
        assert json.loads(said.split(" => ", 1)[1].split("\n\n")[0])["msg"] == warning, said
    hosts = dict(("node%d" % i, (entries, False)) for i in (1, 2, 3))
    rc, out, log = _preflight(tmp_path, hosts, warning=True, cassandra_group="sitegrp", cassandra_group_gid=4000)
    assert rc == 0 and "WARNING  group sitegrp" in out, out
    # the role on a node that has the package: no stop, nothing created
    rc, out, log = _accounts(tmp_path, {"node1": (entries, True)}, cassandra_group="sitegrp", cassandra_group_gid=4000)
    assert rc == 0, out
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
        return list(cassandra_accounts_lookups(accounts))
    assert read(cassandra_user="dbsvc", cassandra_axonops_enabled=True) == [
        "passwd:dbsvc", "passwd:root", "group:cassandra", "passwd:axonops", "group:axonops", "member:dbsvc:axonops",
        "member:axonops:cassandra"]
    assert read(cassandra_axonops_enabled=True, cassandra_axonops_cassandra_user="agent",
                cassandra_axonops_cassandra_group="agents") == [
        "passwd:cassandra", "passwd:root", "passwd:agent", "group:cassandra", "group:agents", "passwd:axonops",
        "group:axonops", "member:agent:axonops", "member:axonops:agents"]
    assert read(cassandra_group="dba", cassandra_medusa_enabled=True, cassandra_medusa_config_group="backup") == [
        "passwd:cassandra", "passwd:root", "group:dba", "group:backup"]
    # off: not read; the service and config ones default to cassandra_user / cassandra_group
    assert read(cassandra_axonops_cassandra_group="agents", cassandra_medusa_config_user="m") == [
        "passwd:cassandra", "passwd:root", "group:cassandra"]
    assert read(cassandra_service_group="svc", cassandra_config_group="cfg") == [
        "passwd:cassandra", "passwd:root", "group:cassandra", "group:svc", "group:cfg"]


def _axonops_groups():
    """cassandra_axonops' read, stop and groups (its user module a debug of the membership it would make)."""
    tasks = load_tasks(os.path.join(TOP, "roles", "cassandra_axonops", "tasks", "main.yml"))
    block = [t for t in tasks if t.get("name") == "Install, configure and start the agent"][0]["block"]
    names = [t.get("name") for t in block]
    start = names.index("Read the users and groups the agent joins")
    assert names[start:start + 3] == ["Read the users and groups the agent joins", "Stop on a group usermod cannot change",
                                      "The groups"], names
    read, stop, groups = [dict(t) for t in block[start:start + 3]]
    del read["ansible.builtin.include_role"]
    read["ansible.builtin.include_tasks"] = os.path.join(TASKS, "accounts_read.yml")
    groups["ansible.builtin.debug"] = {"msg": "usermod -a -G {{ item.group }} {{ item.user }}"}
    del groups["ansible.builtin.user"]
    return [read, stop, groups]


@pytest.mark.playbook
def test_the_axonops_role_leaves_a_membership_there_and_stops_on_a_directory_group(tmp_path):
    variables = dict(cassandra_group="sitegrp", cassandra_axonops_cassandra_user="cassandra",
                     cassandra_axonops_cassandra_group="sitegrp")
    entries = [ROOT, CASSANDRA, "group axonops axonops:x:998:", "group sitegrp sitegrp:x:2000:"]
    rc, out, log = _run(tmp_path, {"node1": (entries, True)}, _axonops_groups(), **dict(_role_vars(), **variables))
    assert rc == 0, out
    assert "usermod -a -G axonops cassandra" in out and "usermod -a -G sitegrp axonops" in out, out
    # both there already (the group's members, the user's groups): no usermod, nothing changed at every run
    entries[2:] = ["group axonops axonops:x:998:cassandra", "group sitegrp sitegrp:x:2000: dir", "id axonops 998,2000"]
    rc, out, log = _run(tmp_path, {"node1": (entries, True)}, _axonops_groups(), **dict(_role_vars(), **variables))
    assert rc == 0 and "usermod -a -G" not in out, out
    # the directory's group without axonops: the role's own stop, nothing joined
    entries[4] = "id axonops 998"
    rc, out, log = _run(tmp_path, {"node1": (entries, True)}, _axonops_groups(), **dict(_role_vars(), **variables))
    assert rc != 0 and "usermod -a -G" not in out, out
    assert _msg(out) == [
        "STOPPED  cassandra_axonops  node1",
        "  group sitegrp (cassandra_axonops_cassandra_group) is not in /etc/group on",
        "    node1",
        "  getent finds it in another source than /etc/group",
        "  user axonops is not in group sitegrp there",
        "  the AxonOps role adds it with usermod: local users and groups only",
        "WAY OUT  copy group sitegrp into /etc/group on node1 (getent group sitegrp >>",
        "  /etc/group, then grpconv), or set cassandra_axonops_cassandra_group to a",
        "  group of /etc/group, then run again."], out
    # its user from the directory too: two ways out, the facts alone indented
    entries[1] = CASSANDRA + " dir"
    entries[2] = "group axonops axonops:x:998:"
    entries.append("id cassandra 999")
    rc, out, log = _run(tmp_path, {"node1": (entries, True)}, _axonops_groups(), **dict(_role_vars(), **variables))
    lines = _msg(out)
    at = lines.index("WAY OUT  each of these, then run again:")
    assert all(x.startswith("  ") for x in lines[1:at]) and lines[at + 1].startswith("  add cassandra to group"), out
    assert "  user cassandra (cassandra_axonops_cassandra_user) is not in /etc/passwd on" in lines[1:at], out


def test_the_warning_vars_leave_note_yml_its_own():
    # (e2e: a _kept of the include overrode note.yml's _kept, the notes of a plan printed at once, a list as a bool)
    note = load_tasks(os.path.join(TOP, "roles", "cassandra_operation", "tasks", "note.yml"))
    own = set(k for t in note for k in t.get("vars") or {})
    given = set(_preflight_task(PREFLIGHT_WARNING)["vars"]) - {"_note", "_nl"}
    assert own and not own & given, own & given


def test_the_playbooks_say_whether_they_install_and_what_they_write_as_the_accounts():
    # (the tests above set the flags: each playbook keeps its own)
    def preflight_vars(name):
        with open(os.path.join(TOP, "playbooks", name + ".yml"), encoding="utf-8") as f:
            play = yaml.safe_load(f)[0]
        assert play["ansible.builtin.import_playbook"] == "community.cassandra.preflight", name
        return play.get("vars") or {}
    for name in ("create_cluster", "add_node", "add_datacenter", "replace_node", "topology"):
        assert preflight_vars(name)["_cassandra_preflight_installs"] is True, name
    assert preflight_vars("create_cluster")["_cassandra_preflight_writes"] == APPLY_CONFIG
    for name in ("add_node", "add_datacenter", "replace_node", "topology"):
        assert preflight_vars(name)["_cassandra_preflight_writes"] == ADD_NODE, name
    for name in ("upgrade", "update_java", "change_seeds"):
        assert preflight_vars(name)["_cassandra_preflight_writes"] == {"core": "all"}, name
    writes = preflight_vars("apply_config")["_cassandra_preflight_writes"]
    assert writes["core"] == "all", writes

    def rendered(**variables):
        return dict((part, render_with(writes[part], variables).strip()) for part in ("axonops", "medusa"))
    assert rendered() == {"axonops": "all", "medusa": "all"}
    assert rendered(apply_only="config") == {"axonops": "", "medusa": ""}
    assert rendered(apply_only="medusa,axonops") == {"axonops": "all", "medusa": "all"}
    # drift's compare: every part whatever apply_only says (audit: -e apply_only=config left in an extra-vars file,
    # Medusa's compare failed on chgrp); its AxonOps memberships are not made
    assert rendered(_cassandra_apply_config_compare_only=True, apply_only="config") == {"axonops": "", "medusa": "all"}
    for name in ("rolling_restart", "rolling_reboot", "decommission_node", "cleanup", "stop_rack", "sync_clocks",
                 "reset_node", "move_node", "remove_dead_node", "remove_datacenter"):
        assert not set(preflight_vars(name)) & {"_cassandra_preflight_installs", "_cassandra_preflight_writes"}, name


@pytest.mark.playbook
def test_the_agent_off_skips_its_role_and_its_account_read(tmp_path):
    # create_cluster's `role: cassandra_axonops, when: cassandra_axonops_enabled`, the agent off: every task skipped,
    # the read of the memberships too (a task var cassandra_axonops_enabled: true on it turned the role's when on:
    # '_cassandra_axonops_compare' is undefined, create_cluster failed)
    play = [{"hosts": "localhost", "gather_facts": False,
             "roles": [{"role": "community.cassandra.cassandra_axonops",
                        "when": "cassandra_axonops_enabled | default(false) | bool"}]}]
    (tmp_path / "play.yml").write_text(yaml.safe_dump(play))
    # the role's default off, as in create_cluster (an -e would beat the include's task var and hide the bug)
    rc, out = run_playbook(["-i", "localhost,"] + LOCAL + [str(tmp_path / "play.yml")], cwd=tmp_path)
    assert rc == 0, out
    assert "undefined" not in out
    task = find_task(load_tasks(os.path.join(TOP, "roles", "cassandra_axonops", "tasks", "main.yml")),
                     "Read the users and groups the agent joins")
    assert "cassandra_axonops_enabled" not in task.get("vars", {})

from __future__ import (absolute_import, division, print_function)
__metaclass__ = type

# A run without root on the nodes stops before any node is touched: the real
# rolling_restart playbook (which asks for root itself), on a local host whose
# inventory turns become off, run as this (non-root) user, fails at the root
# check, before any drain. And a restart writes the systemd unit before it
# drains the node.

import os

import pytest
import yaml

from ansible_collections.community.cassandra.tests.unit.task_files import load_tasks
from ansible_collections.community.cassandra.tests.unit.helpers import LOCAL, run_playbook, templar_for, trust_as_template

TOP = os.path.join(os.path.dirname(__file__), "..", "..", "..")


def load(*path):
    with open(os.path.join(TOP, *path), encoding="utf-8") as f:
        return yaml.safe_load(f)


@pytest.mark.playbook
@pytest.mark.skipif(os.geteuid() == 0, reason="the run is root")
def test_rolling_restart_without_become_stops_before_any_drain(tmp_path):
    inventory = tmp_path / "hosts.ini"
    inventory.write_text("[cassandra]\nnode1 cassandra_dc=dc1 cassandra_rack=rack1 ansible_become=false\n"
                         "[cassandra_dc1]\nnode1\n")
    rc, out = run_playbook(["-i", str(inventory)] + LOCAL + ["-e", "cassandra_operation_confirm=false",
                                                             "community.cassandra.rolling_restart"],
                           dict(ANSIBLE_BECOME="False"), cwd=tmp_path)
    assert rc != 0, out
    assert ("These operations need root on the nodes (node1 without it): the playbook asks for it (become), check "
            "the inventory or ansible.cfg does not turn it off there (ansible_become: false, another ansible_become_user). "
            "Nothing was changed.") in out
    assert "Drain the node" not in out


def test_the_root_check_comes_before_any_node_action():
    nodes = load("playbooks", "preflight.yml")[1]["tasks"]
    names = [t["name"] for t in nodes]
    assert names.index("Check the run has root on the nodes") == names.index("Every node answers") + 1
    assert nodes[names.index("Check the run has root on the nodes")]["ansible.builtin.include_role"]["tasks_from"] == \
        "root_check.yml"
    start = [p for p in load("playbooks", "start_rack.yml") if p["name"] == "Start the rack"][0]["tasks"]
    assert start[1]["ansible.builtin.include_role"]["tasks_from"] == "root_check.yml"  # (after the facts task)
    # (audit: per batch, a later batch's refusal said "nothing was changed" after the first ones started)
    find = [p for p in load("playbooks", "start_nodes.yml") if p["name"] == "Find the nodes to start and why they are down"][0]
    names = [t["name"] for t in find["tasks"]]
    check = find["tasks"][names.index("Check the run has root on the nodes to start")]
    assert check["ansible.builtin.include_role"]["tasks_from"] == "root_check.yml"
    assert names.index("Check the run has root on the nodes to start") < names.index("Show the plan and confirm the run")
    start = [p for p in load("playbooks", "start_nodes.yml") if p["name"] == "Start the nodes"][0]["tasks"]
    assert "root_check.yml" not in str(start)
    # every playbook that changes nodes goes through preflight (or is start_rack, start_nodes: their nodes are down)
    # (drift: read only, its nodes' part apply_config's compare, which goes through preflight)
    readonly = {"drift.yml", "health_check.yml", "help.yml", "import_cluster.yml", "preflight.yml", "start_rack.yml",
                "start_nodes.yml", "status.yml"}
    for name in sorted(n for n in os.listdir(os.path.join(TOP, "playbooks")) if n.endswith(".yml")):
        if name.endswith(".yml") and name not in readonly:
            plays = load("playbooks", name)
            assert any(p.get("ansible.builtin.import_playbook") == "community.cassandra.preflight" for p in plays), name


def test_a_restart_writes_the_unit_before_draining():
    tasks = load_tasks(os.path.join(TOP, "roles", "cassandra_operation", "tasks", "action_restart.yml"))
    assert [t["name"] for t in tasks] == ["Check the Prometheus exporter's agent can start",
                                          "Check the AxonOps Java agent can load",
                                          "Install the cassandra systemd unit", "Drain the node",
                                          "Stop when the node did not answer", "Say the drain did not work",
                                          "Apply the OS settings with Cassandra stopped",  # (apply_config's only)
                                          "Do what is done while it is stopped", "Restart it and wait until it has joined",
                                          "Start it on the new release and wait until it has joined"]  # (apply_config's window)
    assert tasks[2]["ansible.builtin.include_role"] == {"name": "community.cassandra.cassandra_service", "tasks_from": "unit.yml"}
    assert tasks[8]["vars"]["_cassandra_service_unit_written"] is True
    assert tasks[9]["block"][0]["vars"]["_cassandra_service_unit_written"] is True
    main = load("roles", "cassandra_service", "tasks", "main.yml")
    unit = [t for t in main if t["name"] == "Install the cassandra systemd unit"][0]
    assert unit["ansible.builtin.include_tasks"] == "unit.yml"
    assert unit["when"] == "not _cassandra_service_unit_written | default(false) | bool"


def test_every_node_without_root_is_named():
    check = [t for t in load("roles", "cassandra_operation", "tasks", "root_check.yml") if "ansible.builtin.assert" in t][0]
    hostvars = {"n1": {"cassandra_root_check": {"stdout": "0"}}, "n2": {"cassandra_root_check": {"stdout": "1000"}},
                "n3": {"cassandra_root_check": {"stdout": "0"}}, "n4": {"cassandra_root_check": {"stdout": "1001"}}}
    templar = templar_for({"hostvars": hostvars, "ansible_play_hosts": ["n1", "n2", "n3", "n4"]})
    assert templar.template(trust_as_template(check["vars"]["_not_root"])) == ["n2", "n4"]
    templar = templar_for({"hostvars": hostvars, "ansible_play_hosts": ["n1", "n3"]})
    assert templar.template(trust_as_template(check["vars"]["_not_root"])) == []


def test_a_play_with_serial_checks_the_nodes_of_its_batch():
    # (e2e: start_nodes' cold start, serial 1: the next nodes had no root check read yet, the check failed on them)
    from ansible_collections.community.cassandra.tests.unit.helpers import render
    tasks = load_tasks(os.path.join(TOP, "roles", "cassandra_operation", "tasks", "root_check.yml"))
    check = tasks[1]
    hostvars = {"n1": {"cassandra_root_check": {"stdout": "0"}}, "n2": {}, "n3": {}}
    variables = dict(check["vars"], hostvars=hostvars, ansible_play_hosts=["n1", "n2", "n3"], ansible_play_batch=["n1"])
    assert render(check["vars"]["_not_root"], **variables) == []
    hostvars["n1"]["cassandra_root_check"]["stdout"] = "1000"
    assert render(check["vars"]["_not_root"], **variables) == ["n1"]
    # the hosts named (start_nodes: its targets), whatever the play
    variables["_cassandra_root_check_hosts"] = ["n1"]
    variables["ansible_play_batch"] = ["n1", "n2", "n3"]
    assert render(check["vars"]["_not_root"], **variables) == ["n1"]

from __future__ import (absolute_import, division, print_function)
__metaclass__ = type

# Phase lines: one per major phase of add_node, decommission_node, topology,
# reset_node, apply_config, rolling_restart, cleanup and import_cluster,
# marked for the ops callback (plain, its phase colour by the "..." end),
# their words in one place (plugin_utils cassandra_output PHASES).

import os
import warnings

import pytest
import yaml

from ansible.plugins.loader import init_plugin_loader

from ansible_collections.community.cassandra.plugins.callback.ops import colour
from ansible_collections.community.cassandra.plugins.plugin_utils import cassandra_output as out
from ansible_collections.community.cassandra.tests.unit.helpers import render

with warnings.catch_warnings():  # already done under ansible-test
    warnings.simplefilter("ignore")
    init_plugin_loader()

TOP = os.path.join(os.path.dirname(__file__), "..", "..", "..")


def load(*path):
    with open(os.path.join(TOP, *path), encoding="utf-8") as f:
        return yaml.safe_load(f)


def walk(tasks):
    for t in tasks or []:
        yield t
        for key in ("block", "rescue", "always"):
            yield from walk(t.get(key))


def phases(*path):
    """The phase tasks of a playbook (every play) or a task file: their msg templates."""
    data = load(*path)
    tasks = [t for p in data for t in walk(p.get("tasks"))] if path[0] == "playbooks" else list(walk(data))
    return [t for t in tasks if "cassandra_phase" in str((t.get("ansible.builtin.debug") or {}).get("msg", ""))]


def test_the_words():
    assert out.phase("check", what="5 nodes") == "Checking the cluster (5 nodes)..."
    assert out.phase("ring") == "Reading the ring and seeds..."
    assert out.phase("prepare", ["node5", "node6"]) == "Preparing the new nodes (node5, node6)..."
    assert out.phase("join", node="node5") == "Starting node5 and waiting for its bootstrap..."
    assert out.phase("decommission", node="node3") == "Decommissioning node3..."
    assert out.phase("wait_un") == "Waiting for every node to be UN..."
    assert out.phase("write_config", ["node2"]) == "Writing the config (node2)..."
    assert out.phase("restart", node="node2") == "Restarting node2..."
    assert out.phase("cleanup", ["node1", "node2", "node3", "node5"]) == "Cleaning up node1..node3, node5..."
    assert out.phase("no such phase") == ""
    # sorted the natural way, runs merged (2026-11-25: import_cluster's line listed the nodes as the inventory has them)
    given = ["node%02d" % i for i in (9, 10, 11, 12, 13, 14, 15, 16, 1, 2, 3, 4, 5, 6, 7, 8)]
    assert out.phase("import_given", given) == "Reading the ring from 16 nodes: node01..node16..."
    # a whole inventory given (2026-12-01: a hundred names on one line): 5 names or ranges said at most, the rest
    # counted, within 79 columns (5 of these would make 81)
    given = ["db%d-%s" % (i, c) for c in "abcdefghij" for i in (1, 3, 5, 7, 9, 11, 13, 15, 17, 19)]
    assert out.phase("import_given", given) == "Reading the ring from 100 nodes: db1-a, db1-b, db1-c, db1-d" \
        " and 96 more..."
    given = ["db%d" % i for i in range(1, 200, 2)]
    assert out.phase("import_given", given) == "Reading the ring from 100 nodes: db1, db3, db5, db7, db9" \
        " and 95 more..."
    given = ["node%d" % i for i in range(1, 6)] + ["x%d" % i for i in (1, 3, 5, 7, 9, 11)]
    assert out.phase("import_given", given) == "Reading the ring from 11 nodes: node1..node5, x1, x3, x5, x7" \
        " and 2 more..."
    # long names: fewer of them, the line within 79 columns, still counted
    given = ["cassandra-orders-eu-west-%02d.example.internal" % i for i in range(1, 40, 2)]
    line = out.phase("import_given", given)
    assert line == "Reading the ring from 20 nodes: cassandra-orders-eu-west-01.example.internal" \
        " and 19 more...", line
    given = ["orders-eu-%02d.db" % i for i in range(1, 40, 2)]
    line = out.phase("import_given", given)
    assert line == "Reading the ring from 20 nodes: orders-eu-01.db, orders-eu-03.db" \
        " and 18 more...", line
    assert len(line) <= 79
    # fewer than 6 nodes, names left out: counted too
    given = ["cassandra-node-%d.a-very-long-datacenter-name.example" % i for i in (1, 3)]
    assert out.phase("import_given", given) == "Reading the ring from 2 nodes: " + given[0] + " and 1 more..."
    # a run's order kept (audit round 2): restart_rack's nodes as it restarts them
    assert out.phase("restart_rack", ["node3", "node1", "node2"], what="rack dc1/r1").count("node3, node1, node2") == 1
    # each one in the ops callback's phase colour, a line of its own
    for name in out.PHASES:
        line = out.phase(name, ["node1"], node="node1", what="x", count=1)
        assert line.endswith("...") and "\n" not in line and colour(line) is not None, name


@pytest.mark.parametrize("path, at_least", [
    (("playbooks", "preflight.yml"), 1), (("playbooks", "add_node.yml"), 2), (("playbooks", "decommission_node.yml"), 1),
    (("playbooks", "topology.yml"), 2), (("playbooks", "reset_node.yml"), 1), (("playbooks", "apply_config.yml"), 1),
    (("playbooks", "import_cluster.yml"), 1), (("roles", "cassandra_operation", "tasks", "node_operation.yml"), 2),
    (("roles", "cassandra_operation", "tasks", "cleanup_batch.yml"), 1),
    (("roles", "cassandra_operation", "tasks", "restart_batch.yml"), 1),
    (("roles", "cassandra_operation", "tasks", "reset_node.yml"), 1)])
def test_marked_phase_lines(path, at_least):
    found = phases(*path)
    assert len(found) >= at_least, path
    for task in found:
        # an operator message, a block of its own
        assert task["vars"]["cassandra_output"] is True and task["vars"]["cassandra_output_gap"] is True, task["name"]


@pytest.mark.parametrize("action, extra, line", [
    ("add", {}, "Starting node5 and waiting for its bootstrap..."),
    ("add", {"cassandra_new_node_state": "joining"}, "Waiting for the bootstrap of node5 (started by an earlier run)..."),
    ("add", {"cassandra_new_node_state": "joined"}, ""),
    # add_datacenter: no bootstrap
    ("add", {"cassandra_auto_bootstrap": False},
     "Starting node5, joining without streaming (auto_bootstrap false)..."),
    ("decommission", {}, "Decommissioning node5..."),
    ("decommission", {"cassandra_leaving_node": {"state": "leaving"}},
     "Waiting for the decommission of node5 (started by an earlier run)..."),
    ("decommission", {"cassandra_leaving_node": {"state": "decommissioned"}}, ""),
    ("apply_config", {}, "Writing the config (node5)..."),
    ("replace", {"cassandra_replace_address": "10.0.0.9"}, "Starting node5 and waiting while it replaces 10.0.0.9..."),
    ("update_java", {}, "Updating Java on node5..."),
    ("sync_clock", {}, "Setting the clock of node5 (drained, stopped, started again)...")])
def test_each_node_says_what_is_done_to_it(action, extra, line):
    say = next(t for t in phases("roles", "cassandra_operation", "tasks", "node_operation.yml")
               if t["name"].startswith("Say what is done"))
    variables = dict(say["vars"], inventory_hostname="node5", cassandra_service_node_action=action, **extra)
    variables["_phase"] = render(say["vars"]["_phase"], **variables)
    assert render(say["ansible.builtin.debug"]["msg"], **variables).strip() == line
    assert "not ansible_check_mode" in say["when"]  # --check does none of it
    # a restart or a reboot: no phase line, its wait line says it
    assert "cassandra_service_node_action not in ['restart', 'reboot']" in say["when"]


# preflight's check line: the cluster's members (a 3-node ring adding 2 used to print "5 nodes"), and the change
CLUSTER = ["node1", "node2", "node3", "node4", "node5"]


def check_line(present=None, absent=(), run=None, **extra):
    """The check line preflight prints, for a group of CLUSTER + absent hosts (present: those not marked absent)."""
    # (a block: its variables, its two phase lines, the step's or not)
    say = next(t for p in load("playbooks", "preflight.yml") for t in walk(p.get("tasks"))
               if t.get("name") == "Say what the run does" and "block" in t)
    assert [t["ansible.builtin.debug"]["msg"] for t in say["block"]] == [say["block"][0]["ansible.builtin.debug"]["msg"]] * 2
    present = CLUSTER if present is None else present
    hosts = list(present) + list(absent)
    hostvars = dict((h, {"cassandra_node_state": "absent" if h in absent else "present"}) for h in hosts)
    groups = {"all": hosts + ["other"], "cassandra": hosts, "dc2": ["node4", "node5"], "ungrouped": ["other"]}
    variables = dict(say["vars"], groups=groups, hostvars=hostvars,
                     cassandra_hosts="cassandra", ansible_play_hosts_all=present if run is None else run, **extra)
    return render(say["block"][0]["ansible.builtin.debug"]["msg"], **variables).strip()


@pytest.mark.parametrize("extra, absent, run, line", [
    # rolling_restart, apply_config, cleanup...: every node of the group
    ({}, (), None, "Checking the cluster (5 nodes)..."),
    # a host marked absent is not counted
    ({}, ("node6",), None, "Checking the cluster (5 nodes)..."),
    # add_node: 3 in the ring, adding 2
    ({"_cassandra_preflight_target": "add", "cassandra_target_nodes": "node4,node5"}, (), None,
     "Checking the cluster (3 nodes; adding node4, node5)..."),
    ({"_cassandra_preflight_target": "add", "cassandra_target_nodes": "node5"}, ("node6",), None,
     "Checking the cluster (4 nodes; adding node5)..."),
    # replace_node: the new host is not a member yet
    ({"_cassandra_preflight_target": "add", "cassandra_target_nodes": "node5", "cassandra_replace_address": "10.0.0.9"},
     (), None, "Checking the cluster (4 nodes; replacing 10.0.0.9 with node5)..."),
    # decommission_node: still a member
    ({"_cassandra_preflight_target": "leave", "cassandra_target_nodes": "node3"}, (), CLUSTER,
     "Checking the cluster (5 nodes; removing node3)..."),
    # one marked absent once topology removed it from the plan, still in the ring
    ({"_cassandra_preflight_target": "leave", "cassandra_target_nodes": "node6"}, ("node6",), CLUSTER + ["node6"],
     "Checking the cluster (6 nodes; removing node6)..."),
    # reset_node: not a member (marked absent, or not)
    ({"_cassandra_preflight_target": "reset", "cassandra_target_nodes": "node6"}, ("node6",), CLUSTER + ["node6"],
     "Checking the cluster (5 nodes; resetting node6)..."),
    ({"_cassandra_preflight_target": "reset", "cassandra_target_nodes": "node5"}, (), None,
     "Checking the cluster (4 nodes; resetting node5)..."),
    # remove_dead_node: out of the inventory (or marked absent), given by its address
    ({"_cassandra_preflight_target": "dead", "cassandra_target_nodes": "10.0.0.14"}, (), None,
     "Checking the cluster (5 nodes; removing the dead node 10.0.0.14)..."),
    # upgrade's canary: no change to the ring
    ({"_cassandra_preflight_target": "canary", "cassandra_target_nodes": "node2"}, (), None,
     "Checking the cluster (5 nodes)..."),
    # topology: its plan comes from the ring, read later
    ({"_cassandra_preflight_adding": CLUSTER}, ("node6",), None,
     "Checking the cluster (5 nodes in the inventory, node6 marked absent)..."),
    ({"_cassandra_preflight_adding": CLUSTER}, (), None, "Checking the cluster (5 nodes in the inventory)..."),
    # a list, a group (add_datacenter)
    ({"_cassandra_preflight_target": "add", "cassandra_target_nodes": ["node4", "node5"]}, (), None,
     "Checking the cluster (3 nodes; adding node4, node5)..."),
    ({"_cassandra_preflight_target": "add", "cassandra_target_nodes": "dc2"}, (), None,
     "Checking the cluster (3 nodes; adding node4, node5)..."),
    # a host out of the group is not the cluster's
    ({"_cassandra_preflight_target": "add", "cassandra_target_nodes": "node4,other"}, (), None,
     "Checking the cluster (4 nodes; adding node4)..."),
    # remove_dead_node by the name of a host marked absent
    ({"_cassandra_preflight_target": "dead", "cassandra_target_nodes": "node6"}, ("node6",), None,
     "Checking the cluster (5 nodes; removing the dead node node6)..."),
    # --limit: the cluster, then the hosts of the run
    ({}, (), ["node2"], "Checking the cluster (5 nodes; --limit: node2)..."),
    ({"_cassandra_preflight_target": "add", "cassandra_target_nodes": "node4,node5"}, (), ["node1", "node4", "node5"],
     "Checking the cluster (3 nodes; adding node4, node5; --limit: node1, node4, node5)..."),
])
def test_the_check_line_counts_the_members(extra, absent, run, line):
    assert check_line(absent=absent, run=run, **extra) == line


@pytest.mark.parametrize("kwargs, text", [
    ({"present": ["n1", "n2", "n3", "n4", "n5"], "kind": "add", "targets": ["n4", "n5"]}, "3 nodes; adding n4, n5"),
    ({"present": ["n1", "n2"], "kind": "leave", "targets": ["n2"]}, "2 nodes; removing n2"),
    ({"present": ["n1", "n2"], "kind": "plan", "absent": ["n3", "n4"]}, "2 nodes in the inventory, n3, n4 marked absent"),
    ({"present": ["n%d" % i for i in range(1, 10)], "kind": "add", "targets": ["n%d" % i for i in range(4, 10)]},
     "3 nodes; adding 6 nodes: n4..n9"),
    ({"present": ["n1", "n2"], "run": ["n2", "n1"]}, "2 nodes"),  # the run's order is no limit
    # (hostile B2) a host --limit names that is marked absent: said left out
    ({"present": ["n1", "n2"], "run": ["n1"], "left_out": ["n3"]}, "2 nodes; --limit: n1; left out, marked absent: n3"),
])
def test_check_what(kwargs, text):
    assert out.check_what(**kwargs) == text


def imported(where, tasks):
    """tasks, each import_tasks replaced by the tasks of its file (a static import: they run in its place)."""
    out = []
    for task in tasks:
        if "ansible.builtin.import_tasks" in task:
            with open(os.path.join(where, task["ansible.builtin.import_tasks"]), encoding="utf-8") as f:
                out += yaml.safe_load(f)
        else:
            out.append(task)
    return out


@pytest.mark.parametrize("playbook, play, before", [
    ("preflight.yml", "Cassandra preflight checks", ["Say which cluster the run is on", "Say what the run does"]),
    ("health_check.yml", "Cluster health", ["Say which cluster the run is on"]),
    ("status.yml", "Cluster status", ["Say which cluster the run is on"]),
])
def test_the_first_lines_come_before_the_nodes_are_reached(playbook, play, before):
    # the first contact with each node (its facts) can wait on a host that froze under a live ssh connection (no
    # ServerAliveInterval): the run's first line and its phase line are on the screen before, never 600 s of silence
    path = os.path.join(os.path.dirname(__file__), "..", "..", "..", "playbooks", playbook)
    with open(path, encoding="utf-8") as f:
        tasks = next(p for p in yaml.safe_load(f) if p.get("name") == play)
    assert tasks.get("gather_facts") is False
    tasks = dict(tasks, tasks=imported(os.path.dirname(path), tasks["tasks"]))
    names = [t.get("name") for t in tasks["tasks"]]
    gather = next(i for i, t in enumerate(tasks["tasks"]) if "ansible.builtin.setup" in t)
    assert all(names.index(name) < gather for name in before), names
    # nothing before it reaches a node: no module of its own runs on them (set_fact, assert, debug, includes)
    local = ("ansible.builtin.set_fact", "ansible.builtin.assert", "ansible.builtin.debug", "ansible.builtin.include_role")
    assert all(any(k in t for k in local) or t.get("block") and all(any(k in b for k in local) for b in t["block"])
               for t in tasks["tasks"][:gather]), names[:gather]

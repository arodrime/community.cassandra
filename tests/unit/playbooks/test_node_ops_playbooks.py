from __future__ import (absolute_import, division, print_function)
__metaclass__ = type

# stop_nodes and restart_nodes: the nodes --limit keeps, their plan (node_ops_plan.yml: the rules of
# plugins/filter/cassandra_node_ops.py, tested there) before anything changes, the plays wired as the plan says:
# the nodes in their batches' order, a batch per serial step, the node operation engine with its action. Another
# playbook's target variables are refused, never ignored (the run would take every node). The refusals are run by
# ansible-playbook on local hosts (no node reached, no Cassandra); the rest rendered by Ansible.

import os
import subprocess

import pytest
import yaml

from ansible_collections.community.cassandra.plugins.filter.cassandra_node_ops import cassandra_node_ops_given
from ansible_collections.community.cassandra.tests.unit.collection_filters import load_collection_filters
from ansible_collections.community.cassandra.tests.unit.helpers import LOCAL, render, run_playbook

load_collection_filters()

TOP = os.path.join(os.path.dirname(__file__), "..", "..", "..")


def load(*path):
    with open(os.path.join(TOP, *path), encoding="utf-8") as f:
        return yaml.safe_load(f)


PLAN = load("roles", "cassandra_operation", "tasks", "node_ops_plan.yml")
PLAN_TASKS = dict((t["name"], t) for t in PLAN)
VARS = load("roles", "cassandra_operation", "vars", "main.yml")
ARGS = {"inventory": ["/inv/hosts.yml"], "default_inventory": "/etc/ansible/hosts", "hosts": "prod", "cwd": "/inv"}


def plays(name):
    return load("playbooks", name + ".yml")


@pytest.mark.parametrize("name, action", [("stop_nodes", "stop"), ("restart_nodes", "restart")])
def test_plays_in_order_and_wired(name, action):
    ps = plays(name)
    verb = "stop" if name == "stop_nodes" else "restart"
    assert [p.get("name") for p in ps] == ["Preflight", "Plan the " + verb, verb.capitalize() + " the nodes", "Summary"]
    # (another playbook's target refused by preflight's first plays, before anything)
    assert ps[0]["vars"]["_cassandra_preflight_target"] == "limit"
    assert ps[0]["vars"]["_cassandra_preflight_refused"] == "{{ _cassandra_node_ops_refused }}"
    assert ps[0]["vars"]["_cassandra_node_ops_operation"] == ps[1]["vars"]["_cassandra_node_ops_operation"] == name
    tasks_from = [t.get("ansible.builtin.include_role", {}).get("tasks_from") for t in ps[1]["tasks"]]
    assert "node_ops_plan.yml" in tasks_from
    run = ps[2]
    assert run["hosts"] == "cassandra_node_ops_order" and run["any_errors_fatal"] is True
    assert run["tasks"][-1]["ansible.builtin.include_role"]["tasks_from"] == "node_operation.yml"
    assert render(run["vars"]["cassandra_service_node_action"], cassandra_reboot=False) == action
    if name == "restart_nodes":
        assert render(run["vars"]["cassandra_service_node_action"], cassandra_reboot="true") == "reboot"
    # a batch at a time: the serial steps are the batches' sizes
    plan = {"batches": [["n1", "n5"], ["n2"]]}
    first = render(run["vars"]["_first"], hostvars={"n1": {"_cassandra_node_ops_plan": plan}},
                   groups={"cassandra_node_ops_order": ["n1", "n5", "n2"]})
    assert render(run["serial"], _first=first) == [2, 1]
    # nothing to do: no group, the play matches no host
    assert render(run["serial"], _first=render(run["vars"]["_first"], hostvars={"localhost": {}}, groups={})) == [1]
    assert render(run["vars"]["cassandra_service_node_batch"], cassandra_parallel="one") is False
    assert render(run["vars"]["cassandra_service_node_batch"], cassandra_parallel="rack") is True


def test_the_plan_notes_the_nodes_in_their_batches_order():
    note = PLAN_TASKS["Note the nodes in their order"]
    assert note["ansible.builtin.add_host"]["groups"] == "cassandra_node_ops_order"
    assert render(note["loop"], _cassandra_node_ops_plan={"batches": [["n5"], ["n3", "n4"]]}) == ["n5", "n3", "n4"]


def test_the_plan_reads_the_replication_and_asks_only_its_question():
    read = PLAN_TASKS["Read the ring and the keyspaces' replication"]
    assert read["vars"]["_cassandra_ring_replication"] is True
    screen = PLAN_TASKS["Show the plan and confirm the run"]
    assert screen["vars"]["cassandra_screen_question"] == "{{ _cassandra_node_ops_plan.question }}"
    for force in (PLAN_TASKS["Work out the plan"]["vars"]["_context"]["force"], VARS["_cassandra_node_ops_force"]):
        assert render(force, cassandra_rack_force="true") is True  # (its former name)
        assert render(force) is False


def test_stop_expects_the_nodes_it_stopped_down():
    run = plays("stop_nodes")[2]
    hostvars = {"n1": {"inventory_hostname": "n1", "cassandra_op_done": True, "_cassandra_preflight": {"ring_address": "10.0.0.1"}},
                "n2": {"inventory_hostname": "n2", "_cassandra_preflight": {"ring_address": "10.0.0.2"}},
                "n3": {"inventory_hostname": "n3", "_cassandra_preflight": {"ring_address": "10.0.0.3"}}}
    groups = {"cassandra_node_ops_order": ["n1", "n2", "n3"]}
    stopped = render(run["vars"]["_stopped"], hostvars=hostvars, groups=groups)
    assert stopped == ["n1"]

    def down_ok(first):
        return sorted(render(run["vars"]["cassandra_service_health_down_ok"], hostvars=hostvars, groups=groups,
                             ansible_play_batch=["n2"], _stopped=stopped, _first=first))
    assert down_ok({}) == ["10.0.0.1", "10.0.0.2"]
    # (a run again: the nodes down before it, left out of its batches, expected down too)
    assert down_ok({"_cassandra_node_ops_plan": {"down": ["10.0.0.9"]}}) == ["10.0.0.1", "10.0.0.2", "10.0.0.9"]
    restart = plays("restart_nodes")[2]["vars"]["cassandra_service_health_down_ok"]
    assert render(restart, _plan={"down": ["10.0.0.9"]}, ansible_play_batch=["n2"]) == ["10.0.0.9"]
    assert run["vars"]["cassandra_service_node_checks_after"] is False
    assert "cassandra_service_resume_hint" in run["vars"]  # (nothing to resume: run again)


def test_the_options_said_again():
    extra = VARS["_cassandra_node_ops_extra"]
    force = VARS["_cassandra_node_ops_force"]
    got = render(extra, _cassandra_node_ops_batches={"extra": {"cassandra_parallel": "rack"}}, cassandra_reboot="true",
                 _cassandra_node_ops_force=force, cassandra_rack_force=True)
    assert got == {"cassandra_parallel": "rack", "cassandra_force": "true", "cassandra_reboot": "true"}
    assert render(extra, _cassandra_node_ops_force=force) == {}


def said(lines):
    return " ".join(line.strip().rstrip("\\").strip() for line in lines)


def test_another_playbook_s_target_refused_with_its_limit():
    assert cassandra_node_ops_given({"cassandra_target_nodes": "", "cassandra_target_dc": None}) == []
    lines = cassandra_node_ops_given({"cassandra_target_nodes": "node3,node4"}, "restart_nodes", "prod", ARGS)
    assert lines[0] == "REFUSED  restart_nodes  prod  nothing was changed"
    assert lines[1].startswith("  Why:  -e cassandra_target_nodes=node3,node4: not read by restart_nodes")
    assert "not read by restart_nodes, its nodes are --limit's" in said(lines)
    assert said(lines[2:]).endswith("community.cassandra.restart_nodes -e cassandra_hosts=prod --limit node3,node4")
    lines = cassandra_node_ops_given({"cassandra_target_dc": "dc1", "cassandra_target_rack": "r2"}, "stop_nodes",
                                     "prod", ARGS)
    assert "--limit with the nodes of that datacenter or rack" in said(lines)
    # (stop_nodes without --limit: its way out never stops the whole cluster)
    lines = cassandra_node_ops_given({"cassandra_rolling_mode": "one"}, "stop_nodes", "prod", ARGS)
    assert "  WAY OUT  without it, --limit with the nodes to stop:" in lines
    assert said(lines).endswith("-e cassandra_hosts=prod --limit NODES")
    # (rolling_restart's mode: the parallelism said instead)
    lines = cassandra_node_ops_given({"cassandra_rolling_mode": "rack"}, "restart_nodes", "prod", ARGS)
    assert "rolling_restart's, restart_nodes takes cassandra_parallel" in said(lines)
    assert said(lines).endswith("-e cassandra_hosts=prod -e cassandra_parallel=rack")
    assert all(len(line) <= 79 for line in lines)


INVENTORY = """
[prod]
node1 cassandra_listen_address=192.0.2.1 cassandra_rack=r1
node2 cassandra_listen_address=192.0.2.2 cassandra_rack=r2
[prod:vars]
cassandra_cluster_name=prod
cassandra_seeds=192.0.2.1
"""


def run(tmp_path, playbook, *args):
    (tmp_path / "inventory").write_text(INVENTORY)
    env = dict(ANSIBLE_STDOUT_CALLBACK="community.cassandra.ops", ANSIBLE_HOST_KEY_CHECKING="0", ANSIBLE_FORCE_COLOR="0",
               PWD=str(tmp_path), COLUMNS="80")
    rc, out = run_playbook(["-i", "inventory"] + LOCAL + ["-e", "ansible_become=false", "-e", "cassandra_hosts=prod",
                                                          "community.cassandra." + playbook] + list(args),
                           env, ("ANSIBLE_CONFIG", "ANSIBLE_INVENTORY", "CASSANDRA_CLUSTER"), cwd=tmp_path,
                           stdin=subprocess.DEVNULL)
    assert "Traceback" not in out and "unhandled" not in out, out
    lines = out.splitlines()
    start = next(i for i, line in enumerate(lines) if line.startswith("REFUSED  "))
    block = []
    for line in lines[start:]:
        if not line.strip() or line.startswith("===="):
            break
        block.append(line)
    assert all(len(line) <= 79 for line in block), block
    return rc, block


@pytest.mark.playbook
@pytest.mark.parametrize("playbook", ["stop_nodes", "restart_nodes"])
@pytest.mark.parametrize("args, why", [
    (["-e", "cassandra_target_nodes=node2"], "  Why:  -e cassandra_target_nodes=node2: not read by"),
    (["-e", "cassandra_target_dc=dc1", "--limit", "node2"], "  Why:  -e cassandra_target_dc=dc1: not read by"),
])
def test_another_playbook_s_target_refused_before_anything(tmp_path, playbook, args, why):
    rc, block = run(tmp_path, playbook, *args)
    assert rc != 0
    assert block[0] == "REFUSED  %s  prod  nothing was changed" % playbook
    assert block[1].startswith(why), block
    assert any(line.startswith("  WAY OUT") for line in block), block


@pytest.mark.parametrize("name", ["start_nodes", "restart_nodes"])
def test_the_progress_file_is_never_rolling_restart_s(name):
    # (rolling_restart's resume takes the latest <cluster>-restart-*.done: a restart_nodes file is not one)
    import fnmatch
    progress = load("roles", "cassandra_operation", "tasks", "progress.yml")[0]
    task = next(t for p in plays(name) for t in p.get("tasks", [])
                if t.get("ansible.builtin.include_role", {}).get("tasks_from") == "progress.yml")
    prefix = render(progress["vars"]["_prefix"].replace("lookup('community.cassandra.cassandra_hosts')", "'prod'"),
                    **dict({"cassandra_service_node_action": "restart"}, **task["vars"]))
    assert prefix.startswith("prod-%s-" % name)
    for action in ("restart", "reboot", "start"):
        assert not fnmatch.fnmatch(prefix + "20261207T101010.done", "prod-%s-*.done" % action)


@pytest.mark.playbook
def test_another_playbook_s_target_in_the_inventory_is_theirs(tmp_path):
    # (only -e is refused: an inventory's cassandra_rolling_mode is rolling_restart's setting)
    (tmp_path / "inventory").write_text(INVENTORY + "cassandra_rolling_mode=rack\n")
    env = dict(ANSIBLE_STDOUT_CALLBACK="community.cassandra.ops", ANSIBLE_HOST_KEY_CHECKING="0", ANSIBLE_FORCE_COLOR="0",
               PWD=str(tmp_path), COLUMNS="80")
    rc, out = run_playbook(["-i", "inventory"] + LOCAL + ["-e", "ansible_become=false", "-e", "cassandra_hosts=prod",
                                                          "community.cassandra.restart_nodes", "--check"],
                           env, ("ANSIBLE_CONFIG", "ANSIBLE_INVENTORY", "CASSANDRA_CLUSTER"), cwd=tmp_path,
                           stdin=subprocess.DEVNULL)
    assert "cassandra_rolling_mode" not in out and "not read by restart_nodes" not in out, out
    assert "Checking the cluster (2 nodes)..." in out, out  # (past the refusal, preflight's checks of the nodes)


def test_the_seeds_judged_only_when_the_play_holds_every_node():
    # (under --limit, the other nodes' seed facts are not read: no "every seed would be down" from a part)
    seeds = PLAN_TASKS["Work out the plan"]["vars"]["_context"]["seeds"]
    hostvars = {"n1": {"inventory_hostname": "n1", "_cassandra_service_is_seed": True},
                "n2": {"inventory_hostname": "n2", "_cassandra_service_is_seed": False},
                "n3": {"inventory_hostname": "n3"}}
    assert render(seeds, _nodes=["n1", "n2", "n3"], hostvars=hostvars, ansible_play_hosts=["n1", "n2", "n3"]) == ["n1"]
    assert render(seeds, _nodes=["n1", "n2", "n3"], hostvars=hostvars, ansible_play_hosts=["n1"]) == []


def test_the_replication_read_only_with_keyspaces_in_cqlsh_s_answer():
    found = load("roles", "cassandra_operation", "tasks", "ring_read.yml")
    read = next(t for t in found if t["name"] == "Keep it")["vars"]["_this"]
    row = '{"keyspace_name": "system_auth", "replication": {"class": "NetworkTopologyStrategy", "dc1": "3"}}'
    for out, rc, expected in (("", 0, False), ("Warning: no rows\n", 0, False), (row + "\n", 0, True), (row, 1, False)):
        got = render(read["replication_read"], _cassandra_ring_tables={"rc": rc, "out": out},
                     _cassandra_ring_replication=True)
        assert got is expected, (out, rc)


def test_a_node_that_fails_cqlsh_is_passed_for_the_next_one():
    # (audit 2026-12-08: a resume read from a drained node, its native transport off: the next node answers cqlsh;
    # 3 nodes at most, a wrong login failing on all; fewer nodes: the first ring read, its replication not read)
    task = next(t for t in load("roles", "cassandra_operation", "tasks", "ring_read.yml") if t["name"] == "Keep it")
    keep, tried = task["ansible.builtin.set_fact"], task["vars"]["_tried"]
    failed, read = {"from": "n1", "replication_read": False}, {"from": "n2", "replication_read": True}

    def kept(name, this, fallback, replication=True, candidate="n2"):
        t = render(tried, _cassandra_ring_fallback=fallback, _cassandra_ring_candidate=candidate)
        return render(keep[name], _this=this, _tried=t, _cassandra_ring_fallback=fallback,
                      _cassandra_ring_replication=replication)
    assert kept("_cassandra_ring_found", failed, {}, candidate="n1") == {}
    assert kept("_cassandra_ring_fallback", failed, {}, candidate="n1") == dict(failed, cqlsh_on=["n1"])
    first = dict(failed, cqlsh_on=["n1"])
    assert kept("_cassandra_ring_found", read, first) == dict(read, cqlsh_on=["n1", "n2"])
    assert kept("_cassandra_ring_fallback", read, first) == dict(failed, cqlsh_on=["n1", "n2"])
    # (the third failure kept: the refusal names the three)
    third = dict(failed, from_="n3")
    assert kept("_cassandra_ring_found", third, dict(failed, cqlsh_on=["n1", "n2"]), candidate="n3") == dict(
        third, cqlsh_on=["n1", "n2", "n3"])
    # (start_nodes reads gc_grace: a ring read is kept whatever cqlsh did)
    assert kept("_cassandra_ring_found", failed, {}, replication=False, candidate="n1") == dict(failed, cqlsh_on=["n1"])
    ring = PLAN_TASKS["Work out the plan"]["vars"]["_ring"]
    hostvars = {"n1": {"_cassandra_ring_found": {}, "_cassandra_ring_fallback": first}}
    assert render(ring, hostvars=hostvars, ansible_play_hosts=["n1"]) == first
    assert PLAN_TASKS["Work out the plan"]["vars"]["_context"]["cqlsh_on"] == "{{ _ring.cqlsh_on | default([]) }}"


def test_a_stop_keeps_the_unit_as_the_inventory_says_unless_rebooted():
    stop = next(t for t in load("roles", "cassandra_operation", "tasks", "action_stop.yml") if t["name"] == "Stop Cassandra")
    enabled = stop["vars"]["cassandra_service_enabled"]
    host = {"n1": {"cassandra_service_enabled": False}}
    assert render(enabled, cassandra_reboot=False, hostvars=host, inventory_hostname="n1") is False
    assert render(enabled, cassandra_reboot=False, hostvars={"n1": {}}, inventory_hostname="n1") is True
    assert render(enabled, cassandra_reboot="true", hostvars={"n1": {}}, inventory_hostname="n1") is False


def test_nothing_to_do_says_each_node_on_its_line():
    task = PLAN_TASKS["Say there is nothing to do"]
    text = render(task["ansible.builtin.debug"]["msg"], _cassandra_node_ops_operation="stop_nodes",
                  _cluster="prod", _nl="\n", _cassandra_node_ops_plan={"skipped": ["node3", "node4"]})
    assert text.splitlines() == ["NOTHING TO DO  stop_nodes  prod", "  node3  already down, nothing to stop",
                                 "  node4  already down, nothing to stop"]


def test_restart_nodes_resumes_with_its_parallelism():
    # (owner, 2026-12-08: the resume's command keeps cassandra_parallel)
    run = plays("restart_nodes")[2]["vars"]
    got = render(run["cassandra_service_resume_extra"],
                 _cassandra_node_ops_extra={"cassandra_parallel": "rack", "cassandra_reboot": "true"})
    assert got == {"cassandra_parallel": "rack", "cassandra_reboot": "true"}
    # the batch a resume starts with expects its nodes left down down; the later batches do not
    plan = {"down": ["10.0.0.9"], "resumed": ["node3", "node4"], "resumed_down": ["10.0.0.3", "10.0.0.4"]}
    first = render(run["cassandra_service_health_down_ok"], _plan=plan, ansible_play_batch=["node3", "node4"])
    later = render(run["cassandra_service_health_down_ok"], _plan=plan, ansible_play_batch=["node1", "node2"])
    assert first == ["10.0.0.9", "10.0.0.3", "10.0.0.4"] and later == ["10.0.0.9"]
    assert render(run["cassandra_service_resume_hosts"], _first={"_cassandra_node_ops_plan": plan}) == ["node3", "node4"]


def test_the_engine_resumes_each_node_the_playbook_names():
    tasks = load("roles", "cassandra_operation", "tasks", "node_operation.yml")
    block_vars = [t for t in tasks if "block" in t][0]["vars"]
    candidate = block_vars["_cassandra_resume_candidate"]
    first = render(block_vars["_cassandra_first_not_done"], ansible_play_hosts_all=["node3", "node4", "node1"],
                   cassandra_progress_done=[])
    base = dict(cassandra_rolling_resume=True, cassandra_service_node_action="restart", _cassandra_first_not_done=first)
    assert render(candidate, inventory_hostname="node4", cassandra_service_resume_hosts=["node3", "node4"], **base)
    assert not render(candidate, inventory_hostname="node1", cassandra_service_resume_hosts=["node3", "node4"], **base)
    # (none named: the first node not done, as rolling_restart resumes)
    assert render(candidate, inventory_hostname="node3", **base)
    assert not render(candidate, inventory_hostname="node4", **base)


def test_a_failed_start_said_once_by_its_rescue():
    # (the start's own failure not printed raw before the rescue's verdict: the callback's rescued flag)
    tasks = load("roles", "cassandra_operation", "tasks", "action_start.yml")
    block = next(t for t in tasks if "rescue" in t)
    assert block["vars"]["cassandra_output_rescued"] is True

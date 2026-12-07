from __future__ import (absolute_import, division, print_function)
__metaclass__ = type

# start_nodes: the nodes --limit keeps, a parallelism not known refused before anything is read or started (the
# tables of plugins/filter/cassandra_node_ops.py, tested there); the plays wired as the plan says: the nodes to start in
# their order, a batch per serial step, the node operation engine with its start action. The refusals are run by
# ansible-playbook on local hosts (no node reached, no Cassandra); the rest rendered by Ansible.

import os
import re
import subprocess

import pytest
import yaml

from ansible_collections.community.cassandra.tests.unit.collection_filters import load_collection_filters
from ansible_collections.community.cassandra.tests.unit.helpers import LOCAL, render, run_playbook

load_collection_filters()

TOP = os.path.join(os.path.dirname(__file__), "..", "..", "..")


def load(*path):
    with open(os.path.join(TOP, *path), encoding="utf-8") as f:
        return yaml.safe_load(f)


PLAYS = load("playbooks", "start_nodes.yml")
FIND = next(p for p in PLAYS if p["name"] == "Find the nodes to start and why they are down")
START = next(p for p in PLAYS if p["name"] == "Start the nodes")
TASKS = dict((t["name"], t) for t in FIND["tasks"])
NODE_OP = load("roles", "cassandra_operation", "tasks", "node_operation.yml")


def test_plays_in_order():
    assert [p["name"] for p in PLAYS] == ["Check the cluster's group", "Find the nodes to start and why they are down",
                                          "Start the nodes", "Summary"]
    assert PLAYS[0]["vars"]["_cassandra_preflight_target"] == "limit"
    assert FIND["vars"]["_cassandra_preflight_target"] == "limit"


def test_the_start_play_runs_the_plan_in_its_batches():
    note = TASKS["Note the nodes to start"]
    assert note["ansible.builtin.add_host"]["groups"] == START["hosts"] == "cassandra_start_order"
    plan = {"batches": [["n5"], ["n3", "n4"]]}
    assert render(note["loop"], _cassandra_start_plan=plan) == ["n5", "n3", "n4"]
    hostvars = {"n5": {"_cassandra_start_plan": plan}}
    assert render(START["serial"], _first=render(START["vars"]["_first"], hostvars=hostvars,
                                                 groups={"cassandra_start_order": ["n5", "n3", "n4"]})) == [1, 2]
    assert START["any_errors_fatal"] is True
    assert START["vars"]["cassandra_service_node_action"] == "start"
    assert START["tasks"][-1]["ansible.builtin.include_role"]["tasks_from"] == "node_operation.yml"


def test_the_batch_alone_is_judged_after_its_start():
    variables = dict(START["vars"], ansible_play_batch=["n3"], groups={"cassandra_start_order": ["n3", "n4"]},
                     _cassandra_start_plan={"addresses": ["10.0.0.1", "10.0.0.3", "10.0.0.4"], "down_hosts": ["n9"]},
                     hostvars={"n3": {"inventory_hostname": "n3", "_cassandra_preflight": {"ring_address": "10.0.0.3"}},
                               "n4": {"inventory_hostname": "n4"}})
    assert render("{{ cassandra_service_health_any_ok }}", **variables) == ["10.0.0.1", "10.0.0.4"]
    # not read from: the nodes seen down in the plan, the targets not started yet
    assert render("{{ _cassandra_health_not_peers }}", **variables) == "n9,n4"


def test_node_operation_start_takes_no_check_before_and_is_down_before():
    block = next(t for t in NODE_OP if t.get("block"))
    before = next(t for t in block["block"] if t["name"] == "Check the cluster before touching this node")
    assert before["when"] == "cassandra_service_node_action != 'start'"
    assert render(block["vars"]["_cassandra_down_node"], _cassandra_resumed_node=False,
                  cassandra_service_node_action="start") is True


def test_the_progress_file_is_named_after_the_limit():
    task = TASKS["Set up the progress file"]
    key = render(task["vars"]["_cassandra_progress_key"], ansible_limit="n3")
    other = render(task["vars"]["_cassandra_progress_key"], ansible_limit="n4")
    assert re.match(r"^[0-9a-f]{8}$", key) and key != other
    assert task["vars"]["cassandra_service_node_action"] == "start"


INVENTORY = """
[prod]
node1 cassandra_listen_address=192.0.2.1 cassandra_rack=r1
node2 cassandra_listen_address=192.0.2.2 cassandra_rack=r2
node3 cassandra_listen_address=192.0.2.3 cassandra_rack=r3
[prod:vars]
cassandra_cluster_name=prod
cassandra_seeds=192.0.2.1
"""


def run(tmp_path, *args):
    (tmp_path / "inventory").write_text(INVENTORY)
    env = dict(ANSIBLE_STDOUT_CALLBACK="community.cassandra.ops", ANSIBLE_HOST_KEY_CHECKING="0", ANSIBLE_FORCE_COLOR="0",
               PWD=str(tmp_path), COLUMNS="80")
    rc, out = run_playbook(["-i", "inventory"] + LOCAL + ["-e", "ansible_become=false", "-e", "cassandra_hosts=prod",
                                                          "community.cassandra.start_nodes"] + list(args),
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
@pytest.mark.parametrize("args, why", [
    (["-e", "cassandra_parallel=fast"], "  Why:  cassandra_parallel is fast: not one of"),
    (["-e", "cassandra_parallel=fast", "--limit", "node2"], "  Why:  cassandra_parallel is fast: not one of"),
    # (another playbook's target: never ignored, the run would take every node)
    (["-e", "cassandra_target_nodes=node2"], "  Why:  -e cassandra_target_nodes=node2: not read by start_nodes,"),
    (["-e", "cassandra_target_dc=dc1", "--limit", "node2"], "  Why:  -e cassandra_target_dc=dc1: not read by"),
])
def test_refused_before_anything_is_read(tmp_path, args, why):
    rc, block = run(tmp_path, *args)
    assert rc != 0
    assert block[0] == "REFUSED  start_nodes  prod  nothing was changed"
    assert block[1].startswith(why), block
    assert any(line.startswith("  WAY OUT") for line in block), block


@pytest.mark.parametrize("version, seconds", [("4.0.13", 7200), ("50x", 10800), ("4.1.5", 10800)])
def test_the_hint_window_in_seconds_on_every_version(version, seconds):
    expr = TASKS["Work out the plan"]["vars"]["_context"]["hint_window"]
    assert render(expr, cassandra_version=version, cassandra_max_hint_window_in_ms=7200000,
                  cassandra_max_hint_window="3h") in (seconds, str(seconds))  # (text on ansible-core 2.16)


def test_the_plan_takes_numbers_given_as_text():
    # (ansible-core 2.16: a fact's number templated back as text)
    from ansible_collections.community.cassandra.plugins.filter.cassandra_node_ops import cassandra_start_plan
    ring = {"dc1": {"nodes": [{"address": "10.0.0.1", "rack": "r1", "status": "U", "state": "N"},
                              {"address": "10.0.0.3", "rack": "r1", "status": "D", "state": "N"}]}}
    plan = cassandra_start_plan(["n3"], {"n3": {"running": False, "down_for": 20000, "evidence": [], "disk": [], "read": True}}, ring,
                                {"n3": "10.0.0.3"}, hint_window="10800", gc_grace="864000", cluster="prod", scope="n3")
    assert plan["start"] == ["n3"] and plan["next"]


def test_nothing_to_start_leaves_the_start_play_without_a_group():
    # (no node added to cassandra_start_order: its serial still renders, the play matches no host)
    first = render(START["vars"]["_first"], hostvars={"localhost": {}}, groups={"all": []})
    assert render(START["serial"], _first=first) == [1]


def test_the_summary_play_loads_the_run_command_before_its_lines():
    # (e2e: the lines after the summary named the start_nodes command with _cassandra_run_command_args undefined)
    summary = next(p for p in PLAYS if p["name"] == "Summary")
    names = [t["name"] for t in summary["tasks"]]
    load_task = summary["tasks"][names.index("Load the cassandra_operation defaults")]
    assert load_task["ansible.builtin.include_role"] == {
        "name": "community.cassandra.cassandra_operation", "tasks_from": "defaults.yml", "public": True}
    assert names.index("Load the cassandra_operation defaults") < names.index("Say the other nodes not UN, and what is left to do")

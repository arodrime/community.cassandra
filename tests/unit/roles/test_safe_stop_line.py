# Copyright: Contributors to the community.cassandra collection
# GNU General Public License v3.0+ (see COPYING or https://www.gnu.org/licenses/gpl-3.0.txt)
"""A rolling operation leaves a moment to stop safely: its node recorded done in the progress file (a resume goes
on from the next one), a 5 s pause before the next node's turn (Ctrl+C, then A), said as one of our stops with its
way out; not after the last node, not under --check, not for a batch, not for a node the interrupted run did."""

from __future__ import absolute_import, division, print_function
__metaclass__ = type

import os

import yaml

from ansible_collections.community.cassandra.plugins.filter.cassandra_summary import cassandra_stop_block
from ansible_collections.community.cassandra.tests.unit.helpers import render

TOP = os.path.join(os.path.dirname(__file__), "..", "..", "..")
with open(os.path.join(TOP, "roles", "cassandra_operation", "tasks", "node_operation.yml"), encoding="utf-8") as f:
    TASKS = yaml.safe_load(f)
NAMES = [t["name"] for t in TASKS]
STOP = TASKS[NAMES.index("Leave a moment to stop safely")]
PAUSE = STOP["block"][0]["ansible.builtin.pause"]


def variables(host, done=(), **extra):
    found = dict(STOP["vars"], inventory_hostname=host, ansible_play_hosts_all=["n1", "n2", "n3"],
                 cassandra_progress_done=list(done), cassandra_progress_file="/p.done", ansible_check_mode=False)
    found.update(extra)
    return found


def paused(host, done=(), **extra):
    found = variables(host, done, **extra)
    return render(PAUSE["prompt"], **found) if all(render("{{ %s }}" % w, **found) for w in STOP["when"]) else None


def test_after_the_node_block_its_own_block_and_rescue():
    assert NAMES.index("Leave a moment to stop safely") == len(NAMES) - 1
    assert PAUSE["seconds"] == 5 and STOP["vars"]["cassandra_output_rescued"] is True
    assert STOP["rescue"][0]["ansible.builtin.fail"]


def test_said_for_each_node_but_the_last():
    assert paused("n1") == "n1 done; stopping here is safe (Ctrl+C, then A)"
    assert paused("n2", done=["n3"]) is None  # (a resume: n3 done, n2 the last to do)
    assert paused("n1", done=["n1"]) is None  # (done by the interrupted run: skipped, no pause)
    assert paused("n3") is None


def test_not_under_check_nor_for_a_batch():
    assert paused("n1", ansible_check_mode=True) is None
    assert paused("n1", cassandra_service_node_batch=True) is None
    # (audit r1 A: move_node, topology, sync_clocks, add_node say to run them again, no resume)
    assert paused("n1", cassandra_service_resume_hint="run move_node again") is None


def test_the_stop_is_ours_with_the_resume():
    rescue = STOP["rescue"][0]["vars"]
    asked = render(rescue["_asked"], **dict(variables("n1"), _nl="\n"))
    results = [{"node": "n1", "result": "restart done in 40s", "stage": "after"},
               {"node": "n2", "result": "not reached", "stage": "before"}]
    lines = cassandra_stop_block(results, "n1", asked, operation="rolling_restart", action="restart", cluster="c1",
                                 progress_file="/p.done")
    assert lines[0] == "STOPPED  rolling_restart  c1  at n1", lines
    assert "-e cassandra_rolling_resume=true" in "\n".join(lines), lines


def test_the_resume_keeps_the_limit_and_the_run_targets():
    # (audit r2 A: decommission_node's targets, upgrade's phase, --limit: kept, the resume not refused)
    rescue = STOP["rescue"][0]
    assert "'limit': ansible_limit | default('')" in rescue["vars"]["_stop"]
    values = render(rescue["vars"]["_values"], **dict(rescue["vars"], cassandra_target_nodes="n4"))
    assert values == ["", "", "n4", ""], values
    asked = "stopped as asked, n2 not touched\nWAY OUT  resume"
    lines = cassandra_stop_block([{"node": "n1", "result": "decommission done in 40s", "stage": "after"}], "n1", asked,
                                 operation="decommission_node", action="decommission", limit="n1,n4",
                                 targets=dict(zip(rescue["vars"]["_names"], values)))
    command = " ".join(line.strip().rstrip("\\") for line in lines)
    assert "--limit n1,n4 -e cassandra_target_nodes=n4 -e cassandra_rolling_resume=true" in " ".join(command.split()), lines

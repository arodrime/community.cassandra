from __future__ import (absolute_import, division, print_function)
__metaclass__ = type

import pytest

from ansible_collections.community.cassandra.plugins.filter.cassandra_node_ops import (
    cassandra_gc_grace,
    cassandra_down_plan,
    cassandra_node_batches,
    cassandra_ring_addresses,
    cassandra_start_diagnosis,
    cassandra_start_done,
    cassandra_start_plan,
    parse_duration,
)
from ansible_collections.community.cassandra.plugins.filter.cassandra_screen import cassandra_screen

# prod: dc1 racks r1 (node1, node2), r2 (node3, node4); dc2 rack r1 (node5, node6); node1 and node5 seeds
HOSTS = ["node1", "node2", "node3", "node4", "node5", "node6"]
RACKS = {"node1": ["dc1", "r1"], "node2": ["dc1", "r1"], "node3": ["dc1", "r2"], "node4": ["dc1", "r2"],
         "node5": ["dc2", "r1"], "node6": ["dc2", "r1"]}
ADDRESSES = dict(("10.0.0.%d" % i, "node%d" % i) for i in range(1, 7))
ARGS = {"inventory": ["/inv/hosts.yml"], "default_inventory": "/etc/ansible/hosts", "hosts": "prod", "cwd": "/inv"}
CMD = "ansible-playbook -i hosts.yml community.cassandra.start_nodes -e cassandra_hosts=prod"


def batches(parallel="one", targets=None, **kw):
    kw.setdefault("seeds", ["node1", "node5"])
    return cassandra_node_batches(HOSTS if targets is None else targets, RACKS, parallel=parallel, cluster="prod",
                                  command_args=ARGS, hosts=HOSTS, **kw)


def said(lines):
    """The lines as one text: each stripped, a command's " \\" at a line end dropped."""
    return " ".join(line.strip().rstrip("\\").strip() for line in lines)


def width_ok(lines):
    assert all(len(line) <= 79 for line in lines), lines


# --- the batches ----------------------------------------------------------------------------------------------

@pytest.mark.parametrize("parallel, expected", [
    ("one", [["node1"], ["node5"], ["node2"], ["node3"], ["node4"], ["node6"]]),
    ("rack", [["node1", "node2"], ["node5", "node6"], ["node3", "node4"]]),
    ("dc", [["node1", "node2", "node3", "node4"], ["node5", "node6"]]),
    ("all", [["node1", "node5", "node2", "node3", "node4", "node6"]]),
    # (one node, one rack of each DC together: never one node of each rack, two replicas of a range down)
    ("node_per_dc", [["node1", "node5"], ["node2", "node6"], ["node3"], ["node4"]]),
    ("rack_per_dc", [["node1", "node2", "node5", "node6"], ["node3", "node4"]]),
])
def test_parallels(parallel, expected):
    b = batches(parallel)
    assert b["refusal"] == [] and b["batches"] == expected
    assert b["extra"] == ({} if parallel == "one" else {"cassandra_parallel": parallel})


def test_the_seeds_first_only_when_given():
    assert batches(targets=["node2", "node5"])["targets"] == ["node5", "node2"]
    assert batches(targets=["node2", "node5"], seeds=None)["targets"] == ["node2", "node5"]


def test_the_scope_says_whether_the_whole_cluster():
    # (owner, 2026-12-04: no --limit is the whole cluster, said on the plan)
    assert batches()["scope"] == "every node of the cluster (no --limit)"
    assert batches(limit="prod")["scope"] == "every node of the cluster"
    assert batches(targets=["node3", "node4"], limit="node3,node4")["scope"] == "node3, node4 (--limit)"


def test_a_parallelism_not_known_refused_with_the_default():
    lines = batches("fast", limit="node3")["refusal"]
    assert lines[0] == "REFUSED  start_nodes  prod  nothing was changed"
    assert lines[1:3] == ["  Why:  cassandra_parallel is fast: not one of",
                          "        one, rack, dc, all, node_per_dc, rack_per_dc"]
    assert lines[3] == "  WAY OUT  one node at a time (the default):"
    assert "--limit node3" in said(lines[4:]) and "cassandra_parallel" not in said(lines[4:])
    width_ok(lines)
    assert batches("")["batches"][0] == ["node1"]  # (empty: the default)


# --- can they go down (stop_nodes, restart_nodes) ------------------------------------------------------------

def ring(**states):
    """prod's ring, every node UN unless states says (node3="DN")."""
    out = {}
    for i, host in enumerate(HOSTS, 1):
        dc, rack = RACKS[host]
        state = states.get(host, "UN")
        out.setdefault(dc, {"nodes": []})["nodes"].append(
            {"address": "10.0.0.%d" % i, "rack": rack, "status": state[0], "state": state[1]})
    return out


RING_ADDRESSES = dict((h, a) for a, h in ADDRESSES.items())
# app: RF 2 in each DC (dc1: 2 racks); system_auth: RF 3 in dc1 (more replicas than racks: placed by node)
KEYSPACES = {"app": {"class": "NetworkTopologyStrategy", "rf": {"dc1": 2, "dc2": 2}},
             "system_auth": {"class": "NetworkTopologyStrategy", "rf": {"dc1": 3}}}


def down_plan(the_batches, operation="restart_nodes", the_ring=None, **kw):
    return cassandra_down_plan(the_batches, kw.pop("keyspaces", KEYSPACES), ring() if the_ring is None else the_ring,
                               RING_ADDRESSES, operation=operation, cluster="prod", command_args=ARGS,
                               seen_from="node1", names=ADDRESSES, hosts=HOSTS, how=kw.pop("how", "one node at a time"),
                               scope="node3 (--limit)", **kw)


# RF 3 in dc1 only: one node of dc1 down at a time is safe
SAFE = {"app": {"class": "NetworkTopologyStrategy", "rf": {"dc1": 3}}}


def quorum(p):
    """The danger tier's WARNING block: its text lines."""
    blocks = [w for w in p["screen"]["warnings"] if w["label"] == "quorum"]
    return blocks[0]["text"] if blocks else []


# (owner, 2026-12-08: a healthy cluster at low parallelism goes on; quorum lost asks; a node down stops)
def test_restart_one_node_at_a_time_asks_nothing():
    p = down_plan([["node3"], ["node4"]], limit="node3,node4", keyspaces=SAFE)
    assert p["refusal"] == [] and p["batches"] == [["node3"], ["node4"]] and p["question"] == ""
    assert p["screen"]["warnings"] == []
    text = cassandra_screen(p["screen"])
    assert text.startswith("RESTART NODES  node3, node4 of prod")
    assert "target: node3 (--limit)" in text and "the ring read from node1" in text
    width_ok(text.splitlines())


def test_a_single_replica_of_rf_2_asks():
    # (RF 2: one replica down, LOCAL_QUORUM fails for its data: the danger tier, no force needed)
    p = down_plan([["node3"]], limit="node3")
    assert p["refusal"] == [] and p["batches"] == [["node3"]]
    assert p["question"] == "Restart node3, one node at a time?"
    assert quorum(p)[0] == "1 node down at once: reads and writes at LOCAL_QUORUM can fail"
    assert "app has 2 replicas in dc1: LOCAL_QUORUM fails for the data of node3" in quorum(p)
    width_ok(cassandra_screen(p["screen"]).splitlines())


def test_a_stock_simple_keyspace_is_only_a_note():
    p = down_plan([["node3"]], keyspaces=dict(SAFE, system_traces={"class": "SimpleStrategy", "rf": {"*": 2}}))
    assert p["question"] == "" and [w["label"] for w in p["screen"]["warnings"]] == ["replicas"]


def test_a_batch_with_too_many_replicas_asks_with_its_impact():
    # (system_auth RF 3 in dc1, 2 racks for 3 replicas: two nodes of dc1 down together hold 2 of a range)
    p = down_plan([["node1", "node2"]], parallel="rack", limit="node1,node2", how="one rack at a time")
    assert p["refusal"] == [] and p["batches"] == [["node1", "node2"]]
    assert p["question"] == "Restart node1, node2, one rack at a time?"
    assert "system_auth: RF 3 in dc1, up to 2 replicas of a range down (node1, node2); LOCAL_QUORUM needs 2 of" \
           " 3 up" in quorum(p)
    text = cassandra_screen(p["screen"])
    assert "WARNING" in text and "2 nodes down at once" in text
    width_ok(text.splitlines())


def test_a_node_down_elsewhere_stops_the_run_unless_forced():
    p = down_plan([["node3"]], the_ring=ring(node1="DN"))
    lines = p["refusal"]
    assert lines[0] == "REFUSED  restart_nodes  prod  nothing was changed" and p["batches"] == []
    assert "  Why:  node1 (10.0.0.1) is DN: the cluster is not healthy" in lines
    assert "    1. start it first:" in lines and "    2. then run again:" in lines
    assert "    3. or go on with it down:" in lines
    text = said(lines)
    assert "community.cassandra.start_nodes -e cassandra_hosts=prod --limit node1" in text
    assert "-e cassandra_force=true" in text
    width_ok(lines)
    # forced: node1 counted down by the judgement, the danger tier then
    p = down_plan([["node3"]], the_ring=ring(node1="DN"), force=True)
    assert p["refusal"] == [] and p["question"]
    assert "app: RF 2 in dc1, up to 2 replicas of a range down (node1, node3); LOCAL_QUORUM needs 2 of 2" \
           " up" in quorum(p)
    assert p["screen"]["warnings"][0] == {"label": "cassandra_force", "text": "goes on with node1 down"}


def test_a_node_down_stops_the_run_even_when_it_adds_no_risk():
    # (node6 down in dc2, the run restarts a node of dc1, app in dc1 only: stopped all the same)
    lines = down_plan([["node3"]], the_ring=ring(node6="DN"), keyspaces=SAFE)["refusal"]
    assert "  Why:  node6 (10.0.0.6) is DN: the cluster is not healthy" in lines
    p = down_plan([["node3"]], the_ring=ring(node6="DN"), keyspaces=SAFE, force=True)
    assert p["refusal"] == [] and p["question"] == "" and p["down"] == ["10.0.0.6"]


def test_a_node_down_outside_the_inventory_named_in_the_step():
    # (a ring address the inventory has no host for: no start_nodes command for it, the step names it)
    the_ring = ring()
    the_ring["dc1"]["nodes"].append({"address": "10.0.0.9", "rack": "r1", "status": "D", "state": "N"})
    lines = down_plan([["node1"]], the_ring=the_ring)["refusal"]
    assert "1. start 10.0.0.9 by hand (not in the inventory):" in said(lines)
    assert "2. then run again:" in said(lines)
    width_ok(lines)
    assert "community.cassandra.start_nodes" not in said(lines)


def test_stop_s_own_targets_down_are_its_run_again():
    # (stop_nodes run again: its target already down left out, never "start it first"; the rest judged with it)
    p = down_plan([["node1", "node3"]], operation="stop_nodes", the_ring=ring(node1="DN"), limit="node1,node3")
    assert p["refusal"] == [] and p["skipped"] == ["node1"] and p["batches"] == [["node3"]]
    assert "app: RF 2 in dc1, up to 2 replicas of a range down (node1, node3); LOCAL_QUORUM needs 2 of 2" \
           " up" in quorum(p)
    assert p["question"].startswith("Stop node3, ")


def test_the_replication_not_read_and_a_node_down_both_said():
    lines = down_plan([["node3"]], the_ring=ring(node2="DN"), keyspaces={}, keyspaces_read=False)["refusal"]
    text = said(lines)
    assert "node2 (10.0.0.2) is DN: the cluster is not healthy" in text
    assert "the keyspaces' replication is not read (cqlsh on node1 failed)" in text
    assert "check cqlsh on node1, then run again:" in text and "or go on with it down:" in text
    width_ok(lines)


def test_stop_never_starts_its_own_target_first():
    # (node1, a target already down, left out of the start; node6 started first)
    lines = down_plan([["node1", "node5"]], operation="stop_nodes", the_ring=ring(node1="DN", node6="DN"),
                      limit="node1,node5")["refusal"]
    assert "community.cassandra.start_nodes -e cassandra_hosts=prod --limit node6" in said(lines)
    assert "node1 (10.0.0.1)" not in said(lines)


def test_the_impact_of_every_batch_said():
    p = down_plan([["node1", "node2"], ["node5", "node6"], ["node3", "node4"]], parallel="rack")
    assert quorum(p)[0] == "2 nodes down at once: datacenter dc2 is unavailable"
    p = down_plan([["node1", "node2", "node3", "node4"], ["node5", "node6"]], parallel="dc")
    assert quorum(p)[0] == "4 nodes down at once: datacenters dc1, dc2 are unavailable, one at a time"
    width_ok(cassandra_screen(p["screen"]).splitlines())


def test_the_impact_counts_the_nodes_down_already():
    # (stopping dc1 with node6 down, forced: dc2 is left with node5 only, then down too: the whole cluster)
    p = down_plan([["node1", "node2", "node3", "node4", "node5"]], operation="stop_nodes", the_ring=ring(node6="DN"),
                  force=True)
    assert quorum(p)[0] == "5 nodes down together, node6 down already: the whole cluster is unavailable"


def test_dc_and_all_always_ask():
    # (a datacenter or every node at once: the WARNING and the question, even when the replicas allow it)
    p = down_plan([["node5", "node6"]], parallel="dc", keyspaces=SAFE, how="one datacenter at a time")
    assert p["question"] and quorum(p)[0] == "2 nodes down at once: datacenter dc2 is unavailable"
    p = down_plan([["node3"]], parallel="all", keyspaces=SAFE, how="every node at once")
    assert p["question"] == "Restart node3, every node at once?"
    # (audit 2026-12-08: nothing lost, said so, never "LOCAL_QUORUM can fail")
    assert quorum(p) == ["1 node down at once: no keyspace loses LOCAL_QUORUM"]


def test_stop_one_at_a_time_says_its_nodes_down_together():
    # (audit 2026-12-08: stop_nodes' nodes stay down, never "at once" against "one node at a time")
    p = down_plan([["node1"], ["node2"]], operation="stop_nodes")
    assert quorum(p)[0].startswith("2 nodes down together") and p["question"].endswith("one node at a time?")


def test_quorum_failing_already_is_only_a_note():
    # (RF 3 in dc2 of 2 nodes: LOCAL_QUORUM fails already, a run changes nothing for it: no question)
    p = down_plan([["node3"]], keyspaces=dict(SAFE, wide={"class": "NetworkTopologyStrategy", "rf": {"dc1": 9}}))
    assert p["question"] == "" and [w["label"] for w in p["screen"]["warnings"]] == ["replicas"]


def test_another_node_joining_leaving_or_moving_is_a_warning():
    p = down_plan([["node3"]], the_ring=ring(node6="UL"), keyspaces=SAFE)
    assert p["refusal"] == [] and p["question"] == ""
    assert p["screen"]["warnings"] == [{"label": "ring", "each": [
        "node6 (10.0.0.6) is UL: writes need its pending replicas too"]}]


def test_every_start_first_way_out_is_not_refused_for_the_same_nodes():
    # (audit 2026-12-08: a way out that starts the nodes down must pass start_nodes' own health rule)
    diag = {"node3": DOWN, "node6": DOWN}
    # start_nodes, two nodes down, one targeted: both in one run
    lines = plan(["node3"], diag, ring(node3="DN", node6="DN"))["refusal"]
    assert "--limit node3,node6" in said(lines)
    assert plan(["node3", "node6"], diag, ring(node3="DN", node6="DN"))["refusal"] == []
    # stop_nodes run again, its own target node3 down, node6 down too: node6 started with node3 staying down, forced
    lines = down_plan([["node3", "node4"]], operation="stop_nodes", the_ring=ring(node3="DN", node6="DN"),
                      limit="node3,node4")["refusal"]
    assert "1. start it first (node3 staying down):" in said(lines)
    assert "community.cassandra.start_nodes -e cassandra_hosts=prod --limit node6 -e cassandra_force=true" in said(lines)
    assert plan(["node6"], diag, ring(node3="DN", node6="DN"), force=True)["refusal"] == []
    # a resume, node3 left down by the interrupted run, node6 down: the same
    lines = down_plan([["node3"], ["node4"]], the_ring=ring(node3="DN", node6="DN"), resume=True, limit="")["refusal"]
    assert "start it first (node3 staying down):" in said(lines) and "--limit node6 -e cassandra_force=true" in said(lines)


def test_restart_of_a_down_node_refused_with_start_nodes():
    lines = down_plan([["node3"]], the_ring=ring(node3="DN"), limit="node3")["refusal"]
    text = said(lines)
    assert "node3 is DN: restart_nodes restarts running nodes" in text
    assert "community.cassandra.start_nodes -e cassandra_hosts=prod --limit node3" in text
    # (node3 the run's only target: no "leave it out", its --limit would match no host)
    assert "!node3" not in text
    width_ok(lines)
    # (no "leave it out": the run would then be refused, node3 down; audit 2026-12-08)
    text = said(down_plan([["node3"], ["node5"]], the_ring=ring(node3="DN"), limit="node3,node5")["refusal"])
    assert "leave it out" not in text and "start it: ansible-playbook" in text
    # (a resume: the node the interrupted run stopped at may be down)
    assert down_plan([["node3"]], the_ring=ring(node3="DN"), resume=True)["refusal"] == []
    # (its replication not read: the refusal says the nodes the interrupted run left down; operator-eye 2026-12-08)
    lines = down_plan([["node3", "node4"]], the_ring=ring(node3="DN", node4="DN"), resume=True, keyspaces_read=False,
                      limit="")["refusal"]
    assert "  Why:  node3, node4 are down: stopped by the interrupted run" in lines and "cassandra_force=true" in said(lines)
    width_ok(lines)
    lines = down_plan([["node3"]], the_ring=ring(node3="D?"), resume=True, keyspaces_read=False)["refusal"]
    assert "  Why:  node3 is down: stopped by the interrupted run" in lines
    assert "stopped by the interrupted run" not in said(down_plan([["node3"]], keyspaces_read=False)["refusal"])


def test_a_resume_does_not_count_its_own_down_node_against_the_later_batches():
    # node1 drained and stopped by the interrupted run, restarted first: node3 after it is judged alone
    p = down_plan([["node1"], ["node3"]], the_ring=ring(node1="DN"), resume=True, limit="", keyspaces=SAFE)
    assert p["refusal"] == [] and p["batches"] == [["node1"], ["node3"]] and p["down"] == []
    assert p["question"] == ""
    # a node down that is not the run's stops it, and the forced way out keeps the resume
    lines = down_plan([["node3"]], the_ring=ring(node1="DN"), resume=True, limit="node3")["refusal"]
    assert "node1 (10.0.0.1) is DN: the cluster is not healthy" in said(lines)
    assert "-e cassandra_rolling_resume=true -e cassandra_force=true" in said(lines)


def test_a_resume_takes_only_the_interrupted_batch_s_down_nodes():
    # stop_nodes has no resume: its target already down is left out, counted all the same
    p = down_plan([["node1"], ["node3"]], operation="stop_nodes", the_ring=ring(node1="DN"), limit="node1,node3",
                  resume=True)
    assert p["refusal"] == [] and p["resumed"] == [] and "(node1, node3)" in " ".join(quorum(p))
    # a target leaving, joining or moving is never the interrupted run's node
    for state in ("DL", "DJ", "DM"):
        text = said(down_plan([["node1"], ["node3"]], the_ring=ring(node1=state), resume=True)["refusal"])
        assert "node1 is %s: an operation runs on it" % state in text
        assert "-e cassandra_rolling_resume=true" in text  # (its run again keeps the resume)
    # a second node down, past the first batch that has one: not the interrupted run's, refused
    text = said(down_plan([["node1"], ["node3"], ["node5"]], the_ring=ring(node1="DN", node5="DN"), resume=True,
                          limit="node1,node3,node5")["refusal"])
    assert "node5 is DN: restart_nodes restarts running nodes" in text and "node1 is DN" not in text


def test_a_resume_keeps_its_parallelism_and_its_limit():
    # (owner, 2026-12-08: a resume goes on with the parallelism asked, the batch it stopped in first)
    p = down_plan([["node1", "node5"], ["node2", "node6"], ["node3"], ["node4"]], the_ring=ring(node1="DN"),
                  parallel="node_per_dc", resume=True, reboot=True, limit="")
    assert p["refusal"] == [] and p["batches"][0] == ["node1", "node5"] and len(p["batches"]) == 4
    assert p["resumed"] == ["node1"] and p["resumed_down"] == ["10.0.0.1"] and p["down"] == []
    # (no "leave it out" under a resume: its progress file is its --limit's)
    text = said(down_plan([["node1"], ["node3"], ["node5"]], the_ring=ring(node1="DN", node5="DN"), resume=True,
                          limit="node1,node3,node5")["refusal"])
    assert "leave it out" not in text and "!node5" not in text


def test_a_resume_of_a_rack_batch_takes_it_whole_first():
    # (a rack run stopped in rack r2 of dc1, node3 and node4 left down: that batch first, both resumed)
    dc1_only = {"app": {"class": "NetworkTopologyStrategy", "rf": {"dc1": 2}}}
    p = down_plan([["node1", "node2"], ["node5", "node6"], ["node3", "node4"]], the_ring=ring(node3="DN", node4="DN"),
                  parallel="rack", resume=True, limit="", keyspaces=dc1_only)
    assert p["refusal"] == [] and p["batches"] == [["node3", "node4"], ["node1", "node2"], ["node5", "node6"]]
    assert p["resumed"] == ["node3", "node4"] and p["resumed_down"] == ["10.0.0.3", "10.0.0.4"]


def test_a_resume_s_batch_unsafe_asks_with_its_impact():
    # (its nodes left down counted in it: a batch that takes LOCAL_QUORUM away asks, as any other)
    p = down_plan([["node1", "node3"]], the_ring=ring(node1="DN"), parallel="node_per_dc", resume=True, limit="")
    assert p["refusal"] == [] and p["question"]
    assert "app: RF 2 in dc1, up to 2 replicas of a range down (node1, node3); LOCAL_QUORUM needs 2 of 2" \
           " up" in quorum(p)


def test_every_run_again_keeps_the_run_s_options():
    text = said(down_plan([["node3", "node4"]], the_ring=ring(node3="UL"), parallel="rack", reboot=True,
                          limit="node3,node4")["refusal"])
    assert "wait until it ends, then run again:" in text
    assert "--limit node3,node4 -e cassandra_parallel=rack -e cassandra_reboot=true" in text


def test_the_nodes_down_before_the_run_are_expected_down():
    # (stop_nodes run again: its health checks wait for no node it left out, nor another node down)
    p = down_plan([["node3"], ["node5"]], operation="stop_nodes", the_ring=ring(node5="DN", node6="DN"),
                  force=True)
    assert p["batches"] == [["node3"]] and p["down"] == ["10.0.0.5", "10.0.0.6"]
    p = down_plan([["node3"]], the_ring=ring(node6="DN"), force=True)
    assert p["refusal"] == [] and p["down"] == ["10.0.0.6"]


def test_stop_judges_its_whole_target_and_leaves_out_the_nodes_down():
    # one at a time, they stay down: node1 and node2 down together all the same
    p = down_plan([["node1"], ["node2"]], operation="stop_nodes")
    assert "up to 2 replicas" in " ".join(quorum(p)) and quorum(p)[0].startswith("2 nodes down together")
    p = down_plan([["node3"], ["node5"]], operation="stop_nodes", the_ring=ring(node5="DN"), keyspaces=SAFE)
    assert p["refusal"] == [] and p["batches"] == [["node3"]] and p["skipped"] == ["node5"] and p["question"] == ""
    assert "STOP NODES  node3 of prod" in cassandra_screen(p["screen"])
    p = down_plan([["node5"]], operation="stop_nodes", the_ring=ring(node5="DN"))
    assert p["refusal"] == [] and p["batches"] == []


def test_all_asks_with_the_impact():
    # (owner, 2026-12-04: the question, with a WARNING saying how many nodes and the impact)
    p = down_plan([HOSTS], parallel="all", how="every node at once")
    assert p["question"] == "Restart 6 nodes: node1..node6, every node at once?"
    assert quorum(p)[0] == "6 nodes down at once: the whole cluster is unavailable"
    p = down_plan([["node5", "node6"]], parallel="all", operation="stop_nodes")
    assert quorum(p)[0] == "2 nodes down together: datacenter dc2 is unavailable"
    assert p["question"].startswith("Stop node5, node6")


def test_the_replication_not_read_is_refused_unless_forced():
    lines = down_plan([["node3"]], keyspaces_read=False)["refusal"]
    assert "the keyspaces' replication is not read (cqlsh on node1 failed)" in " ".join(lines)
    assert "or go on:" in said(lines)
    p = down_plan([["node3"]], keyspaces_read=False, force=True)
    assert p["refusal"] == [] and p["question"] and "replication is not read" in " ".join(quorum(p))


def test_never_forced_the_ring_not_read_or_a_node_not_in_it():
    lines = down_plan([["node3"]], the_ring={}, asked=["node1", "node2"], force=True)["refusal"]
    assert "the ring is not read: nodetool status answered on none of node1, node2" in " ".join(lines)
    the_ring = ring()
    the_ring["dc1"]["nodes"] = [n for n in the_ring["dc1"]["nodes"] if n["address"] != "10.0.0.3"]
    lines = down_plan([["node3"]], the_ring=the_ring, force=True)["refusal"]
    assert "node3 (10.0.0.3) is not in the ring read from node1" in " ".join(lines)
    the_ring = ring(node3="UL")
    assert "node3 is UL: an operation runs on it" in " ".join(down_plan([["node3"]], the_ring=the_ring)["refusal"])


def test_reboot_said_and_kept_in_the_forced_command():
    p = down_plan([["node3"]], reboot=True)
    assert "reboots its host" in p["screen"]["intro"][0] and p["question"].startswith("Reboot node3")
    p = down_plan([["node3"]], operation="stop_nodes", reboot=True)
    assert "kept from starting at boot" in p["screen"]["intro"][0]
    lines = down_plan([["node1", "node2"]], parallel="rack", reboot=True, the_ring=ring(node6="DN"))["refusal"]
    assert "-e cassandra_parallel=rack -e cassandra_reboot=true -e cassandra_force=true" in said(lines)


# --- why a node is down ---------------------------------------------------------------------------------------

SHOW = ("LoadState=loaded\nActiveState=failed\nResult=signal\nExecMainStatus=9\nExecMainPID=4242\n"
        "ExecMainStartTimestampMonotonic=1000000000\nInactiveEnterTimestampMonotonic=5000000000\n")
# up 7460s, its unit inactive since 5000s (2460s ago); its system.log: served until 1000s ago, its last line 900s ago
PROBE = ("uptime 7460.5\nnow 1700000000\nlog_last 1699999100\nlog_start 1699993000\nserved_until 1699999000\n"
         "df 50000000 100000000 /var/lib/cassandra/data\n")


def test_killed_down_since_it_last_served():
    d = cassandra_start_diagnosis(SHOW, 1, PROBE)
    assert d == {"running": False, "jvm": "", "active": "failed", "how": "killed by signal KILL", "stopped": False,
                 "now": 1700000000, "served_until": 1699999000, "down_for": 1000, "down_kind": "served", "silent_for": 900,
                 "down_unit": 2460,
                 "log_missing": "", "evidence": [], "unknown_time": [], "disk": [], "read": True}


def test_a_later_failed_start_does_not_reset_the_down_time():
    # (audit: the unit's last stop was a failed start an hour ago; the node last served 12 days ago)
    probe = PROBE.replace("served_until 1699999000", "served_until %d" % (1700000000 - 12 * 86400))
    assert cassandra_start_diagnosis(SHOW, 1, probe)["down_for"] == 12 * 86400


def test_stopped_cleanly_and_exit_codes():
    d = cassandra_start_diagnosis(SHOW.replace("Result=signal", "Result=success"), 1, PROBE)
    assert d["how"] == "stopped" and d["stopped"] is True
    assert cassandra_start_diagnosis(SHOW.replace("Result=signal", "Result=exit-code").replace("=9", "=100"), 1,
                                     PROBE)["how"] == "exited with status 100"
    assert cassandra_start_diagnosis("LoadState=not-found\n", 1, PROBE)["how"] == "no cassandra unit"


def test_down_times_when_its_log_does_not_say_it_served():
    d = cassandra_start_diagnosis(SHOW, 1, PROBE.replace("served_until 1699999000\n", "served_until \n"))
    assert d["down_for"] is None and d["silent_for"] == 900 and d["down_unit"] == 2460
    show = SHOW.replace("InactiveEnterTimestampMonotonic=5000000000", "InactiveEnterTimestampMonotonic=0")
    d = cassandra_start_diagnosis(show, 1, "uptime 7460.5\nnow 1700000000\n")
    assert d["down_for"] is None and d["silent_for"] is None and d["down_unit"] is None


def test_system_log_missing_said():
    d = cassandra_start_diagnosis(SHOW, 1, "uptime 7460.5\nnow 1700000000\nlog_missing /data/logs/system.log\n")
    assert d["log_missing"] == "/data/logs/system.log"


def test_a_running_jvm_and_an_unknown_one():
    probe = PROBE + "jvm 4242 95\n"
    d = cassandra_start_diagnosis(SHOW.replace("ActiveState=failed", "ActiveState=active"), 0, probe)
    assert d["running"] is True and d["down_for"] is None and d["how"] == "" and d["jvm"] == "pid 4242, up 1m35s"
    # (audit: a unit being started or stopped may run a JVM pgrep missed)
    d = cassandra_start_diagnosis(SHOW.replace("ActiveState=failed", "ActiveState=activating"), 1, PROBE)
    assert d["running"] is True and d["jvm"] == ""
    # (audit: pgrep failing, rc 2 or 3, is not "no JVM")
    assert cassandra_start_diagnosis(SHOW, 2, PROBE)["running"] is None


def test_evidence_since_its_last_start_only():
    probe = PROBE + "\n".join([
        "log ERROR [main] 2026-11-24 10:00:00,000 JVMStabilityInspector.java:1 - OutOfMemoryError: Java heap space",
        "log ERROR [CompactionExecutor:1] 2026-11-24 x - CorruptSSTableException: nb-12-big-Data.db",
        "log ERROR [COMMIT-LOG] x - CommitLogReplayException: bad header",
        "log ERROR [main] x - Exception encountered during startup",
        "log INFO [main] x - nothing to see",
        "kernel [ 4999.100000] host kernel: Out of memory: Killed process 4242 (java) total-vm:9kB",
        "kernel [ 4998.000000] host kernel: Out of memory: Killed process 777 (java) another JVM",
        "kernel [  500.000000] host kernel: Out of memory: Killed process 4242 (java) before its start",
        "file 1699999999.5 /var/log/cassandra/hs_err_pid4242.log",
        "file 1600000000.0 /var/lib/cassandra/java_pid1.hprof"]) + "\n"
    d = cassandra_start_diagnosis(SHOW.replace("Result=signal", "Result=oom-kill"), 1, probe)
    assert d["evidence"] == [
        "systemd: killed by the OOM killer",
        "kernel: Out of memory: Killed process 4242 (java) total-vm:9kB",
        "system.log: out of memory: OutOfMemoryError: Java heap space",
        "system.log: a corrupt SSTable: CorruptSSTableException: nb-12-big-Data.db",
        "system.log: a commitlog replay error: CommitLogReplayException: bad header",
        "system.log: a startup error: Exception encountered during startup",
        "a JVM crash file: /var/log/cassandra/hs_err_pid4242.log"]


def test_crash_files_of_a_time_not_known_are_warnings():
    # (audit: after a reboot with no startup line in system.log, old crash files refused every start)
    show = SHOW.replace("ExecMainStartTimestampMonotonic=1000000000", "ExecMainStartTimestampMonotonic=0")
    probe = PROBE.replace("log_start 1699993000\n", "") + "file 1600000000.0 /var/lib/cassandra/hs_err_pid1.log\n"
    d = cassandra_start_diagnosis(show, 1, probe)
    assert d["evidence"] == [] and d["unknown_time"] == [
        "a JVM crash file, of a time not known: /var/lib/cassandra/hs_err_pid1.log"]
    # its system.log's last startup line gives the time
    d = cassandra_start_diagnosis(show, 1, PROBE + "file 1699999999.0 /var/lib/cassandra/hs_err_pid1.log\n")
    assert d["evidence"] == ["a JVM crash file: /var/lib/cassandra/hs_err_pid1.log"]


def test_disk_full_or_read_only():
    probe = PROBE + "df 1000 100000000 /var/lib/cassandra/commitlog\ndf 900000 100000000 /data 2\nro /data3\n"
    assert cassandra_start_diagnosis(SHOW, 1, probe)["disk"] == [
        "/var/lib/cassandra/commitlog: <0.1 GiB free of 95.4 GiB",
        "/data 2: 0.9 GiB free of 95.4 GiB",  # (audit: a dir with a space in its name)
        "/data3: read-only"]


@pytest.mark.parametrize("value, seconds", [("3h", 10800), ("10800000ms", 10800), ("10800000", 10800),
                                            ("180m", 10800), ("2d", 172800), ("bad", 0)])
def test_durations(value, seconds):
    assert parse_duration(value) == seconds


def test_gc_grace_smallest_of_the_user_tables():
    rows = "\n".join([
        ' {"keyspace_name": "app", "table_name": "orders", "gc_grace_seconds": 864000}',
        ' {"keyspace_name": "app", "table_name": "events", "gc_grace_seconds": 3600}',
        ' {"keyspace_name": "app", "table_name": "ttl_only", "gc_grace_seconds": 0}',
        ' {"keyspace_name": "system_traces", "table_name": "sessions", "gc_grace_seconds": 60}',
        ' {"keyspace_name": "system_auth", "table_name": "roles", "gc_grace_seconds": 7776000}', "(5 rows)"])
    rows += '\n {"keyspace_name": "app", "view_name": "by_day", "gc_grace_seconds": 600}'
    assert cassandra_gc_grace(rows) == {"seconds": 600, "said": " (app.by_day)", "read": True, "zero": ["app.ttl_only"],
                                        "tables": [[600, "app.by_day"], [3600, "app.events"], [864000, "app.orders"],
                                                   [7776000, "system_auth.roles"]]}
    assert cassandra_gc_grace("") == {"seconds": 864000, "said": " (not read: the default)", "tables": [], "zero": [],
                                      "read": False}


# --- the plan -------------------------------------------------------------------------------------------------

NOW = 1700000000


def down(seconds=2460, **kw):
    """a node's diagnosis: down seconds since it last served (None: not known)."""
    return dict({"running": False, "how": "killed by signal KILL", "down_for": seconds, "now": NOW,
                 "served_until": NOW - seconds if seconds is not None else 0, "silent_for": None, "down_unit": None,
                 "evidence": [], "disk": [], "read": True, "jvm": "", "log_missing": ""}, **kw)


DOWN = down()


def plan(t, diagnoses, the_ring, **kw):
    return cassandra_start_plan(t, diagnoses, the_ring, RING_ADDRESSES, cluster="prod", scope=kw.pop("scope", "node3"),
                                extra=kw.pop("extra", {}), limit=kw.pop("limit", ",".join(t)), command_args=ARGS,
                                seen_from=kw.pop("seen_from", "node1"), names=ADDRESSES, hosts=HOSTS, **kw)


ALL = {"scope": "every node of the cluster (no --limit)", "limit": ""}


def test_plan_one_node_down():
    p = plan(["node3"], {"node3": DOWN}, ring(node3="DN"))
    assert p["refusal"] == [] and p["start"] == ["node3"] and p["batches"] == [["node3"]] and p["next"] == []
    assert p["question"] == ""  # (owner, 2026-12-04: a question only with cassandra_parallel=all)
    screen = cassandra_screen(p["screen"]).split("\n")
    width_ok(screen)
    assert screen == [
        "START NODES  node3 of prod",
        "  One node at a time: starts each node, waits until it is UN, then checks the",
        "    cluster",
        "  target: node3",
        "  the ring read from node1",
        "",
        "  node3  10.0.0.3  dc1 / r2  DN, down 41m00s (killed by signal KILL)"]


def test_plan_other_nodes_down_refused_unless_forced():
    # (owner, 2026-12-08: a node down that the run does not start: the cluster is not healthy, force goes on)
    lines = plan(["node3"], {"node3": DOWN}, ring(node3="DN", node6="DN", node2="UL"))["refusal"]
    assert lines[0] == "REFUSED  start_nodes  prod  nothing was changed"
    assert "  Why:  node6 (10.0.0.6) is DN: the cluster is not healthy" in lines and "node2 (" not in said(lines)
    assert "    1. start it with this run:" in lines and "    2. or go on with it down:" in lines
    text = said(lines)
    assert "community.cassandra.start_nodes -e cassandra_hosts=prod --limit node3,node6" in text
    assert "--limit node3 -e cassandra_force=true" in text
    width_ok(lines)
    p = plan(["node3"], {"node3": DOWN}, ring(node3="DN", node6="DN", node2="UL"), force=True)
    assert p["refusal"] == [] and p["down_hosts"] == ["node2", "node6"]
    screen = cassandra_screen(p["screen"])
    assert "WARNING  cassandra_force: goes on with node6 down" in screen
    assert "WARNING  not started by this run: node2 (10.0.0.2, dc1 / r1) is UL" in screen
    assert "WARNING  not started by this run: node6 (10.0.0.6, dc2 / r1) is DN" in screen
    # (an address no host here gives, e.g. its facts not read under --limit: said once, no host pattern made of it)
    the_ring = ring(node3="DN")
    the_ring["dc1"]["nodes"].append({"address": "10.0.0.99", "rack": "r1", "status": "D", "state": "N"})
    p = plan(["node3"], {"node3": DOWN}, the_ring, force=True)
    assert p["refusal"] == [] and p["down_hosts"] == []
    assert "WARNING  not started by this run: 10.0.0.99 (dc1 / r1) is DN" in cassandra_screen(p["screen"])
    # (a node joining, leaving or moving is no node down: reported only)
    p = plan(["node3"], {"node3": DOWN}, ring(node3="DN", node2="UL"))
    assert p["refusal"] == [] and "not started by this run: node2" in cassandra_screen(p["screen"])
    # (its own targets down are what it starts: never unhealthy)
    p = plan(["node3", "node6"], {"node3": DOWN, "node6": DOWN}, ring(node3="DN", node6="DN"))
    assert p["refusal"] == [] and p["start"] == ["node3", "node6"]


def test_plan_already_up_and_nothing_to_do_says_the_others_down():
    p = plan(["node3"], {"node3": dict(DOWN, running=True, jvm="pid 1, up 9d")}, ring(node6="DN"))
    assert p["start"] == [] and p["already"] == ["node3"]
    assert p["nothing"] == ["NOTHING TO DO  start_nodes  prod", "  node3  UN: nothing to start",
                            "WARNING  not started by this run: node6 (10.0.0.6, dc2 / r1) is DN"]


def test_plan_hint_window_warns_with_the_repair_deadline():
    p = plan(["node3"], {"node3": down(5 * 3600)}, ring(node3="DN"), hint_window=10800)
    assert p["start"] == ["node3"]
    assert {"label": "node3", "text": "down 5h00m, past max_hint_window 3h00m: repair it once UN within 9d19h"
                                      " (gc_grace_seconds 10d00h) (NEXT)"} in p["screen"]["warnings"]
    assert p["next"] == [{"text": "repair node3 within 9d19h (gc_grace_seconds 10d00h), on it:",
                          "command": "nodetool repair --full"}]


def test_plan_silent_log_counts_and_unknown_down_time_warns_and_repairs():
    # (audit: daily rotation pushed the startup lines out: the time since its last line counts)
    p = plan(["node3"], {"node3": down(None, silent_for=11 * 86400)}, ring(node3="DN"))
    assert p["refusal"][1].startswith("  Why:  node3: no system.log line for 11d00h, past the gc_grace_seconds")
    # (audit: no repair advised when the down time is not known)
    p = plan(["node3"], {"node3": down(None)}, ring(node3="DN"))
    assert p["start"] == ["node3"] and p["screen"]["warnings"][0]["text"] == (
        "when it last served is not read (its system.log does not say): repair it once UN (NEXT)")
    # (audit: past gc_grace, a repair would spread the deletes it brought back: checked first)
    assert p["next"] == [{"text": "repair node3 (check it was down less than gc_grace_seconds, 10d00h, before"
                                  " repairing it), on it:", "command": "nodetool repair --full"}]


def plan_refusal(*args, **kw):
    p = plan(*args, **kw)
    assert p["start"] == [] and p["refusal"][0] == "REFUSED  start_nodes  prod  nothing was changed"
    width_ok(p["refusal"])
    return p["refusal"]


TABLES = [[3600, "app.events"], [864000, "app.orders"]]


def test_plan_past_gc_grace_refused_self_replace_first():
    lines = plan_refusal(["node3"], {"node3": down(11 * 86400, evidence=["x"])}, ring(node3="DN"),
                         gc_grace=3600, gc_grace_said=" (app.events)", gc_grace_tables=TABLES)
    assert " ".join(x.strip() for x in lines[1:3]).startswith(
        "Why:  node3: down 11d00h, past the gc_grace_seconds of app.events (1h00m), app.orders (10d00h)")
    text = " ".join(x.strip(" \\") for x in lines)
    # (owner: never back with its data; first its own replacement, emptied, then another host, last the
    # acknowledgement)
    first = text.index("-e cassandra_target_nodes=node3 -e cassandra_replace_address=10.0.0.3"
                       " -e cassandra_replace_node_reset=true")
    second = text.index("-e cassandra_target_nodes=NEW_NODE -e cassandra_replace_address=10.0.0.3")
    third = text.index("-e cassandra_gc_grace_checked=node3")
    assert first < second < third
    assert "    1. node3: do not start it with its data: replace it by itself, emptied" in lines
    # (audit: its other refusals said with it: its crash too)
    assert text.index("-e cassandra_gc_grace_checked=node3") < text.index("-e cassandra_crash_checked=node3")
    p = plan(["node3"], {"node3": down(11 * 86400)}, ring(node3="DN"), gc_grace=3600, gc_grace_tables=TABLES,
             gc_grace_checked="10.0.0.3")
    assert p["start"] == ["node3"] and {"label": "node3", "text": "past gc_grace_seconds, started"
                                        " (cassandra_gc_grace_checked)"} in p["screen"]["warnings"]


def test_plan_whole_cluster_outage_judged_on_the_lag():
    # every node down 11 days, within minutes of each other: none purged a delete meanwhile
    diagnoses = dict((h, down(11 * 86400 + 60 * i)) for i, h in enumerate(HOSTS))
    p = plan(HOSTS, diagnoses, {}, **ALL)
    assert p["refusal"] == [] and len(p["start"]) == 6
    assert {"label": "6 nodes: node1..node6", "text": "down past gc_grace_seconds, as every node: started (no node"
            " served meanwhile, none purged a delete)"} in p["screen"]["warnings"]
    # (audit: node6 crashed 30 days ago, the others were stopped yesterday: the lag keeps it down; the others start,
    # the replicas it streams from once replaced by itself)
    diagnoses["node6"] = down(30 * 86400)
    p = plan(HOSTS, diagnoses, {}, seeds=["node6"], **ALL)
    assert p["refusal"] == [] and p["start"] == HOSTS[:5]
    assert {"label": "node6", "text": "last served 19d00h before the last node to serve, past the gc_grace_seconds"
            " of 10d00h: not started; once the others are UN (TODO)"} in p["screen"]["warnings"]
    assert [i["text"].split(":")[0] for i in p["next"]] == ["node6, once the others are UN"] * 2
    assert "change_seeds" in p["next"][0]["command"]  # (a seed: out of cassandra_seeds first)
    assert p["next"][1]["command"].endswith("-e cassandra_target_nodes=node6 -e cassandra_replace_address=10.0.0.6"
                                            " -e cassandra_replace_node_reset=true")


def test_plan_no_forgiveness_while_a_node_is_up_or_a_time_is_unknown():
    diagnoses = dict((h, down(11 * 86400)) for h in HOSTS)
    # (audit: running targets are up: 5 UN, node6 down 20 days)
    run = dict((h, dict(DOWN, running=True, jvm="pid 1, up 1h")) for h in HOSTS[:5])
    lines = plan_refusal(HOSTS, dict(run, node6=down(20 * 86400)), ring(node6="DN"), **ALL)
    assert "node6: down 20d00h, past the gc_grace_seconds of 10d00h" in " ".join(x.strip() for x in lines)
    # a node whose last served time is not read: left down, the others judged on their lag
    p = plan(HOSTS, dict(diagnoses, node1=down(None, silent_for=11 * 86400)), {}, **ALL)
    assert p["start"] == HOSTS[1:] and p["lagging"] == ["node1"]
    # not every node a target, no ring read: no lag known
    assert plan_refusal(HOSTS[:5], dict((h, down(11 * 86400)) for h in HOSTS[:5]), {}, **ALL)


def test_plan_gc_grace_not_read_refuses_past_the_hint_window():
    # (audit: cqlsh refused, the 10d default assumed: a start past the hint window needs it read or acknowledged)
    lines = plan_refusal(["node3"], {"node3": down(5 * 3600)}, ring(node3="DN"), gc_grace_read=False)
    assert " ".join(x.strip() for x in lines[1:3]) == (
        "Why:  node3: down 5h00m, and the tables' gc_grace_seconds are not read (cqlsh)")
    assert plan_refusal(["node3"], {"node3": down(None)}, ring(node3="DN"), gc_grace_read=False)
    p = plan(["node3"], {"node3": down(600)}, ring(node3="DN"), gc_grace_read=False)
    assert p["start"] == ["node3"] and {"label": "gc_grace_seconds", "text": "not read (cqlsh): the default 10d00h"
                                        " is assumed"} in p["screen"]["warnings"]


def test_plan_crash_refused_then_started_once_when_checked():
    oom = down(evidence=["system.log: out of memory: OutOfMemoryError: Java heap space"])
    lines = plan_refusal(["node3"], {"node3": oom}, ring(node3="DN"))
    assert lines[1:3] == ["  Why:  node3: since its last start, found:",
                          "          system.log: out of memory: OutOfMemoryError: Java heap space"]
    assert lines[3] == "  WAY OUT  node3: read why, fix it, then start it once:"
    assert lines[-1].endswith("-e cassandra_crash_checked=node3")
    stopped = plan_refusal(["node3"], {"node3": dict(oom, stopped=True)}, ring(node3="DN"))
    assert stopped[1] == "  Why:  node3: since its last start, stopped by its unit; found:"
    p = plan(["node3"], {"node3": oom}, ring(node3="DN"), crash_checked="node3")
    assert p["refusal"] == [] and p["start"] == ["node3"]
    assert p["screen"]["warnings"][0] == {"label": "node3", "text": [
        "started once, its crash read (cassandra_crash_checked):",
        "system.log: out of memory: OutOfMemoryError: Java heap space"]}
    assert plan(["node3"], {"node3": oom}, ring(node3="DN"), crash_checked="10.0.0.3")["start"] == ["node3"]


def test_plan_system_log_missing_refused_unless_crash_checked():
    # (audit: system.log in cassandra_log_system_dir, not read: nothing was said)
    missing = down(log_missing="/data/logs/system.log")
    lines = plan_refusal(["node3"], {"node3": missing}, ring(node3="DN"))
    assert lines[1] == "  Why:  node3: /data/logs/system.log not found: why it went down is not read"
    p = plan(["node3"], {"node3": missing}, ring(node3="DN"), crash_checked="node3")
    assert p["start"] == ["node3"]


def test_plan_acknowledgements_naming_no_target_refused_with_the_command_fixed():
    lines = plan_refusal(["node3"], {"node3": DOWN}, ring(node3="DN"), crash_checked="node3,nodeX")
    assert lines[1] == "  Why:  cassandra_crash_checked names nodeX: not a node this run starts"
    assert lines[2] == "  WAY OUT  cassandra_crash_checked: only the nodes this run starts:"
    assert lines[-1].endswith("-e cassandra_crash_checked=node3")
    lines = plan_refusal(["node3"], {"node3": DOWN}, ring(node3="DN"), gc_grace_checked="node9")
    assert lines[1] == "  Why:  cassandra_gc_grace_checked names node9: not a node this run starts"
    assert "gc_grace_checked" not in lines[-1]


def test_plan_disk_refused_even_when_crash_checked():
    lines = plan_refusal(["node3"], {"node3": down(disk=["/data: read-only"])}, ring(node3="DN"),
                         crash_checked=["node3"])
    assert lines[1] == "  Why:  node3: disk /data: read-only"
    assert lines[2] == "  WAY OUT  node3: free the disk or fix the mount, then run again:"


def test_plan_running_jvm_says_what_was_seen():
    jvm = dict(DOWN, running=True, jvm="pid 4242, up 1m35s")
    lines = plan_refusal(["node3"], {"node3": jvm}, ring(node3="DN"))
    assert lines[1] == "  Why:  node3: a Cassandra JVM runs (pid 4242, up 1m35s), the ring sees it DN"
    assert lines[2].startswith("  WAY OUT  node3: wait (a JVM just started replays its commitlog first)")
    lines = plan_refusal(["node3"], {"node3": jvm}, ring(node3="UJ"))
    assert lines[2].startswith("  WAY OUT  node3: an operation runs on it (joining, leaving or moving): wait")
    # (audit: a unit activating with no JVM: "a JVM runs ()" no more)
    lines = plan_refusal(["node3"], {"node3": dict(DOWN, running=True, jvm="", active="activating")}, ring(node3="DN"))
    assert lines[1] == "  Why:  node3: its unit is activating, no Cassandra JVM found"
    # a JVM, no ring read from it
    lines = plan_refusal(["node3"], {"node3": jvm}, {}, asked=["node3"])
    assert " ".join(x.strip() for x in lines[1:3]) == (
        "Why:  node3: a Cassandra JVM runs (pid 4242, up 1m35s), nodetool status on it does not answer")


def test_plan_address_mismatch_not_in_ring_unknown_state_not_read():
    lines = plan_refusal(["node3"], {"node3": DOWN}, ring())
    assert lines[1] == "  Why:  node3: no Cassandra runs there, the ring sees 10.0.0.3 UN"
    assert lines[-1].endswith("--limit node3")  # (the command again, once fixed)
    gone = ring(node3="DN")
    gone["dc1"]["nodes"] = [n for n in gone["dc1"]["nodes"] if n["address"] != "10.0.0.3"]
    lines = plan_refusal(["node3"], {"node3": DOWN}, gone)
    assert lines[1] == "  Why:  node3 (10.0.0.3) is not in the ring read from node1"
    text = " ".join(x.strip(" \\") for x in lines)
    assert "community.cassandra.reset_node -e cassandra_hosts=prod -e cassandra_target_nodes=node3" in text
    assert "community.cassandra.add_node -e cassandra_hosts=prod -e cassandra_target_nodes=node3" in text
    # (audit: nodetool prints IPv6 in full)
    v6 = {"dc1": {"nodes": [{"address": "10.0.0.1", "rack": "r1", "status": "U", "state": "N"}]}}
    six = dict(RING_ADDRESSES, node3="2001:db8::3")
    p = cassandra_start_plan(["node3"], {"node3": DOWN}, v6, six, cluster="prod", seen_from="node1",
                             ring_text="UN  10.0.0.1  1 MiB\n?N  2001:db8:0:0:0:0:0:3  ?\n")
    assert "shows its state as ? (not known)" in " ".join(x.strip() for x in p["refusal"])
    # (audit: a target a task failed on: never planned as removed or replaced)
    lines = plan_refusal(["node3"], {}, gone)
    assert " ".join(x.strip() for x in lines[1:3]) == (
        "Why:  node3: no result of its start checks (a task failed or was skipped on it above)")
    lines = plan_refusal(["node3"], {"node3": dict(DOWN, running=None)}, ring(node3="DN"))
    assert lines[1] == "  Why:  node3: whether a Cassandra JVM runs there is not read (pgrep failed)"


def test_plan_unreached_refused():
    lines = plan_refusal(["node3"], {}, ring(node3="DN"), unreached=["node3"])
    assert lines[1] == "  Why:  node3 is not reached over ssh"
    assert lines[2] == "  WAY OUT  node3: reach it over ssh, then run again:"


def test_plan_several_refusals_one_row_per_node_a_shared_command_once():
    # (audit: the merged steps joined different nodes' "it" in one sentence)
    lines = plan_refusal(["node3", "node4"], {"node4": down(disk=["/d: read-only"])},
                         ring(node3="DN", node4="DN"), scope="node3, node4", unreached=["node3"])
    assert lines[3:6] == ["  WAY OUT", "    1. node3: reach it over ssh, then run again:",
                          "    2. node4: free the disk or fix the mount, then run again:"]
    assert sum("community.cassandra.start_nodes" in line for line in lines) == 1


def test_plan_cold_start_no_ring():
    p = plan(["node1", "node2"], {"node1": DOWN, "node2": DOWN}, {}, scope="every node",
             extra={}, asked=["node2"], all_addresses=["10.0.0.%d" % i for i in range(1, 7)])
    assert p["refusal"] == [] and p["start"] == ["node1", "node2"]
    # (audit: no ring read, every node's address may be in any state once a node starts)
    assert p["addresses"] == ["10.0.0.%d" % i for i in range(1, 7)]
    assert p["screen"]["intro"][2] == "the ring not read: nodetool status answered on none of node2"
    assert p["screen"]["blocks"][0]["row"] == "down 41m00s (killed by signal KILL)"
    p = plan(["node1"], {"node1": DOWN}, {}, scope="every node", asked=[])
    assert p["screen"]["intro"][2] == "the ring not read: no node to read it from runs Cassandra"


def test_plan_same_warning_for_several_nodes_said_once():
    p = plan(["node3", "node4"], {"node3": down(None), "node4": down(None)}, ring(node3="DN", node4="DN"))
    assert [w["label"] for w in p["screen"]["warnings"]] == ["node3, node4"]


def test_plan_gc_grace_zero_tables_and_hint_window_not_read_said():
    p = plan(["node3"], {"node3": DOWN}, ring(node3="DN"), gc_grace_zero=["app.ttl"], hint_window="bad")
    labels = dict((w["label"], w["text"]) for w in p["screen"]["warnings"])
    assert labels["gc_grace_seconds 0"] == "not counted: app.ttl"
    assert labels["max_hint_window"] == "not read: no node checked against it"


def test_plan_batches_keep_only_the_nodes_started():
    p = plan(["node3", "node4"], {"node3": DOWN, "node4": dict(DOWN, running=True, jvm="pid 2, up 1d")},
             ring(node3="DN"), batches=[["node3", "node4"]], parallel="rack", scope="node3, node4 (--limit)")
    assert p["batches"] == [["node3"]] and p["question"] == ""
    assert p["screen"]["summary"] == "node3 of prod" and p["screen"]["intro"][1] == "target: node3, node4 (--limit)"
    assert p["screen"]["intro"][0].startswith("One rack at a time: starts each node")
    p = plan(["node3", "node4"], {"node3": DOWN, "node4": DOWN}, ring(node3="DN", node4="DN"),
             batches=[["node3", "node4"]], parallel="all")
    assert p["question"] == "Start node3, node4, every node at once?"
    assert p["screen"]["warnings"][-1] == {"label": "every node at once", "text": "2 nodes start at the same time"}


def test_ring_addresses():
    hostvars = {"a": {"_cassandra_preflight": {"ring_address": "10.0.0.1"}},
                "b": {"cassandra_extra_settings": {"broadcast_address": "192.0.2.2"},
                      "_cassandra_preflight": {"ring_address": "10.0.0.2"}},
                "c": {"_cassandra_preflight": {"ring_address": "2001:db8:0:0:0:0:0:1"}}, "d": {}}
    assert cassandra_ring_addresses(["a", "b", "c", "d"], hostvars) == {"a": "10.0.0.1", "b": "192.0.2.2",
                                                                        "c": "2001:db8::1"}


def test_done_lines_other_nodes_and_next():
    repair = {"text": "repair node3 (down past max_hint_window), on it:", "command": "nodetool repair --full"}
    lines = cassandra_start_done(ring(node6="DN"), ["node3"], RING_ADDRESSES, names=ADDRESSES, command=CMD,
                                 repairs=[repair])
    width_ok([line for line in lines if "ansible-playbook" not in line])  # (a TODO's command whole, to copy)
    # (audit: two things left to do: a numbered TODO)
    assert lines[:2] == ["WARNING  node6 (10.0.0.6, dc2 / r1) is DN, not started by this run", ""]
    assert lines[2] == "TODO" and lines[3].startswith("  1. start node6:") and "  2. repair node3" in " ".join(lines)
    assert cassandra_start_done(ring(), ["node3"], RING_ADDRESSES) == []


def test_done_lines_a_start_command_only_for_a_node_down_the_inventory_names():
    # (audit: never start_nodes for a node joining, nor for an address no host gives)
    the_ring = ring(node5="UJ")
    the_ring["dc1"]["nodes"].append({"address": "10.0.0.99", "rack": "r1", "status": "D", "state": "N"})
    lines = cassandra_start_done(the_ring, ["node3"], RING_ADDRESSES, names=ADDRESSES, command=CMD)
    # (an address no host here gives: said alone, no guess why; operator-eye 2026-12-08)
    assert lines == ["WARNING  node5 (10.0.0.5, dc2 / r1) is UJ, not started by this run",
                     "WARNING  10.0.0.99 (dc1 / r1) is DN, not started by this run"]


def test_checked_extra_for_the_resume():
    from ansible_collections.community.cassandra.plugins.filter.cassandra_node_ops import cassandra_checked_extra
    assert cassandra_checked_extra({"cassandra_crash_checked": "n2", "cassandra_gc_grace_checked": ""}, "n3") == {
        "cassandra_crash_checked": "n2,n3"}
    assert cassandra_checked_extra({"cassandra_crash_checked": "", "cassandra_gc_grace_checked": "n4"}) == {
        "cassandra_gc_grace_checked": "n4"}
    assert cassandra_checked_extra({"cassandra_crash_checked": "n3"}, "n3") == {"cassandra_crash_checked": "n3"}


def test_a_jvm_option_naming_the_oom_is_no_evidence():
    # (e2e: every node's JVM Arguments line has -XX:+HeapDumpOnOutOfMemoryError; read as an OOM, it refused every start)
    probe = PROBE + ("log INFO  [main] 2026-11-24 10:00:00,000 CassandraDaemon.java:1 - JVM Arguments: [-ea, "
                     "-XX:+HeapDumpOnOutOfMemoryError, -XX:OnOutOfMemoryError=kill -9 %p, -XX:+ExitOnOutOfMemoryError]\n"
                     "log ERROR [main] x - java.lang.OutOfMemoryError: Direct buffer memory\n")
    assert cassandra_start_diagnosis(SHOW, 1, probe)["evidence"] == [
        "system.log: out of memory: java.lang.OutOfMemoryError: Direct buffer memory"]


def test_down_time_when_no_run_that_served_was_read():
    # (audit: a crash, 15 days down, one failed start an hour ago: the failed start's lines never count)
    show = SHOW.replace("InactiveEnterTimestampMonotonic=5000000000", "InactiveEnterTimestampMonotonic=7000000000")
    probe = ("uptime 7460.5\nnow 1700000000\nlog_last 1699996400\nlog_start 1699996400\n"
             "served_before_start %d\n" % (1700000000 - 15 * 86400))
    d = cassandra_start_diagnosis(show, 1, probe)
    # (audit: those lines may be a failed run's too: a lower bound, never a time it served)
    assert (d["down_for"], d["down_kind"], d["served_until"]) == (15 * 86400, "at_least", 0)
    assert d["silent_for"] is None
    p = plan(["node3"], {"node3": d}, ring(node3="DN"))
    assert " ".join(x.strip() for x in p["refusal"][1:3]).startswith(
        "Why:  node3: down at least 15d00h, past the gc_grace_seconds")
    # under gc_grace: started, its repair with the caveat
    d = cassandra_start_diagnosis(show, 1, probe.replace(str(1700000000 - 15 * 86400), str(1700000000 - 19 * 3600)))
    p = plan(["node3"], {"node3": d}, ring(node3="DN"))
    assert p["start"] == ["node3"] and "check it was down less than gc_grace_seconds" in p["next"][0]["text"]
    # the window starts with a start: down at least since its first line
    d = cassandra_start_diagnosis(show, 1, "uptime 7460.5\nnow 1700000000\ndown_since_before %d\n"
                                  % (1700000000 - 11 * 86400))
    assert (d["down_for"], d["down_kind"], d["served_until"]) == (11 * 86400, "at_least", 0)
    assert "down at least 11d00h" in " ".join(plan(["node3"], {"node3": d}, ring(node3="DN"))["refusal"])


def test_plan_seed_past_gc_grace_out_of_the_seeds_first():
    lines = plan_refusal(["node3"], {"node3": down(11 * 86400)}, ring(node3="DN"), seeds=["node3"])
    text = " ".join(x.strip(" \\") for x in lines)
    assert text.index("community.cassandra.change_seeds") < text.index("cassandra_replace_node_reset=true")
    assert "RF 2 or more in its datacenter" in text  # (audit: what the self-replace needs)


def test_plan_replace_address_as_nodetool_prints_it():
    # (audit: replace_node compares the address with nodetool's own, IPv6 in full)
    v6 = {"dc1": {"nodes": [{"address": "2001:db8:0:0:0:0:0:3", "rack": "r1", "status": "D", "state": "N"},
                            {"address": "10.0.0.1", "rack": "r1", "status": "U", "state": "N"}]}}
    p = cassandra_start_plan(["node3"], {"node3": down(11 * 86400)}, v6, {"node3": "2001:db8::3"}, cluster="prod",
                             seen_from="node1")
    assert "-e cassandra_replace_address=2001:db8:0:0:0:0:0:3" in " ".join(x.strip(" \\") for x in p["refusal"])


def test_plan_many_past_gc_grace_each_command_once_the_nodes_listed():
    many = ["node%d" % i for i in range(1, 6)]
    lines = plan_refusal(many, dict((h, down(11 * 86400)) for h in many), ring(**dict((h, "DN") for h in many)),
                         scope="5 nodes")
    assert lines[6:12] == ["  WAY OUT", "    node1  10.0.0.1", "    node2  10.0.0.2", "    node3  10.0.0.3",
                           "    node4  10.0.0.4", "    node5  10.0.0.5"]
    assert sum("community.cassandra.replace_node" in line for line in lines) == 2 and len(lines) < 40


def test_way_out_steps_aligned_from_ten_on():
    from ansible_collections.community.cassandra.plugins.filter.cassandra_node_ops import _way_out_lines
    lines = _way_out_lines([("step %d" % i, "cmd%d" % i) for i in range(1, 11)])
    assert lines[1:3] == ["   1. step 1", "      cmd1"] and lines[-2:] == ["  10. step 10", "      cmd10"]


def test_plan_whole_outage_gc_grace_not_read_lagging_left_down():
    # (audit: nothing up, cqlsh never runs: the lagging path must still be reached)
    diagnoses = dict((h, down(11 * 86400 + 60 * i)) for i, h in enumerate(HOSTS))
    diagnoses["node6"] = down(30 * 86400)
    p = plan(HOSTS, diagnoses, {}, gc_grace_read=False, **ALL)
    assert p["refusal"] == [] and p["start"] == HOSTS[:5] and p["lagging"] == ["node6"]
    assert p["next"][0]["text"] == ("node6, once the others are UN: start it (its gc_grace_seconds then read, its"
                                    " ways out said):")
    assert p["next"][0]["command"].endswith("community.cassandra.start_nodes -e cassandra_hosts=prod"
                                            " --limit node6")


def test_plan_whole_outage_a_node_with_a_lower_bound_only_left_down():
    # (audit: a crash-looping node's lower bound once became the latest: the healthy nodes were left down)
    diagnoses = dict((h, down(12 * 86400 + 60 * i)) for i, h in enumerate(HOSTS))
    diagnoses["node6"] = cassandra_start_diagnosis(
        SHOW, 1, "uptime 7460.5\nnow %d\nserved_before_start %d\n" % (NOW, NOW - 86400))
    p = plan(HOSTS, diagnoses, {}, gc_grace_read=False, crash_checked="node6", **ALL)
    assert p["start"] == HOSTS[:5] and p["lagging"] == ["node6"]


def test_done_leaves_the_lagging_nodes_to_their_todo():
    lines = cassandra_start_done(ring(node6="DN"), HOSTS[:5], RING_ADDRESSES, names=ADDRESSES, command=CMD,
                                 left=["node6"])
    assert lines == []


def test_java_form_of_an_ipv6_address():
    # (audit: no ring read, the replace_address as nodetool prints it)
    from ansible_collections.community.cassandra.plugins.filter.cassandra_node_ops import _java_form
    assert _java_form("2001:db8::3") == "2001:db8:0:0:0:0:0:3" and _java_form("10.0.0.3") == "10.0.0.3"
    p = cassandra_start_plan(["node3"], {"node3": down(11 * 86400)}, {}, {"node3": "2001:db8::3"}, cluster="prod",
                             hosts=["node3", "node4"])
    assert "-e cassandra_replace_address=2001:db8:0:0:0:0:0:3" in " ".join(x.strip(" \\") for x in p["refusal"])


@pytest.mark.parametrize("parallel", ["one", "rack", "dc", "all", "node_per_dc", "rack_per_dc"])
def test_every_question_leaves_room_for_its_answer(parallel):
    # (audit 2026-12-08: " Answer yes or no:" after the question fits 79 columns, long names counted instead)
    long = dict(("10.0.0.%d" % i, "cassandra-node-%d.datacenter-one.example.internal" % i) for i in range(1, 7))
    p = cassandra_down_plan([HOSTS], KEYSPACES, ring(), RING_ADDRESSES, operation="restart_nodes", parallel=parallel,
                            how=batches(parallel)["how"], names=long, hosts=HOSTS, cluster="prod", seen_from="node1")
    assert p["question"] and len(p["question"] + " Answer yes or no:") <= 79, p["question"]
    p = cassandra_down_plan([["node3"]], KEYSPACES, ring(), RING_ADDRESSES, parallel=parallel, names=long, hosts=HOSTS,
                            how=batches(parallel)["how"], cluster="prod", seen_from="node1")
    assert len(p["question"] + " Answer yes or no:") <= 79, p["question"]


def test_a_resume_with_another_parallelism_says_so():
    # (audit 2026-12-08: a rack run's resume asked one at a time: node4, left down too, is no node to start first)
    text = said(down_plan([["node3"], ["node4"]], the_ring=ring(node3="DN", node4="DN"), resume=True, limit="")["refusal"])
    assert "node4 is DN" in text and "start it (node3 staying down): ansible-playbook" in text
    assert "--limit node4 -e cassandra_force=true" in text
    assert "if the interrupted run used another cassandra_parallel (PARALLEL), resume with it:" in text
    assert "-e cassandra_rolling_resume=true -e cassandra_parallel=PARALLEL" in text


def test_a_ring_address_with_no_inventory_name_said_once():
    the_ring = ring()
    the_ring["dc1"]["nodes"].append({"address": "10.0.0.9", "rack": "r1", "status": "D", "state": "N"})
    lines = down_plan([["node3"]], the_ring=the_ring)["refusal"]
    assert "  Why:  10.0.0.9 is DN: the cluster is not healthy" in lines


def test_restart_s_down_targets_started_in_one_run_with_the_other_nodes_down():
    # (audit 2026-12-08: one start_nodes run for every node down, never one that start_nodes refuses)
    lines = down_plan([["node3"], ["node4"]], the_ring=ring(node3="DN", node4="DN"), limit="node3,node4")["refusal"]
    assert lines[lines.index("    1. start them:") + 2] == "         -e cassandra_hosts=prod --limit node3,node4"
    lines = down_plan([["node3"]], the_ring=ring(node3="DN", node6="DN"), limit="node3")["refusal"]
    assert "        node6 (10.0.0.6) is DN: the cluster is not healthy" in lines
    assert "--limit node3,node6" in said(lines)
    diag = {"node3": DOWN, "node4": DOWN, "node6": DOWN}
    assert plan(["node3", "node4"], diag, ring(node3="DN", node4="DN"))["refusal"] == []
    assert plan(["node3", "node6"], diag, ring(node3="DN", node6="DN"))["refusal"] == []


def test_the_nodes_cqlsh_was_tried_on_named():
    text = said(down_plan([["node3"]], keyspaces={}, keyspaces_read=False, cqlsh_on=["node1", "node2", "node4"])["refusal"])
    assert "cqlsh on node1, node2, node4 failed" in text and "check cqlsh on node1, node2, node4, then run again:" in text


def test_a_node_down_whose_name_is_not_known_here_started_with_every_node_down():
    # (e2e 2026-12-08: under --limit the other nodes' facts are not read, their addresses not known: start_nodes
    # with no --limit starts every node down; the run's own nodes down kept out, forced)
    addresses = dict(RING_ADDRESSES, node6="")
    lines = cassandra_down_plan([["node3"]], SAFE, ring(node6="DN"), addresses, cluster="prod", command_args=ARGS,
                                seen_from="node1", names={}, hosts=HOSTS, limit="node3")["refusal"]
    text = said(lines)
    assert "10.0.0.6 is DN: the cluster is not healthy" in text
    assert "1. start every node down first: ansible-playbook -i hosts.yml" \
           " community.cassandra.start_nodes -e cassandra_hosts=prod 2. then run again:" in text
    lines = cassandra_down_plan([["node3", "node4"]], SAFE, ring(node3="DN", node6="DN"), addresses,
                                operation="stop_nodes", cluster="prod", command_args=ARGS, seen_from="node1",
                                names={}, hosts=HOSTS, limit="node3,node4")["refusal"]
    assert "start_nodes -e cassandra_hosts=prod --limit '!node3' -e cassandra_force=true" in said(lines)
    # start_nodes: the same, its own targets in that run
    p = cassandra_start_plan(["node3"], {"node3": DOWN}, ring(node3="DN", node6="DN"), addresses, cluster="prod",
                             command_args=ARGS, names={"10.0.0.3": "node3"}, hosts=HOSTS, limit="node3",
                             seen_from="node1")
    assert "start every node down (no --limit): ansible-playbook -i hosts.yml community.cassandra.start_nodes" \
           " -e cassandra_hosts=prod" in said(p["refusal"])


def test_a_forced_restart_of_a_down_target_leaves_the_other_nodes_down():
    # (audit 2026-12-08: forced, node6 stays down; node3 started with force, the run again forced)
    text = said(down_plan([["node3"]], the_ring=ring(node3="DN", node6="DN"), force=True, limit="node3")["refusal"])
    assert "node6 (10.0.0.6) is DN" not in text and "start it (node6 staying down):" in text
    assert "--limit node3 -e cassandra_force=true" in text
    assert "then run again: ansible-playbook -i hosts.yml community.cassandra.restart_nodes -e cassandra_hosts=prod" \
           " --limit node3 -e cassandra_force=true" in text


def test_a_down_target_and_a_ring_node_out_of_the_inventory():
    # (audit 2026-12-08: the inventory's node started by start_nodes, forced, the other by hand)
    the_ring = ring(node3="DN")
    the_ring["dc1"]["nodes"].append({"address": "10.0.0.9", "rack": "r1", "status": "D", "state": "N"})
    lines = down_plan([["node3"], ["node4"]], the_ring=the_ring, limit="")["refusal"]
    text = said(lines)
    assert "1. start 10.0.0.9 by hand (not in the inventory):" in text
    assert "2. start it (10.0.0.9 staying down): ansible-playbook -i hosts.yml community.cassandra.start_nodes" \
           " -e cassandra_hosts=prod --limit node3 -e cassandra_force=true" in text
    width_ok(lines)

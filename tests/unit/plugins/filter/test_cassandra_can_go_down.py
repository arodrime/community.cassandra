from __future__ import (absolute_import, division, print_function)
__metaclass__ = type

import pytest

from ansible.errors import AnsibleFilterError
from ansible_collections.community.cassandra.plugins.filter.cassandra_can_go_down import (
    cassandra_can_go_down as check,
    tolerated,
)

NTS3 = {"ks": {"class": "NetworkTopologyStrategy", "rf": {"dc1": 3}}}


def ring(*nodes):
    """("10.0.0.1", "dc1", "r1"[, "D"]) -> the list form of a ring."""
    return [{"address": n[0], "dc": n[1], "rack": n[2], "status": n[3] if len(n) > 3 else "U"} for n in nodes]


# dc1: 6 nodes on 3 racks (2 per rack)
SIX = ring(("a1", "dc1", "r1"), ("a2", "dc1", "r1"), ("b1", "dc1", "r2"), ("b2", "dc1", "r2"),
           ("c1", "dc1", "r3"), ("c2", "dc1", "r3"))


@pytest.mark.parametrize("rf,tol", [(1, 0), (2, 0), (3, 1), (4, 1), (5, 2), (6, 2), (7, 3)])
def test_tolerated(rf, tol):
    assert tolerated(rf) == tol


def test_one_node_rf3_ok():
    out = check(NTS3, SIX, ["a1"])
    assert out["ok"] and out["problems"] == [] and out["warnings"] == [] and out["hard"] == []
    assert out["rows"] == [{"keyspace": "ks", "dc": "dc1", "rf": 3, "down": 1, "tolerated": 1, "outcome": "ok", "text": ""}]


def test_whole_rack_rf3_three_racks_ok():
    # a rack holds at most one replica of a range when the DC has racks >= RF
    assert check(NTS3, SIX, ["a1", "a2"])["ok"]


def test_two_racks_refused():
    out = check(NTS3, SIX, ["a1", "b1"])
    assert not out["ok"]
    assert out["problems"] == ["ks: RF 3 in dc1, up to 2 replicas of a range down (a1, b1); "
                               "LOCAL_QUORUM needs 2 of 3 up"]


def test_fewer_racks_than_rf_counts_nodes():
    two_racks = ring(("a1", "dc1", "r1"), ("a2", "dc1", "r1"), ("b1", "dc1", "r2"), ("b2", "dc1", "r2"))
    # one rack, two nodes: with 2 racks for 3 replicas, a rack can hold two replicas of a range
    out = check(NTS3, two_racks, ["a1", "a2"])
    assert not out["ok"] and out["rows"][0]["down"] == 2
    assert check(NTS3, two_racks, ["a1"])["ok"]


def test_single_rack_dc():
    one_rack = ring(("a1", "dc1", "r1"), ("a2", "dc1", "r1"), ("a3", "dc1", "r1"))
    assert check(NTS3, one_rack, ["a1"])["ok"]
    assert not check(NTS3, one_rack, ["a1", "a2"])["ok"]


def test_rf5_five_racks_two_racks_down_ok():
    five = ring(*[("n%d" % i, "dc1", "r%d" % i) for i in range(1, 6)])
    ks = {"ks": {"class": "NetworkTopologyStrategy", "rf": {"dc1": 5}}}
    assert check(ks, five, ["n1", "n2"])["ok"]
    out = check(ks, five, ["n1", "n2", "n3"])
    assert out["problems"] == ["ks: RF 5 in dc1, up to 3 replicas of a range down (n1, n2, n3); "
                               "LOCAL_QUORUM needs 3 of 5 up"]


def test_node_already_down_counted():
    down = ring(("a1", "dc1", "r1"), ("a2", "dc1", "r1"), ("b1", "dc1", "r2", "D"), ("b2", "dc1", "r2"),
                ("c1", "dc1", "r3"), ("c2", "dc1", "r3"))
    out = check(NTS3, down, ["a1"])
    assert not out["ok"]
    assert out["problems"] == ["ks: RF 3 in dc1, up to 2 replicas of a range down (a1, b1); "
                               "LOCAL_QUORUM needs 2 of 3 up"]
    # the same rack as the node down: still one replica of a range
    assert check(NTS3, down, ["b2"])["ok"]


def test_force_drops_the_nodes_already_down_only():
    down = ring(("a1", "dc1", "r1"), ("a2", "dc1", "r1"), ("b1", "dc1", "r2", "D"), ("b2", "dc1", "r2"),
                ("c1", "dc1", "r3"), ("c2", "dc1", "r3"))
    out = check(NTS3, down, ["a1"], force=True)
    assert out["ok"] and out["forced"] == ["b1 is down, not counted (cassandra_force)"]
    # force never makes the batch itself fit
    assert not check(NTS3, down, ["a1", "c1"], force=True)["ok"]


def test_down_given_overrides_the_ring():
    out = check(NTS3, SIX, ["a1"], down=["b1"])
    assert not out["ok"]
    assert check(NTS3, SIX, ["a1"], down=["a1"])["ok"]  # (a batch node is never counted twice)


def test_names_in_texts():
    out = check(NTS3, SIX, ["a1", "b1"], names={"a1": "node1", "b1": "node4"})
    assert "(node1, node4)" in out["problems"][0]


def test_dc_scoped():
    two_dcs = SIX + ring(("x1", "dc2", "r1"), ("x2", "dc2", "r2"), ("x3", "dc2", "r3"))
    ks = {"ks": {"class": "NetworkTopologyStrategy", "rf": {"dc1": 3, "dc2": 3}}}
    # one node in each DC: one replica per DC
    assert check(ks, two_dcs, ["a1", "x1"])["ok"]
    # a keyspace without replicas in dc2 does not care about dc2
    only_dc1 = {"ks": {"class": "NetworkTopologyStrategy", "rf": {"dc1": 3}}}
    assert check(only_dc1, two_dcs, ["x1", "x2", "x3"])["ok"]


def test_dc_not_in_ring_skipped():
    ks = {"ks": {"class": "NetworkTopologyStrategy", "rf": {"dc1": 3, "gone": 3}}}
    assert check(ks, SIX, ["a1"])["ok"]


def test_rf1_reported_not_refused():
    ks = {"one": {"class": "NetworkTopologyStrategy", "rf": {"dc1": 1}}}
    out = check(ks, SIX, ["a1", "b1"])
    assert out["ok"]
    assert out["warnings"] == ["one has 1 replica in dc1: its data on a1, b1 is unavailable while down"]


def test_rf2_one_down_warning_two_down_refused():
    ks = {"two": {"class": "NetworkTopologyStrategy", "rf": {"dc1": 2}}}
    out = check(ks, SIX, ["a1"])
    assert out["ok"] and out["warnings"] == ["two has 2 replicas in dc1: LOCAL_QUORUM fails for the data of a1"]
    assert not check(ks, SIX, ["a1", "b1"])["ok"]


def test_simple_strategy_ignores_racks_and_dcs():
    ks = {"app": {"class": "SimpleStrategy", "rf": {"*": 3}}}
    two_dcs = SIX + ring(("x1", "dc2", "r1"))
    assert check(ks, two_dcs, ["a1"])["ok"]
    # two nodes of one rack: SimpleStrategy may put two replicas there
    out = check(ks, two_dcs, ["a1", "a2"])
    assert out["problems"] == ["app: RF 3 in the cluster, up to 2 replicas of a range down (a1, a2); "
                               "LOCAL_QUORUM needs 2 of 3 up"]
    # across DCs too
    assert not check(ks, two_dcs, ["a1", "x1"])["ok"]


@pytest.mark.parametrize("name", ["system_traces", "system_distributed"])
def test_stock_simple_keyspaces_warn(name):
    ks = {name: {"class": "SimpleStrategy", "rf": {"*": 2 if name == "system_traces" else 3}}}
    out = check(ks, SIX, ["a1", "a2"])
    assert out["ok"] and out["problems"] == [] and len(out["warnings"]) == 1
    assert out["rows"][0]["outcome"] == "warning"


def test_system_auth_simple_rf1_reported():
    ks = {"system_auth": {"class": "SimpleStrategy", "rf": {"*": 1}}}
    out = check(ks, SIX, ["a1"])
    assert out["ok"]
    assert out["warnings"] == ["system_auth has 1 replica in the cluster: its data on a1 is unavailable while down"]


def test_local_strategy_not_judged():
    ks = {"system": {"class": "LocalStrategy", "rf": {}}}
    assert check(ks, SIX, ["a1", "b1", "c1"]) == {
        "ok": True, "problems": [], "hard": [], "warnings": [], "forced": [], "rows": []}


def test_batch_not_in_ring_is_hard():
    out = check(NTS3, SIX, ["zz"], force=True)
    assert not out["ok"]
    assert out["hard"] == ["zz is not in the ring read: the inventory and the ring disagree"]


def test_seeds_counted_cluster_wide_a_warning_never_a_refusal():
    # (audit: a hard guard per DC made a single-seed DC's seed impossible to stop; a node starting reaches its saved
    # peers and the other DCs' seeds)
    down = ring(("a1", "dc1", "r1", "D"), ("a2", "dc1", "r1"), ("b1", "dc1", "r2"), ("b2", "dc1", "r2"),
                ("c1", "dc1", "r3"), ("c2", "dc1", "r3"))
    out = check(NTS3, down, ["b1"], seeds=["a1", "b1"], force=True)
    assert out["ok"] and out["hard"] == []
    assert out["warnings"] == ["every seed would be down (a1, b1): a node starting meanwhile finds its peers from its"
                               " saved ring, not from a seed"]
    assert check(NTS3, down, ["c1"], seeds=["a1", "b1"], force=True)["warnings"] == []
    two_dcs = SIX + ring(("x1", "dc2", "r1"))
    # a DC without its own seed up: another DC's seed is up, nothing said
    assert check(NTS3, two_dcs, ["x1"], seeds=["a1", "x1"])["warnings"] == []


def test_seeds_every_node_down_warns():
    dc2 = ring(("x1", "dc2", "r1"), ("x2", "dc2", "r1"))
    ks = {"ks": {"class": "NetworkTopologyStrategy", "rf": {"dc2": 1}}}
    out = check(ks, dc2, ["x1", "x2"], seeds=["x1"])
    assert "every node would be down: start the seeds first (x1)" in out["warnings"]


def test_rf_above_the_nodes_of_the_dc():
    # (audit: RF 3 in a DC of 2 nodes tolerates no node down; RF 3 in a DC of 1 node fails LOCAL_QUORUM already)
    two = ring(("a1", "dc1", "r1"), ("a2", "dc1", "r2"))
    out = check(NTS3, two, ["a1"])
    assert out["ok"] and out["rows"][0]["tolerated"] == 0
    assert out["warnings"] == ["ks: RF 3 in dc1 of 2 node(s): LOCAL_QUORUM fails for the data of a1"]
    assert not check(NTS3, two, ["a1", "a2"])["ok"]
    one = ring(("a1", "dc1", "r1"))
    out = check(NTS3, one, ["a1"])
    assert out["ok"] and out["warnings"] == ["ks: RF 3 in dc1 of 1 node(s): LOCAL_QUORUM fails already"]


def test_ipv6_in_any_spelling():
    v6 = [{"address": "2001:db8:0:0:0:0:0:%d" % i, "dc": "dc1", "rack": "r%d" % i, "status": "U"} for i in (1, 2, 3)]
    out = check(NTS3, v6, ["2001:db8::1", "2001:db8::2"], names={"2001:db8:0:0:0:0:0:1": "n1", "2001:db8::2": "n2"})
    assert out["hard"] == [] and "(n1, n2)" in out["problems"][0]
    assert check(NTS3, v6, ["2001:db8::1"], down=["2001:db8:0:0:0:0:0:2"])["ok"] is False


def test_cluster_status_form():
    status = {"dc1": {"up": ["a1"], "down": ["b1"], "nodes": [
        {"address": "a1", "rack": "r1", "status": "U", "state": "N"},
        {"address": "b1", "rack": "r2", "status": "D", "state": "N"},
        {"address": "c1", "rack": "r3", "status": "U", "state": "N"}]}}
    out = check(NTS3, status, ["a1"])
    assert not out["ok"] and "(a1, b1)" in out["problems"][0]


def test_bad_ring():
    with pytest.raises(AnsibleFilterError):
        check(NTS3, "nope", ["a1"])

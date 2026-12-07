from __future__ import (absolute_import, division, print_function)
__metaclass__ = type

import pytest

from ansible_collections.community.cassandra.plugins.filter.cassandra_health import (
    cassandra_health_findings, cassandra_health_report, cassandra_health_sentences, cassandra_leaving_state,
    cassandra_removal_force_target, cassandra_removal_state)
from ansible_collections.community.cassandra.plugins.plugin_utils.cassandra_output import PARAGRAPH as P
from ansible_collections.community.cassandra.tests.unit.helpers import ring_node as node, view

UP = {"is_up": True}
IDLE = {"mode": "NORMAL", "streaming": False}
AGREED = {"failed": False}


def problems(views, expected=3, **kwargs):
    checks = dict(gossip=UP, binary=UP, netstats=IDLE, schema=AGREED)
    checks.update(kwargs)
    return cassandra_health_sentences(cassandra_health_findings(views, expected, "n1", **checks))


def test_healthy():
    ring = [node("10.0.0.1"), node("10.0.0.2"), node("10.0.0.3")]
    assert problems([view("n1", *ring), view("n2", *ring)]) == []


def test_down_and_joining_nodes_named_with_the_view():
    out = problems([view("n1", node("10.0.0.1"), node("10.0.0.2", status="D"), node("10.0.0.3", state="J"))])
    assert "10.0.0.2 (r1) is DN, seen from n1" in out
    assert "10.0.0.3 (r1) is UJ, seen from n1" in out


def test_a_node_of_the_inventory_named_by_its_host_and_address():
    # the operator does not map the address by hand (the ring knows addresses only)
    ring = [node("10.0.0.1"), node("10.0.0.5", status="D"), node("10.0.0.9", status="D")]
    names = {"10.0.0.1": "n1", "10.0.0.5": "n4", "n4": "n4"}
    out = problems([view("n2", *ring)], names=names)
    assert out == ["n4 (10.0.0.5, r1) is DN, seen from n2", "10.0.0.9 (r1) is DN, seen from n2"]
    # the playbooks' "a node is down" hint still finds it
    assert all(" is DN," in line for line in out)
    # IPv6: nodetool prints it uncompressed, the inventory compressed
    v6 = problems([view("n2", node("2001:db8:0:0:0:0:0:5", status="D"))], expected=1, names={"2001:db8::5": "n4"})
    assert v6 == ["n4 (2001:db8:0:0:0:0:0:5, r1) is DN, seen from n2"]
    # two spellings of one address: the first given wins, as cassandra_host_addresses orders them
    v6 = problems([view("n2", node("2001:db8:0:0:0:0:0:5", status="D"))], expected=1,
                  names={"2001:db8:0:0:0:0:0:5": "n4", "2001:db8::5": "n9"})
    assert v6 == ["n4 (2001:db8:0:0:0:0:0:5, r1) is DN, seen from n2"]
    findings = cassandra_health_findings([view("n2", *ring)], 3, "n1", names=names)
    assert [f["address"] for f in findings if f["kind"] == "state"] == ["10.0.0.5", "10.0.0.9"]


def test_a_node_down_seen_from_several_nodes_said_once():
    # one sentence per node and state, the viewers together (the stop block's cause)
    ring = [node("10.0.0.1"), node("10.0.0.2"), node("10.0.0.5", status="D")]
    names = {"10.0.0.5": "n4"}
    out = problems([view("n2", *ring), view("n1", *ring)], names=names)
    assert out == ["n4 (10.0.0.5, r1) is DN, seen from n1 and n2"]
    out = problems([view("n3", *ring), view("n1", *ring), view("n2", *ring)], names=names)
    assert out == ["n4 (10.0.0.5, r1) is DN, seen from n1..n3"]
    # another state of the same node: its own sentence
    other = [node("10.0.0.1"), node("10.0.0.2"), node("10.0.0.5", status="D", state="L")]
    assert problems([view("n1", *ring), view("n2", *other)], names=names) == [
        "n4 (10.0.0.5, r1) is DN, seen from n1", "n4 (10.0.0.5, r1) is DL, seen from n2"]


def test_the_health_checks_pass_the_inventory_names():
    import os
    import yaml
    path = os.path.join(os.path.dirname(__file__), "..", "..", "..", "..", "roles", "cassandra_operation", "tasks",
                        "cluster_health_read.yml")
    with open(path, encoding="utf-8") as f:
        text = f.read()
    tasks = [t for b in yaml.safe_load(text) for t in [b] + b.get("block", [])]
    listed = next(t for t in tasks if t.get("name") == "List the problems")
    findings = " ".join(listed["ansible.builtin.set_fact"]["cassandra_health_findings"].split())
    assert "names=_names," in findings
    # read once before a wait, else once for the run (apply_config), else every node's here
    names = " ".join(listed["vars"]["_names"].split())
    assert names == ("{{ _cassandra_health_read_names if _cassandra_health_read_names is defined"
                     " else _cassandra_run_addresses if _cassandra_run_addresses is defined"
                     " else query('community.cassandra.cassandra_nodes') | community.cassandra.cassandra_host_addresses(hostvars) }}")
    # the wait's reads: the names read once before it
    with open(os.path.join(os.path.dirname(path), "cluster_health_wait.yml"), encoding="utf-8") as f:
        again = next(t for t in yaml.safe_load(f) if t.get("name") == "Read the cluster state again")
    assert again["vars"]["_cassandra_health_read_names"] == "{{ _cassandra_health_names }}"


def test_node_missing_from_the_ring():
    out = problems([view("n2", node("10.0.0.1"), node("10.0.0.2"))])
    assert len(out) == 1
    assert out[0].startswith("the ring has 2 nodes, the inventory 3 (seen from n2)")


def test_view_that_failed():
    out = problems([{"from": "n2", "result": {"msg": "nodetool error: connection refused"}}], expected=1)
    assert out == ["nodetool status failed on n2: nodetool error: connection refused"]


def test_view_that_failed_shows_nodetool_stderr():
    result = {"msg": "Unable to determine Cassandra version: ", "stderr": "nodetool: Failed to connect to '127.0.0.1:7199'\n"}
    out = problems([{"from": "n2", "result": result}], expected=1)
    assert out == ["nodetool status failed on n2: Unable to determine Cassandra version:  (nodetool: Failed to connect to '127.0.0.1:7199')"]


def test_nodetool_error_during_poll():
    # cassandra_status sets cluster_status to None when nodetool itself fails
    out = problems([{"from": "n2", "result": {"cluster_status": None, "msg": "nodetool error: boom"}}], expected=1)
    assert out == ["nodetool status failed on n2: nodetool error: boom"]


def test_ports_not_answering():
    ports = {"results": [
        {"item": {"name": "storage", "host": "10.0.0.1", "port": 7000}, "failed": False},
        {"item": {"name": "CQL", "host": "10.0.0.1", "port": 9042}, "failed": True},
    ]}
    out = problems([view("n1", node("10.0.0.1"))], expected=1, ports=ports)
    assert out == ["CQL port 9042 is not answering on n1 (10.0.0.1)"]


def test_node_level_checks():
    ring = [node("10.0.0.1")]
    out = problems([view("n1", *ring)], expected=1,
                   gossip={"is_up": False}, binary={}, schema={"failed": True, "msg": "2 schema versions"},
                   netstats={"mode": "NORMAL", "streaming": True})
    assert out == [
        "gossip is not running on n1",
        "the native transport (CQL) is not running on n1",
        "streams in progress on n1 (nodetool netstats)",
        "schema disagreement: 2 schema versions",
    ]


def test_netstats_failure_is_not_reported_as_streams():
    out = problems([view("n1", node("10.0.0.1"))], expected=1,
                   netstats={"failed": True, "msg": "netstats command failed", "stderr": "connection refused\n"})
    assert out == ["nodetool netstats failed on n1: netstats command failed (connection refused)"]


def test_expected_down_node_is_not_a_problem():
    ring = [node("10.0.0.1"), node("10.0.0.2", status="D")]
    assert problems([view("n1", *ring)], expected=2, down_ok=["10.0.0.2"]) == []
    assert problems([view("n1", *ring)], expected=2, down_ok=["10.0.0.9"]) == ["10.0.0.2 (r1) is DN, seen from n1"]
    # (IPv6: nodetool prints it in full, the run's lists hold it compressed: the same node)
    ring = [node("2001:db8:0:0:0:0:0:1"), node("2001:db8:0:0:0:0:0:5", status="D")]
    assert problems([view("n1", *ring)], expected=2, down_ok=["2001:db8::5"]) == []


def test_expected_joining_node_is_not_a_problem():
    ring = [node("10.0.0.1"), node("10.0.0.2", state="J")]
    assert problems([view("n1", *ring)], expected=2, joining_ok=["10.0.0.2"]) == []
    assert problems([view("n1", *ring)], expected=2, joining_ok=["10.0.0.9"]) == ["10.0.0.2 (r1) is UJ, seen from n1"]
    # only joining: the same node down or leaving is still a problem
    for status, state in (("D", "J"), ("U", "L"), ("D", "N")):
        down = [node("10.0.0.1"), node("10.0.0.2", status=status, state=state)]
        assert problems([view("n1", *down)], expected=2, joining_ok=["10.0.0.2"]) == [
            "10.0.0.2 (r1) is %s%s, seen from n1" % (status, state)]


def test_leaving_node_expected_by_the_caller():
    ring = [node("10.0.0.1"), node("10.0.0.2"), node("10.0.0.3", state="L")]
    assert problems([view("n2", *ring)], leaving_ok=["10.0.0.3"]) == []
    # only UL: down while leaving is still a problem
    ring[2] = node("10.0.0.3", status="D", state="L")
    assert problems([view("n2", *ring)], leaving_ok=["10.0.0.3"]) == ["10.0.0.3 (r1) is DL, seen from n2"]
    # another node leaving is not
    ring[2] = node("10.0.0.3", state="L")
    assert problems([view("n2", *ring)], leaving_ok=["10.0.0.2"]) == ["10.0.0.3 (r1) is UL, seen from n2"]


def test_node_in_any_state_not_judged_when_the_caller_says():
    # start_rack's nodes outside the rack: any state not judged (UM, UJ, UL, DSE's US, and down too)
    for status, state in (("U", "M"), ("U", "J"), ("U", "L"), ("U", "S"), ("D", "N"), ("D", "M")):
        ring = [node("10.0.0.1"), node("10.0.0.2"), node("10.0.0.3", status=status, state=state)]
        assert problems([view("n2", *ring)], any_ok=["10.0.0.3"]) == []
        assert problems([view("n2", *ring)], any_ok=["10.0.0.2"]) == ["10.0.0.3 (r1) is %s%s, seen from n2" % (status, state)]


def ring_result(*nodes):
    return {"cluster_status": {"dc1": {"nodes": list(nodes)}}}


FULL = ring_result(node("10.0.0.1"), node("10.0.0.2"), node("10.0.0.3", state="L"))
GONE = ring_result(node("10.0.0.1"), node("10.0.0.2"))


def leaving(mode, ring, **netstats):
    netstats.update({"mode": mode} if mode else {})
    return cassandra_leaving_state(netstats, ring, "10.0.0.3")


def test_leaving_state_normal_node():
    ring = ring_result(node("10.0.0.1"), node("10.0.0.2"), node("10.0.0.3"))
    assert leaving("NORMAL", ring) == {"state": "normal", "in_ring": True, "reason": ""}


def test_leaving_state_decommission_in_progress():
    assert leaving("LEAVING", FULL) == {"state": "leaving", "in_ring": True, "reason": ""}


def test_leaving_state_announcing_it_left():
    # streams over, LEFT announced: gone from the others' ring, mode still LEAVING for ~30s
    assert leaving("LEAVING", GONE) == {"state": "leaving", "in_ring": False, "reason": ""}


def test_leaving_state_decommissioned():
    assert leaving("DECOMMISSIONED", GONE) == {"state": "decommissioned", "in_ring": False, "reason": ""}


def test_leaving_state_decommissioned_but_still_in_the_ring():
    out = leaving("DECOMMISSIONED", FULL)
    assert out["state"] == "failed"
    assert "still UL in the ring" in out["reason"]


def test_leaving_state_decommission_failed():
    out = leaving("DECOMMISSION_FAILED", FULL)
    assert out["state"] == "failed"
    assert "DECOMMISSION_FAILED" in out["reason"]
    assert "nodetool decommission on it resumes it" in out["reason"]


def test_leaving_state_not_running_and_gone():
    # decommissioned, then stopped (by hand, or a run that got that far): only stop and disable are left
    out = leaving(None, GONE, failed=True, msg="nodetool error", stderr="Connection refused")
    assert out == {"state": "decommissioned", "in_ring": False,
                   "reason": "not in the ring and its nodetool does not answer (nodetool error (Connection refused))"}


def test_leaving_state_not_answering_for_another_reason():
    # JMX refusing the login, or a node down under another address: never taken as decommissioned
    assert leaving(None, GONE, failed=True, msg="nodetool error", stderr="Authentication failed")["state"] == "normal"
    ring = ring_result(node("10.0.0.1"), node("10.0.0.2"), node("10.0.0.9", status="D"))
    assert leaving(None, ring, failed=True, msg="nodetool error", stderr="Connection refused")["state"] == "normal"


def test_leaving_state_left_to_the_health_check():
    # not answering but in the ring (down), or no ring to compare with: the health check reports it
    assert leaving(None, FULL, failed=True, msg="boom")["state"] == "normal"
    assert leaving("LEAVING", {"msg": "nodetool status failed"})["state"] == "normal"
    assert leaving("LEAVING", {"cluster_status": None})["state"] == "normal"
    # a NORMAL node the ring does not know (wrong address): the ring count check reports it
    assert leaving("NORMAL", GONE) == {"state": "normal", "in_ring": False, "reason": ""}


REMOVING = "RemovalStatus: Removing token (-42). Waiting for replication confirmation from [/10.0.0.2]."
IDLE_REMOVAL = "RemovalStatus: No token removals in process."


# nodetool ring (5.0.7): the rows of a node start with its address and end with one of its tokens
RING_TOKENS = """
Datacenter: dc1
==========
Address   Rack  Status State   Load       Owns    Token
                                                  9000
10.0.0.4  r1    Down   Leaving 1.02 MiB   ?       -42
10.0.0.1  r1    Up     Normal  1.01 MiB   ?       -7
10.0.0.40 r1    Up     Normal  1.01 MiB   ?       5
10.0.0.4  r1    Down   Leaving 1.02 MiB   ?       9000

  Warning: "nodetool ring" is used to output all the tokens of a node.
"""
REMOVING_OTHER = "RemovalStatus: Removing token (5). Waiting for replication confirmation from [/10.0.0.2]."


def removal(ring, **status):
    return cassandra_removal_state(ring, "10.0.0.4", status, tokens=RING_TOKENS)


def state(state, on="", reason=""):
    return {"state": state, "on": on, "reason": reason}


def test_removal_state():
    dl = ring_result(node("10.0.0.1"), node("10.0.0.2"), node("10.0.0.4", status="D", state="L"))
    dn = ring_result(node("10.0.0.1"), node("10.0.0.2"), node("10.0.0.4", status="D"))
    assert removal(dn, n1=IDLE_REMOVAL, n2=IDLE_REMOVAL) == state("start")
    assert removal(dn, n1="", n2="") == state("start")
    assert removal(dl, n1=REMOVING, n2=IDLE_REMOVAL) == state("resume", "n1")
    assert removal(GONE, n1=IDLE_REMOVAL) == state("absent")
    assert removal({"cluster_status": None}, n1=IDLE_REMOVAL) == state("unknown")


def test_removal_found_on_any_node():
    # the first node is idle, the removal runs from another one: waited for there, not started again
    dl = ring_result(node("10.0.0.1"), node("10.0.0.2"), node("10.0.0.4", status="D", state="L"))
    assert removal(dl, n1=IDLE_REMOVAL, n2=REMOVING) == state("resume", "n2")


def test_removal_dl_with_no_coordinator_in_the_run():
    # DL (gossip) but no node of the run removing it: coordinated from elsewhere, or its
    # coordinator restarted (or it died decommissioning): never a second removenode by itself
    dl = ring_result(node("10.0.0.1"), node("10.0.0.2"), node("10.0.0.4", status="D", state="L"))
    assert removal(dl, n1=IDLE_REMOVAL, n2=IDLE_REMOVAL) == state("orphan")
    assert removal(dl, n1=IDLE_REMOVAL, n2="") == state("orphan")


# nodetool gossipinfo on a node that does not coordinate the removal (5.0.7): it shows the node DN in its status
GOSSIP_REMOVING = """/10.0.0.1
  generation:1790684482
  STATUS_WITH_PORT:76:NORMAL,-1112067028005469869
/10.0.0.4
  generation:1790685004
  heartbeat:2147483647
  HOST_ID:3:93a85637-b80c-4d14-9d9e-f041a120f498
  STATUS_WITH_PORT:588:removing,93a85637-b80c-4d14-9d9e-f041a120f498
  INTERNAL_ADDRESS_AND_PORT:9:10.0.0.4:7000
  REMOVAL_COORDINATOR:590:REMOVER,04d1969e-5b13-433d-a198-cf9e5288a55c
/10.0.0.40
  STATUS:12:NORMAL,42
"""


def test_removal_seen_from_a_node_that_does_not_coordinate_it():
    # the first node shows the dead node DN (only the coordinator shows DL): its gossip says "removing"
    dn = ring_result(node("10.0.0.1"), node("10.0.0.2"), node("10.0.0.4", status="D"))
    status = {"n1": IDLE_REMOVAL, "n2": REMOVING}
    assert cassandra_removal_state(dn, "10.0.0.4", status, gossip=GOSSIP_REMOVING, tokens=RING_TOKENS) == state("resume", "n2")
    # coordinated from outside the run (or its coordinator restarted): not started again
    idle = {"n1": IDLE_REMOVAL, "n2": IDLE_REMOVAL}
    assert cassandra_removal_state(dn, "10.0.0.4", idle, gossip=GOSSIP_REMOVING) == state("orphan")
    # gossip of other nodes only (10.0.0.40 is not 10.0.0.4), or with the port in the header
    assert cassandra_removal_state(dn, "10.0.0.40", idle, gossip=GOSSIP_REMOVING)["state"] == "absent"
    other = ring_result(node("10.0.0.1"), node("10.0.0.40", status="D"))
    assert cassandra_removal_state(other, "10.0.0.40", idle, gossip=GOSSIP_REMOVING)["state"] == "start"
    for header in ("/10.0.0.4:7000", "node4.example/10.0.0.4"):
        gossip = GOSSIP_REMOVING.replace("/10.0.0.4\n", header + "\n")
        assert cassandra_removal_state(dn, "10.0.0.4", idle, gossip=gossip)["state"] == "orphan"
    v6 = ring_result(node("10.0.0.1"), node("0:0:0:0:0:0:0:4", status="D"))
    for header in ("/[0:0:0:0:0:0:0:4]:7000", "/0:0:0:0:0:0:0:4"):
        gossip = GOSSIP_REMOVING.replace("/10.0.0.4\n", header + "\n")
        assert cassandra_removal_state(v6, "0:0:0:0:0:0:0:4", idle, gossip=gossip)["state"] == "orphan"
    # removed already (no more "removing"): not a removal in progress
    removed = GOSSIP_REMOVING.replace("removing,", "removed,")
    assert cassandra_removal_state(dn, "10.0.0.4", idle, gossip=removed)["state"] == "start"


def test_removal_state_busy_with_another_node():
    # a node removes another node (its token is not one of 10.0.0.4's): never waited for as this one's
    dn = ring_result(node("10.0.0.1"), node("10.0.0.2"), node("10.0.0.4", status="D"))
    assert removal(dn, n1=IDLE_REMOVAL, n2=REMOVING_OTHER) == state(
        "busy", "n2", "n2 is removing another node (token 5, not one of 10.0.0.4's)")
    dl = ring_result(node("10.0.0.1"), node("10.0.0.2"), node("10.0.0.4", status="D", state="L"))
    assert removal(dl, n1=REMOVING_OTHER, n2=REMOVING_OTHER)["reason"] == \
        "n1, n2 are removing another node (token 5, not one of 10.0.0.4's)"
    # this one's removal on n1, another on n2: not one removal to wait for
    assert removal(dl, n1=REMOVING, n2=REMOVING_OTHER) == state(
        "busy", "n1, n2", "n2 is removing another node (token 5, not one of 10.0.0.4's)")
    # its tokens unknown (nodetool ring failed): can't tell whose removal it is
    out = cassandra_removal_state(dl, "10.0.0.4", {"n1": REMOVING}, tokens="")
    assert out == state("busy", "n1", "n1 is removing a node, and nodetool ring did not list 10.0.0.4's tokens to tell which")
    # this one's removal, but other nodes are leaving too
    two = ring_result(node("10.0.0.1"), node("10.0.0.5", status="D", state="L"), node("10.0.0.4", status="D", state="L"))
    assert removal(two, n1=REMOVING) == state("busy", "n1", "n1 is removing 10.0.0.4, but other nodes are leaving too (10.0.0.5)")
    # two coordinators of this one
    assert removal(dl, n1=REMOVING, n2=REMOVING) == state("busy", "n1, n2", "n1, n2 are all removing 10.0.0.4")


def test_removal_state_token_of_this_node():
    # any of its tokens (the coordinator prints the first one it has), its address with a port or brackets
    dl = ring_result(node("10.0.0.1"), node("10.0.0.4", status="D", state="L"))
    other_token = REMOVING.replace("(-42)", "(9000)")
    assert removal(dl, n1=other_token) == state("resume", "n1")
    # the lone token line above the rows and the warning are not rows; 10.0.0.40 is not 10.0.0.4
    assert removal(dl, n1=REMOVING.replace("(-42)", "(-7)"))["state"] == "busy"
    with_port = RING_TOKENS.replace("10.0.0.4  ", "10.0.0.4:7000  ")
    assert cassandra_removal_state(dl, "10.0.0.4", {"n1": REMOVING}, tokens=with_port) == state("resume", "n1")
    v6 = ring_result(node("10.0.0.1"), node("0:0:0:0:0:0:0:4", status="D", state="L"))
    ring6 = RING_TOKENS.replace("10.0.0.4  ", "[0:0:0:0:0:0:0:4]:7000  ")
    assert cassandra_removal_state(v6, "0:0:0:0:0:0:0:4", {"n1": REMOVING}, tokens=ring6) == state("resume", "n1")


def force_ring(*nodes):
    return {"cluster_status": {"dc1": {"nodes": list(nodes)}}}


FORCE_DN = force_ring(node("10.0.0.1"), node("10.0.0.2"), node("10.0.0.4", status="D"))
FORCE_DL = force_ring(node("10.0.0.1"), node("10.0.0.2"), node("10.0.0.4", status="D", state="L"))


def test_force_runs_on_the_coordinator():
    # n2 coordinates the removal (only it shows the node DL): forced there, not on the first node
    rings = {"n1": FORCE_DN, "n2": FORCE_DL}
    assert cassandra_removal_force_target(rings, "10.0.0.4", state("resume", "n2")) == {"on": "n2", "reason": ""}


def test_force_without_a_coordinator_on_a_node_showing_it_dl():
    # it died decommissioning (DL on every node), or a node still has it DL: the first of those
    rings = {"n1": FORCE_DN, "n2": FORCE_DL, "n3": FORCE_DL}
    assert cassandra_removal_force_target(rings, "10.0.0.4", state("orphan")) == {"on": "n2", "reason": ""}


def test_force_refused():
    busy = state("busy", "n2", "n2 is removing another node (token 5, not one of 10.0.0.4's)")
    out = cassandra_removal_force_target({"n1": FORCE_DL}, "10.0.0.4", busy)
    assert out["on"] == "" and out["reason"].startswith(busy["reason"] + ": removenode force would finish that too")
    # the coordinator also shows another node leaving: forcing there would finish it too
    leaving = force_ring(node("10.0.0.1"), node("10.0.0.3", state="L"), node("10.0.0.4", status="D", state="L"))
    out = cassandra_removal_force_target({"n1": FORCE_DN, "n2": leaving}, "10.0.0.4", state("resume", "n2"))
    assert out["on"] == "" and out["reason"].startswith("Other nodes are leaving as n2 sees them (10.0.0.3)")
    # the coordinator's ring not readable
    out = cassandra_removal_force_target({"n1": FORCE_DN, "n2": {"msg": "boom"}}, "10.0.0.4", state("resume", "n2"))
    assert out["reason"] == "n2 is removing 10.0.0.4, but its ring could not be read (nodetool status): run this again."
    # a live node leaving: not a removal
    ul = force_ring(node("10.0.0.1"), node("10.0.0.4", state="L"))
    assert "is UL: a live node leaving" in cassandra_removal_force_target({"n1": ul}, "10.0.0.4", state("start"))["reason"]
    # being removed (gossip) with no coordinator nor DL in the run: says where to go, no dead end
    out = cassandra_removal_force_target({"n1": FORCE_DN, "n2": FORCE_DN}, "10.0.0.4", state("orphan"))
    assert "no node of this run is removing it or shows it DL" in out["reason"]
    assert "cassandra_dead_node_new_removal=true" in out["reason"]
    # no removal at all
    out = cassandra_removal_force_target({"n1": FORCE_DN}, "10.0.0.4", state("start"))
    assert out["reason"] == "10.0.0.4 is DN: no removal of it is in progress, run removenode first (the default method)."


def findings(host, views, expected=3, **kwargs):
    checks = dict(gossip=UP, binary=UP, netstats=IDLE, schema=AGREED)
    checks.update(kwargs)
    return cassandra_health_findings(views, expected, host, **checks)


NAMES = {"10.0.0.1": "n1", "10.0.0.2": "n2", "10.0.0.3": "n3"}


def test_findings_carry_the_sentences():
    ring = [node("10.0.0.1"), node("10.0.0.2", status="D")]
    found = findings("n1", [view("n1", *ring)])
    assert [f["text"] for f in found] == problems([view("n1", *ring)])
    assert found[0] == {"kind": "state", "address": "10.0.0.2", "name": None, "dc": "dc1", "rack": "r1", "state": "DN",
                        "seen_from": "n1",
                        "text": "10.0.0.2 (r1) is DN, seen from n1"}
    assert found[1]["kind"] == "count" and found[1]["ring"] == 2


def test_report_names_ipv6_nodes_as_the_inventory_writes_them():
    ring = [node("2001:db8:0:0:0:0:0:1"), node("2001:db8:0:0:0:0:0:4", status="D")]
    per_host = {"n1": findings("n1", [view("n1", *ring)], expected=2)}
    lines = cassandra_health_report(per_host, "c", ["n1", "n4"], unreachable=["n4"],
                                    names={"2001:db8::1": "n1", "2001:db8::4": "n4", "n1": "n1", "n4": "n4"})["lines"]
    assert lines[1] == "  ring:  n4 2001:db8:0:0:0:0:0:4 (r1) DN   seen from n1"
    assert lines[-3].startswith("WAY OUT  bring n4 back (not reached over SSH, down in the ring)")


def test_report_healthy():
    ring = [node("10.0.0.1"), node("10.0.0.2"), node("10.0.0.3")]
    report = cassandra_health_report(dict((h, findings(h, [view(h, *ring)])) for h in ("n1", "n2", "n3")),
                                     "my_cluster", ["n1", "n2", "n3"], names=NAMES, members=3)
    assert report == {"healthy": True, "problems": 0,
                      "lines": ["HEALTHY  my_cluster  3 nodes  3 UN, schema agreed, no streams, ports open"]}


def test_report_each_problem_once_with_who_saw_it():
    ring = [node("10.0.0.1"), node("10.0.0.2", status="D", rack="r2"), node("10.0.0.3"), node("10.0.0.7"),
            node("10.0.0.8")]
    per_host = {}
    for host, address in (("n1", "10.0.0.1"), ("n3", "10.0.0.3")):
        cql = {"results": [{"item": {"name": "CQL", "host": address, "port": 9042}, "failed": True}]}
        per_host[host] = findings(host, [view(host, *ring), view("n1" if host != "n1" else "n3", *ring)],
                                  ports=cql, netstats={"mode": "NORMAL", "streaming": host == "n3"})
    report = cassandra_health_report(per_host, "my_cluster", ["n1", "n2", "n3"], unreachable=["n2"],
                                     absent=["n7", "n8"], names=NAMES,
                                     topology_command="ansible-playbook community.cassandra.topology")
    assert report["healthy"] is False and report["problems"] == 5
    assert report["lines"] == [
        "NOT HEALTHY  my_cluster  2 nodes checked, 5 problems",
        "  ring:     n2 10.0.0.2 (r2) DN   seen from n1, n3",
        "  ring:     5 members, inventory 3   seen from n1, n3",
        "  ports:    CQL 9042 not answering on n1, n3",
        "  streams:  in progress on n3",
        "  ssh:      not reached by Ansible: n2",
        "  not counted, marked cassandra_node_state: absent: n7, n8",
        "WAY OUT",  # n2 down and not reached: one item
        "  1. bring n2 back (not reached over SSH, down in the ring): its server first,",
        "     then Cassandra, then run this again; a node that can't be recovered:",
        "     replace_node",
        P, "  2. remove n7, n8 from the ring:",
        "     ansible-playbook community.cassandra.topology",
        P, "  3. wait for the streams to end (nodetool netstats), then run this again",
    ]


def test_report_a_clock_not_in_sync_once_with_the_way_out():
    # the clocks finding (cassandra_clock_health) set on every node: one row, its command in the TODO
    ring = [node("10.0.0.1"), node("10.0.0.2"), node("10.0.0.3")]
    clocks = {"kind": "clocks", "text": "n2 OFF, n3 NO TIME SYNC (CLOCKS above says why)",
              "command": "ansible-playbook -i inv.yml community.cassandra.sync_clocks --check"}
    per_host = dict((h, findings(h, [view(h, *ring)]) + [clocks]) for h in ("n1", "n2", "n3"))
    report = cassandra_health_report(per_host, "my_cluster", ["n1", "n2", "n3"], names=NAMES, members=3)
    assert report["healthy"] is False and report["problems"] == 1
    assert report["lines"] == [
        "NOT HEALTHY  my_cluster  3 nodes checked, 1 problem",
        "  clocks:  n2 OFF, n3 NO TIME SYNC (CLOCKS above says why)",
        "WAY OUT  bring the clocks in sync with sync_clocks (--check first shows what it",
        "  would do and changes nothing):",
        "  ansible-playbook -i inv.yml community.cassandra.sync_clocks",
    ]
    # with a node down too: the clocks after the ring, their item last
    per_host["n1"] = findings("n1", [view("n1", node("10.0.0.1"), node("10.0.0.2", status="D"), node("10.0.0.3"))]) + [clocks]
    lines = cassandra_health_report(per_host, "my_cluster", ["n1", "n2", "n3"], names=NAMES, members=3)["lines"]
    assert lines[1].startswith("  ring:    n2 10.0.0.2 (r1) DN") and lines[2].startswith("  clocks:  n2 OFF")
    assert lines[-3].startswith("  2. bring the clocks in sync")


def test_report_an_unreachable_host_known_by_no_address_taken_for_the_one_node_down():
    # no ansible_host, no facts (Ansible reached it by name): its ring entry is the one no host has
    ring = [node("10.0.0.1"), node("10.0.0.2"), node("10.0.0.4", status="D")]
    names = {"10.0.0.1": "n1", "10.0.0.2": "n2", "n1": "n1", "n2": "n2", "n3": "n3"}
    per_host = dict((h, findings(h, [view(h, *ring)])) for h in ("n1", "n2"))
    status = view("n1", *ring)["result"]["cluster_status"]
    lines = cassandra_health_report(per_host, "c", ["n1", "n2", "n3"], unreachable=["n3"], names=names, ring=status)["lines"]
    assert lines[1:3] == ["  ring:  n3? 10.0.0.4 (r1) DN   seen from n1, n2", "  ssh:   not reached by Ansible: n3"]
    # the way out names the host (the guess is the ring line's)
    assert lines[3:] == ["WAY OUT  bring n3 back (not reached over SSH, taken for the node down in the",
                         "  ring): its server first, then Cassandra, then run this again; a node that",
                         "  can't be recovered: replace_node"]
    # two such hosts, a host known by an address, or no ring given: no guess
    names4 = dict(names, n4="n4")
    lines = cassandra_health_report(per_host, "c", ["n1", "n2", "n3", "n4"], unreachable=["n3", "n4"], names=names4,
                                    ring=status)["lines"]
    assert "  ring:  10.0.0.4 (r1) DN   seen from n1, n2" in lines
    lines = cassandra_health_report(per_host, "c", ["n1", "n2", "n3"], unreachable=["n3"], names=names)["lines"]
    assert "  ring:  10.0.0.4 (r1) DN   seen from n1, n2" in lines
    # n3 UN in the ring (its entry no host has either) and an old dead node: two candidates, no guess
    ring5 = ring + [node("10.0.0.3")]
    per_host5 = dict((h, findings(h, [view(h, *ring5)], expected=4)) for h in ("n1", "n2"))
    lines = cassandra_health_report(per_host5, "c", ["n1", "n2", "n3"], unreachable=["n3"], names=names,
                                    ring=view("n1", *ring5)["result"]["cluster_status"])["lines"]
    assert "  ring:  10.0.0.4 (r1) DN   seen from n1, n2" in lines
    lines = cassandra_health_report(per_host, "c", ["n1", "n2", "n3"], unreachable=["n3"],
                                    names=dict(names, **{"10.0.0.3": "n3"}), ring=status)["lines"]
    assert "  ring:  10.0.0.4 (r1) DN   seen from n1, n2" in lines
    assert lines[-5:] == ["WAY OUT", "  1. start Cassandra on 10.0.0.4 (its server first if it is down); a node that",
                          "     can't be recovered: replace_node", P, "  2. reach n3 over SSH, then run this again"]


def test_report_node_level_failures():
    per_host = {"n1": findings("n1", [{"from": "n1", "result": {"msg": "nodetool error: boom"}}], expected=1,
                               gossip={"is_up": False}, binary={}, schema={"failed": True, "msg": "2 schema versions"},
                               netstats={"failed": True, "msg": "refused"})}
    lines = cassandra_health_report(per_host, "c", ["n1"])["lines"]
    assert lines == ["NOT HEALTHY  c  1 node checked, 5 problems",
                     "  nodetool:  status failed on n1: nodetool error: boom",
                     "  gossip:    not running on n1",
                     "  CQL:       native transport not running on n1",
                     "  netstats:  failed on n1: refused",
                     "  schema:    disagreement: 2 schema versions"]


def test_report_same_error_on_several_nodes_once():
    down = {"failed": True, "msg": "Connection refused"}
    per_host = dict((h, findings(h, [{"from": h, "result": {"msg": "Connection refused"}}], expected=1, netstats=down))
                    for h in ("n1", "n2", "n3"))
    assert cassandra_health_report(per_host, "c", ["n1", "n2", "n3"])["lines"] == [
        "NOT HEALTHY  c  3 nodes checked, 2 problems",
        "  nodetool:  status failed on n1..n3: Connection refused",
        "  netstats:  failed on n1..n3: Connection refused"]


def test_report_error_that_is_not_text():
    per_host = {"n1": [{"kind": "netstats", "on": "n1", "error": None, "text": "x"}]}
    assert cassandra_health_report(per_host, "c", ["n1"])["lines"][1] == "  netstats:  failed on n1: None"


def test_the_jmx_message_is_not_followed_by_nodetool_line():
    from ansible_collections.community.cassandra.plugins.filter.cassandra_health import _error
    msg = ("nodetool gets no answer from JMX on 127.0.0.1:7199 (Connection refused): Cassandra is not running there, or"
           " its JMX listens on another port (module option port; cassandra_jmx_port in the roles). Check:"
           " systemctl status cassandra, and its system.log")
    err = "nodetool: Failed to connect to '127.0.0.1:7199' - ConnectException: 'Connection refused'.\n"
    assert _error({"failed": True, "msg": msg, "stderr": err}) == msg


@pytest.mark.parametrize("field, address, same", [
    ("/10.0.0.4", "10.0.0.4", True), ("host/10.0.0.4", "10.0.0.4", True), ("10.0.0.4:7000", "10.0.0.4", True),
    ("/10.0.0.40", "10.0.0.4", False), ("[0:0:0:0:0:0:0:4]:7000", "0:0:0:0:0:0:0:4", True),
    # nodetool prints IPv6 in full, the inventory may write it compressed
    ("/0:0:0:0:0:0:0:4", "::4", True), ("[0:0:0:0:0:0:0:4]:7000", "::4", True), ("/0:0:0:0:0:0:0:5", "::4", False),
    ("/0:0:0:0:0:0:0:4:7000", "0:0:0:0:0:0:0:4", True), ("/0:0:0:0:0:0:0:4:7000", "::4", True),
    ("  STATUS:12:removing,abc", "10.0.0.4", False)])
def test_a_nodetool_field_is_an_address_however_written(field, address, same):
    from ansible_collections.community.cassandra.plugins.filter.cassandra_health import _same_address
    assert _same_address(field, address) is same


def test_schema_disagreement_is_a_warning_while_an_upgrade_mixes_versions():
    ring = [node("10.0.0.1")]
    differ = {"failed": True, "msg": "The cluster has not reached consensus on the schema"}
    assert problems([view("n1", *ring)], expected=1, schema=differ) == [
        "schema disagreement: The cluster has not reached consensus on the schema"]
    assert problems([view("n1", *ring)], expected=1, schema=differ, mixed_versions=True, target="5.0.4") == []
    found = cassandra_health_findings([view("n1", *ring)], 1, "n1", schema=differ, mixed_versions=True, target="5.0.4")
    assert found == [{"kind": "warning", "what": "schema", "msg": differ["msg"],
                      "text": "schema versions differ: expected while the versions are mixed, agreed again once every node runs 5.0.4"}]
    assert cassandra_health_findings([view("n1", *ring)], 1, "n1", schema=differ, mixed_versions=True)[0]["text"].endswith(
        "once every node runs the same version")
    # the report counts no warning; a nodetool failure stays a problem
    assert cassandra_health_report({"n1": found}, "c", ["n1"])["healthy"] is True
    assert problems([view("n1", *ring)], expected=1, schema={"failed": True, "msg": "nodetool error: boom"}, mixed_versions=True) == [
        "schema disagreement: nodetool error: boom"]


def test_schema_disagreement_read_with_failed_when_false():
    # the play reads cassandra_schema with failed_when: false, which clears failed: agreed says it
    ring = [node("10.0.0.1")]
    msg = "The cluster has not reached consensus on the schema: 2 versions, a on 10.0.0.1; b on 10.0.0.2"
    differ = {"failed": False, "failed_when_result": False, "agreed": False, "msg": msg, "schema_status": {"a": [], "b": []}}
    assert problems([view("n1", *ring)], expected=1, schema=differ) == ["schema disagreement: " + msg]
    agreed = {"failed": False, "agreed": True, "msg": "The cluster has reached schema consensus", "schema_status": {"a": []}}
    assert problems([view("n1", *ring)], expected=1, schema=agreed) == []
    # a module that died without a result of its own: said too
    died = {"failed": False, "failed_when_result": False, "msg": "MODULE FAILURE"}
    assert problems([view("n1", *ring)], expected=1, schema=died) == ["schema disagreement: MODULE FAILURE"]
    # some nodes UNREACHABLE for describecluster (cassandra_schema's unreachable_nodes): not counted, but the
    # others disagreeing, or a failed last read, are still a problem
    both = dict(differ, unreachable_nodes=["10.0.0.3"], msg=msg + " (unreachable, not counted: 10.0.0.3)")
    assert problems([view("n1", *ring)], expected=1, schema=both) == ["schema disagreement: " + both["msg"]]
    failed = {"failed": False, "agreed": False, "msg": "nodetool error: boom", "schema_status": {"a": []},
              "unreachable_nodes": ["10.0.0.3"]}
    assert problems([view("n1", *ring)], expected=1, schema=failed) == ["schema disagreement: nodetool error: boom"]
    agreed_but_one = dict(agreed, unreachable_nodes=["10.0.0.3"])
    assert problems([view("n1", *ring)], expected=1, schema=agreed_but_one) == []
    # skipped, or the peer unreachable (its own finding): no schema problem
    assert problems([view("n1", *ring)], expected=1, schema={"skipped": True, "msg": "x"}) == []
    assert problems([view("n1", *ring)], expected=1, schema={"unreachable": True, "msg": "ssh: no route"}) == []


def test_report_settings_to_review_after_the_nodes_state():
    # the findings of cassandra_suspicious_settings (two lines each): their own block, last, no problem
    settings = ["heap 256M (cassandra_heap_size) on n1: too small, Cassandra needs 2G to 31G (under 32G)",
                "  set cassandra_heap_size; kept on purpose: list heap_size in cassandra_settings_kept_on_purpose"]
    report = cassandra_health_report({"n1": []}, "c", ["n1"], settings=settings)
    assert report["healthy"] and report["lines"] == [
        "HEALTHY  c  1 node  1 UN, schema agreed, no streams, ports open", "", "SETTINGS TO REVIEW",
        "  heap 256M (cassandra_heap_size) on n1: too small, Cassandra needs 2G to 31G",
        "      (under 32G)",
        "    set cassandra_heap_size; kept on purpose: list heap_size in",
        "        cassandra_settings_kept_on_purpose"]
    # S28 (two nodes, the RAM known): each row within 79 columns, its next lines further in than the line under it
    settings = ["heap 256M (cassandra_heap_size) on h-n1, h-n2: too small, Cassandra needs 2G to 31G (at most half"
                " the RAM, under 32G)", settings[1]]
    lines = cassandra_health_report({"n1": []}, "c", ["n1"], settings=settings)["lines"][3:]
    assert max(len(line) for line in lines) <= 79
    assert lines[1:3] == ["      to 31G (at most half the RAM, under 32G)", "    set cassandra_heap_size; kept on purpose: list heap_size in"]
    assert cassandra_health_report({"n1": []}, "c", ["n1"], settings=[])["lines"][1:] == []

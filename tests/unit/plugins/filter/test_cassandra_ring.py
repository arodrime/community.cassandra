from __future__ import (absolute_import, division, print_function)
__metaclass__ = type

import os
import re
import socket

import pytest

from ansible_collections.community.cassandra.plugins.filter import cassandra_ring
from ansible_collections.community.cassandra.plugins.filter.cassandra_ring import CUT_HOST_IDS as CUT, cassandra_ring_report
from ansible_collections.community.cassandra.plugins.filter.cassandra_ring import cassandra_dead_address, cassandra_dead_node_refusal
from ansible_collections.community.cassandra.plugins.modules.cassandra_status import cluster_up_down

FIXTURES_DIR = os.path.join(os.path.dirname(__file__), "..", "modules", "fixtures")


def fixture(name):
    with open(os.path.join(FIXTURES_DIR, name)) as f:
        return cluster_up_down(f.read())


@pytest.fixture(autouse=True)
def no_dns(monkeypatch):
    """Names resolve only through this table, never through the real DNS."""
    names = {"node9.example": ["10.0.0.9"]}

    def getaddrinfo(name, port):
        if name not in names:
            raise socket.gaierror("unknown")
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (a, 0)) for a in names[name]]
    monkeypatch.setattr(cassandra_ring.socket, "getaddrinfo", getaddrinfo)


def node(address, status="U", state="N", load="1.0 GiB", rack="r1"):
    return {"address": address, "status": status, "state": state, "load": load, "tokens": "16",
            "owns": "33.3%", "host_id": "id-" + address, "rack": rack}


def ring(*nodes, **dcs):
    status = {"dc1": {"nodes": list(nodes)}} if nodes else {}
    status.update((dc, {"nodes": n}) for dc, n in dcs.items())
    return status


def test_matching_ring_and_inventory():
    lines = cassandra_ring_report(ring(node("10.0.0.1"), node("10.0.0.2", load="512.0 MiB")),
                                  {"n1": ["n1", "10.0.0.1"], "n2": ["10.0.0.2"]})
    assert lines == [
        'ALL 2 NODES UP',
        '',
        'Datacenter: dc1',
        '',
        ' Node  --  Address   Load       Tokens  Owns   Host ID      Rack',
        ' n1    UN  10.0.0.1  1.0 GiB    16      33.3%  id-10.0.0.1  r1',
        ' n2    UN  10.0.0.2  512.0 MiB  16      33.3%  id-10.0.0.2  r1',
        '',
        '  dc1   2 nodes   2 up   load 1.5 GiB',
        '',
        'The ring and the inventory match (2 nodes)']


def test_summary_counts_every_state_and_unknown_load():
    lines = cassandra_ring_report(
        ring(node("10.0.0.1"), node("10.0.0.2", "D", load="?"), node("10.0.0.3", state="J", load="100 KiB"),
             node("10.0.0.4", state="L"), node("10.0.0.5", "D", "L", load="1,5 GiB"), node("10.0.0.6", state="M")),
        dict(("n%d" % i, ["10.0.0.%d" % i]) for i in range(1, 7)))
    assert "  dc1   6 nodes   4 up, 2 down, 1 joining, 2 leaving, 1 moving   load 4.5 GiB (1 unknown)" in lines
    # DL: down (its state said in the table); the nodes in motion are the ones up; the verdict first
    assert lines[0] == u"2 NODES DOWN: n2 (dc1/r1), n5 (dc1/r1) \u2014 1 JOINING: n3 \u2014 1 LEAVING: n4 \u2014 1 MOVING: n6"


def test_mismatches_both_ways():
    # two ring addresses no host has: no guess for n3
    lines = cassandra_ring_report(ring(node("10.0.0.1"), node("10.0.0.7", "D"), node("10.0.0.8", "D")),
                                  {"n1": ["10.0.0.1"], "n2": ["10.0.0.2"], "n3": ["n3"]}, unreachable=["n3"])
    assert " -     DN  10.0.0.7  1.0 GiB  16      33.3%  id-10.0.0.7  r1    \u2190 down" in lines
    assert lines[:2] == [u"2 NODES DOWN: 10.0.0.7 (dc1/r1), 10.0.0.8 (dc1/r1) \u2014 1 NODE NOT REACHED: n3",
                         "WARNING  ring and inventory differ"]
    assert lines[-3:] == ["",
                          "In the inventory, not in the ring: n2, n3 (unreachable)",
                          "In the ring, not in the inventory: 10.0.0.7 (dc1, DN), 10.0.0.8 (dc1, DN)"]


def test_an_unreachable_host_known_by_no_address_taken_for_the_one_ring_node_no_host_has():
    # Ansible reached h3 by its name (no ansible_host, no facts now): gossip still says UN
    inventory = {"h1": ["h1", "10.0.0.1"], "h2": ["h2", "10.0.0.2"], "h3": ["h3"]}
    status = ring(node("10.0.0.4"), node("10.0.0.2"), node("10.0.0.1"))
    lines = cassandra_ring_report(status, inventory, unreachable=["h3"], cluster="c", seen_from="h1",
                                  places={"h3": ["dc1", "r1"]})
    # never ALL 3 NODES UP while one is not reached; a guess is no match, nor a difference seen: not checked
    assert lines[:3] == ["1 NODE NOT REACHED: h3", "  c  seen from h1",
                         "  ring and inventory: 3 nodes in the ring, h3 not checked (not reached)"]
    assert "WARNING  ring and inventory differ" not in lines
    assert " h3?   UN  10.0.0.4  1.0 GiB  16      33.3%  id-10.0.0.4  r1" in lines
    assert lines[-1] == ("h3 not reached by Ansible: taken for 10.0.0.4, the only node of the ring no host has (its"
                         " ansible_host or cassandra_listen_address in the inventory would say for sure)")
    # down too: the verdict names the guess as such
    down = ring(node("10.0.0.4", "D"), node("10.0.0.2"), node("10.0.0.1"))
    assert cassandra_ring_report(down, inventory, unreachable=["h3"])[0] == "1 NODE DOWN: h3? (dc1/r1)"
    # in another rack than that node, or two such hosts: no guess
    lines = cassandra_ring_report(status, inventory, unreachable=["h3"], places={"h3": ["dc1", "r2"]})
    assert lines[:2] == ["1 NODE NOT REACHED: h3", "WARNING  ring and inventory differ"]
    lines = cassandra_ring_report(status, dict(inventory, h4=["h4"]), unreachable=["h3", "h4"])
    assert lines[:2] == ["2 NODES NOT REACHED: h3, h4", "WARNING  ring and inventory differ"]
    # known by its address (the import's ansible_host): matched, not reached
    lines = cassandra_ring_report(status, dict(inventory, h3=["h3", "10.0.0.4"]), unreachable=["h3"])
    assert " h3    UN  10.0.0.4  1.0 GiB  16      33.3%  id-10.0.0.4  r1" in lines
    assert lines[0] == "1 NODE NOT REACHED: h3" and lines[-1] == "The ring and the inventory match (3 nodes)"


def test_unreachable_host_found_by_its_resolved_name():
    lines = cassandra_ring_report(ring(node("10.0.0.9", "D")), {"node9.example": ["node9.example", ""]},
                                  unreachable=["node9.example"])
    assert lines[4:6] == [" Node           --  Address   Load     Tokens  Owns   Host ID      Rack",
                          " node9.example  DN  10.0.0.9  1.0 GiB  16      33.3%  id-10.0.0.9  r1    \u2190 down"]
    assert lines[0] == "1 NODE DOWN: node9.example (dc1/r1)" and lines[-1] == "The ring and the inventory match (1 node)"


def test_multi_dc_fixture_grouped_by_dc():
    lines = cassandra_ring_report(fixture("nodetool_status_multi_dc.txt"),
                                  {"a": ["10.0.0.1"], "b": ["10.0.1.1"]})
    assert lines == [
        'ALL 2 NODES UP',
        '',
        'Datacenter: datacenter1',
        '',
        ' Node  --  Address   Load     Tokens  Owns   Host ID                               Rack',
        ' a     UN  10.0.0.1  1.0 GiB  16      50.0%  aaaaaaaa-1111-1111-1111-111111111111  rack1',
        '',
        '  datacenter1   1 node   1 up   load 1.0 GiB',
        '',
        'Datacenter: datacenter2',
        '',
        ' Node  --  Address   Load     Tokens     Owns   Host ID                               Rack',
        ' b     UN  10.0.1.1  2.0 GiB  123456789  50.0%  bbbbbbbb-2222-2222-2222-222222222222  rack2',
        '',
        '  datacenter2   1 node   1 up   load 2.0 GiB',
        '',
        'The ring and the inventory match (2 nodes)']


def test_token_per_node_fixture_down_node_unknown_load():
    lines = cassandra_ring_report(fixture("nodetool_status_token_per_node.txt"),
                                  {"a": ["10.100.100.136"], "b": ["10.100.100.137"]})
    assert "  datacenter1   2 nodes   1 up, 1 down   load 648.2 GiB (1 unknown)" in lines
    assert lines[0] == "1 NODE DOWN: b (datacenter1/rack2)"


def test_small_loads_and_empty_ring():
    assert "  dc1   1 node   1 up   load 512 B" in cassandra_ring_report(ring(node("10.0.0.1", load="512 bytes")),
                                                                         {"n1": ["10.0.0.1"]})
    assert cassandra_ring_report({}, {"n1": ["10.0.0.1"]}) == [
        'In the inventory, not in the ring: n1']


def test_ipv6_ring_address_matches_the_compressed_facts():
    lines = cassandra_ring_report(ring(node("2001:db8:0:0:0:0:0:1")), {"a": ["a", "2001:db8::1", "fe80::1%eth0"]})
    assert lines[5].split()[0] == "a"
    assert lines[-3:] == [
        '  dc1   1 node   1 up   load 1.0 GiB',
        '',
        'The ring and the inventory match (1 node)']


def test_explicit_address_wins_first_host_wins_and_ips_never_resolved(monkeypatch):
    asked = []
    real = cassandra_ring.socket.getaddrinfo

    def spy(name, port):
        asked.append(name)
        return real(name, port)
    monkeypatch.setattr(cassandra_ring.socket, "getaddrinfo", spy)
    # node9.example resolves to 10.0.0.9, but n1 is known by that address;
    # 10.0.0.7 is nobody's, so the unmatched names are resolved
    lines = cassandra_ring_report(ring(node("10.0.0.9"), node("10.0.0.5"), node("10.0.0.7")),
                                  {"n1": ["10.0.0.9", "fe80::1"], "node9.example": ["node9.example"],
                                   "n2": ["10.0.0.5"], "n3": ["10.0.0.5"]})
    assert [line.split()[0] for line in lines[6:8]] == ["n1", "n2"]
    assert asked == ["node9.example"]


def test_no_dns_when_every_ring_address_is_known(monkeypatch):
    def fail(name, port):
        raise AssertionError("resolved " + name)
    monkeypatch.setattr(cassandra_ring.socket, "getaddrinfo", fail)
    lines = cassandra_ring_report(ring(node("10.0.0.1")), {"n1": ["n1", "10.0.0.1"], "n2": ["n2"]})
    assert lines[:2] == ["ALL 1 NODE UP", "WARNING  ring and inventory differ"]
    assert lines[-1] == "In the inventory, not in the ring: n2"


def test_limited_run_labels_the_other_ring_nodes():
    lines = cassandra_ring_report(ring(node("10.0.0.1"), node("10.0.0.2")), {"n1": ["10.0.0.1"]}, limited=True)
    assert lines[-4:] == [
        '',
        '  dc1   2 nodes   2 up   load 2.0 GiB',
        '',
        'In the ring, not in this run (--limit): 10.0.0.2 (dc1, UN)']


def test_sub_group_named_and_other_inventory_hosts_told_apart():
    # cassandra_hosts=dc1_nodes, a sub-group: a ring node that is another host of the inventory is named as such
    lines = cassandra_ring_report(
        ring(node("10.0.0.1"), node("10.0.0.2"), node("10.0.0.9", "D")), {"n1": ["10.0.0.1"], "n3": ["10.0.0.3"]},
        group="group dc1_nodes", outside={"n2": ["n2", "10.0.0.2"], "other": ["other", ""]})
    assert " -     UN  10.0.0.2  1.0 GiB  16      33.3%  id-10.0.0.2  r1" in lines
    assert lines[-7:-4] == [
        '',
        '  dc1   3 nodes   2 up, 1 down   load 3.0 GiB',
        '']
    # (a note over 79 columns: its items a row each under its head)
    assert lines[-3:] == [
        'In the ring and the inventory, not in group dc1_nodes: 10.0.0.2 = n2 (dc1, UN)',
        'In the ring, not in group dc1_nodes nor found elsewhere in the inventory:',
        '  10.0.0.9 (dc1, DN)']
    lines = cassandra_ring_report(ring(node("10.0.0.1")), {"n1": ["10.0.0.1"]}, group="group dc1_nodes", outside={})
    assert lines[-1] == "The ring and group dc1_nodes match (1 node)"


def test_other_hosts_matched_by_address_only(monkeypatch):
    # no resolution of the names of the hosts outside the run (a big inventory would be slow)
    monkeypatch.setattr(cassandra_ring.socket, "getaddrinfo", lambda name, port: pytest.fail("resolved " + name))
    lines = cassandra_ring_report(ring(node("10.0.0.1"), node("2001:db8:0:0:0:0:0:2")), {"n1": ["10.0.0.1"]},
                                  outside={"n2": ["n2.example", "2001:db8::2"]}, limited=True)
    assert lines[-2:] == ["In the ring and the inventory, not in this run (--limit):", "  2001:db8:0:0:0:0:0:2 = n2 (dc1, UN)"]
    # the other hosts of the cluster under --limit: said, not a problem for the verdict
    assert lines[0] == "ALL 2 NODES UP"


def test_hosts_marked_absent_still_in_the_ring():
    outside = {"n3": ["n3", "10.0.0.3"], "m1": ["m1", "10.0.0.9"]}
    lines = cassandra_ring_report(ring(node("10.0.0.1"), node("10.0.0.3", state="L"), node("10.0.0.9")),
                                  {"n1": ["10.0.0.1"]}, group="group prod", outside=outside, absent=["n3"])
    assert lines[-3:] == [
        'In the ring and the inventory, not in group prod: 10.0.0.9 = m1 (dc1, UN)',
        'Marked cassandra_node_state: absent, still in the ring (the playbook topology removes them):',
        '  10.0.0.3 = n3 (dc1, UL)']  # n3, absent
    assert lines[-6:-4] == [
        '',
        '  dc1   3 nodes   3 up, 1 leaving   load 3.0 GiB']
    # gone from the ring: the ring and the group match
    lines = cassandra_ring_report(ring(node("10.0.0.1")), {"n1": ["10.0.0.1"]}, group="group prod",
                                  outside=outside, absent=["n3"])
    assert lines[-1] == "The ring and group prod match (1 node)"


def test_header_marks_rack_table_and_verdict():
    lines = cassandra_ring_report(
        ring(node("10.0.0.5", load="71.84 MiB", rack="rack_c"), node("10.0.0.3", load="94.39 MiB", rack="rack_a"),
             node("10.0.0.4", "D", load="94.41 MiB", rack="rack_b")),
        {"node1": ["10.0.0.3"], "node2": ["10.0.0.4"], "node3": ["10.0.0.5"]},
        group="group my_cluster", cluster="my_cluster", seen_from="node1")
    assert lines == [
        '1 NODE DOWN: node2 (dc1/rack_b)',
        '  my_cluster  seen from node1',
        '  ring and inventory: the same 3 nodes',
        '',
        'Datacenter: dc1',
        '',
        ' Node   --  Address   Load       Tokens  Owns   Host ID      Rack',
        ' node3  UN  10.0.0.5  71.84 MiB  16      33.3%  id-10.0.0.5  rack_c',
        ' node1  UN  10.0.0.3  94.39 MiB  16      33.3%  id-10.0.0.3  rack_a',
        ' node2  DN  10.0.0.4  94.41 MiB  16      33.3%  id-10.0.0.4  rack_b  ← down',
        '',
        '  rack_a   1 node    1 up           load  94.4 MiB',
        '  rack_b   1 node    0 up, 1 down   load  94.4 MiB',
        '  rack_c   1 node    1 up           load  71.8 MiB',
        '  dc1      3 nodes   2 up, 1 down   load 260.6 MiB']


def test_header_and_verdict_states_and_mismatch():
    lines = cassandra_ring_report(ring(node("10.0.0.1"), node("10.0.0.2")), {"n1": ["10.0.0.1"], "n2": ["10.0.0.2"]},
                                  cluster="prod")
    assert lines[:3] == ["ALL 2 NODES UP", "  prod", "  ring and inventory: the same 2 nodes"]
    assert lines[-2:] == [
        '',
        '  dc1   2 nodes   2 up   load 2.0 GiB']
    lines = cassandra_ring_report(ring(node("10.0.0.1", state="J"), node("10.0.0.2", state="L"), node("10.0.0.9")),
                                  {"n1": ["10.0.0.1"], "n2": ["10.0.0.2"], "n3": ["10.0.0.3"]}, cluster="prod",
                                  seen_from="n1", limited=True)
    assert lines[1:3] == ["  prod  seen from n1", "  ring and this run (--limit) differ (below), 3 nodes in the ring"]
    assert lines[8].endswith("← joining") and lines[9].endswith("← leaving")
    assert lines[-6:] == [
        ' -     UN  10.0.0.9  1.0 GiB  16      33.3%  id-10.0.0.9  r1',
        '',
        '  dc1   3 nodes   3 up, 1 joining, 1 leaving   load 3.0 GiB',
        '',
        'In this run (--limit), not in the ring: n3',
        'In the ring, not in this run (--limit): 10.0.0.9 (dc1, UN)']


@pytest.mark.parametrize("address, expected", [
    ("2001:db8:0:0:0:0:0:3", "2001:db8::3"), ("2001:db8::3", "2001:db8::3"), ("fe80:0:0:0:0:0:0:1%eth0", "fe80::1"),
    ("192.0.2.3", "192.0.2.3"), ("node3.example", "node3.example")])
def test_cassandra_ip_one_spelling_per_address(address, expected):
    assert cassandra_ring.FilterModule().filters()["cassandra_ip"](address) == expected


def test_names_shown_matching_by_address():
    # names (resolved on the node read): each node by its name and address; one with no name by its address;
    # the inventory still matched by address, the verdict and the notes unchanged for the hosts it has
    # (nodetool prints IPv6 in full, getent compressed)
    names = {"10.0.0.1": "db1.example", "::3": "db3.example", "10.0.0.7": "stray7.example"}
    lines = cassandra_ring_report(ring(node("10.0.0.1"), node("10.0.0.2", "D"), node("0:0:0:0:0:0:0:3"), node("10.0.0.7")),
                                  {"n1": ["10.0.0.1"], "n2": ["10.0.0.2"], "n3": ["::3"]}, names=names)
    assert [" ".join(line.split()) for line in lines[2:7]] == [
        '',
        'Datacenter: dc1',
        '',
        'Node -- Address Load Tokens Owns Host ID Rack',
        'n1 UN db1.example (10.0.0.1) 1.0 GiB 16 33.3% id-10.0.0.1 r1']
    assert "In the ring, not in the inventory: 10.0.0.7 (stray7.example, dc1, UN)" in lines
    assert lines[-2:] == [
        '',
        'In the ring, not in the inventory: 10.0.0.7 (stray7.example, dc1, UN)']
    # without names: as before
    plain = cassandra_ring_report(ring(node("10.0.0.1")), {"n1": ["10.0.0.1"]})
    assert plain == cassandra_ring_report(ring(node("10.0.0.1")), {"n1": ["10.0.0.1"]}, names={})
    assert " n1    UN  10.0.0.1  1.0 GiB  16      33.3%  id-10.0.0.1  r1" in plain


def test_the_time_the_ring_was_seen_with_its_zone():
    # when nodetool status answered on the node named, the controller's clock with its time zone
    import time
    seen = time.time()
    lines = cassandra_ring_report(ring(node("10.0.0.1")), {"n1": ["10.0.0.1"]}, cluster="prod", seen_from="n1",
                                  seen_at=str(seen))
    from ansible_collections.community.cassandra.plugins.plugin_utils.cassandra_output import clock
    assert lines[1] == "  prod  seen from n1 at " + clock(seen, date=True)
    # the date always, today's too
    assert re.match(r"^  prod  seen from n1 at \d{4}-\d\d-\d\d \d\d:\d\d [A-Z+-]", lines[1]), lines[1]


def test_host_ids_cut_to_fit_say_where_they_are_whole():
    # a table wider than the screen: the Host IDs cut, one line says where they are whole
    long_id = "4fbaaa06-f1fc-4bb1-98e5-3fbe3fdb8e51"
    status = ring(node("10.100.100.4", "D", load="94.41 MiB", rack="rack_b"))
    status["dc1"]["nodes"][0]["host_id"] = long_id
    wide = cassandra_ring_report(status, {"node2": ["10.100.100.4"]}, cluster="c", seen_from="node1", width=200)
    assert any(long_id in line for line in wide) and CUT not in wide
    narrow = cassandra_ring_report(status, {"node2": ["10.100.100.4"]}, cluster="c", seen_from="node1", width=79)
    assert not any(long_id in line for line in narrow) and any("4fbaaa06... " in line for line in narrow)
    assert narrow[-1] == CUT and all(len(line) <= 79 for line in narrow), narrow


DEAD_RING = {"dc1": {"nodes": [{"address": "10.0.0.1", "host_id": "aaaa-1"}, {"address": "10.0.0.4", "host_id": "dddd-4"}]}}
DEAD_HOSTVARS = {"node4": {"ansible_host": "node4.example.com", "cassandra_listen_address": "10.0.0.4"},
                 "node5": {"ansible_host": "node5.example.com"},
                 "node7": {"cassandra_extra_settings": {"broadcast_address": "10.0.0.7"}, "ansible_host": "10.1.1.7"},
                 "node8": {"ansible_host": 167772161}}


@pytest.mark.parametrize("target, address", [
    ("dddd-4", "10.0.0.4"),  # a host ID of the ring
    ("10.0.0.9", "10.0.0.9"),  # an address
    ("node4", "10.0.0.4"),  # an inventory host: the first of its names that is an address
    ("node7", "10.0.0.7"),  # its broadcast_address first
    ("node5", ""),  # none is
    ("node8", "167772161"),  # an integer (YAML int): as text, as the template rendered it before
    ("other", "other"),  # as given
])
def test_dead_address(target, address):
    assert cassandra_dead_address(target, DEAD_RING, DEAD_HOSTVARS, list(DEAD_HOSTVARS)) == address


def test_dead_node_refusal():
    hosts = list(DEAD_HOSTVARS)
    assert cassandra_dead_node_refusal("node5", "", hosts, []).startswith("node5: the inventory gives it no address")
    assert cassandra_dead_node_refusal("other", "other", hosts, []) == (
        "other is not an address, a host ID of the ring nor a host of the inventory.")
    assert cassandra_dead_node_refusal("node7", "10.0.0.7", hosts, ["10.0.0.1"]).startswith(
        "node7 (10.0.0.7, from the inventory) is not in the ring")
    assert cassandra_dead_node_refusal("10.0.0.1", "10.0.0.1", hosts, ["10.0.0.1"]).startswith(
        "10.0.0.1 (10.0.0.1) is a node of this run")


def test_limited_out_hosts_with_no_address_are_no_difference():
    # (hostile B3) --limit n1, n2 and n3 left out with no address in the inventory (reached by name): the ring nodes
    # no host has may be theirs: not in this run, no WARNING; one more than such hosts: a difference
    nodes = ring(node("10.0.0.1"), node("10.0.0.2"), node("10.0.0.3"))
    outside = {"n2": ["n2", ""], "n3": ["n3", ""]}
    members = ["n1", "n2", "n3"]
    lines = cassandra_ring_report(nodes, {"n1": ["10.0.0.1"]}, limited=True, outside=outside, cluster="c1",
                                  seen_from="n1", members=members)
    assert "WARNING  ring and inventory differ" not in lines, lines
    # (audit r1 A: never "the same 3 nodes" then)
    assert lines[2] == "  ring and this run (--limit): 3 nodes in the ring, 1 of them in this run", lines
    assert lines[-1] == "In the ring, not in this run (--limit): 10.0.0.2 (dc1, UN), 10.0.0.3 (dc1, UN)", lines
    lines = cassandra_ring_report(nodes, {"n1": ["10.0.0.1"]}, limited=True, outside={"n2": ["n2", ""]},
                                  cluster="c1", seen_from="n1", members=members)
    assert "WARNING  ring and inventory differ" in lines, lines
    # (audit r1 A: hosts of another group, or marked absent, with no address: no excuse for a ring node)
    lines = cassandra_ring_report(nodes, {"n1": ["10.0.0.1"]}, limited=True, outside=dict(outside, m1=["m1", ""]),
                                  cluster="c1", seen_from="n1", members=["n1", "n2"], absent=["n2"])
    assert "WARNING  ring and inventory differ" in lines, lines
    lines = cassandra_ring_report(nodes, {"n1": ["10.0.0.1"]}, limited=True, outside=outside)  # (no header)
    assert not [line for line in lines if "match" in line], lines

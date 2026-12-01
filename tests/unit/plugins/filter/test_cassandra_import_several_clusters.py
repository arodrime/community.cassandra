from __future__ import (absolute_import, division, print_function)
__metaclass__ = type

# import_cluster on an inventory of several clusters, none named: the clusters found as the operation playbooks find
# them (lookup community.cassandra.cassandra_hosts), and its STOPPED screens: that one, before any node is read, and
# the one on given nodes of two rings; a few names said, the rest counted, within 79 columns.

from ansible_collections.community.cassandra.plugins.filter.cassandra_import import FilterModule, cassandra_import_clusters
from ansible_collections.community.cassandra.plugins.plugin_utils.cassandra_import_files import (
    cassandra_import_clusters_stop, cassandra_import_rings_stop)

SIZES = (("orders", 18), ("payments", 6), ("ledger", 24), ("search", 12), ("events", 20), ("audit", 8), ("billing", 12))


def inventory(sizes=SIZES, **more):
    """The run's groups of an inventory the import wrote: <cluster> > <cluster>_dc1 > their hosts."""
    groups = {"all": [], "ungrouped": []}
    for name, count in sizes:
        hosts = ["%s-n%02d" % (name, i) for i in range(1, count + 1)]
        groups.update({name: hosts, name + "_dc1": hosts})
        groups["all"] += hosts
    for name, hosts in more.items():
        groups[name] = hosts
        groups["all"] += [h for h in hosts if h not in groups["all"]]
    return groups


def test_the_clusters_of_an_inventory_none_named():
    groups = inventory()
    assert len(groups["all"]) == 100
    found = cassandra_import_clusters(groups)
    assert [[name, len(hosts)] for name, hosts in found] == sorted([list(s) for s in SIZES])
    assert FilterModule().filters()["cassandra_import_clusters"] is cassandra_import_clusters


def test_one_cluster_and_other_groups_read_as_before():
    # one cluster, alone or with groups that are no cluster's (monitoring, axonops): no stop, every host read
    assert cassandra_import_clusters(inventory(SIZES[:1])) == []
    assert cassandra_import_clusters(inventory(SIZES[:1], monitoring=["mon1"], axonops=["ax1", "ax2"])) == []
    # a group holding the cluster's hosts (linux, seeds): still one cluster
    groups = inventory(SIZES[:1], seeds=["orders-n01", "orders-n02"])
    groups["linux"] = list(groups["all"])
    assert cassandra_import_clusters(groups) == []
    # groups not laid out as clusters ([a], [b]): none found, the rings tell (as before)
    assert cassandra_import_clusters({"all": ["a1", "b1"], "a": ["a1"], "b": ["b1"]}) == []
    assert cassandra_import_clusters({}) == [] and cassandra_import_clusters(None) == []


def test_the_stop_before_any_node_is_read():
    lines = cassandra_import_clusters_stop(cassandra_import_clusters(inventory()), check=True, diff=True)
    assert lines == [
        "STOPPED  import_cluster  no cluster named",
        "  Why:  the inventory holds 7 clusters",
        "  cluster group  hosts",
        "  audit              8",
        "  billing           12",
        "  events            20",
        "  ledger            24",
        "  orders            18",
        "  payments           6",
        "  search            12",
        "  Nothing read on the nodes, nothing written.",
        "WAY OUT  either:",
        "  1. re-import one cluster of the inventory, named in front of the command:",
        "     CASSANDRA_CLUSTER=<cluster group> ansible-playbook \\",
        "       community.cassandra.import_cluster -e import_force=true --check --diff",
        "  2. import a new cluster from one of its nodes:",
        "     ansible-playbook -i <node>, community.cassandra.import_cluster"]
    assert max(len(line) for line in lines) <= 79
    # the run's own --check, --diff only (none: the command that writes)
    assert cassandra_import_clusters_stop([["a", 2], ["b", 3]])[9] == (
        "       community.cassandra.import_cluster -e import_force=true")
    assert cassandra_import_clusters_stop([["a", 2], ["b", 3]], check=True)[9].endswith("import_force=true --check")
    # a long group name and a big cluster: the columns follow, still within 79
    lines = cassandra_import_clusters_stop([["a" * 40, 1200], ["b", ["h1", "h2"]]])
    assert lines[2:5] == ["  cluster group" + " " * 29 + "hosts", "  " + "a" * 40 + "   1200", "  b" + " " * 45 + "2"]
    assert max(len(line) for line in lines) <= 79


def test_the_stop_on_given_nodes_of_two_rings():
    # -i a,b, of two rings: a node of one cluster
    assert cassandra_import_rings_stop(["b1"], "a1", inventory=False) == [
        "STOPPED  import_cluster  nodes of several clusters",
        "  Why:  1 given node is not in the ring of a1",
        "  not in it: b1",
        "  Nothing written.",
        "WAY OUT  give one node of one cluster:",
        "  ansible-playbook -i <node>, community.cassandra.import_cluster"]
    # a hundred nodes from the inventory: 5 named, the rest counted, and the way to name one cluster of it
    apart = ["pay-%s%d" % (letter, i) for letter in "xyz" for i in (1, 3, 5)] + ["solo"]
    lines = cassandra_import_rings_stop(apart, "orders-n01", check=True)
    assert lines == [
        "STOPPED  import_cluster  nodes of several clusters",
        "  Why:  10 given nodes are not in the ring of orders-n01",
        "  not in it: pay-x1, pay-x3, pay-x5, pay-y1, pay-y3 and 5 more",
        "  Nothing written.",
        "WAY OUT  either:",
        "  1. give one node of one cluster:",
        "     ansible-playbook -i <node>, community.cassandra.import_cluster",
        "  2. re-import one cluster of the inventory, named in front of the command:",
        "     CASSANDRA_CLUSTER=<cluster group> ansible-playbook \\",
        "       community.cassandra.import_cluster -e import_force=true --check"]
    many = cassandra_import_rings_stop(["n%d-x" % i for i in range(1, 201, 2)], "a" * 60)
    assert "  not in it: n1-x, n3-x, n5-x, n7-x, n9-x and 95 more" in many
    assert max(len(line) for line in many if "a" * 60 not in line) <= 79

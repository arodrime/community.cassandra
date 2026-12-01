from __future__ import (absolute_import, division, print_function)
__metaclass__ = type

# import_cluster on an inventory of several clusters, none named: the clusters its hosts' cassandra_cluster_name
# give (lookup community.cassandra.cassandra_hosts, clusters=true), and its STOPPED screens: that one, before any
# node is read, and the one on given nodes of two rings; a few names said, the rest counted, within 79 columns.

from ansible_collections.community.cassandra.plugins.lookup.cassandra_hosts import UNKNOWN, clusters_named
from ansible_collections.community.cassandra.plugins.plugin_utils.cassandra_import_files import (
    cassandra_import_clusters_stop, cassandra_import_rings_stop)

SIZES = (("orders", 18), ("payments", 6), ("ledger", 24), ("search", 12), ("events", 20), ("audit", 8), ("billing", 12))


def inventory(sizes=SIZES, **more):
    """The run's groups of an inventory the import wrote (<cluster> > <cluster>_dc1 > its hosts), and each host's
    cassandra_cluster_name (the group's, title case)."""
    groups, names = {"all": [], "ungrouped": []}, {}
    for name, count in sizes:
        hosts = ["%s-n%02d" % (name, i) for i in range(1, count + 1)]
        groups.update({name: hosts, name + "_dc1": hosts})
        groups["all"] += hosts
        names.update((h, name.title()) for h in hosts)
    for name, hosts in more.items():
        groups[name] = hosts
        groups["all"] += [h for h in hosts if h not in groups["all"]]
    return groups, names


def found(groups, names):
    return [[group, name, len(hosts)] for group, name, hosts in clusters_named(groups, names.get)]


def test_the_clusters_of_an_inventory_none_named():
    groups, names = inventory()
    assert len(groups["all"]) == 100
    assert found(groups, names) == sorted([name, name.title(), count] for name, count in SIZES)


def test_one_cluster_name_read_as_before():
    """One cassandra_cluster_name, whatever the other groups (linux > linux_debian, dc1 > dc1_rack1 within prod,
    axonops > axonops_server, monitoring): no stop, every host read as v3.0.0-rc5 did (audit rounds 1 and 2: a
    layout alone tells no cluster from another group)."""
    groups, names = inventory(SIZES[:1], monitoring=["mon1"], axonops=["ax1"], axonops_server=["ax1"])
    hosts = list(groups["orders"])
    groups.update(linux=hosts, linux_debian=hosts, dc1=hosts[:9], dc1_rack1=hosts[:9], dc2=hosts[9:], dc2_rack1=hosts[9:])
    assert found(groups, names) == []
    # one cluster as <dc> > <dc>_rack groups under a parent, no <cluster>_ group
    groups = {"all": ["p1", "p2", "l1"], "cassandra": ["p1", "p2", "l1"], "paris": ["p1", "p2"],
              "paris_rack1": ["p1", "p2"], "london": ["l1"], "london_rack1": ["l1"]}
    assert found(groups, dict.fromkeys(groups["all"], "Prod")) == []
    # no name at all (a hand inventory): the rings tell, as before; none, "", or only the node knows it: left out
    assert found(groups, {}) == []
    assert found(groups, {"p1": "Prod", "p2": "", "l1": UNKNOWN}) == []
    assert clusters_named({}, {}.get) == []


def test_the_name_every_host_inherits_is_no_cluster():
    """An all-level cassandra_cluster_name (group_vars/all.yml: Test Cluster) under one cluster's own: a monitoring
    host has it too, no cluster of its own: no stop, read as v3.0.0-rc5 did (confirmation audit 2026-12-01)."""
    groups, names = inventory(SIZES[:1], monitoring=["mon1"])
    names["mon1"] = "Test Cluster"
    assert clusters_named(groups, names.get, inherited="Test Cluster") == []
    # two clusters of their own still stop, the monitoring host left out
    groups, names = inventory(SIZES[:2], monitoring=["mon1"])
    names["mon1"] = "Test Cluster"
    rows = clusters_named(groups, names.get, inherited="Test Cluster")
    assert [[group, name, len(hosts)] for group, name, hosts in rows] == [
        ["orders", "Orders", 18], ["payments", "Payments", 6]]


def test_each_cluster_by_the_group_of_its_hosts_or_none():
    # several names: each with the group of exactly its hosts
    groups, names = inventory(SIZES[:2], linux=["orders-n01", "payments-n01"])
    assert found(groups, names) == [["orders", "Orders", 18], ["payments", "Payments", 6]]
    # a host in two clusters' groups by mistake: Payments is then payments_dc1's hosts only, a part of payments:
    # no stop, the rings tell (audit round 3, below)
    groups, names = inventory(SIZES[:2])
    groups["payments"] = groups["payments"] + ["orders-n01"]
    assert found(groups, names) == []
    # the group of its hosts, not a group of that name (prod > cassandra_prod, kafka_prod: CASSANDRA_CLUSTER=prod
    # would read kafka_prod too; confirmation audit 2026-12-01)
    groups = {"all": ["cp1", "cp2", "kp1", "cs1"], "prod": ["cp1", "cp2", "kp1"], "cassandra_prod": ["cp1", "cp2"],
              "cassandra_prod_dc1": ["cp1", "cp2"], "kafka_prod": ["kp1"], "stage": ["cs1"],
              "cassandra_stage": ["cs1"], "cassandra_stage_dc1": ["cs1"]}
    names = {"cp1": "prod", "cp2": "prod", "cs1": "stage"}
    assert found(groups, names) == [["cassandra_prod", "prod", 2], ["cassandra_stage", "stage", 1]]


def test_the_hosts_marked_absent_left_out():
    """Audit round 4: a host marked absent (being removed) left in its cluster's groups: the cluster still found,
    by its group, its live hosts counted; a retired cluster all absent: no cluster (one left: no stop)."""
    groups, names = inventory(SIZES[:2])
    rows = clusters_named(groups, names.get, absent=["orders-n18"])
    assert [[group, name, len(hosts)] for group, name, hosts in rows] == [
        ["orders", "Orders", 17], ["payments", "Payments", 6]]
    assert clusters_named(groups, names.get, absent=groups["payments"]) == []
    # each host's name read once, whatever the number of clusters and groups
    groups, names = inventory()
    reads = []
    clusters_named(groups, lambda host: reads.append(host) or names.get(host))
    assert len(reads) == len(set(reads)) == 100


def test_a_name_on_a_part_of_one_cluster_no_stop():
    """Audit round 3: one cluster, a stale name on one of its datacenters (group_vars/prod_dc2.yml) or on a host
    alone in its rack: the name is the hosts of prod_dc2 exactly, a part of prod laid out as the import writes it,
    no cluster of its own: no stop, read as v3.0.0-rc5 did."""
    groups = {"all": ["p1", "p2", "p3", "p4"], "prod": ["p1", "p2", "p3", "p4"], "prod_dc1": ["p1", "p2"],
              "prod_dc2": ["p3", "p4"], "prod_dc2_r1": ["p3"], "prod_dc2_r2": ["p4"]}
    assert found(groups, {"p1": "Prod", "p2": "Prod", "p3": "Prod-old", "p4": "Prod-old"}) == []
    groups["prod_dc1"] = ["p1"]
    groups["prod_dc1_r2"] = ["p2"]
    assert found(groups, {"p1": "Prod", "p2": "prod", "p3": "Prod", "p4": "Prod"}) == []
    # audit round 5: groups of another layout (cassandra > paris, london; rack1, rack2), a name of their own each, a
    # stale one or a spelling: maybe one cluster, no stop
    groups = {"all": ["p1", "p2", "l1", "l2"], "cassandra": ["p1", "p2", "l1", "l2"], "paris": ["p1", "p2"],
              "london": ["l1", "l2"]}
    assert found(groups, {"p1": "Prod", "p2": "Prod", "l1": "Prod cluster", "l2": "Prod cluster"}) == []
    groups = {"all": ["n1", "n2", "n3"], "rack1": ["n1", "n2"], "rack2": ["n3"]}
    assert found(groups, {"n1": "Main", "n2": "Main", "n3": "main"}) == []
    # a cluster group whose datacenter groups are named otherwise (cassandra_prod > prod_dc1): no stop either
    groups = {"all": ["p1", "s1"], "cassandra_prod": ["p1"], "prod_dc1": ["p1"], "stage": ["s1"], "stage_dc1": ["s1"]}
    assert found(groups, {"p1": "Prod", "s1": "Stage"}) == []
    # two clusters prod and prod_eu (prod_eu not in prod): each its own, stopped
    groups = {"all": ["p1", "e1"], "prod": ["p1"], "prod_dc1": ["p1"], "prod_eu": ["e1"], "prod_eu_dc1": ["e1"]}
    assert found(groups, {"p1": "Prod", "e1": "Prod EU"}) == [["prod", "Prod", 1], ["prod_eu", "Prod EU", 1]]
    # two clusters under a parent group (cassandra > orders, payments): laid out as one cluster's datacenters, no
    # stop, read as v3.0.0-rc5 did (audit round 6, below)
    groups, names = inventory(SIZES[:2])
    groups["cassandra"] = groups["orders"] + groups["payments"]
    assert found(groups, names) == []


def test_two_groups_in_one_no_stop():
    """Audit round 6: one cluster, its datacenters a group each with rack groups (<dc>_<rack>, as a cluster's
    <cluster>_<dc>), a name of their own each (a stale one or a spelling): no stop, read as v3.0.0-rc5 did."""
    # prod > dc1 > dc1_r1 (n1, n2), dc2 > dc2_r1 (n3): Main from prod, main from dc2
    groups = {"all": ["n1", "n2", "n3"], "ungrouped": [], "prod": ["n1", "n2", "n3"], "dc1": ["n1", "n2"],
              "dc1_r1": ["n1", "n2"], "dc2": ["n3"], "dc2_r1": ["n3"]}
    assert found(groups, {"n1": "Main", "n2": "Main", "n3": "main"}) == []
    # cassandra > paris (paris_r1, paris_r2), london (london_r1): Prod and Prod cluster
    groups = {"all": ["p1", "p2", "l1"], "cassandra": ["p1", "p2", "l1"], "paris": ["p1", "p2"], "paris_r1": ["p1"],
              "paris_r2": ["p2"], "london": ["l1"], "london_r1": ["l1"]}
    assert found(groups, {"p1": "Prod", "p2": "Prod", "l1": "Prod cluster"}) == []
    # top groups laid out as clusters, in fact the datacenters of one (paris > paris_r1, london > london_r1), their
    # names but for case or spaces around: no stop
    groups = {"all": ["p1", "p2", "l1"], "paris": ["p1", "p2"], "paris_r1": ["p1", "p2"], "london": ["l1"],
              "london_r1": ["l1"]}
    assert found(groups, {"p1": "Shop Cluster", "p2": "Shop Cluster", "l1": "shop cluster"}) == []
    groups = {"all": ["p1", "q1"], "prod_dc1": ["p1"], "prod_dc1_r1": ["p1"], "prod_dc2": ["q1"], "prod_dc2_r1": ["q1"]}
    assert found(groups, {"p1": "Prod", "q1": "Prod "}) == []
    # spaces within, a tab, a no-break space, a decomposed accent (audit round 8)
    for other in ("Main  Cluster", "Main\tCluster", "Main\u00a0Cluster", "MAIN cluster"):
        assert found(groups, {"p1": "Main Cluster", "q1": other}) == [], other
    assert found(groups, {"p1": "Caf\u00e9", "q1": "Cafe\u0301"}) == []
    assert found(groups, {"p1": "Prod", "q1": "Stage"}) == [["prod_dc1", "Prod", 1], ["prod_dc2", "Stage", 1]]
    # two clusters under one group, a third apart: no stop either (the rings tell)
    groups, names = inventory(SIZES[:3])
    groups["cassandra"] = groups["orders"] + groups["payments"]
    assert found(groups, names) == []
    # a group with part of a cluster only (linux: a host of each) is no parent: stopped
    groups, names = inventory(SIZES[:2], linux=["orders-n01", "payments-n01"])
    assert [row[0] for row in found(groups, names)] == ["orders", "payments"]


def test_a_name_not_one_groups_hosts_no_stop():
    """A name that is not one group's hosts exactly proves no other cluster: no stop, the rings tell as in
    v3.0.0-rc5 (confirmation audit 2026-12-01: one cluster stopped as 3 "(none)" rows)."""
    # one cluster, its name spelled otherwise on some hosts (case, a trailing space)
    groups = {"all": ["p1", "p2", "p3"], "prod": ["p1", "p2", "p3"], "prod_dc1": ["p1", "p2", "p3"]}
    assert found(groups, {"p1": "Prod Cluster", "p2": "prod cluster", "p3": "Prod Cluster "}) == []
    # a host of no group but ungrouped / of a group with others (a stray name)
    groups, names = inventory(SIZES[:2])
    names["stray"] = "Stray"
    groups.update(lone=["stray", "mon1"])
    groups["all"] += ["stray", "mon1"]
    assert found(groups, names) == []
    # two clusters with one name (prod, dr), a third named on part of its hosts
    groups, names = inventory(SIZES[:3])
    names.update((h, "Test Cluster") for h in groups["orders"] + groups["payments"])
    names.update((h, None) for h in groups["ledger"][1:])
    assert found(groups, names) == []


def test_groups_not_laid_out_as_clusters_no_stop():
    """Two names, each one group's hosts, but no <group>_ group under either (paris, london): no stop."""
    groups = {"all": ["p1", "l1"], "paris": ["p1"], "london": ["l1"]}
    names = {"p1": "Prod", "l1": "Prod-old"}
    assert found(groups, names) == []
    groups.update(paris_dc1=["p1"], london_dc1=["l1"])
    assert found(groups, names) == [["london", "Prod-old", 1], ["paris", "Prod", 1]]


def test_a_group_named_like_a_cluster_s_but_not_in_it_no_stop():
    """paris_web and london_web hold hosts that are not in paris and london: no layout of a cluster, no stop."""
    groups = {"all": ["p1", "w1", "l1", "w2"], "paris": ["p1"], "paris_web": ["w1"], "london": ["l1"],
              "london_web": ["w2"]}
    names = {"p1": "Prod", "l1": "Stage"}
    assert found(groups, names) == []
    groups.update(paris_web=["p1"], london_web=["l1"])
    assert found(groups, names) == [["london", "Stage", 1], ["paris", "Prod", 1]]


def test_a_name_on_the_datacenter_of_another_cluster_no_stop():
    """prod > prod_dc1 (p1, no name of its own), prod_dc2 > prod_dc2_r1 (p2, Old), beta as the import writes it:
    Old is a stale name on a datacenter of prod, not a cluster: no stop, even with beta a cluster of its own."""
    groups = {"all": ["p1", "p2", "b1"], "prod": ["p1", "p2"], "prod_dc1": ["p1"], "prod_dc2": ["p2"],
              "prod_dc2_r1": ["p2"], "beta": ["b1"], "beta_dc1": ["b1"]}
    names = {"p2": "Old", "b1": "Beta"}
    assert found(groups, names) == []
    del groups["prod"]
    assert found(groups, names) == [["beta", "Beta", 1], ["prod_dc2", "Old", 1]]


def test_a_name_only_the_node_knows_is_no_cluster():
    """A cluster whose name only its nodes know (UNKNOWN) beside two named ones: the two stopped, it left out."""
    groups, names = inventory(SIZES[:3])
    names.update((h, UNKNOWN) for h in groups["ledger"])
    assert found(groups, names) == [["orders", "Orders", 18], ["payments", "Payments", 6]]


def hosts(count):
    return ["h%d" % i for i in range(count)]


def test_the_stop_before_any_node_is_read(tmp_path):
    groups, names = inventory()
    lines = cassandra_import_clusters_stop(clusters_named(groups, names.get), check=True, diff=True)
    assert lines == [
        "STOPPED  import_cluster  no cluster named",
        "  Why:  the inventory holds 7 clusters, by their cassandra_cluster_name",
        "  cluster group  hosts  cluster name",
        "  audit              8  Audit",
        "  billing           12  Billing",
        "  events            20  Events",
        "  ledger            24  Ledger",
        "  orders            18  Orders",
        "  payments           6  Payments",
        "  search            12  Search",
        "  Nothing read on the nodes, nothing written.",
        "WAY OUT  either:",
        "  1. re-import one cluster of the inventory, its group in front of the command:",
        "     CASSANDRA_CLUSTER=<cluster group> \\",
        "       ansible-playbook community.cassandra.import_cluster \\",
        "         -e import_force=true --check --diff",
        "  2. import a new cluster from one of its nodes:",
        "     ansible-playbook -i <node>, community.cassandra.import_cluster --check \\",
        "       --diff"]
    assert max(len(line) for line in lines) <= 79
    # the run's own --check, --diff only (none: the commands that write); its -i unless the configuration's, from
    # the current dir
    two = [["a", "A", hosts(2)], ["b", "B", hosts(3)]]
    lines = cassandra_import_clusters_stop(two)
    assert lines[4] == "  b                  3  B"
    assert lines[8:] == [
        "     CASSANDRA_CLUSTER=<cluster group> \\",
        "       ansible-playbook community.cassandra.import_cluster -e import_force=true",
        "  2. import a new cluster from one of its nodes:",
        "     ansible-playbook -i <node>, community.cassandra.import_cluster"]
    assert cassandra_import_clusters_stop(two, check=True)[10] == "         -e import_force=true --check"
    sources = ["/srv/ops/inventories", "/etc/my inv.yml"]
    lines = cassandra_import_clusters_stop(two, inventory=sources, default_inventory=["/srv/ops/other"], cwd="/srv/ops")
    assert lines[9:11] == ["       ansible-playbook -i inventories -i '/etc/my inv.yml' \\",
                           "         community.cassandra.import_cluster -e import_force=true"]
    # the configuration's (ansible.cfg, ANSIBLE_INVENTORY), in any order: no -i
    lines = cassandra_import_clusters_stop(two, inventory=sources, default_inventory=sources[::-1], cwd="/srv/ops")
    assert lines[9] == "       ansible-playbook community.cassandra.import_cluster -e import_force=true"
    # the run's -e import_dir said again in both ways, unless the command writes there without it (audit round 6:
    # pasted, the re-import wrote a copy to ./inventories)
    lines = cassandra_import_clusters_stop(two, inventory=["/srv/ops/hosts.yml"], cwd="/srv/ops", import_dir="/srv/ops/inv")
    assert lines[9:] == ["       ansible-playbook -i hosts.yml community.cassandra.import_cluster \\",
                         "         -e import_force=true -e import_dir=inv",
                         "  2. import a new cluster from one of its nodes:",
                         "     ansible-playbook -i <node>, community.cassandra.import_cluster \\",
                         "       -e import_dir=inv"], lines
    for default in ("/srv/ops/inventories", "inventories", ""):
        lines = cassandra_import_clusters_stop(two, inventory=["/srv/ops/hosts.yml"], cwd="/srv/ops", import_dir=default)
        assert "import_dir" not in "".join(lines), (default, lines)
    # an inventory dir given (-i inv, no -e import_dir): the re-import writes there by itself, a new cluster from
    # -i <node>, would go to ./inventories: said (audit round 7)
    (tmp_path / "inv").mkdir()
    lines = cassandra_import_clusters_stop(two, inventory=[str(tmp_path / "inv")], cwd=str(tmp_path))
    assert lines[-5:] == ["       ansible-playbook -i inv community.cassandra.import_cluster \\",
                          "         -e import_force=true",
                          "  2. import a new cluster from one of its nodes:",
                          "     ansible-playbook -i <node>, community.cassandra.import_cluster \\",
                          "       -e import_dir=inv"], lines
    # ansible.cfg's inventory dir: the default of both
    lines = cassandra_import_clusters_stop(two, inventory=[str(tmp_path / "inv")], default_inventory=[str(tmp_path / "inv")],
                                           cwd=str(tmp_path))
    assert "import_dir" not in "".join(lines), lines
    # a long group name and a big cluster: the columns follow, still within 79
    lines = cassandra_import_clusters_stop([["a" * 40, "A", hosts(1200)], ["b", "B", hosts(2)]])
    assert lines[3:5] == ["  " + "a" * 40 + "   1200  A", "  b" + " " * 41 + "    2  B"]
    assert max(len(line) for line in lines) <= 79
    # a long name too (audit round 3): its number on its group's line, the name going on under itself
    lines = cassandra_import_clusters_stop([["orders_eu_west_primary", "Orders " + "Europe West " * 6, hosts(150)],
                                            ["b", "B", hosts(2)]])
    assert lines[2:6] == ["  cluster group           hosts  cluster name",
                          "  orders_eu_west_primary    150  Orders Europe West Europe West Europe West",
                          "                                 Europe West Europe West Europe West",
                          "  b                           2  B"], lines
    assert max(len(line) for line in lines) <= 79


def test_the_stop_on_given_nodes_of_two_rings():
    # -i a,b, of two rings: a node of one cluster
    assert cassandra_import_rings_stop(["b1"], "a1", files=False) == [
        "STOPPED  import_cluster  nodes of several clusters",
        "  Why:  1 given node is not in the ring of a1",
        "        b1",
        "  Nothing written.",
        "WAY OUT  give one node of one cluster:",
        "  ansible-playbook -i <node>, community.cassandra.import_cluster"]
    # from the inventory, none named: a row per name or range (5 at most, the other nodes counted), and the way to
    # name one cluster of it
    apart = ["pay-%s%d" % (letter, i) for letter in "xyz" for i in (1, 3, 5)] + ["solo"] + ["aud-%d" % i for i in range(1, 9)]
    lines = cassandra_import_rings_stop(apart, "orders-n01", check=True)
    assert lines == [
        "STOPPED  import_cluster  nodes of several clusters",
        "  Why:  18 given nodes are not in the ring of orders-n01",
        "        aud-1..aud-8",
        "        pay-x1",
        "        pay-x3",
        "        pay-x5",
        "        pay-y1",
        "        and 6 more nodes",
        "  Nothing written.",
        "WAY OUT  either:",
        "  1. give one node of one cluster:",
        "     ansible-playbook -i <node>, community.cassandra.import_cluster --check",
        "  2. re-import one cluster of the inventory, its group in front of the command:",
        "     CASSANDRA_CLUSTER=<cluster group> \\",
        "       ansible-playbook community.cassandra.import_cluster \\",
        "         -e import_force=true --check"]
    # a cluster named already (its group holds two rings): no way that names one again; a re-import (import_force):
    # the node given with it, else it stops on the files there (audit rounds 1 and 2)
    for named in (True, "True"):
        assert cassandra_import_rings_stop(apart, "orders-n01", named=named, force="true")[-3:] == [
            "WAY OUT  give one node of one cluster:",
            "  ansible-playbook -i <node>, community.cassandra.import_cluster \\",
            "    -e import_force=true"]
    # the run's -e import_dir kept in both ways (audit round 6)
    lines = cassandra_import_rings_stop(["b1"], "a1", cwd="/srv/ops", import_dir="/srv/ops/inv")
    assert lines[-6:] == ["     ansible-playbook -i <node>, community.cassandra.import_cluster \\",
                          "       -e import_dir=inv",
                          "  2. re-import one cluster of the inventory, its group in front of the command:",
                          "     CASSANDRA_CLUSTER=<cluster group> \\",
                          "       ansible-playbook community.cassandra.import_cluster \\",
                          "         -e import_force=true -e import_dir=inv"], lines
    # none apart (the task's message is templated when it passes too): no error
    assert cassandra_import_rings_stop([], "")[1] == "  Why:  0 given nodes are not in the ring of "
    # one node left out: "and 1 more node"
    assert cassandra_import_rings_stop(["b1", "b3", "b5", "b7", "b9", "b11"], "a1")[7] == "        and 1 more node"
    many = cassandra_import_rings_stop(["n%d-x" % i for i in range(1, 201, 2)], "a" * 60)
    at = [i for i, line in enumerate(many) if line == "        n1-x"][0]
    assert many[at:at + 6] == ["        n1-x", "        n3-x", "        n5-x", "        n7-x", "        n9-x", "        and 95 more nodes"]
    assert max(len(line) for line in many if "a" * 60 not in line) <= 79
    # a long first name wrapped (audit round 3): under the Why, apart from the rows of the nodes not in its ring
    lines = cassandra_import_rings_stop(["pay-%d.eu-west-1.compute.internal" % i for i in range(1, 30, 2)],
                                        "orders-001.eu-west-1.compute.internal.example")
    assert lines[1:5] == ["  Why:  15 given nodes are not in the ring of",
                          "    orders-001.eu-west-1.compute.internal.example",
                          "        pay-1.eu-west-1.compute.internal",
                          "        pay-3.eu-west-1.compute.internal"], lines

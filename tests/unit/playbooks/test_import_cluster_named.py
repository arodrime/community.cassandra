from __future__ import (absolute_import, division, print_function)
__metaclass__ = type

# import_cluster without -i <node>,: the cluster -e cassandra_hosts or CASSANDRA_CLUSTER names is the one read
# (not every host of the inventory), and a cluster not in the inventory stops at once, saying how to import a
# new one (-i <node>,); an inventory of several clusters, none named, stops before any node is contacted.

import os
import subprocess
import sys

import pytest
import yaml

from ansible_collections.community.cassandra.tests.unit.helpers import run_playbook, templar_for, trust_as_template
from ansible_collections.community.cassandra.tests.unit.task_files import find_task

PLAYBOOK = os.path.join(os.path.dirname(__file__), "..", "..", "..", "playbooks", "import_cluster.yml")

INVENTORY = """all:
  vars:
    ansible_connection: local
    ansible_become: false
  children:
    old_cluster:
      children:
        old_cluster_dc1:
          hosts:
            old1: {}
            old2: {}
      vars:
        cassandra_cluster_name: Old Cluster
    other:
      children:
        other_dc1:
          hosts:
            other1: {}
"""


def run(tmp_path, *args, **env_extra):
    return run_on(tmp_path, INVENTORY, *args, **env_extra)


def run_on(tmp_path, inventory, *args, **env_extra):
    (tmp_path / "inventories").mkdir(exist_ok=True)
    (tmp_path / "inventories" / "hosts.yml").write_text(inventory)
    env = dict(ANSIBLE_STDOUT_CALLBACK="community.cassandra.ops", ANSIBLE_DEPRECATION_WARNINGS="0",
               ANSIBLE_INVENTORY=str(tmp_path / "inventories"), ANSIBLE_PYTHON_INTERPRETER=sys.executable,
               PATH=os.pathsep.join(["/usr/bin", "/bin"]),  # no nodetool: the ring read fails on every given node
               PWD=str(tmp_path))  # (the shell sets it: the current dir, the paths of a WAY OUT from it)
    env.update(env_extra)
    unset = [name for name in ("ANSIBLE_CONFIG", "CASSANDRA_CLUSTER") if name not in env_extra]
    return run_playbook(["community.cassandra.import_cluster", "-e", "import_dir=%s" % (tmp_path / "out")] + list(args),
                        env, unset, cwd=tmp_path, stdin=subprocess.DEVNULL)


NEW = ("give one of its nodes: ansible-playbook -i <node>, community.cassandra.import_cluster. Nothing was written.")


@pytest.mark.playbook
def test_a_cluster_not_in_the_inventory_stops_at_once(tmp_path):
    rc, output = run(tmp_path, CASSANDRA_CLUSTER="new_prod")
    assert rc != 0
    assert output.splitlines() == ["new_prod is not in the inventory (CASSANDRA_CLUSTER): to import a new cluster, "
                                   + NEW]
    rc, output = run(tmp_path, "-e", "cassandra_hosts=new_prod")
    assert rc != 0
    assert output.splitlines() == ["new_prod is not in the inventory: to import a new cluster, " + NEW]
    assert not (tmp_path / "out").exists()


@pytest.mark.playbook
def test_only_the_cluster_named_is_read(tmp_path):
    # by its group or its cluster name: its hosts only are given (the ring read fails on each: listed)
    for env in ({"CASSANDRA_CLUSTER": "old_cluster"}, {"CASSANDRA_CLUSTER": "Old Cluster"}):
        rc, output = run(tmp_path, **env)
        assert rc != 0
        assert "nodetool status failed on every given node" in output
        assert "old1: " in output and "old2: " in output and "other1" not in output, output
    rc, output = run(tmp_path, "-e", "cassandra_hosts=other")
    assert "other1: " in output and "old1" not in output, output


@pytest.mark.playbook
def test_cassandra_cluster_left_out_with_given_nodes(tmp_path):
    # -i <node>,: the nodes of a new cluster, whatever CASSANDRA_CLUSTER says
    rc, output = run(tmp_path, "-i", "new1,", "-c", "local", "-e", "ansible_become=false", CASSANDRA_CLUSTER="new_prod")
    assert rc != 0
    assert "not in the inventory" not in output and "new1: " in output, output


@pytest.mark.playbook
def test_no_node_answered_as_plain_text(tmp_path):
    # the refusal as it is: no task header, no JSON
    rc, output = run(tmp_path, CASSANDRA_CLUSTER="old_cluster")
    assert rc != 0
    lines = output.splitlines()
    assert lines[:2] == ["Reading the ring from old1, old2...", ""]  # its phase line, a blank line under it
    assert lines[2].startswith("nodetool status failed on every given node."), output
    assert sorted(line.split(":")[0] for line in lines[3:]) == ["old1", "old2"], output
    assert "TASK [" not in output and "FAILED!" not in output and "{" not in output


@pytest.mark.playbook
def test_the_lookup_error_itself_when_the_cluster_is_there(tmp_path):
    # a cluster in the inventory whose hosts the playbooks can't take: their own error, not a guess
    global INVENTORY  # pylint: disable=global-statement
    saved = INVENTORY
    INVENTORY = saved.replace("            old1: {}", "            old1: {cassandra_node_state: gone}")
    try:
        rc, output = run(tmp_path, CASSANDRA_CLUSTER="old_cluster")
    finally:
        INVENTORY = saved
    assert rc != 0
    assert "cassandra_node_state must be present or absent: old1 (gone)" in output, output
    assert "not in the inventory" not in output and "marked absent" not in output


def clusters(sizes, other=""):
    """An inventory the import wrote for each (cluster, nodes) of sizes: <cluster> > <cluster>_dc1 > hosts, its
    cassandra_cluster_name the group's in title case; other: more groups at the top (monitoring...)."""
    out = ["all:", "  vars:", "    ansible_connection: local", "    ansible_become: false", "  children:"]
    for name, count in sizes:
        out += ["    %s:" % name, "      vars:", "        cassandra_cluster_name: %s" % name.title(), "      children:",
                "        %s_dc1:" % name, "          hosts:"]
        out += ["            %s-n%02d: {}" % (name, i) for i in range(1, count + 1)]
    return "\n".join(out) + "\n" + other


SEVEN = (("orders", 18), ("payments", 6), ("ledger", 24), ("search", 12), ("events", 20), ("audit", 8), ("billing", 12))


@pytest.mark.playbook
def test_several_clusters_none_named_stop_before_any_node(tmp_path):
    # 2026-12-01, a bastion: 100 nodes of 7 clusters, none named: their names twice and every node contacted, then
    # the stop on their rings. Now: stopped before the nodes' play, the clusters a row each, within 79 columns.
    rc, output = run_on(tmp_path, clusters(SEVEN), "-e", "import_force=true", "--check", "--diff")
    assert rc != 0
    lines = [line for line in output.splitlines() if line.strip("= ")]
    assert lines[:3] == ["STOPPED  import_cluster  no cluster named",
                         "  Why:  the inventory holds 7 clusters, by their cassandra_cluster_name",
                         "  cluster group  hosts  cluster name"], output
    assert "  orders            18  Orders" in lines and "  payments           6  Payments" in lines
    # (the run's -e import_dir said again: audit round 6)
    assert lines[-6:] == ["     CASSANDRA_CLUSTER=<cluster group> \\",
                          "       ansible-playbook community.cassandra.import_cluster \\",
                          "         -e import_force=true -e import_dir=out --check --diff",
                          "  2. import a new cluster from one of its nodes:",
                          "     ansible-playbook -i <node>, community.cassandra.import_cluster \\",
                          "       -e import_dir=out --check --diff"], output
    assert max(len(line) for line in output.splitlines()) <= 79
    # no node contacted, no host named
    assert "Reading the ring" not in output and "-n01" not in output and "nodetool" not in output, output
    assert not (tmp_path / "out").exists()
    # the inventory given with -i <dir> (or a file in it): the same stop, the re-import with that -i (ANSIBLE_INVENTORY
    # names the dir: said again for the file only)
    for given, said in ((tmp_path / "inventories", " community.cassandra.import_cluster \\\n"
                         "         -e import_force=true -e import_dir=out\n"),
                        (tmp_path / "inventories" / "hosts.yml",
                         " -i inventories/hosts.yml \\\n         community.cassandra.import_cluster -e import_force=true \\\n"
                         "         -e import_dir=out\n")):
        rc, output = run_on(tmp_path, clusters(SEVEN), "-i", str(given))
        assert rc != 0 and "STOPPED  import_cluster  no cluster named" in output, output
        assert "Reading the ring" not in output
        assert "\n       ansible-playbook" + said in output, output


@pytest.mark.playbook
def test_one_cluster_named_or_alone_still_read(tmp_path):
    # named (by its group, its group in upper case is no group: refused as before), or alone with other groups,
    # or -i <node>,: no stop on the clusters, the nodes read (no nodetool here: the ring read fails on each)
    rc, output = run_on(tmp_path, clusters(SEVEN), CASSANDRA_CLUSTER="payments")
    assert "no cluster named" not in output and "Reading the ring from 6 nodes: payments-n01..payments-n06..." in output, output
    rc, output = run_on(tmp_path, clusters(SEVEN), "-e", "cassandra_hosts=audit")
    assert "no cluster named" not in output and "Reading the ring from 8 nodes: audit-n01..audit-n08..." in output, output
    rc, output = run_on(tmp_path, clusters(SEVEN), CASSANDRA_CLUSTER="PAYMENTS")
    assert rc != 0 and "no cluster named" not in output and "Reading the ring" not in output, output
    assert output.startswith("PAYMENTS is not in the inventory (CASSANDRA_CLUSTER)"), output
    monitoring = "    monitoring:\n      hosts:\n        mon1: {}\n    axonops:\n      hosts:\n        ax1: {}\n"
    rc, output = run_on(tmp_path, clusters(SEVEN[:1], monitoring))
    assert "no cluster named" not in output and "Reading the ring from 20 nodes: " in output, output
    rc, output = run_on(tmp_path, clusters(SEVEN), "-i", "new1,", "-c", "local", "-e", "ansible_become=false")
    assert "no cluster named" not in output and "Reading the ring from new1..." in output, output
    # audit rounds 1 and 2: groups laid out <group>_... (linux > linux_debian over the cluster's hosts, monitoring >
    # monitoring_servers of their own) are no other cluster: one cassandra_cluster_name, read as v3.0.0-rc5 did
    linux = "    linux:\n      children:\n        linux_debian:\n          hosts:\n" + "".join(
        "            orders-n%02d: {}\n" % i for i in range(1, 19))
    linux += "    monitoring:\n      children:\n        monitoring_servers:\n          hosts:\n            graf1: {}\n"
    rc, output = run_on(tmp_path, clusters(SEVEN[:1], linux))
    assert "no cluster named" not in output and "Reading the ring from 19 nodes: graf1, orders-n01..orders-n18..." in output, output
    # an all-level cassandra_cluster_name under the clusters' own: the monitoring host has it, no cluster of its own
    # (confirmation audit 2026-12-01: it stopped on "monitoring  Test Cluster")
    default = "    cassandra_cluster_name: Test Cluster\n  children:\n"
    rc, output = run_on(tmp_path, clusters(SEVEN[:1], monitoring).replace("  children:\n", default, 1))
    assert "no cluster named" not in output and "Reading the ring from 20 nodes: " in output, output
    rc, output = run_on(tmp_path, clusters(SEVEN[:2], monitoring).replace("  children:\n", default, 1))
    assert "no cluster named" in output and "Test Cluster" not in output and "monitoring" not in output, output
    # one cluster, its name in another case on a host: no stop, read as v3.0.0-rc5 did
    one = clusters(SEVEN[:1]).replace("orders-n02: {}", "orders-n02: {cassandra_cluster_name: orders}")
    rc, output = run_on(tmp_path, one)
    assert "no cluster named" not in output and "Reading the ring from 18 nodes: " in output, output
    # audit round 3: a retired cluster's hosts kept marked absent (cassandra_node_state: absent) are no cluster: one
    # cluster left, read as v3.0.0-rc5 did (it never reads them)
    # (" Absent" read as the cassandra_nodes lookup reads it: audit round 4)
    legacy = "    legacy:\n      vars:\n        cassandra_cluster_name: Legacy\n        cassandra_node_state: ' Absent'\n" \
        "      hosts:\n        old1: {}\n        old2: {}\n"
    rc, output = run_on(tmp_path, clusters(SEVEN[:1], legacy))
    assert "no cluster named" not in output and "Reading the ring from 18 nodes: " in output, output
    # a node being removed in one of two clusters: still stopped, that cluster's live nodes counted (audit round 4)
    two = clusters(SEVEN[:2]).replace("orders-n18: {}", "orders-n18: {cassandra_node_state: absent}")
    rc, output = run_on(tmp_path, two)
    assert "no cluster named" in output and "  orders            17  Orders" in output, output
    # one datacenter of one cluster with a stale name of its own (prod_dc2): no cluster of its own, read as before
    stale = clusters(SEVEN[:1]).replace("            orders-n18: {}\n", "            orders-n18: {}\n"
                                        "        orders_dc2:\n          vars:\n            cassandra_cluster_name: Old\n"
                                        "          hosts:\n            orders-n19: {}\n            orders-n20: {}\n")
    rc, output = run_on(tmp_path, stale)
    assert "no cluster named" not in output and "Reading the ring from 20 nodes: " in output, output
    # audit round 6: one cluster, prod > dc1 > dc1_r1, dc2 > dc2_r1, a name of its own on dc2 (Main, main): its
    # datacenters laid out as clusters, under one group: no stop, read as v3.0.0-rc5 did
    racks = INVENTORY.split("  children:\n")[0] + (
        "  children:\n    prod:\n      vars:\n        cassandra_cluster_name: Main\n      children:\n"
        "        dc1:\n          children:\n            dc1_r1:\n              hosts:\n                n1: {}\n"
        "                n2: {}\n        dc2:\n          vars:\n            cassandra_cluster_name: main\n"
        "          children:\n            dc2_r1:\n              hosts:\n                n3: {}\n")
    rc, output = run_on(tmp_path, racks, "--check", "--diff")
    assert "no cluster named" not in output and "Reading the ring from n1..n3..." in output, output
    # several clusters by hand, no cassandra_cluster_name in the inventory: every host read, the rings tell (as before)
    rc, output = run_on(tmp_path, clusters(SEVEN[:2]).replace("        cassandra_cluster_name: ", "        x_name: "))
    assert "no cluster named" not in output and "Reading the ring from 24 nodes: " in output, output


def test_the_clusters_read_with_an_inventory_of_files_only(monkeypatch):
    # -i <node>, (with an inventory dir too: -i new1, -i inventories): not an inventory of files, no stop on its
    # clusters, read as v3.0.0-rc5 did; a cluster named: none either
    with open(PLAYBOOK, encoding="utf-8") as f:
        read = find_task(yaml.safe_load(f), "Read the clusters of the inventory, none named")
    monkeypatch.delenv("CASSANDRA_CLUSTER", raising=False)

    def reads(sources, **variables):
        variables["ansible_inventory_sources"] = sources
        return templar_for(variables).template(trust_as_template("{{ " + read["when"] + " }}"))

    assert reads([PLAYBOOK]) is True
    assert reads(["new1,"]) is False and reads(["new1,", PLAYBOOK]) is False
    assert reads([PLAYBOOK], cassandra_hosts="orders") is False
    monkeypatch.setenv("CASSANDRA_CLUSTER", "orders")
    assert reads([PLAYBOOK]) is False

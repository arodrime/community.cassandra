from __future__ import (absolute_import, division, print_function)
__metaclass__ = type

# The group the operation playbooks run on: -e cassandra_hosts, or the one
# CASSANDRA_CLUSTER names (both set: the same one), else the inventory's only
# cluster group, as the import writes it or by hand; no group name by default.

import os
import re

import pytest

from ansible.errors import AnsibleError

from ansible_collections.community.cassandra.plugins.lookup.cassandra_hosts import (
    BY_ENV, BY_GIVEN, BY_ONLY, ENV, RUNTIME, UNKNOWN, summary, cluster_group, picked)

from ansible_collections.community.cassandra.tests.unit.helpers import render_as_given, trust_as_template


@pytest.fixture(autouse=True)
def no_cluster_env(monkeypatch):
    monkeypatch.delenv("CASSANDRA_CLUSTER", raising=False)


TOP = os.path.join(os.path.dirname(__file__), "..", "..", "..", "..")

# all > prod > prod_dc1 > prod_dc1_r1/_r2, as the import writes it
IMPORTED = {"all": ["n1", "n2", "n3"], "ungrouped": [], "prod": ["n1", "n2", "n3"], "prod_dc1": ["n1", "n2", "n3"],
            "prod_dc1_r1": ["n1", "n2"], "prod_dc1_r2": ["n3"]}


def test_given_wins():
    assert cluster_group("prod_dc1", IMPORTED) == "prod_dc1"


def test_given_unknown_fails():
    """A typo matches no host: under --limit the localhost check is skipped, every play would be too."""
    with pytest.raises(ValueError, match=r"^REFUSED  cassandra_hosts names no cluster  nothing was changed\n\ncassandra_hosts=prdo\n"
                       r"no group of that name in the inventory\n"
                       r"its groups: prod, prod_dc1, prod_dc1_r1, prod_dc1_r2\n"
                       r"Name the cluster's group: -e cassandra_hosts=<group>$"):
        cluster_group("prdo", IMPORTED)
    with pytest.raises(ValueError, match="cassandra_hosts names no cluster  nothing was changed\n\ncassandra_hosts=ungrouped\nthat group has no host"):
        cluster_group("ungrouped", IMPORTED)
    # (before CASSANDRA_CLUSTER, like a good one; round 3 B: its way out works while the variable is set)
    with pytest.raises(ValueError, match="cassandra_hosts names no cluster(.*\n)*  CASSANDRA_CLUSTER=<group> "
                                         "ansible-playbook ...\nor unset CASSANDRA_CLUSTER, then add"):
        picked("prdo", TWO, "cluster_b", NAMES.get)


@pytest.mark.parametrize("groups", [
    dict(IMPORTED, cassandra=["n1"]),  # next to a cluster
    {"all": ["n1", "n2"], "cassandra": ["n1", "n2"], "dc1": ["n1"], "dc2": ["n2"]},  # hand-made, dc groups of other names
    {"all": ["n1", "n2"], "cassandra": ["n1", "n2"], "monitoring": ["n1", "n2", "m1"]},
])
def test_the_cassandra_group_is_not_picked(groups):
    """No group name is a default: a group cassandra is a group as any other."""
    with pytest.raises(ValueError, match="^REFUSED  no cluster named"):
        cluster_group(None, groups)


def test_the_cassandra_group_named():
    """The way to adapt: name it."""
    groups = {"all": ["n1", "n2"], "cassandra": ["n1", "n2"], "dc1": ["n1"], "dc2": ["n2"]}
    with pytest.raises(ValueError, match=r"no cluster laid out as the import writes it:\n.*\nother groups: cassandra, dc1, dc2\n"
                                         r"Name the cluster to run on, in the command:\n(.*\n){3}"
                                         r"A group cassandra is no longer taken by default: name it as any other\.$"):
        cluster_group(None, groups)
    assert picked("cassandra", groups) == ("cassandra", BY_GIVEN)
    assert picked(None, groups, "cassandra") == ("cassandra", BY_ENV)


@pytest.mark.parametrize("name", ["cassandra", "linux", "prod"])
def test_a_lone_group_is_no_cluster(name):
    """The only cluster has a cluster's shape (<group> with its <group>_<dc> groups): a lone group, whatever its
    name, is not taken."""
    with pytest.raises(ValueError, match=r"no cluster laid out as the import writes it:\n.*\nother groups: %s\n" % name):
        picked(None, {"all": ["n1", "n2"], "ungrouped": [], name: ["n1", "n2"]})


def test_the_cassandra_group_laid_out_as_a_cluster():
    """Named cassandra, laid out as the import writes it: the only cluster, as any other name."""
    assert picked(None, {"all": ["n1"], "cassandra": ["n1"], "cassandra_dc1": ["n1"]}) == ("cassandra", BY_ONLY)


def test_imported_one_dc_one_rack():
    # cluster, dc and rack groups hold the same hosts: the cluster's name starts the others'
    groups = {"all": ["n1", "n2"], "ungrouped": [], "prod": ["n1", "n2"], "prod_dc1": ["n1", "n2"],
              "prod_dc1_r1": ["n1", "n2"]}
    assert cluster_group(None, groups) == "prod"


def test_imported_one_dc():
    assert cluster_group(None, IMPORTED) == "prod"


def test_two_dcs():
    groups = {"all": ["n1", "n2"], "prod": ["n1", "n2"], "prod_dc1": ["n1"], "prod_dc2": ["n2"]}
    assert cluster_group(None, groups) == "prod"


def test_runtime_groups_ignored():
    # group_by groups made by the playbooks hold every host at times
    groups = {"all": ["n1", "n2"], "orders": ["n1", "n2"], "orders_dc1": ["n1", "n2"],
              "cassandra_apply_config_True": ["n1", "n2"], "cassandra_update_java_True": ["n1", "n2"],
              "cassandra_apply_config_os_True": ["n1", "n2"], "cassandra_apply_config_os_window_only_True": ["n1", "n2"],
              "cassandra_apply_config_os_window_any_True": ["n1", "n2"], "cassandra_sync_clock_live_True": ["n1", "n2"],
              "cassandra_sync_clock_window_True": ["n1", "n2"], "cassandra_sync_clock_window_left_True": ["n1", "n2"],
              "cassandra_sync_clock_stale_mark_True": ["n1"],
              "cassandra_upgrade_nodes": ["n1", "n2"], "cassandra_create_start_order": ["n1", "n2"],
              "cassandra_seed_True": ["n1", "n2"], "cassandra_target_rack_nodes": ["n1", "n2"],
              "cassandra_move_order": ["n1", "n2"], "cassandra_leaving_dc": ["n1", "n2"],
              "cassandra_move_left_going": ["n1"]}
    assert cluster_group(None, groups) == "orders"


def test_same_hosts_without_a_common_name():
    groups = {"all": ["n1"], "orders": ["n1"], "eu": ["n1"]}
    with pytest.raises(ValueError, match="no cluster laid out .*\n.*\nother groups: eu, orders\n"):
        cluster_group(None, groups)


@pytest.mark.parametrize("other", [
    {"monitoring": ["n1", "n2", "m1"]},             # every node and more: not a guess
    {"linux": ["n1", "n2", "b1"], "bastion": ["b1"]},
    {"seeds": ["n1"]},                              # a group of the user's, inside the cluster
    {"prod_extra": ["n1", "x9"]},                   # named like the cluster's, other hosts
])
def test_other_groups_refused(other):
    """No group named in the message either: monitoring, the top group, holds every node and more."""
    groups = dict({"all": ["n1", "n2", "m1", "b1", "x9"], "prod": ["n1", "n2"], "prod_dc1": ["n1", "n2"]}, **other)
    with pytest.raises(ValueError, match="^REFUSED  no cluster named  nothing was changed\n\n(.*\n)+Name the cluster to run on"):
        cluster_group(None, groups)


def test_several_clusters():
    """The clusters found named (laid out as a cluster's: not their dc groups), the other groups apart."""
    groups = {"all": ["n1", "n2", "m1"], "orders": ["n1"], "orders_dc1": ["n1"], "users": ["n2"], "users_dc1": ["n2"],
              "monitoring": ["n1", "n2", "m1"]}
    with pytest.raises(ValueError, match=r"^REFUSED  no cluster named  nothing was changed\n\n"
                                         r"this inventory has 2 clusters: orders, users\nother groups: monitoring\n"
                                         r"Name the cluster to run on, in the command:\n  -e cassandra_hosts=<cluster>\n"):
        cluster_group(None, groups)
    # a group of its own next to a cluster: not named a cluster
    groups = {"all": ["n1", "n2"], "orders": ["n1"], "orders_dc1": ["n1"], "users": ["n2"]}
    # (the only cluster: named in the way out)
    with pytest.raises(ValueError, match=r"is not the cluster orders alone\nother groups: users\n.*\n"
                                         r"  -e cassandra_hosts=orders\nor in front of it:\n"
                                         r"  CASSANDRA_CLUSTER=orders ansible-playbook \.\.\.$"):
        cluster_group(None, groups)


def test_clusters_named_like_each_other():
    """prod and prod_eu, two clusters of a shared dir: both named."""
    groups = {"all": ["a", "b"], "prod": ["a"], "prod_dc1": ["a"], "prod_eu": ["b"], "prod_eu_dc1": ["b"]}
    with pytest.raises(ValueError, match="2 clusters: prod, prod_eu\n"):
        cluster_group(None, groups)


def test_a_group_holding_every_node_is_not_named_a_cluster():
    """monitoring holds both clusters: listed apart, never as a cluster to pick."""
    with pytest.raises(ValueError, match=r"2 clusters: cluster_a, cluster_b\nother groups: monitoring"):
        cluster_group(None, dict(TWO, monitoring=["a1", "a2", "b1", "m1"]))


def test_no_group():
    with pytest.raises(ValueError, match="^REFUSED  no cluster  nothing was changed\n\nthe inventory has no group with hosts\n"):
        cluster_group(None, {"all": ["n1"], "ungrouped": ["n1"], "empty": []})


def test_empty_given_is_not_set():
    assert cluster_group("", IMPORTED) == "prod"


def render(template, **variables):
    return render_as_given(template, variables)


def test_lookup():
    assert render("{{ lookup('community.cassandra.cassandra_hosts') }}", groups=IMPORTED) == "prod"
    assert render("{{ lookup('community.cassandra.cassandra_hosts') }}", groups=IMPORTED,
                  cassandra_hosts="prod_dc1") == "prod_dc1"
    assert render("{{ lookup('community.cassandra.cassandra_hosts', explain=true) }}", groups=IMPORTED,
                  cassandra_hosts="prod") == "prod (-e cassandra_hosts)"


# two clusters in one inventory (a shared dir), and their cassandra_cluster_name
TWO = {"all": ["a1", "a2", "b1", "m1"], "ungrouped": [], "cluster_a": ["a1", "a2"], "cluster_a_dc1": ["a1", "a2"],
       "cluster_a_dc1_r1": ["a1", "a2"], "cluster_b": ["b1"], "cluster_b_dc1": ["b1"], "monitoring": ["a1", "b1", "m1"]}
NAMES = {"a1": "Cluster A", "a2": "Cluster A", "b1": "CLUSTER_B"}


def test_env_names_the_group():
    assert picked(None, TWO, "cluster_b", NAMES.get) == ("cluster_b", "CASSANDRA_CLUSTER (environment)")


def test_env_names_the_cluster():
    """Its cassandra_cluster_name, exact: the largest group of its hosts, not a dc or rack group of the same hosts."""
    assert cluster_group(None, TWO, "Cluster A", NAMES.get) == "cluster_a"
    assert cluster_group(None, TWO, "CLUSTER_B", NAMES.get) == "cluster_b"
    with pytest.raises(ValueError, match="CASSANDRA_CLUSTER names no cluster  nothing was changed\n\n"
                                         "CASSANDRA_CLUSTER='cluster a'\nno group of that name with hosts\nno host"):
        cluster_group(None, TWO, "cluster a", NAMES.get)


def test_given_and_env_that_agree():
    """The same group, or the env the cluster name of the group given."""
    assert picked("cluster_a", TWO, "cluster_a", NAMES.get) == ("cluster_a", BY_GIVEN)
    assert picked("cluster_a", TWO, "Cluster A", NAMES.get) == ("cluster_a", BY_GIVEN)


@pytest.mark.parametrize("env, said", [
    ("cluster_b", "it names the group cluster_b"),
    ("CLUSTER_B", "it is the cluster of the group cluster_b"),
    ("nope", "it names no cluster of the inventory"),
])
def test_given_and_env_that_disagree(env, said):
    """A shell left with another cluster's CASSANDRA_CLUSTER: refused, naming both and where each comes from."""
    with pytest.raises(ValueError) as err:
        picked("cluster_a", TWO, env, NAMES.get)
    msg = str(err.value)
    assert msg.startswith("REFUSED  cluster named twice  nothing was changed\n\n-e cassandra_hosts=cluster_a\n"
                          "CASSANDRA_CLUSTER=%s (from your shell)\nthey disagree: %s" % (env, said)), msg
    assert msg.endswith("Name one: unset CASSANDRA_CLUSTER, or run without -e cassandra_hosts.")


def test_given_and_env_a_dc_group():
    """A datacenter group of the cluster the env names is another group: refused too."""
    with pytest.raises(ValueError, match="disagree: it names the group cluster_a"):
        picked("cluster_a_dc1", TWO, "cluster_a", NAMES.get)


def test_env_unknown():
    with pytest.raises(ValueError, match=r"^REFUSED  CASSANDRA_CLUSTER names no cluster .*\n\nCASSANDRA_CLUSTER=nope\n(.*\n){2}"
                                         r"top groups of this inventory: cluster_a, monitoring\n"):
        cluster_group(None, TWO, "nope", NAMES.get)


def test_env_cluster_name_of_several_groups():
    names = dict(NAMES, b1="Cluster A")  # two clusters with the same name
    with pytest.raises(ValueError, match=r"not one group's\ngroups: cluster_a, cluster_b\nName the group to run on, in front of the command:\n"):
        cluster_group(None, TWO, "Cluster A", names.get)
    # its hosts in no group of their own
    with pytest.raises(ValueError, match=r"not one group's\ngroups: cluster_b\n"):
        cluster_group(None, TWO, "Cluster M", {"a1": "Cluster M", "b1": "Cluster M"}.get)


def test_env_name_set_for_every_host():
    """cassandra_cluster_name in group_vars/all: the group holding every host (linux) is not a cluster's."""
    groups = {"all": ["n1", "n2", "m1"], "linux": ["n1", "n2", "m1"], "prod": ["n1", "n2"], "prod_dc1": ["n1", "n2"],
              "monitoring": ["m1"]}
    with pytest.raises(ValueError, match=r"not one group's\ngroups: prod\n"):
        cluster_group(None, groups, "Prod", lambda h: "Prod")


def test_env_name_not_known_for_some_hosts():
    """A host whose name the inventory does not give may belong to it: no smaller group picked instead."""
    from ansible_collections.community.cassandra.plugins.lookup.cassandra_hosts import UNKNOWN
    groups = {"all": ["n1", "n2", "n3"], "prod": ["n1", "n2", "n3"], "prod_dc1": ["n1", "n2"],
              "prod_dc1_r1": ["n1", "n2"], "prod_dc2": ["n3"], "prod_dc2_r1": ["n3"]}
    names = {"n1": "Prod", "n2": "Prod", "n3": UNKNOWN}
    with pytest.raises(ValueError, match="not one group's"):
        cluster_group(None, groups, "Prod", names.get)
    assert cluster_group(None, groups, "Prod", dict(names, n3="Prod").get) == "prod"


def test_env_unset_or_empty():
    assert picked(None, IMPORTED, None, NAMES.get) == ("prod", "the only cluster in the inventory")
    assert picked(None, IMPORTED, "", NAMES.get) == ("prod", "the only cluster in the inventory")
    with pytest.raises(ValueError, match="2 clusters: cluster_a, cluster_b\nother groups: monitoring"):
        cluster_group(None, TWO, None, NAMES.get)


def test_env_next_to_a_cassandra_group():
    assert cluster_group(None, dict(TWO, cassandra=["a1"]), "cluster_b", NAMES.get) == "cluster_b"


def test_env_cluster_name_of_a_cassandra_group_alone():
    """A cluster name stands for a group laid out as a cluster's (<group>_... groups): a group cassandra without any
    is no exception any more, CASSANDRA_CLUSTER=cassandra names it."""
    groups = {"all": ["n1", "n2", "m1"], "cassandra": ["n1", "n2"], "dc1": ["n1", "n2"], "monitoring": ["n1", "m1"]}
    with pytest.raises(ValueError, match="not one group's"):
        cluster_group(None, groups, "Prod", {"n1": "Prod", "n2": "Prod"}.get)
    assert cluster_group(None, groups, "cassandra", {"n1": "Prod", "n2": "Prod"}.get) == "cassandra"


def test_lookup_env(monkeypatch):
    hostvars = dict((h, {"cassandra_cluster_name": n}) for h, n in NAMES.items())
    hostvars["a2"] = {"cassandra_cluster_name": trust_as_template("{{ the_name }}")}
    monkeypatch.setenv(ENV, "Cluster A")
    lookup = "{{ lookup('community.cassandra.cassandra_hosts') }}"
    assert render(lookup, groups=TWO, hostvars=hostvars, the_name="Cluster A") == "cluster_a"
    assert render("{{ lookup('community.cassandra.cassandra_hosts', explain=true) }}", groups=TWO, hostvars=hostvars,
                  the_name="Cluster A") == "cluster_a (CASSANDRA_CLUSTER (environment))"
    assert render(lookup, groups=TWO, hostvars=hostvars, the_name="Cluster A", cassandra_hosts="cluster_a") == "cluster_a"
    with pytest.raises(AnsibleError, match="-e cassandra_hosts=cluster_b\nCASSANDRA_CLUSTER=Cluster A .from your shell.\nthey disagree"):
        render(lookup, groups=TWO, hostvars=hostvars, the_name="Cluster A", cassandra_hosts="cluster_b")
    monkeypatch.setenv(ENV, "nope")
    with pytest.raises(AnsibleError, match="CASSANDRA_CLUSTER names no cluster"):
        render(lookup, groups=TWO, hostvars=hostvars)
    monkeypatch.delenv(ENV)
    assert render("{{ lookup('community.cassandra.cassandra_hosts', explain=true) }}", groups=IMPORTED) == \
        "prod (the only cluster in the inventory)"


def test_lookup_error():
    with pytest.raises(AnsibleError, match="no cluster laid out .*\n.*\nother groups: a, b\n"):
        render("{{ lookup('community.cassandra.cassandra_hosts') }}", groups={"a": ["n1"], "b": ["n2"]})
    with pytest.raises(AnsibleError, match="cassandra_hosts names no cluster"):
        render("{{ lookup('community.cassandra.cassandra_hosts') }}", groups=IMPORTED, cassandra_hosts="prdo")


TWO_CLUSTERS = {"all": ["o1", "b1"], "ungrouped": [], "orders": ["o1"], "orders_dc1": ["o1"], "orders_dc1_r1": ["o1"],
                "billing": ["b1"], "billing_dc1": ["b1"]}
WAY_OUT = ("Name the cluster to run on, in the command:\n  -e cassandra_hosts=<cluster>\n"
           "or in front of it:\n  CASSANDRA_CLUSTER=<cluster> ansible-playbook ...")
HEAD = "  nothing was changed\n\n"
# (audit r1 A: the variable named a cluster the inventory lacks: the forms that work while it is set)
ENV_WAY_OUT = ("Name the cluster to run on, in front of the command:\n  CASSANDRA_CLUSTER=<cluster> ansible-playbook ...\n"
               "or unset CASSANDRA_CLUSTER, then add -e cassandra_hosts=<cluster>")


@pytest.mark.parametrize("variables,env,refusal", [
    ({}, None, "REFUSED  no cluster named" + HEAD + "this inventory has 2 clusters: billing, orders\n" + WAY_OUT),
    ({"cassandra_hosts": ""}, None,
     "REFUSED  no cluster named" + HEAD + "-e cassandra_hosts is empty\nthis inventory has 2 clusters: billing, orders\n"
     + WAY_OUT),
    ({"cassandra_hosts": "ordres"}, None,
     "REFUSED  cassandra_hosts names no cluster" + HEAD + "cassandra_hosts=ordres\nno group of that name in the inventory\n"
     "its groups: billing, billing_dc1, orders, orders_dc1, orders_dc1_r1\n"
     "Name the cluster's group: -e cassandra_hosts=<group>"),
    ({"cassandra_hosts": ["orders"]}, None,
     "REFUSED  cassandra_hosts is no group name" + HEAD + "it is ['orders']\n"
     "Name the cluster's group: -e cassandra_hosts=<group>"),
    ({}, "ordres",
     "REFUSED  CASSANDRA_CLUSTER names no cluster" + HEAD + "CASSANDRA_CLUSTER=ordres\nno group of that name with hosts\n"
     "no host with that cassandra_cluster_name\nthis inventory has 2 clusters: billing, orders\n" + ENV_WAY_OUT),
    ({"hostvars": {"o1": {"cassandra_cluster_name": "Shop"}, "b1": {"cassandra_cluster_name": "Shop"}}}, "Shop",
     "REFUSED  CASSANDRA_CLUSTER names no one group" + HEAD
     + "CASSANDRA_CLUSTER=Shop\nthe hosts with that cassandra_cluster_name are not one group's\ngroups: billing, orders\n"
     "Name the group to run on, in front of the command:\n  CASSANDRA_CLUSTER=<group> ansible-playbook ...\n"
     "or unset CASSANDRA_CLUSTER, then add -e cassandra_hosts=<group>"),
])
def test_refusal_returned_not_raised(monkeypatch, variables, env, refusal):
    """refusal=true: the block the lookup fails with, as its value (the localhost check stops on it)."""
    if env:
        monkeypatch.setenv(ENV, env)
    variables = dict(variables, groups=TWO_CLUSTERS)
    assert render("{{ lookup('community.cassandra.cassandra_hosts', refusal=true) }}", **variables) == refusal
    with pytest.raises(AnsibleError, match=re.escape(refusal.split("\n")[0])):
        render("{{ lookup('community.cassandra.cassandra_hosts') }}", **variables)


def test_no_refusal_is_empty():
    assert render("{{ lookup('community.cassandra.cassandra_hosts', refusal=true) }}", groups=IMPORTED) == ""
    assert render("{{ lookup('community.cassandra.cassandra_hosts', refusal=true) }}", groups=TWO_CLUSTERS,
                  cassandra_hosts="orders") == ""


def test_runtime_groups_of_the_playbooks_are_known():
    """Every group a playbook or role makes while it runs is left out."""
    keys = []
    for base in ("playbooks", "roles"):
        for root, dummy, files in os.walk(os.path.join(TOP, base)):
            for name in files:
                if name.endswith(".yml") and name != "import_cluster.yml":  # runs on the given nodes
                    with open(os.path.join(root, name), encoding="utf-8") as f:
                        text = f.read()
                    keys += re.findall(r"group_by:\s*\n\s*key:\s*\"?([^\"\n]+)", text)
                    keys += re.findall(r"add_host:\s*\n(?:\s+\w+:.*\n)*?\s+groups:\s*\"?([^\"\n]+)", text)
    assert keys
    for key in keys:
        name = re.sub(r"\{\{.*?\}\}", "True", key.strip())
        assert RUNTIME.match(name), key


def test_a_cluster_named_like_a_runtime_group():
    groups = {"all": ["n1"], "cassandra_seed_cluster": ["n1"], "cassandra_seed_cluster_dc1": ["n1"]}
    assert cluster_group(None, groups) == "cassandra_seed_cluster"


def test_lookup_refusal(monkeypatch):
    """refusal=true: the reason, '' when the lookup would not fail (hosts_check.yml's verdict)."""
    lookup = "{{ lookup('community.cassandra.cassandra_hosts', refusal=true) }}"
    assert render(lookup, groups=IMPORTED) == ""
    assert render(lookup, groups=TWO).startswith("REFUSED  no cluster named  nothing was changed\n\nthis inventory has 2 clusters: cluster_a, cluster_b")
    assert render(lookup, groups=IMPORTED, cassandra_hosts="prdo").startswith("REFUSED  cassandra_hosts names no cluster")
    monkeypatch.setenv(ENV, "cluster_b")
    assert render(lookup, groups=TWO, cassandra_hosts="cluster_b") == ""
    assert render(lookup, groups=TWO, cassandra_hosts="cluster_a").startswith(
        "REFUSED  cluster named twice  nothing was changed\n\n-e cassandra_hosts=cluster_a\n"
        "CASSANDRA_CLUSTER=cluster_b (from your shell)\nthey disagree")


def test_banner():
    """The cluster, its nodes, its datacenters (named up to 3, counted beyond), two spaces apart; not how the group
    was picked (a disagreement is refused before)."""
    assert summary("prod", 5, ["dc1"] * 5) == "prod  5 nodes  1 DC (dc1)"
    assert summary("prod", 1, ["dc2", "dc1"]) == "prod  1 node  2 DCs (dc1, dc2)"
    assert summary("prod", 3, []) == "prod  3 nodes  0 DCs"
    # the ops callback's regex for the line
    import re
    for line in (summary("prod", 5, ["dc1"] * 5), summary("big", 60, ["dc%d" % i for i in range(6)]),
                 summary("prod", 5, ["dc1"] * 5) + "  Cassandra 5.0.9", summary("Orders EU", 5, ["dc1"]) + "  Cassandra 4.1.12, 5.0.9"):
        assert re.match(r".+?  \d+ nodes?  \d+ DCs?( \(.*\))?(  Cassandra .+)?$", line), line
    assert summary("big", 60, ["dc%d" % i for i in range(6)]) == "big  60 nodes  6 DCs"
    assert summary("big", 6, ["dc1", "dc2", "dc3"]) == "big  6 nodes  3 DCs (dc1, dc2, dc3)"


def test_lookup_banner(monkeypatch):
    """The group's nodes without the ones marked absent, their datacenters (the role's dc1 when the inventory sets
    none; a fact of the node is not shown), how the group was picked."""
    hostvars = {"n1": {"cassandra_dc": "dc1"}, "n2": {"cassandra_dc": trust_as_template("{{ the_dc }}")},
                "n3": {"cassandra_dc": "dc2", "cassandra_node_state": "absent"}}
    groups = {"all": ["n1", "n2", "n3"], "prod": ["n1", "n2", "n3"], "prod_dc1": ["n1", "n2"], "prod_dc2": ["n3"]}
    lookup = "{{ lookup('community.cassandra.cassandra_hosts', banner=true) }}"
    assert render(lookup, groups=groups, hostvars=hostvars, the_dc="eu") == "prod  2 nodes  2 DCs (dc1, eu)"
    assert render(lookup, groups=groups, hostvars={}, cassandra_hosts="prod_dc1") == "prod_dc1  2 nodes  1 DC (dc1)"
    hostvars["n2"]["cassandra_dc"] = trust_as_template("{{ ansible_facts.nope }}")  # only the node knows it
    assert render(lookup, groups=groups, hostvars=hostvars, ansible_facts={}) == "prod  2 nodes  2 DCs (dc1, dc?)"
    monkeypatch.setenv(ENV, "prod")
    assert render(lookup, groups=groups, hostvars={}) == "prod  3 nodes  1 DC (dc1)"  # (no inventory dc: the role's default)


def test_env_cluster_name_only_the_nodes_know():
    """Every host's name a fact of the node: said so, and to give the group."""
    with pytest.raises(ValueError, match=r"no host with that cassandra_cluster_name\n4 hosts have a cassandra_cluster_name only the node knows:"
                                         r"\n  give the group instead\n"):
        cluster_group(None, TWO, "Cluster A", lambda h: UNKNOWN)


class _Loader(object):
    """What load_extra_vars reads the -e variables with (memoized by ansible-core, here a stub)."""


@pytest.mark.parametrize("extra, given, inventory, refused", [
    ({"cassandra_hosts": "prod"}, "prod", False, None),
    ({"cassandra_hosts": "prod"}, "prod", True, None),  # -e beats the inventory's: the plays see it
    ({}, None, False, None),
    ({}, "prod", False, None),  # a playbook's vars (import_playbook ... vars:): the plays' hosts see them
    ({}, "prod", True, "cassandra_hosts is set in the inventory (group_vars or host_vars): prod\n"
                       "the plays' hosts do not see it\nGive it on the command line instead: -e cassandra_hosts=prod"),
    ({"cassandra_hosts": ""}, "", False, "Give the cluster's group, -e cassandra_hosts=<group>, or leave -e cassandra_hosts out"),
])
def test_cassandra_hosts_not_from_the_inventory(monkeypatch, extra, given, inventory, refused):
    """Under ansible-playbook: a cassandra_hosts of the inventory (group_vars/all) would name the cluster to the tasks,
    not to the plays' hosts (they never see it); an empty -e one would leave the cluster unsaid."""
    from ansible import context
    from ansible_collections.community.cassandra.plugins.lookup import cassandra_hosts
    monkeypatch.setattr(context, "CLIARGS", {"args": ["site.yml"]})
    monkeypatch.setattr(cassandra_hosts, "load_extra_vars", lambda loader: extra)
    assert cassandra_hosts.not_given(given, _Loader(), inventory) == refused
    monkeypatch.setattr(context, "CLIARGS", {})  # no command line (the Python API, these tests): not checked
    assert cassandra_hosts.not_given(given, _Loader(), inventory) is None


LIMITED = """
all:
  children:
    alpha:
      children:
        alpha_dc1:
          hosts: {a1: {}, a2: {}}
    beta:
      children:
        beta_dc1:
          hosts: {b1: {}, b2: {retired: true, cassandra_node_state: "{{ 'absent' if retired else 'present' }}"}}
  vars: {ansible_connection: local, ansible_python_interpreter: "{{ ansible_playbook_python }}"}
"""


@pytest.mark.playbook
@pytest.mark.parametrize("limit", [[], ["--limit", "a1"], ["--limit", "b1,b2"]])
def test_a_cluster_name_in_a_play_s_hosts_before_any_play_ran(tmp_path, limit):
    """CASSANDRA_CLUSTER=<a cassandra_cluster_name> of group_vars/<group>/ (next to the inventory) in the hosts: of
    a run's first play (no play ran before it: under --limit, the operation playbooks' localhost one is skipped):
    the group named, its hosts marked absent left out; no hostvars there yet, the inventory's variables read, a
    template rendered with the host's own ones (audit A1: the name and the state templates of group or host vars)."""
    from ansible_collections.community.cassandra.tests.unit.helpers import run_playbook
    (tmp_path / "inv").mkdir()
    (tmp_path / "inv" / "hosts.yml").write_text(LIMITED)
    for group, name in (("alpha", "cassandra_cluster_name: ALPHA CLUSTER"),
                        ("beta", "label: BETA\ncassandra_cluster_name: \"{{ label }} CLUSTER\"")):
        (tmp_path / "inv" / "group_vars" / group).mkdir(parents=True)
        (tmp_path / "inv" / "group_vars" / group / "main.yml").write_text(name + "\n")
    (tmp_path / "play.yml").write_text(
        "- hosts: \"{{ query('community.cassandra.cassandra_nodes') }}\"\n  gather_facts: false\n"
        "  tasks: [{debug: {msg: \"picked {{ lookup('community.cassandra.cassandra_hosts') }}\"}}]\n")
    for env, group in (("ALPHA CLUSTER", "alpha"), ("BETA CLUSTER", "beta")):
        rc, out = run_playbook(["-i", tmp_path / "inv", tmp_path / "play.yml"] + limit,
                               env={"CASSANDRA_CLUSTER": env, "ANSIBLE_STDOUT_CALLBACK": "default"})
        assert rc == 0 and "REFUSED" not in out, out
        ran = sorted(set(re.findall(r"ok: \[(\w+)\]", out)))
        hosts = {"alpha": ["a1", "a2"], "beta": ["b1"]}[group]  # (b2: absent)
        assert ran == [h for h in hosts if not limit or h in limit[1].split(",")], out
        assert ("picked %s" % group in out) is bool(ran), out

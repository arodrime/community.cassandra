from __future__ import (absolute_import, division, print_function)
__metaclass__ = type

# import_cluster's stop on files of the import dir it would clash with: a STOPPED screen, a row per file, its
# WAY OUT; and the import dir a run writes to without -e import_dir (the re-import commands leave it out then).

from ansible_collections.community.cassandra.plugins.filter.cassandra_import import FilterModule
from ansible_collections.community.cassandra.plugins.plugin_utils.cassandra_import_files import (
    GENERATED, OWN_DIR_HOSTS, cassandra_import_conflicts_stop, cassandra_inventory_leftovers)
from ansible_collections.community.cassandra.plugins.plugin_utils.cassandra_operation_texts import removed_todo
from ansible_collections.community.cassandra.plugins.plugin_utils.cassandra_output import (
    import_dir_default, is_import_dir_default)

HOSTS = "all:\n  children:\n    %s:\n      hosts:\n        %s-n1: {}\n"


def hosts_file(cluster):
    return GENERATED % cluster + "\n" + HOSTS % (cluster, cluster)


def stop(conflicts, adoptable=(), cwd="/home/op/ansible", inventory=(), host_names="hostname"):
    return cassandra_import_conflicts_stop({"conflicts": conflicts, "adoptable": list(adoptable)},
                                           "/home/op/ansible/inventories", "shop", cwd=cwd, inventory=list(inventory),
                                           host_names=host_names)


def ways(lines):
    return [line.strip() for line in lines if line.strip().startswith(("-e ", "mv "))]


def test_the_owner_s_layout_moved_into_a_subdir(tmp_path):
    """inventory = inventories/cassandra, the import into inventories: each cluster's hosts file a row, the way out
    the import into that inventory (its files never moved out)."""
    inv = tmp_path / "inventories"
    (inv / "cassandra").mkdir(parents=True)
    found = {"cassandra/shop.yml": hosts_file("shop"), "cassandra/billing.yml": hosts_file("billing"),
             "axonops/hosts.yml": "all:\n  vars:\n    ansible_port: 2222\n"}
    out = cassandra_inventory_leftovers(list(found), found, ["shop.yml"], "shop",
                                        inventory={"all": {"children": {"shop": {"hosts": {"shop-n1": {}}}}}})

    def screen(**given):
        return cassandra_import_conflicts_stop(out, str(inv), "shop", cwd=str(tmp_path), **given)
    assert screen(inventory=[str(inv / "cassandra")]) == [
        "STOPPED  import_cluster  shop",
        "  Why:  the import dir holds hosts files of imports into a dir of their own",
        "  import dir: inventories",
        "  cassandra/billing.yml  an import's hosts file (cluster billing)",
        "  cassandra/shop.yml     an import's hosts file (cluster shop)",
        "  Nothing written.",
        "WAY OUT  import into the inventory that holds them:",
        "  -e import_dir=inventories/cassandra"]
    # given with -i inventories/cassandra (ansible.cfg's another): the same
    assert screen(sources=[str(inv / "cassandra")])[-1] == "  -e import_dir=inventories/cassandra"
    # that dir no inventory read (the import dir one, ansible.cfg's a file in it, none): a dir of its own, never a
    # move (Ansible reads the subdirs of a dir inventory)
    for given in ({}, {"inventory": [str(inv)]}, {"inventory": [str(inv / "cassandra" / "billing.yml")]},
                  {"sources": [str(inv / "cassandra" / "shop.yml")]}):
        lines = screen(**given)
        assert lines[6:] == ["WAY OUT  import this cluster into a dir of its own (then -i <that dir>):",
                             "  -e import_dir=<another dir>"], given
        assert not [line for line in lines if "move" in line or "mv " in line]


def test_no_way_that_stops_again_or_moves_a_live_inventory(tmp_path):
    own = ": " + OWN_DIR_HOSTS
    dir_of_its_own = ["WAY OUT  import this cluster into a dir of its own (then -i <that dir>):",
                      "  -e import_dir=<another dir>"]
    # a hosts.yml (at the top, or in a subdir: the import there would stop on it again), several dirs: a dir of
    # its own, nothing moved (it may be an inventory in use)
    for rows in (["hosts.yml" + own], ["prod/hosts.yml" + own + " (cluster shop)"], ["a/x.yml" + own, "b/y.yml" + own],
                 ["hosts.yml" + own, "old/x.yml" + own]):
        lines = stop(rows)
        assert lines[-2:] == dir_of_its_own and not [line for line in lines if "move" in line or "mv " in line], rows
    # nested: the dir that holds them, not its parent, when it is the inventory read
    assert stop(["old/prod/prod.yml" + own], inventory=["/home/op/ansible/inventories/old/prod"])[-1] == (
        "  -e import_dir=inventories/old/prod")
    # a hosts.yml in the inventory read: the import there would stop on it again
    assert stop(["prod/hosts.yml" + own], inventory=["/home/op/ansible/inventories/prod"])[-2:] == dir_of_its_own
    # out of the current dir: the import dir whole
    assert stop(["hosts.yml" + own], cwd="/elsewhere")[2] == "  import dir: /home/op/ansible/inventories"


def test_each_way_solves_every_clash():
    lines = stop(["group_vars/shop/main.yml: written for billing", "group shop_dc1: in billing.yml too"])
    assert lines[3:5] == ["  group_vars/shop/main.yml  written for billing", "  group shop_dc1            in billing.yml too"]
    assert ways(lines) == ["-e import_group=<another name>", "-e import_dir=<another dir>"]
    # a host name another cluster has: other names for the nodes (never the ones the run had), or a dir of its own
    clash = ["shop-n1: in billing.yml too", "host_vars/shop-n1/main.yml: written for billing"]
    assert ways(stop(clash)) == ["-e import_host_names=fqdn", "-e import_dir=<another dir>"]
    assert ways(stop(clash, host_names="fqdn")) == ["-e import_host_names=ip", "-e import_dir=<another dir>"]
    # a group and a host name: only a dir of its own solves both
    assert ways(stop(["group shop_dc1: in billing.yml too", "shop-n1: in billing.yml too"])) == [
        "-e import_dir=<another dir>"]
    # Ansible's own group: another group only; with a hosts file of an import into its own dir: both together
    reserved = "cluster group all (from the cluster name): a group Ansible takes on its own"
    assert stop([reserved])[-2:] == ["WAY OUT  import this cluster under a group of its own:",
                                     "  -e import_group=<another name>"]
    lines = stop([reserved, "x/y.yml: " + OWN_DIR_HOSTS])
    assert lines[-3:] == ["WAY OUT  all of these together:", "  -e import_group=<another name>",
                          "  -e import_dir=<another dir>"]
    # its hosts file another cluster's: its name the group's only
    assert ways(stop(["shop.yml: written for billing"])) == ["-e import_group=<another name>", "-e import_dir=<another dir>"]
    # hosts files of imports into a dir of their own with other clashes: the Why says so, no import into them
    mixed = stop(["cassandra/x.yml: " + OWN_DIR_HOSTS, "group shop: in billing.yml too"])
    assert mixed[1] == "  Why:  the import dir holds files or names it would clash with"
    assert ways(mixed) == ["-e import_dir=<another dir>"]


def test_adopt():
    old = "group_vars/shop/main.yml: written by an earlier import, not known to be shop's"
    lines = stop([old], adoptable=[old])  # every clash solved by adopt: that way only
    assert lines[-3].startswith("WAY OUT  an earlier import of this cluster wrote them") and ways(lines) == [
        "-e import_adopt=true"]
    assert stop([old, "shop-n1: in billing.yml too"], adoptable=[old])[-1] == (
        "  (-e import_adopt=true takes over 1 of them only)")


def test_every_line_within_79_columns():
    long = "a-very-long-directory-name-for-the-inventory/" * 2 + "cluster.yml"
    lines = stop([long + ": " + OWN_DIR_HOSTS, "group_vars/shop/main.yml: written by an earlier import, not known"
                  " to be shop's, and some more words to go past the width"], adoptable=["x"])
    assert all(len(line) <= 79 for line in lines if " " in line.strip()), lines  # (a path alone is never cut)
    assert "  Nothing written." in lines and lines[0] == "STOPPED  import_cluster  shop"
    assert stop([])[-1] == "  Nothing written."  # (no clash: nothing to get out of)


def test_the_filter_is_named():
    filters = FilterModule().filters()
    assert filters["cassandra_import_conflicts_stop"] is cassandra_import_conflicts_stop
    assert filters["cassandra_import_dir_default"] is import_dir_default


def test_import_dir_default(tmp_path):
    sub = tmp_path / "inventories" / "cassandra"
    sub.mkdir(parents=True)
    assert import_dir_default([str(sub)]) == str(sub)
    assert import_dir_default(["inventories/cassandra"], cwd=str(tmp_path)) == "inventories/cassandra"
    assert import_dir_default([str(sub), str(tmp_path)]) == "inventories"  # two sources
    assert import_dir_default(["node1,"]) == "inventories"
    assert import_dir_default([str(sub / "x.yml")]) == "inventories"
    assert import_dir_default(None) == "inventories"
    # not one dir read: ansible.cfg's when it is one dir
    assert import_dir_default(["node1,"], [str(sub)]) == str(sub)
    assert import_dir_default([str(tmp_path)], [str(sub)]) == str(tmp_path)
    assert import_dir_default(["node1,"], [str(sub), str(tmp_path)]) == "inventories"
    assert import_dir_default(["node1,"], [str(sub / "x.yml")]) == "inventories"
    assert is_import_dir_default(str(sub), ["node1,"], str(tmp_path), configured=[str(sub)])
    cwd = str(tmp_path)
    assert is_import_dir_default(str(sub), [str(sub)], cwd)
    assert not is_import_dir_default(str(sub), [str(sub / "x.yml")], cwd)
    assert is_import_dir_default(str(tmp_path / "inventories"), [str(sub / "x.yml")], cwd)
    assert is_import_dir_default("inventories", [], cwd)


def test_the_reimport_needs_no_import_dir_for_the_inventory_read(tmp_path):
    """decommission_node's TODO: the re-import from ansible.cfg's inventories/cassandra writes there already."""
    sub = tmp_path / "inventories" / "cassandra"
    sub.mkdir(parents=True)

    def reimport(sources):
        lines = removed_todo(["shop-n3"], "shop-n1", inventory_dir=str(sub), cwd=str(tmp_path), in_git=False,
                             sources=sources)
        return [line for line in lines if "import_cluster" in line]
    assert reimport([str(sub)]) and not [line for line in reimport([str(sub)]) if "import_dir" in line]
    assert [line for line in reimport([str(sub), str(tmp_path / "other")]) if "import_dir=inventories/cassandra" in line]

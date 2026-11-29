from __future__ import (absolute_import, division, print_function)
__metaclass__ = type

# drift_fix's lookup: the edits of the inventory's vars files that give every node of the cluster the value most of
# them have, judged by Ansible itself (its inventory read again from a copy with the edits). Real inventories in
# tmp_path, read by ansible-core's own InventoryManager; invented names only (demo, n1..n4, zorglub).

import os

import pytest
import yaml

from ansible.parsing.dataloader import DataLoader

from ansible_collections.community.cassandra.plugins.lookup.cassandra_drift_fix import LookupModule
from ansible_collections.community.cassandra.plugins.plugin_utils import cassandra_drift_fix as fix

HOSTS = """all:
  children:
    demo:
      hosts:
        n1: {}
        n2: {}
        n3: {}
    other:
      hosts:
        o1: {}
"""
JMX = "cassandra_log_jmx_configurator"
READS = "cassandra_concurrent_reads"


def item(key, values, kind="restart", tie=False, name=None):
    """A BETWEEN NODES item, as drift's sections give it: [(text, nodes)] the most nodes first."""
    return {"name": name or key, "key": key, "kind": kind, "tie": tie, "values": values}


def write(root, files):
    for path, text in files.items():
        full = root / path
        full.parent.mkdir(parents=True, exist_ok=True)
        full.write_text(text)


def inventory(tmp_path, files, hosts=HOSTS):
    root = tmp_path / "inventories"
    write(root, dict({"hosts.yml": hosts}, **files))
    return root


def run(root, items, sources=None):
    look = LookupModule(loader=DataLoader())
    return look.run([items], {"ansible_inventory_sources": sources or [str(root / "hosts.yml")]}, cluster="demo")[0]


def after(result, path):
    return next(f["after"] for f in result["files"] if f["path"] == path)


JMX_SPLIT = item(JMX, [("true", ["n1", "n3"]), ("false (default)", ["n2"])], kind="logback")


def test_a_node_s_own_value_taken_out_the_cluster_s_kept(tmp_path):
    root = inventory(tmp_path, {"group_vars/demo/main.yml": "# the cluster\n%s: true  # mine\n" % JMX,
                                "host_vars/n2/main.yml": "%s: false\n%s: 64\n" % (JMX, READS)})
    result = run(root, [JMX_SPLIT])
    assert result["refused"] == [] and result["left"] == []
    assert [f["path"] for f in result["files"]] == ["host_vars/n2/main.yml"]  # (the cluster's file has it already)
    assert after(result, "host_vars/n2/main.yml") == "%s: 64\n" % READS
    assert result["aligned"] == [{"name": JMX, "key": JMX, "hosts": ["n2"]}]
    # (nothing written by the lookup: the playbook writes)
    assert (root / "host_vars/n2/main.yml").read_text() == "%s: false\n%s: 64\n" % (JMX, READS)


def test_the_value_written_at_the_cluster_s_level_when_no_file_has_it(tmp_path):
    # (the majority's value in each of its host_vars: one line at the cluster's level, the host_vars emptied)
    root = inventory(tmp_path, dict(("host_vars/%s.yml" % n, "%s: %s\n" % (READS, v))
                                    for n, v in (("n1", 64), ("n2", 64), ("n3", 128))))
    result = run(root, [item(READS, [("64", ["n1", "n2"]), ("128", ["n3"])])])
    assert result["refused"] == []
    assert after(result, "group_vars/demo/main.yml") == "%s: 64\n" % READS
    new = [f for f in result["files"] if f["new"]]
    assert [f["path"] for f in new] == ["group_vars/demo/main.yml"] and new[0]["first"]
    assert all(after(result, "host_vars/%s.yml" % n) == "" for n in ("n1", "n2", "n3"))


def test_most_nodes_on_the_default_the_others_lose_their_value(tmp_path):
    root = inventory(tmp_path, {"group_vars/demo_dc2.yml": "%s: 128\n" % READS},
                     hosts=HOSTS.replace("    other:", "        n9: {}\n    other:").replace(
                         "        n3: {}\n", "        n3: {}\n      children:\n        demo_dc2:\n          hosts:\n"
                                            "            n3: {}\n"))
    result = run(root, [item(READS, [("32 (default)", ["n1", "n2", "n9"]), ("128", ["n3"])])])
    assert result["refused"] == []
    # (a group of the cluster's hosts only: edited)
    assert [(f["path"], f["after"]) for f in result["files"]] == [("group_vars/demo_dc2.yml", "")]


def test_a_value_set_in_the_hosts_file_is_left_by_hand(tmp_path):
    # (the hosts file is never edited: Ansible says n3 would keep its own value; the other setting is aligned)
    root = inventory(tmp_path, {"group_vars/demo.yml": "%s: true\n" % JMX, "host_vars/n2.yml": "%s: false\n" % JMX},
                     hosts=HOSTS.replace("        n3: {}", "        n3: {%s: 64}" % READS))
    result = run(root, [JMX_SPLIT, item(READS, [("32 (default)", ["n1", "n2"]), ("64", ["n3"])])])
    assert result["refused"] == []
    assert result["left"] == [(READS, "set where drift_fix edits nothing, for n3 (a hosts file, a vars plugin...)")]
    assert [f["path"] for f in result["files"]] == ["host_vars/n2.yml"]


def test_a_group_other_clusters_read_is_never_written(tmp_path):
    # (shared: n2 and o1; its value beats the cluster's by name order: Ansible says n2 keeps it, left by hand)
    hosts = HOSTS + "    zz_shared:\n      hosts:\n        n2: {}\n        o1: {}\n"
    root = inventory(tmp_path, {"group_vars/demo.yml": "%s: true\n" % JMX,
                                "group_vars/zz_shared.yml": "%s: false\n" % JMX}, hosts=hosts)
    result = run(root, [JMX_SPLIT])
    assert result["files"] == [] and result["left"][0][0] == JMX and "for n2" in result["left"][0][1]


def test_a_secret_a_template_a_tie_a_version_a_machine_s_size_left_by_hand(tmp_path):
    root = inventory(tmp_path, {
        "group_vars/demo/main.yml": "cassandra_log_dir: \"/srv/{{ inventory_hostname }}\"\n",
        "host_vars/n3.yml": "cassandra_log_dir: /srv/zorglub\n"})
    items = [item("cassandra_log_dir", [("/srv/n1", ["n1", "n2"]), ("/srv/zorglub", ["n3"])]),
             item(READS, [("64", ["n1"]), ("128", ["n2"])], tie=True),
             item("cassandra_version", [("50x", ["n1", "n2"]), ("41x", ["n3"])], kind="version"),
             item("cassandra_heap_size", [("8G", ["n1", "n2"]), ("4G", ["n3"])]),
             item("cassandra_server_keystore_password", [("****", ["n1", "n2"]), ("**** (value 2)", ["n3"])],
                  kind="keystore"),
             item("cassandra_linux_sysctl", [("10", ["n1", "n2"]), ("1", ["n3"])], kind="os",
                  name="cassandra_linux_sysctl.vm.swappiness")]
    result = run(root, items)
    assert result["files"] == [] and result["refused"] == []
    assert dict(result["left"]) == {
        "cassandra_log_dir": "a template ({{ }}): its text is not its value on another node",
        READS: "a tie: as many nodes on each value",
        "cassandra_version": "an upgrade, never down: the upgrade playbook",
        "cassandra_heap_size": fix.HARDWARE_WHY,
        "cassandra_server_keystore_password": "a keystore that must match the file on each node",
        "cassandra_linux_sysctl.vm.swappiness": "a key of the dict cassandra_linux_sysctl: the whole dict by hand"}


def test_a_vaulted_file_is_never_edited(tmp_path):
    from ansible.parsing.vault import VaultLib, VaultSecret
    secret = VaultSecret(b"zorglub")
    text = VaultLib([("default", secret)]).encrypt("%s: false\n" % JMX, secret).decode()
    root = inventory(tmp_path, {"group_vars/demo.yml": "%s: true\n" % JMX, "host_vars/n2/vault.yml": text})
    loader = DataLoader()
    loader.set_vault_secrets([("default", secret)])
    look = LookupModule(loader=loader)
    result = look.run([[JMX_SPLIT]], {"ansible_inventory_sources": [str(root / "hosts.yml")]}, cluster="demo")[0]
    assert result["files"] == [] and result["left"] == [(JMX, "set in a vaulted file: host_vars/n2/vault.yml")]


def test_comments_and_other_lines_kept_a_yaml_value_as_yaml(tmp_path):
    root = inventory(tmp_path, {
        "group_vars/demo/main.yml": "---\n# the cluster\ncassandra_seeds:\n  - n1\n...\n",
        "host_vars/n1.yml": "cassandra_log_pattern: \"%m %n\"\n", "host_vars/n2.yml": "cassandra_log_pattern: \"%m %n\"\n",
        "host_vars/n3.yml": "# n3's\ncassandra_log_pattern: \"%msg\"  # by hand\nzorglub: 1\n"})
    result = run(root, [item("cassandra_log_pattern", [("%m %n", ["n1", "n2"]), ("%msg", ["n3"])], kind="logback")])
    assert after(result, "group_vars/demo/main.yml") == \
        "---\n# the cluster\ncassandra_seeds:\n  - n1\ncassandra_log_pattern: '%m %n'\n...\n"
    assert after(result, "host_vars/n3.yml") == "# n3's\nzorglub: 1\n"
    assert yaml.safe_load(after(result, "group_vars/demo/main.yml"))["cassandra_log_pattern"] == "%m %n"


def test_an_inventory_of_two_dirs_is_refused(tmp_path):
    root = inventory(tmp_path, {})
    other = tmp_path / "more"
    write(other, {"hosts.yml": "all:\n  hosts:\n    x1: {}\n"})
    result = run(root, [JMX_SPLIT], sources=[str(root / "hosts.yml"), str(other / "hosts.yml")])
    assert result["refused"] == ["the inventory: 2 inventory dirs: drift_fix edits one"] and result["files"] == []
    # (a host list: no file)
    assert run(root, [JMX_SPLIT], sources=["n1,n2"])["refused"] == ["the inventory: n1,n2: no file (a host list?)"]


def test_nothing_to_align_reads_no_inventory(tmp_path):
    assert run(tmp_path, [item(READS, [("1", ["n1"]), ("2", ["n2"])], tie=True)], sources=["n1,"]) == {
        "files": [], "aligned": [], "left": [(READS, "a tie: as many nodes on each value")], "refused": [], "dir": ""}


@pytest.mark.parametrize("a, b, alike", [
    (True, 1, False), ("8", 8, False), (8, 8.0, True), ({"a": [1]}, {"a": [1]}, True), (None, fix.ABSENT, False),
    (fix.ABSENT, fix.ABSENT, True), (("!unsafe", "x"), "x", False)])
def test_same_values_by_type(a, b, alike):
    assert fix.same(a, b) is alike


def test_any_other_change_refuses_the_whole_fix():
    before = {"n1": {READS: 64, "x": 1, "omit": "a"}, "o1": {"x": 1}}
    after_ = {"n1": {READS: 64, "omit": "b"}, "o1": {"x": 2}}
    assert fix.changes(before, after_, {READS: 64}, ["n1"]) == [("n1", "x", "would change too"),
                                                               ("o1", "x", "would change too")]


def test_an_edit_that_would_change_more_than_its_variable_is_refused(tmp_path):
    (tmp_path / "a.yml").write_text("x: &a 1\ny: *a\n")
    assert fix.apply([{"path": "a.yml", "key": "x", "remove": True}], str(tmp_path)) == (
        [], ["a.yml: a line edit of x would change more than it (flow style, anchors...)"])
    (tmp_path / "b.yml").write_text("{x: 1, y: 2}\n")
    assert fix.apply([{"path": "b.yml", "key": "x", "remove": True}], str(tmp_path))[1] == [
        "b.yml: x is not a top-level line of it"]


def test_a_link_is_never_written(tmp_path):
    (tmp_path / "real.yml").write_text("x: 1\n")
    os.symlink(str(tmp_path / "real.yml"), str(tmp_path / "link.yml"))
    refused = fix.apply([{"path": "link.yml", "key": "x", "remove": True}], str(tmp_path))[1]
    assert refused == ["link.yml: a symbolic link (to %s): edit that file by hand" % (tmp_path / "real.yml")]

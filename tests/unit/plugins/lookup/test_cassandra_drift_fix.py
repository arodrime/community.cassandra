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
from ansible_collections.community.cassandra.plugins.plugin_utils import cassandra_import_files as import_files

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
    (root / "group_vars").mkdir(exist_ok=True)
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
    assert result["aligned"] == [{"name": JMX, "key": JMX}]
    # (nothing written by the lookup: the playbook writes)
    assert (root / "host_vars/n2/main.yml").read_text() == "%s: false\n%s: 64\n" % (JMX, READS)


def test_the_value_written_at_the_cluster_s_level_when_no_file_has_it(tmp_path):
    # (the majority's value in each of its host_vars: one line at the cluster's level, the host_vars emptied)
    root = inventory(tmp_path, dict(("host_vars/%s.yml" % n, "%s: %s\n" % (READS, v))
                                    for n, v in (("n1", 64), ("n2", 64), ("n3", 128))))
    result = run(root, [item(READS, [("64", ["n1", "n2"]), ("128", ["n3"])])])
    assert result["refused"] == []
    # (no group_vars/demo/ dir: a group_vars/demo.yml, no new dir)
    assert after(result, "group_vars/demo.yml") == "%s: 64\n" % READS
    new = [f for f in result["files"] if f["new"]]
    assert [f["path"] for f in new] == ["group_vars/demo.yml"] and new[0]["first"]
    assert all(after(result, "host_vars/%s.yml" % n) == "" for n in ("n1", "n2", "n3"))


@pytest.mark.parametrize("value", ["%-5level [%thread] %date{ISO8601} %F:%L - %msg%n, a pattern longer than eighty columns",
                                   "%d caf\u00e9 %msg%n"])
def test_a_value_written_in_the_import_s_style(tmp_path, value):
    # (rc4 integration audit B1: as import_cluster's dumper writes it, a long value on one line, non-ASCII as is: the
    # next import finds the same bytes)
    pattern = "cassandra_log_pattern"
    root = inventory(tmp_path, dict(("host_vars/%s.yml" % n, yaml.dump({pattern: v}, allow_unicode=True, width=1 << 16))
                                    for n, v in (("n1", value), ("n2", value), ("n3", "%msg%n"))))
    result = run(root, [item(pattern, [("x", ["n1", "n2"]), ("y", ["n3"])], kind="logback")])
    assert result["refused"] == []
    assert after(result, "group_vars/demo.yml") == import_files.to_yaml({pattern: value}) == "%s: '%s'\n" % (pattern, value)


def test_most_nodes_on_the_default_the_others_lose_their_value(tmp_path):
    root = inventory(tmp_path, {"group_vars/demo_dc2.yml": "%s: 128\n" % READS},
                     hosts=HOSTS.replace("    other:", "        n9: {}\n    other:").replace(
                         "        n3: {}\n",
                         "        n3: {}\n      children:\n        demo_dc2:\n          hosts:\n            n3: {}\n"))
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
    assert result["left"] == [(READS, "Ansible would still give n3 another value: set where drift_fix edits nothing")]
    assert [f["path"] for f in result["files"]] == ["host_vars/n2.yml"]


def test_a_group_other_clusters_read_is_never_written(tmp_path):
    # (shared: n2 and o1; its value beats the cluster's by name order: Ansible says n2 keeps it, left by hand)
    hosts = HOSTS + "    zz_shared:\n      hosts:\n        n2: {}\n        o1: {}\n"
    root = inventory(tmp_path, {"group_vars/demo.yml": "%s: true\n" % JMX,
                                "group_vars/zz_shared.yml": "%s: false\n" % JMX}, hosts=hosts)
    result = run(root, [JMX_SPLIT])
    assert result["files"] == [] and result["left"] == [
        (JMX, "Ansible would still give n2 another value: set where drift_fix edits nothing")]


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
    assert result["stop"] == "layout"
    # (a host list: no file)
    assert run(root, [JMX_SPLIT], sources=["n1,n2"])["refused"] == ["the inventory: n1,n2: no such file or dir"]


def test_nothing_to_align_reads_no_inventory(tmp_path):
    result = run(tmp_path, [item(READS, [("1", ["n1"]), ("2", ["n2"])], tie=True)], sources=["n1,"])
    assert dict((k, result[k]) for k in ("files", "aligned", "left", "refused", "stop", "dir", "git")) == {
        "files": [], "aligned": [], "left": [(READS, "a tie: as many nodes on each value")], "refused": [], "stop": "",
        "dir": "", "git": None}


@pytest.mark.parametrize("a, b, alike", [
    (True, 1, False), ("8", 8, False), (8, 8.0, True), ({"a": [1]}, {"a": [1]}, True), (None, fix.ABSENT, False),
    (fix.ABSENT, fix.ABSENT, True), (("!unsafe", "x"), "x", False)])
def test_same_values_by_type(a, b, alike):
    assert fix.same(a, b) is alike


def test_any_other_change_refuses_the_whole_fix():
    before = {"n1": {READS: 64, "x": 1, "omit": "a"}, "o1": {"x": 1}}
    after_ = {"n1": {READS: 64, "omit": "b"}, "o1": {"x": 2}}
    assert fix.changes(before, after_, {READS: 64}, ["n1"]) == [
        ("n1", "x", "would change too"), ("o1", "x", "would change too")]


def test_an_edit_that_would_change_more_than_its_variable_is_refused(tmp_path):
    (tmp_path / "a.yml").write_text("x: &a 1\ny: *a\n")
    assert fix.apply([{"path": "a.yml", "key": "x", "remove": True}], str(tmp_path)) == (
        [], ["a.yml: read back after a line edit of x, it differs beyond x: edit it by hand"])
    (tmp_path / "b.yml").write_text("{x: 1, y: 2}\n")
    assert fix.apply([{"path": "b.yml", "key": "x", "remove": True}], str(tmp_path))[1] == [
        "b.yml: x is not a top-level line of it"]


def test_a_link_is_never_written(tmp_path):
    (tmp_path / "real.yml").write_text("x: 1\n")
    os.symlink(str(tmp_path / "real.yml"), str(tmp_path / "link.yml"))
    refused = fix.apply([{"path": "link.yml", "key": "x", "remove": True}], str(tmp_path))[1]
    assert refused == ["link.yml: a symbolic link (to %s): edit that file by hand" % (tmp_path / "real.yml")]


def test_an_imported_inventory_edited_as_the_next_import_writes_it(tmp_path):
    # (rig e2e: a re-import after drift_fix and apply_config moved the values into their block and removed the
    # host_vars left with comments only: the import's --check must say nothing changes)
    from ansible_collections.community.cassandra.plugins.plugin_utils.cassandra_import_files import (
        GENERATED, _vars_yaml)
    pattern = "%-5level [%thread] %date{ISO8601} %F:%L - %msg%n"
    cluster = {"cassandra_cluster_name": "Demo", "cassandra_heap_size": "512M", "cassandra_log_console": True,
               "cassandra_dsbulk_version": "1.11.2"}
    head = GENERATED % "demo" + "\n"
    own = {JMX: True, "cassandra_log_pattern": pattern}
    root = inventory(tmp_path, dict(
        [("group_vars/demo/main.yml", head + _vars_yaml(cluster))] +
        [("host_vars/%s/main.yml" % n, head + _vars_yaml(own)) for n in ("n1", "n3")]))
    result = run(root, [item(JMX, [("true", ["n1", "n3"]), ("false (default)", ["n2"])], kind="logback"),
                        item("cassandra_log_pattern", [("p1", ["n1", "n3"]), ("p2 (default)", ["n2"])],
                             kind="logback")])
    assert result["refused"] == [] and result["left"] == []
    # (what the import would write for the cluster now: byte for byte)
    assert after(result, "group_vars/demo/main.yml") == head + _vars_yaml(dict(cluster, **own))
    gone = [f for f in result["files"] if f["gone"]]
    assert sorted(f["path"] for f in gone) == ["host_vars/n1/main.yml", "host_vars/n3/main.yml"]
    # (no Logging block yet: a new one where the import puts it, between two others)
    del cluster["cassandra_log_console"]
    root = inventory(tmp_path / "noblock", dict(
        [("group_vars/demo/main.yml", head + _vars_yaml(cluster))] +
        [("host_vars/%s/main.yml" % n, head + _vars_yaml(own)) for n in ("n1", "n3")]))
    result = run(root, [item(JMX, [("true", ["n1", "n3"]), ("false (default)", ["n2"])], kind="logback")])
    assert after(result, "group_vars/demo/main.yml") == head + _vars_yaml(dict(cluster, **{JMX: True}))
    # (a file of your own, left with no variable: kept)
    root = inventory(tmp_path / "own", {"group_vars/demo.yml": "%s: true\n" % JMX, "host_vars/n2.yml": "%s: false\n" % JMX})
    assert [f["gone"] for f in run(root, [JMX_SPLIT])["files"]] == [False]


def test_the_value_most_nodes_have_written_two_ways_or_a_secret_is_left(tmp_path):
    # (audit r1 A5: guards no test killed)
    root = inventory(tmp_path, {"host_vars/n1.yml": "%s: 64\n" % READS, "host_vars/n2.yml": "%s: '64'\n" % READS,
                                "host_vars/n3.yml": "%s: 128\n" % READS,
                                "group_vars/demo.yml": "cassandra_ldap_admin_password: zorglub-a\n",
                                "host_vars/n3/z.yml": "cassandra_ldap_admin_password: zorglub-b\n"})
    result = run(root, [item(READS, [("64", ["n1", "n2"]), ("128", ["n3"])]),
                        item("cassandra_ldap_admin_password", [("zorglub-a", ["n1", "n2"]), ("zorglub-b", ["n3"])])])
    assert dict(result["left"]) == {READS: "the nodes with the value most have write it differently",
                                    "cassandra_ldap_admin_password": "a secret"}
    assert fix.left_why(item("cassandra_x", [("****", ["n1", "n2"]), ("**** (value 2)", ["n3"])])) == "a secret"


def test_the_cluster_s_value_never_goes_in_a_secrets_file(tmp_path):
    assert fix.cluster_file(["group_vars/demo/secrets.yml"], ["group_vars/demo/main.yml", "group_vars/demo/secrets.yml"],
                            "demo") == "group_vars/demo/main.yml"
    assert fix.cluster_file([], ["group_vars/demo/vault.yml"], "demo") == "group_vars/demo/main.yml"
    # (a cluster named so that its group_vars/<cluster>.yml is a secrets' name: a new dir would hide that file)
    assert fix.cluster_file([], ["group_vars/vault_demo.yml"], "vault_demo") is None


def test_a_file_that_sets_it_twice_or_cannot_be_read_is_refused(tmp_path):
    (tmp_path / "a.yml").write_text("x: 1\ny: 2\nx: 3\n")
    assert fix.apply([{"path": "a.yml", "key": "x", "remove": True}], str(tmp_path))[1] == ["a.yml: x is there 2 times"]
    (tmp_path / "b.yml").write_bytes(u"x: caf\u00e9\n".encode("latin-1"))
    refused = fix.apply([{"path": "b.yml", "key": "x", "value": 1}], str(tmp_path))[1]
    assert len(refused) == 1 and refused[0].startswith("b.yml: cannot be read as UTF-8 text"), refused


def test_a_node_s_own_switches_are_left(tmp_path):
    # (audit r1 B1: a node left out of the OS tuning or with another time source on purpose)
    for key, kind in (("cassandra_linux_manage", "os"), ("cassandra_linux_tuned_manage", "os"),
                      ("cassandra_linux_timesync", "timesync")):
        assert fix.left_why(item(key, [("true", ["n1", "n2"]), ("false", ["n3"])], kind=kind)) == \
            "a switch of the node's own (whether Ansible manages it there)"
    assert fix.left_why(item("cassandra_num_tokens", [("16", ["n1", "n2"]), ("8", ["n3"])])) == "per node by nature"
    # (audit r2 B2: one way, a step at a time: apply_config refuses a step back)
    assert fix.left_why(item("cassandra_storage_compatibility_mode", [("NONE", ["n1", "n2"]), ("UPGRADING", ["n3"])])) \
        == "a one-way mode, a step at a time: the storage_mode procedure"


def test_a_dangling_link_in_the_dir_is_left_out_of_the_copy(tmp_path):
    root = inventory(tmp_path, {"group_vars/demo.yml": "%s: true\n" % JMX, "host_vars/n2.yml": "%s: false\n" % JMX})
    os.symlink(str(tmp_path / "nowhere"), str(root / "junk"))
    result = run(root, [JMX_SPLIT])
    assert result["refused"] == [] and [f["path"] for f in result["files"]] == ["host_vars/n2.yml"]


def test_a_file_whose_dir_cannot_be_written_is_refused(tmp_path):
    # (audit r1 adversarial A3: the file writable, its dir not: the write (a new file, then renamed) fails half way)
    (tmp_path / "d").mkdir()
    (tmp_path / "d" / "a.yml").write_text("x: 1\n")
    (tmp_path / "d").chmod(0o555)
    try:
        assert fix.apply([{"path": "d/a.yml", "key": "x", "remove": True}], str(tmp_path))[1] == [
            "d/a.yml: its dir is not writable by this user"]
    finally:
        (tmp_path / "d").chmod(0o755)
    (tmp_path / "c.yml").write_bytes(b"x: 1\r\ny: 2\r\n")
    assert fix.apply([{"path": "c.yml", "key": "x", "remove": True}], str(tmp_path))[1] == [
        "c.yml: a byte order mark (BOM) or CRLF line ends: save it without, with LF ends"]


def test_the_terms_as_a_run_gives_them_ansible_s_own_text(tmp_path):
    # (rig e2e: a run's terms are Ansible's unsafe text: "cannot represent an object" from YAML's dumper)
    from ansible.utils.unsafe_proxy import wrap_var
    root = inventory(tmp_path, dict(("host_vars/%s.yml" % n, "%s: %s\n" % (READS, v))
                                    for n, v in (("n1", 64), ("n2", 64), ("n3", 128))))
    result = run(root, wrap_var([item(READS, [("64", ["n1", "n2"]), ("128", ["n3"])])]))
    assert result["refused"] == [] and after(result, "group_vars/demo.yml") == "%s: 64\n" % READS


def test_a_link_to_an_edited_file_is_refused(tmp_path):
    # (audit r2 A1: an absolute link to a file drift_fix edits: the copy's link reads the file as it was)
    root = inventory(tmp_path, {"group_vars/demo.yml": "%s: true\n" % JMX, "host_vars/n2.yml": "%s: false\n" % JMX})
    os.symlink(str(root / "host_vars" / "n2.yml"), str(root / "host_vars" / "o1.yml"))
    result = run(root, [JMX_SPLIT])
    assert result["files"] == [] and result["stop"] == "file"
    assert result["refused"] == ["host_vars/o1.yml: a link to host_vars/n2.yml, which drift_fix would edit: edit them"
                                 " by hand"]


def test_a_block_left_with_no_variable_goes_as_the_import_writes_it(tmp_path):
    # (audit r2 B3: the block's title and its blank line out too)
    from ansible_collections.community.cassandra.plugins.plugin_utils.cassandra_import_files import (
        GENERATED, _vars_yaml)
    head = GENERATED % "demo" + "\n"
    full = {"cassandra_heap_size": "512M", JMX: True, "cassandra_dsbulk_version": "1.11.2"}
    for key in full:
        rest = dict((k, v) for k, v in full.items() if k != key)
        assert fix.edited(head + _vars_yaml(full), key, fix.ABSENT) == head + _vars_yaml(rest), key


def test_a_relative_link_out_of_the_dir_reads_the_same_in_the_copy(tmp_path):
    # (audit r2 adversarial B2: dangling in the copy, a false "would change too")
    (tmp_path / "shared").mkdir()
    (tmp_path / "shared" / "n1.yml").write_text("zorglub_own: 7\n")
    root = inventory(tmp_path, {"group_vars/demo.yml": "%s: true\nzorglub_own: 5\n" % JMX,
                                "host_vars/n2.yml": "%s: false\n" % JMX})
    os.symlink("../../shared/n1.yml", str(root / "host_vars" / "n1.yml"))
    result = run(root, [JMX_SPLIT])
    assert result["refused"] == [] and [f["path"] for f in result["files"]] == ["host_vars/n2.yml"], result


def test_a_dir_too_large_to_copy_is_refused(tmp_path, monkeypatch):
    from ansible_collections.community.cassandra.plugins.lookup import cassandra_drift_fix as lookup
    root = inventory(tmp_path, {"group_vars/demo.yml": "%s: true\n" % JMX, "host_vars/n2.yml": "%s: false\n" % JMX})
    monkeypatch.setattr(lookup, "COPY_MOST", 2)
    result = run(root, [JMX_SPLIT])
    assert result["stop"] == "size" and result["refused"][0].endswith(
        ": drift_fix copies it to check its edits, 2 files and 64.0 MiB at most"), result["refused"]


def test_an_error_of_its_own_ends_in_its_stop(tmp_path, monkeypatch):
    # (audit r4 A2: the playbook reads differ and info of every result)
    look = LookupModule(loader=DataLoader())
    monkeypatch.setattr(look, "_run", lambda *a, **k: 1 / 0)
    result = look.run([[JMX_SPLIT]], {}, cluster="demo")[0]
    assert result["stop"] == "error" and result["differ"] == [] and result["info"] == [] and result["git"] is None
    assert result["refused"] == ["drift_fix could not work out the fix: division by zero"]


def test_a_new_file_s_missing_dir_and_a_link_to_a_dir_are_refused(tmp_path):
    # (audit r4 B2: guards no test killed)
    assert fix.apply([{"path": "group_vars/demo/main.yml", "key": "x", "value": 1}], str(tmp_path))[1] == [
        "group_vars/demo/main.yml: a new file, its dir group_vars/demo/ is not there: make it (mkdir -p), then run"
        " drift_fix again"]
    root = inventory(tmp_path / "l", {"group_vars/demo.yml": "%s: true\n" % JMX, "host_vars/n2/main.yml": "%s: false\n" % JMX})
    os.symlink(str(root / "host_vars" / "n2"), str(root / "host_vars" / "o1"))
    assert run(root, [JMX_SPLIT])["refused"] == [
        "host_vars/o1: a link to host_vars/n2/main.yml, which drift_fix would edit: edit them by hand"]


ANOTHER = "%s is not in the run's inventory: drift_fix checks the run's alone, and another inventory would read" \
          " the same group_vars and host_vars (-i the whole dir, move it out, or edit by hand)"


def test_another_inventory_in_the_dir_stops_it(tmp_path):
    # (audit r1 A1, r3 A2, r4 B2: another inventory there reads the same group_vars, its hosts unchecked: whatever
    # its name, hidden or of an extension Ansible's read of a dir leaves out, YAML or INI, a group at its top)
    for name, text in (("staging.yml", "all:\n  children:\n    dc1:\n      hosts:\n        s1: {}\n"),
                       ("other.txt", "[demo]\nzz ansible_host=192.0.2.99\n"), ("old.bak", "[demo]\nzz\n"),
                       (".staging.yml", "demo:\n  hosts:\n    zz4: {}\n"), ("sub/x.ini", "[demo]\nzz\n"),
                       ("gen.yml", "plugin: ansible.builtin.generator\nlayers: {n: [a]}\n"),
                       # (audit r7 A1: whatever its form: an INI section with a comment, groups and a scalar, TOML,
                       # a host list, a vault password file: any file but the known ones)
                       ("legacy.ini", "[legacy]  # the old ring\nn1\n"), ("mixed.yml", "demo: {hosts: {n2: {}}}\nzz: 1\n"),
                       ("x.toml", "demo.hosts.n2 = {}\n"), ("adhoc", "n1 ansible_host=192.0.2.11\n"),
                       ("vault_password", "zorglub\n")):
        root = inventory(tmp_path / name.replace("/", "_"), {"group_vars/demo.yml": "%s: true\n" % JMX,
                                                             "host_vars/n2.yml": "%s: false\n" % JMX, name: text})
        result = run(root, [JMX_SPLIT])
        assert result["stop"] == "content" and result["refused"] == [ANOTHER % name] and not result["files"], name
    # (audit r5 B2: the files known to be no inventory: a .gitignore, a README, ansible.cfg, requirements.yml, a
    # linter's config)
    root = inventory(tmp_path / "ok", {"group_vars/demo.yml": "%s: true\n" % JMX, "host_vars/n2.yml": "%s: false\n" % JMX,
                                       ".gitignore": "*.retry\n", "README.md": "# Inventory\n\nCluster: demo\n",
                                       "ansible.cfg": "[defaults]\nx = 1\n",
                                       "requirements.yml": "collections:\n  - name: zorglub.x\n",
                                       ".yamllint": "extends: default\n", ".yamllint.yml": "extends: default\n",
                                       ".ansible-lint.yml": "profile: min\n", ".DS_Store": "x"})
    assert run(root, [JMX_SPLIT])["refused"] == []
    # (rc4 integration: the progress file of an apply_config stopped at its safe pause, in the inventory's dir)
    root = inventory(tmp_path / "stopped", {"group_vars/demo.yml": "%s: true\n" % JMX, "host_vars/n2.yml": "%s: false\n" % JMX,
                                            ".cassandra_progress/demo-apply_config": "n1\n"})
    assert run(root, [JMX_SPLIT])["refused"] == []


def test_a_file_the_run_reads_and_ansible_would_run_or_query_again_stops_it(tmp_path):
    # (audit r2 A3, r3 A1, r4 A3: -i the dir: Ansible's read runs its scripts, queries its plugins' sources)
    root = inventory(tmp_path / "a", {"group_vars/demo.yml": "%s: true\n" % JMX, "host_vars/n2.yml": "%s: false\n" % JMX,
                                      "scripts/backup.sh": "#!/bin/sh\necho {}\n"})
    (root / "scripts" / "backup.sh").chmod(0o755)
    # (audit r5 A1: a script next to the hosts file may be another inventory: its hosts unchecked)
    assert run(root, [JMX_SPLIT])["refused"] == [ANOTHER % "scripts/backup.sh"]
    result = run(root, [JMX_SPLIT], sources=[str(root)])
    assert result["stop"] == "content" and result["refused"] == [
        "scripts/backup.sh is executable: checking the edits, Ansible would run it again (an inventory script: chmod"
        " -x it, or edit by hand)"]
    root = inventory(tmp_path / "b", {"cloud.yml": "plugin: zorglub.cloud.hosts\n"})
    assert run(root, [JMX_SPLIT], sources=[str(root)])["refused"] == [
        "cloud.yml is an inventory plugin's config, or vaulted: checking the edits, Ansible would query its source"
        " again (edit by hand)"]
    # (a dir linked into the inventory dir: its files read too)
    (tmp_path / "outside").mkdir()
    (tmp_path / "outside" / "inv.ini").write_text("[demo]\nzz\n")
    root = inventory(tmp_path / "c", {"group_vars/demo.yml": "%s: true\n" % JMX})
    os.symlink(str(tmp_path / "outside"), str(root / "extra"))
    assert run(root, [JMX_SPLIT])["refused"] == [ANOTHER % "extra/inv.ini"]


def test_an_error_quoting_a_secret_is_masked_and_cut_to_its_line(tmp_path):
    # (audit r2 adversarial A2: Ansible's YAML errors quote the line they stop at)
    root = inventory(tmp_path, {"group_vars/demo.yml": "%s: true\n" % JMX,
                                "host_vars/n2.yml": "my_password: zorglub-leak\nfoo: [1\n"})
    result = run(root, [JMX_SPLIT])
    assert result["stop"] == "read" and result["files"] == []
    assert len(result["refused"]) == 1 and "zorglub-leak" not in result["refused"][0], result["refused"]


def test_two_clusters_in_the_dir_read_whole(tmp_path):
    # (audit r6 B1: -i the dir, two clusters: Ansible's groups lists in another order from a read to the next)
    hosts = HOSTS.replace("    other:\n      hosts:\n        o1: {}\n", "")
    root = inventory(tmp_path, {"group_vars/demo.yml": "%s: true\n" % JMX, "host_vars/n2.yml": "%s: false\n" % JMX,
                                "zother.yml": "all:\n  children:\n    other:\n      hosts:\n        o1: {}\n"},
                     hosts=hosts)
    for dummy in range(4):
        result = run(root, [JMX_SPLIT], sources=[str(root)])
        assert result["refused"] == [] and [f["path"] for f in result["files"]] == ["host_vars/n2.yml"], result

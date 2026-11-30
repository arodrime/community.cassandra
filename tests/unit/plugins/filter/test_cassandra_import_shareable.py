from __future__ import (absolute_import, division, print_function)
__metaclass__ = type

# The copy of an import's report to share (import_report_shareable): no node name, cluster, address, domain
# or path of the site left in it, secrets masked; the sections, hand edits, versions and the import's notes kept;
# the key (n1 = the real name) apart.

import os
import re
import subprocess
import sys

import pytest

from ansible_collections.community.cassandra.plugins.filter.cassandra_import import cassandra_inventory_layout
from ansible_collections.community.cassandra.plugins.filter.cassandra_import_report import cassandra_import_report
from ansible_collections.community.cassandra.plugins.filter.cassandra_import_shareable import (
    _aligned, _line, _key, cassandra_import_shareable)
from ansible_collections.community.cassandra.tests.unit.plugins.filter import test_cassandra_import_large as large

DOMAIN = "corp.example.org"


def site_node(i, dc):
    """A node named after its site: its FQDN, its address, its DC and rack, a path and a URL of the site."""
    name = "db-%s-%02d.%s" % (dc, i, DOMAIN)
    return {"name": name, "address": "172.20.%d.%d" % (len(dc), i), "ansible_host": "172.20.%d.%d" % (len(dc), i),
            "hostname": "db-%s-%02d" % (dc, i), "dc": dc, "rack": "rack-%s" % ("north" if i % 2 else "south"),
            "read": True, "normalized": [], "notes": [],
            "versions": {"cassandra": "5.0.9", "java": "17.0.12", "os": "Debian 12"},
            "hand_edits": ["cassandra.yaml, line 30:", "  - hints_directory: /var/lib/cassandra/hints",
                           "  + hints_directory: /srv/sitedata-%s/hints" % dc,
                           "logback.xml, line 40:", '  + <logger name="org.example.billing.Ledger" level="DEBUG"/>'],
            "jvm_warnings": ["-Djava.rmi.server.hostname=%s (cassandra_jvm_extra_options, from jvm-server.options,"
                             " Java 17): reached at fd00::%d. Check it." % (name, i)],
            "vars": {"cassandra_version": "50x", "cassandra_num_tokens": 16,
                     "cassandra_seeds": ["db-paris-01.%s" % DOMAIN, "db-lyon-01.%s" % DOMAIN],
                     "cassandra_jmx_password": "s3cret-%s" % dc,
                     "cassandra_install_url": "https://repo.%s/cassandra/debian" % DOMAIN,
                     "cassandra_data_file_directories": ["/srv/sitedata-%s/data" % dc],
                     "cassandra_listen_address": "172.20.%d.%d" % (len(dc), i)}}


def site_report():
    nodes = [site_node(i, dc) for dc in ("paris", "lyon") for i in range(1, 4)]
    layout = cassandra_inventory_layout(nodes, "Orders Prod")
    args = (layout, ["/home/ops/sites/inventories/orders_prod.yml", "/home/ops/sites/inventories"],
            "/home/ops/sites/reports/orders_prod/report.txt", {}, True)
    # (as the playbook: report.txt, then report.details.txt, in one copy)
    lines = cassandra_import_report(*args, cwd="/home/ops/sites", in_git=True, width=160) + [""] + \
        cassandra_import_report(*args, cwd="/home/ops/sites", in_git=True, width=160, details=True)
    return nodes, lines, cassandra_import_shareable(lines, layout)


def test_nothing_of_the_site_left():
    nodes, lines, shared = site_report()
    text = "\n".join(shared["text"])
    real = set()
    for n in nodes:
        real |= {n["name"], n["hostname"], n["address"], n["dc"], n["rack"]}
    real |= {DOMAIN, "Orders Prod", "orders_prod", "sitedata", "fd00::", "org.example.billing", "repo."}
    assert [r for r in real if r in "\n".join(lines)]  # (the report itself has them)
    assert [r for r in real if r in text] == []
    assert not re.search(r"\d+\.\d+\.\d+\.\d+", text)
    assert "s3cret" not in text and "(in secrets.yml)" in text  # (secrets masked)


def test_what_helps_kept():
    nodes, lines, shared = site_report()
    text = shared["text"]
    assert text[0].startswith("SHAREABLE COPY of an import_cluster report") and text[1] == ""
    # the sections, the hand edits with their lines, the versions, the import's own notes
    for title in ("WHAT TO DO NEXT", "FOR INFO", "DETAILS"):  # (each in its rule; report.txt, then the details)
        assert [line for line in text if line.startswith("==== %s =" % title)], title
    assert "  What the import read on each node" in text
    joined = "\n".join(text)
    assert "        + hints_directory: /path" in joined and "        - hints_directory: /var/lib/cassandra/hints" in joined
    assert "    Cassandra 5.0.9, Java 17.0.12, Debian 12   all (6 nodes)" in text
    assert "reached at" not in joined  # (a JVM option worth a look: drift's, no longer the import's)
    assert "IMPORT c1  6 nodes" in text[2]
    # the node lists by the DCs, renamed too
    assert "dc1 (3 nodes)" in joined or "dc2 (3 nodes)" in joined


def test_the_key_apart():
    nodes, lines, shared = site_report()
    key = "\n".join(shared["map"])
    assert "n1 = db-lyon-01.%s" % DOMAIN in key and "c1 = orders_prod" in key and "c1 = orders prod" in key.lower()
    assert "dc1 = lyon" in key and "c1_dc1_r1 = orders_prod_lyon_rack_north" in key
    assert not [line for line in shared["text"] if " = db-" in line]


def test_the_key_the_same_whatever_the_hash_seed():
    """The same import writes the same key: the forms of a name (Hostile Cluster, hostile-cluster...) were added in
    the order of a set, which Python's hash seed changes from one run to the next, so an import with nothing changed
    moved the copy and its key aside each time."""
    code = ("from ansible_collections.community.cassandra.tests.unit.plugins.filter import"
            " test_cassandra_import_shareable as t; print(repr(t.site_report()[2]['map']))")
    seen = set()
    for seed in ("1", "2", "3", "4"):
        env = dict(os.environ, PYTHONHASHSEED=seed, PYTHONPATH=os.pathsep.join(sys.path))
        seen.add(subprocess.run([sys.executable, "-c", code], env=env, check=True, capture_output=True,
                                text=True).stdout)
    assert len(seen) == 1


def test_columns_stay_aligned():
    nodes, lines, shared = site_report()
    row = [line for line in shared["text"] if line.strip().startswith("cassandra_num_tokens:")][0]
    real = [line for line in lines if line.strip().startswith("cassandra_num_tokens:")][0]
    assert row.index("16") == real.index("16")


def test_88_nodes_no_name_address_or_domain():
    report = large.big_report(width=160) + [""] + large.big_report(width=160, details=True)
    layout = cassandra_inventory_layout(large.fake_cluster(), "Big Cluster")
    text = "\n".join(cassandra_import_shareable(report, layout)["text"])
    assert not re.search(r"\bdb\d+|10\.100\.|example\.net|big_cluster|Big Cluster", text)
    assert '<logger name="org.example.l9" level="WARN"/>' in text  # (no domain: a logger name)


def test_the_rules_word_by_word():
    key = _key({"cluster_group": "c", "nodes": [{"name": "web1", "dc": "dc1", "rack": "r1"}], "hosts": {}})
    assert _line("cassandra.yaml, jvm17-server.options, jmxremote.password: kept", key) == \
        "cassandra.yaml, jvm17-server.options, jmxremote.password: kept"
    assert _line("org.apache.cassandra.db and com.example.app", key) == "org.apache.cassandra.db and domain1"
    assert _line("web1.lan.example and web1", key) == "n1.domain2 and n1"
    assert _line("/etc/cassandra/cassandra.yaml /var/lib/cassandra/data /opt/site/x", key) == \
        "/etc/cassandra/cassandra.yaml /var/lib/cassandra/data /path1"
    assert _line("version 5.0.9, ETA 13:33:20, 10.1.2.3, ::1, 2001:db8::5", key) == \
        "version 5.0.9, ETA 13:33:20, IP, IP, IP"
    assert _line("cassandra_extra_settings.audit_logging_options.audit_logs_dir, community.cassandra.topology", key) \
        == "cassandra_extra_settings.audit_logging_options.audit_logs_dir, community.cassandra.topology"


def layout_of(nodes, cluster="Orders Prod", group="orders_prod"):
    return {"cluster_group": group, "cluster_name": cluster, "nodes": nodes, "hosts": {}}


def test_a_secret_the_report_let_through_masked_again():
    # a second layer: every line of the copy masked as the output masks
    lines = ["    -Djavax.net.ssl.keyStorePassword=Planted1 (cassandra_jvm_extra_options)   all (2 nodes)",
             "      ldap_password: Planted2", "  nodetool -u admin -pw Planted3 status",
             "    cassandra_jmx_password:  (in secrets.yml)   all (2 nodes)",
             "    cassandra_config_file_permissions.jmxremote.password:  0400   all (2 nodes)"]
    text = cassandra_import_shareable(lines, layout_of([{"name": "a1"}]))["text"]
    joined = "\n".join(text)
    assert not re.search(r"Planted\d", joined)
    assert "(in secrets.yml)" in text[5] and "0400" in text[6]  # (the report's own marks, a mode: as they are)


def test_an_ipv4_mapped_address_masked_whole():
    key = _key(layout_of([{"name": "a1"}]))
    assert _line("reached at ::ffff:10.1.2.3 and fe80::1:2", key) == "reached at IP and IP"


def test_names_whatever_their_case_and_the_cluster_name_forms():
    key = _key(layout_of([{"name": "DB-Paris-01", "dc": "Paris", "rack": "North"}]))
    assert _line("db-paris-01, DB-PARIS-01, paris, NORTH", key) == "n1, n1, dc1, r1"
    assert _line("orders-prod, Orders Prod, ORDERS_PROD, ordersprod", key) == "c1, c1, c1, c1"


def test_nodes_named_by_their_address():
    key = _key(layout_of([{"name": "10.0.0.7", "hostname": "", "ansible_host": "10.0.0.7"},
                          {"name": "10.0.0.12"}]))
    assert _line("10.0.0.7 and 10.0.0.12 (seed 10.0.0.99)", key) == "n1 and n2 (seed IP)"
    assert "10" not in [real for real in key.order if key.get(real) and key.get(real).startswith("n") and
                        real == "10"]  # (never the first number of an address as a name)


def test_common_words_never_replaced():
    nodes = [{"name": "cassandra", "dc": "main", "rack": "a"}, {"name": "data", "dc": "main", "rack": "b"}]
    key = _key(layout_of(nodes))
    line = "the Cassandra servers, cassandra.yaml, data directory, rack a, dc main"
    assert _line(line, key) == line


def test_site_dcs_numbered_past_the_real_dc1():
    key = _key(layout_of([{"name": "x1", "dc": "dc1"}, {"name": "x2", "dc": "lyon"}]))
    assert _line("dc1 and lyon", key) == "dc1 and dc2"


def test_paths_dirs_and_your_own_groups():
    key = _key(layout_of([{"name": "a1"}]), ["../ops-sitea/inventories", "../ops-sitea/reports/orders_prod"])
    assert _line("/etc/cassandra-sitea/x.yaml /etc/cassandra/cassandra.yaml /var/log/sitea/gc.log", key) == \
        "/path1 /etc/cassandra/cassandra.yaml /path2"
    assert _line("/var/log/cassandra/system.log /usr/local/sitea/bin /usr/local/bin/cqlsh", key) == \
        "/var/log/cassandra/system.log /path3 /usr/local/bin/cqlsh"
    assert _line("written: ../ops-sitea/inventories/orders_prod.yml", key) == "written: ../dir1/inventories/c1.yml"
    assert _line("in group_vars/payments_team/x.yml, group_vars/all/s.yml, group_vars/c1_dc1", key) == \
        "in group_vars/group1/x.yml, group_vars/all/s.yml, group_vars/c1_dc1"


def test_buckets_and_user_names_masked():
    key = _key(layout_of([{"name": "a1"}]))
    assert _aligned("    cassandra_medusa_extra_settings.storage.bucket_name (Medusa): sitea-backups on all (2 nodes);"
                    " sitea-old on a1 (1 node)", key) == \
        "    cassandra_medusa_extra_settings.storage.bucket_name (Medusa): bucket1 on all (2 nodes); bucket2 on n1" \
        " (1 node)"
    assert _aligned("cassandra_jmx_username: opsadmin", key) == "cassandra_jmx_username: user1"
    assert _aligned("cassandra_config_user: root", key) == "cassandra_config_user: root"  # (a common word)


def test_a_cluster_or_node_named_by_a_common_word():
    # a cluster named cassandra: no crash; its groups still renamed, the word left in the text
    for name in ("cassandra", "data", "Main"):
        nodes = [site_node(i, "paris") for i in (1, 2)]
        layout = cassandra_inventory_layout(nodes, name)
        group = layout["cluster_group"]
        shared = cassandra_import_shareable(["IMPORT %s" % group, "group_vars/%s_paris/main.yml" % group], layout)
        assert shared["text"][3] == "group_vars/c1_dc1/main.yml" and "c1 = %s" % group in shared["map"]
    key = _key(layout_of([{"name": "cassandra"}, {"name": "db7"}]))
    assert _line("cassandra.yaml on cassandra and db7", key) == "cassandra.yaml on cassandra and n2"


def test_user_names_in_a_table_row():
    # the FOR INFO table: the setting's name and its value in two columns
    lines = ["    cassandra_jmx_username:          acmejmx   all (6 nodes)   (the user nodetool logs in as)",
             "    cassandra_medusa_cql_username:   acmecql   all (6 nodes)",
             "    cassandra_medusa_extra_settings.storage.prefix:  acmepfx   all (6 nodes)",
             "    a: cassandra_jmx_username: one1, cassandra_cql_username: two2"]
    text = "\n".join(cassandra_import_shareable(lines, layout_of([{"name": "a1"}]))["text"])
    for leak in ("acmejmx", "acmecql", "acmepfx", "one1", "two2"):
        assert leak not in text
    assert "storage.prefix:  prefix1" in text  # (the setting's name kept)


def test_names_inside_file_names_paths_and_compounds():
    key = _key(layout_of([{"name": "db-eu-west-1-01"}, {"name": "cass-pay-02.acme.io"}, {"name": "payments"},
                          {"name": "db1", "dc": "eu_west_1"}]))
    assert _line("/etc/cassandra/ssl/db-eu-west-1-01.jks /etc/cassandra/cass-pay-02.acme.io.pem", key) == \
        "/etc/cassandra/ssl/n3.jks /etc/cassandra/n1.pem"
    assert _line("cass-pay-02.keystore payments.yml /var/log/cassandra/db1-gc.log db1-old db1_backup", key) == \
        "n1.keystore n4.yml /var/log/cassandra/n2-gc.log n2-old n2_backup"
    assert _line("eu-west-1 and eu_west_1", key) == "dc1 and dc1"


def test_never_a_number_as_a_value_and_paths_after_a_mark():
    lines = ["    cassandra_medusa_extra_settings.storage.fqdn: 6 values, one per node, on all (6 nodes)",
             "    host_vars/<node>/main.yml and group_vars/c1*/x, 6 nodes, cassandra_medusa_bucket_name: 7"]
    text = cassandra_import_shareable(lines, layout_of([{"name": "a1"}]))["text"]
    assert text[2].endswith("6 values, one per node, on all (6 nodes)")
    assert text[3] == "    host_vars/<node>/main.yml and group_vars/c1*/x, 6 nodes, cassandra_medusa_bucket_name: 7"


def test_the_nits():
    key = _key(layout_of([{"name": "a1"}]))
    assert _line("ops@acme.io ip-10-2-3-4 /etc/cassandra/../acme/x", key) == "user1@domain1 IP /path1"
    assert _line("ip-10-2-3-4.ec2.internal", key) == "domain2" and "domain2 = ip-10-2-3-4.ec2.internal" in key.lines()
    # a value's key line names the real value, never what replaced it
    shared = cassandra_import_shareable(["    cassandra_medusa_extra_settings.storage.fqdn: old.acme.io on all"],
                                        layout_of([{"name": "a1"}]))
    assert "host1 = old.acme.io" in shared["map"]


def test_home_and_relative_paths_and_a_superuser_masked():
    # (main session's leak probe) paths from the home or the current dir, and a superuser's name
    lines = ["path ~/acmeops/inv and ./acme-ops/x and ../acme-ops/y and ~bob/ops",
             "    cassandra_superuser:   carol   all (6 nodes)"]
    text = "\n".join(cassandra_import_shareable(lines, layout_of([{"name": "a1"}]))["text"])
    for leak in ("acmeops", "acme-ops", "~bob", "carol"):
        assert leak not in text


def test_words_the_collection_never_writes_are_masked():
    # (owner, 2026-11-04) a keyspace, a site word in a file name, a user named in free text: words no rule knows,
    # masked because the collection's own files never use them; the report's words and the pseudonyms kept
    lines = ["keyspace zorbex_payments table zorbex_payments.qlinter",
             "keystore /etc/cassandra/zorbex.jks and zorbex2.keystore",
             "jmx user quibble on all (2 nodes), Cassandra 5.0.9, Java 17"]
    shared = cassandra_import_shareable(lines, layout_of([{"name": "a1"}]))
    text = "\n".join(shared["text"])
    for leak in ("zorbex", "qlinter", "quibble"):
        assert leak not in text
    for kept in ("keyspace", "table", "keystore", "/etc/cassandra/", "jmx user", "Cassandra 5.0.9", "Java 17", "(2 nodes)"):
        assert kept in text
    assert [line for line in shared["map"] if line.endswith("= zorbex")]


def test_kernel_settings_and_xml_tags_kept():
    # (owner's cluster, 2026-11-05) vm.swappiness read as a domain, </file> as a path: both left as they are
    lines = ["sysctl /etc/sysctl.d/99-x.conf: vm.swappiness = 0 (cassandra_linux: 1)",
             "tuned [sysctl]: vm.dirty_ratio=10, net.core.rmem_max=212992",
             "  +     <file>/var/log/cassandra/audit/audit.log</file>"]
    text = "\n".join(cassandra_import_shareable(lines, layout_of([{"name": "a1"}]))["text"][2:])  # (its head said)
    for kept in ("vm.swappiness = 0", "vm.dirty_ratio=10", "net.core.rmem_max", "</file>"):
        assert kept in text
    assert "domain1" not in text


def shared_text(lines, nodes):
    return "\n".join(cassandra_import_shareable(lines, layout_of(nodes))["text"][2:])  # (after its head)


def test_audit_2026_11_06_a_node_name_then_a_common_word_does_not_break_the_copy():
    # <node>.local, <node>.data: the copy was not written at all (a TypeError)
    text = shared_text(["  + rpc_address: cdb-qx9north-01.local", "  + seed: cdb-qx9north-01.data"],
                       [{"name": "cdb-qx9north-01"}])
    assert "n1.local" in text and "n1.data" in text and "qx9north" not in text


def test_audit_2026_11_06_addresses_inside_names():
    text = shared_text(["    cassandra_keystore_file: /etc/cassandra/ssl/10.77.8.1.keystore   n1",
                        "backup-172.16.5.4.tar.gz ip_10.77.8.1 node-10-77-8-1 /etc/cassandra/ssl/fd12:3456::3.jks",
                        "Java 17.0.21.0.9-2.1.el8.x86_64, Cassandra 5.0.9, at 13:33:20"], [{"name": "a1"}])
    assert not re.search(r"10\.77|172\.16|10-77|fd12|3456", text)
    assert "/etc/cassandra/ssl/IP.keystore" in text and "node-IP" in text
    for kept in ("17.0.21.0.9-2.1.el8.x86_64", "5.0.9", "13:33:20"):  # (versions and times are no addresses)
        assert kept in text


def test_audit_2026_11_06_a_path_as_an_xml_value_and_the_closing_tag():
    text = shared_text(["        + <file>/srv/qxstore/backup/system.log</file>",
                        "    in host_vars/<node>/main.yml of 9 nodes"], [{"name": "a1"}])
    assert "qxstore" not in text and "<file>/path1</file>" in text
    assert "host_vars/<node>/main.yml of 9 nodes" in text  # (<node> is no XML tag)


def test_audit_2026_11_06_kernel_settings_kept_hosts_named_like_them_masked():
    text = shared_text(["seed fs.qxstore.example.com and vm.qxlab.example.com",
                        "sysctl: vm.swappiness = 0, net.core.rmem_max=212992, fs.file-max: 100000"], [{"name": "a1"}])
    assert "qxstore" not in text and "qxlab" not in text and "example.com" not in text
    for kept in ("vm.swappiness = 0", "net.core.rmem_max=212992"):
        assert kept in text


def test_a_kernel_setting_after_sysctl_kept():
    # (a 5.0.9 cluster, 2026-11-17) no value after it: net.ipv4.route.flush was masked as a domain
    text = shared_text(["cassandra_linux: sysctl net.ipv4.route.flush (live): node not read, the roles would set 1"],
                       [{"name": "a1"}])
    assert "sysctl net.ipv4.route.flush (live)" in text and "domain1" not in text


def test_audit_2026_11_06_short_site_codes_where_the_site_names_things():
    text = shared_text([
        "sysctl /etc/sysctl.d/01-sysctl-iv2.conf: vm.swappiness = 0   limits /etc/security/limits.d/90-zq7.conf",
        "tuned: profile zq7-cass (tuned active); tuned (profile virtual-guest) sets readahead=>4096",
        "tuned /usr/lib/tuned/zq7/tuned.conf [disk], /etc/tuned/virtual-guest/tuned.conf",
        "device vgzq7-lv01 (dm-3) (/var/lib/cassandra/data, SSD): read_ahead_kb 4096",
        "disk nvme0n1 (zq7-data, SSD): read_ahead_kb 8192; disk sdb1 (under vg (dm-3), SSD)",
        "THP set by /etc/rc.d/rc.local (not executable)"], [{"name": "a1"}])
    for leak in ("iv2", "zq7", "lv01"):
        assert leak not in text, leak
    for kept in ("virtual-guest", "nvme0n1", "sdb1", "dm-3", "/etc/rc.d/rc.local", "/etc/sysctl.d/01-sysctl-word",
                 "/usr/lib/tuned/word"):
        assert kept in text, kept


def test_audit_2026_11_06_every_row_of_a_valued_setting_masked():
    # the value of a bucket, prefix, fqdn or user: masked in every row of a table, not only the one naming it
    nodes = [{"name": "a%d" % i, "vars": {"cassandra_medusa_prefix": "zp-north" if i < 3 else "zp-south",
                                          "cassandra_jmx_username": "opsadm" if i < 3 else "monitor",
                                          "cassandra_medusa_extra_settings": {"storage": {"bucket_name": "prod-bk"}}}}
             for i in range(1, 5)]
    text = shared_text(["    cassandra_medusa_prefix: zp-north   a1, a2 (2 nodes)",
                        "                             zp-south   a3, a4 (2 nodes)",
                        "    cassandra_jmx_username:  opsadm     a1, a2 (2 nodes)",
                        "                             monitor    a3, a4 (2 nodes)",
                        "    bucket prod-bk in the copy's free text"], nodes)
    for leak in ("zp-north", "zp-south", "opsadm", "monitor", "prod-bk"):
        assert leak not in text, leak


def test_audit_2026_11_06_a_host_of_the_sites_domain_masked_whole():
    text = shared_text(["  + seed: a1.qxbank.internal", "chrony: server ntp1.qxbank.internal iburst"],
                       [{"name": "a1"}])
    assert "ntp1" not in text and "qxbank" not in text


def test_a_secret_s_variable_set_empty_is_shown_empty():
    # (owner's report) Medusa with a password file: cassandra_medusa_nodetool_password '' (no secret, in main.yml),
    # shown as '' in the copy too, not as **** (which said a secret was there); a value there still masked
    lines = ["    cassandra_medusa_nodetool_password:   ''                 all (2 nodes)",
             "    cassandra_medusa_cql_password:        (in secrets.yml)   all (2 nodes)",
             "    cassandra.yaml: password: hunter2"]
    text = cassandra_import_shareable(lines, layout_of([{"name": "a1"}]))["text"][2:]
    assert text[:2] == lines[:2]
    assert "hunter2" not in text[2]


ZORGLUB = {"cluster_group": "zorglub_prod", "cluster_name": "Zorglub Prod",
           "nodes": [{"name": "zorglub-db1", "dc": "paris", "rack": "baie7", "hostname": "zorglub-db1.acme.example",
                      "vars": {"cassandra_medusa_bucket_name": "billing_prod", "cassandra_cql_username": "orders_admin"}},
                     {"name": "10.9.8.7", "dc": "paris", "rack": "baie7"}, {"name": "s1", "dc": "paris", "rack": "baie7"},
                     {"name": "ip-10-2-3-4.ec2.internal", "dc": "paris"}],
           "hosts": {"zorglub_prod": {"children": {"zorglub_prod_paris": {"hosts": {"zorglub-db1": {}}},
                                                   "zorglub_prod_billing": {"hosts": {"s1": {}}}}}}}
# what the site's names are made of: none may be left in the copy
SITE = re.compile(r"(?i)zorglub|paris|baie7|acme|billing|orders|payroll|10\.\d|10-\d|\bs1\b|db1\b|10\.9\.8\.7")


@pytest.mark.parametrize("line", [
    # lines with site names in them that the masking replaces
    "    cassandra_log_levels.com.zorglub.auth.Kwyjibo:   DEBUG   all (1 node)",
    "  -Dcom.zorglub.audit.enabled=true (cassandra_jvm_extra_options)",
    "  -Dcom.zorglub-db1.audit=true -Dzorglub_prod.flag=1 -Dparis.x=1 -Dbaie7.rack=1 -Dfr.acmecorp.mode=x",
    "  -XX:HeapDumpPath=/srv/zorglub/dumps -DZORGLUB_LICENSE=1",
    "    cassandra_service_environment.ZORGLUB_LICENSE:   on   all",
    "    cassandra_config_file_permissions.zorglub-db1_hosts:   0400   all (1 node)",
    "  + data_file_directories: /srv/cassandra_zorglub/data",
    "  cassandra_zorglub_prod is a group of yours; cassandra_payroll; group_vars/cassandra_payroll/main.yml",
    "  -Dxx.10.4.5.6.flag -Dacme-db1.example.com",
    "  -Djava.rmi.server.hostname=db7.acme.example -Djavax.net.ssl.keyStore=/srv/acme/ks.jks",
])
def test_no_site_name_left_in_a_name(line):
    text = cassandra_import_shareable([line], ZORGLUB)["text"][2:]
    assert not SITE.search(text[0]), text[0]


@pytest.mark.parametrize("name", ["-XX:+UseZGC", "-XX:HeapDumpPath", "-Dcassandra.ring_delay_ms", "-Djava.net.preferIPv4Stack",
                                  "-Djdk.attach.allowAttachSelf", "-Dcom.sun.management.jmxremote.port",
                                  "-Dlog4j2.formatMsgNoLookups", "-Dchronicle.analytics.disable",
                                  "-Dio.netty.tryReflectionSetAccessible"])
def test_a_known_jvm_option_name_stays_in_clear_everywhere(name):
    # (owner, 2026-11-16) the JVM's, Cassandra's and stock libraries' option names: in prose, in a difference, and
    # as a self-check setting's own line
    lines = ["  %s=1 (cassandra_jvm_extra_options)" % name,
             "  jvm17-server.options: %s: node has '%s=1', import would write nothing" % (name, name),
             "  cassandra-env.sh    zorglub-db1", "    " + name, "      Node     1"]
    text = cassandra_import_shareable(lines, ZORGLUB)["text"][2:]
    assert text[0].startswith("  %s=" % name) and ": %s: node has" % name in text[1], text
    assert text[3] == "    " + name


def test_a_site_jvm_option_name_masked_everywhere():
    # any other -D name may be the site's: masked in prose, in a difference and on a self-check setting's line
    lines = ["  jvm17-server.options: -Dcom.zorglub.audit: node has '-Dcom.zorglub.audit=1', import would write"
             " nothing", "  cassandra-env.sh    zorglub-db1", "    -Dcom.zorglub.audit", "      Node     1"]
    text = cassandra_import_shareable(lines, ZORGLUB)["text"][2:]
    assert not [line for line in text if SITE.search(line)], text


def test_the_reports_own_words_are_not_taken_for_a_secret():
    # the vault step's sentence stays whole in the copy; a password setting still masked
    layout = cassandra_inventory_layout([{"name": "node1", "address": "10.0.0.1", "dc": "dc1", "rack": "r1", "read": True,
                                          "hand_edits": [], "normalized": [], "notes": [], "vars": {}}], "My Cluster")
    lines = cassandra_import_report(layout, ["/p/inventories/my_cluster.yml", "/p/inventories"],
                                    "/p/reports/my_cluster/report.txt", {}, True, secrets_clear=["secrets.yml"], cwd="/p",
                                    in_git=True, width=200)
    text = "\n".join(cassandra_import_shareable(lines, layout)["text"])
    assert "ansible-vault asks for a new password (keep it safe): every playbook run" in text, text
    assert "hunter2" not in "\n".join(cassandra_import_shareable(["    cassandra.yaml: password: hunter2"], layout)["text"])


def test_known_kernel_settings_and_stock_jvm_properties_in_clear_anywhere():
    # (owner's report, 2026-11-17) "remove domain2 from cassandra_linux_sysctl" (vm.swappiness), "domain1=true
    # (jvm-server.options) ... added by apply_config" (a stock -D property): a kernel setting the role sets or the
    # nodes have, a JVM property of the stock options files, in clear wherever they are; real hosts still masked
    nodes = [{"name": "a1", "vars": {"cassandra_linux_sysctl": {"vm.dirty_background_ratio": 7}}}]
    text = shared_text(["    to change it: remove vm.swappiness from cassandra_linux_sysctl, then apply_config",
                        "    and vm.dirty_background_ratio too, read on the nodes",
                        "  chronicle.analytics.disable=true (jvm-server.options) added by apply_config: Cassandra's"
                        " default since CASSANDRA-19656",
                        "  -Dchronicle.analytics.disable=true",
                        "  seed ntp.qxsite.example.com, vm.qxlab.example.com"], nodes)
    for kept in ("remove vm.swappiness from", "vm.dirty_background_ratio too", "chronicle.analytics.disable=true (jvm",
                 "-Dchronicle.analytics.disable=true"):
        assert kept in text, kept
    assert "qxsite" not in text and "qxlab" not in text and "example.com" not in text


def test_a_self_check_setting_masks_what_the_site_chose():
    # a site's logger package, appender and JMX user, a domain as a logger's name: masked in a
    # difference and on a self-check setting's own line; the files' own words in clear
    lines = ['  logback.xml: /configuration/logger[@name="com.zorglub.billing"]/@level: node has DEBUG, import would'
             ' write nothing',
             '  logback.xml: /configuration/appender[@name="ZORGLUB_AUDIT"]/file: node has x.log, import would write'
             ' nothing',
             '  logback.xml: /configuration/logger[@name="db.acme.example"]/@level: node has INFO, import would write'
             ' nothing',
             "  jmxremote.access: orders_ops: node has readwrite, import would write nothing",
             "    logback.xml    zorglub-db1", "      com.zorglub.billing / @level", "        Node      DEBUG",
             "      root / appender-ref ZORGLUB_AUDIT", "        Node      present",
             "      SYSTEMLOG / rollingPolicy / maxHistory", "        Node      7",
             "      org.apache.cassandra / @level", "        Node      DEBUG",
             "    jmxremote.access    zorglub-db1", "      orders_ops", "        Node      readwrite",
             "    cassandra.yaml    zorglub-db1", "      client_encryption_options.enabled", "        Node      true"]
    text = cassandra_import_shareable(lines, ZORGLUB)["text"][2:]
    assert not [line for line in text if SITE.search(line)], text
    for kept in ("/configuration/logger[@name=", '"]/@level: node has DEBUG', "/@level", "root / appender-ref ",
                 "      SYSTEMLOG / rollingPolicy / maxHistory", "      org.apache.cassandra / @level",
                 "      client_encryption_options.enabled"):
        assert any(kept in line for line in text), kept
    assert text[3].split(":")[1].strip() == text[14].strip(), text  # (the same user, the same name)


def test_every_self_check_setting_masks_the_sites_names():
    # a self-check's settings outside the files keyed by their own vocabulary: an
    # environment variable, a JVM agent's path, the unit's environment, a kernel setting's file, a device, a limits
    # file, a firewall source; the advice and the evidence alike
    from ansible_collections.community.cassandra.plugins.filter.cassandra_import_report import \
        cassandra_import_self_check_advice
    nodes = [{"name": "zorglub-db%d" % i, "address": "10.0.0.%d" % i, "dc": "dc1", "rack": "r1", "read": True,
              "hand_edits": ["cassandra-env.sh, line 3:", "  + x"], "normalized": [], "notes": [],
              "vars": {"cassandra_version": "50x"}} for i in (1, 2)]
    layout = cassandra_inventory_layout(nodes, "My Cluster")
    differences = [
        "jvm17-server.options: -javaagent:/srv/acme/agent.jar: node has '-javaagent:/srv/acme/agent.jar', import"
        " would write nothing",
        'cassandra-env.sh: node has JVM_OPTS="$JVM_OPTS -javaagent:/srv/acme/agent.jar=7070", import would write'
        " nothing",
        "cassandra-env.sh: node has ACME_HOME=/srv/acme, import would write nothing",
        "cassandra.service: [Service] Environment ACME_LICENSE: node has 'x', import would write nothing",
        "cassandra_linux: sysctl vm.max_map_count (/etc/sysctl.d/99-acme.conf): node has 1, the roles would set 2",
        "cassandra_linux: read_ahead_kb vg_acme-lv_data (live): node has 128, the roles would set 8",
        "cassandra_linux: /etc/security/limits.d/acme-limits.conf: node has x, the roles would set y",
        "cassandra_firewall: port 7000 from 192.168.77.0/24: node has closed, the roles would set open",
        "cassandra-topology.properties: zorglub-db1.acme.example: node has 'dc1:r1', import would write nothing",
        "jmxremote.access: orders_ops: node has readwrite, import would write nothing",
        "cassandra.yaml: client_encryption_options.enabled: node has 'true', import would write 'false'"]
    lines = cassandra_import_self_check_advice(layout, {"zorglub-db1": {"differences": differences}},
                                               report_file="/p/reports/x/report.txt", cwd="/p", width=200)
    text = cassandra_import_shareable(lines + ["  " + d for d in differences], layout)["text"]
    assert not [line for line in text if re.search(r"(?i)acme|zorglub|orders|192\.168", line)], text
    for kept in ("    sysctl vm.max_map_count (/etc/sysctl.d/99-", "    client_encryption_options.enabled",
                 "    [Service] Environment ", "    -javaagent:/path"):
        assert [line for line in text if kept in line], kept


def test_a_logback_tag_stays_in_clear_its_names_masked():
    # any tag (immediateFlush, neverBlock, shutdownHook: logback's, not only the
    # collection's) in clear; an element named by name= or ref= in an XPath of the report masked wherever it is
    xpath = '/configuration/appender[@name="ZORGLUBLOG"]/encoder/immediateFlush'
    lines = ["  logback.xml: %s: node has 'false', import would write nothing" % xpath,
             "    logback.xml    zorglub-db1", "      ZORGLUBLOG / encoder / immediateFlush", "        Node      false",
             "      ASYNC / neverBlock", "        Node      true", "      shutdownHook", "        Node      present",
             "      root / appender-ref ZORGLUBLOG", "        Node      present"]
    text = cassandra_import_shareable(lines, ZORGLUB)["text"][2:]
    assert not [line for line in text if SITE.search(line) or "ZORGLUBLOG" in line], text
    assert "/encoder/immediateFlush: node has" in text[0]
    assert text[2].endswith(" / encoder / immediateFlush") and not text[2].strip().startswith("ZORG")
    assert "      ASYNC / neverBlock" in text and "      shutdownHook" in text


def test_the_values_of_a_setting_that_names_the_site_masked_in_every_form():
    # Medusa's bucket, a CQL user: under the setting's line (Node, Ansible), in the
    # evidence (node has 'v', import would write 'w'); a later line's name masked on the lines before it too
    lines = ["  medusa.ini    zorglub-db1", "    [cassandra] cql_username", "      Node     billing_ops",
             "      Ansible  absent", "  jmxremote.access    zorglub-db1", "    payroll_ops", "      Node     readwrite",
             "  medusa.ini: [storage] bucket_name: node has 'orders-backups', import would write 'payroll-backups'",
             "  seen: payroll_ops"]
    text = cassandra_import_shareable(["  payroll_ops logged in"] + lines, ZORGLUB)["text"][2:]
    assert not [line for line in text if SITE.search(line)], text
    assert re.match(r"^  user\d+ logged in$", text[0]) and "      Ansible  absent" in text
    assert "[storage] bucket_name: node has 'bucket2', import would write 'bucket3'" in text[8]


@pytest.mark.parametrize("user, masked", [("london", True), ("admin", True), ("zorglub", True), ("cassandra", False),
                                          ("monitorRole", False), ("controlRole", False)])
def test_a_jmx_user_masked_but_the_jdks(user, masked):
    # a user named by a word of the collection is the site's all the same
    text = cassandra_import_shareable(["  jmxremote.access: %s: node has readwrite, import would write nothing" % user],
                                      ZORGLUB)["text"][2:]
    assert (": %s: node has" % user not in text[0]) is masked, text


def test_an_xml_name_with_a_space_or_a_slash_masked_whole():
    # the names the XPaths give, whole, before the steps are read
    xpaths = ['/configuration/logger[@name="Zorglub Ledger"]/@level', '/configuration/logger[@name="Zorglub / Paris"]',
              '/configuration/appender[@name="ASYNCDEBUGLOG"]/appender-ref[@ref="zorglub sink"]']
    lines = ["  logback.xml: %s: node has 'x', import would write nothing" % x for x in xpaths]
    lines += ["    logback.xml    zorglub-db1", "      Zorglub Ledger / @level", "        Node      x",
              "      Zorglub / Paris", "        Node      x", "      ASYNCDEBUGLOG / appender-ref zorglub sink", "        Node      x"]
    text = cassandra_import_shareable(lines, ZORGLUB)["text"][2:]
    assert not [line for line in text if SITE.search(line)], text
    assert re.match(r"^      word\d+ / @level$", text[4]) and text[8].startswith("      ASYNCDEBUGLOG / appender-ref word")


def test_the_names_cassandra_yaml_leaves_to_the_site_masked_in_its_keys():
    # a memtable configuration's name, a seed provider's own parameter; stock ones kept
    lines = ["  cassandra.yaml: memtable.configurations.zorglub_fast.class_name: node has 'x', import would write nothing",
             "  cassandra.yaml: memtable.configurations.trie.class_name: node has 'x', import would write nothing",
             "  cassandra.yaml: seed_provider[0].parameters[0].zorglub_dns: node has 'x', import would write nothing",
             "  cassandra.yaml: seed_provider[0].parameters[0].seeds: node has 'x', import would write nothing"]
    text = cassandra_import_shareable(lines, ZORGLUB)["text"][2:]
    assert not [line for line in text if SITE.search(line)], text
    assert "memtable.configurations.trie.class_name: node has" in text[1]
    assert "seed_provider[0].parameters[0].seeds: node has" in text[3]


def test_stock_names_and_the_logs_paths_readable():
    # a -D property of a stock library, logback's own; a path after ${var}; the role's
    # udev rules file; the heap's options only among the -X ones of an options file
    text = cassandra_import_shareable([
        "  -Dlogback.configurationFile=logback.xml -Dorg.apache.cassandra.x=1 -Djava.rmi.server.hostname=x"
        " -Dch.qos.logback.x=1 -Dnet.openhft.x=1",
        "  ${cassandra.logdir}/system.log ${cassandra.logdir}/audit/audit.log.%d{yyyy-MM-dd}.%i.zip",
        "  /etc/udev/rules.d/64-cassandra-data-disk.rules",
        "  jvm17-server.options: -Xloggc:/srv/zorglub/gc.log: node has 'x', import would write nothing",
        "  jvm17-server.options: -Xmx: node has '8G', import would write '16G'"], ZORGLUB)["text"][2:]
    assert text[0] == ("  -Dlogback.configurationFile=logback.xml -Dorg.apache.cassandra.x=1"
                       " -Djava.rmi.server.hostname=x -Dch.qos.logback.x=1 -Dnet.openhft.x=1")
    assert text[1] == "  ${cassandra.logdir}/system.log ${cassandra.logdir}/audit/audit.log.%d{yyyy-MM-dd}.%i.zip"
    assert text[2] == "  /etc/udev/rules.d/64-cassandra-data-disk.rules"
    assert "zorglub" not in text[3] and ": -Xmx: node has" in text[4]


def test_a_device_after_the_read_ahead_or_the_scheduler_its_codes_masked():
    # the short codes of the site in a device's name (zq7), as after "device"
    text = cassandra_import_shareable([
        "  cassandra_linux: read_ahead_kb vg_q7-lv_z9 (dm-3) (live): node has 128, the roles would set 8",
        "  cassandra_linux: IO scheduler zq7 (sdb) (live): node has mq-deadline, the roles would set none",
        "  cassandra_linux: LVM read-ahead vg_q7/lv_z9 (sectors): node has 256, the roles would set 16"],
        ZORGLUB)["text"][2:]
    assert not [line for line in text if re.search(r"\b(q7|z9|zq7)\b", line)], text
    assert "(dm-3)" in text[0] and "(sdb)" in text[1]


def test_a_site_value_that_is_a_word_of_the_report_masked_everywhere():
    # a JMX user named ansible, readwrite: masked wherever it is, the report's
    # words too (over-masking rather than a name of the site left)
    lines = ["  jmxremote.access: ansible: node has readwrite, import would write nothing",
             "  jmxremote.access: readwrite: node has readwrite, import would write nothing",
             "  the user ansible"]
    text = cassandra_import_shareable(lines, ZORGLUB)["text"][2:]
    assert re.match(r"^  jmxremote\.access: user\d+: node has user\d+, import would write nothing$", text[0]), text
    assert not [line for line in text if re.search(r"\b(ansible|readwrite)\b", line)], text


def test_the_build_kept(monkeypatch):
    # the collection's version and commit: stock, kept as they are for whoever reads the copy
    from ansible_collections.community.cassandra.plugins.plugin_utils import cassandra_build
    monkeypatch.setattr(cassandra_build, "label", lambda: "community.cassandra 3.0.0-rc1, commit 1a2b3c4d5e6f")
    nodes = [site_node(i, "paris") for i in range(1, 3)]
    layout = cassandra_inventory_layout(nodes, "Orders Prod")
    lines = cassandra_import_report(layout, ["/home/ops/sites/inventories/orders_prod.yml", "/home/ops/sites/inventories"],
                                    "/home/ops/sites/reports/orders_prod/report.txt", {}, True, cwd="/home/ops/sites",
                                    in_git=True, width=160, build=True)
    assert "  made by:  community.cassandra 3.0.0-rc1, commit 1a2b3c4d5e6f" in \
        cassandra_import_shareable(lines, layout)["text"]

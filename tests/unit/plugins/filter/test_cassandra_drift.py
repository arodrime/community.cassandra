from __future__ import (absolute_import, division, print_function)
__metaclass__ = type

# The drift playbook's filters: OFF STOCK (each setting off the collection's default: its values, the default
# resolved per node, its cost, the grep that finds where it is set), BETWEEN NODES (import_cluster's convergence over
# the values off the default), FIXES, IN SYNC (apply_config's compare summed up). No file named: Ansible's values
# only. Neutral data: zorglub, 192.0.2.x.

import os
import re

from ansible_collections.community.cassandra.plugins.filter import cassandra_drift
from ansible_collections.community.cassandra.plugins.filter.cassandra_drift import (
    BETWEEN_SHOWN, ELLIPSIS, SCREEN_WIDTH, _grep_paths, cassandra_drift_screen,
    cassandra_drift_sections, cassandra_drift_sync, cassandra_drift_values, cassandra_drift_verdict)
from ansible_collections.community.cassandra.plugins.plugin_utils import cassandra_build
from ansible_collections.community.cassandra.plugins.plugin_utils.cassandra_drift_fix import left_why
from ansible_collections.community.cassandra.tests.unit.helpers import change_table, golden_lines

SECRET = "zorglub-s3cr3t"
NODES = [{"name": n, "groups": ["prod", "prod_dc1"], "dc": "dc1", "rack": "rack1"} for n in ("db1", "db2", "db3")]
CMD = {"inventory": ["inventories/prod.yml"], "cwd": "/x"}


def sections(values, nodes=None, **kwargs):
    args = dict(CMD, width=400)
    args.update(kwargs)
    return cassandra_drift_sections(values, nodes or NODES, "prod", **args)


def text(result):
    return "\n".join(result["stock"] + result["between"])


def row(lines, setting):
    """The lines of a setting's row: its first line and the ones under it (indented further)."""
    start = next(i for i, line in enumerate(lines) if line.startswith("  %s " % setting))
    end = next((i for i in range(start + 1, len(lines)) if not lines[i].startswith("      ")), len(lines))
    return lines[start:end]


def cells(lines, setting):
    """The cells of a setting's row in BETWEEN NODES' table (its name, then its values)."""
    return re.split(r"\s{2,}", next(line for line in lines if line.startswith("  %s " % setting)).strip())


def every(**values):
    return dict((n, dict(values)) for n in ("db1", "db2", "db3"))


# --- OFF STOCK -----------------------------------------------------------------------------------------------------

GREP = "grep -Rnw %s inventories/prod.yml"  # (the -i file; no group_vars next to it here)


def stock(result):
    """OFF STOCK's table: [(setting, current, default, nodes)]."""
    return change_table(result["stock"])


def test_a_setting_off_its_default_its_value_and_the_default():
    # (owner, 2026-11-26: OFF STOCK a table, setting | current | default | nodes; what going back costs: gone)
    result = sections(every(cassandra_concurrent_reads=64))
    assert stock(result) == [("cassandra_concurrent_reads", "64", "32", "all")]
    assert result["counts"] == {"stock": 1, "between": 0, "kept": 0, "look": 0}
    # (a heading longer than the screen: its words on the next line)
    assert result["between"][:2] == ["BETWEEN NODES  prod",
                                     "  none: the inventory gives every node the same value of every setting"]
    one = sections(dict(every(), db2={"cassandra_concurrent_reads": 64}))
    assert stock(one) == [("cassandra_concurrent_reads", "64", "32", "db2")]


def test_the_grep_quotes_its_dir_and_follows_links():
    values = every(cassandra_concurrent_reads=64)
    values["db3"]["cassandra_concurrent_reads"] = 128
    result = sections(values, inventory=["/x/my inv/prod.yml"], width="terminal")
    assert "    grep -Rnw cassandra_concurrent_reads 'my inv/prod.yml'" in result["screen"]["between"]


def test_between_nodes_never_says_what_apply_config_would_do():
    # (drift pass, owner 2026-11-26: no cost of a change on drift's screens; restart or not is apply_config --check's,
    # the screen points to it)
    values = {"db1": {"cassandra_service_limit_nofile": 500000, "cassandra_linux_timesync": "chrony"},
              "db2": {"cassandra_service_limit_nofile": 524288, "cassandra_linux_timesync": "chrony"},
              "db3": {"cassandra_service_limit_nofile": 524288, "cassandra_linux_timesync": "chrony"}}
    result = sections(values)
    assert not re.search(r"restart|node changes|nodes change|check: ", "\n".join(result["between"]))
    assert result["between"][-1] == "    ansible-playbook -i inventories/prod.yml community.cassandra.apply_config" \
                                    " --check --diff"


def test_a_value_equal_to_its_default_is_at_stock_whatever_its_type():
    # "32" (a string in the inventory) is the default 32; "true" is True: nothing off stock
    result = sections(every(cassandra_concurrent_reads="32", cassandra_linux_swap_off="true"))
    assert result["counts"]["stock"] == 0
    assert result["stock"][0] == "OFF STOCK  prod  none: the inventory gives every node the collection's default"


def test_templated_defaults_resolved_per_node():
    # cassandra_data_file_directories defaults to [cassandra_data_dir]: at stock when it follows the node's own
    # cassandra_data_dir; cassandra_key_cache_save_period's default depends on the node's series
    values = {"db1": {"cassandra_data_dir": "/data/x", "cassandra_data_file_directories": ["/data/x"],
                      "cassandra_version": "40x", "cassandra_key_cache_save_period": "14400"},
              "db2": {"cassandra_version": "40x", "cassandra_key_cache_save_period": "14400",
                      "cassandra_data_file_directories": ["/var/lib/cassandra/data"]},
              "db3": {"cassandra_version": "41x", "cassandra_key_cache_save_period": "14400"}}
    rows = stock(sections(values))
    assert not [r for r in rows if r[0] == "cassandra_data_file_directories"]
    assert ("cassandra_data_dir", "/data/x", "/var/lib/cassandra/data", "db1") in rows
    assert ("cassandra_key_cache_save_period", "14400", "4h", "db3") in rows


def test_a_default_made_of_facts_is_known_once_the_nodes_are_read():
    values = every(cassandra_conf_dir="/etc/cassandra")
    unknown = sections(values)
    assert stock(unknown) == [("cassandra_conf_dir", "/etc/cassandra", "not known here", "all")]
    facts = dict((n, {"os_family": "Debian", "hostname": n}) for n in ("db1", "db2", "db3"))
    assert sections(values, facts=facts)["counts"]["stock"] == 0
    redhat = dict((n, {"os_family": "RedHat", "hostname": n}) for n in ("db1", "db2", "db3"))
    assert stock(sections(values, facts=redhat)) == [("cassandra_conf_dir", "/etc/cassandra", "/etc/cassandra/conf",
                                                      "all")]


def test_no_file_is_ever_named():
    # (audit rc3 r2: drift named files from its own model of Ansible's inventory: never again, on any section)
    values = every(cassandra_concurrent_reads=64)
    values["db3"]["cassandra_concurrent_reads"] = 128
    result = sections(values)
    assert stock(result) == [("cassandra_concurrent_reads", "64", "32", "db1, db2"),
                             ("cassandra_concurrent_reads", "128", "32", "db3")]
    assert cells(result["between"], "cassandra_concurrent_reads") == ["cassandra_concurrent_reads", "64", "128"]
    assert "  group 1 (2)   dc1/rack1   db1  db2" in result["between"]
    every_line = "\n".join(result["stock"] + result["between"] + result["fixes"])
    assert not re.search(r"group_vars|host_vars|set in |remove \S+ from |read by other clusters", every_line)


def test_between_nodes_says_values_and_nodes_never_an_edit():
    # (audit A5: its values and nodes, as Ansible gives them, and what changing them costs; a secret shown ****)
    values = {"db1": {"cassandra_server_keystore_password": "zorglubA", "cassandra_concurrent_reads": 64},
              "db2": {"cassandra_server_keystore_password": "zorglubB", "cassandra_concurrent_reads": 64},
              "db3": {"cassandra_server_keystore_password": "zorglubB"}}
    between = sections(values)["between"]
    # (each setting splits the nodes its own way: a row per value, its group)
    at = between.index("  cassandra_concurrent_reads          64              group 1")
    assert between[at + 1:at + 3] == ["                                      32 (default)    group 2",
                                      "    concurrent_reads: {{ cassandra_concurrent_reads }}"]
    assert cells(between, "cassandra_server_keystore_password") == [
        "cassandra_server_keystore_password", "**** (value 2)", "group 3"]
    assert "  group 3 (2)   dc1/rack1   db2  db3" in between
    assert u"\u2192" not in "\n".join(between) and "zorglub" not in "\n".join(between)


def test_a_node_on_the_default_differs_from_the_others():
    values = {"db1": {"cassandra_data_dir": "/data/x"}, "db2": {}, "db3": {}}
    result = sections(values)
    # (a value that fits in its column: inline, never by a name)
    assert cells(result["between"], "cassandra_data_dir") == ["cassandra_data_dir", "/var/lib/cassandra/data (default)",
                                                              "/data/x"]
    # where the data is: moved by hand, not a config change: drift_fix leaves it, drift's NEXT names no drift_fix
    assert left_why(result["differ"][0]) == "a data move, by hand first"
    assert not any("drift_fix" in line for line in result["screen"]["next"])


def test_dict_settings_by_key():
    sysctl = {"vm.swappiness": 10, "vm.max_map_count": 1048575, "vm.zone_reclaim_mode": 0}
    rows = stock(sections(every(cassandra_linux_sysctl=sysctl)))
    assert ("cassandra_linux_sysctl.vm.swappiness", "10", "1", "all") in rows
    # a key of the default the inventory's dict lacks
    assert [r[1] for r in rows if r[0] == "cassandra_linux_sysctl.net.ipv4.tcp_keepalive_time"] == ["not set"]
    assert not [r for r in rows if r[0] == "cassandra_linux_sysctl.vm.max_map_count"]
    assert stock(sections(every(cassandra_extra_settings={"a_b": 3}))) == [
        ("cassandra_extra_settings", '{"a_b": 3}', "{}", "all")]


def test_files_kept_by_hand_apart():
    values = every()
    values["db1"]["cassandra_config_keep_files"] = ["logback.xml", "cassandra-env.sh"]
    values["db2"]["cassandra_config_keep_files"] = ["logback.xml"]
    result = sections(values)
    stock = result["stock"]
    assert not any(line.startswith("  cassandra_config_keep_files") for line in stock)
    at = stock.index(u"  KEPT BY HAND \u2014 cassandra_config_keep_files: Ansible does not manage these files")
    assert stock[at + 1] == "  cassandra-env.sh   kept on db1 (1 node)"
    assert stock[at + 2] == "  logback.xml        kept on db1, db2 (2 nodes)"
    assert result["counts"] == {"stock": 0, "between": 0, "kept": 2, "look": 0}


def test_secrets_never_shown():
    values = every(cassandra_server_keystore_password=SECRET, cassandra_jmx_password=SECRET,
                   cassandra_extra_settings={"ldap_password": SECRET}, cassandra_version="41x")
    values["db3"]["cassandra_server_keystore_password"] = SECRET + "-other"
    result = sections(values)
    shown = text(result)
    assert SECRET not in shown
    # two values told apart, neither shown
    # (its default, a password too before 5.0, masked as well)
    assert [r for r in stock(result) if r[0] != "cassandra_version"] == [
        ("cassandra_extra_settings", "****", "{}", "all"),
        ("cassandra_server_keystore_password", "****", "****", "db1, db2"),
        ("cassandra_server_keystore_password", "**** (value 2)", "****", "db3")]
    # the playbooks' logins: not node settings, named only
    assert "Also set, not settings of the nodes (how the roles and playbooks work): cassandra_jmx_password" in shown


def test_the_axonops_key_and_a_pem_key_never_shown():
    # (rc4 audit: cassandra_axonops_key, a PEM private key under a name without a secret word, printed in clear)
    pem = "-----BEGIN PRIVATE KEY-----\nzorglubPEM\n-----END PRIVATE KEY-----\n"
    values = every(cassandra_axonops_key="zorglub-0", cassandra_extra_settings={"tls_material": pem})
    values["db3"]["cassandra_axonops_key"] = "zorglub-1"
    result = sections(values)
    assert "zorglub" not in text(result)
    assert stock(result) == [("cassandra_axonops_key", "****", '""', "db1, db2"),
                             ("cassandra_axonops_key", "**** (value 2)", '""', "db3"),
                             ("cassandra_extra_settings", "****", "{}", "all")]


def test_per_node_settings_not_counted():
    values = every(cassandra_cluster_name="Prod", cassandra_dc="dc2")
    for n, address in (("db1", "192.0.2.11"), ("db2", "192.0.2.12"), ("db3", "192.0.2.13")):
        values[n]["cassandra_listen_address"] = address
    result = sections(values)
    assert result["counts"] == {"stock": 0, "between": 0, "kept": 0, "look": 0}
    assert "Not counted, per node by nature or kept by each node for life: cassandra_cluster_name, cassandra_dc," \
           " cassandra_listen_address" in text(result)


def test_screen_width_and_default_inventory():
    values = every(cassandra_concurrent_reads=64)
    values["db3"]["cassandra_concurrent_reads"] = 128
    result = sections(values, width=80, inventory=["/x/inv"], default_inventory="/x/inv")
    assert all(len(line) <= 80 or COMMAND_LINE.search(line) for line in result["stock"])
    assert "ansible-playbook community.cassandra.apply_config --check --diff" in text(result)
    assert "-i" not in text(result).split()  # (no -i: ansible.cfg's)


# --- WORTH A LOOK (plugin_utils/cassandra_worth_a_look.py) ---------------------------------------------------------

THP = ["thp|enabled|[always] madvise never", "thp|defrag|always defer defer+madvise [madvise] never"]


def test_worth_a_look_the_settings_and_what_the_nodes_run():
    values = every(cassandra_heap_size="512M")
    reads = dict((n, THP) for n in ("db1", "db2"))  # (the lines drift's read printed)
    result = sections(values, reads=reads, facts=dict((n, {"memtotal_mb": 15800}) for n in ("db1", "db2", "db3")))
    look = result["look"]
    assert look[0] == "WORTH A LOOK  prod  2 findings"
    # db3 not read: the settings only there, said
    assert look[1] == "  the settings only on db3: not read (the run's output says why)"
    assert "  heap 512M (cassandra_heap_size)" in look and "  transparent huge pages enabled always" in look
    assert "    nodes:   db1, db2 (2 nodes)" in look and not [line for line in look if "group" in line]
    assert result["counts"]["look"] == 2 and max(len(line) for line in look) <= SCREEN_WIDTH
    # the nodes not read at all (-e drift_nodes=false): the settings only
    look = sections(values)["look"]
    assert look[:2] == ["WORTH A LOOK  prod  1 finding",
                        "  the settings only: the nodes were not read (-e drift_nodes=false)"]
    # nothing: one line
    assert sections(every(), reads={})["look"][0] == "WORTH A LOOK  prod  none"


def test_worth_a_look_on_the_screen_after_between_nodes():
    shown = sections(every(cassandra_heap_size="512M"), width="terminal", reads={})
    lines = cassandra_drift_screen(shown, [{"name": n} for n in ("db1", "db2", "db3")], [], COMMAND, "prod")
    titles = [line.split("  ")[0] for line in lines if re.match(r"^[A-Z][A-Z ]+  ", line)]
    assert titles[-3:] == ["BETWEEN NODES", "WORTH A LOOK", "OFF STOCK"]



def test_the_screen_title_says_not_in_sync_when_apply_config_would_refuse():
    # (a Java tarball or the exporter's jar a source does not give, on nodes otherwise in sync: not "in sync")
    shown = sections(every(), width="terminal", reads={})
    nodes = [{"name": n, "compared": True} for n in ("db1", "db2", "db3")]
    refused = ["the Java 17 tarball to install on db1..db3", "WAY OUT  check that URL, then run again."]
    assert cassandra_drift_screen(shown, nodes, [], COMMAND, "prod")[0].endswith("  in sync")
    lines = cassandra_drift_screen(shown, nodes, [], COMMAND, "prod", refused=refused)
    assert lines[0].endswith("  not in sync") and lines[3] == "NOT IN SYNC  apply_config would stop before any change"


# --- the values ---------------------------------------------------------------------------------------------------

class Broken(dict):
    def __getitem__(self, key):
        if key == "cassandra_concurrent_writes":
            raise ValueError("an undefined variable in its template")
        return dict.__getitem__(self, key)


def test_values_from_hostvars_the_roles_variables_only():
    hostvars = {"db1": {"cassandra_concurrent_reads": 64, "ansible_host": "192.0.2.11", "my_own": 1},
                "db2": Broken(cassandra_concurrent_writes="{{ nope }}", cassandra_concurrent_reads=32)}
    assert cassandra_drift_values(hostvars, ["db1", "db2"]) == {
        "db1": {"cassandra_concurrent_reads": 64},
        "db2": {"cassandra_concurrent_reads": 32, "cassandra_concurrent_writes": "(not resolved here)"}}
    # Medusa's switch, read for its settings check (audit rc3 r3 B3), never a setting off stock
    hostvars["db1"]["cassandra_medusa_enabled"] = True
    hostvars["db1"]["cassandra_medusa_config_mode"] = "0644"
    values = cassandra_drift_values(hostvars, ["db1"])
    assert values["db1"]["cassandra_medusa_enabled"] is True
    result = sections(values, nodes=NODES[:1])
    assert not any("cassandra_medusa_enabled" in line for line in result["stock"])


def test_the_grep_reads_the_sources_and_their_vars_dirs(tmp_path):
    # (audit rc3 r3 B2: a source file in the project's top dir: the whole dir was searched, every file of it)
    (tmp_path / "inv" / "group_vars").mkdir(parents=True)
    (tmp_path / "inv" / "prod.yml").write_text("")
    (tmp_path / "hosts.yml").write_text("")
    (tmp_path / "group_vars").mkdir()
    (tmp_path / "other").mkdir()
    assert _grep_paths(["inv/prod.yml", "inv/prod.yml", "hosts.yml", str(tmp_path / "other")], str(tmp_path)) == [
        str(tmp_path / "inv" / "prod.yml"), str(tmp_path / "inv" / "group_vars"), str(tmp_path / "hosts.yml"),
        str(tmp_path / "group_vars"), str(tmp_path / "other")]


# --- IN SYNC ----------------------------------------------------------------------------------------------------

def test_in_sync():
    lines = cassandra_drift_sync([{"name": "db1"}, {"name": "db2", "todo": False}], [], "ansible-playbook x")
    assert lines[1:] == ["  db1, db2  in sync", "  every node matches the inventory: apply_config has nothing to apply"]


def test_a_node_not_running_said_so():
    # h-n4 stopped, its files in sync: "h-n1..h-n5 in sync", no word of it not running
    lines = cassandra_drift_sync([{"name": "db1", "then": "none"}, {"name": "db2", "then": "write"},
                                  {"name": "db3", "then": "start"}], [], "x")
    assert lines[1:] == ["  db1  in sync", "  db2, db3  in sync, Cassandra not running",
                         "  every node matches the inventory: apply_config has nothing to apply"]


def test_the_nodes_that_differ_and_the_command():
    nodes = [{"name": "db1", "todo": True, "then": "restart", "files": ["cassandra.yaml", "jvm-server.options"]},
             {"name": "db2", "todo": True, "then": "restart", "files": ["cassandra.yaml", "jvm-server.options"]},
             {"name": "db3", "os": ["vm.swappiness"], "then": "none"},
             {"name": "db4", "todo": True, "then": "none", "medusa": [{"item": "medusa.ini"}],
              "extras": [{"section": "Packages"}], "restart": []},
             {"name": "db5"}]
    lines = cassandra_drift_sync(nodes, [], "ansible-playbook community.cassandra.apply_config --check --diff")
    assert lines == [u"NOT IN SYNC — the nodes against the inventory (apply_config's compare, nothing changed)",
                     "  db1, db2  cassandra.yaml, jvm-server.options; then restart",
                     "  db3  OS settings: vm.swappiness; no restart",
                     "  db4  Medusa; Packages; no restart",
                     "  db5  in sync",
                     "  the settings themselves, before and after (changing nothing):",
                     "    ansible-playbook community.cassandra.apply_config --check --diff"]


def test_a_unit_file_that_differs_is_named():
    # e2e: Environment=ZORGLUB=1 added to the unit by hand: "cassandra.yaml, jvm-server.options; then restart", the
    # unit not named
    nodes = [{"name": "db1", "todo": True, "then": "restart", "files": ["cassandra.yaml"], "unit": ["cassandra.service"],
              "restart": [{"section": "cassandra unit"}]},
             {"name": "db2", "todo": False, "then": "none", "unit": ["zz-ansible-environment.conf"]}]
    assert cassandra_drift_sync(nodes, [], "x")[1:3] == ["  db1  cassandra.yaml, cassandra.service; then restart",
                                                         "  db2  in sync; zz-ansible-environment.conf written at its next"
                                                         " restart (no effect now)"]
    # a unit apply_config writes only at the next restart: as apply_config says it, the node in sync
    nodes[1]["todo"] = True
    assert cassandra_drift_sync(nodes, [], "x")[2] == "  db2  zz-ansible-environment.conf; no restart"


def test_a_procedure_of_its_own_said_with_its_command():
    stops = ["db1: in the inventory, not in the ring: adding a node is topology's (it bootstraps it).",
             "ansible-playbook community.cassandra.topology --check"]
    lines = cassandra_drift_sync([{"name": "db2"}], stops, "x")
    assert lines[1:] == ["  db2  in sync", "  apply_config would stop before any change (a procedure of its own first):",
                         "    " + stops[0], "    " + stops[1]]


# --- the screen -----------------------------------------------------------------------------------------------------
# An inventory shaped as a large cluster's after its import: 24 nodes in 3 racks, about 120 settings off the default
# in every area, 3 that differ between two groups of nodes (set in 17 host_vars), a value in every node's host_vars,
# long JSON values. Invented values only.

SCREEN_NODES = [{"name": "db%02d" % i, "groups": ["uat", "uat_dc1"], "dc": "dc1", "rack": "r%d" % ((i - 1) // 8 + 1)}
                for i in range(1, 25)]
# (block of the import's main.yml, how many of its variables the fixture sets off their default)
SCREEN_QUOTAS = (("Other cassandra.yaml settings", 40), ("Medusa", 26), ("Logging (logback.xml)", 5),
                 ("Versions & packages", 5), ("JVM & heap (cassandra-env.sh, jvm*-server.options)", 4),
                 ("systemd unit & service", 6), ("Network & ports", 4), ("Other", 6),
                 ("OS tuning (found on the nodes, for the nodes added later)", 3), ("JMX", 2))
SCREEN_CLUSTER = {
    "cassandra_version": "50x", "cassandra_medusa_enabled": True, "cassandra_medusa_config_mode": "0644", "cassandra_batch_size_fail_threshold": "6400KiB",
    "cassandra_data_dir": "/srv/zorglub/data", "cassandra_commitlog_dir": "/srv/zorglub/commitlog",
    "cassandra_hints_dir": "/srv/zorglub/hints", "cassandra_saved_caches_dir": "/srv/zorglub/saved_caches",
    "cassandra_authenticator": "PasswordAuthenticator", "cassandra_authorizer": "CassandraAuthorizer",
    "cassandra_linux_sysctl": dict(("net.zorglub.knob_%02d" % i, 4096 * i) for i in range(1, 9)),
    "cassandra_jvm_extra_options": ["-XX:+ZorglubOption%d" % i for i in range(1, 9)]}
SCREEN_SPLIT = {"cassandra_log_audit_compress": False, "cassandra_log_jmx_configurator": True,
                "cassandra_log_pattern": "%-5level [%thread] %date{ISO8601} %F:%L - %msg%n zorglub"}


def owner_like():
    """-> the values of the large cluster: SCREEN_CLUSTER and SCREEN_QUOTAS' settings on every node, SCREEN_SPLIT on
    db01..db17, cassandra_concurrent_compactors on every node."""
    from ansible_collections.community.cassandra.plugins.plugin_utils.cassandra_apply_config_coverage import category
    from ansible_collections.community.cassandra.plugins.plugin_utils.cassandra_import_files import block_title
    from ansible_collections.community.cassandra.plugins.plugin_utils.cassandra_import_layout import roles_defaults

    cluster = dict(SCREEN_CLUSTER)
    left = dict(SCREEN_QUOTAS)
    for key, default in sorted(roles_defaults().items()):
        block = block_title(key)
        if not left.get(block) or key in cluster or key in SCREEN_SPLIT or (category(key) or "?")[0] in ("-", "D") \
                or isinstance(default, (list, dict)) or "{{" in str(default) or "_password" in key \
                or key == "cassandra_auto_bootstrap":  # (a finding of its own: not this cluster's)
            continue
        left[block] -= 1
        cluster[key] = (not default if isinstance(default, bool) else default * 2 + 1 if isinstance(default, int)
                        else "zorglub-%d" % left[block])
    values = {}
    for i, node in enumerate(SCREEN_NODES):
        mine = dict(cluster, cassandra_concurrent_compactors=4)
        own = {"cassandra_concurrent_compactors": 4}
        if i < 17:
            own.update(SCREEN_SPLIT)
        mine.update(own)
        values[node["name"]] = mine
    return values


# a command on its own line, whole whatever its length (ansible-playbook ..., the grep that finds a setting)
COMMAND_LINE = re.compile(r"ansible-playbook |grep -Rnw")
FIXTURES = os.path.join(os.path.dirname(__file__), "fixtures")
COMMAND = "ansible-playbook -i inventories/prod.yml community.cassandra.apply_config --check --diff"


def owner_screen(monkeypatch, sync=None, details=False, stops=None):
    """The large cluster's screen at a terminal of 120 columns (the screen takes SCREEN_WIDTH at most)."""
    monkeypatch.setattr(cassandra_drift, "terminal_width", lambda: 120)
    monkeypatch.setattr(cassandra_build, "label", lambda: "community.cassandra 3.0.0-rc3")
    values = owner_like()
    reads = dict((n["name"], []) for n in SCREEN_NODES)  # (read: nothing to say)
    shown = cassandra_drift_sections(values, SCREEN_NODES, "uat", width="terminal", reads=reads, **CMD)
    sync = sync or [{"name": n["name"]} for n in SCREEN_NODES]
    return cassandra_drift_screen(shown, sync, stops or [], COMMAND, "uat", details=details)


def test_the_screen_of_a_large_cluster_in_sync(monkeypatch):
    # e2e (a 24-node cluster): ~750 lines, the verdict at the very end; now the verdict first, what deserves a look,
    # each section summed up, every line within 79 columns (70 lines: the change format's air and node groups; 92 with
    # WORTH A LOOK's two findings)
    lines = owner_screen(monkeypatch)
    assert lines == golden_lines(os.path.join(FIXTURES, "drift_screen_in_sync.txt"), lines)
    assert len(lines) <= 92 and max(len(line) for line in lines if not COMMAND_LINE.search(line)) <= SCREEN_WIDTH
    assert lines[0] == "DRIFT  uat  24 nodes  in sync"


def test_the_screen_of_a_large_cluster_not_in_sync(monkeypatch):
    sync = [{"name": n["name"]} for n in SCREEN_NODES]
    for node in sync[:2]:
        node.update(todo=True, then="restart", files=["cassandra.yaml"])
    sync[2].update(os=["vm.swappiness"], then="none")
    sync[3].update(compared=False)
    lines = owner_screen(monkeypatch, sync)
    assert lines == golden_lines(os.path.join(FIXTURES, "drift_screen_not_in_sync.txt"), lines)
    assert lines[0] == "DRIFT  uat  24 nodes  not in sync"
    assert lines[3:5] == ["NOT IN SYNC  3 nodes differ from the inventory, 1 node not compared",
                          "  db01, db02  cassandra.yaml; then restart"]
    assert all(len(line) <= SCREEN_WIDTH for line in lines if not COMMAND_LINE.search(line))


def test_between_nodes_on_the_screen_a_row_per_value_beyond_a_few_groups():
    # 2 values on alternate nodes, 4 values on 4 groups: no group columns, a row per value of each setting; 12
    # settings: BETWEEN_SHOWN of them
    nodes = [{"name": "db%d" % i, "groups": ["prod"], "dc": "dc1", "rack": "r1"} for i in range(1, 9)]
    values = dict(("db%d" % i, dict(("cassandra_concurrent_%s" % k, 40 + i % 4) for k in (
        "reads", "writes", "counter_writes", "compactors", "materialized_view_writes"))) for i in range(1, 9))
    for i in range(1, 9):
        values["db%d" % i].update(cassandra_column_index_size=8 + i % 2, cassandra_memtable_flush_writers=2 + i % 2,
                                  cassandra_native_transport_max_threads=100 + i % 2,
                                  cassandra_hinted_handoff_throttle=1024 + i % 2,
                                  cassandra_max_hints_delivery_threads=2 + i % 2,
                                  cassandra_tombstone_warn_threshold=2000 + i % 2,
                                  cassandra_tombstone_failure_threshold=200000 + i % 2)
    screen = cassandra_drift_sections(values, nodes, "prod", width="terminal", **CMD)["screen"]["between"]
    assert screen[0] == "BETWEEN NODES  prod  12 settings differ in the inventory"  # (Ansible's values, not the nodes')
    at = next(i for i, line in enumerate(screen) if line.split() == "variable / line in the file inventory nodes".split())
    assert [line.split() for line in screen[at + 2:at + 5]] == [
        ["cassandra_column_index_size", "8", "group", "1"], ["9", "group", "2"], ["column_index_size:", "{{", "cassandra_column_index_size", "}}"]]
    # (each set of nodes once: the 2 sets of alternate nodes, then the 3 sets of 2 of the values shown)
    assert "  group 1 (4)   dc1/r1   db2  db4  db6  db8" in screen and "  group 5 (2)   dc1/r1   db2  db6" in screen
    assert not any(line.startswith("  group 6 ") for line in screen)
    assert "  %d more: see BETWEEN NODES in the report" % (12 - BETWEEN_SHOWN) in screen
    assert all(len(line) <= SCREEN_WIDTH for line in screen if not COMMAND_LINE.search(line))
    four = dict((n, {"cassandra_concurrent_reads": v["cassandra_concurrent_reads"]}) for n, v in values.items())
    screen = cassandra_drift_sections(four, nodes, "prod", width="terminal", **CMD)["screen"]["between"]
    assert [line.split() for line in screen[4:9]] == [
        ["cassandra_concurrent_reads", "40", "group", "1"], ["41", "group", "2"], ["42", "group", "3"],
        ["(1", "more:", "report)"], ["concurrent_reads:", "{{", "cassandra_concurrent_reads", "}}"]]


def test_between_nodes_with_one_node_in_each_group_a_row_per_value():
    # rig (3 nodes, each its own value): no group columns of one node each; a row per value, its group
    nodes = [{"name": "db%d" % i, "groups": ["prod"], "dc": "dc1", "rack": "r1"} for i in range(1, 4)]
    values = dict(("db%d" % i, {"cassandra_concurrent_reads": 30 + i, "cassandra_concurrent_writes": 40 + i})
                  for i in range(1, 4))
    screen = cassandra_drift_sections(values, nodes, "prod", width="terminal", **CMD)["screen"]["between"]
    assert screen[2].split() == "variable / line in the file inventory nodes".split()
    assert [line.split() for line in screen[4:8]] == [
        ["cassandra_concurrent_reads", "31", "group", "1"], ["32", "(default)", "group", "2"], ["33", "group", "3"],
        ["concurrent_reads:", "{{", "cassandra_concurrent_reads", "}}"]]
    assert "  group 3 (1)   dc1/r1   db3" in screen


def test_the_details_on_the_screen_cut_long_values(monkeypatch):
    lines = owner_screen(monkeypatch, details=True)
    assert "  the list: -e drift_details=true, or the report" not in lines  # (the summary's)
    assert "OFF STOCK  uat  135 inventory settings not at the default" in lines
    # (a command cut " \" then 2 columns in: an argument longer than the room whole on its line)
    long = [line for line in lines if len(line) > SCREEN_WIDTH and not COMMAND_LINE.search(line)
            and not (line.endswith(" \\") and len(line.split()) <= 3)]
    assert not long, long
    # (a long value whole under its row: never cut)
    rows = change_table(lines, lines.index("OFF STOCK  uat  135 inventory settings not at the default"))
    assert [r[1] for r in rows if r[0] == "cassandra_jvm_extra_options"][0].startswith('["-XX:+ZorglubOption1",')
    assert ELLIPSIS not in "\n".join(lines)
    assert not any("host_vars" in line or "group_vars" in line for line in lines)


def test_the_report_keeps_every_value_whole():
    values = owner_like()
    report = cassandra_drift_sections(values, SCREEN_NODES, "uat", **CMD)
    text = "\n".join(report["stock"] + report["between"])
    assert ELLIPSIS not in text, text  # (a value whole; a line of the file too: never cut)
    assert '"-XX:+ZorglubOption8"]' in text
    assert "host_vars" not in text and "group_vars" not in text
    # (2026-11-30, owner: what deserves a look moved from import_cluster to drift, WORTH A LOOK)
    assert report["look"][0] == "WORTH A LOOK  uat  2 findings"
    assert report["counts"]["between"] == 3


def test_the_verdict_on_the_nodes():
    assert cassandra_drift_verdict([{"name": "db1"}, {"name": "db2", "todo": False}]) == "in sync"
    assert cassandra_drift_verdict([{"name": "db1", "todo": True}, {"name": "db2", "compared": False}]) == \
        "1 node differs from the inventory, 1 node not compared"
    assert cassandra_drift_verdict([{"name": "db1", "compared": False}], ["stop"]) == \
        "apply_config would stop before any change, 1 node not compared"
    # (audit rc3 r3 C3: every node compared, a stop: said once, what stops under it, never "NOT IN SYNC  not in sync")
    lines = cassandra_drift_sync([{"name": "db1"}], ["X stops: why"], "x", screen=True)
    assert lines[0] == "NOT IN SYNC  apply_config would stop before any change" and "    X stops: why" in lines
    assert cassandra_drift_verdict([{"name": "db1", "medusa": [{"item": "medusa.ini"}]}]) == \
        "1 node differs from the inventory"  # (Medusa alone too)
    assert cassandra_drift_verdict([], [], compared=False) == "nodes not checked"


def test_in_sync_on_the_screen():
    nodes = [{"name": "db%d" % i} for i in range(1, 4)]
    assert cassandra_drift_sync(nodes, [], "x", screen=True) == [
        "IN SYNC", "  all 3 nodes match the inventory: apply_config has nothing to apply"]
    nodes[2]["then"] = "start"  # (its files compared, Cassandra not running: said)
    assert cassandra_drift_sync(nodes, [], "x", screen=True) == [
        "IN SYNC", "  db3  in sync, Cassandra not running",
        "  all 3 nodes match the inventory: apply_config has nothing to apply"]
    assert cassandra_drift_sync(nodes[:1], [], "x", screen=True)[1] == \
        "  the node matches the inventory: apply_config has nothing to apply"


def test_a_long_file_list_fits_the_screen():
    # rig (rc3b import, every file rewritten as stock): "  ds-n1..ds-n3  cassandra-env.sh, ... ; no restart" took
    # 166 columns
    files = ["cassandra-env.sh", "jvm-server.options", "jvm17-server.options", "cassandra.yaml", "jvm11-server.options",
             "cassandra-rackdc.properties", "logback.xml"]
    nodes = [{"name": "ds-n%d" % i, "todo": True, "then": "none", "files": files} for i in range(1, 4)]
    lines = cassandra_drift_sync(nodes, [], "x", screen=True)
    assert lines[1].startswith("  ds-n1..ds-n3  cassandra-env.sh, ") and lines[2].startswith("    ")
    assert all(len(line) <= SCREEN_WIDTH for line in lines), lines
    assert " ".join(line.strip() for line in lines[1:]).count("no restart") == 1


def test_a_long_name_leaves_its_value_less_room_on_the_screen(monkeypatch):
    # e2e: a long dict key and its value took 92 columns with -e drift_details=true
    monkeypatch.setattr(cassandra_drift, "terminal_width", lambda: 120)
    name = "ZORGLUB_A_RATHER_LONG_ENVIRONMENT_VARIABLE_NAME"
    values = {"db1": {"cassandra_service_environment": {name: "0123456789abcdef" * 3}},
              "db2": {"cassandra_service_environment": {name: "fedcba9876543210" * 3}}}
    result = cassandra_drift_sections(values, NODES[:2], "prod", width="terminal", **CMD)
    lines = result["between"] + result["screen"]["between"]
    at = lines.index("  cassandra_service_environment.%s" % name)  # (its values on the next line, whole below)
    assert lines[at + 1].split() == ["(below)", "group", "1"]
    assert lines[at + 2] == "    inventory (group 1): " + "0123456789abcdef" * 3
    lines += result["stock"]
    assert all(len(line) <= SCREEN_WIDTH for line in lines if not COMMAND_LINE.search(line)), lines


# --- FIXES (the hand edits) and the hosts files of the dir --------------------------------------------------------

GUIDE_NODES = [{"name": "db%02d" % i, "groups": ["uat", "uat_r%d" % ((i - 1) // 3 + 1)], "dc": "dc1",
                "rack": "r%d" % ((i - 1) // 3 + 1)} for i in range(1, 7)]


def guide(values):
    return cassandra_drift_sections(values, GUIDE_NODES, "uat", width="terminal", **CMD)["fixes"]


def test_fixes_says_the_values_and_how_to_find_where_they_are_set(monkeypatch):
    # (audit rc3: where a value comes from is Ansible's to say; FIXES gives its values and nodes, then the grep)
    monkeypatch.setattr(cassandra_drift, "terminal_width", lambda: 120)
    values = dict((n["name"], {"cassandra_concurrent_reads": 96 if "uat_r2" in n["groups"] else 64})
                  for n in GUIDE_NODES)
    values["db01"]["cassandra_log_jmx_configurator"] = True
    lines = guide(values)
    assert lines[0] == "FIXES  by hand: to give every node one value, edit where the inventory sets it"
    at = lines.index("  cassandra_concurrent_reads")
    assert lines[at + 1:at + 3] == ["    64 on db01..db03", "    96 on db04..db06"], lines
    at = lines.index("  cassandra_log_jmx_configurator")
    assert lines[at + 1:at + 3] == ["    false (default) on db02..db06", "    true on db01"], lines
    assert lines[-4:] == ["  where: grep -RnwE 'cassandra_concurrent_reads|cassandra_log_jmx_configurator'"
                          " inventories/prod.yml",
                          "    (not seen: -e, vars plugins, inventory plugins or scripts, vaulted files)",
                          "  then: review the edits (git diff in a git repository), then",
                          "    ansible-playbook -i inventories/prod.yml community.cassandra.apply_config --check --diff"]
    assert all(len(line) <= SCREEN_WIDTH for line in lines if not COMMAND_LINE.search(line))


def test_fixes_takes_care_of_a_data_move_and_a_version(monkeypatch):
    monkeypatch.setattr(cassandra_drift, "terminal_width", lambda: 120)
    values = dict((n["name"], {}) for n in GUIDE_NODES)
    values["db06"] = {"cassandra_data_dir": "/data/cassandra"}
    for name in ("db01", "db02"):
        values[name]["cassandra_package_version"] = "5.0.8"
    for name in ("db03", "db04", "db05", "db06"):
        values[name]["cassandra_package_version"] = "5.0.6"
    lines = guide(values)
    at = lines.index("  cassandra_data_dir")
    assert lines[at + 3].startswith("    take care: moved by hand first, the node stopped"), lines
    # (a version: the newest first, whatever the count; never down)
    at = lines.index("  cassandra_package_version")
    assert lines[at + 1:at + 4] == ["    newest: 5.0.8 on db01, db02", "    5.0.6 on db03..db06",
                                    "    take care: a node never goes down a version"], lines


def test_a_boolean_is_said_as_yaml_writes_it():
    # (audit rc3 C: "True" in BETWEEN NODES, "true" on the screen's table)
    values = {"db1": {"cassandra_log_jmx_configurator": True}, "db2": {"cassandra_log_jmx_configurator": True},
              "db3": {}}
    between = sections(values)["between"]
    assert cells(between, "cassandra_log_jmx_configurator") == ["cassandra_log_jmx_configurator", "true",
                                                                "false (default)"], between


def test_a_version_split_with_the_default_compares_its_real_value(monkeypatch):
    # (audit rc3 r2 A1: the default was "last", by its text: newest 11 over Java 17's default, a downgrade planned)
    monkeypatch.setattr(cassandra_drift, "terminal_width", lambda: 120)
    nodes = GUIDE_NODES[:3]
    for key, older, newer in (("cassandra_java_version", "11", None), ("cassandra_medusa_version", "0.29.0", None),
                              ("cassandra_medusa_version", None, "0.99.0")):
        value = older or newer
        values = {"db01": {key: value}, "db02": {}, "db03": {}}
        result = cassandra_drift_sections(values, nodes, "uat", width="terminal", **CMD)
        lines = result["fixes"]
        at = lines.index("  " + key)
        if older:  # (the default, newer, first; the node on the older one changes, up)
            assert lines[at + 1].startswith("    newest: ") and lines[at + 1].endswith("(default) on db02, db03")
            assert lines[at + 2] == "    %s on db01" % older
        else:
            assert lines[at + 1:at + 3] == ["    newest: 0.99.0 on db01", "    0.30.1 (default) on db02, db03"]
        assert lines[at + 3] == "    take care: a node never goes down a version"


def test_fixes_takes_care_of_machines_and_keystores(monkeypatch):
    # (audit rc3 r2 B5)
    monkeypatch.setattr(cassandra_drift, "terminal_width", lambda: 120)
    values = dict((n["name"], {}) for n in GUIDE_NODES)
    values["db01"] = {"cassandra_heap_size": "8G", "cassandra_server_keystore": "/etc/zorglub.jks"}
    text = " ".join(line.strip() for line in guide(values))
    assert "take care: sized for the machine: one value only where the machines are alike" in text
    assert "take care: then restart, which fails unless the file on the node matches it" in text
    # the version kind: an upgrade, never down
    values = dict((n["name"], {"cassandra_version": "41x"}) for n in GUIDE_NODES)
    values["db01"] = {"cassandra_version": "50x"}
    assert "take care: an upgrade (upgrade, its preflight phase first), never down" in \
        " ".join(line.strip() for line in guide(values))


def test_none_compared_and_them():
    # (audit rc3 r2 C1: every node without a result: "none compared", the way out for them)
    sync = [{"name": "db%d" % i, "compared": False} for i in (1, 2, 3)]
    lines = cassandra_drift_sync(sync, [], "CMD", screen=True)
    assert lines[0] == "NONE COMPARED  3 nodes not compared"
    assert lines[1] == "  db1..db3  not compared: the compare gave no result for them"
    assert lines[-1] == "  WAY OUT  run drift again, then look at the run's output above for them"


def effective(values):
    nodes = [{"name": n, "dc": "dc1", "rack": "rack1"} for n in values]
    return cassandra_drift_sections(values, nodes, "prod", {}, width="terminal", **CMD)


def test_a_setting_differs_only_where_the_nodes_get_different_values(monkeypatch):
    # (audit rc3 r3 A1: each node's own default, rendered for it: Java 17 on 41x set by hand and 50x's default 17
    # is one value; 41x's default 11 and 11 set on a 50x node too)
    monkeypatch.setattr(cassandra_drift, "terminal_width", lambda: 120)
    same = effective({"a": {"cassandra_version": "41x", "cassandra_java_version": "17"},
                      "b": {"cassandra_version": "41x", "cassandra_java_version": "17"}, "c": {}, "d": {}})
    assert not any("cassandra_java_version" in line for line in same["between"] + same["fixes"])
    same = effective({"a": {"cassandra_version": "41x"}, "b": {"cassandra_version": "41x"},
                      "c": {"cassandra_java_version": "11"}})
    assert not any("cassandra_java_version" in line for line in same["between"] + same["fixes"])
    # a value some of its nodes have as their own default, the others set by hand to it
    mixed = effective({"a": {"cassandra_version": "41x", "cassandra_java_version": "17"}, "b": {},
                       "c": {"cassandra_java_version": "11"}})
    at = mixed["between"].index("  cassandra_java_version       17 (default on 1 of them)  group 1")
    assert mixed["between"][at + 1].split() == ["11", "group", "2"]
    assert "  group 1 (2)   dc1/rack1   a  b" in mixed["between"]


def test_the_default_release_is_each_node_s_running_one(monkeypatch):
    # (audit rc3 r3 B4: "" keeps the release each node runs: no value to rank, no node counted as changing)
    monkeypatch.setattr(cassandra_drift, "terminal_width", lambda: 120)
    result = effective({"a": {"cassandra_package_version": "4.1.5-1"}, "b": {"cassandra_package_version": "4.1.10"},
                        "c": {}})
    lines = result["fixes"]
    at = lines.index("  cassandra_package_version")
    # (audit rc3 r4 B1: which one is the newest is not known while a node keeps its running release: never said)
    assert lines[at + 1:at + 4] == ["    4.1.10 on b", "    4.1.5-1 on a", "    (each node's running release) on c"]
    # one release pinned, the others on their running one
    result = effective({"a": {"cassandra_package_version": ""}, "b": {"cassandra_package_version": "5.0.9"}, "c": {}})
    lines = result["fixes"]
    at = lines.index("  cassandra_package_version")
    assert lines[at + 1:at + 3] == ["    5.0.9 on b", "    (each node's running release) on a, c"]


def test_a_value_as_the_roles_read_it(monkeypatch):
    # (audit rc3 r4 A1: True from a YAML file, "true" from an INI file: one value for the roles, two for drift)
    monkeypatch.setattr(cassandra_drift, "terminal_width", lambda: 120)
    result = effective({"a": {"cassandra_log_console": True, "cassandra_concurrent_reads": "64"},
                        "b": {"cassandra_log_console": "true", "cassandra_concurrent_reads": 64},
                        "c": {"cassandra_log_console": "yes", "cassandra_concurrent_reads": 64}})
    assert result["counts"]["between"] == 0 and not result["fixes"]
    assert [r[:2] for r in stock(result)] == [("cassandra_concurrent_reads", "64"), ("cassandra_log_console", "true")]


def test_a_host_list_has_no_file_to_grep(monkeypatch):
    # (audit rc3 r4 C2: -i db1,db2,)
    values = every(cassandra_concurrent_reads=64)
    values["db3"]["cassandra_concurrent_reads"] = 128
    result = sections(values, inventory=["db1,db2,db3,"], width="terminal")
    assert "    none: the inventory is a host list, no file" in result["screen"]["between"]


def test_a_long_file_list_wraps_under_its_start():
    # (audit rc3 r4 C4: the next lines under the files, after the node names)
    files = ["cassandra-env.sh", "jvm-server.options", "jvm17-server.options", "cassandra.yaml", "logback.xml",
             "cassandra-rackdc.properties"]
    lines = cassandra_drift_sync([{"name": "ds-n%d" % i, "todo": True, "then": "none", "files": files}
                                  for i in (1, 2, 3)], [], "x", screen=True)
    assert lines[1].startswith("  ds-n1..ds-n3  cassandra-env.sh") and lines[2].startswith(" " * 16 + "c")


def test_a_boolean_as_the_bool_filter_reads_it(monkeypatch):
    # (audit rc3 r5: Ansible's bool filter, for the settings the roles read with it: their sources say which, a
    # templated default too (cassandra_log_audit_file); 1 and 0 too; "y", "t", " true" are no boolean for it: shown
    # as they are; None as (empty))
    from ansible_collections.community.cassandra.plugins.plugin_utils.cassandra_import_common import (
        as_bool, bool_read_settings)
    assert [as_bool(v) for v in (1, 0, "TRUE", "Off", "y", "t", " true", None, 2)] == \
        [True, False, True, False, "y", "t", " true", None, 2]
    assert {"cassandra_log_audit_file", "cassandra_log_jmx_configurator", "cassandra_log_console"} <= \
        bool_read_settings()
    monkeypatch.setattr(cassandra_drift, "terminal_width", lambda: 120)
    one = effective({"a": {"cassandra_log_audit_file": 1}, "b": {"cassandra_log_audit_file": "true"},
                     "c": {"cassandra_log_audit_file": True}})
    assert not any("cassandra_log_audit_file" in line for line in one["between"])
    two = effective({"a": {"cassandra_log_console": "y"}, "b": {"cassandra_log_console": True}})
    row = ["cassandra_log_console", "true", "group", "1"]
    at = next(i for i, line in enumerate(two["between"]) if line.split() == row)
    assert two["between"][at + 1].split() == ["y", "group", "2"]
    empty = effective({"a": {"cassandra_log_dir": None}, "b": {}})
    assert stock(empty) == [("cassandra_log_dir", "(empty)", "/var/log/cassandra", "a")]


def test_headings_and_check_commands_in_79_columns_for_a_long_cluster_name():
    # (rc3-ui screens: "OFF STOCK  <cluster>  19 inventory settings ..." in 81 columns; the details' "check:"
    # command past 79): a heading's words on its next line, a command cut " \" then 2 columns in
    values = every(cassandra_concurrent_reads=64, cassandra_concurrent_writes=64)
    values["db3"]["cassandra_concurrent_reads"] = 128
    long_nodes = [dict(n, name="n%d-long-host-name-in-dc1" % i) for i, n in enumerate(NODES, 1)]
    values = dict((m["name"], values[n["name"]]) for n, m in zip(NODES, long_nodes))
    result = cassandra_drift_sections(values, long_nodes, "a_cluster_with_a_long_long_long_long_name",
                                      **dict(CMD, width=SCREEN_WIDTH))
    for part in ("stock", "between"):
        lines = result[part]
        assert lines[0] == {"stock": "OFF STOCK", "between": "BETWEEN NODES"}[part] + \
            "  a_cluster_with_a_long_long_long_long_name", lines[:3]
        assert lines[1].startswith("  ") and lines[1].strip(), lines[:3]
        assert all(len(line) <= SCREEN_WIDTH for line in lines if not COMMAND_LINE.search(line)), lines
    assert result["between"][-1].endswith("community.cassandra.apply_config --check --diff")  # (whole: a command)


# --- drift_fix's screen ----------------------------------------------------------------------------------------------

def fix_screen(result, **kw):
    from ansible_collections.community.cassandra.plugins.filter.cassandra_drift import cassandra_drift_fix_screen
    values = {"db1": {"cassandra_log_pattern": "%-5level [%thread] %date{ISO8601} %F:%L - %msg%n zorglub"},
              "db2": {"cassandra_log_pattern": "%-5level [%thread] %date{ISO8601} %F:%L - %msg%n zorglub"},
              "db3": {}}
    items = sections(values)["differ"]
    return items, cassandra_drift_fix_screen(result, items, NODES, "prod", **dict(CMD, **kw))


def test_drift_fix_numbers_its_groups_as_drift_does(monkeypatch):
    monkeypatch.setattr(cassandra_build, "label", lambda: "community.cassandra 3.0.0-rc4")
    result = {"files": [{"path": "host_vars/db1.yml", "before": "cassandra_log_pattern: x\nzorglub: 1\n",
                         "after": "zorglub: 1\n", "new": False}],
              "aligned": [{"name": "cassandra_log_pattern", "key": "cassandra_log_pattern", "hosts": ["db3"]}],
              "left": [], "refused": []}
    dummy, lines = fix_screen(result, check=True)
    assert lines[0] == "DRIFT FIX  prod  --check: nothing written"
    # (the long values whole under the row: the default now, the value most nodes have in the inventory)
    at = next(i for i, line in enumerate(lines) if line.startswith("  cassandra_log_pattern"))
    assert lines[at].split()[1:] == ["(below)", "(default)", "(below)", "group", "2"], lines
    assert lines[at + 1].startswith("    now (group 2): %-5level [%thread]")
    assert lines[at + 3].startswith("    inventory (group 2): ")
    # (its groups numbered as drift's: group 1 the nodes most have, listed, group 2 the one that changes)
    assert "  group 1 (2)   dc1/rack1   db1  db2" in lines and "  group 2 (1)   dc1/rack1   db3" in lines
    assert "  host_vars/db1.yml   1 variable taken out" in lines
    assert lines[-3:-1] == ["  then, what apply_config would change on the nodes:",
                            "    ansible-playbook -i inventories/prod.yml community.cassandra.apply_config --check --diff"]
    assert all(len(line) <= SCREEN_WIDTH for line in lines if not COMMAND_LINE.search(line))
    # --diff: the file's lines, never cut, its secrets masked
    result["files"][0].update(before="cassandra_log_pattern: x\ncassandra_jmx_password: zorglub-s3cret\n",
                              after="cassandra_jmx_password: zorglub-s3cret\n")
    dummy, lines = fix_screen(result, diff=True)
    assert "  -cassandra_log_pattern: x" in lines and "zorglub-s3cret" not in "\n".join(lines)
    # (audit r1 adversarial A1: a secret's block lines away from the diff's context: masked all the same)
    secret = "cassandra_server_keystore_password: |\n  ZORGLUB1\n  ZORGLUB2\n  ZORGLUB3\nzorglub_a: 1\nzorglub_b: 2\n"
    result["files"][0].update(before=secret + "cassandra_log_pattern: x\n", after=secret)
    dummy, lines = fix_screen(result, diff=True)
    assert "  -cassandra_log_pattern: x" in lines and "ZORGLUB" not in "\n".join(lines), lines


def test_drift_fix_refused_says_why_and_its_way_out():
    dummy, lines = fix_screen({"refused": ["host_vars/db3.yml: not writable by this user"], "files": [],
                               "aligned": [], "left": [], "stop": "file"})
    assert lines == ["REFUSED  drift_fix  prod  nothing was written", "  what stops it:",
                     "    host_vars/db3.yml: not writable by this user",
                     "  WAY OUT  change that file (its rights, its layout) or edit by hand where",
                     "           these find each setting, then run drift_fix again:",
                     "    " + GREP % "cassandra_log_pattern"]


def test_drift_fix_nothing_to_do_lists_what_it_leaves():
    dummy, lines = fix_screen({"files": [], "aligned": [], "refused": [],
                               "left": [("cassandra_log_pattern", "a tie: as many nodes on each value")]})
    assert lines == ["NOTHING TO DO  drift_fix  prod  no setting it aligns", "",
                     "LEFT AS THEY ARE  1 setting, to edit by hand if at all", " ", "  cassandra_log_pattern",
                     "    a tie: as many nodes on each value", "    " + GREP % "cassandra_log_pattern"]


def test_drift_fix_headings_and_way_outs_in_79_columns_for_a_long_cluster_name():
    # (audit r1 A2, A3: the cluster's name inline went past 79; each stop its own WAY OUT)
    from ansible_collections.community.cassandra.plugins.filter.cassandra_drift import (
        FIX_WAY_OUT, cassandra_drift_fix_screen)
    items = sections({"db1": {"cassandra_concurrent_reads": 64}, "db2": {"cassandra_concurrent_reads": 64},
                      "db3": {}})["differ"]
    name = "a_cluster_with_a_long_long_long_name"
    for result in [{"files": [], "left": []}, {"files": [], "left": [("x", "y")]}] + [
            {"refused": ["why"], "stop": stop, "dir": "/x/inventories"} for stop in FIX_WAY_OUT]:
        lines = cassandra_drift_fix_screen(result, items, NODES, name, **CMD)
        assert all(len(line) <= SCREEN_WIDTH for line in lines if not COMMAND_LINE.search(line)), lines


def test_drift_fix_changed_files_and_a_failed_write(tmp_path):
    # (audit r4 B2, B5: the playbook's stop on a file changed since the run read it, its FAILED block)
    from ansible_collections.community.cassandra.plugins.filter.cassandra_drift import (
        cassandra_drift_fix_changed, cassandra_drift_fix_failed)
    (tmp_path / "a.yml").write_text("x: 1\n")
    (tmp_path / "b.yml").write_text("y: 2\n")
    files = [{"path": "a.yml", "before": "x: 1\n", "after": "", "gone": False},
             {"path": "b.yml", "before": "y: 1\n", "after": "y: 3\n", "gone": False},
             {"path": "c.yml", "before": None, "after": "z: 1\n", "gone": False}]
    assert cassandra_drift_fix_changed(files[:1], str(tmp_path), "prod") == []
    assert cassandra_drift_fix_changed(files, str(tmp_path), "prod") == [
        "REFUSED  drift_fix  prod  nothing was written", "  changed since this run read them:", "    b.yml",
        "  WAY OUT  run drift_fix again (it reads the files as they are now)"]
    (tmp_path / "b.yml").write_text("y: 3\n")
    lines = cassandra_drift_fix_failed(files, str(tmp_path), "prod")
    assert lines[:5] == ["FAILED  drift_fix  prod  a file could not be written", "  written:", "    b.yml",
                         "  not written:", "    a.yml"] and lines[5] == "    c.yml"
    assert all(len(line) <= SCREEN_WIDTH for line in lines)


def test_drift_fix_says_what_git_status_showed(monkeypatch):
    monkeypatch.setattr(cassandra_build, "label", lambda: "community.cassandra 3.0.0-rc4")
    result = {"files": [{"path": "host_vars/db1.yml", "before": "cassandra_log_pattern: x\n", "after": "",
                         "new": False}], "aligned": [{"name": "cassandra_log_pattern", "key": "cassandra_log_pattern"}],
              "left": [], "refused": [], "git": {"rc": 0, "lines": [" M group_vars/prod/main.yml", "?? zz.yml"]}}
    dummy, lines = fix_screen(result)
    at = lines.index("WARNING  not committed in git before the fix (??: untracked, not in git diff):")
    assert lines[at + 1:at + 3] == ["   M group_vars/prod/main.yml", "  ?? zz.yml"] and "    git diff" in lines
    assert all(len(line) <= SCREEN_WIDTH for line in lines if not COMMAND_LINE.search(line))
    result["git"] = {"rc": 128, "lines": []}
    dummy, lines = fix_screen(result)
    assert "  review the edits: the report has them (no git status of the inventory dir: rc 128)" in lines


def test_drift_fix_diff_masks_a_key_s_value_and_a_pem_block():
    # (audit r4 A1: cassandra_axonops_key and a PEM key, no secret word in their names; the shared rule since rc4)
    from ansible_collections.community.cassandra.plugins.plugin_utils.cassandra_secrets import mask_lines
    text = ("cassandra_axonops_key: zorglub-AXKEY\ncassandra_ssl_server_key: |\n  -----BEGIN PRIVATE KEY-----\n"
            "  zorglubPEM\n  -----END PRIVATE KEY-----\nother: |\n  -----BEGIN RSA PRIVATE KEY-----\n  zorglubRSA\n"
            "  -----END RSA PRIVATE KEY-----\nkept: 1\n")
    lines = mask_lines(text.splitlines())
    assert "zorglub" not in "\n".join(lines) and lines[0] == "cassandra_axonops_key: ****" and lines[-1] == "kept: 1"
    # (audit r5 C1: a PEM on one line: the key alone)
    lines = mask_lines(['cert: "-----BEGIN PRIVATE KEY-----zorglub-----END PRIVATE KEY-----"', "kept: 1"])
    assert lines == ['cert: "****"', "kept: 1"], lines


def test_drift_fix_another_inventory_s_way_out_is_the_whole_dir():
    # (audit r8 B1: -i inventories/orders.yml beside billing.yml: the exact command, the whole dir)
    dummy, lines = fix_screen({"refused": ["billing.yml is not in the run's inventory"], "stop": "content",
                               "dir": "/x/inventories", "files": [], "aligned": [], "left": []})
    assert "    ansible-playbook -i inventories community.cassandra.drift_fix -e cassandra_hosts=prod --check" in lines


def test_a_drift_fix_diff_masks_a_nested_secret_key():
    # (rc4 integration audit F1: a dict sub-key named pw, in the context lines of a drift_fix diff)
    before = "cassandra_extra_settings:\n  auth:\n    pw: zorglub\ncassandra_x: 1\n"
    lines = cassandra_drift._fix_files([{"path": "group_vars/demo/main.yml", "before": before,
                                         "after": before.replace("cassandra_x: 1", "cassandra_x: 2")}], True, 79)
    assert "zorglub" not in "\n".join(lines) and any("pw: ****" in line for line in lines)

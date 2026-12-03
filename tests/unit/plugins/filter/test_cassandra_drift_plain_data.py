from __future__ import (absolute_import, division, print_function)
__metaclass__ = type

# What the drift filters give Ansible is plain data (dict, list, str, numbers, bool, None): ansible-core 2.19 stores
# nothing else ("Type 'object' is unsupported for variable storage."). The convergence's marker of a node without a
# value once reached drift's items (differ), in drift's set_fact and in drift_fix's lookup. Invented data only.

import random

from ansible_collections.community.cassandra.plugins.filter.cassandra_drift import (
    cassandra_drift_differ, cassandra_drift_screen, cassandra_drift_sections, cassandra_drift_sync)
from ansible_collections.community.cassandra.tests.unit.plugins.filter.test_cassandra_drift import (
    SCREEN_NODES, owner_like)

PLAIN = (str, bool, int, float, type(None))
NAMES = ["node%d.example.com" % i for i in range(1, 6)]
CMD = {"inventory": ["inventories/prod.yml"], "cwd": "/x"}


def not_plain(value, path="sections"):
    """-> [(path, value)] of every value in value that is not plain data."""
    if isinstance(value, dict):
        return [found for k, v in value.items() for found in
                ([] if isinstance(k, PLAIN) else [(path, k)]) + not_plain(v, "%s.%s" % (path, k))]
    if isinstance(value, (list, tuple)):
        return [found for i, v in enumerate(value) for found in not_plain(v, "%s[%d]" % (path, i))]
    return [] if isinstance(value, PLAIN) else [(path, value)]


def nodes_of(values, dcs=1):
    return [{"name": n, "dc": "dc%d" % (i % dcs + 1), "rack": "rack1"} for i, n in enumerate(sorted(values))]


def facts_of(values, os_family="RedHat"):
    return dict((n, {"os_family": os_family, "hostname": n.split(".")[0], "memtotal_mb": 65536}) for n in values)


def checked(values, facts=None, reads=None, dcs=1):
    """Every output of drift's filters for these values, screen and report: plain data, each said with its path."""
    nodes = nodes_of(values, dcs)
    for width in ("terminal", None):
        result = cassandra_drift_sections(values, nodes, "prod", facts, width=width, reads=reads, **CMD)
        assert not_plain(result) == [], (values, facts)
    assert not_plain(cassandra_drift_differ(values, nodes, "prod", facts)) == []
    sync = [{"name": n["name"]} for n in nodes]
    assert not_plain(cassandra_drift_screen(result, sync, [], "", "prod", details=True)) == []
    assert not_plain(cassandra_drift_sync(sync, [], "", screen=True)) == []
    return result


def test_the_walk_finds_a_python_marker():
    assert not_plain({"a": [1, ("x", [object()])]})[0][0] == "sections.a[1][1][0]"


def test_a_sub_key_on_one_node_only():
    # (the marker's first way: most nodes' dict lacks a key one node sets: the value most nodes have is none)
    values = dict((n, {"cassandra_linux_sysctl": {"vm.swappiness": 1}}) for n in NAMES[:3])
    values[NAMES[2]]["cassandra_linux_sysctl"]["vm.zorglub"] = 2
    result = checked(values)
    assert [i["name"] for i in result["differ"]] == ["cassandra_linux_sysctl.vm.zorglub"]
    assert result["differ"][0]["values"][0][1] == NAMES[:2]


def test_a_setting_whose_default_is_not_known_set_on_some_nodes_only():
    # (the second way: a default the controller cannot work out, with drift's facts: the Java package's needs the
    # distribution; set on one node (most nodes without a value) or on all but one (a changing node without one))
    for nodes in (NAMES[:1], NAMES[:2]):
        values = dict((n, {"cassandra_java_package": "zorglub-jre"} if n in nodes else {}) for n in NAMES[:3])
        result = checked(values, facts_of(values))
        assert [i["name"] for i in result["differ"]] == ["cassandra_java_package"]


def test_the_large_cluster_of_the_screens():
    values = owner_like()
    checked(values, reads=dict((n["name"], []) for n in SCREEN_NODES), dcs=2)


# a value of each shape: a setting with a known default, one made of facts, one no fact here gives, a dict (by key,
# nested), a list, a secret, a version, the release each node runs, YAML's null, a value the roles read as a bool
POOL = {
    "cassandra_concurrent_reads": [32, 64, "64", 128],
    "cassandra_conf_dir": ["/etc/cassandra", "/etc/cassandra/conf"],
    "cassandra_java_package": ["zorglub-jre", "java-17-openjdk-headless"],
    "cassandra_repository_manage": [True, False],
    "cassandra_log_audit_file": [True, False],
    "cassandra_install_tools": [True, False, "false"],
    "cassandra_linux_sysctl": [{"vm.swappiness": 1}, {"vm.swappiness": 10, "vm.zorglub": 2}, {}],
    "cassandra_extra_settings": [{"a_b": {"c": 1}}, {"a_b": {"d": [1, 2]}}, {"e": None}],
    "cassandra_jvm_extra_options": [["-XX:+ZorglubOption"], []],
    "cassandra_server_keystore_password": ["zorglub-a", "zorglub-b"],
    "cassandra_package_version": ["", "4.1.5", "5.0.2"],
    "cassandra_version": ["41x", "50x"],
    "cassandra_num_tokens": [None, 16],
    "cassandra_linux_manage": [True, False],
    "cassandra_config_keep_files": [["cassandra.yaml"]],
}


def test_random_inventories_give_plain_data():
    rand = random.Random(20261203)
    for dummy in range(100):
        names = NAMES[:rand.randint(1, 5)]
        keys = rand.sample(sorted(POOL), rand.randint(1, 6))
        values = dict((n, dict((k, rand.choice(POOL[k])) for k in keys if rand.random() < 0.7)) for n in names)
        facts = rand.choice([None, {}, facts_of(names), facts_of(names[:1], "Debian")])
        reads = rand.choice([None, {}, dict((n, []) for n in names[:1])])
        checked(values, facts, reads, dcs=rand.randint(1, 2))

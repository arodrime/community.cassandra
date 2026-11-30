from __future__ import (absolute_import, division, print_function)
__metaclass__ = type

# The operator output of the node operations: the service report left to the
# recap, the end of reset_node, the stop on a setting that differs, the import's
# --diff, rendered from the playbooks themselves.

import os
import re
import warnings

import pytest
import yaml

from ansible.plugins.loader import init_plugin_loader
from ansible_collections.community.cassandra.tests.unit.helpers import render_as_given

with warnings.catch_warnings():  # already done under ansible-test
    warnings.simplefilter("ignore")
    init_plugin_loader()  # the collection's filters, under plain pytest too

TOP = os.path.join(os.path.dirname(__file__), "..", "..", "..")
DROPIN = "/etc/systemd/system/cassandra.service.d/zz-ansible-environment.conf"  # cassandra_service's vars


def load(*path):
    with open(os.path.join(TOP, *path), encoding="utf-8") as f:
        return yaml.safe_load(f)


def render(template, **variables):
    return render_as_given(template, variables)


def tasks(tree):
    for t in tree or []:
        yield t
        for key in ("block", "rescue", "always", "tasks"):
            yield from tasks(t.get(key))


@pytest.mark.parametrize("action", ["add", "apply_config", "decommission", "reboot", "replace", "restart", "upgrade"])
def test_the_service_report_is_left_to_the_recap(action):
    starts = [t for t in tasks(load("roles", "cassandra_operation", "tasks", "action_%s.yml" % action))
              if (t.get("ansible.builtin.include_role") or {}).get("tasks_from") == "main.yml"]
    assert starts, action
    for t in starts:
        quiet = t["vars"]["_cassandra_change_report_quiet"]
        assert render(quiet, ansible_verbosity=0) is True and render(quiet, ansible_verbosity=1) is False


def test_the_service_report_says_would_under_check():
    report = next(t for t in load("roles", "cassandra_service", "tasks", "main.yml") if t.get("name") == "Report")
    v = dict(report["vars"])

    def items(check, state, enabled, before):
        variables = dict(v, ansible_check_mode=check, cassandra_service_state=state, cassandra_service_enabled=enabled,
                         _cassandra_service_before=before, cassandra_service_unit={"changed": True},
                         _cassandra_service_environment_dropin=DROPIN)
        for name, template in v.items():  # the task's own vars, rendered as the task renders them
            if name != "cassandra_change_report_items":
                variables[name] = render(template, **variables)
        return [(i["item"], i["after"]) for i in render(v["cassandra_change_report_items"], **variables)]

    before = {"unit": "/run/systemd/generator.late/cassandra.service", "active": "inactive", "enabled": "generated"}
    assert items(True, "started", True, before) == [("/etc/systemd/system/cassandra.service", "would be a native unit"),
                                                    ("cassandra", "would be active"), ("cassandra at boot", "would be enabled")]
    assert items(False, "started", True, before) == [("/etc/systemd/system/cassandra.service", "native unit"),
                                                     ("cassandra", "active"), ("cassandra at boot", "enabled")]
    assert items(True, "restarted", True, dict(before, active="active", enabled="enabled"))[1:] == [("cassandra", "would restart")]
    # given as a string on the command line (-e cassandra_service_enabled=false): read as a bool, as systemd gets it
    enabled = dict(before, active="active", enabled="enabled")
    for value in ("false", "False", "no", "0", False):
        assert items(False, "started", value, enabled)[1:] == [("cassandra at boot", "disabled")]
    for value in ("true", "yes", True):
        assert items(False, "started", value, enabled)[1:] == []
        assert items(False, "started", value, dict(enabled, enabled="disabled"))[1:] == [("cassandra at boot", "enabled")]


def test_reset_node_ends_with_a_verdict_and_the_add_node_command():
    play = load("playbooks", "reset_node.yml")[1]
    t = play["tasks"][-1]
    assert t["vars"]["cassandra_output"] is True and t["run_once"] is True
    hostvars = {"node4": {"_cassandra_node_reset_plan": {"delete": ["/d/a", "/d/b"], "stop": True, "disable": True}},
                "node5": {"_cassandra_node_reset_plan": {"delete": [], "stop": False, "disable": False}}}
    variables = dict(hostvars=hostvars, ansible_play_hosts_all=["node4", "node5"], cassandra_cluster_name="my_cluster",
                     ansible_inventory_sources=[], cassandra_hosts="my_cluster", ansible_check_mode=False)
    variables["_nodes"] = render(t["vars"]["_nodes"], **variables)
    variables["_cluster"] = render(t["vars"]["_cluster"], **variables)
    lines = render(t["ansible.builtin.debug"]["msg"], **variables)
    assert lines[0] == "DONE  reset_node  my_cluster  node4 emptied (2 entries deleted), Cassandra stopped and disabled on node4"
    assert lines[1] == "  node5  nothing to do (empty, Cassandra stopped and disabled)"
    assert lines[-3:] == ["", "NEXT  add it back to the cluster:",
                          "  ansible-playbook community.cassandra.add_node -e cassandra_hosts=my_cluster"
                          " -e cassandra_target_nodes=node4"]
    variables["ansible_check_mode"] = True
    assert render(t["ansible.builtin.debug"]["msg"], **variables)[0].startswith("CHECK  reset_node  my_cluster  would empty node4")


def test_a_setting_that_differs_stops_with_a_sentence():
    play = load("playbooks", "preflight.yml")
    t = next(t for p in play for t in tasks(p.get("tasks")) if t.get("name") == "Settings that must match on every node")
    assert t["vars"]["cassandra_output"] is True  # printed as is by the ops callback, not as a result dict
    hostvars = {"node1": {"_cassandra_preflight": {"_cassandra_service_seeds": ["10.0.0.1"]}},
                "node2": {"_cassandra_preflight": {"_cassandra_service_seeds": ["10.0.0.2"]}}}
    msg = render(t["ansible.builtin.assert"]["fail_msg"].replace("lookup('community.cassandra.cassandra_hosts')", "'prod'"),
                 hostvars=hostvars, ansible_play_hosts=["node1", "node2"], item="_cassandra_service_seeds")
    assert msg.startswith("The seed list (cassandra_seeds) is not the same on every node of prod (node1: 10.0.0.1; node2: 10.0.0.2)")
    assert "_cassandra_service_seeds" not in msg and "{" not in msg


# the modules that write a file, and what names the inventory dir in their dest (import_cluster, drift_fix: _dir)
WRITERS = ("copy", "template", "lineinfile", "blockinfile", "replace", "assemble", "ini_file")
INVENTORY_DEST = re.compile(r"\b(_dir|inventory_dir)\b")


def test_no_inventory_write_shows_ansible_s_diff():
    """Ansible's --diff of a file shows it unmasked (an operator's -D...password=x on its - line): every task that
    writes in the inventory dir has diff: false (the playbook shows it masked) or no_log: true (hides the diff)."""
    found = []
    for d, dummy, names in os.walk(TOP):
        rel = os.path.relpath(d, TOP).split(os.sep)
        if rel[0] not in ("playbooks", "roles") or rel[0] == "roles" and "molecule" in rel:
            continue
        for name in [n for n in names if n.endswith(".yml")]:
            tree = load(*rel + [name])
            if not isinstance(tree, list):  # (defaults, vars, meta)
                continue
            plays = [p for p in tree if isinstance(p, dict) and "hosts" in p]
            parts = ("pre_tasks", "tasks", "post_tasks", "handlers")
            for t in tasks(sum([p.get(k) or [] for p in plays for k in parts], []) if plays else tree):
                args = next((v for k, v in t.items() if k.split(".")[-1] in WRITERS and isinstance(v, dict)),
                            None) if isinstance(t, dict) else None
                if args and INVENTORY_DEST.search(str(args.get("dest") or args.get("path") or "")):
                    found.append(t["name"])
                    assert t.get("diff") is False or t.get("no_log") is True, "%s: %s" % (name, t["name"])
    assert {"Write the hosts file", "Write group_vars and host_vars", "Write the values in the cluster's files",
            "Keep a backup of the files it removes that do not say they are its"} <= set(found)


def test_the_import_shows_its_diff_masked():
    """--diff: the files there that change, as apply_config's (secrets ****), a mode that changes said; a new file,
    a secrets.yml, nothing without --diff."""
    say = {t["name"]: t for p in load("playbooks", "import_cluster.yml") for t in tasks(p.get("tasks"))
           if "name" in t}["Say the inventory is written"]

    def screen(diff_mode, **v):
        diff = render(say["vars"]["_diff"], **v) if diff_mode else None  # (lazy: under --diff only)
        return render(say["ansible.builtin.debug"]["msg"], ansible_diff_mode=diff_mode, _diff=diff, **v)

    head = "# Written by community.cassandra.import_cluster for prod: the next import replaces it. Your own settings:" \
           " other files.\n"
    main = "group_vars/prod/main.yml"
    v = dict(_dir="/inv", ansible_check_mode=True, _hosts_file="prod.yml", _hosts_text=head + "all: {}\n",
             _layout={"cluster_group": "prod"},
             import_cluster_existing_text={"prod.yml": head + "all: {}\n", "group_vars/prod/secrets.yml": "x: 1\n",
                                           main: head + "jvm:\n  - -Dcom.example.store.password=S3cret-Old\n"
                                           "cassandra_axonops_key: S3cret-Ax\nmedusa_api_token: S3cret-Tk\n"},
             import_cluster_existing_modes={"prod.yml": "0664", main: "0644", "group_vars/prod/secrets.yml": "0600"},
             _files=[{"path": main, "secret": False, "content": "jvm:\n  - -Dcom.example.store.password=$X\n"},
                     {"path": "group_vars/prod/secrets.yml", "secret": True, "content": "x: S3cret-New\n"},
                     {"path": "host_vars/n1/main.yml", "secret": False, "content": "a: 1\n"}])
    assert screen(False, **v) == ["Comparing the inventory with /inv..."]
    shown = screen(True, **v)
    assert shown == ["Comparing the inventory with /inv...",
                     "--- %s (now)" % main, "+++ %s (import)" % main, "@@ -1,5 +1,3 @@", " " + head.rstrip("\n"), " jvm:",
                     "-  - -Dcom.example.store.password=****", "-cassandra_axonops_key: ****",
                     "-medusa_api_token: ****", "+  - -Dcom.example.store.password=****",
                     "prod.yml: mode 0664 -> 0644"]
    assert "S3cret" not in str(shown) and "host_vars" not in str(shown)
    # YAML's other line breaks (CR, NEL, U+2028): read as YAML reads them, a value on the line after its key masked
    for brk in ("\r", "\r\n", u"\x85", u"\u2028"):
        v["import_cluster_existing_text"][main] = head + "a: 1" + brk + "password: |\n  S3cret-Br\n"
        shown = screen(True, **v)
        assert "S3cret" not in str(shown) and "-password: ****" in shown, repr(brk)
    v["import_cluster_existing_text"] = {"prod.yml": head.replace("\n", "\r\n") + "all: {}\r\n"}
    v["import_cluster_existing_modes"] = {"prod.yml": "0644"}
    assert screen(True, **v)[1:] == ["prod.yml: its line ends change"]


def test_add_node_cleanup_recap_is_the_cleanup_s():
    """A cleanup that fails after the add's own DONE recap: a recap named cleanup, of the cleanup's nodes only
    (not a second add_node one, with the nodes added in it)."""
    with open(os.path.join(TOP, "playbooks", "add_node.yml"), encoding="utf-8") as f:
        play = next(p for p in yaml.safe_load(f) if p.get("name") == "Clean up the nodes that handed data over")
    assert play["vars"]["cassandra_service_summary_operation"] == "cleanup"
    hosts = play["vars"]["cassandra_service_summary_hosts"]
    assert hosts.startswith("{{ ansible_play_hosts_all | select('in', _plan.cleanup")  # a node failed earlier too

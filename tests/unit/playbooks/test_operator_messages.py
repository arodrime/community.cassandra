from __future__ import (absolute_import, division, print_function)
__metaclass__ = type

# The operator messages are marked for the ops callback (task variable cassandra_output: true): unmarked, a
# debug task prints nothing under it.

import glob
import os

import pytest
import yaml

TOP = os.path.join(os.path.dirname(__file__), "..", "..", "..")
DEBUG = ("debug", "ansible.builtin.debug")

MARKED = [
    ("playbooks/add_datacenter.yml", "Say what is left to do"),
    ("playbooks/add_datacenter.yml", "Say the cluster is not checked (--check)"),
    ("playbooks/start_rack.yml", "Say the cluster is not checked (--check)"),
    ("playbooks/remove_datacenter.yml", "Say what is left to do"),
    ("playbooks/remove_dead_node.yml", "Say what is left to do"),
    ("playbooks/upgrade.yml", "Say what is left to do"),
    ("playbooks/upgrade.yml", "Say what the next phase is"),
    ("roles/cassandra_change_report/tasks/main.yml", "Show changes ({{ cassandra_change_report_role }})"),
    ("roles/cassandra_config/tasks/read.yml", "Say when Cassandra is newer than the templates"),
    ("roles/cassandra_install/tasks/dsbulk.yml", "Say dsbulk is not downloaded (offline)"),
    ("roles/cassandra_install/tasks/offline_check.yml", "Say python3.11 is missing (cqlsh only)"),
    ("roles/cassandra_install/tasks/offline_check.yml", "Say jemalloc is missing (optional)"),
    ("roles/cassandra_install/tasks/packages.yml", "Say what would be installed (--check)"),
    ("roles/cassandra_linux/tasks/timesync.yml", "Say the time sync service is missing (offline)"),
    ("roles/cassandra_linux/tasks/main.yml", "Say how the data disks are tuned"),
    ("roles/cassandra_medusa/tasks/python.yml", "Say python3.11 is not offered yet (--check)"),
    ("roles/cassandra_medusa/tasks/main.yml", "Say another medusa comes first in the PATH"),
    ("roles/cassandra_repository/tasks/repository.yml", "Say the repository could not be checked"),
    ("roles/cassandra_operation/tasks/action_move.yml", "Say which receiving nodes are not checked"),
    ("roles/cassandra_service/tasks/main.yml", "Warn that a Cassandra started by the init script keeps running"),
    ("roles/cassandra_config/tasks/apply.yml", "Warn that a restart is needed"),
    ("playbooks/apply_config.yml", "Say which files changed since Cassandra started, with no record of the ones it started with"),
]

# import_cluster's refusals: their message as is, no task dump
MARKED += [("playbooks/import_cluster.yml", name) for name in (
    "Stop on a cluster not in the inventory", "Check the options", "Stop on --limit", "Stop on nodes of several clusters",
    "Stop on an inventory of several clusters, none named",
    "Refuse a DataStax Enterprise or ScyllaDB cluster", "Refuse a DataStax Enterprise or ScyllaDB node",
    "Stop if no node answered", "Say what failed on this node", "Stop when no node was given",
    "Say how to see the error", "Stop rather than overwrite an inventory", "Stop on a missing vault password file",
    "Stop on an empty vault password", "Stop rather than write over another cluster's files",
    "Stop rather than write in clear over a vaulted file", "Show the summary", "Stop on a failed self-check")]

# refusals before any change: their message as is, not the assert's dump (its expression, evaluated_to)
MARKED += [
    ("playbooks/preflight.yml", "Every node answers"),
    ("playbooks/apply_config.yml", "Refuse restarts while a node is not running"),
    ("roles/cassandra_operation/tasks/target_nodes_check.yml", "Only where the playbook takes it"),
    ("playbooks/preflight.yml", "Every seed is up"),  # a loop: one verdict for its items (ops callback)
    ("playbooks/preflight.yml", "One Cassandra version in the cluster"),
    ("playbooks/preflight.yml", "Racks per datacenter"),  # a loop too
    ("roles/cassandra_operation/tasks/hosts_check.yml", "The cluster is named, or the inventory holds one"),
]


def tasks(path):
    with open(os.path.join(TOP, path), encoding="utf-8") as f:
        data = yaml.safe_load(f) or []
    todo = []
    for item in data:  # a play (or an imported playbook), or a task of a role
        if "hosts" in item or "import_playbook" in item or "ansible.builtin.import_playbook" in item:
            todo += [t for k in ("pre_tasks", "tasks", "post_tasks", "handlers") for t in item.get(k) or []]
        else:
            todo.append(item)
    while todo:
        t = todo.pop(0)
        todo += [c for k in ("block", "rescue", "always") for c in t.get(k) or []]
        yield t


@pytest.mark.parametrize("path, name", MARKED)
def test_marked(path, name):
    found = [t for t in tasks(path) if t.get("name") == name]
    assert found, (path, name)
    for t in found:
        assert (t.get("vars") or {}).get("cassandra_output") is True, (path, name)


def test_every_what_is_left_and_next_phase_message_marked():
    # what the operator does next: never left to the default callback only
    for path in sorted(glob.glob(os.path.join(TOP, "playbooks", "*.yml"))):
        for t in tasks(os.path.relpath(path, TOP)):
            if any(a in t for a in DEBUG) and str(t.get("name", "")).startswith(("Say what is left", "Say what the next")):
                assert (t.get("vars") or {}).get("cassandra_output") is True, (path, t["name"])


def test_marking_keeps_the_task_variables():
    # vars given by a YAML alias: merged with the marker, not replaced by a second vars key
    t = next(t for t in tasks("roles/cassandra_repository/tasks/repository.yml")
             if t.get("name") == "Say the repository could not be checked")
    assert {"_results", "_codes", "_shown", "cassandra_output"} <= set(t["vars"])


def _warns(t):
    msg = (t.get("ansible.builtin.debug") or t.get("debug") or {}).get("msg", "")
    return str(msg).lstrip("{[(' ").startswith("WARNING")


def test_every_warning_marked():
    # a WARNING is what prevents an incident (a full disk mid-upgrade, a JVM that will not start): always shown
    paths = glob.glob(os.path.join(TOP, "playbooks", "*.yml")) + glob.glob(os.path.join(TOP, "roles", "*", "tasks", "*.yml"))
    unmarked = [(os.path.relpath(path, TOP), t.get("name")) for path in sorted(paths)
                for t in tasks(os.path.relpath(path, TOP))
                if any(a in t for a in DEBUG) and _warns(t) and (t.get("vars") or {}).get("cassandra_output") is not True]
    assert unmarked == []


def test_update_java_says_no_restart_is_needed_before_its_restart():
    t = [t for t in tasks("roles/cassandra_operation/tasks/action_update_java.yml") if t.get("name") == "Write the config"][0]
    assert t["vars"]["_cassandra_config_no_restart_warning"] is True


@pytest.mark.parametrize("path", ["playbooks/add_datacenter.yml", "playbooks/start_rack.yml"])
def test_the_check_line_fits_79_columns(path):
    # S26 g: "--check: nothing was started, the cluster is not checked (the health_check playbook checks it)." on
    # one line of 95 columns
    task = next(t for t in tasks(path) if t.get("name") == "Say the cluster is not checked (--check)")
    msg = task["ansible.builtin.debug"]["msg"]
    assert msg == ["--check: nothing was started, the cluster is not checked.", "The health_check playbook checks it."]
    assert all(len(line) <= 79 for line in msg)

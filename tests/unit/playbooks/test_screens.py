from __future__ import (absolute_import, division, print_function)
__metaclass__ = type

# The screens the operation playbooks show before a change (screen.yml and the
# filter cassandra_screen): the expressions are read from the playbooks and the
# role, rendered by Ansible with neutral data.

import os
import re
import warnings

import pytest
import yaml

from ansible.plugins.loader import init_plugin_loader

from ansible_collections.community.cassandra.tests.unit.task_files import load_tasks
from ansible_collections.community.cassandra.tests.unit.helpers import (
    render_as_given, templar_for, trust_as_template, trusted, with_apply_config_view)

with warnings.catch_warnings():  # already done under ansible-test
    warnings.simplefilter("ignore")
    init_plugin_loader()  # the collection's filters, under plain pytest too

TOP = os.path.join(os.path.dirname(__file__), "..", "..", "..")
SESSION = ("this run is not inside tmux or screen: if the SSH session to this machine drops, the run stops"
           " (the operation itself goes on, unwatched). Run it inside tmux or screen.")


@pytest.fixture(autouse=True)
def wide_terminal(monkeypatch):
    """The views laid out at the terminal's width (width='terminal'): a wide one here, whatever runs the tests."""
    from ansible_collections.community.cassandra.plugins.filter import cassandra_apply_config
    monkeypatch.setattr(cassandra_apply_config, "terminal_width", lambda: 200)


def load(*path):
    with open(os.path.join(TOP, *path), encoding="utf-8") as f:
        return yaml.safe_load(f)


SCREEN = load("roles", "cassandra_operation", "tasks", "screen.yml")[0]


def walk(tasks):
    for t in tasks or []:
        yield t
        for key in ("block", "rescue", "always"):
            yield from walk(t.get(key))


def task(playbook, name):
    """The task and its play (blocks looked into)."""
    for play in load("playbooks", playbook):
        for t in walk(play.get("pre_tasks", []) + play.get("tasks", [])):
            if t.get("name") == name:
                return t, play
    raise AssertionError("no task %s in %s" % (name, playbook))


def screen(variables, task_vars, play_vars=None, check=False, confirm=True):
    """The text of screen.yml for the task's vars."""
    variables = dict(variables, ansible_check_mode=check, cassandra_operation_confirm=confirm,
                     _cassandra_session_warning=SESSION)
    variables.update(trusted(play_vars or {}))
    variables.update(trusted(task_vars))
    variables.update(trusted(SCREEN["vars"]))
    templar = templar_for(variables)
    return templar.template(trust_as_template("{{ _cassandra_screen_text }}"))


DESCRIBE = "Cluster Information:\n\tName: Orders\n\tDatabase versions:\n\t\t4.1.5: [10.0.0.1:7000, 10.0.0.2:7000]\n\n"


def ring_entry(i, rack, load="40.2 GiB", owns="33.4%"):
    return {"address": "10.0.0.%d" % i, "rack": rack, "load": load, "owns": owns, "status": "U", "state": "N"}


def decommission(racks, leaving=("node7", "node8"), states=None, check=False, confirm=True, keyspaces=None,
                 force=False, problems_rf=3):
    hosts = ["node%d" % i for i in range(1, 9)]
    rack_of = dict((h, racks[i % len(racks)]) for i, h in enumerate(hosts))
    hostvars = {}
    for i, h in enumerate(hosts, 1):
        hostvars[h] = {"_cassandra_preflight": {"ring_address": "10.0.0.%d" % i, "address": "10.0.0.%d" % i,
                                                "cassandra_dc": "dc1", "cassandra_rack": rack_of[h],
                                                "cassandra_cluster_name": "Orders",
                                                "live_seeds": "10.0.0.1,10.0.0.2"},
                       "_cassandra_service_names": [h, "10.0.0.%d" % i],
                       "cassandra_leaving_node": {"state": (states or {}).get(h, "normal")}}
    ring = {"dc1": {"nodes": [ring_entry(i, rack_of[h], load="%d.1 GiB" % (40 + i)) for i, h in enumerate(hosts, 1)
                              if (states or {}).get(h) != "decommissioned"]}}
    hostvars[leaving[0]]["cassandra_leaving_ring"] = {"cluster_status": ring}
    rows = keyspaces if keyspaces is not None else [
        '{"keyspace_name": "orders", "replication": {"class": "org.apache.cassandra.locator.NetworkTopologyStrategy", "dc1": "%d"}}'
        % problems_rf,
        '{"keyspace_name": "system", "replication": {"class": "org.apache.cassandra.locator.LocalStrategy"}}']
    task_, play = task("decommission_node.yml", "Show the plan and confirm the removal")
    variables = {"hostvars": hostvars, "groups": {"prod": hosts}, "cassandra_hosts": "prod",
                 "ansible_play_hosts_all": list(leaving), "_cassandra_preflight": hostvars[leaving[0]]["_cassandra_preflight"],
                 "cassandra_preflight_describe": {"stdout": DESCRIBE},
                 "cassandra_decommission_keyspaces": {"out": "\n".join(rows)},
                 "cassandra_decommission_force": force, "cassandra_seeds": ["10.0.0.1", "10.0.0.2"]}
    return screen(variables, task_["vars"], play["vars"], check=check, confirm=confirm)


# the title (what it does to whom, where), how, the node table (one row per node), the notes under it, the
# warnings last
DECOMMISSION = """\
DECOMMISSION NODE  node7, node8 from dc1 of Orders
  2 nodes to remove, one after the other: first node7, then node8. Each one
    streams its data to the nodes that stay (hours on a big node), then
    Cassandra is stopped and disabled on it.

  node7  10.0.0.7  dc1 / rack1  load 47.1 GiB, owns 33.4% -> node1, node4 (the
                                other nodes of rack1)
  node8  10.0.0.8  dc1 / rack2  load 48.1 GiB, owns 33.4% -> node2, node5 (the
                                other nodes of rack2)
  Afterwards dc1 keeps 6 nodes: node1, node2, node3, node4, node5, node6.
  Then empty node7, node8 (reset_node) before reusing the hosts, and re-import
    the cluster to drop them from the inventory: the commands are printed at
    the end.

WARNING  this run is not inside tmux or screen: if the SSH session to this
         machine drops, the run stops (the operation itself goes on,
         unwatched). Run it inside tmux or screen."""

UNDER = " " * 32  # a row's next lines: under its text


def test_decommission_screen():
    assert decommission(["rack1", "rack2", "rack3"]) == DECOMMISSION


def test_decommission_screen_under_check():
    text = decommission(["rack1", "rack2", "rack3"], check=True)
    assert text == DECOMMISSION.rsplit("\n\nWARNING  this run", 1)[0] + \
        "\n\n(A real run would also warn about: this run is not inside tmux or screen.)" + \
        "\n\n--check: nothing will be changed"


def test_decommission_screen_without_question():
    text = decommission(["rack1", "rack2", "rack3"], confirm=False)
    assert text.split("\n")[-2:] == ["", "cassandra_operation_confirm is false: no question, the run goes on."]
    assert "WARNING  this run is not inside tmux or screen" in text


def test_decommission_one_rack_names_the_datacenter_and_the_next_node():
    text = decommission(["rack1"])
    # a row past 79 columns goes on under its text
    assert "  node7  10.0.0.7  dc1 / rack1  load 47.1 GiB, owns 33.4% -> 7 nodes:\n" + UNDER + \
           "node1..node6, node8; node8 removed later\n" \
           "  node8  10.0.0.8  dc1 / rack1  load 48.1 GiB, owns 33.4% -> 6 nodes:\n" + UNDER + "node1..node6\n" in text


def test_decommission_earlier_run_states():
    text = decommission(["rack1", "rack2", "rack3"], states={"node7": "decommissioned", "node8": "leaving"})
    assert "  node7  10.0.0.7  dc1 / rack1  already out of the ring (an earlier run):\n" + UNDER + \
           "Cassandra stopped and disabled only\n" \
           "  node8  10.0.0.8  dc1 / rack2  still leaving (an earlier run): waited for;\n" + UNDER + \
           "load 48.1 GiB, owns 33.4% -> node2, node5 (the\n" + UNDER + "other nodes of rack2)\n" in text


def test_decommission_forced_replication_warning_shows_under_check_too():
    for check in (False, True):
        text = decommission(["rack1"], leaving=("node7", "node8", "node6", "node5", "node4", "node3"), force=True,
                            problems_rf=3, check=check)
        assert "\n\nWARNING  replication: cassandra_decommission_force is true: the removal goes on\n" \
               "         although too few nodes are left for some keyspaces; those replicas are\n" \
               "         lost and QUORUM can fail:\n" \
               "         - orders needs 3 replicas in dc1, which would keep 2 node(s)\n" in text
    text = decommission(["rack1"], leaving=("node7", "node8", "node6", "node5", "node4", "node3"), force=False, problems_rf=3)
    assert "WARNING  replication" not in text


def test_decommission_simple_strategy_noted():
    rows = ['{"keyspace_name": "orders", "replication": {"class": "org.apache.cassandra.locator.NetworkTopologyStrategy", "dc1": "3"}}',
            '{"keyspace_name": "system_auth", "replication": {"class": "org.apache.cassandra.locator.SimpleStrategy", "replication_factor": "1"}}']
    text = decommission(["rack1", "rack2", "rack3"], keyspaces=rows)
    assert "  node7  10.0.0.7  dc1 / rack1  load 47.1 GiB, owns 33.4% -> node1, node4 (the\n" + UNDER + \
           "other nodes of rack1); SimpleStrategy\n" + UNDER + "keyspaces: any node\n" in text
    assert "SimpleStrategy" not in decommission(["rack1"], keyspaces=rows)


# The other screens: rendered with neutral data, header and blocks as expected

def preflight(i, rack="rack1", **extra):
    p = {"address": "10.0.0.%d" % i, "ring_address": "10.0.0.%d" % i, "cassandra_dc": "dc1", "cassandra_rack": rack,
         "cassandra_cluster_name": "Orders", "cassandra_version": "41x", "cassandra_endpoint_snitch": "GossipingPropertyFileSnitch",
         "layout": {"seed": i == 1}}
    p.update(extra)
    return p


def test_replace_node_screen():
    t, play = task("replace_node.yml", "Show the plan and confirm the replacement")
    dead = {"address": "10.0.0.4", "rack": "rack2", "load": "50 GiB", "status": "D", "state": "N"}
    variables = {"inventory_hostname": "node9", "_cassandra_preflight": preflight(9, "rack2"),
                 "groups": {"prod": ["node1", "node9"]}, "cassandra_hosts": "prod", "ansible_play_hosts_all": ["node9"],
                 "cassandra_replace_address": "10.0.0.4", "cassandra_preflight_describe": {"stdout": DESCRIBE},
                 "cassandra_replace_ring": {"cluster_status": {"dc1": {"nodes": [dead]}}}}
    text = screen(variables, t["vars"], play.get("vars"))
    assert text == (
        "REPLACE NODE  replace the dead node 10.0.0.4 with node9\n\n"
        "  node9  10.0.0.9  dc1 / rack2\n"
        "    replaces 10.0.0.4 (DN in dc1 / rack2, load 50 GiB, as node1 sees it)\n"
        "    takes over its tokens and streams their data from the other replicas (hours\n"
        "      on a big node)\n"
        "    end state: node9 up and normal (UN) in its place\n\n"
        "WARNING  this run is not inside tmux or screen: if the SSH session to this\n"
        "         machine drops, the run stops (the operation itself goes on,\n"
        "         unwatched). Run it inside tmux or screen.")
    # the reset's plan (reset_node_plan.yml) on this screen: the one question covers it
    plan = {"delete": ["/var/lib/cassandra/data/system"], "stop": True, "disable": False,
            "dirs": ["/var/lib/cassandra/data (data; from the inventory): 1 entries: system"]}
    reset_vars = dict(variables, cassandra_replace_node_reset=True, _cassandra_node_reset_plan=plan)
    reset = screen(reset_vars, t["vars"], play.get("vars"))
    assert reset.endswith(
        "WARNING  data loss: node9: Cassandra stopped, then 1 entries DELETED for good\n"
        "         (no snapshot, no backup), in:\n"
        "         /var/lib/cassandra/data (data; from the inventory): 1 entries: system\n"
        "WARNING  this run is not inside tmux or screen: if the SSH session to this\n"
        "         machine drops, the run stops (the operation itself goes on,\n"
        "         unwatched). Run it inside tmux or screen."), reset
    reset = screen(reset_vars, t["vars"], play.get("vars"), check=True)
    assert reset.endswith("\n\n(A real run would also warn about: data loss, this run is not inside tmux or screen.)"
                          "\n\n--check: nothing will be changed")


def test_resets_asked_on_the_operation_screen_only():
    # add_node and replace_node: the reset is planned before their screen, applied after their
    # one question without a question of its own; reset_node alone asks its own
    tasks = load("roles", "cassandra_operation", "tasks", "reset_node.yml")
    confirm = next(x for x in tasks if x.get("name") == "Confirm the reset")
    assert "not _cassandra_node_reset_confirmed | default(false) | bool" in confirm["when"]
    for playbook, screen_task in (("add_node.yml", "Show the plan and confirm the add"),
                                  ("replace_node.yml", "Show the plan and confirm the replacement")):
        names = [t.get("name") for play in load("playbooks", playbook) for t in walk(play.get("tasks", []))]
        plan = [i for i, n in enumerate(names) if n and n.startswith("Work out the reset of")]
        apply = [i for i, n in enumerate(names) if n and n.startswith("Reset the ")]
        assert len(plan) == 1 and len(apply) == 1 and plan[0] < names.index(screen_task) < apply[0], playbook
        t, play = task(playbook, names[apply[0]])
        assert t["vars"]["_cassandra_node_reset_confirmed"] is True, playbook
        assert task(playbook, names[plan[0]])[0]["ansible.builtin.include_role"]["tasks_from"] == "reset_node_plan.yml"
    assert "_cassandra_node_reset_confirmed" not in open(os.path.join(TOP, "playbooks", "reset_node.yml")).read()


@pytest.mark.parametrize("method, line, warning", [
    ("removenode", "    removenode from node1: its ranges are streamed from the other replicas", None),
    ("assassinate", "    assassinate: out of gossip, no streaming",
     "WARNING  data loss: assassinate: data only this node held is LOST."),
])
def test_remove_dead_node_screen(method, line, warning):
    t, play = task("remove_dead_node.yml", "Show the plan and confirm")
    dead = {"address": "10.0.0.4", "rack": "rack2", "load": "50 GiB", "status": "D", "state": "N"}
    variables = {"ansible_play_hosts": ["node1", "node2"], "cassandra_target_nodes": "10.0.0.4", "groups": {"all": ["node1", "node2"]},
                 "cassandra_dead_node_method": method, "cassandra_dead_node": dead,
                 "cassandra_dead_ring": {"cluster_status": {"dc1": {"nodes": [dead]}}},
                 "cassandra_dead_removal": {"state": "start"}, "_cassandra_preflight": preflight(1),
                 "hostvars": {"node1": {"_cassandra_preflight": preflight(1)}, "node2": {"_cassandra_preflight": preflight(2)}},
                 "cassandra_dead_keyspaces": {"out": ""}}
    text = screen(variables, t["vars"], play["vars"])
    lines = text.split("\n")
    assert lines[0] == "REMOVE DEAD NODE  take 10.0.0.4 out of the ring with %s" % method
    assert "  10.0.0.4  DN  dc1 / rack2, load 50 GiB" in lines
    assert line in lines
    forced = screen(dict(variables, cassandra_decommission_force=True,
                         cassandra_dead_keyspaces={"out": '{"keyspace_name": "orders", "replication": {"class": "NetworkTopologyStrategy", "dc1": "3"}}'}),
                    t["vars"], play["vars"])
    assert "WARNING  replication: cassandra_decommission_force is true: the removal goes on\n" \
           "         although too few nodes are left for some keyspaces" in forced
    assert "WARNING  replication" not in text
    checked = screen(variables, t["vars"], play["vars"], check=True)
    # the data loss of an assassinate: a warning under --check too (the cluster's state, not the act itself)
    assert "(A real run would also warn about: this run is not inside tmux or screen.)" in checked
    if warning:
        assert warning in lines and warning in checked
    else:
        assert "WARNING  data loss" not in text


def test_stop_rack_screen():
    t, play = task("stop_rack.yml", "Show the plan and confirm")
    hosts = ["node1", "node2", "node3"]
    hostvars = dict((h, {"inventory_hostname": h, "_cassandra_preflight": preflight(i, "rack%d" % i)})
                    for i, h in enumerate(hosts, 1))
    variables = {"ansible_play_hosts_all": hosts, "hostvars": hostvars, "cassandra_target_dc": "dc1",
                 "cassandra_target_rack": "rack2", "_cassandra_preflight": preflight(1),
                 "_cassandra_rack_check": {"problems": [], "warnings": ["orders has 2 replicas in dc1: with one down, (LOCAL_)QUORUM fails"]},
                 "_cassandra_rack_down_here": [], "_cassandra_rack_down_elsewhere": ["10.0.1.5"]}
    forced = screen(dict(variables, cassandra_rack_force=True, _cassandra_rack_down_here=["10.0.0.9"]), t["vars"], play["vars"])
    assert "\n\nWARNING  replicas: cassandra_rack_force is true: the rack goes down although it\n" \
           "         takes more than one replica of some data down:\n         - already down in dc1: 10.0.0.9\n" \
           "WARNING  replication" in forced
    text = screen(variables, t["vars"], play["vars"])
    assert text == (
        "STOP RACK  stop dc1 / rack2\n"
        "  Stops Cassandra on every node of the rack at once; they stay down until\n"
        "    start_rack.\n\n"
        "  node2  10.0.0.2  dc1 / rack2\n\n"
        "WARNING  replication: orders has 2 replicas in dc1: with one down,\n"
        "         (LOCAL_)QUORUM fails\n"
        "WARNING  down nodes: down in another datacenter: 10.0.1.5")
    assert max(len(line) for line in text.split("\n")) <= 79  # (an 80-column terminal)


APPLY_HOSTVARS = {
    "node1": {"cassandra_apply_config_todo": True, "cassandra_apply_config_then": "restart"},
    "node2": {"cassandra_apply_config_todo": False, "cassandra_op_result": "nothing to apply"},
    "node3": {"cassandra_apply_config_todo": True, "cassandra_apply_config_then": "none",
              "cassandra_apply_config_notes": ["WARNING  data dir /srv/data: not owned by cassandra: /srv/data/ks1"]},
    "node4": {"cassandra_apply_config_todo": True, "cassandra_apply_config_then": "start"},
    "node5": {"cassandra_apply_config_todo": True, "cassandra_apply_config_then": "write"}}
# the group "Group the nodes to do" puts them in
APPLY_GROUPS = {"cassandra_apply_config_True": [h for h, v in sorted(APPLY_HOSTVARS.items()) if v["cassandra_apply_config_todo"]]}
# what apply_config notes of every node once, read by its plan (its question, its head)
APPLY_VIEW = with_apply_config_view({"hostvars": APPLY_HOSTVARS, "ansible_play_hosts": sorted(APPLY_HOSTVARS)})[
    "_cassandra_apply_config_view"]
# (cassandra_apply_config_changes' lines: its title first)
APPLY_DIFF = ["WILL CHANGE", "on node1", "  cassandra.yaml  rewritten", "    concurrent_reads  48 -> 32"]


def variables_of(t, play, cluster):
    return dict(trusted(t["vars"]), **trusted(play["vars"]), hostvars=APPLY_HOSTVARS, _cassandra_apply_config_view=APPLY_VIEW, groups=APPLY_GROUPS, **cluster)


def render_question(t, variables):
    return render_as_given(t["vars"]["cassandra_screen_question"], variables)


def test_apply_config_and_update_java_screens(monkeypatch):
    from ansible_collections.community.cassandra.plugins.plugin_utils import cassandra_build
    monkeypatch.setattr(cassandra_build, "label", lambda: "community.cassandra 3.0.0-rc1, commit 1a2b3c4d5e6f")
    t, play = task("apply_config.yml", "Show the plan and confirm the run")
    hosts = ["node1", "node2", "node3", "node4", "node5"]
    cluster = {"_cassandra_preflight": {"cassandra_cluster_name": "Orders"}}
    # --check: no plan, the recap at the end is the plan, said once
    assert "not ansible_check_mode" in t["when"]
    # a real run: the settings that differ, then what each node gets, before its question
    text = screen(dict(cluster, ansible_play_hosts=["node1", "node2"], hostvars=APPLY_HOSTVARS, _cassandra_apply_config_view=APPLY_VIEW, groups=APPLY_GROUPS,
                       cassandra_apply_config_diff=APPLY_DIFF), t["vars"], play["vars"])
    assert text == ("APPLY CONFIG  Orders  Cassandra restarts on 1 node, 1 up to date\n"
                    "  made by:  community.cassandra 3.0.0-rc1, commit 1a2b3c4d5e6f\n"  # (the version and commit)
                    "  Interrupted after a node started (Ctrl+C, lost connection):\n"
                    "    same command + -e cassandra_rolling_resume=true\n\n"
                    "WILL CHANGE\n  on node1\n    cassandra.yaml  rewritten\n      concurrent_reads  48 -> 32\n\n"
                    "WHAT HAPPENS\n  one node at a time, the cluster checked before and after each: node1\n"
                    "  Cassandra restart: node1\n \n  node1  write + restart\n  node2  up to date")
    question = templar_for(dict(trusted(t["vars"]), **trusted(play["vars"]), ansible_play_hosts=hosts,
                                hostvars=APPLY_HOSTVARS, _cassandra_apply_config_view=APPLY_VIEW, groups=APPLY_GROUPS, **cluster))
    # the question names the most disruptive effect, on which nodes: a Cassandra restart, a start
    # no cluster (the head names it), 61 columns at most (" Answer yes or no:" after it fits 79): too
    # long, the counts (the plan's rows name the nodes), the starts left out before the restarts
    assert question.template(trust_as_template(t["vars"]["cassandra_screen_question"])) == (
        "Apply changes on 4 nodes, restart Cassandra on 1?")
    one = dict(variables_of(t, play, cluster), ansible_play_hosts=["node1", "node2"])
    assert render_question(t, one) == "Apply changes and restart Cassandra on node1?"
    assert render_question(t, dict(one, ansible_play_hosts=["node4"])) == "Apply changes and start Cassandra on node4?"
    one = dict(one, ansible_play_hosts=["node3", "node2"])
    assert render_question(t, one) == "Apply changes on node3, no Cassandra restart?"
    # short enough: the nodes named
    assert render_question(t, dict(one, ansible_play_hosts=["node1", "node3"])) == (
        "Apply changes on node1, node3, restart Cassandra on node1?")
    # the head line says the same as the question
    for hosts, head in ((["node1", "node4"], "APPLY CONFIG  Orders  Cassandra restarts on 1 node, starts on 1"),
                        (["node4"], "APPLY CONFIG  Orders  Cassandra starts on 1 node"),
                        (["node5"], "APPLY CONFIG  Orders  1 node with no Cassandra restart"),
                        (["node1", "node3", "node2"],
                         "APPLY CONFIG  Orders  Cassandra restarts on 1 node, 1 with no restart, 1 up to date")):
        text = screen(dict(cluster, ansible_play_hosts=hosts, hostvars=APPLY_HOSTVARS, _cassandra_apply_config_view=APPLY_VIEW, groups=APPLY_GROUPS,
                           cassandra_apply_config_diff=APPLY_DIFF), t["vars"], play["vars"])
        assert text.split("\n")[0] == head
    t, play = task("update_java.yml", "Show the plan and confirm the run")
    text = screen(dict(cluster, groups={"cassandra_update_java_True": ["node2"]}, cassandra_java_version=17,
                       hostvars={"node2": {"cassandra_java_plan_running": "Java 11"}}), t["vars"], play.get("vars"))
    assert text == ("UPDATE JAVA  node2 of Orders to Java 17\n"
                    "  Moves these nodes to the new Java, one at a time (install, config, drain,\n"
                    "    restart).\n"
                    "  Interrupted after a node started (Ctrl+C, lost connection):\n"
                    "    same command + -e cassandra_rolling_resume=true\n\n"
                    "  node2\n    runs Java 11")


def test_change_seeds_and_upgrade_screens():
    t, play = task("change_seeds.yml", "Show the new seed list and confirm")
    hostvars = {"node1": {"inventory_hostname": "node1", "_cassandra_preflight": {"live_seeds": "10.0.0.1"}},
                "node2": {"inventory_hostname": "node2", "_cassandra_preflight": {"live_seeds": "10.0.0.1,10.0.0.2"}}}
    text = screen({"ansible_play_hosts": ["node1", "node2"], "hostvars": hostvars, "_new": "10.0.0.1,10.0.0.2",
                   "_cassandra_change_seeds": {"auto": [], "warnings": []}}, t["vars"], {"_changed": play["vars"]["_changed"]})
    assert text == ("CHANGE SEEDS  the seed list in cassandra.yaml, reloaded live (no restart)\n\n"
                    "  node1\n    from: 10.0.0.1\n    to:   10.0.0.1,10.0.0.2")
    # a datacenter cassandra_seeds leaves with no seed: the seeds picked there, in the plan, with a warning
    auto = {"auto": [{"dc": "dc2", "labels": ["node3 (dc2/r1)"]}],
            "warnings": ["dc2 would be left with no seed (node4 leaves the seed list): node3 (dc2/r1) made its seed, live"
                         " only: put it in cassandra_seeds (apply_config would put the inventory's list back)"]}
    text = screen({"ansible_play_hosts": ["node1", "node2"], "hostvars": hostvars, "_new": "10.0.0.1,10.0.0.3",
                   "_cassandra_change_seeds": auto}, t["vars"], {"_changed": play["vars"]["_changed"]})
    assert "\n  Change seeds: dc2 gets node3 (dc2/r1), not in cassandra_seeds.\n" in text
    assert "WARNING  seeds: dc2 would be left with no seed (node4 leaves the seed list):\n" \
           "         node3 (dc2/r1) made its seed" in text
    t, play = task("upgrade.yml", "Show the plan and confirm")
    text = screen({"cassandra_upgrade_from": "4.0.20", "cassandra_package_version": "4.1.5",
                   "_cassandra_preflight": {"cassandra_cluster_name": "Orders"}, "ansible_play_hosts": ["n1"],
                   "hostvars": {"n1": {}}}, t["vars"])
    assert text.startswith("UPGRADE  Orders 4.0.20 -> 4.1.5, phase prepare\n  Before the upgrade, check that:\n"
                           "    - backups are paused")
    assert text.endswith("\n\n  prepare now snapshots every node (pre-upgrade-4.0.20) and copies its config.")


def test_datacenter_screens():
    t, play = task("remove_datacenter.yml", "Show the plan and confirm")
    hostvars = {"node5": {"_cassandra_preflight": preflight(5)}}
    variables = {"_leaving": ["node5"], "_staying": ["node1"], "hostvars": hostvars, "cassandra_target_dc": "dc2",
                 "cassandra_remove_dc_alter": ["ALTER KEYSPACE \"orders\" WITH replication = {'class': 'NetworkTopologyStrategy', 'dc1': 3};"]}
    text = screen(variables, t["vars"], check=True)
    assert text == (
        "REMOVE DATACENTER  remove dc2\n"
        "  First the replication changes, from node1:\n"
        "    ALTER KEYSPACE \"orders\" WITH replication = {'class': 'NetworkTopologyStrategy', 'dc1': 3};\n"
        "  Then these nodes are removed, one at a time:\n\n"
        "  node5  10.0.0.5  dc1 / rack1\n\n"
        "WARNING  clients: clients still using dc2 will fail.\n"
        "(A real run would also warn about: this run is not inside tmux or screen.)\n\n"
        "--check: nothing will be changed")
    t, play = task("add_datacenter.yml", "Show the plan and confirm")
    hostvars = {"node9": {"_cassandra_preflight": preflight(9, cassandra_dc="dc2")}}
    variables = {"ansible_play_hosts_all": ["node9"], "hostvars": hostvars, "cassandra_rebuild_source_dc": "dc1",
                 "cassandra_new_dc_alter": ["ALTER KEYSPACE \"orders\" ..."], "cassandra_new_dc_tokens": {"lines": ["+ new node", "dc2 ring"]}}
    variables.update(trusted(play["vars"]))
    variables["_p0"] = {"cassandra_num_tokens": 1}
    variables["_new_dc"] = "dc2"
    text = screen(variables, t["vars"])
    assert "  node9  10.0.0.9  dc2 / rack1\n    streams its data from dc1 (nodetool rebuild)\n" in text
    assert "  One token per node, the new datacenter's ring:\n    dc2 ring\n" in text


def test_move_node_and_create_cluster_screens():
    t, play = task("move_node.yml", "Show the plan and confirm the moves")
    plan = {"steps": [{"name": "node2"}], "lines": ["dc1 ring"], "warnings": ["dc1: loads not all known"]}
    text = screen({"_plan": plan, "_cassandra_preflight": preflight(1), "cassandra_move_cleanup": "none"}, t["vars"])
    assert text.split("\n", 1)[0] == "MOVE NODE  move node2"
    assert text.split("\n\n")[1:] == ["  dc1 ring\n  cleanup afterwards: by hand (cassandra_move_cleanup=none)",
                                      "WARNING  tokens: dc1: loads not all known\nWARNING  this run is not inside"
                                      " tmux or screen: if the SSH session to this\n         machine drops, the run stops"
                                      " (the operation itself goes on,\n         unwatched). Run it inside tmux or screen."]
    t, play = task("create_cluster.yml", "Show the ring and confirm the tokens")
    text = screen({"_plan": {"tokens": {"node1": "0"}, "lines": ["dc1 ring *"], "warnings": []}, "_running": [],
                   "ansible_play_hosts": ["node1"], "_cassandra_preflight": preflight(1)}, t["vars"])
    assert text == ("CREATE CLUSTER  the tokens of the new nodes (one token per node)\n"
                    "  The ring (RF of the shares: cassandra_token_rf):\n\n  dc1 ring *")


def test_create_cluster_reset_screen():
    t, play = task("create_cluster.yml", "Show what the reset does")
    hostvars = {"node1": {"_cassandra_preflight": preflight(1), "_cassandra_preflight_running": True}}
    variables = {"ansible_play_hosts": ["node1"], "hostvars": hostvars, "_cassandra_preflight": preflight(1),
                 "_cassandra_create_reset_check": {"info": ["node1 holds data"], "problems": []}}
    # no question here (the name is typed next): no word about cassandra_operation_confirm
    assert "cassandra_operation_confirm" not in screen(variables, t["vars"], confirm=False)
    lost = "WARNING  data loss: every node is stopped and emptied: ALL THE DATA of cluster\n         'Orders' is LOST."
    for check, end in ((False, lost),
                       (True, "(A real run would also warn about: data loss.)\n\n--check: nothing will be changed")):
        text = screen(variables, t["vars"], check=check)
        assert text.startswith("CREATE CLUSTER  wipe the cluster and create it again")
        assert "\n\n  node1  10.0.0.1  dc1 / rack1\n    Cassandra running now, then joins as above, a seed\n" \
               "  node1 holds data\n\n" in text
        assert text.endswith(end)


def test_reset_screen():
    tasks = load("roles", "cassandra_operation", "tasks", "reset_node.yml")
    t = next(x for x in tasks if x.get("name") == "Confirm the reset")
    plan = {"delete": ["a", "b"], "stop": True, "disable": True, "dirs": ["/var/lib/cassandra/data (2 entries)"]}
    text = screen({"ansible_play_hosts": ["node7"], "hostvars": {"node7": {"_cassandra_node_reset_plan": plan}}}, t["vars"])
    assert text == (
        "RESET NODE  empty node7\n\n"
        "  node7\n    stop Cassandra\n    keep it from starting at boot\n    2 entries to delete, in:\n"
        "    /var/lib/cassandra/data (2 entries)\n\n"
        "WARNING  data loss: the reset DELETES everything these directories hold, for\n"
        "         good (no snapshot, no backup). Only for a node that never joined the\n"
        "         cluster, or one being replaced.")


def test_every_confirmation_goes_through_the_screen():
    # no playbook builds its own prompt without its plan: through screen.yml, or (the plan layout of
    # plugin_utils cassandra_output, OUTPUT Q5) confirm.yml right after the task that prints the plan
    for name in sorted(n for n in os.listdir(os.path.join(TOP, "playbooks")) if n.endswith(".yml")):
        with open(os.path.join(TOP, "playbooks", name), encoding="utf-8") as f:
            plays = yaml.safe_load(f)
        for play in plays:
            tasks = play.get("tasks") or []
            for index, t in enumerate(tasks):
                if (t.get("ansible.builtin.include_role") or {}).get("tasks_from") != "confirm.yml":
                    continue
                shown = tasks[index - 1] if index else {}
                assert (shown.get("vars") or {}).get("cassandra_output") is True, name
                assert "ansible.builtin.debug" in shown and shown.get("when") == t.get("when"), name


def test_apply_config_recap():
    # the end of the run: under --check the settings that differ (computed before the plan), then the outcomes
    t, play = task("apply_config.yml", "Print the changes")
    hostvars = {"node1": {"cassandra_apply_config_todo": True, "cassandra_apply_config_then": "none", "cassandra_op_done": True,
                          "cassandra_op_result": "would apply", "cassandra_apply_config_diff": APPLY_DIFF},
                "node2": {"cassandra_apply_config_todo": True, "cassandra_apply_config_then": "restart", "cassandra_op_done": True,
                          "cassandra_apply_config_notes": ["restart pending (jvm11-server.options changed since the running"
                                                           " Cassandra started)"], "cassandra_apply_config_diff": APPLY_DIFF},
                "node3": {"cassandra_apply_config_todo": False, "cassandra_op_result": "nothing to apply"},
                "node4": {"cassandra_apply_config_todo": True},
                "node5": {}}
    variables = {"hostvars": hostvars, "groups": {"prod": list(hostvars)}, "cassandra_hosts": "prod",
                 "ansible_play_hosts_all": ["node1", "node2", "node3", "node4"]}

    def recap(check):
        variables.update(trusted(dict(play["vars"], **t["vars"])), ansible_check_mode=check)  # (the recap's: the play's)
        return templar_for(variables).template(trust_as_template(t["ansible.builtin.debug"]["msg"]))

    variables["cassandra_cluster_name"] = "my_cluster"
    # the plan once: the verdict naming the restart, DIFFERENCES FOUND, WOULD DO
    assert recap(True) == [
        "CHECK  apply_config  my_cluster  1 would restart, 1 would apply, 1 up to date, 1 not done, 1 not in this run",
        "  nothing was changed (--check)",
        "",
        "WILL CHANGE"] + ["  " + line for line in APPLY_DIFF[1:]] + [
        "",
        "WHAT HAPPENS",
        "  at once: node1, node4",
        "  one node at a time, the cluster checked before and after each: node2",
        "  Cassandra restart: node2",
        " ",
        "  node2  would apply, then restart",
        # (79 columns at most, as WILL CHANGE: audit round 8)
        "    restart pending (jvm11-server.options changed since the running Cassandra",
        "      started)",
        "  node1  would apply, no restart (the running Cassandra keeps what it read",
        "         until its next restart)",
        "  node3  up to date",
        "  node4  not done (the run stopped before it)",
        "  node5  not in this run (--limit)"]
    # a real run showed the settings in its plan, before its question: the outcomes here (node2 restarted by
    # this run: no restart pending left)
    assert recap(False) == [
        "DONE  apply_config  my_cluster  1 restarted, 1 applied, 1 up to date, 1 not done, 1 not in this run",
        "node2  applied, restarted",
        "node1  applied, no restart",
        "node3  up to date",
        "node4  not done (the run stopped before it)",
        "node5  not in this run (--limit)"]
    # how long the run took, from its start (the first play)
    hostvars["node3"]["_cassandra_apply_config_start"] = 1000  # an epoch (0 would read as no start)
    assert re.match(r"^DONE  apply_config  my_cluster  1 restarted, .* not in this run  [0-9dhms]+$", recap(False)[0])
    # the read-ahead set live on node1, node3 (no restart): the rolling restart to take it, optional, for the cluster
    # as the run named it
    from ansible_collections.community.cassandra.plugins.filter.cassandra_apply_config import READ_AHEAD_LIVE
    for h in ("node1", "node3"):
        hostvars[h].update(cassandra_apply_config_os=[{"item": "read_ahead_kb sdb"}], cassandra_apply_config_os_done=True,
                           cassandra_apply_config_notes=[READ_AHEAD_LIVE])
    lines = recap(False)
    assert lines[-3:] == [
        "",
        "NEXT  optional, when convenient: restart node1, node3 so that Cassandra reads the files it has open with the new"
        " read-ahead (one node at a time; the new files use it already):",
        "  ansible-playbook community.cassandra.rolling_restart -e cassandra_hosts=prod --limit node1,node3"]
    assert not [line for line in recap(True) if line.startswith(("NEXT", "TODO"))]


def test_apply_config_reads_every_node_and_puts_the_settings_side_by_side():
    # the live files that differ on some node, read on each node (no_log, also under --check), then the view
    import base64
    listed, play = task("apply_config.yml", "List the files that differ on a node")
    assert listed["run_once"] is True  # once for all
    read, play = task("apply_config.yml", "Read the live files that differ on a node")
    assert read["no_log"] is True and read["check_mode"] is False
    side, play = task("apply_config.yml", "Put the settings that differ side by side")
    assert side["run_once"] is True
    diff = ("--- /etc/cassandra/conf/cassandra.yaml (live)\n+++ (new)\n@@ -1,2 +1,2 @@\n-concurrent_reads: 48\n"
            "+concurrent_reads: 32\n keystore_password: ****\n")
    items = {"node1": [{"item": "/etc/cassandra/conf/cassandra.yaml", "diff": diff}], "node2": [], "node3": []}
    live = {"node1": "concurrent_reads: 48\nkeystore_password: s3cret\n", "node2": "concurrent_reads: 32\nkeystore_password: s3cret\n",
            "node3": "concurrent_reads: 32\nkeystore_password: s3cret\n"}
    hostvars = dict((h, {"_cassandra_config_items": items[h], "cassandra_apply_config_live": {"results": [
        {"cassandra_apply_config_file": "cassandra.yaml", "content": base64.b64encode(live[h].encode()).decode()}]},
        "cassandra_dc": "dc1", "cassandra_rack": "rack1"}) for h in items)
    variables = {"ansible_play_hosts": list(items), "hostvars": hostvars, "ansible_verbosity": 0}
    templar = templar_for(variables)
    assert templar.template(trust_as_template(listed["ansible.builtin.set_fact"]["_cassandra_apply_config_differ"])) == ["cassandra.yaml"]
    templar = templar_for(dict(variables, **dict(trusted(side["vars"]), _diff_path="/p/reports/c/apply_config-x.diff"),
                               ansible_check_mode=False, ansible_diff_mode=False))
    lines = templar.template(trust_as_template(side["ansible.builtin.set_fact"]["cassandra_apply_config_diff"]))
    # (the change format: the variable, the line of the file under it, the group of nodes by DC/rack)
    assert lines == ["WILL CHANGE  cassandra.yaml  1 node", " ", "variable / line in the file   now  inventory  nodes",
                     " ", "cassandra.yaml", "  cassandra_concurrent_reads  48   32         group 1",
                     "    - concurrent_reads: 48", "    + concurrent_reads: 32", " ", "group 1 (1)   dc1/rack1   node1",
                     # (rc6: a real run shows the diff before its question, masked)
                     " ", "same diff on group 1 (1)", "--- cassandra.yaml (now)", "+++ cassandra.yaml (inventory)",
                     "@@ -1,2 +1,2 @@", "-concurrent_reads: 48", "+concurrent_reads: 32", " keystore_password: ****",
                     " ", "full diff: /p/reports/c/apply_config-x.diff"]


# node_operation.yml and restart_batch.yml: test_check_mode_results.py
@pytest.mark.parametrize("tasks_file,would,done", [("cleanup_batch.yml", "would clean up", "cleanup done in ")])
def test_batch_result_under_check(tasks_file, would, done):
    tasks = load("roles", "cassandra_operation", "tasks", tasks_file)
    record = next(t for t in walk(tasks) if t.get("name") == "Record the result")["ansible.builtin.set_fact"]

    def result(check):
        variables = {"ansible_check_mode": check, "_cassandra_restart_start": 0, "_cassandra_cleanup_start": 0}
        return templar_for(variables).template(trust_as_template(record["cassandra_op_result"]))

    assert result(True) == would
    assert result(False).startswith(done)


def test_apply_config_shows_the_changes_once():
    # the changes in the plan of a real run (before its question), in the recap under --check (an ops
    # callback message): not by the role while comparing or writing, nor by the change report
    t, play = task("apply_config.yml", "Print the changes")
    assert t["vars"]["cassandra_output"] is True
    compare, play = task("apply_config.yml", "Compare the config")
    assert compare["vars"]["_cassandra_change_report_quiet"] is True
    assert compare["vars"]["_cassandra_config_quiet"] is True
    write = next(t for t in load("roles", "cassandra_operation", "tasks", "action_apply_config.yml")
                 if t.get("name") == "Write the config")
    assert write["vars"]["_cassandra_config_quiet"] is True and write["vars"]["_cassandra_change_report_quiet"] is True

    role = list(walk(load_tasks(os.path.join(TOP, "roles", "cassandra_config", "tasks", "main.yml"))))
    report = load("roles", "cassandra_change_report", "tasks", "main.yml")
    shows = [next(t for t in role if t.get("name") == "Show the config changes"),
             next(t for t in role if t.get("name") == "Show the owner, group and mode changes"),
             next(t for t in report if t.get("name", "").startswith("Show changes"))]

    def shown(show, **quiet):
        variables = dict(quiet, _cassandra_config_changes=["cassandra.yaml"], cassandra_change_report_items=[{"item": "x"}],
                         _cassandra_config_shown=[{"cassandra_config_file": "cassandra.yaml"}],
                         _cassandra_config_perm_changes=[{"item": "cassandra.yaml (owner:group mode)"}],
                         _cassandra_config_dir_changes=[], _cassandra_config_dir_notes=[], _cassandra_config_ask=False,
                         ansible_check_mode=False, _cassandra_config_batch_asks=False, ansible_verbosity=0,
                         _cassandra_config_batch_diffs={"n1": {"cassandra.yaml": "-a\n+b\n"}})
        templar = templar_for(variables)
        return all(templar.template(trust_as_template("{{ (%s) | bool }}" % c)) for c in show["when"])

    assert [shown(s) for s in shows] == [True, True, True]  # site.yml and the other callers: as before
    assert [shown(s, _cassandra_change_report_quiet=True) for s in shows] == [True, True, False]  # compare step
    assert [shown(s, _cassandra_config_quiet=True, _cassandra_change_report_quiet=True) for s in shows] == [False, False, False]


def test_the_real_run_shows_the_diffs_before_its_question_drift_unchanged():
    # (owner, rc6 Q1 A) the view of a real run has the files' diffs (the plan, before its question); --check only
    # with --diff; drift's compare (a real run importing apply_config) as before: only with --diff, and drift
    # never reads the view (its own screen)
    t, play = task("apply_config.yml", "Put the settings that differ side by side")
    for view in ("cassandra_apply_config_diff", "_cassandra_apply_config_diff_unnamed"):
        assert "show_diff=_show_diff" in t["ansible.builtin.set_fact"][view]
    shows = dict(((check, diff, drift), render_as_given(t["vars"]["_show_diff"], {
        "ansible_check_mode": check, "ansible_diff_mode": diff, "_cassandra_apply_config_compare_only": drift}))
        for check in (False, True) for diff in (False, True) for drift in (False, True))
    assert shows == {(False, False, False): True, (False, True, False): True, (True, False, False): False,
                     (True, True, False): True, (False, False, True): False, (False, True, True): True,
                     (True, False, True): False, (True, True, True): True}
    with open(os.path.join(TOP, "playbooks", "drift.yml"), encoding="utf-8") as f:
        assert not re.search(r"\bcassandra_apply_config_diff\b", f.read())


def test_apply_config_counts_a_directory_owner_change():
    # a data dir Cassandra cannot write: an owner or mode change (no restart of a running node)
    t, play = task("apply_config.yml", "Note what this node needs")
    dirs = [{"item": "data dir /srv/data (owner:group mode)", "path": "/srv/data", "dir": "data dir",
             "before": "root:cassandra 0750", "after": "cassandra:cassandra 0750"}]
    variables = dict(trusted(t["vars"]), _cassandra_config_changes=[], _cassandra_config_perm_changes=[],
                     _cassandra_config_dir_changes=dirs, cassandra_config_restart_pending=False, cassandra_jvm={},
                     _cassandra_preflight_running=True)
    templar = templar_for(variables)
    facts = t["ansible.builtin.set_fact"]
    assert templar.template(trust_as_template(facts["cassandra_apply_config_todo"])) is True
    assert templar.template(trust_as_template(facts["cassandra_apply_config_then"])) == "none"
    assert templar.template(trust_as_template(facts["cassandra_apply_config_notes"])) == []

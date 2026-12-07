from __future__ import (absolute_import, division, print_function)
__metaclass__ = type

# apply_config covers cassandra_linux's OS settings too: compared in check mode
# with the config (nothing on a node with cassandra_linux_manage false), shown
# with the settings that differ, applied first on their nodes at once, live:
# no restart for them, a note when the read-ahead of a running Cassandra that
# is not restarted changes.

import os
import warnings

import pytest
import yaml

from ansible.plugins.loader import init_plugin_loader
from ansible_collections.community.cassandra.tests.unit.task_files import load_tasks
from ansible_collections.community.cassandra.tests.unit.helpers import render_as_given, trusted, with_apply_config_view

with warnings.catch_warnings():  # already done under ansible-test
    warnings.simplefilter("ignore")
    init_plugin_loader()

TOP = os.path.join(os.path.dirname(__file__), "..", "..", "..")


def load(*path):
    with open(os.path.join(TOP, *path), encoding="utf-8") as f:
        return yaml.safe_load(f)


def render(template, variables):
    return render_as_given(template, trusted(variables))


PLAYS = load("playbooks", "apply_config.yml")
NAMES = [p.get("name") for p in PLAYS]
FIND = PLAYS[NAMES.index("Find what each node needs")]
TASKS = [t.get("name") for t in FIND["tasks"]]
NOTE = FIND["tasks"][TASKS.index("Note what this node needs")]
OS_PLAY = PLAYS[NAMES.index("Apply the OS settings, on these nodes at once")]
RA = {"item": "read_ahead_kb vg_data/cassandra", "before": "128", "after": "4"}
SYSCTL = {"item": "sysctl vm.swappiness (/etc/sysctl.d/60-cassandra.conf)", "before": "60", "after": "1"}
NOTE_RA = "read-ahead set live: the files Cassandra has open keep the old one until it restarts"


def note(os_items=None, changes=(), running=True, clock=(), resume=False, full=False, unit="inactive"):
    variables = {"_cassandra_config_changes": list(changes), "cassandra_config_restart_pending": False,
                 "cassandra_apply_config_clock": {"stdout_lines": list(clock)}, "cassandra_rolling_resume": resume,
                 "_cassandra_preflight_running": running, "cassandra_jvm": {}, "_cassandra_config_dir_notes": [],
                 "inventory_hostname": "n1", "_cassandra_preflight": {"cassandra_dc": "dc1", "cassandra_rack": "r1"},
                 "cassandra_apply_config_unit": {"skipped": True} if running else {"status": {"ActiveState": unit}}}
    if os_items is not None:
        variables["_cassandra_linux_items"] = os_items
    for name, value in NOTE["vars"].items():
        variables[name] = render(value, variables)
    facts = NOTE["ansible.builtin.set_fact"]
    if full:
        return dict((k, render(v, variables)) for k, v in facts.items())
    return (render(facts["cassandra_apply_config_todo"], variables) in (True, "True"),
            render(facts["cassandra_apply_config_then"], variables),
            render(facts["cassandra_apply_config_os"], variables),
            render(facts["cassandra_apply_config_notes"], variables))


def test_compared_in_check_mode_with_the_config():
    compare = FIND["tasks"][TASKS.index("Compare the OS settings")]
    assert compare["ansible.builtin.include_role"] == {
        "name": "community.cassandra.cassandra_linux", "apply": {"check_mode": True, "diff": "{{ ansible_diff_mode | bool and ansible_verbosity | int > 0 }}"}}
    # nothing reported nor shown by the role: the view of the settings that differ says them
    # (check mode applied to the role: ansible_check_mode does not tell it, its own flag does)
    assert compare["vars"] == {"cassandra_change_report_dir": "", "_cassandra_change_report_quiet": True,
                               "_cassandra_linux_quiet": True, "_cassandra_linux_compare": True,
                               "_cassandra_linux_swap_said": True, "_cassandra_linux_restart_window": True}
    # a node failing there would be left out of the plan
    assert FIND["any_errors_fatal"] is True
    assert TASKS.index("Compare the config") < TASKS.index("Compare the OS settings") < TASKS.index("Note what this node needs")
    # cassandra_linux_manage false: the role itself leaves the node alone; apply_only without linux: not compared
    assert compare["when"] == "'linux' in _cassandra_apply_parts.parts"


def test_the_role_leaves_a_node_kept_as_it_is_with_nothing_to_apply():
    main = load("roles", "cassandra_linux", "tasks", "main.yml")
    forget, os_tasks = main[0], main[1]
    # (set on every node, also one whose OS settings are kept: nothing left from an earlier run of the role)
    assert "when" not in forget and forget["ansible.builtin.set_fact"]["_cassandra_linux_items"] == []
    assert os_tasks["ansible.builtin.import_tasks"] == "os.yml" and os_tasks["when"] == "cassandra_linux_manage | bool"
    quiet = [t for t in main if "_cassandra_linux_quiet | default(false) | bool" in str(t.get("when"))]
    assert [t["name"] for t in quiet] == ["Say the OS settings are left as they are", "Say how the data disks are tuned"]


@pytest.mark.parametrize("running", [True, False])
def test_os_settings_alone_no_restart(running):
    todo, then, os_items, notes = note([SYSCTL], running=running)
    assert (todo, then, os_items) == (False, "none" if running else "write", [SYSCTL])
    assert notes == []
    assert note()[2] == [] and note([])[2] == []


def test_the_read_ahead_note_only_where_cassandra_keeps_running():
    assert note([RA, SYSCTL])[3] == [NOTE_RA]
    # lvchange run live (cassandra_data_lvchange_running): its item alone
    assert note([{"item": "LVM read-ahead vg_data/cassandra (sectors)", "before": "256", "after": "8"}])[3] == [NOTE_RA]
    # restarted by this run (after its OS settings): it reads them all; not running: at its start
    assert note([RA], changes=["cassandra.yaml"])[1:] == ("restart", [RA], [])
    assert note([RA], running=False)[3] == []


def test_applied_first_at_once_before_any_config_write():
    # (after the progress file, whose checks refuse a run before anything is changed)
    order = [NAMES.index(n) for n in ("Find what each node needs", "Set up the progress file",
                                      "Apply the OS settings, on these nodes at once", "Apply the config where nothing is restarted, on these nodes at once",
                                      "Apply the config, one node at a time")]
    assert order == sorted(order)
    assert "serial" not in OS_PLAY and OS_PLAY["any_errors_fatal"] is True
    assert "cassandra_apply_config_os_True" in OS_PLAY["hosts"]
    block = [t for t in OS_PLAY["tasks"] if "block" in t][0]
    assert block["when"] == "not ansible_check_mode"  # --check: compared already, nothing written
    names = [t.get("name") for t in block["block"]]
    apply_os = block["block"][names.index("Apply the OS settings")]
    # the Cassandra directories the disk tuning looks under, as in the compare (cassandra_config's, public)
    defaults = block["block"][names.index("Load the cassandra_config defaults")]
    assert defaults["ansible.builtin.include_role"] == {
        "name": "community.cassandra.cassandra_config", "tasks_from": "defaults.yml", "public": True}
    assert names.index("Load the cassandra_config defaults") < names.index("Apply the OS settings")
    # its file diffs (device ids in the tuned profile and the udev rule) not shown: the view said its changes (-v: shown)
    assert apply_os["ansible.builtin.include_role"] == {
        "name": "community.cassandra.cassandra_linux", "apply": {"diff": "{{ ansible_diff_mode | bool and ansible_verbosity | int > 0 }}"}}
    for verbosity, diff, shown in ((0, True, False), (1, True, True), (1, False, False)):
        assert render(apply_os["ansible.builtin.include_role"]["apply"]["diff"],
                      {"ansible_diff_mode": diff, "ansible_verbosity": verbosity}) is shown
    assert apply_os["vars"]["_cassandra_linux_swap_said"] is True  # under the node, not again by the role
    # a failure: the summary, then a stop saying no config was written
    rescue = [t.get("name") for t in block["rescue"]]
    assert rescue == ["Record the failure", "Print the summary", "Stop here"]
    record = block["rescue"][0]["ansible.builtin.set_fact"]["cassandra_op_result"]
    stop = block["rescue"][2]["ansible.builtin.fail"]["msg"]
    failed = {"inventory_hostname": "node1", "ansible_failed_task": {"name": "Set the read-ahead"},
              "ansible_failed_result": {"msg": "timeout"}}
    assert render(record, failed) == "OS settings FAILED: timeout"
    assert render(stop, failed).startswith("Stopped at node1 (Set the read-ahead): no config was written")
    # a node stopped because another one failed (ansible-core 2.17+ rescues it too): not said failed
    assert render(record, {}) == "OS settings not finished: the run stopped at another node"
    assert render(stop, {"inventory_hostname": "node2"}) == "Stopped with the node that failed."
    follows = apply_os["vars"]["_cassandra_linux_restart_follows"]
    for todo, then, expected in ((True, "restart", True), (True, "none", False), (False, "none", False)):
        assert render(follows, {"cassandra_apply_config_todo": todo, "cassandra_apply_config_then": then}) is expected


def test_the_role_s_restart_hint_left_to_the_restart_that_follows():
    disks = load("roles", "cassandra_linux", "tasks", "disks_summary.yml")
    keep = [t for t in disks if t.get("name") == "Keep how the data disks are tuned"][0]
    info = keep["ansible.builtin.set_fact"]["_cassandra_disk_summary"]["info"]
    variables = {"_cassandra_disk_plan": {}, "_cassandra_data_lvm_here": False, "_lvm_by_udev": [], "_lvm_refused": [],
                 "_cassandra_disk_lvm_window": [], "cassandra_data_lvchange_restart": True, "_lv_sectors": "8",
                 "_cassandra_disk_changes_seen": [{"what": "ra"}], "_cassandra_linux_check": False,
                 "cassandra_data_running": {"stdout": "running"}}
    hint = "optional: restart Cassandra to read the files it has open with the new read-ahead"
    assert render(info, dict(variables, _cassandra_linux_restart_follows=False)) == [hint]
    assert render(info, dict(variables, _cassandra_linux_restart_follows=True)) == []


def test_a_node_with_os_settings_only_is_not_reached_until_they_are_applied():
    nothing = FIND["tasks"][TASKS.index("Nothing to do on this node")]["ansible.builtin.set_fact"]["cassandra_op_result"]
    assert render(nothing, {"cassandra_apply_config_os_live": [SYSCTL]}) == "not done (the run stopped before it)"
    assert render(nothing, {"cassandra_apply_config_os_live": []}) == "nothing to apply"


def test_the_role_s_check_mode_also_when_applied_to_it():
    flag = load("roles", "cassandra_linux", "vars", "main.yml")["_cassandra_linux_check"]
    for check, compare, expected in ((True, False, True), (False, True, True), (False, False, False)):
        assert render(flag, {"ansible_check_mode": check, "_cassandra_linux_compare": compare}) is expected
    for name in ("os.yml", "disks.yml", "disks_find.yml", "disks_apply.yml", "disks_summary.yml", "report.yml", "main.yml"):
        with open(os.path.join(TOP, "roles", "cassandra_linux", "tasks", name), encoding="utf-8") as f:
            assert "ansible_check_mode" not in f.read(), name


def test_the_disk_warnings_said_under_the_node():
    notes = NOTE["ansible.builtin.set_fact"]["cassandra_apply_config_notes"]
    variables = {"cassandra_config_newer_files": [], "_newer": [], "_as_started": [], "_pending": False, "_running": True,
                 "_then": "none", "_os": [],
                 "_cassandra_config_dir_notes": [], "_cassandra_disk_summary": {"warnings": ["tuned: not switched"]},
                 "_stopped": False, "_timesync": False, "_no_unit": [], "_keep_missing": [], "_unit_failed": False, "_todo": False,
                 "_unit_secret": "", "_cql_warning": [], "_outside_warning": [], "_log_dirs_warned": []}
    assert render(notes, variables) == ["WARNING  data disks: tuned: not switched"]


# the role, run again and again by apply_config on running nodes: what it reports must be what it does

def test_swap_entries_removed_by_type_as_counted():
    import re
    tasks = load("roles", "cassandra_linux", "tasks", "os.yml")
    remove = [t for t in tasks if t.get("name") == "Remove swap partitions"][0]["ansible.builtin.lineinfile"]
    fstab = {"UUID=1 none swap sw 0 0": True, "/dev/mapper/rhel-swap swap swap defaults 0 0": True,
             "/swapfile none swap sw": True, "# UUID=2 none swap sw 0 0": False, "UUID=3 /mnt/swap ext4 defaults 0 2": False,
             "UUID=4 / xfs defaults 0 0": False}
    for line, removed in fstab.items():
        assert bool(re.search(remove["regexp"], line)) is removed, line
    assert remove["state"] == "absent"
    snapshot = load("roles", "cassandra_linux", "tasks", "snapshot.yml")[0]["ansible.builtin.shell"]
    assert """awk '$1 !~ /^#/ && $3 == "swap"' /etc/fstab""" in snapshot


@pytest.mark.parametrize("active, used, available, expected", [
    ("1", "100", "1000", True), ("1", "600", "1000", False), ("0", "0", "1000", False)])
def test_swap_turned_off_only_when_it_fits_in_memory(active, used, available, expected):
    decide = load("roles", "cassandra_linux", "tasks", "snapshot.yml")[-1]["ansible.builtin.set_fact"]["_cassandra_linux_swapoff"]
    before = {"swap|active": active, "swap|used": used, "mem|available": available}
    assert render(decide, {"_cassandra_linux_before": before}) is expected


@pytest.mark.parametrize("todo, check, before, expected", [
    (False, False, "not done (the run stopped before it)", "OS settings applied"),
    (False, True, "not done (the run stopped before it)", "OS settings would be applied (--check: nothing was changed)"),
    (True, False, "not done (the run stopped before it)", "not done (the run stopped before it), its OS settings applied"),
    (True, True, "not done (the run stopped before it)", "not done (the run stopped before it)")])
def test_the_result_said_if_a_node_fails_later(todo, check, before, expected):
    task = [t for t in OS_PLAY["tasks"] if t.get("name") == "Note the OS settings applied and the result"][0]["ansible.builtin.set_fact"]
    assert render(task["cassandra_op_result"], {"cassandra_apply_config_todo": todo, "ansible_check_mode": check,
                                                "cassandra_op_result": before}) == expected


@pytest.mark.parametrize("live, swapoff, said", [(True, False, True), (True, True, False), (None, None, False)])
def test_swap_left_on_said_under_the_node_once(live, swapoff, said):
    notes = NOTE["ansible.builtin.set_fact"]["cassandra_apply_config_notes"]
    variables = {"cassandra_config_newer_files": [], "_newer": [], "_as_started": [], "_pending": False, "_running": True,
                 "_then": "none", "_os": [],
                 "_cassandra_config_dir_notes": [], "_cassandra_linux_before": {"swap|active": "1"},
                 "_stopped": False, "_timesync": False, "_no_unit": [], "_keep_missing": [], "_unit_failed": False, "_todo": False,
                 "_unit_secret": "", "_cql_warning": [], "_outside_warning": [], "_log_dirs_warned": []}
    if live is not None:  # (not set on a node with cassandra_linux_manage false)
        variables.update({"_cassandra_linux_live": live, "_cassandra_linux_swapoff": swapoff})
    warned = [n for n in render(notes, variables) if n.startswith("WARNING  swap left on")]
    assert bool(warned) is said
    tasks = load("roles", "cassandra_linux", "tasks", "os.yml")
    role_says = [t for t in tasks if t.get("name") == "Say swap is left on"][0]
    assert "not _cassandra_linux_swap_said | default(false) | bool" in role_says["when"]


@pytest.mark.parametrize("nodes, said", [
    # (the plan's tense: what the run does; audit round 8)
    ([dict(todo=True, then="restart")], ["one node at a time, the cluster checked before and after each: n1",
                                         "Cassandra restart: n1"]),
    # (no general no-restart sentence: each node's own reason is on its outcome line; audit round 8)
    ([dict(todo=False, os=True, then="none")], ["at once: n1"]),
    ([dict(todo=True, then="none")], ["at once: n1"]),
    # a start is one node at a time too, never "at once"; a Cassandra stopped and left so: said, no JVM line
    ([dict(todo=True, then="restart"), dict(todo=True, then="start")],
     ["one node at a time, the cluster checked before and after each: n1, n2", "Cassandra restart: n1",
      "Cassandra start (not running now): n2"]),
    ([dict(todo=True, then="write")], ["at once: n1", "Cassandra stopped, left stopped: n1"]),
    # a firewall change: one node at a time, the cluster checked around each
    ([dict(todo=True, then="none", firewall=True)], ["one node at a time, the cluster checked before and after each: n1"]),
    ([dict(todo=False, then="none")], []),
    ([dict(todo=True, then="restart"), dict(todo=True, then="none")],
     ["at once: n2", "one node at a time, the cluster checked before and after each: n1", "Cassandra restart: n1"])])
def test_what_happens_says_the_order(nodes, said):
    # (2026-11-25) WHAT HAPPENS, before the question and in the --check recap: at once or one node at a time, the
    # restarts; why a node is not restarted: on its own outcome line
    from ansible_collections.community.cassandra.plugins.filter.cassandra_apply_config import _happens_facts
    assert _happens_facts([dict(n, name="n%d" % (i + 1)) for i, n in enumerate(nodes)]) == said
    screen = FIND["tasks"][TASKS.index("Show the plan and confirm the run")]
    assert "intro" not in screen["vars"]["cassandra_screen"]
    assert "cassandra_apply_config_happens" in str(screen["vars"]["cassandra_screen"]["sections"])


# time sync (chrony, timesyncd) installed or started under a running Cassandra: a restart, its window

TIMESYNC = {"item": "chronyd", "before": "inactive", "after": "active", "timesync": True}


def test_time_sync_under_a_running_cassandra_is_a_restart():
    facts = note([TIMESYNC, SYSCTL], clock=["ahead=-0.25", "source=chronyd -Q"], full=True)
    assert facts["cassandra_apply_config_todo"] in (True, "True") and facts["cassandra_apply_config_then"] == "restart"
    assert facts["cassandra_apply_config_timesync"] in (True, "True")
    assert facts["cassandra_apply_config_why"] == "time sync"
    # shown with the others, applied live but the time sync
    assert facts["cassandra_apply_config_os"] == [TIMESYNC, SYSCTL]
    assert facts["cassandra_apply_config_os_live"] == [SYSCTL]
    assert facts["cassandra_apply_config_notes"] == ["clock 0.250 s behind its time source (chronyd -Q)"]
    # its clock ahead: writes with future timestamps
    notes = note([TIMESYNC], clock=["ahead=1.5", "source=chrony"])[3]
    assert notes[0] == "clock 1.500 s ahead of its time source (chrony)" and notes[1].startswith("WARNING  clock ahead")
    # a normal skew: no warning
    assert note([TIMESYNC], clock=["ahead=0.004", "source=chrony"])[3] == ["clock 0.004 s ahead of its time source (chrony)"]
    assert note([TIMESYNC])[3] == ["clock offset to its time source not readable"]
    # Cassandra not running: applied with the others, nothing restarted
    stopped = note([TIMESYNC], running=False, full=True)
    assert stopped["cassandra_apply_config_then"] == "write" and stopped["cassandra_apply_config_os_live"] == [TIMESYNC]
    assert stopped["cassandra_apply_config_todo"] in (False, "False")


def test_a_node_stopped_for_its_time_sync_is_started_by_the_resumed_run():
    facts = note([], running=False, clock=["mark=yes"], resume=True, full=True)
    assert facts["cassandra_apply_config_then"] == "start" and facts["cassandra_apply_config_todo"] in (True, "True")
    assert facts["cassandra_apply_config_notes"] == ["stopped by an interrupted run in its restart window: started once written"]
    # an empty mark (an earlier version's) or one naming it: its clock let sync before the start
    assert facts["cassandra_apply_config_resumed_stop"] in (False, "False")
    assert note([], running=False, clock=["mark=yes", "mark_timesync=yes"], resume=True,
                full=True)["cassandra_apply_config_resumed_stop"] in (True, "True")
    # not resumed: as any node stopped (left stopped); running: the mark alone changes nothing
    assert note([], running=False, clock=["mark=yes"])[:2] == (False, "write")
    # ... but said, with the way to start it
    assert note([], running=False, clock=["mark=yes"])[3] == [
        "WARNING  stopped by an interrupted run in its restart window: left stopped; to start it, run again with"
        " -e cassandra_rolling_resume=true"]
    assert note([], clock=["mark=yes"], resume=True)[:2] == (False, "none")


def test_the_restart_window_reuses_the_restart():
    tasks = load_tasks(os.path.join(TOP, "roles", "cassandra_operation", "tasks", "action_restart.yml"))
    names = [t["name"] for t in tasks]
    assert names.index("Drain the node") < names.index("Apply the OS settings with Cassandra stopped") \
        < names.index("Restart it and wait until it has joined")
    window = tasks[names.index("Apply the OS settings with Cassandra stopped")]
    assert window["ansible.builtin.include_tasks"] == "os_window.yml"
    # its own include vars: not facts another restart of the same run (rolling_restart...) would read
    assert window["when"] == ["_cassandra_restart_timesync | default(false) | bool or _cassandra_restart_disks | default(false) | bool",
                              "not ansible_check_mode"]
    action = load("roles", "cassandra_operation", "tasks", "action_apply_config.yml")
    anames = [t["name"] for t in action]
    restart = action[anames.index("Drain and restart the node")]
    assert restart["vars"] == {"_cassandra_restart_timesync": "{{ cassandra_apply_config_timesync | default(false) }}",
                               "_cassandra_restart_disks": "{{ cassandra_apply_config_disks_window | default([]) | length > 0 }}",
                               "_cassandra_exporter_check_left": "not stopped (left running as it is); the config written"
                                                                 " applies at its next start",
                               # (a newer release of its series: its package, Cassandra stopped)
                               "_cassandra_service_while_stopped": "{{ 'apply_config_window.yml' if"
                                                                   " cassandra_apply_config_release | default(false) | bool"
                                                                   " else '' }}"}
    # a node started (not restarted): the same window before its start
    before = action[anames.index("Start the time sync before Cassandra starts")]
    assert before["ansible.builtin.include_tasks"] == "os_window.yml"
    assert before["vars"] == {"_cassandra_timesync_wait_only": "{{ not cassandra_apply_config_timesync | default(false) | bool }}"}
    assert "cassandra_apply_config_resumed_stop | default(false) | bool" in str(before["when"])
    assert anames.index("Start the time sync before Cassandra starts") < anames.index("Start the node and wait until it has joined")
    forget = action[-1]
    assert forget["ansible.builtin.file"] == {"path": "/run/cassandra-apply-config.restart", "state": "absent"}
    assert "cassandra_apply_config_then | default('restart') in ['restart', 'start']" in forget["when"]
    window_tasks = load("roles", "cassandra_operation", "tasks", "os_window.yml")
    win, report_ts, report_disks = window_tasks
    steps = [t["name"] for t in win["block"]]
    # (the disks before the time sync: a clock it steps would date the profile tuned is to load again ahead)
    assert steps == ["Mark the node stopped by this run", "Stop Cassandra", "Check no Cassandra JVM still runs",
                     "Load the cassandra_config defaults", "Apply the disk settings left to the restart",
                     "Say what the disk settings left undone", "Install and start the time sync",
                     "Let the clock sync", "Say the clock is not synced yet"]
    assert win["block"][6]["ansible.builtin.include_role"] == {"name": "community.cassandra.cassandra_linux",
                                                               "tasks_from": "timesync.yml"}
    # the node an interrupted run stopped there: only its clock let sync
    for i in (0, 1):
        assert win["block"][i]["when"] == "not _cassandra_timesync_wait_only | default(false) | bool"
    assert win["block"][6]["when"] == ["_timesync | bool", "not _cassandra_timesync_wait_only | default(false) | bool"]
    assert win["block"][7]["when"] == "_timesync | bool or _cassandra_timesync_wait_only | default(false) | bool"
    # a failure: Cassandra started again (not left down, also drained when its stop failed), the mark removed, the
    # run stopped; not a second JVM next to one the unit did not start
    assert [t["name"] for t in win["rescue"]] == ["Look for a Cassandra JVM", "Start Cassandra again, without them",
                                                  "Forget the mark of the stop", "Stop the run"]
    again = win["rescue"][1]
    assert again["vars"] == {"cassandra_service_state": "restarted", "_cassandra_storage_mode_checked": True}
    for jvm, checked, expected in ((1, None, True), (0, None, True), (0, "failed", False), (1, "ok", True)):
        variables = {"cassandra_service_window_jvm": {"rc": jvm}}
        if checked:
            variables["cassandra_service_window_no_jvm"] = {"failed": checked == "failed", "rc": 1 if checked == "failed" else 0}
        assert render(win["vars"]["_restart"], variables) is expected, (jvm, checked)
    assert again["when"] == "_restart | bool"
    # its own report file (the OS settings applied at once have cassandra_linux's), written once it went well
    assert report_ts["vars"]["cassandra_change_report_role"] == "cassandra_linux_timesync"
    assert report_disks["vars"]["cassandra_change_report_role"] == "cassandra_linux_disks"
    # the OS play leaves it to that window, its items not taken for this run's
    apply_os = [t for t in OS_PLAY["tasks"] if "block" in t][0]["block"][1]
    assert apply_os["vars"]["_cassandra_linux_timesync_later"] == "{{ cassandra_apply_config_timesync_later }}"
    os_tasks = load("roles", "cassandra_linux", "tasks", "os.yml")
    sync = [t for t in os_tasks if t.get("name") == "Time sync"][0]
    assert sync["ansible.builtin.include_tasks"] == "timesync.yml"
    # (cassandra_linux_timesync false: none of its tasks, nor its items in the report below)
    assert sync["when"] == ["not _cassandra_linux_timesync_later | default(false) | bool", "cassandra_linux_timesync | bool"]
    report = load("roles", "cassandra_linux", "tasks", "report.yml")
    for name in ("Add the time sync package to the change list", "Add the time sync service to the change list"):
        compare = [t for t in report if t.get("name") == name][0]
        assert compare["when"][0] == "not _cassandra_linux_timesync_later | default(false) | bool"
        assert compare["when"][-1] == "cassandra_linux_timesync | bool"
    # the change report without apply_config's mark
    items = [t for t in report if t.get("name") == "Report"][0]["vars"]["cassandra_change_report_items"]
    assert render(items, {"_cassandra_linux_items": [TIMESYNC]}) == [{"item": "chronyd", "before": "inactive", "after": "active"}]
    assert render(items, {"_cassandra_linux_items": [dict(TIMESYNC, service=True)]}) == [
        {"item": "chronyd", "before": "inactive", "after": "active"}]
    # the service's item marked as one (apply_config's view labels it "service chronyd")
    service = [t for t in report if t.get("name") == "Add the time sync service to the change list"][0]
    assert "'timesync': true, 'service': true}" in service["ansible.builtin.set_fact"]["_cassandra_linux_items"]


def test_a_time_sync_that_cannot_start_or_only_to_enable_is_no_restart():
    # a unit whose condition fails here (timesyncd in a container): it would never start, left out and said
    package = {"item": "package chrony", "before": "absent", "after": "present", "timesync": True}
    facts = note([package, TIMESYNC, SYSCTL], clock=["condition=no"], full=True)
    assert facts["cassandra_apply_config_then"] == "none" and facts["cassandra_apply_config_os"] == [SYSCTL]
    assert facts["cassandra_apply_config_notes"] == ["chronyd cannot run here (the condition of its unit): left as it is"]
    # nor touched live by the role
    assert facts["cassandra_apply_config_timesync_later"] in (True, "True")
    assert note([TIMESYNC, SYSCTL], full=True)["cassandra_apply_config_timesync_later"] in (True, "True")
    assert note([SYSCTL], full=True)["cassandra_apply_config_timesync_later"] in (False, "False")
    # running already, only to enable: live
    enable = dict(TIMESYNC, before="active")
    facts = note([enable], full=True)
    assert facts["cassandra_apply_config_then"] == "none" and facts["cassandra_apply_config_os_live"] == [enable]


def test_a_node_started_anyway_gets_its_time_sync_before_its_start():
    variables = dict(running=False, full=True)
    # its unit failed and its config changes: started once written, its time sync before
    failed = note([TIMESYNC], changes=["cassandra.yaml"], unit="failed", **variables)
    assert failed["cassandra_apply_config_then"] == "start" and failed["cassandra_apply_config_timesync"] in (True, "True")
    # its unit failed, nothing else to apply: not started for it, its time sync applied live (Cassandra not running)
    alone = note([TIMESYNC], unit="failed", **variables)
    assert alone["cassandra_apply_config_todo"] in (False, "False") and alone["cassandra_apply_config_timesync"] in (False, "False")
    # stopped on purpose: its time sync applied live (Cassandra not running), left stopped
    assert note([TIMESYNC], changes=["cassandra.yaml"], **variables)["cassandra_apply_config_then"] == "write"
    resumed = note([TIMESYNC], clock=["mark=yes"], resume=True, **variables)
    assert resumed["cassandra_apply_config_then"] == "start" and resumed["cassandra_apply_config_timesync"] in (True, "True")
    assert resumed["cassandra_apply_config_os_live"] == []


def test_a_mark_left_by_a_run_stopped_after_the_start_is_removed():
    forget = FIND["tasks"][TASKS.index("Forget a mark of a restart done")]
    assert forget["ansible.builtin.file"] == {"path": "/run/cassandra-apply-config.restart", "state": "absent"}
    assert "not ansible_check_mode" in forget["when"] and "_cassandra_preflight_running | default(true) | bool" in forget["when"]


def test_the_clock_read(tmp_path):
    import subprocess
    script = FIND["tasks"][TASKS.index("Read the clock and the mark of a restart in progress")]["ansible.builtin.shell"]

    def fake(name, body):
        (tmp_path / name).write_text("#!/bin/sh\n%s\n" % body)
        (tmp_path / name).chmod(0o755)

    def run(service="chronyd"):
        env = {"PATH": "%s:/usr/bin:/bin" % tmp_path, "CASSANDRA_TIMESYNC": service}
        return subprocess.run(["bash", "-c", script], env=env, capture_output=True, text=True, check=False).stdout.split()

    def systemctl(load, result, stamp):
        fake("systemctl", "printf 'LoadState=%s\\nConditionResult=%s\\nConditionTimestampMonotonic=%s\\n'" % (load, result, stamp))

    # its condition failed at a start: said; not found, or never started since boot ("no", timestamp 0): not
    systemctl("loaded", "no", "8459838")
    fake("chronyc", "exit 1")
    assert run() == ["condition=no"]
    for unit in (("not-found", "no", "0"), ("loaded", "no", "0"), ("loaded", "yes", "123")):
        systemctl(*unit)
        assert run() == [], unit
    # chronyc tracking: its Leap status after its System time, as chrony prints them
    fake("chronyc", "echo 'Reference ID    : C0A80001'; echo 'System time     : 0.512000 seconds fast of NTP time';"
                    " echo 'Leap status     : Normal'")
    assert run() == ["ahead=0.512000", "source=chrony"]
    # chrony not synced yet: its 0 is no offset
    fake("chronyc", "echo 'Reference ID    : 00000000 ()'; echo 'System time     : 0.000000000 seconds slow of NTP time';"
                    " echo 'Leap status     : Not synchronised'")
    assert run() == []
    fake("chronyc", "exit 1")
    fake("chronyd", "echo 'System clock wrong by -0.300000 seconds (ignored)'")
    assert run() == ["ahead=0.3", "source=chronyd", "-Q"]
    # no time sync to start: nothing read (no timedatectl either: it would start timesyncd through D-Bus)
    assert run("") == []
    assert "timedatectl" not in script


def test_the_reason_of_the_restart_is_said():
    from ansible_collections.community.cassandra.plugins.filter.cassandra_apply_config import cassandra_apply_config_outcomes
    nodes = [{"name": "n1", "todo": True, "then": "restart", "why": "time sync"}, {"name": "n2", "todo": True, "then": "restart"}]
    assert cassandra_apply_config_outcomes(nodes, plan=True) == [
        "n1  write + restart (time sync)", "n2  write + restart"]
    # under --check: would
    assert cassandra_apply_config_outcomes(nodes, plan=True, check=True)[0] == "n1  would apply, then restart (time sync)"


def test_the_jvm_check_does_not_find_its_own_shell():
    # pgrep -f reads the command line of a shell running it too: run with no shell
    win = load("roles", "cassandra_operation", "tasks", "os_window.yml")[0]
    for task in (win["block"][2], win["rescue"][0]):
        assert task["ansible.builtin.command"] == {"argv": ["pgrep", "-f", "org.apache.cassandra.service.CassandraDaemon"]}
    assert win["block"][2]["failed_when"] == "cassandra_service_window_no_jvm.rc != 1"  # a pgrep error: not known, stop
    # a node left down keeps its mark: the resume the message says starts it
    forget = [t for t in win["rescue"] if t["name"] == "Forget the mark of the stop"][0]
    assert forget["when"] == "_restart | bool"
    assert "cassandra_rolling_resume=true" in win["rescue"][-1]["ansible.builtin.fail"]["msg"]
    assert win["rescue"][0]["failed_when"] is False


# what cassandra_linux's disk tuning leaves to the restart of a running Cassandra (a tuned profile switch or reload,
# lvchange): compared with a reason (restart), done in the node's restart window

TUNED = {"item": "tuned profiles", "before": "virtual-guest", "after": "virtual-guest cassandra-disks",
         "restart": "tuned profile"}
# (the profile itself written live: tuned reads it at the switch)
TUNED_FILE = {"item": "/etc/tuned/cassandra-disks/tuned.conf", "before": "absent or different", "after": "present"}
LVM = {"item": "LVM read-ahead vg_data/cassandra (sectors)", "before": "8192", "after": "8", "restart": "LVM read-ahead"}


def test_a_tuned_profile_or_lvm_left_to_the_restart_is_a_restart_with_its_reason():
    facts = note([TUNED_FILE, TUNED, SYSCTL], full=True)
    assert facts["cassandra_apply_config_todo"] in (True, "True") and facts["cassandra_apply_config_then"] == "restart"
    assert facts["cassandra_apply_config_why"] == "tuned profile"
    # shown with the others, applied live but the switch (the restart window does it)
    assert facts["cassandra_apply_config_os"] == [TUNED_FILE, TUNED, SYSCTL]
    assert facts["cassandra_apply_config_os_live"] == [TUNED_FILE, SYSCTL]
    assert facts["cassandra_apply_config_disks_window"] == [TUNED]
    # no "read-ahead set live" note: it restarts
    assert note([RA, LVM])[1:] == ("restart", [RA, LVM], [])
    both = note([LVM, TIMESYNC, TUNED], full=True)
    assert both["cassandra_apply_config_why"] == "time sync, LVM read-ahead, tuned profile"
    assert both["cassandra_apply_config_os_live"] == []
    # live changes alone (the opt-out leaves no reason: the role says it in a WARNING): not restarted
    assert note([RA, SYSCTL])[:2] == (False, "none")


def test_a_node_not_running_gets_them_live():
    # (the role does them at once then; a reason left from an odd state is no restart either)
    facts = note([TUNED], running=False, full=True)
    assert facts["cassandra_apply_config_then"] == "write" and facts["cassandra_apply_config_disks_window"] == []
    assert facts["cassandra_apply_config_os_live"] == [TUNED]


def test_the_os_play_leaves_them_to_the_window_the_plan_said():
    apply_os = [t for t in OS_PLAY["tasks"] if "block" in t][0]["block"][1]
    window = apply_os["vars"]["_cassandra_linux_restart_window"]
    assert render(window, {"cassandra_apply_config_disks_window": [TUNED]}) is True
    # anything found since the plan: not done, said (no window planned for it)
    assert render(window, {"cassandra_apply_config_disks_window": []}) is False


def test_the_window_runs_the_disk_tuning_again_with_cassandra_stopped():
    win = load("roles", "cassandra_operation", "tasks", "os_window.yml")[0]
    steps = dict((t["name"], t) for t in win["block"])
    disks = steps["Apply the disk settings left to the restart"]
    assert disks["ansible.builtin.include_role"] == {"name": "community.cassandra.cassandra_linux", "tasks_from": "disks.yml"}
    assert disks["when"] == steps["Load the cassandra_config defaults"]["when"] == "_disks | bool"
    assert steps["Load the cassandra_config defaults"]["ansible.builtin.include_role"] == {
        "name": "community.cassandra.cassandra_config", "tasks_from": "defaults.yml", "public": True}
    names = [t["name"] for t in win["block"]]
    assert names.index("Check no Cassandra JVM still runs") < names.index("Apply the disk settings left to the restart")
    assert render(win["vars"]["_disks"], {"_cassandra_restart_disks": True}) is True
    assert render(win["vars"]["_disks"], {}) is False
    # the time sync only for a time sync: a window for the disks alone neither installs it nor waits for the clock
    assert render(win["vars"]["_timesync"], {"cassandra_apply_config_timesync": False}) is False
    clock = steps["Let the clock sync"]["when"]
    assert render("{{ %s }}" % clock, {"_timesync": False}) is False
    assert render("{{ %s }}" % clock, {"_timesync": False, "_cassandra_timesync_wait_only": True}) is True
    said = steps["Say the clock is not synced yet"]["when"]
    assert render("{{ %s }}" % said, {"cassandra_service_clock_sync": {"skipped": True}}) is False
    # what tuned-adm or lvchange refused: said, Cassandra started all the same
    say = steps["Say what the disk settings left undone"]
    summary = {"warnings": ["lvchange failed on vg/data: its read-ahead is set now, kept by the udev rule",
                            "tuned-adm profile virtual-guest cassandra-disks failed: no such profile",
                            "tuned: no stable id for sdb: its profile still sets them"]}
    refused = render(say["vars"]["_refused"], {"_cassandra_disk_summary": summary})
    # (the plan said the others)
    assert refused == summary["warnings"][:2]
    assert render(say["ansible.builtin.debug"]["msg"], {"inventory_hostname": "n1", "_refused": refused}) == [
        "WARNING  n1: data disks: lvchange failed on vg/data: its read-ahead is set now, kept by the udev rule",
        "WARNING  n1: data disks: tuned-adm profile virtual-guest cassandra-disks failed: no such profile"]
    # a window for the time sync alone: nothing said of the disks (the summary left by the OS play is not this one's)
    assert say["when"] == ["_disks | bool", "_refused | length > 0"]
    # what it refuses noted, not restarted for again this boot
    assert disks["vars"] == {"_cassandra_linux_in_window": True}
    # the mark names the reasons (a resumed run waits for the clock only for a time sync)
    mark = steps["Mark the node stopped by this run"]["ansible.builtin.copy"]
    assert mark["dest"] == "/run/cassandra-apply-config.restart" and mark["content"] == "{{ _why }}\n"
    assert render(win["vars"]["_why"], {"cassandra_apply_config_why": "tuned profile"}) == "tuned profile"
    assert render(win["vars"]["_why"], {}) == "time sync"
    stop = win["rescue"][-1]["ansible.builtin.fail"]["msg"]
    assert "its tuned profile with Cassandra stopped failed (Apply the disk settings left to the restart: boom), Cassandra" \
        " started again" in " ".join(render(stop, {"inventory_hostname": "n1", "_why": "tuned profile", "_restart": True,
                                                   "ansible_failed_task": {"name": "Apply the disk settings left to the restart"},
                                                   "ansible_failed_result": {"msg": "boom"}}).split())
    # its own report
    report_ts, report = load("roles", "cassandra_operation", "tasks", "os_window.yml")[1:]
    assert report["vars"]["cassandra_change_report_items"] == "{{ _cassandra_disk_items | default([]) }}"
    assert report["when"] == "_cassandra_restart_disks | default(false) | bool"
    # a window for the disks alone: no time sync report
    assert report_ts["when"] == ["cassandra_apply_config_timesync | default(false) | bool",
                                 "not _cassandra_timesync_wait_only | default(false) | bool"]


@pytest.mark.parametrize("content, timesync", [(None, None), ("", True), ("time sync\n", True),
                                               ("time sync, tuned profile\n", True), ("tuned profile\n", None),
                                               ("LVM read-ahead\n", None)])
def test_the_mark_read_with_its_reasons(tmp_path, content, timesync):
    import subprocess
    script = FIND["tasks"][TASKS.index("Read the clock and the mark of a restart in progress")]["ansible.builtin.shell"]
    mark = tmp_path / "mark"
    if content is not None:
        mark.write_text(content)
    script = script.replace("/run/cassandra-apply-config.restart", str(mark))
    out = subprocess.run(["bash", "-c", script], env={"PATH": "/usr/bin:/bin", "CASSANDRA_TIMESYNC": ""},
                         capture_output=True, text=True, check=False).stdout.split()
    expected = ([] if content is None else ["mark=yes"]) + (["mark_timesync=yes"] if timesync else [])
    assert out == expected
    # a node an interrupted run stopped: started by the resumed run; its clock waited for only for a time sync
    facts = note([], running=False, clock=out, resume=True, full=True)
    if content is not None:
        assert facts["cassandra_apply_config_then"] == "start"
        assert (facts["cassandra_apply_config_resumed_stop"] in (True, "True")) is bool(timesync)


def test_the_restart_reasons_named_in_the_plan_and_the_recap():
    from ansible_collections.community.cassandra.plugins.filter.cassandra_apply_config import (
        cassandra_apply_config_outcomes, cassandra_apply_config_recap)
    nodes = [{"name": "n1", "todo": True, "then": "restart", "why": "LVM read-ahead, tuned profile"},
             {"name": "n2", "todo": False, "os": True, "then": "none"}]
    assert cassandra_apply_config_outcomes(nodes, plan=True)[0] == "n1  write + restart (LVM read-ahead, tuned profile)"
    done = [dict(nodes[0], done=True), dict(nodes[1], os_done=True)]
    assert "n1  applied, restarted (LVM read-ahead, tuned profile)" in "\n".join(cassandra_apply_config_recap(done))
    for play in ("Find what each node needs", "Summary"):
        assert "community.cassandra.cassandra_apply_config_nodes(hostvars" in str(PLAYS[NAMES.index(play)]), play
    from ansible_collections.community.cassandra.plugins.filter.cassandra_apply_config import cassandra_apply_config_nodes
    assert cassandra_apply_config_nodes(["n1"], {"n1": {"cassandra_apply_config_restart_why": "tuned profile"}})[0][
        "why"] == "tuned profile"


def test_a_refusal_for_a_node_down_names_the_opt_outs_for_a_disk_restart():
    task = FIND["tasks"][TASKS.index("Note whether restarts are refused while a node is not running")]
    variables = {"ansible_play_hosts": ["n1", "n2"], "hostvars": {
        "n1": {"cassandra_apply_config_todo": True, "cassandra_apply_config_then": "restart",
               "cassandra_apply_config_disks_window": [TUNED]},
        "n2": {"cassandra_apply_config_todo": False, "cassandra_apply_config_then": "write"}}}
    variables = with_apply_config_view(variables)
    for name in ("_view", "_restart", "_down", "_marked", "_late", "_early", "_failed", "_limit", "_them", "_start_rack"):
        variables[name] = render(task["vars"][name], variables)
    refused = render(task["ansible.builtin.set_fact"]["_cassandra_apply_config_refused"], variables)
    assert refused[-3:] == ["a restart for the tuned profile or the LVM read-ahead can be left for later:",
                            "    -e cassandra_linux_tuned_switch_restart=false -e cassandra_data_lvchange_restart=false",
                            "then run again."]
    # a restart for the config: no such hint
    variables["hostvars"]["n1"]["cassandra_apply_config_disks_window"] = []
    variables = with_apply_config_view(variables)
    for name in ("_view", "_restart", "_down", "_marked", "_late", "_early", "_failed", "_limit", "_them", "_start_rack"):
        variables[name] = render(task["vars"][name], variables)
    refused = render(task["ansible.builtin.set_fact"]["_cassandra_apply_config_refused"], variables)
    assert refused[-1] == "then run again." and "tuned" not in str(refused)


def test_a_start_that_waits_for_the_clock_only_says_time_sync():
    # a start that waits for the clock only (no reason given): its mark and messages say time sync
    win = load("roles", "cassandra_operation", "tasks", "os_window.yml")[0]
    assert render(win["vars"]["_why"], {"cassandra_apply_config_why": ""}) == "time sync"


def test_a_node_stopped_in_its_window_is_started_by_the_resumed_run():
    # (the question says it: "start Cassandra on")
    facts = note([TIMESYNC], running=False, clock=["mark=yes", "mark_timesync=yes"], resume=True, full=True)
    assert facts["cassandra_apply_config_then"] == "start"


def test_the_plan_says_what_a_real_run_does_in_its_order():
    # the plan and --check name each action in the order a real run does them (action_restart.yml: drain;
    # os_window.yml: stop, the disks, the time sync, the wait for the clock; then the start), never an outcome
    package = {"item": "package chrony", "before": "absent", "after": "present", "timesync": True}
    assert note([TIMESYNC], full=True)["cassandra_apply_config_steps"] == [
        "drain and stop Cassandra", "start chronyd", "wait up to 2m for clock sync", "start Cassandra"]
    assert note([package, TIMESYNC], changes=["cassandra.yaml"], full=True)["cassandra_apply_config_steps"] == [
        "write the config", "drain and stop Cassandra", "install chrony", "start chronyd", "wait up to 2m for clock sync",
        "start Cassandra"]
    assert note([TUNED, LVM, TIMESYNC], full=True)["cassandra_apply_config_steps"] == [
        "drain and stop Cassandra", "switch the tuned profile", "set the LVM read-ahead (lvchange)", "start chronyd",
        "wait up to 2m for clock sync", "start Cassandra"]
    # a config change alone: the restart as action_restart.yml does it (drained first)
    assert note([], changes=["cassandra.yaml"], full=True)["cassandra_apply_config_steps"] == [
        "write the config", "drain and restart Cassandra"]
    # no restart, no start: the usual words
    assert note([RA], full=True)["cassandra_apply_config_steps"] == []
    # the order of os_window.yml itself: the disks, then the time sync, then the wait (its own timeout: 24 x 5 s)
    win = load("roles", "cassandra_operation", "tasks", "os_window.yml")[0]["block"]
    names = [t["name"] for t in win]
    assert (names.index("Stop Cassandra") < names.index("Apply the disk settings left to the restart")
            < names.index("Install and start the time sync") < names.index("Let the clock sync"))
    wait = win[names.index("Let the clock sync")]
    assert "seq 1 24" in wait["ansible.builtin.shell"] and "sleep 5" in wait["ansible.builtin.shell"]
    assert "chronyc -n waitsync" in wait["ansible.builtin.shell"]
    # the restart's reason, for the recap after a real run: short
    assert note([TIMESYNC], full=True)["cassandra_apply_config_restart_why"] == "time sync"


def test_each_node_says_its_own_reason_for_no_restart():
    # (audit round 8) a node whose only change applies live says its own reason, never "keeps what it read until its
    # next restart"; a node with no reason of its own says that, for itself only
    from ansible_collections.community.cassandra.plugins.filter.cassandra_apply_config import (
        cassandra_apply_config_happens, cassandra_apply_config_recap)
    nodes = [{"name": "node1", "todo": True, "then": "none", "kept_running": ["jmxremote.password: read at each JMX login"]},
             {"name": "node2", "todo": True, "then": "none",
              "kept_running": ["the exporter rules: reloaded at its next scrape"]},
             {"name": "node3", "todo": True, "then": "none"},
             {"name": "node4", "todo": True, "then": "restart"}]
    from ansible_collections.community.cassandra.plugins.filter.cassandra_apply_config import SAME_JVM_ARGUMENTS
    # (round 9) a proof with other reasons: all of them said under --check too; an OS-only node its own
    nodes += [{"name": "node5", "todo": True, "then": "none",
               "kept_running": [SAME_JVM_ARGUMENTS, "the exporter jar: loaded at the next start"]},
              {"name": "node6", "todo": True, "then": "none",
               "kept_running": [SAME_JVM_ARGUMENTS, "jmxremote.password: read at each JMX login"]},
              {"name": "node7", "todo": True, "then": "none",
               "kept_running": ["an owner, group or mode: read at start", SAME_JVM_ARGUMENTS]},
              {"name": "node8", "todo": False, "os": True, "then": "none"}]
    nodes = [dict(n, done=True, os_done=True) for n in nodes]  # (the --check recap: each one's run as checked)
    for lines in (cassandra_apply_config_happens(nodes, width=200),
                  cassandra_apply_config_recap(nodes, check=True, diff=["WOULD CHANGE", "x"], width=200)):
        said = [" ".join(line.split()) for line in lines]
        assert not [line for line in said if line.startswith("no restart")], said
        assert "node1 write, no restart (jmxremote.password: read at each JMX login)" in said or \
            "node1 would apply, no restart (jmxremote.password: read at each JMX login)" in said, said
        assert [line for line in said if line.startswith("node2 ") and "reloaded at its next scrape" in line], said
        assert [line for line in said if line.startswith("node3 ") and "keeps what it read until its next restart"
                in line], said
        assert not [line for line in said if line.startswith(("node1", "node2")) and "keeps what it read" in line]
        text = " ".join(said)
        assert "(%s; the exporter jar: loaded at the next start)" % SAME_JVM_ARGUMENTS in text, said
        assert "(%s; jmxremote.password: read at each JMX login)" % SAME_JVM_ARGUMENTS in text, said
        assert "(an owner, group or mode: read at start; %s)" % SAME_JVM_ARGUMENTS in text, said
        assert [line for line in said if line.startswith("node8 ") and "OS settings, live" in line], said


def test_what_happens_fits_79_columns_on_a_wide_terminal(monkeypatch):
    # (audit round 8) WHAT HAPPENS as WILL CHANGE: the terminal's width, 79 at most
    from ansible_collections.community.cassandra.plugins.filter import cassandra_apply_config as ac
    monkeypatch.setattr(ac, "terminal_width", lambda: 200)
    nodes = [{"name": "cass-prod-eu-west-%02d.example.internal" % i, "todo": True, "done": True,
              "then": "restart" if i % 2 else "none"} for i in range(1, 13)]
    for lines in (ac.cassandra_apply_config_happens(nodes, width="terminal", margin=2),
                  ac.cassandra_apply_config_recap(nodes, check=True, diff=["WOULD CHANGE", "x"], width="terminal")):
        assert [line for line in lines if len(line) > 79 and not line.startswith("CHECK")] == [], lines

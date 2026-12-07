from __future__ import (absolute_import, division, print_function)
__metaclass__ = type

# cassandra_config refuses, before writing anything, a dir of logback.xml (the audit file's, system.log's,
# debug.log's) the account Cassandra runs as cannot write in, or cannot create when it is missing, in a run that
# changes logback.xml: logback would not open the file and its events would be lost, Cassandra starting all the
# same. A run that leaves logback.xml as it is warns instead. drift's compare notes it (said in its WORTH A LOOK, the
# nodes not in sync), as change_seeds' look (its seeds applied) and upgrade's stopped node (its preflight phase
# refuses it).

import os
import pwd

import pytest
import yaml

from ansible_collections.community.cassandra.plugins.filter.cassandra_apply_config import cassandra_apply_config_warnings
from ansible_collections.community.cassandra.plugins.filter.cassandra_screen import _warning as screen_warning
from ansible_collections.community.cassandra.plugins.filter.cassandra_log_dirs import (
    cassandra_log_dirs, cassandra_log_dirs_refused, cassandra_log_dirs_stop, cassandra_log_dirs_to_read,
    cassandra_log_dirs_unwritable)
from ansible_collections.community.cassandra.plugins.plugin_utils import cassandra_worth_a_look as look
from ansible_collections.community.cassandra.tests.unit.collection_filters import load_collection_filters
from ansible_collections.community.cassandra.plugins.filter.cassandra_drift import (cassandra_drift_log_dirs_stop,
                                                                                    cassandra_drift_screen,
                                                                                    cassandra_drift_sync)
from ansible_collections.community.cassandra.tests.unit.helpers import TOP, fake_command, path_with, render_with
from ansible_collections.community.cassandra.tests.unit.roles.config_reader import config_read
from ansible_collections.community.cassandra.tests.unit.task_files import find_task, load_tasks

load_collection_filters()

ROLE = os.path.join(TOP, "roles", "cassandra_config")
TASKS = load_tasks(os.path.join(ROLE, "tasks", "main.yml"))
with open(os.path.join(ROLE, "vars", "main.yml"), encoding="utf-8") as f:
    ROLE_VARS = yaml.safe_load(f)
REFUSE = find_task(TASKS, "Refuse log dirs Cassandra cannot write in")
WARN = find_task(TASKS, "Warn of log dirs Cassandra cannot write in, logback.xml left as it is")
LOOK = find_task(TASKS, "Look for a system keyspace, and into Cassandra's directories")
NOTE = find_task(TASKS, "Note what was found in the directories")
AS_ROOT = os.geteuid() == 0


def log_dirs(**variables):
    """_cassandra_config_log_dirs as the role renders it."""
    variables = dict({"cassandra_log_audit_file": True, "cassandra_log_audit_dir": "${cassandra.logdir}/audit",
                      "cassandra_log_system_dir": "${cassandra.logdir}", "cassandra_log_debug_dir": "${cassandra.logdir}",
                      "cassandra_log_dir": "/var/log/cassandra", "cassandra_config_keep_files": [],
                      "cassandra_config_template_overrides": {},
                      "_cassandra_config_logback_log_dir": ROLE_VARS["_cassandra_config_logback_log_dir"]}, **variables)
    return render_with(ROLE_VARS["_cassandra_config_log_dirs"], variables)


def test_the_dirs_checked():
    # ${cassandra.logdir}: the log dir the role's unit gives Cassandra (cassandra-env.sh's)
    assert log_dirs() == [["cassandra_log_audit_dir", "/var/log/cassandra/audit"],
                          ["cassandra_log_system_dir", "/var/log/cassandra"], ["cassandra_log_debug_dir", "/var/log/cassandra"]]
    # the audit file off: its dir is not written
    assert log_dirs(cassandra_log_audit_file=False, cassandra_log_system_dir="/srv/logs/") == [
        ["cassandra_log_system_dir", "/srv/logs"], ["cassandra_log_debug_dir", "/var/log/cassandra"]]
    # the unit's CASSANDRA_LOG_DIR wins over cassandra-env.sh's
    assert log_dirs(cassandra_service_environment={"CASSANDRA_LOG_DIR": "/srv/log"})[0] == [
        "cassandra_log_audit_dir", "/srv/log/audit"]
    # a unit the role leaves (or another start): its log dir is not known, an explicit path is checked
    for kept in ({"cassandra_service_unit_manage": False}, {"cassandra_service_start": "sysv"},
                 {"cassandra_service_environment": {"CASSANDRA_LOG_DIR": "$HOME/log"}}):
        assert log_dirs(cassandra_log_audit_dir="/srv/audit", **kept) == [["cassandra_log_audit_dir", "/srv/audit"]]
    # another property, a relative path: not checked
    assert log_dirs(cassandra_log_audit_dir="${cassandra.home}/audit", cassandra_log_system_dir="logs",
                    cassandra_log_debug_dir="/srv/debug") == [["cassandra_log_debug_dir", "/srv/debug"]]
    # logback.xml kept on the node, or your own template: not the role's dirs
    assert log_dirs(cassandra_config_keep_files=["logback.xml"]) == []
    assert log_dirs(cassandra_config_template_overrides={"logback.xml": "/x/logback.xml.j2"}) == []


def test_dirs_the_role_creates_in_this_run_are_not_read():
    dirs = [["cassandra_log_audit_dir", "/var/log/cassandra/audit"], ["cassandra_log_system_dir", "/var/log/cassandra"],
            ["cassandra_log_debug_dir", "/var/log/cassandra"]]
    assert cassandra_log_dirs_to_read(dirs, []) == ["/var/log/cassandra/audit", "/var/log/cassandra"]
    # the log dir missing: made by the role as the account, logback then makes audit/ in it
    assert cassandra_log_dirs_to_read(dirs, ["/var/log/cassandra/"]) == []
    assert cassandra_log_dirs_to_read(dirs, ["/var/log/cass"]) == ["/var/log/cassandra/audit", "/var/log/cassandra"]
    # the task's: the dirs read missing
    made = {"results": [{"item": "/d1", "stat": {"exists": True}}, {"item": "/var/log/cassandra", "stat": {"exists": False}}]}
    assert render_with(LOOK["vars"]["_made"], {"cassandra_config_dirs": made}) == ["/var/log/cassandra"]
    assert NOTE["vars"]["_made"] == LOOK["vars"]["_made"]


def test_the_answers_mapped_back_to_the_variables():
    dirs = [["cassandra_log_audit_dir", "/srv/audit"], ["cassandra_log_system_dir", "/srv/logs"],
            ["cassandra_log_debug_dir", "/srv/logs"]]
    answers = [{"tried": "/srv", "exists": False, "rc": 1}, {"tried": "/srv/logs", "exists": True, "rc": 0}]
    assert cassandra_log_dirs_unwritable(dirs, [], answers, "cass2", "dba") == [
        dict({"variable": "cassandra_log_audit_dir", "path": "/srv/audit", "tried": "/srv", "exists": False, "dir": True}, user="cass2", group="dba")]
    answers[1]["rc"] = 1
    assert [e["variable"] for e in cassandra_log_dirs_unwritable(dirs, [], answers)] == [
        "cassandra_log_audit_dir", "cassandra_log_system_dir", "cassandra_log_debug_dir"]
    # not tried (no such account, no runuser): nothing said
    assert cassandra_log_dirs_unwritable(dirs, [], [dict(a, rc=None) for a in answers]) == []
    # the task's
    fact = NOTE["ansible.builtin.set_fact"]["_cassandra_config_log_dirs_unwritable"]
    assert render_with(fact, {"_cassandra_config_log_dirs": dirs, "_made": ["/srv/logs"], "_read": {"logs": answers[:1]},
                              "_cassandra_config_perm_settings": {"user": "cassandra", "user_group": "cassandra"}}) == [
        dict({"variable": "cassandra_log_audit_dir", "path": "/srv/audit", "tried": "/srv", "exists": False, "dir": True}, user="cassandra", group="cassandra")]


def read_logs(paths, user, env=None):
    return config_read({"step": "dirs", "system": [], "tries": [], "foreign": [], "user": user, "logs": paths},
                       env)["logs"]


@pytest.mark.skipif(AS_ROOT, reason="the account's own test, not runuser's")
def test_a_failure_of_the_command_is_no_answer(tmp_path):
    # the command failing (runuser's own error: PAM, groups...) says something: not tried, never "cannot write"
    fake_command(tmp_path / "bin", "test", "#!/bin/sh\necho 'runuser: cannot set groups' >&2\nexit 1\n")
    env = dict(os.environ, PATH=path_with(tmp_path / "bin"))
    assert read_logs([str(tmp_path)], str(os.getuid()), env)[0]["rc"] is None
    fake_command(tmp_path / "bin", "test", "#!/bin/sh\nexit 1\n")  # (test's own no: nothing said)
    assert read_logs([str(tmp_path)], str(os.getuid()), env)[0]["rc"] == 1


@pytest.mark.skipif(AS_ROOT, reason="root writes in any dir")
def test_the_node_tries_the_dir_or_its_nearest_parent_as_the_account(tmp_path):
    me = pwd.getpwuid(os.getuid()).pw_name
    (tmp_path / "ok").mkdir()
    (tmp_path / "ro").mkdir(mode=0o500)
    (tmp_path / "file").write_text("x")
    (tmp_path / "link").symlink_to(tmp_path / "gone")
    try:
        for user in (me, str(os.getuid())):  # (a name, or a uid)
            assert read_logs([str(tmp_path / "ok"), str(tmp_path / "ok/a/b"), str(tmp_path / "ro"), str(tmp_path / "ro/audit"),
                              str(tmp_path / "file"), str(tmp_path / "link/audit")], user) == [
                {"tried": str(tmp_path / "ok"), "exists": True, "dir": True, "rc": 0},
                # missing: logback makes it, and its parents, in the nearest dir there
                {"tried": str(tmp_path / "ok"), "exists": False, "dir": True, "rc": 0},
                {"tried": str(tmp_path / "ro"), "exists": True, "dir": True, "rc": 1},
                {"tried": str(tmp_path / "ro"), "exists": False, "dir": True, "rc": 1},
                {"tried": str(tmp_path / "file"), "exists": True, "dir": False, "rc": 1},  # not a dir
                # a broken link: logback cannot make it
                {"tried": str(tmp_path / "link"), "exists": False, "dir": False, "rc": 1}]
        # another account, not root here: not tried; no such account: not tried
        ok = {"tried": str(tmp_path / "ok"), "exists": True, "dir": True, "rc": None}
        assert read_logs([str(tmp_path / "ok")], "root") == [ok]
        assert read_logs([str(tmp_path / "ok")], "no-such-account-x") == [ok]
    finally:
        (tmp_path / "ro").chmod(0o700)


UNWRITABLE = [{"variable": "cassandra_log_audit_dir", "path": "/srv/audit", "tried": "/srv", "exists": False, "dir": True},
              {"variable": "cassandra_log_system_dir", "path": "/data/logs", "tried": "/data/logs", "exists": True,
               "dir": True}]


def refusal(found, **variables):
    variables = dict({"inventory_hostname": "node1", "_cassandra_config_log_dirs_unwritable": found,
                      "_cassandra_config_perm_settings": {"user": "cassandra", "user_group": "cassandra"}}, **variables)
    variables.update(_said=render_with(REFUSE["vars"]["_said"], variables), _nl="\n")
    return render_with(REFUSE["ansible.builtin.fail"]["msg"], variables).split("\n")


def test_the_stop_says_why_and_the_way_out():
    assert refusal(UNWRITABLE[:1]) == [
        "REFUSED  cassandra_config  node1  nothing was changed",
        "  cassandra_log_audit_dir: /srv/audit is missing",
        "  cassandra cannot create it: it cannot write in /srv",
        "  Cassandra would not write audit.log there: its events would be lost.",
        "  WAY OUT  Choose one:",
        "    1. Make it a dir of cassandra on node1, then run again:",
        "       (umask 022 && install -d -o cassandra -g cassandra -m 0750 /srv/audit)",
        "    2. Or set cassandra_log_audit_dir to a dir cassandra can write in, then run",
        "       again.",
        "  A running Cassandra whose logback.xml stays as it is writes audit.log there",
        "    only after its next restart."]
    lines = refusal(UNWRITABLE)
    assert lines[1:6] == ["  cassandra_log_audit_dir: /srv/audit is missing",
                          "  cassandra cannot create it: it cannot write in /srv",
                          "  cassandra_log_system_dir: cassandra cannot write in /data/logs",
                          "  Cassandra would not write audit.log and system.log there: their events would",
                          "    be lost."]
    assert "    1. Make each a dir of cassandra on node1, then run again:" in lines
    assert "       chown cassandra:cassandra /data/logs" in lines and "       chmod u+rwx /data/logs" in lines
    assert all(len(line) <= 79 for line in lines)
    # the account the unit runs Cassandra as
    lines = refusal(UNWRITABLE[1:], _cassandra_config_perm_settings={"user": "cass2", "user_group": "dba"})
    assert "       chown cass2:dba /data/logs" in lines


def test_refused_unless_the_caller_only_notes_it():
    def runs(task, **variables):
        variables = dict({"_cassandra_config_log_dirs_unwritable": UNWRITABLE, "_cassandra_config_initialized": True,
                          "_cassandra_config_changes": ["cassandra.yaml", "logback.xml"]}, **variables)
        return all(render_with("{{ %s }}" % w, variables) is True for w in task["when"])

    # create_cluster, add_node (a new node: logback.xml written), upgrade's preview...: refused where the run changes
    # logback.xml
    assert runs(REFUSE) and runs(REFUSE, _cassandra_config_log_dirs_refuse=True) and not runs(WARN)
    assert not runs(REFUSE, _cassandra_config_log_dirs_unwritable=[])
    # logback.xml left as it is: a WARNING, nothing refused
    assert not runs(REFUSE, _cassandra_config_changes=["cassandra.yaml"])
    assert runs(WARN, _cassandra_config_changes=["cassandra.yaml"])
    assert not runs(WARN, _cassandra_config_changes=[], _cassandra_config_log_dirs_unwritable=[])
    # a blank node (create_cluster, add_node): its first start reads logback.xml, refused even when it is the same
    assert runs(REFUSE, _cassandra_config_changes=[], _cassandra_config_initialized=False)
    assert not runs(WARN, _cassandra_config_changes=[], _cassandra_config_initialized=False)
    # apply_config's and drift's compare, change_seeds' look, upgrade's stopped node: noted only
    for changes in (["logback.xml"], []):
        assert not runs(REFUSE, _cassandra_config_log_dirs_refuse=False, _cassandra_config_changes=changes)
        assert not runs(WARN, _cassandra_config_log_dirs_refuse=False, _cassandra_config_changes=changes)


def test_the_role_s_warning_says_the_way_out():
    variables = {"inventory_hostname": "node1", "_nl": "\n",
                 "_cassandra_config_log_dirs_unwritable": [dict(UNWRITABLE[0], user="cassandra", group="cassandra")]}
    lines = render_with(WARN["ansible.builtin.debug"]["msg"], variables).split("\n")
    assert lines == [
        "WARNING  node1: a dir of logback.xml Cassandra cannot write in",
        "  cassandra_log_audit_dir: /srv/audit is missing",
        "  cassandra cannot create it: it cannot write in /srv",
        "  Cassandra cannot create or roll audit.log there: its events can be",
        "    lost.",
        "  Not refused: this run leaves logback.xml as it is.",
        "  WAY OUT  Choose one:",
        "    1. Make it a dir of cassandra on node1:",
        "       (umask 022 && install -d -o cassandra -g cassandra -m 0750 \\",
        "         /srv/audit)",
        "    2. Or set cassandra_log_audit_dir to a dir cassandra can write in.",
        "  A running Cassandra writes audit.log there only after its next",
        "    restart."]
    assert all(len(line) <= 79 - 9 for line in lines[1:])


def test_who_only_notes_it():
    with open(os.path.join(TOP, "playbooks", "apply_config.yml"), encoding="utf-8") as f:
        compare = find_task(yaml.safe_load(f), "Compare the config")
    # apply_config's compare: refused once for the cluster after it (drift's compare: said by drift)
    assert compare["vars"]["_cassandra_config_log_dirs_refuse"] is False
    with open(os.path.join(TOP, "playbooks", "change_seeds.yml"), encoding="utf-8") as f:
        seeds = find_task(yaml.safe_load(f), "Look for other config differences")
    assert seeds["vars"]["_cassandra_config_log_dirs_refuse"] is False
    # upgrade's node, stopped then (its preflight phase refuses it, its config preview)
    upgrade = find_task(load_tasks(os.path.join(TOP, "roles", "cassandra_operation", "tasks", "action_upgrade.yml")),
                        "Write the target series' config")
    assert upgrade["vars"]["_cassandra_config_log_dirs_refuse"] is False
    with open(os.path.join(TOP, "playbooks", "upgrade.yml"), encoding="utf-8") as f:
        preview = find_task(yaml.safe_load(f), "Show the target config (nothing is written)")
    assert "_cassandra_config_log_dirs_refuse" not in preview["vars"]
    # apply_config's window: the config written again with Cassandra stopped (its compare refused before)
    window = find_task(load_tasks(os.path.join(TOP, "roles", "cassandra_operation", "tasks", "apply_config_window.yml")),
                       "Write the config again")
    assert window["vars"]["_cassandra_config_log_dirs_refuse"] is False
    # update_java: the node's Java switched already when its config is written
    java = find_task(load_tasks(os.path.join(TOP, "roles", "cassandra_operation", "tasks", "action_update_java.yml")),
                     "Write the config")
    assert java["vars"]["_cassandra_config_log_dirs_refuse"] is False
    # apply_config's write, node by node: its compare refused or warned before (audit: the WARNING said again)
    write = find_task(load_tasks(os.path.join(TOP, "roles", "cassandra_operation", "tasks", "action_apply_config.yml")),
                      "Write the config")
    assert write["vars"]["_cassandra_config_log_dirs_refuse"] is False


def test_drift_says_it_worth_a_look():
    found = look.findings({"n1": {}, "n2": {}, "n3": {"cassandra_user": "cass2"}}, logs={
        "n1": UNWRITABLE[:1], "n2": UNWRITABLE[:1], "n3": UNWRITABLE[:1]})
    assert [(f.what, f.nodes, f.id) for f in found] == [
        ("cassandra_log_audit_dir /srv/audit: missing, cassandra cannot create it in /srv", ["n1", "n2"], ""),
        ("cassandra_log_audit_dir /srv/audit: missing, cass2 cannot create it in /srv", ["n3"], "")]
    assert found[0].why == ["Cassandra would not write audit.log there: its events would be lost"]
    assert found[0].todo == ["make it a dir of cassandra on these nodes:",
                             "(umask 022 && install -d -o cassandra -g cassandra -m 0750 \\", "  /srv/audit)",
                             "or set cassandra_log_audit_dir to a dir cassandra can write in",
                             "a running Cassandra whose logback.xml stays as it is writes audit.log there only after its next"
                             " restart",
                             "until the dir is fixed, apply_config refuses a run that changes logback.xml"]
    found = look.findings({"n1": {}}, logs={"n1": UNWRITABLE[1:]})
    assert found[0].what == "cassandra_log_system_dir /data/logs: cassandra cannot write in it"
    assert found[0].todo[1:3] == ["chown cassandra:cassandra /data/logs", "chmod u+rwx /data/logs"]
    lines = look.lines(found, ", ".join)
    assert "             chown cassandra:cassandra /data/logs" in lines
    assert all(len(line) <= 79 for line in lines)
    assert look.findings({"n1": {}}, logs={}) == [] and look.findings({"n1": {}}) == []


def test_drift_s_commands_paste_as_they_are():
    # a command of 67 to 72 characters: within the stop's line, not within a "to do:" one: laid out for it, never
    # wrapped there
    for path in ("/srv/x/debug", "/srv/cassandra/a-much-longer-name-of-the-audit-dir"):
        found = look.findings({"n1": {}}, logs={"n1": [dict(UNWRITABLE[0], path=path)]})
        lines = look.lines(found, ", ".join)
        todo = [line[13:] for line in lines[[i for i, line in enumerate(lines) if line.startswith("    to do:")][0]:]]
        commands = todo[1:todo.index("or set cassandra_log_audit_dir to a dir cassandra can write in")]
        assert all(len(line) <= 79 for line in lines if path not in line)
        assert all(c.endswith(" \\") for c in commands[:-1]) and commands[-1].endswith(path + ")")
        assert " ".join(c.rstrip(" \\").strip() for c in commands) == (
            "(umask 022 && install -d -o cassandra -g cassandra -m 0750 %s)" % path)


def test_drift_says_a_path_that_is_no_dir():
    entry = {"variable": "cassandra_log_debug_dir", "path": "/srv/x/debug", "tried": "/srv/x", "exists": False,
             "dir": False}
    found = look.findings({"n1": {}}, logs={"n1": [entry]})
    assert found[0].what == "cassandra_log_debug_dir /srv/x/debug: /srv/x is not a dir"
    assert look.log_dir_what(dict(entry, tried="/srv/x/debug"), "cassandra") == "cassandra_log_debug_dir /srv/x/debug: not a dir"
    assert found[0].todo == ["set cassandra_log_debug_dir to a dir cassandra can write in",
                             "a running Cassandra whose logback.xml stays as it is writes debug.log there only after its next"
                             " restart",
                             "until the dir is fixed, apply_config refuses a run that changes logback.xml"]
    assert cassandra_drift_log_dirs_stop({"n1": [entry]}, {}) == [
        "cassandra_log_debug_dir /srv/x/debug: /srv/x is not a dir (n1)",
        "WAY OUT  set it to a dir the account Cassandra runs as can write in (WORTH A LOOK says how), then run again."]
    # one not a dir, one to make: each fixed as WORTH A LOOK says
    assert cassandra_drift_log_dirs_stop({"n1": [entry, UNWRITABLE[0]]}, {})[-1] == (
        "WAY OUT  fix each (WORTH A LOOK says how), then run again.")


def test_drift_passes_the_compare_s_notes():
    with open(os.path.join(TOP, "playbooks", "drift.yml"), encoding="utf-8") as f:
        drift = yaml.safe_load(f)
    play = [p for p in drift if p.get("name") == "Drift"][0]
    logs = render_with(play["vars"]["_logs"], {"_nodes": ["n1", "n2", "n3"], "hostvars": {
        "n1": {"_cassandra_config_log_dirs_unwritable": UNWRITABLE[:1], "_cassandra_config_changes": ["logback.xml"]},
        "n2": {"_cassandra_config_log_dirs_unwritable": UNWRITABLE[1:], "_cassandra_config_changes": []}, "n3": {}}})
    # WORTH A LOOK says both; apply_config refuses where it changes logback.xml, warns elsewhere
    assert logs == {"all": {"n1": UNWRITABLE[:1], "n2": UNWRITABLE[1:]}, "refused": {"n1": UNWRITABLE[:1]},
                    "warned": {"n2": UNWRITABLE[1:]}}
    work = find_task(play, "Work out the drift")["ansible.builtin.set_fact"]
    assert "logs=_logs.all" in work["_cassandra_drift_screen"] and "logs=_logs.all" in work["_cassandra_drift_report"]
    variables = {"_logs": logs, "_nodes": ["n1", "n2", "n3"], "hostvars": {}, "_cassandra_drift_values": {}}
    assert render_with(play["vars"]["_warned"], variables) == [
        "cassandra_log_system_dir /data/logs: cassandra cannot write in it (n2)",
        "WAY OUT  make it a dir the account Cassandra runs as can write in (WORTH A LOOK says how)."]
    assert render_with(play["vars"]["_refused"], variables) == [
        "cassandra_log_audit_dir /srv/audit: missing, cassandra cannot create it in /srv (n1)",
        "WAY OUT  make it a dir the account Cassandra runs as can write in (WORTH A LOOK says how), then run again."]


def test_the_commands_paste_as_they_are():
    found = [{"variable": "cassandra_log_audit_dir", "path": "/srv/my audit", "tried": "/srv", "exists": False}]
    lines = refusal(found)
    at = lines.index("       (umask 022 && install -d -o cassandra -g cassandra -m 0750 \\")
    assert lines[at + 1] == "         '/srv/my audit')"
    # too long for a line: a path a line, each line but the last ending " \\" (no line wrapped in between)
    long = "/srv/cassandra/a-rather-long-name-for-the-audit-files-of-this-node"
    lines = refusal([{"variable": "cassandra_log_audit_dir", "path": long, "tried": "/srv", "exists": False},
                     {"variable": "cassandra_log_system_dir", "path": long + "2", "tried": long + "2", "exists": True}])
    at = lines.index("       (umask 022 && install -d -o cassandra -g cassandra -m 0750 \\")
    assert lines[at + 1] == "         %s)" % long
    assert lines[at + 2:at + 6] == ["       chown cassandra:cassandra \\", "         %s2" % long,
                                    "       chmod u+rwx \\", "         %s2" % long]
    assert all(len(line) <= 79 for line in lines if long not in line)


def test_a_path_that_is_no_dir():
    found = [{"variable": "cassandra_log_audit_dir", "path": "/srv/audit", "tried": "/srv/audit", "exists": True,
              "dir": False}]
    assert refusal(found)[1:] == [
        "  cassandra_log_audit_dir: /srv/audit is not a dir",
        "  Cassandra would not write audit.log there: its events would be lost.",
        "  WAY OUT  Set cassandra_log_audit_dir to a dir cassandra can write in, then",
        "    run again.",
        "  A running Cassandra whose logback.xml stays as it is writes audit.log there",
        "    only after its next restart."]


def test_drift_says_apply_config_would_stop():
    # not IN SYNC while apply_config refuses: its refusal said there, how to fix it in WORTH A LOOK
    refused = cassandra_drift_log_dirs_stop({"n1": UNWRITABLE[:1], "n2": UNWRITABLE[:1]}, {"n1": {}, "n2": {}})
    assert refused == ["cassandra_log_audit_dir /srv/audit: missing, cassandra cannot create it in /srv (n1, n2)",
                       "WAY OUT  make it a dir the account Cassandra runs as can write in (WORTH A LOOK says how),"
                       " then run again."]
    lines = cassandra_drift_sync([{"name": "n1", "compared": True}, {"name": "n2", "compared": True}], refused=refused,
                                 screen=True)
    assert lines[0] != "IN SYNC" and "  apply_config would stop before any change:" in lines
    assert cassandra_drift_log_dirs_stop({}, {}) == []


def test_drift_not_in_sync_where_apply_config_only_warns():
    # logback.xml in sync, a log dir Cassandra cannot write in: not in sync, apply_config would warn, not stop
    warned = cassandra_drift_log_dirs_stop({"n1": UNWRITABLE[1:]}, {"n1": {}}, warned=True)
    nodes = [{"name": "n1", "compared": True}, {"name": "n2", "compared": True}]
    lines = cassandra_drift_sync(nodes, warned=warned, screen=True)
    assert lines[0] == "NOT IN SYNC  a log dir Cassandra cannot write in"
    assert "  apply_config would warn (it leaves logback.xml as it is):" in lines
    assert "  apply_config would stop before any change:" not in lines
    assert lines[-2:] == ["    WAY OUT  make it a dir the account Cassandra runs as can write in (WORTH A",
                          "      LOOK says how)."]
    assert cassandra_drift_sync(nodes, screen=True)[0] == "IN SYNC"


def test_drift_does_not_say_in_sync_of_the_warned_node():
    # e2e: "d13l-n1, d13l-n2  in sync" under NOT IN SYNC, which d13l-n2's log dir caused (operator-eye review)
    warned = cassandra_drift_log_dirs_stop({"n2": UNWRITABLE[1:]}, {"n2": {}}, warned=True)
    nodes = [{"name": "n1", "compared": True}, {"name": "n2", "compared": True}]
    lines = cassandra_drift_sync(nodes, warned=warned, screen=True, warned_nodes={"n2": UNWRITABLE[1:]})
    assert lines[1:3] == ["  n2  config files in sync; a log dir Cassandra cannot write in", "  n1  in sync"]
    # the screen too (audit: only the report's section had it), a stopped node said so
    sections = {"screen": {"nodes": 2, "between": [], "stock": [], "align": [], "health": []}, "look": []}
    nodes[1]["then"] = "write"  # (left stopped)
    screen = cassandra_drift_screen(sections, nodes, warned=warned, cluster="c1", warned_nodes={"n2": []})
    at = screen.index("  n2  config files in sync; a log dir Cassandra cannot write in, Cassandra not")
    assert screen[at + 1] == "      running"
    with open(os.path.join(TOP, "playbooks", "drift.yml"), encoding="utf-8") as f:
        play = yaml.safe_load(f)
    for name in ("Show the drift", "Work out the drift"):
        task = find_task(play, name)
        assert "warned_nodes=_logs.warned" in yaml.safe_dump(task), name


def test_a_cassandra_env_the_role_does_not_write_leaves_the_log_dir_unknown():
    for kept in ({"cassandra_config_keep_files": ["cassandra-env.sh"]},
                 {"cassandra_config_template_overrides": {"cassandra-env.sh": "/x/env.j2"}}):
        assert log_dirs(cassandra_log_audit_dir="/srv/audit", **kept) == [["cassandra_log_audit_dir", "/srv/audit"]]


def test_a_path_that_is_no_dir_with_one_to_make():
    # the way out's first choice fixes both: the dir to make, and the variable whose path is no dir
    no_dir = {"variable": "cassandra_log_debug_dir", "path": "/srv/x/d", "tried": "/srv/x", "exists": False,
              "dir": False}
    lines = refusal([no_dir, UNWRITABLE[0]])
    assert lines[1:4] == ["  cassandra_log_debug_dir: /srv/x is not a dir",
                          "  cassandra_log_audit_dir: /srv/audit is missing",
                          "  cassandra cannot create it: it cannot write in /srv"]
    at = lines.index("    1. Make it a dir of cassandra on node1, then run again:")
    assert lines[at + 1:at + 3] == ["       (umask 022 && install -d -o cassandra -g cassandra -m 0750 /srv/audit)",
                                    "       and set cassandra_log_debug_dir to a dir cassandra can write in"]


def stop(hostvars):
    """apply_config's refusal, as its task renders it (the sources' refusal none here)."""
    with open(os.path.join(TOP, "playbooks", "apply_config.yml"), encoding="utf-8") as f:
        refuse = find_task(yaml.safe_load(f), "Refuse what a source does not give, and log dirs Cassandra cannot write in")
    variables = {"ansible_play_hosts": list(hostvars), "hostvars": hostvars, "_nl": "\n",
                 "_cluster": "prod", "_cassandra_apply_config_compare_only": False}
    for name in ("_sources", "_logs", "_said"):  # (in the order they use each other)
        variables[name] = render_with(refuse["vars"][name], variables)
    assert all(render_with("{{ %s }}" % w, variables) is True for w in refuse["when"])
    assert refuse["run_once"] is True
    return render_with(refuse["ansible.builtin.fail"]["msg"], variables).split("\n")


def noted(*found, **account):
    """A node's facts after apply_config's compare: the log dirs noted; its logback.xml changed by the run unless
    logback=False."""
    return {"_cassandra_config_log_dirs_unwritable": [dict(e, user=account.get("user", "cassandra"),
                                                           group=account.get("group", "cassandra")) for e in found],
            "_cassandra_config_changes": ["logback.xml"] if account.get("logback", True) else ["cassandra.yaml"]}


def test_apply_config_refuses_once_for_the_cluster():
    # the same dir on node1..node3: one stop, the nodes said once a fact, one way out
    lines = stop({"node1": noted(UNWRITABLE[0]), "node2": noted(UNWRITABLE[0]), "node3": noted(UNWRITABLE[0]),
                  "node4": {}})
    assert lines == [
        "REFUSED  apply_config  prod  nothing was changed",
        "  cassandra_log_audit_dir: /srv/audit is missing on node1..node3",
        "  cassandra cannot create it: it cannot write in /srv",
        "  Cassandra would not write audit.log there: its events would be lost.",
        "  WAY OUT  Choose one:",
        "    1. Make it a dir of cassandra on node1..node3, then run again:",
        "       (umask 022 && install -d -o cassandra -g cassandra -m 0750 /srv/audit)",
        "    2. Or set cassandra_log_audit_dir to a dir cassandra can write in, then run",
        "       again.",
        "  A running Cassandra whose logback.xml stays as it is writes audit.log there",
        "    only after its next restart."]
    # nodes that differ: grouped by what they have, each group's commands under its nodes
    lines = stop({"node1": noted(UNWRITABLE[0]), "node2": noted(UNWRITABLE[0]), "node3": noted(UNWRITABLE[1])})
    assert lines[1:5] == ["  cassandra_log_audit_dir: /srv/audit is missing on node1, node2",
                          "  cassandra cannot create it: it cannot write in /srv",
                          "  cassandra_log_system_dir: cassandra cannot write in /data/logs on node3",
                          "  Cassandra would not write audit.log and system.log there: their events would"]
    at = lines.index("    1. Make each a dir of cassandra on its nodes, then run again:")
    assert lines[at + 1:at + 6] == ["       on node1, node2:",
                                    "         (umask 022 && install -d -o cassandra -g cassandra -m 0750 /srv/audit)",
                                    "       on node3:",
                                    "         chown cassandra:cassandra /data/logs",
                                    "         chmod u+rwx /data/logs"]
    assert all(len(line) <= 79 for line in lines)
    # a command that fits the role's stop but not under its nodes: cut there
    long = dict(UNWRITABLE[0], path="/srv/audit-x")
    lines = stop({"node1": noted(long), "node2": noted(UNWRITABLE[1])})
    assert "         (umask 022 && install -d -o cassandra -g cassandra -m 0750 \\" in lines
    assert all(len(line) <= 79 for line in lines)
    # logback.xml left as it is on node2: not refused there (its warning: test_apply_config_warns_where_logback_stays)
    lines = stop({"node1": noted(UNWRITABLE[0]), "node2": noted(UNWRITABLE[1], logback=False)})
    assert "on node1" in lines[1] and not [line for line in lines if "node2" in line or "/data/logs" in line]
    # a blank node (never started): refused, its first start reads logback.xml
    blank = dict(noted(UNWRITABLE[0], logback=False), _cassandra_config_initialized=False)
    assert "on node1" in stop({"node1": blank})[1]
    variables = {"ansible_play_hosts": ["node1"], "hostvars": {"node1": noted(UNWRITABLE[0], logback=False)}}
    with open(os.path.join(TOP, "playbooks", "apply_config.yml"), encoding="utf-8") as f:
        refuse = find_task(yaml.safe_load(f), "Refuse what a source does not give, and log dirs Cassandra cannot write in")
    assert render_with(refuse["vars"]["_logs"], variables) == []
    # nothing noted: no stop
    with open(os.path.join(TOP, "playbooks", "apply_config.yml"), encoding="utf-8") as f:
        refuse = find_task(yaml.safe_load(f), "Refuse what a source does not give, and log dirs Cassandra cannot write in")
    assert render_with(refuse["vars"]["_logs"], {"ansible_play_hosts": ["node1"], "hostvars": {"node1": {}}}) == []


def test_no_command_on_a_dir_of_the_system():
    # /var/log given as a log dir: never made cassandra's (as cassandra_config's own owner changes), set another
    found = [{"variable": "cassandra_log_system_dir", "path": "/var/log", "tried": "/var/log", "exists": True,
              "dir": True}]
    lines = refusal(found)
    assert not [line for line in lines if "chown" in line or "chmod" in line or "install" in line]
    assert "  WAY OUT  Set cassandra_log_system_dir to a dir cassandra can write in, then" in lines
    assert look.findings({"n1": {}}, logs={"n1": found})[0].todo[0] == (
        "set cassandra_log_system_dir to a dir cassandra can write in")


def test_a_source_missing_and_log_dirs_in_one_stop():
    # each part its own way out, the second one said apart
    with open(os.path.join(TOP, "playbooks", "apply_config.yml"), encoding="utf-8") as f:
        refuse = find_task(yaml.safe_load(f), "Refuse what a source does not give, and log dirs Cassandra cannot write in")
    variables = {"_sources": ["dsbulk-1.11.2.tar.gz to install on node1", "WAY OUT  put that file there, then run again."],
                 "_logs": ["cassandra_log_audit_dir: ...", "WAY OUT  Choose one:"]}
    assert render_with(refuse["vars"]["_said"], variables) == variables["_sources"] + ["Also:"] + variables["_logs"]
    assert render_with(refuse["vars"]["_said"], dict(variables, _sources=[])) == variables["_logs"]


def test_no_dirs_no_lines():
    assert cassandra_log_dirs_refused([], "node1", "cassandra", "cassandra") == []
    assert cassandra_log_dirs("/srv/audit", "/srv/logs", "/srv/logs", not_written=["logback.xml"]) == []


def test_apply_config_warns_where_logback_stays():
    # a node whose logback.xml the run leaves as it is: its note, a WARNING of the plan, laid out as the plan does
    with open(os.path.join(TOP, "playbooks", "apply_config.yml"), encoding="utf-8") as f:
        note = find_task(yaml.safe_load(f), "Note what this node needs")
    found = dict(noted(UNWRITABLE[1], logback=False), _lines_nl="\n")
    said = render_with(note["vars"]["_log_dirs_warned"], found)
    assert len(said) == 1 and said[0].split("\n")[:2] == [
        "WARNING  a dir of logback.xml Cassandra cannot write in",
        "  cassandra_log_system_dir: cassandra cannot write in /data/logs"]
    assert render_with(note["vars"]["_log_dirs_warned"], dict(noted(UNWRITABLE[1]), _lines_nl="\n")) == []  # (refused)
    assert render_with(note["vars"]["_log_dirs_warned"], dict(noted(logback=False), _lines_nl="\n")) == []
    assert render_with(note["vars"]["_log_dirs_warned"], dict(found, _cassandra_config_initialized=False)) == []
    assert "+ _log_dirs_warned" in note["ansible.builtin.set_fact"]["cassandra_apply_config_notes"]
    text = said[0]
    warnings = cassandra_apply_config_warnings([{"name": "node1", "notes": [text]}, {"name": "node2", "notes": [text]}],
                                               blocks=True)
    lines = screen_warning(warnings[0])
    assert lines[:5] == ["WARNING  node1, node2: a dir of logback.xml Cassandra cannot write in",
                         "           cassandra_log_system_dir: cassandra cannot write in /data/logs",
                         "           Cassandra cannot create or roll system.log there: its events can be",
                         "             lost.",
                         "           Not refused: this run leaves logback.xml as it is."]
    assert "                chown cassandra:cassandra /data/logs" in lines
    assert all(len(line) <= 79 for line in lines)
    # the recap's (no plan shown): the same lines under the nodes
    assert cassandra_apply_config_warnings([{"name": "node1", "notes": [text]}]) == [{"label": "node1",
                                                                                      "text": text[9:]}]


def test_a_long_note_of_several_lines_fits_the_plan():
    # (round 1 audit: the CQL warning's lines, trimmed, went past 79 columns once laid out under the warning)
    note = ("WARNING  storage_compatibility_mode not read over CQL\n"
            + "cqlsh failed (rc 1): " + "word " * 15 + "\n"
            + "WAY OUT  check the CQL login and that cqlsh starts on the node as the user Ansible logs in as")
    lines = screen_warning(cassandra_apply_config_warnings([{"name": "node1", "notes": [note]}], blocks=True)[0])
    assert all(len(line) <= 79 for line in lines), lines
    assert lines[1].startswith("         cqlsh failed (rc 1): ")


CHECK = load_tasks(os.path.join(TOP, "roles", "cassandra_operation", "tasks", "log_dirs_check.yml"))


def checked(hostvars, run="upgrade"):
    # log_dirs_check.yml's stop and warning, once for the cluster, as rendered from the nodes' plans
    variables = {"_cassandra_log_dirs_hosts": sorted(hostvars), "_cassandra_log_dirs_run": run, "hostvars": hostvars,
                 "cassandra_cluster_name": "c1", "_nl": "\n"}
    stop, warn = find_task(CHECK, "Refuse log dirs Cassandra cannot write in"), \
        find_task(CHECK, "Warn of log dirs Cassandra cannot write in, logback.xml left as it is")
    said = render_with(stop["vars"]["_said"], variables)
    warned = render_with(warn["vars"]["_warned"], variables)
    cluster = render_with(stop["vars"]["_cluster"], dict(variables, hostvars=dict(hostvars, localhost={})))
    lines = render_with(stop["ansible.builtin.fail"]["msg"], dict(variables, _said=said, _cluster=cluster)).split(
        "\n") if said else []
    return lines, warned


def test_upgrade_and_update_java_refuse_where_logback_changes_else_warn():
    found = [dict(UNWRITABLE[1], user="cassandra", group="cassandra")]
    changed = {"_cassandra_config_log_dirs_unwritable": found, "_cassandra_config_changes": ["logback.xml"]}
    kept = {"_cassandra_config_log_dirs_unwritable": found, "_cassandra_config_changes": ["cassandra.yaml"]}
    # the same rule and messages as apply_config's: refused once for the cluster, the stop's head the run's
    lines, warned = checked({"n1": changed, "n2": changed, "n3": {}}, run="update_java")
    assert lines[0].startswith("REFUSED  update_java  c1") and "n1, n2" in "\n".join(lines)
    assert "  cassandra_log_system_dir: cassandra cannot write in /data/logs on n1, n2" in lines
    assert [line.strip() for line in lines if line.strip().startswith("WAY OUT")] == ["WAY OUT  Choose one:"]
    assert cassandra_log_dirs_stop(["n1", "n2"], {"n1": changed, "n2": changed})[0] == lines[1].strip()
    assert warned == []
    # logback.xml left as it is: a WARNING, the nodes with the same dirs together, no stop
    lines, warned = checked({"n1": kept, "n2": kept, "n3": {}})
    assert lines == []
    assert warned[0] == "WARNING  n1, n2: a dir of logback.xml Cassandra cannot write in"
    assert "  Not refused: this run leaves logback.xml as it is." in warned
    assert all(len(line) <= 79 for line in warned)
    # a blank node: refused (its first start reads it)
    lines, warned = checked({"n1": dict(kept, _cassandra_config_initialized=False), "n2": kept})
    assert "n1" in lines[1] and warned[0] == "WARNING  n2: a dir of logback.xml Cassandra cannot write in"
    # two sets of dirs: a WARNING each, a blank line between
    other = {"_cassandra_config_log_dirs_unwritable": [dict(UNWRITABLE[0], user="cassandra", group="cassandra")]}
    warned = checked({"n1": kept, "n2": other})[1]
    assert warned.count("") == 1 and warned[warned.index("") + 1].startswith("WARNING  n2: ")


def test_the_check_runs_before_any_node_is_stopped():
    plan = find_task(CHECK, "Work out what the config role would change")
    assert plan["ansible.builtin.include_role"]["tasks_from"] == "plan.yml"
    assert plan["ansible.builtin.include_role"]["apply"]["check_mode"] is True
    assert plan["vars"]["_cassandra_config_log_dirs_refuse"] is False  # (refused or warned once, after it)
    # the plan's storage mode guard left out: it would check every node of the play, not the run's (audit), the
    # playbooks' own guard checks those
    assert plan["vars"]["_cassandra_config_storage_mode_checked"] is True
    guard = find_task(TASKS, "Refuse a storage_compatibility_mode before the one Cassandra runs, or two steps after it")
    assert "not _cassandra_config_storage_mode_checked | default(false) | bool" in guard["when"]
    assert plan["vars"]["_cassandra_config_no_newsize_warning"] is True  # (said once by the run)
    # the nodes of the run only; upgrade's target series (its read refuses another series' templates without it)
    assert plan["when"] == "inventory_hostname in _cassandra_log_dirs_hosts"
    assert plan["vars"]["_cassandra_config_target_preview"] == "{{ _cassandra_log_dirs_target | default(false) }}"
    assert plan["vars"]["_cassandra_compare"] is True
    for name in ("Refuse log dirs Cassandra cannot write in",
                 "Warn of log dirs Cassandra cannot write in, logback.xml left as it is"):
        assert find_task(CHECK, name)["run_once"] is True, name  # (once for the cluster)
    # upgrade: the canary and rolling phases, on the nodes not upgraded yet, in the play before the first drain
    with open(os.path.join(TOP, "playbooks", "upgrade.yml"), encoding="utf-8") as f:
        plays = yaml.safe_load(f)
    names = [play["name"] for play in plays]
    pick = plays[names.index("Pick the nodes and their order")]
    assert names.index("Pick the nodes and their order") < names.index("Upgrade, one node at a time")
    assert pick["any_errors_fatal"] is True
    task = find_task(pick["tasks"], "Check the dirs logback.xml writes in")
    assert task["vars"] == {"_cassandra_log_dirs_hosts": "{{ _upgraded_nodes }}", "_cassandra_log_dirs_run": "upgrade",
                            "_cassandra_log_dirs_target": True}
    variables = {"groups": {"cassandra_upgrade_nodes": ["n2", "n3", "n1"]},
                 "hostvars": {"n1": {"cassandra_upgrade_done": True}, "n2": {"cassandra_upgrade_done": False},
                              "n3": {"cassandra_upgrade_done": "false"}}}
    for phase, nodes in (("canary", ["n2", "n3"]), ("rolling", ["n2", "n3"]), ("sstables", [])):
        assert render_with(pick["vars"]["_upgraded_nodes"], dict(variables, cassandra_upgrade_phase=phase)) == nodes
    defaults = find_task(pick["tasks"], "Load the role defaults")
    assert "cassandra_install" in defaults["loop"] and defaults["when"] == "_upgraded_nodes | length > 0"
    # update_java: the nodes it moves, before the question
    with open(os.path.join(TOP, "playbooks", "update_java.yml"), encoding="utf-8") as f:
        tasks = [play for play in yaml.safe_load(f) if play["name"] == "Check the Java change"][0]["tasks"]
    names = [task["name"] for task in tasks]
    assert names.index("Check the dirs logback.xml writes in") < names.index("Show the plan and confirm the run")
    task = find_task(tasks, "Check the dirs logback.xml writes in")
    assert task["vars"]["_cassandra_log_dirs_hosts"] == "{{ groups['cassandra_update_java_True'] | default([]) }}"
    assert task["when"] == "groups['cassandra_update_java_True'] | default([]) | length > 0"


def test_create_cluster_stops_every_node_on_a_refused_one():
    # a node refused in the prepare: every node stops there, none started (audit: the others went on and started);
    # the roles before the config's changed the nodes: the refusal says what holds, not "nothing was changed"
    with open(os.path.join(TOP, "playbooks", "create_cluster.yml"), encoding="utf-8") as f:
        prepare = [play for play in yaml.safe_load(f) if play["name"] == "Prepare the nodes"][0]
    assert prepare["any_errors_fatal"] is True
    given = prepare["vars"]["_cassandra_refused_left"]
    left = render_with(given, {"ansible_check_mode": False})
    assert left == "packages and OS settings applied, no Cassandra config, no node started"
    # (--check applied nothing: "nothing was changed", audit A1)
    assert render_with(given, {"ansible_check_mode": True}) == ""
    assert refusal(UNWRITABLE[:1], _cassandra_refused_left=left)[:2] == [
        "REFUSED  cassandra_config  node1", "  " + left]
    assert refusal(UNWRITABLE[:1])[0] == "REFUSED  cassandra_config  node1  nothing was changed"
    # a long host name: what it left on a line of its own, within 79 columns (audit)
    long_name = "cass-prod-dc1-n01.example.internal"
    lines = refusal(UNWRITABLE[:1], inventory_hostname=long_name, _cassandra_refused_left=left)
    assert lines[:2] == ["REFUSED  cassandra_config  " + long_name, "  " + left]
    assert all(len(line) <= 79 for line in lines)


def test_every_prepare_refusal_says_what_the_run_did():
    # (owner, 2026-12-07: create_cluster and add_node install first, then may refuse: a refusal reached after the
    # packages and the OS settings says so, never "nothing was changed")
    sites = {"cassandra_config": ["plan.yml", "apply_plan.yml", "access_plan.yml", "checks.yml"],
             "cassandra_axonops": ["main.yml"]}
    for role, files in sites.items():
        for name in files:
            with open(os.path.join(TOP, "roles", role, "tasks", name), encoding="utf-8") as f:
                text = f.read()
            calls = text.count("community.cassandra.cassandra_refused(")
            assert calls and text.count("left=_cassandra_refused_left | default('')") == calls, (role, name)
    with open(os.path.join(TOP, "playbooks", "add_node.yml"), encoding="utf-8") as f:
        plays = [play for play in yaml.safe_load(f) if play["name"] == "Prepare the new nodes, all at once"]
    block = [t for t in plays[0]["tasks"] if t["name"] == "Prepare this node"][0]["block"]
    include = [t for t in block if t["name"] == "Prepare this node"][0]
    with open(os.path.join(TOP, "playbooks", "create_cluster.yml"), encoding="utf-8") as f:
        prepare = [play for play in yaml.safe_load(f) if play["name"] == "Prepare the nodes"][0]
    assert include["vars"]["_cassandra_refused_left"] == prepare["vars"]["_cassandra_refused_left"]

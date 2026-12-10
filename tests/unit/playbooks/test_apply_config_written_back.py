from __future__ import (absolute_import, division, print_function)
__metaclass__ = type

# apply_config: a config file deleted or edited by hand on a running node, and
# written back with the content the running Cassandra started with (the record
# of its start, config_snapshot.yml) does not restart it: Cassandra runs with
# exactly that (cassandra.yaml too: its seeds reloaded, the one setting Cassandra
# re-reads from it). Never when the record is not that JVM's (another pid or start:
# a start outside the roles), when another file changes or
# a restart is pending for another one, nor when that JVM restarted between the
# plan and the write. Rendered by Ansible.

import base64
import hashlib
import json
import os

import pytest
import yaml

from ansible_collections.community.cassandra.tests.unit.playbooks.test_apply_config_permissions import (
    FIND, find, load_parts, render, with_task_vars)
from ansible_collections.community.cassandra.tests.unit.task_files import find_task, shell_script
from ansible_collections.community.cassandra.tests.unit.helpers import with_apply_config_view

AS_STARTED = find(FIND["tasks"], "Note the files written back as the running Cassandra started with them")
NOTE = find(FIND["tasks"], "Note what this node needs")
CONF = "/etc/cassandra/conf"
OPTIONS = "jvm17-server.options"
STARTED_WITH = "-Xss256k\n-XX:+UseG1GC\n"


# the variables read from the JVM's environment: bin/cassandra's passed on as they are, the Java launcher's
JVM_ENV_GREP = ("grep -E '^(JVM_EXTRA_OPTS|MX4J_ADDRESS|MX4J_PORT|CASSANDRA_HEAPDUMP_DIR|_JAVA_OPTIONS|JDK_JAVA_OPTIONS"
                "|JAVA_TOOL_OPTIONS)='")


def sha1(text):
    return hashlib.sha1(text.encode("utf-8")).hexdigest()


def needs(changes=(OPTIONS,), new=None, record=None, recorded=("42", 100.0), start=100.0, pending=False, newer=(),
          running=True, conf=CONF, target=None, full=False, kept=(), keep_files=(), **extra):
    """(then, notes) of a running node whose files in changes are written with new {name: text}; recorded:
    the JVM (pid, start) the record was written for (None: an older record, without it)."""
    new = {OPTIONS: STARTED_WITH, "cassandra.yaml": "num_tokens: 16\n"} if new is None else new
    record = {conf + "/" + OPTIONS: sha1(STARTED_WITH), conf + "/cassandra.yaml": sha1("num_tokens: 8\n")} \
        if record is None else record
    if recorded is not None:
        record = dict(record, _jvm={"pid": recorded[0], "start": recorded[1]})
    variables = {"_cassandra_config_changes": list(changes), "_cassandra_config_new": new,
                 "cassandra_conf_dir": CONF,  # (public from the compare step; the role default of cassandra_service is not seen here)
                 "cassandra_pending_snapshot": {"content": base64.b64encode(json.dumps(record).encode()).decode()},
                 "cassandra_rpm_conf_alternative": "/etc/cassandra/conf.ansible",
                 "cassandra_config_conf_target": {"stat": {"lnk_source": target}} if target else {"skipped": True},
                 "_cassandra_config_perm_changes": [], "_cassandra_config_dir_notes": [],
                 "cassandra_config_restart_pending": pending, "cassandra_config_newer_files": list(newer),
                 "_cassandra_config_kept": list(kept), "cassandra_config_keep_files": list(keep_files),
                 "_cassandra_preflight_running": running, "cassandra_apply_config_unit": {"skipped": True},
                 "cassandra_jvm": {"pid": "42", "start": "%.2f" % start} if start is not None else {}}
    variables = dict(variables, inventory_hostname="n1", **extra)
    variables = with_task_vars(AS_STARTED, variables)
    for fact in ("_cassandra_apply_config_as_started", "_cassandra_apply_config_conf_switch"):
        variables[fact] = render(AS_STARTED["ansible.builtin.set_fact"][fact], variables)
    variables = with_task_vars(NOTE, variables)
    facts = NOTE["ansible.builtin.set_fact"]
    said = (render(facts["cassandra_apply_config_then"], variables), render(facts["cassandra_apply_config_notes"], variables))
    return said + (render(facts["cassandra_apply_config_as_started"], variables),) if full else said


def test_a_file_written_back_as_the_running_cassandra_started_with_it_is_no_restart():
    assert needs() == ("none", [OPTIONS + " written back as the running Cassandra started with it: no restart for it"])
    # cassandra.yaml too (edited back by hand, the mode or a setting): no restart, its seeds reloaded at the write
    assert needs(changes=["cassandra.yaml"], new={"cassandra.yaml": "num_tokens: 8\n"}) == (
        "none", ["cassandra.yaml written back as the running Cassandra started with it: no restart for it"])
    from ansible_collections.community.cassandra.tests.unit.playbooks.test_apply_config_permissions import load
    action = load_parts("roles", "cassandra_operation", "tasks", "action_apply_config.yml")
    write = next(t for t in action if t.get("name") == "Write the config")
    reload_seeds = write["vars"]["cassandra_config_reload_seeds"]
    assert render(reload_seeds, {"cassandra_apply_config_as_started": {"files": ["cassandra.yaml"]}}) is True
    assert render(reload_seeds, {"cassandra_apply_config_as_started": {"files": [OPTIONS]}}) is False
    assert render(reload_seeds, {"cassandra_apply_config_as_started": {}}) is False
    # deleted by hand: absent now, so not pending either; edited by hand: pending, but written back
    assert needs(pending=True, newer=[OPTIONS])[0] == "none"


@pytest.mark.parametrize("case", [
    dict(new={OPTIONS: "-Xss512k\n"}),  # another content: a real change
    dict(changes=[OPTIONS, "cassandra.yaml"]),  # another file changes too
    dict(pending=True, newer=["cassandra-env.sh"]),  # a restart pending for another file
    dict(pending=True, newer=[OPTIONS, "cassandra.service"]),  # its unit changed since the start
    dict(recorded=("41", 100.0)),  # the record of another JVM: Cassandra restarted outside the roles since
    dict(recorded=("42", 60.0)),  # the same pid, another start (a reboot)
    dict(recorded=None),  # a record that does not say for which JVM (written by an earlier version)
    dict(start=None),  # the JVM's start unknown
    dict(changes=["cassandra.yaml"], new={"cassandra.yaml": "num_tokens: 4\n"}),  # cassandra.yaml, another content
    dict(target="/etc/cassandra/default.conf"),  # the conf directory itself switches (rpm alternative)
    dict(record={}),  # no record of that file (imported, seeded without it)
    dict(conf="/etc/cassandra"),  # a record of another directory
])
def test_restarted_whenever_the_running_cassandra_may_not_have_that_content(case):
    assert needs(**case)[0] == "restart"


def test_the_files_written_back_are_noted_before_the_decision():
    names = [t.get("name") for t in FIND["tasks"]]
    assert names.index("Look for a restart still pending") < names.index(AS_STARTED["name"]) \
        < names.index("Note what this node needs")


def test_the_jvm_is_checked_again_before_the_write():
    # restarted between the plan and the write (the question may wait): refused, nothing written on it
    from ansible_collections.community.cassandra.tests.unit.playbooks.test_apply_config_permissions import load
    action = load_parts("roles", "cassandra_operation", "tasks", "action_apply_config.yml")
    names = [t["name"] for t in action]
    check = action[names.index("Check the JVM a file is written back for still runs")]
    assert names.index("Check the JVM a file is written back for still runs") < names.index("Write the config")
    assert check["block"][0]["ansible.builtin.include_role"] == {"name": "community.cassandra.cassandra_config", "tasks_from": "jvm_started.yml"}
    plan = needs(full=True)[2]
    assert plan == {"files": [OPTIONS], "pid": "42", "start": "100.00", "sha1": {OPTIONS: sha1(STARTED_WITH)}}
    stop = check["block"][1]
    for jvm, ok in (({"pid": "42", "start": "100.00"}, True), ({"pid": "43", "start": "300.00"}, False),
                    ({"pid": "42", "start": "300.00"}, False), ({}, False)):
        variables = dict(stop["vars"], cassandra_apply_config_as_started=plan, cassandra_jvm=jvm)
        assert all(render("{{ %s }}" % c, variables) for c in stop["ansible.builtin.assert"]["that"]) is ok
    # restarted anyway for another file: nothing to check (the check is for the nodes left running)
    assert needs(changes=[OPTIONS, "cassandra.yaml"])[0] == "restart"
    assert "cassandra_apply_config_then | default('restart') == 'none'" in check["when"]


def test_the_files_written_back_are_checked_after_the_write():
    from ansible_collections.community.cassandra.tests.unit.playbooks.test_apply_config_permissions import load
    action = load_parts("roles", "cassandra_operation", "tasks", "action_apply_config.yml")
    names = [t["name"] for t in action]
    assert names.index("Write the config") < names.index("Check the files written back")
    check = action[names.index("Check the files written back")]
    # restarted during the write?
    read = next(t for t in check["block"] if t["name"] == "Read the running Cassandra once written")
    assert read["ansible.builtin.include_role"] == {"name": "community.cassandra.cassandra_config", "tasks_from": "jvm_started.yml"}
    stop = next(t for t in check["block"] if t["name"] == "Stop if one differs from what Cassandra started with")
    plan = needs(full=True)[2]
    same = {"pid": "42", "start": "100.00"}
    for written, jvm, ok in ((sha1(STARTED_WITH), same, True), (sha1("-Xss512k\n"), same, False), (None, same, False),
                             (sha1(STARTED_WITH), {"pid": "43", "start": "300.00"}, False)):
        results = {"results": [{"item": OPTIONS, "stat": {"exists": written is not None, "checksum": written}}
                               if written else {"item": OPTIONS, "stat": {"exists": False}}]}
        variables = dict(stop["vars"], cassandra_apply_config_as_started=plan, cassandra_apply_config_written_back=results,
                         inventory_hostname="n3", cassandra_jvm=jvm, ansible_inventory_sources=["/srv/inv/prod.yml"],
                         cassandra_hosts="prod")
        assert all(render("{{ %s }}" % c, variables) for c in stop["ansible.builtin.assert"]["that"]) is ok
        if not ok:  # the way out: a command rolling_restart takes (--limit, not cassandra_target_nodes), this inventory
            msg = render(stop["ansible.builtin.assert"]["fail_msg"], variables)
            assert "(the plan said no restart): restart it so that it runs with the inventory's config: ansible-playbook" in msg
            assert "community.cassandra.rolling_restart" in msg and "--limit n3" in msg and "/srv/inv/prod.yml" in msg, msg
            assert "cassandra_hosts=prod" in msg and "cassandra_target_nodes" not in msg, msg
    # stopped during the write: started again, then apply_config again
    results = {"results": [{"item": OPTIONS, "stat": {"exists": True, "checksum": sha1(STARTED_WITH)}}]}
    variables = dict(stop["vars"], cassandra_apply_config_as_started=plan, cassandra_apply_config_written_back=results,
                     inventory_hostname="n3", cassandra_jvm={}, ansible_inventory_sources=["/srv/inv/prod.yml"],
                     cassandra_hosts="prod", _cassandra_preflight={"cassandra_dc": "dc1", "cassandra_rack": "r2"})
    # start_rack on it alone, which checks the start (by hand, its storage_compatibility_mode would go unchecked)
    msg = render(stop["ansible.builtin.assert"]["fail_msg"], variables)
    assert msg.startswith(
        "Cassandra restarted or stopped while %s was written back (the plan said no restart): start Cassandra on it"
        " with start_rack (which checks the start first): ansible-playbook -i " % OPTIONS), msg
    assert msg.endswith("community.cassandra.start_rack -e cassandra_hosts=prod --limit n3 -e cassandra_target_dc=dc1"
                        " -e cassandra_target_rack=r2; then run apply_config again"), msg
    assert "systemctl" not in msg


def test_a_node_not_running_reads_its_files_when_it_starts():
    # stopped on purpose: written, left stopped (no JVM, nothing written back "as it started")
    then, notes = needs(running=False, start=None)
    assert then == "write" and notes == []


def test_the_play_level_tasks_use_no_role_private_default():
    # cassandra_service's defaults are seen inside its includes only (not public here): a play-level task
    # reading one fails on every node ('_cassandra_service_conf_dir' is undefined, seen in the e2e)
    for t in FIND["tasks"]:
        if any(k in t for k in ("ansible.builtin.include_role", "ansible.builtin.include_tasks", "ansible.builtin.import_role")):
            continue
        assert "_cassandra_service_" not in str(t), t.get("name")


def test_a_file_left_as_it_is_with_the_same_settings_is_no_restart():
    # a comment added by hand to the options file: cassandra_config leaves the file (same settings), so nothing
    # for Cassandra to pick up; a file kept on the operator's word (cassandra_config_keep_files) still is
    same = needs(changes=(), pending=True, newer=[OPTIONS], kept=[OPTIONS])
    assert same == ("none", [OPTIONS + " changed since the running Cassandra started, same settings: no restart for it"])
    kept = needs(changes=(), pending=True, newer=[OPTIONS], kept=[OPTIONS], keep_files=[OPTIONS])
    assert kept[0] == "restart" and kept[1][0].startswith("restart pending (" + OPTIONS)


C4 = "storage_compatibility_mode: CASSANDRA_4\n"
UPGRADING = "storage_compatibility_mode: UPGRADING\n"


def _but(case, **changed):
    """The case with some arguments changed."""
    out = dict(case)
    out.update(changed)
    return out


def test_a_file_with_the_same_settings_is_no_restart_only_when_cassandra_started_with_them():
    # UPGRADING written ahead of the node (an apply_config cut before its restart, the role run alone): the file has
    # the inventory's settings, but the running Cassandra started with CASSANDRA_4 (the record of its start):
    # written since its start, not running yet: a restart, never "same settings: no restart"
    ahead = dict(changes=(), pending=True, newer=["cassandra.yaml"], kept=["cassandra.yaml"],
                 new={"cassandra.yaml": UPGRADING}, record={CONF + "/cassandra.yaml": sha1(C4)})
    assert needs(**ahead) == ("restart", ["restart pending (cassandra.yaml changed since the running Cassandra started)"])
    # it started with the file as cassandra_config renders it, a comment added by hand since: no restart
    started = _but(ahead, record={CONF + "/cassandra.yaml": sha1(UPGRADING)})
    assert needs(**started) == (
        "none", ["cassandra.yaml changed since the running Cassandra started, same settings: no restart for it"])
    # not known what it started with: the record of another JVM, none for that file, another directory
    for case in (dict(recorded=("41", 100.0)), dict(record={}),
                 dict(record={"/etc/cassandra/cassandra.yaml": sha1(UPGRADING)})):
        assert needs(**_but(started, **case))[0] == "restart", case
    # the options file started with as written another way (same settings), a comment added since: not known to
    # be the same settings as the inventory's (only its checksum is recorded): a restart
    assert needs(changes=(), pending=True, newer=[OPTIONS], kept=[OPTIONS],
                 record={CONF + "/" + OPTIONS: sha1("-Xss256k\n-XX:+UseG1GC # by hand\n")})[0] == "restart"


def _mode_read(yaml_mode, logged=None, running="yes", more=()):
    lines = ["file=%s/cassandra.yaml" % CONF, "yaml_read=yes", "yaml=" + yaml_mode, "running=" + running] + list(more)
    return {"stdout_lines": lines + (["logged=" + logged] if logged else [])}


def test_a_storage_mode_written_ahead_of_the_node_is_restarted_without_a_record():
    # no record of its start (imported, restarted by hand): nothing pending by the files, but the mode it logged at
    # its start (CASSANDRA_4) is before its cassandra.yaml's (UPGRADING): a restart, said
    ahead = dict(changes=(), recorded=None, record={}, cassandra_version="50x",
                 cassandra_storage_mode_read=_mode_read("UPGRADING", logged="CASSANDRA_4"))
    assert needs(**ahead) == (
        "restart", ["restart pending (its cassandra.yaml has storage_compatibility_mode UPGRADING, Cassandra runs"
                    " CASSANDRA_4)"])
    # given by hand (-e cassandra_storage_mode_running) when nothing was read (its file changed since its start)
    changed = _mode_read("UPGRADING", more=("pending=yes", "changed=time"))
    assert needs(**_but(ahead, cassandra_storage_mode_read=changed, cassandra_storage_mode_running="n1:CASSANDRA_4")) == (
        "restart", ["restart pending (its cassandra.yaml has storage_compatibility_mode UPGRADING, Cassandra runs"
                    " CASSANDRA_4 as given with -e)"])
    # not against its file, unchanged since its start (the guard refuses that -e): the file tells
    assert needs(**_but(ahead, cassandra_storage_mode_read=_mode_read("UPGRADING"),
                        cassandra_storage_mode_running="n1:CASSANDRA_4")) == ("none", [])
    # it runs its file's mode, or a later one (the guards' case), or 4.x, or stopped: nothing for it
    for case in (dict(cassandra_storage_mode_read=_mode_read("UPGRADING", logged="UPGRADING")),
                 dict(cassandra_storage_mode_read=_mode_read("UPGRADING", logged="NONE")),
                 dict(cassandra_storage_mode_read=_mode_read("UPGRADING")),
                 dict(cassandra_version="41x")):
        assert needs(**_but(ahead, **case)) == ("none", []), case
    # the note of the files written after its start with no record leaves out cassandra.yaml then (it is restarted)
    # (the series as preflight recorded it: a cassandra_version left to its role default is not in hostvars)
    for base in ({"cassandra_version": "50x"}, {"_cassandra_preflight": {"cassandra_version": "50x"}}):
        for read, said in ((_mode_read("UPGRADING", logged="CASSANDRA_4"), []),
                           (_mode_read("UPGRADING", logged="UPGRADING"), ["    cassandra.yaml   group 1"])):
            lines = written_after(n1=(["cassandra.yaml"], dict(base, cassandra_storage_mode_read=read)))
            assert lines[3:4] == said, (base, lines)


def written_after(**nodes):
    """The WARNING of the files written after the start for nodes {name: their files or (files, hostvars)}, in the
    order given, with the task's own rendering."""
    say = find(FIND["tasks"], "Say which files changed since Cassandra started, with no record of the ones it started with")
    hostvars = {}
    for name, files in nodes.items():
        files, more = files if isinstance(files, tuple) else (files, {})
        hostvars[name] = dict(more, cassandra_config_unknown_files=list(files))
    variables = with_task_vars(say, {"ansible_play_hosts": list(nodes), "hostvars": hostvars})
    assert say["run_once"] is True
    return render(say["ansible.builtin.debug"]["msg"], variables).split("\n") if variables["_said"] else []


def test_the_files_written_after_the_start_said_once_for_the_run():
    # (12 near-identical blocks on a 12-node cluster, one per node, before rc6) one WARNING, a row per file, the
    # nodes in groups; "not restarted for them" read as a contradiction above a plan that restarts the node
    files = ["cassandra.yaml", "jvm-server.options", "jvm17-server.options"]
    nodes = dict(("node%d" % i, files if i < 11 else ["jvm-server.options"]) for i in range(1, 13))
    lines = written_after(**nodes)
    assert lines == [
        "WARNING  files written after Cassandra started, not by the roles",
        "  no record of the files Cassandra started with: it may run other",
        "  settings",
        "    cassandra.yaml         group 1",
        "    jvm-server.options     all",
        "    jvm17-server.options   group 1",
        " ",
        "  group 1 (10)   node1   node2   node3   node4",
        "                 node5   node6   node7   node8",
        "                 node9   node10",
        " ",
        "  No restart is planned for them alone; rolling_restart applies them.",
    ], lines
    assert all(len(line) <= 79 for line in lines), lines
    text = " ".join(line.strip() for line in lines)
    assert "not restarted for them" not in text
    # every node with the same files: one row each, "all", no group to list
    assert written_after(node1=["cassandra-env.sh"], node2=["cassandra-env.sh"]) == [
        "WARNING  files written after Cassandra started, not by the roles",
        "  no record of the files Cassandra started with: it may run other",
        "  settings",
        "    cassandra-env.sh   all",
        "  No restart is planned for them alone; rolling_restart applies them."]
    assert written_after(node1=[], node2=[]) == []


def test_logback_xml_is_said_with_its_condition():
    # (audit, rc6) logback rereads logback.xml only if the file Cassandra started with had scan="true": with no
    # record of that file, not known; listed, its condition said once
    nodes = dict(("node%d" % i, ["cassandra-env.sh", "logback.xml"]) for i in range(1, 13))
    lines = written_after(**nodes)
    assert lines == [
        "WARNING  files written after Cassandra started, not by the roles",
        "  no record of the files Cassandra started with: it may run other",
        "  settings",
        "    cassandra-env.sh   all",
        "    logback.xml        all",
        '  logback.xml: logback rereads it if Cassandra started with scan="true"',
        "  No restart is planned for them alone; rolling_restart applies them.",
    ], lines
    assert "logback.xml:" not in " ".join(written_after(node1=["cassandra-env.sh"], node2=["cassandra-env.sh"]))


def test_the_series_of_a_node_is_the_one_preflight_recorded():
    # (audit, rc6) a cassandra_version left to its role default is not in hostvars: the series of the plan's nodes
    # is _cassandra_preflight's, else the stop of a release newer than the notes says "up to ?"
    stops = find(FIND["tasks"], "Note what stops the run before any change")
    variables = {"ansible_play_hosts": ["node1"], "_owned": {}, "_ring_unread": True,
                 "hostvars": {"node1": {"_cassandra_preflight": {"cassandra_version": "50x"}}}}
    assert render(stops["vars"]["_nodes"], variables)[0]["series"] == "50x"
    variables["hostvars"]["node1"] = {"cassandra_version": "41x"}  # (no preflight record: the inventory's)
    assert render(stops["vars"]["_nodes"], variables)[0]["series"] == "41x"


def test_the_way_out_of_the_jump_guard_and_apply_config_converge():
    # the jump guard's way out (On n1, run rolling_restart --limit n1: it restarts it in the UPGRADING its
    # cassandra.yaml has) passes the guards of rolling_restart; apply_config with UPGRADING in the inventory restarts
    # it too; once restarted (UPGRADING logged, the record of that start), apply_config has nothing more to do
    from ansible_collections.community.cassandra.plugins.filter.cassandra_storage_mode import (
        _mode_back, _mode_jump, cassandra_storage_mode_unsure)
    host = {"inventory_hostname": "n1", "cassandra_storage_mode_read": _mode_read("UPGRADING", logged="CASSANDRA_4")}
    assert [f(host) for f in (_mode_back, _mode_jump, cassandra_storage_mode_unsure)] \
        == ["", "", {}]
    ahead = dict(changes=(), pending=True, newer=["cassandra.yaml"], kept=["cassandra.yaml"],
                 new={"cassandra.yaml": UPGRADING}, record={CONF + "/cassandra.yaml": sha1(C4)}, cassandra_version="50x",
                 cassandra_storage_mode_read=_mode_read("UPGRADING", logged="CASSANDRA_4"))
    assert needs(**ahead)[0] == "restart"
    done = _but(ahead, pending=False, newer=[], record={CONF + "/cassandra.yaml": sha1(UPGRADING)},
                cassandra_storage_mode_read=_mode_read("UPGRADING", logged="UPGRADING"))
    assert needs(**done) == ("none", [])


def test_a_restart_into_none_from_a_file_at_none_already_is_the_point_of_no_return():
    # its cassandra.yaml at NONE already (no diff), Cassandra runs UPGRADING (logged): apply_config restarts it into
    # NONE; the plan says it is the point of no return, as for a file it writes with NONE
    import os
    import yaml
    with open(os.path.join(os.path.dirname(__file__), "..", "..", "..", "playbooks", "apply_config.yml"),
              encoding="utf-8") as f:
        plays = yaml.safe_load(f)
    task = next(t for p in plays for t in p.get("tasks", []) if t.get("name") == "Put the settings that differ side by side")
    template = task["ansible.builtin.set_fact"]["cassandra_apply_config_no_return"]

    def no_return(given="", then="restart", **reads):
        hostvars = dict((h, {"inventory_hostname": h, "cassandra_storage_mode_read": r, "cassandra_apply_config_then": then,
                             "cassandra_storage_mode_running": given}) for h, r in reads.items())
        moved = render(task["vars"]["_moved"], with_apply_config_view({"hostvars": hostvars, "ansible_play_hosts": list(hostvars)}))
        return render(template, {"_nodes": [], "hostvars": hostvars, "ansible_play_hosts": list(hostvars),
                                 "_moved": moved})
    assert no_return(n1=_mode_read("NONE", logged="UPGRADING"), n2=_mode_read("NONE", logged="NONE"),
                     n3=_mode_read("UPGRADING", logged="CASSANDRA_4")) == ["n1"]
    # given with -e when nothing else tells it (its file changed since its start)
    changed = _mode_read("NONE", more=("pending=yes", "changed=time"))
    assert no_return(n1=changed) == []
    assert no_return(n1=changed, given="n1:UPGRADING") == ["n1"]
    # stopped: the mode it last ran (logged at its last start); started by the run only
    stopped = _mode_read("NONE", running="no", more=("last_logged=UPGRADING",))
    assert no_return(n1=stopped, then="start") == ["n1"]
    assert no_return(n1=stopped, then="write") == []


def proven(tmp_path, java="17", heap=None, more_changes=(), unitenv="", jvmenv="", target=None, given=None, **more):
    """(then, kept_running, proven) of the owner's case (test_cassandra_jvm_args.written): the files apply_config
    writes, the node's as compared, the running JVM's arguments and Java as read."""
    from ansible_collections.community.cassandra.tests.unit.plugins.filter.test_cassandra_jvm_args import written
    files, rendered, changed, cmdline = written(tmp_path)
    if heap:
        rendered = dict(rendered, **{"jvm-server.options": rendered["jvm-server.options"].replace("-Xmx23552m", heap)})
    read = {"stdout_lines": ["heapdump_before=", "cmdline=" + base64.b64encode(cmdline.encode()).decode(), "java=" + java,
                             "unitenv=" + unitenv, "jvmenv=" + base64.b64encode(jvmenv.encode()).decode()]}
    compared = dict((f, base64.b64encode(files[f].encode()).decode()) for f in changed)
    variables = {"_cassandra_config_changes": list(changed) + list(more_changes), "_cassandra_config_new": rendered,
                 "_cassandra_config_compared": compared, "cassandra_apply_config_jvm_read": read,
                 "cassandra_version": "50x", "cassandra_conf_dir": CONF,
                 "cassandra_pending_snapshot": {"failed": True}, "cassandra_rpm_conf_alternative": "/etc/cassandra/conf.ansible",
                 "cassandra_config_conf_target": {"stat": {"lnk_source": target}} if target else {"skipped": True},
                 "_cassandra_config_perm_changes": [],
                 "_cassandra_config_dir_notes": [], "cassandra_config_restart_pending": False,
                 "cassandra_config_newer_files": [], "cassandra_config_unknown_files": [], "_cassandra_config_kept": [],
                 "cassandra_config_keep_files": [], "_cassandra_preflight_running": True,
                 "cassandra_apply_config_unit": {"skipped": True}, "cassandra_jvm": {"pid": "42", "start": "100.00"},
                 "inventory_hostname": "n1"}
    if given is not None:  # (the inventory's cassandra_service_environment)
        variables["cassandra_service_environment"] = given
    variables.update(more)
    variables = with_task_vars(AS_STARTED, variables)
    for fact in ("_cassandra_apply_config_as_started", "_cassandra_apply_config_conf_switch"):
        variables[fact] = render(AS_STARTED["ansible.builtin.set_fact"][fact], variables)
    variables = with_task_vars(NOTE, variables)
    facts = NOTE["ansible.builtin.set_fact"]
    keys = ("cassandra_apply_config_then", "cassandra_apply_config_kept_running", "cassandra_apply_config_proven")
    return tuple(render(facts[k], variables) for k in keys)


def test_files_proven_to_change_nothing_are_written_with_no_restart(tmp_path):
    then, why, plan = proven(tmp_path)
    assert then == "none"
    assert why == ["the same JVM arguments", "jvm11-server.options not read by Java 17",
                   "logback rereads logback.xml: its scan"]
    # checked again before the write and recorded after it (action_apply_config.yml): the files and their checksums
    assert sorted(plan["files"]) == ["cassandra-env.sh", "jvm-server.options", "jvm11-server.options",
                                     "jvm17-server.options", "logback.xml"]
    assert plan["pid"] == "42" and set(plan["sha1"]) == set(plan["files"])


@pytest.mark.parametrize("case", [dict(heap="-Xmx16G"), dict(java=""), dict(more_changes=["cassandra.yaml"]),
                                  dict(unitenv='"JVM_EXTRA_OPTS=-Dx=1" LOCAL_JMX=no'),
                                  # set outside the unit (an EnvironmentFile,
                                  # /etc/default/cassandra): as the JVM has it
                                  dict(jvmenv="JVM_EXTRA_OPTS=-Dx=1\nPATH=/bin\n"), dict(jvmenv="MX4J_PORT=8081"),
                                  # the conf directory switched (rpm alternative): nothing proven of it
                                  dict(target="/etc/cassandra/default.conf")])
def test_anything_unproven_restarts_as_before(tmp_path, case):
    then, why, plan = proven(tmp_path, **case)
    assert then == "restart" and plan == {} and "the same JVM arguments" not in why


def test_the_proven_files_are_recorded_only_as_planned_for_that_jvm():
    from ansible_collections.community.cassandra.tests.unit.playbooks.test_apply_config_permissions import load
    action = load_parts("roles", "cassandra_operation", "tasks", "action_apply_config.yml")
    name = "Record the files written with no effect as the ones the running Cassandra runs with"
    block = next(t for t in action if t.get("name") == name)
    assert "not ansible_check_mode" in block["when"]
    record = next(t for t in block["block"] if t.get("name", "").startswith("Record them"))
    assert record["when"][0].startswith("cassandra_jvm.pid | default('') | string == cassandra_apply_config_proven.pid")
    # the JVM checked before the write too
    check = next(t for t in action if t.get("name") == "Check the JVM a file is written back for still runs")
    assert "cassandra_apply_config_proven" in check["when"][0]


def test_the_environment_read_is_the_unit_s_not_the_jvm_s(tmp_path):
    # bin/cassandra exports JVM_OPTS: the JVM's own environment always has it, which no
    # proof would ever pass; the unit's (systemctl show -p Environment) is what cassandra-env.sh gets, as the import
    # reads it
    from ansible_collections.community.cassandra.tests.unit.playbooks.test_apply_config_permissions import load
    name = "Read the running JVM's arguments, its Java and the environment of its unit"
    play = next(p for p in load("playbooks", "apply_config.yml") if any(t.get("name") == name for t in p.get("tasks", [])))
    read = next(t for t in play["tasks"] if t.get("name") == name)
    script = read["ansible.builtin.shell"]
    assert "systemctl show cassandra -p Environment" in script
    # (from the JVM's environment, the variables bin/cassandra passes on as they are, never JVM_OPTS)
    assert JVM_ENV_GREP in script
    # a JVM not the unit's (started by hand) or an environment not readable: nothing read, no proof
    # (a restart as for any change); the cassandra.in.sh files naming CASSANDRA_HEAPDUMP_DIR passed to the proof
    assert "/files/jvm_proof.sh" in script
    assert script.index('[ -z "$(jvm_untrusted "$CASSANDRA_PID")" ] || exit 0') < script.index('echo "cmdline=')
    assert 'echo "heapdump_before=$(heapdump_before "$CASSANDRA_PID"' in script
    assert proven(tmp_path, cassandra_apply_config_jvm_read={"stdout_lines": []})[0] == "restart"
    # a unit environment with nothing for cassandra-env.sh to add: proven as before
    assert proven(tmp_path, unitenv="LOCAL_JMX=no")[0] == "none"
    assert proven(tmp_path, jvmenv="MX4J_PORT=")[0] == "none"  # (set empty: nothing added)
    # the import reads the same, its "no restart" then as apply_config's proof
    with open(os.path.join(os.path.dirname(__file__), "..", "..", "..", "playbooks", "import_cluster.yml")) as f:
        text = f.read()
    import_read = find_task(yaml.safe_load(text), "Read the running Cassandra (conf dir, Cassandra and Java versions)")
    assert JVM_ENV_GREP in shell_script(import_read)
    assert "environment: \"{{ dict(import_cluster_unit.env | default({}), **(import_cluster_unit.jvm_env" in text


@pytest.mark.parametrize("mode", [dict(), dict(cassandra_service_unit_manage=False),
                                  dict(cassandra_service_start="package_script")])
def test_the_proof_compares_with_the_environment_the_next_start_gets(tmp_path, mode):
    # apply_config writes no unit: the next start gets the node's environment (its
    # unit's, what the JVM has from elsewhere), in every mode; the inventory's cassandra_service_environment is
    # cassandra_service's to write, told pending by its record
    assert proven(tmp_path, unitenv='"JVM_OPTS=-Dy=2"', given={"JVM_OPTS": "-Dy=3"}, **mode)[0] == "none"
    assert proven(tmp_path, jvmenv="JVM_EXTRA_OPTS=-Dx=1", **mode)[0] == "restart"  # (cassandra-env.sh's lines moved)


@pytest.mark.parametrize("settings, then", [
    # e2e (a release update, then a hand edit): the record of the start has the file cassandra_config left as it is
    # (same settings, written another way) and the sha1 of the role's rendering of those settings
    ("num_tokens: 16\n", "none"),
    ("num_tokens: 32\n", "restart"),  # the rendering of other settings
    (None, "restart"),  # none recorded: only the content read is known
])
def test_a_file_written_back_with_the_settings_its_start_read_is_no_restart(settings, then):
    record = {CONF + "/cassandra.yaml": sha1("# by hand\nnum_tokens:   16\n")}
    if settings is not None:
        record["_same_settings"] = {CONF + "/cassandra.yaml": sha1(settings)}
    said = needs(changes=["cassandra.yaml"], new={"cassandra.yaml": "num_tokens: 16\n"}, record=record, pending=True,
                 newer=["cassandra.yaml"])
    assert said[0] == then
    if then == "none":
        assert said[1] == ["cassandra.yaml written back as the running Cassandra started with it: no restart for it"]
    else:
        assert "restart pending (cassandra.yaml changed since the running Cassandra started)" in said[1]

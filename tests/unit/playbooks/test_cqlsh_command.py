from __future__ import (absolute_import, division, print_function)
__metaclass__ = type

# Every cqlsh the collection runs on a node takes cassandra_cqlsh_command: a cqlsh outside the PATH (a
# virtualenv's bin/cqlsh) reaches every one of them, none left on the bare "cqlsh". Each runs as the user Ansible
# logs in as, not root (production, RHEL 8: root's PATH under sudo had no cqlsh, the login user's had one).

import glob
import os

import yaml

from ansible_collections.community.cassandra.tests.unit.helpers import templar_for, trust_as_template

ROOT = os.path.join(os.path.dirname(__file__), "..", "..", "..")
MODULE = "community.cassandra.cassandra_cqlsh"
NAMES = (MODULE, "cassandra_cqlsh")  # (a short name, under collections:)


def _tasks(node):
    """Each task (a dict) that calls cassandra_cqlsh in a loaded YAML file, blocks and plays included."""
    if isinstance(node, dict):
        if any(name in node for name in NAMES) or str(node.get("action", "")).split(" ", maxsplit=1)[0] in NAMES:
            yield node
        for value in node.values():
            yield from _tasks(value)
    elif isinstance(node, list):
        for item in node:
            yield from _tasks(item)


def _calls(node):
    """Each cassandra_cqlsh call (its arguments) in a loaded YAML file."""
    for task in _tasks(node):
        yield task.get(MODULE, {})


def test_every_cqlsh_call_takes_the_command():
    files = glob.glob(os.path.join(ROOT, "playbooks", "*.yml")) + glob.glob(
        os.path.join(ROOT, "roles", "*", "tasks", "*.yml"))
    found = []
    for path in files:
        with open(path) as f:
            for call in _calls(yaml.safe_load(f)):
                found.append(os.path.relpath(path, ROOT))
                assert call.get("cqlsh_cmd") == "{{ cassandra_cqlsh_command | default(omit, true) }}", path
    assert len(found) >= 8, found  # (the checks over CQL: keyspaces, the login, the playbooks that read the schema)


def test_the_default_and_its_spec():
    with open(os.path.join(ROOT, "roles", "cassandra_operation", "defaults", "main.yml")) as f:
        assert yaml.safe_load(f)["cassandra_cqlsh_command"] == "cqlsh"
    with open(os.path.join(ROOT, "roles", "cassandra_operation", "meta", "argument_specs.yml")) as f:
        spec = yaml.safe_load(f)["argument_specs"]["main"]["options"]["cassandra_cqlsh_command"]
    assert spec["default"] == "cqlsh" and spec["type"] == "str"


def test_no_cqlsh_names_the_variable():
    # the import's TODO when its login check finds no cqlsh: where to say where it is
    why = _why(rc=2, msg="[Errno 2] No such file or directory: b'cqlsh'")
    # (what was observed only: where it was looked for, not a guess of where it is)
    assert why == "no cqlsh in the PATH of the login user on n1: cassandra_cqlsh_command gives the full path of one"
    assert "virtualenv" not in why


def _why(err="", msg="", rc=1, command=None, cmd=None):
    """The why of the login's outcome for that result of cqlsh, rendered as Ansible does."""
    with open(os.path.join(ROOT, "roles", "cassandra_operation", "tasks", "cql_login_try.yml")) as f:
        outcome = next(t for t in yaml.safe_load(f) if t.get("name") == "Keep the outcome of the CQL login")
    variables = dict((k, trust_as_template(v)) for k, v in outcome["vars"].items())
    result = {"rc": rc, "err": err, "msg": msg}
    if cmd is not None:
        result["cmd"] = cmd  # (what the module ran: its program first)
    variables.update(_cassandra_cql_try=result, _cassandra_cql_login_from="n1",
                     _cassandra_cql_login_host="10.0.0.1", _cassandra_cql_login_port=9142, _cassandra_cql_try_user="alice")
    if command is not None:
        variables["cassandra_cqlsh_command"] = command
    why = outcome["ansible.builtin.set_fact"]["cassandra_cql_login"]["why"]
    return templar_for(variables).template(trust_as_template(why)).strip()


def test_not_found_only_when_cqlsh_itself_is_missing():
    no_path = "no cqlsh in the PATH of the login user on n1: cassandra_cqlsh_command gives the full path of one"
    # exit code 127 alone is no cause (a cqlsh script whose interpreter is missing gives it too)
    see_default = "; to see its error, run as the login user on n1: cqlsh 10.0.0.1 9142 -u alice"
    assert _why(rc=127, err="/usr/bin/env: 'python3': No such file or directory") == (
        "cqlsh failed on n1: no python3 for its first line (#! /usr/bin/env python3)" + see_default)
    assert _why(rc=127, err="something else") == "cqlsh failed on n1 (exit code 127)" + see_default
    assert _why(rc=2, msg="[Errno 2] No such file or directory: b'cqlsh'") == no_path
    # ansible-core 2.19: its exec's errno 2 as rc 2 and "Error executing command.", no file named (production)
    assert _why(rc=2, msg="Error executing command.") == no_path
    assert _why(rc=2, msg="Error executing command.", cmd="cqlsh 10.0.0.1 9142 --execute=x") == no_path
    # run by a path (the module found /usr/local/bin/cqlsh, or the command's own path): that file exists or not, or
    # the interpreter its #! line names is missing; not told apart, so not said "not found"
    assert _why(rc=2, msg="Error executing command.", cmd="/usr/local/bin/cqlsh 10.0.0.1 9142 --execute=x") == (
        "/usr/local/bin/cqlsh did not start on n1: it, or the #! interpreter it names, is missing"
        " (cassandra_cqlsh_command: the full path of a cqlsh that starts there)")
    # its cmd as the module quotes it: a path with a space is one word
    assert _why(rc=2, msg="Error executing command.", cmd="'/opt/my venv/bin/cqlsh' 10.0.0.1 9142").startswith(
        "/opt/my venv/bin/cqlsh did not start on n1:")
    assert _why(rc=257, msg="Error executing command.") == "cqlsh failed on n1 (exit code 257)" + see_default
    assert _why(rc=2, err="SyntaxException: line 1:7 no viable") == "cqlsh failed on n1 (exit code 2)" + see_default
    assert _why(err="sudo: cqlsh: command not found") == no_path
    venv = "/opt/cqlsh/bin/cqlsh"
    assert _why(rc=2, msg="[Errno 2] No such file or directory: b'%s'" % venv, command=venv) == (
        "%s not found on n1 (cassandra_cqlsh_command): give the full path of a cqlsh there" % venv)
    assert _why(rc=2, msg="Error executing command.", command=venv) == (
        "%s not found on n1 (cassandra_cqlsh_command): give the full path of a cqlsh there" % venv)
    # cqlsh ran (a virtualenv's, found) and missed another file: not "not found", its text not quoted
    see = "; to see its error, run as the login user on n1: %s 10.0.0.1 9142 -u alice" % venv
    secret = "Pa55w0rd"
    why = _why(err="Traceback ...\nFileNotFoundError: [Errno 2] No such file or directory: '/root/.cassandra/%s.pem'"
               % secret, command=venv)
    assert why == "cqlsh failed on n1: it could not open a file it needs (cqlshrc, certificate...)" + see
    assert secret not in why
    assert _why(err="ModuleNotFoundError: No module named 'cassandra'", command=venv) == (
        "cqlsh failed on n1: its Python could not load a module it needs" + see)
    assert _why(err="something else " + secret, command=venv) == "cqlsh failed on n1 (exit code 1)" + see
    reach = "cqlsh could not reach 10.0.0.1 port 9142 from n1"
    assert _why(err="Connection error: ('Unable to connect to any servers', ...)") == reach
    # (production: refused at the address, with a file named missing in the same text): the connection says why
    assert _why(rc=1, err="Connection error: ('Unable to connect to any servers', {'10.0.0.1:9142': ConnectionRefusedError("
                          "111, 'Tried connecting to [(10.0.0.1, 9142)]. Last error: Connection refused')}) [Errno 2] No such"
                          " file or directory: '/root/.cassandra/cqlshrc'") == reach
    assert _why(err="AuthenticationFailed('Bad credentials')") == ""
    assert _why(rc=0) == ""


def test_every_cqlsh_call_takes_the_node_s_port():
    # cqlsh's port is the node's native_transport_port, not always 9042: the one of the node it connects to
    files = glob.glob(os.path.join(ROOT, "playbooks", "*.yml")) + glob.glob(
        os.path.join(ROOT, "roles", "*", "tasks", "*.yml"))
    found = []
    for path in files:
        with open(path) as f:
            for call in _calls(yaml.safe_load(f)):
                found.append(os.path.relpath(path, ROOT))
                port = call.get("cqlsh_port", "")
                assert "cassandra_native_transport_port | default(9042)" in port or port == (
                    "{{ _cassandra_cql_login_port | default(9042) }}"), path
    assert len(found) >= 9, found
    with open(os.path.join(ROOT, "playbooks", "import_cluster.yml")) as f:
        step = next(t for play in yaml.safe_load(f) for t in play.get("tasks", [])
                    if t.get("name") == "Check the CQL login, or ask for one")
    assert step["vars"]["_cassandra_cql_login_port"] == "{{ _cql_vars.cassandra_native_transport_port | default(9042) }}"


def test_the_cql_login_runs_on_the_node():
    # The import checks the login from a connection: local play: a node with no ansible_connection of its own
    # would inherit it, and cqlsh would run on the controller (seen: "<cqlsh> not found on <node>").
    with open(os.path.join(ROOT, "roles", "cassandra_operation", "tasks", "cql_login_try.yml")) as f:
        task = next(t for t in yaml.safe_load(f) if MODULE in t)
    assert task["delegate_to"] == "{{ _cassandra_cql_login_from }}"
    # no templated vars (templated in the node's variables, without localhost's facts): only the literal become
    assert task["vars"] == {"ansible_become": False}
    assert task["connection"] == (
        "{{ hostvars[_cassandra_cql_login_from].ansible_connection | default('ssh') }}")


def test_every_cqlsh_call_runs_as_the_login_user():
    # not root (production, RHEL 8, a login user with sudo: cqlsh not in root's PATH, rc 2 "Error executing command."):
    # the login user's PATH and ~/.cassandra, as cqlsh run by hand there. The keyword, and the variable, which an
    # inventory ansible_become=true would beat otherwise
    found = []
    for path in _all_task_files():
        with open(path) as f:
            for task in _tasks(yaml.safe_load(f)):
                found.append(os.path.relpath(path, ROOT))
                assert task.get("become") is False, path
                assert (task.get("vars") or {}).get("ansible_become") is False, path
    assert sorted(found) == sorted(
        ["roles/cassandra_operation/tasks/%s.yml" % n for n in ("storage_mode_read", "cql_login_try", "keyspaces", "ring_read")]
        + ["playbooks/%s.yml" % n for n in ("decommission_node", "rolling_restart", "stop_rack", "add_datacenter",
                                            "remove_dead_node", "remove_datacenter")])


def _all_task_files():
    """Every YAML file of the playbooks and roles that can hold a task (molecule's and the tests' left out)."""
    return [path for path in glob.glob(os.path.join(ROOT, "playbooks", "**", "*.yml"), recursive=True)
            + glob.glob(os.path.join(ROOT, "roles", "**", "*.yml"), recursive=True)
            if "molecule" not in path.split(os.sep)]


def test_the_guard_sees_any_form_of_the_call():
    for task in ({"x": 1, MODULE: {}}, {"cassandra_cqlsh": {}}, {"action": "cassandra_cqlsh execute=x"}):
        assert list(_tasks([{"block": [task]}])) == [task]

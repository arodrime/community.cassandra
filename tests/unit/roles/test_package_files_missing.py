from __future__ import (absolute_import, division, print_function)
__metaclass__ = type

# cassandra_install_method packages: a package file to install that the source does not give (seen on 9 nodes,
# cassandra-tools' file a 404 there: drift died on the raw uri result of every node, no report). The check of the
# files, run by ansible-playbook on localhost against a local server (the tasks taken from packages.yml): apply_config's
# compare (_cassandra_compare, drift's too) notes the file and goes on; any other run (a real one, --check) stops the
# node with why and the way out, before its packages are changed. apply_config refuses it before any change; drift
# says it in IN SYNC.

import os
import re
import threading

import pytest
import yaml

try:
    from http.server import BaseHTTPRequestHandler, HTTPServer
except ImportError:  # Python 2: not run there (the controller's Python only)
    BaseHTTPRequestHandler = HTTPServer = None

from ansible_collections.community.cassandra.plugins.filter.cassandra_drift import cassandra_drift_sync
from ansible_collections.community.cassandra.tests.unit.helpers import LOCAL, render_as_given, run_playbook, trusted
from ansible_collections.community.cassandra.tests.unit.task_files import find_play, load_tasks

TOP = os.path.join(os.path.dirname(__file__), "..", "..", "..")
TOOLS = "cassandra-tools-5.0.2-1.noarch.rpm"
CHECK = ["Check the package files are there", "Note the package files the source does not give",
         "Stop where the source does not give a package file"]


class _ToolsMissing(BaseHTTPRequestHandler if BaseHTTPRequestHandler else object):
    """The server of the package files: cassandra's there, cassandra-tools' not."""

    def do_GET(self):
        self.send_response(206 if self.path.endswith("/cassandra-5.0.2-1.noarch.rpm") else 404)
        self.end_headers()

    def log_message(self, *args):
        pass


def _check_tasks():
    """The check's tasks, and the variables of their block."""
    todo = load_tasks(os.path.join(TOP, "roles", "cassandra_install", "tasks", "packages.yml"))
    found = {}
    while todo:
        t = todo.pop(0)
        found.setdefault(t.get("name"), t)
        todo += t.get("block", []) + t.get("rescue", []) + t.get("always", [])
    return [found[name] for name in CHECK], found["Download and install the package files"]["vars"]


def _run(tmp_path, compare, check=False, login="", before=None):
    server = HTTPServer(("127.0.0.1", 0), _ToolsMissing)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        url = "http://%s127.0.0.1:%d/cassandra/" % (login, server.server_port)
        tasks, block_vars = _check_tasks()
        variables = dict(block_vars)
        variables.update({"cassandra_install_url": url, "_base": url.rstrip("/"), "cassandra_install_username": "",
                          "cassandra_install_password": "", "cassandra_package_version": "5.0.2",
                          "cassandra_install_package_file": "{name}-{version}-1.noarch.rpm", "cassandra_install_tools": True,
                          "_cassandra_install_files": ["cassandra-5.0.2-1.noarch.rpm", TOOLS], "_cassandra_compare": compare,
                          "_cassandra_install_before": before or {}})
        play = [{"hosts": "localhost", "gather_facts": False, "vars": variables, "tasks": tasks + [
            {"name": "Show the files noted", "ansible.builtin.debug": {"var": "_cassandra_source_missing"}}]}]
        (tmp_path / "play.yml").write_text(yaml.safe_dump(play))
        args = ["-i", "localhost,"] + LOCAL + [str(tmp_path / "play.yml")] + (["--check"] if check else [])
        rc, out = run_playbook(args, {"ANSIBLE_INVENTORY_UNPARSED_WARNING": "0",
                                      "ANSIBLE_CALLBACK_RESULT_FORMAT": "yaml"}, cwd=tmp_path)
    finally:
        server.shutdown()
    return rc, out.replace(str(server.server_port), "PORT")


@pytest.mark.playbook
@pytest.mark.skipif(HTTPServer is None, reason="Python 3")
def test_the_compare_notes_the_file_and_goes_on(tmp_path):
    rc, out = _run(tmp_path, compare=True, check=True)
    assert rc == 0, out
    assert "TASK [Stop where the source does not give a package file]" in out and "WAY OUT" not in out
    assert "'file': '%s'" % TOOLS in out or "file: %s" % TOOLS in out, out
    assert "cassandra-5.0.2-1.noarch.rpm'" not in out.split("Show the files noted")[1]


@pytest.mark.playbook
@pytest.mark.skipif(HTTPServer is None, reason="Python 3")
@pytest.mark.parametrize("check", [False, True])
def test_a_run_stops_the_node_with_why_and_the_way_out(tmp_path, check):
    rc, out = _run(tmp_path, compare=False, check=check, login="reader:s3cret@")
    assert rc != 0, out
    said = " ".join(out.split())
    assert ("%s to install on localhost the source answered HTTP 404 for it: http://****@127.0.0.1:PORT/cassandra/%s"
            " Its Cassandra packages were not changed. WAY OUT put that file there, or set cassandra_install_tools:"
            " false in the inventory to leave the tools out, then run again." % (TOOLS, TOOLS)) in said, out
    # no raw uri result (the rc5 output: a dump of each node's result), nothing of the login
    assert "Status code was" not in out and "s3cret" not in out
    assert "Show the files noted" not in out
    # (not noted there: nothing reads the record outside apply_config's compare)
    assert re.search(r"TASK \[Note the package files the source does not give\] \**\nskipping: \[localhost\]", out), out


def _load(name):
    with open(os.path.join(TOP, "playbooks", name), encoding="utf-8") as f:
        return yaml.safe_load(f)


def _task(play, name):
    return [t for t in play["tasks"] if t.get("name") == name][0]


NODES = ["node%d.example.com" % i for i in range(1, 10)]
MISSING = [{"file": TOOLS, "url": "https://repo.example.com/cassandra/" + TOOLS, "status": 404, "said": "Not Found",
            "tools": True}]


def test_apply_config_refuses_it_before_any_change_drift_says_it():
    find = find_play(_load("apply_config.yml"), "Find what each node needs")
    names = [t.get("name") for t in find["tasks"]]
    refuse = _task(find, "Refuse what a source does not give, and log dirs Cassandra cannot write in")
    # after the compare of the packages, before anything is written (the first write: the JMX password file)
    assert names.index("Compare the repository, the packages and the firewall") < names.index(refuse["name"]) \
        < names.index("Show the plan and confirm the run")
    assert refuse["run_once"] is True and "ansible.builtin.fail" in refuse
    assert "not _cassandra_apply_config_compare_only | default(false) | bool" in refuse["when"][1]
    hostvars = dict((n, {"_cassandra_source_missing": MISSING}) for n in NODES)
    said = render_as_given(refuse["vars"]["_said"], dict(trusted(refuse["vars"]), hostvars=hostvars,
                                                         ansible_play_hosts=NODES))
    msg = render_as_given(refuse["ansible.builtin.fail"]["msg"], dict(
        trusted(refuse["vars"]), _said=said, hostvars={"localhost": {"_cassandra_cluster_shown": "Prod"}}))
    assert msg.splitlines() == [
        "REFUSED  apply_config  Prod  nothing was changed",
        "  %s to install on 9 nodes:" % TOOLS,
        "    node1.example.com..node9.example.com",
        "  the source answered HTTP 404 for it:",
        "    https://repo.example.com/cassandra/" + TOOLS,
        "  WAY OUT  put that file there, or set cassandra_install_tools: false in the",
        "    inventory to leave the tools out, then run again."]
    assert max(len(line) for line in msg.splitlines()) <= 79
    # drift: the nodes' row (their packages differ), then where apply_config would stop, and the way out
    play = find_play(_load("drift.yml"), "Drift")
    variables = dict(trusted(play["vars"]), hostvars=dict((n, dict(hostvars[n], cassandra_apply_config_todo=False,
                                                                   cassandra_apply_config_extras=[
                                                                       {"section": "Packages"}])) for n in NODES),
                     _nodes=NODES)
    refused = render_as_given(play["vars"]["_refused"], variables)
    lines = cassandra_drift_sync(render_as_given(play["vars"]["_sync"], variables), [], "CMD", screen=True,
                                 refused=refused)
    assert lines == [
        "NOT IN SYNC  9 nodes differ from the inventory",
        "  9 nodes: node1.example.com..node9.example.com  Packages; no restart",
        "  apply_config would stop before any change:",
        "    %s to install on 9 nodes:" % TOOLS,
        "      node1.example.com..node9.example.com",
        "    the source answered HTTP 404 for it:",
        "      https://repo.example.com/cassandra/" + TOOLS,
        "    WAY OUT  put that file there, or set cassandra_install_tools: false in the",
        "      inventory to leave the tools out, then run again.",
        "  the settings themselves, before and after (changing nothing):", "    CMD"]
    assert max(len(line) for line in lines) <= 79
    # the screen and the report pass it on
    assert "refused=_refused" in play["tasks"][0]["ansible.builtin.set_fact"]["_cassandra_drift_in_sync"]
    assert "refused=_refused" in play["tasks"][1]["ansible.builtin.debug"]["msg"]
    # (the run report's status: what apply_config would refuse counted)
    assert "cassandra_drift_verdict(_stops, _compared, refused=_refused)" in play["vars"]["_verdict"]


@pytest.mark.playbook
@pytest.mark.skipif(HTTPServer is None, reason="Python 3")
def test_tools_installed_in_another_release_get_no_tools_way_out(tmp_path):
    # (audit B1: a release move; cassandra_install_tools false would leave the old tools next to the new cassandra)
    rc, out = _run(tmp_path, compare=False, before={"cassandra-tools": [{"version": "5.0.1"}]})
    assert rc != 0, out
    said = " ".join(out.split())
    assert "WAY OUT put that file there, then run again." in said and "leave the tools out" not in said, out


def _all_tasks(*path):
    todo, found = load_tasks(os.path.join(TOP, "roles", *path)), []
    while todo:
        t = todo.pop(0)
        found.append(t)
        todo += t.get("block", []) + t.get("rescue", []) + t.get("always", [])
    return found


def test_a_busy_server_is_tried_again_its_answer_is_final():
    # (rc6 audit B3: 408 and 429 are not final answers of a download)
    from ansible_collections.community.cassandra.tests.unit.helpers import render
    for path, var in ((("cassandra_install", "tasks", "dsbulk_unpack.yml"), "cassandra_install_dsbulk_download"),
                      (("cassandra_install", "tasks", "java_tarball.yml"), "cassandra_java_tarball_download"),
                      (("cassandra_config", "tasks", "prometheus_exporter_jar.yml"), "cassandra_config_exporter_download")):
        download = [t for t in _all_tasks(*path) if t.get("register") == var][0]
        for status, final in ((404, True), (401, True), (408, False), (429, False), (503, False)):
            result = {"failed": True, "status_code": status, "msg": "HTTP Error %d" % status}
            assert render("{{ %s }}" % download["until"].replace("is succeeded", "is not failed"),
                          **{var: result}) is final, (var, status)

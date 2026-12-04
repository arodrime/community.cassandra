from __future__ import (absolute_import, division, print_function)
__metaclass__ = type

# A file apply_config's compare downloads that its source does not give (dsbulk, the Prometheus exporter's jar, a
# Java tarball: get_url's HEAD request under check mode): its rescue stopped the node, and when every node failed
# there, drift ended with no report. The download blocks, run by ansible-playbook on localhost against a local server
# that answers 404: under the compare (_cassandra_compare) the file is noted in _cassandra_source_missing (the record
# of package_files_missing too: apply_config refuses it before any change, drift says it), the run goes on; any
# other run keeps its stop, with why and the way out.

import copy
import os
import re
import threading

import pytest
import yaml

try:
    from http.server import BaseHTTPRequestHandler, HTTPServer
except ImportError:  # Python 2: not run there (the controller's Python only)
    BaseHTTPRequestHandler = HTTPServer = None

from ansible_collections.community.cassandra.tests.unit.helpers import LOCAL, run_playbook
from ansible_collections.community.cassandra.tests.unit.task_files import find_play, load_tasks

TOP = os.path.join(os.path.dirname(__file__), "..", "..", "..")


class _Missing(BaseHTTPRequestHandler if BaseHTTPRequestHandler else object):
    """A source that gives nothing (the requests it got kept)."""

    asked = []

    def do_HEAD(self):
        self.asked.append(self.path)
        self.send_response(404)
        self.end_headers()

    do_GET = do_HEAD

    def log_message(self, *args):
        pass


def _block(role, path, name):
    todo = load_tasks(os.path.join(TOP, "roles", role, "tasks", path))
    while todo:
        task = todo.pop(0)
        if task.get("name") == name and "rescue" in task:
            task = copy.deepcopy(task)
            for t in task["block"]:
                t["delay"] = 0  # (a retry: tried at once, counted below)
            return task
        todo += task.get("block", []) + task.get("rescue", []) + task.get("always", [])
    raise AssertionError(name)


def _dsbulk(url, tmp_path):
    return _block("cassandra_install", "dsbulk_unpack.yml", "Download dsbulk, or say why not"), {
        "cassandra_dsbulk_url": url + "dsbulk-1.11.0.tar.gz", "cassandra_dsbulk_version": "1.11.0",
        "cassandra_dsbulk_checksum": "", "_on_mirror": False,
        "_cassandra_install_dsbulk_home": str(tmp_path / "dsbulk-1.11.0")}


def _java(url, tmp_path):
    block = _block("cassandra_install", "java_tarball.yml", "Download the Java tarball")
    return block, {"cassandra_java_tarball": url + "jdk-17.tar.gz", "cassandra_java_version": 17,
                   "cassandra_java_tarball_checksum": "", "cassandra_java_tarball_username": "",
                   "cassandra_java_tarball_password": "", "_local": str(tmp_path / "jdk-17.tar.gz"), "_from_url": True}


def _jar(url, tmp_path):
    block = _block("cassandra_config", "prometheus_exporter_jar.yml", "Download the exporter's jar")
    return block, {"cassandra_prometheus_exporter_url": url + "jmx_prometheus_javaagent-1.0.1.jar",
                   "cassandra_prometheus_exporter_checksum": "", "_cassandra_config_exporter_jar_state": "missing",
                   "_cassandra_config_exporter_jar": str(tmp_path / "jmx_prometheus_javaagent-1.0.1.jar"),
                   "cassandra_config_exporter_dir": {"stat": {"isdir": True}},
                   "cassandra_prometheus_exporter_dir": str(tmp_path), "cassandra_install_url": ""}


CASES = {
    "dsbulk": (_dsbulk, "dsbulk 1.11.0", "dsbulk-1.11.0.tar.gz",
               "check cassandra_dsbulk_url and cassandra_dsbulk_checksum (or set cassandra_dsbulk_install to false)",
               "dsbulk 1.11.0 could not be downloaded from http://****@127.0.0.1:PORT/src/dsbulk-1.11.0.tar.gz?****:"
               " HTTP 404, Not Found. dsbulk was not installed. Check cassandra_dsbulk_url and"
               " cassandra_dsbulk_checksum (or set cassandra_dsbulk_install to false), then run again."),
    "java": (_java, "the Java 17 tarball", "jdk-17.tar.gz",
             "check that URL (cassandra_java_tarball, or the cassandra_java_tarballs entry of Java 17) and its checksum",
             "The Java tarball could not be downloaded from http://****@127.0.0.1:PORT/src/jdk-17.tar.gz?****: HTTP 404,"
             " Not Found. Nothing was unpacked. Check that URL (cassandra_java_tarball, or the cassandra_java_tarballs"
             " entry of Java 17) and its checksum, then run again."),
    "jar": (_jar, "jmx_prometheus_javaagent-1.0.1.jar", "jmx_prometheus_javaagent-1.0.1.jar",
            "fix cassandra_prometheus_exporter_url or cassandra_prometheus_exporter_checksum (set both with"
            " cassandra_prometheus_exporter_version), or put the jar there",
            "Fix cassandra_prometheus_exporter_url or cassandra_prometheus_exporter_checksum (set both with"
            " cassandra_prometheus_exporter_version), or put the jar there, then run again."),
}


def _run(tmp_path, case, compare):
    del _Missing.asked[:]
    server = HTTPServer(("127.0.0.1", 0), _Missing)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        url = "http://reader:s3cret@127.0.0.1:%d/src/" % server.server_port
        block, variables = CASES[case][0](url, tmp_path)
        for name in ("cassandra_dsbulk_url", "cassandra_java_tarball", "cassandra_prometheus_exporter_url"):
            if name in variables:  # (a signature: masked too)
                variables[name] += "?sig=t0ken"
        variables.update({"cassandra_install_username": "", "cassandra_install_password": ""})
        if compare is not None:  # (None: not set, a role run on its own)
            variables["_cassandra_compare"] = compare
        play = [{"hosts": "localhost", "gather_facts": False, "vars": variables, "tasks": [block, {
            "name": "Show what the source does not give",
            "ansible.builtin.debug": {"msg": "{{ _cassandra_source_missing | default([]) | to_json }}"}}]}]
        (tmp_path / "play.yml").write_text(yaml.safe_dump(play))
        # (the compare: check mode applied, get_url's HEAD request)
        args = ["-i", "localhost,"] + LOCAL + [str(tmp_path / "play.yml")] + (["--check"] if compare else [])
        rc, out = run_playbook(args, {"ANSIBLE_INVENTORY_UNPARSED_WARNING": "0"}, cwd=tmp_path)
    finally:
        server.shutdown()
    return rc, out.replace(str(server.server_port), "PORT")


@pytest.mark.playbook
@pytest.mark.skipif(HTTPServer is None, reason="Python 3")
@pytest.mark.parametrize("case", sorted(CASES))
def test_the_compare_notes_what_the_source_does_not_give_and_goes_on(tmp_path, case):
    rc, out = _run(tmp_path, case, compare=True)
    assert rc == 0, out
    shown = out.split("Show what the source does not give")[1]
    what, file, fix = CASES[case][1:4]
    assert ('{\\"file\\": \\"%s\\", \\"url\\": \\"http://****@127.0.0.1:PORT/src/%s?****\\", \\"status\\": 404, '
            '\\"said\\": \\"Not Found\\", \\"fix\\": \\"%s\\"}' % (what, file, fix)) in shown, out
    assert "s3cret" not in out and "t0ken" not in out
    # a 404 is an answer: asked once, no retry (the owner: no automatic retry of these checks)
    assert _Missing.asked == ["/src/%s?sig=t0ken" % file], _Missing.asked


@pytest.mark.playbook
@pytest.mark.skipif(HTTPServer is None, reason="Python 3")
@pytest.mark.parametrize("case", sorted(CASES))
@pytest.mark.parametrize("compare", [False, None])
def test_any_other_run_keeps_its_stop_with_why_and_the_way_out(tmp_path, case, compare):
    rc, out = _run(tmp_path, case, compare=compare)
    assert rc != 0, out
    said = " ".join(out.split())
    assert CASES[case][4] in said, out
    assert "Show what the source does not give" not in out and "s3cret" not in out and "t0ken" not in out
    # (not noted there: nothing reads the record outside apply_config's compare)
    assert re.search(r"TASK \[Note [^]]*\] \**\nskipping: \[localhost\]", out), out


def _load(name):
    with open(os.path.join(TOP, "playbooks", name), encoding="utf-8") as f:
        return yaml.safe_load(f)


def test_apply_config_starts_the_record_empty_and_compares_the_config_with_it():
    find = find_play(_load("apply_config.yml"), "Find what each node needs")
    names = [t.get("name") for t in find["tasks"]]
    parts = find["tasks"][names.index("Note the parts of the run")]
    # (each node's record empty before the compares that add to it, the config's first; a run_once set_fact sets
    # it on every node of the play)
    assert parts["ansible.builtin.set_fact"]["_cassandra_source_missing"] == []
    assert names.index("Note the parts of the run") < names.index("Compare the config") \
        < names.index("Refuse what a source does not give, and log dirs Cassandra cannot write in")
    # the exporter's jar: noted by the config's compare, as the install's compare notes the rest
    assert find["tasks"][names.index("Compare the config")]["vars"]["_cassandra_compare"] is True

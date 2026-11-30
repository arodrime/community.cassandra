# Copyright: Contributors to the community.cassandra collection
# GNU General Public License v3.0+ (see COPYING or https://www.gnu.org/licenses/gpl-3.0.txt)
"""--limit naming hosts marked cassandra_node_state: absent (hostile B2, rc3): a host left out is said, a --limit
of such hosts only refused, never a silent run that ends ok."""

from __future__ import absolute_import, division, print_function
__metaclass__ = type

import re

import pytest

from ansible_collections.community.cassandra.tests.unit.helpers import run_playbook

INVENTORY = """
all:
  vars: {ansible_connection: local, ansible_become: false, ansible_python_interpreter: "{{ ansible_playbook_python }}"}
  children:
    alpha:
      children:
        alpha_dc1:
          hosts: {a1: {}, a2: {}, a3: {cassandra_node_state: absent}}
"""
ENV = {"ANSIBLE_STDOUT_CALLBACK": "community.cassandra.ops", "ANSIBLE_FORCE_COLOR": "0"}


def run(tmp_path, limit):
    (tmp_path / "hosts.yml").write_text(INVENTORY)
    return run_playbook(["-i", tmp_path / "hosts.yml", "community.cassandra.apply_config", "--check", "--limit", limit],
                        env=ENV)


@pytest.mark.playbook
def test_a_limit_of_absent_hosts_only_is_refused(tmp_path):
    rc, out = run(tmp_path, "a3")
    assert rc != 0, out
    lines = [line for line in out.splitlines() if not re.match(r"^[=-]{4,}$", line)]
    start = lines.index("REFUSED  alpha  nothing was changed")
    assert lines[start + 1:start + 5] == [
        "  --limit names only hosts marked cassandra_node_state: absent:", "    a3",
        "  a host marked absent is no node of a run",
        "  WAY OUT  run again with --limit on nodes of the cluster, or without --limit"], out
    assert "Checking the cluster" not in out, out


@pytest.mark.playbook
def test_an_absent_host_in_the_limit_is_said_left_out(tmp_path):
    rc, out = run(tmp_path, "a1,a3")
    assert "Checking the cluster (2 nodes; --limit: a1; left out, marked absent: a3)" in out, out
    assert "REFUSED  alpha" not in out, out


@pytest.mark.playbook
def test_topology_removing_an_absent_host_says_no_left_out(tmp_path):
    # (audit r1 A: topology removes the hosts marked absent: not "left out", never refused for them)
    (tmp_path / "hosts.yml").write_text(INVENTORY)
    rc, out = run_playbook(["-i", tmp_path / "hosts.yml", "community.cassandra.topology", "--check", "--limit", "alpha"],
                           env=ENV)
    assert "left out, marked absent" not in out and "REFUSED  alpha" not in out, out


@pytest.mark.playbook
def test_a_retry_file_is_read_as_the_limit(tmp_path):
    # (audit r1 B: --limit @file: its hosts, no "Could not match supplied host pattern" warning)
    (tmp_path / "retry").write_text("a3\n")
    rc, out = run(tmp_path, "@%s" % (tmp_path / "retry"))
    assert "REFUSED  alpha  nothing was changed" in out and "Could not match" not in out, out


def test_remove_dead_node_target_is_not_said_left_out():
    # (round 3 B: remove_dead_node's target is the host marked absent it removes)
    import yaml
    from ansible_collections.community.cassandra.tests.unit.helpers import render
    path = __file__.split("/tests/", maxsplit=1)[0] + "/playbooks/preflight.yml"
    with open(path, encoding="utf-8") as f:
        play = yaml.safe_load(f)[1]
    dead = render(play["vars"]["_cassandra_preflight_dead"], _cassandra_preflight_target="dead",
                  cassandra_target_nodes="a3")
    assert dead == ["a3"]
    assert render(play["vars"]["_cassandra_preflight_dead"], _cassandra_preflight_target="leave",
                  cassandra_target_nodes="a3") == []

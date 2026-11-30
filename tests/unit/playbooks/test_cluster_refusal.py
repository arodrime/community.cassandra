from __future__ import (absolute_import, division, print_function)
__metaclass__ = type

# An inventory of two clusters and none named (or a wrong name): the
# operation playbooks stop in their first play, on localhost, with the
# lookup's refusal as a verdict of the ops callback, before any play on the
# nodes (whose hosts would fail on it with a raw Ansible error). Run by
# ansible-playbook on the collection's playbooks: no node is reached.

import re
import subprocess

import pytest

from ansible_collections.community.cassandra.tests.unit.helpers import LOCAL, run_playbook

pytestmark = pytest.mark.playbook

INVENTORY = """
[orders]
o1
[orders_dc1]
o1
[billing]
b1
[billing_dc1]
b1
"""
# the verdict line alone (red under the ops callback), then why and what to do: never one of several clusters to
# paste; each line within 72 columns (Ansible's "ERROR! " before the first under --limit)
WAY_OUT = [
    "Name the cluster to run on, in the command:",
    "  -e cassandra_hosts=<cluster>",
    "or in front of it:",
    "  CASSANDRA_CLUSTER=<cluster> ansible-playbook ...",
]
GAP = ["", "", "----", ""]
HEAD = ["====", ""]
NONE_NAMED = HEAD + ["REFUSED  no cluster named  nothing was changed"] + GAP + [
    "this inventory has 2 clusters: billing, orders"] + WAY_OUT


def run(tmp_path, playbook, *args, **env_vars):
    (tmp_path / "inventory").write_text(INVENTORY)
    env = dict(ANSIBLE_STDOUT_CALLBACK="community.cassandra.ops", ANSIBLE_HOST_KEY_CHECKING="0", ANSIBLE_FORCE_COLOR="0",
               PWD=str(tmp_path), COLUMNS="80")
    env.update(env_vars)
    unset = ("ANSIBLE_CONFIG", "ANSIBLE_INVENTORY") + (() if "CASSANDRA_CLUSTER" in env_vars else ("CASSANDRA_CLUSTER",))
    rc, out = run_playbook(["-i", "inventory"] + LOCAL + ["community.cassandra." + playbook] + list(args), env, unset,
                           cwd=tmp_path, stdin=subprocess.DEVNULL)
    assert "Traceback" not in out and "unhandled" not in out and "exception" not in out, out
    # each rule as 4 of its characters (its width is the terminal's)
    return rc, [re.sub(r"^([-=])\1{3,}$", lambda m: m.group(1) * 4, line) for line in out.splitlines()]


@pytest.mark.parametrize("playbook,args", [
    ("status", []),
    ("apply_config", []),
    ("add_node", ["-e", "cassandra_target_nodes=o1"]),
    ("status", ["--tags", "nothing"]),  # the check runs under --tags too
])
def test_no_cluster_named(tmp_path, playbook, args):
    rc, lines = run(tmp_path, playbook, *args)
    assert rc != 0
    assert lines == NONE_NAMED


def test_empty_cassandra_hosts(tmp_path):
    rc, lines = run(tmp_path, "status", "-e", "cassandra_hosts=")
    assert rc != 0
    assert lines == HEAD + ["REFUSED  no cluster named  nothing was changed"] + GAP + [
        "-e cassandra_hosts is empty", "this inventory has 2 clusters: billing, orders"] + WAY_OUT


def test_typo_in_cassandra_hosts(tmp_path):
    rc, lines = run(tmp_path, "status", "-e", "cassandra_hosts=ordrs")
    assert rc != 0
    assert lines == HEAD + ["REFUSED  cassandra_hosts names no cluster  nothing was changed"] + GAP + [
        "cassandra_hosts=ordrs",
        "no group of that name in the inventory",
        "its groups: billing, billing_dc1, orders, orders_dc1",
        "Name the cluster's group: -e cassandra_hosts=<group>"]


@pytest.mark.parametrize("playbook", ["status", "apply_config"])  # (audit r2 A: apply_config's way out args too)
def test_unknown_cassandra_cluster(tmp_path, playbook):
    rc, lines = run(tmp_path, playbook, CASSANDRA_CLUSTER="ordrs")
    assert rc != 0
    assert lines == HEAD + ["REFUSED  CASSANDRA_CLUSTER names no cluster  nothing was changed"] + GAP + [
        "CASSANDRA_CLUSTER=ordrs",
        "no group of that name with hosts", "no host with that cassandra_cluster_name",
        "this inventory has 2 clusters: billing, orders",
        # (audit r1 A: forms that work while the variable is set)
        "Name the cluster to run on, in front of the command:", "  CASSANDRA_CLUSTER=<cluster> ansible-playbook ...",
        "or unset CASSANDRA_CLUSTER, then add -e cassandra_hosts=<cluster>"]


def test_only_the_verdict_line_is_red(tmp_path):
    rc, lines = run(tmp_path, "status", ANSIBLE_FORCE_COLOR="1", ANSIBLE_NOCOLOR="0")
    assert rc != 0
    red = [line for line in lines if "\x1b[0;31m" in line]
    assert red == ["\x1b[0;31mREFUSED  no cluster named  nothing was changed\x1b[0m"]
    assert any("  -e cassandra_hosts=<cluster>" in line for line in lines)  # shown, not red


def test_under_limit_the_hosts_fail_on_it(tmp_path):
    """--limit skips the localhost play: the first play's hosts stop the run on the same refusal (Ansible's
    error around it), never a run of no play that ends ok."""
    rc, lines = run(tmp_path, "status", "--limit", "o1")
    assert rc != 0
    said = "\n".join(lines)
    assert "REFUSED  no cluster named  nothing was changed\n\nthis inventory has 2 clusters: billing, orders" in said, said
    # the block within 79 columns, from its REFUSED (Ansible's own words around it: "[ERROR]: ... failed: ",
    # "ERROR! ", its Origin: line)
    start = next(i for i, line in enumerate(lines) if "REFUSED" in line)
    block = [lines[start][lines[start].find("REFUSED"):]] + lines[start + 1:start + 3 + len(WAY_OUT)]  # (a blank, why)
    assert block[-1] == WAY_OUT[-1] and max(len(line) for line in block) <= 79, block

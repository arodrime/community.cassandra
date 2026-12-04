from __future__ import (absolute_import, division, print_function)
__metaclass__ = type

# decommission_node refuses before any change (a seed, too few nodes for the
# replicas, a CQL login refused...): one REFUSED block, "nothing was changed"
# under --check or not, each problem on its line, cqlsh's error by its cause
# (none of its text). Rendered by Ansible.

import json
import os
import subprocess
import warnings

import pytest
import yaml

from ansible.plugins.loader import init_plugin_loader
from ansible_collections.community.cassandra.tests.unit.helpers import LOCAL, render, run_playbook

with warnings.catch_warnings():  # already done under ansible-test
    warnings.simplefilter("ignore")
    init_plugin_loader()  # the cassandra_hosts lookup, under plain pytest too

TOP = os.path.join(os.path.dirname(__file__), "..", "..", "..")
with open(os.path.join(TOP, "playbooks", "decommission_node.yml"), encoding="utf-8") as f:
    PLAY = next(p for p in yaml.safe_load(f) if p.get("name") == "Check the nodes to remove")
CHECK = next(t for t in PLAY["tasks"] if t.get("name") == "Check this node")
RECORD, STOP = CHECK["rescue"]
FORGET = CHECK["block"][0]
REPLICAS = next(t for t in CHECK["block"] if t.get("name") == "Every datacenter keeps enough nodes for its replicas")
GROUPS = {"all": ["n1", "n2", "n3"], "prod": ["n1", "n2", "n3"]}


def refusal(result, host="n3", task=None):
    variables = dict(RECORD["vars"], ansible_failed_result=result, inventory_hostname=host, _staying=["n1", "n2"],
                     groups=GROUPS, cassandra_hosts="prod", ansible_failed_task=task or {"name": "x"})
    return render(RECORD["ansible.builtin.set_fact"]["_cassandra_decommission_refusal"], **variables)


def block(refusals, cluster="Prod"):
    hostvars = dict((h, {"_cassandra_decommission_refusal": r}) for h, r in refusals.items())
    variables = dict(STOP["vars"], ansible_play_hosts_all=list(refusals) + ["n9"], hostvars=hostvars,
                     cassandra_cluster_name=cluster)
    return render(STOP["ansible.builtin.fail"]["msg"], **variables).split("\n")


def test_a_refusal_is_one_refused_block():
    assert STOP["vars"]["cassandra_output"] is True and STOP["run_once"] is True
    assert CHECK["vars"]["cassandra_output_rescued"] is True  # no "(the playbook handles it)" line before it
    assert [t["name"] for t in CHECK["rescue"]] == ["Record the refusal", "Stop here"]  # no FAILED recap
    # a run_once check refuses every node the same: said once
    same = ["Removing n3 leaves too few nodes:", "  app needs 3 replicas in dc1, which would keep 2 node(s)", "Lower..."]
    assert block({"n3": same, "n4": same}) == [
        "REFUSED  decommission_node  Prod  nothing was changed",
        "  Removing n3 leaves too few nodes:",
        "    app needs 3 replicas in dc1, which would keep 2 node(s)",
        "  Lower..."]
    assert block({"n3": ["n3 is in cassandra_seeds: ..."], "n4": ["n4 is in cassandra_seeds: ..."]})[1:] == [
        "  n3 is in cassandra_seeds: ...", "  n4 is in cassandra_seeds: ..."]


def test_a_refusal_within_79_columns():
    # the seed refusal (hostile S9a): its next lines under its text, 79 columns at most
    seed = render(task_named("A node in cassandra_seeds can't be removed")["ansible.builtin.assert"]["fail_msg"],
                  inventory_hostname="h-n2")
    assert block({"h-n2": [seed]}) == [
        "REFUSED  decommission_node  Prod  nothing was changed",
        "  h-n2 is in cassandra_seeds: take it out of cassandra_seeds in the inventory;",
        "    decommission_node then applies the new seed list on the other nodes before",
        "    it removes it."]


def task_named(name):
    return next(t for t in CHECK["block"] if t.get("name") == name)


def test_the_replica_problems_one_per_line():
    problems = ["system_auth needs 3 replicas in dc1, which would keep 2 node(s)",
                "system_distributed (SimpleStrategy, RF 3) needs 3 nodes, the cluster would keep 2"]
    msg = render(REPLICAS["ansible.builtin.assert"]["fail_msg"], _leaving=["n3"], _problems=problems)
    # the ways out one per line, the option exactly as typed
    assert msg == ["Removing n3 leaves too few nodes:", "  " + problems[0], "  " + problems[1],
                   "WAY OUT  either:", "  lower their replication (ALTER KEYSPACE), then repair, then run this again",
                   "  -e cassandra_decommission_force=true   (those replicas are then lost, and QUORUM can fail)"]
    assert refusal({"msg": msg}) == msg  # it names the node already


def test_a_cql_login_refused_by_its_cause_no_driver_dump():
    err = ("Using ssl: False\nConnection error: ('Unable to connect to any servers', {'10.0.0.1:9042': "
           "AuthenticationFailed('Failed to authenticate to 10.0.0.1:9042: Error from server: code=0100 [Bad credentials] "
           "message=\"Provided username opsadmin and/or password are incorrect\"')})")
    said = refusal({"msg": "module execution failed", "err": err})
    assert said == ["n1 refused the CQL login (CQL authentication is on): check cassandra_cql_username and"
                    " cassandra_cql_password (e.g. group_vars/prod/secrets.yml, vaulted)."]
    assert refusal({"msg": "module execution failed", "err": "AuthenticationFailed('Remote end requires authentication')"}) == said
    # another cqlsh failure: its cause, then what to check
    said = refusal({"msg": "module execution failed", "err": "Connection error: ('Unable to connect to any servers', "
                                                             "{'10.0.0.1:9042': ConnectionRefusedError(111)})"})
    assert said == ["cqlsh failed on n1 (no connection): the keyspaces' replication not read; check that Cassandra"
                    " runs there and takes CQL connections, then run this again."]
    said = refusal({"msg": "module execution failed", "err": "Using ssl: False\nSyntaxException: line 1:7 no viable"})
    assert said == ["cqlsh failed on n1 (SyntaxException: line 1:7 no viable): the keyspaces' replication not read;"
                    " check that Cassandra runs there and takes CQL connections, then run this again."]
    # cqlsh that could not start (ansible-core 2.19: rc 2, "Error executing command.", no output): named, its way out
    cqlsh = {"action": "community.cassandra.cassandra_cqlsh", "name": "Read the keyspaces' replication from a node that stays"}
    missing = {"msg": "Error executing command.", "rc": 2, "err": ""}
    assert refusal(missing, task=cqlsh) == [
        "cqlsh failed on n1 (rc 2: the program, or the #! interpreter it names, is missing): the keyspaces' replication"
        " not read; cassandra_cqlsh_command: the full path of a cqlsh that starts there, then run this again."]
    # the same error of another task (a command not found): not cqlsh's
    assert refusal(missing, task={"action": "ansible.builtin.command", "name": "x"}) == ["n3: Error executing command."]


def test_the_node_named_when_the_message_does_not():
    assert refusal({"msg": ["n3 is in cassandra_seeds: take it out"]}) == ["n3 is in cassandra_seeds: take it out"]
    assert refusal({"msg": "dc2 would keep no seed"}) == ["n3: dc2 would keep no seed"]
    assert refusal({"msg": "n30 is a seed"}) == ["n3: n30 is a seed"]  # n30 is not n3
    # a check of the whole cluster (run once): about the cluster, no node named
    assert refusal({"msg": "dc2 would keep no seed"}, task={"name": "Every datacenter keeps a seed", "run_once": True}) == [
        "dc2 would keep no seed"]


def test_only_the_nodes_that_failed_say_why():
    # any_errors_fatal brings the nodes that passed into the rescue too (no failure of their own): nothing for
    # them, and none left from an earlier play (topology runs add_node's first)
    assert FORGET["name"] == "Forget an earlier failure"
    assert FORGET["ansible.builtin.set_fact"] == {"ansible_failed_result": {}, "ansible_failed_task": {}}
    assert render("{{ %s }}" % RECORD["when"], ansible_failed_result={}) is False
    assert render("{{ %s }}" % RECORD["when"], ansible_failed_result={"msg": "n3 is in cassandra_seeds"}) is True


@pytest.mark.playbook
@pytest.mark.parametrize("run_once, said", [(None, "n3 is in cassandra_seeds: take it out"),
                                            (True, "dc2 would keep no seed")])
def test_a_refusal_with_no_deprecation_warning(tmp_path, run_once, said):
    # ansible-playbook for real: a failed task that does not set run_once has it none in ansible_failed_task
    # (| bool warned on it from ansible-core 2.19, the seed refusal of decommission_node)
    check = {"name": "Check", "ansible.builtin.assert": {"that": False, "fail_msg": said, "quiet": True}}
    if run_once:
        check["run_once"] = True
    play = {"hosts": "all", "gather_facts": False,
            "tasks": [{"name": "Check this node", "block": [check],
                       "rescue": [RECORD, {"name": "Say it", "ansible.builtin.debug": {
                           "msg": "SAID {{ _cassandra_decommission_refusal | to_json }}"}}]}]}
    (tmp_path / "play.yml").write_text(json.dumps([play]))
    (tmp_path / "hosts.ini").write_text("n3\n")
    # the deprecation warnings shown (ansible-test turns them off)
    env = dict(ANSIBLE_STDOUT_CALLBACK="default", ANSIBLE_DEPRECATION_WARNINGS="1")
    rc, out = run_playbook(["-i", str(tmp_path / "hosts.ini")] + LOCAL + [str(tmp_path / "play.yml")], env,
                           ["ANSIBLE_CONFIG"], cwd=tmp_path, stdin=subprocess.DEVNULL)
    assert rc == 0 and "DEPRECATION" not in out and 'SAID [\\"%s\\"]' % said in out, out  # (no node prefix)

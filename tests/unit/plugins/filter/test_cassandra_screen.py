from __future__ import (absolute_import, division, print_function)
__metaclass__ = type

import os

import pytest
import yaml

from ansible_collections.community.cassandra.plugins.filter.cassandra_screen import (
    cassandra_decommission_screen, cassandra_reset_warnings, cassandra_screen)

SPEC = {
    "operation": "stop_rack", "summary": "dc1 / rack2 of Orders",
    "intro": ["Stops Cassandra on every node of the rack at once.", ""],
    "blocks": [{"title": "node2  10.0.0.2", "lines": ["drained, then stopped", {"pre": ["  a   b", "  c   d"]}]},
               {"title": "node5  10.0.0.5"}],
    "after": ["They stay down until start_rack."],
    "warnings": [
        {"label": "replication", "each": ["orders has 2 replicas in dc1: with one down, (LOCAL_)QUORUM fails",
                                          "orders has 2 replicas in dc1: with one down, (LOCAL_)QUORUM fails"]},
        {"label": "replicas", "text": ["forced although:", "orders loses 2 replicas", "events loses 2 replicas"]},
        {"label": "empty", "text": ""},
        {"label": "data loss", "text": "everything is deleted.", "real_run": True},
    ],
}
SESSION = ("not inside tmux or screen: if this SSH session drops, the run stops (the operation itself goes on,"
           " unwatched; run it inside tmux or screen)")

# the title (the operation in capitals, what it does to whom, where), how, a blank line, the node table and the
# notes, the warnings together (one under the other, a longer one's next line under its text), the question's place
REAL = """\
STOP RACK  dc1 / rack2 of Orders
  Stops Cassandra on every node of the rack at once.

  node2  10.0.0.2
    drained, then stopped
      a   b
      c   d
  node5  10.0.0.5
  They stay down until start_rack.

WARNING  replication: orders has 2 replicas in dc1: with one down,
         (LOCAL_)QUORUM fails
WARNING  replicas: forced although:
         - orders loses 2 replicas
         - events loses 2 replicas
WARNING  data loss: everything is deleted.
WARNING  not inside tmux or screen: if this SSH session drops, the run stops
         (the operation itself goes on, unwatched; run it inside tmux or
         screen)"""


def test_layout():
    assert cassandra_screen(SPEC, session=SESSION) == REAL


def test_check_names_the_real_run_warnings_on_one_line():
    # the warnings together, then in the question's place what --check means, one blank line apart
    expected = REAL.split("\nWARNING  data loss:", maxsplit=1)[0] + \
        "\n(A real run would also warn about: data loss, not inside tmux or screen.)" + \
        "\n\n--check: nothing will be changed"
    assert cassandra_screen(SPEC, check=True, session=SESSION) == expected


def test_no_question():
    lines = cassandra_screen(SPEC, asks=False).split("\n")
    assert lines[-2:] == ["", "cassandra_operation_confirm is false: no question, the run goes on."]
    assert "tmux" not in "\n".join(lines)  # no session given: short operation


def test_wrapping_keeps_words_and_paths_whole():
    path = "/var/lib/cassandra/" + "x" * 120
    text = cassandra_screen({"operation": "op", "intro": ["word " * 30 + path]})
    lines = text.split("\n")
    assert all(len(line) <= 79 for line in lines if path not in line)  # (an 80-column terminal)
    assert lines[-1].strip() == path
    assert lines[1].startswith("  word word")


def test_rows_and_blocks_notes_and_the_checks_notes():
    # a block with a row is a row of the node table (its title's fields, then the row); one without keeps its
    # lines under its title; the notes (after, the checks' NOTE lines) under the table; the checks' WARNING lines
    # with the warnings
    text = cassandra_screen({"operation": "op", "intro": ["one", "two"],
                             "blocks": [{"title": "node1", "lines": ["a", "b"]},
                                        {"title": "node2  10.0.0.2  dc1 / r1", "row": "about 1 GiB to stream"}],
                             "after": ["three", "", "four"]}, notes=["WARNING  x is set", "NOTE  y"])
    assert text.split("\n") == ["OP", "  one", "  two", "", "  node2  10.0.0.2  dc1 / r1  about 1 GiB to stream",
                                "  node1", "    a", "    b", "  three", "  four", "  NOTE  y", "", "WARNING  x is set"]


def test_a_long_row_goes_on_under_its_text():
    # add_node's row of a node it resets (hostile S2c: 326 columns): its next lines under its text, cut between
    # words; a column too far right for 30 columns of text: the text under the title, 4 columns in
    reset = ("about 398.7 KiB to stream; h-n4 (dc1/r1): has data (64.8 MiB, cluster 'Hostile Cluster', user keyspaces"
             " app) — will be reset")
    text = cassandra_screen({"operation": "op", "blocks": [{"title": "h-n4  10.0.0.5  dc1 / r1", "row": reset},
                                                           {"title": "h-n5  10.0.0.6  dc1 / r1", "row": "short"}]})
    under = " " * 28
    assert text.split("\n")[2:] == [
        "  h-n4  10.0.0.5  dc1 / r1  about 398.7 KiB to stream; h-n4 (dc1/r1): has data",
        under + "(64.8 MiB, cluster 'Hostile Cluster', user",
        under + "keyspaces app) — will be reset",
        "  h-n5  10.0.0.6  dc1 / r1  short"]
    title = "h-" + "n" * 50 + "  10.0.0.5  dc1 / r1"
    lines = cassandra_screen({"operation": "op", "blocks": [{"title": title, "row": reset}]}).split("\n")[2:]
    assert lines[:2] == ["  " + title, "      about 398.7 KiB to stream; h-n4 (dc1/r1): has data (64.8 MiB, cluster"], lines
    assert all(len(line) <= 79 for line in lines), lines


def test_a_lead_in_and_its_table_stay_together():
    text = cassandra_screen({"operation": "op", "intro": ["Check that:", {"pre": []}, {"pre": ["  - a", "  - b"]}, "next"]})
    assert text.split("\n") == ["OP", "  Check that:", "    - a", "    - b", "  next"]


def test_minimal_spec():
    assert cassandra_screen({"operation": "apply_config"}) == "APPLY CONFIG"
    assert cassandra_screen({}) == ""


def test_the_build_under_the_title(monkeypatch):
    from ansible_collections.community.cassandra.plugins.plugin_utils import cassandra_build
    monkeypatch.setattr(cassandra_build, "label", lambda: "community.cassandra 3.0.0-rc1, commit 1a2b3c4d5e6f")
    assert cassandra_screen({"operation": "apply_config", "summary": "prod", "build": True, "intro": ["Live changes."]}) \
        .split("\n") == ["APPLY CONFIG  prod", "  made by:  community.cassandra 3.0.0-rc1, commit 1a2b3c4d5e6f",
                         "  Live changes."]


NODES = [{"name": "node%d" % i, "address": "10.0.0.%d" % i, "dc": "dc1" if i < 7 else "dc2",
          "rack": "rack%d" % (i % 2 + 1), "seed": i == 1} for i in range(1, 9)]


def ring(skip=()):
    out = {}
    for n in NODES:
        if n["name"] not in skip:
            out.setdefault(n["dc"], {"nodes": []})["nodes"].append(
                {"address": n["address"], "rack": n["rack"], "load": "1 GiB", "owns": "?", "status": "U", "state": "N"})
    return out


def test_decommission_two_racks_rf2_goes_to_the_rack():
    keyspaces = {"orders": {"class": "NetworkTopologyStrategy", "rf": {"dc1": 2, "dc2": 1}}}
    spec = cassandra_decommission_screen([{"name": "node3"}], NODES, ring(), keyspaces, "node1")
    assert spec["summary"] == "remove node3"
    assert spec["intro"] == ["One node to remove: node3. It streams its data to the nodes that stay (hours on a big"
                             " node), then Cassandra is stopped and disabled on it."]
    assert spec["operation"] == "decommission_node"
    assert spec["blocks"] == [{"title": "node3  10.0.0.3  dc1 / rack2", "lines": [
        "not a seed",
        "load 1 GiB, share unknown (the keyspaces replicate differently)",
        "data goes to the other nodes of rack2 (2 racks in dc1, its replication factor): node1, node5",
        "runs on node3 (nodetool decommission), the ring checked from node1 before and after",
        "end state: out of the ring, Cassandra stopped and disabled, its data left on disk"],
        "step": {"node": "node3", "dc": "dc1", "rack": "rack2", "text": "load 1 GiB -> node1, node5 (the other nodes of rack2)"},
        "row": "load 1 GiB -> node1, node5 (the other nodes of rack2)"}]
    assert spec["after"] == ["Afterwards dc1 keeps 5 nodes: node1, node2, node4, node5, node6.",
                             "Then empty node3 (reset_node) before reusing the host, and re-import the cluster to drop it"
                             " from the inventory: the commands are printed at the end."]
    assert spec["warnings"] == []


def test_decommission_racks_not_the_rf_goes_to_the_datacenter():
    keyspaces = {"orders": {"class": "NetworkTopologyStrategy", "rf": {"dc1": 3}},
                 "events": {"class": "NetworkTopologyStrategy", "rf": {"dc1": 2}}}
    spec = cassandra_decommission_screen([{"name": "node3"}], NODES, ring(), keyspaces, "node1")
    assert "data goes to the other nodes of dc1: node1, node2, node4, node5, node6" in spec["blocks"][0]["lines"]


def test_decommission_multi_dc_simple_strategy_and_order():
    keyspaces = {"system_auth": {"class": "SimpleStrategy", "rf": {"*": 1}}}
    spec = cassandra_decommission_screen([{"name": "node7"}, {"name": "node8"}], NODES, ring(), keyspaces, "node1")
    first, second = spec["blocks"]
    assert first["lines"][2:4] == [
        "data goes to the other nodes of dc2: node8; SimpleStrategy keyspaces (system_auth): any node of the cluster",
        "node8 is removed later and hands this data on again"]
    assert second["lines"][2] == ("data goes to the other nodes of dc2: none; SimpleStrategy keyspaces (system_auth):"
                                  " any node of the cluster")
    # the same on one line (topology's plan)
    assert first["step"]["text"] == "load 1 GiB -> node8; SimpleStrategy keyspaces: any node; node8 removed later"
    assert second["step"]["text"] == "load 1 GiB -> none (no node left in dc2); SimpleStrategy keyspaces: any node"
    assert spec["intro"][0].startswith("2 nodes to remove, one after the other: first node7, then node8.")
    assert spec["after"][0] == "Afterwards dc2 has no node left."


def test_decommission_states_and_no_ring():
    spec = cassandra_decommission_screen([{"name": "node5", "state": "decommissioned"}, {"name": "node6", "state": "leaving"}],
                                         NODES, {}, {}, "node1")
    assert spec["blocks"][0]["lines"] == [
        "not a seed", "already out of the ring (an earlier run): Cassandra only stopped and disabled on it"]
    # without a ring: the inventory's nodes, no load line
    assert spec["blocks"][1]["lines"][1:3] == [
        "still leaving (a decommission an earlier run started): waited for",
        "data goes to the other nodes of dc1: node1, node2, node3, node4"]


def test_decommission_node_missing_from_the_ring():
    spec = cassandra_decommission_screen([{"name": "node6"}], NODES, ring(skip=("node6",)), {}, "node1")
    assert spec["blocks"][0]["lines"][1] == "not in the ring as node1 sees it"


def test_decommission_forced_replication():
    spec = cassandra_decommission_screen([{"name": "node6"}], NODES, ring(), {}, "node1",
                                         replication_problems=["orders needs 3 replicas in dc1, which would keep 2 node(s)"])
    assert spec["warnings"] == [{"label": "replication", "text": [
        "cassandra_decommission_force is true: the removal goes on although too few nodes are left for some keyspaces;"
        " those replicas are lost and QUORUM can fail:", "orders needs 3 replicas in dc1, which would keep 2 node(s)"]}]


def test_reset_warnings_one_per_node_with_something_to_do():
    plans = [
        {"name": "node7", "plan": {"stop": "True", "disable": True, "delete": ["/d/data/system", "/d/commitlog/a.log"],
                                   "dirs": ["/d/data (data; from the inventory): 1 entries: system"]}},
        {"name": "node8", "plan": {"stop": False, "disable": False, "delete": [], "dirs": ["/d/data: empty or missing"]}},
        {"name": "node9", "plan": {"stop": False, "disable": "True", "delete": [], "dirs": []}},
    ]
    warnings = cassandra_reset_warnings(plans)
    assert warnings == [
        {"label": "data loss", "real_run": True,
         "text": ["node7: Cassandra stopped, kept from starting at boot, then 2 entries DELETED for good"
                  " (no snapshot, no backup), in:", {"pre": ["/d/data (data; from the inventory): 1 entries: system"]}]},
        {"label": "reset", "real_run": True, "text": "node9: kept from starting at boot first (nothing to delete)"},
    ]
    text = cassandra_screen({"operation": "add_node", "warnings": warnings})
    assert "WARNING  data loss: node7: Cassandra stopped, kept from starting at boot, then\n         2 entries DELETED" in text
    assert "         /d/data (data; from the inventory): 1 entries: system" in text  # under the warning's text
    assert "(A real run would also warn about: data loss, reset.)" in cassandra_screen(
        {"operation": "add_node", "warnings": warnings}, check=True)
    assert cassandra_reset_warnings([]) == []
    # a directory's line past 79 columns under the warning (hostile S2c): its next lines 2 columns more
    long_dir = ("/var/lib/cassandra/data (data; from inventory, cassandra.yaml): 6 entries: app, system, system_auth,"
                " system_distributed, system_schema, system_traces")
    plans = [{"name": "h-n4", "plan": {"stop": False, "disable": False, "delete": ["/x"], "dirs": [long_dir]}}]
    lines = cassandra_screen({"operation": "add_node", "warnings": cassandra_reset_warnings(plans)}).split("\n")
    assert lines[-3:] == ["         /var/lib/cassandra/data (data; from inventory, cassandra.yaml): 6",
                          "           entries: app, system, system_auth, system_distributed,",
                          "           system_schema, system_traces"], lines


def test_a_step_of_another_playbook_asks_nothing():
    text = cassandra_screen({"operation": "add_node", "summary": "node7 into dc1 of c"}, asked_by="topology")
    assert text == "ADD NODE  node7 into dc1 of c\n\nA step of topology, confirmed on its screen: no question here."
    # --check says so in its place: nothing changes
    assert cassandra_screen({"operation": "add_node"}, check=True, asked_by="topology").endswith(
        "--check: nothing will be changed")


def test_a_warning_s_command_stays_whole_on_a_line_of_its_own():
    # the seeds warning's "then apply it live: ansible-playbook ...": cut between its arguments (" \\"), never
    # between words at 79 columns
    note = ("WARNING  Seeds  dc1  n1 (r1), n3 (r1)  2 seeds on r1, none on r2: put them on different racks\n"
            "then apply it live: ansible-playbook -i inventories/prod.yml community.cassandra.change_seeds")
    lines = cassandra_screen({"operation": "op"}, notes=[note]).split("\n")
    assert lines[-3:] == ["         - then apply it live:",
                          "             ansible-playbook -i inventories/prod.yml \\",
                          "               community.cassandra.change_seeds"]
    short = cassandra_screen({"operation": "op"}, notes=["WARNING  x\nthen: ansible-playbook community.cassandra.y"])
    assert short.rsplit("\n", maxsplit=1)[-1] == "         - then: ansible-playbook community.cassandra.y"


def test_the_guide_s_plan_is_the_screen_s():
    # docs/docsite/rst/guide_output.rst showed the ADD NODE plan at 100 columns after plans went to 79
    import os
    path = os.path.join(os.path.dirname(__file__), "..", "..", "..", "..", "docs", "docsite", "rst", "guide_output.rst")
    with open(path, encoding="utf-8") as f:
        doc = f.read().split("\n")
    first = doc.index("    ADD NODE  node4, node5 into dc1 of prod")
    shown = [line[4:] for line in doc[first:doc.index("    Cluster: prod")]]  # (the question: confirm_ask.yml)
    spec = {"operation": "add_node", "summary": "node4, node5 into dc1 of prod",
            "intro": ["one node at a time; each streams its share of the data, progress every 30s, stop after 30m"
                      " without progress"],
            "blocks": [{"title": "node4  10.0.0.4  dc1 / rack1", "row": "about 404.5 KiB to stream"},
                       {"title": "node5  10.0.0.5  dc1 / rack1", "row": "about 404.5 KiB to stream"}],
            "after": ["afterwards: Cassandra 5.0.9, Java 17 (package), Medusa off"],
            "warnings": [{"text": "node4: -XX:-UseBiasedLocking is not known to Java 17: the JVM would not start"}]}
    session = ("not inside tmux or screen: if this SSH session drops, the run stops (the operation itself goes on,"
               " unwatched; run it inside tmux or screen)")
    assert cassandra_screen(spec, session=session).split("\n") == shown[:-1]
    assert max(len(line) for line in shown) <= 79


def test_a_note_of_several_lines_is_a_block_of_its_own():
    """(2026-11-26) a typo in a variable name went unnoticed among the warnings: a note of several lines (the
    unknown-variable warning) has a blank line above and under it; one-line warnings stay together."""
    from ansible_collections.community.cassandra.plugins.filter.cassandra_summary import cassandra_notes_lines
    typo = ("WARNING  probably a typo in a variable name, not known to this collection:\n"
            "cassandra_log_consol\nset for: all 3 nodes\nno role or playbook reads it")
    notes = ["WARNING  n1: first", typo, "WARNING  n2: second", "WARNING  n3: third"]
    screen = cassandra_screen({"operation": "apply_config", "summary": "test_cluster"}, notes=notes).split("\n")
    at = screen.index("WARNING  probably a typo in a variable name, not known to this collection:")
    assert screen[at - 2:at] == ["WARNING  n1: first", ""]
    assert screen[at + 1:] == ["         - cassandra_log_consol", "         - set for: all 3 nodes",
                               "         - no role or playbook reads it", "",
                               "WARNING  n2: second", "WARNING  n3: third"]
    lines = cassandra_notes_lines(notes)
    assert lines == ["WARNING  n1: first", "", "WARNING  probably a typo in a variable name, not known to this collection:",
                     "         cassandra_log_consol", "         set for: all 3 nodes",
                     "         no role or playbook reads it", "", "WARNING  n2: second", "WARNING  n3: third"]


@pytest.mark.parametrize("playbook", ["rolling_restart", "rolling_reboot", "update_java", "apply_config"])
def test_a_rolling_run_s_header_says_how_to_resume(playbook):
    """A Ctrl+C or a lost connection outside the pause after each node (a node left drained) gets no way out of
    its own: the header of every rolling run says it, under its intro, 79 columns at most."""
    top = os.path.join(os.path.dirname(__file__), "..", "..", "..", "..")
    with open(os.path.join(top, "playbooks", playbook + ".yml"), encoding="utf-8") as f:
        text = f.read()
    specs = [t["vars"]["cassandra_screen"] for p in yaml.safe_load(text) for t in _all_tasks(p.get("tasks"))
             if "cassandra_screen" in (t.get("vars") or {})]
    # (rolling_restart's rack mode: a drained rack stops a resume at its health check, no such line)
    assert [spec.get("resume") for spec in specs] == [
        "{{ not _rack | bool }}" if playbook == "rolling_restart" else True], playbook
    lines = cassandra_screen({"operation": playbook, "summary": "n1..n3 of c", "intro": ["Drains each node."],
                              "resume": True}).split("\n")
    at = lines.index("  Drains each node.") + 1
    assert lines[at:at + 2] == ["  Interrupted after a node started (Ctrl+C, lost connection):",
                                "    same command + -e cassandra_rolling_resume=true"]
    assert max(len(line) for line in lines) <= 79
    for spec, check in ((dict(SPEC), False), (dict(SPEC, resume="False"), False), (dict(SPEC, resume=True), True)):
        assert "cassandra_rolling_resume" not in cassandra_screen(spec, check=check)  # (--check: nothing drained)


def _all_tasks(tree):
    for t in tree or []:
        yield t
        for key in ("block", "rescue", "always"):
            yield from _all_tasks(t.get(key))

# Copyright: Contributors to the community.cassandra collection
# GNU General Public License v3.0+ (see COPYING or https://www.gnu.org/licenses/gpl-3.0.txt)
"""A rolling operation says when Ctrl+C is safe: its node recorded done in the progress file (a resume goes on from
the next one), until the next node's turn starts; not after the last node, not under --check, not for a batch."""

from __future__ import absolute_import, division, print_function
__metaclass__ = type

import os

import yaml

from ansible_collections.community.cassandra.tests.unit.helpers import render

TOP = os.path.join(os.path.dirname(__file__), "..", "..", "..")
with open(os.path.join(TOP, "roles", "cassandra_operation", "tasks", "node_operation.yml"), encoding="utf-8") as f:
    BLOCK = yaml.safe_load(f)[1]["block"]
NAMES = [t["name"] for t in BLOCK]
SAY = BLOCK[NAMES.index("Say when Ctrl+C is safe")]


def said(host, done=(), **extra):
    variables = dict(SAY["vars"], inventory_hostname=host, ansible_play_hosts_all=["n1", "n2", "n3"],
                     cassandra_progress_done=list(done), cassandra_progress_file="/p.done", ansible_check_mode=False)
    variables.update(extra)
    if not all(render("{{ %s }}" % w, **variables) for w in SAY["when"]):
        return None
    return render(SAY["ansible.builtin.debug"]["msg"], **variables)


def test_said_right_after_the_node_is_recorded_done():
    assert NAMES.index("Say when Ctrl+C is safe") == NAMES.index("Add the node to the progress file") + 1


def test_the_next_node_named_none_after_the_last():
    assert said("n1") == "n1 done; Ctrl+C is safe until n2's turn starts"
    assert said("n1", done=["n2"]) == "n1 done; Ctrl+C is safe until n3's turn starts"  # (a resume: n2 skipped)
    assert said("n3") is None


def test_not_under_check_nor_for_a_batch():
    assert said("n1", ansible_check_mode=True) is None
    assert said("n1", cassandra_service_node_batch=True) is None

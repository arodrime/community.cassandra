# Copyright: Contributors to the community.cassandra collection
# GNU General Public License v3.0+ (see COPYING or https://www.gnu.org/licenses/gpl-3.0.txt)
"""The way outs of a run whose cluster CASSANDRA_CLUSTER named (hostile C3, rc3): -e cassandra_hosts=<its group> in
the command, which works in any shell (the variable exported or not); never another cluster."""

from __future__ import absolute_import, division, print_function
__metaclass__ = type

import os

import yaml

from ansible_collections.community.cassandra.tests.unit.helpers import render

TOP = os.path.join(os.path.dirname(__file__), "..", "..", "..")
with open(os.path.join(TOP, "roles", "cassandra_operation", "vars", "main.yml"), encoding="utf-8") as f:
    HOSTS = yaml.safe_load(f)["_cassandra_run_hosts"]
GROUPS = {"all": ["a1", "b1"], "alpha": ["a1"], "alpha_dc1": ["a1"], "beta": ["b1"], "beta_dc1": ["b1"]}


def test_the_group_the_environment_named(monkeypatch):
    monkeypatch.setenv("CASSANDRA_CLUSTER", "beta")
    assert render(HOSTS, groups=GROUPS).strip() == "beta"
    assert render(HOSTS, groups=GROUPS, cassandra_hosts="beta").strip() == "beta"  # (-e given: as given)


def test_nothing_without_it(monkeypatch):
    monkeypatch.delenv("CASSANDRA_CLUSTER", raising=False)
    assert render(HOSTS, groups=GROUPS).strip() == ""

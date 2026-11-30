from __future__ import (absolute_import, division, print_function)
__metaclass__ = type

# The drift_fix playbook, run by ansible-playbook on a neutral inventory whose nodes can't be reached (192.0.2.0/24,
# TEST-NET-1): it contacts no node. --check writes nothing; a run writes the inventory's files; a run again has
# nothing to do. Invented names only.

import subprocess

import pytest

from ansible_collections.community.cassandra.tests.unit.helpers import run_playbook

HOSTS = """\
all:
  children:
    demo:
      children:
        demo_dc1:
          hosts:
            db1: {ansible_host: 192.0.2.11}
            db2: {ansible_host: 192.0.2.12}
            db3: {ansible_host: 192.0.2.13}
"""
CLUSTER = "cassandra_cluster_name: Demo\ncassandra_log_jmx_configurator: true  # the team's choice\n"
DB3 = "cassandra_log_jmx_configurator: false\ncassandra_concurrent_reads: 64\nzorglub_own: 1\n"
SECRETS = "cassandra_server_keystore_password: zorglub-s3cr3t\n"


def inventory(tmp_path):
    inv = tmp_path / "inventories"
    (inv / "group_vars" / "demo").mkdir(parents=True)
    (inv / "host_vars" / "db3").mkdir(parents=True)
    (inv / "hosts.yml").write_text(HOSTS)
    (inv / "group_vars" / "demo" / "main.yml").write_text(CLUSTER)
    (inv / "group_vars" / "demo" / "secrets.yml").write_text(SECRETS)
    (inv / "host_vars" / "db3" / "main.yml").write_text(DB3)
    return inv


def run(tmp_path, *extra):
    env = dict(ANSIBLE_INVENTORY_UNPARSED_WARNING="0", ANSIBLE_TIMEOUT="3", ANSIBLE_STDOUT_CALLBACK="community.cassandra.ops",
               COLUMNS="80")
    unset = ("ANSIBLE_VAULT_PASSWORD_FILE", "ANSIBLE_BECOME", "ANSIBLE_CONFIG", "ANSIBLE_INVENTORY", "ANSIBLE_FORCE_COLOR",
             "CASSANDRA_CLUSTER")
    return run_playbook(["-i", "inventories/hosts.yml", "community.cassandra.drift_fix"] + list(extra), env, unset,
                        cwd=tmp_path, stdin=subprocess.DEVNULL)


@pytest.mark.playbook
def test_check_then_write_then_nothing_to_do(tmp_path):
    inv = inventory(tmp_path)
    rc, output = run(tmp_path, "--check")
    assert rc == 0, output
    shown = output.splitlines()
    for line in ["DRIFT FIX  demo  --check: nothing written", "WOULD ALIGN  2 settings on the value most nodes have",
                 "WOULD WRITE  1 file of the inventory, never a node",
                 "  host_vars/db3/main.yml   2 variables taken out",
                 "  the edits line by line: --diff, and the report", "NEXT"]:
        assert line in shown, (line, output)
    assert any(line.endswith("/hosts.yml community.cassandra.drift_fix") for line in shown), output
    assert "UNREACHABLE" not in output and "zorglub-s3cr3t" not in output
    assert max(len(line) for line in shown if "ansible-playbook " not in line and not line.startswith("Report: ")) <= 79
    assert (inv / "host_vars" / "db3" / "main.yml").read_text() == DB3  # (--check: nothing written)

    rc, output = run(tmp_path, "--diff")
    assert rc == 0, output
    assert "DRIFT FIX  demo  the inventory written, no node changed" in output
    assert "  -cassandra_log_jmx_configurator: false" in output.splitlines(), output
    assert (inv / "host_vars" / "db3" / "main.yml").read_text() == "zorglub_own: 1\n"
    assert (inv / "group_vars" / "demo" / "main.yml").read_text() == CLUSTER  # (its comment kept)
    report = sorted((tmp_path / "reports" / "demo").glob("drift_fix-*.txt"))
    assert len(report) == 2 and "-cassandra_log_jmx_configurator: false" in report[-1].read_text()

    rc, output = run(tmp_path)
    assert rc == 0, output
    assert "NOTHING TO DO  drift_fix  demo  no setting differs between nodes" in output


@pytest.mark.playbook
def test_a_file_that_cannot_be_written_stops_before_any_write(tmp_path):
    inv = inventory(tmp_path)
    (inv / "host_vars" / "db3" / "main.yml").chmod(0o444)
    rc, output = run(tmp_path)
    assert rc != 0
    assert "REFUSED  drift_fix  demo  nothing was written" in output
    assert "    host_vars/db3/main.yml: not writable by this user" in output.splitlines(), output
    assert "  WAY OUT  change that file (its rights, its layout) or edit by hand where" in output


@pytest.mark.playbook
def test_a_value_written_at_the_cluster_s_level(tmp_path):
    # (audit r2 adversarial A1: a fix that writes a value crashed, its key Ansible's own text type in a run)
    inv = inventory(tmp_path)
    (inv / "group_vars" / "demo" / "main.yml").write_text("cassandra_cluster_name: Demo\n")
    for node in ("db1", "db2"):
        (inv / "host_vars" / node).mkdir()
        (inv / "host_vars" / node / "main.yml").write_text("cassandra_concurrent_reads: 64\n")
    (inv / "host_vars" / "db3" / "main.yml").write_text("cassandra_concurrent_reads: 128\n")
    rc, output = run(tmp_path)
    assert rc == 0, output
    assert (inv / "group_vars" / "demo" / "main.yml").read_text() == \
        "cassandra_cluster_name: Demo\ncassandra_concurrent_reads: 64\n"
    assert all((inv / "host_vars" / n / "main.yml").read_text() == "" for n in ("db1", "db2", "db3"))


@pytest.mark.playbook
def test_an_import_file_left_with_no_variable_is_removed(tmp_path):
    # (audit r4 A1: an emptied group file of import_cluster's was kept, its value then the one most nodes lacked)
    inv = inventory(tmp_path)
    head = "# Written by community.cassandra.import_cluster for demo: the next import replaces it. Your own" \
           " settings: other files.\n"
    (inv / "group_vars" / "demo" / "main.yml").write_text("cassandra_cluster_name: Demo\n")
    (inv / "host_vars" / "db3" / "main.yml").write_text("zorglub_own: 1\n")
    (inv / "group_vars" / "demo_dc1").mkdir()
    (inv / "group_vars" / "demo_dc1" / "main.yml").write_text(head + "# Other cassandra.yaml settings\n"
                                                              "cassandra_concurrent_reads: 64\n")
    for node in ("db2", "db3"):
        (inv / "host_vars" / node).mkdir(exist_ok=True)
        with open(str(inv / "host_vars" / node / "main.yml"), "a") as f:
            f.write("cassandra_concurrent_reads: 128\n")
    rc, output = run(tmp_path, "-v")
    assert rc == 0, output
    assert not (inv / "group_vars" / "demo_dc1" / "main.yml").exists(), output
    assert "cassandra_concurrent_reads: 128" in (inv / "group_vars" / "demo" / "main.yml").read_text()
    assert "zorglub-s3cr3t" not in output and "Written by" not in output  # (-v: paths only, no text)

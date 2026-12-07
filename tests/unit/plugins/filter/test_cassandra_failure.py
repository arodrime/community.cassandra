from __future__ import (absolute_import, division, print_function)
__metaclass__ = type

# A step that failed on several nodes (add_node's prepare): one line per
# cause, the nodes that share it, a repository problem named as such, then
# what to check and the command to run again.

from ansible_collections.community.cassandra.plugins.filter.cassandra_failure import (
    cassandra_failure_cause, cassandra_failure_repos, cassandra_failure_report, cassandra_package_errors,
    cassandra_package_verify)
from ansible_collections.community.cassandra.plugins.filter.cassandra_output import cassandra_refused
from ansible_collections.community.cassandra.plugins.plugin_utils.cassandra_output import PARAGRAPH as P

# what the dnf module says when a repository's mirror can't be reached (EL 8)
EPEL = {"msg": "Failed to download metadata for repo 'epel': Cannot download repomd.xml: Cannot download "
               "repodata/repomd.xml: All mirrors were tried", "failures": []}
APPSTREAM = {"msg": "Failed to download metadata for repo 'rhel-8-for-x86_64-appstream-rpms': Cannot download "
                    "repomd.xml: Curl error (28): Timeout was reached for https://deploy:s3cret@mirror.example/rhel8/"
                    "repodata/repomd.xml [Connection timed out after 30000 milliseconds]"}
APT = {"msg": "Failed to update apt cache: W:Failed to fetch http://mirror.example/ubuntu/dists/noble/InRelease  "
              "Could not resolve 'mirror.example', E:Some index files failed to download."}
RERUN = "ansible-playbook -i inventories community.cassandra.add_node -e cassandra_target_nodes=node5,node6"


def test_a_repository_problem_is_named():
    assert cassandra_failure_repos(EPEL) == ["epel"]
    assert cassandra_failure_repos(APT) == ["http://mirror.example/ubuntu/dists/noble/InRelease"]
    assert cassandra_failure_repos({"msg": "No package matching 'python3.11' found available"}) == []
    assert cassandra_failure_cause(EPEL, "Install python3.11") == (
        "Install python3.11: repository 'epel' unreachable (a repository or mirror problem on the node)")


def test_other_causes_in_full_and_masked():
    # why and the way out, in full: e.g. cassandra_config's refusal of a change not confirmed
    said = ("Config changes not confirmed on node5 (not blank: /var/lib/cassandra/data/system). Run"
            " interactively and answer 'yes', or set cassandra_config_confirm: false to apply without asking.")
    assert cassandra_failure_cause({"msg": said}, "Stop unless the changes were confirmed") == (
        "Stop unless the changes were confirmed: " + said)
    # a raw dump only is cut
    long = {"msg": "x" * 3000}
    assert cassandra_failure_cause(long, "Task") == "Task: " + "x" * 991 + "..."
    assert len(cassandra_failure_cause(long, "Task")) == 1000
    assert cassandra_failure_cause({"msg": "", "results": [{"failed": True, "msg": "item broke"}]}) == "item broke"
    assert "s3cret" not in cassandra_failure_cause({"msg": "mirror https://deploy:s3cret@mirror.example/x down"})


def test_a_urls_password_with_a_slash_or_quotes_put_together_masked():
    # a / in the password; the shell's quotes put together ('http://bob:MK@'KM@h1: MK@KM)
    for text in ("proxy http://bob:MK:/KM@h1:8080/x down", "-Dproxy.url=http://bob:MK/KM@h/x refused",
                 "<url>http://bob:MK/KM@h1/x</url>", "export HTTP_PROXY='http://bob:MK@'KM@h1:8080/x' failed",
                 'export HTTP_PROXY="http://bob:MK@"KM@h1:8080/x" failed'):
        cause = cassandra_failure_cause({"msg": text})
        assert "MK" not in cause and "KM" not in cause and "bob:****@h" in cause, cause


def test_the_same_cause_once_with_its_nodes_then_what_to_do():
    failures = [{"host": "node5", "task": "Install python3.11", "result": EPEL, "family": "RedHat"},
                {"host": "node6", "task": "Install python3.11", "result": EPEL, "family": "RedHat"},
                {"host": "node7", "task": "Install python3.11", "result": APPSTREAM, "family": "RedHat"}]
    lines = cassandra_failure_report(failures, operation="add_node", cluster="my_cluster", rerun=RERUN, python311=True)
    assert lines == [
        "FAILED  add_node  my_cluster  node5..node7 could not be prepared",
        "  nothing was started",  # (79 columns: what it left on a line of its own)
        "  node5, node6  Install python3.11: repository 'epel' unreachable (a repository",
        "    or mirror problem on the node)",
        "  node7  Install python3.11: repository 'rhel-8-for-x86_64-appstream-rpms'",
        "    unreachable (a repository or mirror problem on the node)",
        "",
        "WAY OUT",
        "  1. check the repositories of node5..node7 (a mirror down or unreachable from",
        "     them):",
        "     ansible -i inventories node5,node6,node7 -b -m ansible.builtin.command \\",
        '       -a "dnf -q makecache"',
        P, "  2. fix the repository or mirror on the node (or its proxy)",
        P, "  3. or, when cqlsh gets its Python another way, set",
        "     cassandra_cqlsh_python_manage: false in the inventory: python3.11 only",
        "     runs cqlsh on the new nodes (the reset check reads the keyspaces with",
        "     cqlsh on a node of the cluster)",
        P, "  4. run it again once fixed (nothing was started):",
        "     ansible-playbook -i inventories community.cassandra.add_node \\",
        "       -e cassandra_target_nodes=node5,node6"]
    assert max(len(line) for line in lines) <= 79
    assert all("s3cret" not in line for line in lines)


def test_other_failures_only_the_run_again():
    lines = cassandra_failure_report([{"host": "node5", "task": "Write cassandra.yaml", "result": {"msg": "disk full"}}],
                                     operation="add_node", cluster="c", rerun=RERUN)
    assert lines == ["FAILED  add_node  c  node5 could not be prepared: nothing was started",
                     "  node5  Write cassandra.yaml: disk full", "",
                     "WAY OUT  run it again once fixed (nothing was started):",
                     "  ansible-playbook -i inventories community.cassandra.add_node \\",
                     "    -e cassandra_target_nodes=node5,node6"]
    # Debian: apt's own check; both families: a command each
    lines = cassandra_failure_report([{"host": "node5", "task": "Install", "result": APT, "family": "Debian"},
                                      {"host": "node6", "task": "Install", "result": EPEL, "family": "RedHat"}])
    assert '     ansible node5 -b -m ansible.builtin.command -a "apt-get update"' in lines
    assert '     ansible node6 -b -m ansible.builtin.command -a "dnf -q makecache"' in lines
    # no node with a failure of its own: still a verdict
    assert cassandra_failure_report([], operation="add_node", cluster="c", rerun=RERUN)[0] == (
        "FAILED  add_node  c  the new nodes could not be prepared: nothing was started")


def test_the_files_a_package_verify_finds_changed_its_config_files_aside():
    rpm = ("S.5....T.    /usr/bin/cqlsh\n.M.......  c /etc/cassandra/conf/cassandra.yaml\n"
           "S.5....T.  c /etc/cassandra/conf/jvm-server.options\n.......T.    /usr/share/cassandra/lib/a.jar\n"
           "missing     /usr/share/cassandra/apache-cassandra-5.0.9.jar\n..5......    /usr/bin/nodetool\n"
           "package cassandra is not installed")
    assert cassandra_package_verify(rpm) == ["/usr/bin/cqlsh", "/usr/share/cassandra/apache-cassandra-5.0.9.jar",
                                             "/usr/bin/nodetool"]
    dpkg = "??5??????   /usr/bin/cqlsh\n??5?????? c /etc/cassandra/cassandra.yaml\nmissing     /usr/sbin/cassandra"
    assert cassandra_package_verify(dpkg) == ["/usr/bin/cqlsh", "/usr/sbin/cassandra"]
    assert cassandra_package_verify("") == [] and cassandra_package_verify(None) == []


def test_the_package_managers_own_errors_its_log_first():
    # e2e: dnf's module said "Failed to install some of the specified packages", failures: an rpmnew warning only;
    # rpm's unpack error was in /var/log/dnf.rpm.log
    dnf = {"msg": "Failed to install some of the specified packages",
           "failures": ["warning: /etc/cassandra/default.conf/cassandra.yaml created as .../cassandra.yaml.rpmnew"]}
    log = ("2026-11-20T03:54:31+0100 INFO error: unpacking of archive failed on file /usr/share/x.jar: cpio: rename\n"
           "2026-11-20T03:54:31+0100 SUBDEBUG Error unpacking rpm package cassandra-5.0.9-1.noarch\n"
           "2026-11-20T03:54:32+0100 INFO error: cassandra-5.0.9-1.noarch: install failed\n")
    # (the log's tail since the update started: its earlier lines are not read)
    assert cassandra_package_errors(dnf, log) == [
        "error: unpacking of archive failed on file /usr/share/x.jar: cpio: rename",
        "Error unpacking rpm package cassandra-5.0.9-1.noarch", "error: cassandra-5.0.9-1.noarch: install failed"]
    assert cassandra_package_errors(dnf, "") == []  # (an rpmnew warning is no error)
    # apt: dpkg's words in the module's own output; a URL's login masked
    apt = {"msg": "'/usr/bin/apt-get -y install cassandra=5.0.9' failed: E: Sub-process /usr/bin/dpkg returned an error",
           "stdout": "Unpacking cassandra (5.0.9) ...\ndpkg: error processing archive /var/cache/x.deb (--unpack):\n",
           "stderr": "E: Failed to fetch https://zorglub:s3cr3t@10.0.0.9/x.deb\nE: Sub-process /usr/bin/dpkg returned an error code (1)"}
    assert cassandra_package_errors(apt) == [
        "E: Failed to fetch https://zorglub:****@10.0.0.9/x.deb", "E: Sub-process /usr/bin/dpkg returned an error code (1)",
        "dpkg: error processing archive /var/cache/x.deb (--unpack):"]
    assert len(cassandra_package_errors({"stderr": "\n".join("error %d" % i for i in range(9))})) == 5


def test_a_fail_s_msg_list_is_its_lines():
    # (a fail task with a msg list: its first line, never the list's repr)
    result = {"msg": ["cassandra on n3 is failed (failed, signal): it stopped instead of joining.", "Dec 07 n3 x"]}
    assert cassandra_failure_cause(result, "Cassandra is not running") == (
        "Cassandra is not running: cassandra on n3 is failed (failed, signal): it stopped instead of joining.")


def test_a_refusal_s_cause_is_its_first_fact():
    # (add_node's prepare: a role's REFUSED block, its head and what the run left are not the cause)
    facts = ["axon_agent_customer_name is empty: the agent cannot register", "WAY OUT  set it, then run again"]
    task = "Refuse settings the agent cannot work with"
    for left in ("packages and OS settings applied, no Cassandra config, no node started", ""):
        block = cassandra_refused("cassandra_axonops  node4", facts, left=left)
        assert cassandra_failure_cause({"msg": "\n".join(block)}, task) == task + ": " + facts[0]
    # (a fact the block wrapped: whole again, audit B1)
    long_fact = "cassandra_axonops_org is empty: the agent cannot register with the AxonOps server, which needs it"
    block = cassandra_refused("cassandra_axonops  node4", [long_fact], left="packages applied, no node started")
    assert cassandra_failure_cause({"msg": "\n".join(block)}, task) == task + ": " + long_fact


def test_a_refusal_said_whole_with_its_own_way_out():
    # (operator-eye review: add_node's report gave a refusal's first wrapped line only, its way out lost)
    facts = ["cassandra_axonops_server_host is empty: set the AxonOps server's host name or address.",
             "cassandra_axonops_org is empty: set the organisation name the AxonOps server knows.",
             "WAY OUT  set these variables (cassandra_axonops role), then run again."]
    left = "packages and OS settings applied, no Cassandra config, no node started"
    failures = [{"host": h, "task": "Refuse settings the agent cannot work with", "family": "RedHat",
                 "result": {"msg": "\n".join(cassandra_refused("cassandra_axonops  " + h, facts, left=left))}}
                for h in ("node4", "node5")]
    lines = cassandra_failure_report(failures, operation="add_node", cluster="prod", rerun=RERUN)
    # (the refusal as it laid itself out, its own WAY OUT included; what the run left not repeated)
    assert lines == [
        "FAILED  add_node  prod  node4, node5 could not be prepared: nothing was started",
        "  node4, node5  refused by cassandra_axonops:",
        "  cassandra_axonops_server_host is empty: set the AxonOps server's host name or",
        "    address.",
        "  cassandra_axonops_org is empty: set the organisation name the AxonOps server",
        "    knows.",
        "  WAY OUT  set these variables (cassandra_axonops role), then run again.",
        "",
        "WAY OUT  run it again once fixed (nothing was started):",
        "  ansible-playbook -i inventories community.cassandra.add_node \\",
        "    -e cassandra_target_nodes=node5,node6"]
    assert max(len(line) for line in lines) <= 79


def test_a_refusal_s_numbered_way_out_and_commands_kept_as_lines():
    # (audit: a WAY OUT of several lines was joined into one step, its commands glued together)
    facts = ["cassandra_log_audit_dir: /srv/audit is missing",
             "WAY OUT  Choose one:",
             ["  1. Make it a dir of cassandra on node4, then run again:",
              "     (umask 022 && install -d -o cassandra -g cassandra -m 0750 /srv/audit)",
              "  2. Or set cassandra_log_audit_dir to a dir cassandra can write in, then run again."]]
    left = "packages and OS settings applied, no Cassandra config, no node started"
    block = cassandra_refused("cassandra_config  node4", facts, left=left)
    lines = cassandra_failure_report([{"host": "node4", "task": "Refuse log dirs Cassandra cannot write in",
                                       "result": {"msg": "\n".join(block)}}], operation="add_node", cluster="c",
                                     rerun=RERUN)
    assert lines[1:3] == ["  node4  refused by cassandra_config:", "  cassandra_log_audit_dir: /srv/audit is missing"]
    assert "       (umask 022 && install -d -o cassandra -g cassandra -m 0750 /srv/audit)" in lines
    assert max(len(line) for line in lines) <= 79


def test_a_refusal_block_apart_from_the_next_node_and_a_long_head_fitted():
    block = cassandra_refused("cassandra_axonops  node4", ["cassandra_axonops_org is empty"])
    names = ["cass-prod-dc1-n04.example.internal", "cass-prod-dc1-n05.example.internal"]
    failures = [{"host": names[0], "task": "Refuse", "result": {"msg": "\n".join(block)}},
                {"host": names[1], "task": "Write cassandra.yaml", "result": {"msg": "disk full"}}]
    lines = cassandra_failure_report(failures, operation="add_node", cluster="prod", rerun=RERUN)
    assert max(len(line) for line in lines) <= 79
    at = lines.index("  cassandra_axonops_org is empty")
    assert lines[at + 1] == "" and lines[at + 2].startswith("  " + names[1])

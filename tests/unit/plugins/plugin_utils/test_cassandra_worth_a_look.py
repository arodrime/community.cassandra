from __future__ import (absolute_import, division, print_function)
__metaclass__ = type

# drift's WORTH A LOOK (plugin_utils/cassandra_worth_a_look.py): the settings cassandra_suspicious finds in the
# inventory, what the nodes run beside them (THP, the data SSDs' read-ahead, tuned, the unit's Restart=, Medusa), as
# import_cluster used to say them. Made-up data: n1..n3, 192.0.2.x.

import os
import shlex
import subprocess

import jinja2

from ansible_collections.community.cassandra.plugins.plugin_utils.cassandra_worth_a_look import (
    Finding, findings, lines, node_read, os_findings)

NODES = ["n1", "n2", "n3"]
OS_LINES = ["THP now: enabled always, defrag madvise (cassandra_linux: never never)",
            "THP set by /etc/rc.d/rc.local (not executable)",
            "tuned: profile virtual-guest (tuned active)",
            "tuned /usr/lib/tuned/throughput-performance/tuned.conf [disk]: readahead=>4096",
            "device vg-data (dm-3) (/var/lib/cassandra/data, SSD): read_ahead_kb 4096 (cassandra_linux: 4), scheduler none",
            "disk sdb (under vg-data (dm-3), SSD): read_ahead_kb 4096 (cassandra_linux: 4), scheduler mq-deadline"]
TEMPLATE = os.path.join(os.path.dirname(__file__), "..", "..", "..", "..", "playbooks", "templates",
                        "import_os_tuning.sh.j2")


def who(members):
    return "all (3 nodes)" if sorted(members) == NODES else "%s (%d)" % (", ".join(members), len(members))


def every(**values):
    return dict((n, dict(values)) for n in NODES)


def by_what(found):
    return dict((f.what, f) for f in found)


def read(os_lines=None, restart="no", medusa=None):
    os_lines = OS_LINES if os_lines is None else os_lines
    return [{"name": n, "os": {"lines": os_lines}, "unit": {"restart": restart}, "medusa": medusa or {}} for n in NODES]


# --- the settings (cassandra_suspicious, the inventory's) ----------------------------------------------------------

def test_the_import_cases_in_the_inventory():
    # what the import said WORTH A LOOK of, now in the inventory it wrote: drift says it with the same facts
    values = every(cassandra_heap_size="512M", cassandra_rpc_address="192.0.2.10",
                   cassandra_batch_size_fail_threshold="50000KiB", cassandra_version="50x", cassandra_java_version="17")
    values["n1"]["cassandra_jvm_extra_options"] = ["-Xss1024M"]
    values["n1"]["cassandra_jvm17_extra_options"] = ["-Xss256k"]
    found = by_what(findings(values, facts=dict((n, {"memtotal_mb": 15800}) for n in NODES)))
    heap = found["heap 512M (cassandra_heap_size)"]
    # (an inventory change: apply_config writes it, the nodes added later get it too)
    assert heap == Finding("heap 512M (cassandra_heap_size)", NODES,
                           ["too small, Cassandra needs 2G to 8G (at most half the RAM, under 32G)"],
                           ["set cassandra_heap_size, then apply_config (nodes added later get it too)"], "heap_size")
    auth = found["no authentication (AllowAllAuthenticator), whose client address (rpc_address or rpc_interface) is"
                 " not loopback"]
    assert auth.why == ["a client that can connect to it needs no login"] and auth.id == "allow_all_authenticator"
    # (not "then apply_config": authentication turned on is a procedure of its own, as the import said)
    assert auth.todo == ["set an authenticator (cassandra_authenticator: PasswordAuthenticator)"]
    batch = found["batch_size_fail_threshold 50000KiB (Cassandra's default: 50KiB)"]
    assert batch.todo == ["lower cassandra_batch_size_fail_threshold, once the applications are known not to need it,"
                          " then apply_config (nodes added later get it too)"]
    # -Xss1024M overridden by a later -Xss256k: the earlier never used (the import's set_twice, now the JVM check's)
    xss = found["-Xss1024M (cassandra_jvm_extra_options, Java 17)"]
    assert xss.nodes == ["n1"] and xss.id == "jvm_options"
    assert xss.why[0] == ("set again by -Xss256k (cassandra_jvm17_extra_options), which the JVM takes: this one is"
                          " never used")
    # (a sentence's capital and full stop: as the other facts; an inventory change apply_config writes)
    assert xss.todo == ["remove it from cassandra_jvm_extra_options, then apply_config"]
    # a "; " inside parentheses is no fact of its own
    assert xss.why[1].startswith("if it ever applied, ") and "(stock -Xss256k; perhaps M was typed for k)" in xss.why[1]


def test_a_finding_kept_on_purpose_is_not_said():
    values = every(cassandra_heap_size="512M", cassandra_settings_kept_on_purpose=["heap_size"])
    assert not [f for f in findings(values) if f.id == "heap_size"]


def test_no_ring_read_no_replace_flag_check():
    # drift does not read the ring: a replace flag is health_check's and the plans' (they know the members)
    values = every(cassandra_jvm_extra_options=["-Dcassandra.replace_address_first_boot=192.0.2.9"])
    assert not [f for f in findings(values) if f.id == "replace_address"]


def test_a_later_stock_line_switched_off():
    # import_cluster keeps a stock line of a later release out of a node whose file predates it: said, with its way back
    found = findings(every(cassandra_jvm_removed_options=["-Dchronicle.analytics.disable=true"]))
    assert [(f.what, f.why, f.todo, f.id) for f in found] == [(
        "-Dchronicle.analytics.disable=true not in jvm-server.options (switched off in cassandra_jvm_removed_options)",
        ["Cassandra's default since CASSANDRA-19656"],
        ["to have it: take it out of cassandra_jvm_removed_options, then apply_config"], "later_stock")]


def test_a_later_stock_line_of_a_file_the_node_does_not_read_is_not_said():
    # (audit) a 5.0 node on Java 17 never reads jvm11-server.options; a file kept by hand is the node's own
    removed = ["-XX:-UseBiasedLocking", "-Dio.netty.allocator.maxOrder=11"]
    assert findings(every(cassandra_version="50x", cassandra_java_version="17",
                          cassandra_jvm11_removed_options=removed)) == []
    assert len(findings(every(cassandra_version="50x", cassandra_java_version="11",
                              cassandra_jvm11_removed_options=removed))) == 2
    assert findings(every(cassandra_version="50x", cassandra_java_version="11", cassandra_jvm11_removed_options=removed,
                          cassandra_config_keep_files=["jvm11-server.options"])) == []


def test_a_finding_said_for_its_nodes_in_the_inventory():
    # "... in the inventory for {nodes}: why": the nodes out of the finding, its why apart
    values = every(cassandra_medusa_enabled=True, cassandra_medusa_config_mode="0644")
    found = [f for f in findings(values) if f.id == "medusa_secrets_readable"]
    assert [(f.what, f.why) for f in found] == [("medusa.ini is set to mode 0644 in the inventory",
                                                 ["users other than their owner can read Medusa's secrets"])]


# --- what the nodes run (the lines of cassandra_os_import), and what the inventory gives them ----------------------

def test_what_was_seen_on_the_nodes_ansible_leaving_the_os():
    found = by_what(findings(every(cassandra_linux_manage=False), nodes=read()))
    thp = found["transparent huge pages enabled always, set by /etc/rc.d/rc.local, which is not executable"]
    assert thp.nodes == NODES and thp.id == "thp"
    assert thp.why == ["Cassandra wants them off (never), as cassandra_linux sets them"]
    # (audit: never "nodes added later: cassandra_linux sets it", the group may give them false too)
    assert thp.todo == ["Ansible leaves the OS settings of these nodes (cassandra_linux_manage: false): change it on"
                        " them by hand, or set cassandra_linux_manage: true and cassandra_linux_thp_enabled: never, then"
                        " apply_config"]
    ahead = found["read-ahead 4096 KB on the data SSDs (cassandra_linux: 4), and tuned (profile virtual-guest) sets"
                  " readahead=>4096 at each start"]
    assert ahead.why == ["a large read-ahead fills the page cache with data no read asked for"]
    assert ahead.todo[0] == "tuned sets it again at each start: give tuned a profile of your own without it"
    assert ahead.id == "data_readahead"


def test_thp_compared_with_what_the_inventory_gives():
    # (audit) the inventory keeps the node's value, or gives another one the next apply_config sets
    found = findings(every(cassandra_linux_thp_enabled="always"), nodes=read(OS_LINES[:1]))
    assert found[0].todo == ["the inventory keeps it as these nodes have it (cassandra_linux_thp_enabled: always)",
                             "to change it: cassandra_linux_thp_enabled: never, then apply_config"]
    # (rig: an import writes kernel where it found nothing setting THP: Ansible leaves it)
    found = findings(every(cassandra_linux_thp_enabled="kernel"), nodes=read(OS_LINES[:1]))
    assert found[0].todo == ["the inventory leaves it to the kernel (cassandra_linux_thp_enabled: kernel)",
                             "to change it: cassandra_linux_thp_enabled: never, then apply_config"]
    for values in (every(), every(cassandra_linux_thp_enabled="never")):
        found = findings(values, nodes=read(OS_LINES[:1]))
        assert found[0].todo == ["the inventory gives cassandra_linux_thp_enabled: never: the next apply_config sets it"]


def test_read_ahead_compared_with_what_the_inventory_gives():
    disk = [OS_LINES[4]]

    def todo(**values):
        return findings(every(**values), nodes=read(disk))[0].todo
    assert todo() == ["the inventory gives cassandra_data_readahead_kb: 4: the next apply_config sets it"]
    assert todo(cassandra_data_disk_tuning=True) == todo()  # (audit: on, not "kept as the nodes have it")
    assert todo(cassandra_data_readahead_kb=4096) == [
        "the inventory keeps it as these nodes have it (cassandra_data_readahead_kb: 4096)",
        "to change it: cassandra_data_readahead_kb: 4, then apply_config"]
    assert todo(cassandra_data_readahead_kb="kernel") == [
        "the inventory leaves it to the kernel (cassandra_data_readahead_kb: kernel)",
        "to change it: cassandra_data_readahead_kb: 4, then apply_config"]
    # (audit: the disks left, cassandra_data_readahead_kb alone changes nothing)
    assert todo(cassandra_data_disk_tuning=False) == [
        "Ansible leaves the data disks of these nodes (cassandra_data_disk_tuning: false)",
        "to change it: cassandra_data_disk_tuning: true and cassandra_data_readahead_kb: 4, then apply_config"]


def test_nodes_with_them_right_nothing_said():
    calm = ["THP now: enabled never, defrag never (same as cassandra_linux)",
            "device sda (/var/lib/cassandra, SSD): read_ahead_kb 8 (cassandra_linux: 4)"]
    medusa = {"install": True, "ini": True}
    assert findings(every(cassandra_service_restart="on-failure"), nodes=read(calm, "on-failure", medusa)) == []


def test_restart_no_the_collections_default_is_not_worth_a_look():
    assert os_findings([{"name": n, "unit": {"restart": "no"}} for n in NODES]) == []


def test_restart_other_than_the_inventorys_says_who_restarts():
    found = findings(every(cassandra_service_restart="on-failure"), nodes=read([], "no"))
    assert found == [Finding(
        "Restart=no in Cassandra's systemd unit, cassandra_service_restart: on-failure in the inventory", NODES,
        ["systemd, not Ansible, restarts Cassandra, by the unit's Restart=",
         "Restart=no: systemd leaves a Cassandra that stops down until someone starts it",
         "Restart=on-failure: systemd starts Cassandra again when it dies on an error, a signal or a timeout"],
        ["the next run of cassandra_service writes Restart=on-failure in the unit"], "unit_restart")]
    # a node keeping its own unit: the variable does not change it
    found = findings({"n1": {"cassandra_service_unit_manage": False}}, nodes=[
        {"name": "n1", "unit": {"restart": "always"}}])
    assert found[0].todo == ["this node keeps its own unit (cassandra_service_unit_manage: false):"
                             " cassandra_service_restart does not change it"]


def test_medusa_installed_not_set_up():
    # (audit: the import's finding, kept) Medusa found, no medusa.ini
    found = findings(every(), nodes=read([], "", {"install": True, "ini": False}))
    assert [(f.what, f.why, f.todo, f.id) for f in found] == [(
        "Medusa installed, no /etc/medusa/medusa.ini", ["it is not set up there"],
        ["nothing to do if the backups are made another way",
         "to set it up: cassandra_medusa (cassandra_medusa_enabled: true)"], "medusa_not_set_up")]


def test_what_the_nodes_run_kept_on_purpose_by_its_id():
    # (audit) THP madvise kept on purpose on a node: said for the others only
    values = every()
    values["n1"]["cassandra_settings_kept_on_purpose"] = ["thp"]
    assert [f.nodes for f in findings(values, nodes=read(OS_LINES[:1]))] == [["n2", "n3"]]


def test_drifts_read_of_a_node():
    # the OS script's records, then the lines drift's read adds: one node's read as os_findings takes it
    printed = ["thp|enabled|[always] madvise never", "thp|defrag|always defer defer+madvise [madvise] never",
               "tuned|throughput-performance|active",
               "tuned_conf|/usr/lib/tuned/throughput-performance/tuned.conf|[disk]",
               "tuned_conf|/usr/lib/tuned/throughput-performance/tuned.conf|readahead=>4096",
               "unit_restart=on-failure", "medusa_bin=/usr/local/bin/medusa"]
    node = node_read("n1", printed)
    assert node["unit"] == {"restart": "on-failure"} and node["medusa"] == {"install": True, "ini": False}
    assert [f.id for f in findings({"n1": {}}, nodes=[node])] == ["thp", "unit_restart", "medusa_not_set_up"]
    assert node_read("n1", [])["medusa"] == {"install": False, "ini": False}


def test_drifts_read_of_a_container_no_thp_finding():
    # (audit) a container's THP is the host's: nothing the inventory or apply_config changes there, not said
    printed = ["thp|enabled|always [madvise] never", "thp|defrag|always defer defer+madvise [madvise] never",
               "thp_writes|enabled|never", "thp_writes|defrag|never"]
    container = {"os_family": "RedHat", "virtualization_type": "docker"}
    assert [f.id for f in findings({"n1": {}}, nodes=[node_read("n1", printed, container)])] == []
    assert [f.id for f in findings({"n1": {}}, nodes=[node_read("n1", printed, {"os_family": "RedHat"})])] == ["thp"]


def test_the_script_reads_what_the_thp_unit_writes(tmp_path):
    # (import_cluster's script, drift's too: here beside render_script)
    # each version of the role's unit: echo 'value' > /sys/kernel/mm/transparent_hugepage/<name>
    line = [x for x in render_script(True).splitlines() if "thp_writes" in x or "transparent_hugepage/[a-z]" in x]
    unit = tmp_path / "disable-thp.service"
    unit.write_text('ExecStart=/bin/sh -c "echo \'never\' > /sys/kernel/mm/transparent_hugepage/enabled'
                    ' && echo \'defer+madvise\' > /sys/kernel/mm/transparent_hugepage/defrag"\n')
    out = subprocess.run(["sh", "-c", "u=%s\n%s" % (unit, "\n".join(line))], capture_output=True, text=True, check=True)
    assert out.stdout == "thp_writes|enabled|never\nthp_writes|defrag|defer+madvise\n"


def render_script(brief):
    env = jinja2.Environment(trim_blocks=True)
    env.filters["quote"] = shlex.quote
    with open(TEMPLATE, encoding="utf-8") as f:
        return env.from_string(f.read()).render(
            _dirs=["/var/lib/cassandra/data", "/var/lib/cassandra/commitlog"], _ports=[], _commitlog_only="",
            _others=["/var/lib/cassandra/hints"], import_cluster_os_defaults={"cassandra_linux_sysctl": {}},
            _os_brief=brief)


def test_drifts_brief_read_leaves_the_slow_parts_out():
    # (audit) drift reads THP, tuned and the disks only: no firewall-cmd, no package per file, no sysctl
    brief, full = render_script(True), render_script(False)
    for script in (brief, full):
        assert subprocess.run(["sh", "-n"], input=script, text=True, check=False).returncode == 0
    for word in ("firewall-cmd", "sysctl", "chrony", "swap_on", "limits"):
        assert word in full and word not in brief, word
    for word in ("thp|", "tuned|", "lsblk|", "mnt|"):
        assert word in brief, word


# --- the section ---------------------------------------------------------------------------------------------------

def test_the_section_one_fact_a_line_within_79_columns():
    values = every(cassandra_heap_size="512M", cassandra_rpc_address="192.0.2.10")
    values["n1"]["cassandra_linux_thp_enabled"] = "always"
    nodes = [{"name": "n1", "os": {"lines": OS_LINES[:1]}, "unit": {}}]
    shown = lines(findings(values, nodes=nodes), who)
    assert shown[:7] == [
        " ",
        "  heap 512M (cassandra_heap_size)",
        "    nodes:   all (3 nodes)",
        "    why:     too small, Cassandra needs 2G to 31G (under 32G)",
        "    to do:   set cassandra_heap_size, then apply_config (nodes added later get",
        "             it too)",
        "    id:      heap_size"]
    at = shown.index("  transparent huge pages enabled always")
    assert shown[at + 1:at + 7] == [
        "    nodes:   n1 (1)",
        "    why:     Cassandra wants them off (never), as cassandra_linux sets them",
        "    to do:   the inventory keeps it as these nodes have it",
        "             (cassandra_linux_thp_enabled: always)",
        "             to change it: cassandra_linux_thp_enabled: never, then",
        "             apply_config"]
    assert shown[-1] == "  to keep a finding as it is: add its id to cassandra_settings_kept_on_purpose"
    assert max(len(line) for line in shown) <= 79


def test_nothing_found_no_line():
    assert lines([], who) == []


def test_a_removal_and_several_disks_said_right():
    # (audit) a removal changes these nodes, no "nodes added later get it"; a THP mode the inventory gives that is
    # on too says how to turn them off; several read-aheads, one of them the inventory's: not "kept"
    found = by_what(findings(every(cassandra_auto_bootstrap=False)))
    assert found["auto_bootstrap false"].todo == ["remove cassandra_auto_bootstrap (the default is true), then apply_config"]
    found = findings(every(cassandra_linux_thp_enabled="madvise"), nodes=read(OS_LINES[:1]))
    assert found[0].todo == ["the inventory gives cassandra_linux_thp_enabled: madvise: the next apply_config sets it",
                             "to turn them off: cassandra_linux_thp_enabled: never"]
    two = ["device sdb (/var/lib/cassandra/data, SSD): read_ahead_kb 128 (cassandra_linux: 4)",
           "device sdc (/var/lib/cassandra/data2, SSD): read_ahead_kb 4096 (cassandra_linux: 4)"]
    found = findings(every(cassandra_data_readahead_kb=128), nodes=read(two))
    assert found[0].todo == ["the inventory gives cassandra_data_readahead_kb: 128: the next apply_config sets it",
                             "to change it: cassandra_data_readahead_kb: 4"]

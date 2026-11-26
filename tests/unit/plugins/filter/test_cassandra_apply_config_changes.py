from __future__ import (absolute_import, division, print_function)
__metaclass__ = type

# apply_config's WILL CHANGE / WOULD CHANGE view in the change format of every screen (owner, 2026-11-26): the
# inventory variable, the real line of the file under it, now | inventory | nodes, the groups of nodes once, the long
# values by name, the files' diffs per group of nodes with the same one (--diff, the .diff file), 79 columns.

import os

from ansible_collections.community.cassandra.plugins.filter.cassandra_apply_config_changes import (
    DIFF_LINES, cassandra_apply_config_changes, cassandra_apply_config_diff_text)
from ansible_collections.community.cassandra.tests.unit.helpers import golden_lines

from .test_cassandra_apply_config import ENV, JVM, YAML, Node

FIXTURES = os.path.join(os.path.dirname(__file__), "fixtures")

JVM17 = "-XX:+UseG1GC\n-Xms512M\n-Xmx512M\n-Xss256k\n"
# the role's rendering of the production shape before rc3: the heap moved to jvm-server.options, -Xss1024M at its end
NODE_JVM = JVM.replace("-Xss256k", "-Xss1024M")
ROLE_JVM = JVM + "-Xms512M\n-Xmx512M\n-Xss1024M\n"
ROLE_JVM17 = "-XX:+UseG1GC\n-Xss256k\n"


def changes(*nodes, **kwargs):
    kwargs.setdefault("width", 79)
    return cassandra_apply_config_changes([n.data() for n in nodes], **kwargs)


def owners_shape(tmp_path, name):
    return Node(tmp_path, name, files={"jvm-server.options": NODE_JVM, "jvm17-server.options": JVM17,
                                       "cassandra-env.sh": "# a comment\n" + ENV},
                targets={"jvm-server.options": ROLE_JVM, "jvm17-server.options": ROLE_JVM17,
                         "cassandra-env.sh": ENV})


LOGBACK = (u"<configuration scan=\"true\" scanPeriod=\"60 seconds\">\n  <jmxConfigurator />\n\n"
           u"  <appender name=\"SYSTEMLOG\" class=\"ch.qos.logback.core.rolling.RollingFileAppender\">\n"
           u"    <encoder>\n      <pattern>%-5level [%thread] %date{ISO8601} %F:%L - %msg%n</pattern>\n"
           u"    </encoder>\n  </appender>\n</configuration>\n")
# the role's 5.0 rendering: no jmxConfigurator, a stock comment more
STOCK = LOGBACK.replace("  <jmxConfigurator />\n\n", "").replace(
    "</appender>\n", "</appender>\n  <!-- <appender name=\"CQLLOG\">\n    <level>WARN</level>\n  </appender> -->\n")
UTC = LOGBACK.replace("%date{ISO8601}", "%date{\"yyyy-MM-dd'T'HH:mm:ss,SSS\", UTC}")


def logback_cluster(tmp_path):
    """24 nodes, 3 racks (their hostvars): 17 with <jmxConfigurator /> the inventory drops, 7 with a UTC log pattern (and another
    concurrent_reads) the inventory sets back to ISO8601."""
    nodes, hostvars = [], {}
    for i in range(1, 25):
        if i <= 17:
            node = Node(tmp_path, "n%d" % i, files={"logback.xml": LOGBACK}, targets={"logback.xml": STOCK})
        else:
            node = Node(tmp_path, "n%d" % i, files={"logback.xml": UTC,
                                                    "cassandra.yaml": YAML.replace("reads: 32", "reads: 48")},
                        targets={"logback.xml": LOGBACK})
        nodes.append(node.data())
        hostvars[node.name] = {"cassandra_dc": "dc1", "cassandra_rack": "rack%d" % (1 if i <= 9 else 2 if i <= 17 else 3)}
    return nodes, hostvars


def test_the_owner_s_logback_check_screen(tmp_path):
    # (owner's rc3 --check on 24 nodes, 2026-11-26) the variable and the real line of the file under it, now |
    # inventory | nodes, the groups once by DC/rack, the long values by name; the diffs only with --diff
    nodes, hostvars = logback_cluster(tmp_path)
    lines = cassandra_apply_config_changes(nodes, check=True, width=77, diff_file="reports/c/apply_config-check.diff",
                                           hostvars=hostvars, cluster="uat")
    assert lines == golden_lines(os.path.join(FIXTURES, "apply_config_changes_check.txt"), lines)
    assert "" not in lines and all(len(line) <= 77 for line in lines)  # (a blank line: a space, never a rule)
    shown = cassandra_apply_config_changes(nodes, check=True, width=77, show_diff=True,
                                           diff_file="reports/c/apply_config-check.diff", hostvars=hostvars,
                                           cluster="uat")
    assert shown == golden_lines(os.path.join(FIXTURES, "apply_config_changes_check_diff.txt"), shown)
    assert shown[:len(lines) - 2] == lines[:-2]  # (the same, then the diffs instead of the .diff file's name)
    # a diff line is never cut: longer than the screen, as it is
    assert u"-      <pattern>%-5level [%thread] %date{\"yyyy-MM-dd'T'HH:mm:ss,SSS\", UTC} %F:%L - %msg%n</pattern>" \
        in shown
    text = cassandra_apply_config_diff_text(nodes, "c", check=True, hostvars=hostvars)
    assert text.split("\n") == golden_lines(os.path.join(FIXTURES, "apply_config_changes_check.diff"),
                                            text.split("\n"))


def test_groups_of_nodes_and_a_changed_value(tmp_path):
    up = [Node(tmp_path, "node%d" % i) for i in (1, 2)]
    reads = [Node(tmp_path, "node%d" % i, files={"cassandra.yaml": YAML.replace("reads: 32", "reads: 48")})
             for i in (3, 4, 5)]
    other = [Node(tmp_path, "node6", files={"cassandra.yaml": YAML.replace("reads: 32", "reads: 64")})]
    lines = changes(*(up + reads + other), check=True)
    assert lines == [
        "WOULD CHANGE  cassandra.yaml  4 nodes",
        " ",
        "variable / line in the file   now  inventory  nodes",
        " ",
        "cassandra.yaml",
        "  cassandra_concurrent_reads  48   32         group 1",
        "    - concurrent_reads: 48",
        "    + concurrent_reads: 32",
        " ",
        "  cassandra_concurrent_reads  64   32         group 2",
        "    - concurrent_reads: 64",
        "    + concurrent_reads: 32",
        " ",
        "group 1 (3)   node3  node4  node5",
        "group 2 (1)   node6"]
    assert changes(*up) == []


def test_lines_moved_between_files_and_kept_at_another_line(tmp_path):
    lines = changes(*[owners_shape(tmp_path, "node%02d" % i) for i in range(1, 25)], diff_file="reports/c/x.diff")
    assert lines[0] == "WILL CHANGE  3 items  24 nodes"
    rows = [line.split() for line in lines if line.startswith("  ") and not line.startswith("    ")]
    # (-Xss1024M kept at another line, a comment dropped: no setting changes)
    assert rows == [["(comments,", "layout)", "all"],
                    ["cassandra_jvm_removed_options", "absent", "present", "all"],
                    ["cassandra_heap_size", "absent", "512M", "all"], ["cassandra_heap_size", "absent", "512M", "all"],
                    ["(comments,", "layout)", "all"], ["-Xms", "512M", "absent", "all"],
                    ["-Xmx", "512M", "absent", "all"]]
    assert lines[-1] == "full diff: reports/c/x.diff"


def test_diff_once_per_group_at_most_diff_lines(tmp_path):
    nodes = [owners_shape(tmp_path, "node%d" % i) for i in (1, 2, 3)]
    lines = changes(*nodes, show_diff=True, diff_file="reports/c/x.diff")
    at = lines.index("--- jvm-server.options (now)")
    assert lines[at - 1] == "same diff on all (3)" and lines[at + 2].startswith("@@ ")
    assert not [line for line in lines if line.startswith("full diff")]
    long_yaml = "".join("k%d: %d\n" % (i, i) for i in range(40))
    node = Node(tmp_path, "n1", files={"cassandra.yaml": long_yaml},
                targets={"cassandra.yaml": long_yaml.replace(": ", ":  ").replace("k", "key_")})
    lines = changes(node, show_diff=True, diff_file="reports/c/x.diff")
    assert lines[-1].startswith("(") and lines[-1].endswith(" more lines: reports/c/x.diff)")
    at = lines.index("--- cassandra.yaml (now)")
    assert len(lines[at + 2:-1]) == DIFF_LINES


def test_the_diff_file_has_the_groups_then_every_diff_once_per_group(tmp_path):
    nodes = [owners_shape(tmp_path, "node%d" % i) for i in (1, 2)] + [Node(tmp_path, "node3")]
    text = cassandra_apply_config_diff_text([n.data() for n in nodes], "c", check=True)
    assert text.startswith("apply_config --check c: the files' diffs (what a real run would write), secrets masked")
    assert text.split("\n")[2] == "group 1 (2)   node1  node2"
    assert text.count("--- jvm-server.options (now)") == 1 and "node3" not in text
    assert cassandra_apply_config_diff_text([Node(tmp_path, "n").data()], "c") == ""


def test_header_owner_and_mode(tmp_path):
    node = Node(tmp_path, "n1", perms=[{"item": "/etc/cassandra/conf/cassandra-env.sh (owner:group mode)",
                                        "before": "root:root 0640", "after": "cassandra:cassandra 0640"}])
    node.items.append({"item": "/etc/cassandra/conf/cassandra.yaml", "header": True})
    lines = changes(node)
    assert lines[4:9] == [
        "cassandra.yaml",
        '  header "# Managed by Ansible"  absent          added               group 1',
        " ",  # (a blank line between two files)
        "cassandra-env.sh",
        "  owner:group mode               root:root 0640  owner_group_mode_1  group 1"]
    assert lines[-2:] == ["owner_group_mode_1", "    cassandra:cassandra 0640"]


def test_long_node_names_fit_in_79_columns(tmp_path):
    # (2026-11-25 audit) a group's heading and the diff's "same diff on" line listed every name on one line
    names = ["cass-prod-dc1-rack%d-node%02d.example.internal" % (i % 3, i) for i in range(0, 24, 2)]
    reads = [Node(tmp_path, n, files={"cassandra.yaml": YAML.replace("reads: 32", "reads: 48")}) for n in names]
    files = {"cassandra.yaml": YAML.replace("reads: 32", "reads: 64"), "jvm-server.options": NODE_JVM}
    others = [Node(tmp_path, "other%d" % i, files=files) for i in (1, 2)]
    path = "reports/a-long-cluster-group-name/apply_config-check-2026-11-25-120000.diff"
    lines = changes(*(reads + others), diff_file=path)
    assert "group 1 (12)   cass-prod-dc1-rack0-node00.example.internal" in lines, lines
    assert [line for line in lines if len(line) > 79] == [], lines


def test_no_diff_file_named_when_none_is_written(tmp_path):
    # (audit 2026-11-25) header lines only, the usual first run after an import: no diff, no .diff file written,
    # none named
    node = Node(tmp_path, "n1")
    node.items.append({"item": "/etc/cassandra/conf/cassandra.yaml", "header": True})
    lines = changes(node, diff_file="reports/c/apply_config-2026-11-25-120000.diff")
    assert lines[-1] == "group 1 (1)   n1" and not [line for line in lines if "full diff" in line]
    assert cassandra_apply_config_diff_text([node.data()], "c") == ""


def test_a_long_diff_line_is_never_cut(tmp_path):
    # (owner, 2026-11-26) a diff line goes past the screen as it is, never cut with "|"; the .diff file the same
    long_option = "-Dcom.sun.management.jmxremote.password.file=/etc/cassandra/a/very/long/path/to/jmxremote.password"
    node = Node(tmp_path, "n1", files={"jvm-server.options": JVM + long_option + " \\\n"})
    lines = changes(node, show_diff=True)
    assert ("-" + long_option + " \\") in lines and not [line for line in lines if line.lstrip().startswith("|")]
    assert ("-" + long_option + " \\") in cassandra_apply_config_diff_text([node.data()], "c").split("\n")


def test_the_diff_file_named_in_79_columns_or_not_at_all(tmp_path):
    # (audit round 3) a long path of the .diff file cut after a /, never over 79 columns; without a file (its write
    # failed), none named: the lines over DIFF_LINES "more lines"
    long_jvm = JVM + "".join("-Dx%d=%d\n" % (i, i) for i in range(DIFF_LINES))
    node = Node(tmp_path, "n1", files={"jvm-server.options": long_jvm})
    path = "/srv/ansible/inventories/production-cluster-eu/reports/prod-eu/apply_config-check-2026-11-25-120000.diff"
    # (round 4) a dir name longer than a line alone: cut too
    long_dir = "/srv/" + "a-very-long-directory-name-" * 4 + "/apply_config-2026-11-25-120000.diff"
    for path in (path, long_dir):
        lines = changes(node, diff_file=path)
        assert [line for line in lines if len(line) > 79] == [], lines
        assert "".join(line.strip() for line in lines).count(path) == 1, lines
    unnamed = changes(node, show_diff=True)
    assert not [line for line in unnamed if ".diff" in line], unnamed
    assert unnamed[-1] == "(%d more lines)" % (len(long_jvm.split("\n")) - DIFF_LINES - 1) or \
        unnamed[-1].endswith(" more lines)"), unnamed


def test_the_diff_file_s_head_says_when_it_is_what_was_written(tmp_path):
    # (audit rounds 6, 7) written before the question: what the run writes once the answer is yes (true answered or
    # not; the report's NODES say what was applied); --check: what a real run would write
    node = Node(tmp_path, "n1", files={"jvm-server.options": NODE_JVM})
    assert cassandra_apply_config_diff_text([node.data()], "c").splitlines()[0] == \
        "apply_config c: the files' diffs (what this run writes once you answer yes), secrets masked"
    assert cassandra_apply_config_diff_text([node.data()], "c", check=True).splitlines()[0] == \
        "apply_config --check c: the files' diffs (what a real run would write), secrets masked"


def test_the_diff_file_s_head_without_a_question_or_a_cluster_name(tmp_path):
    # (audit round 8) no question asked (cassandra_operation_confirm false): what this run writes; no cluster name:
    # none said
    node = Node(tmp_path, "n1", files={"jvm-server.options": NODE_JVM})
    assert cassandra_apply_config_diff_text([node.data()], "c", asked=False).splitlines()[0] == \
        "apply_config c: the files' diffs (what this run writes), secrets masked"
    assert cassandra_apply_config_diff_text([node.data()], "", check=True).splitlines()[0] == \
        "apply_config --check: the files' diffs (what a real run would write), secrets masked"


def test_the_warning_of_a_diff_file_not_written():
    # (audit round 8) the error as ansible-core 2.16 and 2.21 give it, whole (cassandra_fit wraps it); the file's
    # path on lines of its own, cut after a /, in 79 columns
    from ansible_collections.community.cassandra.plugins.filter.cassandra_apply_config_changes import (
        cassandra_apply_config_diff_warning)
    path = "/srv/ansible/inventories/production-cluster-eu/reports/prod-eu/apply_config-check-2026-11-25-120000.diff"
    for error in ("There was an issue creating /srv/ansible/inventories/production-cluster-eu/reports/prod-eu as"
                  " requested: [Errno 20] Not a directory: b'/srv/ansible/inventories/production-cluster-eu/reports'",
                  "Task failed: Module failed: [Errno 20] Not a directory: b'/srv/ansible/inventories/x'",
                  "[Errno 13] Permission denied: b'%s'" % path, "Destination directory %s does not exist"
                  % path.rsplit("/", 1)[0], "Unable to make b'/tmp/tmpxyz' into to %s, failed final rename from"
                  " b'/srv/ansible/inventories/production-cluster-eu/reports/prod-eu/.ansible_tmpabc': [Errno 13]"
                  " Permission denied" % path):
        lines = cassandra_apply_config_diff_warning(error, path)
        head = "WARNING  the files' diffs of this run were not written: "
        assert lines[0].startswith(head)
        at = next(i for i, line in enumerate(lines) if line.startswith("  the file:"))
        # (the error whole, as observed: its paths cut after a /, round 9)
        assert "".join("".join(line.split()) for line in lines[:at])[len("".join(head.split())):] == \
            "".join(error.split())
        assert all(len(line) <= 79 for line in lines), lines
        at = next(i for i, line in enumerate(lines) if line.startswith("  the file:"))
        assert "".join(line.strip() for line in lines[at:-1]) == "the file:" + path
        assert all(len(line) <= 79 for line in lines[at:]) and lines[-1] == \
            "  cassandra_run_report_dir can name another dir"


def test_every_line_of_an_element_removed_or_added_has_its_mark(tmp_path):
    # (owner, 2026-11-26) a 3-line element removed, a 2-line one added: each line its own - or +, never a first
    # line marked and the others indented under it; in the table and in the diff
    base = "<configuration>\n  <root level=\"INFO\"/>\n%s</configuration>\n"
    old = '  <logger name="org.example.a" level="WARN">\n    <appender-ref ref="A"/>\n  </logger>\n'
    new = '  <logger name="org.example.b"\n          level="INFO"/>\n'
    node = Node(tmp_path, "n1", files={"logback.xml": base % old}, targets={"logback.xml": base % new})
    lines = changes(node, show_diff=True)
    at = lines.index("logback.xml")
    assert lines[at + 1:at + 9] == [
        "  (no variable)              absent   present    group 1",
        '    + <logger name="org.example.b"',
        '    + level="INFO"/>',
        " ",
        "  (no variable)              present  absent     group 1",
        '    - <logger name="org.example.a" level="WARN">',
        '    - <appender-ref ref="A"/>',
        "    - </logger>"]
    diff = lines[lines.index("--- logback.xml (now)"):]
    assert [line for line in diff if line[:1] in "+-" and not line.startswith(("---", "+++"))] == [
        '-  <logger name="org.example.a" level="WARN">', '-    <appender-ref ref="A"/>', "-  </logger>",
        '+  <logger name="org.example.b"', '+          level="INFO"/>']

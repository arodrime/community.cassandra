from __future__ import (absolute_import, division, print_function)
__metaclass__ = type

# apply_config's WILL CHANGE / WOULD CHANGE view in the change format of every screen (owner, 2026-11-26): the
# inventory variable, the real line of the file under it, now | inventory | nodes, the groups of nodes once, the long
# values by name, the files' diffs per group of nodes with the same one (--diff, the .diff file), 79 columns.

import os

import pytest

from ansible_collections.community.cassandra.plugins.filter.cassandra_apply_config_changes import (
    DIFF_BLOCKS, DIFF_LINES, cassandra_apply_config_changes, cassandra_apply_config_diff_text, cassandra_config_diffs,
    cassandra_config_role_diffs)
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
    # (a comment dropped: no setting changes; a line moved, the lines no certain variable writes: as they are)
    # (a run of lines with one no certain variable writes, -XX:+UseG1GC moved: all of its lines as they are)
    assert rows == [["(comments,", "layout)", "all"], ["(no", "variable)", "all"], ["(no", "variable)", "all"]]
    at = lines.index("jvm-server.options")
    assert lines[at + 2:at + 7] == ["    + -Xss256k", "    + -XX:+UseG1GC", "    + -Xms512M", "    + -Xmx512M",
                                    "    - -XX:+UseG1GC"]
    at = lines.index("jvm17-server.options")
    assert lines[at + 2:at + 4] == ["    - -Xms512M", "    - -Xmx512M"]
    assert lines[-1] == "full diff: reports/c/x.diff"


def test_diff_once_per_group_at_most_diff_lines(tmp_path):
    nodes = [owners_shape(tmp_path, "node%d" % i) for i in (1, 2, 3)]
    lines = changes(*nodes, show_diff=True, diff_file="reports/c/x.diff")
    at = lines.index("--- jvm-server.options (now)")
    assert lines[at - 1] == "same diff on all (3)" and lines[at + 2].startswith("@@ ")
    # (owner, rc6 Q3) a real run names the .diff file last, nothing cut too: the record of what yes writes;
    # --check --diff only when a diff is cut
    assert lines[-1] == "full diff: reports/c/x.diff"
    lines = changes(*nodes, check=True, show_diff=True, diff_file="reports/c/x.diff")
    assert not [line for line in lines if line.startswith("full diff")]
    long_yaml = "".join("k%d: %d\n" % (i, i) for i in range(40))
    node = Node(tmp_path, "n1", files={"cassandra.yaml": long_yaml},
                targets={"cassandra.yaml": long_yaml.replace(": ", ":  ").replace("k", "key_")})
    lines = changes(node, check=True, show_diff=True, diff_file="reports/c/x.diff")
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
    # (owner, rc4: no name for a value) a value too long for its column whole under its row, by its column
    assert lines[4:10] == [
        "cassandra.yaml",
        '  header "# Managed by Ansible"  absent          added      group 1',
        " ",  # (a blank line between two files)
        "cassandra-env.sh",
        "  owner:group mode               root:root 0640  (below)    group 1",
        "    inventory (group 1): cassandra:cassandra 0640"]
    assert lines[-1] == "group 1 (1)   n1"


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
    assert lines[at + 1:at + 7] == [
        "  (no variable)                              group 1",
        '    -   <logger name="org.example.a" level="WARN">',
        '    -     <appender-ref ref="A"/>',
        "    -   </logger>",
        '    +   <logger name="org.example.b"',
        '    +           level="INFO"/>']
    diff = lines[lines.index("--- logback.xml (now)"):]
    assert [line for line in diff if line[:1] in "+-" and not line.startswith(("---", "+++"))] == [
        '-  <logger name="org.example.a" level="WARN">', '-    <appender-ref ref="A"/>', "-  </logger>",
        '+  <logger name="org.example.b"', '+          level="INFO"/>']


# --- (audit 2026-11-26, A1-A3, B1) the screen never hides nor mislabels a change ---------------------------------

def rows_of(tmp_path, name, live, target):
    """The table rows of one node's change of one file: [(name, now, inventory, [lines])]."""
    from ansible_collections.community.cassandra.plugins.filter.cassandra_apply_config_changes import _view
    node = Node(tmp_path, "n1", files={name: live}, targets={name: target})
    table = _view([node.data()])[0]
    return [(r.name, r.cells[0], r.cells[1], [line[0] + " " + line[1] for line in r.lines]) for r in table if r.cells]


def test_a_file_rewritten_for_its_comments_and_layout_shows_no_setting_row(tmp_path):
    # (the role found the same settings, e.g. 209715200B/s and 200MiB/s; its view never says a setting changes then)
    from ansible_collections.community.cassandra.plugins.filter.cassandra_apply_config_changes import _view
    live, target = YAML.replace("reads: 32", "reads: '32'"), YAML
    assert rows_of(tmp_path, "cassandra.yaml", live, target) != [("(comments, layout)", "", "", [])]
    node = Node(tmp_path, "n1", files={"cassandra.yaml": live}, targets={"cassandra.yaml": target})
    node.items[0]["layout"] = True
    table = _view([node.data()])[0]
    assert [(r.name, r.cells[0], r.cells[1]) for r in table if r.cells] == [("(comments, layout)", "", "")]


DEBUG_ON = '    <appender-ref ref="ASYNCDEBUGLOG" /> <!-- Comment this line to disable debug.log -->\n'
DEBUG_OFF = '    <!-- <appender-ref ref="ASYNCDEBUGLOG" /> --> <!-- Comment this line to disable debug.log -->\n'
ROOT = '<configuration scan="true">\n  <root level="INFO">\n    <appender-ref ref="SYSTEMLOG" />\n%s  </root>\n' \
       '</configuration>\n'


def test_a_line_with_a_comment_after_it_is_a_setting(tmp_path):
    # A1: <appender-ref .../> <!-- comment --> switched on and off: cassandra_debug_log_enabled, never "(comments,
    # layout)"
    on, off = ROOT % DEBUG_ON, ROOT % DEBUG_OFF
    assert rows_of(tmp_path, "logback.xml", off, on) == [
        ("cassandra_debug_log_enabled", "false", "true", ["- " + DEBUG_OFF.strip(), "+ " + DEBUG_ON.strip()])]
    assert rows_of(tmp_path, "logback.xml", on, off)[0][:3] == ("cassandra_debug_log_enabled", "true", "false")


def test_an_element_put_in_or_out_of_a_comment_over_lines(tmp_path):
    # A1: the comment's own lines change, the element's line is kept: said with its mark all the same
    out = '<configuration>\n  <!--\n  <logger name="org.example" level="TRACE"/>\n  -->\n</configuration>\n'
    inside = '<configuration>\n  <logger name="org.example" level="TRACE"/>\n</configuration>\n'
    assert rows_of(tmp_path, "logback.xml", out, inside)[0][3] == ['+   <logger name="org.example" level="TRACE"/>']
    assert rows_of(tmp_path, "logback.xml", inside, out)[0][3] == ['-   <logger name="org.example" level="TRACE"/>']


def appenders(system_history=7, debug_history=7, debug_size="50MB", level="INFO"):
    return ('<configuration scan="true">\n  <appender name="SYSTEMLOG">\n    <filter>\n      <level>%s</level>\n'
            '    </filter>\n    <rollingPolicy>\n      <maxFileSize>50MB</maxFileSize>\n'
            '      <maxHistory>%s</maxHistory>\n    </rollingPolicy>\n  </appender>\n  <appender name="DEBUGLOG">\n'
            '    <rollingPolicy>\n      <maxFileSize>%s</maxFileSize>\n      <maxHistory>%s</maxHistory>\n'
            '    </rollingPolicy>\n  </appender>\n</configuration>\n') % (level, system_history, debug_size, debug_history)


def test_a_line_shared_by_appenders_is_said_by_its_own(tmp_path):
    # A2: <maxHistory>, <maxFileSize>, <level> in several appenders: the variable of the appender the line is in, its
    # two lines in one row
    assert rows_of(tmp_path, "logback.xml", appenders(), appenders(debug_history=14)) == [
        ("cassandra_log_debug_max_history", "7", "14", ["- <maxHistory>7</maxHistory>", "+ <maxHistory>14</maxHistory>"])]
    assert rows_of(tmp_path, "logback.xml", appenders(), appenders(debug_size="100MB"))[0][:3] == (
        "cassandra_log_debug_max_file_size", "50MB", "100MB")
    assert rows_of(tmp_path, "logback.xml", appenders(), appenders(level="DEBUG")) == [
        ("cassandra_log_system_level", "INFO", "DEBUG", ["- <level>INFO</level>", "+ <level>DEBUG</level>"])]


def test_a_line_of_no_certain_variable_is_said_as_it_is(tmp_path):
    # A2, A3: outside any appender a <maxHistory> could be any of them: no name, the lines with their marks
    live = "<configuration>\n  <maxHistory>7</maxHistory>\n</configuration>\n"
    assert rows_of(tmp_path, "logback.xml", live, live.replace(">7<", ">30<")) == [
        ("(no variable)", "", "", ["-   <maxHistory>7</maxHistory>", "+   <maxHistory>30</maxHistory>"])]


def test_a_value_beats_its_switch(tmp_path):
    # B1: an address changed in a line written when it is set: its values, not true -> false
    env = ENV + 'JVM_OPTS="$JVM_OPTS -Djava.rmi.server.hostname=10.0.0.1"\n'
    assert rows_of(tmp_path, "cassandra-env.sh", env, env.replace("10.0.0.1", "10.0.0.2"))[0][:3] == (
        "cassandra_jmx_rmi_hostname", "10.0.0.1", "10.0.0.2")
    removed = rows_of(tmp_path, "cassandra-env.sh", env, ENV)
    assert removed[0][:3] == ("cassandra_jmx_rmi_hostname", "10.0.0.1", "(no line)")


def test_comments_and_layout_only_when_the_settings_are_the_same(tmp_path):
    # the guiding rule: (comments, layout) when the files are the same once comments and spaces are left out
    assert rows_of(tmp_path, "cassandra.yaml", YAML, YAML + "# the reads\n") == [("(comments, layout)", "", "", [])]
    # (a comment after a value: the line said as it is, only a whole-line comment is no change)
    assert rows_of(tmp_path, "cassandra.yaml", YAML, YAML.replace("# reads", "# the reads")) == [
        ("(no variable)", "", "", ["- concurrent_reads: 32  # reads", "+ concurrent_reads: 32  # the reads"])]
    assert rows_of(tmp_path, "jvm-server.options", JVM, JVM.replace("# G1", "# G1 garbage collector")) == [
        ("(comments, layout)", "", "", [])]
    # a key Cassandra reads the same way when absent: its line said all the same (a change of the file)
    live = YAML + "auto_bootstrap: true\n"
    assert rows_of(tmp_path, "cassandra.yaml", live, YAML) == [("(no variable)", "", "", ["- auto_bootstrap: true"])]


def stock_logback(**variables):
    """The role's 5.0 logback.xml rendered with its defaults (the ones made of other variables: one path), and
    variables."""
    import jinja2
    import yaml
    role = os.path.join(os.path.dirname(__file__), "..", "..", "..", "..", "roles", "cassandra_config")
    with open(os.path.join(role, "defaults", "main.yml"), encoding="utf-8") as f:
        values = yaml.safe_load(f)
    values = dict((k, "/var/log/cassandra" if isinstance(v, str) and "{{" in v else v) for k, v in values.items())
    values.update(variables, _cassandra_config_logback_refs=[], _cassandra_config_log_levels=[])
    env = jinja2.Environment(undefined=jinja2.ChainableUndefined, keep_trailing_newline=True)
    env.filters["bool"] = lambda v: str(v).lower() in ("true", "yes", "1")
    with open(os.path.join(role, "templates", "5.0", "logback.xml.j2"), encoding="utf-8") as f:
        return env.from_string(f.read()).render(**values)


@pytest.mark.parametrize("variables, row", [
    ({"cassandra_log_debug_max_history": 30}, ("cassandra_log_debug_max_history", "7", "30")),
    ({"cassandra_log_debug_total_size_cap": "20GB"}, ("cassandra_log_debug_total_size_cap", "5GB", "20GB")),
    ({"cassandra_log_console": True}, ("cassandra_log_console", "false", "true")),
    ({"cassandra_debug_log_enabled": False}, ("cassandra_debug_log_enabled", "true", "false")),
])
def test_the_stock_logback_s_settings_by_their_variables(tmp_path, variables, row):
    # A3: 5.0's stock file holds a commented appender with <maxHistory>30</maxHistory>: a change is said all the same
    rows = rows_of(tmp_path, "logback.xml", stock_logback(), stock_logback(**variables))
    assert rows[0][:3] == row and "(comments, layout)" not in [r[0] for r in rows], rows


def test_a_line_of_two_variables_by_the_one_that_changes(tmp_path):
    # A2: <fileNamePattern>{{ dir }}/system.log...{{ '.zip' if compress }}: compress, not the dir
    rows = rows_of(tmp_path, "logback.xml", stock_logback(), stock_logback(cassandra_log_compress=False))
    assert [r[:3] for r in rows] == [("cassandra_log_compress", "true", "false")] * len(rows) and rows, rows


# --- (re-audit 2026-11-26) the role's own files: YAML indentation, CRLF, lines no template line matches -----------

def rendered(name, **variables):
    """The role's 5.0 rendering of one of its files, with variables."""
    from ansible_collections.community.cassandra.plugins.plugin_utils.cassandra_import_read import (
        load_role, render_template)
    env, ctx, dummy = load_role("50x", {"os_family": "Debian"})
    return "\n".join(render_template(env, "50x", name, dict(ctx, **variables))[1]) + "\n"


def test_a_yaml_value_with_a_hash_and_a_key_moved_out_of_its_parent(tmp_path):
    # A1: ' #' inside quotes is no comment; YAML's indentation is meaning: never "(comments, layout)"
    rows = rows_of(tmp_path, "cassandra.yaml", rendered("cassandra.yaml", cassandra_cluster_name="Prod #1"),
                   rendered("cassandra.yaml", cassandra_cluster_name="Prod #2"))
    assert rows[0][:3] == ("cassandra_cluster_name", "Prod #1", "Prod #2"), rows
    stock = rendered("cassandra.yaml")
    dedented = stock.replace("  class_name: AllowAllCIDRAuthorizer", "class_name: AllowAllCIDRAuthorizer", 1)
    assert dedented != stock
    rows = rows_of(tmp_path, "cassandra.yaml", dedented, stock)
    assert rows and "(comments, layout)" not in [r[0] for r in rows], rows
    item = stock.replace("data_file_directories:\n    - ", "data_file_directories:\n- ", 1)
    if item != stock:  # (the same once read: a layout, but its lines said all the same)
        assert rows_of(tmp_path, "cassandra.yaml", item, stock)[0][0] in ("(no variable)", "(comments, layout)")


def test_line_endings_one_row_and_never_a_false_value(tmp_path):
    # A2 (a): a "\r" alone is no setting: one row for the file, a CRLF on a commented line no "true -> false"
    stock = rendered("logback.xml")
    assert rows_of(tmp_path, "logback.xml", stock.replace("\n", "\r\n"), stock) == [
        ("line endings (CRLF)", "%d lines CRLF" % stock.count("\n"), "LF", [])]
    one = stock.replace('<!-- <appender-ref ref="STDOUT" /> -->', '<!-- <appender-ref ref="STDOUT" /> -->\r', 1)
    assert one != stock and rows_of(tmp_path, "logback.xml", one, stock) == [
        ("line endings (CRLF)", "1 line CRLF", "LF", [])]


def test_lines_no_template_line_matches_are_said_as_they_are(tmp_path):
    # A2 (b): a run with a line no template line matches: all its lines as they are, no "absent" said
    env = rendered("cassandra-env.sh", cassandra_local_jmx=False)
    rows = rows_of(tmp_path, "cassandra-env.sh", env.replace('JMX_PORT="7199"', 'JMX_PORT="7299"; LOCAL_JMX=yes'), env)
    assert rows == [("(no variable)", "", "", ['- JMX_PORT="7299"; LOCAL_JMX=yes', '+ JMX_PORT="7199"'])]
    rackdc = rendered("cassandra-rackdc.properties")
    rows = rows_of(tmp_path, "cassandra-rackdc.properties", rackdc.replace("dc=dc1", "dc = dc2"), rackdc)
    assert rows == [("(no variable)", "", "", ["- dc = dc2", "+ dc=dc1"])]
    # B2: two JVM options on one line
    jvm = rendered("jvm-server.options", cassandra_heap_size="8G", cassandra_heap_in_jvm_options=True)
    rows = rows_of(tmp_path, "jvm-server.options", jvm.replace("-Xms8G\n-Xmx8G", "-Xms8G -Xmx8G"), jvm)
    assert rows == [("(no variable)", "", "", ["- -Xms8G -Xmx8G", "+ -Xms8G", "+ -Xmx8G"])]
    # (a value's line there twice on the node: the one removed, no "absent")
    rows = rows_of(tmp_path, "jvm-server.options", jvm.replace("-Xmx8G", "-Xmx8G\n-Xmx16G"), jvm)
    assert rows == [("cassandra_heap_size", "16G", "(no line)", ["- -Xmx16G"])]


def test_a_value_s_comment_left_out_and_a_trailing_xml_comment(tmp_path):
    # C: LOCAL_JMX=yes  # was no -> its value yes (a shell comment outside quotes); A2 (b): an XML comment after it
    env = rendered("cassandra-env.sh", cassandra_local_jmx=False)
    rows = rows_of(tmp_path, "cassandra-env.sh", env.replace("LOCAL_JMX=no", "  LOCAL_JMX=yes  # was no"), env)
    assert rows[0][:3] == ("cassandra_local_jmx", "true", "false"), rows
    # (a comment after a value: the line said as it is; only a whole-line comment is no change)
    assert rows_of(tmp_path, "cassandra-env.sh", env.replace('JMX_PORT="7199"', 'JMX_PORT="7199" # "#"'), env)[0][3] == [
        '- JMX_PORT="7199" # "#"', '+ JMX_PORT="7199"']
    stock = rendered("logback.xml")
    i = stock.index('<appender name="SYSTEMLOG"')
    live = stock[:i] + stock[i:].replace("<maxHistory>7</maxHistory>", "<maxHistory>30</maxHistory> <!-- keep -->", 1)
    assert rows_of(tmp_path, "logback.xml", live, stock)[0][:3] == ("cassandra_log_system_max_history", "30", "7")


def test_a_chain_of_defaults_names_no_variable(tmp_path):
    # B1: x | default(y): which one is set is not known here
    rows = rows_of(tmp_path, "jvm17-server.options", rendered("jvm17-server.options"),
                   rendered("jvm17-server.options", cassandra_jvm_parallel_gc_threads=8))
    assert [r[0] for r in rows] == ["(no variable)"], rows


def test_a_cdata_section_is_no_comment(tmp_path):
    # (re-audit p4 m) <![CDATA[<!-- ]]> in a pattern opens no comment: the lines after it are settings still
    stock = rendered("logback.xml")
    live = stock.replace("<pattern>", "<pattern><![CDATA[<!-- ]]>", 1)
    rows = rows_of(tmp_path, "logback.xml", live, stock)
    assert [r[0] for r in rows] == ["cassandra_log_pattern"], rows


def names_of(rows):
    return [r[0] for r in rows]


@pytest.mark.parametrize("old, new", [
    ("-Xss256k", "-Xss256k #small"),  # (the JVM gets "#small" too)
    ("-Xss256k", "  -Xss256k"),  # (an indented option: bin/cassandra leaves it out)
    ("-XX:+UseG1GC", "-XX:+UseG1GC -XX:+UseNUMA"),
])
def test_a_jvm_option_line_that_differs_is_said_as_it_is(tmp_path, old, new):
    # (round 3 A1) only a blank line or a whole-line comment is "(comments, layout)"
    rows = rows_of(tmp_path, "jvm-server.options", JVM.replace(old, new), JVM)
    assert rows == [("(no variable)", "", "", ["- " + new, "+ " + old])], rows
    assert rows_of(tmp_path, "jvm-server.options", JVM.replace(old, "  # " + old), JVM.replace(old, "# " + old)) \
        == [("(comments, layout)", "", "", [])]


@pytest.mark.parametrize("extra", [
    'JVM_OPTS="$JVM_OPTS \\\n#-Dn1.option=1"\n',  # (a line after a backslash)
    'JVM_OPTS="$JVM_OPTS\n# -Dn1.option=1"\n',  # (inside a quoted string)
    'cat > /tmp/n1 <<EOF\n# kept\nEOF\n',  # (a here-document)
])
def test_a_shell_line_that_looks_like_a_comment_is_said_as_it_is(tmp_path, extra):
    # (round 3 A2) a # line inside a string, a here-document or a continuation is no comment
    rows = rows_of(tmp_path, "cassandra-env.sh", ENV + extra, ENV)
    assert names_of(rows) == ["(no variable)"], rows
    assert [line for line in rows[0][3] if line.startswith("- #")], rows
    assert rows_of(tmp_path, "cassandra-env.sh", ENV + "# n1 note\n", ENV) == [("(comments, layout)", "", "", [])]


def test_a_yaml_row_is_checked_against_the_file_yaml_reads(tmp_path):
    stock = rendered("cassandra.yaml")
    assert "num_tokens: 16\n" in stock and "concurrent_writes: 32\n" in stock
    # (round 3 A3) a flow style list: never a value YAML does not read
    flow = stock.replace("data_file_directories:\n    - /var/lib/cassandra/data", "data_file_directories: [/d1, /d2]")
    assert flow != stock
    rows = rows_of(tmp_path, "cassandra.yaml", flow, stock)
    assert names_of(rows) == ["(no variable)"] and "- data_file_directories: [/d1, /d2]" in rows[0][3], rows
    # (round 3 A4) a quoted key
    rows = rows_of(tmp_path, "cassandra.yaml", stock.replace("num_tokens: 16", "'num_tokens': 8"), stock)
    assert names_of(rows) == ["(no variable)"] and rows[0][3] == ["- 'num_tokens': 8", "+ num_tokens: 16"], rows
    # (B2) an alias drives a value
    aliased = stock.replace("concurrent_reads: 32", "concurrent_reads: &a 64").replace(
        "concurrent_writes: 32", "concurrent_writes: *a")
    rows = rows_of(tmp_path, "cassandra.yaml", aliased, stock)
    assert names_of(rows) == ["(no variable)"] and "- concurrent_writes: *a" in rows[0][3], rows
    # (B3) a key there twice: YAML reads the last one
    rows = rows_of(tmp_path, "cassandra.yaml", stock.replace("num_tokens: 16", "num_tokens: 8\nnum_tokens: 16"), stock)
    assert rows == [("(no variable)", "", "", ["- num_tokens: 8"])], rows
    # (a file YAML does not read: its lines as they are)
    rows = rows_of(tmp_path, "cassandra.yaml", stock.replace("num_tokens: 16", "num_tokens: 4\n\tbad: 1"), stock)
    assert names_of(rows) == ["(no variable)"], rows
    # (a plain change still by its variable)
    assert rows_of(tmp_path, "cassandra.yaml", stock.replace("num_tokens: 16", "num_tokens: 4"), stock) == [
        ("cassandra_num_tokens", "4", "16", ["- num_tokens: 4", "+ num_tokens: 16"])]


def test_a_line_of_a_yaml_block_value_is_no_comment(tmp_path):
    # (round 3 B1) "# x" inside a block value "key: |" is its text
    stock = rendered("cassandra.yaml")
    rows = rows_of(tmp_path, "cassandra.yaml", stock.replace("cluster_name: 'Test Cluster'", "cluster_name: |\n"
                                                             "  Test Cluster\n  # x"), stock)
    assert names_of(rows) == ["(no variable)"] and "-   # x" in rows[0][3], rows


def test_a_comment_mark_in_an_attribute_value_opens_no_comment(tmp_path):
    # (round 3 B5) "<!--" in a value: the element after it is no comment
    stock = rendered("logback.xml")
    live = stock.replace("<root", '<property name="c" value="<!--"/>\n<logger name="n1" level="TRACE"/>\n'
                                  '<property name="d" value="-->"/>\n<root', 1)
    rows = rows_of(tmp_path, "logback.xml", live, stock)
    assert '- <logger name="n1" level="TRACE"/>' in [line for row in rows for line in row[3]], rows


@pytest.mark.parametrize("name, live, target", [
    ("cassandra.yaml", YAML.replace("max_hint_window: 3h", "# cqlsh -u n1 -p <n1_pass>\nmax_hint_window: 3h")
     .replace("concurrent_reads: 32", "concurrent_reads: 64"), YAML),
    ("jvm-server.options", JVM.replace("-Xss256k", "# set with <token>\n-Xss512k"), JVM),
    ("cassandra-env.sh", ENV.replace('MAX_HEAP_SIZE="8G"', '# the file holds <password>\nMAX_HEAP_SIZE="16G"'), ENV),
])
def test_a_secret_word_in_a_comment_masks_no_later_line(tmp_path, name, live, target):
    # (round 4 A1) a "<password>" or "<token>" in a comment: no line after it masked, its changes said as they are
    node = Node(tmp_path, "n1", files={name: live}, targets={name: target})
    screen = "\n".join(cassandra_apply_config_changes([node.data()]))
    diff = cassandra_apply_config_diff_text([node.data()])
    assert "****" not in screen and "\n-****" not in diff and "\n+****" not in diff, (screen, diff)
    assert any(v in screen for v in ("concurrent_reads: 64", "-Xss512k", 'MAX_HEAP_SIZE="16G"')), screen


LOGBACK_SECRETS = [
    '  <property name="db.password"\n            value="hunter2XX"/>\n',  # (a tag over two lines)
    '  <property name="db.password" value="hun\'ter2XX"/>\n',  # (a quote in the value)
    '  <property name="db.password" value="hun>ter2XX"/>\n',  # (a > in the value)
    '  <appender name="DB" class="ch.qos.logback.core.ConsoleAppender">\n    <password>\n      hunter2XX\n'
    '    </password>\n  </appender>\n',  # (an element's text on a line of its own)
]


@pytest.mark.parametrize("secret", LOGBACK_SECRETS)
@pytest.mark.parametrize("side", ["live", "target"])
def test_a_logback_secret_is_masked_on_the_screen_and_in_the_diff_file(tmp_path, secret, side):
    # (round 4 A2, B4) as the import tells a secret (import_files._secret_words): every line of it masked
    stock = rendered("logback.xml")
    with_secret = stock.replace("  <root", secret + "  <root", 1)
    live, target = (with_secret, stock) if side == "live" else (stock, with_secret)
    node = Node(tmp_path, "n1", files={"logback.xml": live}, targets={"logback.xml": target})
    screen = "\n".join(cassandra_apply_config_changes([node.data()]))
    diff = cassandra_apply_config_diff_text([node.data()])
    assert "ter2XX" not in screen and "ter2XX" not in diff, (screen, diff)
    assert "****" in screen and "****" in diff
    assert '<root level="INFO">' in stock  # (the lines around it as they are)


def test_an_indentation_only_change_is_seen(tmp_path):
    # (round 4 B1) a line of no variable said as it is: its leading spaces and tabs kept
    rows = rows_of(tmp_path, "jvm-server.options", JVM.replace("-Xss256k", "\t-Xss256k"), JVM)
    assert rows == [("(no variable)", "", "", ["- \t-Xss256k", "+ -Xss256k"])], rows


def test_a_logback_comment_with_a_secret_word_stays_a_comment(tmp_path):
    # (round 4 p3) the comment line masked, its comment kept: the change after it by its variable
    stock = rendered("logback.xml")
    live = stock.replace('<root level="INFO">', '<!-- the DB appender takes its <password>\n-->\n<root level="DEBUG">', 1)
    rows = rows_of(tmp_path, "logback.xml", live, stock)
    assert ("cassandra_log_level", "DEBUG", "INFO") in [r[:3] for r in rows], rows


APPENDER = ('  <appender name="DB" class="ch.qos.logback.core.rolling.RollingFileAppender"%s>\n'
            '    <file>/var/log/n1-db.log</file>\n%s'
            '    <rollingPolicy class="ch.qos.logback.core.rolling.TimeBasedRollingPolicy">\n'
            '      <maxHistory>%%s</maxHistory>\n    </rollingPolicy>\n  </appender>\n')


def logback_with(text):
    return rendered("logback.xml").replace("  <root level", text + "  <root level", 1)


def screen_and_diff(tmp_path, live, target):
    node = Node(tmp_path, "n1", files={"logback.xml": live}, targets={"logback.xml": target})
    return "\n".join(cassandra_apply_config_changes([node.data()])), cassandra_apply_config_diff_text([node.data()])


@pytest.mark.parametrize("attribute, element", [
    ("", "    <password>hunter2XX</password>\n"),
    (' password="hunter2XX"', ""),  # (the node masks it to the line's end: XML no longer reads the file)
    ("", '    <property name="db.password" value="hunter2XX"/>\n'),
])
def test_a_change_next_to_a_logback_secret_is_read(tmp_path, attribute, element):
    # (round 5 A1) the secret masked alike on both sides of the diff: the change seen, never "not read"
    app = APPENDER % (attribute, element)
    screen, diff = screen_and_diff(tmp_path, logback_with(app % 7), logback_with(app % 30))
    assert "hunter2" not in screen and "hunter2" not in diff, (screen, diff)
    assert "<maxHistory>30</maxHistory>" in screen and "not read" not in screen, screen
    assert "+      <maxHistory>30</maxHistory>" in diff, diff


@pytest.mark.parametrize("text", [
    '  <property name="n1" value="a & b"/>\n  <appender name="M" class="x">\n    <password>\n      hunter2XX\n'
    '    </password>\n  </appender>\n',  # (a file XML does not take)
    '  <!--\n  <appender name="M" class="x">\n    <password>\n      hunter2XX\n    </password>\n  </appender>\n'
    '  -->\n',  # (an appender commented out)
    '  <!-- <password>\n      hunter2XX\n    </password> -->\n',
    # (round 6 B1) a <password> never closed, its value on the next line: up to the end of its appender, of the file
    '  <appender name="M" class="x">\n    <password>\n      hunter2XX\n  </appender>\n',
    '  <password>\n      hunter2XX\n',
    '  <password>\n<![CDATA[\n      hunter2XX\n]]>\n',  # (round 1 rc4 B3: a CDATA, a comment before the value)
    '  <password>\n  <!-- db -->\n      hunter2XX\n',
    '  <password>\n  <!-- <x/> -->\n      hunter2XX\n',  # (round 2 B1: a tag in a comment between)
    '  <password>\n  <!-- see <a href=x> -->\n      hunter2XX\n',
    '  <!-- <password>\n  <x/>\n   hunter2XX\n -->\n',
])
def test_a_logback_secret_never_in_clear_in_a_comment_or_a_broken_file(tmp_path, text):
    # (round 5 A2)
    for live, target in ((logback_with(text), rendered("logback.xml")), (rendered("logback.xml"), logback_with(text))):
        screen, diff = screen_and_diff(tmp_path, live, target)
        assert "hunter2" not in screen and "hunter2" not in diff, (screen, diff)


def test_a_secret_kept_while_another_changes(tmp_path):
    # (round 5 p7) a secret attribute kept, a <password> over lines changed or removed
    smtp = '  <appender name="S" class="ch.qos.logback.classic.net.SMTPAppender" password="pw1XX">\n  </appender>\n'
    other = '  <appender name="M" class="x">\n    <password>\n      %s\n    </password>\n  </appender>\n'
    for target in (logback_with(smtp + other % "hunter3YY"), logback_with(smtp)):
        screen, diff = screen_and_diff(tmp_path, logback_with(smtp + other % "hunter2XX"), target)
        assert not [w for w in ("hunter", "pw1XX") if w in screen or w in diff], (screen, diff)


def test_a_logger_named_after_a_password_class_is_no_secret(tmp_path):
    # (round 5 B1) a logger's name, a class: its level change said
    logger = '  <logger name="org.apache.cassandra.auth.PasswordAuthenticator" level="%s"/>\n'
    screen, diff = screen_and_diff(tmp_path, logback_with(logger % "DEBUG"), logback_with(logger % "INFO"))
    assert 'level="DEBUG"/>' in screen and 'level="INFO"/>' in diff, (screen, diff)


def test_a_secret_closed_in_a_comment_masks_its_lines_only():
    # (round 3 rc4 B1) <password>x</password> in a comment: that line masked, not the rest of the comment
    from ansible_collections.community.cassandra.plugins.filter.cassandra_apply_config import _logback_secret_lines
    lines = ["<configuration>", "<!-- <password>x</password>", "<appender name='A'>", "<file>/x</file>",
             "</appender>", "-->", "<root level='INFO'/>"]
    assert _logback_secret_lines(lines) == {1}


# --- rc6: the real run shows the diffs before its question, at most DIFF_BLOCKS a file on any screen ---------------

def own_yaml(i):
    """A node's cassandra.yaml with its own listen_address 3 lines from concurrent_reads: its diff is its own."""
    return YAML.replace("max_hint_window: 3h\n", "max_hint_window: 3h\nlisten_address: 10.0.%d.%d\n# reads\n"
                        "concurrent_reads: 32\n" % (i // 250, i % 250))


def flood_cluster(tmp_path, count=500):
    """count nodes, each with its own diff of cassandra.yaml (concurrent_reads 32 -> 64 next to its own
    listen_address), in 2 DCs of 3 racks."""
    nodes, hostvars = [], {}
    for i in range(1, count + 1):
        name = "node%03d" % i
        nodes.append(Node(tmp_path, name, files={"cassandra.yaml": own_yaml(i)},
                          targets={"cassandra.yaml": own_yaml(i).replace("reads: 32", "reads: 64")}).data())
        hostvars[name] = {"cassandra_dc": "dc%d" % (1 + i % 2), "cassandra_rack": "rack%d" % (1 + i % 3)}
    return nodes, hostvars


def test_500_nodes_each_with_its_own_diff_no_flood(tmp_path):
    # (owner, rc6 Q2 A; phase 1 F2: a group line per node, ~509 lines, with the diffs or not) on screen at most
    # DIFF_BLOCKS diffs a file, a group label only for them, one line for the others; the .diff file has them all
    nodes, hostvars = flood_cluster(tmp_path)
    path = "reports/c/apply_config-2026-12-02-101500.diff"
    lines = cassandra_apply_config_changes(nodes, width=79, show_diff=True, diff_file=path, hostvars=hostvars)
    assert len(lines) < 80, lines
    assert len([line for line in lines if line.startswith("same diff on ")]) == DIFF_BLOCKS
    assert [line.split("   ")[0] for line in lines if line.startswith("group ")] == [
        "group 1 (1)", "group 2 (1)", "group 3 (1)"]
    assert "(%d more diffs of cassandra.yaml:" % (500 - DIFF_BLOCKS) in lines
    assert lines[-1] == "full diff: " + path
    assert [line for line in lines if len(line) > 79 and line[:1] not in "+- @"] == []
    # --check without --diff: no diff, no group line for one
    check = cassandra_apply_config_changes(nodes, check=True, width=79, diff_file=path, hostvars=hostvars)
    assert not [line for line in check if line.startswith("group ")] and len(check) < 15, check
    text = cassandra_apply_config_diff_text(nodes, "c", hostvars=hostvars)
    assert text.count("\nsame diff on ") == 500 and text.count("\ngroup ") == 500


def test_the_biggest_groups_first_their_numbers_the_same_in_the_diff_file(tmp_path):
    # 1 node with its own diff of jvm-server.options first, then 5 nodes with another one; cassandra.yaml: 4 groups
    nodes = [Node(tmp_path, "n1", files={"jvm-server.options": JVM + "-Dlone=1\n"}).data()]
    nodes += [Node(tmp_path, "n%d" % i, files={"jvm-server.options": NODE_JVM}).data() for i in range(2, 7)]
    nodes += [Node(tmp_path, "y%d" % i, files={"cassandra.yaml": own_yaml(i)},
                   targets={"cassandra.yaml": own_yaml(i).replace("reads: 32", "reads: 64")}).data() for i in range(4)]
    lines = cassandra_apply_config_changes(nodes, width=79, show_diff=True, diff_file="r/x.diff")
    shown = [line for line in lines if line.startswith("same diff on ")]
    assert len(shown) == DIFF_BLOCKS + 2 and "(1 more diff of cassandra.yaml: r/x.diff)" in lines
    jvm = [line for line in lines if line.startswith("same diff on ")][-2:]
    groups = dict(line.split("   ")[0].rsplit(" ", 1) for line in lines if line.startswith("group "))
    assert [groups[line.split("on ")[1].rsplit(" ", 1)[0]] for line in jvm] == ["(5)", "(1)"]  # (the biggest first)
    text = cassandra_apply_config_diff_text(nodes, "c").split("\n")
    for line in lines:  # (every group on the screen is the same group N in the file)
        if line.startswith("group "):
            assert line in text, (line, text)


def test_a_secret_never_reaches_the_real_run_s_screen_nor_the_diff_file(tmp_path):
    # (rc6) the real run shows the diffs by default now: a password changed, on the screen of a real run, the
    # --check --diff one, the .diff file and the role's view (site.yml), always ****
    secret = YAML.replace("s3cret", "N3wHunter2")
    nodes = [Node(tmp_path, "n%d" % i, targets={"cassandra.yaml": secret}) for i in (1, 2)]
    data = [n.data() for n in nodes]
    screens = [cassandra_apply_config_changes(data, width=79, show_diff=True, diff_file="r/x.diff"),
               cassandra_apply_config_changes(data, check=True, width=79, show_diff=True),
               cassandra_apply_config_diff_text(data, "c").split("\n")]
    diffs = role_diffs(nodes)
    screens += [cassandra_config_diffs(diffs, width=79), cassandra_config_diffs(diffs, every=True, width=79)]
    for lines in screens:
        text = "\n".join(lines)
        assert "keystore_password: ****" in text and "s3cret" not in text and "N3wHunter2" not in text, text


def role_diffs(nodes, compared=False):
    """{node: {file: its diff}}, as the role's confirm.yml gives them (cassandra_config_role_diffs); compared: the
    live files read (a node that is not blank)."""
    found = {}
    for n in nodes:
        shown = [{"cassandra_config_file": i["item"].rsplit("/", 1)[1], "stdout": i["diff"]} for i in n.items]
        live = dict((r["cassandra_apply_config_file"], r["content"]) for r in n.live) if compared else {}
        found[n.name] = cassandra_config_role_diffs(shown, live)
    return found


def test_site_yml_s_view_groups_the_nodes_and_caps_the_screen(tmp_path):
    # (owner, rc6 Q4 A) the role's question (site.yml): the batch's diffs grouped as apply_config's, not each node's
    # whole diff under its name; 500 nodes each with its own diff: DIFF_BLOCKS on screen, -v all of them
    nodes = [Node(tmp_path, "node%03d" % i, files={"cassandra.yaml": own_yaml(i)},
                  targets={"cassandra.yaml": own_yaml(i).replace("reads: 32", "reads: 64")}) for i in range(1, 501)]
    diffs = dict(role_diffs(nodes), blank1={})  # (a node of the batch with none)
    hostvars = dict((n.name, {"cassandra_dc": "dc1", "cassandra_rack": "r1"}) for n in nodes)
    lines = cassandra_config_diffs(diffs, hostvars, width=79)
    assert lines[:5] == ["WILL CHANGE  cassandra.yaml  500 nodes", " ", "group 1 (1)   dc1/r1   node001",
                         "group 2 (1)   dc1/r1   node002", "group 3 (1)   dc1/r1   node003"]
    assert len([line for line in lines if line.startswith("same diff on ")]) == DIFF_BLOCKS
    assert lines[-1] == "(497 more diffs of cassandra.yaml: -v shows them)" and len(lines) < 70
    assert [line for line in lines if len(line) > 79 and line[:1] not in "+- @"] == []
    every = cassandra_config_diffs(diffs, hostvars, check=True, every=True, width=79)
    assert every[0] == "WOULD CHANGE  cassandra.yaml  500 nodes"
    assert len([line for line in every if line.startswith("same diff on ")]) == 500
    # the same diff on every node of the batch: "all"; none: nothing
    same = [Node(tmp_path, "s%d" % i, files={"jvm-server.options": NODE_JVM}) for i in (1, 2, 3)]
    lines = cassandra_config_diffs(role_diffs(same), width=79)
    assert lines[:4] == ["WILL CHANGE  jvm-server.options  3 nodes", " ", "same diff on all (3)",
                         "--- jvm-server.options (now)"]
    assert cassandra_config_diffs({"s1": {}}) == [] and cassandra_config_diffs({}) == []


def test_the_role_s_view_masks_logback_s_own_secrets(tmp_path):
    # (rc6 audit A1) a DB appender's password in logback.xml (a property's value, an element's text on its own
    # line), which the node's mask leaves: masked in the role's view as apply_config masks it
    live = ('<configuration>\n  <appender name="DB" class="ch.qos.logback.classic.db.DBAppender">\n'
            '    <connectionSource class="ch.qos.logback.core.db.DriverManagerConnectionSource">\n'
            '      <property name="db.password" value="hunter2"/>\n      <password>\n        s3cretline\n'
            '      </password>\n    </connectionSource>\n  </appender>\n  <root level="INFO"/>\n</configuration>\n')
    node = Node(tmp_path, "n1", files={"logback.xml": live},
                targets={"logback.xml": live.replace("hunter2", "N3wHunter").replace("s3cretline", "n3wline")})
    for every in (False, True):
        for compared in (False, True):
            text = "\n".join(cassandra_config_diffs(role_diffs([node], compared), every=every, width=79))
            assert "****" in text
            for secret in ("hunter2", "N3wHunter", "s3cretline", "n3wline"):
                assert secret not in text, text


def test_the_role_s_view_masks_a_logback_secret_opened_above_its_hunk(tmp_path):
    # (rc6 audit round 2, A1) a <password> element or a property tag over two lines opened just above the hunk's
    # context: told from the live file, as apply_config does (the diff's lines alone cannot)
    head = '<configuration>\n  <appender name="DB" class="ch.qos.logback.classic.db.DBAppender">\n'
    for secret, opened in (("S3CRETPW", "    <password>\n      S3CRETPW\n    </password>\n    <b>2</b>\n"),
                           ("P4SSWD", '    <property name="db.password"\n              value="P4SSWD"/>\n'
                                      '    <a/>\n    <b/>\n')):
        live = head + opened + "    <c>x</c>\n  </appender>\n</configuration>\n"
        node = Node(tmp_path, "n1", files={"logback.xml": live}, targets={"logback.xml": live.replace("<c>x", "<c>y")})
        assert secret in node.items[0]["diff"]  # (the node's own mask leaves it)
        text = "\n".join(cassandra_config_diffs(role_diffs([node], compared=True), every=True, width=79))
        assert "<c>y</c>" in text and secret not in text, text


def test_the_role_s_view_shows_the_asked_nodes_diffs_first(tmp_path):
    # (rc6 audit A2) blank nodes each with its own diff, one node asked: its diff among the 3 shown, first
    nodes = [Node(tmp_path, "new%d" % i, files={"cassandra.yaml": own_yaml(i)},
                  targets={"cassandra.yaml": own_yaml(i).replace("reads: 32", "reads: 64")}) for i in range(1, 6)]
    nodes.append(Node(tmp_path, "old1", files={"cassandra.yaml": own_yaml(9)},
                      targets={"cassandra.yaml": own_yaml(9).replace("reads: 32", "reads: 64")}))
    lines = cassandra_config_diffs(role_diffs(nodes), width=79, asked=["old1"])
    first = lines.index("same diff on group 1 (1)")
    assert lines[2] == "group 1 (1)   old1" and next(line for line in lines[first:] if "listen_address" in line) == \
        " listen_address: 10.0.0.9"
    assert "(3 more diffs of cassandra.yaml: -v shows them)" in lines


# (rc6, owner: secrets first) the role did not read the live file (cassandra_config_normalize true, add_datacenter;
# a blank node with a file of its own): the live file the diff and the new file give back masks it all the same
LOGBACK_SECRETS = (
    ("S3CRETPW", '    <password>\n      S3CRETPW\n    </password>\n    <b>2</b>\n'),
    ("P4SSWD", '    <property name="db.password"\n              value="P4SSWD"/>\n    <a/>\n    <b/>\n'))


def logback_with(opened):
    return ('<configuration>\n  <appender name="DB" class="ch.qos.logback.classic.db.DBAppender">\n' + opened +
            "    <c>x</c>\n  </appender>\n</configuration>\n")


def test_the_role_s_view_masks_a_secret_opened_above_its_hunk_without_the_live_file(tmp_path):
    for secret, opened in LOGBACK_SECRETS:
        live = logback_with(opened)
        new = live.replace("<c>x", "<c>y")
        node = Node(tmp_path, "n1", files={"logback.xml": live}, targets={"logback.xml": new})
        shown = [{"cassandra_config_file": "logback.xml", "stdout": node.items[0]["diff"]}]
        assert secret in shown[0]["stdout"]  # (the node's own mask leaves it)
        diff = cassandra_config_role_diffs(shown, {}, {"logback.xml": new})["logback.xml"]
        assert "<c>y</c>" in diff and secret not in diff, diff
        # a secret only the new file has (the inventory's), opened above the hunk: masked too
        added = cassandra_config_role_diffs(
            [{"cassandra_config_file": "logback.xml",
              "stdout": Node(tmp_path, "n2", files={"logback.xml": new.replace(secret, "OLD")},
                             targets={"logback.xml": live}).items[0]["diff"]}],
            {}, {"logback.xml": live})["logback.xml"]
        assert secret not in added and "OLD" not in added, added


def test_a_diff_that_does_not_fit_the_new_file_is_masked_from_its_own_lines(tmp_path):
    live = logback_with(LOGBACK_SECRETS[0][1])
    node = Node(tmp_path, "n1", files={"logback.xml": live}, targets={"logback.xml": live.replace("<c>x", "<c>y")})
    shown = [{"cassandra_config_file": "logback.xml", "stdout": node.items[0]["diff"]}]
    # (another new file: no live file given back, the diff's own lines; never an error)
    assert cassandra_config_role_diffs(shown, {"logback.xml": "%%%"}, {"logback.xml": "<x/>\n"})["logback.xml"]


def test_apply_config_reads_the_role_s_masked_diff_as_its_raw_one(tmp_path):
    # (rc6) the role's items (the change report, apply_config's compare) now carry the masked diff: apply_config's
    # own masking pass, from the live file, gives the same screen and .diff file
    for secret, opened in LOGBACK_SECRETS:
        live = logback_with(opened)
        nodes = [Node(tmp_path, "n%d" % i, files={"logback.xml": live},
                      targets={"logback.xml": live.replace("<c>x", "<c>y").replace("<b>2", "<b>%d" % i)})
                 for i in (1, 2)]
        raw = [n.data() for n in nodes]
        masked = [n.data() for n in nodes]
        for node, data in zip(nodes, masked):
            data["items"] = [dict(i, diff=cassandra_config_role_diffs(
                [{"cassandra_config_file": "logback.xml", "stdout": i["diff"]}],
                dict((r["cassandra_apply_config_file"], r["content"]) for r in node.live))["logback.xml"])
                for i in node.items]
        for check in (False, True):
            assert cassandra_apply_config_changes(raw, check=check, show_diff=True, width=79, diff_file="r/x.diff") == \
                cassandra_apply_config_changes(masked, check=check, show_diff=True, width=79, diff_file="r/x.diff")
        text = cassandra_apply_config_diff_text(raw, "c")
        assert text == cassandra_apply_config_diff_text(masked, "c") and secret not in text


def test_a_secret_the_node_used_to_leave_never_reaches_the_real_run_s_screen(tmp_path):
    # (rc6 secret audit A1) a name only the controller's rule knew (audit_api_key, a JVM option's keyStorePassphrase):
    # the node masks it too now, so the diffs a real run shows by default, its report and the .diff file never hold it
    nodes = [Node(tmp_path, "n1", files={"cassandra.yaml": YAML + "audit_api_key: OLDAPIKEY\n",
                                         "jvm-server.options": JVM + "-Dx.keyStorePassphrase=OLDPHRASE\n"},
                  targets={"cassandra.yaml": YAML + "audit_api_key: NEWAPIKEY\n",
                           "jvm-server.options": JVM + "-Dx.keyStorePassphrase=NEWPHRASE\n"})]
    data = [n.data() for n in nodes]
    text = "\n".join(cassandra_apply_config_changes(data, width=79, show_diff=True, diff_file="r/x.diff")
                     + [cassandra_apply_config_diff_text(data, "c")])
    assert "same diff on" in text
    for secret in ("OLDAPIKEY", "NEWAPIKEY", "OLDPHRASE", "NEWPHRASE"):
        assert secret not in text, text


# --- (rc6 screen polish) layout and conditional lines -------------------------------------------------------------

def test_an_xml_line_indented_otherwise_is_layout_not_two_same_lines(tmp_path):
    # (owner, rc6) "- <maxHistory>7</maxHistory>" over "+ <maxHistory>7</maxHistory>": the same text twice; logback
    # reads no spaces around a tag: (comments, layout), as a comment changed on the line
    stock = rendered("logback.xml")
    assert rows_of(tmp_path, "logback.xml", stock.replace("    <maxHistory>", "      <maxHistory>"), stock) == [
        ("(comments, layout)", "", "", [])]
    live = stock.replace("<maxHistory>7</maxHistory>", "<maxHistory>7</maxHistory> <!-- a week -->", 1)
    assert rows_of(tmp_path, "logback.xml", live, stock) == [("(comments, layout)", "", "", [])]
    # a value changed with it: said by its variable, the other line's indentation layout
    live = stock.replace("    <maxHistory>", "      <maxHistory>").replace("<maxFileSize>50MB", "<maxFileSize>9MB", 1)
    rows = rows_of(tmp_path, "logback.xml", live, stock)
    assert [r[:3] for r in rows] == [("cassandra_log_system_max_file_size", "9MB", "50MB"),
                                     ("(comments, layout)", "", "")], rows
    # text of an element over lines: its spaces are its text (said as they are); a JVM options line indented is one
    # bin/cassandra leaves out (test_an_indentation_only_change_is_seen)
    live = "<configuration>\n  <pattern>\n    %msg%n\n  </pattern>\n</configuration>\n"
    rows = rows_of(tmp_path, "logback.xml", live, live.replace("    %msg", "  %msg"))
    assert rows[0][0] == "(no variable)" and rows[0][3] == ["-     %msg%n", "+   %msg%n"], rows


def test_the_audit_file_s_compression_is_said_by_its_variable(tmp_path):
    # (owner, rc6) <fileNamePattern> of the AUDIT appender, ".zip" written when cassandra_log_audit_compress is true
    on = rendered("logback.xml", cassandra_log_audit_file=True)
    off = rendered("logback.xml", cassandra_log_audit_file=True, cassandra_log_audit_compress=False)
    assert [r[:3] for r in rows_of(tmp_path, "logback.xml", on, off)] == [
        ("cassandra_log_audit_compress", "true", "false")]
    # with its dir changed too: a row per value, the lines under the last (before rc6: "(no variable)"); the dir's
    # row once, with the <file> line that says it
    moved = rendered("logback.xml", cassandra_log_audit_file=True, cassandra_log_audit_compress=False,
                     cassandra_log_audit_dir="/data/audit")
    assert rows_of(tmp_path, "logback.xml", on, moved) == [
        ("cassandra_log_audit_dir", "${cassandra.logdir}/audit", "/data/audit",
         ["- <file>${cassandra.logdir}/audit/audit.log</file>", "+ <file>/data/audit/audit.log</file>"]),
        ("cassandra_log_audit_compress", "true", "false",
         ["- <fileNamePattern>${cassandra.logdir}/audit/audit.log.%d{yyyy-MM-dd}.%i.zip</fileNamePattern>",
          "+ <fileNamePattern>/data/audit/audit.log.%d{yyyy-MM-dd}.%i</fileNamePattern>"])]
    # the dir alone changed: one row, its two lines under it (before: a row per line, the same values twice)
    dir_only = rendered("logback.xml", cassandra_log_audit_file=True, cassandra_log_audit_dir="/data/audit")
    assert rows_of(tmp_path, "logback.xml", on, dir_only) == [
        ("cassandra_log_audit_dir", "${cassandra.logdir}/audit", "/data/audit",
         ["- <file>${cassandra.logdir}/audit/audit.log</file>", "+ <file>/data/audit/audit.log</file>",
          "- <fileNamePattern>${cassandra.logdir}/audit/audit.log.%d{yyyy-MM-dd}.%i.zip</fileNamePattern>",
          "+ <fileNamePattern>/data/audit/audit.log.%d{yyyy-MM-dd}.%i.zip</fileNamePattern>"])]


def test_a_variable_written_twice_in_a_line_is_said_once():
    # (audit, rc6) the same variable in two places of one line: its row, its value once; two values for it in the
    # line (not the template's writing): the line as it is
    from ansible_collections.community.cassandra.plugins.filter.cassandra_apply_config_changes import _pair_row
    from ansible_collections.community.cassandra.plugins.plugin_utils.cassandra_changes import Written
    w = Written("<x>{{ cassandra_x_dir }}/a:{{ cassandra_x_dir }}/b</x>", ["cassandra_x_dir"], None, None)

    def side(text):
        return (text, text, text)

    assert _pair_row(w, side("<x>/d1/a:/d1/b</x>"), side("<x>/d2/a:/d2/b</x>")) == [
        ("cassandra_x_dir", "/d1", "/d2", [("-", "<x>/d1/a:/d1/b</x>"), ("+", "<x>/d2/a:/d2/b</x>")])]
    assert _pair_row(w, side("<x>/d1/a:/d1/b</x>"), side("<x>/d2/a:/d3/b</x>"))[0][0] == "(no variable)"


def test_an_audit_appender_indented_otherwise_says_its_compression_by_its_variable(tmp_path):
    # (owner's case, rc6) the node's AUDIT appender 2 spaces further in than the role's, compression on, 50MB; the
    # inventory: compression off, 500MB. Before: the whole appender "(no variable)", its lines twice
    audit = dict(cassandra_log_audit_file=True, cassandra_log_audit_dir="/var/log/cassandra/audit")
    now = rendered("logback.xml", cassandra_log_audit_max_file_size="50MB", **audit).split("\n")
    target = rendered("logback.xml", cassandra_log_audit_compress=False, cassandra_log_audit_max_file_size="500MB",
                      **audit)
    start = next(i for i, line in enumerate(now) if '<appender name="AUDIT"' in line)
    end = next(i for i in range(start, len(now)) if "</appender>" in now[i])
    live = "\n".join("  " + line if start < i < end else line for i, line in enumerate(now))
    assert rows_of(tmp_path, "logback.xml", live, target) == [
        ("cassandra_log_audit_compress", "true", "false",
         ["- <fileNamePattern>/var/log/cassandra/audit/audit.log.%d{yyyy-MM-dd}.%i.zip</fileNamePattern>",
          "+ <fileNamePattern>/var/log/cassandra/audit/audit.log.%d{yyyy-MM-dd}.%i</fileNamePattern>"]),
        ("cassandra_log_audit_max_file_size", "50MB", "500MB",
         ["- <maxFileSize>50MB</maxFileSize>", "+ <maxFileSize>500MB</maxFileSize>"]),
        ("(comments, layout)", "", "", [])]


def test_one_line_indented_otherwise_beside_a_change_adds_the_layout_row(tmp_path):
    # (audit, rc6) the run of changed lines with the indentation alone left out: said, as (comments, layout)
    stock = rendered("logback.xml")
    lines = stock.split("\n")
    at = next(i for i, line in enumerate(lines) if "<maxHistory>" in line)
    lines[at] = "  " + lines[at]
    live = "\n".join(lines).replace("<maxFileSize>50MB", "<maxFileSize>9MB", 1)
    rows = rows_of(tmp_path, "logback.xml", live, stock)
    assert [r[:3] for r in rows] == [("cassandra_log_system_max_file_size", "9MB", "50MB"),
                                     ("(comments, layout)", "", "")], rows

from __future__ import (absolute_import, division, print_function)
__metaclass__ = type

# The change format of every screen (owner, 2026-11-26): the change table, the groups of nodes in columns by
# DC/rack, a long value whole under its row, the diffs per group of nodes with the same one. Invented nodes only.

import re

from ansible_collections.community.cassandra.plugins.plugin_utils import cassandra_changes as changes


def test_groups_each_set_once_all_and_fixed_columns_by_place():
    everyone = ["n%d" % i for i in range(1, 25)]
    places = dict((n, "dc1/rack%d" % (1 if i < 9 else 2 if i < 17 else 3)) for i, n in enumerate(everyone))
    groups = changes.Groups(everyone, places)
    assert groups.label(everyone[17:]) == "group 1" and groups.label(list(reversed(everyone[:17]))) == "group 2"
    assert groups.label(everyone[17:]) == "group 1"  # (the same set: the same group, said once)
    assert groups.label(everyone) == "all" and groups.counted(everyone[:2]) == "group 3 (2)"
    assert groups.lines() == [
        "group 1  (7)   dc1/rack3   n18  n19  n20  n21",
        "                           n22  n23  n24",
        "group 2 (17)   dc1/rack1   n1   n2   n3   n4",
        "                           n5   n6   n7   n8",
        "                           n9",
        "               dc1/rack2   n10  n11  n12  n13",
        "                           n14  n15  n16  n17",
        "group 3  (2)   dc1/rack1   n1   n2"]
    # no place known: no place column; long names: fewer a line, within the width
    long = ["cassandra-node-%02d.dc1.example.net" % i for i in range(1, 6)]
    groups = changes.Groups(long + ["x"])
    groups.label(long)
    assert groups.lines(width=79) == ["group 1 (5)   cassandra-node-01.dc1.example.net"] + [
        "              cassandra-node-%02d.dc1.example.net" % i for i in range(2, 6)]
    assert changes.Groups(["a"]).lines() == []
    # a large cluster: a whole DC or rack by its name, its nodes counted
    everyone = ["n%02d" % i for i in range(1, changes.WHOLE_FROM + 1)]
    places = dict((n, "dc%d/r%d" % (1 if i < 20 else 2, i // 10)) for i, n in enumerate(everyone))
    groups = changes.Groups(everyone, places)
    groups.label(everyone[:20] + everyone[20:23])
    assert groups.lines() == ["group 1 (23)   dc1      all 20 nodes", "               dc2/r2   n21  n22  n23"]


def test_a_value_inline_when_it_fits_else_whole_under_its_row():
    # (owner, rc4) no name for a value, ever: a value that fits in its column inline (the room the other columns
    # leave it), a longer one or one over lines whole under its row by its column's name, its tag kept in the column
    pattern = "%-5level [%thread] %date{ISO8601} %F:%L - %msg%n"
    rows = [changes.Row("cassandra_log_pattern", [pattern, pattern + " zz (default)"], "group 1"),
            changes.Row("cassandra_tuned_profiles", ["virtual-guest cassandra-disks", "cassandra-disks"], "group 2"),
            changes.Row("cassandra_jvm_extra_options", ["a\nb", "a"], "group 2")]
    lines = changes.table(("now", "inventory", "nodes"), rows, width=79)
    assert lines == [
        "variable / line in the file  now      inventory          nodes",
        " ",
        "cassandra_log_pattern        (below)  (below) (default)  group 1",
        "  now (group 1): %-5level [%thread] %date{ISO8601} %F:%L - %msg%n",  # (its row named: its group)
        "  inventory (group 1): %-5level [%thread] %date{ISO8601} %F:%L - %msg%n zz",
        " ",
        "cassandra_tuned_profiles     (below)  cassandra-disks    group 2",
        "  now (group 2): virtual-guest cassandra-disks",  # (29 + 17 columns: more than the 39 left)
        " ",
        "cassandra_jvm_extra_options  (below)  a                  group 2",
        "  now (group 2): a",
        "                 b"], lines
    # (a value inline when the other column leaves it the room: the shortest first)
    rows = [changes.Row("cassandra_tuned_profiles", ["virtual-guest cassandra-disk", "x" * 50 + " y"], "group 1")]
    assert changes.table(("now", "inventory", "nodes"), rows)[2:4] == [
        "cassandra_tuned_profiles     virtual-guest cassandra-disk  (below)    group 1",
        "  inventory (group 1): " + "x" * 50 + " y"]
    # (a 31-character value with the room for it: inline, hostile S14)
    lines = changes.table(("inventory", "nodes"), [changes.Row("cassandra_tuned_profiles",
                                                               ["virtual-guest cassandra-disks-1"], "group 1")])
    assert lines[2].split() == ["cassandra_tuned_profiles", "virtual-guest", "cassandra-disks-1", "group", "1"]
    # a long value wrapped at the width, under its value; a word longer than a line whole, past it (audit C1)
    long = "<fileNamePattern>" + "x" * 90 + "</fileNamePattern> -XX:+Use-G1 " + "word " * 12
    lines = changes.table(("inventory", "nodes"), [changes.Row("cassandra_x", [long], "all")], width=60)
    assert lines[3:] == ["  inventory (all): <fileNamePattern>" + "x" * 90 + "</fileNamePattern>",
                         "                   -XX:+Use-G1 word word word word word word",
                         "                   word word word word word word"], lines
    assert not changes.table(("now", "inventory", "nodes"), [])


def test_a_short_value_with_a_long_tag_stays_in_its_column():
    # (audit rc4 A4) "4 (default on 12 of them)": (below) would take more room than the value, under its row a 4
    rows = [changes.Row("cassandra_concurrent_reads", ["4 (default on 12 of them)", "8"], "")]
    assert changes.table(("group 1", "group 2", ""), rows)[2].split() == [
        "cassandra_concurrent_reads", "4", "(default", "on", "12", "of", "them)", "8"]


def test_a_head_wider_than_8_and_a_second_mark_keep_the_width():
    # (audit rc4 r2 C3) a column's head wider than its values: weighed as it is, the line within the width
    rows = [changes.Row("cassandra_x", ["v" * 20, "w" * 20], "all")]
    lines = changes.table(("group 1 (12)", "group 2 (300)", "nodes"), rows, width=79)
    assert all(len(line) <= 79 for line in lines), lines
    # (C1) "x - - tail": no next line starts with a lone mark
    lines = changes.table(("inventory", "nodes"), [changes.Row("cassandra_x", ["z" * 55 + " - - tail more words"], "all")])
    assert not [line for line in lines[3:] if re.match(r"^\s+[-+] ", line)], lines


def test_a_large_table_is_quick():
    # (audit rc4 A3) the room of each column: each text weighed once, not once a row
    import time
    rows = [changes.Row("cassandra_x%d" % i, ["%d-%s" % (i, "v" * (i % 60)), "%d-%s" % (i, "w" * (i % 45))],
                        "group %d" % (i % 9)) for i in range(2000)]  # (every value its own)
    start = time.time()
    changes.table(("now", "inventory", "nodes"), rows)
    assert time.time() - start < 2


def test_a_wrapped_line_never_starts_as_a_line_of_the_file():
    # (audit rc4 A2) a log pattern's " - " at a line's end: kept with the word before it, never "- %msg%n" on a
    # next line (read as a node's line); the ops callback colours the next lines as the line they continue
    from ansible_collections.community.cassandra.plugins.callback.ops import Changes
    for n in range(40, 80):
        inventory = "<pattern>" + "y" * n + " - %msg%n</pattern>"
        rows = [changes.Row("logback.xml", []), changes.Row("cassandra_log_pattern", ["a", "b" * 30], "group 1", [
            ("-", "<pattern>a</pattern>"), ("+", inventory)]), changes.Row("cassandra_x", ["a", "z" * n + " - tail"], "all")]
        lines = changes.table(("now", "inventory", "nodes"), rows)
        under = [line for line in lines[4:] if not line.startswith("  cassandra_") and line.strip()]
        assert not [line for line in under if re.match(r"^\s+- ", line) and "<pattern>a" not in line], lines
        colours = Changes()
        parts = [colours.parts(line) for line in lines]
        for line, part in zip(lines, parts):
            if line.startswith("      "):  # (a next line: the colour of the one it continues)
                assert part == [(line, "COLOR_DIFF_ADD")], (line, part)


def test_the_table_head_rows_sections_and_lines_of_the_file():
    rows = [changes.Row("logback.xml", []),
            changes.Row("cassandra_log_jmx_configurator", ["true", "false"], "group 1", [("-", "<jmxConfigurator />")]),
            changes.Row("cassandra_log_pattern", ["%d{ISO8601} %msg%n here and there %thread", "%msg%n"], "group 2",
                        [("-", "<pattern>%d{ISO8601} %msg%n here and there %thread</pattern>"),
                         ("+", "<pattern>%msg%n</pattern>")]),
            changes.Row("cassandra_a_rather_long_variable_name_here", ["1", "2"], "all")]
    lines = changes.table(("now", "inventory", "nodes"), rows, width=79)
    # (a long value the line of the file under it carries: said there only; a name longer than its column: its
    # values on the next line, in their columns)
    assert lines == [
        "variable / line in the file           now      inventory  nodes",
        " ",
        "logback.xml",
        "  cassandra_log_jmx_configurator      true     false      group 1",
        "    - <jmxConfigurator />",
        " ",  # (air between variables with lines below them)
        "  cassandra_log_pattern               (below)  %msg%n     group 2",
        "    - <pattern>%d{ISO8601} %msg%n here and there %thread</pattern>",
        "    + <pattern>%msg%n</pattern>",
        " ",
        "  cassandra_a_rather_long_variable_name_here",
        "                                      1        2          all"]
    # (owner, 2026-11-26) a line of the file longer than the width: never cut, wrapped under its text
    rows[1].lines = [("-", "<x a=1>" + " y" * 40 + "</x>"), ("", "<logger name=\"a.b\" additivity=\"false\"" + " z" * 20)]
    lines = changes.table(("now", "inventory", "nodes"), rows[:2], width=60)
    assert lines[3:] == ["  cassandra_log_jmx_configurator  true  false      group 1",
                         "    - <x a=1> y y y y y y y y y y y y y y y y y y y y y y y",
                         "      y y y y y y y y y y y y y y y y y</x>",
                         '    <logger name="a.b" additivity="false" z z z z z z z z z',
                         "      z z z z z z z z z z z"], lines
    assert all(len(line) <= 60 for line in lines)


def test_same_diffs_and_a_diff_never_cut():
    body = ["@@ -1 +1 @@", "-a" * 60, "+b"]
    assert changes.same_diffs([("n1", body), ("n2", ["@@ -2 +2 @@"]), ("n3", body)]) == [
        (["n1", "n3"], body), (["n2"], ["@@ -2 +2 @@"])]
    lines = changes.diff_lines("group 1 (2)", "logback.xml", body)
    assert lines == ["same diff on group 1 (2)", "--- logback.xml (now)", "+++ logback.xml (inventory)"] + body
    assert changes.diff_lines("all (3)", "x", body + ["+c"] * 5, most=3, more="r/x.diff")[-1] == \
        "(5 more lines: r/x.diff)"


def test_the_variable_a_line_of_the_file_comes_from():
    # its value where the template puts one, a line a true variable writes, a YAML key by its path
    # (in its XML appender: the same line in another one writes another variable; none known: no guess)
    assert changes.attribute("logback.xml", "<pattern>%msg%n</pattern>", "SYSTEMLOG").variables == ["cassandra_log_pattern"]
    assert changes.attribute("logback.xml", "<maxHistory>7</maxHistory>", "DEBUGLOG").variables == [
        "cassandra_log_debug_max_history"]
    assert changes.attribute("logback.xml", "<maxHistory>7</maxHistory>", "") is None
    assert changes.variable_of("logback.xml", "<jmxConfigurator />") == (
        "cassandra_log_jmx_configurator", ("cassandra_log_jmx_configurator", False), None)
    assert changes.variable_of("cassandra.yaml", "concurrent_reads: 48", "concurrent_reads")[0] == \
        "cassandra_concurrent_reads"
    assert changes.variable_of("cassandra.yaml", "enabled: true", "client_encryption_options.enabled")[0] == \
        "cassandra_client_encryption_enabled"
    # the value's variable, not the one of a condition around it ("{{ '' if x else '#' }}-Xmx{{ heap }}")
    assert changes.variable_of("jvm-server.options", "-Xmx8G") == ("cassandra_heap_size", None, "8G")
    assert changes.variable_of("cassandra.yaml", "zorglub_option: 1", "zorglub_option") == (None, None, None)
    # and the other way: the line of the file a variable writes
    assert changes.line_of("cassandra_log_jmx_configurator") == ("logback.xml", "<jmxConfigurator />")
    # (as the template writes it: the variable where its value goes, the rest of its Jinja left out)
    assert changes.line_of("cassandra_log_pattern") == ("logback.xml", "<pattern>{{ cassandra_log_pattern }}</pattern>")
    assert changes.line_of("cassandra_concurrent_reads") == ("cassandra.yaml",
                                                             "concurrent_reads: {{ cassandra_concurrent_reads }}")
    assert changes.line_of("cassandra_version") == (None, None)

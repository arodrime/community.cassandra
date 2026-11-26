from __future__ import (absolute_import, division, print_function)
__metaclass__ = type

# The change format of every screen (owner, 2026-11-26): the change table, the groups of nodes in columns by
# DC/rack, the long values by name, the diffs per group of nodes with the same one. Invented nodes only.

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


def test_a_long_value_by_its_name_whole_below_the_tag_kept():
    named = changes.Named()
    pattern = "%-5level [%thread] %date{ISO8601} %F:%L - %msg%n"
    assert changes.cell("cassandra_log_pattern", pattern, named) == "log_pattern_1"
    assert changes.cell("cassandra_log_pattern", pattern + " zz (default)", named) == "log_pattern_2 (default)"
    assert changes.cell("cassandra_log_pattern", pattern, named) == "log_pattern_1"  # (the same value: its name)
    assert changes.cell("cassandra_concurrent_reads", "32 (default)", named) == "32 (default)"
    assert changes.cell("x", "a\nb", named) == "x_1"  # (over lines: by its name)
    assert named.lines(40) == ["log_pattern_1", "    %-5level [%thread]", "    %date{ISO8601} %F:%L - %msg%n", " ",
                               "log_pattern_2", "    %-5level [%thread]", "    %date{ISO8601} %F:%L - %msg%n zz",
                               " ", "x_1", "    a", "    b"]
    # (a name of 20 characters at most: the last words)
    assert changes.short_name("/etc/udev/rules.d/64-cassandra-data-disk.rules") == "data_disk_rules"


def test_the_table_head_rows_sections_and_lines_of_the_file():
    named = changes.Named()
    rows = [changes.Row("logback.xml", []),
            changes.Row("cassandra_log_jmx_configurator", ["true", "false"], "group 1", [("-", "<jmxConfigurator />")]),
            changes.Row("cassandra_log_pattern", ["%d{ISO8601} %msg%n here and there", "%msg%n"], "group 2",
                        [("-", "<pattern>%d{ISO8601} %msg%n here and there</pattern>"), ("+", "<pattern>%msg%n</pattern>")]),
            changes.Row("cassandra_a_rather_long_variable_name_here", ["1", "2"], "all")]
    lines = changes.table(("now", "inventory", "nodes"), rows, named, width=79)
    # (a name longer than its column: its values on the next line, in their columns)
    assert lines == [
        "variable / line in the file           now            inventory  nodes",
        " ",
        "logback.xml",
        "  cassandra_log_jmx_configurator      true           false      group 1",
        "    - <jmxConfigurator />",
        " ",  # (air between variables with lines of the file)
        "  cassandra_log_pattern               log_pattern_1  %msg%n     group 2",
        "    - <pattern>%d{ISO8601} %msg%n here and there</pattern>",
        "    + <pattern>%msg%n</pattern>",
        " ",
        "  cassandra_a_rather_long_variable_name_here",
        "                                      1              2          all"]
    # (owner, 2026-11-26) a line of the file longer than the width: never cut, by its name, whole below
    long = "<x>" + "y" * 100 + "</x>"
    rows[1].lines = [("-", long)]
    named = changes.Named()
    lines = changes.table(("now", "inventory", "nodes"), rows, named, width=79)
    assert all(len(line) <= 79 for line in lines) and lines[4] == "    - configurator_line_1"
    assert ("configurator_line_1", long) in named.values
    assert changes.table(("now", "inventory", "nodes"), [], named) == []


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


def test_a_long_value_s_words_are_never_broken():
    # (audit C1) a token longer than the line: whole, past the width
    named = changes.Named()
    named.name("cassandra_log_pattern", "<fileNamePattern>" + "x" * 90 + "</fileNamePattern> -XX:+Use-G1")
    assert named.lines(40)[1:] == ["    <fileNamePattern>" + "x" * 90 + "</fileNamePattern>", "    -XX:+Use-G1"]

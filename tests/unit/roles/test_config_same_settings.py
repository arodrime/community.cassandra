from __future__ import (absolute_import, division, print_function)
__metaclass__ = type

# cassandra_config does not write a running node's file with its template when
# its settings are the same as the role's (a config written by hand: no header,
# other comments or layout): it takes the role's text in place, no restart
# (header.yml), and writes remote JMX users the way the node has them.

import base64
import json
import os
import subprocess
import sys
import warnings

import pytest
import yaml

from ansible.plugins.loader import init_plugin_loader

with warnings.catch_warnings():  # already done under ansible-test
    warnings.simplefilter("ignore")
    init_plugin_loader()  # the collection's filters, under plain pytest too

from ansible_collections.community.cassandra.plugins.filter.cassandra_settings import cassandra_same_settings  # noqa: E402 pylint: disable=wrong-import-position
from ansible_collections.community.cassandra.tests.unit.roles.config_reader import (  # noqa: E402 pylint: disable=wrong-import-position
    SCRIPT, compare as compare_files, identity_changes, preview)
from ansible_collections.community.cassandra.tests.unit.task_files import find_task, load_tasks  # noqa: E402 pylint: disable=wrong-import-position
from ansible_collections.community.cassandra.tests.unit.helpers import render_as_given, trust_as_template

TASKS = os.path.join(os.path.dirname(__file__), "..", "..", "..", "roles", "cassandra_config", "tasks")
HEADER = "# Managed by Ansible (community.cassandra.cassandra_config): change the role variables, not this file.\n"


def task(name, tasks_file="main.yml"):
    return find_task(load_tasks(os.path.join(TASKS, tasks_file)), name)


def render(template, **variables):
    return render_as_given(template, variables)


def compare(tmp_path, name, live, new, storage_dir=""):
    """0: the same text (the preview's exit code), 1: differ, 2: the same settings (kept on a running node)."""
    rc = 1 if preview(tmp_path, name, live, new) else 0
    return 2 if rc == 1 and cassandra_same_settings(live, new, name, storage_dir) else rc


@pytest.mark.parametrize("name, live, new, rc", [
    ("jvm-server.options", "-Xss256k\n", "-Xss256k\n", 0),
    # only the role's header line is missing (written by hand)
    ("jvm-server.options", "# stock comment\n-Xss256k\n", HEADER + "# stock comment\n-Xss256k\n", 2),
    ("cassandra-env.sh", "MAX_HEAP_SIZE=8G\n", HEADER + "# a comment\n\nMAX_HEAP_SIZE=8G\n", 2),
    ("cassandra-env.sh", "MAX_HEAP_SIZE=8G\n", HEADER + "MAX_HEAP_SIZE=4G\n", 1),
    # a switched-off line is a setting too
    ("cassandra-env.sh", "#JVM_OPTS=-Da\n", "JVM_OPTS=-Da\n", 1),
    # indentation is not a shell setting (the rmi line was " JVM_OPTS=..." before)
    ("cassandra-env.sh", ' JVM_OPTS="$JVM_OPTS -Dx=1"\n', HEADER + 'JVM_OPTS="$JVM_OPTS -Dx=1"\n', 2),
    ("jvm-server.options", " -Xss256k\n", HEADER + "-Xss256k\n", 1),  # bin/cassandra reads lines starting with '-'
    # shell words: a trailing comment, quotes that change nothing
    ("cassandra-env.sh", "MAX_HEAP_SIZE=512M   # small nodes\nJMX_PORT=7199  # default\n",
     HEADER + 'MAX_HEAP_SIZE="512M"\nJMX_PORT="7199"\n', 2),
    ("cassandra-env.sh", "MAX_HEAP_SIZE=512M\n", HEADER + 'MAX_HEAP_SIZE="1G"\n', 1),
    # an expansion: quotes count ('$X' is not "$X")
    ("cassandra-env.sh", "A='$B'\n", HEADER + 'A="$B"\n', 1),
    # JVM options: the lines bin/cassandra passes, in their order (the JVM and cassandra-env.sh read them so:
    # an -XX list flag set twice adds up, unlock options must come first, an agent twice loads twice)
    ("jvm-server.options", "-Xss256k\n# x\n  -Dy=1\n-Dx=1\n", HEADER + "-Xss256k\n-Dx=1\n", 2),
    ("jvm-server.options", "-Xss256k\n-Dx=1\n-Xmx1G\n", HEADER + "-Xss256k\n-Xmx1G\n-Dx=1\n", 2),  # a property anywhere
    ("jvm-server.options", "-Xss256k\n-Xmx1G\n", HEADER + "-Xmx1G\n-Xss256k\n", 2),  # other options: any order
    ("jvm-server.options", "-Xss256k\n-XX:+AlwaysPreTouch\n-Xmx1G\n", HEADER + "-Xss256k\n-Xmx1G\n-XX:+AlwaysPreTouch\n", 2),
    ("jvm-server.options", "-Dx=1\n-Dy=2\n-Dx=3\n", HEADER + "-Dy=2\n-Dx=3\n", 2),  # a name twice: the last one
    ("jvm-server.options", "-Dx=1\n-Dx=3\n", HEADER + "-Dx=3\n-Dx=1\n", 1),
    ("jvm-server.options", "-Xss512k\n", HEADER + "-Xss256k\n-Xmx1G\n-Xss512k\n", 1),
    ("jvm-server.options", "-Xss512k\n-Xmx1G\n", HEADER + "-Xss256k\n-Xmx1G\n-Xss512k\n", 2),
    # but cassandra-env.sh looks for +UseG1GC in all of them
    ("jvm-server.options", "-XX:+UseG1GC\n-XX:-UseG1GC\n", HEADER + "-XX:-UseG1GC\n", 1),
    # one setting under two spellings: the last one counts
    ("jvm-server.options", "-XX:MaxHeapSize=8G\n-Xmx4G\n", HEADER + "-Xmx4G\n-XX:MaxHeapSize=8G\n", 1),
    # options without a name keep their order; an option starting with -- takes the next word
    ("jvm-server.options", "-Xloggc:/a\n-Xloggc:/b\n", HEADER + "-Xloggc:/b\n-Xloggc:/a\n", 1),
    ("jvm-server.options", "--add-exports A\n--add-opens B\n", HEADER + "--add-exports B\n--add-opens A\n", 1),
    # (2026-11-18) the --add-* ones (--add-opens, --add-exports, --add-reads, --add-modules, --enable-native-access)
    # in any order; the others in theirs (-ea/-da, -Xlog, agents, --illegal-access, -Xshare, -Xint, -Xbootclasspath)
    ("jvm11-server.options", "-ea\n-Xlog:gc+heap+coops=info\n--add-exports a/b=ALL-UNNAMED\n--add-opens c/d=ALL-UNNAMED\n",
     HEADER + "--add-exports a/b=ALL-UNNAMED\n--add-opens c/d=ALL-UNNAMED\n-ea\n-Xlog:gc+heap+coops=info\n", 2),
    ("jvm11-server.options", "--add-opens c/d=ALL-UNNAMED\n--add-opens e/f=ALL-UNNAMED\n",
     HEADER + "--add-opens e/f=ALL-UNNAMED\n--add-opens c/d=ALL-UNNAMED\n", 2),
    ("jvm11-server.options", "-ea\n-da:x\n", HEADER + "-da:x\n-ea\n", 1),
    ("jvm11-server.options", "-esa\n-dsa\n", HEADER + "-dsa\n-esa\n", 1),
    ("jvm11-server.options", "-Xlog:gc=info\n-Xlog:gc=debug\n", HEADER + "-Xlog:gc=debug\n-Xlog:gc=info\n", 1),
    ("jvm11-server.options", "-javaagent:/a.jar\n-agentpath:/b.so\n", HEADER + "-agentpath:/b.so\n-javaagent:/a.jar\n", 1),
    ("jvm11-server.options", "--add-opens c/d=ALL-UNNAMED\n--add-opens e/f=ALL-UNNAMED\n",
     HEADER + "--add-opens e/f=ALL-UNNAMED\n", 1),
    ("jvm11-server.options", "--add-opens=c/d=ALL-UNNAMED\n--add-modules=jdk.zorglub\n--enable-native-access=ALL-UNNAMED\n",
     HEADER + "--enable-native-access=ALL-UNNAMED\n--add-modules=jdk.zorglub\n--add-opens=c/d=ALL-UNNAMED\n", 2),
    ("jvm11-server.options", "--illegal-access=deny\n--illegal-access=permit\n",
     HEADER + "--illegal-access=permit\n--illegal-access=deny\n", 1),
    ("jvm11-server.options", "-Xshare:off\n-Xshare:on\n", HEADER + "-Xshare:on\n-Xshare:off\n", 1),
    ("jvm11-server.options", "-Xint\n-Xmixed\n", HEADER + "-Xmixed\n-Xint\n", 1),
    ("jvm11-server.options", "-Xbootclasspath/a:/opt/x.jar\n-Xbootclasspath/a:/opt/y.jar\n",
     HEADER + "-Xbootclasspath/a:/opt/y.jar\n-Xbootclasspath/a:/opt/x.jar\n", 1),
    ("jvm11-server.options", "-Xlog:disable\n-verbose:gc\n", HEADER + "-verbose:gc\n-Xlog:disable\n", 1),
    ("jvm11-server.options", "-ea\n-Xshare:off\n", HEADER + "-Xshare:off\n-ea\n", 1),
    ("jvm-server.options", "-Xss256k foo\n", HEADER + "-Xss256k\nfoo\n", 1),  # foo: not a line starting with '-'
    ("jvm-server.options", "-Xss256k   -Xmx1G\n", HEADER + "-Xmx1G\n-Xss256k\n", 2),  # each word is an option
    # these add up: given twice, both count
    ("jvm-server.options", "-XX:OnOutOfMemoryError=/a\n-XX:OnOutOfMemoryError=b\n", HEADER + "-XX:OnOutOfMemoryError=b\n", 1),
    ("jvm-server.options", "-javaagent:/a.jar\n-javaagent:/a.jar\n", HEADER + "-javaagent:/a.jar\n", 1),
    ("jvm-server.options", "-XX:StartFlightRecording=a\n-XX:StartFlightRecording=b\n", HEADER + "-XX:StartFlightRecording=b\n", 1),
    # an option the unlock one must come before
    ("jvm-server.options", "-XX:+UnlockDiagnosticVMOptions\n-XX:+LogVMOutput\n",
     HEADER + "-XX:+LogVMOutput\n-XX:+UnlockDiagnosticVMOptions\n", 1),
    ("jvm-server.options", "-XX:+UnlockDiagnosticVMOptions\n-Xss256k\n-XX:+LogVMOutput\n",
     HEADER + "-Xss256k\n-XX:+UnlockDiagnosticVMOptions\n-XX:+LogVMOutput\n", 2),
    # bash reads these otherwise than their words: # in a word, ~, a continued line
    ("cassandra-env.sh", "LOCAL_JMX=yes#x\n", HEADER + "LOCAL_JMX=yes\n", 1),
    ("cassandra-env.sh", "X=~/d\n", HEADER + "X='~/d'\n", 1),
    ("cassandra-env.sh", "FOO=\\\n  bar\n", HEADER + "FOO=\\\nbar\n", 1),
    ("cassandra-env.sh", '  JVM_OPTS="$JVM_OPTS -Dx=1"  # c\n', HEADER + 'JVM_OPTS="$JVM_OPTS -Dx=1"  # c\n', 2),
    ("cassandra-env.sh", "  export X='a'  # c\n", HEADER + 'export X=a\n', 2),
    ("cassandra-env.sh", "export X=a\n", HEADER + 'X=a\n', 1),
    # a quote or heredoc going on to the next lines: their comments, blank lines and spaces count
    ("cassandra-env.sh", 'X="a\n# b\n"\n', HEADER + 'X="a\n"\n', 1),
    ("cassandra-env.sh", 'X="a\n\nb"\n', HEADER + 'X="a\nb"\n', 1),
    ("cassandra-env.sh", 'X="$a\n  b   c\n$d"\n', HEADER + 'X="$a\nb c\n$d"\n', 1),
    ("cassandra-env.sh", "cat >f <<EOF\na   b\n# c\nEOF\n", HEADER + "cat >f <<EOF\na b\nEOF\n", 1),
    # quotes that protect ; | & < > ( ): not the same command
    ("cassandra-env.sh", 'X="a|b"\n', HEADER + "X=a|b\n", 1),
    ("cassandra-env.sh", "a=1;b=2\n", HEADER + '"a=1;b=2"\n', 1),
    # CRLF: bash reads X=8G\r
    ("cassandra-env.sh", "X=8G\r\n", HEADER + "X=8G\n", 1),
    # a # in a word opens nothing for shlex, a string for bash
    ("cassandra-env.sh", 'X=a#"b\n#"\n', HEADER + 'X=a#"b\n# foo"\n', 1),
    # the JVM gets -Xmx8G\r; grep splits on \n only
    ("jvm-server.options", "-Xmx8G\r\n", HEADER + "-Xmx8G\n", 1),
    ("jvm-server.options", "-Da=1\x0b-Db=2\n", HEADER + "-Da=1\n-Db=2\n", 1),
    # key=value files: order, spacing and comments don't count
    ("cassandra-rackdc.properties", "rack=r1\ndc = dc1\n", HEADER + "# the DC\ndc=dc1\nrack=r1\n# prefer_local=true\n", 2),
    ("cassandra-rackdc.properties", "dc=dc1\nrack=r1\n", "dc=dc1\nrack=r2\n", 1),
    ("cassandra.yaml", "cluster_name: 'A'\nnum_tokens: 16\n", HEADER + "# tokens\nnum_tokens: 16\ncluster_name: 'A'\n", 2),
    ("cassandra.yaml", "cluster_name: 'A'\n", "cluster_name: 'B'\n", 1),
    # 1, 1.0 and true are not the same setting
    ("cassandra.yaml", "x: 1\n", HEADER + "x: true\n", 1),
    # Cassandra reads a quoted number as the number, a key with no value as not set
    ("cassandra.yaml", 'concurrent_reads: "32"\nx:\n', HEADER + "concurrent_reads: 32\n", 2),
    ("cassandra.yaml", "x: TRUE\n", HEADER + "x: true\n", 2),
    ("cassandra.yaml", "x: yes\n", HEADER + "x: true\n", 2),  # a boolean setting
    # yes is true for a boolean setting only (a parameter map keeps the text, which parseBoolean reads false)
    ("cassandra.yaml", "p:\n  parameters:\n    fail_on_missing_provider: yes\n",
     HEADER + "p:\n  parameters:\n    fail_on_missing_provider: true\n", 1),
    ("cassandra.yaml", "x: 'yes'\n", HEADER + "x: true\n", 1),
    # an inline comment
    ("cassandra-env.sh", 'JVM_OPTS="$JVM_OPTS -Dx=1" # why\n', HEADER + 'JVM_OPTS="$JVM_OPTS -Dx=1"\n', 2),
    # prefer_local=false: as not set
    ("cassandra-rackdc.properties", "dc=dc1\nrack=r1\nprefer_local=false\n", HEADER + "dc=dc1\nrack=r1\n", 2),
    # a comment line never goes on to the next one: dc=dc2 counts
    ("cassandra-rackdc.properties", "dc=dc1\n# note \\\ndc=dc2\n", HEADER + "dc=dc1\n", 1),
    ("cassandra-rackdc.properties", "dc=d\\\n   c1\n", HEADER + "dc=dc1\n", 2),
    ("logback.xml", "<configuration>\n</configuration>\n",
     "<!-- Managed by Ansible -->\n<!--\n a licence\n-->\n<configuration>\n</configuration>\n", 2),
    ("logback.xml", "<configuration/>\n", "<configuration>\n</configuration>\n", 2),
    # re-indented, attributes in another order, a level in another case
    ("logback.xml", '<configuration>\n<root level="info"><appender-ref ref="A"/></root>\n</configuration>\n',
     '<configuration>\n  <root level="INFO">\n    <appender-ref ref="A" />\n  </root>\n</configuration>\n', 2),
    ("logback.xml", '<configuration><root level="INFO"/></configuration>', '<configuration><root level="WARN"/></configuration>', 1),
    ("logback.xml", "<configuration>\n", "<configuration/>\n", 1),  # not XML: not the same
    # no live file: written
    ("jvm-server.options", None, HEADER, 1),
])
def test_preview_tells_same_settings(tmp_path, name, live, new, rc):
    assert compare(tmp_path, name, live, new) == rc


def b64(text):
    return base64.b64encode(text.encode()).decode()


def kept(files, storage_dir="", given_dir=""):
    """The files left as they are, from {name: (live, role's)}: the live ones that differ read on the node
    (None: not there, or not readable), the role's rendered on the controller."""
    templates = task("List the files to change and whether to ask first")["vars"]
    variables = dict(cassandra_config_preview={"results": [{"cassandra_config_file": name} for name in files]},
                     _cassandra_config_compared=dict((name, b64(live) if live is not None else None)
                                                     for name, (live, new) in files.items()),
                     _cassandra_config_new=dict((name, new) for name, (live, new) in files.items()),
                     cassandra_jvm={"storagedir": storage_dir}, cassandra_config_storage_dir=given_dir, _keep=[])
    return render(templates["_kept"], **variables)


def test_same_settings_kept_by_the_controller():
    assert kept({"cassandra.yaml": ("x: 1  # c\n", HEADER + "x: 1\n"), "logback.xml": ("<a/>", "<b/>"),
                 "jvm-server.options": (None, "-Xss256k\n")}) == ["cassandra.yaml"]


def test_dirs_left_to_the_storage_dir_are_kept():
    # a cassandra.yaml without the directories (a tarball's): they are under -Dcassandra.storagedir
    live = "cluster_name: A\n"
    new = ("cluster_name: A\ndata_file_directories:\n    - /var/lib/cassandra/data\ncommitlog_directory: /var/lib/cassandra/commitlog\n"
           "saved_caches_directory: /var/lib/cassandra/saved_caches\nhints_directory: /var/lib/cassandra/hints\n")
    assert kept({"cassandra.yaml": (live, new)}, "/var/lib/cassandra") == ["cassandra.yaml"]
    assert kept({"cassandra.yaml": (live, new)}, "/opt/cassandra/data") == []
    assert kept({"cassandra.yaml": (live, new)}) == []  # not running: unknown
    assert kept({"cassandra.yaml": (live, new)}, given_dir="/var/lib/cassandra") == ["cassandra.yaml"]  # imported


def test_compared_on_a_running_node_only():
    read = task("Diff them against the live files")["ansible.builtin.command"]["stdin"]
    assert "'compare': _cassandra_config_initialized | bool and not cassandra_config_normalize | bool" in read


def test_the_live_files_that_differ_are_read_to_compare(tmp_path):
    (tmp_path / "cassandra.yaml").write_text("x: 1  # c\n")
    (tmp_path / "logback.xml").write_text("<a/>")
    files = {"cassandra.yaml": HEADER + "x: 1\n", "logback.xml": "<a/>", "jvm-server.options": "-Xss256k\n"}
    answer = compare_files(tmp_path, files, compare_live=True)
    assert answer["live"] == {"cassandra.yaml": b64("x: 1  # c\n"), "jvm-server.options": None}  # not there: none
    assert compare_files(tmp_path, files)["live"] == {}  # a node not initialized, or cassandra_config_normalize


def test_preview_needs_no_pyyaml_on_the_node():
    # only to check the new cassandra.yaml, when it is there
    assert [line.strip() for line in SCRIPT.split("\n") if line.strip().startswith("import yaml")] == [
        "import yaml  # noqa: F401 pylint: disable=unused-import", "import yaml"]


TEMPLATES = os.path.join(TASKS, "..", "templates")
with open(os.path.join(TEMPLATES, "jmxremote.access.j2"), encoding="utf-8") as f:
    ACCESS = f.read()
with open(os.path.join(TEMPLATES, "jmxremote.password.j2"), encoding="utf-8") as f:
    PASSWORD = f.read()
JMX_SCRIPT = task("Compare the JMX files with the users", "access_plan.yml")["ansible.builtin.command"]["argv"][2]
# the role's header line, first in both JMX files (# comments: the JVM reads them as properties files)
JMX_HEADER = "# Managed by Ansible (community.cassandra.cassandra_config): change the role variables, not this file.\n"


@pytest.mark.parametrize("create_unregister, access", [
    (True, "ops readwrite \\\n    create javax.management.monitor.*,javax.management.timer.* \\\n    unregister\nmon readonly\n"),
    (False, "ops readwrite\nmon readonly\n"),
])
def test_jmx_access_rights(create_unregister, access):
    users = [{"name": "ops", "password": "s3cret", "access": "readwrite", "create_unregister": create_unregister},
             {"name": "mon", "password": "m0n", "access": "readonly"}]
    assert render(ACCESS, cassandra_jmx_users=users) == JMX_HEADER + access


def test_jmx_rights_only_and_rights_of_their_own():
    # an entry without a password (the JDK's stock controlRole): its rights, no password line; other rights as they are
    users = [{"name": "ops", "password": "s3cret", "access": "readwrite unregister"},
             {"name": "controlRole", "access": "readwrite"}, {"name": "monitorRole", "access": "readonly"}]
    assert render(ACCESS, cassandra_jmx_users=users) == JMX_HEADER + (
        "ops readwrite unregister\ncontrolRole readwrite \\\n    create javax.management.monitor.*,"
        "javax.management.timer.* \\\n    unregister\nmonitorRole readonly\n")
    assert render(PASSWORD, cassandra_jmx_users=users) == JMX_HEADER + "ops s3cret\n"


# (the end of each refusal of rights)
RIGHTS = (" (readonly, or readwrite with only create <classes> and unregister after it, on one line, e.g. readwrite"
          " unregister)")
BLANK = " (the JVM splits each line at blanks: the user could not log in)"


@pytest.mark.parametrize("users, bad", [
    ([{"name": "ops", "password": "s3cret"}, {"name": "mon", "access": "readonly"},
      {"name": "controlRole", "access": "readwrite create javax.management.monitor.*,javax.management.timer.* unregister"}], []),
    # rights the JVM refuses (it then opens no remote JMX): readonly with more, another word, a line break
    ([{"name": "a", "access": "readonly unregister"}, {"name": "b", "access": "ReadOnly"},
      {"name": "c", "access": "readwrite\nd readwrite"}, {"access": "readonly"}, {"name": "e", "access": "readwrite unregistr"},
      {"name": "f", "access": "readwrite x\rmon readwrite"}, {"name": "g", "access": "readwrite \\"},
      {"name": "h", "access": "readwrite create"}],
     ["a: rights the JVM refuses" + RIGHTS, "b: rights the JVM refuses" + RIGHTS, "c: rights the JVM refuses" + RIGHTS, "an item: no name, or"
      " one with a blank, = or :", "e: rights the JVM refuses" + RIGHTS, "f: rights the JVM refuses" + RIGHTS, "g: rights the JVM refuses" + RIGHTS,
      "h: rights the JVM refuses" + RIGHTS]),
    ([{"name": "a", "access": "readwrite unregister create a.*, b.C"}, {"name": "b", "access": "readwrite\tunregister"}], []),
    # the JVM splits each line of jmxremote.password at blanks (Java 11 and 17, seen on a rig): a blank in a name or
    # a password, or an empty password, and the user cannot log in; \ " ' $ # are read as they are
    ([{"name": "a", "password": "p w"}, {"name": "b", "password": "pw "}, {"name": "c", "password": ""},
      {"name": "d e", "password": "pw"}, {"name": "f", "password": "\\\"'$#=:!*"}, {"name": "g", "password": 1234},
      {"name": "h", "password": None}],
     ["a: a password empty or with a blank" + BLANK,
      "b: a password empty or with a blank" + BLANK,
      "c: a password empty or with a blank" + BLANK, "d e: no name, or one with a blank, = or :"]),
])
@pytest.mark.parametrize("java", [11, 17])
def test_jmx_users_the_jvm_refuses_are_refused(users, bad, java):
    check = task("Check the JMX users' rights and passwords", "access_plan.yml")
    assert render(check["vars"]["_bad"], cassandra_jmx_users=users, _cassandra_config_java_major=java) == bad


def test_jmx_users_on_java_8_only_rights_and_names():
    # Java 8 reads jmxremote.password another way (not seen on a rig): blanks not checked there
    check = task("Check the JMX users' rights and passwords", "access_plan.yml")
    users = [{"name": "a", "password": "p w"}, {"name": None}, {"name": "c", "access": "ReadOnly"},
             {"name": "d e", "password": "x"}, {"name": "f=g"}]
    assert render(check["vars"]["_bad"], cassandra_jmx_users=users, _cassandra_config_java_major=8) == [
        "an item: no name, or one with a blank, = or :", "c: rights the JVM refuses" + RIGHTS,
        "d e: no name, or one with a blank, = or :", "f=g: no name, or one with a blank, = or :"]


@pytest.mark.parametrize("access, refused", [
    ("readonly", False), ("readwrite", False), ("readwrite unregister", False), ("readwrite create a.*, b.C", False),
    ("readwrite\tunregister", False), ("readwrite unregister unregister", False),
    ("readwrite create javax.management.monitor.*,javax.management.timer.* unregister", False),
    ("readonly unregister", True), ("ReadOnly", True), ("readwrite unregistr", True), ("readwrite create", True),
    ("readwrite create a..b", True), ("readwrite create a\\.b", True), ("readwrite create a.,b", True),
    ("readwrite create a-b", True),
])
def test_jmx_rights_the_import_carries_are_the_ones_the_role_takes(access, refused):
    # (one rule, cassandra_import_jvm.JMX_RIGHTS, for the role's check and the import's read: its verdicts pinned)
    from ansible_collections.community.cassandra.plugins.plugin_utils.cassandra_import_jvm import JMX_RIGHTS
    check = task("Check the JMX users' rights and passwords", "access_plan.yml")
    assert (render(check["vars"]["_bad"], cassandra_jmx_users=[{"name": "x", "access": access}],
                   _cassandra_config_java_major=17) == ["x: rights the JVM refuses" + RIGHTS]) == refused
    assert (JMX_RIGHTS.match(access) is None) == refused


@pytest.mark.parametrize("same, keep, kept", [
    ('["password", "access"]', ["jmxremote.access"], ["jmxremote.access"]),
    ('["password"]', ["jmxremote.access"], []),
])
def test_jmx_files_kept_said(same, keep, kept):
    say = task("Say which JMX files are kept as they are (cassandra_config_keep_files)", "access.yml")
    assert render(say["vars"]["_kept"], cassandra_config_jmx_same={"stdout": same}, cassandra_config_keep_files=keep) == kept


def jmx_same(tmp_path, password, access, users, keep=(), normalize=False):
    """What the JMX compare finds the same (or kept: cassandra_config_keep_files) on a node with these files."""
    root = tmp_path / "etc" / "cassandra"
    root.mkdir(parents=True)
    for name, text in (("password", password), ("access", access)):
        if text is not None:
            (root / ("jmxremote." + name)).write_text(text)
    # (at their paths, cassandra_jmx_remote_password_file and _access_file)
    wanted = {"password": render(PASSWORD, cassandra_jmx_users=users),
              "access": render(ACCESS, cassandra_jmx_users=users),
              "paths": {"password": str(root / "jmxremote.password"), "access": str(root / "jmxremote.access")},
              "keep": list(keep), "normalize": normalize}
    script = JMX_SCRIPT
    out = subprocess.run([sys.executable, "-c", script], input=json.dumps(wanted).encode(),
                         stdout=subprocess.PIPE, check=True).stdout
    return json.loads(out)


@pytest.mark.parametrize("password, access, same", [
    # written by hand: comments, spacing, rights in another order
    ("# JMX\nops  s3cret\nmon m0n\n", "# rights\nmon readonly\nops readwrite unregister create javax.management.monitor.*,javax.management.timer.*\n",
     ["password", "access"]),
    ("ops other\nmon m0n\n", "ops readwrite\nmon readonly\n", []),
    (None, None, []),
])
def test_jmx_files_with_the_same_users_are_kept(tmp_path, password, access, same):
    users = [{"name": "ops", "password": "s3cret", "access": "readwrite"},
             {"name": "mon", "password": "m0n", "access": "readonly"}]
    assert jmx_same(tmp_path, password, access, users) == same


@pytest.mark.parametrize("keep, normalize, same", [
    # a JMX file in cassandra_config_keep_files: left as the node has it, whatever the users; normalize too
    (["jmxremote.access"], False, ["access"]),
    (["jmxremote.access", "jmxremote.password"], True, ["password", "access"]),
    ([], True, []),
])
def test_jmx_files_kept(tmp_path, keep, normalize, same):
    users = [{"name": "ops", "password": "s3cret", "access": "readwrite"}]
    assert jmx_same(tmp_path, "ops other\n", "ops readwrite\ncontrolRole=readwrite\n", users, keep, normalize) == same


@pytest.mark.parametrize("live, new, changes", [
    ("cluster_name: \"it's\"\nnum_tokens: 16\n", "cluster_name: 'it''s'\nnum_tokens: 16\n", []),
    ("cluster_name: 'X' # prod\nnum_tokens: 16 # fixed\n", "cluster_name: 'X'\nnum_tokens: 16\n", []),
    ("cluster_name: 'X'\ninitial_token: 0\n", "cluster_name: 'X'\nnum_tokens: 1\ninitial_token: 0\n", []),
    ("cluster_name: \"say \\\"hi\\\" a\\\\b\"\n", "cluster_name: 'say \"hi\" a\\b'\n", []),
    ("cluster_name: 'X'\nnum_tokens: 16\n", "cluster_name: 'Y'\nnum_tokens: 256\n",
     ["cluster_name: X -> Y", "num_tokens: 16 -> 256"]),
])
def test_identity_compared_as_yaml_reads_it(tmp_path, live, new, changes):
    assert identity_changes(tmp_path, live, new) == changes


@pytest.mark.parametrize("live, new, changes", [
    # SimpleSnitch takes no dc or rack from the file: its dc= and rack= are not the node's
    ("endpoint_snitch: SimpleSnitch\n", "endpoint_snitch: SimpleSnitch\n", []),
    ("endpoint_snitch: org.apache.cassandra.locator.PropertyFileSnitch\n", "endpoint_snitch: PropertyFileSnitch\n",
     ["endpoint_snitch: org.apache.cassandra.locator.PropertyFileSnitch -> PropertyFileSnitch"]),
    ("endpoint_snitch: Ec2Snitch\n", "endpoint_snitch: Ec2Snitch\n", []),
    # GossipingPropertyFileSnitch does, on either side
    ("endpoint_snitch: GossipingPropertyFileSnitch\n", "endpoint_snitch: GossipingPropertyFileSnitch\n",
     ["dc: DC_EXAMPLE -> datacenter1", "rack: RACK_A -> rack1"]),
    ("endpoint_snitch: org.apache.cassandra.locator.GossipingPropertyFileSnitch\n",
     "endpoint_snitch: GossipingPropertyFileSnitch\n",
     ["dc: DC_EXAMPLE -> datacenter1",
      "endpoint_snitch: org.apache.cassandra.locator.GossipingPropertyFileSnitch -> GossipingPropertyFileSnitch",
      "rack: RACK_A -> rack1"]),
    ("endpoint_snitch: SimpleSnitch\n", "endpoint_snitch: GossipingPropertyFileSnitch\n",
     ["dc: DC_EXAMPLE -> datacenter1", "endpoint_snitch: SimpleSnitch -> GossipingPropertyFileSnitch",
      "rack: RACK_A -> rack1"]),
    # a snitch of another class may read them
    ("endpoint_snitch: com.example.SimpleSnitch\n", "endpoint_snitch: com.example.SimpleSnitch\n",
     ["dc: DC_EXAMPLE -> datacenter1", "rack: RACK_A -> rack1"]),
])
def test_rackdc_identity_only_where_the_snitch_reads_it(tmp_path, live, new, changes):
    assert identity_changes(tmp_path, live, new, "dc=DC_EXAMPLE\nrack=RACK_A\n", "dc=datacenter1\nrack=rack1\n") == changes


def test_rack_comment_is_part_of_the_value(tmp_path):
    # properties have no inline comment: the snitch's rack is "r1 # old"
    assert identity_changes(tmp_path, "num_tokens: 16\n", "num_tokens: 16\n", "rack=r1 # old\n", "rack=r1\n") == [
        "rack: r1 # old -> r1"]


@pytest.mark.parametrize("live, changes", [
    # a comment after the value, other quotes: the same identity
    ("cluster_name: Prod Cluster   # prod\nnum_tokens: 16  # vnodes\n", []),
    ('cluster_name: "Prod Cluster"\nnum_tokens: 16\n', []),
    ("cluster_name: 'Prod Cluster'\nnum_tokens: 8\nnum_tokens: 16\n", []),  # set twice: the last one
    ("cluster_name: Other\nnum_tokens: 16\n", ["cluster_name: Other -> Prod Cluster"]),
])
def test_identity_of_a_joined_node_as_cassandra_reads_it(tmp_path, live, changes):
    assert identity_changes(tmp_path, live, "cluster_name: 'Prod Cluster'\nnum_tokens: 16\n", "dc=dc1\nrack=r1\n",
                            "dc=dc1\nrack=r1\n") == changes


RACKDC_GUARD = task("Refuse rackdc lines other than the node's dc and rack under a snitch that reads them")


@pytest.mark.parametrize("snitch, rackdc, ok", [
    ("SimpleSnitch", ("DC_EXAMPLE", "RACK_A"), True),  # not read: kept as the node has them
    ("org.apache.cassandra.locator.SimpleSnitch", ("DC_EXAMPLE", "RACK_A"), True),
    ("GossipingPropertyFileSnitch", ("datacenter1", "rack1"), True),
    # read: the node would move to the file's dc (a snitch change after an import under SimpleSnitch)
    ("GossipingPropertyFileSnitch", ("DC_EXAMPLE", "rack1"), False),
    ("GossipingPropertyFileSnitch", ("datacenter1", "RACK_A"), False),
    ("com.example.SimpleSnitch", ("DC_EXAMPLE", "RACK_A"), False),  # another class may read them
])
def test_rackdc_lines_are_the_node_dc_and_rack_under_a_snitch_that_reads_them(snitch, rackdc, ok):
    with open(os.path.join(TASKS, "..", "vars", "main.yml"), encoding="utf-8") as f:
        unread = yaml.safe_load(f)["_cassandra_config_snitches_without_rackdc"]
    that = RACKDC_GUARD["ansible.builtin.assert"]["that"]
    assert render("{{ %s }}" % that, cassandra_endpoint_snitch=snitch, cassandra_dc="datacenter1", cassandra_rack="rack1",
                  cassandra_rackdc_dc=rackdc[0], cassandra_rackdc_rack=rackdc[1],
                  _cassandra_config_snitches_without_rackdc=unread) is ok


@pytest.mark.parametrize("series", ["4.1", "5.0"])
def test_every_former_name_with_a_unit_has_its_key_read_in_any_unit(series):
    # (QUANTITY_KEYS in step with the role's _cassandra_config_old_names: a former name holding a number in a unit
    # is the 4.0 name of a key 4.1+ reads in any unit, the same amount the same setting)
    from ansible_collections.community.cassandra.plugins.filter.cassandra_settings import (
        FORMER_UNITS, QUANTITY_KEYS, former_names)
    missing = sorted(var[len("cassandra_"):] for name, var in former_names(series).items()
                     if any(name.endswith(end) for end, dummy in FORMER_UNITS)
                     and var[len("cassandra_"):] not in QUANTITY_KEYS)
    assert missing == []


def test_the_files_left_as_they_are_carry_the_sha1_of_their_rendering():
    # the record of the next start has it (config_snapshot.yml): written back later as the role renders it, the file
    # holds the settings that start read (e2e: a release update, then a hand edit, said "restart pending")
    import hashlib
    confirm = task("List the files to change and whether to ask first", "changes.yml")
    new = {"cassandra.yaml": HEADER + "x: 1\n", "jvm-server.options": HEADER + "-Xss256k\n", "logback.xml": "<b/>"}
    variables = dict(_kept=["cassandra.yaml", "jvm-server.options", "logback.xml"], _keep=["logback.xml"],
                     _cassandra_config_new=new, _cassandra_config_live_sha1={"cassandra.yaml": "d1", "logback.xml": "d3"})
    assert render(confirm["ansible.builtin.set_fact"]["_cassandra_config_same_as"], **variables) == {
        "cassandra.yaml": {"disk": "d1", "same": hashlib.sha1(new["cassandra.yaml"].encode()).hexdigest()}}
    # the role's header added to it: the file read at the next start is the one with it
    note = task("Note the files written in place", "header.yml")
    header = dict(_cassandra_config_same_as={"cassandra.yaml": {"disk": "d1", "same": "r1"}},
                  _cassandra_config_header_files=[{"file": "cassandra.yaml", "path": "/etc/cassandra/conf/cassandra.yaml"},
                                                  {"file": "jmxremote.access", "path": "/etc/cassandra/jmxremote.access"}],
                  cassandra_config_header_added={"stdout": json.dumps({
                      "/etc/cassandra/conf/cassandra.yaml": {"status": "added", "before": "d1", "after": "d2"},
                      "/etc/cassandra/jmxremote.access": {"status": "added", "before": "a", "after": "b"}})})
    header["_result"] = trust_as_template(note["vars"]["_result"])
    assert render(note["ansible.builtin.set_fact"]["_cassandra_config_same_as"], **header) == {
        "cassandra.yaml": {"disk": "d2", "same": "r1"}}
    record = task("Record them as written as the files the running Cassandra runs with", "header.yml")
    same = record["vars"]["_cassandra_service_record_request"]["same"]
    for path, expected in (("/etc/cassandra/conf/cassandra.yaml", {"/etc/cassandra/conf/cassandra.yaml": "r1"}),
                           ("/etc/cassandra/conf/logback.xml", {"/etc/cassandra/conf/logback.xml": ""}),
                           ("/etc/cassandra/cassandra.yaml", {})):
        assert render(same, item={"key": path}, cassandra_conf_dir="/etc/cassandra/conf",
                      _cassandra_config_same_as={"cassandra.yaml": {"disk": "d2", "same": "r1"}}) == expected

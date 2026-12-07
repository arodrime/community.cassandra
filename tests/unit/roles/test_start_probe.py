from __future__ import (absolute_import, division, print_function)
__metaclass__ = type

# start_nodes' probe (roles/cassandra_operation/files/start_probe.sh), run on a system.log written here: when the
# node last served, its last start, the lines since that start that say why it went down.

import os
import subprocess
import time

import pytest

TOP = os.path.join(os.path.dirname(__file__), "..", "..", "..")
PROBE = os.path.join(TOP, "roles", "cassandra_operation", "files", "start_probe.sh")


def probe(tmp_path, log):
    (tmp_path / "system.log").write_text(log)
    env = dict(os.environ, LOG_DIR=str(tmp_path), CRASH_DIRS="", DATA_DIRS="")
    out = subprocess.run(["sh", PROBE], env=env, stdout=subprocess.PIPE, check=True).stdout.decode()
    found = {}
    for line in out.splitlines():
        key, dummy, value = line.partition(" ")
        found.setdefault(key, []).append(value)
    return found


def epoch(text):
    return str(int(time.mktime(time.strptime(text, "%Y-%m-%d %H:%M:%S"))))


@pytest.mark.parametrize("sep", [" ", "T"])
def test_served_until_the_last_line_of_the_run_that_served(tmp_path, sep):
    # (e2e: an imported cluster's logback writes 2026-11-24T22:28:36; a later start that failed never served)
    log = "\n".join(line.replace(" @", sep) for line in [
        "INFO  [main] 2026-11-20 @10:00:00,000 CassandraDaemon.java:1 - JVM vendor/version: OpenJDK",
        "INFO  [GossipStage:1] 2026-11-20 @10:00:20,000 StorageService.java:1 - Node /10.0.0.2:7000 state jump to NORMAL",
        "INFO  [main] 2026-11-20 @10:01:00,000 PipelineConfigurator.java:1 - Starting listening for CQL clients on /x",
        "INFO  [x] 2026-11-21 @09:00:00,000 Foo.java:1 - serving",
        "\tat a stack trace line",
        "INFO  [main] 2026-11-24 @10:00:00,000 CassandraDaemon.java:1 - JVM vendor/version: OpenJDK",
        "INFO  [GossipStage:1] 2026-11-24 @10:00:20,000 StorageService.java:1 - Node /10.0.0.2:7000 state jump to NORMAL",
        "ERROR [main] 2026-11-24 @10:00:30,000 CassandraDaemon.java:1 - Exception encountered during startup"]) + "\n"
    found = probe(tmp_path, log)
    assert found["served_until"] == [epoch("2026-11-21 09:00:00")]
    assert found["log_start"] == [epoch("2026-11-24 10:00:00")]
    assert found["log"] == ["ERROR [main] 2026-11-24%s10:00:30,000 CassandraDaemon.java:1 - Exception encountered during"
                            " startup" % sep]


def test_a_peer_going_normal_is_not_this_node_serving(tmp_path):
    found = probe(tmp_path, "\n".join([
        "INFO  [main] 2026-11-24 10:00:00,000 CassandraDaemon.java:1 - JVM vendor/version: OpenJDK",
        "INFO  [GossipStage:1] 2026-11-24 10:00:20,000 StorageService.java:1 - Node /10.0.0.2:7000 state jump to NORMAL",
        "ERROR [main] 2026-11-24 10:00:30,000 CassandraDaemon.java:1 - Exception encountered during startup"]) + "\n")
    assert found.get("served_until") in (None, [""])


def test_a_failed_start_before_its_jvm_line_ends_the_run_that_served(tmp_path):
    # (audit: a yaml error stops a start before "JVM vendor/version"; a Restart= loop repeats it)
    found = probe(tmp_path, "\n".join([
        "INFO  [main] 2026-10-01 10:00:00,000 YamlConfigurationLoader.java:1 - Configuration location: file:/x.yaml",
        "INFO  [main] 2026-10-01 10:00:01,000 CassandraDaemon.java:1 - JVM vendor/version: OpenJDK",
        "INFO  [main] 2026-10-01 10:01:00,000 PipelineConfigurator.java:1 - Starting listening for CQL clients on /x",
        "INFO  [x] 2026-10-02 09:00:00,000 Foo.java:1 - serving"] + [
        line for hour in ("10", "11", "12") for line in (
            "INFO  [main] 2026-11-24 %s:00:00,000 YamlConfigurationLoader.java:1 - Configuration location: file:/x" % hour,
            "ERROR [main] 2026-11-24 %s:00:01,000 CassandraDaemon.java:1 - Exception encountered during startup" % hour)])
        + "\n")
    assert found["served_until"] == [epoch("2026-10-02 09:00:00")]
    assert found["log_start"] == [epoch("2026-11-24 12:00:00")]
    assert found["log_last"] == [epoch("2026-11-24 12:00:01")]
    assert len(found["log"]) == 1  # (since the last start only)


@pytest.mark.parametrize("pack", ["zip", "gz", "plain"])
def test_rotated_files_read_before_system_log_as_one_stream(tmp_path, pack):
    # (audit: daily rotation pushes the run that served out of system.log)
    import gzip
    import zipfile
    rotated = ("INFO  [main] 2026-11-20 10:00:00,000 PipelineConfigurator.java:1 - Starting listening for CQL clients\n"
               "INFO  [x] 2026-11-21 23:59:00,000 Foo.java:1 - serving\n")
    name = tmp_path / ("system.log.2026-11-21.0" + {"zip": ".zip", "gz": ".gz", "plain": ""}[pack])
    if pack == "zip":
        with zipfile.ZipFile(str(name), "w", zipfile.ZIP_DEFLATED) as z:
            z.writestr("system.log.2026-11-21.0", rotated)
    elif pack == "gz":
        with gzip.open(str(name), "wb") as g:
            g.write(rotated.encode())
    else:
        name.write_text(rotated)
    found = probe(tmp_path, "INFO  [x] 2026-11-22 00:00:10,000 Foo.java:1 - still serving\n")
    assert found["served_until"] == [epoch("2026-11-22 00:00:10")]


def test_system_log_missing_said(tmp_path):
    env = dict(os.environ, LOG_DIR=str(tmp_path / "logs"), CRASH_DIRS="", DATA_DIRS="")
    out = subprocess.run(["sh", PROBE], env=env, stdout=subprocess.PIPE, check=True).stdout.decode()
    assert "log_missing %s/system.log" % (tmp_path / "logs") in out


def test_no_run_that_served_read_the_last_line_before_the_first_start(tmp_path):
    # (audit: the old run's start rotated out, then one failed start: down since its old run, not the failed start)
    found = probe(tmp_path, "\n".join([
        "INFO  [x] 2026-11-09 08:00:00,000 Foo.java:1 - an old run, its start rotated out",
        "INFO  [x] 2026-11-09 09:00:00,000 Foo.java:1 - its last line",
        "INFO  [main] 2026-11-24 10:00:00,000 YamlConfigurationLoader.java:1 - Configuration location: file:/x",
        "ERROR [main] 2026-11-24 10:00:01,000 CassandraDaemon.java:1 - Exception encountered during startup"]) + "\n")
    assert found["served_before_start"] == [epoch("2026-11-09 09:00:00")]
    assert found.get("served_until") in (None, [""])


def test_the_window_starts_with_a_start_down_at_least_since_then(tmp_path):
    found = probe(tmp_path, "\n".join([
        "INFO  [main] 2026-11-20 10:00:00,000 YamlConfigurationLoader.java:1 - Configuration location: file:/x",
        "ERROR [main] 2026-11-20 10:00:01,000 CassandraDaemon.java:1 - Exception encountered during startup"]) + "\n")
    assert found["down_since_before"] == [epoch("2026-11-20 10:00:00")]


def test_the_oldest_file_read_starting_mid_failed_run(tmp_path):
    # (audit: a crash loop for weeks, a rotation mid failed run: those lines are no run that served)
    (tmp_path / "system.log.2026-11-24.0").write_text("\n".join([
        "ERROR [main] 2026-11-24 09:00:00,000 CassandraDaemon.java:1 - Exception encountered during startup",
        "INFO  [main] 2026-11-24 09:00:01,000 Foo.java:1 - still the failed run"]) + "\n")
    found = probe(tmp_path, "\n".join([
        "INFO  [main] 2026-11-25 01:00:00,000 YamlConfigurationLoader.java:1 - Configuration location: file:/x",
        "ERROR [main] 2026-11-25 01:00:01,000 CassandraDaemon.java:1 - Exception encountered during startup"]) + "\n")
    # (said as is: the diagnosis takes it as a lower bound of the down time, never a time it served)
    assert found["served_before_start"] == [epoch("2026-11-24 09:00:01")]
    assert found.get("served_until") in (None, [""])

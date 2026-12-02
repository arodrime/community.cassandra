cassandra_config
================

Templates Cassandra's configuration files, with the settings exposed as
variables whose defaults are the stock values.

Files: `cassandra.yaml`, `cassandra-env.sh`, `jvm-server.options`,
`jvm<N>-server.options` (`jvm11`/`jvm17` for 5.0, `jvm8`/`jvm11` for 4.x),
`cassandra-rackdc.properties` and `logback.xml`, for Cassandra 4.0, 4.1 and
5.0 (stock files of 4.0.21, 4.1.12 and 5.0.9). The series is picked with
`cassandra_version`.

The templates are the stock files with the settings replaced by variables,
comments included. Rendered with the defaults, they give back the stock files
(checked by the tests), except for the few values the deb/rpm packages change
themselves (data directories, log directory).

Requirements
------------

Root on the hosts: the role does not ask for it itself, apply it in a play
with `become: true` (the collection's playbooks do).

Changing an existing node
-------------------------

Every run first renders the files on the controller and shows a `diff -u`
against the live files, read on the node in one go (Ansible's own `--diff`
skips files over 100KB, like the 5.0 `cassandra.yaml`). Settings you did not set as
variables are rendered with their stock value, so a hand-edited node shows
here what would be reverted.

With `cassandra_config_confirm: auto` (default), a node that was already
initialized (a `system` keyspace in `cassandra_data_file_directories`, its
`local_system_data_file_directory`, `/var/lib/cassandra/data` or a tarball's
`data/data`, or any absolute path written in its live `cassandra.yaml`
outside comment lines, relative ones excepted; a live file it cannot read;
or Cassandra running) is only changed after you answer `yes` (or `y`)
at a single prompt naming the cluster and listing every host and file
concerned, with why each node is asked (`not blank: ...`); a first
install is not blocked. `no`, three answers that are neither, or no
terminal to answer (CI, AWX) stop the whole play there, its later
`serial` batches and its blank nodes too (`config not written`). The
diffs come before the question, the nodes with the same one together (at
most 3 diffs a file, 20 lines each; `-v` shows them all); `--check` shows
the same when a node would be asked, without the question. `true`
asks whenever a file changes, `false` never does. The JMX users files
are written without that preview.
A refusal says where the node was found initialized and, for a node that
was only started by mistake (e.g. with the stock config) and never held real
data, which directories to empty to start it over (Cassandra stopped; this
deletes the node's data).
`--check` shows the diff and runs the checks below, and changes nothing. The role never restarts
Cassandra: when it changed files of a running node, it says so.

On a node that is not blank, a file whose settings are the same as the
role's (only comments, blank lines or their layout differ, e.g. a config
written by hand, or imported) takes the role's text once, in place, with no
restart needed for it (the same settings; it is recorded as the file the
running Cassandra runs with): when the role's header line (`# Managed by
Ansible (community.cassandra.cassandra_config): change the role variables,
not this file.`, an XML comment in `logback.xml`) is all it lacks, that line
alone is added on top (after a `#!` or `<?xml` first line), the rest of the
file kept byte for byte; else the role's text is written whole (comments and
layout), shown with its diff, the file kept first as `cassandra_config_backup`
says. A file that cannot be written (e.g. the disk full) is put back as it
was and said so; one that could not be put back stops the run. The next run
finds nothing to do. Its owner,
group and mode are set all the same. The JMX users' files with the same
users and rights get the header line alone, and are otherwise left as they
are. `cassandra_config_normalize: true` compares nothing: every file that
differs is written as a change. A file kept by hand (`cassandra_config_keep_files`) is never touched,
nor a file changed since it was compared, nor a link.

Values of keys named like `*password*` or `*secret*` are shown as `****` in
that diff, and Ansible's own `--diff` is off for these files. The files are
owned by `root`, group `cassandra_group` (`cassandra_config_user`,
`cassandra_config_group`): Cassandra reads them, but cannot rewrite them.
`cassandra.yaml` may hold keystore passwords, the `jvm*-server.options` files
too (extra options such as `-Djavax.net.ssl.keyStorePassword=`), and
`cassandra-env.sh` (the lines of your snippet, e.g. a `JVM_OPTS` with a password): mode
`0640` (`cassandra_config_mode`). `nodetool` reads the JMX port in
`cassandra-env.sh`: run as root or by a user of the group (Cassandra's
account), it can; another user gets `grep: .../cassandra-env.sh: Permission
denied` and the default port. The others (rackdc, logback):
mode `0644` (`cassandra_config_public_mode`); a secret your `logback.xml`
snippet renders would be readable by all: give the file its own mode
(`cassandra_config_file_permissions`, which `import_cluster` carries as each
node has it).
`cassandra_config_file_permissions` sets a file apart, e.g.
`{logback.xml: {mode: "0600"}}`. A change of owner, group or mode alone is
shown, listed in the report and needs no confirmation nor restart (Cassandra
reads its config when it starts; the JMX password file, read at each login,
takes it at once): `apply_config` applies it without restarting a running
node, starts a node whose Cassandra failed (e.g. it could not read its
config) once it is applied, and leaves a stopped node stopped.

On a node that already joined a cluster, the role refuses to change
`cluster_name`, `num_tokens`, `partitioner`, `endpoint_snitch`, `dc`,
`rack` (the file's `dc` and `rack` only under a snitch that reads them),
`dc_suffix` or `ec2_naming_scheme`: a new cluster name, partitioner or
`num_tokens` stops the node from starting, a new dc or rack too (unless
forced), a new snitch or forced dc/rack moves data ownership without
streaming it. (`initial_token` is read at a node's first start only: a
joined node keeps its tokens whatever it says; `move_node` moves a
single-token node.) On 5.0, `storage_compatibility_mode` only moves one step
at a time, `CASSANDRA_4` (also when the live file does not set it: write it
first), then `UPGRADING`, then `NONE`, each once the whole cluster runs the
previous one; never back. A file kept as the node has it
(`cassandra_config_keep_files`) changes none of these. The error lists the
live and new values: fix the inventory to match the node, or set
`cassandra_config_force_identity_change: true` while following a documented
procedure (e.g. a snitch migration); it skips all these checks, the storage
compatibility steps included.

The data, commitlog, hints, saved caches and log directories that don't
exist yet are created once the files are written, owned by the account
Cassandra runs as, mode `0750` (missing parents root-owned, `0755`). The
role stops first when one of them is on a mount point of `/etc/fstab` that
is not mounted: it would be on the filesystem below, and a joined node would
look new.

Prometheus JMX exporter
-----------------------

Off by default. With `cassandra_prometheus_exporter_enabled: true` the role
runs the [Prometheus JMX exporter](https://github.com/prometheus/jmx_exporter)
as a Java agent in Cassandra's JVM:

* its jar, `jmx_prometheus_javaagent-<version>.jar`, is downloaded into
  `cassandra_prometheus_exporter_dir` (`/opt/prometheus-jmx-exporter`), owned
  by root, `0644`, checked against `cassandra_prometheus_exporter_checksum` (1.7.0's
  by default). The URL can be a mirror (`cassandra_install_url`'s credentials
  when on the same server) or a `file://` copy on the node; with
  `cassandra_offline` a jar not on the node stops the run. The jars of other
  versions it downloaded are removed once the new one is written, and its
  jars, config and record when the exporter is turned off (not while a JVM
  options file kept by hand still loads the agent).
* its config is written to `<conf dir>/jmx_prometheus.yml`, like the other
  config files (root, group `cassandra_config_group`, `0640`): the YAML of
  `cassandra_prometheus_exporter_config`, else the role's small set of
  Cassandra metrics (`files/jmx_prometheus.yml`), with an `httpServer` part
  for HTTPS (`cassandra_prometheus_exporter_tls_keystore`, its password and
  certificate alias) and basic authentication
  (`cassandra_prometheus_exporter_username`, `_password`). A file managed by
  other means is named by `cassandra_prometheus_exporter_config_file`
  instead; the role then writes none, and stops when it is missing.
* `-javaagent:<jar>=[<address>:]<port>:<config>` ends `jvm-server.options`
  (port `cassandra_prometheus_exporter_port`, 9404; every address unless
  `cassandra_prometheus_exporter_address`).

The jar and the config are in place before the JVM options file is written.
Turning the exporter on or off, or changing its port, address, version or
paths changes `jvm-server.options`: a restart, which `apply_config` does one
node at a time. The exporter reloads its rules at its next scrape: a change
of them alone restarts nothing (their diff is shown, secrets masked); its
`httpServer` and `openTelemetry` parts are read at start, a change there
restarts the node, a restart pending when written outside `apply_config`
(`jmx_prometheus.at_start` keeps their digest for the record of the config
Cassandra started with). The agent makes the JVM exit when it cannot
start (its port in use, its config missing or not valid): Cassandra then does
not start. `cassandra_firewall` opens the port to
`cassandra_prometheus_exporter_sources` only.

Taking over an existing node
----------------------------

The collection can read a running cluster back into an inventory for the
roles, and list what `cassandra_config` would still change (hand edits no
variable covers). See the collection README.

Role Variables
--------------

* `cassandra_version`: Cassandra series, same values as
  `cassandra_repository`. Defaults to `50x`. The role stops when the
  installed Cassandra package is of another series (not under `--check`).
* `cassandra_conf_dir`: destination directory for the templated files.
  Defaults to where the package makes Cassandra read its config:
  `/etc/cassandra/conf` on RedHat, `/etc/cassandra` on Debian. Keep the
  default with a package install: the package's `cassandra.in.sh`
  hardcodes that path for Cassandra and its tools, anything else is not read.
* `cassandra_rpm_conf_alternative` (RedHat): conf dir seeded once from the
  one `/etc/cassandra/conf` points to (the package's `default.conf` on a new
  install; on a node already run from another dir, its keystores and other
  files come along, owners and modes kept) and selected with `alternatives`
  (priority `cassandra_rpm_conf_alternative_priority`, 100), so
  `/etc/cassandra/conf` points to it and `default.conf` stays as shipped
  (`rpm -V` clean, package upgrades never touch the live config). Default
  `/etc/cassandra/ansible.conf`; `""` writes into the dir in use instead
  (`default.conf` on a new install; it does not switch back a node already moved to its own dir).
* `cassandra_data_file_directories`: `data_file_directories`, one per disk
  (JBOD). Defaults to `cassandra_data_dir` alone, which should stay first.
* `cassandra_data_dir`: Cassandra's data directory. Defaults to
  `/var/lib/cassandra/data`. `cassandra_linux` uses the same variable to find
  the data disk.
* `cassandra.yaml`: one variable per active key, named
  `cassandra_<setting name>` (e.g. `cassandra_num_tokens`), see
  `defaults/main.yml`. Keys that only exist in 4.x get their own variables
  (4.0 keeps its pre-4.1 names, e.g. `cassandra_read_request_timeout_in_ms`).
  Where a key's stock value differs by series (the 4.0 cache save periods),
  the default follows `cassandra_version`.
  The directories (`data_file_directories`, `commitlog_directory`,
  `saved_caches_directory`, `hints_directory`) are set from
  `cassandra_data_dir`, `cassandra_commitlog_dir`,
  `cassandra_saved_caches_dir` and `cassandra_hints_dir`;
  `cdc_raw_directory` from `cassandra_cdc_raw_dir` when set (else commented
  out, Cassandra's `<storage dir>/cdc_raw`). The role creates these
  directories, the cdc_raw one when set or with `cassandra_cdc_enabled`.
  One deliberate difference from stock: `cassandra_storage_compatibility_mode`
  defaults to `NONE` (5.0 formats and features, right for a new cluster).
  A cluster upgraded from 4.x must set `CASSANDRA_4`, then move through
  `UPGRADING` to `NONE` with rolling restarts.
* Settings commented out in stock have a variable too, empty by default
  (the line stays commented out, Cassandra's default): `cassandra_disk_access_mode`,
  `cassandra_file_cache_size`, `cassandra_memtable_heap_space`,
  `cassandra_memtable_offheap_space`, `cassandra_memtable_flush_writers`,
  `cassandra_concurrent_compactors`, `cassandra_column_index_size` (on 4.1
  it defaults to the stock `64KiB`), streaming (`cassandra_stream_entire_sstables`,
  `cassandra_stream_throughput_outbound`, `cassandra_inter_dc_stream_throughput_outbound`,
  `cassandra_entire_sstable_stream_throughput_outbound`,
  `cassandra_entire_sstable_inter_dc_stream_throughput_outbound`,
  `cassandra_streaming_connections_per_host`,
  `cassandra_internode_streaming_tcp_user_timeout`), the auth caches'
  `cassandra_roles_update_interval`, `cassandra_permissions_update_interval`,
  `cassandra_credentials_update_interval`, the GC log thresholds
  `cassandra_gc_log_threshold` and `cassandra_gc_warn_threshold`,
  `cassandra_native_transport_max_frame_size`, from 4.1 on
  `cassandra_auto_snapshot_ttl` (`d`, `h` or `m`) and
  `cassandra_streaming_stats_enabled` (4.1.1+), and on 5.0
  `cassandra_sstable_format` (`sstable.selected_format`: `bti` or `big`;
  `bti` needs `cassandra_storage_compatibility_mode` `UPGRADING` or `NONE`),
  `cassandra_partition_size_warn_threshold` and
  `cassandra_partition_size_fail_threshold`. Numbers take 0 too. Sizes,
  rates and durations take their unit, as in the stock comments
  (`24MiB/s`, `2000ms`); 4.0 has its own variables under its key names, in
  the key's unit (`cassandra_stream_throughput_outbound_megabits_per_sec`,
  `cassandra_roles_update_interval_in_ms`, `cassandra_file_cache_size_in_mb`,
  `cassandra_native_transport_max_frame_size_in_mb`...).
  A variable of a key a later series or patch release added (5.0's, the
  `entire_sstable_*`, `auto_snapshot_ttl` and cache size ones on 4.0,
  `streaming_stats_enabled` before 4.1.1) is refused, checked against the
  installed release (else, or in the upgrade's preview, `cassandra_package_version`
  when pinned, else the series' latest release known); one of the other naming (a 4.0 `*_in_*` variable on 4.1+, or the
  reverse) is ignored, as for the older variables. On 4.1+, a 4.0 name in
  `cassandra_extra_settings` (`read_request_timeout_in_ms`, `enable_*`...) is
  refused when the template writes its key (its variable set, or a line it always
  writes, such as `key_cache_size:`): Cassandra refuses both names. On 4.x, `disk_access_mode`, which the stock file has no line for,
  is written at the end, under its own header.
* `cassandra_auto_bootstrap` (default `true`, not written): `false` writes
  `auto_bootstrap: false`, which a node reads at its first start: it then
  joins without streaming its data. The collection sets it itself where that
  is safe (`add_datacenter`'s new nodes, which rebuild next). Set in the
  inventory, the `preflight` playbook and the `import_cluster` report warn
  about it (`import_cluster` keeps a node's `false` in its `host_vars`): a
  node that loses its data then restarts empty without streaming it back.
  Removed, the next run drops the line (`auto_bootstrap: true` on a node is
  the same as no line).
* `cassandra_user`, `cassandra_group` (default `cassandra`): the account
  Cassandra runs as (`cassandra_service` runs it so). The directories the
  role creates (`0750`) and the JMX users' files are theirs
  (`cassandra_service_user` / `_group` when set), and `cassandra_group` is
  the default group of the config files. The role does not create them.
* Commit log sync: `cassandra_commitlog_sync` is `periodic` (default),
  `group` or `batch`. Cassandra refuses to start with a sync period outside
  periodic mode, or in group mode without a group window, so the role writes
  `cassandra_commitlog_sync_period` (default `10000ms`) in periodic mode only,
  and `cassandra_commitlog_sync_group_window` in group mode only. Group mode
  needs the window set (no default, as in Cassandra): the longest a write
  waits for the grouped fsync before it is acked. Small values (10-15ms) are
  typical; the stock example, 1000ms, would hold each write up to 1s. Batch
  mode writes neither. 4.0 uses `cassandra_commitlog_sync_period_in_ms` and
  `cassandra_commitlog_sync_group_window_in_ms` (milliseconds, e.g. `15`).
  `commitlog_sync_batch_window_in_ms` has no variable: 4.x does nothing with
  it (and refuses it in periodic mode), 5.0 refuses it.
* `cassandra_jmx_users`: remote JMX users (with `cassandra_local_jmx: false`),
  as `{name, password, access}` (`readwrite`, the default, or
  `readonly`; a `readwrite` user also gets the `create` and `unregister`
  rights of the JDK's controlRole, unless `create_unregister: false`; other
  rights are written as they are, `readwrite` then `create <classes>` and
  `unregister` as the JDK takes them, e.g. `readwrite unregister`; an entry
  without `password` gets rights only, like the JDK's stock controlRole),
  written to `cassandra_jmx_remote_password_file` and `cassandra_jmx_remote_access_file`
  (default `/etc/cassandra/jmxremote.password` and `.access`, the files
  `cassandra-env.sh` points the JVM at), mode `0400`
  owned by `cassandra_user` (the JVM refuses a password file others can
  read; `cassandra_config_file_permissions` can set them apart too). Keep the
  passwords in a vault. A file missing, or with other users or rights, is
  written again. `apply_config` writes the password file first and does not
  restart a running node for it (read at each login); the access file is read
  at start: written back or changed, the node is restarted (not with
  `cassandra_local_jmx`, which checks no login). Keep the password file
  read-only for Cassandra (the default `0400`): from Java 14 the JVM rewrites
  a password file it can write with hashed passwords, which then differ from
  the inventory's at each run. A new password for the user nodetool logs in
  with (`cassandra_jmx_username`) cannot go through `apply_config`, whose
  checks log in with it before the file is written.
* `cassandra_cqlsh_credentials`: cqlsh set up for OS users, as
  `{os_user, username, password}`: `~/.cassandra/cqlshrc` points cqlsh at this
  node (`cassandra_rpc_address`), and from 4.1 the password goes to
  `~/.cassandra/credentials`; both mode `0600`.
* `cassandra_config_backup` (default `true`): keep a timestamped copy of
  each file the role replaces, next to it, to roll back.
* `cassandra_extra_settings`: settings no variable covers, as a dict written
  as-is at the end of `cassandra.yaml` (e.g. `{commitlog_total_space: 8192MiB}`).
  Keys the template already has are refused, a dotted key (`sstable.selected_format`)
  by its first part: set them with their variable (also the ones earlier
  releases took here, e.g. `disk_access_mode`, `auto_bootstrap`,
  `heap_dump_path`, the streaming and memtable settings above);
  but `audit_logging_options` takes the sub-keys no variable covers (e.g.
  `{audit_logging_options: {roll_cycle: DAILY}}`), written in that section;
  a sub-key that has a variable is refused there too. Its variables, empty by
  default (the stock line stays commented out): `cassandra_audit_logs_dir`,
  the comma-separated lists `cassandra_audit_included_categories`,
  `cassandra_audit_excluded_keyspaces` and `cassandra_audit_excluded_users`
  (a list is written joined with commas),
  `cassandra_audit_max_queue_weight` and `cassandra_audit_max_log_size`
  (numbers of bytes, no unit, in every series); its logger is
  `cassandra_audit_logger_class_name` and
  `cassandra_audit_logger_parameters` (default `{}`: a mapping, written under
  the logger entry as the one item of its `parameters` list, in its order, each
  value written quoted, so the logger gets text; the stock loggers ignore them,
  so this is for a custom logger, e.g. `{log_dir: /srv/audit, max_files: "7"}`;
  a key is a plain word, not `on`, `yes` or `null`, and a value a text, a
  number or a boolean on one line, else the role refuses it).
  Cassandra refuses unknown keys at startup: so does the role, before
  writing anything, for a key the installed release (else the series) does
  not accept.
* `cassandra-env.sh`: `cassandra_log_dir` (defaults to `/var/log/cassandra`,
  as the deb/rpm packages patch it; the tarball's stock value is
  `$CASSANDRA_HOME/logs`), `cassandra_heap_newsize` (without G1 it goes
  with `cassandra_heap_size`, both or neither, the role asserts it; G1
  ignores it, import_cluster keeps one found so the file stays the same),
  `cassandra_heap_size` (empty = stock auto-sizing; with
  `cassandra_heap_in_jvm_options: true` written as `-Xms`/`-Xmx` in
  `jvm-server.options` instead, read by every Java),
  `cassandra_max_direct_memory_size` (5.0 only), `cassandra_heap_dump_dir`
  (where the JVM writes a heap dump, `-XX:HeapDumpPath`; a
  `CASSANDRA_HEAPDUMP_DIR` the service environment gives still wins. Stock
  default: 5.0 `$CASSANDRA_LOG_DIR` (not empty there), 4.x empty, the JVM's
  working dir. An absolute path is also 5.0's `heap_dump_path` in
  `cassandra.yaml`, which the role does not compare since Cassandra uses
  `-XX:HeapDumpPath` first, and the role creates it, or gives an existing one
  to the account Cassandra runs as like the data directories),
  `cassandra_local_jmx`, `cassandra_jmx_port`, `cassandra_jmx_rmi_hostname`.
* Remote JMX over TLS (`cassandra_local_jmx: false`): `cassandra_jmx_ssl_enabled`,
  `cassandra_jmx_ssl_keystore` and `cassandra_jmx_ssl_keystore_password` (needed
  when enabled; paths on the node, not copied), `cassandra_jmx_ssl_truststore`,
  `cassandra_jmx_ssl_truststore_password`, `cassandra_jmx_ssl_need_client_auth`
  (needs the truststore), `cassandra_jmx_ssl_protocols`,
  `cassandra_jmx_ssl_cipher_suites` (comma-separated): each switches on its
  stock line in the remote branch of `cassandra-env.sh` (no blank, quote, `$`,
  backquote or backslash in a value). Enabled, the role also writes
  `~/.cassandra/nodetool-ssl.properties` (0600) for root and `cassandra_user`,
  which `nodetool --ssl` reads; the collection's nodetool calls use `--ssl`.
* GC: `cassandra_jvm_gc` defaults to the series' stock GC (`CMS` on 4.x,
  `G1` on 5.0). `G1` on 4.x turns on the stock G1 block with the
  `cassandra_jvm_*` values (5.0's by default); `CMS` needs Java 8/11
  (and `cassandra_heap_newsize` with `cassandra_heap_size`); `custom` comments
  out both blocks (set your own flags, e.g. ZGC, with
  `cassandra_jvm<N>_extra_options`). `cassandra_jvm11_gc` etc. override it
  per file; `cassandra_jvm_cms_initiating_occupancy_fraction` tunes CMS.
* `jvm<N>-server.options`: 5.0 G1 settings as
  `cassandra_jvm_<option>` (`max_gc_pause_millis`,
  `initiating_heap_occupancy_percent`, `g1_heap_region_size`,
  `g1_new_size_percent`, `g1_rset_updating_pause_time_percent`,
  `max_tenuring_threshold`, `parallel_gc_threads`, `conc_gc_threads`), applied
  to both files; `cassandra_jvm11_<option>` or `cassandra_jvm17_<option>`
  overrides one file. A G1 value `""` comments its stock line out
  (`g1_new_size_percent`'s `-XX:+UnlockExperimentalVMOptions` line too).
  `cassandra_jvm_extra_options` (jvm-server.options),
  `cassandra_jvm8_extra_options`, `cassandra_jvm11_extra_options` and
  `cassandra_jvm17_extra_options` append extra lines;
  `cassandra_jvm_removed_options` (jvm-server.options) and
  `cassandra_jvm8_removed_options`, `cassandra_jvm11_removed_options`,
  `cassandra_jvm17_removed_options` list stock option lines to write
  commented out (switched off: `-XX:+HeapDumpOnOutOfMemoryError`,
  `-XX:+UseNUMA`, `-Djava.net.preferIPv4Stack=true` on an IPv6 node...), as
  written in stock; not the GC and heap lines.
* `cassandra-env.sh`: lines of yours at its end (an `export`, or
  `JVM_OPTS="$JVM_OPTS -D..."` for an option no variable covers): a template
  piece of yours (below).
* TLS / mTLS (`cassandra.yaml`): `cassandra_internode_encryption`,
  `cassandra_server_keystore`, `cassandra_server_keystore_password`,
  `cassandra_truststore`, `cassandra_truststore_password`,
  `cassandra_server_require_client_auth`, `cassandra_server_encryption_optional`,
  `cassandra_server_outbound_keystore` / `_password` (5.0: client certificate
  for outbound internode connections), and on the client side
  `cassandra_client_encryption_enabled`, `cassandra_client_keystore`,
  `cassandra_client_keystore_password`, `cassandra_client_require_client_auth`,
  `cassandra_client_encryption_optional`, `cassandra_client_truststore` /
  `_password`. Settings commented out in stock stay commented until set.
* `cassandra-rackdc.properties`: `cassandra_dc`, `cassandra_rack`,
  `cassandra_prefer_local`, and its other settings in
  `cassandra_rackdc_extra_settings` (`{key: value}` written after
  `prefer_local`: the cloud snitches' `dc_suffix`, `ec2_naming_scheme`, e.g.
  `legacy` for an EC2 cluster created before 4.0, `ec2_metadata_type`...). Of Cassandra's snitches, only
  `GossipingPropertyFileSnitch` reads its `dc=` and `rack=`; under another one,
  `cassandra_rackdc_dc` and `cassandra_rackdc_rack` (default: `cassandra_dc`,
  `cassandra_rack`) keep lines that differ from the node's dc and rack. The
  role refuses them under a snitch that reads them: remove them before
  switching to `GossipingPropertyFileSnitch`.
* `logback.xml`: `cassandra_log_level` (root logger),
  `cassandra_log_level_cassandra` (`org.apache.cassandra` logger),
  `cassandra_log_system_level` (the lowest level `system.log` takes, its
  `ThresholdFilter`: `INFO` in stock), `cassandra_debug_log_enabled`, `cassandra_log_console` (default `false`:
  no stdout copy of the logs, which under systemd would be a second copy of
  `system.log` in journald; JVM errors before logback starts still go there).
  `cassandra_log_pattern`: the pattern of every log line, the series' stock
  one by default. 5.0: `cassandra_log_cql_table` (default `false`) also
  writes the logs in `system_views.system_logs` (the stock `CQLLOG`
  appender), from `cassandra_log_cql_table_level` (WARN) up.
  Rotation, the stock values by default: `cassandra_log_system_*`,
  `cassandra_log_debug_*`, `cassandra_log_audit_*` with `max_file_size` (50MB),
  `max_history` (7 days; the audit's 30) and `total_size_cap` (5GB).
  `cassandra_log_compress` (default `true`, the stock `.zip`): the rolled
  files of `system.log` and `debug.log` zipped; `false` leaves them as they
  are. `cassandra_log_audit_compress` (default `true`): the same for the
  audit file's.
  `cassandra_log_jmx_configurator`: logback's JMX MBean (`<jmxConfigurator />`,
  to change the log levels over JMX); the series' stock file by default, on
  in 4.x, off in 5.0 (which dropped it). Cassandra 3.x's stock file had it too.
  `cassandra_log_audit_file`: audit events in `audit/audit.log` of the log
  dir (the stock `AUDIT` appender and its `org.apache.cassandra.audit` logger,
  commented out in the stock file, uncommented); on by default with
  Cassandra's `FileAuditLogger` (`cassandra_audit_logging_enabled`,
  `cassandra_audit_logger_class_name`), and a WARNING when it is turned off
  then (the events go to `system.log`).
  `cassandra_log_audit_dir`: the dir of that file, the log dir's `audit/` by
  default (`${cassandra.logdir}/audit`), or a path of its own.
  `cassandra_log_system_dir`, `cassandra_log_debug_dir`: the dir of
  `system.log`, of `debug.log` (with their rolled files), the log dir by
  default (`${cassandra.logdir}`), or a path of its own.
  `cassandra_logback_root_extra_refs`: appenders `<root>` names besides the
  stock ones (a stock one, `AUDIT` with the audit file, or one of your
  snippet `logback.xml:appenders`; another name is refused).
  `cassandra_log_levels`: `{logger name: level}` (e.g. `{com.example: WARN}`),
  written after the `org.apache.cassandra` logger; not the root's, nor
  `org.apache.cassandra`'s or the audit's, which their own variables set
  (refused). Other elements of yours at the end of its `<configuration>` or
  before `<root>`: a template piece of yours (below).
* Your own template pieces added to a file: `cassandra_config_template_snippets`,
  `{insertion point: absolute path of a template on the controller}`, e.g.
  `{logback.xml: "{{ inventory_dir }}/group_vars/prod/logback.xml.snippet.j2"}`.
  The role renders each with the same variables and adds it there:

  | point | where |
  |---|---|
  | `logback.xml` | the end of its `<configuration>`, after the loggers of `cassandra_log_levels` |
  | `logback.xml:appenders` | before `<root>` (logback 1.2 wants an appender before its `appender-ref`) |
  | `cassandra-env.sh` | its end, under a `# Custom settings` line (the AxonOps line, when on, first) |

  The JVM options files take `cassandra_jvm*_extra_options` (one option an
  item, which the role checks: the heap, a second agent). The file is then
  written, compared, shown and restarted for as a whole. A file in
  `cassandra_config_keep_files` or `cassandra_config_template_overrides`
  takes none (refused). `import_cluster` writes the blocks a node adds that no
  variable covers in such snippets next to the inventory.
* Your own template for a file: `cassandra_config_template_overrides`, e.g.
  `{cassandra-env.sh: "{{ inventory_dir }}/templates/cassandra-env.sh.j2"}`
  (an absolute path on the controller). The role renders it instead of its
  own, with the same variables, and handles the file as its own: owner and
  mode, the diff (masked) and the question, `--check`, the report, and the
  restart `apply_config` does for a changed file. Prefer the variables, which
  follow the role's templates when they change; an override is yours to keep
  up with new Cassandra releases (the `upgrade` playbook renders it for the
  new series too, and says so: update it first). The playbooks read the
  variables, not your files: a cluster name, port, seeds or token count
  written in your template rather than taken from its variable leaves them
  acting on the variable's value.

Testing
-------

The molecule scenario renders every file of every series with defaults
only and checks it line for line against the stock files in
`molecule/default/files/stock-<version>/`, then renders them again with
overrides and checks the changed lines.

Adding a Cassandra version
--------------------------

Templates are generated from the stock files by `tools/gen_templates.py`
(repo root), which fails if a line it replaces is missing or duplicated in
the new version. The 5.0 `cassandra.yaml.j2` is the hand-checked reference;
other series derive theirs from it and print the defaults to add:

    python3 tools/gen_templates.py 5.0 <cassandra-5.0.x>/conf roles/cassandra_config/templates/5.0
    python3 tools/gen_templates.py 4.1 <cassandra-4.1.x>/conf roles/cassandra_config/templates/4.1 <cassandra-5.0.x>/conf/cassandra.yaml

A new series also needs its file list in `vars/main.yml`. The full procedure
(stock fixtures, defaults, argument specs, template release) is in
`tools/README.md`.

Dependencies
------------

None. Expects Cassandra to be installed (`cassandra_install`).

Example Playbook
----------------

    - hosts: cassandra
      become: true
      vars:
        cassandra_version: 50x  # the same series for all the roles
      roles:
        - community.cassandra.cassandra_repository
        - community.cassandra.cassandra_install
        - community.cassandra.cassandra_linux
        - community.cassandra.cassandra_config

Multi-node, with authentication; per-node values go in host_vars:

    # group_vars/cassandra.yml
    cassandra_cluster_name: "Prod Cluster"
    cassandra_seeds: "10.0.0.1:7000,10.0.0.2:7000"
    cassandra_endpoint_snitch: GossipingPropertyFileSnitch
    cassandra_authenticator: PasswordAuthenticator
    cassandra_authorizer: CassandraAuthorizer
    cassandra_heap_size: 8G

    # host_vars/10.0.0.1.yml
    cassandra_listen_address: 10.0.0.1
    cassandra_rpc_address: 10.0.0.1
    cassandra_dc: dc1
    cassandra_rack: rack1

License
-------

BSD

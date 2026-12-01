# Copyright: Contributors to the community.cassandra collection
# GNU General Public License v3.0+ (see COPYING or https://www.gnu.org/licenses/gpl-3.0.txt)
"""The import (import_cluster): the files it writes, and the ones an earlier import wrote.

The secrets of the hand edits (each in a variable of its own, in secrets.yml), import_keep_hand_edits (the parts of
a node kept as the node has them), the group_vars and host_vars files (the variables grouped by subject, a value
that looks like a template written !unsafe), the first line naming the cluster, and the inventory dir's files of
an earlier import (to remove, keep or replace).

Filters (plugins/filter/cassandra_import.py names the filters):
cassandra_import_kept_last: the inventory dir's files -> the parts the last
    import kept as each node had them.
cassandra_import_keep_parts: import_keep_hand_edits -> the parts it names.
cassandra_inventory_files: cassandra_inventory_layout's layout -> the files to
    write, passwords apart, variables grouped by subject.
cassandra_inventory_generated: a file's content -> the same with the import's
    first line (naming the cluster).
cassandra_inventory_diff: the files to write -> their --diff, secrets masked.
cassandra_leading_comments: a file's text -> its lines before the first line
    of data (what tells an earlier import's file).
cassandra_inventory_file_heads: the inventory dir's files as read -> what of
    each one tells whose it is (no value of a variables file).
cassandra_inventory_leftovers: the inventory dir's files -> the ones of an
    earlier import to remove, keep or replace, and the conflicts with others.
cassandra_import_conflicts_stop: those conflicts -> the STOPPED screen, its
    WAY OUT.
cassandra_import_clusters_stop: the clusters of an inventory, none named ->
    the STOPPED screen before any node is read.
cassandra_import_rings_stop: given nodes not in the first one's ring -> the
    STOPPED screen.
cassandra_inventory_same_secret: a vaulted file, a content -> whether writing
    it again would only change its encryption.
cassandra_inventory_own_values: the inventory dir's vars files -> values an
    earlier import of this cluster wrote (the CQL login).
cassandra_import_kept_ansible_host: the import's nodes -> the same, without the
    ansible_host the inventory already there does without.
cassandra_inventory_restyled: the inventory dir's files -> the import's own
    written in an earlier release's layout (written again once).
"""

from __future__ import absolute_import, division, print_function
__metaclass__ = type

import base64
import functools
import json
import os
import re
from collections import namedtuple

import yaml

from ansible.errors import AnsibleFilterError
from ansible.module_utils.common.text.converters import to_bytes, to_text
from ansible.module_utils.parsing.convert_bool import boolean
from ansible_collections.community.cassandra.plugins.filter.cassandra_repository_import import SERIES_TOKEN
from ansible_collections.community.cassandra.plugins.plugin_utils import cassandra_config_read as config_read
from ansible_collections.community.cassandra.plugins.plugin_utils import cassandra_secrets
from ansible_collections.community.cassandra.plugins.plugin_utils.cassandra_output import (
    NAMED_MOST, command, extra_var, fit, import_dir_default, is_import_dir_default, path_from, plural, range_rows,
    same_sources, table)
from ansible_collections.community.cassandra.plugins.plugin_utils.cassandra_import_read import (
    APPENDERS, ENV_END, LOGBACK_END)
from ansible_collections.community.cassandra.plugins.plugin_utils.cassandra_import_common import (
    HOSTNAME, IMPORTED, IPV4, KEEP, ROLE, SERIES, SET_UP_BY_THE_ROLES, values_hidden)


# the config files cassandra_config writes, the JMX users' too (import_keep_hand_edits names some)
CONFIG_FILE = re.compile(r"^(cassandra[.]yaml|cassandra-env[.]sh|jvm[0-9]*-server[.]options|cassandra-rackdc[.]properties"
                         r"|logback[.]xml|jmxremote[.](?:password|access))$")
# The lists of lines the import fills from the hand edits a node has (cassandra-env.sh, logback.xml, the JVM
# options files): a secret in one of them goes to secrets.yml in a variable of its own, the line refers to it
SECRET_LISTS = ((ENV_END, "cassandra-env.sh"), (LOGBACK_END, "logback.xml"), (APPENDERS, "logback.xml:appenders"),
                ("cassandra_jvm_extra_options", "jvm-server.options"), ("cassandra_jvm8_extra_options", "jvm8-server.options"),
                ("cassandra_jvm11_extra_options", "jvm11-server.options"),
                ("cassandra_jvm17_extra_options", "jvm17-server.options"))
SECRET_VAR = "cassandra_secret_"
SECRET_FILES = {"cassandra-env.sh": "env", "logback.xml": "logback", "logback.xml:appenders": "logback_appenders",
                "jvm-server.options": "jvm",
                "jvm8-server.options": "jvm8", "jvm11-server.options": "jvm11", "jvm17-server.options": "jvm17"}
SECRET_NAME = re.compile(cassandra_secrets.SECRET_NAME)
# a secret's name and the variable it went to (removed to tell whether a line holds another secret)
SECRET_MOVED_REF = re.compile(r"\{\{ (%s\w+) \}\}" % SECRET_VAR)
# the note of the lines carried (cassandra_import_nodes)
CARRIED = "hand edits carried into the inventory: "
SECRET_MOVED = re.compile(cassandra_secrets.SECRET_NAME + r"[\"']?\{\{ %s\w+ \}\}[\"']?" % SECRET_VAR)


def _quoted_at(line, at):
    """The shell quote open at line[at] (' or "), else ''."""
    quote, i = "", 0
    while i < at:
        c = line[i]
        if quote == "'":
            quote = "" if c == "'" else quote
        elif c == "\\":
            i += 1
        elif c in "'\"" and (not quote or c == quote):
            quote = "" if quote else c
        i += 1
    return quote


def _secret_span(line, at, kind):
    """(start, end) of the value of the secret whose name ends at line[at], None when it cannot be told whole (it
    then stays in its line, the line's list goes to secrets.yml as a whole). kind: sh, xml or options."""
    if kind == "options":  # a JVM option: up to the next blank, as bin/cassandra splits them
        end = re.match(r"\S*", line[at:]).end()
        return (at, at + end) if end else None
    quote = _quoted_at(line, at) if kind == "sh" else ""
    if not quote and line[at:at + 1] in ("'", '"'):  # the value quoted: what is inside
        close = line.find(line[at], at + 1)
        inner = line[at + 1:close] if close > 0 else ""
        after = line[close + 1:close + 2] if close > 0 else "x"
        if not inner or (kind == "sh" and (line[at] == '"' and re.search(r"[$`\\]", inner) or after not in ("", " ", "\t", ";"))):
            return None
        return (at + 1, close)
    stop = {"": r"[^\s\"'$`\\;|&<>()]*", '"': r"[^\s\"$`\\]*", "'": r"[^\s']*"}[quote] if kind == "sh" else r"[^\s<>\"']*"
    end = at + re.match(stop, line[at:]).end()
    ends = {"": ("", " ", "\t", ";"), '"': ("", " ", "\t", '"'), "'": ("", " ", "\t", "'")}[quote] if kind == "sh" \
        else ("", " ", "\t", "/", ">")
    if end == at or line[end:end + 1] not in ends:
        return None
    return (at, end)


def _secret_var(name, value, taken, file_name):
    """The variable for the secret `name` (KEYSTORE_PASSWORD, -Djavax.net.ssl.keyStorePassword) of a file's lines:
    the file's short name and its name as a variable's (cassandra_secret_env_keystore_password), a number after
    it when another value of that file already took it (the same on every node that has the same lines)."""
    base = SECRET_VAR + SECRET_FILES[file_name] + "_" + (re.sub(r"[^a-z0-9]+", "_", re.sub(r"^-D|^-+", "", name).lower()).strip("_") or "value")
    var, n = base, 1
    while var in taken and taken[var] != value:
        n += 1
        var = "%s_%d" % (base, n)
    taken[var] = value
    return var


# a URL's password with one of these is not taken out of its line (the line goes to secrets.yml whole; a / or a
# quote: USERINFO took it to the last @ of its word, maybe further than the password)
URL_PASSWORD_UNSAFE = re.compile(r"[\s'\"{}<>\\$`;&|()?#/]")


def _take_secrets(values, kind, taken, file_name, own=()):
    """A list of lines -> (the lines, each secret in them replaced by a reference to its variable, {variable:
    (its name in the line, value)}, the lines made so). A line is left as it is (its list then goes to secrets.yml
    whole) when it has a template mark ({{), a secret that cannot be told whole, one whose value the masking of
    the output would take further (a word after it: part of the secret?), or when the line made would be the text
    of one of the node's own lines (own: never two lines alike, one a template, the other not)."""
    lines, made, moved = [], [], {}
    for line in values:
        if not isinstance(line, str) or TEMPLATE_MARK.search(line):
            lines.append(line)
            continue
        spans, pos = [], 0
        for m in SECRET_NAME.finditer(line):
            if m.start() < pos:
                continue
            span = None if re.search(r"\s$", m.group(1)) else _secret_span(line, m.end(), kind)
            shown = cassandra_secrets.SECRET_VALUE.match(line, m.start())
            # (shown: the value as the output masks it; only quotes, blanks or a ; may be left after the one taken)
            if span is None or (shown and not re.fullmatch(r"[\s\"';]*", line[span[1]:shown.end(2)])):
                spans = None
                break
            spans.append((re.sub(r"[\"'\s:=]+$", "", m.group(1)), span))
            pos = span[1]
        urls = list(cassandra_secrets.USERINFO.finditer(line))
        if spans is not None and [m for m in urls if URL_PASSWORD_UNSAFE.search(m.group("password"))]:
            spans = None  # a quote, a brace...: where the password ends is not sure, the line stays whole
        if spans is not None:  # a URL's password (scheme://user:password@host), named by its user
            spans = sorted(spans + [("%s_password" % m.group("user"), m.span("password")) for m in urls
                                    if not [s for s in spans if s[1][0] < m.end("password") and m.start("password") < s[1][1]]],
                           key=lambda s: s[1][0])
        if not spans:
            lines.append(line)
            continue
        parts, pos, refs, mine = [], 0, {}, dict(taken)
        for name, (start, end) in spans:
            var = _secret_var(name, line[start:end], mine, file_name)
            refs[var] = (name, line[start:end])
            parts += [line[pos:start], "{{ %s }}" % var]
            pos = end
        new = "".join(parts) + line[pos:]
        if new in own or _secret_words(SECRET_MOVED_REF.sub("", SECRET_MOVED.sub("", new))):
            lines.append(line)
            continue
        taken.update(mine)
        lines.append(new)
        made.append(new)
        moved.update(refs)
    return lines, moved, made


def _secret_words(text):
    """True when text may still hold a secret: a word of a secret's name (not a file's or a path's: the JMX
    password file), -pw or --password, whatever the masking of the output reads in it (a logback
    <property name="dbPassword" value="..."/>)."""
    text = re.sub(r"(?i)[\w.-]*(?:password|passwd|secret)[\w.-]*[._-](?:file|path)\b", "", text)
    return bool(cassandra_secrets.SECRET_WORD.search(text) or re.search(r"(?:^|[\s\"'=])(?:-pw|--password)\b", text)
                or cassandra_secrets.mask(text) != text)


def list_secret(key, value, trusted=()):
    """True when a variable goes to secrets.yml: as the output masks it (cassandra_secrets.hidden), the lines of
    the lists of SECRET_LISTS a secret word too; the secrets the import moved out of its own lines (trusted)
    left out."""
    if key in dict(SECRET_LISTS) and isinstance(value, list):
        return any(_secret_words(SECRET_MOVED_REF.sub("", SECRET_MOVED.sub("", v)) if v in trusted else v) for v in value if isinstance(v, str))
    return cassandra_secrets.hidden(key, value)


def move_secrets(variables):
    """The secrets of the lists of lines a node's variables have (SECRET_LISTS) moved to variables of their own
    (in secrets.yml): (the variables, the lines that refer to them, report lines)."""
    variables, taken, trusted, said = dict(variables), {}, [], []
    own = set(line for key, dummy in SECRET_LISTS for line in variables.get(key) or []
              if isinstance(line, str) and TEMPLATE_MARK.search(line))
    for key, name in SECRET_LISTS:
        if not isinstance(variables.get(key), list):
            continue
        kind = "sh" if name.endswith(".sh") else "xml" if name.startswith("logback.xml") else "options"
        lines, moved, made = _take_secrets(variables[key], kind, taken, name, own)
        if moved:
            variables[key] = lines
            variables.update((var, value) for var, (dummy, value) in moved.items())
            trusted += made
            said += ["%s: %s=%s moved to secrets.yml as %s, which %s refers to" % (
                name, setting, cassandra_secrets.MASK, var, "its snippet" if key in dict(SNIPPET_LISTS) else key)
                for var, (setting, dummy) in sorted(moved.items())]
    return variables, trusted, said


# The parts of a node import_keep_hand_edits keeps as the node has them (besides config files): {part: the values that
# leave it so}, the finest switch of each (os: all of cassandra_linux)
KEPT_PARTS = {
    "os": {"cassandra_linux_manage": False},
    "sysctl": {"cassandra_linux_sysctl": {}},
    "limits": {"cassandra_linux_limits": {}, "cassandra_linux_nproc_all": False},
    "thp": {"cassandra_linux_thp_enabled": "keep", "cassandra_linux_thp_defrag": "keep"},
    "swap": {"cassandra_linux_swap_off": False},
    "timesync": {"cassandra_linux_timesync": False},
    "disks": {"cassandra_data_disk_tuning": False},
    "unit": {"cassandra_service_unit_manage": False},
    "repo": {"cassandra_repository_manage": False},
    "cqlsh": {"cassandra_cqlsh_python_manage": False},
    "firewall": {"cassandra_firewall_manage": False},
}
# what the import writes with them: the parts kept (the next import reads it back)
KEPT_PARTS_VAR = "cassandra_import_kept"
# the variables the import carries for each part (left out when the part is kept as the node has it)
_OS_VARS = {"sysctl": ("cassandra_linux_sysctl", "cassandra_linux_sysctl_file"),
            "limits": ("cassandra_linux_limits", "cassandra_linux_nproc_all"),
            "thp": ("cassandra_linux_thp_enabled", "cassandra_linux_thp_defrag"),
            "swap": ("cassandra_linux_swap_off",),
            "timesync": ("cassandra_linux_timesync", "cassandra_linux_timesync_servers"),
            "disks": ("cassandra_data_readahead_kb", "cassandra_data_scheduler", "cassandra_data_lvm_readahead",
                      "cassandra_data_disk_tuning")}
KEPT_PART_VARS = dict(_OS_VARS, os=tuple(v for names in _OS_VARS.values() for v in names),
                      unit=("cassandra_service_start",), repo=(),
                      cqlsh=("cassandra_cqlsh_source", "cassandra_cqlsh_command"),
                      firewall=("open_ports", "cassandra_firewall_enabled", "cassandra_firewall_port_sources",
                                "cassandra_prometheus_exporter_sources"))
# the finer parts os keeps too
OS_PARTS = tuple(_OS_VARS)
# what each part is, for the report and the stops
KEPT_PART_WORDS = {"os": "the OS settings (kernel, limits, THP, swap, time sync, disks)",
                   "sysctl": "the kernel settings", "limits": "the limits files", "thp": "transparent huge pages",
                   "swap": "swap", "timesync": "time sync", "disks": "the tuning of the data devices",
                   "unit": "the unit (or init script) Cassandra is started by", "repo": "the package repositories",
                   "cqlsh": "cqlsh's Python", "firewall": "the firewall"}


def _keep_names(value):
    """import_keep_hand_edits -> True/False, or [names]."""
    if isinstance(value, str) and value.strip().lower() in ("", "yes", "no", "on", "off", "true", "false", "1", "0"):
        return boolean(value.strip(), strict=False)
    if isinstance(value, str):
        value = re.sub(r"[\[\]'\"]", "", value).split(",")
    if not isinstance(value, (list, tuple)):
        return boolean(value, strict=False)
    names = [str(v).strip() for v in value if str(v).strip()]
    # (true among parts: every hand-edited config file, with them)
    names = ["true" if n.lower() in ("true", "yes") else n for n in names]
    wrong = [n for n in names if not CONFIG_FILE.match(n) and n not in KEPT_PARTS and n != "true"]
    if wrong:
        raise AnsibleFilterError("import_keep_hand_edits: %s: neither a config file of cassandra_config (cassandra.yaml,"
                                 " cassandra-env.sh, jvm*-server.options, cassandra-rackdc.properties, logback.xml,"
                                 " jmxremote.password, jmxremote.access) nor a part (%s); or true (every hand-edited"
                                 " file), false"
                                 % (", ".join(wrong), ", ".join(KEPT_PARTS)))
    return names


def keep_files_option(value):
    """import_keep_hand_edits: true/false, or the config files and parts to keep (a list, or names separated by
    commas: -e import_keep_hand_edits=logback.xml,os) -> True, or [the config files named]; a name neither a config
    file nor a part (KEPT_PARTS) fails. true keeps the hand-edited config files only."""
    names = _keep_names(value)
    if names is True or names is False:
        return names or []
    return True if "true" in names else [n for n in names if CONFIG_FILE.match(n)]


# the switches an import before rc10 wrote for a part set up another way: {switch: part}
OLD_KEPT_SWITCHES = {"cassandra_linux_manage": "os", "cassandra_service_unit_manage": "unit",
                     "cassandra_repository_manage": "repo", "cassandra_cqlsh_python_manage": "cqlsh",
                     "cassandra_firewall_manage": "firewall"}
# every one of them, and these, on a node it could not read (not a choice: that node is imported now)
_OLD_NOT_READ = ("cassandra_java_set_default", "cassandra_install_tools", "cassandra_install_jemalloc")


def _covered(part, parts):
    """part is kept by parts: named, or a finer part of os."""
    return part in parts or (part in OS_PARTS and "os" in parts)


def keep_option_with(keep_hand_edits, parts):
    """The import_keep_hand_edits value that keeps what this one does and these parts too (in KEPT_PARTS' order)."""
    names = _keep_names(keep_hand_edits)
    names = ["true"] if names is True else [] if names is False else [str(n) for n in names]
    return ",".join(names + [p for p in KEPT_PARTS if p in parts and p not in names])


def cassandra_import_kept_last(texts, keep_hand_edits=False):
    """texts: {path in the inventory: text} of the files there (an earlier import's among them); keep_hand_edits:
    this import's option -> {host: {parts: [the parts the last import left as that node had them (its
    KEPT_PARTS_VAR, or the *_manage: false of an import before rc10 on a node it read, OLD_KEPT_SWITCHES) that this
    one does not name: it imports them (a part is kept only when the run names it, as a file)], again: the option
    that keeps them} or {unreadable: "vaulted", or "not YAML" (written by the import)} (its host_vars main.yml cannot
    be read)}: the report says each."""
    now = keep_parts_option(keep_hand_edits)
    out = {}
    for path, text in sorted((texts or {}).items()):
        m = re.match(r"^host_vars/([^/]+)/main\.yml$", path)
        vaulted = str(text).startswith("$ANSIBLE_VAULT")
        if not m or not (vaulted or IMPORT_MARK in str(text)):
            continue
        try:
            data = {} if vaulted else (yaml.safe_load(text) or {})
        except yaml.YAMLError:
            data = None
        if vaulted or not isinstance(data, dict):
            # (vaulted: whose it is not known, the import vaults secrets.yml alone)
            out[m.group(1)] = {"unreadable": "vaulted" if vaulted else "not YAML"}
            continue
        last = [str(p) for p in data.get(KEPT_PARTS_VAR) or []]
        if KEPT_PARTS_VAR not in data and not all(data.get(k) is False for k in list(OLD_KEPT_SWITCHES) + list(_OLD_NOT_READ)):
            last = [part for k, part in OLD_KEPT_SWITCHES.items() if data.get(k) is False]
        dropped = [p for p in KEPT_PARTS if p in last and not _covered(p, now)]
        if dropped:
            out[m.group(1)] = {"parts": dropped, "again": keep_option_with(keep_hand_edits, now + dropped)}
    return out


def keep_parts_option(value):
    """import_keep_hand_edits -> [the parts named (KEPT_PARTS)], in their order there; true or false: none."""
    names = _keep_names(value)
    return [] if names is True or names is False else [n for n in KEPT_PARTS if n in names]


# The lines the import carries at the end of a file (cassandra-env.sh, logback.xml's <configuration>): written in a
# template piece of their own next to the variables (cassandra_config_template_snippets), not in the inventory's
# YAML: (the list they come in, the file)
SNIPPET_LISTS = ((LOGBACK_END, "logback.xml"), (ENV_END, "cassandra-env.sh"), (APPENDERS, "logback.xml:appenders"))
SNIPPETS = "cassandra_config_template_snippets"


def vars_dir(path):
    """group_vars/x.yml, group_vars/x/y.yml -> group_vars/x (the group or host they are for)."""
    parts = path.split("/")
    return parts[0] + "/" + (os.path.splitext(parts[1])[0] if len(parts) == 2 else parts[1])


# The blocks of a main.yml/secrets.yml, in this order: a key goes to the block
# that lists it, else to the first pattern it matches, else to the block of the
# cassandra_config template that uses it (TEMPLATE_BLOCKS), else to "Other".
# In a block, the listed keys in their order, then the others alphabetically.
BLOCKS = [
    ("Cluster & topology", [
        "cassandra_cluster_name", "cassandra_dc", "cassandra_rack", "cassandra_prefer_local", "cassandra_seeds",
        "cassandra_seed_provider_class_name", "cassandra_endpoint_snitch", "cassandra_num_tokens",
        "cassandra_allocate_tokens_for_local_replication_factor", "cassandra_initial_token", "cassandra_partitioner",
        "cassandra_storage_compatibility_mode"]),
    ("Versions & packages", [
        "cassandra_version", "cassandra_package_version", "cassandra_install_method", "cassandra_packages",
        "cassandra_install_tools", "cassandra_install_jemalloc", "cassandra_package_hold",
        "cassandra_java_version",
        "cassandra_java_home", "cassandra_java_link", "cassandra_java_package", "cassandra_java_tarball", "cassandra_java_tarball_checksum",
        "cassandra_java_tarball_dir", "cassandra_install_java", "cassandra_java_set_default"]),
    ("Directories", [
        "cassandra_conf_dir", "cassandra_rpm_conf_alternative", "cassandra_data_dir", "cassandra_data_file_directories", "cassandra_commitlog_dir",
        "cassandra_hints_dir", "cassandra_saved_caches_dir", "cassandra_cdc_raw_dir", "cassandra_log_dir",
        "cassandra_heap_dump_dir"]),
    ("Account & file owners", [
        "cassandra_user", "cassandra_group", "cassandra_config_user", "cassandra_config_group", "cassandra_config_mode",
        "cassandra_config_public_mode", "cassandra_config_file_permissions"]),
    ("Network & ports", [
        "cassandra_listen_address", "cassandra_broadcast_address", "cassandra_rpc_address",
        "cassandra_broadcast_rpc_address", "cassandra_storage_port", "cassandra_ssl_storage_port",
        "cassandra_start_native_transport", "cassandra_native_transport_port",
        "cassandra_native_transport_allow_older_protocols", "cassandra_rpc_keepalive", "cassandra_internode_compression",
        "cassandra_inter_dc_tcp_nodelay"]),
    ("JMX", [
        "cassandra_jmx_port", "cassandra_local_jmx", "cassandra_jmx_rmi_hostname", "cassandra_jmx_username",
        "cassandra_jmx_password_file", "cassandra_jmx_password", "cassandra_jmx_users"]),
    ("CQL login (the operations that read the replication)", ["cassandra_cql_username", "cassandra_cql_password"]),
    ("JVM & heap (cassandra-env.sh, jvm*-server.options)", [
        "cassandra_heap_size", "cassandra_heap_newsize", "cassandra_heap_in_jvm_options",
        "cassandra_max_direct_memory_size", "cassandra_jvm_gc", "cassandra_jvm_max_gc_pause_millis",
        "cassandra_jvm_g1_heap_region_size", "cassandra_jvm_g1_new_size_percent",
        "cassandra_jvm_g1_rset_updating_pause_time_percent",
        "cassandra_jvm_initiating_heap_occupancy_percent", "cassandra_jvm_cms_initiating_occupancy_fraction",
        "cassandra_jvm_max_tenuring_threshold", "cassandra_jvm_parallel_gc_threads", "cassandra_jvm_conc_gc_threads",
        "cassandra_jvm_extra_options", "cassandra_jvm8_extra_options", "cassandra_jvm11_extra_options",
        "cassandra_jvm17_extra_options"]),
    ("Prometheus exporter (its Java agent)", [
        "cassandra_prometheus_exporter_enabled", "cassandra_prometheus_exporter_version",
        "cassandra_prometheus_exporter_checksum", "cassandra_prometheus_exporter_dir", "cassandra_prometheus_exporter_port",
        "cassandra_prometheus_exporter_address", "cassandra_prometheus_exporter_config_file"]),
    ("Other cassandra.yaml settings", []),
    ("cassandra.yaml settings no variable covers", ["cassandra_extra_settings"]),
    ("Logging (logback.xml)", [
        "cassandra_log_level", "cassandra_log_level_cassandra", "cassandra_debug_log_enabled", "cassandra_log_console",
        "cassandra_log_audit_file", "cassandra_log_audit_dir", "cassandra_log_system_dir", "cassandra_log_debug_dir",
        "cassandra_log_compress", "cassandra_log_audit_compress",
        "cassandra_log_jmx_configurator"]),
    ("Template pieces next to the inventory (hand edits the import carried)", [SNIPPETS]),
    ("Secrets of the lines above (hand edits the import carried)", []),
    ("OS tuning (found on the nodes, for the nodes added later)", [
        "cassandra_linux_sysctl_file", "cassandra_linux_sysctl", "cassandra_linux_limits", "cassandra_linux_nproc_all",
        "cassandra_linux_swap_off", "cassandra_linux_thp_enabled", "cassandra_linux_thp_defrag",
        "cassandra_data_readahead_kb", "cassandra_data_scheduler", "cassandra_data_lvm_readahead",
        "cassandra_linux_timesync", "cassandra_linux_timesync_servers"]),
    ("systemd unit & service", [
        "cassandra_service_restart", "cassandra_service_environment", "cassandra_service_limit_nofile",
        "cassandra_service_limit_nproc", "cassandra_service_limit_memlock", "cassandra_service_limit_as"]),
    ("Medusa", [
        "cassandra_medusa_version", "cassandra_medusa_venv", "cassandra_medusa_link_dir", "cassandra_medusa_profile_d",
        "cassandra_medusa_python", "cassandra_medusa_storage_provider", "cassandra_medusa_bucket_name",
        "cassandra_medusa_region", "cassandra_medusa_host", "cassandra_medusa_port", "cassandra_medusa_base_path",
        "cassandra_medusa_prefix", "cassandra_medusa_key_file", "cassandra_medusa_fqdn"]),
    ("Kept by hand (import_keep_hand_edits): the roles leave these parts as the node has them", [KEPT_PARTS_VAR]),
    ("Left as it is on this node (set up another way)", [k for k in KEEP if k not in SET_UP_BY_THE_ROLES] + [IMPORTED]),
    ("Left as it is on this node (set up by the roles)", list(SET_UP_BY_THE_ROLES)),
    ("Other", []),
]
BLOCK_PATTERNS = [
    (re.compile(r"^%s" % SECRET_VAR), "Secrets of the lines above (hand edits the import carried)"),
    (re.compile(r"^cassandra_medusa_"), "Medusa"),
    (re.compile(r"^cassandra_prometheus_exporter_"), "Prometheus exporter (its Java agent)"),
    (re.compile(r"^cassandra_service_"), "systemd unit & service"),
    (re.compile(r"^cassandra_jmx_"), "JMX"),
    (re.compile(r"^cassandra_java_"), "Versions & packages"),
    (re.compile(r"^cassandra_(?:jvm\d*|heap)_"), "JVM & heap (cassandra-env.sh, jvm*-server.options)"),
    (re.compile(r"^cassandra_\w+_(?:dir|directory|directories)$"), "Directories"),
    (re.compile(r"^cassandra_\w+_(?:address|port)$"), "Network & ports"),
]
# Values a role writes in their order (a file written whole, the audit logger's parameters): their mappings not sorted
KEEP_ORDER = ("cassandra_linux_limits", "cassandra_audit_logger_parameters")
TEMPLATE_BLOCKS = [("cassandra.yaml", "Other cassandra.yaml settings"), ("logback.xml", "Logging (logback.xml)")]


@functools.lru_cache(maxsize=None)
def template_vars(name):
    """The variables a cassandra_config template uses, whatever the series."""
    used = set()
    for series in SERIES.values():
        path = os.path.join(ROLE, "templates", series, name + ".j2")
        if os.path.exists(path):
            with open(path, encoding="utf-8") as f:
                used.update(re.findall(r"\b(cassandra_\w+)", f.read()))
    return frozenset(used)


def block_title(key):
    for title, keys in BLOCKS:
        if key in keys:
            return title
    for regex, title in BLOCK_PATTERNS:
        if regex.search(key):
            return title
    for name, title in TEMPLATE_BLOCKS:
        if key in template_vars(name):
            return title
    return "Other"


try:  # ansible-core 2.19+ templates trusted strings only: a filter's output is used as it is
    from ansible.template import trust_as_template  # noqa: F401 pylint: disable=unused-import

    def _as_is(value):
        return value
except ImportError:  # before, any string not marked unsafe is templated again where it is used (a loop's item)
    from ansible.utils.unsafe_proxy import wrap_var as _as_is


class Unsafe(str):
    """A value read from a node that looks like a template (a password with
    {{, {% or {#): written !unsafe, so Ansible uses it as it is."""


class VaultRef(str):
    """In main.yml, where a secret was: "{{ vault_<...> }}", the variable of secrets.yml that holds its value."""


class Dumper(yaml.SafeDumper):
    """The YAML of every file the import writes: a list indented under its key, as by hand ("seeds:\n  - a")."""

    def increase_indent(self, flow=False, indentless=False):
        return super(Dumper, self).increase_indent(flow, False)


Dumper.add_representer(Unsafe, lambda dumper, value: dumper.represent_scalar("!unsafe", str(value), style="'"))
Dumper.add_representer(VaultRef, lambda dumper, value: dumper.represent_scalar("tag:yaml.org,2002:str", str(value),
                                                                               style='"'))
TEMPLATE_MARK = re.compile(r"\{\{|\{%|\{#")


def to_yaml(data, sort_keys=True):
    """data as the import writes it (Dumper): a long value on one line, never folded over several."""
    return yaml.dump(data, Dumper=Dumper, default_flow_style=False, sort_keys=sort_keys, allow_unicode=True,
                     width=1 << 16)


def cassandra_inventory_yaml(data):
    """The hosts file's data -> its YAML, keys in their order, as the import writes every file (Dumper)."""
    return _as_is(to_yaml(_plain(data), sort_keys=False))


def _plain(value):
    """value with plain types only: Ansible hands filters str subclasses
    (AnsibleUnsafeText, whose str() is itself), which yaml.safe_dump rejects."""
    if isinstance(value, dict):
        return dict((_plain(k), _plain(v)) for k, v in value.items())
    if isinstance(value, (list, tuple, set, frozenset)):
        return [_plain(v) for v in value]
    if isinstance(value, bytes):
        return bytes.decode(value, "utf-8", "surrogateescape")
    if isinstance(value, str):
        return "".join([value])  # a copy as a str (str() of AnsibleUnsafeText is itself)
    if isinstance(value, bool) or value is None:
        return value
    if isinstance(value, int):
        return int(value)
    if isinstance(value, float):
        return float(value)
    return value


def _unsafe(value, trusted=()):
    """trusted: the lines the import made that refer to a secret's variable (written as templates)."""
    if isinstance(value, dict):
        return dict((k, _unsafe(v, trusted)) for k, v in value.items())
    if isinstance(value, list):
        return [_unsafe(v, trusted) for v in value]
    if isinstance(value, str) and TEMPLATE_MARK.search(value) and value not in (IPV4, HOSTNAME) and value not in trusted:
        return Unsafe(value)
    return value


def _written_values(variables, templates=None, trusted=()):
    """variables as the import writes them: plain types, a value that looks like a template !unsafe (Unsafe) but
    the import's own templates: templates ({key: the import's template of the nodes' names}), trusted (see
    _unsafe), a mirror URL naming the series."""
    data = _unsafe(json.loads(json.dumps(variables, default=str)), frozenset(trusted))
    for key, template in (templates or {}).items():
        if variables.get(key) == template:
            data[key] = _plain(template)
    # a mirror URL that names the series (cassandra_repository_import): written as a template, not !unsafe
    url = data.get("cassandra_install_url")
    if isinstance(url, str) and not isinstance(url, Unsafe) and SERIES_TOKEN in url:
        data["cassandra_install_url"] = _plain(url.replace(SERIES_TOKEN, "{{ cassandra_version }}"))
    return data


def _vars_yaml(data, given=(), owners=None):
    """data (_written_values') as YAML, grouped by subject (BLOCKS): a comment line per block, a blank line between
    blocks. Each key is dumped on its own, the same way a whole dict would be (same values and quoting). given: the
    variables your files set (no note asks for one of them); owners: {vault_ variable: the variable whose secret it
    holds}, in that variable's block and place."""
    owners = owners or {}
    grouped = {}
    for key in data:
        grouped.setdefault(block_title(owners.get(key, key)), []).append(key)
    out = []
    for title, order in BLOCKS:
        keys = grouped.get(title)
        if not keys:
            continue
        keys.sort(key=lambda k: (order.index(owners.get(k, k)) if owners.get(k, k) in order else len(order),
                                 owners.get(k, k), k))
        dumped = [to_yaml({k: data[k]}, sort_keys=k not in KEEP_ORDER) + _note(k, data[k], given) for k in keys]
        out.append("# %s\n" % title + "".join(dumped))
    return "\n".join(out)


# What the nodes can't tell, written under the variable that needs it: (the variable it asks for, the note)
NOTES = {
    ("cassandra_install_method", "packages"): ("cassandra_install_url", (
        "# TODO: cassandra_install_url: the directory of the package files, for new nodes (not read from the nodes)\n")),
}


def _note(key, value, given=()):
    """The note under key's value, '' when none or when your files set the variable it asks for (given)."""
    asked, note = NOTES.get((key, value), (None, "")) if isinstance(value, str) else (None, "")
    return "" if asked in given else note


# The variables of secrets.yml: vault_<the variable>[_<where in its value>], each the value of one secret, which
# main.yml refers to where it was ("{{ vault_... }}")
VAULT = "vault_"
VAULT_REF = re.compile(r"^\{\{\s*(%s\w+)\s*\}\}$" % VAULT)


def _vault_part(text):
    """A part of a vault_ name: text in lower case, each run of other characters than a-z and 0-9 as one _."""
    return re.sub(r"[^a-z0-9]+", "_", str(text).lower()).strip("_") or "x"


def _item_parts(items):
    """A list's items -> the part of a vault_ name for each: their names when each has one of its own (a JMX
    user's), else their places (1, 2...)."""
    names = [_vault_part(i["name"]) if isinstance(i, dict) and isinstance(i.get("name"), str) and i["name"] else ""
             for i in items]
    if all(names) and len(set(names)) == len(names):
        return names
    return [str(n) for n in range(1, len(items) + 1)]


def _retyped(value):
    """True when value, given through a template ("{{ vault_... }}"), would not come back as it is: a text
    ansible-core before 2.19 reads again as another type (True, False, one starting with [ or {)."""
    return isinstance(value, str) and (value in ("True", "False") or value.startswith(("[", "{")))


def _to_vault(value, parts, secrets, taken=()):
    """value put in secrets under its vault_ name (parts: where it is; not one of taken, a name your files use) ->
    the reference to it."""
    name = base = VAULT + "_".join(_vault_part(p) for p in parts)
    n = 1
    while name in secrets or name in taken:  # (two places whose names read the same; yours: it would win)
        n += 1
        name = "%s_%d" % (base, n)
    secrets[name] = value
    return VaultRef("{{ %s }}" % name)


def _vault_split(key, value, parts, secrets, is_secret, taken=()):
    """key's value with each secret in it moved to secrets ({vault_ name: value}), a reference to it in its place:
    a mapping's values and a list's items looked into one by one (is_secret(key, value): as
    cassandra_secrets.hidden), a list with a secret's name or a value of one piece moved whole."""
    if isinstance(value, dict):
        return dict((k, _vault_split(k, v, parts + [k], secrets, cassandra_secrets.hidden, taken)
                     if cassandra_secrets.hidden("" if cassandra_secrets.file_mode(k, v) else str(k), v) else v)
                    for k, v in value.items())
    if isinstance(value, list) and not cassandra_secrets.secret_name(key):
        names = _item_parts(value)
        return [_vault_split(key, v, parts + [names[i]], secrets, is_secret, taken) if is_secret(key, v) else v
                for i, v in enumerate(value)]
    return _to_vault(value, parts, secrets, taken)


def _refs_blank(value):
    """value with the references to secrets.yml as "" (what is left in clear)."""
    if isinstance(value, dict):
        return dict((k, _refs_blank(v)) for k, v in value.items())
    if isinstance(value, list):
        return [_refs_blank(v) for v in value]
    return "" if isinstance(value, VaultRef) else value


def _split_secrets(variables, trusted=(), taken=()):
    """variables -> (main.yml's, secrets.yml's, {vault_ name: the variable it belongs to}): each secret (list_secret)
    moved to secrets.yml as a vault_ variable of its own (not a name of taken: your files'), main.yml keeping the
    variable, in clear but for a reference to each secret ("{{ vault_... }}"). A secret the split would leave in
    clear: the whole value moved. One a reference would not give back as it is (_retyped: a text True, or one
    starting with [ on ansible-core 2.16): the variable whole in secrets.yml, under its own name (no reference)."""
    public, secrets, owners = {}, {}, {}
    for key in sorted(variables):
        value = variables[key]
        if not list_secret(key, value, trusted):
            public[key] = value
            continue
        is_secret = cassandra_secrets.hidden
        if key in dict(SECRET_LISTS) and isinstance(value, list):  # (lines: as list_secret tells a line)
            def is_secret(k, v):
                return list_secret(k, [v], trusted)
        found = dict(secrets)
        kept = _vault_split(key, value, [key], found, is_secret, taken)
        if list_secret(key, _refs_blank(kept), trusted):
            found = dict(secrets)
            kept = _to_vault(value, [key], found, taken)
        if any(_retyped(v) for name, v in found.items() if name not in secrets):
            secrets[key] = value
            owners[key] = key
            continue
        owners.update((name, key) for name in found if name not in secrets)
        secrets, public[key] = found, kept
    return public, secrets, owners


def _chains(hosts):
    """The hosts file's data -> {("group_vars", group) or ("host_vars", host): the groups above it, top down}."""
    out = {}

    def walk(group, chain):
        for host in group.get("hosts") or {}:
            out[("host_vars", host)] = chain
        for child, sub in sorted((group.get("children") or {}).items()):
            out[("group_vars", child)] = chain
            walk(sub or {}, chain + [child])
    walk(hosts.get("all") or {}, [])
    return out


# (no value: a vault_ name no group above holds)
MISSING_VALUE = object()


def _same(key, a, b):
    """The same value of key, type and all (8 is not 8.0, 1 not True), its mappings in the same order too for a
    value written in its order (KEEP_ORDER)."""
    return json.dumps(a, sort_keys=key not in KEEP_ORDER, default=str) == json.dumps(
        b, sort_keys=key not in KEEP_ORDER, default=str)


def _only_other_secrets(public, secrets, owners, above, yours):
    """A host's (or group's) variable with secrets in it whose main.yml text is the one the groups above give it:
    not written again in its main.yml; only its secret values that differ stay, in its secrets.yml, where the
    references resolve for it. e.g. a node whose JMX users differ by one password: host_vars/<node>/secrets.yml
    holds that password alone.
    above: (main.yml's, secrets.yml's) of each group above, top down (None: none written). Not for a variable your
    files set too (one of theirs in between would win). In place."""
    for key in [k for k in public if k not in yours and k in owners.values()]:
        nearest = next((files for files in reversed(above) if files and key in files[0]), None)
        if nearest is None or not _same(key, nearest[0][key], public[key]):
            continue
        del public[key]
        for name in [n for n, owner in owners.items() if owner == key]:
            given = next((files[1][name] for files in reversed(above) if files and name in files[1]), MISSING_VALUE)
            if _same(key, given, secrets[name]):
                del secrets[name]


@values_hidden
def cassandra_inventory_files(layout):
    """layout: cassandra_inventory_layout's -> [{path, content, secret}] for group_vars/<group>/ and
    host_vars/<host>/: main.yml, and secrets.yml for variables named like
    passwords (and extra settings holding one); then the snippets (<file>.snippet.j2).
    e.g. -> [{"path": "group_vars/prod/main.yml", "content": "<its YAML>", "secret": False},
    {"path": "group_vars/prod/secrets.yml", "content": "<its YAML>", "secret": True}, ...]."""
    layout = _plain(layout)
    trusted = frozenset(layout.get("trusted") or ())
    yours = frozenset(layout.get("user_keys") or ())
    chains = _chains(layout.get("hosts") or {})
    written = {}  # {(kind, name): (main.yml's, secrets.yml's)}, as written
    files = []
    # (the groups first, top down, then the hosts: each sees the files of the groups above it as written)
    for kind in ("group_vars", "host_vars"):
        for name, variables in sorted(layout[kind].items(), key=lambda i: (len(chains.get((kind, i[0]), [])), i[0])):
            public, secrets, owners = _split_secrets(_written_values(variables, layout.get("templates"), trusted),
                                                     trusted, yours)
            _only_other_secrets(public, secrets, owners, [written.get(("group_vars", g)) for g in
                                                          chains.get((kind, name), [])], yours)
            written[(kind, name)] = (public, secrets)
            for base, data, secret in (("main.yml", public, False), ("secrets.yml", secrets, True)):
                if data:
                    files.append({"path": "%s/%s/%s" % (kind, name, base), "secret": secret,
                                  "content": _as_is(_vars_yaml(data, yours, owners))})
    for path, text in sorted((layout.get("snippets") or {}).items()):
        files.append({"path": path, "secret": False, "content": _as_is(text)})
    return files


# First line of every file the import writes: a re-import replaces or removes
# only the files that start with it (and the vaulted secrets.yml next to one),
# and only those of its own cluster, which the line names
GENERATED = "# Written by community.cassandra.import_cluster for %s: the next import replaces it. Your own settings: other files."
# the line of the releases before it named the cluster
GENERATED_UNNAMED = "# Written by community.cassandra.import_cluster: the next import replaces it. Your own settings: other files."
# what both start with: a file an import wrote
IMPORT_MARK = os.path.commonprefix([GENERATED, GENERATED_UNNAMED])
# (a template's: in a Jinja comment, {# ... #})
_HEADER = re.compile(r"\{?# Written by community[.]cassandra[.]import_cluster(?: for ([^\s:]+))?: ")
OWNABLE = re.compile(r"^(?:group_vars|host_vars)/[^/]+/(?:main\.yml|secrets\.yml|[^/]+\.j2)$")


def cassandra_inventory_generated(content, cluster, path=""):
    """content, cluster (its group), path: the file's (a template, .j2: the line in a Jinja comment, which renders
    nothing) -> content, marked as written by the import of the cluster (GENERATED first).
    e.g. ("x: 1\n", "prod") -> "# Written by community.cassandra.import_cluster for prod: ...\nx: 1\n"."""
    # the templates it holds (a URL's {{ cassandra_version }}, a node's address) written as they are
    if str(path).endswith(".j2"):
        return _as_is("{%s #}\n%s" % (GENERATED % cluster, content))
    return _as_is(GENERATED % cluster + "\n" + content)


_NEWLINE_ENDED = re.compile(r"[^\n]*\n|[^\n]+$")  # a text's lines, each with its "\n"
_LINE_BREAK = re.compile(u"\r\n?|[\x85\u2028\u2029]")  # YAML's other line breaks


def _masked(lines):
    """The lines of an inventory file (their line ends kept), masked by the controller's rule (drift's too)."""
    return [shown + line[len(line.rstrip("\r\n")):] for shown, line in zip(
        cassandra_secrets.mask_lines(line.rstrip("\r\n") for line in lines), lines)]


def cassandra_inventory_diff(files, before, modes, cluster, hosts=None):
    """files (cassandra_inventory_files'), before: {path: text} and modes: {path: mode} of the files there, cluster
    (its group), hosts: {path: text} of the hosts file -> --diff of the ones there that change, in the screens'
    diff format, the secrets masked as drift masks them (Ansible's own diff would show them), a mode that changes said.
    A new file and a secrets.yml (its keys are not all secret names) are not shown."""
    lines = []
    written = [(f["path"], cassandra_inventory_generated(f["content"], cluster, f["path"]))
               for f in files if not f["secret"]] + sorted((hosts or {}).items())
    for path, text in written:
        if path not in modes:
            continue
        if path not in before:
            lines.append("%s: not read (over 1 MB), its diff not shown" % path)
        elif before[path] != text:
            # (each YAML line break a "\n": mask reads the lines YAML reads; headers as the other screens' diffs, the
            # ops callback's colours)
            old, new = (_NEWLINE_ENDED.findall(_LINE_BREAK.sub("\n", t)) for t in (before[path], text))
            body = config_read.diff_lines(path, old, new, _masked)[1].rstrip("\n").split("\n")[2:]
            lines += ["--- %s (now)" % path, "+++ %s (import)" % path] + body if body else [
                "%s: its line ends change" % path]
        if modes[path] != "0644":
            lines.append("%s: mode %s -> 0644" % (path, modes[path]))
    return lines


def written_for(text):
    """The cluster group named by the import's first line of text, '' when the
    line names none (an earlier release), None when text is not the import's."""
    match = _HEADER.match(text or "")
    return (match.group(1) or "") if match else None


def leading_comments(text):
    """text -> the lines of text before its first line of data (comments, blank lines, ---): what tells an earlier
    import's file without its first line, and shows no value. e.g. "# a\n\nx: 1" -> "# a\n"."""
    out = []
    for line in str(text or "").split("\n"):
        if line.strip() and line.strip() != "---" and not line.lstrip().startswith("#"):
            break
        out.append(line)
    return "\n".join(out)


@values_hidden
def cassandra_inventory_file_heads(results, cluster_group):
    """The inventory dir's files as read ([{item: path from the dir, content: base64}]), the cluster's group ->
    {path: what tells whose the file is}: all of a vaulted file (it is decrypted to its first line later), of a file
    outside group_vars and host_vars (an inventory file: its hosts) and of the cluster's group_vars/<group>/main.yml
    (its cluster name); else the import's first line when it has one, else its leading comments (leading_comments).
    No other value of a variables file leaves the task that reads them."""
    heads = {}
    for result in results:
        path = result["item"]
        # (as Ansible's b64decode filter decodes it)
        text = to_text(base64.b64decode(to_bytes(result["content"], errors="surrogate_or_strict")), encoding="utf-8")
        if text.startswith("$ANSIBLE_VAULT") or not re.match("(group|host)_vars/", path) \
                or path == "group_vars/%s/main.yml" % cluster_group:
            heads[path] = text
        elif text.startswith(("# Written by ", "{# Written by ")):
            heads[path] = text.splitlines()[0]
        else:
            heads[path] = leading_comments(text)
    return heads


def old_import(text):
    """True when text, without the import's first line, starts as an import wrote its main.yml or secrets.yml:
    (---, blank lines,) then the comment of one of its blocks, a title of its own as it is (# Cluster & topology,
    # Directories; any case), and nothing else first."""
    titles = set(title.lower() for title, dummy in BLOCKS)
    for line in str(text or "").split("\n"):
        line = line.strip()
        if not line or line == "---":
            continue
        return line.startswith("#") and line[1:].strip().lower() in titles
    return False


def decrypt(text, password):
    """text decrypted with password, or None (no password, another one, damaged)."""
    if not password:
        return None
    try:
        from ansible.parsing.vault import VaultLib, VaultSecret
        return to_text(VaultLib([("default", VaultSecret(to_bytes(password)))]).decrypt(to_bytes(text)))
    except Exception:  # pylint: disable=broad-except  # a wrong password, a damaged file: not decrypted
        return None


class TagsLoader(yaml.SafeLoader):  # pylint: disable=too-many-ancestors
    """A YAML inventory's tags read as nothing (!vault), or as text (!unsafe): only names count here."""


class UserUnsafe(str):
    """A value written !unsafe: its text, not a template."""


TagsLoader.add_multi_constructor("!", lambda loader, suffix, node: None)
TagsLoader.add_constructor("!unsafe", lambda loader, node: UserUnsafe(loader.construct_scalar(node)))


class Vaulted(object):
    """An inline !vault value of the user's: not read."""


class UserLoader(TagsLoader):  # pylint: disable=too-many-ancestors
    pass


UserLoader.add_constructor("!vault", lambda loader, node: Vaulted())
# the files Ansible reads as inventory in a dir (not its own ignored extensions), other than YAML: INI
_INVENTORY_IGNORED = re.compile(r"(\.(pyc|pyo|swp|bak|rpm|md|txt|rst|orig|cfg|retry)|~)$")
_INI_GROUP = re.compile(r"^\[([^:\]\s]+)(?::(\w+))?\]\s*(?:#.*)?$")  # a section, as Ansible's ini plugin reads it


def _inventory_names(data):
    """A YAML inventory (parsed) -> (its groups but all, its hosts)."""
    groups, hosts, seen = set(), set(), set()

    def walk(level):
        if not isinstance(level, dict) or id(level) in seen:  # an anchor that loops back
            return
        seen.add(id(level))
        for name, group in level.items():
            groups.add(name)
            if isinstance(group, dict):
                hosts.update(group["hosts"] if isinstance(group.get("hosts"), dict) else {})
                walk(group.get("children"))
    walk(data)
    groups.difference_update(["all", "ungrouped"])
    return groups, hosts


def _yaml_names(text):
    """A YAML inventory's text -> (its groups but all, its hosts); none when it does not parse."""
    try:
        return _inventory_names(yaml.load(text, Loader=TagsLoader))  # nosec B506: the loader builds no object
    except yaml.YAMLError:
        return set(), set()


def _defined_groups(level, seen=None):
    """The groups a YAML inventory gives hosts, children or vars (not those it only names as a child)."""
    seen = set() if seen is None else seen
    out = set()
    if not isinstance(level, dict) or id(level) in seen:  # an anchor that loops back
        return out
    seen.add(id(level))
    for name, group in level.items():
        if isinstance(group, dict):
            if any(group.get(k) for k in ("hosts", "children", "vars")):
                out.add(name)
            out |= _defined_groups(group.get("children"), seen)
    return out


def _ini_groups(text):
    """The sections of an INI inventory with something in them, as Ansible's ini plugin reads them."""
    out, section = set(), None
    for line in text.splitlines():
        line = line.strip()
        match = _INI_GROUP.match(line)
        if match:
            section = match.group(1)
        elif section and line and not line.startswith((";", "#")):
            out.add(section)
    return out


def _own_names(path, text):
    """An inventory file of the user's -> the groups it gives hosts, children or vars: as Ansible reads it, JSON
    or YAML (a .yml, .yaml, .json or no extension), else INI."""
    data = None
    if os.path.splitext(path)[1] in ("", ".yml", ".yaml", ".json"):
        try:
            data = json.loads(text)
        except ValueError:
            try:
                data = yaml.load(text, Loader=TagsLoader)  # nosec B506: the loader builds no object
            except yaml.YAMLError:
                data = None
    groups = _defined_groups(data) if isinstance(data, dict) else _ini_groups(text)
    return groups - set(["all", "ungrouped"]), set()


def _cluster_tree(text, cluster):
    """True when a YAML inventory holds the group cluster alone (and what is under it): this cluster's hosts file,
    without the import's first line (from before that line, or edited by hand)."""
    try:
        data = yaml.load(text, Loader=TagsLoader)  # nosec B506: the loader builds no object
    except yaml.YAMLError:
        return False
    if isinstance(data, dict) and list(data) == ["all"] and isinstance(data["all"], dict) and list(data["all"]) == ["children"]:
        data = data["all"]["children"]
    return isinstance(data, dict) and list(data) == [cluster] and isinstance(data[cluster], dict)


def _clusters_groups(text, cluster):
    """True when the groups of a YAML inventory are all this cluster's (its group, <cluster group>_...)."""
    groups, dummy = _yaml_names(text)
    return bool(groups) and all(g == cluster or g.startswith(cluster + "_") for g in groups)


def _file_header(path, text, password, old_layout):
    """The cluster a file's first line names (a vaulted one: once decrypted with password), "" for an earlier
    release's file without that line laid out as the import writes it (its path added to old_layout), None for
    none -> the cluster's name, "" or None."""
    if text is not None and text.startswith("$ANSIBLE_VAULT"):  # the import's only if it decrypts to its line
        text = decrypt(text, password)
    name = written_for(text)
    if name is None and text is not None and OWNABLE.match(path) and vars_dir(path) != "group_vars/all" \
            and old_import(text):
        old_layout.add(path)
        return ""  # an earlier release's, without its first line
    return name


# a conflict's text (after "<path>: "): the hosts file of an import into a dir of its own, which Ansible reads too
OWN_DIR_HOSTS = "an import's hosts file"


def _inventory_files(headers, found, cluster, adopt, old_layout):
    """The inventory files of the dir: the clusters' hosts files (the import's) and the user's own -> (clusters:
    {path: (cluster, its names)}, own: {path: its names}, conflicts)."""
    clusters, own, conflicts = {}, {}, []
    if cluster in ("all", "ungrouped"):
        conflicts.append("cluster group %s (from the cluster name): a group Ansible takes on its own,"
                         " not one cluster's of an inventory dir" % cluster)
    for path, name in sorted(headers.items()):
        if any(p in ("group_vars", "host_vars", "vars_plugins") or p.startswith(".") or _INVENTORY_IGNORED.search(p)
               for p in path.split("/")):
            continue  # not read by Ansible as inventory
        if name is None or path in old_layout and "/" not in path:
            if path == cluster + ".yml" and found[path] is not None and (
                    _cluster_tree(found[path], cluster) or adopt and _clusters_groups(found[path], cluster)):
                clusters[path] = (cluster, _yaml_names(found[path]))  # replaced, the old one kept as <file>.<date>~
            elif found[path] is not None:
                own[path] = _own_names(path, found[path])
        elif "/" in path or (path == "hosts.yml" and name != "hosts"):  # an import into a dir of its own
            conflicts.append("%s: %s%s" % (path, OWN_DIR_HOSTS, " (cluster %s)" % name if name else ""))
        elif path.endswith(".yml"):
            clusters[path] = (name or path[:-len(".yml")], _yaml_names(found[path]))
    return clusters, own, conflicts


def _same_group_conflicts(found, headers, cluster, cluster_name):
    """The same group for another cluster (names that differ only by case or punctuation): the cluster name of
    group_vars/<cluster group>/main.yml (the import's or no one's) -> [conflict]."""
    previous = "group_vars/%s/main.yml" % cluster
    if cluster_name is None or found.get(previous) is None or headers[previous] not in (cluster, "", None):
        return []
    try:
        data = yaml.load(found[previous], Loader=TagsLoader)  # nosec B506: the loader builds no object
    except yaml.YAMLError:
        data = None
    theirs = data.get("cassandra_cluster_name") if isinstance(data, dict) else None
    templated = not isinstance(theirs, UserUnsafe) and re.search(r"\{[{%]", str(theirs))  # the user's: not told
    if theirs is not None and str(theirs) != str(cluster_name) and not templated:
        return ["%s: cluster '%s', not '%s' (two clusters, one group %s)" % (previous, theirs, cluster_name, cluster)]
    return []


# What tells whose a file of the inventory dir is: its first line's cluster (headers), the clusters' hosts files,
# the files laid out as an earlier release wrote them, this cluster's group, the paths this import writes, adopt,
# the groups and hosts it writes (new_names)
_Owners = namedtuple("_Owners", "headers clusters old_layout cluster written adopt new_names")


def _named_by(owners, path, new=False):
    """The clusters whose hosts file names the group or host of a group_vars or host_vars path (new: the
    hosts this import writes count as this cluster's hosts file)."""
    parts = path.split("/")
    if len(parts) < 2 or parts[0] not in ("group_vars", "host_vars"):
        return set()
    item = os.path.splitext(parts[1])[0] if len(parts) == 2 else parts[1]  # group_vars/<group>.yml too
    pick = 0 if parts[0] == "group_vars" else 1
    return set(c for c, names in ([(owners.cluster, owners.new_names)] if new else []) + list(owners.clusters.values())
               if item in names[pick])


def _owner(owners, path):
    """Whose a file is: a cluster's name, "" when not known (an earlier import's), None for no import's."""
    name = owners.headers[path]
    if name or name is None:
        return name
    if path in owners.clusters:  # a hosts file
        return owners.clusters[path][0]
    if "/" not in path:
        return owners.cluster if path in owners.written else ""
    found = _named_by(owners, path)
    if not found and path in owners.old_layout:  # from before the first line (one cluster a dir): the hosts written
        found = _named_by(owners, path, new=True)
    if not found and owners.adopt and (path in owners.written or _named_by(owners, path, new=True)):
        return owners.cluster
    return found.pop() if len(found) == 1 else ""


def _by_owner(owners, paths):
    """The files sorted by whose they are -> (stale, kept, unsure, conflicts: the paths this import writes over
    another's, adoptable: those of them adopt solves)."""
    cluster, written = owners.cluster, owners.written
    stale, kept, unsure, conflicts, adoptable = [], [], [], [], []
    for path in sorted(paths):
        who = _owner(owners, path)
        if path in written:
            if who not in (None, cluster):
                conflicts.append("%s: written for %s" % (path, who) if who
                                 else "%s: written by an earlier import, not known to be %s's" % (path, cluster))
                if not who and not _named_by(owners, path):  # (named by several clusters' hosts files: not solved)
                    adoptable.append(conflicts[-1])
        elif who is None:
            if not _named_by(owners, path) - set([cluster]):  # not in another cluster's group_vars or host_vars
                kept.append(path)
        elif who == cluster:
            (stale if OWNABLE.match(path) else kept).append(path)
        elif who == "":
            unsure.append(path)
    return stale, kept, unsure, conflicts, adoptable


def _shared_names(inventory, clusters, own, found, cluster):
    """The groups and hosts this import writes that another cluster's hosts file or a file of the user's has too ->
    (conflicts, adoptable: those of this cluster's own hosts file of no import)."""
    conflicts, adoptable = [], []
    groups, hosts = _inventory_names(inventory)
    for path, (who, (their_groups, their_hosts)) in sorted(clusters.items()):
        if who != cluster:
            conflicts += ["group %s: in %s too" % (name, path) for name in sorted(groups & their_groups)]
            conflicts += ["%s: in %s too" % (name, path) for name in sorted((hosts & their_hosts) - groups)]
    for path, (their_groups, dummy) in sorted(own.items()):  # a host may be in groups of the user's too
        conflicts += ["group %s: in %s too" % (name, path) for name in sorted(groups & their_groups)]
        if path == cluster + ".yml" and _clusters_groups(found[path] or "", cluster):  # its hosts file
            adoptable += conflicts[len(conflicts) - len(groups & their_groups):]
    return conflicts, adoptable


def cassandra_inventory_leftovers(paths, read, written, cluster, password="", inventory=None, cluster_name=None,
                                  adopt=False):
    """paths: the files in the inventory dir, which holds every cluster, each
    with its <cluster group>.yml (relative paths); read: {path: its first line
    (a vaulted file, and an inventory file: all of it)} for those read;
    written: the paths this import writes; cluster: its cluster group;
    password: the vault password, if any; inventory: the hosts this import
    writes; cluster_name: its cassandra_cluster_name. Returns {'stale': the
    files an earlier import of this cluster wrote that this one does not (to
    remove), 'kept': the files no import wrote (left as they are), 'replaced':
    the files at a path it writes that no import wrote, 'unsure': the files an
    earlier import wrote that may be another cluster's (left as they are),
    'conflicts': why this import would write over another cluster's files, or
    share its hosts or groups}. A file whose first line names no cluster (an
    earlier release) is this cluster's when this cluster's hosts file alone
    names its group or host (for a file without the first line laid out as
    the import writes it: the one there, else the one it writes). A <cluster group>.yml without the import's
    first line that holds this cluster's group alone is its hosts file (an
    earlier release's, or edited by hand). Two clusters whose names make the
    same group (the cassandra_cluster_name of group_vars/<cluster group>/main.yml,
    with the import's first line or none), the user's own inventory files with
    a group of this cluster's, a hosts file of an import into a dir of its own
    (an earlier layout: hosts.yml, at the top or in a subdir) and a cluster
    group all, ungrouped or cassandra are conflicts too. A file without the
    import's first line laid out as the import writes it (old_import: read
    gives its leading comments) is an earlier release's too, replaced with a
    backup. adopt (import_adopt): the files of an earlier import not
    known to be this cluster's, and a <cluster group>.yml of no import, at
    the paths it writes or in its groups' and hosts' dirs, are this
    cluster's (the replaced ones kept as <file>.<date>~); 'adoptable': the
    conflicts it would solve; 'backup': the stale files to keep as
    <file>.<date>~ when removed (known by their layout only, or adopted).
    e.g. -> {"stale": ["host_vars/db9/main.yml"], "kept": ["group_vars/all.yml"], "replaced": [], "unsure": [],
    "conflicts": [], "adoptable": [], "backup": []}."""
    found = dict((p, read.get(p)) for p in paths)
    old_layout = set()
    headers = dict((p, _file_header(p, found.get(p), password, old_layout)) for p in found)
    clusters, own, conflicts = _inventory_files(headers, found, cluster, adopt, old_layout)
    conflicts += _same_group_conflicts(found, headers, cluster, cluster_name)
    new_names = _inventory_names(inventory) if inventory else (set(), set())
    owners = _Owners(headers, clusters, old_layout, cluster, written, adopt, new_names)
    stale, kept, unsure, more, adoptable = _by_owner(owners, found)
    conflicts += more
    if inventory:
        more, more_adoptable = _shared_names(inventory, clusters, own, found, cluster)
        conflicts += more
        adoptable += more_adoptable
    replaced = sorted(p for p in found if p in written and (headers[p] is None or p in old_layout
                                                            or adopt and headers[p] == ""))
    return {"stale": stale, "kept": kept, "replaced": replaced, "unsure": unsure, "conflicts": conflicts,
            "adoptable": adoptable, "backup": sorted(p for p in stale if p in old_layout or adopt and headers[p] == "")}


def cassandra_inventory_same_secret(existing, content, password):
    """existing (a file's text), content, password -> True when existing, a vaulted file, decrypts with password to
    content: written again, it would only change its encryption. e.g. ("$ANSIBLE_VAULT;1.1;AES256...", "x: 1\n",
    "secret") -> True."""
    if not existing or not str(existing).startswith("$ANSIBLE_VAULT"):
        return False
    return decrypt(existing, password) == content


@values_hidden
def cassandra_inventory_own_values(read, cluster_group, keys, password=""):
    """read: {path: text} of the vars files of the inventory dir -> {key: value} of keys as an earlier import of
    this cluster wrote them in its own files of the cluster group (group_vars/<cluster group>/main.yml and
    secrets.yml, with the import's first line naming the group; a vaulted one decrypted with password). What a
    re-import keeps when nothing else gives it (the CQL login: no node gives it).
    e.g. (read, "prod", ["cassandra_cql_username", "cassandra_cql_password"]) -> {"cassandra_cql_username": "admin",
    "cassandra_cql_password": "..."}."""
    out, found = {}, {}
    for name in ("main.yml", "secrets.yml"):
        text = (read or {}).get("group_vars/%s/%s" % (cluster_group, name))
        if text and str(text).startswith("$ANSIBLE_VAULT"):
            text = decrypt(text, password)
        if not text or written_for(text) != cluster_group:
            continue
        try:
            data = yaml.load(text, Loader=TagsLoader) or {}  # nosec B506: the loader builds no object
        except yaml.YAMLError:
            continue
        if isinstance(data, dict):
            found.update(data)
    for k in keys:  # (a value in secrets.yml: main.yml refers to it, "{{ vault_... }}")
        ref = VAULT_REF.match(found[k]) if isinstance(found.get(k), str) else None
        value = found.get(ref.group(1)) if ref else found.get(k)
        if isinstance(value, (str, int)) and not (isinstance(value, str) and VAULT_REF.match(value)):
            out[k] = value
    return out


# a list at its key's indent ("key:\n- a"): the YAML style of an import before 3.0.0-rc4
_OLD_LIST = re.compile(r"^( *)[^\s#-][^\n]*:\n\1- ", re.M)


@values_hidden
def cassandra_inventory_restyled(texts, files, password=""):
    """texts: {path: text} of the inventory dir; files: cassandra_inventory_files' -> the paths of the import's
    files there written in the layout of an import before 3.0.0-rc4 (a list at its key's indent, a secrets.yml
    holding whole variables, and the main.yml next to it), which this one writes again once."""
    out = []
    for f in files:
        text = (texts or {}).get(f["path"])
        if text and str(text).startswith("$ANSIBLE_VAULT"):
            text = decrypt(text, password)
        if not text or not str(text).startswith(IMPORT_MARK) or f["path"].endswith(".j2"):
            continue
        try:
            data = yaml.load(text, Loader=TagsLoader) or {}  # nosec B506: the loader builds no object
        except yaml.YAMLError:
            continue
        new = (yaml.load(f["content"], Loader=TagsLoader) or {}) if f["secret"] else {}  # nosec B506: (as above)
        if _OLD_LIST.search(text) or f["secret"] and isinstance(data, dict) and any(
                not str(k).startswith(VAULT) and k not in new for k in data):
            out.append(f["path"])
    # the main.yml next to a secrets.yml so: it takes the variables, with their references (written again too)
    mains = [os.path.dirname(p) + "/main.yml" for p in out if p.endswith("/secrets.yml")]
    return sorted(set(out) | set(f["path"] for f in files if f["path"] in mains and f["path"] in (texts or {})))


# a host's own vars file, as Ansible reads them: host_vars/<host>.yml, or any file of host_vars/<host>/
_HOST_VARS_FILE = re.compile(r"^host_vars/([^/]+?)(?:[.](?:yml|yaml|json)|/[^/]+[.](?:yml|yaml|json))$")


def _host_entries(data):
    """A YAML inventory (parsed) -> {host: the variables it gives the host itself ({} for none)}."""
    out, seen = {}, set()

    def walk(level):
        if not isinstance(level, dict) or id(level) in seen:  # an anchor that loops back
            return
        seen.add(id(level))
        for group in level.values():
            if isinstance(group, dict):
                for host, variables in (group["hosts"] if isinstance(group.get("hosts"), dict) else {}).items():
                    out.setdefault(host, {}).update(variables if isinstance(variables, dict) else {})
                walk(group.get("children"))
    walk(data)
    return out


@values_hidden
def cassandra_import_kept_ansible_host(nodes, read, hosts_file, cluster_group, names, password=""):
    """nodes: cassandra_import_nodes' -> the same, without ansible_host for the hosts the inventory already there
    reaches without one: the hosts file of this cluster an earlier import wrote (<cluster group>.yml, its first
    line naming the group, or holding that group alone) and the host_vars files there (a vaulted one decrypted
    with password; one that can't be read may set it). What was chosen then (import_set_ansible_host:
    false, or ansible_host taken out by hand) stays; a node new to it gets the import's own choice (its name
    may not be known to the controller).
    read: {path: text} of the inventory dir; hosts_file: the cluster's hosts file there (<cluster group>.yml);
    names: {address: the node's name there} (the layout's). For a
    re-import that is not given import_set_ansible_host.
    e.g. [{"name": "db1", "ansible_host": "10.0.0.1", ...}] -> [{"name": "db1", "ansible_host": "", ...}] when the
    hosts file there gives db1 no ansible_host."""
    text = (read or {}).get(hosts_file)
    if not text or (written_for(text) != cluster_group and not _cluster_tree(text, cluster_group)):
        return nodes
    try:
        hosts = _host_entries(yaml.load(text, Loader=TagsLoader))  # nosec B506: the loader builds no object
    except yaml.YAMLError:
        return nodes
    if not hosts:
        return nodes
    for path, content in sorted((read or {}).items()):
        match = _HOST_VARS_FILE.match(path)
        if not match or match.group(1) not in hosts:
            continue
        if str(content or "").startswith("$ANSIBLE_VAULT"):
            content = decrypt(content, password)
            if content is None:
                hosts[match.group(1)]["ansible_host"] = None  # not read: it may set it
                continue
        try:
            variables = yaml.load(content or "", Loader=TagsLoader)  # nosec B506: the loader builds no object
        except yaml.YAMLError:
            continue
        if isinstance(variables, dict) and "ansible_host" in variables:
            hosts[match.group(1)]["ansible_host"] = variables["ansible_host"]
    without = set(h for h, v in hosts.items() if "ansible_host" not in v)
    out = []
    for n in nodes:
        name = (names or {}).get(n.get("address"), n.get("name"))
        if n.get("ansible_host") and name in without:
            # (its note on the address it was reached at, which ansible_host would replace: not said either)
            n = dict(n, ansible_host="", notes=[x for x in n.get("notes") or [] if not str(x).startswith("reached at ")])
        out.append(n)
    return out


def _clash_ways(key, what):
    """The ways that solve one clash (a row of cassandra_import_conflicts_stop), in the order offered: "group"
    (import_group), "names" (import_host_names), "dir" (a dir of its own)."""
    if what.startswith(OWN_DIR_HOSTS):
        return ["dir"]
    if key.startswith("cluster group "):  # all, ungrouped: Ansible's own groups
        return ["group"]
    if key.startswith(("group ", "group_vars/")) or "cluster '" in what or key.endswith(".yml") and "/" not in key:
        return ["group", "dir"]  # (<group>.yml, the hosts file: its name the group's only)
    if key.startswith("host_vars/") or "/" not in key:  # a host name another has
        return ["names", "dir"]
    return ["group", "dir"]


_WAYS = {"group": ["import this cluster under a group of its own:", "-e import_group=<another name>"],
         "dir": ["import this cluster into a dir of its own (then -i <that dir>):", "-e import_dir=<another dir>"]}


def _subdir_ways(own, import_dir, cwd, live):
    """Hosts files of imports into a dir of their own, all in one subdir of the import dir that is an inventory
    read (live: the run's sources, ansible.cfg's) -> the import into it; [] for any other shape (a hosts.yml: the
    import there would stop on it again)."""
    dirs = set(os.path.dirname(p) for p, owner in own)
    target = os.path.join(str(import_dir), dirs.pop()) if len(dirs) == 1 else ""
    if target and os.path.realpath(target) in live and "hosts.yml" not in [os.path.basename(p) for p, o in own]:
        return [["import into the inventory that holds them:", "-e import_dir=" + path_from(target, cwd)]]
    return []


def cassandra_import_conflicts_stop(leftovers, import_dir, cluster, cwd=None, inventory=None, sources=None,
                                    host_names="hostname", width=79):
    """cassandra_inventory_leftovers' result, the import dir, the cluster group -> the lines of the stop on its
    clashes: the head and why, the import dir, a row per clash (a path there, a group or host name, and what it
    is), "Nothing written.", then the WAY OUT: each way solves every row (never one that stops again, moves the
    files of an inventory in use or leaves group_vars unread): an earlier import's files of no cluster, all of
    them: import_adopt; hosts files of imports into a dir of their own, all in one subdir that is an inventory read:
    see _subdir_ways (inventory: ansible.cfg's, lookup('config', 'DEFAULT_HOST_LIST'), sources: the run's); else the
    ways every row has (another group, other host names than host_names, a dir of its own), or when none, the
    options that together solve them all."""
    conflicts = [str(c) for c in (leftovers or {}).get("conflicts") or []]
    adoptable = list((leftovers or {}).get("adoptable") or [])
    rows = [c.split(": ", 1) if ": " in c else [c, ""] for c in conflicts]
    own = [(p, w) for p, w in rows if w.startswith(OWN_DIR_HOSTS)]
    why = "hosts files of imports into a dir of their own" if len(own) == len(rows) else \
        "files or names it would clash with"
    lines = ["STOPPED  import_cluster  %s" % cluster,
             "  Why:  the import dir holds " + why,
             "  import dir: " + path_from(str(import_dir), cwd)] + table(rows, indent="  ", width=width) + [
                 "  Nothing written."]
    other = [n for n in ("fqdn", "ip", "hostname") if n != host_names]
    known = dict(_WAYS, names=["name its nodes otherwise (or %s):" % other[1], "-e import_host_names=" + other[0]])
    live = set(os.path.realpath(str(d)) for d in list(inventory or []) + list(sources or []))
    if not rows:
        return fit(lines, width)
    if adoptable and len(adoptable) == len(rows):
        ways = [["an earlier import of this cluster wrote them: take them over (each file replaced kept as"
                 " <file>.<date>~):", "-e import_adopt=true"]]
    else:
        ways = _subdir_ways(own, import_dir, cwd, live) if len(own) == len(rows) else []
        each = [_clash_ways(key, what) for key, what in rows]
        common = [w for w in ("group", "names", "dir") if all(w in e for e in each)]
        ways = ways or [known[w] for w in common]
        if not ways:  # no one option solves every row: together
            chosen = []
            for e in each:
                if not set(e) & set(chosen):
                    chosen.append(e[0])
            ways = [["all of these together:"] + [known[w][1] for w in chosen]]
    note = ["(-e import_adopt=true takes over %d of them only)" % len(adoptable)] \
        if adoptable and len(adoptable) < len(rows) else []
    return fit(lines + _ways(ways) + ["  " + n for n in note], width)


def _ways(ways):
    """[[text, line...]] -> the WAY OUT lines: one way on its head's line, else numbered under "WAY OUT  either:"."""
    if len(ways) == 1:
        return ["WAY OUT  " + ways[0][0]] + ["  " + more for more in ways[0][1:]]
    lines = ["WAY OUT  either:"]
    for i, way in enumerate(ways, 1):
        lines += ["  %d. %s" % (i, way[0])] + ["     " + more for more in way[1:]]
    return lines


def _review(check, diff):
    """The run's --check and --diff, said again in a way out's command."""
    return [option for option, on in (("--check", check), ("--diff", diff)) if boolean(on, strict=False)]


def _dir_kept(import_dir, inventory, sources, default_inventory, cwd):
    """The dir the run writes to (import_dir, else its inventory's default) said as -e import_dir in a way out's
    command run with these sources, unless that command writes there without it."""
    where = import_dir or import_dir_default(inventory, default_inventory, cwd)
    if is_import_dir_default(where, sources, cwd, default_inventory):
        return []
    return [extra_var("import_dir", path_from(os.path.expanduser(str(where)), cwd))]


def _reimport_way(inventory, default_inventory, cwd, check, diff, import_dir=None):
    """The way out that re-imports one cluster of the inventory (its files are there: import_force), named by
    CASSANDRA_CLUSTER, with the run's -i (inventory: its sources, left out when they are the configuration's,
    default_inventory), -e import_dir, --check and --diff."""
    extra = ["-e import_force=true"] + _dir_kept(import_dir, inventory, inventory, default_inventory, cwd) \
        + _review(check, diff)
    if default_inventory and same_sources(inventory, default_inventory):
        inventory = None
    return ["re-import one cluster of the inventory, its group in front of the command:",
            "CASSANDRA_CLUSTER=<cluster group> \\",
            "  " + command("import_cluster", inventory=inventory, cwd=cwd, extra=extra)]


def _new_way(text, check, diff, force=False, import_dir=None, inventory=None, default_inventory=None, cwd=None):
    """The way out that gives a node of one cluster (text: what it says), with the run's import_force (force: a
    cluster imported already), the dir it writes to (import_dir, else its inventory's default), --check and --diff."""
    extra = (["-e import_force=true"] if boolean(force, strict=False) else []) \
        + _dir_kept(import_dir, inventory, ["<node>,"], default_inventory, cwd) + _review(check, diff)
    return [text, command("import_cluster", inventory="<node>,", extra=extra)]


def cassandra_import_clusters_stop(clusters, inventory=None, default_inventory=None, cwd=None, check=False,
                                   diff=False, import_dir=None, width=79):
    """[[cluster group, cluster name, hosts]] of an inventory none is named in (lookup
    community.cassandra.cassandra_hosts, clusters=true) -> the STOPPED screen of the import, before any node is
    read: a row per cluster (its group, number of hosts, name), then the WAY OUT: one cluster re-imported (_reimport_way:
    inventory, default_inventory, cwd, check, diff, import_dir: the run's -e import_dir), a new one imported."""
    rows = [[str(group), str(len(hosts)), str(name)] for group, name, hosts in clusters]
    room = max([len("hosts")] + [len(count) for dummy, count, dummy in rows])
    lines = ["STOPPED  import_cluster  no cluster named",
             "  Why:  the inventory holds %s, by their cassandra_cluster_name" % plural(len(rows), "cluster")]
    # (the name last: a long one goes on under itself)
    lines += table([["cluster group", "hosts".rjust(room), "cluster name"]]
                   + [[group, count.rjust(room), name] for group, count, name in rows], indent="  ", width=width)
    lines += ["  Nothing read on the nodes, nothing written."]
    ways = [_reimport_way(inventory, default_inventory, cwd, check, diff, import_dir),
            _new_way("import a new cluster from one of its nodes:", check, diff, import_dir=import_dir,
                     inventory=inventory, default_inventory=default_inventory, cwd=cwd)]
    return fit(lines + _ways(ways), width)


def cassandra_import_rings_stop(apart, first, named=False, inventory=None, default_inventory=None, cwd=None,
                                check=False, diff=False, force=False, files=True, import_dir=None, width=79):
    """The given nodes not in the ring of the first one read (first) -> the STOPPED screen of the import: how many,
    a row per name or range (NAMED_MOST at most, the rest counted), then the WAY OUT: a node of one cluster given
    (force: the run's import_force), and with an inventory of files (files) and no cluster named (named), one
    cluster of it re-imported (_reimport_way: inventory, default_inventory, cwd, check, diff, import_dir: the run's
    -e import_dir)."""
    apart = [str(name) for name in apart or []]
    rows = range_rows(apart, most=NAMED_MOST)
    if len(rows) > NAMED_MOST:
        rows[-1] += " node" if rows[-1] == "and 1 more" else " nodes"  # ("and 8 more nodes": not rows)
    lines = ["STOPPED  import_cluster  nodes of several clusters",
             "  Why:  %s not in the ring of %s" % (plural(len(apart), "given node is", "given nodes are"), first)]
    # (the rows under the Why's text: apart from a long first name wrapped on the next line)
    lines += ["        " + row for row in rows] + ["  Nothing written."]
    ways = [_new_way("give one node of one cluster:", check, diff, force=force, import_dir=import_dir,
                     inventory=inventory, default_inventory=default_inventory, cwd=cwd)]
    if files and not boolean(named, strict=False):
        ways.append(_reimport_way(inventory, default_inventory, cwd, check, diff, import_dir))
    return fit(lines + _ways(ways), width)

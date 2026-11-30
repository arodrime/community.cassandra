"""Turn stock Cassandra conf files into cassandra_config templates.

Usage: python3 tools/gen_templates.py <series> <stock_dir> <templates_out_dir> [<5.0 stock cassandra.yaml>]
  e.g. python3 tools/gen_templates.py 4.1 ~/cassandra-4.1.12/conf roles/cassandra_config/templates/4.1 ~/cassandra-5.0.9/conf/cassandra.yaml

Every template starts with a one-line "Managed by Ansible" comment.
Each rule replaces one exact stock line (asserted unique, so an upstream
version that moved/changed it fails loudly), so rendering with the role
defaults gives back the stock file.

cassandra.yaml: 5.0's template is the hand-checked reference. Other series
are derived from it by YAML path: same line -> same variable; same key with
another stock value -> same variable, version-dependent default; key unknown
to 5.0 -> new cassandra_<key> variable. Defaults to add are printed. A setting
written on a condition is a plain Jinja block ({% if %} its line {% else %}
the stock line {% endif %}, the tags at the start of their lines): it stands
for its stock line; a block without an else adds lines to the line above it.
"""
import os
import re
import sys

import yaml

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "plugins", "plugin_utils"))
import cassandra_template_lines as template_lines  # noqa: E402 (pure Python: the import's own fold)
sys.path.pop(0)
HEADER = "Managed by Ansible (community.cassandra.cassandra_config): change the role variables, not this file."


def header(name):
    return "<!-- %s -->" % HEADER if name.endswith(".xml") else "# " + HEADER


REF_SERIES = "5.0"
# Before the extra settings: the variables of keys the stock cassandra.yaml has no line for, under one header
# (renders nothing at their defaults). (condition, line) each.
DECLARED_HEADER = "# Settings the stock file has no line for (their variables)"
AUTO_BOOTSTRAP = ("cassandra_auto_bootstrap is not none and not cassandra_auto_bootstrap | bool",
                  "auto_bootstrap: {{ (cassandra_auto_bootstrap | bool) | lower }}")
DISK_ACCESS_MODE = ("cassandra_disk_access_mode", "disk_access_mode: {{ cassandra_disk_access_mode }}")  # 5.0 has a line


def declared_tail(settings):
    out = "{%% if %s %%}\n\n%s\n{%% endif %%}\n" % (" or ".join(c for c, dummy in settings), DECLARED_HEADER)
    return out + "".join("{%% if %s %%}\n%s\n{%% endif %%}\n" % (c, line) for c, line in settings)


TAIL_4X = declared_tail([DISK_ACCESS_MODE, AUTO_BOOTSTRAP])
TAIL = {"5.0": declared_tail([AUTO_BOOTSTRAP]), "4.1": TAIL_4X, "4.0": TAIL_4X}
# Ends every cassandra.yaml template (renders nothing when empty)
EXTRA = """{% set _extra = {} %}
{% for key, value in cassandra_extra_settings.items() if key not in _cassandra_config_extra_sections %}
{%   set _ = _extra.update({key: value}) %}
{% endfor %}
{% if _extra %}

# Settings no variable covers (cassandra_extra_settings)
{{ _extra | to_nice_yaml(indent=2) -}}
{% endif %}"""
# The audit logger's line: its parameters (cassandra_audit_logger_parameters) under its entry, then the sub-keys
# cassandra_extra_settings adds to audit_logging_options (_cassandra_config_extra_sections), indented as the
# section's other sub-keys (fixed for each series by section_indent)
AUDIT_LINE = "- class_name: {{ cassandra_audit_logger_class_name }}\n"
REF_TEMPLATE = os.path.join(HERE, "..", "roles", "cassandra_config", "templates", REF_SERIES, "cassandra.yaml.j2")


def opt(var, commented, active, example, off="#"):
    # Commented in stock (with `off`); uncommented with the var's value once it
    # is set, otherwise left as is (stock example value included).
    value = "{{ %s or '%s' }}" % (var, example)
    return (commented, "{{ '' if %s else '%s' }}%s" % (var, off, active.replace("@", value)))


# The heap in the JVM options (cassandra_heap_in_jvm_options): cassandra-env.sh's heap lines stay commented out
IN_ENV = "%s and not (cassandra_heap_in_jvm_options | bool)"
IN_OPTIONS = "(cassandra_heap_in_jvm_options | bool) and %s"


def heap_opt(var, commented, active, example, where):
    # A heap setting written in one place (where: IN_ENV or IN_OPTIONS), else its stock line as it is
    on = where % var
    return (commented, "{{ '' if %s else '#' }}%s" % (on, active.replace("@", "{{ %s if %s else '%s' }}" % (var, on, example))))


# 5.0's jvm-server.options has no heap lines: the heap after its last line, before the extra options
JVM_HEAP_50 = ("{{ ('\\n-Xms' ~ cassandra_heap_size ~ '\\n-Xmx' ~ cassandra_heap_size"
               " ~ (('\\n-Xmn' ~ cassandra_heap_newsize) if cassandra_heap_newsize else ''))"
               " if (cassandra_heap_in_jvm_options | bool) and cassandra_heap_size else '' }}")


def jvm_var(n):
    # cassandra_jvm<n>_<name> overrides cassandra_jvm_<name>
    def var(name):
        return "(cassandra_jvm%s_%s | default(cassandra_jvm_%s))" % (n, name, name)
    return var


def gc_switch(n, gc, lines):
    # Lines of one GC's block: active when this file's GC is `gc`, commented
    # otherwise. (stock, None) keeps the flag; (stock, name) sets its value
    # from cassandra_jvm_<name>; G1's: commented too when that value is ""
    # (stock, None, name): when the value of name is "" (the unlock option of
    # G1NewSizePercent).
    v = jvm_var(n)
    rules = []
    for stock, name, *when in lines:
        flag = stock.lstrip("#")
        on = "'%s'" % flag if name is None else "'%s=' ~ %s" % (flag.split("=")[0], v(name))
        off = stock if stock.startswith("#") else "#" + stock
        cond = "%s == '%s'" % (v("gc"), gc)
        if gc == "G1" and (name or when):
            cond += " and %s | string != ''" % v(name or when[0])
        rules.append((stock, "{{ %s if %s else '%s' }}" % (on, cond, off)))
    return rules


def cms_lines(prefix, parnew=False):
    flags = (["-XX:+UseParNewGC"] if parnew else []) + [
        "-XX:+UseConcMarkSweepGC", "-XX:+CMSParallelRemarkEnabled", "-XX:SurvivorRatio=8",
        "-XX:MaxTenuringThreshold=1", "-XX:CMSInitiatingOccupancyFraction=75", "-XX:+UseCMSInitiatingOccupancyOnly",
        "-XX:CMSWaitDuration=10000", "-XX:+CMSParallelInitialMarkEnabled", "-XX:+CMSEdenChunksRecordAlways",
        "-XX:+CMSClassUnloadingEnabled"]
    return [(prefix + f, "cms_initiating_occupancy_fraction" if "CMSInitiatingOccupancyFraction" in f else None) for f in flags]


G1_50 = [
    ("-XX:+UseG1GC", None), ("-XX:+ParallelRefProcEnabled", None),
    ("-XX:MaxTenuringThreshold=2", "max_tenuring_threshold"), ("-XX:G1HeapRegionSize=16m", "g1_heap_region_size"),
    ("-XX:+UnlockExperimentalVMOptions", None, "g1_new_size_percent"), ("-XX:G1NewSizePercent=50", "g1_new_size_percent"),
    ("-XX:G1RSetUpdatingPauseTimePercent=5", "g1_rset_updating_pause_time_percent"),
    ("-XX:MaxGCPauseMillis=300", "max_gc_pause_millis"),
    ("-XX:InitiatingHeapOccupancyPercent=70", "initiating_heap_occupancy_percent"),
]


def g1_lines_4x(pause, tenuring_and_region):
    lines = [("#-XX:+UseG1GC", None), ("#-XX:+ParallelRefProcEnabled", None)]
    if tenuring_and_region:
        lines += [("#-XX:MaxTenuringThreshold=1", "max_tenuring_threshold"),
                  ("#-XX:G1HeapRegionSize=16m", "g1_heap_region_size")]
    return lines + [("#-XX:G1RSetUpdatingPauseTimePercent=5", "g1_rset_updating_pause_time_percent"),
                    ("#-XX:MaxGCPauseMillis=%s" % pause, "max_gc_pause_millis"),
                    ("#-XX:InitiatingHeapOccupancyPercent=70", "initiating_heap_occupancy_percent")]


def jvm_rules(n, cms, g1):
    return gc_switch(n, "CMS", cms) + gc_switch(n, "G1", g1) + gc_threads_rules(n)


def append_list(var):
    # Suffix for a file's last line: one extra line per list item.
    return "{{ ('\\n' ~ (%s | join('\\n'))) if %s else '' }}" % (var, var)


def append_snippet(var):
    # Suffix of a line: the rendered snippet of cassandra_config_template_snippets (cassandra_config's vars) on the
    # lines after it, '' when none.
    return "{{ ('\\n' ~ %s) if %s else '' }}" % (var, var)


def prepend_snippet(var):
    # Prefix of a line: the rendered snippet of cassandra_config_template_snippets on the lines before it, '' when none.
    return "{{ (%s ~ '\\n') if %s else '' }}" % (var, var)


# The marker line above the lines cassandra-env.sh gets after its last stock line (the AxonOps line, your snippet):
# rendered only when one follows it (a file with neither: the stock one)
ENV_MARKER = ("{{ ('\\n' ~ _cassandra_config_env_marker) if (_cassandra_config_axonops_line or _cassandra_config_snippet_env)"
              " else '' }}")

# The Prometheus exporter's Java agent (cassandra_config's vars), after the extra options of jvm-server.options
JVM_AGENT = "{{ ('\\n' ~ _cassandra_config_jvm_agent) if _cassandra_config_jvm_agent else '' }}"


def last_line(var):
    line = "# The newline in the end of file is intentional"
    return (line, line + append_list(var))


def block_of(name, lines, element):
    """logback.xml: the lines of the <appender> or <logger> named element (commented out or not), from its first
    line to its end tag -> (first, last) indexes; fails when the release has none, or more than one."""
    starts = [i for i, line in enumerate(lines) if re.search(r'<(appender|logger) name="%s"' % re.escape(element), line)]
    assert len(starts) == 1, "%s: <appender/logger name=%r> found %d times (the release moved it?)" % (
        name, element, len(starts))
    first = starts[0]
    if re.search(r"/>\s*(-->)?\s*$", lines[first]):
        return first, first
    last = next((i for i in range(first, len(lines)) if re.search(r"</(appender|logger)>", lines[i])), None)
    assert last is not None, "%s: %r has no end tag" % (name, element)
    return first, last


def in_block(element, old, new):
    """A rule for a stock line unique inside the appender or logger named element (logback.xml)."""
    return (element, old, new)


def zipped(var):
    """The end of a rolled file's name (fileNamePattern): .zip with var on (logback then zips it)."""
    return "{{ '.zip' if %s | bool else '' }}" % var


# the stock audit appender (FileAuditLogger's audit.log) and its logger, commented out: on with cassandra_log_audit_file
AUDIT_ON = "{{ '' if cassandra_log_audit_file | bool else '<!-- ' }}"
AUDIT_OFF = "{{ '' if cassandra_log_audit_file | bool else ' -->' }}"
AUDIT_PATTERN = "<fileNamePattern>${cassandra.logdir}/audit/audit.log.%d{yyyy-MM-dd}.%i.zip</fileNamePattern>"
AUDIT_FILE = [
    in_block("AUDIT", '  <!-- <appender name="AUDIT" class="ch.qos.logback.core.rolling.RollingFileAppender">',
             "  " + AUDIT_ON + '<appender name="AUDIT" class="ch.qos.logback.core.rolling.RollingFileAppender">'),
    in_block("AUDIT", '    <rollingPolicy class="ch.qos.logback.core.rolling.SizeAndTimeBasedRollingPolicy"> -->',
             '    <rollingPolicy class="ch.qos.logback.core.rolling.SizeAndTimeBasedRollingPolicy">' + AUDIT_OFF),
    # its dir (cassandra_log_audit_dir: the log dir's audit/ by default)
    in_block("AUDIT", "    <file>${cassandra.logdir}/audit/audit.log</file>",
             "    <file>{{ cassandra_log_audit_dir }}/audit.log</file>"),
    # (its rolled files zipped with cassandra_log_audit_compress)
    in_block("AUDIT", "      <!-- %s -->" % AUDIT_PATTERN, "      " + AUDIT_ON + AUDIT_PATTERN.replace(
        "${cassandra.logdir}/audit/", "{{ cassandra_log_audit_dir }}/").replace(".%i.zip", ".%i" + zipped(
            "cassandra_log_audit_compress")) + AUDIT_OFF),
    in_block("AUDIT", "      <!-- <maxFileSize>50MB</maxFileSize>",
             "      " + AUDIT_ON + "<maxFileSize>{{ cassandra_log_audit_max_file_size }}</maxFileSize>"),
    in_block("AUDIT", "      <maxHistory>30</maxHistory>", "      <maxHistory>{{ cassandra_log_audit_max_history }}</maxHistory>"),
    in_block("AUDIT", "      <totalSizeCap>5GB</totalSizeCap>",
             "      <totalSizeCap>{{ cassandra_log_audit_total_size_cap }}</totalSizeCap>"),
    in_block("AUDIT", "  </appender> -->", "  </appender>" + AUDIT_OFF),
    in_block("org.apache.cassandra.audit",
             '  <!-- <logger name="org.apache.cassandra.audit" additivity="false" level="INFO">',
             "  " + AUDIT_ON + '<logger name="org.apache.cassandra.audit" additivity="false" level="INFO">'),
    in_block("org.apache.cassandra.audit", "  </logger> -->", "  </logger>" + AUDIT_OFF),
]

# the rotation of system.log and debug.log (the audit's: above), each in its appender
ROTATION = [in_block(appender, "      <%s>%s</%s>" % (tag, stock, tag),
                     "      <%s>{{ cassandra_log_%s_%s }}</%s>" % (tag, kind, var, tag))
            for appender, kind in (("SYSTEMLOG", "system"), ("DEBUGLOG", "debug"))
            for tag, stock, var in (("maxFileSize", "50MB", "max_file_size"), ("maxHistory", "7", "max_history"),
                                    ("totalSizeCap", "5GB", "total_size_cap"))]
# the lowest level system.log takes (cassandra_log_system_level: SYSTEMLOG's ThresholdFilter)
ROTATION += [in_block("SYSTEMLOG", "      <level>INFO</level>", "      <level>{{ cassandra_log_system_level }}</level>")]
# their dir (cassandra_log_system_dir, cassandra_log_debug_dir: the log dir by default), their rolled files zipped with
# cassandra_log_compress
ROTATION += [in_block(appender, "    <file>${cassandra.logdir}/%s.log</file>" % kind,
                      "    <file>{{ cassandra_log_%s_dir }}/%s.log</file>" % (kind, kind))
             for appender, kind in (("SYSTEMLOG", "system"), ("DEBUGLOG", "debug"))]
ROTATION += [in_block(appender, "      <fileNamePattern>${cassandra.logdir}/%s.log.%%d{yyyy-MM-dd}.%%i.zip</fileNamePattern>" % kind,
                      "      <fileNamePattern>{{ cassandra_log_%s_dir }}/%s.log.%%d{yyyy-MM-dd}.%%i%s</fileNamePattern>"
                      % (kind, kind, zipped("cassandra_log_compress")))
             for appender, kind in (("SYSTEMLOG", "system"), ("DEBUGLOG", "debug"))]

# logback's JMX MBean (cassandra_log_jmx_configurator): 4.x's stock line, commented out when off; none in 5.0's stock
# file, written after <configuration> when on
CONFIGURATION = '<configuration scan="true" scanPeriod="60 seconds">'
JMX_CONFIGURATOR_4X = ("  <jmxConfigurator />", "  {{ '' if cassandra_log_jmx_configurator | bool else '<!-- ' }}"
                       "<jmxConfigurator />{{ '' if cassandra_log_jmx_configurator | bool else ' -->' }}")
JMX_CONFIGURATOR_50 = (CONFIGURATION, CONFIGURATION
                       + "{{ '\\n  <jmxConfigurator />' if cassandra_log_jmx_configurator | bool else '' }}")

# one pattern for every encoder (SYSTEMLOG, DEBUGLOG, STDOUT, AUDIT): the series' stock one by default
PATTERNS = {"4.0": "%-5level [%thread] %date{ISO8601} %F:%L - %msg%n", "4.1": "%-5level [%thread] %date{ISO8601} %F:%L - %msg%n",
            "5.0": "%-5level [%thread] %date{\"yyyy-MM-dd'T'HH:mm:ss,SSS\", UTC} %F:%L - %msg%n"}


def pattern_rules(series):
    return [in_block(appender, "      <pattern>%s</pattern>" % PATTERNS[series], "      <pattern>{{ cassandra_log_pattern }}</pattern>")
            for appender in ("SYSTEMLOG", "DEBUGLOG", "STDOUT", "AUDIT")]


# 5.0: the system_views.system_logs table (the stock CQLLOG appender, commented out; its appender-ref: in
# cassandra_config's _cassandra_config_logback_refs)
CQL_ON = "{{ '' if cassandra_log_cql_table | bool else '<!-- ' }}"
CQL_TABLE = [
    in_block("CQLLOG", '  <!-- <appender name="CQLLOG" class="org.apache.cassandra.utils.logging.VirtualTableAppender">',
             "  " + CQL_ON + '<appender name="CQLLOG" class="org.apache.cassandra.utils.logging.VirtualTableAppender">'),
    in_block("CQLLOG", "      <level>WARN</level>", "      <level>{{ cassandra_log_cql_table_level }}</level>"),
    in_block("CQLLOG", "  </appender> -->", "  </appender>{{ '' if cassandra_log_cql_table | bool else ' -->' }}"),
]

COMMON = {
    "jvm-server.options": [
        ("#-Dcassandra.expiration_date_overflow_policy=REJECT",
         "#-Dcassandra.expiration_date_overflow_policy=REJECT" + append_list("cassandra_jvm_extra_options") + JVM_AGENT),
    ],
    "cassandra-rackdc.properties": [
        ("dc=dc1", "dc={{ cassandra_rackdc_dc }}"),
        ("rack=rack1", "rack={{ cassandra_rackdc_rack }}"),
        # (your other settings after it: dc_suffix, ec2_naming_scheme..., cassandra_rackdc_extra_settings)
        ("# prefer_local=true", "{{ '' if cassandra_prefer_local | bool else '# ' }}prefer_local=true"
         "{{ ('\\n' ~ (cassandra_rackdc_extra_settings.items() | map('join', '=') | join('\\n')))"
         " if cassandra_rackdc_extra_settings else '' }}"),
    ],
    "logback.xml": [
        # the appenders of your snippet's "logback.xml:appenders" before <root>, which names them (logback 1.2: an
        # appender before its appender-ref)
        ('  <root level="INFO">', prepend_snippet("_cassandra_config_snippet_appenders")
         + '  <root level="{{ cassandra_log_level }}">'),
        ('    <appender-ref ref="ASYNCDEBUGLOG" /> <!-- Comment this line to disable debug.log -->',
         "    {{ '' if cassandra_debug_log_enabled | bool else '<!-- ' }}"
         '<appender-ref ref="ASYNCDEBUGLOG" />'
         "{{ '' if cassandra_debug_log_enabled | bool else ' -->' }} <!-- Comment this line to disable debug.log -->"
         # (your appender-refs: cassandra_logback_root_extra_refs, as lines in cassandra_config's vars)
         + append_list("_cassandra_config_logback_refs")),
        # the loggers of cassandra_log_levels (cassandra_config's vars), then your snippet
        ('  <logger name="org.apache.cassandra" level="DEBUG"/>',
         '  <logger name="org.apache.cassandra" level="{{ cassandra_log_level_cassandra }}"/>'
         + append_list("_cassandra_config_log_levels") + append_snippet("_cassandra_config_snippet_logback")),
        # off by default: under systemd a second copy of system.log in the journal
        ('    <appender-ref ref="STDOUT" />',
         "    {{ '' if cassandra_log_console | bool else '<!-- ' }}<appender-ref ref=\"STDOUT\" />"
         "{{ '' if cassandra_log_console | bool else ' -->' }}"),
    ] + AUDIT_FILE + ROTATION,
}


def jmx_ssl(var, option, example=None):
    """A stock JMX TLS line of the remote branch ("  #JVM_OPTS=..."), on with var; example: the stock placeholder,
    the var's value in its place."""
    stock = '  #JVM_OPTS="$JVM_OPTS %s"' % (option if example is None else option + example)
    value = "" if example is None else "{{ %s or '%s' }}" % (var, example)
    switch = var + " | bool" if example is None else var  # (a switch alone: a boolean, read as Ansible's bool)
    return (stock, "  {{ '' if %s else '#' }}JVM_OPTS=\"$JVM_OPTS %s%s\"" % (switch, option, value))


JMX_SSL = [
    jmx_ssl("cassandra_jmx_ssl_enabled", "-Dcom.sun.management.jmxremote.ssl=true"),
    jmx_ssl("cassandra_jmx_ssl_need_client_auth", "-Dcom.sun.management.jmxremote.ssl.need.client.auth=true"),
    jmx_ssl("cassandra_jmx_ssl_protocols", "-Dcom.sun.management.jmxremote.ssl.enabled.protocols=", "<enabled-protocols>"),
    jmx_ssl("cassandra_jmx_ssl_cipher_suites", "-Dcom.sun.management.jmxremote.ssl.enabled.cipher.suites=",
            "<enabled-cipher-suites>"),
    jmx_ssl("cassandra_jmx_ssl_keystore", "-Djavax.net.ssl.keyStore=", "/path/to/keystore"),
    jmx_ssl("cassandra_jmx_ssl_keystore_password", "-Djavax.net.ssl.keyStorePassword=", "<keystore-password>"),
    jmx_ssl("cassandra_jmx_ssl_truststore", "-Djavax.net.ssl.trustStore=", "/path/to/truststore"),
    jmx_ssl("cassandra_jmx_ssl_truststore_password", "-Djavax.net.ssl.trustStorePassword=", "<truststore-password>"),
]

ENV_COMMON = [
    # deb and rpm packages ship /var/log/cassandra here, not the tarball's value
    ('    CASSANDRA_LOG_DIR="$CASSANDRA_HOME/logs"', '    CASSANDRA_LOG_DIR={{ cassandra_log_dir }}'),
    opt("cassandra_jmx_rmi_hostname",
        '# JVM_OPTS="$JVM_OPTS -Djava.rmi.server.hostname=<public name>"',
        'JVM_OPTS="$JVM_OPTS -Djava.rmi.server.hostname=@"', "<public name>", off="# "),
    ("    LOCAL_JMX=yes", "    LOCAL_JMX={{ 'yes' if cassandra_local_jmx | bool else 'no' }}"),
    ('JMX_PORT="7199"', 'JMX_PORT="{{ cassandra_jmx_port }}"'),
    # the files cassandra_jmx_users writes: the access file on with them
    ('JVM_OPTS="$JVM_OPTS -Dcom.sun.management.jmxremote.password.file=/etc/cassandra/jmxremote.password"',
     'JVM_OPTS="$JVM_OPTS -Dcom.sun.management.jmxremote.password.file={{ cassandra_jmx_remote_password_file }}"'),
    ('#JVM_OPTS="$JVM_OPTS -Dcom.sun.management.jmxremote.access.file=/etc/cassandra/jmxremote.access"',
     "{{ '' if cassandra_jmx_users else '#' }}"
     'JVM_OPTS="$JVM_OPTS -Dcom.sun.management.jmxremote.access.file={{ cassandra_jmx_remote_access_file }}"'),
    # remote JMX over TLS (cassandra_jmx_ssl_*): the stock lines of the remote branch, each on with its variable
] + JMX_SSL + [
    # the file's last line: the marker of the collection's additions when it has some (ENV_MARKER), the AxonOps
    # Java agent's options file sourced after it (cassandra_axonops_enabled), then your snippet
    ('JVM_OPTS="$JVM_OPTS $JVM_EXTRA_OPTS"', 'JVM_OPTS="$JVM_OPTS $JVM_EXTRA_OPTS"' + ENV_MARKER
     + append_snippet("_cassandra_config_axonops_line") + append_snippet("_cassandra_config_snippet_env")),
]


def gc_threads_rules(n):
    v = jvm_var(n)
    return [
        opt(v("parallel_gc_threads"), "#-XX:ParallelGCThreads=16", "-XX:ParallelGCThreads=@", "16"),
        opt(v("conc_gc_threads"), "#-XX:ConcGCThreads=16", "-XX:ConcGCThreads=@", "16"),
    ]


# 4.x: no heap dump dir unless the environment gives one; set, the one the environment gives still wins
HEAP_DUMP_4X = ("# set jvm HeapDumpPath with CASSANDRA_HEAPDUMP_DIR",
                "{{ ('CASSANDRA_HEAPDUMP_DIR=\"${CASSANDRA_HEAPDUMP_DIR:-' ~ cassandra_heap_dump_dir"
                " ~ '}\"  # set jvm HeapDumpPath with it') if cassandra_heap_dump_dir"
                " else '# set jvm HeapDumpPath with CASSANDRA_HEAPDUMP_DIR' }}")


def rules_4x(pause, tenuring_and_region):
    # Stock 4.x runs CMS (G1 commented out); heap and young gen set in pairs under CMS
    g1 = g1_lines_4x(pause, tenuring_and_region)
    return dict(COMMON, **{
        "cassandra-env.sh": ENV_COMMON + [
            HEAP_DUMP_4X,
            heap_opt("cassandra_heap_size", '#MAX_HEAP_SIZE="4G"', 'MAX_HEAP_SIZE="@"', "4G", IN_ENV),
            heap_opt("cassandra_heap_newsize", '#HEAP_NEWSIZE="800M"', 'HEAP_NEWSIZE="@"', "800M", IN_ENV),
        ],
        # its stock heap lines, uncommented with cassandra_heap_in_jvm_options
        "jvm-server.options": COMMON["jvm-server.options"] + [
            heap_opt("cassandra_heap_size", "#-Xms4G", "-Xms@", "4G", IN_OPTIONS),
            heap_opt("cassandra_heap_size", "#-Xmx4G", "-Xmx@", "4G", IN_OPTIONS),
            heap_opt("cassandra_heap_newsize", "#-Xmn800M", "-Xmn@", "800M", IN_OPTIONS % "cassandra_heap_size and %s")],
        "jvm8-server.options": jvm_rules(8, cms_lines("", parnew=True), g1) + [last_line("cassandra_jvm8_extra_options")],
        "jvm11-server.options": jvm_rules(11, cms_lines(""), g1) + [last_line("cassandra_jvm11_extra_options")],
    })


RULES = {
    "5.0": dict(COMMON, **{
        "logback.xml": COMMON["logback.xml"] + pattern_rules("5.0") + CQL_TABLE + [JMX_CONFIGURATOR_50],
        "jvm-server.options": [
            ("#-Dcassandra.expiration_date_overflow_policy=REJECT",
             "#-Dcassandra.expiration_date_overflow_policy=REJECT" + JVM_HEAP_50 + append_list("cassandra_jvm_extra_options")
             + JVM_AGENT)],
        "cassandra-env.sh": ENV_COMMON + [
            heap_opt("cassandra_heap_size", '#MAX_HEAP_SIZE="20G"', 'MAX_HEAP_SIZE="@"', "20G", IN_ENV),
            # (G1 ignores it, written as found: import_cluster carries a node's)
            heap_opt("cassandra_heap_newsize", '#HEAP_NEWSIZE="10G"', 'HEAP_NEWSIZE="@"', "10G", IN_ENV),
            opt("cassandra_max_direct_memory_size", '#MAX_DIRECT_MEMORY_SIZE="10G"', 'MAX_DIRECT_MEMORY_SIZE="@"', "10G"),
            ('    CASSANDRA_HEAPDUMP_DIR="$CASSANDRA_LOG_DIR"',
             '    CASSANDRA_HEAPDUMP_DIR="{{ cassandra_heap_dump_dir }}"'),
        ],
        "jvm11-server.options": jvm_rules(11, cms_lines("##"), G1_50) + [last_line("cassandra_jvm11_extra_options")],
        "jvm17-server.options": jvm_rules(17, [], G1_50) + [last_line("cassandra_jvm17_extra_options")],
    }),
    "4.1": rules_4x("300", True),
    "4.0": rules_4x("500", False),
}
for _series in ("4.0", "4.1"):
    RULES[_series]["logback.xml"] = COMMON["logback.xml"] + pattern_rules(_series) + [JMX_CONFIGURATOR_4X]


def sync_mode(mode, key, var, example=None):
    # A commitlog setting Cassandra accepts in one commitlog_sync mode only:
    # active in that mode, commented out (as in stock) in the others, with the
    # stock example value when the variable has no default
    line = "%s: {{ %s }}" % (key, var)
    return if_else("cassandra_commitlog_sync == '%s'" % mode, line, "# " + (line if example is None else "%s: %s" % (key, example)))


# A variable set: neither '' nor none (0 and false are values)
IS_SET = "%s | string not in ['', 'None']"


def if_else(condition, active, commented):
    # A setting's line written when condition holds, else its stock line (commented out): plain Jinja blocks, one
    # line each (multi-line: indented(), the derivation and SECTION_RULES indent the setting's lines only)
    return "{%% if %s %%}\n%s\n{%% else %%}\n%s\n{%% endif %%}" % (condition, active, commented)


def opt_number(var, key, example, off="# "):
    # A cassandra.yaml number commented out in stock: written once the variable is set, 0 included (unthrottled,
    # switched off)
    stock = "%s%s: %s" % (off, key, example)
    return (stock, if_else(IS_SET % var, "%s: {{ %s }}" % (key, var), stock))


def opt_text(var, key):
    # A cassandra.yaml text commented out in stock without a value ("# key:"): written once the variable is set
    return ("# %s:" % key, if_else(IS_SET % var, "%s: {{ %s }}" % (key, var), "# %s:" % key))


def opt_list(var, key, unset=None, example=""):
    # A text Cassandra reads as a comma-separated list, commented out in stock ("# key:", or with an example):
    # written once the variable is set (unset: the test that it is not), a list given joined with commas
    stock = "# %s:%s" % (key, " " + example if example else "")
    return (stock, "{%% if %s %%}\n%s\n{%% elif %s is sequence and %s is not string %%}\n%s: {{ %s | join(',')%s }}\n"
                   "{%% else %%}\n%s: {{ %s }}\n{%% endif %%}"
            % (unset or "%s | string in ['', 'None']" % var, stock, var, var, key, var,
               " or '%s'" % example if example else "", key, var))


def indented(text, indent):
    """text (a line, or a setting's lines between Jinja tags) indented: the tags stay at the start of their line."""
    return "\n".join(line if line.startswith("{") or not line else indent + line for line in text.split("\n"))


# The audit_logging_options sub-keys that have a variable, each line without its indent: the derivation maps 4.1's,
# indented as 5.0's; 4.0 indents them otherwise (SECTION_RULES)
AUDIT_SUB_KEYS = [
    opt_text("cassandra_audit_logs_dir", "audit_logs_dir"),
    # (a list that joins to nothing: the stock value, active)
    opt_list("cassandra_audit_excluded_keyspaces", "excluded_keyspaces", "not cassandra_audit_excluded_keyspaces",
             "system, system_schema, system_virtual_schema"),
    opt_list("cassandra_audit_included_categories", "included_categories"),
    opt_list("cassandra_audit_excluded_users", "excluded_users"),
    opt_number("cassandra_audit_max_queue_weight", "max_queue_weight", "268435456 # 256 MiB"),
    opt_number("cassandra_audit_max_log_size", "max_log_size", "17179869184 # 16 GiB"),
]
# cassandra.yaml lines of a section the derivation cannot map, each at the indent the stock file has it there (the same
# commented lines may be in another section): {series: {section: [(stock line, template line), without indent]}}
SECTION_RULES = {"4.0": {"audit_logging_options": AUDIT_SUB_KEYS}}


def replace_in_section(lines, section, rules):
    start = lines.index(section + ":")
    end = next(i for i in range(start, len(lines)) if not lines[i].strip())
    for old, new in rules:
        hits = [i for i in range(start, end) if lines[i].strip() == old]
        assert len(hits) == 1, "cassandra.yaml %s: %r found %d times" % (section, old, len(hits))
        line = lines[hits[0]]
        lines[hits[0]] = indented(new, line[:len(line) - len(line.lstrip())])


# cassandra.yaml lines the derivation from 5.0 cannot map (4.0 keys carry the
# unit in their name): applied to the derived template, same as RULES
YAML_RULES = {
    "4.0": [
        opt_number("cassandra_native_transport_max_frame_size_in_mb", "native_transport_max_frame_size_in_mb", "256"),
        opt_number("cassandra_file_cache_size_in_mb", "file_cache_size_in_mb", "512"),
        opt_number("cassandra_memtable_heap_space_in_mb", "memtable_heap_space_in_mb", "2048"),
        opt_number("cassandra_memtable_offheap_space_in_mb", "memtable_offheap_space_in_mb", "2048"),
        opt_number("cassandra_memtable_flush_writers", "memtable_flush_writers", "2", off="#"),
        opt_number("cassandra_concurrent_compactors", "concurrent_compactors", "1", off="#"),
        opt_number("cassandra_stream_throughput_outbound_megabits_per_sec", "stream_throughput_outbound_megabits_per_sec", "200"),
        opt_number("cassandra_inter_dc_stream_throughput_outbound_megabits_per_sec",
                   "inter_dc_stream_throughput_outbound_megabits_per_sec", "200"),
        opt_number("cassandra_internode_streaming_tcp_user_timeout_in_ms", "internode_streaming_tcp_user_timeout_in_ms",
                   "300000"),
        opt_number("cassandra_roles_update_interval_in_ms", "roles_update_interval_in_ms", "2000"),
        opt_number("cassandra_permissions_update_interval_in_ms", "permissions_update_interval_in_ms", "2000"),
        opt_number("cassandra_credentials_update_interval_in_ms", "credentials_update_interval_in_ms", "2000"),
        opt_number("cassandra_gc_log_threshold_in_ms", "gc_log_threshold_in_ms", "200"),
        opt_number("cassandra_gc_warn_threshold_in_ms", "gc_warn_threshold_in_ms", "1000"),
        ("commitlog_sync_period_in_ms: {{ cassandra_commitlog_sync_period_in_ms }}",
         sync_mode("periodic", "commitlog_sync_period_in_ms", "cassandra_commitlog_sync_period_in_ms")),
        ("# commitlog_sync_group_window_in_ms: 1000",
         sync_mode("group", "commitlog_sync_group_window_in_ms", "cassandra_commitlog_sync_group_window_in_ms", "1000")),
    ],
}


def replace_lines(name, lines, rules):
    for rule in rules:
        if len(rule) == 3:  # (in_block: the line inside its appender or logger only)
            element, old, new = rule
            first, last = block_of(name, lines, element)
            hits = [i for i in range(first, last + 1) if lines[i] == old]
            assert len(hits) == 1, "%s, <%s>: %r found %d times" % (name, element, old, len(hits))
        else:
            old, new = rule
            hits = [i for i, line in enumerate(lines) if line == old]
            assert len(hits) == 1, "%s: %r found %d times" % (name, old, len(hits))
        lines[hits[0]] = new


def yaml_paths(lines):
    # One key per line: raw text for comments/blank, YAML path for settings.
    stack, out, seen = [], [], {}  # stack: [indent, key, child item count]
    for line in lines:
        body = line.lstrip()
        if not body or body.startswith("#"):
            # Indented comments repeat across sections (e.g. "  # optional: true"), and within one: the lines of
            # the commented-out full_query_logging_options fall under audit_logging_options. Numbered: first, second...
            key = "%s\0%s" % (stack[0][1] if stack else "", line) if line.startswith(" ") else line
            seen[key] = seen.get(key, -1) + 1
            out.append("%s\0%d" % (key, seen[key]) if seen[key] else key)
            continue
        indent = len(line) - len(body)
        while stack and stack[-1][0] >= indent:
            stack.pop()
        if body.startswith("- "):
            parent = stack[-1] if stack else [None, None, 0]
            parent[2] += 1
            stack.append([indent, "[%d]" % parent[2], 0])
            body, indent = body[2:], indent + 2
        stack.append([indent, body.split(":", 1)[0].strip(), 0])
        out.append(tuple(entry[1] for entry in stack))
    return out


def split_value(line):
    # "key: value  # comment" -> ("key:", "value", "  # comment")
    key, rest = line.split(":", 1) if ":" in line else (line, "")
    m = re.match(r"\s*(.*?)(\s+#.*|\s*)$", rest)
    return key + ":", m.group(1), m.group(2)


def value_expr(value, var):
    for q in ("'", '"'):
        if len(value) > 1 and value[0] == q == value[-1]:
            return "%s{{ %s }}%s" % (q, var, q), value[1:-1]
    parsed = yaml.safe_load(value)
    if isinstance(parsed, bool):
        return "{{ %s | lower }}" % var, parsed
    return "{{ %s }}" % var, parsed


# Nested keys named like their 5.0 siblings (cassandra_server_keystore, ...)
RENAMES = {
    "server_encryption_options_keystore_password": "server_keystore_password",
    "server_encryption_options_truststore_password": "truststore_password",
    "client_encryption_options_keystore_password": "client_keystore_password",
    "server_encryption_options_enable_legacy_ssl_storage_port": "enable_legacy_ssl_storage_port",
}


def quote_secret(line):
    # A password may hold any character: quoted in YAML unless it reads as a plain string
    m = re.match(r"^(.*password: )\{\{ (.*) \}\}$", line)
    if not m or "_cassandra_config_quote" in line:
        return line
    return "%s{{ (%s) | regex_replace(\"'\", \"''\") | regex_replace(_cassandra_config_quote, \"'\\\\1'\") }}" % m.groups()


def fold(tpl):
    """The template's lines, one per stock line (the collection's own fold: plugin_utils/cassandra_template_lines.py),
    a block's lines kept as they are, one text."""
    return ["\n".join(group) for group in template_lines.groups(tpl)]


def shifted(text, by):
    """A setting's lines (folded) moved by `by` columns, the Jinja tags and the lines an expression indents left as
    they are (both at the start of their line)."""
    return "\n".join(line if line.startswith("{") or not line else
                     (" " * by + line if by >= 0 else line[-by:]) for line in text.split("\n"))


def derive_yaml(ref_stock, ref_tpl, stock):
    ref_tpl = fold(ref_tpl)
    assert len(ref_tpl) == len(ref_stock), "the reference template has %d lines for the %d of its stock file" % (
        len(ref_tpl), len(ref_stock))
    ref = {}
    for key, a, b in zip(yaml_paths(ref_stock), ref_stock, ref_tpl):
        if a != b:
            assert key not in ref, "ambiguous reference line: %r" % a
            ref[key] = (a, b)
    known = set(yaml_paths(ref_stock))
    out, new_vars, conflicts = [], {}, {}
    for key, line in zip(yaml_paths(stock), stock):
        if key in ref:
            a, b = ref[key]
            if not isinstance(key, tuple):
                out.append(b)
                continue
            # Same setting, indentation may differ: keep the variable
            prefix, value, suffix = split_value(line)
            if value == split_value(a)[1]:
                indent = len(line) - len(line.lstrip())
                if "\n" in b:  # (lines between Jinja tags: each moved as the setting's)
                    out.append(shifted(b, indent - (len(a) - len(a.lstrip()))))
                else:
                    out.append(line[:indent] + b.lstrip())
                continue
            var = re.search(r"cassandra_\w+", b).group(0)
            expr, default = value_expr(value, var)
            out.append("%s %s%s" % (prefix, expr, suffix))
            conflicts[var] = default
        elif isinstance(key, tuple) and key not in known and split_value(line)[1]:
            prefix, value, suffix = split_value(line)
            name = "_".join(k for k in key if not k.startswith("["))
            var = "cassandra_" + RENAMES.get(name, name)
            expr, default = value_expr(value, var)
            out.append("%s %s%s" % (prefix, expr, suffix))
            new_vars[var] = default
        else:
            out.append(line)
    return [quote_secret(line) for line in out], new_vars, conflicts


def section_indent(lines):
    """The audit_logging_options sub-keys cassandra_extra_settings adds, written after the logger's entry (moved with
    it, its parameters too): indented as the section's own (2 spaces from 4.1 on, 4 in 4.0)."""
    at = [i for i, line in enumerate(lines) if AUDIT_LINE in line]
    assert len(at) == 1, "audit_logging_options: its logger line found %d times" % len(at)
    start = max(i for i in range(at[0]) if lines[i].startswith("audit_logging_options:"))
    child = next(line for line in lines[start + 1:] if line.strip() and not line.lstrip().startswith(("#", "{")))
    lines[at[0]], n = re.subn(r"\| indent\(\d+, true\) \}\}$", "| indent(%d, true) }}" % (len(child) - len(child.lstrip())),
                              lines[at[0]], flags=re.M)
    assert n == 1, "audit_logging_options: its extra sub-keys' line found %d times" % n


def removable(name, stock, lines):
    """The option lines of a JVM options file left as in stock by the rules: on unless listed in the file's
    cassandra_jvm<N>_removed_options (cassandra_jvm_removed_options: jvm-server.options'), as its extra options (an
    option switched off: commented out or removed on a node)."""
    m = re.match(r"^jvm(\d*)-server\.options$", name)
    if not m:
        return
    var = "cassandra_jvm%s_removed_options" % m.group(1)
    for i, (old, new) in enumerate(zip(stock, lines)):
        if old == new and old.startswith("-"):
            assert "'" not in old and "{" not in old and "\\" not in old, "%s: %r" % (name, old)
            lines[i] = "{{ '#' if '%s' in %s else '' }}%s" % (old, var, old)


def main(series, stock_dir, out_dir):
    os.makedirs(out_dir, exist_ok=True)
    for name, rules in RULES[series].items():
        with open(os.path.join(stock_dir, name)) as f:
            lines = f.read().split("\n")
        stock = list(lines)
        replace_lines(name, lines, rules)
        removable(name, stock, lines)
        with open(os.path.join(out_dir, name + ".j2"), "w") as f:
            f.write("\n".join([header(name)] + lines))

    if series != REF_SERIES:
        ref_stock = sys.argv[4] if len(sys.argv) > 4 else None
        assert ref_stock, "deriving cassandra.yaml needs the %s stock cassandra.yaml as 4th argument" % REF_SERIES
        with open(ref_stock) as a, open(REF_TEMPLATE) as b, open(os.path.join(stock_dir, "cassandra.yaml")) as c:
            text, new_vars, conflicts = derived_yaml(series, a.read(), b.read(), c.read())
        with open(os.path.join(out_dir, "cassandra.yaml.j2"), "w") as f:
            f.write(text)
        print("# %s: new variables" % series)
        print(yaml.safe_dump(new_vars, sort_keys=False) if new_vars else "{}")
        print("# %s: stock value differs from %s for" % (series, REF_SERIES))
        print(yaml.safe_dump(conflicts, sort_keys=False) if conflicts else "{}")


def derived_yaml(series, ref_stock, ref_tpl, stock):
    """The cassandra.yaml template of a series from the reference's (texts) -> (the template, its new variables,
    the variables whose stock value differs from the reference's)."""
    end = TAIL[REF_SERIES] + EXTRA
    assert ref_tpl.endswith(end), "reference template must end with the declared tail and the extra settings block"
    ref_tpl = ref_tpl[:-len(end)].split("\n")
    assert ref_tpl[0] == header("cassandra.yaml"), "reference template must start with the header"
    lines, new_vars, conflicts = derive_yaml(ref_stock.split("\n"), ref_tpl[1:], stock.split("\n"))
    replace_lines("cassandra.yaml", lines, YAML_RULES.get(series, []))
    for section, rules in SECTION_RULES.get(series, {}).items():
        replace_in_section(lines, section, rules)
    section_indent(lines)
    return "\n".join([header("cassandra.yaml")] + lines) + TAIL[series] + EXTRA, new_vars, conflicts


if __name__ == "__main__":
    main(*sys.argv[1:4])

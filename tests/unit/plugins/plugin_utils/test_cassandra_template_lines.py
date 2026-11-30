from __future__ import (absolute_import, division, print_function)
__metaclass__ = type

# fold(): a template in plain Jinja blocks read as one line per line it writes (the import, the change screens and
# tools/gen_templates.py read the source line by line).

import os

import pytest

from ansible_collections.community.cassandra.plugins.plugin_utils import cassandra_import_read as import_read
from ansible_collections.community.cassandra.plugins.plugin_utils import cassandra_template_lines as lines

TEMPLATE = """# managed
{% if x %}
key: {{ x }}
{% else %}
# key: 3
{% endif %}
- class_name: {{ name }}
{% if params %}
  parameters:
{%   for k in params %}
    {{ k }}: 1
{%   endfor %}
{% endif %}
{# a comment #}
last: 1"""


def test_a_block_with_an_else_is_one_line_one_without_goes_on_the_line_above():
    assert lines.fold(TEMPLATE.split("\n")) == [
        "# managed",
        "{% if x %}key: {{ x }}{% else %}# key: 3{% endif %}",
        "- class_name: {{ name }}{% if params %}\n  parameters:{%   for k in params %}\n    {{ k }}: 1{%   endfor %}"
        "{% endif %}{# a comment #}",
        "last: 1"]


def test_the_folded_lines_render_as_the_template():
    env = import_read.jinja2.Environment(trim_blocks=True)
    plain = env.overlay(trim_blocks=False)  # (the newline a tag line ends with: gone in both)
    folded = "\n".join(lines.fold(TEMPLATE.split("\n")))
    for ctx in ({}, {"x": 5}, {"params": ["a", "b"], "name": "C"}):
        assert plain.from_string(folded).render(**ctx) == env.from_string(TEMPLATE).render(**ctx)


def test_branches_and_their_conditions():
    line = "{% if not a %}# k: 1{% elif a is string %}k: {{ a }}{% else %}k: {{ a | join(',') }}{% endif %}"
    assert lines.branches(line) == [([("not a", True)], "# k: 1"),
                                    ([("not a", False), ("a is string", True)], "k: {{ a }}"),
                                    ([("not a", False), ("a is string", False)], "k: {{ a | join(',') }}")]
    assert lines.branches("k: {{ a }}{% if b %}\nmore{% endif %}") == [([], "k: {{ a }}")]
    assert lines.added("k: {{ a }}{% if b %}\nmore{% endif %}") == ("k: {{ a }}", "{% if b %}\nmore{% endif %}")


def test_a_block_with_an_else_and_two_lines_in_a_branch_is_refused():
    with pytest.raises(ValueError, match="one line in each branch"):
        lines.fold(["x", "{% if a %}", "one", "two", "{% else %}", "three", "{% endif %}"])
    with pytest.raises(ValueError, match="one line in each branch"):
        lines.fold(["x", "{% if a %}", "{% else %}", "three", "{% endif %}"])


CASES = [{}, {"cassandra_file_cache_size": "1GiB", "cassandra_initial_token": "-9", "cassandra_commitlog_sync": "group",
              "cassandra_audit_logger_parameters": {"log_dir": "/srv/a", "n": 2}, "cassandra_audit_logs_dir": "/srv/a",
              "cassandra_audit_excluded_keyspaces": ["k1", "k2"], "cassandra_server_keystore_password": "it's",
              "cassandra_extra_settings": {"audit_logging_options": {"block": False}, "my_key": 1},
              "cassandra_stream_entire_sstables": False, "cassandra_sstable_format": "bti"}]


@pytest.mark.parametrize("series", sorted(import_read.SERIES))
def test_every_template_folded_renders_as_itself_and_lines_up_with_its_rendering(series):
    env, ctx, files = import_read.load_role(series, {"default_ipv4": {"address": "10.0.0.1"}, "hostname": "n1"})
    plain = env.overlay(trim_blocks=False)
    for name in files:
        with open(os.path.join(import_read.ROLE, "templates", import_read.SERIES[series], name + ".j2")) as f:
            src = f.read()
        for case in CASES:
            values = dict(ctx, **case)
            folded = plain.from_string("\n".join(lines.fold(src.split("\n")))).render(**values)
            # (the file's last newline aside: a block at its very end ends it in the template)
            assert folded.rstrip("\n") == env.from_string(src).render(**values).rstrip("\n"), name
        tpl, rendered = import_read.render_template(env, series, name, ctx)
        assert len(tpl) == len(rendered)
        # with the defaults, a template line for each line of the file: only the last ones may be the padding
        assert len(lines.fold(src.split("\n"))) >= len(rendered) - 1, name


def test_the_keys_a_cassandra_yaml_template_writes():
    # (cassandra_config's check of cassandra_extra_settings: a key the template writes is refused, named with its
    # variable; a key written whatever the variables, as key_cache_size: with no value)
    with open(os.path.join(import_read.ROLE, "templates", "5.0", "cassandra.yaml.j2")) as f:
        keys, always, variables = lines.yaml_keys(f.read())
    assert {"sstable", "file_cache_size", "initial_token", "auto_bootstrap", "key_cache_size"} <= set(keys)
    assert "key_cache_size" in always and "cluster_name" in always and "file_cache_size" not in always
    assert variables["sstable"] == "cassandra_sstable_format" and variables["auto_bootstrap"] == "cassandra_auto_bootstrap"
    assert variables["commitlog_sync_period"] == "cassandra_commitlog_sync"


def test_your_own_template_with_a_block_of_several_lines_read_line_by_line():
    # (cassandra_config_template_overrides: any Jinja of yours; its keys read as before, no error)
    keys, always, variables = lines.yaml_keys("cluster_name: x\n{% if a %}\nfoo: 1\nbar: 2\n{% else %}\nfoo: 3\n"
                                              "{% endif %}\n")
    assert sorted(set(keys)) == ["bar", "cluster_name", "foo"] and "cluster_name" in always


@pytest.mark.parametrize("series", sorted(import_read.SERIES))
@pytest.mark.parametrize("live", ["#allocate_tokens_for_local_replication_factor: 3",
                                  "# allocate_tokens_for_local_replication_factor: 7",
                                  "#  allocate_tokens_for_local_replication_factor: 3"])
def test_a_stock_line_commented_out_otherwise_is_still_off(series, live):
    # (the node's own comment of the line: its variable unset, as the old toggle read any comment)
    env, ctx, dummy = import_read.load_role(series, {"default_ipv4": {"address": "10.0.0.1"}, "hostname": "n1"})
    tpl = next(t for t in import_read.render_template(env, series, "cassandra.yaml", ctx)[0]
               if "allocate_tokens_for_local_replication_factor:" in t)
    assert import_read._read_line(tpl, live, ctx) == {"cassandra_allocate_tokens_for_local_replication_factor": ""}


def test_a_line_a_block_adds_is_still_a_variable_s_line():
    # (auto_bootstrap: written by a block after the line above it; a hand edit of it names its variable)
    from ansible_collections.community.cassandra.plugins.filter import cassandra_import_convergence as conv
    assert conv._carry("cassandra.yaml", "auto_bootstrap: false") == ("cassandra_auto_bootstrap", "false")


@pytest.mark.parametrize("series", sorted(import_read.SERIES))
def test_allocate_tokens_given_as_the_text_none_renders_as_before(series):
    # (the text 'None' is unset for the switch, written as it is in the commented line: rc4's bytes)
    env, ctx, dummy = import_read.load_role(series, {"default_ipv4": {"address": "10.0.0.1"}, "hostname": "n1"})
    rendered = import_read.render_template(env, series, "cassandra.yaml", dict(
        ctx, cassandra_allocate_tokens_for_local_replication_factor="None"))[1]
    assert "# allocate_tokens_for_local_replication_factor: None" in rendered

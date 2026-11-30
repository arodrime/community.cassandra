from __future__ import (absolute_import, division, print_function)
__metaclass__ = type

# import_cluster's secrets (form B): main.yml keeps each variable whole, in clear, with "{{ vault_... }}" where a
# secret was; secrets.yml holds the vault_* values only. One YAML style for every file it writes. The round trip:
# the files read back as Ansible reads and renders them give every node exactly its values, and writing again
# from the same nodes gives the same bytes.

import pytest
import yaml

from ansible.parsing.dataloader import DataLoader
from ansible.template import Templar

from ansible_collections.community.cassandra.plugins.filter.cassandra_import import (
    cassandra_inventory_files, cassandra_inventory_generated, cassandra_inventory_layout,
    cassandra_inventory_layout_over, cassandra_inventory_own_values, cassandra_inventory_restyled,
    cassandra_inventory_yaml)
from ansible_collections.community.cassandra.plugins.filter.cassandra_import_check import (
    _trusted, cassandra_inventory_host_vars)
from ansible_collections.community.cassandra.plugins.plugin_utils.cassandra_import_files import (
    _split_secrets, GENERATED, VAULT_REF)

try:
    from ansible.template import trust_as_template
except ImportError:  # before 2.19: every string is a template
    def trust_as_template(value):
        return value

JMX_USERS = [{"name": "jmxops", "password": "Jmx-Pw1", "access": "readwrite"},
             {"name": "monitor", "access": "readonly"},
             {"name": "colleague", "password": "Col'$#\\\"pw", "access": "readonly"}]
SECRETS = {
    "cassandra_jmx_users": JMX_USERS,
    "cassandra_cql_username": "opsadmin",
    "cassandra_cql_password": "Cql-Pw1",
    "cassandra_extra_settings": {"server_encryption_options": {"keystore": "/etc/ks.jks",
                                                               "keystore_password": "Ks-Pw1"},
                                 "networking_cache_size": "8MiB"},
    "cassandra_service_environment": {"JVM_EXTRA_OPTS": "-Dx=1 -Djavax.net.ssl.keyStorePassword=Env-Pw1",
                                      "LOCAL_JMX": "no"},
    "cassandra_jvm11_extra_options": ["-Xss256k", "-Dmy.app.password=Opt-Pw1 -Dmy.app.user=bob", "-Dok=1"],
    "cassandra_secret_env_keystore_password": "Line-Pw1",
    "cassandra_config_file_permissions": {"jmxremote.password": {"mode": "0400"}},
}


def node(name, rack="r1", **variables):
    return {"name": name, "address": "10.0.0.%s" % name[-1], "dc": "dc1", "rack": rack, "read": True,
            "vars": dict(variables), "hand_edits": [], "normalized": [], "notes": []}


def files_of(layout):
    return dict((f["path"], f) for f in cassandra_inventory_files(layout))


def rendered(files, hosts, name):
    """What host name gets from the files, as Ansible merges and renders them (the references to secrets.yml)."""
    variables = _trusted(cassandra_inventory_host_vars(files, hosts, name))
    templar = Templar(loader=DataLoader(), variables=variables)
    return dict((k, templar.template(trust_as_template("{{ %s }}" % k))) for k in variables)


def test_main_keeps_the_structure_secrets_hold_the_values():
    layout = cassandra_inventory_layout([node("n1", **SECRETS)], "Orders")
    files = files_of(layout)
    main = files["group_vars/orders/main.yml"]["content"]
    secrets = yaml.safe_load(files["group_vars/orders/secrets.yml"]["content"])
    assert files["group_vars/orders/secrets.yml"]["secret"] and not files["group_vars/orders/main.yml"]["secret"]
    # the JMX users whole in main.yml, each password by reference, by its user's name
    assert ("cassandra_jmx_users:\n"
            "  - access: readwrite\n"
            "    name: jmxops\n"
            '    password: "{{ vault_cassandra_jmx_users_jmxops_password }}"\n'
            "  - access: readonly\n"
            "    name: monitor\n"
            "  - access: readonly\n"
            "    name: colleague\n"
            '    password: "{{ vault_cassandra_jmx_users_colleague_password }}"\n') in main
    assert 'cassandra_cql_password: "{{ vault_cassandra_cql_password }}"\n' in main
    assert "cassandra_cql_username: opsadmin\n" in main
    assert '    keystore_password: "{{ vault_cassandra_extra_settings_server_encryption_options_keystore_password }}"\n' \
        in main and "    keystore: /etc/ks.jks\n" in main and "  networking_cache_size: 8MiB\n" in main
    assert '  JVM_EXTRA_OPTS: "{{ vault_cassandra_service_environment_jvm_extra_opts }}"\n  LOCAL_JMX: \'no\'' in main
    assert ('cassandra_jvm11_extra_options:\n  - -Xss256k\n  - "{{ vault_cassandra_jvm11_extra_options_2 }}"\n'
            '  - -Dok=1\n') in main
    assert 'cassandra_secret_env_keystore_password: "{{ vault_cassandra_secret_env_keystore_password }}"' in main
    # a file mode is not a secret
    assert "cassandra_config_file_permissions:\n  jmxremote.password:\n    mode: '0400'\n" in main
    assert secrets == {
        "vault_cassandra_jmx_users_jmxops_password": "Jmx-Pw1",
        "vault_cassandra_jmx_users_colleague_password": "Col'$#\\\"pw",
        "vault_cassandra_cql_password": "Cql-Pw1",
        "vault_cassandra_extra_settings_server_encryption_options_keystore_password": "Ks-Pw1",
        "vault_cassandra_service_environment_jvm_extra_opts": "-Dx=1 -Djavax.net.ssl.keyStorePassword=Env-Pw1",
        "vault_cassandra_jvm11_extra_options_2": "-Dmy.app.password=Opt-Pw1 -Dmy.app.user=bob",
        "vault_cassandra_secret_env_keystore_password": "Line-Pw1"}
    for value in ("Jmx-Pw1", "Cql-Pw1", "Ks-Pw1", "Env-Pw1", "Opt-Pw1", "Line-Pw1", "Col'"):
        assert value not in main
    # secrets.yml in the blocks of the variables they belong to, in their order
    assert files["group_vars/orders/secrets.yml"]["content"].startswith(
        "# JMX\nvault_cassandra_jmx_users_colleague_password: ")
    assert "\n# CQL login (the operations that read the replication)\nvault_cassandra_cql_password: Cql-Pw1\n" in \
        files["group_vars/orders/secrets.yml"]["content"]


def test_the_files_give_every_node_its_values():
    """Round trip: the files read back and rendered as Ansible does give each node exactly what it has, its own
    secrets in host_vars too (a node whose JMX password differs: its own main.yml and secrets.yml)."""
    other = [dict(u, password="Other-Pw") if u["name"] == "jmxops" else u for u in JMX_USERS]
    own = dict(SECRETS)
    own["cassandra_jmx_users"] = other
    nodes = [node("n1", **SECRETS), node("n2", **SECRETS), node("n3", **own)]
    layout = cassandra_inventory_layout(nodes, "Orders")
    files = cassandra_inventory_files(layout)
    # n3's list reads as the cluster's (the same references): only its own password, in its secrets.yml
    by_path = dict((f["path"], f["content"]) for f in files)
    assert "host_vars/n3/main.yml" not in by_path
    assert by_path["host_vars/n3/secrets.yml"] == "# JMX\nvault_cassandra_jmx_users_jmxops_password: Other-Pw\n"
    for n in nodes:
        got = rendered(files, layout["hosts"], n["name"])
        for key, value in n["vars"].items():
            assert got[key] == value, (n["name"], key)


def test_a_value_of_another_type_is_another_value():
    """8.0 is not 8: n3's dict whole in its main.yml, not left to the cluster's."""
    settings = {"phi_convict_threshold": 8, "server_encryption_options": {"keystore_password": "P"}}
    other = {"phi_convict_threshold": 8.0, "server_encryption_options": {"keystore_password": "Q"}}
    nodes = [node("n1", cassandra_extra_settings=settings), node("n2", cassandra_extra_settings=settings),
             node("n3", cassandra_extra_settings=other)]
    layout = cassandra_inventory_layout(nodes, "Orders")
    files = cassandra_inventory_files(layout)
    assert "phi_convict_threshold: 8.0" in files_of(layout)["host_vars/n3/main.yml"]["content"]
    assert rendered(files, layout["hosts"], "n3")["cassandra_extra_settings"] == other


def test_a_value_written_in_its_order_keeps_a_nodes_order():
    """cassandra_audit_logger_parameters is written in its order (KEEP_ORDER): n3's other order stays its own."""
    one = {"class_name": "x", "db_password": "P"}
    other = {"db_password": "P", "class_name": "x"}
    nodes = [node("n1", cassandra_audit_logger_parameters=one), node("n2", cassandra_audit_logger_parameters=one),
             node("n3", cassandra_audit_logger_parameters=other)]
    layout = cassandra_inventory_layout(nodes, "Orders")
    got = rendered(cassandra_inventory_files(layout), layout["hosts"], "n3")["cassandra_audit_logger_parameters"]
    assert list(got) == ["db_password", "class_name"]


def test_writing_again_gives_the_same_bytes():
    nodes = [node("n1", **SECRETS), node("n2", rack="r2", **SECRETS)]
    first = cassandra_inventory_files(cassandra_inventory_layout(nodes, "Orders"))
    again = [dict(n, vars=dict(reversed(list(n["vars"].items())))) for n in reversed(nodes)]
    assert cassandra_inventory_files(cassandra_inventory_layout(again, "Orders")) == first


@pytest.mark.parametrize("variables, main, secrets", [
    # a password that looks like a template: !unsafe in secrets.yml, the reference a template
    ({"cassandra_cql_password": "a{{b"}, 'cassandra_cql_password: "{{ vault_cassandra_cql_password }}"\n',
     "vault_cassandra_cql_password: !unsafe 'a{{b'\n"),
    # an empty password is no secret: in main.yml as it is
    ({"cassandra_cql_password": ""}, "cassandra_cql_password: ''\n", None),
    # a number
    # a number: by reference too (the template of one variable gives it back as it is: seen on 2.16 and 2.21)
    ({"cassandra_cql_password": 1234}, 'cassandra_cql_password: "{{ vault_cassandra_cql_password }}"\n',
     "vault_cassandra_cql_password: 1234\n"),
    # what a reference would not give back as it is on ansible-core 2.16 (a text True or False, one starting with [
    # or {): the variable whole in secrets.yml, under its own name, as before form B
    ({"cassandra_cql_password": "False"}, None, "cassandra_cql_password: 'False'\n"),
    ({"cassandra_jmx_users": [{"name": "a", "password": "[1,2]"}]}, None, "cassandra_jmx_users:\n  - name: a\n"),
    ({"cassandra_cql_password": "{a"}, None, "cassandra_cql_password: '{a'\n"),
    # JMX users without a name each: by their place
    ({"cassandra_jmx_users": [{"password": "a"}, {"password": "b"}]},
     '  - password: "{{ vault_cassandra_jmx_users_1_password }}"\n', "vault_cassandra_jmx_users_2_password: b\n"),
    # two places whose names read the same: the second one numbered
    ({"cassandra_extra_settings": {"a.password": "x", "a_password": "y"}},
     'a_password: "{{ vault_cassandra_extra_settings_a_password_2 }}"', "_a_password_2: y\n"),
    # the AxonOps agent's key (rc4: no secret word in its name before), not every *_key
    ({"cassandra_axonops_key": "zorglub-0", "cassandra_extra_settings": {"key_cache_size": "100MiB"}},
     'cassandra_axonops_key: "{{ vault_cassandra_axonops_key }}"\n', "vault_cassandra_axonops_key: zorglub-0\n"),
    ({"cassandra_extra_settings": {"key_cache_size": "100MiB"}}, "  key_cache_size: 100MiB\n", None),
    # a PEM private key, whatever its name
    ({"cassandra_extra_settings": {"tls": "-----BEGIN PRIVATE KEY-----\nzorglubPEM\n-----END PRIVATE KEY-----"}},
     'tls: "{{ vault_cassandra_extra_settings_tls }}"', "zorglubPEM"),
])
def test_secret_values(variables, main, secrets):
    files = files_of(cassandra_inventory_layout([node("n1", **variables)], "Orders"))
    if main is None:
        assert list(variables)[0] not in files.get("group_vars/orders/main.yml", {"content": ""})["content"]
    else:
        assert main in files["group_vars/orders/main.yml"]["content"]
    if secrets is None:
        assert "group_vars/orders/secrets.yml" not in files
    else:
        assert secrets in files["group_vars/orders/secrets.yml"]["content"]


def test_a_secret_the_split_would_leave_in_clear_goes_whole():
    """A list named as a secret's: each item whole (a mapping too), never a value of it left in main.yml."""
    public, secrets, owners = _split_secrets({"my_passwords": [{"name": "a", "x": "1"}, "c"]})
    assert public == {"my_passwords": "{{ vault_my_passwords }}"}
    assert secrets == {"vault_my_passwords": [{"name": "a", "x": "1"}, "c"]} and owners == {
        "vault_my_passwords": "my_passwords"}


def test_a_secret_the_split_leaves_in_clear_goes_whole(monkeypatch):
    """(the guard behind the split: never a secret in main.yml) a split that missed one: the variable whole."""
    from ansible_collections.community.cassandra.plugins.plugin_utils import cassandra_import_files
    monkeypatch.setattr(cassandra_import_files, "_vault_split", lambda key, value, *args: value)
    public, secrets, owners = _split_secrets({"cassandra_cql_password": "Cql-Pw1"})
    assert public == {"cassandra_cql_password": "{{ vault_cassandra_cql_password }}"}
    assert secrets == {"vault_cassandra_cql_password": "Cql-Pw1"}


def test_jmx_users_whose_names_read_the_same_by_their_places():
    public, secrets, dummy = _split_secrets({"cassandra_jmx_users": [{"name": "ops-1", "password": "a"},
                                                                     {"name": "ops_1", "password": "b"}]})
    assert sorted(secrets) == ["vault_cassandra_jmx_users_1_password", "vault_cassandra_jmx_users_2_password"]


def test_the_report_says_the_files_written_again_once():
    from ansible_collections.community.cassandra.plugins.filter.cassandra_import_report import _restyled
    changes = {"restyled": ["group_vars/orders/main.yml", "host_vars/n1/secrets.yml"]}
    assert _restyled(["group_vars/orders/main.yml", "host_vars/n1/secrets.yml"], changes) == (
        " 2 files written again in this release's layout (secrets as vault_* variables, lists indented).")
    assert _restyled(["group_vars/orders/main.yml"], changes, "would be written again").startswith(
        " 1 file would be written again")
    assert _restyled([], changes) == "" and _restyled(["x"], {}) == ""


def test_yaml_style_one_dumper():
    """Lists indented under their key, a long value on one line, non-ASCII as it is; the hosts file as Ansible's
    to_nice_yaml wrote it (no list there)."""
    long = "x" * 120
    layout = cassandra_inventory_layout([node("n1", cassandra_seeds=["10.0.0.1", "10.0.0.2"],
                                              cassandra_log_pattern=long, cassandra_medusa_prefix="caf\u00e9")],
                                        "Orders")
    main = files_of(layout)["group_vars/orders/main.yml"]["content"]
    assert "cassandra_seeds:\n  - 10.0.0.1\n  - 10.0.0.2\n" in main
    assert "cassandra_log_pattern: %s\n" % long in main
    assert "cassandra_medusa_prefix: caf\u00e9\n" in main
    from ansible.plugins.filter.core import to_nice_yaml
    assert cassandra_inventory_yaml(layout["hosts"]) == to_nice_yaml(layout["hosts"], indent=2, sort_keys=False)


def _written(layout):
    return dict((f["path"], cassandra_inventory_generated(f["content"], layout["cluster_group"], f["path"]))
                for f in cassandra_inventory_files(layout))


def test_own_values_follow_the_reference():
    """The CQL login an earlier import wrote: the password through its reference to secrets.yml; one a release
    before wrote whole in secrets.yml; a secrets.yml with an !unsafe value read too."""
    keys = ["cassandra_cql_username", "cassandra_cql_password"]
    for password in ("Cql-Pw1", "a{{b"):
        layout = cassandra_inventory_layout([node("n1", cassandra_cql_username="admin",
                                                  cassandra_cql_password=password,
                                                  cassandra_jmx_users=[{"name": "x", "password": "{%y"}])], "Orders")
        assert cassandra_inventory_own_values(_written(layout), "orders", keys) == {
            "cassandra_cql_username": "admin", "cassandra_cql_password": password}
    old = {"group_vars/orders/main.yml": GENERATED % "orders" + "\ncassandra_cql_username: admin\n",
           "group_vars/orders/secrets.yml": GENERATED % "orders" + "\ncassandra_cql_password: Old-Pw\n"}
    assert cassandra_inventory_own_values(old, "orders", keys)["cassandra_cql_password"] == "Old-Pw"
    # a reference to a vault_ variable not there: no password kept
    old["group_vars/orders/secrets.yml"] = GENERATED % "orders" + "\n"
    old["group_vars/orders/main.yml"] += 'cassandra_cql_password: "{{ vault_cassandra_cql_password }}"\n'
    assert cassandra_inventory_own_values(old, "orders", keys) == {"cassandra_cql_username": "admin"}
    assert VAULT_REF.match("{{ vault_cassandra_cql_password }}")


def test_files_of_an_earlier_layout_are_said_rewritten_once():
    layout = cassandra_inventory_layout([node("n1", **SECRETS)], "Orders")
    files = cassandra_inventory_files(layout)
    now = _written(layout)
    assert cassandra_inventory_restyled(now, files) == []
    head = GENERATED % "orders" + "\n"
    old = {"group_vars/orders/main.yml": head + "# Cluster & topology\ncassandra_seeds:\n- 10.0.0.1\n",
           "group_vars/orders/secrets.yml": head + "# JMX\ncassandra_jmx_users:\n  - name: x\n    password: y\n",
           "orders.yml": "all: {}\n"}
    assert cassandra_inventory_restyled(old, files) == ["group_vars/orders/main.yml", "group_vars/orders/secrets.yml"]
    # a main.yml with no list, next to a secrets.yml of whole variables: it takes them, said too
    old["group_vars/orders/main.yml"] = head + "# Cluster & topology\ncassandra_cluster_name: Orders\n"
    assert cassandra_inventory_restyled(old, files) == ["group_vars/orders/main.yml", "group_vars/orders/secrets.yml"]
    # a main.yml alone with a list at its key's indent; a .j2 snippet of the import's: never
    alone = {"group_vars/orders/main.yml": old["group_vars/orders/main.yml"].replace(
        "cassandra_cluster_name: Orders\n", "cassandra_seeds:\n- 10.0.0.1\n")}
    assert cassandra_inventory_restyled(alone, files) == ["group_vars/orders/main.yml"]
    j2 = [{"path": "group_vars/orders/logback.xml.snippet.j2", "secret": False, "content": "x\n"}]
    assert cassandra_inventory_restyled({j2[0]["path"]: head + "a:\n- 1\n"}, j2) == []
    # a file of yours at that path (no first line of the import's): not the import's, not said
    assert cassandra_inventory_restyled({"group_vars/orders/main.yml": "a:\n- 1\n"}, files) == []


def _users_nodes():
    return [node("n%d" % i, cassandra_cluster_name="Orders", cassandra_medusa_prefix="cassandra_Orders",
                 cassandra_jmx_users=[{"name": "jmxops", "password": "Jmx-Pw1", "access": "readwrite"}])
            for i in (1, 2, 3)]


def test_a_template_of_yours_rendered_with_your_variables():
    """Your local.yml lists the JMX users with passwords from your vault, and a Medusa prefix made of the cluster
    name: where they give each node its value, the import writes neither over yours nor says they differ."""
    theirs = [{"path": "group_vars/all/local.yml", "content":
               'cassandra_jmx_users:\n  - name: jmxops\n    password: "{{ vault_jmx_ops }}"\n    access: readwrite\n'
               'cassandra_medusa_prefix: "cassandra_{{ cassandra_cluster_name }}"\n'},
              {"path": "group_vars/all/vault.yml", "content": "vault_jmx_ops: Jmx-Pw1\n"}]
    layout = cassandra_inventory_layout_over(_users_nodes(), "Orders", theirs)
    assert layout["group_vars"]["orders"] == {"cassandra_cluster_name": "Orders"}
    assert layout["yours"] == [] and layout["not_compared"] == []
    assert "cassandra_jmx_users" not in str(cassandra_inventory_files(layout))
    # a password of yours the nodes do not have: the node's written (in form B), listed as yours differing
    theirs[1]["content"] = "vault_jmx_ops: Another-Pw\n"
    layout = cassandra_inventory_layout_over(_users_nodes(), "Orders", theirs)
    assert sorted(y["node"] for y in layout["yours"] if y["key"] == "cassandra_jmx_users") == ["n1", "n2", "n3"]
    files = files_of(layout)
    assert '"{{ vault_cassandra_jmx_users_jmxops_password }}"' in files["group_vars/orders/main.yml"]["content"]
    # what cannot be rendered here (a fact, a filter, a vaulted file without its password): not compared, said
    for content in ('cassandra_medusa_prefix: "{{ ansible_facts.fqdn }}"\n',
                    'cassandra_medusa_prefix: "{{ cassandra_cluster_name | regex_replace(\'O\', \'o\') }}"\n'):
        layout = cassandra_inventory_layout_over(_users_nodes(), "Orders",
                                                 [{"path": "group_vars/all/local.yml", "content": content}])
        assert layout["not_compared"] == ["cassandra_medusa_prefix"]
        assert layout["group_vars"]["orders"]["cassandra_medusa_prefix"] == "cassandra_Orders"
    layout = cassandra_inventory_layout_over(_users_nodes(), "Orders", [theirs[0], {
        "path": "group_vars/all/vault.yml", "content": None}])
    assert layout["not_compared"] == ["cassandra_jmx_users"]


@pytest.mark.parametrize("content", [
    # a variable the import does not read (another source may set it): even behind default()
    'cassandra_medusa_prefix: "{{ my_prefix | default(\'cassandra_Orders\') }}"\n',
    # one made of a fact, then used by another
    'my_a: "{{ ansible_hostname }}"\nmy_b: "{{ my_a }}-x"\ncassandra_medusa_prefix: "{{ my_b }}"\n',
    # an inline vaulted value of yours, in a mapping
    'my_creds:\n  p: !vault |\n    $ANSIBLE_VAULT;1.1;AES256\n    3031\ncassandra_medusa_prefix: "{{ my_creds.p }}"\n',
])
def test_what_your_template_is_made_of_unknown_here_is_not_compared(content):
    layout = cassandra_inventory_layout_over(_users_nodes(), "Orders",
                                             [{"path": "group_vars/all/local.yml", "content": content}])
    assert layout["not_compared"] == ["cassandra_medusa_prefix"] and layout["yours"] == []
    assert layout["group_vars"]["orders"]["cassandra_medusa_prefix"] == "cassandra_Orders"


def test_a_variable_of_yours_alone_keeps_its_type():
    """"{{ my_cis }}" gives my_cis' value itself, as Ansible does: a text "2" is not the node's number 2."""
    nodes = [node("n1", cassandra_extra_settings={"column_index_cache_size": 2})]
    theirs = [{"path": "group_vars/all/local.yml", "content":
               'my_cis: "2"\ncassandra_extra_settings:\n  column_index_cache_size: "{{ my_cis }}"\n'}]
    layout = cassandra_inventory_layout_over(nodes, "Orders", theirs)
    assert layout["from_yours"] == {} and layout["group_vars"]["orders"]["cassandra_extra_settings"] == {
        "column_index_cache_size": 2}
    theirs[0]["content"] = theirs[0]["content"].replace('my_cis: "2"', "my_cis: 2")
    assert "cassandra_extra_settings" in cassandra_inventory_layout_over(nodes, "Orders", theirs)["from_yours"]["n1"]


def test_a_value_of_yours_that_gives_a_template_is_not_compared():
    theirs = [{"path": "group_vars/all/local.yml", "content":
               'my_a: !unsafe "{{ b }}"\ncassandra_medusa_prefix: "{{ my_a }}-x"\n'}]
    layout = cassandra_inventory_layout_over(_users_nodes(), "Orders", theirs)
    assert layout["not_compared"] == ["cassandra_medusa_prefix"] and layout["yours"] == []


def test_a_vault_name_of_yours_is_never_taken():
    """Your own vault_cassandra_cql_password (the Ansible docs' convention) could win over the import's (a file
    sorted after secrets.yml, a host's): the import names its own another way."""
    theirs = [{"path": "group_vars/orders/vault.yml", "content": "vault_cassandra_cql_password: mine\n"}]
    layout = cassandra_inventory_layout_over([node("n1", cassandra_cql_password="Cql-Pw1")], "Orders", theirs)
    files = files_of(layout)
    assert 'cassandra_cql_password: "{{ vault_cassandra_cql_password_2 }}"' in files["group_vars/orders/main.yml"][
        "content"]
    assert "vault_cassandra_cql_password_2: Cql-Pw1\n" in files["group_vars/orders/secrets.yml"]["content"]


def test_the_flush_cache_option_reaches_the_inventory_read_again(monkeypatch):
    from ansible.module_utils.common.collections import ImmutableDict
    from ansible_collections.community.cassandra.plugins.plugin_utils import cassandra_inventory_hostvars
    seen = []
    monkeypatch.setattr(cassandra_inventory_hostvars, "InventoryManager", lambda **kw: seen.append(kw["cache"]))
    for flush, cache in ((True, False), (False, True), (None, True)):
        monkeypatch.setattr(cassandra_inventory_hostvars.context, "CLIARGS", ImmutableDict(flush_cache=flush))
        cassandra_inventory_hostvars.inventory_manager(DataLoader(), ["inv"])
        assert seen[-1] is cache

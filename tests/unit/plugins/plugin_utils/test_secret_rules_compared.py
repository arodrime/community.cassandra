# Copyright: Contributors to the community.cassandra collection
# GNU General Public License v3.0+ (see COPYING or https://www.gnu.org/licenses/gpl-3.0.txt)

# The collection has three rules of what is a secret: cassandra_secrets (the controller's output, import_cluster),
# its node-side port in cassandra_config_read (the config diff a node shows; the controller's apply_config preview
# too) and cassandra_medusa's SECRET_KEY (medusa.ini's keys). The first two are the same rule (rc6); this table
# pins where medusa's differs, so that a change to one of them is a deliberate one (and this table is updated with it).

from __future__ import absolute_import, division, print_function
__metaclass__ = type

import pytest

from ansible_collections.community.cassandra.plugins.filter.cassandra_medusa import SECRET_KEY as MEDUSA_KEY
from ansible_collections.community.cassandra.plugins.plugin_utils import cassandra_config_read as node
from ansible_collections.community.cassandra.plugins.plugin_utils import cassandra_secrets as secrets

# a name -> masked by (cassandra_secrets, cassandra_config_read on the node, medusa.ini's rule), as "name: value"
# in a line (medusa: the key alone)
RULES = [
    ("db_password", True, True, True),
    ("passwd", True, True, True),
    ("my_secret", True, True, True),
    ("private_key", True, True, False),
    ("sse_c_key", True, True, True),
    ("access_key", True, True, True),
    ("key_material", True, True, False),
    ("auth_token", True, True, False),
    ("ca_key", True, True, False),
    ("store_kspw", True, True, True),
    ("store_tspw", True, True, True),
    ("cassandra_pw", True, True, False),
    ("user_pass", True, True, False),
    ("db_pwd", True, True, False),  # (the node: as _pw inside a name)
    ("authorization", True, True, False),
    ("headers", True, True, False),
    ("token", True, True, False),
    # (rc6: the node's rule made the controller's, its diffs shown by default in a real run of apply_config)
    ("api_token", True, True, False),
    ("apikey", True, True, False),
    ("access_token", True, True, False),
    ("bearer_token", True, True, False),
    ("refresh_token", True, True, False),
    ("session_token", True, True, False),
    ("private_token", True, True, False),
    ("passphrase", True, True, False),
    ("encryption_key", True, True, False),
    ("aws_credentials", True, True, False),
    ("cassandra_axonops_key", True, True, False),
    # none of them
    ("num_tokens", False, False, False),
    ("initial_token", False, False, False),
    ("keystore", False, False, False),
]


@pytest.mark.parametrize("name, controller, on_node, medusa", RULES)
def test_the_three_secret_rules(name, controller, on_node, medusa):
    line = "%s: hunter2" % name
    assert (secrets.mask(line) != line, node.masked([line]) != [line], bool(MEDUSA_KEY.search(name))) \
        == (controller, on_node, medusa)


def test_a_pem_private_key_masked_by_both_line_rules():
    # (medusa's rule: a key's name only)
    pem = ["tls: |", "  -----BEGIN PRIVATE KEY-----", "  MIIEzorglub", "  -----END PRIVATE KEY-----", "next: 1"]
    shown = ["tls: |", "  ****", "  ****", "  ****", "next: 1"]
    assert secrets.mask("\n".join(pem)).split("\n") == shown
    assert node.masked([line + "\n" for line in pem]) == [line + "\n" for line in shown]
    line = 'k: "-----BEGIN RSA PRIVATE KEY-----MIIEzorglub-----END RSA PRIVATE KEY-----"'
    assert secrets.mask(line) == node.masked([line])[0] == 'k: "****"'


def test_a_pem_begin_never_closed_masks_its_own_line_only():
    # (rc4 integration audit F2: a BEGIN in a comment masked the rest of the file, a real change then unseen)
    text = ["# paste a -----BEGIN RSA PRIVATE KEY----- block below", "cluster_name: x", "num_tokens: 16"]
    shown = ["# paste a ****", "cluster_name: x", "num_tokens: 16"]
    assert secrets.mask("\n".join(text)).split("\n") == shown
    assert node.masked([line + "\n" for line in text]) == [line + "\n" for line in shown]


@pytest.mark.parametrize("name", ["pw", "pass", "credentials", "credential"])
def test_a_nested_key_named_as_a_secret_alone_masked_in_a_line(name):
    # (rc4 integration audit F1: hidden() took auth: {pw: ...} for a secret, the line rule showed "pw: zorglub" in
    # a diff and its report)
    assert secrets.hidden("cassandra_extra_settings", {"auth": {name: "zorglub"}})
    assert secrets.mask("    %s: zorglub" % name) == "    %s: ****" % name
    assert secrets.mask("bypass: 1\ncompass: 2\npw_file: /x") == "bypass: 1\ncompass: 2\npw_file: /x"


@pytest.mark.parametrize("text, shown", [
    # a key cut short (a run's output tail): its body masked, the next setting shown
    (["k: |", "  -----BEGIN PRIVATE KEY-----", "  MIIEzorglub", "x: 1"], ["k: |", "  ****", "  ****", "x: 1"]),
    # a BEGIN in a comment, then a real key: only the comment's end and the key masked
    (["# put -----BEGIN RSA PRIVATE KEY----- here", "num_tokens: 16", "k: |", "  -----BEGIN PRIVATE KEY-----",
      "  MIIEzorglub", "  -----END PRIVATE KEY-----", "x: 1"],
     ["# put ****", "num_tokens: 16", "k: |", "  ****", "  ****", "  ****", "x: 1"])])
def test_a_pem_key_ends_at_its_end_or_its_last_body_line(text, shown):
    # (rc4 integration re-audit R1, R2)
    assert secrets.mask("\n".join(text)).split("\n") == shown
    assert node.masked([line + "\n" for line in text]) == [line + "\n" for line in shown]


def test_a_dotted_pw_ending_masked_in_a_line():
    # (rc4 integration re-audit: -Dx.pw=..., a JVM option, was shown and imported in clear)
    assert secrets.mask("-Dx.pw=zorglub") == "-Dx.pw=****"
    assert secrets.mask("-Dx.pwd_hint=1 -Dx.pw_file=/a") == "-Dx.pwd_hint=1 -Dx.pw_file=/a"


# (rc6 secret audit A1) every line the controller masks, the node masks too: apply_config's real run shows the
# node's diffs before its question, its run report keeps them
LINES = [line.replace("{v}", "S3CR") for line in (
    "audit_api_key: {v}", "keyStorePassphrase={v}", "-Djavax.net.ssl.keyStorePassphrase={v}", "-Ddd.api_key={v}",
    "db.pw={v}", "user_pwd: {v}", "pw: {v}", "pass: {v}", "credentials: {v}", "x.credentials={v}", "aws_credentials = {v}",
    "JVM_OPTS=\"$JVM_OPTS -Dx.session_token={v}\"", "nodetool -u u -pw {v} status", "nodetool --password {v} status",
    "cqlsh -u u -p {v}", "encryption_key: {v}", "cassandra_axonops_key: {v}", "  bearer_token: '{v}'", "refresh_token={v}",
    "headers: {v}", "token: {v}", "authorization: {v}", "my_secret: {v}")]
CLEAR = ["num_tokens: 16", "initial_token: 1", "credentials_validity: 2000ms", "key_cache_size: 100MiB",
         "-Dcom.sun.management.jmxremote.password.file=/etc/cassandra/jmxremote.password", "mkdir -p /x",
         "credentials_update_interval: 1s", "PWD=/tmp"]


@pytest.mark.parametrize("line", LINES)
def test_the_node_masks_every_line_the_controller_masks(line):
    assert secrets.mask(line) != line
    shown = node.masked([line + "\n"])[0]
    assert "S3CR" not in shown and "****" in shown, shown


@pytest.mark.parametrize("line", CLEAR)
def test_the_node_leaves_what_the_controller_leaves(line):
    assert secrets.mask(line) == line and node.masked([line + "\n"]) == [line + "\n"]


def test_an_option_s_line_continued_never_hides_the_next_line_s_secret():
    # (rc6 secret audit round 2, A1) a -pw line ending in a backslash: the next line still read for its own secret,
    # whose value runs on to a third line; as the controller masks it
    text = ['nodetool -u admin -pw hunter2 \\', '  status; export DB_PASSWORD="first', 'S3CR_second"', "next=1"]
    shown = node.masked([line + "\n" for line in text])
    assert [line.rstrip("\n") for line in shown] == secrets.mask("\n".join(text)).split("\n")
    assert "hunter2" not in "".join(shown) and "S3CR" not in "".join(shown) and "first" not in "".join(shown)


def test_mask_lines_masks_a_key_s_value_and_a_pem_block():
    # (audit r4 A1: cassandra_axonops_key and a PEM key, no secret word in their names; the shared rule since rc4)
    text = ("cassandra_axonops_key: zorglub-AXKEY\ncassandra_ssl_server_key: |\n  -----BEGIN PRIVATE KEY-----\n"
            "  zorglubPEM\n  -----END PRIVATE KEY-----\nother: |\n  -----BEGIN RSA PRIVATE KEY-----\n  zorglubRSA\n"
            "  -----END RSA PRIVATE KEY-----\nkept: 1\n")
    lines = secrets.mask_lines(text.splitlines())
    assert "zorglub" not in "\n".join(lines) and lines[0] == "cassandra_axonops_key: ****" and lines[-1] == "kept: 1"
    # (audit r5 C1: a PEM on one line: the key alone)
    lines = secrets.mask_lines(['cert: "-----BEGIN PRIVATE KEY-----zorglub-----END PRIVATE KEY-----"', "kept: 1"])
    assert lines == ['cert: "****"', "kept: 1"], lines

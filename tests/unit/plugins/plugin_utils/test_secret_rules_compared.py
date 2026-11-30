# Copyright: Contributors to the community.cassandra collection
# GNU General Public License v3.0+ (see COPYING or https://www.gnu.org/licenses/gpl-3.0.txt)

# The collection has three rules of what is a secret: cassandra_secrets (the controller's output, import_cluster),
# its node-side port in cassandra_config_read (the config diff a node shows; the controller's apply_config preview
# too) and cassandra_medusa's SECRET_KEY (medusa.ini's keys). They are not the same today: this table pins where
# they differ, so that a change to one of them is a deliberate one (and this table is updated with it).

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
    # cassandra_secrets only
    ("api_token", True, False, False),
    ("apikey", True, False, False),
    ("access_token", True, False, False),
    ("bearer_token", True, False, False),
    ("refresh_token", True, False, False),
    ("session_token", True, False, False),
    ("private_token", True, False, False),
    ("passphrase", True, False, False),
    ("encryption_key", True, False, False),
    ("aws_credentials", True, False, False),
    ("cassandra_axonops_key", True, False, False),  # (an inventory variable: in no file the node diffs)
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
    # drift_fix's diff and its report)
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

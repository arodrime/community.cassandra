from __future__ import (absolute_import, division, print_function)
__metaclass__ = type

from ansible_collections.community.cassandra.plugins.filter.cassandra_accounts import (
    cassandra_accounts_found, cassandra_accounts_warnings, cassandra_accounts_lookups, cassandra_accounts_refusal)


def _wanted(user="cassandra", group="cassandra", uid="", gid="", users=(), groups=()):
    return {"users": [["cassandra_user", user], ["cassandra_service_user", user], ["cassandra_config_user", "root"]]
            + [list(u) for u in users],
            "groups": [["cassandra_group", group], ["cassandra_service_group", group], ["cassandra_config_group", group]]
            + [list(g) for g in groups], "uid": uid, "gid": gid}


ROOT = "passwd:root\troot:x:0:0:root:/root:/bin/bash"


def _read(*entries, **kw):
    return ["package\t%s" % ("yes" if kw.get("package") else "no"), ROOT] + list(entries)


def _kinds(found):
    return [(r["what"], r["name"], r["kind"]) for r in found["refused"]]


def test_each_name_is_looked_up_once_then_the_ids_asked():
    assert cassandra_accounts_lookups(_wanted()) == ["passwd:cassandra", "passwd:root", "group:cassandra"]
    assert cassandra_accounts_lookups(_wanted(group="dba", uid=4001, gid="04000", groups=[["x_group", "agents"]])) == [
        "passwd:cassandra", "passwd:root", "group:dba", "group:agents", "uid:4001", "gid:4000"]
    # (an id that is no number: not looked up, refused)
    assert cassandra_accounts_lookups(_wanted(gid="abc")) == ["passwd:cassandra", "passwd:root", "group:cassandra"]


def test_the_package_user_and_group_absent_are_left_to_the_package():
    found = cassandra_accounts_found(_read("passwd:cassandra\t", "group:cassandra\t"), _wanted())
    assert found == {"refused": [], "create": [], "ids": {"group": "", "user": ""}, "package": False, "members": []}
    # the package installed: it creates them on install only
    found = cassandra_accounts_found(_read("passwd:cassandra\t", "group:cassandra\t", package=True), _wanted())
    assert _kinds(found) == [("group", "cassandra", "absent"), ("user", "cassandra", "absent")]
    assert all(r["package"] for r in found["refused"])


def test_another_name_absent_is_refused_whatever_the_package():
    for package in (False, True):
        found = cassandra_accounts_found(_read("group:dba\t", "passwd:cassandra\tcassandra:x:9:9::/:/x", package=package),
                                         _wanted(group="dba"))
        # (the package there: no id offered, a group is created before the packages only)
        assert found["refused"] == [{"what": "group", "name": "dba", "var": "cassandra_group",
                                     "id_var": "" if package else "cassandra_group_gid", "kind": "absent",
                                     "package": package, "part": "core"}]
    # a name of another role's variable only: no id option to offer
    agents = [["cassandra_axonops_cassandra_group", "agents"]]
    found = cassandra_accounts_found(_read("group:agents\t"), _wanted(groups=agents))
    assert found["refused"] == [{"what": "group", "name": "agents", "var": "cassandra_axonops_cassandra_group",
                                 "id_var": "", "kind": "absent", "package": False, "part": "axonops"}]
    assert cassandra_accounts_refusal(["n1"], {"n1": {"_cassandra_accounts": found}})[-1] == (
        "WAY OUT  create group agents on n1, or set cassandra_axonops_cassandra_group to a group the nodes have, then"
        " run again.")


def test_present_names_are_not_refused():
    found = cassandra_accounts_found(_read("passwd:svc\tsvc:x:1500:1500::/home/svc:/bin/sh", "group:dba\tdba:*:4000:"),
                                     _wanted(user="svc", group="dba"))
    assert found["refused"] == [] and found["ids"] == {"group": "4000", "user": "1500"}


def test_an_id_asked_absent_is_created_the_group_first():
    found = cassandra_accounts_found(_read("group:dba\t", "passwd:cassandra\t", "gid:4000\t", "uid:4001\t"),
                                     _wanted(group="dba", uid="4001", gid=4000))
    assert found["refused"] == []
    assert found["create"] == [{"what": "group", "name": "dba", "id": "4000"},
                               {"what": "user", "name": "cassandra", "id": "4001", "group": "dba"}]


def test_a_user_created_with_the_package_group_absent_gets_it_made_as_the_package_does():
    found = cassandra_accounts_found(_read("passwd:cassandra\t", "group:cassandra\t"), _wanted(uid="4001"))
    assert found["create"] == [{"what": "group", "name": "cassandra", "id": ""},
                               {"what": "user", "name": "cassandra", "id": "4001", "group": "cassandra"}]
    # there already: only the user
    found = cassandra_accounts_found(_read("passwd:cassandra\t", "group:cassandra\tcassandra:x:999:"), _wanted(uid="4001"))
    assert found["create"] == [{"what": "user", "name": "cassandra", "id": "4001", "group": "cassandra"}]
    # the package installed: both refused, nothing made after the packages
    found = cassandra_accounts_found(_read("passwd:cassandra\t", "group:cassandra\t", package=True), _wanted(uid="4001"))
    assert _kinds(found) == [("group", "cassandra", "absent"), ("user", "cassandra", "absent")]
    assert found["create"] == []
    # another group absent without its gid: refused, not made
    found = cassandra_accounts_found(_read("passwd:cassandra\t", "group:dba\t"), _wanted(group="dba", uid="4001"))
    assert _kinds(found) == [("group", "dba", "absent")]
    assert [c["what"] for c in found["create"]] == ["user"]  # (refused before it is created)


def test_an_id_asked_present_the_same_is_nothing_to_do():
    found = cassandra_accounts_found(_read("group:dba\tdba:x:4000:", "passwd:cassandra\tcassandra:x:4001:4000::/:/x"),
                                     _wanted(group="dba", uid="4001", gid="04000"))
    assert found["refused"] == [] and found["create"] == []


def test_an_id_asked_present_another_is_refused():
    found = cassandra_accounts_found(_read("group:dba\tdba:x:4002:", "passwd:cassandra\tcassandra:x:999:4002::/:/x"),
                                     _wanted(group="dba", uid="4001", gid="4000"))
    assert [(r["name"], r["kind"], r["found"], r["want"]) for r in found["refused"]] == [
        ("dba", "other", "4002", "4000"), ("cassandra", "other", "999", "4001")]
    assert found["create"] == []


def test_an_id_asked_another_has_is_refused():
    found = cassandra_accounts_found(_read("group:dba\t", "gid:4000\tothers:x:4000:", "passwd:cassandra\t",
                                           "uid:4001\tbob:x:4001:4001::/:/x"), _wanted(group="dba", uid="4001", gid="4000"))
    assert [(r["name"], r["kind"], r["found"]) for r in found["refused"]] == [
        ("dba", "taken", "others"), ("cassandra", "taken", "bob")]
    assert found["create"] == []


def test_an_id_that_is_no_number_is_refused():
    for bad in ("abc", "-1", "4000.5", True, "2147483648"):
        found = cassandra_accounts_found(_read("group:cassandra\t"), _wanted(gid=bad))
        assert _kinds(found) == [("group", "cassandra", "invalid")], bad
    assert cassandra_accounts_found(_read(), _wanted(gid=" "))["refused"] == []  # (blank: none asked)


def _nodes(found, *names):
    return dict((n, {"_cassandra_accounts": found}) for n in names)


def test_the_refusal_says_each_fact_once_with_its_nodes():
    found = cassandra_accounts_found(_read("group:dba\t"), _wanted(group="dba"))
    nodes = ["node1", "node2", "node3"]
    assert cassandra_accounts_refusal(nodes, _nodes(found, *nodes)) == [
        "group dba (cassandra_group) is not on node1..node3",
        "nothing in this run creates it", "the Cassandra package creates the group cassandra only",
        "WAY OUT  set cassandra_group_gid (the collection then creates it with that gid), create group dba on node1..node3,"
        " or set cassandra_group to a group the nodes have, then run again."]
    assert cassandra_accounts_refusal(nodes, {}) == []
    # the role on its own node
    lines = cassandra_accounts_refusal(["node1"], _nodes(found, "node1"), unchanged=True)
    assert lines[-2:] == ["Its Cassandra packages were not changed.", lines[-1]] and lines[-1].startswith("WAY OUT  ")


def test_several_refusals_one_way_out_a_line():
    hostvars = _nodes(cassandra_accounts_found(_read("group:dba\t", "passwd:svc\t"),
                                               _wanted(user="svc", group="dba")), "n1")
    hostvars.update(_nodes(cassandra_accounts_found(_read("group:dba\tdba:x:5:", "passwd:svc\t"),
                                                    _wanted(user="svc", group="dba")), "n2"))
    assert cassandra_accounts_refusal(["n1", "n2"], hostvars) == [
        "group dba (cassandra_group) is not on n1",
        "nothing in this run creates it", "the Cassandra package creates the group cassandra only",
        "user svc (cassandra_user) is not on n1, n2",
        "nothing in this run creates it", "the Cassandra package creates the user cassandra only",
        "WAY OUT  each of these, then run again:",
        "  set cassandra_group_gid (the collection then creates it with that gid), create group dba on n1, or"
        " set cassandra_group to a group the nodes have",
        "  set cassandra_user_uid (the collection then creates it with that uid), create user svc on n1, n2,"
        " or set cassandra_user to a user the nodes have"]


def test_the_package_ones_once_it_is_installed_say_so():
    found = cassandra_accounts_found(_read("passwd:cassandra\tcassandra:x:9:9::/:/x", "group:cassandra\t", package=True),
                                     _wanted())
    assert cassandra_accounts_refusal(["n1"], _nodes(found, "n1"))[1:3] == [
        "nothing in this run creates it", "the Cassandra package is installed there"]
    # (a run that writes nothing as it: a WARNING)
    assert cassandra_accounts_refusal(["n1"], _nodes(found, "n1"), writes={}) == []
    assert cassandra_accounts_warnings(["n1"], _nodes(found, "n1"))[1:3] == [
        "         nothing in this run creates it", "         the Cassandra package is installed there"]


def test_another_id_offers_the_one_there_only_when_every_node_has_it():
    def found(gid):
        return cassandra_accounts_found(_read("group:dba\tdba:x:%s:" % gid), _wanted(group="dba", gid="4000"))
    same = cassandra_accounts_refusal(["n1", "n2"], dict(_nodes(found(4001), "n1"), **_nodes(found(4001), "n2")))
    assert same == ["group dba (cassandra_group) has gid 4001 on n1, n2", "cassandra_group_gid asks for 4000",
                    "an existing gid is never changed: files are owned by it",
                    'WAY OUT  set cassandra_group_gid to "4001" (the gid it has), or to "" (no gid asked: each node keeps the one it has), then run again.']
    # (a node with the gid asked: offering the other would refuse it next)
    mixed = cassandra_accounts_refusal(["n1", "n2"], dict(_nodes(found(4001), "n1"), **_nodes(found(4000), "n2")))
    assert mixed == ["group dba (cassandra_group) has gid 4001 on n1", "cassandra_group_gid asks for 4000",
                     "an existing gid is never changed: files are owned by it",
                     'WAY OUT  set cassandra_group_gid to "" (no gid asked: each node keeps the one it has), then run again.']


def test_the_other_refusals_said():
    taken = cassandra_accounts_found(_read("passwd:cassandra\t", "uid:4001\tbob:x:4001:1::/:/x"), _wanted(uid="4001"))
    assert cassandra_accounts_refusal(["n1"], _nodes(taken, "n1")) == [
        "user cassandra (cassandra_user) is not on n1", "uid 4001 (cassandra_user_uid) is already used by user bob there",
        "WAY OUT  set cassandra_user_uid to a uid free on every node, then run again."]
    invalid = cassandra_accounts_found(_read(), _wanted(uid="x1"))
    assert cassandra_accounts_refusal(["n1"], _nodes(invalid, "n1")) == [
        'cassandra_user_uid is "x1" on n1', "a uid is a whole number from 0 to 2147483647",
        'WAY OUT  set cassandra_user_uid to a whole number, or to "" (no uid asked), then run again.']


def test_both_ids_asked_the_package_group_made_once():
    found = cassandra_accounts_found(_read("passwd:cassandra\t", "group:cassandra\t"), _wanted(uid="4001", gid="4000"))
    assert found["create"] == [{"what": "group", "name": "cassandra", "id": "4000"},
                               {"what": "user", "name": "cassandra", "id": "4001", "group": "cassandra"}]


def test_the_same_way_out_said_once():
    def found(gid):
        return cassandra_accounts_found(_read("group:dba\tdba:x:%s:" % gid), _wanted(group="dba", gid="4000"))
    lines = cassandra_accounts_refusal(["n1", "n2"], dict(_nodes(found(4001), "n1"), **_nodes(found(4002), "n2")))
    assert lines[-1] == 'WAY OUT  set cassandra_group_gid to "" (no gid asked: each node keeps the one it has), then run again.'
    assert len([x for x in lines if x.startswith("WAY OUT")]) == 1 and len(lines) == 7


def test_an_empty_name_is_not_read():
    assert cassandra_accounts_lookups(_wanted(group="")) == ["passwd:cassandra", "passwd:root"]
    assert cassandra_accounts_found(_read(), _wanted(group="", gid="4000"))["create"] == []


def test_an_id_asked_creates_only_before_the_package():
    # (a node that has the package: no run creates it there; refused where the run writes as it, the id said unused,
    # no id offered)
    found = cassandra_accounts_found(_read("group:dba\t", "gid:4000\t", "passwd:cassandra\tcassandra:x:9:9::/:/x",
                                           package=True), _wanted(group="dba", gid="4000"))
    assert found["create"] == []
    assert cassandra_accounts_refusal(["n1"], _nodes(found, "n1")) == [
        "group dba (cassandra_group) is not on n1", "nothing in this run creates it",
        "the Cassandra package is installed there", "cassandra_group_gid creates it only on a node without the package",
        "WAY OUT  create group dba on n1, or set cassandra_group to a group the nodes have, then run again."]


def test_the_largest_id_is_taken():
    found = cassandra_accounts_found(_read("passwd:cassandra\t", "group:cassandra\tcassandra:x:9:"),
                                     _wanted(uid="2147483647"))
    assert found["refused"] == [] and found["create"][0]["id"] == "2147483647"


def test_a_node_without_the_group_leaves_the_one_offered_to_the_others():
    # (n2 has no group dba yet: its empty id is no gid of its own)
    other = cassandra_accounts_found(_read("group:dba\tdba:x:4001:"), _wanted(group="dba", gid="4000"))
    absent = cassandra_accounts_found(_read("group:dba\t", "gid:4000\t"), _wanted(group="dba", gid="4000"))
    assert absent["refused"] == [] and absent["create"] == [{"what": "group", "name": "dba", "id": "4000"}]
    lines = cassandra_accounts_refusal(["n1", "n2"], dict(_nodes(other, "n1"), **_nodes(absent, "n2")))
    assert lines[-1].startswith('WAY OUT  set cassandra_group_gid to "4001" (the gid it has)'), lines
    assert cassandra_accounts_refusal(["n1", "n2"], _nodes(other, "n1", "n2"), unchanged=True)[-2] == (
        "Their Cassandra packages were not changed.")


def _agent(user="cassandra", group="cassandra"):
    wanted = _wanted(users=[["cassandra_axonops_cassandra_user", user, "axonops"]],
                     groups=[["cassandra_axonops_cassandra_group", group, "axonops"]])
    wanted["axonops"] = True
    return wanted


def test_axonops_on_its_memberships_and_its_own_user_and_group_are_read():
    assert cassandra_accounts_lookups(_agent(group="dba"))[-4:] == [
        "passwd:axonops", "group:axonops", "member:cassandra:axonops", "member:axonops:dba"]
    assert not [k for k in cassandra_accounts_lookups(_wanted()) if "axonops" in k]


CASS = ("passwd:cassandra\tcassandra:x:9:9::/:/x\tyes", "group:cassandra\tcassandra:x:9:\tyes")


def test_a_directory_group_axonops_is_not_in_is_refused():
    lines = _read(*CASS + ("group:dba\tdba:*:2000:\tno", "member:cassandra:axonops\tyes", "member:axonops:dba\tno"),
                  package=True)
    found = cassandra_accounts_found(lines, _agent(group="dba"))
    assert found["refused"] == [{"what": "group", "name": "dba", "var": "cassandra_axonops_cassandra_group",
                                 "kind": "directory", "user": "axonops", "group": "dba", "agent_group": True,
                                 "part": "axonops"}]
    assert found["members"] == ["cassandra:axonops"]
    nodes = ["n1", "n2", "n3"]
    assert cassandra_accounts_refusal(nodes, _nodes(found, *nodes)) == [
        "group dba (cassandra_axonops_cassandra_group) is not in /etc/group on n1..n3",
        "getent finds it in another source than /etc/group",
        "user axonops is not in group dba there",
        "the AxonOps role adds it with usermod: local users and groups only",
        "WAY OUT  copy group dba into /etc/group on n1..n3 (getent group dba >> /etc/group, then grpconv), or set"
        " cassandra_axonops_cassandra_group to a group of /etc/group, then run again."]
    # in it already (the role leaves it), or a group of /etc/group (usermod adds to it): nothing refused
    for member, etc in (("yes", "no"), ("no", "yes"), ("none", "yes")):
        lines = _read(*CASS + ("group:dba\tdba:*:2000:\t" + etc, "member:axonops:dba\t" + member), package=True)
        assert cassandra_accounts_found(lines, _agent(group="dba"))["refused"] == [], (member, etc)
    # AxonOps off: not read, not refused
    lines = _read("group:dba\tdba:*:2000:\tno", "passwd:cassandra\tcassandra:x:9:9::/:/x")
    assert cassandra_accounts_found(lines, _wanted(group="dba"))["refused"] == []


def test_a_directory_user_not_in_the_axonops_group_is_refused_its_way_out_as_the_group_is_there():
    def refusal(member):
        lines = _read("passwd:dbsvc\tdbsvc:*:2001:2000::/:/bin/sh\tno", "group:cassandra\tcassandra:x:9:\tyes",
                      "member:dbsvc:axonops\t" + member, "member:axonops:cassandra\tyes")
        found = cassandra_accounts_found(lines, _agent(user="dbsvc"))
        return cassandra_accounts_refusal(["n1", "n2"], _nodes(found, "n1", "n2"))
    assert refusal("none") == [
        "user dbsvc (cassandra_axonops_cassandra_user) is not in /etc/passwd on n1, n2",
        "getent finds it in another source than /etc/passwd",
        "user dbsvc is not in group axonops there",
        "the AxonOps role adds it with usermod: local users and groups only",
        "WAY OUT  create group axonops on n1, n2 with dbsvc in it (groupadd -r axonops, then gpasswd -a dbsvc axonops),"
        " or set cassandra_axonops_cassandra_user to a user of /etc/passwd, then run again."]
    assert refusal("no")[-1] == (
        "WAY OUT  add dbsvc to group axonops on n1, n2 (gpasswd -a dbsvc axonops), or set"
        " cassandra_axonops_cassandra_user to a user of /etc/passwd, then run again.")
    assert refusal("yes") == []


def test_the_agents_own_user_and_group_from_another_source_are_refused():
    # (usermod needs both ends local: the agent's user or group from a directory too)
    lines = _read(*CASS + ("passwd:axonops\taxonops:*:3000:3000::/:/x\tno", "group:axonops\taxonops:*:3000:\tno",
                           "member:cassandra:axonops\tno", "member:axonops:cassandra\tno"), package=True)
    found = cassandra_accounts_found(lines, _agent())
    assert [(r["what"], r["name"], r["var"]) for r in found["refused"]] == [
        ("group", "axonops", ""), ("user", "axonops", "")]
    lines = cassandra_accounts_refusal(["n1"], _nodes(found, "n1"))
    assert lines[0] == "group axonops (the AxonOps agent's) is not in /etc/group on n1"
    assert lines[4] == "user axonops (the AxonOps agent's) is not in /etc/passwd on n1"
    assert lines[-2:] == [
        "  copy group axonops into /etc/group on n1 (getent group axonops >> /etc/group, then grpconv)",
        "  copy user axonops into /etc/passwd on n1 (getent passwd axonops >> /etc/passwd, then pwconv)"]


def test_a_membership_usermod_cannot_make_is_refused_only_where_the_axonops_role_runs():
    # (rolling_restart, stop_rack, decommission_node...: they never touch memberships)
    lines = _read(*CASS + ("group:dba\tdba:*:2000:\tno", "member:axonops:dba\tno"), package=True)
    hostvars = _nodes(cassandra_accounts_found(lines, _agent(group="dba")), "n1")
    assert cassandra_accounts_refusal(["n1"], hostvars, writes={"core": "all"}) == []
    assert cassandra_accounts_refusal(["n1"], hostvars)[0].startswith("group dba ")
    assert cassandra_accounts_warnings(["n1"], hostvars) == []


def test_an_id_that_differs_is_refused_only_where_the_run_installs():
    def found(package):
        return cassandra_accounts_found(_read("group:dba\tdba:x:4001:", "passwd:cassandra\tcassandra:x:9:9::/:/x",
                                              package=package), _wanted(group="dba", gid="4000"))
    new, old = _nodes(found(False), "n1"), _nodes(found(True), "n2")
    both = dict(new, **old)
    # a playbook that installs (create_cluster, add_node...): refused on the node without the package
    assert cassandra_accounts_refusal(["n1", "n2"], both, installs=True)[0] == (
        "group dba (cassandra_group) has gid 4001 on n1")
    assert cassandra_accounts_warnings(["n1", "n2"], both, installs=True) == [
        "WARNING  group dba (cassandra_group) has gid 4001 on n2",
        "         cassandra_group_gid asks for 4000",
        "         an existing gid is never changed: each node keeps the one it has",
        '         set cassandra_group_gid to "4001" (the gid it has), or to "" (no gid',
        '           asked)']
    # the others (apply_config, drift...): a WARNING on every node, nothing refused
    assert cassandra_accounts_refusal(["n1", "n2"], both, installs=False) == []
    assert cassandra_accounts_warnings(["n1", "n2"], both)[0] == (
        "WARNING  group dba (cassandra_group) has gid 4001 on n1, n2")
    # another refusal (an id that is no number) stays one everywhere
    invalid = cassandra_accounts_found(_read("passwd:cassandra\tcassandra:x:9:9::/:/x", "group:dba\tdba:x:5:",
                                             package=True), _wanted(group="dba", gid="x1"))
    assert cassandra_accounts_refusal(["n1"], _nodes(invalid, "n1"), installs=False) != []
    assert cassandra_accounts_warnings(["n1"], _nodes(invalid, "n1")) == []


def test_a_user_or_group_absent_is_refused_where_the_run_writes_as_it():
    # (audit 2026-12-04: a file's owner or group that does not exist fails its write, --check too)
    def found(package, **kw):
        return cassandra_accounts_found(_read("group:dba\t", "passwd:cassandra\tcassandra:x:9:9::/:/x",
                                              package=package), _wanted(group="dba", **kw))
    both = dict(_nodes(found(False), "n1", "n2"), **_nodes(found(True), "n3"))
    nodes = ["n1", "n2", "n3"]
    # Cassandra's own (the config written as them): on every node, the package there or not
    lines = cassandra_accounts_refusal(nodes, both, installs=False, writes={"core": "all"})
    assert [x for x in lines if " is not on " in x] == ["group dba (cassandra_group) is not on n1, n2",
                                                         "group dba (cassandra_group) is not on n3"]
    assert cassandra_accounts_warnings(nodes, both, writes={"core": "all"}) == []
    # a run that writes nothing as them (rolling_restart...): one WARNING a fact, each its nodes, no id offered
    assert cassandra_accounts_refusal(nodes, both, writes={}) == []
    assert cassandra_accounts_warnings(nodes, both) == [
        "WARNING  group dba (cassandra_group) is not on n1, n2",
        "         nothing in this run creates it",
        "         the Cassandra package creates the group cassandra only",
        "         create group dba on n1, n2, or set cassandra_group to a group the",
        "           nodes have",
        "WARNING  group dba (cassandra_group) is not on n3",
        "         nothing in this run creates it",
        "         the Cassandra package is installed there",
        "         create group dba on n3, or set cassandra_group to a group the nodes",
        "           have"]
    # an agent's ("new": the nodes the run installs): refused there, a WARNING on the others; a part the run does
    # not touch: nothing said
    agents = [["cassandra_medusa_config_group", "backup", "medusa"]]
    def medusa(package):
        wanted = _wanted(groups=agents)
        wanted["medusa"] = True
        return cassandra_accounts_found(_read("group:backup\t", "passwd:cassandra\tcassandra:x:9:9::/:/x",
                                              "group:cassandra\tcassandra:x:9:", package=package), wanted)
    hostvars = dict(_nodes(medusa(False), "n1"), **_nodes(medusa(True), "n2"))
    writes = {"core": "all", "medusa": "new"}
    assert cassandra_accounts_refusal(["n1", "n2"], hostvars, writes=writes)[0] == (
        "group backup (cassandra_medusa_config_group) is not on n1")
    assert cassandra_accounts_warnings(["n1", "n2"], hostvars, writes=writes)[0] == (
        "WARNING  group backup (cassandra_medusa_config_group) is not on n2")
    assert cassandra_accounts_warnings(["n1", "n2"], hostvars, writes={"core": "all"}) == []
def test_the_warning_offers_the_id_there_only_when_every_node_has_it():
    def found(gid):
        return cassandra_accounts_found(_read("group:dba\tdba:x:%s:" % gid, "passwd:cassandra\tcassandra:x:9:9::/:/x",
                                              package=True), _wanted(group="dba", gid="4000"))
    lines = cassandra_accounts_warnings(["n1", "n2"], dict(_nodes(found(4001), "n1"), **_nodes(found(4002), "n2")))
    assert lines[3] == '         set cassandra_group_gid to "" (no gid asked)' and lines[7] == lines[3], lines
    assert len([x for x in lines if x.startswith("WARNING")]) == 2


def test_a_name_two_parts_use_is_refused_where_either_runs():
    # (audit: one group for the AxonOps agent and Medusa, the run touching Medusa only: refused, not skipped)
    wanted = _wanted(groups=[["cassandra_axonops_cassandra_group", "monitor", "axonops"],
                             ["cassandra_medusa_config_group", "monitor", "medusa"]])
    wanted.update({"axonops": True, "medusa": True})
    found = cassandra_accounts_found(_read(*CASS + ("group:monitor\t", "member:axonops:monitor\tnone",
                                                    "member:cassandra:axonops\tyes"), package=True), wanted)
    assert [(r["name"], r["part"]) for r in found["refused"]] == [("monitor", "axonops,medusa")]
    hostvars = _nodes(found, "n1")
    for writes in ({"core": "all", "medusa": "all"}, {"core": "all", "axonops": "all"}):
        assert cassandra_accounts_refusal(["n1"], hostvars, writes=writes)[0].startswith("group monitor "), writes
    assert cassandra_accounts_refusal(["n1"], hostvars, writes={"core": "all"}) == []
    assert cassandra_accounts_warnings(["n1"], hostvars, writes={"core": "all"}) == []

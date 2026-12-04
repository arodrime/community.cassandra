# Copyright: Contributors to the community.cassandra collection
# GNU General Public License v3.0+ (see COPYING or https://www.gnu.org/licenses/gpl-3.0.txt)
"""The users and groups Cassandra runs with (cassandra_user, cassandra_group and the ones the roles give files or
the AxonOps agent's user to), read on each node with getent (a directory's count, not only /etc's) before any change.

cassandra_accounts_lookups: what accounts_read.yml looks up on a node.
cassandra_accounts_found: what it found -> what is refused there, what cassandra_install creates.
cassandra_accounts_refusal: the refusals of the nodes, a fact a line, then the way out.
cassandra_accounts_warnings: a user or a group absent, an id asked that the nodes have otherwise, where the run does
not refuse it (only a playbook that installs refuses them, on the nodes it installs): its WARNING."""

from __future__ import absolute_import, division, print_function
__metaclass__ = type

import re

from ansible_collections.community.cassandra.plugins.plugin_utils import cassandra_output as out

# the user and the group the Cassandra packages create (deb postinst, rpm %pre), when absent, on install only
PACKAGE = "cassandra"
# for each kind: the getent database, the id's name, the variable that asks for one and the one that names it
_KINDS = {"user": ("passwd", "uid", "cassandra_user_uid", "cassandra_user"),
          "group": ("group", "gid", "cassandra_group_gid", "cassandra_group")}
# the AxonOps agent's user and group (its package creates them): the role adds it to
# cassandra_axonops_cassandra_group, and cassandra_axonops_cassandra_user to its group, with usermod
AGENT = "axonops"
_AGENT_SIDES = (("user", "cassandra_axonops_cassandra_user"), ("group", "cassandra_axonops_cassandra_group"))
_ID = re.compile(r"^[0-9]+$")
_ID_MAX = 2147483647  # (2^31 - 1: the largest id every tool takes)


def _names(wanted, kind):
    """wanted's [[variable, name(, the switch in wanted that has it read)], ...] of kind -> {name: the first variable
    naming it}, in their order."""
    names = {}
    for entry in wanted.get(kind + "s") or []:
        variable, name = entry[:2]
        if len(entry) > 2 and not _on(wanted.get(entry[2])):  # (its role off: not read)
            continue
        if name not in (None, "") and str(name) not in names:
            names[str(name)] = str(variable)
    return names


def _parts(wanted, kind, name):
    """The parts of the run that write as name (every variable naming it, its role on), e.g. "core,medusa"."""
    parts = set()
    for entry in wanted.get(kind + "s") or []:
        if str(entry[1]) == name and not (len(entry) > 2 and not _on(wanted.get(entry[2]))):
            parts.add(_part(entry[0]))
    return ",".join(sorted(parts))


def _part(variable):
    """The part of the run that writes as a name, by the variable that names it: the AxonOps agent's (axonops),
    Medusa's (medusa), else Cassandra's own config and service (core)."""
    for part in ("axonops", "medusa"):
        if str(variable).startswith("cassandra_%s_" % part):
            return part
    return "core"


def _on(value):
    return value is True or str(value).strip().lower() in ("true", "yes", "1")


def _asked(wanted, kind):
    """The id asked for kind ('' none) and the name it is for (the value of cassandra_user / cassandra_group)."""
    asked = wanted.get(_KINDS[kind][1])
    named = [n for n, v in _names(wanted, kind).items() if v == _KINDS[kind][3]]
    return ("" if asked is None else str(asked).strip()), (named[0] if named else "")


def _agent_pairs(wanted):
    """AxonOps on: the memberships its role makes with usermod -> [(the collection's side: user or group, its name,
    its variable, the user, the group)], e.g. ("group", "dba", "cassandra_axonops_cassandra_group", "axonops", "dba")."""
    if not _on(wanted.get("axonops")):
        return []
    pairs = []
    for kind, variable in _AGENT_SIDES:
        named = [e[1] for e in wanted.get(kind + "s") or [] if e[0] == variable and e[1] not in (None, "")]
        if named:
            name = str(named[0])
            pairs.append((kind, name, variable) + ((name, AGENT) if kind == "user" else (AGENT, name)))
    return pairs


def cassandra_accounts_lookups(wanted):
    """wanted: {'users': [[variable, name], ...], 'groups': [...], 'uid': cassandra_user_uid, 'gid':
    cassandra_group_gid} -> the getent keys accounts_read.yml reads, each name once, then the id asked (a number)
    to see whether another user or group has it, e.g. ["passwd:cassandra", "group:dba", "gid:4000"]; AxonOps on
    (wanted's axonops), the memberships its role makes: "member:<user>:<group>"."""
    keys = []
    for kind in ("user", "group"):
        keys += ["%s:%s" % (_KINDS[kind][0], name) for name in _names(wanted, kind)]
    for kind in ("user", "group"):
        asked = _asked(wanted, kind)[0]
        if _ID.match(asked):
            keys.append("%s:%s" % (_KINDS[kind][1], int(asked)))
    pairs = _agent_pairs(wanted)
    if pairs:  # (the agent's own user and group: usermod needs both ends local too)
        keys += [k for k in ("passwd:" + AGENT, "group:" + AGENT) if k not in keys]
    keys += ["member:%s:%s" % pair[3:] for pair in pairs]
    return keys


def _read(lines):
    """accounts_read.yml's output -> ({key: the getent entry's fields, [] none}, the Cassandra package installed, the
    keys found that /etc/passwd or /etc/group does not have (a directory's: LDAP, SSSD), {"<user>:<group>": yes, no
    or none (no such group)})."""
    found, package, remote, members = {}, False, set(), {}
    for line in lines or []:
        fields = str(line).split("\t")
        key, entry = fields[0], fields[1].strip() if len(fields) > 1 else ""
        if key == "package":
            package = entry == "yes"
        elif key.startswith("member:"):
            members[key[len("member:"):]] = entry  # (yes, no, none: no such group)
        elif key:
            found[key] = entry.split(":") if entry else []
            if entry and len(fields) > 2 and fields[2].strip() == "no":
                remote.add(key)
    return found, package, remote, members


def cassandra_accounts_found(lines, wanted):
    """accounts_read.yml's output (its lines: "<key>\\t<getent entry>", "package\\tyes|no"), wanted (as
    cassandra_accounts_lookups') -> {'refused': [the refusals, each a dict], 'create': [what cassandra_install creates
    before the packages, in order: {what: group, name, id} then {what: user, name, id, group}], 'ids': {kind: the id
    the user / group asked for has here, '' absent}, 'package': the Cassandra package installed, 'members': the
    AxonOps memberships there already ("<user>:<group>": its role leaves them)}.

    A name absent: created when its id is asked (cassandra_user_uid, cassandra_group_gid) and the package is not
    installed yet (they are created before it), or by the package (the user and the group cassandra, the package not
    installed yet), else refused; with the id asked, absent with that id another's, or present with another id:
    refused (an id is never changed: files are owned by it). The user created gets cassandra_group as its group (the
    group cassandra made first, as the package makes it, when that is it and it is absent).

    AxonOps on: a membership its role makes with usermod (axonops in cassandra_axonops_cassandra_group,
    cassandra_axonops_cassandra_user in the group axonops) not there, its user or group from a directory (not in
    /etc/passwd, /etc/group: usermod cannot change it): refused (else changed or failed at every run)."""
    found, package, remote, members = _read(lines)
    refused, create, made, ids = [], [], set(), {}
    for kind in ("group", "user"):  # (the group first: the user created is given it)
        db, id_name, id_var, var = _KINDS[kind]
        asked, name = _asked(wanted, kind)
        entry = found.get("%s:%s" % (db, name), [])
        ids[kind] = entry[2] if len(entry) > 2 else ""
        base = {"what": kind, "name": name, "var": var, "id_var": id_var, "want": asked}
        if asked == "" or not name:
            continue
        if not _ID.match(asked) or int(asked) > _ID_MAX:
            refused.append(dict(base, kind="invalid"))
            continue
        want = str(int(asked))
        if entry:
            if ids[kind] != want:
                refused.append(dict(base, kind="other", found=ids[kind], want=want))
            continue
        if package:  # (created before the packages only: a node that has them is refused it, as absent)
            continue
        holder = found.get("%s:%s" % (id_name, want), [])
        if holder:
            refused.append(dict(base, kind="taken", found=holder[0], want=want))
            continue
        if kind == "user":
            group = _asked(wanted, "group")[1] or name
            if ("group", group) not in made and not found.get("group:" + group) and group == PACKAGE:
                create.append({"what": "group", "name": group, "id": ""})  # (as the package makes it)
            create.append({"what": "user", "name": name, "id": want, "group": group})
        else:
            create.append({"what": "group", "name": name, "id": want})
        made.add((kind, name))
    for kind in ("group", "user"):
        db = _KINDS[kind][0]
        for name, var in _names(wanted, kind).items():
            if (found.get("%s:%s" % (db, name)) or (kind, name) in made
                    or (name == PACKAGE and not package)
                    or [r for r in refused if r["what"] == kind and r["name"] == name]):
                continue
            # (the id option: offered before the package; asked for it once the package is there: said unused)
            asked, mine = _asked(wanted, kind)
            id_var = _KINDS[kind][2] if name == mine and (not package or asked != "") else ""
            refused.append({"what": kind, "name": name, "var": var, "id_var": id_var, "kind": "absent",
                            "package": package, "part": _parts(wanted, kind, name)})
    for kind, name, var, user, group in _agent_pairs(wanted):
        member = members.get("%s:%s" % (user, group), "")
        if member == "yes":
            continue
        # each end usermod would change: the agent's own first (its copy comes before a gpasswd into it), then the
        # collection's (its variable)
        for end, end_name, end_var in (("group" if kind == "user" else "user", AGENT, ""), (kind, name, var)):
            key = "%s:%s" % (_KINDS[end][0], end_name)
            if key in remote and not [r for r in refused if r["kind"] == "directory" and r["name"] == end_name
                                      and r["what"] == end]:
                refused.append({"what": end, "name": end_name, "var": end_var, "kind": "directory",
                                "user": user, "group": group, "agent_group": member == "no", "part": "axonops"})
    return {"refused": refused, "create": create, "ids": ids, "package": package,
            "members": sorted(k for k, v in members.items() if v == "yes")}


def _said(r, nodes, ids):
    """A refusal, the nodes it is on, the ids its user or group has on every node -> (its lines, its way out)."""
    id_name = _KINDS[r["what"]][1]
    named = "%s %s (%s)" % (r["what"], r["name"], r["var"] or "the AxonOps agent's")
    if r["kind"] == "directory":
        return _said_directory(r, named, nodes)
    if r["kind"] == "invalid":
        return (['%s is "%s" on %s' % (r["id_var"], r["want"], nodes),
                 "a %s is a whole number from 0 to %d" % (id_name, _ID_MAX)],
                'set %s to a whole number, or to "" (no %s asked)' % (r["id_var"], id_name))
    if r["kind"] == "other":
        have = sorted(set(i for i in ids if i))
        keep = 'or to "" (no %s asked: each node keeps the one it has)' % id_name
        keep = ('set %s to "%s" (the %s it has), %s' % (r["id_var"], have[0], id_name, keep) if len(have) == 1
                else "set %s %s" % (r["id_var"], keep[3:]))
        return (["%s has %s %s on %s" % (named, id_name, r["found"], nodes),
                 "%s asks for %s" % (r["id_var"], r["want"]),
                 "an existing %s is never changed: files are owned by it" % id_name],
                keep)
    if r["kind"] == "taken":
        return (["%s is not on %s" % (named, nodes),
                 "%s %s (%s) is already used by %s %s there" % (id_name, r["want"], r["id_var"], r["what"], r["found"])],
                "set %s to a %s free on every node" % (r["id_var"], id_name))
    fix = "create %s %s on %s, or set %s to a %s the nodes have" % (r["what"], r["name"], nodes, r["var"], r["what"])
    if r.get("package"):  # (the package there: it creates nothing more; an id asked creates only before it)
        said = ["nothing in this run creates it", "the Cassandra package is installed there"]
        if r.get("id_var"):
            said.append("%s creates it only on a node without the package" % r["id_var"])
        return ["%s is not on %s" % (named, nodes)] + said, fix
    if r.get("id_var"):
        fix = "set %s (the collection then creates it with that %s), %s" % (r["id_var"], id_name, fix)
    return (["%s is not on %s" % (named, nodes),
             "nothing in this run creates it",
             "the Cassandra package creates the %s %s only" % (r["what"], PACKAGE)],
            fix)


def _said_directory(r, named, nodes):
    """An AxonOps membership the role cannot make there: one end not in /etc/passwd or /etc/group (getent finds it
    in another source) -> (its lines, its way out)."""
    user, group = r["user"], r["group"]
    etc = "/etc/passwd" if r["what"] == "user" else "/etc/group"
    lines = ["%s is not in %s on %s" % (named, etc, nodes),
             "getent finds it in another source than %s" % etc,
             "user %s is not in group %s there" % (user, group),
             "the AxonOps role adds it with usermod: local users and groups only"]
    other = ", or set %s to a %s of %s" % (r["var"], r["what"], etc) if r["var"] else ""
    # (groupadd and useradd refuse a name getent finds: its entry copied as it is, its id kept)
    if r["what"] == "group":
        return lines, ("copy group %s into /etc/group on %s (getent group %s >> /etc/group, then grpconv)%s"
                       % (r["name"], nodes, r["name"], other))
    if r["name"] != AGENT:  # (a local group axonops takes a user of another source: gpasswd writes /etc/group)
        if r.get("agent_group"):
            fix = "add %s to group %s on %s (gpasswd -a %s %s)" % (user, group, nodes, user, group)
        else:  # (axon-agent's package creates the group axonops only when getent does not find it)
            fix = ("create group %s on %s with %s in it (groupadd -r %s, then gpasswd -a %s %s)"
                   % (group, nodes, user, group, user, group))
        return lines, fix + other
    return lines, ("copy user %s into /etc/passwd on %s (getent passwd %s >> /etc/passwd, then pwconv)"
                   % (r["name"], nodes, r["name"]))


# what a run writes as the names of each part ("all": on every node, "new": on the nodes without the Cassandra
# package yet, the ones it installs; a part left out: nothing), as cassandra_accounts_refusal's writes
WRITES_ALL = {"core": "all", "axonops": "all", "medusa": "all"}


def _refused_here(r, accounts, installs, writes):
    """Whether refusal r is refused on its node:
    - a user or a group absent, an AxonOps membership usermod cannot make: where the run writes as the names of its
      part (writes; a file's owner or group that does not exist fails the write, --check too);
    - an id asked that the node has otherwise: only by a playbook that installs (installs), on a node without the
      Cassandra package yet (the user and the group are created then);
    - every other refusal always.
    The others: a WARNING (cassandra_accounts_warnings)."""
    if r["kind"] in ("absent", "directory"):
        scopes = [(writes or {}).get(part) for part in r.get("part", "core").split(",")]
        return "all" in scopes or (any(scopes) and not accounts.get("package"))
    if r["kind"] == "other":
        return bool(installs) and not accounts.get("package")
    return True


def _refusals(nodes, hostvars, kept):
    """The nodes' refusals (kept(refusal, its _cassandra_accounts) True), the same one once -> ([(key, refusal)] in
    their order, {key: its nodes}, {kind: the ids it has on each node})."""
    found, order, ids = {}, [], {}
    for node in nodes or []:
        accounts = (hostvars.get(node) or {}).get("_cassandra_accounts") or {}
        for kind, value in (accounts.get("ids") or {}).items():
            ids.setdefault(kind, []).append(value)
        for r in accounts.get("refused") or []:
            if not kept(r, accounts):
                continue
            key = tuple(sorted((k, str(v)) for k, v in r.items()))
            if key not in found:
                order.append((key, r))
            found.setdefault(key, []).append(str(node))
    return order, found, ids


IND = " " * len("WARNING  ")  # (a WARNING's lines under its first one's text, as the preflight's other notes)


def cassandra_accounts_warnings(nodes, hostvars, installs=False, writes=None):
    """The nodes, their hostvars (as cassandra_accounts_refusal's) -> the WARNING of what the run does not refuse
    (installs, writes: as cassandra_accounts_refusal's): an id asked that nodes have otherwise; a user or a group
    absent that the run uses (Cassandra's own, the service runs as them; the AxonOps agent's and Medusa's where the
    run writes as them: on the nodes it does not install); a fact a line, the nodes of the same one together; none:
    []. e.g.
    ["WARNING  group dba (cassandra_group) has gid 4001 on node1..node3",
     "         cassandra_group_gid asks for 4000",
     "         an existing gid is never changed: each node keeps the one it has",
     '         set cassandra_group_gid to "4001" (the gid it has), or to "" (no gid',
     '           asked)'] (fitted to 79 columns)"""
    def warned(r, accounts):
        parts = r.get("part", "core").split(",")
        if r["kind"] == "absent" and "core" not in parts and not [p for p in parts if (writes or {}).get(p)]:
            return False  # (parts the run does not touch)
        return r["kind"] in ("other", "absent") and not _refused_here(r, accounts, installs, writes)
    order, found, ids = _refusals(nodes, hostvars, warned)
    lines = []
    for key, r in order:
        nodes_said = out.nodes(found[key])
        if r["kind"] == "absent":  # (the refusal's facts; its way out a line of its own)
            # (no id offered: a run that installs nothing there creates nothing with it)
            said, fix = _said(dict(r, id_var="") if not r.get("package") else r, nodes_said, [])
            lines += ["WARNING  " + said[0]] + [IND + x for x in said[1:]] + [IND + fix]
            continue
        id_name = _KINDS[r["what"]][1]
        have = sorted(set(i for i in ids.get(r["what"], []) if i))
        fix = ('set %s to "%s" (the %s it has), or to "" (no %s asked)' % (r["id_var"], have[0], id_name, id_name)
               if len(have) == 1 else 'set %s to "" (no %s asked)' % (r["id_var"], id_name))
        lines += ["WARNING  %s %s (%s) has %s %s on %s" % (r["what"], r["name"], r["var"], id_name, r["found"],
                                                           nodes_said),
                  IND + "%s asks for %s" % (r["id_var"], r["want"]),
                  IND + "an existing %s is never changed: each node keeps the one it has" % id_name,
                  IND + fix]
    return out.fit(lines, 79)


def cassandra_accounts_refusal(nodes, hostvars, unchanged=False, installs=True, writes=None):
    """The nodes, their hostvars (_cassandra_accounts: cassandra_accounts_found's) -> the lines of their refusals, a
    fact each, the nodes of the same one together; then (unchanged) that their packages were not changed; the WAY OUT
    last (several: one a line). None refused: []. What is refused where: _refused_here (writes: {part: "all" or
    "new"}, default WRITES_ALL; installs: a playbook that installs); the others say it with
    cassandra_accounts_warnings. e.g.
    ["group dba (cassandra_group) is not on node1..node3",
     "nothing in this run creates it", "the Cassandra package creates the group cassandra only",
     "WAY OUT  set cassandra_group_gid (the collection then creates it with that gid), create group dba on node1..node3,"
     " or set cassandra_group to a group the nodes have, then run again."]"""
    order, found, ids = _refusals(nodes, hostvars, lambda r, a: _refused_here(r, a, installs, WRITES_ALL if writes is None else writes))
    if not order:
        return []
    lines, fixes = [], []
    for key, r in order:
        said, fix = _said(r, out.nodes(found[key]), ids.get(r["what"], []))
        lines += said
        if fix not in fixes:
            fixes.append(fix)
    if unchanged:
        lines.append("%s Cassandra packages were not changed." % ("Its" if len(nodes or []) == 1 else "Their"))
    if len(fixes) == 1:
        return lines + ["WAY OUT  %s, then run again." % fixes[0]]
    return lines + ["WAY OUT  each of these, then run again:"] + ["  " + fix for fix in fixes]


class FilterModule(object):
    def filters(self):
        return {"cassandra_accounts_lookups": cassandra_accounts_lookups,
                "cassandra_accounts_found": cassandra_accounts_found,
                "cassandra_accounts_refusal": cassandra_accounts_refusal,
                "cassandra_accounts_warnings": cassandra_accounts_warnings}

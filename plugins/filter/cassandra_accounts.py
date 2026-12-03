# Copyright: Contributors to the community.cassandra collection
# GNU General Public License v3.0+ (see COPYING or https://www.gnu.org/licenses/gpl-3.0.txt)
"""The users and groups Cassandra runs with (cassandra_user, cassandra_group and the ones the roles give files or
the AxonOps agent's user to), read on each node with getent (a directory's count, not only /etc's) before any change.

cassandra_accounts_lookups: what accounts_read.yml looks up on a node.
cassandra_accounts_found: what it found -> what is refused there, what cassandra_install creates.
cassandra_accounts_refusal: the refusals of the nodes, a fact a line, then the way out."""

from __future__ import absolute_import, division, print_function
__metaclass__ = type

import re

from ansible_collections.community.cassandra.plugins.plugin_utils import cassandra_output as out

# the user and the group the Cassandra packages create (deb postinst, rpm %pre), when absent, on install only
PACKAGE = "cassandra"
# for each kind: the getent database, the id's name, the variable that asks for one and the one that names it
_KINDS = {"user": ("passwd", "uid", "cassandra_user_uid", "cassandra_user"),
          "group": ("group", "gid", "cassandra_group_gid", "cassandra_group")}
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


def _on(value):
    return value is True or str(value).strip().lower() in ("true", "yes", "1")


def _asked(wanted, kind):
    """The id asked for kind ('' none) and the name it is for (the value of cassandra_user / cassandra_group)."""
    asked = wanted.get(_KINDS[kind][1])
    named = [n for n, v in _names(wanted, kind).items() if v == _KINDS[kind][3]]
    return ("" if asked is None else str(asked).strip()), (named[0] if named else "")


def cassandra_accounts_lookups(wanted):
    """wanted: {'users': [[variable, name], ...], 'groups': [...], 'uid': cassandra_user_uid, 'gid':
    cassandra_group_gid} -> the getent keys accounts_read.yml reads, each name once, then the id asked (a number)
    to see whether another user or group has it, e.g. ["passwd:cassandra", "group:dba", "gid:4000"]."""
    keys = []
    for kind in ("user", "group"):
        keys += ["%s:%s" % (_KINDS[kind][0], name) for name in _names(wanted, kind)]
    for kind in ("user", "group"):
        asked = _asked(wanted, kind)[0]
        if _ID.match(asked):
            keys.append("%s:%s" % (_KINDS[kind][1], int(asked)))
    return keys


def _read(lines):
    """accounts_read.yml's output -> ({key: the getent entry's fields, [] none}, the Cassandra package installed)."""
    found, package = {}, False
    for line in lines or []:
        key, _, entry = str(line).partition("\t")
        if key == "package":
            package = entry.strip() == "yes"
        elif key:
            found[key] = entry.strip().split(":") if entry.strip() else []
    return found, package


def cassandra_accounts_found(lines, wanted):
    """accounts_read.yml's output (its lines: "<key>\\t<getent entry>", "package\\tyes|no"), wanted (as
    cassandra_accounts_lookups') -> {'refused': [the refusals, each a dict], 'create': [what cassandra_install creates
    before the packages, in order: {what: group, name, id} then {what: user, name, id, group}], 'ids': {kind: the id
    the user / group asked for has here, '' absent}, 'package': the Cassandra package installed}.

    A name absent: created when its id is asked (cassandra_user_uid, cassandra_group_gid) and the package is not
    installed yet (they are created before it), or by the package (the user and the group cassandra, the package not
    installed yet), else refused; with the id asked, absent with that id another's, or present with another id:
    refused (an id is never changed: files are owned by it). The user created gets cassandra_group as its group (the
    group cassandra made first, as the package makes it, when that is it and it is absent)."""
    found, package = _read(lines)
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
                            "package": package})
    return {"refused": refused, "create": create, "ids": ids, "package": package}


def _said(r, nodes, ids):
    """A refusal, the nodes it is on, the ids its user or group has on every node -> (its lines, its way out)."""
    id_name = _KINDS[r["what"]][1]
    named = "%s %s (%s)" % (r["what"], r["name"], r["var"])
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


def cassandra_accounts_refusal(nodes, hostvars, unchanged=False):
    """The nodes, their hostvars (_cassandra_accounts: cassandra_accounts_found's) -> the lines of their refusals, a
    fact each, the nodes of the same one together; then (unchanged) that their packages were not changed; the WAY OUT
    last (several: one a line). None refused: []. e.g.
    ["group dba (cassandra_group) is not on node1..node3",
     "nothing in this run creates it", "the Cassandra package creates the group cassandra only",
     "WAY OUT  set cassandra_group_gid (the collection then creates it with that gid), create group dba on node1..node3,"
     " or set cassandra_group to a group the nodes have, then run again."]"""
    found, order, ids = {}, [], {}
    for node in nodes or []:
        accounts = (hostvars.get(node) or {}).get("_cassandra_accounts") or {}
        for kind, value in (accounts.get("ids") or {}).items():
            ids.setdefault(kind, []).append(value)
        for r in accounts.get("refused") or []:
            key = tuple(sorted((k, str(v)) for k, v in r.items()))
            if key not in found:
                order.append((key, r))
            found.setdefault(key, []).append(str(node))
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
                "cassandra_accounts_refusal": cassandra_accounts_refusal}

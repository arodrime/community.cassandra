# Copyright: Contributors to the community.cassandra collection
# GNU General Public License v3.0+ (see COPYING or https://www.gnu.org/licenses/gpl-3.0.txt)
"""The dirs logback.xml has Cassandra write its log files in, checked on each node as the account Cassandra runs as
(cassandra_config's plan). logback creates a missing one, and its missing parents, as that account; when it cannot,
or cannot write in one that is there, it says so at most in Cassandra's output: the events of that file are lost.

cassandra_log_dirs: the role's variables -> [[variable, path]] of the dirs to check.
cassandra_log_dirs_to_read: those, the dirs the role creates in this run -> the paths to read on the node.
cassandra_log_dirs_unwritable: those, the node's answers -> the dirs that account cannot write in.
cassandra_log_dirs_refused: those, the node, the account -> the lines of the role's stop, the way out last.
cassandra_log_dirs_stop: the nodes, their hostvars -> the lines of apply_config's stop, once for the cluster: the
    nodes whose logback.xml the run changes, grouped by what they have.
cassandra_log_dirs_noted: the nodes, their hostvars -> their dirs, the ones refused and warned apart (drift's).
cassandra_log_dirs_warning: those dirs on a node whose logback.xml the run leaves as it is -> the lines of a WARNING
    (refused only in a run that changes logback.xml).
"""

from __future__ import absolute_import, division, print_function
__metaclass__ = type

import posixpath
import re
import shlex

from ansible.module_utils.parsing.convert_bool import boolean

from ansible_collections.community.cassandra.plugins.filter.cassandra_permissions import SYSTEM_DIRS
from ansible_collections.community.cassandra.plugins.plugin_utils import cassandra_output as out

# the file of each variable's dir
FILES = {"cassandra_log_audit_dir": "audit.log", "cassandra_log_system_dir": "system.log",
         "cassandra_log_debug_dir": "debug.log"}
LOG_DIR = "${cassandra.logdir}"
COMMAND_WIDTH = 72  # a command of the way out, on one line at most (under its 7 columns of indent)
WARNING_WIDTH = 70  # a WARNING's next lines at most (under its 9 columns of "WARNING  ")
# an absolute path, no shell or logback expansion left in it (role's _cassandra_config_plain_path)
PLAIN = re.compile(r"/[^$`]*$")


def cassandra_log_dirs(audit, system, debug, log_dir="", not_written=None):
    """The values of cassandra_log_audit_dir ('': the audit file off), cassandra_log_system_dir and
    cassandra_log_debug_dir; log_dir: the dir ${cassandra.logdir} is ('': not known); not_written: the config files
    the role does not write (kept, or your own template) -> [[variable, path]]: the absolute paths, ${cassandra.logdir}
    replaced when known (not when cassandra-env.sh, which sets it, is not the role's), normalized ("/srv/audit/" ->
    "/srv/audit"). [] when logback.xml is not the role's. A value left with a ${...} is not checked (another
    property, or a log dir not known), nor a relative one."""
    not_written = list(not_written or [])
    if "logback.xml" in not_written:
        return []
    if "cassandra-env.sh" in not_written:
        log_dir = ""
    out = []
    for variable, value in (("cassandra_log_audit_dir", audit), ("cassandra_log_system_dir", system),
                            ("cassandra_log_debug_dir", debug)):
        text = str(value or "")
        if LOG_DIR in text and PLAIN.match(str(log_dir or "")):
            text = text.replace(LOG_DIR, str(log_dir))
        if PLAIN.match(text):
            out.append([variable, posixpath.normpath(text)])
    return out


def _under(path, made):
    return any(path == m or path.startswith(m.rstrip("/") + "/") for m in (posixpath.normpath(d) for d in made))


def cassandra_log_dirs_to_read(dirs, made=None):
    """dirs: cassandra_log_dirs'; made: the dirs the role creates in this run (missing: made as the account Cassandra
    runs as) -> the paths to read on the node, each once; none in or under a dir made."""
    out = []
    for dummy, path in dirs or []:
        if path not in out and not _under(path, made or []):
            out.append(path)
    return out


def cassandra_log_dirs_unwritable(dirs, made, answers, user="cassandra", group="cassandra"):
    """dirs, made: as cassandra_log_dirs_to_read; answers: the node's, one for each of its paths ({tried: the path or,
    missing, its nearest parent there; exists; rc: 0 when the account can write in it, None: not tried}) ->
    [{variable, path, tried, exists, dir, user, group}] of the ones the account (user, its group) cannot write in,
    or create."""
    paths = cassandra_log_dirs_to_read(dirs, made)
    out = []
    for variable, path in dirs or []:
        if path in paths and paths.index(path) < len(answers or []):
            answer = answers[paths.index(path)]
            if answer.get("rc") not in (0, None):
                out.append({"variable": variable, "path": path, "tried": answer.get("tried", path),
                            "exists": bool(answer.get("exists")), "dir": bool(answer.get("dir", True)),
                            "user": str(user), "group": str(group)})
    return out


def _unique(items):
    out = []
    for item in items:
        if item not in out:
            out.append(item)
    return out


def log_dir_facts(found, user, where=""):
    """The dirs the account cannot write in -> [line]: a fact each (the variable and its path, what the account
    cannot do there); where: the nodes, said after the first fact of each ("" : the stop's head names the node)."""
    lines = []
    at = " on %s" % where if where else ""
    for entry in found or []:
        if not entry.get("dir", True):
            lines.append("%s: %s is not a dir%s" % (entry["variable"], entry["tried"], at))
        elif entry["exists"]:
            lines.append("%s: %s cannot write in %s%s" % (entry["variable"], user, entry["path"], at))
        else:
            lines += ["%s: %s is missing%s" % (entry["variable"], entry["path"], at),
                      "%s cannot create it: it cannot write in %s" % (user, entry["tried"])]
    return lines


def _files(found):
    return _unique(FILES.get(entry["variable"], entry["variable"]) for entry in found or [])


def log_dir_what(entry, user):
    """A dir the account cannot write in, in a line: "cassandra_log_audit_dir /srv/audit: missing, cassandra cannot
    create it in /srv"."""
    if not entry.get("dir", True):
        return "%s %s: %s" % (entry["variable"], entry["path"], "not a dir" if entry["tried"] == entry["path"]
                              else "%s is not a dir" % entry["tried"])
    return "%s %s: %s" % (entry["variable"], entry["path"], "%s cannot write in it" % user if entry["exists"]
                          else "missing, %s cannot create it in %s" % (user, entry["tried"]))


def log_dir_lost(found, now=False):
    """What it does to the log files of those dirs, in a line: "Cassandra would not write audit.log there: its events
    would be lost"; now: with the logback.xml the node has ("Cassandra cannot create or roll audit.log there: its
    events can be lost": an open file is still written, what the check cannot see)."""
    files = _files(found)
    named = " and ".join([", ".join(files[:-1]), files[-1]] if len(files) > 1 else files)
    if now:
        return "Cassandra cannot create or roll %s there: %s events can be lost" % (
            named, "its" if len(files) == 1 else "their")
    return "Cassandra would not write %s there: %s events would be lost" % (
        named, "its" if len(files) == 1 else "their")


def _command(words, paths, width=None):
    """A command, its paths last, on one line when it fits the stop's width, else a path a line, each line but the
    last ending with " \\" (it pastes as one command)."""
    line = " ".join(words + paths)
    if len(line) <= (width or COMMAND_WIDTH):
        return [line]
    return [" ".join(words) + " \\"] + ["  %s \\" % p for p in paths[:-1]] + ["  " + paths[-1]]


def _to_make(entry):
    """A dir to make the account's by a command: not a path that is no dir, nor a dir of the system (/var/log...:
    never given to Cassandra, as cassandra_config's own changes of owner)."""
    return entry.get("dir", True) and posixpath.normpath(entry["path"]) not in SYSTEM_DIRS


def log_dir_commands(found, user, group, width=None):
    """The commands that make them dirs of the account (none for a path that is no dir, nor a dir of the system):
    install -d for the missing ones (their parents too, 0755 whatever root's umask), chown and chmod for the ones
    there; each word quoted as the shell needs it; width: a command's line at most, else COMMAND_WIDTH (the
    stop's)."""
    dirs = [entry for entry in found or [] if _to_make(entry)]
    missing = [shlex.quote(p) for p in _unique(entry["path"] for entry in dirs if not entry["exists"])]
    there = [shlex.quote(p) for p in _unique(entry["path"] for entry in dirs if entry["exists"])]
    user, group = shlex.quote(str(user)), shlex.quote(str(group))
    install = ["(umask", "022", "&&", "install", "-d", "-o", user, "-g", group, "-m", "0750"]
    return ((_command(install, missing[:-1] + [missing[-1] + ")"], width) if missing else [])
            + (_command(["chown", "%s:%s" % (user, group)], there, width) + _command(["chmod", "u+rwx"], there, width)
               if there else []))


def log_dir_restart(found, warned=False):
    """The way out's last line: a running Cassandra whose logback.xml is not rewritten (logback rereads a changed one,
    its scan) opens the files again only when it starts; warned: its logback.xml left as it is (said already)."""
    return "A running Cassandra %swrites %s there only after its next restart." % (
        "" if warned else "whose logback.xml stays as it is ", " and ".join(_files(found)))


def _refusal(groups, warned=False, width=COMMAND_WIDTH):
    """groups: [(found, nodes, where, user, group)]: the dirs a set of nodes has (nodes: said in the way out; where:
    after each fact, "" when the stop's head names the node) -> the stop's lines: the facts, what is lost, the way
    out (make each a dir of its account, a path that is no dir set to another; or set the variables), the restart.
    warned: a WARNING's lines instead (logback.xml left as it is: its events lost now, nothing to run again);
    width: a command's line at most."""
    found = [entry for group in groups for entry in group[0]]
    variables = _unique(entry["variable"] for entry in found)
    users = _unique(group[3] for group in groups)
    account = users[0] if len(users) == 1 else "its account"
    then = "" if warned else ", then run again"
    facts = [line for f, dummy, where, user, dummy2 in groups for line in log_dir_facts(f, user, where)]
    facts += [log_dir_lost(found, now=warned) + "."]
    if warned:
        facts.append("Not refused: this run leaves logback.xml as it is.")
    set_them = "set %s to %s %s can write in%s." % (
        " and ".join(variables), "a dir" if len(variables) == 1 else "dirs", account, then)
    width = width if len(groups) == 1 else width - 2  # (several: under their nodes, 2 more)
    made = [(nodes, log_dir_commands(f, user, group, width)) for f, nodes, dummy, user, group in groups]
    made = [(nodes, commands) for nodes, commands in made if commands]
    if not made:
        return facts + ["WAY OUT  " + set_them[0].upper() + set_them[1:], log_dir_restart(found, warned)]
    no_dirs = _unique(entry["variable"] for entry in found if not _to_make(entry))
    one = len(_unique(entry["path"] for entry in found if _to_make(entry))) == 1
    if len(made) == 1:
        steps = ["  1. Make %s a dir of %s on %s%s:" % ("it" if one else "each", account, made[0][0], then)]
        steps += ["     " + command for command in made[0][1]]
    else:
        steps = ["  1. Make each a dir of %s on its nodes%s:" % (account, then)]
        for nodes, commands in made:
            steps += ["     on %s:" % nodes] + ["       " + command for command in commands]
    if no_dirs:
        steps.append("     and set %s to %s %s can write in" % (
            " and ".join(no_dirs), "a dir" if len(no_dirs) == 1 else "dirs", account))
    return facts + ["WAY OUT  Choose one:"] + steps + ["  2. Or " + set_them, log_dir_restart(found, warned)]


def cassandra_log_dirs_refused(found, node, user, group):
    """The dirs the account cannot write in (cassandra_log_dirs_unwritable's), the node, the account and its group ->
    the lines of the role's stop (cassandra_refused, its head naming the node), one fact each, then the way out.
    [] when there are none."""
    return _refusal([(found, node, "", user, group)]) if found else []


def changes_logback(variables):
    """A node's variables -> whether the run changes its logback.xml (cassandra_config's plan:
    _cassandra_config_changes), or the node is blank (its first start reads it: _cassandra_config_initialized false):
    only then are its log dirs refused, else warned."""
    variables = variables or {}
    return ("logback.xml" in (variables.get("_cassandra_config_changes") or [])
            or not boolean(variables.get("_cassandra_config_initialized", True), strict=False))


def cassandra_log_dirs_warning(found, where="these nodes", node=""):
    """The dirs the account cannot write in (cassandra_log_dirs_unwritable's) on a node whose logback.xml the run
    leaves as it is -> the lines of a WARNING (not refused: logback.xml is not changed), the first one marked, the
    others indented 2 and within WARNING_WIDTH (a plan's warning puts them under its text, 9 columns: 79 there);
    where: the nodes the way out names; node: named at the head. [] when there are none."""
    if not found:
        return []
    user, group = str(found[0].get("user", "cassandra")), str(found[0].get("group", "cassandra"))
    head = "%s of logback.xml Cassandra cannot write in" % ("a dir" if len(found) == 1 else "dirs")
    said = _refusal([(found, where, "", user, group)], warned=True, width=WARNING_WIDTH - 7)
    first = "WARNING  " + ("%s: " % node if node else "") + head
    return [first] + out.fit(["  " + line for line in said], WARNING_WIDTH)


def cassandra_log_dirs_noted(nodes, hostvars):
    """The nodes, their hostvars after apply_config's compare -> {all, refused: the nodes whose logback.xml it changes
    (refused), warned: the others}, each {node: its log dirs the account cannot write in} (drift's)."""
    found = {"all": {}, "refused": {}, "warned": {}}
    for node in nodes or []:
        mine = hostvars.get(node) or {}
        dirs = mine.get("_cassandra_config_log_dirs_unwritable") or []
        if dirs:
            found["all"][node] = dirs
            found["refused" if changes_logback(mine) else "warned"][node] = dirs
    return found


def _grouped(nodes, hostvars, refused):
    """The nodes, their hostvars -> [(found, "node1..node3")]: the nodes refused (their run changes logback.xml) or
    the others, those with the same dirs, and account, together, in the nodes' order."""
    groups, order = {}, []
    for node in nodes or []:
        found = (hostvars.get(node) or {}).get("_cassandra_config_log_dirs_unwritable") or []
        if found and changes_logback(hostvars.get(node)) == refused:
            key = repr([sorted(entry.items()) for entry in found])
            if key not in groups:
                order.append(key)
                groups[key] = (found, [])
            groups[key][1].append(str(node))
    return [(groups[key][0], out.nodes(groups[key][1])) for key in order]


def cassandra_log_dirs_stop(nodes, hostvars):
    """The nodes, their hostvars (_cassandra_config_log_dirs_unwritable, noted by cassandra_config's plan) -> the
    lines of the run's stop, once for the cluster (apply_config, upgrade, update_java): the nodes whose logback.xml
    the run changes (the others: cassandra_log_dirs_warnings) that have the same dirs, and account, grouped
    (node1..node3), each fact said with its nodes, one way out. [] when there are none."""
    said = [(found, members, members, found[0].get("user", "cassandra"), found[0].get("group", "cassandra"))
            for found, members in _grouped(nodes, hostvars, True)]
    return _refusal(said) if said else []


def cassandra_log_dirs_warnings(nodes, hostvars):
    """The nodes, their hostvars -> the lines of the WARNINGs of the nodes whose logback.xml the run leaves as it is
    (cassandra_log_dirs_warning's), those with the same dirs together, a blank line between two (upgrade,
    update_java: once for the cluster, before any node is stopped). [] when there are none."""
    lines = []
    for found, members in _grouped(nodes, hostvars, False):
        lines += ([""] if lines else []) + cassandra_log_dirs_warning(found, where=members, node=members)
    return lines


class FilterModule(object):
    def filters(self):
        return {
            "cassandra_log_dirs": cassandra_log_dirs,
            "cassandra_log_dirs_noted": cassandra_log_dirs_noted,
            "cassandra_log_dirs_refused": cassandra_log_dirs_refused,
            "cassandra_log_dirs_stop": cassandra_log_dirs_stop,
            "cassandra_log_dirs_to_read": cassandra_log_dirs_to_read,
            "cassandra_log_dirs_unwritable": cassandra_log_dirs_unwritable,
            "cassandra_log_dirs_warning": cassandra_log_dirs_warning,
            "cassandra_log_dirs_warnings": cassandra_log_dirs_warnings,
        }

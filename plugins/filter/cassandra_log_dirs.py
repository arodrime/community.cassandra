# Copyright: Contributors to the community.cassandra collection
# GNU General Public License v3.0+ (see COPYING or https://www.gnu.org/licenses/gpl-3.0.txt)
"""The dirs logback.xml has Cassandra write its log files in, checked on each node as the account Cassandra runs as
(cassandra_config's plan). logback creates a missing one, and its missing parents, as that account; when it cannot,
or cannot write in one that is there, it says so at most in Cassandra's output: the events of that file are lost.

cassandra_log_dirs: the role's variables -> [[variable, path]] of the dirs to check.
cassandra_log_dirs_to_read: those, the dirs the role creates in this run -> the paths to read on the node.
cassandra_log_dirs_unwritable: those, the node's answers -> the dirs that account cannot write in.
cassandra_log_dirs_refused: those, the node, the account -> the lines that say it, the way out last.
"""

from __future__ import absolute_import, division, print_function
__metaclass__ = type

import posixpath
import re
import shlex

# the file of each variable's dir
FILES = {"cassandra_log_audit_dir": "audit.log", "cassandra_log_system_dir": "system.log",
         "cassandra_log_debug_dir": "debug.log"}
LOG_DIR = "${cassandra.logdir}"
COMMAND_WIDTH = 72  # a command of the way out, on one line at most (under its 7 columns of indent)
# an absolute path, no shell or logback expansion left in it (role's _cassandra_config_plain_path)
PLAIN = re.compile(r"/[^$`]*$")


def cassandra_log_dirs(audit, system, debug, log_dir="", not_written=None):
    """The values of cassandra_log_audit_dir ('': the audit file off), cassandra_log_system_dir and
    cassandra_log_debug_dir; log_dir: the dir ${cassandra.logdir} is ('': not known); not_written: the config files
    the role does not write (kept, or your own template) -> [[variable, path]]: the absolute paths, ${cassandra.logdir}
    replaced when known (not when cassandra-env.sh, which sets it, is not the role's), normalized ("/srv/audit/" ->
    "/srv/audit"). None when logback.xml is not the role's. A value left with a ${...} is not checked (another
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


def cassandra_log_dirs_unwritable(dirs, made, answers):
    """dirs, made: as cassandra_log_dirs_to_read; answers: the node's, one for each of its paths ({tried: the path or,
    missing, its nearest parent there; exists; rc: 0 when the account can write in it, None: not tried}) ->
    [{variable, path, tried, exists, dir}] of the ones the account cannot write in, or create."""
    paths = cassandra_log_dirs_to_read(dirs, made)
    out = []
    for variable, path in dirs or []:
        if path in paths and paths.index(path) < len(answers or []):
            answer = answers[paths.index(path)]
            if answer.get("rc") not in (0, None):
                out.append({"variable": variable, "path": path, "tried": answer.get("tried", path),
                            "exists": bool(answer.get("exists")), "dir": bool(answer.get("dir", True))})
    return out


def _unique(items):
    out = []
    for item in items:
        if item not in out:
            out.append(item)
    return out


def log_dir_facts(found, user):
    """The dirs the account cannot write in -> [line]: a fact each (the variable and its path, what the account
    cannot do there)."""
    lines = []
    for entry in found or []:
        if not entry.get("dir", True):
            lines.append("%s: %s is not a dir" % (entry["variable"], entry["tried"]))
        elif entry["exists"]:
            lines.append("%s: %s cannot write in %s" % (entry["variable"], user, entry["path"]))
        else:
            lines += ["%s: %s is missing" % (entry["variable"], entry["path"]),
                      "%s cannot create it: it cannot write in %s" % (user, entry["tried"])]
    return lines


def _files(found):
    return _unique(FILES.get(entry["variable"], entry["variable"]) for entry in found or [])


def log_dir_what(entry, user):
    """A dir the account cannot write in, in a line: "cassandra_log_audit_dir /srv/audit: missing, cassandra cannot
    create it in /srv"."""
    if not entry.get("dir", True):
        return "%s %s: %s is not a dir" % (entry["variable"], entry["path"], entry["tried"])
    return "%s %s: %s" % (entry["variable"], entry["path"], "%s cannot write in it" % user if entry["exists"]
                          else "missing, %s cannot create it in %s" % (user, entry["tried"]))


def log_dir_lost(found):
    """What it does to the log files of those dirs, in a line: "Cassandra would not write audit.log there: its events
    would be lost"."""
    files = _files(found)
    named = " and ".join([", ".join(files[:-1]), files[-1]] if len(files) > 1 else files)
    return "Cassandra would not write %s there: %s events would be lost" % (named, "its" if len(files) == 1 else "their")


def _command(words, paths, width=None):
    """A command, its paths last, on one line when it fits the stop's width, else a path a line, each line but the
    last ending with " \\" (it pastes as one command)."""
    line = " ".join(words + paths)
    if len(line) <= (width or COMMAND_WIDTH):
        return [line]
    return [" ".join(words) + " \\"] + ["  %s \\" % p for p in paths[:-1]] + ["  " + paths[-1]]


def log_dir_commands(found, user, group, width=None):
    """The commands that make them dirs of the account (a path that is no dir: none): install -d for the missing ones
    (their parents too, 0755 whatever root's umask), chown and chmod for the ones there; each word quoted as the shell
    needs it; width: a command's line at most, else COMMAND_WIDTH (the stop's)."""
    dirs = [entry for entry in found or [] if entry.get("dir", True)]
    missing = [shlex.quote(p) for p in _unique(entry["path"] for entry in dirs if not entry["exists"])]
    there = [shlex.quote(p) for p in _unique(entry["path"] for entry in dirs if entry["exists"])]
    user, group = shlex.quote(str(user)), shlex.quote(str(group))
    install = ["(umask", "022", "&&", "install", "-d", "-o", user, "-g", group, "-m", "0750"]
    return ((_command(install, missing[:-1] + [missing[-1] + ")"], width) if missing else [])
            + (_command(["chown", "%s:%s" % (user, group)], there, width) + _command(["chmod", "u+rwx"], there, width)
               if there else []))


def cassandra_log_dirs_refused(found, node, user, group):
    """The dirs the account cannot write in (cassandra_log_dirs_unwritable's), the node, the account and its group ->
    the lines of the stop (cassandra_refused), one fact each, then the way out. [] when there are none."""
    if not found:
        return []
    variables = _unique(entry["variable"] for entry in found)
    commands = log_dir_commands(found, user, group)
    one = len(_unique(entry["path"] for entry in found)) == 1
    set_them = "set %s to %s %s can write in, then run again." % (
        " and ".join(variables), "a dir" if len(variables) == 1 else "dirs", user)
    if not commands:
        return log_dir_facts(found, user) + [log_dir_lost(found) + ".", "WAY OUT  " + set_them[0].upper() + set_them[1:]]
    return (log_dir_facts(found, user)
            + [log_dir_lost(found) + ".",
               "WAY OUT  Choose one:",
               "  1. Make %s a dir of %s on %s, then run again:" % ("it" if one else "each", user, node)]
            + ["     " + command for command in commands]
            + ["  2. Or " + set_them])


class FilterModule(object):
    def filters(self):
        return {
            "cassandra_log_dirs": cassandra_log_dirs,
            "cassandra_log_dirs_refused": cassandra_log_dirs_refused,
            "cassandra_log_dirs_to_read": cassandra_log_dirs_to_read,
            "cassandra_log_dirs_unwritable": cassandra_log_dirs_unwritable,
        }

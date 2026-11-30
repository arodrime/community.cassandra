# Copyright: Contributors to the community.cassandra collection
# GNU General Public License v3.0+ (see COPYING or https://www.gnu.org/licenses/gpl-3.0.txt)
"""What the unit tests share: render a template as a play does, run ansible-playbook on this checkout, fake a
command on the PATH, and build the nodes of a ring view.

Rendering:
  render_with(template, variables)       the template and each string variable trusted, as task vars are
  render(template, **variables)          the same, the variables as keywords
  render_as_given(template, variables)   only the template trusted: the variables as given
  trusted(value)                         every string inside value trusted (nested dicts and lists too)
  templar_for(variables)                 a Templar over variables
  task_runs(task, **variables)           whether the task's when conditions all hold over variables
  node_program(role, task)               the Python program a command task of role runs on the node (python -c)

Running a playbook:
  run_playbook(args, env, ...)           ansible-playbook <args> -> (rc, its output). A test that runs one is
                                         marked @pytest.mark.playbook (-m "not playbook" skips them all). With
                                         CASSANDRA_TEST_DUMP=<dir> set, each output is also written to
                                         <dir>/<test id>.txt, to compare the screens of two branches (diff -r;
                                         under plain pytest: ansible-test units does not pass the variable on).
  playbook_command(args, env, unset)     its argv and environment, for a test that starts it itself (on a pty...)

Golden files:
  golden(path, text)                     the text kept in the file path; with pytest --regen (or
                                         CASSANDRA_GOLDEN_WRITE=1), text written into it first (when it
                                         differs: the end of the run says how many files were)
  golden_lines(path, lines)              the same, a list of lines
"""
from __future__ import (absolute_import, division, print_function)
__metaclass__ = type

import os
import re
import subprocess
import sys

from ansible.parsing.dataloader import DataLoader
from ansible.template import Templar

try:  # ansible-core 2.19+ renders trusted templates only
    from ansible.template import trust_as_template
except ImportError:
    def trust_as_template(template):
        return template

# .../ansible_collections/community/cassandra: the checkout, and the directory above ansible_collections
TOP = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
COLLECTIONS = os.path.abspath(os.path.join(TOP, "..", "..", ".."))

# ansible-playbook as the tests start it: this Python, so this ansible-core
PLAYBOOK = [sys.executable, "-c", "from ansible.cli.playbook import main; main()"]
# the nodes reached without ssh, with this Python
LOCAL = ["-c", "local", "-e", "ansible_python_interpreter=" + sys.executable]


def templar_for(variables):
    return Templar(loader=DataLoader(), variables=variables)


def node_program(role, task):
    """The Python program a command task of role runs on the node (python -c <program>: the third word of its argv),
    looked up as Ansible looks it up for that role's task."""
    role_dir = os.path.join(TOP, "roles", role)
    found = templar_for({"role_path": role_dir, "ansible_search_path": [role_dir]})
    return found.template(trust_as_template(task["ansible.builtin.command"]["argv"][2]))


def trusted(value):
    """value with every string in it trusted as a template, nested dicts and lists too."""
    if isinstance(value, str):
        return trust_as_template(value)
    if isinstance(value, dict):
        return dict((k, trusted(v)) for k, v in value.items())
    if isinstance(value, list):
        return [trusted(v) for v in value]
    return value


def render_as_given(template, variables):
    """template rendered over variables as they are (a string variable is not trusted)."""
    return templar_for(variables).template(trust_as_template(template))


def render_with(template, variables):
    """template rendered over variables, each string variable trusted (as a play's vars are)."""
    variables = dict((k, trust_as_template(v) if isinstance(v, str) else v) for k, v in variables.items())
    return render_as_given(template, variables)


def render(template, **variables):
    """render_with, the variables given as keywords."""
    return render_with(template, variables)


def task_runs(task, **variables):
    """Whether task runs over variables: each of its when conditions (a string or a list) true, as Ansible
    evaluates them (each string variable trusted, as a play's vars are)."""
    when = task.get("when", [])
    return all(render_with("{{ %s }}" % condition, variables) is True for condition in
               ([when] if isinstance(when, str) else when))


def path_with(bin_dir):
    """PATH with bin_dir first: its commands found before the system's."""
    return "%s:%s" % (bin_dir, os.environ.get("PATH", ""))


def fake_command(bin_dir, name, script):
    """Writes the executable bin_dir/name holding script (bin_dir created if needed)."""
    bin_dir = str(bin_dir)
    if not os.path.isdir(bin_dir):
        os.makedirs(bin_dir)
    path = os.path.join(bin_dir, name)
    with open(path, "w") as f:
        f.write(script)
    os.chmod(path, 0o755)
    return path


def fake_nodetool(bin_dir, script):
    """A nodetool that runs script: put bin_dir first on the PATH (path_with) for the run to use it."""
    return fake_command(bin_dir, "nodetool", script)


def ring_node(address, status="U", state="N", rack="r1", **more):
    """One node of a cluster_status view, as the cassandra_status module reads nodetool status."""
    return dict({"address": address, "status": status, "state": state, "rack": rack}, **more)


def view(host, *nodes):
    """What host sees: dc1 holding nodes."""
    return {"from": host, "result": {"cluster_status": {"dc1": {"nodes": list(nodes)}}}}


def golden(path, text):
    """The text kept in the golden file path (its content without the last newline). After a wanted change of
    the output, run the test with pytest --regen (or CASSANDRA_GOLDEN_WRITE=1 set, exactly 1): text is written into
    the file first when it differs, the end of the run says how many files were, and git diff shows what changed."""
    if os.environ.get("CASSANDRA_GOLDEN_WRITE") == "1":
        _rewrite(path, text + "\n")
    with open(path, encoding="utf-8") as f:
        kept = f.read()
    return kept[:-1] if kept.endswith("\n") else kept


def _rewrite(path, content):
    """path written with content when it differs, its name added to the file CASSANDRA_GOLDEN_LOG names (conftest
    counts them at the end of the run, xdist workers included)."""
    if os.path.exists(path):
        with open(path, encoding="utf-8") as f:
            if f.read() == content:
                return
    with open(path, "w", encoding="utf-8") as f:
        f.write(content)
    log = os.environ.get("CASSANDRA_GOLDEN_LOG")
    if log:
        with open(log, "a", encoding="utf-8") as f:
            f.write(path + "\n")


def golden_lines(path, lines):
    """golden for a list of lines (one line of the file each)."""
    return golden(path, "\n".join(lines)).split("\n")


_dumped = {}


def playbook_command(args, env=None, unset=()):
    """-> argv, environment: ansible-playbook args as run_playbook starts it (for a test that starts it itself,
    on a terminal...). env: set over the environment of the test, with this checkout as the collection path, no
    colours, no localhost warning, no retry files. unset: variables removed from it (ANSIBLE_CONFIG...)."""
    if os.environ.get("CASSANDRA_TEST_PLAYBOOK_MARK") == "no":  # (conftest sets it for each test)
        raise AssertionError("a test that runs ansible-playbook is marked @pytest.mark.playbook")
    full = dict(os.environ, ANSIBLE_COLLECTIONS_PATH=COLLECTIONS, ANSIBLE_NOCOLOR="1", ANSIBLE_LOCALHOST_WARNING="0",
                ANSIBLE_RETRY_FILES_ENABLED="0")
    full.pop("CASSANDRA_TEST_PLAYBOOK_MARK", None)
    full.update(env or {})
    for name in unset:
        full.pop(name, None)
    return PLAYBOOK + [str(a) for a in args], full


def run_playbook(args, env=None, unset=(), cwd=None, timeout=300, stdin=None):
    """ansible-playbook args, run in cwd -> (rc, output: stdout and stderr together, decoded). env and unset: as
    for playbook_command. stdin: as for subprocess (subprocess.DEVNULL: no terminal to read from)."""
    argv, full = playbook_command(args, env, unset)
    proc = subprocess.run(argv, env=full, cwd=None if cwd is None else str(cwd), stdin=stdin, stdout=subprocess.PIPE,
                          stderr=subprocess.STDOUT, timeout=timeout, check=False)
    out = proc.stdout.decode("utf-8", "replace")
    _dump(out)
    return proc.returncode, out


def _dump(out):
    where = os.environ.get("CASSANDRA_TEST_DUMP")
    if not where:
        return
    test = os.environ.get("PYTEST_CURRENT_TEST", "unknown").rsplit(" (", 1)[0]
    name = re.sub(r"[^A-Za-z0-9_.\[\]=,-]+", "_", test.replace("::", "__"))[-200:]
    _dumped[name] = _dumped.get(name, 0) + 1
    if _dumped[name] > 1:
        name += "_%d" % _dumped[name]
    if not os.path.isdir(where):
        os.makedirs(where)
    # the temporary dirs of pytest differ from run to run
    out = re.sub(r"/[^\s'\"]*/pytest-of-[^/]+/pytest-[0-9]+(/popen-gw[0-9]+)?", "<tmp>", out)
    with open(os.path.join(where, name + ".txt"), "w") as f:
        f.write(out)


def _apply_config_task(name):
    import yaml
    with open(os.path.join(TOP, "playbooks", "apply_config.yml"), encoding="utf-8") as f:
        for play in yaml.safe_load(f):
            for task in play.get("tasks") or []:
                if task.get("name") == name:
                    return task
    raise AssertionError("no task %s in apply_config.yml" % name)


def with_apply_config_view(variables):
    """variables (hostvars, ansible_play_hosts; for the down nodes, also groups, cassandra_hosts,
    ansible_check_mode) plus the facts apply_config notes of every node once, as its tasks build them:
    _cassandra_apply_config_view and, with groups, _cassandra_apply_config_down_ok_all."""
    variables = dict(variables)
    view = _apply_config_task("Note what the run needs of every node")["ansible.builtin.set_fact"]
    variables["_cassandra_apply_config_view"] = render_as_given(view["_cassandra_apply_config_view"], variables)
    if "groups" in variables:
        down = _apply_config_task("Note the other nodes each node may find down")["ansible.builtin.set_fact"]
        variables["_cassandra_apply_config_down_ok_all"] = render_as_given(
            down["_cassandra_apply_config_down_ok_all"], dict({"ansible_check_mode": False}, **variables))
    return variables


def change_table(lines, start=0):
    """The first change table (plugin_utils/cassandra_changes.py) of lines from start: [(variable or key, its values
    (a long value whole: read under its row, "now: <value>", its wrapped lines joined), its nodes by name ("all":
    every node))]."""
    at = next(i for i in range(start, len(lines)) if lines[i].strip().startswith("variable / line in the file"))
    head = lines[at]
    indent = len(head) - len(head.lstrip())
    first = indent + len("variable / line in the file") + len(re.match(r"\s*", head[indent + 27:]).group(0))
    labels = re.split(r"\s{2,}", head[first:].strip())[:-1]

    def deep(line):
        return len(line) - len(line.lstrip())
    end = next((i for i in range(at + 2, len(lines)) if lines[i].strip() and (
        deep(lines[i]) < indent or re.match(r"^\s*group \d+ +\(\d+\)", lines[i]))), len(lines))
    groups, label = {}, None
    for line in lines[end:]:
        if line.strip() and deep(line) < indent:
            break
        group = re.match(r"^\s*group (\d+) +\(\d+\)\s+(.*)$", line)
        if group:
            label, text = "group " + group.group(1), group.group(2)
        elif line.strip() and label and deep(line) > indent + 10:
            text = line
        else:
            label = None if not line.strip() else label
            continue
        groups.setdefault(label, []).extend(w for w in text.split() if "/" not in w)
    rows, setting, below, hang = [], "", None, None
    for line in lines[at + 2:end]:
        if not line.strip():
            continue
        long_value = re.match(r"^\s*(%s)(?: \([^()]*\))?: (.*)$" % "|".join(re.escape(x) for x in labels), line)
        if long_value and deep(line) < first and rows:  # (a long value under its row)
            below, hang = labels.index(long_value.group(1)) + 1, len(line) - len(long_value.group(2))
            row = list(rows[-1])
            row[below] = long_value.group(2).strip() + row[below][len("(below)"):]
            rows[-1] = tuple(row)
            continue
        if below and deep(line) == hang:
            row = list(rows[-1])  # (its next line)
            value, tag = re.match(r"^(.*?)( \(default.*\))?$", row[below]).groups()
            row[below] = value + " " + line.strip() + (tag or "")
            rows[-1] = tuple(row)
            continue
        below = None
        if re.match(r"^\s*\S+$", line) and deep(line) <= indent + 2:
            setting = line.strip()  # (a section's title, or a long name: its values on the next line)
            continue
        if not line[first:].strip():
            continue  # (a line of the file under its variable)
        if deep(line) > indent + 2 and line[:first].strip():
            continue  # (a line of the file, long)
        setting = line[:first].strip() or setting
        cells = re.split(r"\s{2,}", line[first:].strip())
        rows.append(tuple([setting] + cells[:-1] + [", ".join(groups.get(cells[-1], [cells[-1]]))]))
    return rows

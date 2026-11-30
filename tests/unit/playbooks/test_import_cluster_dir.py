from __future__ import (absolute_import, division, print_function)
__metaclass__ = type

# import_cluster: the output dir is made absolute on the controller, from the
# dir the playbook was run from; the modules writing the files run elsewhere.

import base64
import os

import pytest
import yaml

from ansible import constants as C
from ansible.parsing.dataloader import DataLoader
from ansible.template import Templar

from ansible_collections.community.cassandra.plugins.plugin_utils.cassandra_import_files import GENERATED
from ansible_collections.community.cassandra.tests.unit.collection_filters import load_collection_filters
from ansible_collections.community.cassandra.tests.unit.helpers import render_as_given, trust_as_template
from ansible_collections.community.cassandra.tests.unit.task_files import find_play, find_task

PLAYBOOK = os.path.join(os.path.dirname(__file__), "..", "..", "..", "playbooks", "import_cluster.yml")

with open(PLAYBOOK, encoding="utf-8") as f:
    PLAYS = yaml.safe_load(f)

PICK = find_task(PLAYS, "Pick the output dirs")
IMPORT_DIR = find_play(PLAYS, "Write the inventory")["vars"]["_import_dir"]


def render(template, **variables):
    return render_as_given(template, variables)


def pick(**variables):
    return picked(**variables)["_dir"]


def picked(**variables):
    variables["_layout"] = {"cluster_group": "prod"}
    variables["_import_dir"] = render(IMPORT_DIR, **variables)
    variables["_given_dir"] = render(PICK["vars"]["_given_dir"], **variables)
    variables["_abs_dir"] = render(PICK["vars"]["_abs_dir"], **variables)
    variables["_project_reports"] = render(PICK["vars"]["_project_reports"], **variables)
    variables["_given_report_dir"] = render(PICK["vars"]["_given_report_dir"], **variables)
    return dict((k, render(v, **variables)) for k, v in PICK["ansible.builtin.set_fact"].items())


def test_relative_from_the_current_dir(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("PWD", "/elsewhere")
    assert pick(import_dir="./inventories/X") == str(tmp_path.resolve() / "inventories" / "X")
    assert pick(import_dir="inventories/X/") == str(tmp_path.resolve() / "inventories" / "X")
    assert pick(import_dir="../X") == str(tmp_path.resolve().parent / "X")


def test_default_in_the_current_dir(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    assert pick() == str(tmp_path.resolve() / "inventories")
    assert pick(import_dir="") == str(tmp_path.resolve() / "inventories")


def test_default_the_inventory_dir_ansible_read(tmp_path, monkeypatch):
    """ansible.cfg inventory = inventories/cassandra (another tool's inventory beside it): the import writes there,
    its reports next to it; -i <node>, (no dir), several sources or a file: inventories, as before."""
    monkeypatch.chdir(tmp_path)
    sub = tmp_path / "inventories" / "cassandra"
    sub.mkdir(parents=True)
    (tmp_path / "inventories" / "axonops").mkdir()
    (tmp_path / "inventories" / "cassandra" / "shop.yml").write_text("all: {}\n")
    assert picked(ansible_inventory_sources=[str(sub)]) == {
        "_dir": str(sub.resolve()), "_report_dir": str(tmp_path.resolve() / "inventories" / "reports" / "prod")}
    assert pick(ansible_inventory_sources=["inventories/cassandra"]) == str(sub.resolve())  # (as -i gives it)
    default = str(tmp_path.resolve() / "inventories")
    assert pick(ansible_inventory_sources=[str(sub), str(tmp_path / "inventories" / "axonops")]) == default
    assert pick(ansible_inventory_sources=[str(sub / "shop.yml")]) == default
    assert pick(ansible_inventory_sources=["node1,"]) == default
    assert pick(ansible_inventory_sources=["node1"]) == default  # (-i node1: not a dir)
    assert pick(ansible_inventory_sources=[]) == default


def test_default_ansible_cfg_s_inventory_dir_for_a_node_given(tmp_path, monkeypatch):
    """-i node1, (a new cluster) or a file, ansible.cfg inventory = inventories/cassandra: the import writes there;
    ansible.cfg's not one dir: inventories."""
    configured = []
    value = C.config.get_config_value_and_origin

    def config_value(name, *args, **kwargs):  # ansible.cfg's inventory: configured (any ansible-core)
        return (list(configured), "test") if name == "DEFAULT_HOST_LIST" else value(name, *args, **kwargs)
    monkeypatch.setattr(C.config, "get_config_value_and_origin", config_value)
    monkeypatch.setattr(C, "DEFAULT_HOST_LIST", configured)  # (ansible-core 2.16 reads it there)
    monkeypatch.chdir(tmp_path)
    sub = tmp_path / "inventories" / "cassandra"
    sub.mkdir(parents=True)
    configured[:] = [str(sub)]
    assert pick(ansible_inventory_sources=["node1,"]) == str(sub.resolve())
    assert pick(ansible_inventory_sources=["node1"]) == str(sub.resolve())
    (tmp_path / "given.yml").write_text("all: {}\n")
    assert pick(ansible_inventory_sources=[str(tmp_path / "given.yml")]) == str(sub.resolve())
    other = tmp_path / "other"
    other.mkdir()
    assert pick(ansible_inventory_sources=[str(other)]) == str(other.resolve())  # the run's own dir first
    default = str(tmp_path.resolve() / "inventories")
    configured[:] = [str(sub), str(other)]  # two: inventories
    assert pick(ansible_inventory_sources=["node1,"]) == default
    configured[:] = [str(tmp_path / "given.yml")]  # a file: inventories
    assert pick(ansible_inventory_sources=["node1,"]) == default


def test_given_import_dir_wins(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "inventories" / "cassandra").mkdir(parents=True)
    sources = [str(tmp_path / "inventories" / "cassandra")]
    assert pick(import_dir="elsewhere", ansible_inventory_sources=sources) == str(tmp_path.resolve() / "elsewhere")
    assert pick(import_dir="", ansible_inventory_sources=sources) == str(tmp_path.resolve() / "inventories" / "cassandra")


def test_reached_through_a_symlink(tmp_path, monkeypatch):
    (tmp_path / "data" / "project").mkdir(parents=True)
    (tmp_path / "home").mkdir()
    (tmp_path / "home" / "project").symlink_to(tmp_path / "data" / "project")
    monkeypatch.chdir(tmp_path / "home" / "project")
    monkeypatch.setenv("PWD", str(tmp_path / "home" / "project"))
    assert pick(import_dir="inventories/X") == str(tmp_path.resolve() / "data" / "project" / "inventories" / "X")


def test_report_dir(tmp_path, monkeypatch):
    """reports/<cluster group> next to the inventory dir, out of it."""
    monkeypatch.chdir(tmp_path)
    assert picked() == {"_dir": str(tmp_path.resolve() / "inventories"),
                        "_report_dir": str(tmp_path.resolve() / "reports" / "prod")}
    assert picked(import_dir="a/inv/")["_report_dir"] == str(tmp_path.resolve() / "a" / "reports" / "prod")
    assert picked(import_dir="/x/y/inventories/") == {"_dir": "/x/y/inventories", "_report_dir": "/x/y/reports/prod"}
    assert picked(import_dir="/inv")["_report_dir"] == "/reports/prod"
    assert picked(import_dir="/x/inv/.") == {"_dir": "/x/inv", "_report_dir": "/x/reports/prod"}
    assert picked(import_dir="/x/y/../inv")["_report_dir"] == "/x/y/../reports/prod"  # kept as given, like _dir
    (tmp_path / "data" / "inv").mkdir(parents=True)
    (tmp_path / "inventories").symlink_to(tmp_path / "data" / "inv")  # next to the dir as given, not its target
    assert picked()["_report_dir"] == str(tmp_path.resolve() / "reports" / "prod")
    assert picked(import_dir="/")["_report_dir"] == "/reports/prod"
    assert picked(import_dir="inv", import_report_dir="~/r")["_report_dir"] == os.path.expanduser("~/r")
    assert picked(import_dir="inv", import_report_dir="out/r")["_report_dir"] == str(tmp_path.resolve() / "out" / "r")


def test_report_dir_in_the_ansible_cfg_s_dir(tmp_path, monkeypatch):
    """ansible.cfg in the project: reports/<cluster group> there, the inventory in a subdir of inventories or not;
    the user's or the system's ansible.cfg: next to the inventory dir, as before; import_report_dir wins."""
    monkeypatch.chdir(tmp_path)
    sub = tmp_path / "inventories" / "cassandra"
    sub.mkdir(parents=True)
    cfg = str(tmp_path / "ansible.cfg")
    assert picked(ansible_inventory_sources=[str(sub)], ansible_config_file=cfg) == {
        "_dir": str(sub.resolve()), "_report_dir": str(tmp_path / "reports" / "prod")}
    for system in ("/etc/ansible/ansible.cfg", os.path.expanduser("~/.ansible.cfg"), ""):
        assert picked(ansible_inventory_sources=[str(sub)], ansible_config_file=system)["_report_dir"] == str(
            tmp_path.resolve() / "inventories" / "reports" / "prod"), system
    assert picked(import_report_dir="out", ansible_config_file=cfg)["_report_dir"] == str(tmp_path.resolve() / "out")


def test_absolute_kept(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    assert pick(import_dir="/srv/inv/../X") == "/srv/inv/../X"


def test_home(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.chdir("/")
    assert pick(import_dir="~/inventories/X") == str(tmp_path / "inventories" / "X")


TASKS = dict((t.get("name"), t) for play in PLAYS for t in play.get("tasks", []) + [
    sub for task in play.get("tasks", []) for sub in task.get("block", [])])
WRITE_VARS = find_play(PLAYS, "Write the inventory")["vars"]


def secret(tmp_path, monkeypatch, **variables):
    """The vault password as the play keeps it, and the secrets.yml content written with it."""
    monkeypatch.chdir(tmp_path)
    loader = DataLoader()
    loader.set_basedir(os.path.dirname(PLAYBOOK))
    variables = dict({"import_cluster_vault_stat": {"stat": {"executable": False}}}, **variables)
    variables["_vault_given"] = render(WRITE_VARS["_vault_given"], **variables)
    variables["_vault_file"] = render(WRITE_VARS["_vault_file"], **variables)
    variables["_vault"] = variables["_vault_file"] != ""
    keep = TASKS["Keep the vault password"]["ansible.builtin.set_fact"]["_vault_secret"]
    if variables["_vault"]:
        variables["_vault_secret"] = Templar(loader=loader, variables=variables).template(trust_as_template(keep))
    variables["item"] = {"path": "group_vars/prod/secrets.yml", "content": "a: b\n", "secret": True}
    variables["_layout"] = {"cluster_group": "prod"}
    write = TASKS["Write group_vars and host_vars"]["ansible.builtin.copy"]["content"]
    return variables, str(Templar(loader=loader, variables=variables).template(trust_as_template(write)))


def test_vault_password_file_from_the_current_dir(tmp_path, monkeypatch):
    """Not from the playbook's dir, where lookup('file') looks for a relative path."""
    (tmp_path / "vp.txt").write_text("secret\n")
    monkeypatch.setattr(C, "DEFAULT_VAULT_PASSWORD_FILE", None)
    variables, content = secret(tmp_path, monkeypatch, import_vault_password_file="./vp.txt")
    assert variables["_vault_secret"] == "secret"
    assert variables["_vault_file"] == str(tmp_path.resolve() / "vp.txt")  # the modules get an absolute path
    assert content.startswith("$ANSIBLE_VAULT;")


def test_vault_password_file_of_ansible(tmp_path, monkeypatch):
    """No option: Ansible's own vault password file (ansible.cfg, ANSIBLE_VAULT_PASSWORD_FILE)."""
    (tmp_path / "vp.txt").write_text("secret\n")
    # ansible.cfg or ANSIBLE_VAULT_PASSWORD_FILE, as Ansible read them when it started
    monkeypatch.setattr(C, "DEFAULT_VAULT_PASSWORD_FILE", str(tmp_path / "vp.txt"))
    # (lookup('config') reads the config manager from ansible-core 2.19: the variable, as a run would have it)
    monkeypatch.setenv("ANSIBLE_VAULT_PASSWORD_FILE", str(tmp_path / "vp.txt"))
    variables, content = secret(tmp_path, monkeypatch)
    assert variables["_vault_file"] == str(tmp_path / "vp.txt")
    assert content.startswith("$ANSIBLE_VAULT;")


def test_no_vault_password_file(tmp_path, monkeypatch):
    monkeypatch.setattr(C, "DEFAULT_VAULT_PASSWORD_FILE", None)
    variables, content = secret(tmp_path, monkeypatch)
    assert variables["_vault"] is False
    assert content.startswith(GENERATED % "prod" + "\na: b")


def test_vault_password_script(tmp_path, monkeypatch):
    """An executable password file is run, its output is the password."""
    monkeypatch.setattr(C, "DEFAULT_VAULT_PASSWORD_FILE", None)
    variables, content = secret(tmp_path, monkeypatch, import_vault_password_file="/bin/script",
                                import_cluster_vault_stat={"stat": {"executable": True}},
                                import_cluster_vault_script={"stdout": "secret"})
    assert variables["_vault_secret"] == "secret"
    assert content.startswith("$ANSIBLE_VAULT;")


def test_every_file_written_is_marked():
    """hosts.yml, the vars files and report.txt start with the line that tells a re-import they are its own."""
    for text in (WRITE_VARS["_hosts_text"], TASKS["Write group_vars and host_vars"],
                 TASKS["Write report.txt and report.details.txt"]):
        assert "community.cassandra.cassandra_inventory_generated(_layout.cluster_group)" in str(text)


@pytest.mark.parametrize("path, client", [("/k/vault-client", True), ("/k/vault-client.py", True),
                                          ("/k/vault.sh", False), ("/k/client-vault", False)])
def test_client_script_gets_the_vault_id(path, client):
    argv = render(TASKS["Run the vault password script"]["ansible.builtin.command"]["argv"], _vault_file=path,
                  import_vault_id="prod")
    assert argv == ([path, "--vault-id", "prod"] if client else [path])


def test_files_in_dot_dirs_are_not_looked_at():
    found = render(TASKS["Sort out the files an earlier import wrote"]["vars"]["_found"], _dir="/inv",
                   _report_files=["../reports/p/report.txt"],
                   import_cluster_existing={"files": [{"path": "/inv/.git/HEAD"}, {"path": "/inv/host_vars/.x/main.yml"},
                                                      {"path": "/inv/notes"}, {"path": "/inv/host_vars/n1/main.yml"}]})
    assert found == ["notes", "host_vars/n1/main.yml"]


def test_report_in_the_inventory_dir_not_a_leftover():
    """import_report_dir in the inventory dir: its report is not listed as kept, it is written again."""
    task = TASKS["Sort out the files an earlier import wrote"]["vars"]
    files = [{"path": "/inv/notes"}, {"path": "/inv/report.txt"}, {"path": "/inv/reports/p/RUNBOOK.md"}]
    for report_dir, left in (("/inv", ["notes", "reports/p/RUNBOOK.md"]),
                             ("/inv/reports/p", ["notes", "report.txt", "reports/p/RUNBOOK.md"]),
                             ("/reports/p", ["notes", "report.txt", "reports/p/RUNBOOK.md"])):
        variables = {"_dir": "/inv", "_report_dir": report_dir, "import_cluster_existing": {"files": files}}
        variables["_report_files"] = render(task["_report_files"], **variables)
        assert render(task["_found"], **variables) == left, report_dir


def test_no_clear_secrets_over_a_vaulted_file():
    task = TASKS["Stop rather than write in clear over a vaulted file"]
    vaulted = base64.b64encode(b"$ANSIBLE_VAULT;1.1;AES256\n00").decode()
    clear = base64.b64encode(b"a: 1\n").decode()
    variables = {"_files": [{"path": "group_vars/p/secrets.yml", "secret": True},
                            {"path": "group_vars/p/main.yml", "secret": False}],
                 "import_cluster_existing_vars": {"results": [
                     {"item": "group_vars/p/secrets.yml", "content": vaulted},
                     {"item": "group_vars/p/main.yml", "content": vaulted},     # not a secret path: not guarded
                     {"item": "host_vars/x/secrets.yml", "content": vaulted}]}}  # not written: not guarded
    assert render(task["vars"]["_vaulted"], **variables) == ["group_vars/p/secrets.yml"]
    variables["import_cluster_existing_vars"]["results"][0]["content"] = clear
    assert render(task["vars"]["_vaulted"], **variables) == []


def write_vars(**given):
    variables = {"_layout": {"cluster_group": "cluster_a"}, "_dir": "/inv", "_report_dir": "/reports/cluster_a"}
    variables.update(given)
    for name in ("_hosts_file", "_next_hosts"):
        variables[name] = render(WRITE_VARS[name], **variables)
    return variables


def test_hosts_file_named_after_the_cluster():
    assert write_vars()["_hosts_file"] == "cluster_a.yml"


@pytest.mark.parametrize("files, hosts", [
    ([], ""),                                                                   # a first import: the cluster alone
    (["cluster_a.yml", "group_vars/all/x.yml", ".git/x", "notes.md", "a.yml~"], ""),  # no other inventory file
    (["cluster_a.yml", "cluster_b.yml"], "cluster_a"),                          # another cluster: -e cassandra_hosts
    (["web.ini"], "cluster_a"),
    (["cluster_a.yml", "lab/hosts.ini"], "cluster_a"),                      # Ansible reads subdirs too
    (["cluster_a.yml", "group_vars/cluster_b/main.yml", "host_vars/x/main.yml"], ""),
])
def test_next_commands_name_the_cluster_only_with_others(files, hosts):
    existing = {"files": [{"path": "/inv/" + f} for f in files]}
    assert write_vars(import_cluster_existing=existing)["_next_hosts"] == hosts


def test_next_commands_without_i_on_the_default_inventory():
    template = WRITE_VARS["_next_inventory"].replace(
        "lookup('ansible.builtin.config', 'DEFAULT_HOST_LIST')", "default_list")
    assert render(template, _dir="/p/inventories", default_list=["/p/inventories"]) == ""
    assert render(template, _dir="/p/inventories", default_list=["/etc/ansible/hosts"]) == "/p/inventories"
    # one of several sources: -i kept (the others may hold other clusters)
    assert render(template, _dir="/p/inventories", default_list=["/p/inventories", "/p/lab.ini"]) == "/p/inventories"


def test_user_files_counted_are_the_layouts():
    # the user's files at a path the import writes are replaced: left out of the self-check too
    kept = "_user_files | default([]) | selectattr('path', 'in', _layout.user_paths) | list"
    check = TASKS["Render what the roles would write, and compare with the nodes' files"]
    assert check["vars"]["_yours"] == "{{ %s }}" % kept and "(_yours + _files)" in check["ansible.builtin.set_fact"]["_self_check"]
    assert render("{{ %s }}" % kept, _user_files=[{"path": "group_vars/c/main.yml"}, {"path": "group_vars/all/x.yml"}],
                  _layout={"user_paths": ["group_vars/all/x.yml"]}) == [{"path": "group_vars/all/x.yml"}]


def test_files_known_by_their_layout_backed_up_before_removal():
    names = [s.get("name") for play in PLAYS for t in play.get("tasks", []) for s in [t] + t.get("block", [])]  # in run order
    backup = TASKS["Keep a backup of the files it removes that do not say they are its"]
    assert names.index("Keep a backup of the files it removes that do not say they are its") < names.index(
        "Remove the files an earlier import wrote and this one does not")
    assert backup["loop"] == "{{ _leftovers.backup | default([]) }}" and backup["ansible.builtin.copy"]["remote_src"]


@pytest.mark.parametrize("force, hosts_exists, passed", [
    (False, False, True),    # a dir of other clusters, or none yet: this cluster not there yet
    (False, True, False),    # this cluster there already
    (True, True, True),
])
def test_stop_rather_than_overwrite(force, hosts_exists, passed):
    task = TASKS["Stop rather than overwrite an inventory"]["ansible.builtin.assert"]
    variables = write_vars(import_force=force, import_cluster_hosts_stat={"stat": {"exists": hosts_exists}})
    assert render("{{ %s }}" % task["that"], **variables) is passed
    assert render(task["fail_msg"], **variables).startswith(
        "/inv/cluster_a.yml exists: this cluster is imported there already, set import_force=true")


def test_files_read_and_written():
    """Read: every file Ansible reads as inventory (whose hosts, which groups), and the vars files (the user's
    own too: they apply to the hosts)."""
    found = ["cluster_a.yml", "cluster_b.yml", "hosts.yml", "report.txt", "notes.yml", "group_vars/all/main.yml",
             "group_vars/cluster_b/main.yml", "host_vars/n1/secrets.yml", "sub/x.yml", "hosts", "mine.yaml", "README.md",
             "cluster_a.yml.2026-10-07@10:00:00~", "x.retry", "group_vars/all/local.yml"]
    task = TASKS["Read the group_vars and host_vars files already there"]
    variables = write_vars(_found=found)
    variables["_top"] = render(task["vars"]["_top"], **variables)
    assert render(task["vars"]["_read"], **variables) == [
        "cluster_a.yml", "cluster_b.yml", "hosts.yml", "notes.yml", "group_vars/all/main.yml",
        "group_vars/cluster_b/main.yml", "host_vars/n1/secrets.yml", "sub/x.yml", "hosts", "mine.yaml",
        "group_vars/all/local.yml"]
    written = TASKS["Sort out the files an earlier import wrote"]["vars"]["_written"]
    files = [{"path": "group_vars/cluster_a/main.yml"}]
    assert render(written, _files=files, **write_vars()) == ["cluster_a.yml", "group_vars/cluster_a/main.yml"]


def test_stop_on_another_clusters_files():
    task = TASKS["Stop rather than write over another cluster's files"]
    conflicts = {"_leftovers": {"conflicts": ["node2: in cluster_b.yml too"]}, "_dir": "/inv",
                 "_layout": {"cluster_group": "cluster_a"}, "_nl": task["vars"]["_nl"], "_cwd": "/elsewhere", "_cfg": [],
                 "_names": "hostname"}
    that, fail_msg = task["ansible.builtin.assert"]["that"], task["ansible.builtin.assert"]["fail_msg"]
    assert render("{{ %s }}" % that, **conflicts) is False
    lines = render(fail_msg, **conflicts).split("\n")
    assert lines[:5] == ["STOPPED  import_cluster  cluster_a", "  Why:  the import dir holds files or names it would clash with",
                         "  import dir: /inv", "  node2  in cluster_b.yml too", "  Nothing written."]
    assert render("{{ %s }}" % that, _leftovers={"conflicts": []}, _dir="/inv") is True
    assert "import_adopt" not in render(fail_msg, **conflicts)
    # files of an earlier import not known to be this cluster's: the switch that takes them over
    unknown = "group_vars/cluster_a/main.yml: written by an earlier import, not known to be cluster_a's"
    conflicts["_leftovers"] = {"conflicts": [unknown], "adoptable": [unknown]}
    msg = render(fail_msg, **conflicts)
    assert msg.endswith("\n  -e import_adopt=true")  # (the one way out)
    conflicts["_leftovers"] = {"conflicts": [unknown, "x"], "adoptable": [unknown]}
    msg = render(fail_msg, **conflicts)
    assert msg.endswith("\n  (-e import_adopt=true takes over 1 of them only)")
    # before any file is removed or written
    names = [s.get("name") for play in PLAYS for t in play.get("tasks", []) for s in [t] + t.get("block", [])]  # in run order
    assert names.index("Stop rather than write over another cluster's files") < names.index(
        "Remove the files an earlier import wrote and this one does not")


@pytest.mark.parametrize("report_dir, line", [("/inv", "# NOT VALID: the import self-check failed, see report.txt"),
                                              ("/reports/cluster_a", "# NOT VALID: the import self-check failed,"
                                                                     " see ../reports/cluster_a/report.txt")])
def test_invalid_hosts_file_points_to_the_report(report_dir, line):
    variables = write_vars(_report_dir=report_dir, _self_check_ok=False)
    variables["_layout"]["hosts"] = {"all": {}}
    assert TASKS["Write the hosts file"]["ansible.builtin.copy"]["content"] == "{{ _hosts_text }}"
    content = render(WRITE_VARS["_hosts_text"], **variables)
    assert content.split("\n")[1] == line


def report_vars(check=False, **given):
    variables = write_vars(ansible_check_mode=check, **given)
    variables["_report_args"] = {"report_file": render(WRITE_VARS["_report_args"]["report_file"], **variables)}
    return variables


def test_report_of_another_kept(tmp_path):
    task = TASKS["Write report.txt and report.details.txt"]
    report = tmp_path / "report.txt"
    variables = report_vars(_report_dir=str(tmp_path), item={"path": str(report)})
    assert render(task["ansible.builtin.copy"]["backup"], **variables) is False  # none there yet
    for text, backup in (("# Written by community.cassandra.import_cluster for cluster_a: x\n", False),
                         ("# Written by community.cassandra.import_cluster for cluster_ab: x\n", True),
                         ("my notes\n", True)):
        report.write_text(text)
        assert render(task["ansible.builtin.copy"]["backup"], **variables) is backup, text


def test_report_readable_by_its_owner_only():
    # report.txt and report.details.txt were 0644 next to the run reports' 0600 (run_report.yml)
    path = os.path.join(os.path.dirname(__file__), "..", "..", "..", "roles", "cassandra_operation", "tasks",
                        "run_report.yml")
    with open(path) as f:
        runs = [t for b in yaml.safe_load(f) for t in b.get("block") or [b] if "ansible.builtin.copy" in t]
    assert [t["ansible.builtin.copy"]["mode"] for t in runs] == ["0600"]
    assert TASKS["Write report.txt and report.details.txt"]["ansible.builtin.copy"]["mode"] == "0600"
    # (the shareable copy is made to be shared: its key only is the owner's)
    assert [i["mode"] for i in TASKS["Write the shareable copy of the report"]["loop"]] == ["0644", "0600"]


def test_check_diff_writes_nothing():
    """--check --diff reviews a re-import: the tasks that write or remove run in check mode (their diff shown, the
    secrets hidden); only the report is written, as report.check.txt (on the controller, report.txt left), and its
    shareable copy when asked."""
    write = find_play(PLAYS, "Write the inventory")["tasks"]
    report_tasks = ("Write report.txt and report.details.txt", "Create the report dir", "Write the shareable copy of the report")
    for task in write:
        if any(k in task for k in ("ansible.builtin.copy", "ansible.builtin.file")) and task["name"] not in report_tasks:
            assert "check_mode" not in task, task["name"]
            # --diff: the changes to the files there, not a new file whole (test_output_polish.py)
            assert task.get("diff", "{{ ansible_diff_mode | bool and ").startswith("{{ ansible_diff_mode | bool and "), task["name"]
    assert [TASKS[name]["check_mode"] for name in report_tasks] == [False, False, False]
    assert TASKS["Write report.txt and report.details.txt"]["diff"] is False
    # report.txt, then report.details.txt next to it (report.check.details.txt under --check)
    assert TASKS["Write report.txt and report.details.txt"]["ansible.builtin.copy"]["dest"] == "{{ item.path }}"
    assert [i["path"] for i in TASKS["Write report.txt and report.details.txt"]["loop"]] == [
        "{{ _report_args.report_file }}", "{{ _report_args.report_file | regex_replace('[.]txt$', '') ~ '.details.txt' }}"]
    assert report_vars()["_report_args"]["report_file"] == "/reports/cluster_a/report.txt"
    assert report_vars(check=True)["_report_args"]["report_file"] == "/reports/cluster_a/report.check.txt"
    # a re-import does not take report.check.txt for one of its files (it would remove it)
    assert render(WRITE_VARS["_report_args"]["report_file"], ansible_check_mode=True, _report_dir="/inv") in [
        "/inv/" + f for f in render(TASKS["Sort out the files an earlier import wrote"]["vars"]["_report_files"],
                                    _report_dir="/inv", _dir="/inv")]
    assert TASKS["Write group_vars and host_vars"]["no_log"] == "{{ item.secret }}"
    assert "check=_report_args.check | bool" in TASKS["Show the summary"]["ansible.builtin.debug"]["msg"]
    assert "screen=true" in TASKS["Show the summary"]["ansible.builtin.debug"]["msg"]
    # the ops callback prints them as they are
    assert TASKS["Show the summary"]["vars"]["cassandra_output"] is True
    assert TASKS["Stop on a failed self-check"]["vars"]["cassandra_output"] is True
    assert render(WRITE_VARS["_report_args"]["check"], ansible_check_mode=True) is True


@pytest.mark.parametrize("check", [False, True])
def test_a_re_import_leaves_every_report_file_alone(check):
    # the report in the inventory dir (import_report_dir): none of its files taken for another's, the
    # shareable copy and its key too (import_report_shareable); the key a .txt, which Ansible skips in an inventory dir
    report = render(WRITE_VARS["_report_args"]["report_file"], ansible_check_mode=check, _report_dir="/inv")
    stem = report[:-len(".txt")]
    ours = set("/inv/" + f for f in render(TASKS["Sort out the files an earlier import wrote"]["vars"]["_report_files"],
                                           _report_dir="/inv", _dir="/inv"))
    shareable = TASKS["Write the shareable copy of the report"]
    written = [report, stem + ".details.txt"] + [stem + ".shareable." + i["extension"] for i in shareable["loop"]
                                                 if i["part"] == "text" or not check]
    assert set(written) <= ours
    assert all(name.endswith(".txt") for name in written)
    key = TASKS["Make the key of the shareable copy readable by its owner only"]["ansible.builtin.file"]["path"]
    assert key.endswith("'.shareable.key.txt' }}")


LAYOUT_NODES = [{"name": "db1", "address": "10.0.0.1", "dc": "dc1", "rack": "r1", "read": True, "hand_edits": [],
                 "normalized": [], "notes": [], "vars": {"cassandra_version": "50x"}}]


def share_vars(where, check=False, text="IMPORT x"):
    """the variables of the shareable tasks: an import of c1 whose report is text, in where"""
    from ansible_collections.community.cassandra.plugins.filter.cassandra_import import cassandra_inventory_layout
    layout = cassandra_inventory_layout(LAYOUT_NODES, "zorglub")
    layout["cluster_group"] = "c1"
    return dict(_report_args={"report_file": str(where / ("report.check.txt" if check else "report.txt")),
                              "written": [], "cwd": str(where)},
                _layout=layout, ansible_check_mode=check, _newline="\n", _report=text, _report_details="")


def shareable_texts(where, names=("report.shareable.txt", "report.shareable.key.txt"), text="IMPORT x"):
    """{name: its text} of the shareable copy and key the import of text in where writes"""
    made = render(TASKS["Make the shareable copy of the report"]["ansible.builtin.set_fact"]["_import_shareable"],
                  **share_vars(where, text=text))
    return dict((name, "\n".join(made["text" if name.endswith("shareable.txt") else "map"]) + "\n") for name in names)


def plant_shareable(where, cluster, report="report.txt", names=("report.shareable.txt", "report.shareable.key.txt")):
    """an earlier import's files of cluster in where, as the import writes them: its report (none for cluster
    None), its shareable copy and key (report.shareable.map: an earlier release candidate's key)"""
    from ansible_collections.community.cassandra.plugins.filter.cassandra_import import cassandra_inventory_generated
    if cluster is not None:
        (where / report).write_text(str(cassandra_inventory_generated("IMPORT x\n", cluster)))
    for name, text in shareable_texts(where, names).items():
        (where / name).write_text(text)


SHAREABLE_TASKS = ["Make the shareable copy of the report",
                   "Find the shareable copy and key of an earlier import",
                   "Move aside the shareable copy and key of an earlier import",
                   "Say what was done with the shareable copy and key of an earlier import",
                   "Stop when a shareable copy or key was not moved aside"]


def mv_n(argv, error=""):
    """mv -n -- source target: never over a file (a link renamed itself) -> its result as registered; error: mv's
    when it fails (nothing moved)"""
    assert argv[:3] == ["mv", "-n", "--"]
    if error:
        return {"rc": 1, "stderr": error}
    if not os.path.lexists(argv[4]):
        os.rename(argv[3], argv[4])
    return {"rc": 0, "stderr": ""}


def old_shareable(where, check=False, shareable=None, text="IMPORT y", meanwhile=None, mv_errors=None):
    """the tasks on an earlier import's files in where (cluster c1; shareable: import_report_shareable, the copy
    made of text; meanwhile: run between the find and the move; mv_errors: {name: mv's error}): (what was found,
    the lines said, then the stop's when it stops; None for none)"""
    make, find, move, say, stop = (TASKS[n] for n in SHAREABLE_TASKS)
    variables = share_vars(where, check, text)
    if shareable is not None:
        variables["import_report_shareable"] = shareable
    if render("{{ %s }}" % make["when"], **variables):
        variables["_import_shareable"] = render(make["ansible.builtin.set_fact"]["_import_shareable"], **variables)
    local = dict(variables)
    for k, v in find["vars"].items():  # (in their order: each one may use the ones above)
        local[k] = render(v, **local)
    found = render(find["ansible.builtin.set_fact"]["_import_old_shareable"], **local)
    variables["_import_old_shareable"] = found
    assert move["check_mode"] is False and "when" not in move and "creates" not in move["ansible.builtin.command"]
    if meanwhile:
        meanwhile(found)
    variables["_import_moved_aside"] = {"results": [
        dict(mv_n([render(a, item=item) for a in move["ansible.builtin.command"]["argv"]],
                  (mv_errors or {}).get(item["name"], "")), item=item)
        for item in render(move["loop"], **variables)]}
    said = None
    local = dict(variables)
    for k, v in say["vars"].items():
        local[k] = render(v, **local) if isinstance(v, str) else v
    if render("{{ %s }}" % say["when"], **local):
        assert say["vars"]["cassandra_output"] is True
        said = render(say["ansible.builtin.debug"]["msg"], **local)
    for item in render(stop["loop"], **variables):
        if render("{{ %s }}" % stop["when"], item=item):
            return found, (said or []) + [render(line, item=item) for line in stop["ansible.builtin.fail"]["msg"]]
    return found, said


def test_the_shareable_copy_of_an_earlier_import_of_this_cluster_is_moved_aside_when_off(tmp_path):
    # an earlier import of this cluster wrote report.shareable.txt and its key (on by default in earlier release
    # candidates): with import_report_shareable off they describe that import, not this one: moved aside as
    # <file>.<date>@<time>~, never removed (the key of a copy already shared must not be lost), said in rows;
    # decided before report.txt is written again
    names = [t.get("name") for t in find_play(PLAYS, "Write the inventory")["tasks"]]
    assert [names.index(n) for n in SHAREABLE_TASKS] == sorted(names.index(n) for n in SHAREABLE_TASKS)
    assert names.index(SHAREABLE_TASKS[-1]) < names.index("Write report.txt and report.details.txt")
    plant_shareable(tmp_path, "c1")
    (tmp_path / "report.check.shareable.txt").write_text("my own notes\n")  # (not the import's: kept, not said)
    found, said = old_shareable(tmp_path)
    stamp = found[0]["backup"].rsplit("report.shareable.txt.", 1)[1]
    assert said == ["An earlier import's shareable copy (import_report_shareable is off),",
                    "in %s:" % tmp_path,
                    "  report.shareable.txt      the copy  moved aside",
                    "    to report.shareable.txt." + stamp,
                    "  report.shareable.key.txt  the key   moved aside",
                    "    to report.shareable.key.txt." + stamp]
    assert sorted(os.listdir(str(tmp_path))) == ["report.check.shareable.txt", "report.shareable.key.txt." + stamp,
                                                 "report.shareable.txt." + stamp, "report.txt"]
    assert (tmp_path / ("report.shareable.key.txt." + stamp)).read_text().startswith("# The key of report.shareable.txt")


def test_on_the_shareable_copy_and_key_written_again_are_moved_aside_when_they_change(tmp_path):
    # import_report_shareable on: the copy and key this import writes in their place; when theirs differ (a node
    # added since: n1.. shift, the key no longer decodes the copy already shared), moved aside first
    plant_shareable(tmp_path, "c1")
    for given in (True, "true"):
        found, said = old_shareable(tmp_path, shareable=given, text="IMPORT x")  # (the same texts: nothing)
        assert (found, said) == ([], None)
    with open(str(tmp_path / "report.shareable.key.txt"), "a") as f:
        f.write("n2 = db2\n")  # (the key of the copy shared then)
    found, said = old_shareable(tmp_path, shareable=True)
    assert [(f["name"], f["action"]) for f in found] == [("report.shareable.txt", "move"),
                                                         ("report.shareable.key.txt", "move")]
    assert said[:3] == ["An earlier import's shareable copy (this import writes new ones),", "in %s:" % tmp_path,
                        "  report.shareable.txt      the copy  moved aside"]
    assert sorted(f.split(".20")[0] for f in os.listdir(str(tmp_path))) == [
        "report.shareable.key.txt", "report.shareable.txt", "report.txt"]  # (moved aside, not yet written again)
    # the key is not written under --check: only the copy --check writes, moved for real (its write is real)
    plant_shareable(tmp_path, "c1", report="report.check.txt", names=["report.check.shareable.txt",
                                                                      "report.shareable.key.txt"])
    with open(str(tmp_path / "report.shareable.key.txt"), "a") as f:
        f.write("n2 = db2\n")  # (another key than this import's: still left alone)
    found, said = old_shareable(tmp_path, check=True, shareable=True)
    assert [(f["name"], f["action"]) for f in found] == [("report.check.shareable.txt", "move")]
    assert (tmp_path / "report.shareable.key.txt").read_text().endswith("n2 = db2\n")
    # what --check writes, as the finder is told: the check copy alone, no key (report.check.shareable.key.txt)
    find = TASKS[SHAREABLE_TASKS[1]]
    local = dict(share_vars(tmp_path, check=True), import_report_shareable=True)
    local["_import_shareable"] = render(TASKS[SHAREABLE_TASKS[0]]["ansible.builtin.set_fact"]["_import_shareable"], **local)
    for k, v in find["vars"].items():
        local[k] = render(v, **local)
    assert list(local["_new"]) == ["report.check.shareable.txt"]


def test_the_key_of_an_earlier_release_candidate_is_moved_aside(tmp_path):
    # report.shareable.map (real names; Ansible read it as inventory): never another's file (its first line),
    # moved aside, on or off; not taken as a leftover of the inventory
    ours = render(TASKS["Sort out the files an earlier import wrote"]["vars"]["_report_files"], _report_dir="/inv",
                  _dir="/inv")
    assert "report.shareable.map" in ours
    assert not any(t.get("ansible.builtin.file", {}).get("state") == "absent" for t in TASKS.values()
                   if "shareable" in str(t))
    for shareable in (None, True):
        where = tmp_path / str(shareable)
        where.mkdir()
        plant_shareable(where, "c1", names=["report.shareable.map"])
        plant_shareable(where, "c1", names=["report.shareable.txt"])
        found, said = old_shareable(where, shareable=shareable, text="IMPORT x")
        assert [(f["name"], f["action"]) for f in found] == [("report.shareable.txt", "move")] * (not shareable) + [
            ("report.shareable.map", "move")]
        assert [" ".join(line.split()) for line in rows(said)[-2:]] == [
            "report.shareable.map the key moved aside", "to " + os.path.basename(found[-1]["backup"])]
        assert said[0] == ("An earlier import's shareable key (report.shareable.map, a former name)," if shareable
                           else "An earlier import's shareable copy (import_report_shareable is off),")
    (tmp_path / "x").mkdir()
    (tmp_path / "x" / "report.shareable.map").write_text("db1 = n1\n")  # (not the import's: not listed)
    assert old_shareable(tmp_path / "x") == ([], None)


def rows(said):
    """the lines said after the dir's (a long one goes on over lines)"""
    return said[next(i for i, line in enumerate(said) if line.startswith("  report.")):]


def test_the_shareable_copy_of_another_cluster_is_moved_aside(tmp_path):
    # report.txt of another cluster's import (or none): its copy and key are not this import's to drop: moved
    # aside as <file>.<date>~ (as report.txt itself), whose report it was said
    for cluster, why in (("c2", "the report.txt next to it is c2's"), (None, "no report.txt next to it"),
                         ("", "the report.txt next to it is not this cluster's")):
        where = tmp_path / ("c-%s" % cluster)
        where.mkdir()
        plant_shareable(where, cluster)
        found, said = old_shareable(where)
        assert [f["action"] for f in found] == ["move", "move"]
        stamp = found[0]["backup"].rsplit("report.shareable.txt.", 1)[1]
        assert len(stamp) == len("2026-11-20@10:11:12~") and stamp.endswith("~")
        assert rows(said) == ["  report.shareable.txt      the copy  moved aside",
                              "    to report.shareable.txt.%s" % stamp, "    (%s)" % why,
                              "  report.shareable.key.txt  the key   moved aside",
                              "    to report.shareable.key.txt.%s" % stamp, "    (%s)" % why]
        assert sorted(os.listdir(str(where))) == sorted(
            ["report.shareable.txt." + stamp, "report.shareable.key.txt." + stamp]
            + (["report.txt"] if cluster is not None else []))
        assert all(len(line) <= 79 for line in rows(said))  # (the dir: a long path stays whole)


def test_under_check_the_shareable_copy_is_only_said(tmp_path):
    plant_shareable(tmp_path, "c1", report="report.check.txt", names=["report.check.shareable.txt"])
    plant_shareable(tmp_path, "c2", names=["report.shareable.txt"])
    found, said = old_shareable(tmp_path, check=True)
    assert rows(said) == ["  report.shareable.txt        the copy  would be moved aside",
                          "    to " + os.path.basename(found[0]["backup"]), "    (the report.txt next to it is c2's)",
                          "  report.check.shareable.txt  the copy  would be moved aside",
                          "    to " + os.path.basename(found[1]["backup"])]
    assert sorted(os.listdir(str(tmp_path))) == ["report.check.shareable.txt", "report.check.txt",
                                                 "report.shareable.txt", "report.txt"]


def test_a_shareable_key_whose_new_name_is_taken_is_moved_aside_under_another(tmp_path):
    # a run again within the same second: the name with the stamp is taken (twice here): .1, then .2, never a
    # file overwritten, the key never left where this import writes its own
    stamp = "2026-11-20@10:11:12"
    for taken in ("", ".1"):
        (tmp_path / ("report.shareable.key.txt.%s%s~" % (stamp, taken))).write_text("an earlier key\n")
    plant_shareable(tmp_path, "c1", names=["report.shareable.key.txt"])
    with open(str(tmp_path / "report.shareable.key.txt"), "a") as f:
        f.write("n2 = db2\n")
    from ansible_collections.community.cassandra.plugins.filter.cassandra_import_shareable import (
        cassandra_import_old_shareable, cassandra_import_old_shareable_lines)
    found = cassandra_import_old_shareable(str(tmp_path), "c1", stamp, True, {"report.shareable.key.txt": "new\n"})
    assert [(f["action"], os.path.basename(f["backup"])) for f in found] == [
        ("move", "report.shareable.key.txt.%s.2~" % stamp)]
    assert cassandra_import_old_shareable_lines(found, str(tmp_path), "c1", True)[2:] == [
        "  report.shareable.key.txt  the key  moved aside", "    to report.shareable.key.txt.%s.2~" % stamp]
    os.rename(found[0]["path"], found[0]["backup"])  # (the move task: mv -n, creates the name chosen)
    for taken in ("", ".1"):
        assert (tmp_path / ("report.shareable.key.txt.%s%s~" % (stamp, taken))).read_text() == "an earlier key\n"


def test_a_shareable_copy_that_is_a_link_is_kept(tmp_path):
    # nothing moved through a link (its target may be in a shared dir): kept, said
    elsewhere = tmp_path / "shared"
    elsewhere.mkdir()
    plant_shareable(elsewhere, None, names=["report.shareable.txt"])
    here = tmp_path / "inv"
    here.mkdir()
    plant_shareable(here, "c1", names=[])
    os.symlink(str(elsewhere / "report.shareable.txt"), str(here / "report.shareable.txt"))
    found, said = old_shareable(here)
    assert rows(said) == ["  report.shareable.txt  the copy  kept: a link"]
    assert os.path.islink(str(here / "report.shareable.txt")) and os.path.isfile(str(elsewhere / "report.shareable.txt"))
    # a link to a copy moved aside next to it: said so
    plant_shareable(here, "c1", report="report.check.txt", names=["report.check.shareable.txt"])
    os.remove(str(here / "report.shareable.txt"))
    plant_shareable(here, "c1", names=["report.shareable.txt"])
    os.remove(str(here / "report.check.shareable.txt"))
    os.symlink("report.shareable.txt", str(here / "report.check.shareable.txt"))
    found, said = old_shareable(here)
    assert rows(said)[-1] == "  report.check.shareable.txt  the copy  kept: a link to a file moved aside"


def test_on_a_link_written_over_is_moved_aside_never_the_file_it_points_to(tmp_path):
    # import_report_shareable on: the copy and key written where links are (same text or not) would replace the
    # links; each link is moved aside itself (mv renames the link), the files they point to unchanged, said so;
    # the key's mode set on the file written only (follow: false)
    elsewhere = tmp_path / "shared"
    elsewhere.mkdir()
    plant_shareable(elsewhere, None)
    with open(str(elsewhere / "report.shareable.txt"), "a") as f:
        f.write("an older text\n")
    os.chmod(str(elsewhere / "report.shareable.key.txt"), 0o640)
    here = tmp_path / "inv"
    here.mkdir()
    plant_shareable(here, "c1", names=[])
    for name in ("report.shareable.txt", "report.shareable.key.txt"):
        os.symlink(str(elsewhere / name), str(here / name))
    found, said = old_shareable(here, shareable=True, text="IMPORT x")
    assert [(f["name"], f["action"]) for f in found] == [("report.shareable.txt", "move"),
                                                         ("report.shareable.key.txt", "move")]
    assert rows(said)[:3] == ["  report.shareable.txt      the copy  moved aside",
                              "    to " + os.path.basename(found[0]["backup"]),
                              "    (a link: moved, the file it points to unchanged)"]
    assert not os.path.lexists(str(here / "report.shareable.txt"))
    assert os.path.islink(found[0]["backup"]) and os.path.islink(found[1]["backup"])
    assert sorted(os.listdir(str(elsewhere))) == ["report.shareable.key.txt", "report.shareable.txt"]
    assert (elsewhere / "report.shareable.txt").read_text().endswith("an older text\n")
    assert os.stat(str(elsewhere / "report.shareable.key.txt")).st_mode & 0o777 == 0o640
    touch = TASKS["Make the key of the shareable copy readable by its owner only"]["ansible.builtin.file"]
    assert touch["follow"] is False
    # links to the very texts this import writes: moved aside all the same (the files written: the import's own)
    for name in os.listdir(str(here)):
        if name.endswith("~"):
            os.remove(str(here / name))
    plant_shareable(elsewhere, None)
    for name in ("report.shareable.txt", "report.shareable.key.txt"):
        os.symlink(str(elsewhere / name), str(here / name))
    found, said = old_shareable(here, shareable=True, text="IMPORT x")
    assert [(f["name"], f["action"], f["paired"]) for f in found] == [("report.shareable.txt", "move", False),
                                                                      ("report.shareable.key.txt", "move", False)]


def test_on_a_copy_differing_only_by_the_run_s_time_and_build_is_left_alone(tmp_path):
    # each run writes its time and build in the report's head: a run again does not pile up moved copies
    run = "IMPORT x  %s  1 node\n  nothing to act on\n  made by:  community.cassandra 3.0.0-rc1, commit %s"
    plant_shareable(tmp_path, "c1", names=[])
    for name, text in shareable_texts(tmp_path, text=run % ("2026-11-19 10:11 CET", "1a2b3c4d")).items():
        (tmp_path / name).write_text(text)
    for when in ("10:12 CET", "2026-11-20 10:12 +01:00"):
        assert old_shareable(tmp_path, shareable=True, text=run % (when, "5e6f7a8b")) == ([], None)
    found, said = old_shareable(tmp_path, shareable=True, text=run.replace("1 node", "2 nodes") % ("10:12 CET", "x"))
    assert [(f["name"], f["paired"]) for f in found] == [("report.shareable.txt", False),
                                                         ("report.shareable.key.txt", True)]  # (its pair)


def test_a_backup_name_taken_after_it_was_chosen_stops_before_anything_is_written(tmp_path):
    # another import in the dir at the same time takes the name chosen: mv -n leaves the file, the run stops
    plant_shareable(tmp_path, "c1")

    def taken(found):
        (tmp_path / os.path.basename(found[1]["backup"])).write_text("another run's\n")
    found, said = old_shareable(tmp_path, meanwhile=taken)
    stop = ["report.shareable.key.txt was not moved aside", "nothing is written over it: the run stops",
            "in:", "  %s" % tmp_path, "mv -n to %s:" % os.path.basename(found[1]["backup"])]
    # the copy moved before it is said first (a pair half moved: both named), the key by the stop alone
    moved = ["An earlier import's shareable copy (import_report_shareable is off),", "in %s:" % tmp_path,
             "  report.shareable.txt  the copy  moved aside", "    to " + os.path.basename(found[0]["backup"])]
    assert said == moved + stop + ["  that name is taken", "WAY OUT  run the import again (it takes the next free name)"]
    assert (tmp_path / "report.shareable.key.txt").read_text().startswith("# The key of report.shareable.txt")
    assert (tmp_path / os.path.basename(found[1]["backup"])).read_text() == "another run's\n"
    names = [t.get("name") for t in find_play(PLAYS, "Write the inventory")["tasks"]]
    assert names.index(SHAREABLE_TASKS[-1]) < names.index("Write report.txt and report.details.txt")
    # mv failing for another reason: its error, and to fix it first
    for name in os.listdir(str(tmp_path)):
        if name.endswith("~"):
            os.remove(str(tmp_path / name))
    plant_shareable(tmp_path, "c1")
    found, said = old_shareable(tmp_path, mv_errors={"report.shareable.txt": "mv: cannot move: Permission denied"})
    assert said[-3:] == ["mv -n to %s:" % os.path.basename(found[0]["backup"]), "  mv: cannot move: Permission denied",
                         "WAY OUT  fix what mv says, then run the import again"]
    assert said[:3] == ["An earlier import's shareable copy (import_report_shareable is off),", "in %s:" % tmp_path,
                        "  report.shareable.key.txt  the key  moved aside"]


def test_a_copy_and_its_key_are_moved_aside_together(tmp_path):
    # a node replaced (db-03 -> db-07): the copy's text the same, the key differs: both moved, the same stamp; a
    # copy left in place would go with the new key
    plant_shareable(tmp_path, "c1")
    with open(str(tmp_path / "report.shareable.key.txt"), "a") as f:
        f.write("n3 = db-03\n")
    found, said = old_shareable(tmp_path, shareable=True, text="IMPORT x")
    assert [(f["name"], f["action"], f["paired"]) for f in found] == [("report.shareable.txt", "move", True),
                                                                      ("report.shareable.key.txt", "move", False)]
    stamps = [f["backup"].rsplit(".txt.", 1)[1] for f in found]
    assert stamps[0] == stamps[1]
    assert rows(said)[:3] == ["  report.shareable.txt      the copy  moved aside",
                              "    to " + os.path.basename(found[0]["backup"]),
                              "    (the same text, moved with its key)"]
    assert sorted(os.listdir(str(tmp_path))) == sorted(
        ["report.txt", os.path.basename(found[0]["backup"]), os.path.basename(found[1]["backup"])])


def test_the_former_force_name_does_not_force():
    # the option is import_force: the former import_cluster_force (refused by the -e check first) counts for nothing
    task = TASKS["Stop rather than overwrite an inventory"]["ansible.builtin.assert"]
    assert "import_force" in task["that"] and "import_cluster_force" not in task["that"]
    variables = write_vars(import_cluster_force=True, import_cluster_hosts_stat={"stat": {"exists": True}})
    assert render("{{ %s }}" % task["that"], **variables) is False


def test_short_screen_at_the_end():
    """The run ends with the summary (the report goes to report.txt), then the self-check failure if any."""
    write = find_play(PLAYS, "Write the inventory")["tasks"]
    debug = [t["name"] for t in write if "ansible.builtin.debug" in t]
    assert [n for n in debug if not n.startswith("Say ")] == ["Show the summary"]  # (and the phase lines)
    assert [t["name"] for t in write][-2:] == ["Show the summary", "Stop on a failed self-check"]


def test_report_lines_joined_by_a_real_newline():
    # in a folded block '\n' stays a backslash and an n (report.txt was one line): a variable holds the newline
    assert WRITE_VARS["_newline"] == "\n" and "join(_newline)" in WRITE_VARS["_report"]
    with open(PLAYBOOK, encoding="utf-8") as f:
        assert "join('\\n')" not in f.read()


def test_the_files_that_change():
    # what the screen says: the files written that change (would, under --check), removed, there before
    write = find_play(PLAYS, "Write the inventory")
    changes = write["vars"]["_changes"]
    variables = {
        "_dir": "/p/inventories", "_hosts_file": "prod.yml",
        "import_cluster_wrote_hosts": {"changed": False},
        "import_cluster_wrote_vars": {"results": [
            {"item": {"path": "group_vars/prod/main.yml"}, "changed": True},
            {"item": {"path": "group_vars/prod/secrets.yml"}, "skipped": True, "changed": False},  # same secret
            {"item": {"path": "host_vars/node1/main.yml"}, "changed": False}]},
        "import_cluster_removed": {"results": [{"item": "host_vars/gone/main.yml", "changed": True}]},
        "import_cluster_existing": {"files": [{"path": "/p/inventories/prod.yml"}]}}
    assert render(changes["changed"], **variables) == ["group_vars/prod/main.yml"]
    assert render(changes["removed"], **variables) == ["host_vars/gone/main.yml"]
    assert render(changes["existed"], **variables) == ["prod.yml"]
    variables.update(import_cluster_wrote_hosts={"changed": True}, import_cluster_removed={"skipped": True})
    assert render(changes["changed"], **variables) == ["prod.yml", "group_vars/prod/main.yml"]
    assert render(changes["removed"], **variables) == []
    # both the report and the screen get them
    show = find_task(write, "Show the summary")
    assert "changes=_changes" in show["ansible.builtin.debug"]["msg"] and "changes=_changes" in write["vars"]["_report"]


@pytest.mark.parametrize("secret, mode, same, written", [
    (False, "0644", True, False),  # there as it would be written: left alone (as copy would leave it)
    (False, "0640", True, True),  # another mode: written (copy sets it)
    (False, "0644", False, True),  # another text
    (True, "0600", True, False),  # a secret in clear: 0600
    (True, "0644", True, True),
    (False, "", False, True),  # not there
])
def test_files_that_would_not_change_left_alone(secret, mode, same, written):
    load_collection_filters()
    task = TASKS["Write group_vars and host_vars"]
    path = "group_vars/cluster_a/main.yml"
    variables = write_vars(item={"path": path, "content": "a: 1\n", "secret": secret}, _vault=False)
    text = render(task["vars"]["_text"], **variables)
    assert text.startswith("# Written by community.cassandra.import_cluster for cluster_a")
    variables.update(_text=text, import_cluster_existing_text={path: text} if same else {},
                     import_cluster_existing_modes={path: mode} if mode else {})
    assert render("{{ %s }}" % task["when"], **variables) is written
    # a snippet (a template): the line in a Jinja comment, which renders nothing
    snippet = write_vars(item={"path": "group_vars/cluster_a/logback.xml.snippet.j2", "content": "<x/>\n",
                               "secret": False}, _vault=False)
    assert render(task["vars"]["_text"], **snippet) == render(task["ansible.builtin.copy"]["content"], **snippet) == \
        "{# Written by community.cassandra.import_cluster for cluster_a: the next import replaces it. Your own" \
        " settings: other files. #}\n<x/>\n"
    hosts = TASKS["Write the hosts file"]
    variables.update(_hosts_text=text, import_cluster_existing_text={"cluster_a.yml": text} if same else {},
                     import_cluster_existing_modes={"cluster_a.yml": mode} if mode else {})
    assert render("{{ %s }}" % hosts["when"], **variables) is not (mode == "0644" and same)  # (always 0644)


@pytest.mark.parametrize("stat, created", [
    ({"exists": True, "isdir": True, "mode": "0755"}, False),
    ({"exists": True, "isdir": True, "mode": "0700"}, True),  # file sets the mode
    ({"exists": False}, True),
    ({"exists": True, "isdir": False, "mode": "0644"}, True),  # a file there: file says so
    (None, True),  # not read
])
def test_dirs_there_left_alone(stat, created):
    task = TASKS["Create the dirs"]
    item = {"item": "host_vars/n1"} if stat is None else {"item": "host_vars/n1", "stat": stat}
    assert render("{{ %s }}" % task["when"], item=item) is created


def test_a_configured_inventory_not_read_is_said(tmp_path):
    # -i <node>, while ansible.cfg names an inventory on disk: its variables did not apply, the report's head says so
    configured = tmp_path / "inventories"
    (configured / "group_vars" / "all").mkdir(parents=True)

    def look(sources, default_list):
        variables = dict(_layout={"cluster_group": "prod"}, ansible_inventory_sources=sources, default_list=default_list)
        variables["_inventory_unread"] = render(WRITE_VARS["_inventory_unread"].replace(
            "lookup('ansible.builtin.config', 'DEFAULT_HOST_LIST')", "default_list"), **variables)
        return render(WRITE_VARS["_run_notes"], **variables)

    found = look(["node1,"], [str(configured)])
    assert found == [["the inventory of ansible.cfg (%s) was not read: this run had -i" % configured.resolve(),
                      "to import with its variables: run without -i, with -e cassandra_hosts=prod"]]
    assert look([str(configured)], [str(configured)]) == []  # read: nothing to say
    assert look([str(configured), "node1,"], [str(configured)]) == []
    assert look(["node1,"], [str(tmp_path / "absent")]) == []  # none on disk
    assert look(["node1,"], ["/etc/ansible/hosts"]) == []  # the stock default
    assert look([str(tmp_path)], [str(configured)]) == []  # another inventory of files: your choice
    assert WRITE_VARS["_report_args"]["run_notes"] == "{{ _run_notes }}"
    assert all(t.count("run_notes=_report_args.run_notes") for t in [WRITE_VARS["_report"],
                                                                     WRITE_VARS["_report_details"]])

.. _ansible_collections.community.cassandra.docsite.guide_runbook:

Taking over a cluster: the runbook
==================================

Seven steps take a running cluster into an inventory, give its nodes one value of each setting that differs, and
end with the nodes and the inventory in sync. Each step is a command or two. The screens below are real ones, from a
3-node test cluster (``demo_cluster``: ``dr-n1``, ``dr-n2``, ``dr-n3``), cut where it says ``(...)``.
On the change screens (drift, drift_fix, apply_config), a value too long for its column is shown whole under its
row, its row named (``now (group 2): <value>``), or in the line of the file under it.

Before you start, in the directory you run the playbooks from:

- an ``ansible.cfg`` with ``inventory = ./inventories`` (else add ``-i inventories`` to each command);
- a ``given.yml`` with one node of the cluster at least (the others are found in its ring) and how to reach it;
- ``git``: the inventory is kept in a git repository, so that each change is reviewed with ``git diff``.

Each screen starts with a verdict line. A stop says why and what to run: ``WAY OUT`` on drift_fix and apply_config,
``TODO`` (with ``To pass:`` under a failed self-check) on the import. Nothing on the nodes changes before step 6.

.. contents::
   :local:
   :depth: 1


1. See what the import would write
----------------------------------

::

   $ ansible-playbook -i given.yml community.cassandra.import_cluster --check

It reads every node (its packages, the running Cassandra, its config files) and writes nothing::

   IMPORT demo_cluster  2026-11-30 00:43 CET  3 nodes
     --check: inventory not written

     in sync with Ansible: yes
     (...)
     self-check passed
       every node read: its settings are in the inventory

**Read:** ``in sync with Ansible: yes`` and ``self-check passed``: the inventory it would write describes the nodes as
they are. DIFFERENT ON SOME NODES lists the settings the nodes do not share: step 4 deals with them. The import
says what it imported, nothing more: what deserves a look on the cluster itself is drift's (step 3).

**If it stops:** the screen says on which node and why; do its ``TODO`` (a node to reach, a login to give, or one of
the ``To pass:`` options under ``SELF-CHECK FAILED``), then this step again.


2. Import
---------

::

   $ ansible-playbook -i given.yml community.cassandra.import_cluster
   $ git init && git add inventories && git commit -m "import of demo_cluster"

The same screen, the inventory written: ``inventories/demo_cluster.yml`` (the hosts), ``group_vars/demo_cluster*/``
(``demo_cluster/``: what most nodes have; ``demo_cluster_<dc>/`` and ``demo_cluster_<dc>_<rack>/``: each DC's and
rack's) and ``host_vars/<node>/`` (what one node has of its own). Commit it: every later step is reviewed against
this commit.

**Read:** WHAT TO DO NEXT, at the end. Its ``apply_config --check --diff`` is step 6; its ``topology --check`` says
the ring and the keyspaces match the inventory (expected: nothing to do).


3. Look at the differences: drift
---------------------------------

::

   $ ansible-playbook community.cassandra.drift

drift changes nothing. It compares the nodes with the inventory, then the nodes with each other::

   DRIFT  demo_cluster  3 nodes  not in sync

   NOT IN SYNC  3 nodes differ from the inventory
     dr-n1..dr-n3  cassandra.yaml, cassandra-env.sh, jvm-server.options,
                   jvm11-server.options, jvm17-server.options,
                   cassandra-rackdc.properties, logback.xml; no restart
     (...)

   BETWEEN NODES  demo_cluster  2 settings differ in the inventory

     variable / line in the file     group 1  group 2

     cassandra_log_jmx_configurator  true     false (default)
       <jmxConfigurator />

     cassandra_log_pattern           (below)  (below) (default)
       group 1: %-5level [%thread] %date{ISO8601} %F:%L - %msg%n
       group 2: %-5level [%thread] %date{"yyyy-MM-dd'T'HH:mm:ss,SSS", UTC} %F:%L -
                %msg%n
       <pattern>{{ cassandra_log_pattern }}</pattern>

     group 1 (2)   dc1/rack1   dr-n1  dr-n3
     group 2 (1)   dc1/rack1   dr-n2

     where it is set:
       grep -Rnw cassandra_log_jmx_configurator inventories
       grep -Rnw cassandra_log_pattern inventories
     (...)

   WORTH A LOOK  demo_cluster  3 findings

     heap 512M (cassandra_heap_size)
       nodes:   all (3 nodes)
       why:     too small, Cassandra needs 2G to 31G (at most half the RAM, under
                32G)
       to do:   set cassandra_heap_size, then apply_config (nodes added later get
                it too)
       id:      heap_size
     (...)
     transparent huge pages enabled madvise
       nodes:   all (3 nodes)
       why:     Cassandra wants them off (never), as cassandra_linux sets them
       to do:   the inventory leaves it to the kernel
                (cassandra_linux_thp_enabled: kernel)
                to change it: cassandra_linux_thp_enabled: never, then
                apply_config
       id:      thp

     to keep a finding as it is: add its id to cassandra_settings_kept_on_purpose

   OFF STOCK  demo_cluster
     19 inventory settings not at the default (in the report)

   NEXT
     give the nodes one value, in the inventory (what it would write):
       ansible-playbook community.cassandra.drift_fix --check
     the cluster's health, live:
       ansible-playbook community.cassandra.health_check

**Read:**

- NOT IN SYNC right after an import is expected: the first ``apply_config`` adds the role's header line to each file
  (a comment, no setting changes, ``no restart``). Step 6 does it.
- BETWEEN NODES: one row per setting, one column per group of nodes; the groups are listed under the table, by DC
  and rack. A value too long for its column is ``(below)``: in full under its row, after its group.
  ``(default)``: the collection's default.
- WORTH A LOOK: what works but deserves a look, on the settings and on what the nodes run (THP, the data disks'
  read-ahead, the unit's restart policy, Medusa). Each finding says why and what to do; one kept on purpose goes in
  ``cassandra_settings_kept_on_purpose`` by its id. The import does not say these: it says what it imported.
- NEXT names ``drift_fix`` when a setting that differs is one it may align.

**Not every difference is a mistake.** A heap sized for a bigger machine, a node being upgraded: leave them as they
are. drift_fix leaves those to you anyway (step 4).


Find a setting
--------------

You know the ``cassandra.yaml`` key; the role's template shows the variable that sets it (and, for a setting
commented out in the stock file, the stock line). The role's defaults give its default; ``grep`` then finds it in
the inventory (``<collections path>``: the ``# .../ansible_collections`` line that
``ansible-galaxy collection list community.cassandra`` prints above the version you run)::

   $ R=<collections path>/community/cassandra/roles/cassandra_config
   $ grep -n -B1 -A3 'file_cache_size:' $R/templates/5.0/cassandra.yaml.j2
   806-{% if cassandra_file_cache_size %}
   807:file_cache_size: {{ cassandra_file_cache_size }}
   808-{% else %}
   809:# file_cache_size: 512MiB
   810-{% endif %}
   (...)
   $ grep -n '^cassandra_file_cache_size:' $R/defaults/main.yml
   237:cassandra_file_cache_size: ""  # e.g. 512MiB
   $ grep -Rnw cassandra_file_cache_size inventories

Use the series directory of your cluster (``4.0``, ``4.1`` or ``5.0``). A key no variable covers goes in
``cassandra_extra_settings`` (``<key>: <value>`` under it, in the cluster's ``group_vars``).
``ansible-playbook community.cassandra.help -e help_write=true`` writes ``inventories/RUNBOOK.md`` with the same
commands and your paths; commit it (drift_fix warns about a file not in git).


4. Align the inventory: drift_fix
---------------------------------

::

   $ ansible-playbook community.cassandra.drift_fix --check
   $ ansible-playbook community.cassandra.drift_fix

drift_fix edits the inventory's files, never a node. Run it with ``--check`` first: it shows what it would write::

   DRIFT FIX  demo_cluster  --check: nothing written

   WOULD ALIGN  2 settings on the value most nodes have

     variable / line in the file     now                inventory  nodes

     cassandra_log_jmx_configurator  false (default)    true       group 2
       <jmxConfigurator />

     cassandra_log_pattern           (below) (default)  (below)    group 2
       now (group 2): %-5level [%thread] %date{"yyyy-MM-dd'T'HH:mm:ss,SSS", UTC}
                      %F:%L - %msg%n
       inventory (group 2): %-5level [%thread] %date{ISO8601} %F:%L - %msg%n
       <pattern>{{ cassandra_log_pattern }}</pattern>

     group 1 (2)   dc1/rack1   dr-n1  dr-n3
     group 2 (1)   dc1/rack1   dr-n2
     (...)

   WOULD WRITE  3 files of the inventory, never a node

     group_vars/demo_cluster/main.yml   2 variables set
     host_vars/dr-n1/main.yml           2 variables taken out, file removed (only
                                        import_cluster's comments were left)
     host_vars/dr-n3/main.yml           2 variables taken out, file removed (only
                                        import_cluster's comments were left)

     the edits line by line: --diff, and the report

   NEXT
     write it (the same command without --check):
       ansible-playbook community.cassandra.drift_fix
     then, what apply_config would change on the nodes:
       ansible-playbook community.cassandra.apply_config --check --diff

**Read:** ``now`` is what these nodes have in the inventory today, ``inventory`` what they will have once it is
written, ``nodes`` the nodes that change (here ``group 2``: ``dr-n2``; group numbers as drift's). Then run
it without ``--check``: the screen says ``ALIGNED`` and ``WRITTEN``.

Before it writes anything, Ansible itself checks the edits: drift_fix reads the inventory again from a copy with the
edits made, and writes nothing unless the only values that change are these settings, on this cluster's hosts.

**LEFT AS THEY ARE** lists what drift_fix does not align, each with its reason and its ``grep``: a tie, a secret, a
template (``{{ }}``), a vaulted file, a value set where drift_fix edits nothing (a hosts file, a group other clusters
read), a version, a data move, a cluster-wide switch, the sizes of a machine. Edit those by hand if they should be
aligned, or leave them.

**If it stops** (``REFUSED  drift_fix ... nothing was written``): the lines under ``what stops it`` say which file or
value; its ``WAY OUT`` gives the ``grep`` of each setting, to edit by hand. A file changed while it ran: run it again.


5. Review the edits
-------------------

::

   $ git diff
   $ git add -A inventories && git commit -m "drift_fix: one value per setting"

Here the value most nodes had moves up to the cluster's ``group_vars``, into the block the import writes it in, and
the two ``host_vars`` files left with the import's comments only are removed (as the next import would)::

   --- a/inventories/group_vars/demo_cluster/main.yml
   +++ b/inventories/group_vars/demo_cluster/main.yml
   @@ -31,6 +31,8 @@ cassandra_heap_newsize: 128M

    # Logging (logback.xml)
    cassandra_log_console: true
   +cassandra_log_jmx_configurator: true
   +cassandra_log_pattern: '%-5level [%thread] %date{ISO8601} %F:%L - %msg%n'

    # OS tuning (found on the nodes, for the nodes added later)
   --- a/inventories/host_vars/dr-n1/main.yml
   +++ /dev/null
   @@ -1,4 +0,0 @@
   -# Written by community.cassandra.import_cluster for demo_cluster: (...)
   -# Logging (logback.xml)
   -cassandra_log_jmx_configurator: true
   -cassandra_log_pattern: '%-5level [%thread] %date{ISO8601} %F:%L - %msg%n'
   (the same for dr-n3)

Not happy with an edit: ``git checkout -- inventories`` (and ``git status``: a file drift_fix created is
new, remove it) then edit by hand.


6. Apply to the nodes
---------------------

::

   $ ansible-playbook community.cassandra.apply_config --check
   $ ansible-playbook community.cassandra.apply_config

``--check`` changes nothing and says what the real run would do, node by node, restart or not::

   CHECK  apply_config  demo_cluster  3 would apply  3m25s
     nothing was changed (--check)

   WOULD CHANGE  demo_cluster  7 items  3 nodes
     (...)
     logback.xml
       header "# Managed by Ansible"   absent   added      group 1

       cassandra_log_jmx_configurator  false    true       group 2
         + <jmxConfigurator />

       cassandra_log_pattern           (below)  (below)    group 2
         - <pattern>%-5level [%thread] %date{ISO8601} %F:%L - %msg%n</pattern>
         + <pattern>%-5level [%thread] %date{"yyyy-MM-dd'T'HH:mm:ss,SSS", UTC}
           %F:%L - %msg%n</pattern>
     (...)

   WHAT HAPPENS
     at once: all 3 nodes
     dr-n1, dr-n3  would apply, no restart (the role's header line added: a
                   comment, no setting changes)
     dr-n2         would apply, no restart (logback rereads logback.xml: its
                   scan; the role's header line added: a comment, no setting
                   changes)

**Read:** WHAT HAPPENS: which nodes change, at once or one at a time, and whether a node restarts. ``--diff`` adds
each file's lines; the full diff is always in the report. Then the real run shows each file's lines too (at most 3
diffs a file, 20 lines each, the biggest groups of nodes first; ``full diff:`` names the file with all of them) and
asks before it changes anything (the line above the question names the cluster): answer ``yes``. The table's group numbers are this
screen's own (here ``group 2`` is ``dr-n2``): read the groups under the table.

The real run's first lines give the resume line: interrupted after a node started (Ctrl+C, a lost connection), run
the same command with ``-e cassandra_rolling_resume=true``.

**If it stops:** its ``WAY OUT`` says what to do; nothing was changed on the node it names.


7. Check: in sync
-----------------

::

   $ ansible-playbook community.cassandra.drift
   $ ansible-playbook community.cassandra.import_cluster -e import_force=true --check --diff

drift now says ``in sync`` and BETWEEN NODES has no setting left (or only those you chose to keep). The import
reads the cluster again (``-e import_force=true``: over the inventory it wrote, ``--check``: writing nothing) and
says ``unchanged:`` for its files: the inventory is what it would write. Warnings that apply_config prints
(a seed count) and drift's WORTH A LOOK (a heap setting) stay until you act on them; they do not change ``in sync``.

Keep doing it: drift after any hand change on a node, and before any change of the inventory.

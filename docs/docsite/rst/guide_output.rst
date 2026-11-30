.. _ansible_collections.community.cassandra.docsite.guide_output:

Operator output
===============

What the playbooks print, and how a playbook prints it. The text comes from
``plugins/plugin_utils/cassandra_output.py`` (filters in ``plugins/filter/cassandra_output.py``): every block is
written once there, a playbook only fills it. The texts of one operation each (the prepare of new nodes, the TODO
after a removal, the seed rule) are in ``plugins/plugin_utils/cassandra_operation_texts.py``, the secret rule and the
masking (``****``) in ``plugins/plugin_utils/cassandra_secrets.py``.

Conventions
-----------

- **The first line says where we are.** A run starts with the cluster, its nodes, its datacenters and the running
  version (``prod  5 nodes  1 DC (dc1)  Cassandra 5.0.9``, the version once a node was read; more than 3
  datacenters: their count), once. A plan starts with the operation in capitals and what it does to whom, where
  (``ADD NODE  node4, node5 into dc1 of prod``); the end of a run with its verdict: ``DONE``, ``STOPPED`` (the run
  stopped on purpose), ``FAILED`` (a task failed), ``REFUSED``, ``CHECK``, ``HEALTHY``, ``NOT HEALTHY``, then the
  operation and the cluster. One meaning per word, everywhere.
- **One fact per line**, no prose: the documentation explains, the output states.
- **Setting-centric**, grouped: ``setting: value   nodes``, ``all`` when every node agrees, a line per other
  value, ``← differs`` on the minority ones. Secrets are always shown as ``****``. Several settings share one
  column each for the names, the values and the nodes (``settings_lines``): ``apply_config``'s differences::

    cassandra.yaml
      max_hint_window:  3h                            node1..node3, node5
                        6h                            node4                 ← differs
- **Node lists** are short: ``node1..node5, node7`` (a range from 3 consecutive names, 2 names listed, a gap breaks
  the range), ``6 nodes:`` first when there are more than 5. Files and ``-v`` give every name; ``--limit`` in a
  command always lists every host. From 12 nodes on, ``apply_config``'s differences define ``NODE GROUPS`` first
  (the nodes that are always in the same lists, 3 or more: ``G1 = db11..db16, db21..db26 (12 nodes)``), then a
  row says ``all``, ``G1``, ``G1 + db074`` or ``all except db111``. The import's report says a node list in its
  shortest exact form by the DCs and racks, with its count: ``all (12 nodes)``, ``dc1 - n3 + n9 (6 nodes)``;
  its DETAILS name every node. A dict value is a row per sub-key
  (``cassandra_extra_settings.sstable.selected_format``). A long value or node list goes on under its column (a
  name is never cut), the import screen fits the terminal.
- **Sizes, rates, durations** in one format: ``41.2 GiB``, ``89 MiB/s``, ``9m20s`` (never ``0.0 GiB`` for a
  non-zero size). A done/total pair says the unit once, the one the total reads in: ``305.1/329.8 MiB``,
  ``<0.1/100.0 GiB``; done is never shown above the total.
- **Plans** (``cassandra_screen``, the ``plan`` of topology): the title, one or two lines saying how, the node table
  (two-space columns) and its notes, then the ``WARNING`` lines together, just above the question, which says the
  same thing as the title and ends the prompt line with ``:``. ``cassandra_screen`` wraps them at 79 columns (a row
  of the node table stays whole)::

    ADD NODE  node4, node5 into dc1 of prod
      one node at a time; each streams its share of the data, progress every 30s,
        stop after 30m without progress

      node4  10.0.0.4  dc1 / rack1  about 404.5 KiB to stream
      node5  10.0.0.5  dc1 / rack1  about 404.5 KiB to stream
      afterwards: Cassandra 5.0.9, Java 17 (package), Medusa off

    WARNING  node4: -XX:-UseBiasedLocking is not known to Java 17: the JVM would
             not start
    WARNING  not inside tmux or screen: if this SSH session drops, the run stops
             (the operation itself goes on, unwatched; run it inside tmux or
             screen)

    Cluster: prod
    Add node4, node5 into dc1? Answer yes or no:

  The cluster's posture (no authentication on a reachable address, the heap, a failure policy ``ignore``...) is not
  the operation's business: ``health_check`` says it, in its ``SETTINGS TO REVIEW`` block, and ``drift`` in its
  ``WORTH A LOOK`` section (with what the nodes run beside their settings: THP, the read-ahead...). Nor is it
  ``import_cluster``'s: the import says what it imported.
- **Warnings**: one style, ``WARNING  what`` (the keyword first, two spaces, as the verdict words), two lines at
  most, the second under the text with the way out; each one said once per run, where it is decided (a plan's
  warnings not again in its recap, which says how many are above: ``3 warnings in the plan above (node2, node3).``).
- **Phases**: one line per major phase, ending with ``...`` (cyan under the ops callback: its option
  ``progress_color``), e.g. ``Checking the cluster (3 nodes; adding node4, node5)...`` (the members: not the nodes
  being added or reset, nor those marked absent), ``Preparing the new nodes (node5, node6)...``, ``Starting node5 and waiting for its
  bootstrap...``, ``Decommissioning node3...``, ``Waiting for every node to be UN...``. Their
  words are in one place (``PHASES`` in ``plugins/plugin_utils/cassandra_output.py``, filter
  ``community.cassandra.cassandra_phase``); ``--check`` says the reading phases only. A restart or a reboot has no
  phase line: its wait line says it.
- **Steps** (apply_config): a phase line whose task also sets ``cassandra_output_step: true`` is a step of the
  run, until the next phase line, plan, screen, recap or play (a question hides its line until the next task).
  Under the ops callback, on a terminal, its line stays under the output while it goes on, with the tasks it has
  done and the time since it started, rewritten in place (``Comparing the config with the inventory (24
  nodes)...  task 37  1m12s``; no total: the tasks a run includes depend on each node); once over, ``...  312 tasks
  done in 4m12s`` (its phase line alone under a second). A message printed meanwhile goes above that line. In a log or a
  pipe: the phase line when it starts, a line with the count at a result 5 minutes or more after the last one,
  ``...  312 tasks  done in 4m12s`` once over, from 1 s on (a terminal run's ``log_path`` file the same, without the
  count lines). The count
  and the time move at each task and each result: a long task with no result yet leaves them as they are. A step
  stopped by an error or a progress line says no time (its phase line alone, as without a step). apply_config's
  steps: ``Checking the cluster (24 nodes)...``, ``Comparing the config with the inventory (24 nodes)...``, under
  ``--check`` ``Checking the cluster from each node (24 nodes)...``; in a real run, after the question,
  ``Applying the OS settings (3 nodes)...``, ``Writing the config (node1, node2)...`` (the nodes not restarted),
  ``Staging the config of the nodes to restart (22 nodes)...``, then the restarts' own lines.
- **Prepare of new nodes** (add_node, replace_node, add_datacenter, create_cluster): after its phase line, one line
  per group of nodes with the same outcome, the steps in short words, in the progress colour (past 79 columns, a
  line goes on under its steps, cut between two steps or two seeds)::

    node4  prepared  repository, cassandra 5.0.9, java 17.0.12,
                     os tuning (2 changes), config (3 files), seeds 10.0.0.1,
                     10.0.0.2
    node5  prepared  repository, cassandra 5.0.9, java 17.0.12, os tuning,
                     config (3 files), seeds 10.0.0.1, 10.0.0.2

  ``would prepare`` under ``--check`` (``prepare_lines``, filter ``community.cassandra.cassandra_prepare_lines``,
  from each role's change report: the lists per role and node with ``-v`` or in ``cassandra_change_report_dir``).
  The data disks' summary follows only when something was set, a line to act on (not tuned yet, a restart to take it), a warning, or with ``-v``.
- **Progress**: one line per node while the run goes (``[i/n] node  operation``, two spaces after the node), the
  nodes at the other end under it after one blank line, in aligned columns (as many as fit in the terminal, 4 at
  most; here 100 columns), by name; under the ops callback the node's lines are rewritten in place on a terminal
  (one line every 5 minutes and at each change of state in a log), and frozen into one line when the node is
  done::

    [1/2] node5  bootstrap  JOINING  [#####-----]  52%  52.2/100.0 GiB  89 MiB/s  ETA 13:33 (9m)  10m

          from node1  18.0/34.0 GiB   52%   from node3  21.1/40.0 GiB   53%   from node4  13.1/26.0 GiB   50%

    [1/2] node2  bootstrapped  NORMAL  100.0 GiB in 19m02s  avg 89 MiB/s
    [1/2] node4  decommissioned  53.2 GiB in 12m40s  avg 72 MiB/s

  A problem replaces the speed on the main line (``STALLED 6m/30m``) and only the peer in cause is detailed under
  it (``from node3  13.4/33.0 GiB  41%  nothing for 6m    (node1, node2 done)``). The waits without streams (a
  restart, a config written) are the same single line: ``[2/5] node2  restart  waiting  node4 is DN, waiting for
  it to come back  9m52s/10m``, then ``[1/5] node1  restarted  NORMAL after 30s  1m50s``: the step took 1m50s from
  its start to NORMAL, the time the recap and a stop's table give that node too (a node that reached NORMAL and
  then failed, a check after it, shows its whole step's time in the table).

  Above 30 of them (a node streaming both ways counts twice), one line sums them up: the ones done, the ones
  keeping up and their average, the stalled ones, the ones behind (below half the average of all the ones not
  done, once that is 10%) and the 3 slowest (as many as fit); only the stalled ones and the ones behind are
  detailed under it, 12 at most (the others counted, ``+13 more: 8 STALLED, 5 behind``)::

    [1/1] node3  decommission  LEAVING  [####------]  43%  282.2/648.0 GiB  410 MiB/s  ETA 16:01 (15m)  2h10m

          90 peers: 87 ok (avg 44%), 1 STALLED, 2 behind; slowest: node5 0% STALLED, node31 12%
          to node5   0.0/7.2 GiB   0% STALLED   to node31  0.9/7.2 GiB  12%
          to node44  0.9/7.2 GiB  12%

  A check every 10 s for the first 5 minutes, then every 30 s; after a minute without progress the line says it,
  as progress (``no progress for 3m``), and after ``cassandra_stream_stall_warn_time`` (5 min) as an error
  (``STALLED 6m/30m``: the time without progress and the limit, ``cassandra_stream_stall_time``). On a node that
  receives (bootstrap, replace, rebuild), the growth of its used disk space counts as progress
  (``receiving (disk +3.2 GiB in 5m)``: a whole SSTable is counted in netstats once sent).

  The rewrite needs a terminal: through a pipe (``ansible-playbook ... | tee run.log``), in a log file or under
  cron, a node gets one line at its first check, one at each change of state (streams starting, STALLED, done, FAILED)
  and one every 5 minutes, so the log stays readable and greppable. A warning Ansible prints from a worker while a
  node's block is live on a terminal can be overwritten by the next rewrite; the log file keeps it.

- **Recap**: the verdict with the counts and the duration (``DONE  rolling_restart  prod  5 restarted  11m30s``),
  the nodes grouped by identical outcome (``node1..node5  restarted  in 1m49s..1m58s each``), a line of its own for a
  node more than 50% slower than the median, a failed or a skipped one, with the reason. ``--check`` says
  ``would ...`` and ends the verdict with ``nothing was changed``. No cluster line at the end. The titles, the
  questions and the recaps name the cluster by its inventory group (``prod``), as the run's first line and
  ``-e cassandra_hosts`` do.
- **Next**: what is left to do after a run that went well, under ``NEXT``, with its command::

    NEXT  once the cluster is fine, clean up the nodes that handed data over (dc1:
      the whole datacenter):
      ansible-playbook community.cassandra.cleanup --limit node1,node2,node3,node4 -e cassandra_cleanup_mode=sequential -e cassandra_cleanup_jobs=2

- **Stop**: a run that stops at a node ends with one block (``cassandra_stop_block``), 79 columns at most: the
  verdict first, the cause under it (``Why:``, one fact per line), the nodes' table with what was done to each, then
  the way out, last, in numbered steps with the command to copy (cut between its arguments, ``\`` at the end of each
  line but the last). A node down that several nodes see is said once, with all of them. What to do if that node
  is lost for good comes in a block of its own, after the way out, with the conditions its playbooks set::

    STOPPED  rolling_restart  prod  at node2
      Why:  node4 (10.0.0.4, r1) is DN, seen from node1 and node2
            waited 10m29s (cassandra_service_health_timeout: 600s)
      node1         restarted    in 1m50s
      node2         restarted; cluster health check failed
      node3..node5  not touched

    WAY OUT
      1. bring node4 back to UN (its host and/or Cassandra)
      2. resume (node2 restarts again):
         ansible-playbook community.cassandra.rolling_restart \
           -e cassandra_hosts=prod -e cassandra_rolling_resume=true
         progress: .cassandra_progress/rolling_restart-prod.done

    IF node4 IS LOST FOR GOOD
      replace it: NEW_NODE (a blank host) in prod, node4 out of the inventory
      (a seed: out of cassandra_seeds first, with change_seeds)
        ansible-playbook community.cassandra.replace_node -e cassandra_hosts=prod \
          -e cassandra_target_nodes=NEW_NODE -e cassandra_replace_address=10.0.0.4
      last resort, no replacement: node4 out of the inventory first; the other
      replicas rebuild its data (removenode)
        ansible-playbook community.cassandra.remove_dead_node \
          -e cassandra_hosts=prod -e cassandra_target_nodes=10.0.0.4

  ``STOPPED`` when the run stopped on purpose (one of its checks, whose message carries its ``WAY OUT`` line),
  ``FAILED`` when a task failed (the way out is then the resume). The row of the node it stopped at says how far its
  action went: ``restarted`` only once the node was seen ``NORMAL`` again (``restart run, not waited for`` when
  ``cassandra_service_wait_for_normal`` is false), ``restart started, not finished``, or ``not touched``; under
  ``--check``, ``nothing changed (--check)``. The progress file's path goes under the command only when it matters
  (a resume).
- **apply_config differences**: one table, per file, the setting, its change ``from -> to``, the nodes that change
  last; the owner and the mode of a file are two settings::

    cassandra.yaml      auto_bootstrap  false (not in the inventory)  node2
                        mode            0644 -> 0640                  node3
    cassandra-env.sh    owner           root:root -> root:cassandra   node4
    jvm-server.options  CICompilerCount 3 -> 2                        node1

  When a row does not fit in the terminal, every row puts its nodes on the next line, under the changes' column
  (under the settings' when they do not fit there either). Then what each node gets: ``node1  write, no restart
  (owner or mode only, read at start)``, ``node2  write +
  restart``, ``node5  up to date``.
- **TODO**: several things left to do after a run that went well, numbered, each with its full command, ready to
  paste (``-i`` and ``-e cassandra_hosts`` only when the run needed them). An item's text within 79 columns, its
  next lines under it; its command whole, on its line. An inventory change is followed by its commit only when the
  inventory is in a git work tree. One thing alone is a ``NEXT`` (above), never a TODO of one item; the import report is the exception: its
  ``TODO`` section keeps its numbered list, even of one step (the report's head counts its steps).
- **One label per kind**: ``WAY OUT`` for what to do after a stop or a refusal (one action on its line, several
  numbered under it), ``NEXT`` for one action after a run that went well, ``TODO`` for several; ``NOTHING TO DO``
  is a verdict, not a list.
- The marker ``←`` points at what needs a look (``← down``, ``← differs``, ``← slow``).
- **Status** (the ``status`` playbook): the verdict first, alone on its line, then the cluster, the node the ring
  is seen from (the node ``nodetool status`` ran on) and when (the controller's clock when it answered, with its time
  zone), and whether the ring and the inventory match; per datacenter the ``nodetool status`` table, each node by its
  inventory name first, and a summary table of its racks and the datacenter; then where the ring and the inventory
  differ, blank lines between the blocks. A table wider than the terminal has its Host IDs cut to their first 8
  characters, and a line says where they are whole (``-e cassandra_status_raw=true``: nodetool's own output)::

    1 NODE DOWN: node1 (dc1/rack3)
      my_cluster  seen from node3 at 2026-11-16 14:02 CET
      ring and inventory: the same 5 nodes

    Datacenter: dc1

     Node   --  Address   Load      Tokens  Owns   Host ID      Rack
     node5  UN  10.0.0.9  6.88 GiB  16      28.0%  1c7a52d0...  rack2
     node1  DN  10.0.0.5  5.25 GiB  16      22.5%  1e96f0b3...  rack3  ← down
     ...

      rack1   1 node    1 up           load  5.0 GiB
      rack2   2 nodes   2 up           load  9.1 GiB
      rack3   2 nodes   1 up, 1 down   load  9.1 GiB
      dc1     5 nodes   4 up, 1 down   load 23.2 GiB

    Host IDs shortened; full: -e cassandra_status_raw=true

  The verdict: ``ALL 5 NODES UP`` (green under the ops callback), or ``1 NODE DOWN: ...`` (red); then, after
  ``—``, the nodes joining, leaving or moving (``ALL 6 NODES UP — 1 JOINING: node6``, yellow). Under it, a second
  line ``WARNING  ring and inventory differ`` (the warning colour) when a host of the run is missing from the ring,
  or a ring node is unknown to the inventory or marked absent (not a ring node that is another host of the inventory, as under
  ``--limit``); the lines below say which. The ops callback puts the verdict (with its lines) between two heavy
  rules, the tables under them, a heavy rule under the tables, and colours the table rows by the node's state: down red, joining, leaving or moving yellow.

Where a node stands
-------------------

Every operation that adds, empties or replaces a node decides from one reading of where the node stands
(``roles/cassandra_operation/tasks/node_standing.yml``, the filter ``community.cassandra.cassandra_node_standing``),
read once per step (each deciding play reads the node again): whether Cassandra runs there (its JVM, or the
``cassandra`` unit active), the ring the other nodes of the cluster see (each running node reads its own, all at
once, in the preflight; for a node holding data, a node alone in its ring does not stand for the cluster while
others did not answer or were stopped), what its Cassandra directories hold (the data directories its config uses are the inventory's and the live ``cassandra.yaml``'s; a
system keyspace left in the package's default directory that its config does not use is not the node's: said,
left as it is), the cluster its live ``cassandra.yaml`` names, and the mark ``add_node`` leaves on a node while it
bootstraps. The output gives the state in its words, with the reasons::

    node7 (dc1/rack_b): holds 12.0 GiB of cluster 'my_cluster' (keyspaces shop), not in the ring, stopped
      — a former member of this cluster: the writes only it holds would be lost if wiped

.. list-table::
   :header-rows: 1
   :widths: 14 34 24 14 14

   * - state
     - its words
     - ``add_node``, ``topology``
     - ``reset_node``
     - ``replace_node``
   * - ``blank``
     - blank: nothing in its Cassandra directories, Cassandra stopped, not in the ring
     - added
     - nothing to delete (kept from starting at boot); refused when no node of the cluster answers UN
     - replaces
   * - ``failed_bootstrap``
     - never joined: data of this cluster or of the package's stock config, no user keyspace but those of a bootstrap add_node started there; not in the ring, Cassandra stopped
     - emptied, then added (``-e cassandra_add_node_reset=false``: refused)
     - emptied
     - emptied first with ``-e cassandra_replace_node_reset=true``, else refused
   * - ``former_member``
     - former member: this cluster's keyspaces on disk, not in the ring, Cassandra stopped
     - refused; ``-e cassandra_add_node_reset=true``: emptied, then added
     - emptied
     - emptied first with ``-e cassandra_replace_node_reset=true``, else refused
   * - ``unidentified_data``
     - data not known to be this cluster's (no readable cassandra.yaml, user keyspaces or other nodes met under the stock cluster name, keyspaces this cluster does not have or could not be read); not in the ring, Cassandra stopped
     - refused, what it holds said
     - emptied
     - emptied first with ``-e cassandra_replace_node_reset=true``, else refused
   * - ``other_cluster``
     - another cluster's node: its cassandra.yaml names another cluster, or Cassandra runs there in another ring
     - refused
     - refused
     - refused
   * - ``running_outside_ring``
     - Cassandra running alone, outside the cluster's ring
     - refused: stop Cassandra first
     - stopped, then emptied
     - emptied first with ``-e cassandra_replace_node_reset=true``, else refused
   * - ``member``
     - in the ring, up (UN), under its own host ID
     - not added again (joined)
     - refused
     - refused
   * - ``member_joining``
     - joining: UJ in the ring under its own host ID, a bootstrap running
     - its bootstrap waited for again
     - refused
     - refused
   * - ``member_down``
     - in the ring, down (DN): Cassandra stopped there
     - refused: start it
     - refused
     - refused
   * - ``member_busy``
     - in the ring, leaving or moving (UL, UM), or joining (UJ) without its host ID or system keyspace read here
     - refused: wait until UN
     - refused
     - refused
   * - ``dead_address``
     - a dead node (DN) of the ring has its address, and it holds no system keyspace
     - refused: run replace_node
     - refused
     - refused
   * - ``address_conflict``
     - the ring has another node at its address (another host ID, or this one does not answer)
     - refused
     - refused
     - refused
   * - ``unknown``
     - can't be told: something needed could not be read or checked
     - refused, what could not be read said
     - refused
     - refused

``cassandra_config`` (``cassandra_config_confirm: auto``) asks before changing a file of a node that is not blank,
and keeps the identity (cluster name, tokens, dc and rack) such a node started with. Run on its own (``apply_config``,
a role in your play), it reads the node itself and, as a precaution, also counts a system keyspace left in a usual
place its config does not use (the package's default directory, a tarball's ``data/data``, a path its live
``cassandra.yaml`` names); on a node the operation checked and asked about itself (``add_node``, ``topology``,
``replace_node``, ``create_cluster`` after its reset) it asks nothing, only its own data directories and a running
Cassandra count there. ``create_cluster`` makes a
new cluster (``cassandra_storage_compatibility_mode`` may be left out of a 5.0 one) only when every node of the
group is blank, with no system keyspace left in the package's default directory either. ``import_cluster``
reports a ring node it could not read in the same words (``in the ring, down (DN): Cassandra stopped there``).

One word per meaning, in the output:

- **blank**: nothing in its Cassandra directories, Cassandra stopped (and, as a state, not in the ring); **not
  blank** says why (``/var/lib/cassandra/data/system``, ``Cassandra is running``, what could not be read).
- **in the ring**: a node of the cluster that is up and normal (UN) lists it (``node1 sees 10.0.0.7 in its ring
  (DN, host ID ...)``); **member**: in the ring under its own host ID; **in the group**: in the cluster's
  inventory group, said as such.
- **never joined** (``failed_bootstrap``), **former member** (``former_member``): its data on disk, not in the
  ring.
- **joining**: UJ, a bootstrap running; **joined**: ``add_node`` found it in the ring already (a bootstrap that
  went through). A node back after a restart is up (Mode NORMAL), never "joined".
- **Cassandra running** / **Cassandra stopped**: on that node (its JVM, or its unit); **down** (DN): as the ring
  sees it.

Printing a message
------------------

A task is an operator message when its own ``vars`` set ``cassandra_output: true`` (a literal true, on the task
itself). Its ``msg`` is a list of lines (or one string with newlines). Cluster-wide messages run once:

.. code-block:: yaml

    - name: Say what is checked
      ansible.builtin.debug:
        msg: "{{ 'check_leaving' | community.cassandra.cassandra_phase(ansible_play_hosts_all) }}"
      run_once: true
      vars:
        cassandra_output: true

A verdict that also fails the run (scheduling) is a marked ``assert`` with ``quiet: false``, the same lines as
``success_msg`` and ``fail_msg``:

.. code-block:: yaml

    - name: Report
      ansible.builtin.assert:
        that: report.healthy
        success_msg: "{{ report.lines }}"
        fail_msg: "{{ report.lines }}"
        quiet: false
      run_once: true
      vars:
        cassandra_output: true

A play of your own on the nodes with a ``run_once`` task gathers facts first, or gives each node its own facts
before that task, as the collection's playbooks do (first, a cacheable ``set_fact`` without ``run_once``, tagged
``always``): on ansible-core 2.21 (and the 2.22 pre-releases), when a node's first facts come from a ``run_once``
task, the nodes share them from then on, and the facts gathered after on one node go to all of them
(ansible/ansible#87148). The first node play of each playbook stops when nodes share their facts already (a play
before it in the same run). ``--start-at-task`` and ``--skip-tags always`` skip that first task.

The ``community.cassandra.ops`` stdout callback prints:

- the ``msg`` of a marked task that succeeds (each loop item, handlers too); a marked ``assert`` that passes
  prints its ``success_msg``, nothing without one;
- the ``msg`` of a marked ``assert`` or ``fail`` that fails, as it is (no task header): in red, or coloured by its
  lines when it is a block of its own (``REFUSED  ...``, ``FAILED  ...``, ``SELF-CHECK FAILED ...``); once for a
  ``run_once`` task that runs again with the same ``msg`` (a rescue some hosts reach later). A marked task that
  fails on its own template (the error core gives instead of its ``msg``) is printed as the default callback does;
- every other failure as the default callback does (the task name, the host, the message, stdout and stderr), a
  failed loop item too; a failure the task ignores (``ignore_errors``) is not printed, one the playbook handles (a
  task of a block with a ``rescue``) is one line, its host, task and the first line of its message (nothing when
  the block sets ``cassandra_output_rescued``);
- an unreachable host on one line (``UNREACHABLE  node3  <the first sentence of the error>``), the command that
  shows all of the error under it (``ansible node3 -m ping -vvv``);
- the questions (``pause``), and the diffs under ``--diff``;
- nothing else: no task headers, no ``ok``, ``changed`` or ``skipping`` lines, no retries, no recap.

The output goes by blocks, one blank line between two, never two in a row. A task whose own ``vars`` set
``cassandra_output_gap: true`` (a literal, like ``cassandra_output``) starts a block: a blank line before the next
message (on a message itself, before its own lines; on a question, a ``pause``, above it). The plans, the start of
each progress wait, the recaps, the TODO lists and the questions set it. A blank line also follows each answer,
shown again (``pause`` clears it), and each phase line. A rule has a blank line above and under it, so text never
touches it.

Inside a plan, a screen or a recap, an empty line ``""`` separates two blocks; the
paragraphs of one block (each fact, the items of a TODO that span several
lines) are separated by ``PARAGRAPH`` (``plugins/plugin_utils/cassandra_output.py``, a line with only a space),
printed as a blank line. Under the default callback (``callback_result_format = yaml``) both show as blank lines in
a text message.

The help playbook's message also sets ``cassandra_output_help: true``: its lines (``flow`` in
``plugins/plugin_utils/cassandra_output.py``) are laid out at the terminal's width (100 columns at most), its
sections drawn as rules, each operation's name in the ok colour, its commands and their options in the progress
colour (coloured on the screen only, plain in a ``log_path`` file). Other callbacks enabled next to it (``tree``,
``junit``...) record that message with its layout marks.

Task variables the callback reads, each a literal ``true`` in the task's own ``vars``:

- ``cassandra_output``: the task is an operator message;
- ``cassandra_output_gap``: a block of its own (above);
- ``cassandra_output_rescued``: on a block, its rescue says what failed (the failure inside is not printed);
- ``cassandra_output_said``: on a task, its failure is the stop of a verdict printed just before (a summary
  ``REFUSED  ...``): not printed;
- ``cassandra_output_step``: on a phase line, a step of the run (above);
- ``cassandra_output_info``: a summary that only informs (``cassandra_linux``'s data disks), its plain lines in
  the progress colour;
- ``cassandra_output_help``: the help playbook's text, laid out as above.

Colours (Ansible's, so ``ANSIBLE_NOCOLOR``, ``ANSIBLE_FORCE_COLOR`` and an output that is not a terminal apply):

- **green** (ok): ``DONE``, ``HEALTHY``, ``NOTHING TO DO``, ``READY``, a ``CHECK`` with
  nothing left to do, ``ALL 5 NODES UP``, the help's operation names;
- **yellow** (change): a ``CHECK`` that says what a real run would do, ``← differs``, ``will be reset``,
  ``DELETED``, what a node would get, will get or got (``node1  would apply, then restart``, ``node1  will apply``,
  ``node1  applied``), the nodes
  joining, leaving or moving;
- **red** (error): ``REFUSED``, ``FAILED``, ``STOPPED``, ``NOT HEALTHY``, ``SELF-CHECK FAILED``,
  ``IMPORT ... FAILED``, a ``CHECK`` with a node that ``failed``, a progress line that stalled or failed, a line of the other ends with a ``STALLED`` one, ``← down``, a recap's failed node,
  ``1 NODE DOWN: ...``, ``1 NODE NOT REACHED: ...``;
- **cyan** (option ``progress_color``): ``NOTE``, the progress and phase lines, the first line of a plan or a
  screen, an informative summary (``cassandra_output_info``), the help's commands and options;
- **purple**, Ansible's own warning colour (``[colors] warn`` in ``ansible.cfg``, bright purple by default; the
  option ``warning_color`` sets another one): every ``WARNING`` line, indented or not, an informative summary's
  too, as Ansible's own ``[WARNING]`` lines; apart from the yellow of the changes.

The lines indented under a coloured one keep its colour, unless they carry a mark of their own or a ``WARNING``.

The ``status`` playbook's verdict: ``ALL 5 NODES UP`` in green, followed by the nodes joining, leaving or moving
(``1 JOINING``) in yellow, ``1 NODE DOWN`` and ``1 NODE NOT REACHED`` in red; a ring that differs from the
inventory, a ``WARNING  ...`` line under the verdict, as a warning; the rows of its table
(``node1  DN  10.0.0.5 ...``) by the node's state, down in red, joining, leaving or moving in yellow. The rows of a
``FAILED`` or ``STOPPED`` recap do not keep its colour (the nodes done stay plain). The messages themselves stay
plain text.

Rules mark the blocks out. A heavy one (``=====``) above a plan or a screen (its first line ``REFUSED  ...``,
``READY  ...``, ``IMPORT <cluster> ...``, or a plan's title, the operation in capitals: ``ADD NODE  ...``) and
around a recap (``DONE  ...``, ``FAILED  ...``, ``STOPPED  ...``, ``WAY OUT  ...``, ``CHECK  ...``,
``NOTHING TO DO  ...``, ``HEALTHY  ...``, ``NOT HEALTHY  ...``), around the ``status`` playbook's verdict, its first
lines (and the warning under it), and under its tables. A light one (``-----``) for each empty line inside them (the
blank lines of the status report stay blank), under a plan's first line and above a question; a heavy one for a
line of ``=`` inside them, with its title (``==== TO REVIEW ====``) when it has one (the sections of the
``import_cluster`` screen). As wide as the terminal, 100 columns at most, a blank line above and under each one.

A progress line (``[2/5] node2  restart  waiting  node4 is DN, waiting for it to come back  9m52s/10m``, the line
of a check of a stream with the other ends under it) is rewritten in place on a terminal while the node's step goes
on, and left as it is once the step is over (``[2/5] node2  restarted  NORMAL after 30s``, ``STALLED``,
``FAILED``) or another node's line starts. In a log file or a pipe (a CI): the first line of a node, then one every
5 minutes, and every change of state. The run's first line names the cluster it is on
(``prod  5 nodes  1 DC (dc1)  Cassandra 5.0.9``), in the progress colour.

A role's argument check that refuses a variable (a value of the wrong type, from the inventory or ``-e``, a required
one missing) is printed short once its task is over: one block for the nodes refused the same way (the role, each
variable and why, its value and the type it needs or ansible-core's reason, the nodes, then the way out). With
``-v``, the default callback's output, the role's whole argument spec included. The warnings of the tasks are
printed too.

Set it in ``ansible.cfg`` (``[defaults]`` ``stdout_callback = community.cassandra.ops``) or with
``ANSIBLE_STDOUT_CALLBACK=community.cassandra.ops``. Its options (``ansible-doc -t callback
community.cassandra.ops``): ``progress_color`` and ``warning_color``.

The callback knows a block by its first words, from one table in ``plugins/callback/ops.py``: the operations
with a plan (their title, the operation in capitals: a heavy rule above it), the other first words of a plan or a
screen, and those of a recap (heavy rules around it). A new playbook with a plan goes in its operations; the
callback's unit test fails until it does.

With ``-v`` or more, it is the default callback. Under the default callback, the same messages show as the
``msg`` of their task (as plain text with ``callback_result_format = yaml``).

Blocks
------

``cassandra_node_list``, ``cassandra_duration``, ``cassandra_progress_line``,
``cassandra_phase``, ``cassandra_check_what``, ``cassandra_prepare_lines``, ``cassandra_left_system_warning``,
``cassandra_command``, ``cassandra_todo``, ``cassandra_removed_todo``, ``cassandra_seeds_todo``,
``cassandra_seeds_reload_todo``, ``cassandra_reimport_hosts``: their arguments are in
``plugins/filter/cassandra_output.py``, with the plugin_utils functions they call. The other blocks (the plan, the
recap, the settings and diff lines, masking) are the plugin_utils functions themselves, which the screens of the
operations call: the ``status`` playbook (``cassandra_ring_report``) and ``health_check``
(``cassandra_health_report``), for example.

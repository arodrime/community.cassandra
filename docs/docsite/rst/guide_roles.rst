.. _ansible_collections.community.cassandra.docsite.guide_roles:

Running Cassandra clusters with the roles
=========================================

The roles take a Debian, Ubuntu or RedHat family host from a blank system to a
running Cassandra node, for Cassandra 4.0, 4.1 and 5.0.

.. contents::
   :local:
   :depth: 1


The roles
---------

Run them in this order:

1. :ansplugin:`community.cassandra.cassandra_repository#role`: the Apache Cassandra package repository.
2. :ansplugin:`community.cassandra.cassandra_install#role`: Java for the series, Cassandra, and a cqlsh that works.
3. :ansplugin:`community.cassandra.cassandra_linux#role`: kernel settings, swap, transparent huge pages, limits, data disk.
4. :ansplugin:`community.cassandra.cassandra_config#role`: ``cassandra.yaml``, ``cassandra-env.sh``, JVM options,
   ``cassandra-rackdc.properties`` and ``logback.xml``.
5. :ansplugin:`community.cassandra.cassandra_firewall#role`: firewalld or ufw.
6. :ansplugin:`community.cassandra.cassandra_service#role`: systemd unit, start, wait until the node has joined.

Optional: :ansplugin:`community.cassandra.cassandra_medusa#role` installs Cassandra Medusa for backups (see `Backups`_).
:ansplugin:`community.cassandra.cassandra_axonops#role` installs the AxonOps agent (see
:ref:`ansible_collections.community.cassandra.docsite.guide_integrations`).

Each role handles the host it runs on. Ordering nodes is up to the playbook.

The series is set with ``cassandra_version`` (``40x``, ``41x`` or ``50x``). Set it once for all the roles.

With the default values, the configuration files are the stock ones of the series, apart from the directories the
deb and rpm packages set themselves. Only what you set changes.


Project setup
-------------

Every step is a plain ``ansible-playbook`` call. A project directory with an ``ansible.cfg`` holds what each call
would otherwise repeat:

.. code-block:: text

    project/
      ansible.cfg
      collections/                    # ansible-galaxy collection install -p ./collections <collection tarball or name>
      inventories/                    # one inventory for every cluster
        orders.yml                    # the hosts of each cluster, as import_cluster writes them
        billing.yml
        group_vars/all/local.yml      # your own settings (mirror, ...): kept by a re-import; main.yml wins over it
        group_vars/orders/main.yml    # written by import_cluster, as the groups of each datacenter and rack
        host_vars/node1/main.yml
      reports/orders/report.txt       # the import's report, outside the inventory

.. code-block:: ini

    # ansible.cfg (a sample; relative paths are from this file's dir)
    [defaults]
    collections_path = ./collections
    inventory = ./inventories
    # read by Ansible for every run (which fails if it is missing), and by import_cluster to
    # encrypt the passwords it finds; keep it outside the project, mode 0600
    vault_password_file = ~/.ansible/vault_pass
    # only what an operator reads: plans, progress, recaps, failures (-v: everything)
    stdout_callback = community.cassandra.ops
    callback_result_format = yaml
    interpreter_python = auto_silent
    # a task on that many nodes at a time (Ansible's default: 5): the node count of the largest cluster
    forks = 30

    [ssh_connection]
    # Ansible's own ssh_args, plus a keepalive: a node that froze under a live connection is
    # given up after 45 seconds instead of waiting for it (see below)
    ssh_args = -C -o ControlMaster=auto -o ControlPersist=60s -o ServerAliveInterval=15 -o ServerAliveCountMax=3

``forks``: Ansible runs each task on that many nodes at a time, 5 by default, so a 30-node cluster takes 6 rounds
per task (``import_cluster`` reads every node, ``status`` and ``health_check`` too); its phase lines say so. Set it
to the node count of the largest cluster (one ssh connection per node from the controller).

``stdout_callback = community.cassandra.ops`` prints only the collection's operator messages (each verdict, plan,
progress line, recap and TODO list), the confirmation questions, and every failure in full (the task, the host,
its message and stderr), instead of a header and a line per host for each of the hundreds of tasks of an
operation. With ``-v`` or more, the output is the default callback's. Without it (``stdout_callback =
ansible.builtin.default``), ``callback_result_format = yaml`` shows the same messages as plain text. The
conventions of these messages, and how a playbook writes them: :ref:`ansible_collections.community.cassandra.docsite.guide_output`.

``ssh_args``: Ansible keeps a connection to each node open for 60 seconds after its last use (``ControlPersist``),
and the next tasks go through it. When a node stops answering while that connection is open (the host froze, a VM
paused, a network cut that drops packets without a reset), ssh waits for an answer on it: no timeout applies to a
connection already open (Ansible's ``timeout`` and ssh's ``ConnectTimeout`` are for opening one), and the run stays
on its last line until the host comes back, or until the system gives up the TCP connection (15 minutes or more).
The playbooks print the run's first line and the phase they are in (``Checking the cluster (3 nodes)...``) before
they reach the nodes, so a run that stays on that line is waiting for a node. ``ServerAliveInterval=15`` with
``ServerAliveCountMax=3`` makes ssh give the connection up after 45 seconds without an answer: the node is then
``UNREACHABLE`` and the run stops on it (``REFUSED  node3 not reached by Ansible``) as for a node down. A node that
is down when the run opens its connection is said at once, without it.

No ``become`` in ``ansible.cfg`` (nor ``-b``): the collection's playbooks ask for root on the nodes themselves, where
they need it (``status`` and ``health_check`` only to read ``cassandra_jmx_password_file``, ``help`` nowhere), and
never on the controller; ad hoc ``ansible`` commands stay unprivileged. Add ``-K`` when sudo asks for a password.
The roles need root too, but do not ask for it: your own playbook that applies them (``site.yml``) sets
``become: true`` on its play. An inventory ``ansible_become: false`` beats the playbooks' ``become``: the operations
then stop before changing anything, unless Ansible already logs in as root there (nodes without sudo:
``ansible_user: root``, or ``ansible_become: false``). An inventory ``ansible_become: true`` makes ``status`` and
``health_check`` run ``nodetool`` as root too, for nodes where it needs root.

Then, naming the cluster on each run (see `Inventory`_):

.. code-block:: console

    $ ansible-playbook -i node1, community.cassandra.import_cluster
    $ ansible-playbook community.cassandra.health_check -e cassandra_hosts=orders
    $ CASSANDRA_CLUSTER=orders ansible-playbook community.cassandra.decommission_node -e cassandra_target_nodes=node7

A new cluster is always imported from one of its nodes, ``-i node1,`` (the trailing comma makes it a list of hosts,
not a file): the others are found in the ring. Without it (a re-import with the inventory of ``ansible.cfg``), the
import is given every host of the inventory, with their variables (the JMX login, the connection): fine when it holds
this cluster alone; with other clusters there, add ``-e cassandra_hosts=orders`` or ``CASSANDRA_CLUSTER=orders``
(``--limit`` is refused: it would leave out the nodes found in the ring and the controller, where the inventory is
written). A cluster they name that is not in the inventory stops the import at once, saying to give one of its nodes
with ``-i <node>,``; with ``-i <node>,``, ``CASSANDRA_CLUSTER`` is left out. An inventory of files (``ansible.cfg``'s,
``ANSIBLE_INVENTORY``, ``-i <file or dir>``) whose hosts carry two ``cassandra_cluster_name`` values or more (as the
import writes them in ``group_vars``), none named, stops the import before it contacts any node: a row per cluster,
its group (the one of exactly the hosts with that name), its number of hosts and its name, then the re-import of one
cluster of the inventory (with the run's ``-i``, ``-e import_dir``, ``--check`` and ``--diff``) and the import of a
new one. The hosts without a ``cassandra_cluster_name`` (monitoring), marked ``cassandra_node_state: absent``, or with
the one every host inherits (the ``all`` group's), are left out of it; an inventory without any, or with a name that
is not one group's hosts exactly (two groups, part of one, a spelling on one host), is another's but for case or
spacing (``Main``, ``main``), is a datacenter or rack group's of a cluster (``prod_dc2`` of ``prod``), is a
group's not laid out as a cluster (no ``<group>_<dc>`` group in it, as the import
writes them), or with two of those groups in one group (the datacenters of one cluster, or clusters under a parent
group: ``cassandra`` holding ``orders`` and ``payments``), is read whole, as before: the rings tell. A second
cluster planned in the inventory but not running yet stops it too: name the cluster to import.

.. code-block:: text

    STOPPED  import_cluster  no cluster named
      Why:  the inventory holds 2 clusters, by their cassandra_cluster_name
      cluster group  hosts  cluster name
      orders            18  Orders
      payments           6  Payments
      Nothing read on the nodes, nothing written.
    WAY OUT  either:
      1. re-import one cluster of the inventory, its group in front of the command:
         CASSANDRA_CLUSTER=<cluster group> \
           ansible-playbook community.cassandra.import_cluster \
             -e import_force=true --check --diff
      2. import a new cluster from one of its nodes:
         ansible-playbook -i <node>, community.cassandra.import_cluster --check \
           --diff

Given nodes of two rings (``-i a,b,``, a group holding two clusters) stop the import before it reads them, the nodes
not in the first node's ring a row per name or range, five at most, then a row counting the others; the line that
says which nodes the ring is read from names five names or ranges at most too, fewer when long names would make it
pass 79 columns, one at least (``Reading the ring from 101 nodes: n1, n4, n7, n9, n12 and 96 more...``).

Ansible reads the ``group_vars`` and ``host_vars`` next to an inventory source only: with ``inventory =
./inventories``, the ones of a subdirectory (``inventories/orders/group_vars``) are not read. Hence one flat
directory, the one the import writes (``import_dir``; without it, the inventory the run reads when it is one
directory, else the one ``ansible.cfg`` sets when it is one directory, ``inventory = inventories/cassandra`` with
another tool's inventory beside it, a new cluster given with ``-i <node>,`` too; else ``inventories``): each
cluster's hosts in
``<cluster>.yml``, every group's variables side by side in ``group_vars`` (``orders``, ``orders_dc1``... the import
prefixes each group with the cluster's).

Ansible ignores an ``ansible.cfg`` in a world-writable dir; ``ANSIBLE_CONFIG=<path>`` names one explicitly.

On Ubuntu 26.04, ``sudo`` is sudo-rs, whose password prompt Ansible's ``sudo`` become method does not recognise (the
run stops on "timeout waiting for privilege escalation password prompt"). Passwordless sudo works; with a sudo
password, use the classic sudo (package ``sudo``): ``ansible_become_exe: sudo.ws``.

Inventory
---------

Use one group per cluster and one group per datacenter (the playbooks below take the cluster group as
``cassandra_hosts``). Settings shared by the cluster go in the cluster's
``group_vars``, the datacenter in the datacenter's, and per node settings in ``host_vars``.

.. code-block:: yaml

    # inventory.yml
    all:
      children:
        orders:
          children:
            orders_dc1:
              hosts:
                node1:
                node2:
                node3:
            orders_dc2:
              hosts:
                node4:
                node5:
                node6:

Without ``-e cassandra_hosts=<group>`` (nor ``CASSANDRA_CLUSTER``, below), the playbooks run on the inventory's
cluster group when it holds one cluster laid out as the import writes it: the group
whose name starts every other group's and that holds their hosts (``orders`` here, for ``orders_dc1`` and
``orders_dc2``; ``all``, ``ungrouped`` and the groups the playbooks make while they run left out): a cluster's
shape, ``<group>`` with its ``<group>_<dc>`` groups (a lone group, ``[linux]`` or ``[cassandra]``, is none). No group name is taken by default, not ``cassandra`` either. Any other group
(a second cluster, ``monitoring``, ``linux``, a group of your own not named ``<cluster>_...``) makes them stop with the top groups listed rather
than guess: give ``-e cassandra_hosts=<group>`` or ``CASSANDRA_CLUSTER=<group>`` then (``-e cassandra_hosts=cassandra``
for a group ``cassandra`` alone or next to groups of other names, ``dc1``, ``rack1``). With an inventory of one cluster only (``-i
inventories/orders.yml``, or a directory of your own per cluster) the playbooks need no ``cassandra_hosts``. The
same rule is the lookup ``community.cassandra.cassandra_hosts``; the groups are read each time, so a group your own
plays add earlier in the same run (``group_by``) makes it stop the same way.

The environment variable ``CASSANDRA_CLUSTER`` names the cluster too: a group of the inventory, or a
``cassandra_cluster_name`` (exact, case included), which stands for the group whose hosts are the ones with that name
(a group laid out as a cluster's, one with its ``<group>_...`` groups). A value that matches nothing, a cluster name
several groups have, or one some hosts may have without the inventory telling (a fact of the node), stops the run
before anything is done. When ``cassandra_hosts`` is set too, both must name the same group (``CASSANDRA_CLUSTER`` the
group or its cluster name), else the run stops, naming both: a shell left with another cluster's
``CASSANDRA_CLUSTER`` never runs on the wrong one. ``cassandra_hosts`` set in the inventory (``group_vars``,
``host_vars``) stops the run (the plays' hosts do not see it: give it with ``-e``), so does an empty ``-e`` one. The same rule holds for every playbook, the read-only ones
(``help``, ``status``, ``health_check``, ``preflight``) included.

The first line of each run names the cluster, its nodes and datacenters, and the Cassandra version read from a
running node (more than 3 datacenters: their count; the version left out before any read):

.. code-block:: text

    orders  6 nodes  2 DCs (dc1, dc2)  Cassandra 4.1.12

.. code-block:: console

    $ export CASSANDRA_CLUSTER=orders
    $ ansible-playbook community.cassandra.rolling_restart

An exported ``CASSANDRA_CLUSTER`` stays set for every later command of the shell: show it in the prompt, e.g. at the
end of the virtualenv's ``bin/activate``:

.. code-block:: sh

    PS1='${CASSANDRA_CLUSTER:+[$CASSANDRA_CLUSTER] }'"$PS1"

.. code-block:: yaml

    # group_vars/orders.yml
    cassandra_version: 50x
    cassandra_cluster_name: orders
    cassandra_num_tokens: 16
    cassandra_partitioner: org.apache.cassandra.dht.Murmur3Partitioner
    cassandra_allocate_tokens_for_local_replication_factor: 3
    cassandra_storage_compatibility_mode: NONE
    cassandra_seeds: [10.0.1.11, 10.0.2.11]
    cassandra_endpoint_snitch: GossipingPropertyFileSnitch
    cassandra_authenticator: PasswordAuthenticator
    cassandra_authorizer: CassandraAuthorizer
    cassandra_heap_size: 8G

    # group_vars/orders_dc1.yml
    cassandra_dc: dc1

    # host_vars/node1.yml
    cassandra_listen_address: 10.0.1.11
    cassandra_rpc_address: 10.0.1.11
    cassandra_rack: rack1

The seeds are listed explicitly. They are the same list on every node of the cluster, and a good choice of contact
points for clients too. Pick one node per rack, two or three per datacenter.

With the stock ``allocate_tokens_for_local_replication_factor: 3``, a datacenter needs either one rack or at
least three.

A node keeps some settings for life: ``cluster_name``, ``num_tokens``, ``partitioner``, the snitch, its datacenter
and rack, and, on 5.0, ``storage_compatibility_mode`` until an upgrade moves it. Set them explicitly in the inventory,
as above, rather than relying on the role defaults: a default that changes in a later release of the collection
must not change what the next node of your cluster gets. ``create_cluster`` refuses to start without them
(``-e cassandra_accept_default_identity=true`` to go on anyway). ``cassandra_storage_compatibility_mode: NONE`` is
right for a new 5.0 cluster; a cluster upgraded from 4.x keeps ``CASSANDRA_4`` until its upgrade is complete.


Operation playbooks
-------------------

The collection has playbooks for the usual operations on a cluster. Each one works on one inventory group
(the inventory's cluster group, ``-e cassandra_hosts=<group>`` or ``CASSANDRA_CLUSTER``, see `Inventory`_) and starts with ``preflight``, which checks that the settings that must match do
match on every node, that the racks suit the token allocator, and that the seeds are a sensible layout (it suggests
a seed list when they are not). It also checks that the account Cassandra runs as can read the config files, and
warns about the ``cassandra_*`` variables set that no role or playbook knows (a typo, or a name from another version:
they have no effect), with the known one they are close to.

Every operation that targets particular nodes takes them in ``cassandra_target_nodes`` (an inventory pattern: hosts or
groups, comma-separated): the nodes to add, decommission, reset or replace with, the dead node to remove, the
upgrade's canary, the nodes ``status`` reads the ring from. ``cassandra_target_dc`` and ``cassandra_target_rack`` name a
datacenter and a rack the same way. A former name (``cassandra_new_nodes``, ``cassandra_leaving_nodes``,
``cassandra_reset_nodes``, ``cassandra_dead_node_address``, ``cassandra_upgrade_canary``, ``cassandra_status_from``)
stops the run before anything is done, as ``cassandra_target_nodes`` given to a playbook that takes none (``help`` and
``import_cluster`` excepted: they read the inventory alone).
The names renamed since the 2.1.0 release candidates stop the collection's playbooks the same way (set for any node of
the cluster), with the one to set:
``cassandra_repository_deb_url`` and ``cassandra_repository_rpm_url`` (``cassandra_install_url``),
``cassandra_repository_username`` (``cassandra_install_username``), ``cassandra_repository_password``
(``cassandra_install_password``), ``cassandra_medusa_config_owner`` (``cassandra_medusa_config_user``),
``cassandra_medusa_key_file_owner`` (``cassandra_medusa_key_file_user``), ``cassandra_config_owner``
(``cassandra_config_user``).

Every playbook, ``help`` and ``import_cluster`` included, also stops before anything is done when a ``-e`` variable
is named like one of the collection's (``cassandra_``, ``import_``, ``help_``, in any case, ``casandra_``
too) but none of its roles or playbooks uses that name: a typo (``-e import_keep_hand_edit=true``) would otherwise be silently ignored. The message
names the known variable it is close to, if any. An ``import_cluster`` option under its release candidates' name,
``import_cluster_<x>``, stops the run with its name now, ``import_<x>`` (``-e import_cluster_force=true``: set
``import_force``). A variable of your own under these names goes through with
``-e cassandra_allow_unknown_variables=<name>,<name>`` (``true`` for every name). Only the ``-e`` variables are
checked this way: the ones set in the inventory get the ``preflight`` warning above. ``--start-at-task`` and
``--skip-tags always`` skip this check, as the other first checks.

.. code-block:: console

    $ ansible-playbook -i inventory community.cassandra.preflight
    $ ansible-playbook -i inventory community.cassandra.create_cluster
    $ ansible-playbook -i inventory community.cassandra.add_node -e cassandra_target_nodes=node7
    $ ansible-playbook -i inventory community.cassandra.rolling_restart
    $ ansible-playbook -i inventory community.cassandra.start_nodes --limit node3
    $ ansible-playbook -i inventory community.cassandra.restart_nodes --limit node3
    $ ansible-playbook -i inventory community.cassandra.apply_config
    $ ansible-playbook -i inventory community.cassandra.health_check
    $ ansible-playbook -i inventory community.cassandra.status
    $ ansible-playbook -i inventory community.cassandra.cleanup
    $ ansible-playbook -i inventory community.cassandra.decommission_node -e cassandra_target_nodes=node7
    $ ansible-playbook -i inventory community.cassandra.topology --check
    $ ansible-playbook -i inventory community.cassandra.replace_node -e cassandra_target_nodes=node9 -e cassandra_replace_address=10.0.1.14
    $ ansible-playbook -i inventory community.cassandra.reset_node -e cassandra_target_nodes=node7
    $ ansible-playbook -i inventory community.cassandra.change_seeds
    $ ansible-playbook -i node1 community.cassandra.import_cluster

Operations that touch running nodes check the whole cluster before and after each node: every node up and normal,
gossip and the native transport running, no streams, schema agreement, and the storage and CQL ports answering. A
node is only touched when the cluster is healthy, and the run stops at the first node that does not come back
healthy: a node down (or this node's ports, gossip or native transport not up yet) is waited for up to
``cassandra_service_health_timeout`` (600 s),
with a progress line at each check (``[2/5] node2  restart  waiting  node4 is DN, waiting for it to come back  1m30s/10m``), then the run stops
(``cassandra_service_health_force: true`` goes on anyway, at your own risk). ``health_check`` runs the same checks on
its own, changing nothing, and fails when there is a problem, so it can be scheduled. It also reads every node's
clock, as ``sync_clocks --check`` does (the Clocks section below),
in a ``CLOCKS`` block above its verdict: a row per node (a verdict, its time sync daemon, its source, offset and
error bound), under it each fact of why it is not in sync on a line of its own, then the warnings of the cluster; a
clock not in sync, or not read, is a problem of the report, with ``sync_clocks`` as the way out::

    CLOCKS  in sync: synchronised to a source, offset plus the daemon's error
            bound within 50 ms (cassandra_clock_max_offset_ms)
      node1  ok   chronyd, synchronised to 192.0.2.1, -0.0 ms (±0.7 ms)
      node2  OFF  chronyd, synchronised to 192.0.2.1, +200.0 ms (±0.7 ms)
                  ahead of its source by 200.0 ms, more than 50.0 ms
    WARNING  node2's clock is AHEAD by about 200.0 ms
             the writes it stamped as coordinator carry future timestamps
               (lightweight transactions, drivers without client-side timestamps)
             an update or a delete of the same data from a correct clock in the
               next 200.0 ms loses against them, silently
             the latest timestamp wins
             TTLs it set expire late, its compactions purge tombstones early
             check what was written through it lately

    NOT HEALTHY  my_cluster  2 nodes checked, 1 problem
      clocks:  node2 OFF (CLOCKS above says why)
    WAY OUT  bring the clocks in sync with sync_clocks (--check first shows what it
      would do and changes nothing):
      ansible-playbook -i inventory community.cassandra.sync_clocks
``status`` only shows the ring as one node sees it (the first that answers, of ``cassandra_target_nodes`` if given), per
datacenter with the nodes up, down, joining, leaving and moving, the total load, and the hosts the inventory and the
ring do not share; a down node is shown, not an error. Each node is shown by its name and address (its address
resolved on the node the ring is read from; one with no name by its address alone): ``status_resolve_ip: false`` shows
the addresses only (a site without reverse DNS). ``cassandra_status_raw: true`` adds nodetool's own output.

Risky operations show one plan first, the same layout for each: the title (the operation in capitals, then what it
does to whom, where: ``ADD NODE  node4, node5 into dc1 of orders``), how it does it, a table of the nodes concerned
(when the operation works node by node) and the notes under it, then the warnings together, each one labelled
(``WARNING  replication: ...``, two lines at most), just before the question, which says the same thing as the title,
the cluster on a line of its own above it (``Cluster: orders``, then ``Add node4, node5 into dc1? Answer yes or
no:``; every confirmation of the collection names it so); one blank line between two blocks. ``yes`` (or ``y``)
goes on, ``no`` (or ``n``) stops, any other answer asks again, three times at most. ``cassandra_operation_confirm: false`` skips the question, for runs without a
terminal; without one, a run that would ask fails at once. ``--check`` shows the screen, says that nothing will be
changed and asks nothing (``add_node`` with ``cassandra_token_auto: true`` follows bisect instead of asking); the
warnings that only concern a real run (the SSH session, data deleted for good) are named on one line instead. A
reset (see `Resetting a node`_) shows each node's plan under ``--check``, not the screen.

Rolling operations record each node done in a progress file on the controller, in ``.cassandra_progress`` next to
the inventory (in the current dir when the inventory's dir is not writable and has no ``.cassandra_progress`` yet, or
with ``-i host1,host2``), or in ``cassandra_rolling_progress_dir``. An interrupted run resumes where it stopped with
``-e cassandra_rolling_resume=true``, run with the same inventory from the same dir. A node the interrupted
``rolling_restart``, ``rolling_reboot``, ``apply_config`` or ``update_java`` (one node at a time) left drained or
stopped is restarted first: it may be down then, any other node down still stops the run. The
files are written as the user running Ansible, never as root: add ``.cassandra_progress`` to the inventory's
``.gitignore``.

Help and runbook
----------------

``help`` reads the inventory only (no node is contacted, nothing changes) and picks the cluster as the operation
playbooks do; its first line names the cluster, then three sections: the cluster as the inventory describes it (name, Cassandra series and package version, install method, Java, datacenters, racks
and their nodes, seeds, the nodes marked ``cassandra_node_state: absent``); every operation playbook by theme, with
its command filled for this inventory (the inventory's path, ``-e cassandra_hosts`` when the inventory holds
other clusters too and ``CASSANDRA_CLUSTER`` does not name it, or the dir is shared with other clusters, a datacenter and rack of it, the nodes marked absent, and the vault and
user options the run was given; placeholders such as ``NEW_NODE`` or ``NODE`` are values only you know), its options one per line with their default, and an example where one helps; and advice from the inventory (nodes
marked absent, authentication on without ``cassandra_cql_username``, a variable close to one the collection reads,
seeds not one per rack, racks against ``allocate_tokens_for_local_replication_factor``, mixed versions).

None named on an inventory that is not one cluster (a shared ``inventories`` directory), ``help`` shows the
operations for any cluster, ``CLUSTER_GROUP`` (and ``DC``, ``RACK``, ``NODE``) in their commands, the clusters it
found (``orders (3 nodes, dc1)``) and how to name one, and nothing of one cluster's inventory (its nodes, the
advice). ``-e help_write=true`` is refused then: ``RUNBOOK.md`` is one cluster's (name it).

.. code-block:: console

    $ ansible-playbook -i inventories/orders.yml community.cassandra.help
    $ ansible-playbook -i inventories/orders.yml community.cassandra.help -e help_topic=decommission_node
    $ ansible-playbook -i inventories/orders.yml community.cassandra.help -e help_write=true

``-e help_topic=<operation>`` shows one operation in detail: its command, options and example as in the overview,
the options of every operation, the section of this guide that tells more, and what it does (the paragraphs of the
comment that starts the playbook); each option on one line, its commands cut between their arguments (each line but
the last ending with ``\``: they paste as one command; so are the overview's, at the terminal's width under the
``community.cassandra.ops`` callback, at 100 columns as plain text, whole in the json list of lines and in
``RUNBOOK.md``). ``-e help_inventory=<path>`` reads that inventory instead of
the run's. Under the ``community.cassandra.ops`` callback, the help is
laid out at the terminal's width, the operation names, the commands and their options coloured. The default
callback shows it as plain text under its yaml result format, as a list of quoted lines under its json one (the
default): set it in ``ansible.cfg`` (or ``ANSIBLE_CALLBACK_RESULT_FORMAT=yaml``):

.. code-block:: ini

    [defaults]
    callback_result_format = yaml

``-e help_write=true`` also writes the overview as ``RUNBOOK.md``, each operation with its options and example, in
the inventory's dir (the first ``-i`` one), or in the existing dir given as ``-e help_runbook_dir=<dir>``, with the commands ready to copy: commit it with the inventory. It is
written only when its content changes (run ``help`` again after changing the inventory); ``--check --diff`` shows the
difference. Its commands are as run from the directory ``help`` was run from (the one with ``ansible.cfg``; the file
says where that is from its own dir), with the ``-i`` path and the vault and connection options ``help`` was given:
run it the same way each time, or the file changes. For one cluster of an inventory dir, next to its import report:

.. code-block:: console

    $ ansible-playbook -i inventories community.cassandra.help -e cassandra_hosts=orders -e help_write=true -e help_runbook_dir=reports/orders

``help`` decrypts nothing, even when given the vault password: the vault-encrypted vars files are skipped and named
in the advice, inline vaulted values are shown as ``(vaulted)``, so no secret reaches its output or ``RUNBOOK.md``.
A value templated from a vaulted one is shown as ``(vaulted)`` too, a template that would run a lookup is shown as
written, and the ``-e`` variables of the ``help`` run are not read. A shown setting that can't be read from the
inventory alone is named in the advice. When the inventory has vaulted values and the run has no vault password
(``--vault-password-file``, ``--vault-id``, ``--ask-vault-pass``, or one in ``ansible.cfg``), the printed commands
carry ``--ask-vault-pass``. ``cassandra_node_state: absent`` marks a host to remove: ``help`` lists it apart and
names it in the ``decommission_node`` command; the other operations still treat it as a node of the cluster.
A vault-encrypted file in ``group_vars/all`` is read by Ansible for every host, ``localhost`` too: ``help`` then
needs the vault password as well (and still shows nothing from it).


Creating a cluster
------------------

``create_cluster`` prepares every node in parallel, then starts the seeds one at a time, then the other nodes, each
one joined before the next. Running it again on a running cluster starts nothing.

On a new node, :ansplugin:`community.cassandra.cassandra_install#role` doesn't let the package start Cassandra
with its stock configuration, so the node first starts with its real configuration.

A node keeps its snitch, datacenter and rack for life once it has joined, so moving a cluster to other ones means
building it again. ``-e cassandra_create_cluster_reset=true`` does that on a cluster that runs already, ALL ITS DATA
LOST: it is refused when ``--limit`` leaves a host of the group out, when no node answers ``nodetool status``, when
the ring has a node the group does not have (never wipe part of a cluster that keeps running), when a running node
is not in that ring or the running nodes see different rings, when a node holding data is not in that ring, when a
Cassandra runs that its unit did not start, or when a node's live ``cassandra.yaml`` names another cluster. With one token per node, the new tokens are shown and confirmed first. Each node's plan is shown (see
`Resetting a node`_), then the operator types the cluster name (for a run without a terminal,
``-e '{"cassandra_create_cluster_reset_confirm": "<cluster name>"}' -e cassandra_operation_confirm=false``); every
node is stopped, kept from starting at boot and emptied, then the cluster is created with the inventory's settings.
``--check`` shows the plan only. If the create fails after the wipe, run ``create_cluster`` again without the option.


Adding a node
-------------

Add the host to the inventory, in its datacenter's group, then:

.. code-block:: console

    $ ansible-playbook -i inventory community.cassandra.add_node -e cassandra_target_nodes=node7

The other nodes are not touched, unless the new host is listed in ``cassandra_seeds`` too: a seed does not bootstrap,
so it joins as a regular node, its ``cassandra.yaml`` listing the other seeds (never itself, nor another host not in
the ring yet), and once the adds are done the new list is applied live on every node, as ``change_seeds`` applies it.

Before installing anything, ``add_node`` and ``replace_node`` check the new hosts and stop with every problem found at
once: Ansible runs as root; the data, commitlog, hints and saved_caches directories are empty and on the file system
``/etc/fstab`` or an enabled systemd mount unit expects (not on the root file system because a disk is not mounted),
with their free space shown, a warning when the nodes of the same rack hold more than half of it on average, and
``cassandra_new_node_min_free_gb`` as a minimum; Java and the Pythons of cqlsh and Medusa are installed, or available
from the configured repositories (installed already with ``cassandra_offline``); the Cassandra repository, the Java
tarball and the Medusa pip index answer with their credentials, and when the repositories are set up by other means
(``cassandra_repository_manage: false``, ``cassandra_offline``) Cassandra is available or installed at
``cassandra_package_version``; the storage port of two seeds answers from the new host (their native port too, or a
warning), its own Cassandra ports are free and Cassandra is not running there; a host with no Cassandra installed does
not keep the ``cassandra_linux_manage``, ``cassandra_cqlsh_python_manage`` or ``cassandra_service_unit_manage`` false
that ``import_cluster`` wrote for a node (marked ``cassandra_imported_host: true``), left there when the host is rebuilt
under its name: remove them, or set ``cassandra_new_node_allow_kept_setup: true`` when the host is set up another way.
The same switches set by the operator, e.g. in ``group_vars``, are left to them. A source that does not answer at all
is only a warning: the package managers and pip may go through a proxy of their own. ``-e cassandra_new_node_checks=false`` skips these checks.

Before anything starts, ``add_node`` shows one screen and asks once (``cassandra_operation_confirm: false`` for
non-interactive runs): the cluster and its running version, each new node with its address, datacenter, rack and an
estimate of the data it will receive (from ``nodetool status``) and its Medusa fqdn, the Cassandra, Java and Medusa
(on or off) it gets, the cleanup choice, and warnings: racks of a datacenter left with different node counts (their
nodes then hold different shares of the data), and a run not inside ``tmux`` or ``screen`` on the controller (a lost
SSH session stops the run).

Each new node bootstraps: it streams its share of the data, hours on big nodes. The playbook prints its progress
every ``cassandra_stream_early_check_interval`` seconds (10) during the first ``cassandra_stream_early_time`` seconds
(300), so a short operation ends in seconds, then every ``cassandra_stream_check_interval`` seconds (30): one line with
the node, a bar, the percentage, the bytes streamed, the rate, the expected end on the controller's clock and the time
so far, then one line with each node it streams from and its own progress; a single line with the total time once
done. It waits as long as the streams make progress: it says ``STALLED`` after ``cassandra_stream_stall_warn_time``
seconds (300) and stops only after ``cassandra_stream_stall_time`` seconds (1800) with nothing streamed and the node's
used disk space not growing (a whole SSTable counts in netstats once sent). If the run stops before the node has joined (a stall, a lost SSH session),
the node goes on bootstrapping: run ``add_node`` again with the same nodes, it waits for the bootstrap in progress.
The wait also stops when Cassandra stops or, on 5.0, when the bootstrap fails (``Mode: JOINING_FAILED``). To start a
failed bootstrap over, stop Cassandra on the node, wait until it is gone from ``nodetool status``, and run ``add_node``
again: it empties the node first (``cassandra_add_node_reset``, see `Resetting a node`_). ``replace_node``, ``decommission_node``,
``remove_dead_node`` and the rebuild of ``add_datacenter`` wait the same way.

Once the new nodes have joined, the others still hold the data they handed over: ``add_node`` prints the ``cleanup``
command for the nodes concerned (the datacenter's nodes, or only the new nodes' racks when every keyspace has as many
replicas as racks there), or runs it with ``cassandra_add_node_cleanup``: ``sequential`` (a node at a time, ``one`` is
the same), ``rack``, ``dc`` or ``all`` (nodes cleaned together), the cluster checked before each batch. The ``cleanup`` playbook removes that data, with
``cassandra_cleanup_mode`` ``sequential`` (default, one node at a time), ``rack``, ``dc`` or ``all`` (every node at
once, heavy disk I/O everywhere), and ``cassandra_cleanup_jobs`` threads per node (``0``: all the compaction threads).


One token per node
------------------

With ``cassandra_num_tokens: 1`` each node owns one range of the ring, from the token of the node before it to its
own ``initial_token`` (``cassandra_initial_token``). Where the tokens sit decides how much data each node holds, so the
playbooks work them out:

- ``create_cluster`` gives the nodes without ``cassandra_initial_token`` evenly spaced tokens: in each datacenter, node
  *i* of *N* at ``-2^63 + i * 2^64 / N`` (Murmur3Partitioner; ``i * 2^127 / N`` with RandomPartitioner), the racks
  taken in turn so that consecutive tokens are on different racks (racks sorted by name, each rack's nodes in
  inventory order), and each datacenter 100 tokens after the one before it (datacenters sorted by name): tokens never
  collide, and each datacenter, which NetworkTopologyStrategy replicates on its own, is even (with racks of the same
  size; with uneven racks some nodes hold more, and the run warns). ``add_datacenter`` does the same for the new
  datacenter (the next free offset when its own is taken). The ring is shown with
  each node's share before anything starts, and confirmed (``cassandra_operation_confirm``). A datacenter where only
  some nodes have a token is refused, unless ``cassandra_token_allow_partial: true`` (the others then split the
  largest ranges). Copy the tokens shown into the inventory to keep a record: a node that has joined keeps the
  ``initial_token`` its ``cassandra.yaml`` has when the inventory gives none. Run again on a running cluster, it keeps
  the tokens of the running nodes; it only gives tokens to the others when the running nodes have the ones it worked
  out (a create that stopped half way), otherwise add them with ``add_node``.
- ``add_node`` needs a token for each new node: ``cassandra_initial_token``, or ``cassandra_token_auto``: ``bisect``
  (each new node splits the largest range, no node moves), ``balanced`` (an even ring for the new node count: the new
  nodes join at their final tokens, then ``move_node`` moves the others; only when no new node has a token in the
  inventory) or ``true`` (both are shown, with each node's share before and after, and you choose). Going from *N* to *N + 1* even nodes moves nearly every node; going
  to *2N* moves none: every range is split in two (the new nodes' racks are ordered so that racks keep alternating
  when they can). The screen says so when bisect leaves the ring uneven.
- ``move_node`` moves nodes to new tokens, one at a time (``nodetool move``): without ``cassandra_move_tokens``, each
  datacenter is evened out with the fewest moves. The plan comes first (the rings before and after, the order, the
  data each move streams and where), then one confirmation; ``--check`` stops after the plan. Before each move the
  cluster is checked, and the nodes that receive data must keep ``cassandra_move_min_free_percent`` (20) of their data
  disk free (the nodes that give data away keep it until a cleanup; ``-e cassandra_move_force_disk=true`` goes on
  anyway). Each move is followed like a bootstrap. Run it
  again to resume: the plan is worked out again from the ring, and a move left going is waited for. The nodes that
  lost ranges are cleaned up afterwards with ``cassandra_move_cleanup`` (``sequential``, ``rack``, ``dc``, ``all``), or the
  command is printed; they stay listed next to the progress files (``<cassandra_hosts>-move.cleanup``) until a ``move_node``
  run cleans them up, so an interrupted run forgets none. A moved node keeps its old ``initial_token`` in
  ``cassandra.yaml`` (it is not read again); the run says which ``cassandra_initial_token`` of the inventory to
  update.

Every token worked out is checked against the tokens of all the datacenters. SimpleStrategy keyspaces are not in the
shares (their replicas follow the whole ring): the plans warn about them, and ``move_node`` then cleans up every node
of the cluster (and every node of the datacenters that move when it can't read the replication). The system
keyspaces are left out (``system_distributed`` and ``system_traces`` are SimpleStrategy by default, and small): a
cleanup of the whole cluster after big moves in a multi-datacenter cluster removes their stale copies too.

The shares shown assume the largest replication factor of each datacenter (``cassandra_token_rf``, 3, when no
keyspace says, e.g. a new cluster). ``allocate_tokens_for_local_replication_factor`` only matters with vnodes: its
default is empty with one token per node (the line stays commented out), and ``preflight`` does not check the racks
for the token allocator then.


Removing a node
---------------

``decommission_node`` removes the nodes in ``cassandra_target_nodes``, one at a time: each one streams its data to the
others, then Cassandra is stopped and disabled on it. To remove a seed, take it out of ``cassandra_seeds`` in the
inventory: the other nodes, which still list it, then get the new list first, live, as ``change_seeds`` applies it (a
node still in ``cassandra_seeds`` is refused). A datacenter that still has nodes afterwards but none of them in ``cassandra_seeds`` gets seeds of its own: 2 or 3
of its nodes up in the ring, on different racks (the ones it already runs with as seeds first), shown in the plan
with a ``WARNING``, applied live with the seed change and covered by its question; the end gives the
``cassandra_seeds`` line to put in the inventory (else ``apply_config`` puts the inventory's list back), and the
next runs say so while the two differ. None of its nodes up: refused (a datacenter removed whole needs none). Refused too: a removal that would
leave a datacenter with fewer nodes than a keyspace has replicas there (it reads the replication with CQL: set ``cassandra_cql_username`` and ``cassandra_cql_password`` when
authentication is on). The end says what is left, each with its command ready to paste: empty the hosts with
``reset_node`` (their data is left in place), drop them from the inventory with a re-import of the cluster read from
the inventory, its logins included (``import_cluster -e cassandra_hosts=<cluster group> -e import_force=true``,
``--check --diff`` first), then commit the inventory
when it is in a git work tree. ``topology`` ends the same way. Run again after an interruption, a node
still leaving is waited for again, and one already decommissioned is only stopped and disabled. A failed
decommission (``DECOMMISSION_FAILED`` on 5.0, or ``LEAVING`` with no stream for a long time on 4.0 and 4.1) is left to
the operator: ``nodetool decommission`` on the node resumes it, restarting Cassandra on it cancels it.
Its screen shows the order, and for each node its address, datacenter and rack, load and share, the nodes its data
goes to (the other nodes of its rack when the datacenter has as many racks as every keyspace has replicas there and
the rack keeps a node, else the other nodes of its datacenter; SimpleStrategy keyspaces: any node of the cluster),
the node the ring is checked from, and how it ends.


The inventory as the desired state
----------------------------------

``topology`` makes the ring match the inventory, so adding and removing nodes is an edit of the inventory, reviewed
and committed like any other change:

1. Edit the inventory: a new host goes in its datacenter's (or rack's) group; a node to remove gets
   ``cassandra_node_state: absent`` (a host var, or a group var for several); ``cassandra_seeds`` is the seed list
   wanted (a seed to remove out of it, a new host in it to make a seed).
2. ``ansible-playbook -i inventory community.cassandra.topology --check`` shows the plan and changes nothing.
3. ``ansible-playbook -i inventory community.cassandra.topology`` shows the same plan, asks once, then does it.
4. Commit the inventory. Delete the lines of the hosts removed, or leave them marked absent.

A host of the cluster's group that is not in the ring is added as ``add_node`` adds it (its checks,
``cassandra_add_node_reset``, ``cassandra_initial_token`` or ``cassandra_token_auto=bisect|balanced`` with one token
per node); one listed in ``cassandra_seeds`` joins as a regular node. When ``cassandra_seeds`` differs from the seed
lists the nodes run with, it is applied on every node, live (``change_seeds``' way: the seeds line of
``cassandra.yaml`` written and reloaded, no restart). A host marked absent that is still in the ring is decommissioned
as ``decommission_node`` does it (refused: one still in ``cassandra_seeds``, a datacenter left with fewer nodes than a
keyspace has replicas there unless ``cassandra_decommission_force``, which runs ``nodetool decommission --force``).
A host marked absent, out of the ring and stopped needs nothing ("already removed"). A node of the ring no host of the
inventory has is never touched: it is reported (a mistyped address, a host missing from the inventory, a dead node to
remove with ``remove_dead_node``), and a plan with something to do is refused while it is there.

One node at a time, the adds first (the cluster never has fewer nodes than it ends with), then the seeds (a new seed
is up by then, a seed to remove is still there), then the removals, the cluster checked before and after each node;
the run stops at the first problem. The plan screen lists the steps in that order, each node with its datacenter and
rack, then each datacenter once done, what is left to do by hand, and the WARNING lines together, then the question, for
example (replacing the seed ``node2`` by ``node5``):

.. code-block:: text

    TOPOLOGY  3 steps of my_cluster, one node at a time
      1.  add node5           dc1/rack1  bootstrap, ~32.1 GiB to stream (the load of dc1 / 5 nodes); joins as a regular node, a seed at the seed step
      2.  seeds                          10.0.0.1,10.0.0.2 -> 10.0.0.1,10.0.0.5  written and reloaded live on every node, no restart
      3.  decommission node2  dc1/rack1  load 40.1 GiB, owns 25.0% -> node1, node3..node5

    dc1 after:  4 nodes: node1, node3..node5   highest RF 3 (orders)
    then:       empty node2 (reset_node) before reusing the host, re-import the cluster to drop it from the inventory: the commands at the end
    cleanup:    of the nodes that hand data over: its command is printed after the adds (topology runs none, the removals move data again)

    WARNING  the seeds will change on every node: 10.0.0.1,10.0.0.2 -> 10.0.0.1,10.0.0.5 (from cassandra_seeds in the inventory)
    Cluster: my_cluster
    Run these 3 steps? Answer yes or no:

It asks once; each step then shows its own screen as it starts, without a question. ``--check`` shows the same plan,
the same warnings, and asks nothing. The warnings: the seeds changing on every node (the seed step, with or without
nodes added or removed), more than half of a datacenter removed (``WARNING  3 of 5 nodes of dc1 removed``), racks
of different sizes once done, ring nodes no host has, a node down, the data a reset deletes. No cap on the number
of removals: the guards are the replicas and the seeds. Refused before anything changes: a ``--limit`` that leaves
out a host of the group (the plan needs them all), a datacenter that still has nodes after the run left with no seed
and none of its nodes up to be one (a datacenter that has some gets seeds of its own, as with ``decommission_node``;
one removed whole needs none), a removal that would leave a datacenter with fewer nodes than a keyspace
has replicas there (unless ``cassandra_decommission_force``), an add while a decommission is still running, two hosts
with one address, a host marked absent still in the ring that does not answer or is down (``remove_dead_node``
then), a node of the group that does not answer, one token per node with adds and removals in one run (add first,
then mark the hosts absent, then ``move_node``), and ``cassandra_target_nodes`` on the command line (the plan says
which nodes). The cleanup of the nodes that handed data
over to the new ones is left to you: its command is printed. An interrupted run is run again: the plan is worked out
again from the ring and the nodes' seed lists, a bootstrap or a decommission still running is waited for. Nothing to
do: it says so.

``add_node``, ``decommission_node``, ``change_seeds`` and ``remove_dead_node`` stay for explicit use. Every playbook leaves the hosts
marked absent out: preflight, the health checks and the node counts they expect, rolling operations, ``status`` (which
names them while they are still in the ring) and ``import_cluster``. While one is still in the ring, the health checks
count one node too many and stop, naming it: run ``topology``. The lookup ``community.cassandra.cassandra_nodes`` gives
the hosts of the cluster without them.


Replacing a dead node
---------------------

``replace_node`` starts a blank host in place of a dead node: it takes over the dead node's tokens and streams their
data from the other replicas (``replace_address_first_boot``). Put the new host in the cluster's group and take the
dead one out of the inventory (the new host may reuse its address), then run it with the new host in
``cassandra_target_nodes`` and the dead node's address in ``cassandra_replace_address``. Only a node that is down in the
ring can be replaced. A dead seed: take it out of ``cassandra_seeds`` with ``change_seeds`` first, replace it, then
make the new node a seed.

A replacement host that still holds data is refused: a replacement starts blank. Typically a host replacing itself
(the dead node's own address, after a lost disk or a reinstall) with some of its old data left:
``-e cassandra_replace_node_reset=true`` empties it first (see `Resetting a node`_); there, the other nodes may list
its address only as the dead node being replaced, down.


Resetting a node
----------------

A node that never joined the cluster but has data of its own (started once with the package's stock configuration,
or a bootstrap that failed) can't be added as it is. The reset starts it over: Cassandra stopped and kept from
starting at boot, then everything its data, commitlog, saved_caches, hints and cdc_raw directories hold deleted (the
directories stay, they may be mount points). The directories are those of the inventory and those of the live
``cassandra.yaml`` (Cassandra's defaults under ``/var/lib/cassandra`` for the keys it leaves out).

.. code-block:: console

    $ ansible-playbook -i inventory community.cassandra.reset_node -e cassandra_target_nodes=node7
    $ ansible-playbook -i inventory community.cassandra.add_node -e cassandra_target_nodes=node7

``add_node`` (and ``topology``, for the hosts it adds) resets such a node by itself (``cassandra_add_node_reset``, on by
default), but only when all hold: Cassandra is down on the node; no up node of the cluster sees it in its ring and its
data does not show it as a member of another ring (other nodes in its ``system.peers`` while its cluster is not this
one); its cluster name (its live ``cassandra.yaml``, which Cassandra checks against its data at start) is this
cluster's or the stock ``Test Cluster``; it has no user keyspace, unless it is a failed bootstrap of this cluster (its
cluster name is this one, its keyspaces are among the cluster's when they can be read, and ``add_node`` started that
bootstrap: its mark, ``/var/lib/cassandra/.ansible_bootstrap_started``, stays until the node has joined). A node of
this cluster with its keyspaces and no such mark is a former member (removed with ``remove_dead_node`` and put back
in the inventory): the writes only it holds would be lost, so it is refused, saying so, unless
``-e cassandra_add_node_reset=true`` is given (snapshot or copy its data directories first if in doubt). The screen
says it before the question, with what it deletes in a ``data loss`` warning::

    node7 (dc1/rack_b): has data (12.0 GiB, cluster 'Test Cluster', not in any ring, down) — will be reset

Otherwise the run stops before any change with what the node holds and why, e.g. ``node7 (dc1/rack_b): has data
(3.1 GiB, cluster 'Test Cluster', user keyspaces shop, not in any ring, running): not reset automatically, Cassandra
runs on it ...``. A new node without data needs nothing. ``-e cassandra_add_node_reset=false`` refuses every new node
that has data.

Nothing is changed, and the run stops with the reason, when an up node of the cluster (every node of the group the
preflight did not find stopped, but the nodes being added or reset, is asked) lists one of the node's addresses
(from its facts, the inventory and its live ``cassandra.yaml``) or its host ID in ``nodetool status``, up or down: a
member leaves with ``decommission_node`` or ``remove_dead_node`` first. Also when no other node answers as up and
normal (nothing to check against, e.g. a single-node cluster), when a node with data finds a down node in the ring
that no inventory host accounts for (it may be this node under an old address), when the node is not in the
``cassandra_hosts`` group or its live ``cassandra.yaml`` names another cluster than the inventory's (or the stock
``Test Cluster``), when Cassandra runs on the node with other nodes in its ring, does not answer, or runs without a
``cassandra`` unit to stop it, when a directory can't be read, and for a path
that looks wrong: empty or relative, ``/``, a system directory, a top-level directory that is not a mount point, a
home, the package's storage root, another program's directory under ``/var/lib``, a directory holding another mount
point, the config or the logs, one directory inside another (links resolved), or a live ``cassandra.yaml`` that can't
be read. The directories are checked again, links resolved, just before the delete.
The run shows what it would stop and delete, directory by directory, then asks once (``cassandra_operation_confirm:
false`` skips the question); ``--check`` shows it and changes nothing. A second run finds nothing to do.
``add_node`` and ``replace_node`` (``cassandra_add_node_reset``, ``-e cassandra_replace_node_reset=true``) work out the reset
before their screen, show what it deletes there (a ``data loss`` warning per node), and their one question covers it.


Removing a dead node
--------------------

When a node is dead for good and will not be replaced, take it out of the inventory (or mark it
``cassandra_node_state: absent``) and run ``remove_dead_node`` with it in ``cassandra_target_nodes``: its address, its
host ID, or its inventory name when marked absent. ``removenode`` streams its ranges from the other replicas.
``cassandra_dead_node_method: removenode_force`` finishes a removal of that node that is stuck. It runs on the node
coordinating the removal, or else on one whose ring shows it ``DL`` (dead, being removed), and never while another
node is leaving or being removed, since ``nodetool removenode force`` finishes every removal or decommission that node
knows of; it checks the node is gone afterwards, and does nothing when the node is already out of the ring.
``assassinate`` removes it from gossip without streaming, only when ``removenode`` can't finish: data it held alone is
lost, repair afterwards. After the plan's question, ``assassinate`` asks a second one of its own: type the dead node's
address. Without a terminal, give it in ``-e cassandra_dead_node_assassinate_confirm=<its address>``;
``cassandra_operation_confirm: false`` does not skip this question. Run again after an interruption, ``removenode`` waits for the removal of that node still in
progress (the token the coordinator removes tells whose), whichever node of the run coordinates it, and does nothing
when the node is already out of the ring. A node being removed (its gossip state, or ``DL``) that no node of the run
is removing (a removal coordinated from outside ``cassandra_hosts``, or whose coordinator restarted) is refused rather
than removed a second time: ``-e cassandra_dead_node_new_removal=true`` starts a ``removenode`` once none runs
anywhere.


Datacenters
-----------

``add_datacenter`` adds a datacenter: put its nodes in the cluster's group, all with the new ``cassandra_dc``, then
run it with them in ``cassandra_target_nodes``, the keyspaces that get replicas there in
``cassandra_datacenter_replication`` (``{"orders": 3, "system_auth": 3}``; NetworkTopologyStrategy only) and an
existing datacenter to stream from in ``cassandra_rebuild_source_dc``. The nodes join one at a time without
streaming, the keyspaces are altered, then each node streams those keyspaces (``nodetool rebuild``). Make one node per rack
of the new datacenter a seed afterwards.

``remove_datacenter`` (``-e cassandra_target_dc=dc3``) alters the keyspaces so they keep no replica there, then
removes its nodes one at a time. Move that region's clients first, and take its seeds out of ``cassandra_seeds``.


Starting nodes
--------------

``start_nodes`` starts nodes that are down: one after an OOM or a crash, one stopped by hand for maintenance, a rack,
a datacenter, or every node. Its nodes are the cluster's nodes ``--limit`` keeps (Ansible's patterns: names, groups,
lists, exclusions such as ``'!node9'``); without ``--limit``, every node of the cluster, and the plan says so
(``target: every node of the cluster (no --limit)``). A node already up is said and left as it is.

The seeds start first. ``-e cassandra_parallel`` says how many start at once: ``one`` (the default), ``rack`` (the
nodes of a rack together, rack by rack), ``dc`` (the nodes of a datacenter), ``all`` (every node at once),
``node_per_dc`` (one node of each datacenter together) or ``rack_per_dc`` (one rack of each datacenter). One node of
each rack together is not offered: with RF 3 on three racks, two replicas of a range down. The run asks a question
only with ``all``, its plan saying how many nodes start at once; with any other parallelism the checks below decide.
Another node of the cluster down (``DN``, or a state not known), one the run does not start, refuses the run: the
cluster is not healthy. The refusal names those nodes; the ways out: start them with this run (its ``--limit`` with
theirs), or ``-e cassandra_force=true`` to go on with them down (said on the plan).

Before the plan, each target is read, nothing changed: its unit as systemd last saw it (how it ended: stopped,
killed by a signal, the OOM killer, an exit status), whether a Cassandra JVM still runs (its pid and uptime), and its
``system.log`` (in ``cassandra_log_system_dir`` when that is a path, else ``cassandra_log_dir``), read after its two
newest rotated files as one stream: when it last served (the last line of its last run that listened for CQL
clients or went NORMAL itself; any start line ends that run, a start failing on its yaml too, so a later failed
start never resets it; no such run read but a start: the last line before the first start read, else, the stream
starting with a start, at least since its first line), its last line, and its lines since its last start. Also the kernel's OOM kill of its JVM,
the JVM crash files (``hs_err_pid*.log``) and heap dumps, and the free space of its data, commitlog, hints and saved
caches directories. The ring is read from a node outside the targets, else from a target whose JVM runs, with the
``gc_grace_seconds`` of the tables and views (cqlsh, ``cassandra_cql_username``). The tables of
``plugins/filter/cassandra_node_ops.py`` give the whole rule; in short, a target is refused (nothing started):

- not reached over ssh, without the result of its checks (a task failed on it), not in the ring (way out: empty it
  with ``reset_node``, then ``add_node``) or in a state ``nodetool status`` does not know (``?``), a JVM that runs
  while the ring sees it down (just started: wait; else stop it first) or joining, leaving or moving (wait), its unit
  active with no JVM, no JVM while the ring sees its address up (the inventory's address is wrong);
- past ``gc_grace_seconds``: its data may hold deletes whose tombstones the other replicas have purged, starting it
  would bring the deleted data back. While a node is up, judged on its down time: since it last served; no run of
  it that served read, at least since its last line before a start, or since the first line read (a lower bound,
  which still refuses past ``gc_grace_seconds`` and gets the repair caveat below); no start read either, since its
  last ``system.log`` line. After an outage of the whole cluster (no node up, every node a target), judged on how
  long before the last node to serve it last served: nodes stopped together start; one that crashed weeks before,
  or whose last served time is not read, is left down with a warning and a TODO for once the others are UN
  (``gc_grace_seconds`` not read, nothing being up to run cqlsh: the limit is ``max_hint_window``, and the TODO is
  ``start_nodes`` for it, which then reads them). The tables concerned are named. The ways out, in this order:
  ``replace_node`` of the node by itself, emptied first (``cassandra_replace_node_reset``: its data streamed again
  from the other replicas, RF 2 or more in its datacenter, no delete comes back; a seed out of ``cassandra_seeds``
  first, with ``change_seeds``), by another host, or ``-e cassandra_gc_grace_checked=node3`` when those deletes may
  come back. Several such nodes: each command once, the nodes listed. A resume after a stop keeps the nodes an
  outage forgave in its ``cassandra_gc_grace_checked``;
- the tables' ``gc_grace_seconds`` not read (cqlsh) while it was down longer than ``max_hint_window``, or since a time
  not known (way out: the same);
- a data, commitlog, hints or saved caches directory under 1 GiB (or 1%) free, or mounted read-only;
- its ``system.log`` not found, or a cause found since its last start that would come back: out of memory
  (system.log, the kernel, a heap dump), a JVM crash file, a corrupt SSTable, a disk error, a commitlog replay error,
  a startup error. Read it, fix it, then ``-e cassandra_crash_checked=node3`` starts it once (the cause is then a
  warning of the plan; names or addresses, only targets). A crash file of a time not known (no start time read) is a
  warning. After a start that failed, "since its last start" is that start: its startup error, not the first crash
  (read the older lines too); the resume command of that stop names the node in ``cassandra_crash_checked``.

A target already UN with its JVM running is said (``UN: nothing to start``); with every target so, the run ends with
``NOTHING TO DO`` and the warnings about the other nodes. A node down longer than ``max_hint_window``
(``max_hint_window_in_ms`` on 4.0), or since a time not read, is a warning in the plan and, once the run is done, a
``NEXT`` with the repair to run on it (``nodetool repair --full``) and how long is left before ``gc_grace_seconds``:
the run never repairs. Another node of the cluster joining, leaving or moving is only a warning; one down refuses the
run (above), forced: a warning, and the ``start_nodes`` command for it at the end. The same warning for several nodes
is said once.

The plan names each node with its address, datacenter and rack, how long it has been down and how it ended, after
the run's root on the nodes to start was checked. Each batch is started once (a failed start is never tried again:
the run stops with what failed, the state it left and the resume), waited for until it has joined, then the cluster
is checked from it, the nodes outside the batch not judged. ``-e cassandra_rolling_resume=true`` resumes a run with
the same ``--limit`` (its progress file is named after it); ``--check`` shows the plan and the checks. The times are
the node's own (its clock, its time zone).

.. code-block:: console

    $ ansible-playbook -i inventory community.cassandra.start_nodes --limit node3
    $ ansible-playbook -i inventory community.cassandra.start_nodes --limit node3,node4 -e cassandra_parallel=rack


Stopping and restarting nodes
-----------------------------

``stop_nodes`` drains and stops nodes for maintenance; ``start_nodes`` starts them again. ``restart_nodes`` drains
and restarts them, each batch waited for until UN before the next, the cluster checked before and after each batch;
it does what ``rolling_restart`` does, with the same targets and parallelism as ``start_nodes``: the cluster's nodes
``--limit`` keeps (every node without ``--limit``, said on the plan), ``-e cassandra_parallel`` ``one`` (the default),
``rack``, ``dc``, ``all``, ``node_per_dc`` or ``rack_per_dc``.

Before anything changes, the ring and the keyspaces' replication are read once (cqlsh as the login user,
``cassandra_cql_username``), and each batch is judged with ``cassandra_can_go_down``
(``plugins/filter/cassandra_can_go_down.py``): per keyspace and datacenter, the batch plus the nodes already down
against what ``LOCAL_QUORUM`` can lose (``min(RF, nodes) - (RF // 2 + 1)``). ``stop_nodes`` judges its whole target
at once, as its nodes stay down. The cluster's health and that judgement decide:

- every node UN and each batch within what ``LOCAL_QUORUM`` can lose (``one``, ``rack``, ``node_per_dc``,
  ``rack_per_dc`` when the replicas allow it): the run goes on, no question;
- every node UN and a run that takes ``LOCAL_QUORUM`` away: ``dc``, ``all``, or a batch with more replicas of a range
  down than that (RF 1 or 2: a single replica down). The plan's ``WARNING`` says how many nodes go down at once and
  what that takes out (a datacenter, the whole cluster, or the keyspaces whose ``LOCAL_QUORUM`` fails), then the run
  asks; ``-e cassandra_operation_confirm=false`` skips the question. ``system_traces`` and ``system_distributed`` in
  ``SimpleStrategy`` are only a warning (stock keyspaces);
- another node down (``DN``, or a state not known), one the run does not act on: refused, the cluster is not healthy,
  even when the run would add no risk. The refusal names those nodes; the ways out: start them first
  (``start_nodes --limit`` them, forced when this run's own nodes stay down meanwhile: a stop run again, a
  resume; a ``restart_nodes`` target down is started in the same run), then run again, or
  ``-e cassandra_force=true`` to go on with them down
  (``cassandra_rack_force``, ``rolling_restart``'s name, is read the same). Forced, those nodes are counted down by
  each batch's judgement (the question above when the run then takes ``LOCAL_QUORUM`` away), and the health checks
  between batches expect them to stay down (not waited for).

The keyspaces' replication is read from the first node that answers cqlsh (a drained node does not; 3 nodes tried
at most); none does: refused the same way, the nodes tried named (``cassandra_force`` goes on, and asks). Another
node joining, leaving or moving is a warning (writes need its pending replicas too); ``LOCAL_QUORUM`` failing already
(fewer nodes in the datacenter than it needs) is a note. The seeds
are judged (every seed down at once is a warning) only when the run holds every node (no ``--limit``). Refused
whatever ``cassandra_force``: the ring not read, a node of the run not in the ring, or joining, leaving or moving; a
node of the run down is left out by ``stop_nodes`` (nothing to stop: a stop run again) and refused by
``restart_nodes`` (``start_nodes`` for it, or leave it out with ``--limit``).

``-e cassandra_reboot=true`` reboots the hosts: ``restart_nodes`` drains each node and reboots its host (as
``rolling_reboot``), ``stop_nodes`` stops Cassandra, keeps it from starting at boot, then reboots the host and checks
Cassandra stayed down (``start_nodes`` enables it at boot again). A stop of ``restart_nodes`` resumes with
``-e cassandra_rolling_resume=true``, the same ``--limit`` and the same ``cassandra_parallel``: the batch the
interrupted run stopped in first, whole, its nodes left down counted in it (a batch that takes ``LOCAL_QUORUM`` away
asks, as in any run), the cluster checked before and after each batch; ``stop_nodes`` runs again, the
nodes already down left out.

.. code-block:: console

    $ ansible-playbook -i inventory community.cassandra.restart_nodes --limit node3
    $ ansible-playbook -i inventory community.cassandra.restart_nodes -e cassandra_parallel=rack
    $ ansible-playbook -i inventory community.cassandra.stop_nodes --limit node3,node4
    $ ansible-playbook -i inventory community.cassandra.stop_nodes --limit node3 -e cassandra_reboot=true

Rack maintenance
----------------

``stop_rack`` stops every node of one rack at once (``-e cassandra_target_dc=dc1 -e cassandra_target_rack=rack2``),
each one drained with ``nodetool drain`` (a node that does not answer is stopped all the same) then stopped. With at least as many racks as replicas in the datacenter, one rack down is one
replica down: it refuses a keyspace with more replicas in the datacenter than racks, a SimpleStrategy keyspace with
RF above 1 (it ignores racks), and a node already down elsewhere in the datacenter; ``-e cassandra_rack_force=true``
goes on despite any of them (``rolling_restart`` in rack mode too). It also refuses, whatever ``cassandra_rack_force``,
when the ring (``nodetool status``) does not have the datacenter, or a node of the rack in that rack, as the inventory
names them (``cassandra_dc``, ``cassandra_rack``). With RF 2 it warns that
(LOCAL_)QUORUM fails while the rack is down.

``start_rack`` starts the rack again and checks the cluster from a node of the rack and from a node outside it, up
for long; when it waits, it reads again from another node of the rack first. The rack's nodes must be UN; the rest
of the cluster is only a warning, unless the ring puts a node in the rack. The tables of the
``cassandra_start_rack`` filter (``plugins/filter/cassandra_start_rack.py``) give the whole rule; in short:

- each node of the run is placed in the ring by its Host ID (``nodetool info`` on it, 70 seconds at most),
  whatever its address. Any other host (left out by ``--limit``, outside the rack) by the addresses its variables
  and facts give, then by what its names resolve to on the controller, taken only for a ring node the ring puts in
  that host's own datacenter and rack (a host out of the play or not reached has no facts). An address several
  hosts give (a copy-pasted ``cassandra_listen_address``, a stale ``ansible_host``) names the ring node there after
  the one of them the inventory puts in that node's datacenter and rack, else after none (its address);
- a node of the run whose Host ID is not read (``nodetool info`` failing on it, no ``ID`` line in its output, or
  two nodes of the run giving one) stops the run with what was seen; it alone is read again, after the wait for
  the rack's nodes down (its JVM down, the ring sees it down too). The ring node at its own address is named
  after it, and the way out is to fix it (no remedy for a node lost for good: nothing says it is). One whose
  Host ID no ring read has stops it too;
- a node of the rack is every node the inventory or the ring puts in it, under ``--limit`` too;
- a node of the rack the ring puts in another rack is a warning line under the success, with both racks;
- a node of the rack not reached over ssh stops the run at once; one not UN, or whose ``nodetool status`` fails,
  stops it (a node down: after waiting for it to come back; way out: run ``start_rack`` again);
- a node of the rack left out by ``--limit`` (this run does not start it) and not UN is not waited for. The run
  succeeds once the other nodes of the rack in the ring are UN. A warning then names the node left out, in its
  state of the last read, and what to do: down, the ``start_rack`` command that starts it;
  joining, leaving or moving, wait for it to finish. Its ``--limit`` is that node, the node outside the rack this
  run read from and a node of the run seen UN: the ring is then read from them too. The other nodes left out stay
  as they are;
- the warning names a node left out by its inventory name when it is placed; else by its address. A ring node no
  host is known by is taken for a node left out only while that node is not placed and every node of the run is
  (a node of the run not placed: it is the rack's, waited for while down, as it may be that node);
- when the ring is read only from nodes of the run, before and after any wait (``--limit`` leaves out every other
  node, none is reached, or its ``nodetool status`` fails), the run says so: ``the ring as seen from node2 only``.
  A node always sees itself UN;
- a node outside the rack not UN for the node outside the rack read from (down, joining, leaving, moving...), not
  reached over ssh (placed: known by an address, or a name the controller resolves), or whose ``nodetool status``
  fails, is a warning row, not waited for; one only nodes of the rack see not UN (no node outside the rack read, or
  its read failed; just started, they may still see it down) is waited for first;
- with every node of the rack placed and UN, a ring of another size than the inventory is a warning line, and
  a schema disagreement a warning row per node on another version, when the rack is on one version held by more
  than half of the nodes ``describecluster`` lists, a node outside the rack among them (the rack alone on its
  version may be the one behind: it stops); with ``cassandra_allow_mixed_versions``, a schema disagreement is a
  warning row of its own;
- the rest stops the run, as in any cluster check: streams on the node of the rack it checks from (a bootstrap
  elsewhere streaming to it), ``nodetool status`` failing on every node read from, a ring size or schema
  disagreement otherwise.

Once the rack is UN, the run says so, then names the rack's nodes the ring has UN, one per line
(``Rack r2 (dc1), every node is UN:``); a warning follows it when the rest of the cluster has one.
The warning ends with the ``health_check`` command, and the run succeeds. Repair the rack's
nodes if they were down longer than ``max_hint_window``. It first checks the cluster
name on a node of another rack; when none answers (or the rack is the whole cluster) and ``cassandra_cluster_name``
is the role default ``Test Cluster``, it stops (``-e cassandra_accept_default_identity=true`` goes on).


Restarting
----------

``rolling_restart`` drains each node, restarts it and waits until it and the cluster are healthy again before the
next one. ``rolling_reboot`` does the same with a reboot of the host (OS patching), waiting up to
``cassandra_reboot_timeout`` seconds for it to come back. Both show their screen and ask
once first. On a big cluster,
``-e cassandra_rolling_mode=rack`` restarts all the nodes of a rack together, rack by rack, when the replication
allows losing a rack (see `Rack maintenance`_).

To move a cluster to another Java, set ``cassandra_java_version`` in the cluster's ``group_vars`` and run
``update_java``: node by node, it installs that Java, makes it the default ``java``, writes the config and restarts.
It refuses a Java the series does not support (see below), and warns about ``cassandra_jvm<N>_*`` settings meant for the old
Java (with the lines to add for the new one) and about CMS, which Java 17 does not have. The systemd unit drains the node on stop as well (``cassandra_service_drain_on_stop``), so a plain
``systemctl stop cassandra`` or a reboot outside Ansible is clean too. A node's own unit kept as found
(``cassandra_service_unit_manage: false``) may not: these playbooks drain it with ``nodetool`` even with
``cassandra_operation_drain: false``.

Where Java comes as a JDK tarball rather than a package, give it in ``cassandra_java_tarball``, a URL or a file on the
controller, with ``cassandra_java_version`` naming its major version:

.. code-block:: yaml

   cassandra_java_tarball: https://mirror.example.com/java/jdk-17.0.12_linux-x64_bin.tar.gz
   cassandra_java_tarball_checksum: "sha256:..."
   cassandra_java_version: "17"

It is unpacked into ``/opt/cassandra-java/<tarball name>`` (``cassandra_java_tarball_dir``) and made the system
``java``. The Cassandra packages depend on Java: on Debian/Ubuntu, a small local package (``cassandra-java-tarball``)
declares the tarball's Java to apt, and the packages install normally. On the RedHat family they are installed
without their dependencies (``rpm --nodeps``), plus the ones Cassandra needs to run: ``dnf check`` then reports the
Java dependency as missing, and a plain ``dnf upgrade`` that finds a newer Cassandra would install a Java package to
satisfy it (the tarball stays the system ``java``): exclude the cassandra packages from routine upgrades
(``excludepkgs``, versionlock).
``update_java`` moves a cluster to a new tarball the same way as to a new package.

Where a ``JAVA_HOME`` or a ``PATH`` names a symlink to the Java in use rather than the Java's own directory (e.g.
``/apps/java/jdk -> jdk-11.0.30``), give that link in ``cassandra_java_link``: ``cassandra_install`` and ``update_java``
keep it pointing at the Java home in use (the tarball's directory, or ``cassandra_java_home``), moving it to the new
Java before the restart, and back on a rollback (``cassandra_java_home`` set to the old one). A link that already
leads there is left as it is; a path there that is not a symlink is refused. ``import_cluster`` sets it when
``/usr/bin/java`` leads to the running Java through such a link.

Before its question, ``update_java`` reads the ``JAVA_HOME`` each node's Cassandra would restart with, wherever it is
set: the unit's ``Environment`` (``cassandra_service_environment``; the unit itself when it is kept), its drop-ins and
``EnvironmentFile``, ``/etc/default/cassandra`` for a unit generated from an init script, and the first
``cassandra.in.sh`` that ``bin/cassandra`` reads. One that leads to another Java than the new one (resolved; a
``JAVA_HOME`` that is ``cassandra_java_link`` follows it) stops the run before any node is drained, also under
``--check``, saying where it is set. A node left drained (``Mode: DRAINED``, e.g. by a run that stopped there) is
refused too, with the resume as the way out. After each restart, the java the node runs (its binary and its full
version) must be the one installed for it, not only of the same major: else the run stops at that node, saying the
``JAVA_HOME`` it was started with.

With several clusters, the mirror can offer one tarball per Java major in ``cassandra_java_tarballs``, set once for
all of them (here a ``group_vars/all`` file shared by the inventories), and each cluster only names its Java:

.. code-block:: yaml

   # inventories/_common/group_vars/all/mirror.yml
   cassandra_java_tarballs:
     "11":
       url: https://mirror.example.com/java/OpenJDK11U-jre_x64_linux_hotspot_11.0.28_6.tar.gz
       checksum: "sha256:..."
     "17":
       url: https://mirror.example.com/java/OpenJDK17U-jre_x64_linux_hotspot_17.0.16_8.tar.gz
       checksum: "sha256:..."
     "21":
       url: https://mirror.example.com/java/OpenJDK21U-jre_x64_linux_hotspot_21.0.8_9.tar.gz
       checksum: "sha256:..."

   # inventories/<cluster>/group_vars/<cluster>/main.yml
   cassandra_java_version: "17"

``url`` may also be a file on the controller, and ``checksum`` is optional but recommended. Each tarball is unpacked
in a directory named after its file: give each version a file of its own name. An entry may carry its own
``username``/``password``; without them, a tarball on the same server (scheme, host and port) as ``cassandra_install_url`` gets the mirror's
credentials (see the air-gapped section). An explicit ``cassandra_java_tarball`` still wins. With tarballs on offer, a ``cassandra_java_version`` without one is
refused (with the versions on offer), unless the node has ``cassandra_java_home`` or ``cassandra_install_java:
false`` (Java set up by other means, no tarball taken). A cluster on Java packages moves
to the tarball on its next run (the running nodes switch at their next restart; with ``cassandra_offline`` and a URL the
run stops instead): ``cassandra_java_tarballs: {}`` in its
``group_vars`` keeps it on packages; remove that line and run ``update_java`` to move it node by node. Once unpacked, the Java's ``release`` file must name that major version: a
tarball of another Java is refused, and unpacked again on the next run once its entry is fixed. A Java already there
(a tarball unpacked earlier, ``cassandra_java_home``) is checked the same way before anything changes, so
``update_java`` and ``upgrade`` stop before stopping a node whose Java does not match. ``update_java``
follows the same entries: change ``cassandra_java_version`` and run it.

The Java each series runs on is checked by ``cassandra_install``, ``update_java`` and ``upgrade`` alike: 8 or 11 for
4.0 and 4.1, 11 or 17 for 5.0. 5.0 starts on Java 21 (as on 17) but does not support it (that comes with 6.0):
``cassandra_java_allow_unsupported: true`` installs it anyway, at your own risk.

EL 10 (RHEL, Rocky, AlmaLinux 10) has no Java 11 or 17 package, only 21 and 25, which Cassandra 4.x and 5.0 do not
run on: give a Java tarball there (``cassandra_install`` stops and says so otherwise), or ``cassandra_java_home`` for
a Java installed by other means. Its ``python3`` (3.12) suits 5.0's cqlsh but not 4.x's, and EL 10 has no
``python3.11``: with 4.x, install a Python 3.11 by other means and give it in ``cassandra_cqlsh_python``.


Clocks
------

Cassandra orders the writes to a cell by their timestamps: the latest wins. A timestamp comes from a clock, the
client's or the coordinator's (``cqlsh``, drivers without client-side timestamps, the ballots of lightweight
transactions), and TTLs and tombstones expire by the node's clock. A node whose clock is ahead stamps writes in the
future: an update or a delete of the same data stamped by a correct clock loses against them until real time catches
up, silently. The clocks of the nodes must agree closely, and never jump back under a running Cassandra.

``sync_clocks`` shows, for every node at once, what its time sync daemon reports (chrony: ``chronyc tracking`` and
``chronyc sources``; systemd-timesyncd: ``timedatectl timesync-status``; ntpd: ``ntpq -pn``): the service, whether it
is synchronised, its source, its offset and the daemon's error bound (half the root delay plus the root dispersion),
then a verdict. A node is in sync when it is synchronised to a source and its offset plus the error bound is within
``cassandra_clock_max_offset_ms`` (50 ms by default). A node that follows only its own clock (``local stratum``) is
not synchronised. The sources are compared too: nodes that share no configured server and follow different ones get a
warning (each may be within its source while the sources differ); give every node the same servers, and never mix
sources that smear leap seconds with sources that step them. A node with no daemon to ask (a container: its clock is
the host's) is compared with the others by the dates collected over SSH, a coarse measure that only counts a gap over
a second.

.. code-block:: console

   $ ansible-playbook -i inventory community.cassandra.sync_clocks --check   # shows, changes nothing
   $ ansible-playbook -i inventory community.cassandra.sync_clocks

The real run asks once, then brings time sync up where it is missing, the way ``cassandra_linux`` sets it up:
installed (unless ``cassandra_offline``), enabled, started. It writes no NTP configuration: the site's
``chrony.conf`` stays as it is, and ``cassandra_linux_timesync: false`` leaves a node's time sync alone. Where
Cassandra does not run, and where the correction is small (within ``cassandra_clock_step_ms``, 400 ms: the daemon
slews the clock, no jump), that is done live, on those nodes at once. A running node whose clock needs a step (a
larger offset, or one that cannot be measured before its daemon starts: only ``chronyd -Q`` measures it, and a start
must stay under the site's chrony ``makestep`` threshold) gets a restart window, one node at a time, as
``rolling_restart`` does: the cluster checked, the node drained and stopped, time sync started and synchronised, the
clock stepped (``chronyc makestep``; systemd-timesyncd steps by itself past 400 ms when it syncs), Cassandra started,
the cluster checked again. An interrupted run is run again, the same command: the clocks read again say what is
left, and a node it left drained or stopped gets its window first, Cassandra started again.
A node where Cassandra runs whose clock is ahead gets a warning about the writes it stamped meanwhile:
ahead by more than ``cassandra_clock_max_offset_ms`` as its daemon says when it is synchronised (its error bound
alone is no clock ahead), or as ``chronyd -Q`` measured it when no daemon runs; otherwise, with no daemon or one not
synchronised, by more than a second as the dates collected over SSH say against the other synchronised nodes (one of
them: the gap to it; several: their median), the warning naming up to three of them (more: their count). With no
synchronised node, a container is compared with the other containers the same way, whatever its verdict, and its
row shows that same figure (``+1.60 s vs the other containers``); never with a node with no time sync or not
synchronised (its clock may be the one that drifted); any other node gets no warning. A node synchronised to a wrong source is not
detected by the dates: its daemon says it is in sync, and the dates over SSH include the SSH delay. What it cannot
fix (a source unreachable, a container's clock, a time sync left alone) is said, and the run ends failed. ntpd is
only read: a step it needs is left to it (``ntpd -g`` at its start) or to a move to chrony; an installed but stopped
ntpd is not replaced.
``sync_clocks`` is not monitoring: it schedules nothing and alerts no one.

``create_cluster`` and ``add_node`` check the clocks the same way before they start any node (after ``cassandra_linux``
started time sync, waiting up to ``cassandra_clock_sync_timeout`` seconds for it to synchronise), the running nodes too
for ``add_node``. A node off by more than the threshold, or without a synchronised source, stops the run with nothing
started, and the way out: ``sync_clocks``, or the NTP configuration of these nodes (a daemon still converging when
that wait ran out: run again later, or raise ``cassandra_clock_sync_timeout``). ``health_check`` shows the
clocks the same way (its ``CLOCKS`` block), a clock not in sync one of its problems. ``-e cassandra_clock_check=false``
skips the check and the block, for clocks kept in sync by other means.

chrony is the safer daemon: systemd-timesyncd follows one server, reports the offset of its last poll only, slews a
smaller offset through the kernel at most 0.5 ms per second (minutes: ``sync_clocks`` says so rather than waiting),
and steps the clock by itself whenever it is off by more than 400 ms, Cassandra running or not. chrony's own ``makestep``
setting (``makestep 1 3`` in most distributions) only steps in its first updates: a large offset found later is
slewed, at most about 83 ms per second.

Changing the seeds
------------------

Change ``cassandra_seeds`` in the inventory first, then run ``change_seeds``. It writes the new list on every node
and loads it live, no restart needed. Other configuration differences it finds are shown, not applied. ``topology``
applies it the same way, between its adds and its removals, and ``add_node`` and ``decommission_node`` do when the
seed list changes with the nodes they add or remove.

If you replace a seed, update the clients' contact points as well.


Upgrading
---------

Set the target in the cluster's ``group_vars``: ``cassandra_version`` (the series), ``cassandra_package_version``
(the exact version) and ``cassandra_java_version`` (explicitly: keep the current Java, or change it in the same
pass). Then run ``upgrade`` once per phase, with ``-e cassandra_upgrade_phase=``:

``preflight``
    Checks the cluster, the upgrade path (4.0 to 4.1 or 5.0, 4.1 to 5.0, or a newer patch), Java, settings the
    target series no longer has, disk space, and shows the target configuration. Changes nothing.
``prepare``
    After you confirm that backups and repairs are paused and the schema frozen: a snapshot and a copy of the
    configuration on every node.
``canary``
    Upgrades one node (``-e cassandra_target_nodes=<node>``, default the first non-seed by datacenter, rack and name,
    else the first node).
    Watch it.
``rolling``
    Upgrades the others, datacenter by datacenter, rack by rack, one node at a time. Re-run it to resume: upgraded
    nodes are skipped.
``sstables``
    Rewrites the sstables in the new format, node by node (``-e cassandra_rolling_resume=true`` resumes an
    interrupted run).
``cleanup``
    Removes the pre-upgrade snapshots.

From 4.x to 5.0, keep ``cassandra_storage_compatibility_mode: CASSANDRA_4`` until every node runs 5.0: 5.0 nodes
then keep writing what 4.x nodes can read. Then set ``UPGRADING`` and run ``apply_config``, then ``NONE`` and run
``apply_config`` again. ``NONE`` is the point of no return.


Changing the configuration
--------------------------

Before writing anything, :ansplugin:`community.cassandra.cassandra_config#role` renders the files into a temporary
directory on the node and shows a diff against the live files. Passwords are shown as ``****``.

On a node that is not blank (a system keyspace in its data directories, or Cassandra running: see where a node
stands in the operator output guide), it then asks for confirmation (``yes`` or ``y``; the cluster named above the
question, as every confirmation of the collection; why each node is asked after its files), once for all the hosts of
the batch. ``no``, three answers that are neither, or no terminal to answer stop the whole play there, its later
``serial`` batches and its blank nodes too (``config not written``). ``cassandra_config_confirm: false`` applies
without asking, ``true`` always asks. It refuses outright to change the settings a node keeps for life (see
`Inventory`_) unless ``cassandra_config_force_identity_change: true``.

The diffs come before the question, once for the batch, as ``apply_config`` shows them: the nodes with the same
diff together (``same diff on group 1 (17)``, the groups listed above), at most 3 diffs a file, the asked
nodes' first, then the biggest groups, 20 lines each; ``-v`` shows them all, whole. Run with ``--check`` to
only see the diff: the same view when a node would be asked, no question. With ``cassandra_change_report_dir``
set, every role also writes what it changed, or would change under ``--check``, to that directory on the
controller.

The role never restarts Cassandra. When it changed the files of a running node, it says so.

Whether a running node still has to be restarted for its config is told by content: the roles record the checksums
of the files Cassandra reads (``cassandra.yaml``, ``cassandra-env.sh``, the jvm options, rackdc, logback) and of its
systemd unit at each start, and before the roles first change the config or the unit of a node started another way
(e.g. imported). Other files of the conf dir
(keystores, backups) do not count. A node with no record, whose files were written after Cassandra started by
something else, is not restarted by ``apply_config``, which names those files once for the run, with their nodes:
run ``rolling_restart`` if they changed a setting. A ``logback.xml`` is reread by logback only if the one Cassandra
started with had ``scan="true"``, which is not known then: it is named too.

To change the configuration of a running cluster, use ``apply_config`` instead of running the role: it shows the
settings that differ, asks once, then writes at once the nodes it does not restart (the cluster checked before and
after them), and goes node by node for the others, writing the files and restarting the node, with the cluster
checked before and after each one. Nodes whose configuration does not change are not touched, except a node still
running with an older configuration than the one on disk (written by the role, or by a run that stopped before the
restart), or with an older systemd unit (e.g. a new ``cassandra_group`` written by ``cassandra_service``): it is
restarted too. A node whose files only need another owner, group or mode gets them without a restart (Cassandra reads
its config when it starts). A file with the same settings as the role's written another way (e.g. taken over by
``import_cluster``) takes the role's text without a restart: when the role's header line (``Managed by Ansible ...:
change the role variables, not this file``) is all it lacks, that line alone, the rest of the file as it is, shown
apart in the table (``Header "Managed by Ansible" (a comment, no restart)``, each file with its nodes) and in what the
node gets (``write, no restart (the role's header line added: a comment, no setting changes)``); else the role's text
whole, shown with its diff (``(comments, layout)``) and ``write, no restart (comments and layout rewritten: no setting
changes)``. It is written in place, in the same file (its owner, mode and SELinux context kept), not by a new file
renamed over it: a write cut short (a full disk, a crash of the host) may leave the
file part written, which Cassandra reads at its next start; the plan says the files it goes to. After an import, the
first ``apply_config`` rewrites the files that differ from the role's only where Cassandra reads nothing (the header
line, comments and layout, the heap in ``jvm-server.options`` rather than the options file of the node's Java, a
``cassandra.yaml`` key its Cassandra rejects removed, the stock JMX password file line back where the JVM never reads
it), the
ones ``import_cluster`` lists (whether a node restarts: the plan of ``apply_config --check``); the next one finds
nothing to do. A file kept by hand (``cassandra_config_keep_files``, ``import_keep_hand_edits``) is not touched. A node where Cassandra is not running gets its config too: started once written when its
unit failed (e.g. Cassandra could not read its config, or it crashed), left stopped when it was stopped (a stop that
ended in a failed unit too). A Cassandra running outside its ``cassandra`` unit (not in the unit's control group: started by
hand, or by a script of its own) whose config needs a restart is refused before any change: a restart through the unit
would start a second Cassandra next to it (``--check`` goes on and says it on the node). Each node's health check needs another node up to read the ring from: a cluster with
no node running is not handled. What changes comes under ``WILL CHANGE`` (``WOULD CHANGE`` under ``--check``), 79
columns at most: the nodes with the same changes together (``the same on all 24 nodes`` on the title line when they
all are, else ``on 6 nodes: node01..node06``, a group each), each file under them with what it gets (``rewritten``,
``rewritten: comments and layout only``, its owner and mode), its lines marked ``+`` (added), ``-`` (removed), ``~``
(kept, at another line: one row, never an added and a removed one), a value changed as ``a -> b`` (a ``cassandra.yaml``
key, a nested one as ``parent.key``; ``-Dname``, ``NAME=``), with where a line moved from or to between the JVM's files;
the role's header line added (a comment) and the OS settings (the read-ahead in KB) in blocks of their own, passwords
as ``****``. A real run (and ``--check`` with ``--diff``) shows each file's unified diff under it, once per group of
nodes with the same one: at most 3 diffs a file, the biggest groups of nodes first, 20 lines each (a diff line as it
is, never cut), then a line that says how many more lines or diffs are in the file; every diff is in full in
``reports/<cluster group>/apply_config-<stamp>.diff`` (under ``--check`` too), which a real run names last
(``full diff:``), as ``--check`` without ``--diff`` does. Ansible's own diffs of each task are not shown. Then
``WHAT HAPPENS``: the nodes done at once, the ones done one node at a time (a restart, a start, a firewall change),
the restarts, and what each node gets, the nodes with the same outcome on one line, with why a node is not restarted
(its own reason, e.g. ``jmxremote.password: read at each JMX login``; with none, ``the running Cassandra keeps what
it read until its next restart``), 79 columns at most. A real run shows them before its question (which names the
most disruptive effect: ``Apply changes and restart Cassandra on node1?``) and ends with what each node got;
``--check`` shows no plan: its recap is the plan, said once (the verdict with the restarts first, ``nothing was
changed (--check)``, ``WOULD CHANGE``, ``WHAT HAPPENS``, the warnings).

Each run writes its report on the controller, next to the import's ``report.txt``:
``reports/<cluster group>/apply_config-<YYYY-MM-DD-HHMMSS>.txt`` (``apply_config-check-...`` under ``--check``), where
``reports`` is in the directory of the ``ansible.cfg`` Ansible used, the project's (not ``~/.ansible.cfg`` or
``/etc/ansible/ansible.cfg``), else next to the inventory's dir (``cassandra_run_report_dir`` gives another dir). It has the collection's
version and commit, when the run started and ended, a real run's plan (``WILL CHANGE``, ``WHAT HAPPENS``, the checks'
notes), its recap (what each node got, every warning in full), and when each node's turn started and how it ended;
a run that stopped at a node has its stop as said on the screen instead of the recap. ``--check`` writes its recap
(the differences, what a real run would do, the warnings). Secrets are masked in it, as on the screen, and the
file is written mode ``0600`` (its owner only). The reports are the record of the runs: commit them with the
inventory as an audit trail, or leave ``reports/`` out of it (``.gitignore``); they hold no secret in clear but name
the hosts. The last 20 reports are kept
(``cassandra_run_report_keep``), the oldest removed after a run. A report that cannot be written is said in a
warning; the run goes on. The former limits file of a node with ``cassandra_linux_manage: false`` that a package update
replaced (``<report name>-<node>-limits.conf``, next to the reports) is kept, never removed with the reports: it may be
the only copy of that file.

``apply_config`` ignores no setting: every difference between the inventory and a node falls in one of four
categories, each shown in the plan and under ``--check``. Every variable of the roles has its category in
``plugins/plugin_utils/cassandra_apply_config_coverage.py`` (a unit test fails on a variable without one):

- **A, live, no restart**: applied at the node's turn. The owner, group and mode of the config files, the OS settings
  (``cassandra_linux``), Medusa, the package repository (``cassandra_repository``), the packages and tools
  (``cassandra_install``: ``cassandra_install_tools``, ``cassandra_install_jemalloc``, cqlsh's Python, dsbulk) and the
  firewall (``cassandra_firewall``, with ``cassandra_manage_firewall: true``, as ``create_cluster`` and ``add_node``
  run it; a firewall change one node at a time, the cluster checked around each), each in a section of the table (``Repository (no restart)``, ``Packages (no restart)``, ``Firewall (no
  restart)``). What Cassandra only reads when it starts (jemalloc) is said under the node: ``next restart: jemalloc
  loaded``, with no restart for it.
- **B, a restart**: the config files (none when a proof says the running Cassandra already runs with them), the Java
  (``cassandra_java_version``, ``cassandra_java_home``: as ``update_java`` does, the Java installed and made the one
  Cassandra starts with, then checked after the restart, ``Java (restart)``; an inventory written by hand without
  ``cassandra_java_version`` gets the series' default Java, a move shown in the plan like any other: set it to the
  Java the nodes run to keep it), a newer release of the node's series (``cassandra_package_version``: the repository
  and packages the plan shows applied live first, its package kept at the release installed (a repository changed
  by the run is written first at the node's turn and looked in for the release, before anything else is changed
  there: a release it lacks stops the run, saying what was changed on the node before; a Java move installed
  next), then the
  package updated with Cassandra stopped (none when that release is installed already), its config
  written again, the release it runs checked after, ``Cassandra package (restart)``; a failure there says the
  package manager's own error lines, starts Cassandra again when its package is unchanged and none of its files
  changed (``rpm -V`` / ``dpkg --verify`` before and after, and no new file, one not in its package's list, written
  in the directories of its files since the update started), else leaves it stopped; either way the one way out is
  to fix it, then resume with ``-e cassandra_rolling_resume=true``, which starts a node left stopped first (when a
  node to restart comes before it in the inventory's order, the refusal says at once to resume on it alone first,
  with ``--limit``, then to resume again without it)),
  and what the ``cassandra`` unit gives the running Cassandra (its user and group, its limits, its environment:
  ``cassandra unit (restart)``; the environment the running JVM has when the unit file or a drop-in is newer than
  it, a unit reloaded since its start, else the unit's, as the scripts give some names a value of their own, such as
  ``JMX_PORT``; in a container, a limit above what its systemd may give is compared at that cap).
  Whatever the reasons, a node restarts once, all of them done in that restart. A Cassandra package left half
  done (two ``rpm -q cassandra`` lines, a dpkg state ``half-installed``, ``unpacked`` or ``half-configured``; a
  trigger pending counts as installed) refuses every restart or start of that node before any change (``--check``
  too, a node left stopped by an interrupted run included, and a node down while another one restarts, whose way
  out would start it): it would start Cassandra on two releases' files, or on
  a release with no plan. The refusal gives the way out of that state, its commands on lines of their own (Debian:
  with a ``policy-rc.d`` that keeps the package's scripts from starting Cassandra, as ``cassandra_install`` does,
  the config files kept with no question, at the version dpkg has). ``rolling_restart`` and ``update_java`` refuse it the same way before their question;
  ``upgrade`` gives that way out, never ``start_rack``, for a node nodetool fails on. A unit file that differs only in
  systemd's handling of the service (``Restart``, ``TimeoutStopSec``, the drain on stop) changes nothing for the
  running Cassandra: written at its next restart, said under the node.
- **C, a procedure of its own**: the run stops before changing anything and gives the command (``--check`` stops
  at the same point, with the same words). A newer series
  (``cassandra_version``): ``upgrade -e cassandra_upgrade_phase=preflight``. An older release or series than the one a
  node runs: set ``cassandra_package_version`` (and ``cassandra_version``) back to it. A host of the cluster's group not in the ring, or one marked
  ``cassandra_node_state: absent`` still in it: ``topology --check``, then ``topology``. A node of the ring that no host
  of the inventory has is said in the plan's warnings (``topology --check`` shows it), not a stop. A newer release
  of the series also stops when it would not start with the node's settings, or when it is newer than the releases
  the collection's notes cover (``plugins/plugin_utils/cassandra_patch_notes.py``: what each release refuses to start
  with, the defaults it changes, said in the plan when a node crosses it): read its ``NEWS.txt``, then ``-e
  cassandra_allow_unknown_patch=true``. A release the node's repository does not have, as the install reads it
  (dnf's excludes and versionlock), stops the plan with the package manager's words (a repository it cannot read said
  as such). A package newer than the inventory's release (updated by other means) stops it too: set
  ``cassandra_package_version`` to it.
- **D, refused**: what a joined node keeps for life, ``cassandra_cluster_name``, ``cassandra_num_tokens``,
  ``cassandra_partitioner``, the snitch, its dc and rack (refused by ``cassandra_config``, see `Inventory`_), and a
  ``cassandra_initial_token`` that is neither the one its ``cassandra.yaml`` has nor the token it owns in the ring
  (Cassandra reads it at a node's first start only: ``move_node`` moves a node; after it, the inventory gets the node's
  new token, which ``apply_config`` writes).

Options of the runs (``cassandra_rolling_resume``, the logins of nodetool and cqlsh...) are not node settings.

The compare of ``cassandra_config`` is split in two: its plan (``tasks/plan.yml``: what it reads on the node,
compares and lists, nothing written) and the rest (``tasks/apply_plan.yml``: what it says, asks and writes, only what
the plan lists). ``apply_config`` runs the plan on every node, and the rest only where the plan lists something to
write: elsewhere the rest would say nothing and leave the plan's facts as they are, so it is not run (the report
says it in its ``COMPARE`` section: how many nodes the plan found unchanged, how many the role compared). The checks of
the variables run once for the nodes whose variables they read are the same (the same names, the same values; a
node with a value that cannot be read is checked on its own): a warning or a refusal they share is said once, naming
those nodes, where it was said once per node before; on ansible-core 2.16 a grouped run can show more warnings than a
per-node run (the other groups finish their checks before a refusal stops the run). The other screens are the same. The Prometheus exporter on is always compared by the rest. The users' ``~/.cassandra`` files the role writes (cqlsh's
files of ``cassandra_cqlsh_credentials``, nodetool's ``nodetool-ssl.properties``) are compared by the plan: one to
write is shown and written at the node's turn, with no restart (read by cqlsh and nodetool, not by Cassandra). ``-e apply_full=true`` runs the rest on every
node, the checks per node and the users' ``~/.cassandra`` files not compared, as before; it is a fallback while the
roles are split into a plan and the rest, meant to go once they all are and proven. ``-e apply_verify=true`` (tests, support) runs the rest on every node too, then stops on a node the plan
found unchanged whose facts the rest changed, naming them.

``-e apply_only=<parts>`` (e.g. ``apply_only=config`` or ``apply_only=config,linux``) compares and applies only
those parts: ``config`` (the config files, the JMX users' files, the Prometheus exporter), ``unit`` (the
``cassandra`` unit), ``java``, ``linux`` (the OS settings), ``install`` (the packages and tools, a newer release of
the series), ``repository``, ``medusa``, ``firewall``, ``axonops``. ``config`` and ``unit`` are always compared, given or not,
each once (``apply_only=java`` runs ``config``, ``unit`` and ``java``): the restart decision reads them (the files changed since Cassandra started; the unit is written at every restart). The
plan and the recap say the parts left out (``WARNING  not checked (apply_only): linux, install, ...``), and so does
the report. A name that is not a part stops the run in its first play, before the cluster is read, with the list of the
parts. A part left out
that a node needs stops it too: a newer release of its series to install (``install``), the AxonOps agent its
``cassandra-env.sh`` loads (``axonops``), another Java to move to (``java``: its plan is read whatever ``apply_only``
says). Each stop gives the command to run. A resumed run (``-e cassandra_rolling_resume=true``) must give the parts the
interrupted one did (recorded next to its progress file, ``.parts``, written with it): other ones stop it before
anything is written, with the command that resumes with them; a part a node needs, left out of a resume, stops it
with the command that starts over with that part. A progress file with no record of the parts of the interrupted
run stops it too, with the two commands: resume with every part (``-e apply_only=all``), or start
over; a resume given ``-e apply_only`` there goes on, and its parts are recorded. ``all`` (every part) is given alone.

``apply_config`` covers the OS settings of ``cassandra_linux`` too (kernel settings, limits, transparent huge pages,
swap, time sync, the read-ahead and IO scheduler of the data devices), except on a node with ``cassandra_linux_manage:
false`` (its OS settings kept as they are, e.g. set by ``import_cluster``). The ones that differ come after the config's,
under ``OS settings``, each value with the nodes that differ; a real run applies them first, on their nodes at once, live: no restart for them.
The files a running Cassandra has open keep their read-ahead until it restarts (said under the node).
What is not done under a running Cassandra is a restart of that node, its reason named in the plan and the recap, one
node at a time with the config restarts (drained, Cassandra stopped, done, Cassandra started): a ``tuned`` profile
switch or the reload of the role's profile (``would drain and stop Cassandra, switch the tuned profile, start Cassandra``; tuned applies all its
settings again, live), the read-ahead LVM keeps in a volume's metadata (``(LVM read-ahead)``; ``lvchange`` reloads the
volume, the udev rule keeping the read-ahead until then), a time sync to install or start (below). A node with only
live changes is not restarted. ``cassandra_linux_tuned_switch_restart: false`` and ``cassandra_data_lvchange_restart:
false`` leave the first two for later, as the role does outside ``apply_config`` (a WARNING gives the ``tuned-adm``
command; LVM: the udev rule keeps the read-ahead). What ``tuned-adm`` or ``lvchange`` refuses in the window (a missing
PV, a shared VG) is said, and does not cause another restart before the next boot.
A time sync (chrony, systemd-timesyncd) to install or start on a node where Cassandra runs is not done live: it is a
restart of that node (``would drain and stop Cassandra, start chronyd, wait up to 2m for clock sync, start Cassandra``), one node at a time with the config restarts: drained,
Cassandra stopped, the time sync started and the clock let sync, Cassandra started. The plan says the node's clock
offset to its time source when it can be read, and warns when the clock is ahead (writes made with future timestamps
can mask later writes until real time passes them). A node the run starts (its unit failed and its config written, a resumed run)
gets its time sync the same way before its start; a time sync that fails there starts Cassandra again without it and stops the
run. Nodes being created or added are prepared as before.

``apply_config`` covers Medusa too, on the nodes with ``cassandra_medusa_enabled: true`` (never on the others, Medusa
left as it is there): its version, ``medusa.ini``, the S3 credentials file, the ``medusa`` link and
``/etc/profile.d/cassandra-medusa.sh`` are compared by ``cassandra_medusa`` in check mode, the ones that differ shown
under ``Medusa (no restart)`` (secrets as ``****``), and a real run applies them at the node's turn, after its config,
with no Cassandra restart for them (``Medusa: not read by Cassandra``). pip follows ``cassandra_offline`` and
``cassandra_medusa_pip_index_url`` as the role does: an air-gapped node whose Medusa is not the version asked stops
the run before anything is done, saying how to install it. A ``medusa.ini`` fqdn change is refused there too
(``cassandra_medusa_fqdn_change``).

Cassandra runs as ``cassandra_user`` and ``cassandra_group`` (default ``cassandra``): the unit's ``User=`` and
``Group=``, the group of the config files and the owner of the directories and JMX users' files ``cassandra_config``
creates. Set them once for both roles. ``cassandra_service`` refuses an account that could not read the config files.
They must exist on every node, or be created by the run: the Cassandra package creates the user and the group
``cassandra`` only (on install), and ``cassandra_user_uid`` / ``cassandra_group_gid`` (``cassandra_install``) create
``cassandra_user`` / ``cassandra_group`` with that id before the packages, on a node without them yet (e.g. a site's
group, the same gid on every node). The preflight reads them with ``getent`` (a group from a directory, LDAP or
sssd, counts) and refuses, before any change and under ``--check`` too, an id another user or group has, or one that
is not a whole number from 0 to 2147483647, and one absent that nothing in the run creates wherever the run writes
files as it (a file's owner or group that does not exist fails its write, ``--check`` too): Cassandra's own on every
node in ``create_cluster``, ``add_node``, ``add_datacenter``, ``replace_node``, ``topology``, ``apply_config``,
``drift`` (its compare), ``upgrade``, ``update_java`` and ``change_seeds``; the AxonOps agent's and Medusa's where
their roles run (``create_cluster`` and ``apply_config`` on every node, unless ``apply_only`` leaves them out;
``drift`` for Medusa's, its compare; the other playbooks that install on the nodes they install). (The users and
groups read are the ones above, the roles' ``*_user`` and ``*_group`` variables; Medusa's key file owner and the
owners of ``cassandra_config_file_permissions`` are not)::

    REFUSED  users and groups  nothing was changed
      group sitegrp (cassandra_group) is not on node1..node3
      nothing in this run creates it
      the Cassandra package creates the group cassandra only
      WAY OUT  set cassandra_group_gid (the collection then creates it with that
        gid), create group sitegrp on node1..node3, or set cassandra_group to a
        group the nodes have, then run again.

An id asked that differs from the one there is never changed (files are owned by it): ``create_cluster``,
``add_node``, ``add_datacenter``, ``replace_node`` and ``topology`` refuse it on the nodes they install (without the
Cassandra package yet); the other playbooks (``apply_config``, ``drift``...) and those nodes once installed say it in
a WARNING and go on. The playbooks that write nothing as them (``rolling_restart``, ``stop_rack``, ``cleanup``...)
say a user or a group of Cassandra's own absent (its service runs as them) in a WARNING the same way::

    WARNING  group sitegrp (cassandra_group) has gid 2000 on node1..node3
             cassandra_group_gid asks for 2001
             an existing gid is never changed: each node keeps the one it has
             set cassandra_group_gid to "2000" (the gid it has), or to "" (no gid
               asked)

With ``cassandra_axonops_enabled``, the AxonOps role adds the user ``axonops`` to
``cassandra_axonops_cassandra_group`` and ``cassandra_axonops_cassandra_user`` to the group ``axonops`` with
``usermod``, which changes local users and groups only. A membership there already (``id -G``: what a process of
that user gets) is left as it is. One with a user or a group of another source than ``/etc/passwd`` and
``/etc/group`` (``getent`` finds it there only: a directory, LDAP or SSSD) is refused before any change by the
playbooks that run the AxonOps role, as it would never hold: ``create_cluster`` on every node, ``add_node``,
``add_datacenter``, ``replace_node`` and ``topology`` on the nodes they install, ``apply_config`` on every node
(unless ``apply_only`` leaves ``axonops`` out); the others are not refused for it. Copied into ``/etc/group``, a group no longer follows
the directory's member changes there::

    REFUSED  users and groups  nothing was changed
      group sitegrp (cassandra_axonops_cassandra_group) is not in /etc/group on
        node1..node3
      getent finds it in another source than /etc/group
      user axonops is not in group sitegrp there
      the AxonOps role adds it with usermod: local users and groups only
      WAY OUT  copy group sitegrp into /etc/group on node1..node3 (getent group
        sitegrp >> /etc/group, then grpconv), or set
        cassandra_axonops_cassandra_group to a group of /etc/group, then run again.

A data, commitlog, saved_caches or hints directory this account could not read, write and search (e.g. owned by
root) gets this owner and group, its mode ``u+rwx`` (the other bits kept): the directory itself only, not what it
holds. Keyspace and table directories another account owns are named in ``apply_config``'s end of run, left as they
are.


Drift from stock
----------------

``drift`` answers two questions for a cluster you want to bring back to the collection's defaults step by step: how
far is it from stock, and are its nodes alike? It changes nothing, on the nodes or in the inventory::

   $ ansible-playbook -i inventory community.cassandra.drift
   $ ansible-playbook -i inventory community.cassandra.drift -e drift_nodes=false   # the inventory alone

The screen gives the verdict first (``DRIFT  prod  24 nodes  in sync``, ``not in sync``, ``not all compared``, ``none
compared``), then within 79 columns: IN SYNC (or NOT IN SYNC, NOT CHECKED with ``-e drift_nodes=false``, how many
nodes differ from the inventory, each node with what differs), BETWEEN NODES (in the change format of every screen:
the variable and the line of the file it writes, a column per group of nodes when the nodes split into a few groups,
else a row per value; each group of nodes once, by DC/rack; ten settings at most), the ``grep -Rnw`` that finds where
the inventory's files set each one and the ``apply_config --check --diff`` to run after an edit, WORTH A LOOK (below),
OFF STOCK in a line (how many settings), and NEXT (when a setting differs: the way to one value, below;
``health_check``). Every line is in ``reports/<cluster group>/drift-<YYYY-MM-DD-HHMMSS>.txt`` (where
``apply_config``'s reports are; ``cassandra_run_report_dir`` gives another dir); ``-e drift_details=true`` shows BETWEEN NODES and OFF STOCK whole on the screen too. They come in these sections:

- **IN SYNC**: whether the nodes still match the inventory, from ``apply_config``'s own compare (the one a real run
  does before its plan, read only: no question, no stop, nothing written): ``in sync``, or each node with what differs
  (its config files, OS settings, Medusa, packages, Java, its unit) and whether ``apply_config`` would restart it, then
  the ``apply_config --check --diff`` command that shows the values. A change that is a procedure of its own (an
  upgrade, a host to add or remove) is said with its command. ``-e drift_nodes=false`` leaves this section out: the
  inventory alone, no node contacted.
- **BETWEEN NODES**: the settings not the same on every node, as ``import_cluster``'s convergence says them (a node
  without the variable has its own default, rendered for that node: a setting is said only when the nodes get
  different values; "(default)" marks a value every node of it has as its own default; a version's newest first,
  ``cassandra_package_version``'s default being the release each node runs): each value with its nodes. Whether
  ``apply_config`` would restart a node for it is its ``--check``'s to say, not drift's.
- **FIXES** (the report): a guide to the hand edits that give every node one value of each setting that differs: its
  values as Ansible gives them to the nodes, each with its nodes (the newest first for a version, which a node never
  goes down), a word of care (a data move, a cluster-wide switch, a version, a keystore, a value sized for the
  machine), then the ``grep -RnwE`` that finds where the inventory's files set them, and how to check the edits
  (``git diff`` in a git repository, then ``apply_config --check --diff``).
- **OFF STOCK** (the report and ``drift_details``): a table of every setting whose value on a node, as Ansible
  resolves the inventory for it, is not the collection's default (a role default made of other variables resolved
  for each node, as ``import_cluster`` resolves them; one made of the node's facts is known only when the nodes are
  read): its value, the default and its nodes. The settings per node by nature (the cluster's name, the addresses,
  dc and rack) are listed apart, and so are the variables that are not node settings (the playbooks' logins, the
  options of the runs). The files kept as edited by hand (``cassandra_config_keep_files``, which
  ``import_keep_hand_edits`` sets) come last: Ansible does not manage them, their settings are the file's on the node.

- **WORTH A LOOK**: what works but deserves a look, each finding with its nodes, why, what to do and the id that
  keeps it on purpose (``cassandra_settings_kept_on_purpose``), one fact a line: the settings ``health_check``'s
  SETTINGS TO REVIEW finds too (a heap too small for the RAM, no authentication on a reachable address, a size far
  over Cassandra's default, a JVM option set twice or worth a look, a later release's stock line switched off...;
  not a replace flag, which needs the ring: ``health_check`` and the operations' plans say it, and the import a TODO step),
  and what the nodes run beside their settings, read on them with the brief part of ``import_cluster``'s OS script
  (no kernel settings, limits, swap, time sync nor firewall; 120 seconds at most a node): transparent huge pages on,
  a large read-ahead on the data SSDs (and tuned setting it again), the unit's ``Restart=`` other than
  ``cassandra_service_restart``, Medusa installed without its ``medusa.ini``; what to do compares what the node has
  with what the inventory gives it (kept as the node has it, or set by the next ``apply_config``). Their ids:
  ``thp``, ``data_readahead``, ``unit_restart``, ``medusa_not_set_up``. ``-e drift_nodes=false``: the settings only.

drift writes nothing and names no file anywhere: which file gives a
node its value is Ansible's precedence. A node the compare gave no result for is said "not compared", with the way
out; when every node compared is in sync, the verdict is ``not all compared`` (``none compared`` when no node was).

Secrets are never shown (``****``). drift reads the values Ansible gives each node, not the inventory's files: the
``grep`` reads the ``-i`` sources and the ``group_vars`` and ``host_vars`` next to a source file (not seen: ``-e``,
vars plugins, inventory plugins or scripts, vaulted files; a host list given to ``-i`` has no file).

**One value per setting**, once drift says IN SYNC (the import reads the nodes: an inventory edit not applied yet
would be lost): ``import_cluster`` run again puts the value most nodes have in the cluster's ``group_vars`` and the
others in ``host_vars``. Remove by hand the ``host_vars`` lines of the nodes to align, then see what
``apply_config`` would change on the nodes. A minority of nodes on a default made of other variables: the import
keeps every value in ``host_vars`` (its report: ``IN HOST_VARS ONLY``); move the value to the cluster's
``group_vars`` by hand, or remove the ``host_vars`` lines and every node takes the default::

   $ ansible-playbook -i inventory community.cassandra.import_cluster -e import_force=true --check --diff
   $ ansible-playbook -i inventory community.cassandra.import_cluster -e import_force=true
   $ git diff
   # remove by hand the host_vars lines of the nodes to align
   $ ansible-playbook -i inventory community.cassandra.apply_config --check --diff

The runbook, :ref:`ansible_collections.community.cassandra.docsite.guide_runbook`, gives the whole workflow, with
its screens.


Restricted networks (air-gapped)
--------------------------------

The roles download nothing themselves, apart from the signing keys when ``cassandra_repository_key_url`` is set,
a Java tarball given as a URL (``cassandra_java_tarball``), the package files of ``cassandra_install_method:
packages``, dsbulk and the Prometheus exporter's jar (`Monitoring with Prometheus`_): packages come through the hosts' package manager, from the sources below.
Three setups are covered.

**Internal mirror** (a repository manager, reposync...): the hosts reach a mirror of the Cassandra repositories and of
their OS repositories. Point the roles at it:

.. code-block:: yaml

   cassandra_install_url: >-
     {{ 'https://mirror.example.com/cassandra-debian' if ansible_facts['os_family'] == 'Debian'
        else 'https://mirror.example.com/cassandra-redhat/' ~ cassandra_version ~ '/' }}
   # Ubuntu 24.04 with Cassandra 4.x, and 26.04: python3.11 for cqlsh (on 26.04 for Medusa's virtualenv too), "" if the OS mirror has it
   cassandra_cqlsh_python_repo_uri: https://mirror.example.com/deadsnakes

A mirror that needs credentials to read (an account, or a service account and its token) takes them in
``cassandra_install_username`` and ``cassandra_install_password`` (keep the password in a vault). A Java tarball, dsbulk,
the Prometheus exporter's jar or the signing keys on the same server (scheme, host and port: ``cassandra_java_tarball``, see Java above) use them too (the tarball: unless
``cassandra_java_tarball_username``/``_password`` are set); elsewhere, none of them gets credentials.
``cassandra_repository`` checks the URL is a repository before adding it (``repodata/repomd.xml``, or the suite's
``InRelease``/``Release``): a plain directory of package files is refused, rather than left as a repository that
breaks every later ``dnf``/``apt`` call.

The RPM URL keeps ``{{ cassandra_version }}``: the upgrade playbook moves it to the next series. A mirror that signs
the repository with its own key needs that key's fingerprint added to ``cassandra_repository_key_fingerprints`` and
the key itself in ``cassandra_repository_key_url``.

**Package files in a plain directory** (e.g. a generic folder of a repository manager holding
``cassandra-5.0.7-1.noarch.rpm`` and ``cassandra-tools-5.0.7-1.noarch.rpm``, no ``repodata/``): the hosts download
the files of ``cassandra_package_version`` themselves, no repository is added (``cassandra_repository`` removes the
``cassandra-<series>`` one it added before), and they are installed (on the RedHat family without their Java
dependency, like with a Java tarball):

.. code-block:: yaml

   cassandra_install_method: packages
   cassandra_install_url: https://mirror.example.com/generic/cassandra/rpms/
   cassandra_package_version: "5.0.7"
   cassandra_install_username: reader              # if the mirror needs it
   cassandra_install_password: "{{ vault_cassandra_install_password }}"

The OS packages Cassandra needs (procps-ng, shadow-utils, python3 except on RHEL 8; python3.11 for cqlsh on RHEL 8) still come from the
hosts' OS repositories or their mirror. Files named otherwise than Apache's take ``cassandra_install_package_file``,
and ``cassandra_install_checksums`` checks them (``sha256:...`` by file name): recommended, the package signatures
are not checked with this method. For an upgrade, put the new version's
files in the same directory: the ``upgrade`` playbook checks they are there before stopping any node.
``import_cluster`` writes ``cassandra_install_method: packages`` for nodes whose Cassandra no configured repository
offers (installed from a file); set ``cassandra_install_url`` for the nodes added later.

**No network at all**: the packages are already on the hosts (system image, or installed by other means), and
nothing must be downloaded. One switch:

.. code-block:: yaml

   cassandra_offline: true

The roles then touch no repository, install nothing, and check instead that every package below is installed: a
host missing one fails, with the list of what to add. A Java tarball (``cassandra_java_tarball``) is then given as a
file on the controller, or already unpacked on the hosts. jemalloc and the Python cqlsh may need are optional (a warning), and so is time sync (a
warning, or ``cassandra_linux_timesync: false`` when the hosts' time sync is managed by other means). The Debian
package holds of ``cassandra_package_version`` are not set offline, and the ``upgrade`` playbook refuses to run (it
installs the new packages: use a mirror).

Packages the roles need:

.. list-table::
   :header-rows: 1

   * - What
     - Debian/Ubuntu
     - RedHat family
   * - Cassandra (from its repository or mirror)
     - ``cassandra``, ``cassandra-tools``
     - ``cassandra``, ``cassandra-tools``
   * - Java: 11 for 4.0/4.1, 17 for 5.0 (``cassandra_java_versions``)
     - ``openjdk-<N>-jre-headless``
     - ``java-<N>-openjdk-headless`` (``java-<N>-amazon-corretto-headless`` on Amazon Linux; none on EL 10: a
       Java tarball)
   * - Python for cqlsh, only when the system ``python3`` is outside cqlsh's range (4.x: 3.6-3.11, 5.0: 3.8-3.13),
       e.g. Ubuntu 24.04 with 4.x, Ubuntu 26.04, RHEL 8 with 5.0
     - ``python3.11`` (deadsnakes on Ubuntu 24.04+)
     - ``python3.11`` (none on EL 10, see Java above)
   * - Time sync (``cassandra_linux``, optional in offline mode)
     - ``systemd-timesyncd``, or ``chrony`` (kept when installed)
     - ``chrony``
   * - Firewall (``cassandra_firewall``, when used)
     - ``ufw``
     - ``firewalld``, ``python3-firewall``
   * - Memory allocator (optional)
     - ``libjemalloc2``
     - ``jemalloc`` (EPEL; base repositories on Amazon Linux)
   * - Package facts (read by the roles; installed on demand when online)
     - ``python3-apt``
     - none
   * - Repository setup (``cassandra_repository``, not used offline)
     - ``apt-transport-https``, ``curl``, ``gnupg``, ``python3-debian``
     - ``gnupg2`` with ``cassandra_repository_key_url``, when ``gpg`` is missing (``gnupg2-minimal`` on Amazon Linux
       is enough)
   * - Java tarball with the repository method (downloads the Cassandra packages, not used offline)
     - none
     - ``dnf-plugins-core`` (``dnf download``)

Time sync keeps the servers configured in chrony or systemd-timesyncd: on air-gapped hosts, configure the site's NTP
servers there (or set ``cassandra_linux_timesync: false`` and manage time sync yourself).

On the controller, the collection needs ``community.general`` and ``ansible.posix``: install them from files
(``ansible-galaxy collection install *.tar.gz``) or from a private Galaxy/Automation Hub. The playbooks talk to the
nodes only (JMX on 127.0.0.1, CQL on the nodes' addresses, SSH from the controller). The ``cassandra_keyspace``,
``cassandra_role`` and ``cassandra_table`` modules need the Python ``cassandra-driver`` on the nodes they run on;
the roles and playbooks don't use them. Install it for ``/usr/bin/python3``: where ``cassandra_install`` or
``cassandra_medusa`` added a ``python3.11``, ansible-core's interpreter discovery may pick that one first (2.17 and
later on RHEL 9, up to 2.19 on Ubuntu 26.04). ``cassandra_repository`` and ``cassandra_install`` then set
``ansible_python_interpreter`` to ``/usr/bin/python3`` for the rest of the ansible-playbook run (unless an
interpreter is set: ``ansible_python_interpreter``, even ``auto``, or ``interpreter_python`` /
``ANSIBLE_PYTHON_INTERPRETER``); a playbook run without them needs it in the inventory.


JMX access
----------

The playbooks and modules reach each node's JMX on ``127.0.0.1``, port ``cassandra_jmx_port``. With JMX
authentication, set ``cassandra_jmx_username`` and, preferably, ``cassandra_jmx_password_file`` (a file on the
nodes); the systemd unit's drain only uses the password file.

To open JMX to remote tools (a repair scheduler, monitoring), set ``cassandra_local_jmx: false`` and list its users
in ``cassandra_jmx_users``: the role writes ``jmxremote.password`` and ``jmxremote.access``, readable by Cassandra
only, at ``cassandra_jmx_remote_password_file`` and ``cassandra_jmx_remote_access_file`` (``/etc/cassandra/`` by
default; ``cassandra-env.sh`` points the JVM at them). ``import_cluster`` reads the files the JVM reads, whatever
their names (the running JVM's arguments, else ``cassandra-env.sh``, else the JVM options files): their users go to
``main.yml``, each password in ``secrets.yml`` (``password: "{{ vault_cassandra_jmx_users_<user>_password }}"``, see
`Taking over an existing cluster`_), their paths to these variables. The JVM reads each line of the password file as
``name password`` split at blanks (Java 11 and 17 alike): a password with a blank, or an empty one, cannot log in,
and the role refuses it from Java 11 on (Java 8 reads the file another way: not checked); ``\ " ' $ #`` are read as they are (in YAML, write the password in single quotes, a ``'`` in it doubled). On the
command line, ``nodetool``'s script passes ``-pw`` through ``echo``: where ``/bin/sh`` is ``dash`` (Debian,
Ubuntu) a ``\b`` or ``\n`` in it is changed (seen with the Debian-based ``cassandra:5.0`` image; not with Rocky 9's
``bash``). Give such a password with ``-pwf <file>`` (``cassandra_jmx_password_file`` for the playbooks), and quote
``-pw '<password>'`` in the shell. A JMX authentication by JAAS (``-Dcassandra.jmx.remote.login.config``,
``jmx_server_options`` in ``cassandra.yaml``) is not imported: the report says so. For cqlsh on the nodes, ``cassandra_cqlsh_credentials`` writes a ``cqlshrc`` that points at the node, with the
CQL credentials, for the OS users you list. Playbooks that read the schema over CQL take ``cassandra_cql_username``
and ``cassandra_cql_password``.

Remote JMX over TLS: ``cassandra_jmx_ssl_enabled: true`` (with ``cassandra_local_jmx: false``), and
``cassandra_jmx_ssl_keystore``, ``cassandra_jmx_ssl_keystore_password`` (files on the node: the role does not copy
them); ``cassandra_jmx_ssl_truststore`` and its password, ``cassandra_jmx_ssl_need_client_auth``,
``cassandra_jmx_ssl_protocols``, ``cassandra_jmx_ssl_cipher_suites`` (comma-separated) as needed. The role switches on
the stock lines of the remote branch of ``cassandra-env.sh`` (the passwords then show in the JVM's command line, as
with stock Cassandra), and writes ``~/.cassandra/nodetool-ssl.properties`` (mode 0600) for root and
``cassandra_user``: ``nodetool --ssl`` adds its options (the truststore, else the keystore, to trust the node; the
keystore too with client authentication). The collection's nodetool calls and modules then use ``--ssl`` (the
modules' ``ssl`` option), ``status`` and ``health_check`` run nodetool as root, and Medusa's ``nodetool_ssl`` defaults
to ``true``. JMX and its RMI connector keep sharing one port: Cassandra 4.0+ gives both the same TLS socket factories
(the stock comment above ``jmxremote.rmi.port`` predates that). ``import_cluster`` reads these lines (their passwords
to ``secrets.yml``), finds TLS from the running JVM's options before it runs nodetool, and stops with the way out
when root has no ``nodetool-ssl.properties`` there.

Switching JMX TLS on a running cluster (``cassandra_jmx_ssl_enabled`` from ``false`` to ``true``, or back) is not
handled by the collection's runs: nodetool reaches every node with the inventory's setting (``--ssl`` or not), the
ring read on another node with the current node's, so a node restarted with the new setting and one not yet would not
both answer. The preflight of the operation playbooks reads each running node's JMX TLS (its JVM's last
``-Dcom.sun.management.jmxremote.ssl``) and stops before any change when it is not the inventory's, listing those
nodes. Switch it with the whole cluster stopped: drain and stop Cassandra on every node, set the variable, run
``apply_config`` (a node stopped on purpose gets its config and stays stopped), then start Cassandra on every node,
the seeds first.


Monitoring with Prometheus
--------------------------

:ansplugin:`community.cassandra.cassandra_config#role` can run the `Prometheus JMX exporter
<https://github.com/prometheus/jmx_exporter>`_ as a Java agent in Cassandra's JVM. It is off by default:

.. code-block:: yaml

    # group_vars/orders.yml
    cassandra_prometheus_exporter_enabled: true
    cassandra_prometheus_exporter_sources: ["10.0.20.0/24"]   # the Prometheus servers (cassandra_firewall)

    # optional
    cassandra_prometheus_exporter_port: 9404
    cassandra_prometheus_exporter_address: ""                 # every address
    cassandra_prometheus_exporter_config: "{{ lookup('file', 'jmx_prometheus.yml') }}"  # your rules
    cassandra_prometheus_exporter_username: prometheus        # basic authentication, read at start
    cassandra_prometheus_exporter_tls_keystore: /etc/cassandra/exporter.p12               # HTTPS, read at start
    cassandra_prometheus_exporter_tls_certificate_alias: node

    # group_vars/orders/secrets.yml (vault)
    cassandra_prometheus_exporter_password: ...
    cassandra_prometheus_exporter_tls_keystore_password: ...

The role downloads ``jmx_prometheus_javaagent-<version>.jar`` (``cassandra_prometheus_exporter_version``, 1.7.0) into
``cassandra_prometheus_exporter_dir`` (``/opt/prometheus-jmx-exporter``), checked against
``cassandra_prometheus_exporter_checksum`` (its sha256), from the exporter's GitHub release (Maven Central for the
releases before 1.1.0), a mirror (``cassandra_prometheus_exporter_url``, with the mirror's credentials when on the
same server) or a ``file://`` copy on the node, the way offline. A jar already there and checked is left as it is.
It writes the exporter's config to ``<conf dir>/jmx_prometheus.yml``: your ``cassandra_prometheus_exporter_config``,
else a small set of Cassandra metrics (client requests, compaction, storage, thread pools, dropped messages, keyspace
latencies), with an ``httpServer`` part for HTTPS and basic authentication from the variables. Then
``jvm-server.options`` ends with ``-javaagent:<jar>=[<address>:]<port>:<config>``. The jar and the config are in place
before that line is written: one that cannot be downloaded or is missing stops the run there, nothing else written.
An IPv6 address needs ``-Djava.net.preferIPv4Stack=false`` in ``cassandra_jvm_extra_options`` (the stock file prefers
IPv4: the JVM could not listen there).

Turning the exporter on or off, or a new port, address, version or path, changes ``jvm-server.options``:
``apply_config`` shows the line and restarts the nodes, one at a time. The exporter reloads its rules at its next
scrape: new rules alone are written without a restart, their diff shown with the other settings, secrets masked
(``write, no restart (the exporter rules: reloaded at its next scrape)``). Its ``httpServer`` and ``openTelemetry``
parts are read at start: a change there restarts the node (``write + restart (the exporter HTTPS, authentication or
openTelemetry: read at start)``). Written another way (``site.yml``, a run that stopped before the restart), it is a
restart pending, which the next ``apply_config`` does: ``jmx_prometheus.at_start``, next to the config, keeps the
digest of these parts for the record of the config Cassandra started with. The jars of other versions the role
downloaded are removed once the new one is written; turned off, the role removes its jars, its config and that record,
none while a line the next start reads still names the exporter (``jmx_prometheus``: its jar or its config, however
reached, an exporter of your own too): a WARNING says where and how to remove that line (or comment it out with
``#``), or, when that agent is your own exporter and not the role's, to delete the role's files
(``<cassandra_prometheus_exporter_dir>/.cassandra_config``, the jars it lists, ``jmx_prometheus.yml`` and
``jmx_prometheus.at_start`` of the conf dir). It reads ``cassandra-env.sh`` and every JVM options file of the series
(as written; with ``--check`` and in ``apply_config``'s preview, those kept by hand as they are on the node, or as the
role is to write one not there yet, the others as the role is to write them); the unit and its drop-ins (those
``systemctl cat cassandra`` lists and those on disk in ``/etc``, ``/run``, ``/usr/lib`` and ``/lib/systemd/system``),
the ``EnvironmentFile`` they name, ``/etc/default/cassandra`` and the ``cassandra.in.sh`` files ``bin/cassandra`` may
source (``CASSANDRA_INCLUDE`` of ``cassandra_service_environment``, the unit, its ``EnvironmentFile`` or
``/etc/default/cassandra``; ``~<cassandra_service_user>/.cassandra.in.sh``, ``/usr/share/cassandra``, ``/usr/sbin``,
``/usr/local/share/cassandra``, ``/opt/cassandra``); and ``cassandra_service_environment``. Not read: systemd's
``DefaultEnvironment=`` and ``systemctl set-environment``.
A running Cassandra keeps the jar it opened until its restart.

The agent makes the JVM exit when it cannot start: a port already in use, a jar or a config missing. Cassandra then
does not start (``journalctl -u cassandra`` says ``Failed to start Prometheus JMX Exporter``). So before each
restart or start of a node, the operation playbooks check the agent its JVM options give (those of the Java it
starts with): its jar and config readable by the account Cassandra runs as, its port with no listener but Cassandra
itself; else they stop, the node left running as it is, and say what to free or set. ``apply_config`` and
``update_java`` check the port already in their plan, before anything is written; ``upgrade`` puts the jar in place
and checks it before it drains a node. The jar it downloads is ``0644`` whatever the umask. The exporter's port
cannot be the storage, CQL (``native_transport_port_ssl`` too) or JMX port. ``health_check`` asks each node's exporter
(``/-/healthy``, from the node itself, http then https): one that does not answer is a WARNING of the report, not a
problem (the cluster's health does not hang on it).

``import_cluster`` reads an exporter a node already runs: the agent's option in a JVM options file, in a ``JVM_OPTS``
line of ``cassandra-env.sh``, or in a block of ``cassandra-env.sh`` (``if ... fi``) that only adds it (e.g. when its
jar and config are readable and its port free). Its version (from the jar's name), directory, port, address and
config file go to the variables, and the jar's sha256, read on the node, to ``cassandra_prometheus_exporter_checksum``.
The config stays a file of the node (``cassandra_prometheus_exporter_config_file``, the role writes none): a node
added later has none, and the report says so. ``-e import_carry_exporter_config=true`` carries its content
into ``cassandra_prometheus_exporter_config`` instead (its HTTPS and login settings into their variables, the
passwords and an ``openTelemetry`` part with ``headers`` into ``secrets.yml``). The role's own
``<conf dir>/jmx_prometheus.yml`` is read back into its variables. An agent whose version the role does not take
(``1.0.1-rc``) is left as a hand edit, said. The line or block is listed under MOVED: ``apply_config`` then writes the option in
``jvm-server.options``, drops it from ``cassandra-env.sh`` and restarts the node (the JVM gets the same arguments);
drop it from your own copies of ``cassandra-env.sh``. Its guards are not kept: the role puts the jar and the config in
place, and the playbooks check the port before each restart.


Backups
-------

:ansplugin:`community.cassandra.cassandra_medusa#role` installs `Cassandra Medusa
<https://github.com/thelastpickle/cassandra-medusa>`_ with pip, in its own virtualenv, and writes
``/etc/medusa/medusa.ini``. With ``cassandra_medusa_enabled: true`` in the inventory, ``create_cluster`` applies it
to every node, and ``add_node``, ``replace_node`` and ``add_datacenter`` to the new nodes, before they start.

.. code-block:: yaml

    # group_vars/orders.yml
    cassandra_medusa_enabled: true
    cassandra_medusa_version: 0.30.1
    cassandra_medusa_pip_index_url: https://pypi.example.com/simple
    cassandra_medusa_pip_username: mirror_user
    cassandra_medusa_storage_provider: s3_compatible
    cassandra_medusa_host: s3.example.com
    cassandra_medusa_port: 443
    cassandra_medusa_bucket_name: cassandra-backups
    cassandra_medusa_prefix: orders

    # group_vars/orders/secrets.yml (vault)
    cassandra_medusa_pip_password: ...
    cassandra_medusa_s3_access_key_id: ...
    cassandra_medusa_s3_secret_access_key: ...

Medusa reaches Cassandra with the collection's logins (``cassandra_cql_username``, ``cassandra_jmx_username`` and
``cassandra_jmx_password_file``...) unless its own are set. Each ``medusa.ini`` setting has a variable, and
``cassandra_medusa_extra_settings`` takes any other. Medusa 0.30 runs on Python 3.10 to 3.12: on RHEL 8 and 9 the
role installs ``python3.11`` for it (``python3.11`` and ``python3.11-pip``, from the OS repositories or their mirror).
On Ubuntu 26.04 (Python 3.14), its virtualenv uses ``python3.11`` from the deadsnakes PPA, which ``cassandra_install``
adds there when cqlsh needs it; without a virtualenv, give ``cassandra_medusa_python``.

The role schedules no backup: run ``medusa backup`` from cron or a systemd timer, or ``medusa backup-cluster`` from
one node.


Taking over an existing cluster
-------------------------------

``import_cluster`` reads a running cluster into an inventory for the roles, without changing anything on the nodes.
Give it any reachable nodes; it finds the others in the ring. It writes ``<cluster group>.yml`` (the hosts),
``group_vars/`` and ``host_vars/`` to ``import_dir`` (default: the inventory the run reads when it is one
directory, else ``ansible.cfg``'s when it is one, else ``inventories``; the inventory of every cluster, see
`Project setup`_), and a ``report.txt`` to ``import_report_dir`` (default ``reports/<cluster group>``
in the ``ansible.cfg``'s directory, as the operations' reports, else next to ``import_dir``, out of the inventory) listing, per node, the Cassandra and Java versions, the differences
between nodes and the hand edits no variable covers (``cassandra_config`` would revert them).

In ``<cluster group>.yml`` every node is named by its hostname, the short one it reports, with ``ansible_host`` set to its
address in the ring. ``import_host_names`` picks the name: ``hostname`` (default), ``fqdn`` or ``ip``;
``import_set_ansible_host: false`` leaves ``ansible_host`` out, when the names resolve to the right address;
a re-import without the option keeps it out of the hosts the inventory there reaches without it (the earlier choice).
The nodes found in the ring are reached as the given one is: by the name the given node knows them by (``getent
hosts`` there) when the controller can reach that name (it resolves it, or the ssh configuration gives it a
``HostName`` or a jump host; a connection by name such as docker always), else by their address; with its connection variables (``ansible_user``,
port, key, ssh arguments, become), at their ring address when the given node has an ``ansible_host`` of its own. A node that could not be reached keeps the name it was given, or its address, and is listed in
TODO. In the ``group_vars`` and
``host_vars`` files, the variables are grouped by subject (cluster and topology, versions, directories, network,
JMX, JVM, ``cassandra.yaml`` settings, logging, service, Medusa), one commented block each.

Each variable's most common value among the nodes read goes to ``group_vars/<cluster group>/``, and each node with
another value gets its own in ``host_vars/<node>/`` (a dict whole: Ansible replaces a dict, it does not merge it), a
node on the collection's default where the cluster has another value gets that default written. Emptying a node's
``host_vars`` therefore aligns it on the cluster: ``apply_config --check --diff`` shows exactly the settings that move.
The datacenter's and rack's ``group_vars`` hold their ``cassandra_dc`` and ``cassandra_rack`` only (and
``cassandra-rackdc.properties``' own ``dc=`` and ``rack=`` where they are not the ring's). On a tie, the value in the
cluster's ``group_vars`` is the collection's default when it is one of the tied values, else the first node's of the
hosts file (by datacenter, rack, name); the report's details say which, one line per variable. A value per node by
nature (an address, ``cassandra_initial_token``) goes to the cluster only when several nodes share it. When the
default of the nodes without a variable is made of other variables (``cassandra_config_group``: ``{{ cassandra_group
}}``) or there is none, the import cannot write it for them alone: the variable stays in the ``host_vars`` of the
nodes that set it, and the report lists it. Passwords follow the same rule, in ``secrets.yml``. A re-import of an
inventory a 2.1.0 release candidate laid out (the pre-releases of 3.0.0: values in rack ``group_vars``) moves the values
with the same effect on every node: ``--check --diff`` shows them leaving the rack's files and the ``host_vars`` and
arriving in the cluster's.

The report's
``DIFFERENT ON SOME NODES`` lists the settings that differ between nodes, each with its values and the nodes, DC or rack that
have them. A node's own address or hostname is written as the fact that gives it, not as a difference.

Each node's ``cassandra_dc`` and ``cassandra_rack`` are the ring's. Of Cassandra's snitches, only
``GossipingPropertyFileSnitch`` reads them from ``cassandra-rackdc.properties``: under another snitch (e.g.
``SimpleSnitch``, whose ring says ``datacenter1`` and ``rack1``) the file's ``dc=`` and ``rack=`` lines may say
something else, and the import keeps them as they are with ``cassandra_rackdc_dc`` and ``cassandra_rackdc_rack``
(remove them before switching to ``GossipingPropertyFileSnitch``: ``cassandra_config`` refuses them then). The
file's other settings (a cloud snitch's ``dc_suffix``, ``ec2_naming_scheme``...) go to
``cassandra_rackdc_extra_settings``, but a key with an escape (``\:``) or a value ending with a backslash, which stay
hand edits. Comment
lines that differ from the role's templates, such as the stock comments of the release a file came from, are listed
apart: they set nothing.

A ``cassandra.yaml`` setting with a variable is read into it wherever the node has its line, also the ones
commented out in stock (``disk_access_mode``, the memtable, streaming, auth cache, guardrail and GC log settings,
``native_transport_max_frame_size``, ``auto_snapshot_ttl``, ``streaming_stats_enabled``, ``cdc_raw_directory``, 5.0's
``heap_dump_path`` and ``sstable.selected_format``); only the others go to ``cassandra_extra_settings``. A 4.1 or 5.0
node may still write a key under its 4.0 name (``native_transport_max_frame_size_in_mb: 32``, a ``cassandra.yaml``
the package kept on upgrade): it is read into the variable of the new name, converted as Cassandra does (``32MiB``;
``read_request_timeout_in_ms: 7000`` as ``7000ms``, ``max_hint_window_in_ms`` as ``3h``, ``tracetype_query_ttl`` in
seconds, ``enable_materialized_views`` as ``cassandra_materialized_views_enabled``, the 4.0 ``server_encryption_options``
sub-key ``enable_legacy_ssl_storage_port`` as ``cassandra_legacy_ssl_storage_port_enabled``); no value
(``key_cache_size_in_mb:``), and -1 where Cassandra reads it as none (the auth caches' ``*_update_interval_in_ms``,
``index_summary_resize_interval_in_minutes``, any negative ``sstable_preemptive_open_interval_in_mb``), as the
variable unset. ``cassandra_config`` refuses a 4.0 name in ``cassandra_extra_settings`` next to the key the template
writes (Cassandra refuses both). A 4.0 file's sections indented by four spaces are read as the role's. A key the
stock file of a later series added, which Cassandra reads the same when it is absent (4.1's
``auto_hints_cleanup_enabled: false``, ``uuid_sstable_identifiers_enabled: false``,
``compaction_tombstone_warning_threshold: 100000``; 5.0's ``cidr_authorizer``, ``memtable``,
``commitlog_disk_access_mode: legacy``, ``storage_compatibility_mode: CASSANDRA_4``), is no difference when the node's
file lacks it: the role writes it, the report says so. Not 5.0's ``crypto_provider``: without it, 5.0 installs no
provider (the JRE's), while the stock line installs Amazon Corretto's; that node stops the self-check
(``import_keep_hand_edits`` keeps its file). ``auto_snapshot_ttl`` and ``streaming_stats_enabled`` are 4.1 keys
(``streaming_stats_enabled`` from 4.1.1), unknown to 4.0. A size, rate or duration of these settings is written in one unit, the stock comment's when the amount is
whole in it (``209715200B/s`` as ``200MiB/s``, ``2s`` as ``2000ms``), so that nodes that write it differently share
one value; ``cassandra_config`` takes the same amount in another unit as the same setting and leaves such a file as
it is. ``auto_bootstrap: true``, Cassandra's default, is left out; ``auto_bootstrap: false`` is imported as
``cassandra_auto_bootstrap: false`` in that node's ``host_vars`` (never in a group: a node added later must not get
it), and the report, then the ``health_check`` playbook, say it among the settings that weaken the cluster: a
node that loses its data would restart empty without streaming it back. Remove it unless you know why it is there
(a node that has joined reads it at its first start only; the next run drops the line). The
heap dump directory has one variable, ``cassandra_heap_dump_dir``, taken from ``cassandra-env.sh``, where the JVM's
``-XX:HeapDumpPath`` comes from; Cassandra 5.0 uses that before ``heap_dump_path`` in ``cassandra.yaml``, which is
not compared (a node's other value there is noted, and stays until the file is rewritten).

The audit logger, ``audit_logging_options.logger``, is read into ``cassandra_audit_logger_class_name`` and
``cassandra_audit_logger_parameters`` (a mapping, its keys in the node's order); ``audit_logs_dir``,
``included_categories``, ``excluded_keyspaces``, ``excluded_users``, ``max_queue_weight`` and ``max_log_size`` into
their variables (``cassandra_audit_logs_dir``...), wherever the node has them in the section; the section's other
sub-keys into ``cassandra_extra_settings.audit_logging_options``. Cassandra reads the first item of ``parameters`` only, and
the stock loggers ignore it: it is for a custom logger. The import takes its values as text, also the ones written
plain (``yes``, ``0123``, ``1_000``, a date, ``0x1F`` stay as written), and the role writes them quoted, so the
logger gets text. A null value is left out (for Cassandra, as if not there). Several items, an empty list, an item
that is not a mapping or an empty one, a value that is itself a list or a mapping or on several lines, or a key the role could not
write plain (``on``, ``yes``, ``null``, a number, a key with ``:`` or ``#``) are not imported: a hand edit in the
report.

``drift`` (its WORTH A LOOK section) and every ``health_check`` run (its SETTINGS TO REVIEW block, after the nodes' state) say the settings
that weaken the cluster, two lines per finding: the setting, its value, the nodes and why it matters, then what to
do and how to keep it on purpose; nothing is refused, and the operation playbooks' plans do not repeat them (a
setting ``apply_config`` writes shows in its differences table, as any other change):

.. code-block:: text

    SETTINGS TO REVIEW
      heap 256M (cassandra_heap_size) on node1..node5: too small, Cassandra needs 2G to 4G (at most half the RAM, under 32G)
        set cassandra_heap_size; kept on purpose: list heap_size in cassandra_settings_kept_on_purpose


- ``auto_bootstrap`` false (``auto_bootstrap_false``);
- a ``-Dcassandra.replace_address`` or ``replace_address_first_boot`` flag left on a member of the ring, in the JVM
  options, ``cassandra_service_environment`` or a line of its config, not a commented one (``replace_address``): the
  first makes its next start fail, the second would replace a node again after a wipe; the finding says what to remove;
- the heap (``heap_size``, ``cassandra_heap_size``, a ``-Xmx`` of the extra JVM options or the unit's
  ``MAX_HEAP_SIZE``): not set on a 4.x host with 64G of RAM or more (4.x's auto-sizing stops at 8G), under 2G, 32G or
  more (the JVM's compressed pointers are lost: 31G at most), or over half the RAM; with the range to set. The RAM
  comes from the host's facts: ``health_check`` only;
- ``AllowAllAuthenticator`` with an rpc address other hosts reach (``allow_all_authenticator``);
- ``disk_failure_policy`` or ``commit_failure_policy`` ``ignore`` (``failure_policy_ignore``);
- ``batch_size_fail_threshold`` over 1MiB (Cassandra's default: 50KiB) or ``native_transport_max_frame_size`` over
  64MiB (default: 16MiB): requests that big held in a node's memory (``large_sizes``);
- ``jmxremote.password`` readable by other users than its owner, its mode in ``cassandra_config_file_permissions``
  (``jmx_passwords_readable``);
- ``medusa.ini`` or Medusa's storage key file readable by other users than its owner, ``cassandra_medusa_config_mode``
  or ``cassandra_medusa_key_file_mode`` (``medusa_secrets_readable``).
- a JVM option of ``cassandra_jvm*_extra_options`` (or of the role's own files) worth a look for the node's Java, as
  the plans of the operations warn about it: ``-XX:-UseBiasedLocking`` on Java 17 (gone on Java 21), a ``-Xss`` far
  from the usual range (``jvm_options``).

A node that keeps one on purpose lists its id in ``cassandra_settings_kept_on_purpose`` (``host_vars`` or a group), e.g.
``cassandra_settings_kept_on_purpose: [heap_size]``; each finding says so, and an id no check has gets a line of its own.

Medusa's ``fqdn`` is the node's folder in the backups: a new one means full backups. When every node has
``<short hostname>.<domain>``, the same domain everywhere, the import keeps ``cassandra_medusa_fqdn_domain`` (new
nodes get the same form); otherwise each node keeps its value in ``host_vars``. The ``cassandra_medusa`` role refuses to
change the ``fqdn`` of an existing ``medusa.ini`` unless ``cassandra_medusa_fqdn_change: true``.

A node whose running Java is not a package (a JDK unpacked by hand, from a tarball) gets ``cassandra_java_home``: the
roles then keep that Java and install no Java package. When its ``/usr/bin/java`` goes through a symlinked directory
that leads to that Java (``/usr/bin/java -> /apps/java/jdk/bin/java``, ``/apps/java/jdk -> jdk-11.0.30``), that link
becomes ``cassandra_java_link``, kept pointing at the Java in use from then on. A node whose Java is a package gets
``cassandra_java_tarballs: {}``: it keeps its package even where a shared ``cassandra_java_tarballs`` offers tarballs
(see Java above); remove that line and run ``update_java`` to move it to the tarball. A node with
``cassandra_java_home`` needs no tarball either; the offer is for the nodes added later.

The account Cassandra runs as (the user and group of its running process) becomes ``cassandra_user`` and
``cassandra_group`` when it is not ``cassandra``. The owner, group and mode of the config files (``cassandra.yaml``,
``cassandra-env.sh``, the JVM options, rackdc, logback) and of the JMX users' files are read too, and kept:
``cassandra_config_user`` and ``cassandra_config_group`` (what most files have), ``cassandra_config_mode``
(``cassandra.yaml``, the JVM options files and ``cassandra-env.sh``) and ``cassandra_config_public_mode`` (the others), each written when it
is not the roles' default, and ``cassandra_config_file_permissions`` for a file that differs from the others. Nodes
that differ from each other get them per datacenter, rack or node, listed with the other differences. So files owned
``cassandra:dbgrp`` mode ``0640`` stay so, rather than going back to the roles' ``root:cassandra``, ``0640`` for
``cassandra.yaml``, the JVM options and ``cassandra-env.sh``, ``0644`` for the others. The report lists the data, commitlog,
hints, saved caches and log directories not owned by that account (``cassandra_config`` leaves the directories there
as they are, and creates the missing ones ``cassandra_user:cassandra_group`` mode ``0750``).

How Cassandra is started is imported: the init script of the Cassandra package, as the package installed it (``rpm
-V`` or ``dpkg --verify`` lists no change of its content: size, mode, digest, link, a test not done, missing; its mtime alone is no change) and with no drop-in of its own (``cassandra.service.d``), gives
``cassandra_service_start: package_script`` (the roles start that script, write no unit; they stop on a systemd without
its SysV generator, ``systemd-sysv-generator``, with the way out). A unit of the roles is kept as theirs. Any other unit, or an init script modified or of no
package, is compared with the unit the roles would write (the self-check): what differs stops the import, with the way
out (``-e import_keep_hand_edits=unit`` keeps it as the nodes have it; else the roles' unit
takes over at each node's next restart, a planned change). So are the repositories: the role's repository file as it
writes it keeps ``cassandra_install_method: repository`` (with its URL and credentials); a package installed from a
file gives ``packages``; a Cassandra a configured repository offers, or repository files of the node's own, give
``system`` (the roles add or remove no repository, they install from what dnf or apt offers). And cqlsh: a
``cassandra_cqlsh_command`` of the inventory or ``-e`` (another cqlsh) gives ``cassandra_cqlsh_source: external``
and that command in the node's settings (nothing written for the package's cqlsh; a cqlsh found in the PATH but not
named is never written, the self-check says it), a cqlsh of the roles stays theirs. What the roles would still change (a repository file to add or remove, a cqlsh that does not start, which
they would give a Python) stops the self-check, with the way out (``-e import_keep_hand_edits=repo`` or ``cqlsh``
keeps it as the nodes have it). The system java of a
node is left as it is when it is another Java than the running one (below). Every node that could not be read gets
``cassandra_repository_manage``, ``cassandra_cqlsh_python_manage``, ``cassandra_linux_manage``,
``cassandra_service_unit_manage``, ``cassandra_firewall_manage`` and ``cassandra_java_set_default`` false in its
``host_vars``, never in ``group_vars``: nodes added later get
the roles' full setup. The OS settings and the firewall of a node read are imported instead (below). The same goes
for the tuning of the data devices when ``cassandra_linux``
would still change it with the imported values (a read-ahead no variable gives, tuned's profiles, an udev rule of an
earlier version on devices that differ; ``cassandra_data_disk_tuning: false``) and the packages a node lacks: ``cassandra-tools``, jemalloc, dsbulk and, on Debian and Ubuntu,
the hold (``cassandra_install_tools``, ``cassandra_install_jemalloc``, ``cassandra_dsbulk_install``,
``cassandra_package_hold``); a dsbulk the role's way keeps its ``cassandra_dsbulk_version``. Remove a line to let the role take that part over,
after a ``--check --diff``; a host rebuilt under the same name must lose them and ``cassandra_imported_host``
(``add_node`` and ``replace_node`` refuse such a host with no Cassandra installed). The import also runs
``cqlsh --version`` on each node, as the playbooks run it: ``cassandra_cqlsh_command`` (split into its program and
arguments as the ``cassandra_cqlsh`` module splits it, e.g. ``env CQLSH_PYTHON=/opt/py/bin/python /usr/bin/cqlsh``,
``$VAR`` and ``${VAR}`` in it expanded with the node's ``python3`` (else EL 8's ``/usr/libexec/platform-python``) as the
module does, left as they are without one;
run as the user Ansible logs in as, not root; ``cqlsh`` alone: ``/usr/local/bin`` first). Where it does not start (its last error line, not found, not
executable, no answer in 30 seconds, no output), a TODO step gives two ways out: a cqlsh installed elsewhere on the nodes (a virtualenv), set
``cassandra_cqlsh_command`` to its full path in ``group_vars`` (a file only root can write: the playbooks run it on
every node; the next import writes it with ``cassandra_cqlsh_source: external``); none: import again without ``cqlsh`` in
``import_keep_hand_edits`` if you named it there, then ``create_cluster --check --diff`` and ``create_cluster``. The
self-check also works out what ``cassandra_install`` would do for the package's cqlsh (python3.11, its wrapper and
``profile.d`` file, the cqlshlib link on RedHat), tests the package's cqlsh with the Python the roles would give it,
and stops on another cqlsh found in the ``PATH`` the inventory does not name (its way out: name it in
``cassandra_cqlsh_command``, or ``-e import_keep_hand_edits=cqlsh``). With the Apache rpm on EL9 (``No module named 'cqlshlib'``:
the package installs cqlshlib for python 3.6 only), ``cassandra_install`` then links the package's cqlshlib into the
Python cqlsh runs with (python3.11 and a wrapper only when that Python is out of the range cqlsh supports), and starts
or restarts nothing on a running cluster; cqlsh then starts for root and the other users. The system java
(``/usr/bin/java``, the one ``cassandra_install`` sets, resolved through its links) is compared with the binary the
running Cassandra uses, by their Java homes (RHEL's Java 8 ``jre/bin/java`` and ``bin/java`` are one JDK): a node
where it is another Java gets ``cassandra_java_set_default: false``, in ``group_vars`` of the cluster when every node
was read and does, else in that node's ``host_vars``. ``cassandra_install`` then leaves the alternatives and
``/usr/bin/java`` as they are, so ``site.yml`` after the import does not switch the java of the other programs; the
report says so in a ``SYSTEM JAVA`` line, with what ``true`` would do. Where it is the same Java, or there is none,
nothing is written. ``false`` never leaves a node without a java: a missing ``/usr/bin/java``, or one leading
nowhere, is still made (nodetool and the scripts need one), so a node added later under that ``group_vars`` gets the
running Java's; one that has another needs ``JAVA_HOME`` (e.g. in ``cassandra_service_environment``), and
``update_java`` refuses such nodes before any restart until their ``JAVA_HOME``, resolved, is the new Java's home:
the one in ``cassandra_service_environment``, or, when the unit is kept (``cassandra_service_unit_manage: false``),
the one in the unit itself, edited by hand (``systemctl edit cassandra``); with a package Java, that package
installed first. The same goes for any node whose ``JAVA_HOME`` leads to another Java (see Java above).
With ``false`` and ``/usr/bin/java`` missing while its
alternative still leads to a java, only the link is made again. A Java updated while Cassandra runs (its directory
gone, e.g. a RHEL JDK update) cannot be run any more: its major is read from the name of its directory, and its new
build of that major (its package installed again, the build ``/usr/bin/java`` leads to first; else a
``/usr/bin/java`` of no package, a tarball's next one) is read as the Java it runs, the node's notes saying a restart
is pending on the new JDK. When there is none (or only another vendor's package), or when the unit's ``JAVA_HOME`` is
the Java gone, the node is not imported: the error says the way out (point the unit's ``JAVA_HOME`` at the new build with
``systemctl edit cassandra``, restart Cassandra), then import again. The upgrade playbook stops before
touching a node whose repositories are not managed and lack the target version. On RPM nodes the config stays where the node reads it (``cassandra_rpm_conf_alternative: ""`` unless it
already is the role's conf dir), a heap set in a kept unit stays there, a readwrite JMX user without the create and
unregister rights keeps them that way, and ``cassandra_config`` leaves the content of a file (the JMX users' files
too) alone on a node that is not blank when its settings are the same as the role's (only comments or layout differ). After an import,
the roles change nothing on the imported nodes.

The OS tuning already on the nodes (set by hand, by another tool or in the image) is read too, and listed in the
report under ``OS TUNING FOUND ON THE NODES``, each line with what ``cassandra_linux`` or ``cassandra_service`` would
set instead: the kernel settings of ``/etc/sysctl.conf`` and the ``sysctl.d`` files, and their live values when they
differ; the ``cassandra`` user's limits (``limits.conf``, ``limits.d``), the unit's ``Limit*`` lines and the running
Cassandra's limits; transparent huge pages (live values, kernel command line, a unit or ``rc.local`` that disables
them); the read-ahead and IO scheduler of the data disks and the udev rules that set them; the ``tuned`` profile's
settings for these; swap; the time sync service and its servers; the firewall (firewalld, ufw, or iptables/nftables
rules for the Cassandra ports). Lines every node read has are shown once. What a variable covers is then carried into the
inventory, so that nodes added later get the same tuning as the existing ones (which stay as they are):

* ``cassandra_linux_sysctl``: the keys of the admin's file that sets most of the role's (files under ``/etc`` that
  no package ships, apart from ``/etc/sysctl.conf``), exactly the keys of that file; and ``cassandra_linux_sysctl_file``,
  that file (not ``/etc/sysctl.conf`` when no link in ``/etc/sysctl.d`` has systemd-sysctl read it at boot). The role
  then writes its keys in that same file, line by line, keeping its other lines, and adds or moves none. No such file:
  ``cassandra_linux_sysctl: {}`` (the role sets none); a key of the role's set elsewhere is listed, not carried.
* ``cassandra_linux_limits: {}``: the role writes no limits file (a file of its own would change the limits the
  node's files give, e.g. rewrite the package's ``limits.d/cassandra.conf``); on a node the role set up, the values of
  its own file. ``cassandra_linux_nproc_all: false`` on RedHat without the role's ``* - nproc 32768`` line.
* ``cassandra_service_limit_*``: the unit's ``Limit*`` lines.
* ``cassandra_linux_thp_enabled``, ``cassandra_linux_thp_defrag``: the values the node has now when something sets
  them at boot (the role's unit or another, a kernel argument, grub, tuned): the role's unit then writes those; else
  ``kernel`` (nothing found that sets them: the role sets none, and says what the node has now).
* ``cassandra_linux_swap_off: false`` on a node with swap (active or in ``/etc/fstab``).
* ``cassandra_data_readahead_kb``: the read-ahead of the udev rules, when they all set one value and the data disks
  have it (the role keeps its own rule file, which it writes whole, for the data disks only); ``kernel`` when no
  udev rule sets one. ``cassandra_data_scheduler: keep`` when an SSD runs another scheduler than none,
  ``cassandra_data_lvm_readahead: auto`` when the data's LVM volumes have LVM's own read-ahead.
* ``cassandra_linux_timesync: false`` when the service the role would start (chronyd; chrony, else systemd-timesyncd
  on Debian and Ubuntu) is not the one running and started at boot (ntpd, nothing, chrony stopped...);
  ``cassandra_linux_timesync_servers``: chrony's server, pool and peer lines of its ``chrony.conf`` (in a
  ``chrony.d`` file: not carried, listed).

* the firewall: ``cassandra_firewall_enabled: false`` on nodes that run neither firewalld nor ufw. Else one rule:
  for every port ``cassandra_firewall`` would touch (the Cassandra ports, the Prometheus exporter's, the ports open to
  everyone), every rule on it is read (firewalld: the default zone and the active ones, now and after a reload; ufw:
  every rule, IPv4 and IPv6), and a rule is carried only when it is in a form the role writes, the same in both
  (``cassandra_firewall`` runs with ``cassandra_manage_firewall: true``):

  * a port open to everyone gives ``open_ports``: firewalld's ``ports`` of the default zone, ufw's
    ``7000/tcp ALLOW Anywhere`` (with ``IPV6=no`` in ``/etc/default/ufw``, IPv4 alone, as the role writes it);
  * a port open to some sources gives ``cassandra_firewall_port_sources`` (``{"7199/tcp": ["10.0.9.0/24"]}``; the
    exporter's port: ``cassandra_prometheus_exporter_sources``): firewalld's rich rule of the default zone
    ``rule family="ipv4" source address="10.0.9.0/24" port port="7199" protocol="tcp" accept``, ufw's
    ``allow from 10.0.9.0/24 to any port 7199 proto tcp``.

  Said in a note, not carried: what changes nothing, a source rule on a port open to everyone, a service (RHEL's
  ``ssh``) or a ufw ``ALLOW`` (Ubuntu's ``OpenSSH`` profile, read by its ports) that opens only ports open to everyone,
  protocol by protocol; and what concerns every port, not compared: a zone bound to sources or with the ``ACCEPT``
  target, a whole protocol, a source port (traffic from it reaches every port), a rule
  letting a source in on every port (firewalld's rich rule, ufw's ``Anywhere ALLOW 10.0.9.0/24``), ufw's default
  ``allow (incoming)``, firewalld's direct rules on these ports. ICMP rules concern no port.

  Anything else on these ports stops the self-check, quoted as it is: another action, logging, a forward port,
  another zone, a service or app profile on a Cassandra port, a name, a leading zero or a field that does not read, a
  rule now only or after a reload only, iptables or nftables rules (and iptables' INPUT policy other than
  ``ACCEPT``); whatever their ports, so do a service including other services, a rule for a source port that is not
  let in, and any firewalld policy to this host (egress ``HOST``, now or after a reload) but an empty ``CONTINUE``
  one or RHEL's ``allow-host-ipv6`` as shipped (policies are not compared; firewalld before 0.9 has none). So does a
  list ``firewall-cmd`` or ``ufw`` fails to give
  (D-Bus down, firewalld starting), never read as no rule. The way out: change the nodes as the role would, or
  ``-e import_keep_hand_edits=firewall`` keeps the firewall as the nodes have it (for a list not given: import again
  once it answers).

``tuned`` is only reported. A node the role set up keeps the values of the role's own files (its sysctl file,
``limits.d/cassandra.conf``, the unit it wrote, not its drop-ins). With these values ``cassandra_linux`` changes nothing
on the nodes: the self-check makes sure of it (below).

A node of the ring the import could not read (down, unreachable, nodetool not found, or its running Java removed by
an update since it started: restart it first) makes it fail: the roles would
give it the group variables unchecked, and start it if it is down. ``-e import_allow_unread=true`` accepts it;
then keep it out of the runs (``--limit``) until an import reads it.

A node that runs DataStax Enterprise or ScyllaDB (its process, its ``dse`` or ``scylla`` command and configuration
directory, or a four-number ``ReleaseVersion`` such as ``4.0.0.6816``) is refused before anything is written, with
one ``REFUSED`` block naming the node, the distribution and its version: the collection drives Apache Cassandra only
(DSE and ScyllaDB have their own packages, services and configuration files). The given nodes are checked before
the ring is read, the nodes found in the ring as they are read; ``--check`` refuses the same.

The Cassandra repository files of a node (``cassandra-<series>`` in ``/etc/yum.repos.d`` or
``/etc/apt/sources.list.d``, and ``/etc/apt/auth.conf.d/cassandra.conf``) are taken over only when
``cassandra_repository`` would write them as they are: then their mirror URL, credentials (``secrets.yml``) and key
path are imported. Files written another way (other keys or names, other signing keys, an apt credentials file without
the role's header, another series' file) give ``cassandra_install_method: system`` (the roles leave them, install from
them), and the report says why; files next to a package installed from a file (``packages`` would remove them) stop the
self-check, with its way out (``-e import_keep_hand_edits=repo``).

The lines a node has at the end of ``cassandra-env.sh`` (an ``export``, a ``JVM_OPTS="$JVM_OPTS -javaagent:..."``)
or of ``logback.xml``'s ``<configuration>`` (a ``<logger>``) are carried in a template piece next to the inventory
(the role's ``# Custom settings`` line above them in ``cassandra-env.sh`` is the role's, not carried),
not in its YAML: ``group_vars/<cluster group>/cassandra-env.sh.snippet.j2`` (``logback.xml.snippet.j2``) for the lines most
nodes have, else ``host_vars/<node>/``, which ``cassandra_config_template_snippets`` names (the role
renders it where the lines were). Ansible reads
no ``.j2`` there as variables or as an inventory. A node's own ``{{`` is written in a ``{% raw %}`` block, rendered as
it is; the snippet's first line, a Jinja comment, says the import wrote it, and a re-import rewrites (or removes) it.
The whole ``<appender>`` elements of its own a node has before ``<root>`` go to the snippet
``logback.xml.appenders.snippet.j2`` (``cassandra_config_template_snippets``' ``logback.xml:appenders``, rendered before
``<root>``), in their order.
The JVM options a node adds are carried as ``cassandra_jvm*_extra_options`` (written at the end of their file). A secret in one of those lines, named as the output masks one (``password``, ``secret``, ``_pass``...:
``export KEYSTORE_PASSWORD=...``, ``-Djavax.net.ssl.keyStorePassword=...``) goes to ``secrets.yml`` (vaulted, as the passwords) in a variable of its own,
``cassandra_secret_<file>_<name>`` (e.g. ``cassandra_secret_env_keystore_password``), which the line refers to; the
report names it, its value masked. A secret the import cannot take out of its line alone (a ``$(...)`` in it, a word
the masking reads as part of its value) puts all the lines of its snippet in ``secrets.yml``, in a
``cassandra_secret_<file>_lines`` variable the snippet refers to (never in clear in a snippet). A secret that differs between nodes is in each node's
``host_vars``: a node added later needs its own. Lines that set what a variable or the role's files already set
(``MAX_HEAP_SIZE=``, ``-Xmx``, the JMX port, a GC), or that do not make a whole (an ``if`` without its ``fi``), are not carried: none of the end lines
then is.

A stock option line a node has commented out (``#``, or ``#`` and a space) or removed, when no other line of the
file sets that option, is switched off: ``cassandra_jvm_removed_options`` for ``jvm-server.options``,
``cassandra_jvm<N>_removed_options`` for ``jvm<N>-server.options`` (``-XX:+HeapDumpOnOutOfMemoryError`` on a small
disk, ``-Djava.net.preferIPv4Stack=true`` on an IPv6 node); a stock line of a later release the file predates too
(said apart, below). Another value in its place (``-XX:-UseNUMA``) is an extra option, as above.

The GC block of a ``jvm<N>-server.options`` file is read as the stock one with its values; a G1 tuning line the
node has commented out or removed, ``""`` (the role writes it commented out). When that cannot give the node's GC
options (another GC in G1's place, a line no variable switches), ``cassandra_jvm<N>_gc: custom`` with the node's GC
lines, in their order, in ``cassandra_jvm<N>_extra_options``; either only when it removes the GC's differences and
adds none, else they stay hand edits. (Not every series has every G1 line: 4.0's stock file has no
``MaxTenuringThreshold`` nor ``G1HeapRegionSize`` line, 4.x none for ``G1NewSizePercent`` and its unlock option; those
variables write nothing there.) An ``-Xms`` and an ``-Xmx`` of the same size among the extra options of the options
files the running Java reads (with an ``-Xmn`` too when the node does not run G1) are ``cassandra_heap_size`` (and
``cassandra_heap_newsize``) with ``cassandra_heap_in_jvm_options`` (the role writes them in ``jvm-server.options``):
only with Cassandra running and its arguments showing the JVM gets the same, no JVM file kept as it is
(``cassandra-env.sh``, ``jvm-server.options``, the options file its Java reads), and ``cassandra-env.sh`` setting no heap
of its own: no line of it the stock file has not, outside a comment, with ``MAX_HEAP_SIZE=``, ``HEAP_NEWSIZE=`` (or
``:=``, a default such as ``${MAX_HEAP_SIZE:=8G}``), ``-Xms``, ``-Xmx`` or ``-Xmn`` anywhere in it (indented, through a
variable); with one, the pair stays in the extra options where the node has it. A heap set in a file
``cassandra-env.sh`` sources is not seen. A stock line a later release added that the node's file
predates (5.0's ``-Dchronicle.analytics.disable=true`` of ``jvm-server.options``, CASSANDRA-19656; the lines 5.0's
``jvm11-server.options`` added to 4.x's: ``-XX:-UseBiasedLocking``, 4.x's in ``jvm-server.options``,
``--add-exports java.base/jdk.internal.util=ALL-UNNAMED`` and Netty's former defaults
``-Dio.netty.allocator.useCacheForAllThreads=true``, ``-Dio.netty.allocator.maxOrder=11``) is kept absent, in the
file's ``removed_options`` (adding it would change the JVM's arguments, a restart); the report says so under WORTH A
LOOK.

Hand edits of ``cassandra-env.sh`` that add plain options to ``JVM_OPTS`` (``JVM_OPTS="$JVM_OPTS -Xms8G -Xmx8G
-XX:+AlwaysPreTouch"``, outside any ``if``), and the heap (``MAX_HEAP_SIZE``, ``HEAP_NEWSIZE``,
``MAX_DIRECT_MEMORY_SIZE``) set elsewhere in the file, are moved to the variables that write them where the role does:
``-Xms`` and ``-Xmx`` alike to ``cassandra_heap_size`` (with ``cassandra_heap_newsize`` the young generation the JVM
runs with, which ``MAX_HEAP_SIZE`` needs without G1), the other options to ``cassandra_jvm<N>_extra_options`` of the
Java the node runs (that Java's only: after ``update_java``, move them to the new Java's). Only when the JVM
gets the same arguments from the role's files: worked out from the running JVM's
arguments (``/proc/<pid>/cmdline``), what ``cassandra-env.sh`` adds by itself from what it finds in the options (the
heap, the GC log, the GC threads) included, the last option of a name counting; an option set again later is left out.
Not when Cassandra is not running or its files changed since it started, when its JVM is not the ``cassandra`` unit's
(started by hand: not in the unit's control group) or its environment cannot be read, when JMX authenticates by JAAS,
nor in the files ``import_keep_hand_edits`` keeps. An ``-javaagent`` added at the end stays a hand edit (moved, the JVM would
get it before the agent ``cassandra-env.sh`` adds). ``apply_config`` then rewrites those files in
the role's layout (and restarts the nodes): the report says so (``MOVED``). The options the running JVM does not use
(in the options file of another Java, set again later, ignored by its Java version) are listed under ``CLEANUP``.
A 5.0 node may still have 4.x's stock ``cassandra-env.sh`` (kept by the package on upgrade, with 5.0's
``jamm-0.4.0.jar`` line in place of 4.x's, which 5.0 does not start with): its values are read with 4.x's template,
and ``cassandra_config`` writes 5.0's when the JVM gets the same arguments from it, worked out as above from the
running JVM's (then ``MOVED``, its own ``JVM_OPTS`` lines moved as above). 5.0's adds what 4.x's leaves to the JVM:
``-XX:MaxDirectMemorySize`` and, with G1, ``-XX:ParallelGCThreads`` and ``-XX:ConcGCThreads`` when the options do not
set them, and works the heap out with another formula when ``MAX_HEAP_SIZE`` is not set; any of these makes the
file one hand edit, with the reason (set them in the options, ``cassandra_heap_size``, or keep the file with
``import_keep_hand_edits``). 5.0's always sets ``-XX:HeapDumpPath`` (``cassandra_heap_dump_dir``, the log dir by
default), 4.x's only with ``CASSANDRA_HEAPDUMP_DIR``: not a difference. ``apply_config``
writes 5.0's file with no restart and says under the node what the JVM gets at its next restart
(``next restart: -XX:HeapDumpPath=<dir>/cassandra-<start>-pid<pid>.hprof added (no effect now)``).
A ``JVM_OPTS`` line of ``cassandra-env.sh`` only in the branch of its ``LOCAL_JMX`` test the running JVM did not take
is not run by bash: no effect. The remote branch (the ``else``) on a node whose JVM took the local one (its arguments
have ``-Dcassandra.jmx.local.port`` and not ``-Dcassandra.jmx.remote.port``, its unit not setting ``LOCAL_JMX`` to
another value), or the local branch (the ``then``) on a node whose JVM took the remote one (the other way round),
each branch with its own port line as in the stock file (else the port may come from elsewhere: not known). The
import reads no variable from it and says it in one line, the self-check too; ``apply_config`` writes the stock branch
without it, with no restart (the same JVM arguments). Cassandra not running, its file changed since it started, or
both ports or none in its arguments: as any other line.
Not seen: a ``LOCAL_JMX`` set outside the unit (``cassandra.in.sh``, ``/etc/default/cassandra``, an
``EnvironmentFile``) changed since Cassandra started, the next start then taking the other branch: change it with a
restart, or import again after it.
The stock ``-Dcom.sun.management.jmxremote.password.file`` line commented out is the same as the stock file when the
running JVM never reads that file: JMX authentication off (its last ``-Dcom.sun.management.jmxremote.authenticate`` not
``true``), and none of ``-Dcom.sun.management.jmxremote.port``, ``-Dcom.sun.management.config.file``,
``-Dcassandra.jmx.remote.login.config``, ``-Djava.security.auth.login.config``, ``-Dcassandra.jmx.authorizer``; nor
options its command line does not show (``_JAVA_OPTIONS``, ``JDK_JAVA_OPTIONS`` or ``JAVA_TOOL_OPTIONS`` in its
environment, an ``@file`` or ``-XX:VMOptionsFile`` in its arguments). The
import says it in one line; ``apply_config`` writes the stock line back with no restart, and says under the node that
the next restart adds that option (no effect now). Not the access file: Cassandra gives it to its JMX server whatever
the authentication, which reads it at start.
On such a local JMX node whose JVM arguments name neither ``-Dcom.sun.management.jmxremote.password.file`` nor
``.access.file`` (nor ``-Dcom.sun.management.config.file``), with no option its command line does not show (as above),
the JVM reads neither JMX users' file: their users are not imported, said in one line, and ``cassandra_config`` leaves
the files as they are.
``logback.xml`` is read as logback reads it: its root level, the ``org.apache.cassandra`` level, the lowest level
``system.log`` takes (``cassandra_log_system_level``, its ``ThresholdFilter``), ``debug.log`` and the
console, the stock ``AUDIT`` appender and its logger uncommented (``cassandra_log_audit_file``, written only when it is
not its default: on with ``FileAuditLogger``) and the dir of its file (``cassandra_log_audit_dir``), the dirs of ``system.log`` and ``debug.log``
(``cassandra_log_system_dir``, ``cassandra_log_debug_dir``, as the node writes them: the log dir written as itself
too), 5.0's ``CQLLOG`` appender named by ``<root>``
(``cassandra_log_cql_table`` and its level), the rotation of each file (``cassandra_log_<system|debug|audit>_*``), its
rolled files zipped or not (``cassandra_log_compress`` for ``system.log`` and ``debug.log`` when both agree,
``cassandra_log_audit_compress``), logback's JMX MBean (``<jmxConfigurator />``, ``cassandra_log_jmx_configurator``), the
pattern of the log lines (``cassandra_log_pattern``, when every encoder has the same), the appenders ``<root>`` names besides the stock ones
(``cassandra_logback_root_extra_refs``), the loggers that only set a level (``cassandra_log_levels``), however written
and wherever they are. logback (1.2, as in Cassandra 4.x and 5.0) reads its ``<appender>`` and ``<logger>`` elements
in any order once each ``appender-ref`` comes after its appender: ``cassandra_config`` and the self-check compare them
so (no appender nor logger named twice; with a ``<property>`` or an ``<include>``, read in order, in the file's order).

Other hand edits no variable covers (an extra logback appender, a line in the middle of ``cassandra-env.sh``, or one
that sets what a variable does) fail the self-check. Carry them in the inventory (the variables above, if their place
does not matter), or give the file your own template, ``cassandra_config_template_overrides`` (e.g.
``{logback.xml: "{{ inventory_dir }}/templates/logback.xml.j2"}``), which ``cassandra_config`` and the self-check
render instead of the role's (in its path the self-check resolves the inventory's variables and ``{{ inventory_dir }}``, no other magic
variable); a re-import does not carry the end lines your template has itself. With
``-e import_keep_hand_edits=true`` the files that have them are left as
they are on their node instead (``cassandra_config_keep_files`` in its ``host_vars``: ``cassandra_config`` neither
writes nor compares them); or only the files named (``-e import_keep_hand_edits=logback.xml``); nodes added later get the role's files.

The JVM options are imported as the running Java reads them: ``bin/cassandra`` passes on ``jvm-server.options`` and
one ``jvm<N>-server.options`` (4.x: ``jvm8`` on Java 8, else ``jvm11``; 5.0: ``jvm11`` on Java 11, else ``jvm17``).
The extra options of another one (a heap in ``jvm11-server.options`` on Java 17) are imported as they are: the role
writes that file the same, and the JVM keeps not reading it. An option worth a look (``-Xss``
far from the usual 256k to 1m, ``-XX:-UseBiasedLocking`` on Java 17, an option set twice with another value: the
JVM takes the last one, the other is never used) is imported as it is; ``drift`` (WORTH A LOOK) and ``health_check`` say why and
which variable to change; ``preflight`` warns the same way, and a Java change
(``update_java``, ``upgrade``) is refused while the options that Java reads hold one it does not start with;
``update_java`` and an ``upgrade`` to another series also while the options file the node then reads is in
``cassandra_config_keep_files`` (it would be read as it is). Options given another way
(``JVM_EXTRA_OPTS`` in ``cassandra_service_environment``) are not checked.

Before anything changes, ``update_java`` and ``upgrade`` also follow what ``cassandra-env.sh`` will check with the
options the new Java reads: the role's ``jvm-server.options`` and ``jvm<N>-server.options`` (or the node's own when
``cassandra_config_keep_files`` keeps them, read on the node, with a kept ``cassandra-env.sh``), their GC and extra
options, the heap. A move it would not start with is refused, naming the variable or kept file that holds the option
and what to change: ``-Xmx`` or ``-Xms`` alone (it greps the letters: ``-XX:MaxHeapSize`` is no Xmx), ``-Xmn``
without ``-Xmx``, ``-Xmn`` under G1 (a GC change with the series included), ``MAX_HEAP_SIZE`` without
``HEAP_NEWSIZE`` under CMS, a Prometheus exporter agent in the new file while the role writes one. Nothing is checked
when the node keeps its options file and its GC. A heap that changes with the options file (one the new file sets, or
one the old file set that goes) is a line of ``update_java``'s plan under its node (``upgrade``: of the prepare
phase), e.g. ``heap after the move: 24 GiB (cassandra_jvm11_extra_options: -Xms24G -Xmx24G); inventory now: 31 GiB
(cassandra_heap_size)``; ``now: not known`` when the Java the node runs could not be read.

Before writing anything, the import checks itself: for each node read, the files the roles would write with the
imported variables (``cassandra.yaml``, ``cassandra-env.sh``, the JVM options, rackdc, logback, the JMX users' files,
and the unit and ``medusa.ini`` when the roles manage them) are compared with the node's, setting by setting, as
Cassandra, the JVM, bash and systemd read them; and the owner, group and mode ``cassandra_config`` would give the
config and JMX files with the node's (one line per file that differs). On a node whose ``cassandra_linux_manage`` stays
true (every node read, unless a file of yours sets it false), what ``cassandra_linux`` would change there is worked
out from what the import read:
the kernel settings (live and in their files, the same keys out of ``/etc/sysctl.conf``), swap, its limits file, the
block its earlier versions wrote in ``limits.conf`` and RedHat's ``90-nproc.conf`` line, THP and its
``disable-thp.service``, time sync and chrony's servers, and the data devices (read-ahead, scheduler, LVM read-ahead, its udev rule,
tuned's profiles). Each change is a difference, under its own heading; a file the role would write that leaves the
node's values as they are now (e.g. ``90-nproc.conf`` where the cassandra user's limit stays the same) is not, the
report notes it as "no effect". The way out keeps the part as the nodes have it (below), or changes the nodes as the
roles would, then imports again.

``-e import_keep_hand_edits`` names the config files to keep as they are (``true``: every hand-edited one) and the
parts of the nodes to keep by hand, comma-separated: ``os`` (all the OS settings), or finer ``sysctl``, ``limits``,
``thp``, ``swap``, ``timesync``, ``disks``; ``unit``, ``repo``, ``cqlsh``, ``firewall`` (e.g.
``-e import_keep_hand_edits=logback.xml,thp,unit``). A name that is neither stops the run, listing both kinds. Each part
kept gets the finest switch that leaves it as the node has it in ``host_vars`` (``cassandra_linux_manage: false``,
``cassandra_linux_thp_enabled`` and ``_defrag: keep``, ``cassandra_service_unit_manage: false``...), with
``cassandra_import_kept: [<parts>]``, and the report lists it under ``KEPT BY HAND (your choice)``. One rule for
files and parts: each run keeps only what it names, everything else is imported and checked by the self-check. A part
the last import kept (its ``cassandra_import_kept``, or the ``*_manage: false`` a 2.1.0 release candidate wrote for a
node it read) and this run does not name is imported, with one line in the report (e.g. ``firewall: kept by hand by
the last import, now imported``, with the option that keeps it). A ``host_vars/<node>/main.yml`` of the last
import that cannot be read (vaulted, or not YAML) gets a line too: the parts it kept, if any, are imported. The
``host_vars`` of a 2.1.0 release candidate have no ``cassandra_imported_host`` mark: until the next import writes it,
add_node and replace_node do not see that a node there was imported. The report starts with ``SELF-CHECK PASSED``, or with ``SELF-CHECK
FAILED`` and the differences: the inventory is then marked ``# NOT VALID`` in its hosts file and the playbook fails
(``-e import_strict=false`` writes the same files without failing, to inspect them: not safe to apply). The run
ends with a short ``SELF-CHECK FAILED`` block, which says why the inventory does not reproduce the nodes yet: the
differences by what the import establishes of their cause (settings no inventory variable sets, a file of yours that
gives another value, parts of the nodes outside the config files, the same settings in another layout, others), each
with what ``apply_config`` would do (when there are several, a line under the verdict says how their node counts make
its total: ``122 + 1 nodes, counted by problem below``); under each, the files with their node count and nodes,
each setting in the file's own words (a YAML key, a JVM option, a variable of ``cassandra-env.sh``, logback's elements: ``AUDIT / rollingPolicy /
fileNamePattern``) with the node's value and Ansible's (``absent``, ``present``, ``(empty)``); then ``To pass:``, each
way out with its option: ``-e import_keep_hand_edits=<files or parts>`` to keep them as the nodes have them, the value
to set in your file (or the line to remove), ``-e import_allow_unread=true`` for the nodes not read, and
``-e import_strict=false`` to take the change (it only writes the inventory: ``apply_config --check --diff`` before
applying). The report's ``SELF-CHECK`` (under ``TODO``) has the same; ``report.details.txt``'s ``SELF-CHECK`` has
each difference as the self-check found it (full XPaths, both values as written), and its ``DETAILS`` the lines of
the hand edits. The OS tuning of a node left
as it is (``cassandra_linux_manage: false``), ``/etc/default/cassandra``, ``cassandra-topology.properties`` and the owner
and mode of the unit and ``medusa.ini`` are not compared. A file the roles would write with no effect on the node's values
(the self-check's notes "no effect") is listed in the report under ``APPLY_CONFIG WILL REWRITE (no effect)``:
``apply_config`` says it changed them. An error while the inventory is written is not shown (the variables hold passwords):
``-e import_debug=true`` shows it.

When a node has Cassandra Medusa and ``/etc/medusa/medusa.ini``, its version and settings are imported and
``cassandra_medusa_enabled`` is set, so nodes added later get the same Medusa, in the same virtualenv path
(``cassandra_medusa_venv``), or without a virtualenv when the nodes' Medusa is in a system Python
(``cassandra_medusa_venv: ""`` and that Python). Medusa is looked for at ``import_medusa_path`` when given (its
virtualenv or its ``medusa`` script, a full path on the nodes), else in the PATH, else in ``/opt/cassandra-medusa``,
``/opt/medusa`` or ``/usr/share/cassandra-medusa``, else in the PATH of a login shell of the ``cassandra`` user, then
of root (``bash`` run as that user, without a terminal, stopped after 10 seconds), and last in any virtualenv under
``/opt``. Its version is read by running its Python as ``cassandra`` (as root only when there is no ``cassandra`` user
and root owns both the script and the Python); a script or a Python owned by another user than root or ``cassandra``
is not run. A virtualenv found through a login profile is reported: the roles leave profiles alone, new nodes get
``/usr/local/bin/medusa``, and ``cassandra_medusa_profile_d: true`` adds the virtualenv to every login shell's PATH. A
Medusa installed by a package is not managed (the report says so).

Passwords found in the configuration go to separate ``secrets.yml`` files, as ``vault_*`` variables that hold
the secret values only; ``main.yml`` keeps each variable whole, in clear, and refers to each secret where it is:

.. code-block:: yaml

    # group_vars/<cluster group>/main.yml
    cassandra_jmx_users:
      - access: readwrite
        name: jmxops
        password: "{{ vault_cassandra_jmx_users_jmxops_password }}"
    cassandra_cql_password: "{{ vault_cassandra_cql_password }}"

    # group_vars/<cluster group>/secrets.yml
    vault_cassandra_jmx_users_jmxops_password: <the password>
    vault_cassandra_cql_password: <the password>

A ``vault_*`` name is ``vault_`` and the variable's name, then where the secret is in its value: the keys on the way
(``vault_cassandra_extra_settings_server_encryption_options_keystore_password``), a list item by its ``name`` (a JMX
user) or else by its place from 1 (``vault_cassandra_jvm11_extra_options_2``), with ``_2`` after it when one of
your files already uses that name; the name stays the same from one import to the next while the value keeps its
shape and your files their names. A ``host_vars`` ``main.yml`` refers to its own ``secrets.yml``. A secret that
ansible-core 2.16 would read back as another type through the reference (the text ``True`` or ``False``, a text
starting with ``[`` or ``{``) keeps the earlier form: the variable whole in ``secrets.yml``, under its own name.
An import of an earlier release wrote whole variables in ``secrets.yml``: the next import writes both files again,
once, in this layout (the report says so; the same values, nothing for ``apply_config`` to do). The ``secrets.yml`` files are encrypted with ansible-vault as a whole
with ``import_vault_password_file`` (and ``import_vault_id``) when given, else with Ansible's vault
password file (``vault_password_file`` in ``ansible.cfg``, see `Project setup`_, or ``ANSIBLE_VAULT_PASSWORD_FILE``).
``--vault-password-file`` and ``--vault-id`` on the command line, and ``vault_identity_list``, are not used: set the
file in ``ansible.cfg`` instead. An executable password file is run, as Ansible does (a
``<name>-client`` script with ``--vault-id <import_vault_id or default>``); an empty password is refused.
Without a password file, they are written in clear with mode ``0600``, and the report and the end of the run give the
``ansible-vault encrypt`` command to run; a vaulted ``secrets.yml`` already there is then never overwritten in clear
(the import stops). A vaulted ``secrets.yml`` whose content has not changed is left as it is on a re-import.

With CQL authentication on (a ``PasswordAuthenticator``), the operations that read the replication (``decommission_node``,
``topology``, ``rolling_restart``...) log in with ``cassandra_cql_username`` and ``cassandra_cql_password``, which no
node gives. They run ``cqlsh`` on a node as the user Ansible logs in as, not root (``become: false``), found in that
user's ``PATH`` (``/usr/local/bin`` first); a cqlsh elsewhere (a virtualenv's) is given by
its full path in ``cassandra_cqlsh_command`` (e.g. ``/opt/cassandra/venv/bin/cqlsh``). cqlsh then reads that user's
``~/.cassandra/cqlshrc``, not root's: its TLS settings (``[connection] ssl``, ``[ssl] certfile`` and ``validate``, a
certificate that user can read) and, when ``cassandra_cql_username`` is not set, its credentials
(``cassandra_cqlsh_credentials`` writes them for the ``os_user`` it names: that user, for these runs). When your inventory (any ``group_vars`` or ``host_vars`` file, vaulted or not) or ``-e`` sets them, the
import checks them with a real CQL login on one node (as the operations log in) and does not ask, nor write them (a
refused login is a ``TODO``). A login an earlier import wrote is kept on a re-import (``-i <node>,`` too). Otherwise it asks for them on the terminal (the password not shown), checks each one
(3 tries), and writes them with the cluster's variables, the password in ``secrets.yml`` (vaulted as above). Nothing
before the write needs them (the read runs ``cqlsh --version`` only): it asks once, when it writes the inventory,
after the self-check. A failed self-check (``import_strict``, the default) writes the inventory marked ``NOT VALID``
without asking: the import that passes asks. Without a terminal, under ``--check`` or with
``-e cassandra_operation_confirm=false`` it does not ask: a ``TODO`` says how to set them (under ``--check``: asked
at the real import, then written). A stop after the login is typed and before the inventory is written (another
cluster's files there, a vaulted ``secrets.yml`` without the vault password) says it was not saved: the next import
asks again, or it can be given without typing it, from a vaulted file (``ansible-vault create cql_login.yml`` with
``cassandra_cql_username`` and ``cassandra_cql_password``, then ``-e @cql_login.yml --ask-vault-pass``; a login given
so is used, not written). No password is shown on the screen, in the report or in a log.

The cluster's group is its cluster name's (``test_cluster`` for ``Test Cluster``), or the one ``-e import_group=<name>``
gives (an Ansible group name: letters, digits and ``_``, not a digit first; written in lower case): the name of its
hosts file, of its ``group_vars`` directories (``<name>``, ``<name>_<dc>``, ``<name>_<dc>_<rack>``), of its report
directory, and the one the playbooks then take (``-e cassandra_hosts=<name>``). Two clusters of one name (the default
``Test Cluster``) need it: the second import of that name stops, saying so. A re-import finds the group again (the
group the given nodes are in whose hosts file the import wrote), with or without ``-e import_group``.

Every file the import writes starts with ``# Written by community.cassandra.import_cluster for <cluster group>``. A
cluster whose ``<cluster group>.yml`` is there already is refused unless ``import_force=true``, and even then when none
of that file's hosts is a node of this cluster (by host name, address or ``ansible_host``: neither the inventory nor
the report records the Host IDs): another cluster of the same name, whose files it would write over; the way out is
``-e import_group=<another name>`` (the directory
itself may exist, with other clusters); then the import writes the files at its own paths (``<cluster group>.yml``,
``group_vars``/``host_vars`` ``main.yml`` and ``secrets.yml``), removes the files with its header for this cluster it
no longer writes (the ``host_vars`` of a node gone from the ring; a vaulted one only when it decrypts with the
password at hand), and keeps every other file there: your ``group_vars/all/*.yml`` (a mirror, a vault), an
``ansible.cfg``, notes, the other clusters' files; dot-dirs (``.git``) are not looked into, and no directory is
removed. The other clusters' files are neither removed nor written over: a host or group name another cluster has
already, a group your own inventory files there give hosts, children or vars, another cluster whose name makes the
same group (``Prod A`` and ``prod-a``), or a hosts file of an earlier import into a directory of its own
(``hosts.yml`` at the top, or any in a subdirectory) stops the import, before anything is written
(``import_host_names: fqdn`` or ``ip`` for host names). Its ``STOPPED`` screen lists each clash, then ways out
that each solve them all (or the options to give together); it never says to move a file. Hosts files of imports
into a directory of their own, all in one subdirectory that is the inventory the run or ``ansible.cfg`` reads:
``-e import_dir=<that subdirectory>``; in any other shape, ``-e import_dir=<another dir>``, a directory of its own
(then ``-i <that dir>``). A cluster whose group would be ``all`` or
``ungrouped`` (cluster name ``All``) cannot be imported: Ansible takes those groups on its own. A file from an
earlier release, whose first line names no cluster, is this cluster's when this cluster's hosts file alone names its
group or host; otherwise it is kept as it is and listed in the report. A ``<cluster group>.yml`` without that first
line that holds this cluster's group alone (an old ``hosts.yml`` moved there by hand, or one edited by hand) is its
hosts file: replaced, the old one kept as a backup. A ``main.yml`` or ``secrets.yml`` without that first line laid
out as the import writes it (``---``, blank lines, then one of its block titles as it is, such as
``# Cluster & topology``: an import from before that line) is an earlier import's too: this cluster's when its hosts
file there, or else the one it writes, names its group or host; replaced, or removed when the import no longer writes
it (a node named by its address then, by its hostname now), each kept as a backup. Files of an earlier import that no hosts file says are this cluster's stop the import;
``-e import_adopt=true`` takes them over (the ones at the paths it writes, or in its groups' and hosts'
dirs), each file replaced kept as ``<file>.<date>~``. Never a file whose first line names another cluster. The report lists the files removed, the files
kept (down to ``group_vars/<group>/``), and the files replaced at its paths that did not have its header, each kept
as a ``<file>.<timestamp>~`` backup. A file of the import you edit by hand is replaced by the next import: put your own
settings in files of your own (``group_vars/all/local.yml``, ``group_vars/<cluster>/local.yml``), which a re-import
keeps. Where one of them and the import's ``main.yml`` set the same variable, ``main.yml`` wins: Ansible reads the
files of a ``group_vars/<group>/`` directory in name order, the last one winning (``local.yml`` before ``main.yml``),
and a cluster's groups over ``all``. So a file of your own gives the variables the import does not write: the ones
it cannot read from the nodes, and the ones where the nodes already have your value (see below). To change a value
the import writes: set yours in your file, delete the line from ``main.yml``, then run ``apply_config`` (the nodes get
your value); the next import finds it on the nodes and no longer writes it.

Your own variables files in the inventory directory (``group_vars/all/*.yml``, and those of this cluster's groups
and hosts) apply to the hosts too: the import takes them into account, for the variables it reads from the nodes
(not the ones it cannot read, listed under ``FOR INFO``, nor confirmations and restart switches). Each node gets
its live value: written where yours would change it, not written again where yours already gives it; the self-check
reads them too. Every node whose live value differs from yours is listed in ``report.details.txt`` (FOR INFO)
(kept as found: delete the line the import wrote to apply your standard). A template of yours is compared node by
node when the import can work it out, as Ansible would render it for that node: the address and host name facts the
import writes itself, the node's name, and the variables your files and the node give (a list of JMX users whose
passwords are ``"{{ vault_... }}"`` of your own vaulted file, ``cassandra_{{ cassandra_cluster_name }}``); what it
can't compare (a fact, a filter, an inline vaulted value of yours, a vaulted file without the vault password, a
default made of facts) is said in the head, under ``in sync with Ansible``. Not read: the groups your own hosts files give these hosts, and the variables written in
hosts files; keep your settings in ``group_vars/all``. Then ``apply_config --check --diff`` changes nothing.

The import writes two files, for a reader who may be new to Cassandra and to the collection. ``report.txt`` says
what was imported and what to do, by urgency, always in the same order, each section under its title in a rule
(``==== TODO ====``). Its head is the ``IMPORT orders  12 nodes`` line (``--check: inventory not written`` on it
under ``--check`` when it fits in the line, else under it), how many TODO steps there are (``1 TODO``, none when there is nothing to do), in sync with
Ansible (``yes``, ``no``, or ``not all verified`` with what was not: nodes not read, files kept by hand; values not
compared, vaulted files not read and the settings of your files the nodes' values were kept over whatever the
answer), the self-check (``passed``, or ``not passed yet: TODO step 2``), the files written
and where the report is; then:

- ``TODO``: what to do before using the inventory, one numbered step each, with why, the command to copy (paths
  from the current directory; the import command again with ``-e import_force=true``) and what to check
  after: nodes not read (what importing without them means), settings their Cassandra rejects, a self-check that failed (its ``SELF-CHECK``
  right under it), your files that still win over the import, a snippet of yours no longer read, a replace flag in
  a file kept by hand, passwords written in clear, files of an earlier import of unknown origin, the CQL login (the
  inventory of ``ansible.cfg`` a ``-i`` run did not read: a paragraph of the head, with its way out);
- ``HAND EDITS``: the lines changed by hand that ``apply_config`` would put back (keep a file with
  ``-e import_keep_hand_edits=<its file>``), the ones moved to variables;
- ``DIFFERENT ON SOME NODES``: a table per setting, every value with its nodes, where each is set, and how to give
  every node one value: the files to edit, what then happens on the nodes (restart or not) and the command to check it
  first;
- ``APPLY_CONFIG WILL REWRITE (no effect)``: what the next ``apply_config`` writes with no effect on the nodes;
- ``WHAT TO DO NEXT``: the next steps, numbered (review and commit, the git step only when the inventory directory
  is in a git work tree; the read-only checks and what each should show, without ``-i`` on the inventory of
  ``ansible.cfg``, without ``-e cassandra_hosts`` when it holds this cluster alone).

What works but deserves a look (a heap too small, no authentication on a reachable address, a JVM option set twice,
transparent huge pages on, a large read-ahead set by tuned, Medusa without its ``medusa.ini``...) is not the import's
to say: ``drift`` says it, in its ``WORTH A LOOK`` section, and ``health_check`` the settings of it. The values the
import kept as the nodes have them stay written in the inventory (``report.details.txt``, FOR INFO, lists them, and
the values of your files the nodes do not have).

``report.details.txt`` (``report.check.details.txt`` under ``--check``) holds the rest, for reference: what the
report is and the words it uses (inventory, data center and rack, self-check, ``apply_config``, ``-e``), where the
settings go (each file of the inventory and how many settings it holds), the settings that are not the collection's
default, the versions, the convergence, the OS tuning (live value, the collection's in parentheses), the files removed
or replaced, what is not read from the nodes, then what was read on each node: the lines every node has once, then
each node's own lines only (a node's name read as ``<node>``, its address as ``<its address>``).

A setting or a file is said in plain words the first time it is named (``cassandra_num_tokens (how many slices of
the data each node owns)``). A node list is in its shortest exact form, with its count, by the inventory's DCs and
racks, ``all`` every node of the cluster (a node not read shows: ``all - n4``): ``all (12 nodes)``, ``all - n4 (11 nodes)``, ``dc1 + n7 (7 nodes)``, ``dc1 - n3 + n9 (6 nodes)``, else the
names. A long value is summarised (``20 lines (first: # BEGIN agent)``), whole in the files written; an empty one
is ``''``, a null ``(empty)``, a series as its version (``4.1.x``); a file's mode is never taken for a secret
because of the file's name (``jmxremote.password: 0400``). The run ends with ``report.txt`` made shorter (each difference as its table, each file
kept by hand as its line, their steps in ``report.txt``) and where the report is; nothing else is printed under the
``community.cassandra.ops`` callback, which draws each section's rule.

With ``-e import_report_shareable=true`` (off by default), the import also writes ``report.shareable.txt`` next to the
report (mode ``0644``), a copy of ``report.txt`` and ``report.details.txt`` in one file to send to someone who helps
(a colleague, a forum, an issue): the same sections, hand edits and their lines, versions and the import's own notes,
with the node names as ``n1``, ``n2``... (in the order of their names, whatever their case, a node named by its
address too), the clusters as ``c1`` (its name with spaces, ``-`` or ``_``), a data center or rack named after the
site as ``dc1``, ``r1``... (after the ``dc1`` already in use), every address as ``IP``, the host names and domains
that are not a node's as ``domain1``..., URLs as ``url1``..., the absolute paths outside the stock Cassandra and OS
directories (``/etc/cassandra``, ``/var/lib/cassandra``, ``/var/log/cassandra``, ``/usr/bin``...) as ``/path1``...,
the names of the inventory and report directories and of your own groups and hosts, Medusa's bucket, prefix and fqdn
values and the user names (``bucket1``, ``user1``); a name inside a file name, a stock path or a compound word too
(``/etc/cassandra/ssl/n1.jks``, ``n1-old``); secrets stay masked, every line masked again. Common words
(``cassandra``, ``data``, a rack ``a``, a cluster named ``cassandra``) are kept; a short host name that is not a
node's may remain: read the copy before sharing it. Its key (``n1 = db-paris-01``...) is
``report.shareable.key.txt``, mode ``0600`` before anything is written in it, for you only, never in the copy; under
``--check`` only the copy is written. The copy and key an earlier import wrote next to the report (known by their
first line), and ``report.shareable.map`` (an earlier release candidate's key), are never removed nor overwritten
(the key of a copy already shared must not be lost): with it off (they described that import), or when this import
writes another text in their place (the run's time and build left out), they are moved aside as
``<file>.<date>@<time>~`` and said, with whose report is next to them when it is not this cluster's. The copy and
its key go together: when one is moved aside, the other one too (a node replaced changes the key, not always the
copy). A link this import writes over is moved aside itself (the file it points to is unchanged); one it does not
write over is kept. Under ``--check`` it only says what it would do, except for the copy ``--check`` writes itself
(``report.check.shareable.txt``). When the name chosen is taken meanwhile (another import in the same directory),
nothing is written over the file: the run stops, after saying what was moved, and the next run takes the next
free name; when ``mv`` fails otherwise, the stop shows its error, to fix first.

The report's convergence (under ``FOR INFO``) is the way from an imported cluster, with values kept per DC, rack or node, to one
group with every setting in ``group_vars/<cluster group>/``; it is worked out from what the import found and changes
nothing it writes. Its first line counts the settings every node shares (``41 of 47 settings have the same value
on every node, 6 differ, 3 files kept by hand``): one per settings row, the addresses and what a node keeps for life
(``cassandra_num_tokens``...) not counted. Then each setting that differs, the safest change first: its values with
their nodes (an inventory group named when they are exactly its nodes), the value most nodes have and where to write
it (in ``group_vars/<cluster group>/``, removed from the ``group_vars`` and ``host_vars`` below it, never from a shared file
of yours such as ``group_vars/all``, which the other clusters of the directory read too (one below the cluster
group is named); a sub-key of a dict set in the
files that keep another value of it), how many nodes would change and what follows (``no restart`` for an owner,
group or mode, for the OS settings of ``cassandra_linux`` and for a setting of ``logback.xml`` alone (logback reads
the file again), ``then restart`` for another config file, ``restart unknown``
for what ``apply_config`` does not write; a cluster-wide switch (encryption, authentication) with its procedure first, a keystore or truststore checked on the
node first, a version only upgraded to the newest (``upgrade``, ``update_java``), a login of the
playbooks (``cassandra_jmx_password``...) which the nodes must accept first, a heap sized for the machine, a data
directory moved by hand, the node stopped; the seeds go with ``change_seeds``, live), and the command that shows it
before it is done (``apply_config --check --diff``, with ``--limit`` to the nodes that change when there are 10 at
most, the whole cluster when a file of yours is named: it reaches other nodes too). Last, the files the nodes keep as edited by hand (``import_keep_hand_edits``): each edit with the
variable and the value that would carry it (or none), and how to give the file back to the roles (the variable in
``group_vars/<cluster group>/`` when every node has the same edits, else in the host_vars of these nodes, taken out of ``cassandra_config_keep_files``: ``apply_config`` then writes the file and
restarts the node). Once the nodes have the new
values, import again: the import keeps what every node has in ``group_vars/<cluster group>/``.

A re-import reads the cluster from the inventory (``-e cassandra_hosts=<cluster group>``, or ``CASSANDRA_CLUSTER``,
or nothing when the inventory holds this cluster alone): its connection variables and its JMX and CQL logins, vaulted
ones too, come with it, which ``-i <node>,`` does not give. Review it before it writes anything: with ``--check --diff``
it shows the changes of every file it would
write or remove (the ``secrets.yml`` files hidden) and the summary, and writes nothing in the inventory: only its
report, as ``report.check.txt`` next to ``report.txt`` (left as it is). Its
``WHAT TO DO NEXT`` says what the run without ``--check`` would write (``Write the inventory: the same command
without --check (2 new files; changed: ...; removed: ...)``); a re-import that would change no file says
``unchanged:`` in its head:

.. code-block:: console

    $ ansible-playbook community.cassandra.import_cluster -e cassandra_hosts=orders -e import_force=true --check --diff
    $ ansible-playbook community.cassandra.import_cluster -e cassandra_hosts=orders -e import_force=true

Then check what the roles would change:

.. code-block:: console

    $ ansible-playbook -i inventories community.cassandra.preflight -e cassandra_hosts=orders
    $ ansible-playbook -i inventories site.yml -e cassandra_hosts=orders --check

Repeat until the diff only shows what you intend to change. The confirmation prompt is a last safety net, not a
replacement for this step.

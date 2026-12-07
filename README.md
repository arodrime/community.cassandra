# Cassandra Collection
![CI](https://github.com/ansible-collections/community.cassandra/workflows/CI/badge.svg)
![CI_roles](https://github.com/ansible-collections/community.cassandra/workflows/CI_roles/badge.svg)
[![Codecov](https://img.shields.io/codecov/c/github/ansible-collections/community.cassandra)](https://codecov.io/gh/ansible-collections/community.cassandra)
![Build & Publish Collection](https://github.com/ansible-collections/community.cassandra/workflows/Build%20&%20Publish%20Collection/badge.svg)

This collection called `cassandra` aims at providing all Ansible modules allowing to interact with Apache Cassandra.

As this is an independent Collection, it can be released on it's own release cadance.

If you like this collection please give us a rating on [Ansible Galaxy](https://galaxy.ansible.com/community/cassandra).

## Collection contents

### Roles

These roles prepare servers with Debian-based and RHEL-based distributions to run Cassandra. They need root on
the hosts: apply them in a play with `become: true`.

- `cassandra_change_report`- Used by the other roles: show and record what they change (before -> after), also under `--check`.
- `cassandra_config`- Template Cassandra's configuration files from stock defaults.
- `cassandra_firewall`- Manage the firewall on Cassandra nodes.
- `cassandra_install`- Install Cassandra.
- `cassandra_linux`- Configure Linux OS Settings for Cassandra.
- `cassandra_medusa`- Install Cassandra Medusa (backups) with pip and write its `medusa.ini` (optional: `cassandra_medusa_enabled`).
- `cassandra_axonops`- Install the AxonOps agent and its Java agent, write `axon-agent.yml` (optional: `cassandra_axonops_enabled`).
- `cassandra_operation`- Used by the playbooks: their task files (cluster health, rolling operations, node checks, waits) and their settings; not run on its own.
- `cassandra_repository`- Configures a package repository for Cassandra on Debian and RedHat based platforms.
- `cassandra_service`- Run Cassandra under a systemd unit, start it and wait for the node to join.

#### Playbooks

Operations on a cluster, described by one inventory group (`-e cassandra_hosts=<group>`, or the cluster the
environment variable `CASSANDRA_CLUSTER` names, both set: the same one; neither: the inventory's only cluster,
as the import lays it out, else the run stops naming the clusters; no group name is a default; per-cluster
settings such as `cassandra_seeds` in its group_vars). Run them with
`ansible-playbook community.cassandra.<name>`: they ask for root on the nodes themselves where they need it
(no `-b`, no `become` in `ansible.cfg`). With `stdout_callback = community.cassandra.ops` in `ansible.cfg`
(`[defaults]`), they print only what an operator reads: a verdict, the plan, the progress, the recap, what is left
to do, the questions and the failures (`-v` for everything); with the default callback, set
`callback_result_format = yaml`.

An operation that targets particular nodes takes them in `cassandra_target_nodes` (hosts or groups of the inventory,
comma-separated), as `cassandra_target_dc` and `cassandra_target_rack` name a datacenter and a rack.

- `help`- Read-only, from the inventory alone (no node contacted): the cluster it describes (picked as the operations pick it), every operation with its command filled for this inventory, and advice (none named on an inventory of several: the operations for any cluster and the clusters found); `-e help_topic=<operation>` details one operation, `-e help_write=true` writes it as `RUNBOOK.md` next to the inventory.
- `preflight`- Checks the cluster before changing it (settings that must match on every node, racks per datacenter, seeds, the account Cassandra runs as can read the config; warns about unknown `cassandra_*` variables).
- `create_cluster`- Prepares the nodes, then starts them one at a time, seeds first; with one token per node, works out evenly spaced tokens.
- `add_node`- Adds the nodes in `cassandra_target_nodes` to a running cluster: all prepared at once (nothing started), then started and bootstrapped one at a time; with one token per node, `cassandra_token_auto` shows and picks where they go.
- `move_node`- One token per node: moves nodes to new tokens one at a time (by default, the fewest moves that even out each datacenter), then cleans up.
- `rolling_restart`- Drains and restarts the nodes one at a time, waiting for the cluster to be up in between.
- `rolling_reboot`- Same, rebooting the hosts (OS patching).
- `update_java`- Moves the cluster to the Java in `cassandra_java_version`, one node at a time.
- `sync_clocks`- Shows each node's clock as its time sync daemon reports it (synchronised, source, offset, error bound) with a verdict, and brings time sync up where it is missing (live, or in a restart window for a running node whose clock needs a step); `create_cluster` and `add_node` check the clocks the same way before starting nodes.
- `apply_config`- Applies the whole inventory to the nodes: the config files, the OS settings (`cassandra_linux`'s), Medusa, the repository, packages and firewall, the Java (`cassandra_java_version`), a newer release of the node's series (`cassandra_package_version`) and what the `cassandra` unit gives the running Cassandra. Shows the settings that differ (the inventory's value, then each other value with its nodes), asks once, then applies the OS settings live on their nodes at once, and writes the nodes that need it: the ones it does not restart at once, then the others (and any firewall change) one at a time, each restarted once at most, only when it needs it. Another series, a host to add or remove, stop it before any change with the command to run. Each run writes its report to `reports/<cluster>/apply_config-<date>.txt`.
- `health_check`- Read-only health report of the cluster from every node, each node's clock included; fails when there is a problem.
- `drift`- Read-only: how far the cluster is from the collection's defaults (each setting off stock with its nodes, whether `apply_config` restarts for it and the `grep` that finds where the inventory sets it; the files kept by hand apart), the settings not the same on every node, and whether the nodes still match the inventory (`apply_config`'s compare, nothing changed; `-e drift_nodes=false`: the inventory alone). The screen gives the verdict first and sums the rest up (`-e drift_details=true`: every setting); every line is in `reports/<cluster>/drift-<YYYY-MM-DD-HHMMSS>.txt`.
- `status`- Read-only view of the ring from one node (`nodetool status` per datacenter, a summary per rack and datacenter, inventory hosts missing from the ring and the reverse; the verdict first); fails only when no node answers (of `cassandra_target_nodes`, when given).
- `cleanup`- Runs `nodetool cleanup` node by node, rack by rack, DC by DC or everywhere at once, checking the cluster before each batch.
- `decommission_node`- Removes the nodes in `cassandra_target_nodes`, one at a time; a node taken out of `cassandra_seeds` is first dropped from the other nodes' seed lists; a datacenter that keeps nodes but no seed in `cassandra_seeds` gets seeds of its own (live, with a warning and the `cassandra_seeds` line to put in the inventory); refuses fewer nodes than replicas.
- `topology`- Makes the ring match the inventory (the desired state): adds the hosts of the cluster's group not in the ring (as `add_node`), applies `cassandra_seeds` (as `change_seeds`), decommissions the hosts marked `cassandra_node_state: absent` still in it (as `decommission_node`); one screen, one question, `--check` shows the plan. Every playbook leaves the hosts marked absent out.
- `replace_node`- Replaces a dead node (`cassandra_replace_address`) by a blank host (`cassandra_target_nodes`), which takes over its tokens and data.
- `reset_node`- Empties nodes that are not members of the cluster (`cassandra_target_nodes`: started once by mistake, a failed bootstrap) for a fresh start; refused on any node the cluster sees in its ring. `add_node` does the same by default for a new node that holds data, when it is down, in no ring and of this cluster or `Test Cluster` (`cassandra_add_node_reset`), `replace_node` with `cassandra_replace_node_reset`.
- `start_nodes`- Starts the nodes that are down (`--limit`; none: every node), each once after reading why it went down (a crash that would come back, a disk full, down longer than `gc_grace_seconds`: refused), waits until it is UN; another node down is only a warning.
- `stop_nodes`- Drains and stops nodes (`--limit`; none: every node), refused when they would take more replicas of some data down than `LOCAL_QUORUM` can lose; `-e cassandra_reboot=true` reboots their hosts, Cassandra left down.
- `restart_nodes`- Drains and restarts nodes (`--limit`; none: every node), a batch at a time (`cassandra_parallel`), each batch UN before the next, refused when a batch would take more replicas down than `LOCAL_QUORUM` can lose.
- `stop_rack` / `start_rack`- Stops, then starts, every node of one rack at once, when the replication allows losing that rack.
- `remove_dead_node`- Last resort for a dead node that will not be replaced (`cassandra_target_nodes`: its address, host ID or inventory name): `removenode` (or `assassinate`).
- `add_datacenter` / `remove_datacenter`- Adds a datacenter (join without streaming, replication, rebuild), or removes one (replication, then its nodes leave).
- `upgrade`- Upgrades the cluster in phases (preflight, prepare, canary, rolling, sstables, cleanup) to the version in the inventory.
- `change_seeds`- Applies a new `cassandra_seeds` list to every node and reloads it without a restart.
- `import_cluster`- Reads a running cluster into an inventory for the roles, without changing anything on the nodes.

    ansible-playbook -i inventory community.cassandra.create_cluster

`import_cluster` takes any reachable nodes (`ansible-playbook -i node1,node2 community.cassandra.import_cluster`) and finds the others in the ring: a new cluster is always imported from one of its nodes given with `-i <node>,` (a re-import can use the inventory, with `-e cassandra_hosts=<cluster group>` or `CASSANDRA_CLUSTER` when it holds other clusters, else, with two `cassandra_cluster_name` values or more, each the hosts of one cluster group as the import writes them (no group holding two of them), it stops before it contacts any node and lists the clusters; one they name that is not in the inventory stops the import at once). It writes `<cluster group>.yml` (the hosts: one group per cluster, then per datacenter and rack), `group_vars/` and `host_vars/` to `import_dir` (default: the inventory the run reads when it is one directory, else `ansible.cfg`'s when it is one, else `inventories`; one inventory directory for every cluster), and `report.txt` to `reports/<cluster group>/` in the `ansible.cfg`'s directory, else next to `import_dir` (`import_report_dir`). Each setting's most common value goes to the cluster group's `group_vars`, and a node with another value gets it in its own `host_vars` (a dict whole), so emptying a node's `host_vars` aligns it on the cluster; the datacenter and rack groups hold only `cassandra_dc` and `cassandra_rack`. On a tie the collection's default wins when it is one of the values, else the first node of the hosts file, and the report says so. `cassandra.yaml` settings that have no variable are kept in `cassandra_extra_settings`. Passwords go to separate `secrets.yml` files, encrypted with `import_vault_password_file` or Ansible's vault password file (`vault_password_file` in `ansible.cfg`), else mode `0600` with a warning and the `ansible-vault` command to run. A re-import (`import_force=true`) writes the files at its own paths, removes the ones of an earlier import of the same cluster it no longer writes, and keeps the others (`group_vars/all/*.yml`, `ansible.cfg`, notes, the other clusters' files); run it with `--check --diff` first to see what it would change, without writing anything. The playbooks run with `-e cassandra_hosts=<cluster group>` or `CASSANDRA_CLUSTER=<cluster group or name>`. The report also lists, per node, the Cassandra and Java versions and the hand edits nothing can keep, which `cassandra_config` would revert. The account Cassandra runs as and the owner, group and mode of its config files are kept too (`cassandra_user`, `cassandra_group`, `cassandra_config_user`, `cassandra_config_group`, `cassandra_config_mode`, `cassandra_config_public_mode`, `cassandra_config_file_permissions`), and compared by the import's self-check like the files' content.

#### Modules

- `cassandra_assassinate`- Run the assassinate command against a node.
- `cassandra_autocompaction`- Enables or disables autocompaction.
- `cassandra_backup`- Enables or disables incremental backup.
- `cassandra_batchlogreplaythrottle`- Sets the batch log replay throttle.
- `cassandra_binary`- Enables or disables the binary protocol.
- `cassandra_cleanup`- Runs cleanup on a Cassandra node.
- `cassandra_concurrency`- Manage concurrency parameters on the Cassandra node.
- `cassandra_compact`- Manage compaction on the Cassandra node.
- `cassandra_compactionthreshold`- Sets the compaction threshold.
- `cassandra_compactionthroughput`- Sets the compaction throughput.
- `cassandra_cqlsh`- Run cql commands via the clqsh shell.
- `cassandra_decommission`- Deactivates a node by streaming its data to another node.
- `cassandra_drain`- Drains a Cassandra node.
- `cassandra_flush`- Flushes one or more tables from the memtable to SSTables on disk.
- `cassandra_fullquerylog`-  Manages the full query log feature.
- `cassandra_garbagecollect`- Removes deleted data from one or more tables. 
- `cassandra_gossip`- Enables or disables gossip.
- `cassandra_handoff`- Enables or disables the storing of future hints on the current node.
- `cassandra_interdcstreamthroughput`- Sets the inter-dc stream throughput.
- `cassandra_invalidatecache`- Invalidates the various caches on the Cassandra node.
- `cassandra_keyspace`- Manage keyspaces on your Cassandra cluster.
- `cassandra_maxhintwindow`- Set the specified max hint window in ms.
- `cassandra_move`- Moves a single-token node to a new token.
- `cassandra_netstats`- Returns the mode of the node and whether it is streaming.
- `cassandra_reload`-  Reloads various objects into the local node.
- `cassandra_removenode`- Removes a node by the given host id from the cluster.
- `cassandra_ring`- Returns the tokens of the ring, per datacenter.
- `cassandra_role`- Manage roles on your Cassandra Cluster.
- `cassandra_schema`- Validates the schema version as seen from the node.
- `cassandra_status`- Validates the status of the cluster as seen from the node.
- `cassandra_statusbinary`- Returns the status of the binary protocol.
- `cassandra_statusgossip`- Returns the status of gossip.
- `cassandra_stopdaemon`- Stops the Cassandra daemon.
- `cassandra_streamthroughput`- Sets the stream throughput.
- `cassandra_table`- Create or drop tables on a Cassandra Keyspace.
- `cassandra_thrift`- Enables or disables the Thrift server.
- `cassandra_timeout`- Manages the timeout on the Cassandra node. 
- `cassandra_traceprobability`- Sets the trace probability.
- `cassandra_truncatehints`- Truncate all hints on the local node, or truncate hints for the endpoint(s) specified.
- `cassandra_upgradesstables`- Upgrade SSTables which are not on the current Cassandra version.
- `cassandra_verify`- Checks the data checksum for one or more tables.

#### Lookups

- `cassandra_hosts`- The inventory group of the cluster the operation playbooks run on.
- `cassandra_nodes`- The hosts of the cluster, without those marked absent.
- `cassandra_inventory`- The clusters of an inventory, read without decrypting anything and without the nodes.
- `cassandra_extra_vars`- The names of the extra variables (`-e`) of the run.

#### Callback

- `ops`- Only the operator messages of the playbooks (`stdout_callback = community.cassandra.ops`, see Playbooks above).

#### Filters

The filters in `plugins/filter/` are internal: they are the implementation of the roles and playbooks, not a public API. They are not documented and may change or be removed in any release without notice.

## Module support for Consistency Level

The pure-python modules, currently cassandra_role, cassandra_keyspace & cassandra_table all have a consistency_level parameter, through which the consistency level can be changed. Not all consistency levels are supported by read and write. The table below summarizes this.

| **Consistency Level**   | **Read** | **Write** |
|-------------------------|----------|-----------|
| **ANY**                 | No       | Yes       |
| **ONE**                 | Yes      | Yes       |
| **TWO**                 | Yes      | Yes       |
| **THREE**               | Yes      | Yes       |
| **QUORUM**              | Yes      | Yes       |
| **ALL**                 | Yes      | Yes       |
| **LOCAL_ONE**           | Yes      | Yes       |
| **LOCAL_QUORUM**        | Yes      | Yes       |
| **EACH_QUORUM**         | No       | Yes       |
| **SERIAL**              | Yes      | No        |
| **LOCAL_SERIAL**        | Yes      | No        |

If the chosen consistency level is not supported, by either read or write, then the default *LOCAL_ONE* is used.

## Supported Cassandra Versions

* 5.0.X
* 4.1.X
* 4.0.X
* ~~3.11.X~~ Dropped in 3.0.0.
* ~~2.2.X~~ Dropped on 21.10.2021.

## GitHub workflow

* Maintainers would be members of this GitHub Repo.
* Branch protections could be used to enforce 1 (or 2) reviews from relevant maintainers [CODEOWNERS](.github/CODEOWNERS)

## Contributing

Any contribution is welcome and we only ask contributors to:
* Provide *at least* integration tests for any contribution.
* Create an issues for any significant contribution that would change a large portion of the code base.
* Add a changelog fragment in `changelogs/fragments/` for any user-visible change (see the [format](https://github.com/ansible-community/antsibull-changelog/blob/main/docs/changelogs.md#changelog-fragment-categories)). A new module needs no fragment, but a `version_added` in its documentation.

## Running the tests locally

Clone the collection git project. The ansible-test tool requires a specific directory setup to function correctly so please follow carefully.

```
mkdir -p ~/git/ansible_collections/community
git clone https://github.com/ansible-collections/community.cassandra.git ~/git/ansible_collections/community/cassandra
cd ~/git/ansible_collections/community/cassandra
```

Install ansible-core (2.16 or later, as in CI) in a virtual environment

```
python3 -m venv ~/venv-cassandra
. ~/venv-cassandra/bin/activate
pip install ansible-core
```

Sanity and unit tests (CI runs them on ansible-core 2.16, 2.19, 2.20 and 2.21, Python 3.10 to 3.14)

```
ansible-test sanity --venv --python 3.12
ansible-test units --venv --python 3.12 --requirements
```

Integration tests of the modules (ansible-test's `default` container; CI runs them on Cassandra 4.0, 4.1 and 5.0)

```
ansible-galaxy collection install ansible.posix -p ~/git
ansible-test integration --docker default -v --python 3.10
ansible-test integration --docker default -v --python 3.10 cassandra_role
```

The Cassandra version is `cassandra_version` in `tests/integration/targets/setup_cassandra/defaults/main.yml` (package
series, e.g. `41x`) and `tests/integration/targets/setup_cassandra_cluster_manager/defaults/main.yml` (release, e.g.
`4.1.7`).

Tests of the roles, with molecule and Docker (as `.github/workflows/test-roles.yml`)

```
pip install molecule molecule-docker pytest-testinfra
ansible-galaxy collection build && ansible-galaxy collection install community-cassandra-*.tar.gz 'community.docker:>=3.0.2'
cd roles/cassandra_install && molecule test
```

## Building the collection

```
tools/build.sh [output dir]
```

builds the tar.gz from the commit checked out (`git archive HEAD`: local changes are left out, and said), with that
commit written into the copy built. The import reports and the apply_config plan name the collection's version and
that commit ("made by:"); a plain `ansible-galaxy collection build` works too, its reports then name the version only.
Run from a git clone, they name its HEAD (with a `+` when tracked files differ from it).

## License

GNU General Public License v3.0 or later

See LICENCING to see the full text.

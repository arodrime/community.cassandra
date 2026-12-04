cassandra_install
=================

Installs Apache Cassandra from the repository set up by `cassandra_repository`
(or from package files, `cassandra_install_method: packages`), with the Java
version the series is built for, and the DataStax Bulk Loader (dsbulk) next
to the Cassandra tools.

On Debian/Ubuntu, the package would start Cassandra with its stock config as
soon as it is installed; a temporary `policy-rc.d` prevents that, so the node
only starts once it is configured.

Requirements
------------

Root on the hosts: the role does not ask for it itself, apply it in a play
with `become: true` (the collection's playbooks do).

Role Variables
--------------

* `cassandra_offline`: `true` on air-gapped hosts: nothing is downloaded, Java
  and the Cassandra packages are checked instead of installed, and the role
  stops with the list of what is missing (see the guide's air-gapped section).
  The Python cqlsh may need, jemalloc and dsbulk only give a warning (dsbulk
  is still installed from a copy on the node, `cassandra_dsbulk_url`
  `file://...`). Default `false`.
* `cassandra_version`: Cassandra series, same values as `cassandra_repository`
  (`40x`, `41x`, `50x`). Default `50x`.
* `cassandra_install_method` (default `repository`): `system` installs from
  the repositories the node has already (a Satellite, a site mirror), none
  added or removed; `packages` downloads the
  package files from `cassandra_install_url`, a plain directory of files (no
  repository metadata, e.g. a generic folder of a repository manager), and
  installs them without their Java dependency (`rpm -U --nodeps` with
  procps-ng, shadow-utils and python3 (except on EL 8) on the RedHat family;
  `apt-get install` of the files on Debian/Ubuntu, Java being a package or
  the local package of
  a tarball). Only what is not installed in `cassandra_package_version`,
  which is then required, is downloaded; the files are removed after.
  `cassandra_install_package_file` names the files (Apache's names by
  default: `{name}-{version}-1.noarch.rpm`, `{name}_{version}_all.deb`), and
  `cassandra_install_checksums` can give their checksums by file name
  (`{"cassandra-5.0.7-1.noarch.rpm": "sha256:..."}`). The files to install are
  checked there before the node's Cassandra packages change (`--check` too): one the
  source does not give stops the node, with the file, the answer and the way
  out (`apply_config` refuses it before any change, `drift` reports it). Same
  variable as in `cassandra_repository`; `tarball` is not supported yet.
* `cassandra_install_url`, `cassandra_install_username`,
  `cassandra_install_password`: the repository or the directory of the files,
  and its credentials (Apache's repositories by default, no credentials).
* `cassandra_package_version`: exact Cassandra version (e.g. `5.0.4`), so
  every node, including the ones added later, runs the same one. Empty
  (default) installs the repository's latest. An installed node is never moved
  to another version by the role (that is an upgrade); on Debian and Ubuntu the
  pinned packages are held (`apt-mark hold`), unless `cassandra_package_hold`
  is `false` (a hold already there is never removed).
* `cassandra_user_uid`, `cassandra_group_gid` (default `""`): the ids of the
  user and the group Cassandra runs as (`cassandra_user`, `cassandra_group`,
  `cassandra` by default), e.g. the same on every node of a site. Set, and
  that user or group absent on a node without the Cassandra package yet:
  created with that id before Java and the packages, as the package creates
  its own (a system user, home `/var/lib/cassandra` not created, group
  `cassandra_group`; Debian: shell `/usr/sbin/nologin`, as
  `adduser --system`), so the package keeps it. Present with another id: the
  role stops before Java and the packages on a node without the package yet,
  an id is never changed (files are owned by it): `create_cluster`,
  `add_node`, `add_datacenter`, `replace_node` and `topology` refuse it on
  the nodes they install, the other playbooks say it in a WARNING and go on.
  An id another user or group has, or one that is not a whole number from 0
  to 2147483647: refused too. Empty: the one there, else the one the package
  creates. The users and groups are read with `getent`: one from a directory
  (LDAP, sssd) counts as there. With or without them, a user or a group the
  roles use (`cassandra_user`, `cassandra_group`, `cassandra_config_group`, the
  AxonOps agent's and Medusa's) that is absent and that nothing in the run
  creates (the package creates the user and the group `cassandra` only, on
  install only) is refused wherever the run writes files as it (a file's
  owner or group that does not exist fails its write, `--check` too): this
  role stops on Cassandra's own, and the preflight of the playbooks that
  write the config (`create_cluster`, `add_node`, `apply_config`, `upgrade`,
  ...) refuses it before any change, naming the nodes and the way out; the
  AxonOps agent's and Medusa's where their roles run. The playbooks that
  write nothing as them (`rolling_restart`, `stop_rack`, ...) say Cassandra's
  own in a WARNING.
* `cassandra_packages` (default `cassandra`): package or list of packages;
  `cassandra-tools` is added unless `cassandra_install_tools` is `false`.
* `cassandra_install_jemalloc` (default `true`): install jemalloc when
  available, which `bin/cassandra` preloads.
  `import_cluster` sets `cassandra_install_tools`, `cassandra_install_jemalloc`
  and `cassandra_package_hold` to `false` for the nodes without them.
* `cassandra_java_tarball` (default: the `cassandra_java_tarballs` entry of
  `cassandra_java_version`, else `""`): Java from a tarball (a JDK or JRE
  `.tar.gz`) instead of a package: a URL downloaded by the
  nodes (`cassandra_java_tarball_checksum` recommended, credentials in
  `cassandra_java_tarball_username`/`_password`), or a file on the controller.
  It is unpacked into `cassandra_java_tarball_dir/<tarball name>` (default
  `/opt/cassandra-java`) and made the system `java`, which the cassandra script
  and nodetool run. The Cassandra packages are then installed without a Java
  package: on Debian/Ubuntu a local `cassandra-java-tarball` package provides
  the Java they depend on; on the RedHat family they are installed with
  `rpm --nodeps` (plus procps-ng, shadow-utils and python3, except on EL 8,
  whose python3 is 3.6: cqlsh gets its own Python there). Where no Python
  the dnf module runs with is there (EL 8 with ansible-core 2.17 or later),
  the run stops before the node's Cassandra packages change, with the way out
  (install them with dnf on the node); `apply_config` refuses it before any
  change, `drift` reports it.
  `cassandra_java_version` must still name its major version (the `release`
  file of the unpacked Java, or of `cassandra_java_home`, is checked against
  it); `update_java` moves the nodes to a new tarball.
* `cassandra_java_tarballs` (default `{}`): Java tarballs on offer, by major
  version, e.g. `{"17": {url: ..., checksum: "sha256:..."}}` (`url` a URL or a
  file on the controller; `checksum`, `username`, `password` optional), set once
  for every cluster. A cluster then
  only sets `cassandra_java_version`; `cassandra_java_tarball` (and its
  checksum and credentials) default to that entry, unless
  `cassandra_install_java` is false. A version without one is refused, unless
  `cassandra_java_home` is set. Each tarball needs a file name of its own (its
  directory is named after it). A node on a Java package moves to the tarball
  on its next run: `cassandra_java_tarballs: {}` keeps a cluster on packages.
* `cassandra_java_allow_unsupported` (default `false`): install a
  `cassandra_java_version` the series does not support (e.g. 21 with 5.0),
  or a `cassandra_version` the role does not know yet (a series newer than
  5.0), which are refused otherwise.
* `cassandra_java_home` (default `""`): Java already unpacked in this
  directory by other means, not a package: made the system `java`, and the
  Cassandra packages installed without a Java package, as with a tarball.
  `import_cluster` sets it for nodes whose running Java is not a package.
* `cassandra_java_link` (default `""`): a symlink kept pointing at the Java
  home in use (the tarball's directory, or `cassandra_java_home`), e.g. the
  `/apps/java/jdk` a `JAVA_HOME` names; a path there that is not a symlink is
  refused. `import_cluster` sets it when `/usr/bin/java` goes through it.
* `cassandra_install_java` (default `true`): `false` when Java is installed
  by other means (an internal package, the system image); the Cassandra
  package still needs a Java package that satisfies its dependency.
* `cassandra_java_set_default` (default `true`): make `cassandra_java_version`
  the default `java` when several JDKs are installed, or the tarball /
  `cassandra_java_home` Java the system `java`. `false` leaves a `/usr/bin/java`
  there as it is (Cassandra then needs `JAVA_HOME`, e.g. in
  `cassandra_service_environment`); a missing one, or one leading nowhere, is
  still made (nodetool and the scripts need a java); `import_cluster` sets it
  for the nodes whose `/usr/bin/java` is not the running Java.
* `cassandra_java_version`: Java installed before Cassandra. Defaults to the
  series' version from `cassandra_java_versions` (11 for 4.x, 17 for 5.0).
  Debian 12 and later have no Java 11 package (Ubuntu 22.04 and 24.04 do):
  for 4.x there, use a Java tarball, or add a repository that has one (e.g.
  Adoptium) and set `cassandra_java_package` (e.g. `temurin-11-jdk`). The role
  checks the package is available before installing anything.
* `cassandra_java_package`: package name, derived from the OS and
  `cassandra_java_version`.
* `cassandra_cqlsh_python`: Python used by cqlsh. Empty (default): `python3`,
  unless it is outside the range the series' cqlsh supports
  (`cassandra_cqlsh_python_supported`: 3.6-3.11 for 4.x, 3.8-3.13 for 5.0);
  then `python3.11` is installed next to it and cqlsh is pointed at it
  (`/usr/local/bin/cqlsh` wrapper, `CQLSH_PYTHON` in `/etc/profile.d`).
  The system `python3` is never changed, and stays the one the modules run
  with: where ansible-core's interpreter discovery would pick `python3.11`
  on the next runs (2.17 and later on RHEL 9, up to 2.19 on Ubuntu 26.04),
  without the system python3's packages, this role and `cassandra_repository`
  set `ansible_python_interpreter` to `/usr/bin/python3` for the rest of the
  ansible-playbook run, unless an interpreter is set already
  (`ansible_python_interpreter`, even `auto`, or `interpreter_python` /
  `ANSIBLE_PYTHON_INTERPRETER`) or `/usr/bin/python3` is older than 3.9. When no longer needed, these files
  are removed, only if the role wrote them. On the RedHat family the role stops
  when no repository offers `python3.11` (EL 10 with 4.x): set this then.
* `cassandra_cqlsh_python_manage`: `false` leaves cqlsh's Python as it is on
  this node (nothing above is added or removed; `import_cluster` writes it
  with `-e import_keep_hand_edits=cqlsh`). Default `true`.
* `cassandra_cqlsh_source`: `package` (default), the Cassandra package's
  cqlsh, its Python set up as above; `external`, another cqlsh (e.g. a
  virtualenv) named by `cassandra_cqlsh_command`, which must then be set:
  nothing is written for the package's cqlsh.
* `cassandra_cqlsh_python_repo_uri`: where python3.11 comes from on Ubuntu
  releases that don't ship it (default: the deadsnakes PPA, signed by the key
  shipped in `files/deadsnakes.asc`; empty to rely on the configured
  repositories).
* `cassandra_dsbulk_install`: install the DataStax Bulk Loader
  ([dsbulk](https://github.com/datastax/dsbulk)) too. Default `true`
  (`import_cluster` sets `false` for the nodes without one installed this
  way, and keeps the version of the others). It is
  installed like the tools of the `cassandra-tools` package: unpacked in
  `/usr/share/dsbulk-<version>` (owned by root, read-only for others), with a
  `/usr/share/dsbulk` link to it and `/usr/bin/dsbulk`. It runs with
  `$JAVA_HOME` or the `java` on the `PATH` (the Java installed above, unless
  another one is the default), and writes its logs in `./logs`. The two
  links are taken over; a file or directory in their place (a dsbulk
  installed by other means) stops the role. `false` skips it all (a dsbulk
  already installed is left alone).
* `cassandra_dsbulk_version`: dsbulk release, quoted. Default `"1.11.2"`.
  A version already in `/usr/share` is used as is, not downloaded again; on
  a version change the links move to the new one, then the versions this
  role installed before are removed, as a package upgrade would (a dsbulk
  unpacked in `/usr/share` by other means is left alone; one in the way of
  the version to install, without `bin/dsbulk`, stops the role). Changes
  made in its `conf/` go with it: keep settings in a file of your own,
  passed with `-f`.
* `cassandra_dsbulk_url`: where the tarball comes from. Default: the release
  on GitHub. Or a local mirror
  (e.g. `https://mirror.example.com/dsbulk/dsbulk-1.11.2.tar.gz`; with
  `cassandra_install_username`/`_password` when it has the scheme, host and
  port of `cassandra_install_url`), or a copy of the file on the node
  (`file:///path/to/dsbulk-1.11.2.tar.gz`), which `cassandra_offline` also
  installs.
* `cassandra_dsbulk_checksum`: checksum of the tarball, as `sha256:<hex>`
  (any form `get_url` takes). The default matches the default version only:
  set it whenever you change the version, or the download is refused. `""`
  skips the check.

dsbulk is downloaded from GitHub unless `cassandra_dsbulk_url` points
elsewhere (even `--check` reaches the URL when a download is due): on nodes
without access to it, set that URL or `cassandra_dsbulk_install: false`.

jemalloc is installed when available (Debian/Ubuntu, and RHEL-family with EPEL
or Amazon Linux).

Example Playbook
----------------

    - hosts: cassandra
      become: true
      roles:
        - community.cassandra.cassandra_repository
        - community.cassandra.cassandra_install

License
-------

BSD

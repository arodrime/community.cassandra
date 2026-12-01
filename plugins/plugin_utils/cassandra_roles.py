# Copyright: Contributors to the community.cassandra collection
# GNU General Public License v3.0+ (see COPYING or https://www.gnu.org/licenses/gpl-3.0.txt)
"""The collection's roles as the filters read them: their defaults and vars files."""

from __future__ import absolute_import, division, print_function
__metaclass__ = type

import copy
import functools
import os

import yaml

ROLES = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "roles")


@functools.lru_cache(maxsize=None)
def _loaded(role, kind):
    with open(os.path.join(ROLES, role, kind, "main.yml"), encoding="utf-8") as f:
        return yaml.safe_load(f)


SOURCES = (".yml", ".yaml", ".j2")


def source_file(name, exts=SOURCES):
    """Whether the file name is one of the collection's own (a *.yml task or variables file, a *.j2 template: exts),
    not an editor's lock, swap or backup file (.#main.yml, a link to nothing; .main.yml.swp; main.yml~)."""
    return name.endswith(exts) and not name.startswith(".")


def role_files(top, exts=SOURCES):
    """The paths of the collection's own files under the directory top (source_file), its subdirectories too,
    sorted: what the filters read of the roles, never an editor's file."""
    out = []
    for base, dirs, names in os.walk(top):
        dirs.sort()
        out += [os.path.join(base, name) for name in sorted(names) if source_file(name, exts)]
    return out


def role_file(role, kind="defaults"):
    """A role's defaults/main.yml (kind: defaults) or vars/main.yml (vars) as YAML reads it, a copy of its own
    (the caller may change it): each file is read once. role_file("cassandra_config")["cassandra_heap_size"] -> ''."""
    return copy.deepcopy(_loaded(role, kind))


def roles_with_defaults():
    """The roles that have a defaults/main.yml, sorted."""
    return [r for r in sorted(os.listdir(ROLES)) if os.path.exists(os.path.join(ROLES, r, "defaults", "main.yml"))]

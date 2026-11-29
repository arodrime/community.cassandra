# Copyright: Contributors to the community.cassandra collection
# GNU General Public License v3.0+ (see COPYING or https://www.gnu.org/licenses/gpl-3.0.txt)
"""The run's inventory read again, where a play has no hostvars yet (the cassandra_hosts and cassandra_nodes
lookups, in a play's hosts:): InventoryHostvars, and inventory_manager, which reads it as the run does."""

from __future__ import absolute_import, division, print_function
__metaclass__ = type

from ansible import context
from ansible.inventory.manager import InventoryManager
from ansible.vars.hostvars import HostVars
from ansible.vars.manager import VariableManager


def inventory_manager(loader, sources):
    """An InventoryManager over sources, its cache as the run's (--flush-cache: an inventory plugin's cache not
    used)."""
    return InventoryManager(loader=loader, sources=list(sources), cache=not context.CLIARGS.get("flush_cache"))


# the inventory read again for InventoryHostvars, once per run: {sources: Ansible's hostvars over it}
_READ_AGAIN = {}


class InventoryHostvars(object):
    """The hosts' variables as the run's hostvars give them (its inventory files, its group_vars and host_vars
    through the vars plugins, the -e ones; a template rendered with the host's own variables), where a play's
    hosts: has none yet: before the run's first play ran (a --limit skips the operation playbooks' localhost one).
    The inventory is read again once in the run (a dynamic one runs again), when a host is first asked."""

    def __init__(self, loader):
        self._loader = loader

    def _read(self):
        sources = tuple(context.CLIARGS.get("inventory") or ())
        if sources not in _READ_AGAIN:
            inventory = inventory_manager(self._loader, sources)
            manager = VariableManager(loader=self._loader, inventory=inventory)
            _READ_AGAIN[sources] = HostVars(inventory=inventory, variable_manager=manager, loader=self._loader)
        return _READ_AGAIN[sources]

    def __contains__(self, host):
        return host is not None and host in self._read()

    def __getitem__(self, host):
        return self._read()[host]

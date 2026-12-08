# Copyright: Contributors to the community.cassandra collection
# GNU General Public License v3.0+ (see COPYING or https://www.gnu.org/licenses/gpl-3.0.txt)
"""Can this set of nodes go down: the one check the node operations that take nodes down (stop_nodes,
restart_nodes) run on each batch at plan time, before anything changes; start_nodes takes none down.

cassandra_can_go_down: keyspaces (cassandra_keyspaces), the ring (cassandra_status's cluster_status, or a list of
nodes), the batch to take down, the nodes already down, force, the seeds -> the verdict.

The set judged is the batch plus the nodes already down (force: the batch only). For each keyspace, in each DC
where it has replicas, the most replicas of one range that set can hold is compared with what LOCAL_QUORUM can
lose: tol(RF) = min(RF, nodes of the DC) - (RF // 2 + 1) (RF 1: 0, 2: 0, 3: 1, 4: 1, 5: 2; RF 3 in a DC of 2
nodes: 0; below 0, LOCAL_QUORUM fails already: a warning). Placement is not read range by range;
the bound is the worst case NetworkTopologyStrategy allows:

  keyspace                                 most replicas of one range down
  NetworkTopologyStrategy, the DC has      min(RF, racks of the DC the set
    at least RF racks                        touches): a rack holds at most
                                             one replica of a range
  NetworkTopologyStrategy, fewer racks     min(RF, nodes of the DC in the set)
    than RF
  SimpleStrategy (racks and DCs ignored)   min(RF, nodes in the set)
  LocalStrategy, EverywhereStrategy...     not judged

  most down, against tol(RF)               outcome
  <= tol                                   fine
  1, tol 0 (RF 1 or RF 2)                  a warning (a single replica down is the least any node
                                             operation takes; RF 1: that data unavailable,
                                             RF 2: LOCAL_QUORUM fails for it)
  > tol, system_traces or system_          a warning (stock SimpleStrategy keyspaces: refusing them
    distributed in SimpleStrategy            would refuse every operation on an untouched cluster)
  > tol, any other                         REFUSED (force: the nodes already down not counted)

Never overridden by force (hard): a node of the batch not in the ring (the inventory and the ring disagree).
Seeds, counted cluster-wide: every seed down while nodes stay up is a warning (a node starting then finds its
peers from its saved ring and the other nodes, not from a seed); every node down, a warning to start the seeds
first. Addresses in any spelling (IPv6 compressed or not).
"""
from __future__ import absolute_import, division, print_function
__metaclass__ = type

from ansible.errors import AnsibleFilterError
from ansible_collections.community.cassandra.plugins.module_utils.nodetool_status import compressed_address as _ip

# SimpleStrategy keyspaces of a stock cluster whose loss is only a warning (traces, repair history)
SOFT_SIMPLE = ("system_traces", "system_distributed")


def tolerated(rf, nodes=None):
    """The replicas of a range LOCAL_QUORUM can lose: min(RF, nodes) - (RF // 2 + 1) (nodes: of the DC, None: as
    many as RF); below 0: it fails already. e.g. 3 -> 1, 5 -> 2, 2 -> 0, (3, nodes=1) -> -1."""
    rf = int(rf)
    present = rf if nodes is None else min(rf, int(nodes))
    return present - (rf // 2 + 1)


def _ring_nodes(ring):
    """cassandra_status's cluster_status ({dc: {up, down, nodes: [{address, rack, status...}]}}) or a list of
    {address, dc, rack, status} -> the list, each with its dc."""
    if isinstance(ring, dict):
        nodes = []
        for dc in sorted(ring):
            entry = ring[dc]
            if not isinstance(entry, dict) or "nodes" not in entry:  # ("up"/"down" totals of older reads)
                continue
            for n in entry.get("nodes") or []:
                nodes.append(dict(n, dc=dc))
        return nodes
    if isinstance(ring, (list, tuple)):
        return [dict(n) for n in ring]
    raise AnsibleFilterError("cassandra_can_go_down: the ring is a cluster_status dict or a list of nodes")


def _names(addresses, names):
    """The addresses as said: the inventory name when known, else the address."""
    return ", ".join(sorted(str(names.get(a, a)) for a in addresses))


def _nts_worst(rf, dc_nodes, gone):
    """The most replicas of one range of a NetworkTopologyStrategy keyspace with rf replicas in a DC of dc_nodes
    ({address: rack}) the addresses gone can hold."""
    racks = set(dc_nodes.values())
    if len(racks) >= rf:
        return min(rf, len(set(dc_nodes[a] for a in gone)))
    return min(rf, len(gone))


def _verdict(name, rf, worst, simple, where, who, nodes=None):
    """('problem'|'warning'|'', text) for one keyspace in one DC (where: "dc1", or "the cluster"; nodes: its
    node count)."""
    tol = tolerated(rf, nodes)
    if tol < 0:
        return "warning", "%s: RF %d in %s of %d node(s): LOCAL_QUORUM fails already" % (name, rf, where, nodes)
    if worst <= tol:
        return "", ""
    if worst == 1 and tol == 0:
        if rf == 1:
            return "warning", "%s has 1 replica in %s: its data on %s is unavailable while down" % (name, where, who)
        if rf == 2:
            return "warning", "%s has 2 replicas in %s: LOCAL_QUORUM fails for the data of %s" % (name, where, who)
        return "warning", "%s: RF %d in %s of %d node(s): LOCAL_QUORUM fails for the data of %s" % (
            name, rf, where, nodes, who)
    keep = min(rf, nodes) if nodes else rf  # (the replicas a range has here)
    text = "%s: RF %d in %s, up to %d replicas of a range down (%s); LOCAL_QUORUM needs %d of %d up" % (
        name, rf, where, worst, who, rf // 2 + 1, keep)
    if simple and name in SOFT_SIMPLE:
        return "warning", text
    return "problem", text


def cassandra_can_go_down(keyspaces, ring, batch, down=None, force=False, seeds=None, names=None):
    """Can batch go down now? keyspaces: cassandra_keyspaces' {name: {class, rf}}; ring: cassandra_status's
    cluster_status or [{address, dc, rack, status}]; batch: the addresses this step takes down; down: the
    addresses already down (default: the ring's status D outside the batch); force: those not counted; seeds: the
    seeds' addresses (None: not checked); names: {address: inventory name} for the texts.
    -> {"ok": bool, "problems": [...] (refused, force may change them), "hard": [...] (never forced),
        "warnings": [...], "forced": [...] (the nodes down not counted), "rows": [{keyspace, dc, rf, down,
        tolerated, outcome, text}]}.
    e.g. ks RF 3 in dc1 of 3 racks, batch a node of rack r1, a node of rack r2 already down -> problems
    ["ks: RF 3 in dc1, up to 2 replicas of a range down (n1, n4); LOCAL_QUORUM needs 2 of 3 up"]."""
    nodes = _ring_nodes(ring)
    names = dict((_ip(str(a)), h) for a, h in (names or {}).items())
    by_address = dict((_ip(str(n.get("address"))), n) for n in nodes)
    batch = [_ip(str(a)) for a in batch or []]
    if down is None:
        down = [a for a, n in by_address.items() if str(n.get("status", "U")).upper().startswith("D")]
    down = [_ip(str(a)) for a in down if _ip(str(a)) not in batch]
    hard = ["%s is not in the ring read: the inventory and the ring disagree" % names.get(a, a)
            for a in batch if a not in by_address]
    counted = [a for a in batch if a in by_address] + ([] if force else [a for a in down if a in by_address])
    forced = (["%s is down, not counted (cassandra_force)" % names.get(a, a) for a in sorted(down)]
              if force else [])
    problems, warnings, rows = [], [], []
    dcs = {}
    for a, n in by_address.items():
        dcs.setdefault(str(n.get("dc", "")), {})[a] = str(n.get("rack", ""))
    for name in sorted(keyspaces or {}):
        ks = keyspaces[name] or {}
        rf_by_dc = ks.get("rf") or {}
        simple = "*" in rf_by_dc
        targets = [("the cluster", int(rf_by_dc["*"]), None)] if simple else [
            (dc, int(rf), dcs.get(dc)) for dc, rf in sorted(rf_by_dc.items())]
        for where, rf, dc_nodes in targets:
            if rf <= 0 or (not simple and not dc_nodes):
                continue
            gone = counted if simple else [a for a in counted if a in dc_nodes]
            if not gone:
                continue
            worst = min(rf, len(gone)) if simple else _nts_worst(rf, dc_nodes, gone)
            size = len(by_address) if simple else len(dc_nodes)
            outcome, text = _verdict(name, rf, worst, simple, where, _names(gone, names), size)
            rows.append({"keyspace": name, "dc": where, "rf": rf, "down": worst, "tolerated": tolerated(rf, size),
                         "outcome": outcome or "ok", "text": text})
            (problems if outcome == "problem" else warnings if outcome == "warning" else []).append(text)
    if seeds is not None:
        gone_all = set(batch) | set(down)  # (force never hides a seed down)
        seeds = [_ip(str(a)) for a in seeds or [] if _ip(str(a)) in by_address]
        if seeds and all(a in gone_all for a in seeds):
            if all(a in gone_all for a in by_address):
                warnings.append("every node would be down: start the seeds first (%s)" % _names(seeds, names))
            else:
                warnings.append("every seed would be down (%s): a node starting meanwhile finds its peers from its"
                                " saved ring, not from a seed" % _names(seeds, names))
    return {"ok": not problems and not hard, "problems": problems, "hard": hard, "warnings": warnings,
            "forced": forced, "rows": rows}


class FilterModule(object):
    def filters(self):
        return {"cassandra_can_go_down": cassandra_can_go_down}

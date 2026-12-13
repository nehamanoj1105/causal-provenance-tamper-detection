"""
Modular rule engine for provenance graph validation.

Each rule independently checks one graph invariant and returns a RuleResult.
The RuleEngine simply executes all registered rules and aggregates results.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field

from src.graph_construction.schema import ProvenanceGraph


# ---------------------------------------------------------------------
# Results
# ---------------------------------------------------------------------

@dataclass
class RuleViolation:
    rule: str
    severity: str
    message: str
    edge_id: str | None = None
    node_id: str | None = None


@dataclass
class RuleResult:
    rule: str
    violations: list[RuleViolation] = field(default_factory=list)

    @property
    def passed(self) -> bool:
        return len(self.violations) == 0


# ---------------------------------------------------------------------
# Base Rule
# ---------------------------------------------------------------------

class Rule(ABC):

    name = "UnnamedRule"

    @abstractmethod
    def check(
        self,
        graph: ProvenanceGraph,
    ) -> RuleResult:
        pass


# ---------------------------------------------------------------------
# Structural Rules
# ---------------------------------------------------------------------

class DuplicateEdgeRule(Rule):

    name = "DuplicateEdgeRule"

    def check(self, graph: ProvenanceGraph) -> RuleResult:

        result = RuleResult(rule=self.name)

        seen = set()

        for edge in graph.edges:

            if edge.edge_id in seen:
                result.violations.append(
                    RuleViolation(
                        rule=self.name,
                        severity="HIGH",
                        message=f"Duplicate edge id '{edge.edge_id}'",
                        edge_id=edge.edge_id,
                    )
                )

            seen.add(edge.edge_id)

        return result
        
class DuplicateEventRule(Rule):

    name = "DuplicateEventRule"

    def check(
        self,
        graph: ProvenanceGraph,
    ) -> RuleResult:

        result = RuleResult(rule=self.name)

        seen = {}

        for edge in graph.edges:

            signature = (
                edge.source_id,
                edge.target_id,
                edge.edge_type,
                edge.timestamp,
            )

            if signature in seen:

                result.violations.append(
                    RuleViolation(
                        rule=self.name,
                        severity="MEDIUM",
                        message=(
                            "Duplicate provenance event "
                            f"(matches edge {seen[signature]})"
                        ),
                        edge_id=edge.edge_id,
                    )
                )

            else:
                seen[signature] = edge.edge_id

        return result

class SpawnConsistencyRule(Rule):

    name = "SpawnConsistencyRule"

    def check(
        self,
        graph: ProvenanceGraph,
    ) -> RuleResult:

        result = RuleResult(rule=self.name)

        seen = set()

        for edge in graph.edges:

            edge_type = (
                edge.edge_type.value
                if hasattr(edge.edge_type, "value")
                else str(edge.edge_type)
            ).lower()

            if edge_type != "spawn":
                continue

            # Parent must exist
            if edge.source_id not in graph.nodes:
                result.violations.append(
                    RuleViolation(
                        rule=self.name,
                        severity="HIGH",
                        message="Spawn source node missing",
                        edge_id=edge.edge_id,
                        node_id=edge.source_id,
                    )
                )
                continue

            # Child must exist
            if edge.target_id not in graph.nodes:
                result.violations.append(
                    RuleViolation(
                        rule=self.name,
                        severity="HIGH",
                        message="Spawn target node missing",
                        edge_id=edge.edge_id,
                        node_id=edge.target_id,
                    )
                )
                continue

            parent = graph.nodes[edge.source_id]
            child = graph.nodes[edge.target_id]

            parent_type = (
                parent.node_type.value
                if hasattr(parent.node_type, "value")
                else str(parent.node_type)
            ).lower()

            child_type = (
                child.node_type.value
                if hasattr(child.node_type, "value")
                else str(child.node_type)
            ).lower()

            # Parent must be a process
            if parent_type != "process":
                result.violations.append(
                    RuleViolation(
                        rule=self.name,
                        severity="HIGH",
                        message="Spawn source is not a process",
                        edge_id=edge.edge_id,
                        node_id=edge.source_id,
                    )
                )

            # Child must be a process
            if child_type != "process":
                result.violations.append(
                    RuleViolation(
                        rule=self.name,
                        severity="HIGH",
                        message="Spawn target is not a process",
                        edge_id=edge.edge_id,
                        node_id=edge.target_id,
                    )
                )

            # Process cannot spawn itself
            if edge.source_id == edge.target_id:
                result.violations.append(
                    RuleViolation(
                        rule=self.name,
                        severity="HIGH",
                        message="Process spawned itself",
                        edge_id=edge.edge_id,
                        node_id=edge.source_id,
                    )
                )

            # Duplicate parent-child relationship
            signature = (
                edge.source_id,
                edge.target_id,
            )

            if signature in seen:
                result.violations.append(
                    RuleViolation(
                        rule=self.name,
                        severity="LOW",
                        message="Duplicate spawn relationship",
                        edge_id=edge.edge_id,
                    )
                )
            else:
                seen.add(signature)

        return result
        
        
class ExecutionConsistencyRule(Rule):

    name = "ExecutionConsistencyRule"
    # A2 (unique events): disable for captures with coarse timestamps
    check_duplicates = True

    def check(
        self,
        graph: ProvenanceGraph,
    ) -> RuleResult:

        result = RuleResult(rule=self.name)

        seen = set()

        for edge in graph.edges:

            edge_type = (
                edge.edge_type.value
                if hasattr(edge.edge_type, "value")
                else str(edge.edge_type)
            ).lower()

            if edge_type != "execute":
                continue

            if edge.source_id not in graph.nodes or edge.target_id not in graph.nodes:
                continue

            src = graph.nodes[edge.source_id]
            tgt = graph.nodes[edge.target_id]

            src_type = (
                src.node_type.value
                if hasattr(src.node_type, "value")
                else str(src.node_type)
            ).lower()

            tgt_type = (
                tgt.node_type.value
                if hasattr(tgt.node_type, "value")
                else str(tgt.node_type)
            ).lower()

            if src_type != "process":
                result.violations.append(
                    RuleViolation(
                        rule=self.name,
                        severity="HIGH",
                        message="EXECUTE source must be a process",
                        edge_id=edge.edge_id,
                        node_id=edge.source_id,
                    )
                )

            if tgt_type != "file":
                result.violations.append(
                    RuleViolation(
                        rule=self.name,
                        severity="HIGH",
                        message="EXECUTE target must be a file",
                        edge_id=edge.edge_id,
                        node_id=edge.target_id,
                    )
                )

            if edge.source_id == edge.target_id:
                result.violations.append(
                    RuleViolation(
                        rule=self.name,
                        severity="HIGH",
                        message="Process executed itself",
                        edge_id=edge.edge_id,
                    )
                )

            sig = (
                edge.source_id,
                edge.target_id,
                edge.timestamp,
            )

            if self.check_duplicates and sig in seen:
                result.violations.append(
                    RuleViolation(
                        rule=self.name,
                        severity="LOW",
                        message="Duplicate EXECUTE event",
                        edge_id=edge.edge_id,
                    )
                )
            else:
                seen.add(sig)

        return result


class ReadWriteConsistencyRule(Rule):

    name = "ReadWriteConsistencyRule"
    # A2 (unique events): disable for captures with coarse timestamps
    check_duplicates = True

    def check(
        self,
        graph: ProvenanceGraph,
    ) -> RuleResult:

        result = RuleResult(rule=self.name)

        seen = set()

        for edge in graph.edges:

            edge_type = (
                edge.edge_type.value
                if hasattr(edge.edge_type, "value")
                else str(edge.edge_type)
            ).lower()

            if edge_type not in {"read", "write"}:
                continue

            if edge.source_id not in graph.nodes or edge.target_id not in graph.nodes:
                continue

            src = graph.nodes[edge.source_id]
            tgt = graph.nodes[edge.target_id]

            src_type = (
                src.node_type.value
                if hasattr(src.node_type, "value")
                else str(src.node_type)
            ).lower()

            tgt_type = (
                tgt.node_type.value
                if hasattr(tgt.node_type, "value")
                else str(tgt.node_type)
            ).lower()

            if src_type != "process":
                result.violations.append(
                    RuleViolation(
                        rule=self.name,
                        severity="HIGH",
                        message=f"{edge_type.upper()} source must be a process",
                        edge_id=edge.edge_id,
                        node_id=edge.source_id,
                    )
                )

            if tgt_type != "file":
                result.violations.append(
                    RuleViolation(
                        rule=self.name,
                        severity="HIGH",
                        message=f"{edge_type.upper()} target must be a file",
                        edge_id=edge.edge_id,
                        node_id=edge.target_id,
                    )
                )

            sig = (
                edge_type,
                edge.source_id,
                edge.target_id,
                edge.timestamp,
            )

            if self.check_duplicates and sig in seen:
                result.violations.append(
                    RuleViolation(
                        rule=self.name,
                        severity="LOW",
                        message=f"Duplicate {edge_type.upper()} event",
                        edge_id=edge.edge_id,
                    )
                )
            else:
                seen.add(sig)

        return result
        
class NetworkConsistencyRule(Rule):

    name = "NetworkConsistencyRule"

    def check(
        self,
        graph: ProvenanceGraph,
    ) -> RuleResult:

        result = RuleResult(rule=self.name)

        for edge in graph.edges:

            edge_type = (
                edge.edge_type.value
                if hasattr(edge.edge_type, "value")
                else str(edge.edge_type)
            ).lower()

            if edge_type != "connect":
                continue

            if edge.source_id not in graph.nodes or edge.target_id not in graph.nodes:
                continue

            src = graph.nodes[edge.source_id]
            tgt = graph.nodes[edge.target_id]

            src_type = (
                src.node_type.value
                if hasattr(src.node_type, "value")
                else str(src.node_type)
            ).lower()

            tgt_type = (
                tgt.node_type.value
                if hasattr(tgt.node_type, "value")
                else str(tgt.node_type)
            ).lower()

            if src_type != "process":
                result.violations.append(
                    RuleViolation(
                        rule=self.name,
                        severity="HIGH",
                        message="CONNECT source must be PROCESS",
                        edge_id=edge.edge_id,
                    )
                )

            if tgt_type not in ("network", "socket"):
                result.violations.append(
                    RuleViolation(
                        rule=self.name,
                        severity="HIGH",
                        message="CONNECT target must be NETWORK",
                        edge_id=edge.edge_id,
                    )
                )

        return result
        
class DeleteConsistencyRule(Rule):

    name = "DeleteConsistencyRule"

    def check(
        self,
        graph: ProvenanceGraph,
    ) -> RuleResult:

        result = RuleResult(rule=self.name)

        for edge in graph.edges:

            edge_type = (
                edge.edge_type.value
                if hasattr(edge.edge_type, "value")
                else str(edge.edge_type)
            ).lower()

            if edge_type != "delete":
                continue

            if edge.source_id not in graph.nodes or edge.target_id not in graph.nodes:
                continue

            src = graph.nodes[edge.source_id]
            tgt = graph.nodes[edge.target_id]

            src_type = (
                src.node_type.value
                if hasattr(src.node_type, "value")
                else str(src.node_type)
            ).lower()

            tgt_type = (
                tgt.node_type.value
                if hasattr(tgt.node_type, "value")
                else str(tgt.node_type)
            ).lower()

            if src_type != "process":
                result.violations.append(
                    RuleViolation(
                        rule=self.name,
                        severity="HIGH",
                        message="DELETE source must be PROCESS",
                        edge_id=edge.edge_id,
                    )
                )

            if tgt_type != "file":
                result.violations.append(
                    RuleViolation(
                        rule=self.name,
                        severity="HIGH",
                        message="DELETE target must be FILE",
                        edge_id=edge.edge_id,
                    )
                )

        return result
        
class SelfLoopRule(Rule):

    name = "SelfLoopRule"

    INVALID = {
        "read",
        "write",
        "execute",
        "connect",
        "spawn",
        "delete",
    }

    def check(
        self,
        graph: ProvenanceGraph,
    ) -> RuleResult:

        result = RuleResult(rule=self.name)

        for edge in graph.edges:

            edge_type = (
                edge.edge_type.value
                if hasattr(edge.edge_type, "value")
                else str(edge.edge_type)
            ).lower()

            if edge_type not in self.INVALID:
                continue

            if edge.source_id == edge.target_id:

                result.violations.append(
                    RuleViolation(
                        rule=self.name,
                        severity="MEDIUM",
                        message=f"Self-loop detected ({edge_type.upper()})",
                        edge_id=edge.edge_id,
                        node_id=edge.source_id,
                    )
                )

        return result
        
        
class MissingNodeRule(Rule):

    name = "MissingNodeRule"

    def check(self, graph: ProvenanceGraph) -> RuleResult:

        result = RuleResult(rule=self.name)

        for edge in graph.edges:

            if edge.source_id not in graph.nodes:
                result.violations.append(
                    RuleViolation(
                        rule=self.name,
                        severity="HIGH",
                        message=f"Missing source node '{edge.source_id}'",
                        edge_id=edge.edge_id,
                        node_id=edge.source_id,
                    )
                )

            if edge.target_id not in graph.nodes:
                result.violations.append(
                    RuleViolation(
                        rule=self.name,
                        severity="HIGH",
                        message=f"Missing target node '{edge.target_id}'",
                        edge_id=edge.edge_id,
                        node_id=edge.target_id,
                    )
                )

        return result


class TimestampRule(Rule):

    name = "TimestampRule"

    def check(self, graph: ProvenanceGraph) -> RuleResult:

        result = RuleResult(rule=self.name)

        for edge in graph.edges:

            if edge.timestamp is None:
                result.violations.append(
                    RuleViolation(
                        rule=self.name,
                        severity="HIGH",
                        message="Missing timestamp",
                        edge_id=edge.edge_id,
                    )
                )
                continue

            if edge.timestamp < 0:
                result.violations.append(
                    RuleViolation(
                        rule=self.name,
                        severity="MEDIUM",
                        message=f"Negative timestamp ({edge.timestamp})",
                        edge_id=edge.edge_id,
                    )
                )

        return result


class OrphanNodeRule(Rule):

    name = "OrphanNodeRule"

    def check(self, graph: ProvenanceGraph) -> RuleResult:

        result = RuleResult(rule=self.name)

        degree = {
            node: 0
            for node in graph.nodes
        }

        for edge in graph.edges:

            if edge.source_id in degree:
                degree[edge.source_id] += 1

            if edge.target_id in degree:
                degree[edge.target_id] += 1

        for node, deg in degree.items():

            if deg == 0:
                result.violations.append(
                    RuleViolation(
                        rule=self.name,
                        severity="LOW",
                        message="Orphan node",
                        node_id=node,
                    )
                )

        return result


# ---------------------------------------------------------------------
# Phase 6 Advanced Semantic Rules
# ---------------------------------------------------------------------

class UnspawnedProcessRule(Rule):
    """
    Flags activity performed by processes that were never spawned
    (signature of a deleted SPAWN edge).
    """

    name = "UnspawnedProcessRule"

    def __init__(self, roots=None):
        # default keeps the original hard-coded roots (verified results unchanged)
        self.roots = set(roots) if roots is not None else {"init", "proc_0", "1"}

    def check(self, graph: ProvenanceGraph) -> RuleResult:
        import re

        result = RuleResult(rule=self.name)

        spawned_processes = set()
        for edge in graph.edges:
            edge_type = (
                edge.edge_type.value
                if hasattr(edge.edge_type, "value")
                else str(edge.edge_type)
            ).lower()
            if edge_type == "spawn":
                spawned_processes.add(edge.target_id)

        # Root processes that don't require spawn edges
        root_processes = self.roots

        for node_id, node in graph.nodes.items():
            node_type = (
                node.node_type.value
                if hasattr(node.node_type, "value")
                else str(node.node_type)
            ).lower()

            if node_type == "process" and node_id not in spawned_processes and node_id not in root_processes:
                # Infer missing spawn edge ID if index can be extracted
                m = re.search(r"(\d+)$", node_id)
                if m:
                    idx = m.group(1)
                    missing_edge_id = f"e_spawn_{idx}"
                    result.violations.append(
                        RuleViolation(
                            rule=self.name,
                            severity="HIGH",
                            message=f"Process '{node_id}' performed actions but spawn edge was deleted",
                            edge_id=missing_edge_id,
                            node_id=node_id,
                        )
                    )

        return result


class SequenceGapRule(Rule):
    """
    Detects missing sequence indices/numbers in event streams (signature of DELETION attacks).
    """

    name = "SequenceGapRule"

    def check(self, graph: ProvenanceGraph) -> RuleResult:
        import re

        result = RuleResult(rule=self.name)

        prefixes: dict[str, list[int]] = {}

        for edge in graph.edges:
            m = re.match(r"^(.*_)(\d+)$", edge.edge_id)
            if m:
                pfx, idx = m.group(1), int(m.group(2))
                prefixes.setdefault(pfx, []).append(idx)

        for pfx, indices in prefixes.items():
            if not indices:
                continue
            indices.sort()
            min_idx, max_idx = indices[0], indices[-1]
            known_set = set(indices)

            for i in range(min_idx, max_idx + 1):
                if i not in known_set:
                    missing_edge_id = f"{pfx}{i}"
                    result.violations.append(
                        RuleViolation(
                            rule=self.name,
                            severity="HIGH",
                            message=f"Detected sequence gap: missing edge '{missing_edge_id}'",
                            edge_id=missing_edge_id,
                        )
                    )

        return result


class ParentChildTemporalRule(Rule):
    """
    Ensures a process spawning a child process occurs AFTER the parent's own spawn time.
    """

    name = "ParentChildTemporalRule"

    def check(self, graph: ProvenanceGraph) -> RuleResult:
        result = RuleResult(rule=self.name)

        spawn_time: dict[str, float] = {}

        for edge in graph.edges:
            edge_type = (
                edge.edge_type.value
                if hasattr(edge.edge_type, "value")
                else str(edge.edge_type)
            ).lower()
            if edge_type == "spawn":
                spawn_time[edge.target_id] = edge.timestamp

        for edge in graph.edges:
            edge_type = (
                edge.edge_type.value
                if hasattr(edge.edge_type, "value")
                else str(edge.edge_type)
            ).lower()
            if edge_type == "spawn":
                parent_ts = spawn_time.get(edge.source_id)
                if parent_ts is not None and edge.timestamp < parent_ts:
                    result.violations.append(
                        RuleViolation(
                            rule=self.name,
                            severity="HIGH",
                            message=f"Child spawn edge at {edge.timestamp:.2f} predates parent spawn at {parent_ts:.2f}",
                            edge_id=edge.edge_id,
                            node_id=edge.source_id,
                        )
                    )

        return result


class ProcessActivityTemporalRule(Rule):
    """
    Ensures process activity (READ, WRITE, CONNECT, EXECUTE, DELETE) occurs AFTER the process was spawned.
    """

    name = "ProcessActivityTemporalRule"

    def check(self, graph: ProvenanceGraph) -> RuleResult:
        result = RuleResult(rule=self.name)

        spawn_time: dict[str, float] = {}

        for edge in graph.edges:
            edge_type = (
                edge.edge_type.value
                if hasattr(edge.edge_type, "value")
                else str(edge.edge_type)
            ).lower()
            if edge_type == "spawn":
                spawn_time[edge.target_id] = edge.timestamp

        for edge in graph.edges:
            edge_type = (
                edge.edge_type.value
                if hasattr(edge.edge_type, "value")
                else str(edge.edge_type)
            ).lower()
            if edge_type != "spawn":
                proc_spawn = spawn_time.get(edge.source_id)
                if proc_spawn is not None and edge.timestamp < proc_spawn:
                    result.violations.append(
                        RuleViolation(
                            rule=self.name,
                            severity="HIGH",
                            message=f"Process activity at {edge.timestamp:.2f} predates process spawn at {proc_spawn:.2f}",
                            edge_id=edge.edge_id,
                            node_id=edge.source_id,
                        )
                    )

        return result


class SequenceMonotonicityRule(Rule):
    """
    Detects timestamp inversion along sequential event streams of the same process/prefix (signature of REORDERING attacks).
    """

    name = "SequenceMonotonicityRule"

    def check(self, graph: ProvenanceGraph) -> RuleResult:
        import re

        result = RuleResult(rule=self.name)

        proc_events: dict[str, list[tuple[str, int, float, str]]] = {}

        for edge in graph.edges:
            m = re.match(r"^(.*_)(\d+)$", edge.edge_id)
            if m:
                pfx, idx = m.group(1), int(m.group(2))
                proc_events.setdefault(edge.source_id, []).append((pfx, idx, edge.timestamp, edge.edge_id))

        for proc, evs in proc_events.items():
            by_pfx: dict[str, list[tuple[int, float, str]]] = {}
            for pfx, idx, ts, eid in evs:
                by_pfx.setdefault(pfx, []).append((idx, ts, eid))

            for pfx, pfx_evs in by_pfx.items():
                if len(pfx_evs) < 2:
                    continue
                pfx_evs.sort(key=lambda x: x[0])
                for i in range(len(pfx_evs) - 1):
                    idx1, ts1, eid1 = pfx_evs[i]
                    idx2, ts2, eid2 = pfx_evs[i + 1]
                    if ts1 > ts2:
                        result.violations.append(
                            RuleViolation(
                                rule=self.name,
                                severity="HIGH",
                                message=f"Sequence timestamp inversion between edge {eid1} ({ts1:.2f}) and {eid2} ({ts2:.2f})",
                                edge_id=eid1,
                                node_id=proc,
                            )
                        )
                        result.violations.append(
                            RuleViolation(
                                rule=self.name,
                                severity="HIGH",
                                message=f"Sequence timestamp inversion between edge {eid1} ({ts1:.2f}) and {eid2} ({ts2:.2f})",
                                edge_id=eid2,
                                node_id=proc,
                            )
                        )

        return result


# ---------------------------------------------------------------------
# Hardening rules (journal extension; NOT part of default_rule_engine,
# so every previously verified number is unchanged).
#
# Together with the default rules these make the accepted set W_H equal
# to the capture model M of docs/journal_extension (Theorem 4): the
# hardened engine is the maximal sound detector for M.
# ---------------------------------------------------------------------

ROOT_PROCESSES = frozenset({"init", "proc_0", "1"})


def _etype(edge) -> str:
    return (
        edge.edge_type.value
        if hasattr(edge.edge_type, "value")
        else str(edge.edge_type)
    ).lower()


def _ntype(node) -> str:
    return (
        node.node_type.value
        if hasattr(node.node_type, "value")
        else str(node.node_type)
    ).lower()


class UniqueParentRule(Rule):
    """
    Axiom A7 (upper half): a process is created exactly once, so it has at
    most one incoming SPAWN edge, and boot/root processes have none.
    """

    name = "UniqueParentRule"

    def __init__(self, roots: frozenset[str] = ROOT_PROCESSES):
        self.roots = roots

    def check(self, graph: ProvenanceGraph) -> RuleResult:
        result = RuleResult(rule=self.name)
        seen: set[str] = set()
        for edge in graph.edges:
            if _etype(edge) != "spawn":
                continue
            child = edge.target_id
            if child in self.roots:
                result.violations.append(RuleViolation(
                    rule=self.name, severity="HIGH",
                    message=f"Root process '{child}' has a SPAWN parent",
                    edge_id=edge.edge_id, node_id=child,
                ))
            elif child in seen:
                result.violations.append(RuleViolation(
                    rule=self.name, severity="HIGH",
                    message=f"Process '{child}' spawned more than once",
                    edge_id=edge.edge_id, node_id=child,
                ))
            seen.add(child)
        return result


class ParentCoverageRule(Rule):
    """
    Axiom A7 (lower half): every non-root process has a recorded creation.

    Unlike UnspawnedProcessRule this does not reconstruct a fictitious edge
    id from the node's naming scheme; it flags the node only, so it is
    applicable to real (UUID-named) captures.
    """

    name = "ParentCoverageRule"

    def __init__(self, roots: frozenset[str] = ROOT_PROCESSES):
        self.roots = roots

    def check(self, graph: ProvenanceGraph) -> RuleResult:
        result = RuleResult(rule=self.name)
        spawned = {e.target_id for e in graph.edges if _etype(e) == "spawn"}
        for node_id, node in graph.nodes.items():
            if (
                _ntype(node) == "process"
                and node_id not in spawned
                and node_id not in self.roots
            ):
                result.violations.append(RuleViolation(
                    rule=self.name, severity="HIGH",
                    message=f"Process '{node_id}' has no recorded creation",
                    node_id=node_id,
                ))
        return result


class GlobalSequenceMonotonicityRule(Rule):
    """
    Axiom A10: within a sequence stream (edge-id prefix) the capture system
    assigns indices in timestamp order, across ALL sources. The default
    SequenceMonotonicityRule only checks per-(source, prefix) order.
    """

    name = "GlobalSequenceMonotonicityRule"

    def __init__(self, tolerance: float = 0.0):
        # epsilon-relaxed A10: inversions up to `tolerance` seconds are a
        # property of the capture clock (e.g. CADETS' 10 ms tick), not tampering
        self.tolerance = tolerance

    def check(self, graph: ProvenanceGraph) -> RuleResult:
        import re

        result = RuleResult(rule=self.name)
        streams: dict[str, list[tuple[int, float, str]]] = {}
        for edge in graph.edges:
            m = re.match(r"^(.*_)(\d+)$", edge.edge_id)
            if m:
                streams.setdefault(m.group(1), []).append(
                    (int(m.group(2)), edge.timestamp, edge.edge_id)
                )
        for pfx, evs in streams.items():
            evs.sort(key=lambda x: x[0])
            for (k1, t1, e1), (k2, t2, e2) in zip(evs, evs[1:]):
                if t1 > t2 + self.tolerance:
                    for eid in (e1, e2):
                        result.violations.append(RuleViolation(
                            rule=self.name, severity="HIGH",
                            message=(
                                f"Stream '{pfx}' index {k1}->{k2} goes back "
                                f"in time ({t1:.3f} > {t2:.3f})"
                            ),
                            edge_id=eid,
                        ))
        return result


class SequenceAnchorRule(Rule):
    """
    Optional external anchor: the (min, max) index of each sequence stream
    is committed outside the attacker's reach (e.g. periodically shipped to
    a WORM sink -- 16 bytes per stream per checkpoint). Any renumbering
    that changes a stream's extent is detected.
    """

    name = "SequenceAnchorRule"

    def __init__(self, anchors: dict[str, tuple[int, int]]):
        self.anchors = dict(anchors)

    def check(self, graph: ProvenanceGraph) -> RuleResult:
        import re

        result = RuleResult(rule=self.name)
        extent: dict[str, list[int]] = {}
        for edge in graph.edges:
            m = re.match(r"^(.*_)(\d+)$", edge.edge_id)
            if m:
                extent.setdefault(m.group(1), []).append(int(m.group(2)))
        for pfx, anc in self.anchors.items():
            idx = extent.get(pfx, [])
            # anchors are (min, max) or, for lossy streams, (min, max, count)
            got = (min(idx), max(idx), len(idx))[: len(anc)] if idx else None
            if got != tuple(anc):
                result.violations.append(RuleViolation(
                    rule=self.name, severity="HIGH",
                    message=f"Stream '{pfx}' extent {got} != anchored {tuple(anc)}",
                ))
        return result


class LifetimeRule(Rule):
    """
    Axiom A11 (real captures only): a process acts only while alive,
    st(p) <= ts(e) <= exit(p). The exit time comes from the entity record
    (`attributes["exit_ts"]`, recorded by the collector from the kernel's
    exit notification). Vacuous on graphs without exit information.
    """

    name = "LifetimeRule"

    def __init__(self, tolerance: float = 1e-6):
        self.tol = tolerance

    def check(self, graph: ProvenanceGraph) -> RuleResult:
        result = RuleResult(rule=self.name)
        for edge in graph.edges:
            node = graph.nodes.get(edge.source_id)
            if node is None:
                continue
            ex = node.attributes.get("exit_ts")
            if ex is not None and edge.timestamp > ex + self.tol:
                result.violations.append(RuleViolation(
                    rule=self.name, severity="HIGH",
                    message=f"'{edge.source_id}' acts at {edge.timestamp:.6f} after exiting at {ex:.6f}",
                    edge_id=edge.edge_id, node_id=edge.source_id,
                ))
        return result


def sequence_anchors(graph: ProvenanceGraph, with_count: bool = False) -> dict[str, tuple]:
    """Computes the (min, max) index anchor of every stream of a graph, or
    (min, max, count) when `with_count` (needed for lossy streams, where
    contiguity A8 does not hold)."""
    import re

    extent: dict[str, list[int]] = {}
    for edge in graph.edges:
        m = re.match(r"^(.*_)(\d+)$", edge.edge_id)
        if m:
            extent.setdefault(m.group(1), []).append(int(m.group(2)))
    if with_count:
        return {p: (min(v), max(v), len(v)) for p, v in extent.items()}
    return {p: (min(v), max(v)) for p, v in extent.items()}


# ---------------------------------------------------------------------
# Rule Engine
# ---------------------------------------------------------------------

class RuleEngine:

    def __init__(
        self,
        rules: list[Rule],
    ):
        self.rules = rules

    def run(
        self,
        graph: ProvenanceGraph,
    ) -> list[RuleResult]:

        return [
            rule.check(graph)
            for rule in self.rules
        ]


def default_rule_engine(roots=None):
    """`roots`: processes alive at capture/window start (default: the
    original synthetic roots, so every verified number is unchanged)."""

    return RuleEngine(
        [
            DuplicateEdgeRule(),
            DuplicateEventRule(),
            SpawnConsistencyRule(),
            ExecutionConsistencyRule(),
            ReadWriteConsistencyRule(),
            NetworkConsistencyRule(),
            DeleteConsistencyRule(),
            SelfLoopRule(),
            MissingNodeRule(),
            TimestampRule(),
            UnspawnedProcessRule(roots),
            SequenceGapRule(),
            ParentChildTemporalRule(),
            ProcessActivityTemporalRule(),
            SequenceMonotonicityRule(),
        ]
    )


def hardened_rule_engine(anchors: dict[str, tuple[int, int]] | None = None,
                         lifetime: bool = False, roots=None, order_tolerance: float = 0.0):
    """
    Default rules + the A7/A10 hardening rules (accepted set == capture
    model M, Theorem 4). If `anchors` is given, SequenceAnchorRule is added;
    `lifetime=True` adds LifetimeRule (axiom A11, real captures).
    """
    engine = default_rule_engine(roots)
    r = frozenset(roots) if roots is not None else ROOT_PROCESSES
    engine.rules.extend([
        UniqueParentRule(r),
        ParentCoverageRule(r),
        GlobalSequenceMonotonicityRule(order_tolerance),
    ])
    if lifetime:
        engine.rules.append(LifetimeRule())
    if anchors is not None:
        engine.rules.append(SequenceAnchorRule(anchors))
    return engine


SEVERITY_WEIGHT = {"HIGH": 3.0, "MEDIUM": 2.0, "LOW": 1.0}


def edge_scores(engine: RuleEngine, graph: ProvenanceGraph) -> dict[str, float]:
    """Continuous per-edge score: severity-weighted violation count."""
    s: dict[str, float] = {}
    for r in engine.run(graph):
        for v in r.violations:
            if v.edge_id is not None:
                s[v.edge_id] = s.get(v.edge_id, 0.0) + SEVERITY_WEIGHT.get(v.severity, 1.0)
    return s


def graph_score(engine: RuleEngine, graph: ProvenanceGraph) -> float:
    """Graph-level score: severity-weighted total violation count."""
    return sum(SEVERITY_WEIGHT.get(v.severity, 1.0) for r in engine.run(graph) for v in r.violations)


def graph_flagged(engine: RuleEngine, graph: ProvenanceGraph) -> bool:
    """Graph-level tamper-evidence decision: True iff any rule fires."""
    return any(not r.passed for r in engine.run(graph))



def without_axioms(engine: RuleEngine, *, lossless: bool = True, unique_events: bool = True) -> RuleEngine:
    """Capture profile: drop the rules whose axiom the capture does not
    guarantee (A8 losslessness -> SequenceGapRule; A2 unique events ->
    DuplicateEventRule and the per-type duplicate checks)."""
    rules = []
    for r in engine.rules:
        if not lossless and isinstance(r, SequenceGapRule):
            continue
        if not unique_events and isinstance(r, DuplicateEventRule):
            continue
        if not unique_events and hasattr(r, "check_duplicates"):
            r.check_duplicates = False
        rules.append(r)
    engine.rules = rules
    return engine


def alert_keys(engine: RuleEngine, graph: ProvenanceGraph) -> set[tuple]:
    """Identity of every alert (rule, edge, node)."""
    return {(r.rule, v.edge_id, v.node_id) for r in engine.run(graph) for v in r.violations}


def new_alerts(engine: RuleEngine, baseline: set[tuple], graph: ProvenanceGraph) -> bool:
    """Differential decision for captures with known capture faults: tampered
    iff the graph raises an alert not already present on the verified
    baseline (e.g. the previous checkpoint of the same log)."""
    return bool(alert_keys(engine, graph) - baseline)

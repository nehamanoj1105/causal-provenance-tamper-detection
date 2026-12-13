"""
Reader for the DARPA TC E3 *JSON* release (ta1-*-e3-official*.json[.N] inside
the .json.tar.gz archives), streamed straight from the tarball so nothing is
extracted to disk.

Avro-JSON wraps union values ({"string": "..."}, {"long": 5},
{"com.bbn.tc.schema.avro.cdm18.UUID": "..."}); `_unwrap` removes that layer
and the records are then handed to the existing CDM mapping in cdm_parser.

Journal extension (formal model §2.7): with seq_ids=True every event's edge id
is `ev{h}_{sequence}` where h identifies the CDM source/host stream, so the
sequence axioms A8/A10 become active on real data.

NOTE: written against the CDM18 schema and synthetic records; validate on the
real files (record counts, skipped fraction) the first time they are parsed.
"""

from __future__ import annotations

import json
import tarfile
from pathlib import Path
from typing import Iterator

from .cdm_parser import _event_to_edge, _infer_record_type, _object_to_node, _subject_to_node
from .schema import ProvenanceGraph

_PFX = "com.bbn.tc.schema.avro.cdm18."


def _unwrap(v):
    if isinstance(v, dict):
        if len(v) == 1:
            (k, inner), = v.items()
            if k in ("string", "long", "int", "boolean", "double", "float", "bytes", "array", "map") \
                    or k.startswith(_PFX):
                return _unwrap(inner)
        return {k: _unwrap(x) for k, x in v.items()}
    if isinstance(v, list):
        return [_unwrap(x) for x in v]
    return v


def iter_datums(archive: Path) -> Iterator[dict]:
    """Yields unwrapped CDM datums from a .json.tar.gz (or a plain .json file)."""
    def lines(fh):
        for raw in fh:
            raw = raw.strip()
            if not raw:
                continue
            try:
                rec = json.loads(raw)
            except json.JSONDecodeError:
                continue
            datum = rec.get("datum", rec)
            if isinstance(datum, dict) and len(datum) == 1:
                (_, datum), = datum.items()
            d = _unwrap(datum)
            # FileObject keeps its path under baseObject.properties.path
            if "path" not in d:
                props = (d.get("baseObject") or {}).get("properties") or {}
                if isinstance(props, dict) and "path" in props:
                    d["path"] = props["path"]
            yield d

    if str(archive).endswith((".tar.gz", ".tgz")):
        with tarfile.open(archive, "r|gz") as tf:
            for m in tf:
                if m.isfile():
                    fh = tf.extractfile(m)
                    if fh is not None:
                        yield from lines(line.decode("utf-8", "replace") for line in fh)
    else:
        with open(archive) as fh:
            yield from lines(fh)


def parse_cdm_json(archives: list[Path], max_events: int | None = None,
                   seq_ids: bool = True) -> ProvenanceGraph:
    g = ProvenanceGraph()
    pending = []
    for a in archives:
        for d in iter_datums(a):
            kind = _infer_record_type(d)
            if kind == "subject":
                n = _subject_to_node(d)
                if n:
                    g.add_node(n)
            elif kind == "object":
                n = _object_to_node(d)
                if n:
                    g.add_node(n)
            elif kind == "event":
                e = _event_to_edge(d)
                if e is None:
                    continue
                if seq_ids and d.get("sequence") is not None:
                    e.attributes["uuid"] = e.edge_id
                    e.edge_id = f"ev{d.get('hostId', '0')[:8] if isinstance(d.get('hostId'), str) else '0'}_{int(d['sequence'])}"
                pending.append(e)
                if max_events and len(pending) >= max_events:
                    break
        if max_events and len(pending) >= max_events:
            break
    for e in pending:
        if e.source_id in g.nodes and e.target_id in g.nodes:
            g.edges.append(e)
    return g

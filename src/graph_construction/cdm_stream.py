"""
Compact streaming loader for DARPA TC E3 JSON archives.

Keeps every Event (all CDM types, not only the ones mapped to graph edges)
as integer-interned tuples, so raw-stream properties (sequence contiguity,
time order) can be checked on the FULL capture, and the mapped projection can
be cut into graph windows.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

from .cdm_json import iter_datums
from .cdm_parser import CDM_EVENT_TYPE_MAP, CDM_NODE_TYPE_MAP, _NULL_UUID_HEX, _infer_record_type

NULL = "00000000-0000-0000-0000-000000000000"


@dataclass
class CDMStream:
    ids: dict[str, int] = field(default_factory=dict)
    uuids: list[str] = field(default_factory=list)
    kind: dict[int, str] = field(default_factory=dict)        # process / file / network / other
    label: dict[int, str] = field(default_factory=dict)
    parent: dict[int, int] = field(default_factory=dict)      # Subject.parentSubject
    start_ns: dict[int, int] = field(default_factory=dict)    # Subject.startTimestampNanos
    events: list[tuple] = field(default_factory=list)          # (seq, ts_ns, type, subj, obj, host)
    hosts: dict[str, int] = field(default_factory=dict)
    other_records: int = 0

    def iid(self, u) -> int:
        if u is None:
            return -1
        u = str(u)
        if u == NULL or u.replace("-", "").lower() == _NULL_UUID_HEX:
            return -1
        i = self.ids.get(u)
        if i is None:
            i = len(self.uuids)
            self.ids[u] = i
            self.uuids.append(u)
        return i


def load_stream(archive: Path, max_events: int | None = None) -> CDMStream:
    s = CDMStream()
    for d in iter_datums(archive):
        k = _infer_record_type(d)
        if k == "event":
            h = s.hosts.setdefault(str(d.get("hostId")), len(s.hosts))
            seq = d.get("sequence")
            s.events.append((int(seq) if seq is not None else -1, int(d.get("timestampNanos") or 0),
                             str(d.get("type")), s.iid(d.get("subject")), s.iid(d.get("predicateObject")), h))
            if max_events and len(s.events) >= max_events:
                break
        elif k == "subject":
            i = s.iid(d.get("uuid"))
            s.kind[i] = "process"
            s.parent[i] = s.iid(d.get("parentSubject"))
            if d.get("startTimestampNanos"):
                s.start_ns[i] = int(d["startTimestampNanos"])
            props = d.get("properties") or {}
            s.label[i] = str(d.get("cmdLine") or (props.get("path") if isinstance(props, dict) else "") or "")
        elif k == "object":
            i = s.iid(d.get("uuid"))
            t = d.get("type")
            if t is None:
                s.kind[i] = "network"
                s.label[i] = f"{d.get('localAddress')}:{d.get('localPort')}->{d.get('remoteAddress')}:{d.get('remotePort')}"
            else:
                nt = CDM_NODE_TYPE_MAP.get(str(t))
                s.kind[i] = nt.value if nt is not None else ("file" if "FILE" in str(t) else "other")
                props = (d.get("baseObject") or {}).get("properties") or {}
                s.label[i] = str(props.get("filename") or props.get("path") or t) if isinstance(props, dict) else str(t)
        else:
            s.other_records += 1
    return s


MAPPED = {k: v.value for k, v in CDM_EVENT_TYPE_MAP.items()}
MAPPED.update({"EVENT_RECVMSG": "connect", "EVENT_SENDMSG": "connect", "EVENT_FORK": "spawn"})

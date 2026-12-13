"""
Trusted collector: raw `strace -f -ttt -T -yy` output -> CDM-like JSONL log.

Record kinds (one JSON object per line):
  {"kind":"entity","id":"proc_812","type":"process","label":"/usr/bin/curl", "exit_ts":..}
  {"kind":"event","seq":17,"id":"ev_17","ts":1795238516.6003,"type":"read",
   "subject":"proc_812","object":"file_33"}

Capture semantics (stated in the paper):
  * an event is recorded when its syscall COMPLETES (as Linux audit does),
    except process creation, which is recorded at clone/fork ENTRY (the child
    can run before the parent's clone returns, so recording creation at exit
    would make every fast child violate happens-before -- a well-known
    artefact of exit-time audit records);
  * `seq` is assigned in the collector's emission order of the defining line
    (entry line for creations, completion line otherwise): a lossless,
    gap-free serial like an audit serial or CDM `sequence`;
  * the traced session leader is the root process `proc_0`;
  * read/write/send/recv on sockets become CONNECT (as CDM SENDTO/RECVFROM);
    on pipes and regular files READ/WRITE.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from pathlib import Path

LINE = re.compile(r"^(\d+)\s+(\d+\.\d+)\s+(.*)$")
CALL = re.compile(r"^(\w+)\((.*)$")
RESUMED = re.compile(r"^<\.\.\. (\w+) resumed>(.*)$")
RET = re.compile(r"\)\s+=\s+(-?\d+|\?)(?:<([^>]*)>)?(?:\s+(\w+))?.*?(?:<(\d+\.\d+)>)?\s*$")
DUR = re.compile(r"<(\d+\.\d+)>\s*$")
FD = re.compile(r"^(-?\d+)<(.*?)>(?:,|\)|$)")
STR0 = re.compile(r'^"((?:[^"\\]|\\.)*)"')
DIRFD = re.compile(r"^(?:AT_FDCWD|\d+)<([^>]*)>,\s*\"((?:[^\"\\]|\\.)*)\"")

SPAWN_CALLS = {"clone", "clone3", "fork", "vfork"}
SOCK_PREFIXES = ("TCP", "UDP", "TCPv6", "UDPv6", "UNIX", "NETLINK", "socket:")


@dataclass
class _Pending:
    call: str
    args: str
    ts: float


@dataclass
class Collector:
    entities: dict[str, dict] = field(default_factory=dict)
    events: list[dict] = field(default_factory=list)
    pid_node: dict[int, str] = field(default_factory=dict)
    pid_gen: dict[int, int] = field(default_factory=dict)
    pending: dict[int, _Pending] = field(default_factory=dict)
    objects: dict[str, str] = field(default_factory=dict)  # label -> node id
    root_pid: int | None = None
    _order: int = 0

    # -- entities ----------------------------------------------------------
    def _proc(self, pid: int) -> str:
        if pid not in self.pid_node:
            if self.root_pid is None:
                self.root_pid = pid
                nid = "proc_0"
            else:
                gen = self.pid_gen.get(pid, 0)
                nid = f"proc_{pid}" if gen == 0 else f"proc_{pid}_{gen}"
            self.pid_node[pid] = nid
            self.entities[nid] = {"kind": "entity", "id": nid, "type": "process",
                                  "label": f"pid {pid}", "pid": pid}
        return self.pid_node[pid]

    def _obj(self, label: str, typ: str) -> str:
        key = f"{typ}:{label}"
        if key not in self.objects:
            nid = f"{'net' if typ == 'network' else 'file'}_{len(self.objects)}"
            self.objects[key] = nid
            self.entities[nid] = {"kind": "entity", "id": nid, "type": typ, "label": label}
        return self.objects[key]

    @staticmethod
    def _fd_target(args: str) -> tuple[str, str] | None:
        m = FD.match(args.strip())
        if not m:
            return None
        desc = m.group(2)
        if desc.startswith(SOCK_PREFIXES):
            return desc, "network"
        return desc, "file"

    def _event(self, order: int, ts: float, typ: str, subj: str, obj: str) -> None:
        self.events.append({"order": order, "ts": round(ts, 6), "type": typ,
                            "subject": subj, "object": obj})

    # -- parsing -----------------------------------------------------------
    def feed(self, line: str) -> None:
        m = LINE.match(line.rstrip("\n"))
        if not m:
            return
        pid, ts, rest = int(m.group(1)), float(m.group(2)), m.group(3)
        self._order += 1
        order = self._order
        if rest.startswith("+++ exited") or rest.startswith("+++ killed"):
            nid = self._proc(pid)
            self.entities[nid]["exit_ts"] = ts
            # the pid may be reused by a later process
            self.pid_node.pop(pid, None)
            self.pid_gen[pid] = self.pid_gen.get(pid, 0) + 1
            return
        if rest.startswith("---"):
            return
        if rest.endswith("<unfinished ...>"):
            c = CALL.match(rest)
            if c:
                self.pending[pid] = _Pending(c.group(1), c.group(2)[: -len("<unfinished ...>")], ts)
                self.pending[pid].order = order  # type: ignore[attr-defined]
            return
        r = RESUMED.match(rest)
        if r:
            p = self.pending.pop(pid, None)
            if p is None:
                return
            call, args = p.call, p.args + r.group(2)
            entry, entry_order = p.ts, getattr(p, "order", order)
            d = DUR.search(rest)
            done = max(ts, entry + (float(d.group(1)) if d else 0.0))
        else:
            c = CALL.match(rest)
            if not c:
                return
            call, args = c.group(1), c.group(2)
            entry, entry_order = ts, order
            d = DUR.search(rest)
            done = ts + (float(d.group(1)) if d else 0.0)
        ret = re.search(r"\)\s+=\s+(-?\d+)", args)
        if not ret:
            return
        rv = int(ret.group(1))
        if rv < 0:
            return  # failed syscalls change no state
        self._dispatch(pid, call, args, rv, entry, entry_order, done, order)

    def _dispatch(self, pid, call, args, rv, entry, entry_order, done, order):
        subj = self._proc(pid)
        if call in SPAWN_CALLS:
            if rv == 0:
                return
            child = self._proc(rv)
            self._event(entry_order, entry, "spawn", subj, child)
        elif call == "execve":
            s = STR0.match(args)
            if s:
                self.entities[subj]["label"] = s.group(1)
                self._event(order, done, "execute", subj, self._obj(s.group(1), "file"))
        elif call in ("read", "pread64", "readv", "recvfrom", "recvmsg"):
            t = self._fd_target(args)
            if t:
                typ = "connect" if t[1] == "network" else "read"
                self._event(order, done, typ, subj, self._obj(*t))
        elif call in ("write", "pwrite64", "writev", "sendto", "sendmsg"):
            t = self._fd_target(args)
            if t:
                typ = "connect" if t[1] == "network" else "write"
                self._event(order, done, typ, subj, self._obj(*t))
        elif call == "connect":
            t = self._fd_target(args)
            if t:
                self._event(order, done, "connect", subj, self._obj(t[0], "network"))
        elif call in ("unlink", "unlinkat"):
            m = DIRFD.match(args) if call == "unlinkat" else None
            if m:
                path = m.group(2) if m.group(2).startswith("/") else f"{m.group(1)}/{m.group(2)}"
            else:
                s = STR0.match(args)
                if not s:
                    return
                path = s.group(1)
            self._event(order, done, "delete", subj, self._obj(path, "file"))

    # -- output ------------------------------------------------------------
    def records(self) -> list[dict]:
        evs = sorted(self.events, key=lambda e: e["order"])
        out = list(self.entities.values())
        for i, e in enumerate(evs):
            out.append({"kind": "event", "seq": i, "id": f"ev_{i}", "ts": e["ts"],
                        "type": e["type"], "subject": e["subject"], "object": e["object"]})
        return out


def collect(raw_trace: Path, out_jsonl: Path) -> dict:
    c = Collector()
    with open(raw_trace, errors="replace") as f:
        for line in f:
            c.feed(line)
    recs = c.records()
    with open(out_jsonl, "w") as f:
        for r in recs:
            f.write(json.dumps(r, sort_keys=True) + "\n")
    n_ev = sum(r["kind"] == "event" for r in recs)
    return {"entities": len(recs) - n_ev, "events": n_ev}

"""Runs a scenario under strace and normalises it with the trusted collector."""

from __future__ import annotations

import shutil
import socket
import subprocess
import tempfile
from pathlib import Path

from src.testbed.collector import collect

SCENARIO = Path(__file__).resolve().parent / "scenarios" / "run_scenario.sh"
SYSCALLS = ("execve,clone,clone3,fork,vfork,read,pread64,readv,write,pwrite64,writev,"
            "connect,sendto,recvfrom,sendmsg,recvmsg,unlink,unlinkat")


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def capture(mode: str, seed: int, out_dir: Path, keep_raw: bool = False) -> dict:
    out_dir.mkdir(parents=True, exist_ok=True)
    name = f"{mode}_{seed:02d}"
    log = out_dir / f"{name}.jsonl"
    work = Path(tempfile.mkdtemp(prefix=f"tb_{name}_"))
    raw = work.parent / f"{work.name}.strace"
    try:
        subprocess.run(
            ["strace", "-f", "-ttt", "-T", "-yy", "-s", "256", "-e", f"trace={SYSCALLS}",
             "-o", str(raw), "bash", str(SCENARIO), mode, str(seed), str(work), str(_free_port())],
            check=True, timeout=600, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )
        stats = collect(raw, log)
        if keep_raw:
            shutil.copy(raw, out_dir / f"{name}.strace")
    finally:
        shutil.rmtree(work, ignore_errors=True)
        raw.unlink(missing_ok=True)
    return {"name": name, "log": str(log), **stats}

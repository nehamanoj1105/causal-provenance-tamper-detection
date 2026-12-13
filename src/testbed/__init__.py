"""
Real-capture testbed (journal extension, item 4).

strace (ptrace, no root) captures real workloads and a real attack chain;
a trusted collector normalises the raw trace into a CDM-like JSONL audit log
(entity + sequenced event records). Tampering is then applied to that STORED
log with real tools (sed / grep / head) and by a white-box tool, and the
tampered log is re-ingested and verified.
"""

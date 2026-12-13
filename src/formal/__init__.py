"""
Formal model of provenance-graph tamper evidence (journal extension).

- model.py         : capture model M (axioms A1-A10) and a membership checker
- edits.py         : primitive tampering edits and their application
- detectability.py : Theorem 2 -- closed-form prediction of whether a single
                     edit on G in M is detected by the base / hardened engine,
                     plus the evasion windows used by the adaptive attacker.

See docs/journal_extension/ for definitions, theorems and proofs.
"""

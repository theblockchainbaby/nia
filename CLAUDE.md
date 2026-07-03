# nia

Local operations runtime. Deterministic by default, AI only at manifest gated
judgment steps. The runtime (`nia/runtime/`) is a formal verification target
for the NSF SBIR work: keep it small, never add operational conveniences to
it. Ops tooling lives in `ops/`.

Read STANDARDS.md before making changes. Standard 1 (commit cadence) and
Standard 2 (failure budget, enforced by `ops/health_check.py`) are in force.

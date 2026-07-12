# Engineering Standards v1 (2026-06-26)

Foundational rules from the 2026-06-26 systems audit. These apply to every repo
in the portfolio (claude-ear, aegis-core, nia). Each standard lists its
enforcement mechanism and current status. A standard is not "done" when it is
written here; it is done when the mechanism exists.

## 1. Commit cadence — ENFORCED 2026-06-26

A working tree never holds more than one logical change or three days of work,
whichever comes first. A new top level directory means a .gitignore review in
the same change. Dependency and build trees (`node_modules/`, `dist/`, venvs)
are ignored globally by pattern, never by per project path.

Enforced by: global ignore patterns in .gitignore, this file loaded via
CLAUDE.md at session start, and the standing memory rule for Claude sessions.

## 2. Failure budget — ENFORCED 2026-07-03

Anything that runs unattended defines, at creation: its failure classes, an
escalation threshold (default 3 consecutive failures), and a channel a human
actually sees. Config, billing, and auth class failures escalate immediately
because retries cannot fix them. Absence of runs (silent stop) is itself a
failure class. "It logs" is not surfacing.

Enforced by: nia `ops/health_check.py` under launchd (com.nia.healthcheck,
every 30 minutes). Discovers scheduled workers from launchd plists, so new
workers are covered with zero edits. Escalates to alerts.log plus a macOS
banner, and iMessage for immediate classes. New unattended systems must ship
with the same three definitions or a hookup to this watchdog.

## 3. Config ownership — ENFORCED 2026-07-12

Each project owns its .env. A header names every consumer. No cross project
sourcing or symlinks. A credential lives in exactly one file per project, and
every credential appears in ~/secrets-inventory.md (mode 600, metadata only)
with its rotation point and exhaustion signal.

Enforced by: ~/.nia/env and ~/.nia/accounts.yaml (mode 600, consumer headers,
single copies), the three nia launchd plists sourcing only nia's env, and the
inventory. The nia watchdog is the exhaustion signal for nia credentials. New
projects create their owned env plus an inventory row before first unattended
run.

## 4. Network surfaces — ENFORCED 2026-07-12

A socket that can act (execute, write, spend) requires client auth from its
first commit and binds to localhost until deliberately opened.

Enforced by: the agent server refuses to start without AEGIS_TOKEN, requires
the token as the first message on every connection (constant time compare,
5s handshake timeout, close 4401), creates no session before auth, and binds
127.0.0.1 unless AEGIS_BIND is set deliberately. The app sends the token
first and stops reconnecting on 4401. Verified by a four case adversarial
test (no auth, wrong token, silent connection, correct token).

## 5. Measured claims — PENDING

Documents state numbers as value, generating command, and as of date.
Regenerate before anything leaves the building. No hand carried figures.

## 6. Schema changes — PENDING

Every persistent store has a version number and forward migrations from day
one. Model IDs live in one constants file per repo, aliases only, never
invented dated strings.

## 7. Boundary tests — PENDING

A new service earns a contract test at its public boundary before the next
service lands on top of it.

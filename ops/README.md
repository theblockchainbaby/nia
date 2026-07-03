# nia ops

Operational tooling that lives beside the runtime, never inside it. The
runtime stays small because it is a formal verification target; surfacing
and escalation are an ops concern and belong here.

## health_check.py — the failure budget watchdog

Engineering standard 2: anything that runs unattended defines its failure
classes, an escalation threshold, and a channel a human actually sees.

The watchdog discovers scheduled workers from `~/Library/LaunchAgents/`
(`com.nia.*.plist`), so a new scheduled worker is monitored automatically,
with zero edits here. Every 30 minutes it evaluates each worker's run
records in `~/.nia/runs/` and escalates:

| Condition | Meaning | Escalation |
|---|---|---|
| silent stop | no run for 2 expected intervals | immediate |
| no data | worker scheduled but zero runs | immediate |
| config | missing package, env var, file | immediate (retries cannot fix) |
| billing | provider credit or billing rejection | immediate (retries cannot fix) |
| auth | credential rejected, incl. inside a successful run | immediate |
| transient | anything else | 3 consecutive failures |

Channels: every escalation appends to `~/.nia/health/alerts.log` and posts
a macOS banner; immediate classes also send an iMessage (recipient set by
`NIA_HEALTH_IMESSAGE`, default yorksims@gmail.com). Alerts fire on state
transition and re fire every 24h while the condition persists. Recovery
posts a banner and clears state.

History that motivated this: 190 of 301 inbox-triage runs failed silently
over 13 days in June 2026 (missing package, then missing key, then
exhausted credits) and nothing surfaced it. Each failure was individually
honest; the aggregate was invisible.

### Install

```sh
cp ops/com.nia.healthcheck.plist ~/Library/LaunchAgents/
launchctl bootstrap gui/$(id -u) ~/Library/LaunchAgents/com.nia.healthcheck.plist
python3 ops/health_check.py --test    # confirm banner + iMessage once
```

### Verify

```sh
python3 ops/health_check.py --dry-run   # table, no side effects
tail ~/.nia/health/alerts.log
```

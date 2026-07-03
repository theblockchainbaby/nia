#!/usr/bin/env python3
"""nia health watchdog. Engineering standard 2: failure budget.

Every unattended worker gets: failure classes, an escalation threshold, and
a channel a human actually sees. This script is that mechanism. It is
deliberately stdlib only and imports nothing from the nia runtime, so it
keeps working when nia itself is broken, which is exactly when it matters.

What it checks, per scheduled worker (discovered from launchd plists):

  silent stop   no run recorded for two expected intervals. The failure
                mode where launchd or the machine quietly stops running
                the worker and the absence of data looks like health.
  config        missing package, missing env var, missing file. Retries
                cannot fix these; escalate on the first occurrence.
  billing       provider credit or billing rejection. Same: first occurrence.
  auth          credential rejection, including AUTHENTICATIONFAILED hidden
                inside a run that still reported success (the vitros case).
  transient     anything else. Escalates at THRESHOLD consecutive failures.

Escalation: a line in the alert log (always), a macOS banner (always), and
an iMessage for the immediate classes and silent stops. Alerts fire on
state transition, not on every check; a persisting condition re alerts
every REALERT_HOURS. Recovery posts a banner and clears state.

Usage:
  health_check.py            evaluate, alert, update state (launchd mode)
  health_check.py --dry-run  evaluate and print; no alerts, no state writes
  health_check.py --test     send a test banner and a test iMessage

Environment overrides (used by tests, sane defaults otherwise):
  NIA_RUNS_DIR, NIA_HEALTH_DIR, NIA_LAUNCHAGENTS_DIR,
  NIA_HEALTH_IMESSAGE (recipient), NIA_HEALTH_CHANNELS (banner,imessage|none)
"""
from __future__ import annotations

import glob
import json
import os
import plistlib
import re
import subprocess
import sys
from datetime import datetime, timedelta, timezone

HOME = os.path.expanduser("~")
RUNS_DIR = os.environ.get("NIA_RUNS_DIR", f"{HOME}/.nia/runs")
HEALTH_DIR = os.environ.get("NIA_HEALTH_DIR", f"{HOME}/.nia/health")
LAUNCH_DIR = os.environ.get("NIA_LAUNCHAGENTS_DIR", f"{HOME}/Library/LaunchAgents")
IMESSAGE_TO = os.environ.get("NIA_HEALTH_IMESSAGE", "yorksims@gmail.com")
CHANNELS = os.environ.get("NIA_HEALTH_CHANNELS", "banner,imessage").split(",")

STATE_FILE = os.path.join(HEALTH_DIR, "state.json")
ALERT_LOG = os.path.join(HEALTH_DIR, "alerts.log")

THRESHOLD = 3          # consecutive transient failures before escalation
REALERT_HOURS = 24     # re alert a persisting condition this often
STALE_MULTIPLIER = 2   # missed intervals before a worker counts as stale

# Ordered: first match wins. Matched against error text of failed actions
# and the run level error field only, never against sweep results, so an
# email subject cannot false positive a failure class.
CLASS_PATTERNS = [
    ("config", re.compile(
        r"not installed|environment variable is not set|No module named"
        r"|FileNotFoundError|ModuleNotFoundError", re.I)),
    ("billing", re.compile(
        r"credit balance|billing|insufficient credit", re.I)),
    ("auth", re.compile(
        r"AUTHENTICATIONFAILED|authentication_error|invalid.{0,8}api.{0,8}key"
        r"|401 Unauthorized", re.I)),
]
IMMEDIATE = {"config", "billing", "auth", "stale", "no-data", "degraded-auth"}

# Exact imaplib token only: safe to scan inside successful run JSON without
# matching email subject lines.
DEGRADED_TOKEN = "AUTHENTICATIONFAILED"


def now() -> datetime:
    return datetime.now(timezone.utc)


def discover_workers() -> dict[str, float]:
    """Map worker name -> stale_after hours, from com.nia.*.plist files."""
    workers: dict[str, float] = {}
    for path in sorted(glob.glob(os.path.join(LAUNCH_DIR, "com.nia.*.plist"))):
        if path.endswith(".disabled") or "healthcheck" in path:
            continue
        try:
            with open(path, "rb") as f:
                pl = plistlib.load(f)
        except Exception:
            continue
        args = " ".join(pl.get("ProgramArguments", []))
        m = re.search(r"worker run ([a-z0-9][a-z0-9\-]*)", args)
        if not m:
            continue
        cal = pl.get("StartCalendarInterval", {})
        entries = cal if isinstance(cal, list) else [cal]
        if any("Hour" not in e for e in entries):
            interval_h = 1.0
        else:
            interval_h = 24.0 / max(1, len(entries))
        workers[m.group(1)] = interval_h * STALE_MULTIPLIER + 0.5
    return workers


def load_runs(worker: str) -> list[dict]:
    runs = []
    for f in glob.glob(os.path.join(RUNS_DIR, worker, "*.json")):
        try:
            r = json.load(open(f))
        except Exception:
            continue
        if r.get("started_at") and not r.get("dry_run"):
            runs.append(r)
    runs.sort(key=lambda r: r["started_at"])
    return runs


def error_text(run: dict) -> str:
    parts = [run.get("error") or ""]
    for a in run.get("actions", []):
        parts.append(a.get("error") or "")
    return "\n".join(parts)


def classify(text: str) -> str:
    for name, rx in CLASS_PATTERNS:
        if rx.search(text):
            return name
    return "transient"


def evaluate(worker: str, stale_after_h: float) -> tuple[str, str] | None:
    """Return (condition_key, human_message) or None when healthy."""
    runs = load_runs(worker)
    if not runs:
        return (f"{worker}:no-data",
                f"{worker}: no runs recorded at all; is the job loaded?")
    last = runs[-1]
    age_h = (now() - datetime.fromisoformat(last["started_at"])).total_seconds() / 3600
    if age_h > stale_after_h:
        return (f"{worker}:stale",
                f"{worker}: SILENT STOP, no run for {age_h:.1f}h "
                f"(expected every {stale_after_h / STALE_MULTIPLIER:.0f}h). "
                f"Check launchctl and the machine.")

    streak = 0
    for r in reversed(runs):
        if r.get("status") == "failed":
            streak += 1
        else:
            break
    if streak > 0:
        text = error_text(runs[-1])
        cls = classify(text)
        snippet = " ".join(text.split())[:140]
        if cls in IMMEDIATE or streak >= THRESHOLD:
            return (f"{worker}:failing:{cls}",
                    f"{worker}: {cls.upper()} failure, streak {streak}. {snippet}")
        return None  # transient, under budget: tolerated

    # Latest run succeeded: scan for credential failure hidden in a success.
    if DEGRADED_TOKEN in json.dumps(last):
        return (f"{worker}:degraded-auth",
                f"{worker}: run succeeds but a configured account is failing "
                f"auth ({DEGRADED_TOKEN}). Fix or remove the credential.")
    return None


def log_line(msg: str) -> None:
    os.makedirs(HEALTH_DIR, exist_ok=True)
    with open(ALERT_LOG, "a") as f:
        f.write(f"{now().isoformat(timespec='seconds')} {msg}\n")


def banner(title: str, body: str) -> None:
    if "banner" not in CHANNELS:
        return
    esc = lambda s: s.replace("\\", "").replace('"', "'")
    try:
        subprocess.run(
            ["osascript", "-e",
             f'display notification "{esc(body)}" with title "{esc(title)}"'],
            timeout=10, capture_output=True)
    except Exception as e:
        log_line(f"NOTIFY-ERROR banner: {e}")


def imessage(body: str) -> None:
    if "imessage" not in CHANNELS:
        return
    esc = body.replace("\\", "").replace('"', "'")
    script = (
        'tell application "Messages"\n'
        'set s to 1st account whose service type = iMessage\n'
        f'send "{esc}" to participant "{IMESSAGE_TO}" of s\n'
        'end tell')
    try:
        r = subprocess.run(["osascript", "-e", script],
                           timeout=20, capture_output=True, text=True)
        if r.returncode != 0:
            log_line(f"NOTIFY-ERROR imessage: {r.stderr.strip()[:200]}")
    except Exception as e:
        log_line(f"NOTIFY-ERROR imessage: {e}")


def load_state() -> dict:
    try:
        return json.load(open(STATE_FILE))
    except Exception:
        return {}


def save_state(state: dict) -> None:
    os.makedirs(HEALTH_DIR, exist_ok=True)
    json.dump(state, open(STATE_FILE, "w"), indent=1)


def main() -> int:
    dry = "--dry-run" in sys.argv
    if "--test" in sys.argv:
        log_line("TEST channels requested")
        banner("nia health", "Test banner: watchdog is installed.")
        imessage("nia health watchdog: test message. Channel confirmed.")
        print("test sent (check alerts.log for channel errors)")
        return 0

    workers = discover_workers()
    if not workers:
        print("no scheduled workers discovered", file=sys.stderr)
        return 1

    state = load_state()
    for worker, stale_after in sorted(workers.items()):
        result = evaluate(worker, stale_after)
        prev = state.get(worker)
        if dry:
            print(f"{worker:16} {'OK' if result is None else 'ALERT: ' + result[1]}")
            continue
        if result is None:
            if prev:
                log_line(f"RECOVERED worker={worker} was={prev['condition']}")
                banner("nia health: recovered", f"{worker} is healthy again.")
                state.pop(worker, None)
            continue
        condition, message = result
        realert = (prev and prev.get("condition") == condition and
                   (now() - datetime.fromisoformat(prev["alerted_at"]))
                   > timedelta(hours=REALERT_HOURS))
        if prev and prev.get("condition") == condition and not realert:
            continue  # already alerted for this condition
        log_line(f"ALERT {message}")
        banner("nia health: escalation", message)
        kind = condition.split(":")[-1]
        if kind in IMMEDIATE:
            imessage(f"nia health: {message}")
        state[worker] = {"condition": condition,
                         "since": prev["since"] if prev and prev.get("condition") == condition else now().isoformat(timespec="seconds"),
                         "alerted_at": now().isoformat(timespec="seconds")}
    if not dry:
        save_state(state)
    return 0


if __name__ == "__main__":
    sys.exit(main())

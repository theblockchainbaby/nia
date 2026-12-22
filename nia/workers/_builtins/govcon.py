"""Government-contract solicitation scanner. Zero LLM, zero judgment step.

Pulls open solicitations from SBIR.gov's public API (the federal aggregator
that mirrors DoD/DARPA/NSF/NIH/etc. topics), keyword-matches titles and
topic text against a configured interest list, and reports only what's new
since the last run via a small state file.

Known limitation, stated plainly rather than silently: SBIR.gov's API caps
at 50 rows per request and this builtin does not paginate past that. DSIP
and the DARPA topics portal are JS-rendered and are NOT scraped here — they
blocked plain HTTP fetches during development. If SBIR.gov's mirror lags a
particular agency's own portal, this worker will miss it. Treat matches as
a useful net, not a complete one.
"""
from __future__ import annotations

import json
import os
import urllib.error
import urllib.request
from datetime import datetime, timezone

API_URL = "https://api.www.sbir.gov/public/api/solicitations"

DEFAULT_KEYWORDS = [
    "artificial intelligence", "machine learning", " ai ", "ai-driven", "ai-enabled",
    "autonomy", "autonomous", "trusted ai", "trustworthy ai",
    "capability", "runtime", "formal method", "verification", "assured autonomy",
    "agent", "agentic",
    "logistics", "supply chain", "contested logistics", "in-transit visibility",
    "digital thread", "decision intelligence",
    "command and control", "c2 ",
]


def _fetch_open_solicitations(timeout: int = 20) -> list[dict]:
    req = urllib.request.Request(
        f"{API_URL}?open=1&rows=50",
        headers={"User-Agent": "nia-govcon-monitor/0.1 (personal automation)"},
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        raw = resp.read()
    data = json.loads(raw)
    return data if isinstance(data, list) else data.get("results", [])


def _matches(sol: dict, keywords: list[str]) -> bool:
    title = (sol.get("solicitation_title") or "").lower()
    topics = sol.get("solicitation_topics") or []
    topic_text = " ".join(
        (t.get("topic_title", "") if isinstance(t, dict) else str(t)) for t in topics
    ).lower()
    haystack = f" {title} {topic_text} "
    return any(kw in haystack for kw in keywords)


def scan_solicitations(*, inputs: dict, context: dict) -> dict:
    """Scan for open solicitations matching a keyword list; report only new ones.

    Inputs:
      keywords: list[str] (default DEFAULT_KEYWORDS above), matched case-insensitive
      state_file: path to a JSON file tracking previously-seen solicitation numbers
                  (default ~/.nia/govcon_seen.json)

    Returns:
      {
        "fetched_count": int,          # total open solicitations pulled this run
        "matched_count": int,          # how many matched the keyword list
        "new_matches": [{title, agency, branch, close_date, url, solicitation_number}],
        "error": str | None,
      }

    On a dry-run, returns representative mock data and never hits the
    network or touches the state file.
    """
    if context.get("dry_run"):
        return {
            "fetched_count": 12,
            "matched_count": 2,
            "new_matches": [
                {
                    "solicitation_number": "EXAMPLE26.1",
                    "title": "Example AI Agent Autonomy Topic",
                    "agency": "DOD",
                    "branch": "Air Force",
                    "close_date": "2026-12-31",
                    "url": "https://www.sbir.gov/node/000000",
                },
            ],
            "error": None,
            "dry_run": True,
        }

    keywords = [k.lower() for k in (inputs.get("keywords") or DEFAULT_KEYWORDS)]
    state_path = os.path.expanduser(inputs.get("state_file", "~/.nia/govcon_seen.json"))

    try:
        seen: set[str] = set()
        if os.path.exists(state_path):
            with open(state_path) as f:
                seen = set(json.load(f).get("seen", []))
    except Exception:
        seen = set()

    try:
        solicitations = _fetch_open_solicitations()
    except (urllib.error.URLError, urllib.error.HTTPError, TimeoutError, ValueError) as e:
        return {"fetched_count": 0, "matched_count": 0, "new_matches": [], "error": str(e)}

    matched = [s for s in solicitations if _matches(s, keywords)]

    new_matches = []
    for s in matched:
        num = s.get("solicitation_number") or s.get("solicitation_title", "")
        if num in seen:
            continue
        seen.add(num)
        new_matches.append({
            "solicitation_number": num,
            "title": s.get("solicitation_title", ""),
            "agency": s.get("agency", ""),
            "branch": s.get("branch", ""),
            "close_date": s.get("close_date", ""),
            "url": s.get("sbir_solicitation_link") or s.get("solicitation_agency_url", ""),
        })

    try:
        os.makedirs(os.path.dirname(state_path), exist_ok=True)
        with open(state_path, "w") as f:
            json.dump({"seen": sorted(seen), "updated": datetime.now(timezone.utc).isoformat()}, f)
    except Exception:
        pass  # dedup state is best-effort; a lost write just means one repeat digest

    return {
        "fetched_count": len(solicitations),
        "matched_count": len(matched),
        "new_matches": new_matches,
        "error": None,
    }


def format_digest(*, inputs: dict, context: dict) -> dict:
    """Render scan_solicitations' output into a plain-text email body."""
    scan = inputs.get("scan") or {}
    new_matches = scan.get("new_matches") or []

    if scan.get("error"):
        body = f"GovCon monitor could not reach SBIR.gov this run: {scan['error']}"
    elif not new_matches:
        body = (
            f"No new matching solicitations this week "
            f"({scan.get('fetched_count', 0)} open, {scan.get('matched_count', 0)} matched keywords, "
            f"none new since last run)."
        )
    else:
        lines = [
            f"{len(new_matches)} new matching solicitation(s) "
            f"(of {scan.get('matched_count', 0)} keyword matches, {scan.get('fetched_count', 0)} open total):",
            "",
        ]
        for m in new_matches:
            lines.append(f"- {m['title']} [{m['agency']} {m['branch']}]".rstrip())
            lines.append(f"  Closes: {m['close_date'] or 'n/a'} | {m['url']}")
            lines.append("")
        lines.append(
            "Reminder: this pulls from SBIR.gov's aggregator only. DSIP and DARPA's own "
            "topics portal are not scraped (JS-rendered, blocked plain fetches) — cross-check "
            "directly if nothing here looks right."
        )
        body = "\n".join(lines)

    return {"body": body, "has_new": bool(new_matches) and not scan.get("error")}

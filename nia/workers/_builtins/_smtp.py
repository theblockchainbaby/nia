"""Thin SMTP helper used by email-related builtins.

Account dict shape (same accounts.yaml as _imap.py):
  {"user": "...", "pass": "...", "server": "...", ...}

IMAP server implies the provider; SMTP host/port default to Gmail's
since every account in this project is Gmail. Override per-account with
"smtp_server"/"smtp_port" if that ever stops being true.

stdlib-only: smtplib, email.mime.text.
"""
from __future__ import annotations

import smtplib
from email.mime.text import MIMEText


def send_plain(account: dict, *, to: str, subject: str, body: str, timeout: int = 25) -> None:
    msg = MIMEText(body, "plain", "utf-8")
    msg["Subject"] = subject
    msg["From"] = account["user"]
    msg["To"] = to

    host = account.get("smtp_server", "smtp.gmail.com")
    port = int(account.get("smtp_port", 587))

    with smtplib.SMTP(host, port, timeout=timeout) as s:
        s.starttls()
        s.login(account["user"], account["pass"])
        s.sendmail(account["user"], [to], msg.as_string())

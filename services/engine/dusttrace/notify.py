"""Send new alerts to phones over free channels (PRD F11; issue #92).

WhatsApp Business and SMS gateways charge per message, so the prototype uses two free ones:
- ntfy.sh push (the free ntfy app on Android, iOS or the web). No account; set DUSTTRACE_NTFY_TOPIC to a
  hard-to-guess name. Anyone who knows it can subscribe, so messages carry only what the console's alerts
  already say about sites and public places.
- A Telegram bot: TELEGRAM_BOT_TOKEN from @BotFather and TELEGRAM_CHAT_ID of the officer or a group.

Each alert goes once a day per place and channel, at most a few per run, most severe first. A failed send is
recorded and retried next run; it never stops the run. Tokens stay out of logs, errors and the database.
"""

from __future__ import annotations

import logging
import os
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date

import httpx
import pandas as pd

from .alerts import SEVERITY, Alert

log = logging.getLogger("dusttrace")

NTFY_URL = "https://ntfy.sh/"
TELEGRAM_URL = "https://api.telegram.org"
MAX_PER_RUN = 5
PRIORITY = {"node": 5, "critical": 5, "action": 4, "receptor": 4, "sensor": 3}  # ntfy: 5 urgent … 3 default


class SendError(Exception):
    """A channel refused or failed a message. The text never carries a token."""


@dataclass
class Channel:
    name: str
    label: str  # stored with each delivery and shown on the console; never a secret
    send: Callable[[httpx.Client, dict], None]


def _check(r: httpx.Response, name: str) -> None:
    if r.status_code >= 400:
        raise SendError(f"{name} answered {r.status_code}")


def _ntfy(topic: str) -> Channel:
    def send(client: httpx.Client, msg: dict) -> None:
        body = {"topic": topic, "title": msg["title"], "message": msg["body"], "priority": msg["priority"],
                "tags": ["warning"]}
        if msg.get("click"):
            body["click"] = msg["click"]
        try:
            _check(client.post(NTFY_URL, json=body, timeout=20), "ntfy")
        except httpx.HTTPError as e:
            raise SendError(f"ntfy unreachable ({type(e).__name__})") from None
    return Channel("ntfy", f"ntfy:{topic}", send)


def _telegram(token: str, chat: str) -> Channel:
    def send(client: httpx.Client, msg: dict) -> None:
        text = f"{msg['title']}\n{msg['body']}" + (f"\n{msg['click']}" if msg.get("click") else "")
        quiet = [logging.getLogger(n) for n in ("httpx", "httpcore")]  # they log the URL, and so the token
        levels = [q.level for q in quiet]
        for q in quiet:
            q.setLevel(logging.WARNING)
        try:
            r = client.post(f"{TELEGRAM_URL}/bot{token}/sendMessage", json={"chat_id": chat, "text": text}, timeout=20)
        except httpx.HTTPError as e:  # the exception text can hold the URL, and so the token
            raise SendError(f"telegram unreachable ({type(e).__name__})") from None
        finally:
            for q, lv in zip(quiet, levels):
                q.setLevel(lv)
        _check(r, "telegram")
    return Channel("telegram", "telegram", send)


def channels(env=None) -> list[Channel]:
    env = os.environ if env is None else env
    out = []
    if env.get("DUSTTRACE_NTFY_TOPIC"):
        out.append(_ntfy(env["DUSTTRACE_NTFY_TOPIC"].strip()))
    if env.get("TELEGRAM_BOT_TOKEN") and env.get("TELEGRAM_CHAT_ID"):
        out.append(_telegram(env["TELEGRAM_BOT_TOKEN"].strip(), env["TELEGRAM_CHAT_ID"].strip()))
    return out


def key(a: Alert, ward: str, today: date) -> str:
    return f"{ward}|{a.kind}|{a.site_id or a.node_id or ''}|{today.isoformat()}"


def pick(rows: list[Alert], sent: set[str], ward: str, today: date, limit: int = MAX_PER_RUN) -> list[tuple[str, Alert]]:
    """The alerts to send now: one per key, most severe first, skipping keys already sent, at most `limit`."""
    out, seen = [], set(sent)
    for a in sorted(rows, key=lambda a: SEVERITY.index(a.kind)):
        k = key(a, ward, today)
        if k in seen:
            continue
        seen.add(k)
        out.append((k, a))
    return out[:limit]


def message(a: Alert, demo: bool, console_url: str | None = None) -> dict:
    title = ("Demo site · " if demo else "") + a.title
    click = None
    if console_url:
        base = console_url.rstrip("/")
        click = f"{base}/cases" if a.case_id else f"{base}/sites/{a.site_id}" if a.site_id else base
    return {"title": title, "body": a.action, "priority": PRIORITY.get(a.kind, 3), "click": click}


def ist_today() -> date:
    return (pd.Timestamp.now(tz="UTC") + pd.Timedelta(hours=5.5)).date()


def deliver(conn, ward: str, rows: list[Alert], client: httpx.Client | None = None, env=None,
            today: date | None = None, limit: int = MAX_PER_RUN) -> dict:
    """Send this run's new alerts on every configured channel. Returns counts; never raises for a send."""
    env = os.environ if env is None else env
    chans = channels(env)
    counts = {"sent": 0, "failed": 0}
    if not chans or not rows:
        return counts
    today = today or ist_today()
    demo = {r[0] for r in conn.execute("select id from sites where ward_id=%s and demo", (ward,)).fetchall()}
    own = client is None
    client = client or httpx.Client(headers={"User-Agent": "DustTrace/1.0 (ward dust alerts)"})
    try:
        for ch in chans:
            done = {r[0] for r in conn.execute(
                "select key from alert_deliveries where channel=%s and ward_id=%s and ok", (ch.label, ward)).fetchall()}
            for k, a in pick(rows, done, ward, today, limit):
                try:
                    ch.send(client, message(a, a.site_id in demo, env.get("DUSTTRACE_CONSOLE_URL")))
                    ok, detail = True, None
                except SendError as e:
                    ok, detail = False, str(e)
                    log.warning("alert not sent on %s: %s", ch.name, e)
                conn.execute("""insert into alert_deliveries (key, channel, ward_id, title, ok, detail)
                                values (%s,%s,%s,%s,%s,%s)
                                on conflict (key, channel) do update
                                  set ok=excluded.ok, detail=excluded.detail, title=excluded.title,
                                      tries=alert_deliveries.tries + 1, at=now()""",
                             (k, ch.label, ward, a.title, ok, detail))
                counts["sent" if ok else "failed"] += 1
        conn.commit()
    finally:
        if own:
            client.close()
    return counts


def test_message(env=None) -> list[str]:
    """Send one test message on every configured channel; returns a line per channel."""
    out = []
    with httpx.Client(headers={"User-Agent": "DustTrace/1.0 (ward dust alerts)"}) as client:
        for ch in channels(env):
            try:
                ch.send(client, {"title": "DustTrace test alert", "body": "Alerts from the hourly run will arrive here.",
                                 "priority": 3, "click": None})
                out.append(f"{ch.label}: sent")
            except SendError as e:
                out.append(f"{ch.label}: failed ({e})")
    return out or ["no channel set: DUSTTRACE_NTFY_TOPIC, or TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID"]

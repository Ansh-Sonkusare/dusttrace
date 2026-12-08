"""Plain-language case explanations written by Claude (PRD F12; issue #93).

The Dust Response Agent decides by rules D1-D10 (`agent.py`); this only puts one decision into words for a ward
officer. Claude gets the case file (`case_file()`, the same JSON the console exports) and whether the site is a
demo site, nothing else, and must use only those facts. A case is explained again only when its decision changes
(`fingerprint`), and at most a few a run, so the cost stays small. Without ANTHROPIC_API_KEY, or on any error or
refusal, nothing is written and the run carries on.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os

log = logging.getLogger("dusttrace")

MODEL = "claude-opus-5-5"
MAX_PER_RUN = 5
PARTS = ("headline", "what_happened", "likely_cause", "done_so_far", "needs_you")

SYSTEM = """You write case notes for a ward officer of the Brihanmumbai Municipal Corporation who has two minutes \
to read them. Each note explains one construction-dust case that DustTrace's Dust Response Agent opened and \
decided under its rules D1-D10. You get the case file as JSON and whether the site is a demo site.

Use only the facts in the JSON. If something isn't there, leave it out; never guess a number, a time, a name or \
a reply. Plain English, short sentences, no codes: say "mud carried onto the road by trucks", not \
"truck_trackout"; "the chance PM10 goes above 100 µg/m³", not "P(PM10 > 100)"; name a rule only in brackets \
after the plain words, like "(rule D2)". Give times as written in the file (they are IST). Say how sure the \
cause is from its probability (about 40% is "most likely, but not certain").

Keep the agent's limits: enforcement never rests on one signal; nothing is assumed from a site that hasn't \
replied; a stop-work order is only ever a recommendation to the senior officer, never an order. If the site is a \
demo site, start what_happened with "Demo site at an approximate position:".

Fill five fields, each one to three sentences:
- headline: one line, under 15 words, what matters most now.
- what_happened: the trigger and what the forecast or readings showed.
- likely_cause: the top causes and how sure.
- done_so_far: actions taken or sent, who they went to, and their status.
- needs_you: what the officer has to approve, decide or check, or "Nothing right now." if nothing waits on them."""

SCHEMA = {
    "type": "object",
    "properties": {k: {"type": "string"} for k in PARTS},
    "required": list(PARTS),
    "additionalProperties": False,
}


def client_from_env(env=None):
    env = os.environ if env is None else env
    if not env.get("ANTHROPIC_API_KEY"):
        return None
    import anthropic  # only the hourly job with a key needs the SDK

    return anthropic.Anthropic(api_key=env["ANTHROPIC_API_KEY"], timeout=120.0)


def fingerprint(case: dict) -> str:
    """What the decision is, without the times that move every run: trigger type, state, causes at about their
    chance (one decimal), and each action with its rule and status."""
    acts = case.get("next_best_actions") or {}
    key = {
        "trigger": (case.get("trigger") or {}).get("type"),
        "state": [s.get("state") for s in case.get("state_history") or []][-1:],
        "causes": [(h["cause"], round(h["p"], 1)) for h in case.get("cause_hypotheses") or []][:3],
        "actions": sorted((stage, a.get("action"), a.get("rule"), a.get("status"))
                          for stage in ("initial", "final") for a in acts.get(stage) or []),
        "stop": case.get("stop_reason"),
    }
    return hashlib.sha256(json.dumps(key, sort_keys=True, default=str).encode()).hexdigest()[:16]


def explain(client, case: dict, demo: bool) -> dict | None:
    """Ask Claude for the five parts; None on a refusal, a malformed reply or any API error."""
    facts = json.dumps({"demo_site": demo, "case": case}, ensure_ascii=False)
    try:
        r = client.beta.messages.create(
            model=MODEL,
            max_tokens=4000,
            system=SYSTEM,
            messages=[{"role": "user", "content": "Explain this case.\n" + facts}],
            output_config={"effort": "low", "format": {"type": "json_schema", "schema": SCHEMA}},
            betas=["server-side-fallback-2026-07-01"],
            fallbacks="default",
        )
    except Exception as e:  # noqa: BLE001 - any SDK or network error: the run goes on without an explanation
        log.warning("case %s not explained: %s", case.get("case_id"), type(e).__name__)
        return None
    if r.stop_reason != "end_turn":
        log.warning("case %s not explained: stopped on %s", case.get("case_id"), r.stop_reason)
        return None
    try:
        text = json.loads(next(b.text for b in r.content if b.type == "text"))
    except (StopIteration, ValueError):
        return None
    if not isinstance(text, dict) or any(not isinstance(text.get(k), str) or not text[k].strip() for k in PARTS):
        return None
    return {"text": {k: text[k].strip() for k in PARTS}, "model": r.model}


def explain_cases(conn, ward_id: str, client, limit: int = MAX_PER_RUN) -> dict:
    """Explain the ward's open cases whose decision changed since their last explanation, newest first."""
    counts = {"written": 0, "failed": 0}
    if client is None:
        return counts
    rows = conn.execute("""
        select c.id, s.demo, case_file(c.id), e.fingerprint
          from cases c join sites s on s.id = c.site_id
          left join case_explanations e on e.case_id = c.id
         where s.ward_id = %s and c.closed_at is null
         order by c.updated_at desc, c.id desc""", (ward_id,)).fetchall()
    for case_id, demo, case, old in rows:
        if counts["written"] + counts["failed"] >= limit:
            break
        fp = fingerprint(case)
        if fp == old:
            continue
        got = explain(client, case, bool(demo))
        if got is None:
            counts["failed"] += 1
            continue
        conn.execute("""insert into case_explanations (case_id, text, model, fingerprint) values (%s,%s,%s,%s)
                        on conflict (case_id) do update set text=excluded.text, model=excluded.model,
                          fingerprint=excluded.fingerprint, at=now()""",
                     (case_id, json.dumps(got["text"], ensure_ascii=False), got["model"], fp))
        conn.commit()
        counts["written"] += 1
    return counts

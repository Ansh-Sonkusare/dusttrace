"""The case file (PRD F12, "Example case file"): one case in the PRD's shape, plus its state history, every
action's rule, route and status, the photo replies and the fix checks. Postgres builds it (`case_file()`,
migration 0027), so `dusttrace case-file` and the console's export give the same file. Times are IST."""

from __future__ import annotations

import re

from .agent import CATALOG, CAUSES

PRD_KEYS = ("case_id", "trigger", "site", "cause_hypotheses", "next_best_actions", "verification", "stop_reason")
TIME = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}(:\d{2})?\+05:30$")


def parse_id(text: str) -> int | None:
    """`142`, `0142` or `DT-KE-0142` -> 142."""
    m = re.fullmatch(r"(?:DT-[A-Z]{2}-)?0*(\d{1,15})", text.strip(), flags=re.IGNORECASE)
    return int(m.group(1)) if m else None


def export(conn, case_id: int) -> dict | None:
    return conn.execute("select case_file(%s)", (case_id,)).fetchone()[0]


def problems(doc: dict) -> list[str]:
    """Where a case file departs from the PRD's shape; empty when it matches."""
    out = [f"missing {k}" for k in PRD_KEYS + ("state_history",) if k not in doc]
    if out:
        return out
    if not re.fullmatch(r"DT-[A-Z]{2}-\d{4,}", str(doc["case_id"])):
        out.append("case_id is not DT-XX-0000")
    t = doc["trigger"]
    if not (isinstance(t, dict) and t.get("type") and isinstance(t.get("detail"), str) and TIME.match(str(t.get("as_of")))):
        out.append("trigger needs type, detail and an IST as_of")
    if not isinstance(doc["site"], str) or not doc["site"]:
        out.append("site is not a name")
    hyp = doc["cause_hypotheses"]
    if not hyp or any(h.get("cause") not in CAUSES or not 0 <= h.get("p", -1) <= 1 for h in hyp):
        out.append("cause_hypotheses need a known cause and p in 0-1 each")
    nba = doc["next_best_actions"]
    for phase in ("initial", "final"):
        for a in nba.get(phase) or []:
            if a.get("action") not in CATALOG or a.get("route") not in CATALOG[a["action"]][1] \
                    or not a.get("rule") or not a.get("reason"):
                out.append(f"{phase} action {a.get('action')} needs a catalog action, an allowed route, a rule and a reason")
    if not nba.get("initial") or not nba.get("final") or not isinstance(nba.get("what_changed"), str):
        out.append("next_best_actions needs initial, final and what_changed")
    if doc["verification"] is not None and not {"verdict", "window", "action"} <= set(doc["verification"]):
        out.append("verification needs an action, a window and a verdict")
    if not isinstance(doc["stop_reason"], str) or not doc["stop_reason"]:
        out.append("stop_reason is empty")
    times = [h.get("at", "") for h in doc["state_history"]]
    if not times or not all(TIME.match(x) for x in times) or times != sorted(times):
        out.append("state_history needs IST times in order")
    return out

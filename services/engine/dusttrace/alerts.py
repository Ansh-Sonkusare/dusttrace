"""Ward alerts (PRD F11): every alert carries an action, not just a reading.

Derived from each site's agent context and decision in a run. Alerts are logged, not sent, in the
prototype; the console shows them on the overview.
"""

from __future__ import annotations

from dataclasses import dataclass

import pandas as pd

from .agent import Decision, SiteContext

# A node alert is PM10 measured above 100 µg/m³ at a school or hospital in the last complete hour, so it leads; the others
# rest on forecasts, site monitors or audits.
SEVERITY = ["node", "critical", "action", "receptor", "sensor"]
NODE_ALERT_PM10 = 100.0  # µg/m³ in a DustTrace Node's last complete hour at a school or hospital


@dataclass
class SiteState:
    ctx: SiteContext
    decision: Decision | None
    case_id: int | None
    plan_accepted: bool   # the manager accepted today's plan
    avoid_now: bool       # the current hour is an Avoid hour for this site


@dataclass
class Alert:
    kind: str
    site_id: str | None
    case_id: int | None
    title: str
    action: str
    node_id: str | None = None


def _ist(ts) -> str:
    return (pd.Timestamp(ts) + pd.Timedelta(hours=5.5)).strftime("%H:%M")


def site_label(site_id: str, name: str) -> str:
    """Demo sites have one-letter codes worth showing; real sites (osm-…, sat-…) go by their name."""
    return f"{site_id} · {name}" if len(site_id) <= 3 else name


def derive(states: list[SiteState], nodes: list[dict] = ()) -> list[Alert]:
    """`nodes`: each DustTrace Node at a school or hospital with its last complete hour (`db.school_node_hours`)."""
    out: list[Alert] = []
    for n in nodes:
        if n["pm10"] > NODE_ALERT_PM10:  # measured at the place itself, whichever site it came from
            node = f" ({n['name']})" if n["name"] != n["place"] else ""
            out.append(Alert("node", None, None,
                             f"{n['place']}: PM10 {round(n['pm10'])} µg/m³ at its DustTrace Node{node} in the hour from "
                             f"{_ist(n['ts'])} IST",
                             f"Tell the {n['host_kind']} to close windows and run purifiers until the node reads "
                             f"{round(NODE_ALERT_PM10)} µg/m³ or less.", node_id=n["node_id"]))
    for s in states:
        c, d = s.ctx, s.decision
        if d is None:
            continue
        name = site_label(c.site_id, c.name)
        final = {a.action for a in d.final}  # under D10 nothing is asked of the site, so no alert asks it either
        if "SCHEDULE_MIST" in final and "forecast_spike" in d.triggers and not c.has_relay and not s.plan_accepted:
            out.append(Alert("critical", c.site_id, s.case_id,
                             f"{name}: spike from {_ist(min(c.spike_hours))} and no misting arranged",
                             "Call the site manager to accept the plan and start misting 90 min before."))
        if "TRIGGER_MIST_NOW" in final and c.sensor_hot_hours and s.avoid_now:
            out.append(Alert("action", c.site_id, s.case_id,
                             f"{name}: dusty work inside an Avoid window",
                             "Manager alerted to pause dusty work"
                             + (" and misting switched on remotely." if c.has_relay else " and switch on misting.")))
        if c.sensitive_avoid:
            places = sorted({n for _, n in c.sensitive_avoid})
            first = min(t for t, _ in c.sensitive_avoid)
            out.append(Alert("receptor", c.site_id, s.case_id,
                             f"{', '.join(places[:2])} downwind of {c.site_id if len(c.site_id) <= 3 else c.name} from {_ist(first)}",
                             "School or hospital told to close windows and run purifiers during the window."))
        if "sensor_audit" in d.triggers:
            out.append(Alert("sensor", c.site_id, s.case_id,
                             f"{name}: monitor not trusted ({round(c.trust)}/100)",
                             "Flagged for audit and added to the inspection list; its readings can't clear the site."))
    return sorted(out, key=lambda a: (SEVERITY.index(a.kind), a.site_id or "", a.node_id or ""))

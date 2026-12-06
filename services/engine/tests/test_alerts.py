import pandas as pd

from dusttrace import agent, alerts

NOW = pd.Timestamp("2026-11-12 12:30", tz="UTC")
SPIKE = [NOW + pd.Timedelta(hours=h) for h in (13, 14)]


def case(**kw):
    base = dict(site_id="A", name="Metro Line 7A excavation", activity="excavation", has_sensor=True,
                has_relay=True, trust=90.0, now=NOW)
    ctx = agent.SiteContext(**{**base, **kw})
    return alerts.SiteState(ctx=ctx, decision=agent.decide(ctx), case_id=42, plan_accepted=False, avoid_now=False)


def kinds(rows):
    return {a.kind for a in rows}


def test_spike_with_no_mitigation_is_critical():
    out = alerts.derive([case(has_relay=False, spike_hours=SPIKE, spike_receptors=["St. Xavier's School"])])
    crit = [a for a in out if a.kind == "critical"]
    assert crit and "no misting" in crit[0].title.lower() and crit[0].case_id == 42
    assert crit[0].action  # every alert carries an action


def test_spike_with_a_relay_is_not_critical():
    assert "critical" not in kinds(alerts.derive([case(spike_hours=SPIKE, spike_receptors=["School"])]))


def test_accepted_plan_counts_as_mitigation():
    s = case(has_relay=False, spike_hours=SPIKE, spike_receptors=["School"])
    s.plan_accepted = True
    assert "critical" not in kinds(alerts.derive([s]))


def test_dusty_work_inside_an_avoid_window_is_an_action_alert():
    s = case(sensor_hot_hours=1)
    s.avoid_now = True
    out = [a for a in alerts.derive([s]) if a.kind == "action"]
    assert out and "Avoid window" in out[0].title


def test_untrusted_sensor_and_school_downwind():
    out = alerts.derive([case(trust=30.0, sensitive_avoid=[(SPIKE[0], "St. Xavier's School")])])
    assert {"sensor", "receptor"} <= kinds(out)
    rec = next(a for a in out if a.kind == "receptor")
    assert "St. Xavier's School" in rec.title and "close windows" in rec.action.lower()


def test_quiet_site_raises_nothing_and_order_is_by_severity():
    assert alerts.derive([case()]) == []
    out = alerts.derive([case(trust=30.0, sensitive_avoid=[(SPIKE[0], "School")], has_relay=False,
                              spike_hours=SPIKE, spike_receptors=["School"])])
    assert [a.kind for a in out] == sorted([a.kind for a in out], key=alerts.SEVERITY.index)


def test_real_sites_are_named_not_shown_by_their_long_id():
    out = alerts.derive([case(site_id="osm-way-554967617", name="Metro Casting Yard", has_sensor=False,
                              sensor_known=False, has_relay=False, trust=None,
                              sensitive_avoid=[(SPIKE[0], "Marol Maternity Home")])])
    rec = next(a for a in out if a.kind == "receptor")
    assert rec.title.startswith("Marol Maternity Home downwind of Metro Casting Yard from")
    assert "osm-way" not in rec.title and rec.site_id == "osm-way-554967617"
    assert alerts.site_label("A", "Metro Line 7A excavation") == "A · Metro Line 7A excavation"


def test_no_site_alert_for_a_case_referred_under_d10():
    s = case(has_relay=False, sensor_hot_hours=1, spike_hours=SPIKE, spike_receptors=["School"], non_construction=True)
    s.avoid_now = True
    assert not {"critical", "action"} & kinds(alerts.derive([s]))  # nothing is asked of the site


# F11: a Node alert when PM rises at a school or hospital (issue #72).
def school_node(pm10, host_kind="school", place="St. Xavier's School", node_id="node-xavier", name="Xavier roof"):
    return {"node_id": node_id, "name": name, "place": place, "host_kind": host_kind, "ts": NOW.floor("h"), "pm10": pm10}


def test_a_school_node_above_100_is_one_node_alert_naming_the_place_the_reading_and_the_action():
    out = alerts.derive([], nodes=[school_node(146.4)])
    assert [a.kind for a in out] == ["node"]
    a = out[0]
    assert a.title == "St. Xavier's School: PM10 146 µg/m³ at its DustTrace Node (Xavier roof) in the hour from 17:30 IST"
    assert a.node_id == "node-xavier" and a.site_id is None and a.case_id is None
    assert "Tell the school to close windows and run purifiers" in a.action


def test_a_node_at_or_below_100_raises_no_alert():
    assert alerts.derive([], nodes=[school_node(100.0), school_node(62.0, node_id="node-b")]) == []


def test_a_hospital_node_tells_the_hospital():
    a = alerts.derive([], nodes=[school_node(131.0, host_kind="hospital", place="Holy Spirit Hospital", name="Holy Spirit Hospital")])[0]
    assert a.title.startswith("Holy Spirit Hospital: PM10 131 µg/m³ at its DustTrace Node in the hour") and "Tell the hospital" in a.action


def test_a_reading_measured_at_a_school_comes_first():
    s = case(has_relay=False, spike_hours=SPIKE, spike_receptors=["School"], sensor_hot_hours=1,
             sensitive_avoid=[(SPIKE[0], "School")])
    s.avoid_now = True
    out = alerts.derive([s], nodes=[school_node(150.0)])
    assert [a.kind for a in out] == ["node", "critical", "action", "receptor"]

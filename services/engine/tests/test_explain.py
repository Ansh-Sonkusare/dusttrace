"""Plain-language case explanations written by Claude (PRD F12; issue #93). No network: the client is faked."""

import json
from types import SimpleNamespace

from dusttrace import explain

CASE = {
    "case_id": "DT-KE-0018",
    "trigger": {"type": "forecast_spike", "as_of": "2026-11-23T18:30:00+05:30", "detail": "P(PM10 > 100) of 0.60 …"},
    "site": "Construction site (OSM way 1481731207)",
    "cause_hypotheses": [{"cause": "truck_trackout", "p": 0.421}, {"cause": "dry_excavation", "p": 0.211}],
    "next_best_actions": {"initial": [{"action": "SCHEDULE_MIST", "route": "site", "rule": "D2", "status": "sent",
                                       "created_at": "2026-12-07T21:47:49+05:30"}],
                          "final": []},
    "verification": {}, "stop_reason": None,
    "state_history": [{"state": "open", "at": "2026-12-07T21:47:49+05:30"}],
}
GOOD = {"headline": "Spike likely tomorrow afternoon", "what_happened": "a", "likely_cause": "b", "done_so_far": "c",
        "needs_you": "Nothing right now."}


class FakeClient:
    def __init__(self, reply=GOOD, stop="end_turn", error=None):
        self.calls, self.reply, self.stop, self.error = [], reply, stop, error
        self.beta = SimpleNamespace(messages=SimpleNamespace(create=self.create))

    def create(self, **kw):
        self.calls.append(kw)
        if self.error:
            raise self.error
        return SimpleNamespace(stop_reason=self.stop, model="claude-opus-5-5",
                               content=[SimpleNamespace(type="text", text=json.dumps(self.reply))])


def test_the_prompt_carries_only_the_case_file_and_whether_the_site_is_a_demo():
    c = FakeClient()
    explain.explain(c, CASE, demo=True)
    kw = c.calls[0]
    assert kw["model"] == "claude-opus-5-5"
    facts = json.loads(kw["messages"][0]["content"].split("\n", 1)[1])
    assert facts["demo_site"] is True and facts["case"]["case_id"] == "DT-KE-0018"
    assert "only" in kw["system"].lower() and "recommendation" in kw["system"]  # no invented facts; D9's limit kept


def test_a_good_reply_becomes_the_five_parts():
    out = explain.explain(FakeClient(), CASE, demo=False)
    assert out["text"] == GOOD and out["model"] == "claude-opus-5-5"


def test_a_refusal_or_a_bad_reply_gives_nothing():
    assert explain.explain(FakeClient(stop="refusal"), CASE, demo=False) is None
    assert explain.explain(FakeClient(reply={"headline": "x"}), CASE, demo=False) is None


def test_an_api_error_gives_nothing_and_does_not_raise():
    assert explain.explain(FakeClient(error=RuntimeError("boom")), CASE, demo=False) is None


def test_the_fingerprint_ignores_times_but_follows_the_decision():
    later = json.loads(json.dumps(CASE))
    later["trigger"]["as_of"] = "2026-11-23T19:30:00+05:30"
    later["next_best_actions"]["initial"][0]["created_at"] = "2026-12-08T00:00:00+05:30"
    assert explain.fingerprint(later) == explain.fingerprint(CASE)
    approved = json.loads(json.dumps(CASE))
    approved["next_best_actions"]["initial"][0]["status"] = "done"
    assert explain.fingerprint(approved) != explain.fingerprint(CASE)
    shifted = json.loads(json.dumps(CASE))
    shifted["cause_hypotheses"][0]["p"] = 0.43  # the same cause at about the same chance
    assert explain.fingerprint(shifted) == explain.fingerprint(CASE)


def test_no_key_means_no_client():
    assert explain.client_from_env({}) is None

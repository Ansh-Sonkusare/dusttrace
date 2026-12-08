"""Alerts sent to phones over free channels (issue #92): ntfy push and a Telegram bot."""

import json

import httpx
import pandas as pd

from dusttrace import alerts, notify

TODAY = pd.Timestamp("2026-12-08").date()


def alert(kind="critical", site="A", title="A · Metro: spike from 14:00 and no misting arranged", node=None):
    return alerts.Alert(kind, site, 7, title, "Call the site manager.", node_id=node)


def recorder(status=200):
    sent = []

    def handle(req: httpx.Request):
        sent.append(req)
        return httpx.Response(status, json={"ok": status == 200})
    return sent, httpx.Client(transport=httpx.MockTransport(handle))


def test_no_channel_without_settings():
    assert notify.channels({}) == []


def test_ntfy_needs_only_a_topic_and_telegram_needs_token_and_chat():
    names = [c.name for c in notify.channels({"DUSTTRACE_NTFY_TOPIC": "dt-kx9", "TELEGRAM_BOT_TOKEN": "123:abc"})]
    assert names == ["ntfy"]  # a token without a chat id can't send
    both = notify.channels({"DUSTTRACE_NTFY_TOPIC": "dt-kx9", "TELEGRAM_BOT_TOKEN": "123:abc", "TELEGRAM_CHAT_ID": "-100"})
    assert [c.name for c in both] == ["ntfy", "telegram"]


def test_the_ntfy_channel_label_names_its_topic_so_the_console_can_link_it_but_telegram_shows_no_secret():
    ntfy, tg = notify.channels({"DUSTTRACE_NTFY_TOPIC": "dt-kx9", "TELEGRAM_BOT_TOKEN": "123:abc", "TELEGRAM_CHAT_ID": "-100"})
    assert ntfy.label == "ntfy:dt-kx9"
    assert "123:abc" not in tg.label and "abc" not in tg.label


def test_each_alert_is_sent_once_a_day_per_place_critical_first_and_capped():
    rows = [alert("sensor", "B"), alert("critical", "A"), alert("receptor", "A"), alert("critical", "A")]
    picked = notify.pick(rows, sent=set(), ward="K-East", today=TODAY, limit=2)
    assert [a.kind for _, a in picked] == ["critical", "receptor"]  # the repeated critical alert goes once
    keys = [k for k, _ in picked]
    assert keys == ["K-East|critical|A|2026-12-08", "K-East|receptor|A|2026-12-08"]
    again = notify.pick(rows, sent=set(keys), ward="K-East", today=TODAY, limit=5)
    assert [a.kind for _, a in again] == ["sensor"]


def test_a_node_alert_is_keyed_by_its_node():
    (k, _), = notify.pick([alert("node", None, node="dtn-1")], sent=set(), ward="K-East", today=TODAY)
    assert k == "K-East|node|dtn-1|2026-12-08"


def test_a_demo_site_alert_says_so():
    assert notify.message(alert(), demo=True)["title"].startswith("Demo site · ")
    assert not notify.message(alert(), demo=False)["title"].startswith("Demo")


def test_ntfy_publishes_json_so_units_survive():
    sent, client = recorder()
    ch, = notify.channels({"DUSTTRACE_NTFY_TOPIC": "dt-kx9"})
    ch.send(client, notify.message(alert(title="School: PM10 140 µg/m³"), demo=False))
    body = json.loads(sent[0].content)
    assert str(sent[0].url) == "https://ntfy.sh/"
    assert body["topic"] == "dt-kx9" and "µg/m³" in body["title"] and body["message"] == "Call the site manager."
    assert body["priority"] == 5  # critical


def test_telegram_sends_to_the_chat():
    sent, client = recorder()
    _, tg = notify.channels({"DUSTTRACE_NTFY_TOPIC": "t", "TELEGRAM_BOT_TOKEN": "123:abc", "TELEGRAM_CHAT_ID": "-100"})
    tg.send(client, notify.message(alert(), demo=False))
    body = json.loads(sent[0].content)
    assert sent[0].url.path == "/bot123:abc/sendMessage" and body["chat_id"] == "-100"
    assert "Call the site manager." in body["text"]


def test_a_failed_send_raises_an_error_that_does_not_carry_the_token():
    _, client = recorder(status=401)
    _, tg = notify.channels({"DUSTTRACE_NTFY_TOPIC": "t", "TELEGRAM_BOT_TOKEN": "123:abc", "TELEGRAM_CHAT_ID": "-100"})
    try:
        tg.send(client, notify.message(alert(), demo=False))
    except notify.SendError as e:
        assert "abc" not in str(e) and "401" in str(e)
    else:
        raise AssertionError("a 401 must raise")


def test_the_telegram_token_never_reaches_the_log(caplog):
    # httpx logs every request URL at INFO, and a Telegram bot URL holds the token.
    import logging

    caplog.set_level(logging.DEBUG)
    _, client = recorder()
    _, tg = notify.channels({"DUSTTRACE_NTFY_TOPIC": "t", "TELEGRAM_BOT_TOKEN": "123:abc", "TELEGRAM_CHAT_ID": "-100"})
    tg.send(client, notify.message(alert(), demo=False))
    assert "123:abc" not in caplog.text

"""The forecast chain's wait (issue #83): GitHub drops most scheduled runs, so each run starts the next one."""
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

from dusttrace.clock import seconds_to_tick

ENGINE = Path(__file__).resolve().parents[1]
CLOCK = ENGINE / "dusttrace" / "clock.py"
FORECAST = ENGINE.parents[1] / ".github" / "workflows" / "forecast.yml"


def at(h, m, s=0):
    return datetime(2026, 12, 7, h, m, s, tzinfo=timezone.utc).timestamp()


def test_a_run_that_ends_at_25_past_waits_for_17_past_the_next_hour():
    assert seconds_to_tick(at(10, 25)) == 52 * 60


def test_a_run_that_ends_just_before_the_tick_skips_to_the_hour_after():
    assert seconds_to_tick(at(10, 10)) == 67 * 60  # 7 min would put two runs on top of each other


def test_ending_on_the_tick_waits_a_full_hour():
    assert seconds_to_tick(at(10, 17)) == 3600


def test_every_second_of_the_hour_lands_on_the_tick_at_least_the_gap_away():
    start = at(10, 0)
    for s in range(3600):
        wait = seconds_to_tick(start + s)
        assert 20 * 60 <= wait < 80 * 60
        landed = datetime.fromtimestamp(start + s + wait, timezone.utc)
        assert (landed.minute, landed.second) == (17, 0)


def test_the_tick_minute_and_gap_can_be_set():
    assert seconds_to_tick(at(10, 0), minute=7, min_gap=0) == 7 * 60
    assert seconds_to_tick(at(10, 0), minute=7, min_gap=10 * 60) == 67 * 60


def test_the_workflow_runs_the_file_with_a_bare_python_before_any_install():
    out = subprocess.run([sys.executable, "-I", str(CLOCK), "--minute", "17"], capture_output=True, text=True, check=True)
    assert 20 * 60 <= int(out.stdout) < 80 * 60
    assert "dusttrace/clock.py" in FORECAST.read_text()

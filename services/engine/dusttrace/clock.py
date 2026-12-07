"""When the next forecast run is due (issue #83).

GitHub drops most of this repository's scheduled runs (3-4 a day of 24), so each forecast run waits for the
next tick and starts the one after it. Standard library only: the workflow's wait job runs this file with the
runner's own python3, before any install.
"""
import argparse
import time


def seconds_to_tick(now: float, minute: int = 17, min_gap: int = 20 * 60) -> int:
    """Seconds from `now` (Unix time) to the next hh:`minute`:00 that is at least `min_gap` seconds away."""
    wait = (minute * 60 - int(now)) % 3600
    while wait < min_gap:
        wait += 3600
    return wait


if __name__ == "__main__":
    p = argparse.ArgumentParser(description="Print the seconds until the next forecast tick.")
    p.add_argument("--minute", type=int, default=17, help="minute past the hour (UTC)")
    p.add_argument("--min-gap", type=int, default=20 * 60, help="never sooner than this many seconds")
    a = p.parse_args()
    print(seconds_to_tick(time.time(), a.minute, a.min_gap))

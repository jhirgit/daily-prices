#!/usr/bin/env python3
"""fallback_guard.py -- should a late GitHub delivery of the close job do any work?

The cron-dispatch Worker dispatches the 22:00 UTC close. GitHub's own cron is the
fallback, and GitHub delivers it anywhere from minutes to a day late (between
2026-12-01 and 2026-12-16: 03:25 to 21:22 UTC). Whatever the hour, it stands for the
most recent 22:00 UTC slot, so the question is whether data/latest.json already
carries that slot's session. It used to guess the session from the hour and demand a
file under 8 hours old: every delivery after about 06:00 UTC then repeated the whole
job, and one at 15:56 UTC published a partial bar.

    python3 fallback_guard.py >> "$GITHUB_OUTPUT"     # prints run=true or run=false

Stdlib only: it runs before the workflow installs anything. Anything unreadable
means run=true; a repeated job is cheaper than a missing close.
"""
import datetime as dt
import json
import os
import sys

from home import is_session, prev_session, session_close_utc

HERE = os.path.dirname(os.path.abspath(__file__))
SLOT_UTC = dt.time(22)          # daily-prices.yml's cron; past 16:15 ET in both seasons


def due_session(now):
    """The US session the most recent 22:00 UTC slot at or before `now` was for."""
    d = now.date() if now.time() >= SLOT_UTC else now.date() - dt.timedelta(days=1)
    return d if is_session(d) else prev_session(d)


def decide(latest, now):
    """(run?, one-line reason) from latest.json's content."""
    due = due_session(now)
    session, gen = latest.get("session") or "", latest.get("generated_at") or ""
    # The session date alone is not enough: a file written before that session closed
    # cannot hold its settled close.
    after_close = bool(gen) and dt.datetime.fromisoformat(gen.replace("Z", "+00:00")) >= session_close_utc(due)
    covered = session >= due.isoformat() and after_close
    return not covered, "due=%s session=%s generated_at=%s -> %s" % (due, session, gen, "SKIP" if covered else "RUN")


def main(path=os.path.join(HERE, "data", "latest.json"), now=None):
    try:
        with open(path, encoding="utf-8") as fh:
            run, why = decide(json.load(fh), now or dt.datetime.now(dt.timezone.utc))
    except Exception as e:  # noqa: BLE001
        run, why = True, "latest.json unusable (%s) -> RUN" % type(e).__name__
    print("run=%s" % ("true" if run else "false"))
    print(why, file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())

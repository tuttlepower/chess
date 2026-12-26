"""Add recent Lichess puzzle results to data/puzzles.json.

Lichess only publishes the last few active days, so each run adds to what
earlier runs saved.
"""
import json
from datetime import datetime, timezone
from pathlib import Path

import requests

from runner import TIMEOUT, USER_AGENT, USERNAME

ACTIVITY_URL = f"https://lichess.org/api/user/{USERNAME}/activity"
OUTPUT = Path(__file__).with_name("data") / "puzzles.json"


def fetch_days():
    """Return {date: [solved, failed]} for recent days with puzzles."""
    response = requests.get(
        ACTIVITY_URL, headers={"User-Agent": USER_AGENT}, timeout=TIMEOUT
    )
    response.raise_for_status()
    days = {}
    for entry in response.json():
        if "puzzles" in entry:
            start = datetime.fromtimestamp(entry["interval"]["start"] / 1000, timezone.utc)
            score = entry["puzzles"]["score"]
            days[start.date().isoformat()] = [score["win"], score["loss"]]
    return days


def main():
    saved = json.loads(OUTPUT.read_text(encoding="utf-8")) if OUTPUT.exists() else {}
    # Newer counts win, since the last run may have caught a day half done.
    days = sorted({**saved, **fetch_days()}.items())
    lines = ",\n".join(f"{json.dumps(day)}: {json.dumps(counts)}" for day, counts in days)
    OUTPUT.parent.mkdir(exist_ok=True)
    OUTPUT.write_text(f"{{\n{lines}\n}}\n", encoding="utf-8")
    print(f"Saved {len(days)} days of puzzles, {len(days) - len(saved)} new")


if __name__ == "__main__":
    main()

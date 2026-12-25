"""Sync finished Lichess games into the Supabase `games` table."""
import os
import re
from datetime import datetime, timedelta, timezone

import requests
from dotenv import load_dotenv
from supabase import Client, create_client

USERNAME = "TuttlePower"
EXPORT_URL = f"https://lichess.org/api/games/user/{USERNAME}"
BATCH_SIZE = 200
# Re-read a little before the newest stored game. Duplicates are ignored.
OVERLAP = timedelta(days=1)

HEADER_RE = re.compile(r'^\[(\w+) "(.*)"\]$')


def to_int(value):
    """Parse a PGN number; absent or unknown ("?") values become None."""
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def to_date(value):
    """Convert a PGN date (2026.07.21) to ISO; unknown dates become None."""
    if not value or "?" in value:
        return None
    return value.replace(".", "-")


def split_games(lines):
    """Yield the lines of each game from an iterable of PGN lines."""
    game = []
    for line in lines:
        line = line.strip()
        if line.startswith("[Event ") and game:
            yield game
            game = []
        if line:
            game.append(line)
    if game:
        yield game


def parse_game(lines):
    headers = {}
    moves = []
    for line in lines:
        match = HEADER_RE.match(line)
        if match and not moves:
            headers[match.group(1).lower()] = match.group(2)
        else:
            moves.append(line)

    if not headers.get("site"):
        # E.g. an HTML error page: fail rather than store junk.
        raise ValueError(f"Not a Lichess PGN game: {lines[0][:100]!r}")

    move_text = " ".join(moves)
    return {
        "event": headers.get("event", ""),
        # Lichess now writes /game/<id>; stored rows use /<id>.
        "site": headers["site"].replace("lichess.org/game/", "lichess.org/"),
        "date": to_date(headers.get("date")),
        "white": headers.get("white", ""),
        "black": headers.get("black", ""),
        "result": headers.get("result", ""),
        "utc_date": to_date(headers.get("utcdate")),
        "utc_time": headers.get("utctime") or None,
        "white_elo": to_int(headers.get("whiteelo")),
        "black_elo": to_int(headers.get("blackelo")),
        "white_rating_diff": to_int(headers.get("whiteratingdiff")),
        "black_rating_diff": to_int(headers.get("blackratingdiff")),
        "variant": headers.get("variant", ""),
        "time_control": headers.get("timecontrol", ""),
        "eco": headers.get("eco", ""),
        "termination": headers.get("termination", ""),
        "opening_name": headers.get("opening", ""),
        # Token-based approximation, kept consistent with existing rows.
        "move_count": len(move_text.split()) // 2,
        "checkmate": "#" in move_text,
        "pgn": move_text,
    }


def get_latest_game_time(supabase):
    """Return the UTC start time of the newest stored game, or None."""
    rows = (
        supabase.table("games")
        .select("utc_date,utc_time")
        .not_.is_("utc_date", "null")
        .not_.is_("utc_time", "null")
        .order("utc_date", desc=True)
        .order("utc_time", desc=True)
        .limit(1)
        .execute()
        .data
    )
    if not rows:
        return None
    started = datetime.fromisoformat(f"{rows[0]['utc_date']}T{rows[0]['utc_time']}")
    return started.replace(tzinfo=timezone.utc)


def fetch_games(since):
    """Stream parsed games, oldest first, so an interrupted run can resume."""
    params = {"sort": "dateAsc", "opening": "true"}
    if since:
        params["since"] = int(since.timestamp() * 1000)
    with requests.get(
        EXPORT_URL,
        params=params,
        headers={
            "Accept": "application/x-chess-pgn",
            # Lichess answers 404 to generic clients such as python-requests.
            "User-Agent": "lichess-supabase-sync",
        },
        stream=True,
        timeout=(10, 60),
    ) as response:
        response.raise_for_status()
        response.encoding = "utf-8"
        for lines in split_games(response.iter_lines(decode_unicode=True)):
            yield parse_game(lines)


def save_games(supabase, games):
    """Insert games not already stored; return how many were new."""
    response = (
        supabase.table("games")
        .upsert(games, on_conflict="site", ignore_duplicates=True)
        .execute()
    )
    return len(response.data)


def sync(supabase):
    latest = get_latest_game_time(supabase)
    print(f"Newest stored game: {latest}")

    fetched = added = 0
    batch = []
    for game in fetch_games(latest - OVERLAP if latest else None):
        fetched += 1
        batch.append(game)
        if len(batch) == BATCH_SIZE:
            added += save_games(supabase, batch)
            batch = []
    if batch:
        added += save_games(supabase, batch)
    print(f"Fetched {fetched} games, added {added} new")


def main():
    load_dotenv()
    supabase: Client = create_client(
        os.environ["SUPABASE_URL"], os.environ["SUPABASE_KEY"]
    )
    sync(supabase)


if __name__ == "__main__":
    main()

"""Copy new finished Lichess games to Supabase and to a PGN backup.

Usage: python runner.py {supabase,pgn}

Each target works out for itself which games it is missing, so either can
fail or fall behind without affecting the other.
"""
import argparse
import os
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path

import requests
from dotenv import load_dotenv
from supabase import Client, create_client

USERNAME = "TuttlePower"
EXPORT_URL = f"https://lichess.org/api/games/user/{USERNAME}"
PGN_PATH = Path(__file__).with_name("tuttlepower_games.pgn")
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


def parse_headers(lines):
    """Split a game's lines into a dict of headers and a list of move lines."""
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
    # Lichess now writes /game/<id>; older games use /<id>.
    headers["site"] = headers["site"].replace("lichess.org/game/", "lichess.org/")
    return headers, moves


def parse_time(date, time):
    """Combine a UTC date (dashes or dots) and time into a datetime."""
    started = datetime.fromisoformat(f"{date.replace('.', '-')}T{time}")
    return started.replace(tzinfo=timezone.utc)


def parse_game(lines):
    headers, moves = parse_headers(lines)
    move_text = " ".join(moves)
    return {
        "event": headers.get("event", ""),
        "site": headers["site"],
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
    return parse_time(rows[0]["utc_date"], rows[0]["utc_time"])


def fetch_games(latest):
    """Stream each game's PGN lines, oldest first so a failed run can resume.

    Starts a little before `latest`, or from the first game if it is None.
    """
    params = {"sort": "dateAsc", "opening": "true"}
    if latest:
        params["since"] = int((latest - OVERLAP).timestamp() * 1000)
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
        yield from split_games(response.iter_lines(decode_unicode=True))


def save_games(supabase, games):
    """Insert games not already stored; return how many were new."""
    response = (
        supabase.table("games")
        .upsert(games, on_conflict="site", ignore_duplicates=True)
        .execute()
    )
    return len(response.data)


def sync_supabase():
    supabase: Client = create_client(
        os.environ["SUPABASE_URL"], os.environ["SUPABASE_KEY"]
    )
    latest = get_latest_game_time(supabase)
    print(f"Newest game in Supabase: {latest}")

    fetched = added = 0
    batch = []
    for lines in fetch_games(latest):
        fetched += 1
        batch.append(parse_game(lines))
        if len(batch) == BATCH_SIZE:
            added += save_games(supabase, batch)
            batch = []
    if batch:
        added += save_games(supabase, batch)
    print(f"Fetched {fetched} games, added {added} new")


def format_game(headers, moves):
    """Format one game, headers first, with its trailing blank lines."""
    return "\n".join([*headers, "", *moves, "", "", ""])


def sync_pgn(path=PGN_PATH):
    """Append missing games, oldest first, so each commit stays small."""
    seen = set()
    latest = None
    if path.exists():
        with path.open(encoding="utf-8") as file:
            for lines in split_games(file):
                headers, _ = parse_headers(lines)
                seen.add(headers["site"])
                started = parse_time(headers["utcdate"], headers["utctime"])
                latest = max(latest or started, started)
    print(f"Newest game in {path.name}: {latest}")

    fetched = added = 0
    with path.open("a", encoding="utf-8", newline="\n") as file:
        for lines in fetch_games(latest):
            fetched += 1
            headers, moves = parse_headers(lines)
            if headers["site"] in seen:
                continue
            seen.add(headers["site"])
            file.write(format_game(lines[: len(lines) - len(moves)], moves))
            added += 1
    print(f"Fetched {fetched} games, added {added} new")


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("target", choices=["supabase", "pgn"])
    args = parser.parse_args()
    load_dotenv()
    if args.target == "supabase":
        sync_supabase()
    else:
        sync_pgn()


if __name__ == "__main__":
    main()

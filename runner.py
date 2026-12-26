"""Copy new finished chess games to Supabase and to PGN backups.

Usage: python runner.py {lichess,chesscom} {supabase,pgn}

Each combination works out for itself which games it is missing, so any of
them can fail or fall behind without affecting the others.
"""
import argparse
import os
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path

import requests
from dotenv import load_dotenv
from supabase import Client, create_client

USERNAME = "TuttlePower"  # The same on both sites
LICHESS_URL = f"https://lichess.org/api/games/user/{USERNAME}"
CHESSCOM_URL = f"https://api.chess.com/pub/player/{USERNAME.lower()}/games/archives"
# Both sites reject generic clients such as python-requests.
USER_AGENT = "chess-games-sync"
TIMEOUT = (10, 60)
BATCH_SIZE = 200
# Games are found by start time, so look back far enough to pick up slow
# correspondence games that have finished since. Duplicates are ignored.
OVERLAP = timedelta(days=30)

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
        raise ValueError(f"Not a PGN game: {lines[0][:100]!r}")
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


def get_latest_game_time(supabase, domain):
    """Return the UTC start time of the newest game from a site, or None."""
    rows = (
        supabase.table("games")
        .select("utc_date,utc_time")
        .like("site", f"%{domain}%")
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


def fetch_lichess(latest):
    """Stream each game's PGN lines, oldest first so a failed run can resume.

    Starts a little before `latest`, or from the first game if it is None.
    """
    params = {"sort": "dateAsc", "opening": "true"}
    if latest:
        params["since"] = int((latest - OVERLAP).timestamp() * 1000)
    with requests.get(
        LICHESS_URL,
        params=params,
        headers={"Accept": "application/x-chess-pgn", "User-Agent": USER_AGENT},
        stream=True,
        timeout=TIMEOUT,
    ) as response:
        response.raise_for_status()
        response.encoding = "utf-8"
        for lines in split_games(response.iter_lines(decode_unicode=True)):
            # Lichess now writes /game/<id>; stored games use /<id>.
            yield [
                line.replace("lichess.org/game/", "lichess.org/", 1)
                if line.startswith("[Site ")
                else line
                for line in lines
            ]


def fetch_chesscom(latest):
    """Yield each game's PGN lines, oldest first.

    Chess.com groups games into monthly archives by the date they finished.
    """
    with requests.Session() as session:
        session.headers["User-Agent"] = USER_AGENT

        def get_json(url):
            response = session.get(url, timeout=TIMEOUT)
            response.raise_for_status()
            return response.json()

        first_month = (latest - OVERLAP).strftime("%Y/%m") if latest else ""
        for url in get_json(CHESSCOM_URL)["archives"]:
            if url[-7:] < first_month:  # URLs end in YYYY/MM
                continue
            for game in get_json(url)["games"]:
                if game.get("pgn"):
                    yield convert_chesscom_game(game)


def convert_chesscom_game(game):
    """Rewrite a Chess.com game in the same PGN style Lichess uses."""
    (lines,) = split_games(game["pgn"].splitlines())
    headers, moves = parse_headers(lines)

    base, _, per_move = game["time_control"].partition("/")
    if per_move:
        days = int(per_move) // 86400
        time_control = f"{days} day{'s' if days != 1 else ''} per move"
    else:
        time_control = base if "+" in base else f"{base}+0"

    results = {game["white"]["result"], game["black"]["result"]}
    if results & {"timeout", "timevsinsufficient"}:
        termination = "Time forfeit"
    elif "abandoned" in results:
        termination = "Abandoned"
    else:
        termination = "Normal"

    rules = game["rules"]
    tags = {
        "Event": f"{'rated' if game['rated'] else 'casual'} {game['time_class']} game",
        "Site": game["url"],
        "Date": headers["date"],
        "White": game["white"]["username"],
        "Black": game["black"]["username"],
        "Result": headers["result"],
        "UTCDate": headers["utcdate"],
        "UTCTime": headers["utctime"],
        "WhiteElo": game["white"]["rating"],
        "BlackElo": game["black"]["rating"],
        "Variant": "Standard" if rules == "chess" else rules.capitalize(),
        "TimeControl": time_control,
        "ECO": headers.get("eco"),
        "Opening": chesscom_opening(headers.get("ecourl", "")),
        "Termination": termination,
    }
    # Drop clock comments and the "1..." move numbers that go with them.
    move_text = re.sub(r"\{[^}]*\}|\d+\.\.\.", " ", " ".join(moves))
    return [
        *(f'[{tag} "{value}"]' for tag, value in tags.items() if value),
        " ".join(move_text.split()),
    ]


def chesscom_opening(url):
    """Get "Pirc Defense Classical Variation" from a Chess.com opening URL."""
    slug = url.rpartition("/")[2]
    # Any moves come last, e.g. "-4...Bg7-5.Bg5".
    name = re.sub(r"-?\d+\..*$", "", slug).replace("-", " ").strip()
    # The URL loses punctuation, so put back what the common names need.
    name = re.sub(r"\b(King|Queen|Bishop|Bird|Alekhine|Petrov)s\b", r"\1's", name)
    return name.replace("Caro Kann", "Caro-Kann").replace("Van t ", "Van't ")


SOURCES = {
    "lichess": {
        "fetch": fetch_lichess,
        "domain": "lichess.org",
        "pgn": Path(__file__).with_name("tuttlepower_games.pgn"),
    },
    "chesscom": {
        "fetch": fetch_chesscom,
        "domain": "chess.com",
        "pgn": Path(__file__).with_name("chesscom_games.pgn"),
    },
}


def save_games(supabase, games):
    """Insert games not already stored; return how many were new."""
    response = (
        supabase.table("games")
        .upsert(games, on_conflict="site", ignore_duplicates=True)
        .execute()
    )
    return len(response.data)


def sync_supabase(source):
    supabase: Client = create_client(
        os.environ["SUPABASE_URL"], os.environ["SUPABASE_KEY"]
    )
    latest = get_latest_game_time(supabase, source["domain"])
    print(f"Newest {source['domain']} game in Supabase: {latest}")

    fetched = added = 0
    batch = []
    for lines in source["fetch"](latest):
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


def sync_pgn(source):
    """Append missing games, oldest first, so each commit stays small."""
    path = source["pgn"]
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
        for lines in source["fetch"](latest):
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
    parser.add_argument("source", choices=SOURCES)
    parser.add_argument("target", choices=["supabase", "pgn"])
    args = parser.parse_args()
    load_dotenv()
    source = SOURCES[args.source]
    if args.target == "supabase":
        sync_supabase(source)
    else:
        sync_pgn(source)


if __name__ == "__main__":
    main()

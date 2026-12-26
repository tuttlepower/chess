"""Build data/games.json, the data behind index.html, from the PGN backups."""
import json
import re
from pathlib import Path

from runner import SOURCES, USERNAME, parse_headers, split_games, to_int

OUTPUT = Path(__file__).with_name("data") / "games.json"
RECENT_GAMES = 15

FAMILY_RE = re.compile(
    r"^.*?\b(?:Defense|Opening|Game|Gambit|Attack|System)\b(?: (?:Accepted|Declined))?"
)


def get_speed(source, time_control):
    """Classify a time control the way the site it was played on does."""
    match = re.fullmatch(r"(\d+)\+(\d+)", time_control)
    if not match:
        return "correspondence"
    # Both sites use the expected clock time for a 40-move game.
    seconds = int(match[1]) + 40 * int(match[2])
    if source == "chesscom":
        limits = [(180, "bullet"), (600, "blitz")]
        slowest = "rapid"
    else:
        limits = [(30, "ultrabullet"), (180, "bullet"), (480, "blitz"), (1500, "rapid")]
        slowest = "classical"
    return next((speed for limit, speed in limits if seconds < limit), slowest)


def get_family(opening):
    """Shorten "Sicilian Defense: Bowdler Attack" to "Sicilian Defense"."""
    if ":" in opening:  # Lichess separates the variation with a colon
        return opening.partition(":")[0]
    match = FAMILY_RE.match(opening)
    return match[0] if match else opening or "Unknown"


def read_games(source, path):
    with path.open(encoding="utf-8") as file:
        for lines in split_games(file):
            headers, _ = parse_headers(lines)
            if headers.get("variant") != "Standard":
                continue
            is_white = headers["white"].lower() == USERNAME.lower()
            mine, theirs = ("white", "black") if is_white else ("black", "white")
            # Lichess gives the rating before the game and only shows a change
            # for rated games. Chess.com gives the rating after the game.
            rating = to_int(headers.get(f"{mine}elo"))
            change = to_int(headers.get(f"{mine}ratingdiff"))
            if source == "lichess":
                if change is None or rating is None:
                    continue
                rating += change
            elif not headers["event"].startswith("rated"):
                continue
            if headers["result"] == "1/2-1/2":
                score = 0.5
            else:
                score = int(headers["result"] == ("1-0" if is_white else "0-1"))
            yield {
                "source": source,
                "speed": get_speed(source, headers["timecontrol"]),
                "started": f"{headers['utcdate'].replace('.', '-')}T{headers['utctime']}Z",
                "white": is_white,
                "score": score,
                "rating": rating,
                "opening": get_family(headers.get("opening", "")),
                "on_time": headers.get("termination") == "Time forfeit",
                "opponent": headers[theirs],
                "opponent_rating": to_int(headers.get(f"{theirs}elo")),
                "url": headers["site"],
            }


def main():
    openings = {}
    rows = []
    recent = []
    for source, details in SOURCES.items():
        if not details["pgn"].exists():
            continue
        games = sorted(read_games(source, details["pgn"]), key=lambda g: g["started"])
        by_speed = {}
        for game in games:
            opening = openings.setdefault(game["opening"], len(openings))
            rows.append([
                game["source"],
                game["speed"],
                game["started"][:10],
                int(game["white"]),
                game["score"],
                game["rating"],
                opening,
                int(game["on_time"]),
            ])
            by_speed.setdefault(game["speed"], []).append(game)
        for speed_games in by_speed.values():
            recent += reversed(speed_games[-RECENT_GAMES:])

    # One game per line keeps the daily diffs, and so the repo, small.
    def dump(items):
        return ",\n".join(json.dumps(item, ensure_ascii=False) for item in items)

    OUTPUT.parent.mkdir(exist_ok=True)
    OUTPUT.write_text(
        f'{{"openings":[\n{dump(openings)}\n],"games":[\n{dump(rows)}\n],'
        f'"recent":[\n{dump(recent)}\n]}}\n',
        encoding="utf-8",
    )
    print(f"Wrote {len(rows)} rated standard games to {OUTPUT.name}")


if __name__ == "__main__":
    main()

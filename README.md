# chess

My games from [Lichess](https://lichess.org/@/TuttlePower) and
[Chess.com](https://www.chess.com/member/TuttlePower), synced every day, and a
page that shows whether I'm getting better and which openings are working.

**[See the page](https://tuttlepower.github.io/chess/)** ·
[Compare two Lichess players](https://tuttlepower.github.io/chess/elo/elo.html)

## How it works

The [Daily Chess Games Sync](.github/workflows/chess.yml) workflow runs at
midnight UTC, or by hand from the Actions tab. It:

1. adds new games from each site to the Supabase `games` table
2. adds the same games to the PGN backups
3. saves how many Lichess puzzles I did each day
4. rebuilds the data for the page
5. commits the PGN and page data if anything changed

Each step runs even if an earlier one failed, and any failure turns the job
red. Every sync picks up where it left off, so the next run fills any gap.

## Files

| Path | What it is |
|---|---|
| `runner.py` | Copies new games to Supabase or a PGN backup |
| `build_page_data.py` | Turns the PGN backups into `data/games.json` |
| `sync_puzzles.py` | Adds recent Lichess puzzle counts to `data/puzzles.json` |
| `index.html` | The page |
| `elo/` | Compares two Lichess players' ratings |
| `tuttlepower_games.pgn` | All my Lichess games, oldest first |
| `chesscom_games.pgn` | All my Chess.com games, oldest first |

## Run it yourself

```sh
pip install requests python-dotenv supabase

python runner.py lichess pgn         # or: chesscom pgn
python runner.py lichess supabase    # or: chesscom supabase
python build_page_data.py
python -m http.server                # then open http://localhost:8000
```

The Supabase commands need `SUPABASE_URL` and `SUPABASE_KEY`, as environment
variables or in a `.env` file here, and as Actions secrets on GitHub. The key must be a **secret**
(`service_role`) key, because row-level security blocks the public one. Never
commit it.

## Embed the heatmap

To show only the activity heatmap, for example in an Obsidian note:

```html
<iframe src="https://tuttlepower.github.io/chess/?embed&show=puzzles" width="100%" height="300"></iframe>
```

Leave out `&show=puzzles` to show games.

## Database

Supabase has one table, `public.games`. `site` holds the game's URL and is
unique, which is what stops duplicates.

<details>
<summary>Table definition</summary>

```sql
CREATE TABLE public.games (
    game_id uuid PRIMARY KEY DEFAULT uuid_generate_v4(),
    event text,
    site text UNIQUE,
    date date,
    white text,
    black text,
    result text,
    utc_date date,
    utc_time time,
    white_elo int,
    black_elo int,
    white_rating_diff int,
    black_rating_diff int,
    variant text,
    time_control text,
    eco text,
    termination text,
    opening_name text,
    move_count int,
    checkmate boolean,
    pgn text
);
```

</details>

Chess.com doesn't publish rating changes, so those columns are empty for its
games. Its ratings are from after each game, while Lichess's are from before.

## Ideas

- Look at time trouble beyond games lost on time

## Reading

- [ECO opening codes](https://www.chessgames.com/chessecohelp.html) and
  [chessopenings.com](https://chessopenings.com/eco/)
- [Lichess API](https://lichess.org/api) and
  [Chess.com API](https://www.chess.com/news/view/published-data-api)
- [Integration of chess and data science techniques](https://ioaglobal.org/blog/integration-of-chess-and-data-science-techniques/)
- [Hidden insights in my 2 thousand chess games](https://medium.com/swlh/data-science-project-looking-for-hidden-insights-in-my-2-thousand-chess-games-27cfc06b6e94)
- [arXiv 2304.11425](https://arxiv.org/abs/2304.11425)
- [Chess articles on Towards Data Science](https://towardsdatascience.com/tagged/chess)

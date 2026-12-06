---
name: tmdb
description: >
  Answer movie questions from The Movie Database (TMDB): top, best or most popular movies of a
  year or decade, highest-grossing / box office, movies with an actor or several actors together,
  films directed or written by someone, a studio's movies (Pixar, A24, Marvel...), genre, theme or
  age-rating (PG-13) filters, what's streaming on Netflix/Disney+/etc., one movie's details (cast,
  director, budget, revenue, runtime, rating, where to watch), a person's filmography, and what's
  trending, now playing or upcoming. Use for any film/movie question, even when TMDB is not named.
allowed-tools: Bash
---

# TMDB — movie questions

Runs the tools of the `tmdb` plugin (the same tools Hermes uses) through its command-line front
end, `scripts/tmdb_cli.py` in this plugin. All logic (name resolution, vote floors, paging, money
filters, retries) lives there; this skill only drives it. Read-only; nothing is written anywhere.
Needs Python 3.10+ and no packages.

## Invocation

Arguments are one JSON object, the same arguments as the Hermes tools:

```bash
python "${CLAUDE_PLUGIN_ROOT}/scripts/tmdb_cli.py" <command> --args '<json>'
```

If `python` is not on the tool PATH, use the full interpreter path from the user's CLAUDE.md
(e.g. `C:/Python312/python.exe`).

Below, `TMDB` stands for that `python ".../tmdb_cli.py"` prefix. Output is JSON on
stdout. Exit 0 = result, 1 = `{"error": ...}` from the tool (read it, fix the arguments, retry),
2 = bad usage. If a title or name contains an apostrophe, pass the JSON on stdin instead:
`echo '{"title": "Schindler'"'"'s List"}' | TMDB movie --args -` (or a heredoc).

Full parameter definitions: `TMDB schema` (all commands) or `TMDB schema discover`.

## Authentication

Token from `TMDB_READ_ACCESS_TOKEN`, else the file `~/.tmdb/token` (or `TMDB_TOKEN_FILE`). If the
result is `TMDB_READ_ACCESS_TOKEN is not configured` or `TMDB error 401`, **never** ask for or
handle the token yourself: tell the user to set it in their own terminal, e.g.
`setx TMDB_READ_ACCESS_TOKEN "<token>"` (then restart Claude Code), or put it in `~/.tmdb/token`.

## Commands

| Command | Use for | Key arguments |
|---|---|---|
| `discover` | Lists of movies by filters, sorted | `year`, `released_from`/`released_to` (YYYY or YYYY-MM-DD), `cast`, `crew`, `companies`, `genres`, `keywords` (lists of names; `*_mode`: `all`/`any`), `exclude_*`, `certification` / `certification_max` (e.g. `PG-13`), `min_rating`, `min_votes`, `runtime_min`/`runtime_max`, `original_language` (`ko`), `origin_country`, `streaming_on` (`["Netflix"]`), `sort`, `order`, `limit` (≤100), `include_details` |
| `search` | Find ids / tell same-named things apart | `query`, `type` (`movie`, `person`, `company`, `keyword`, `collection`), `year` |
| `movie` | Everything about one film | `movie_id` or `title` (+ `year`), `include_recommendations` |
| `person` | Bio + filmography by role | `person` (name or id), `role` (`any`, `actor`, `director`, `writer`, `producer`, `crew`), `year_from`/`year_to`, `sort`, `min_votes`, `include_self`, `limit` |
| `charts` | Current lists | `chart`: `trending_day`, `trending_week`, `popular`, `top_rated`, `now_playing`, `upcoming` |

## Choosing the call

- **"Best" / "highest rated"** → `discover` `sort: "rating"`. Unless `min_votes` is given, the tool
  applies the highest vote floor (1000/200/50) that still fills `limit`; `defaults_applied` says which.
- **"Biggest" / "highest grossing" / "box office"** → `sort: "revenue"` (adds `revenue_usd`,
  `budget_usd`, `certification`, `directors`, `companies` to every row automatically).
- **Gross / budget conditions** ("grossed under $152M", "budget over $100M") → `max_revenue` /
  `min_revenue` / `min_budget` / `max_budget` (`"152M"` or `152000000`). With `sort: "revenue"` the
  tool jumps straight to the cut-off; with other sorts it checks up to 300 movies
  (`money_filter.complete` false = it stopped early; narrow the filters). Movies with no TMDB figure
  never match. "Top movies that grossed under X": rank by revenue unless the user means rating.
- **Year spans** → one call with `released_from`/`released_to`, not one call per year.
- **Origin country:** broad searches default to US films (`defaults_applied.origin_country`) — say so.
  Naming cast, crew, companies or `original_language` skips the default; `origin_country: "any"` for
  worldwide, or a code like `"JP"`.
- **"Popular"** → `sort: "popularity"` (default) — this is *current* TMDB activity, not popularity
  at release. For "top movies of <year>" pick rating or revenue and say which you used, or show both.
- **"Directed by X" / "written by X"** → `person` with `role`, NOT `discover` `crew`: `crew` matches
  any crew job, including "Thanks" credits.
- **Several actors together** → `discover` `cast: [...]` (default `all`). Results can include
  documentaries where they appear as themselves; leave those out of "movies they made together".
- **Studios** must be TMDB company names. A brand is several companies: Disney =
  `["Walt Disney Pictures", "Walt Disney Animation Studios", "Pixar", "Marvel Studios",
  "Lucasfilm Ltd."]` with `companies_mode: "any"`; Warner = `"Warner Bros. Pictures"`; Paramount =
  `"Paramount Pictures"`; Fox = `"20th Century Fox"` (`"20th Century Studios"` from 2020) and
  `"Fox Searchlight Pictures"`. An unknown
  name returns an error listing candidates — retry with one of them.
- **Studios = production companies only.** TMDB has no distributor field, so films a studio only
  *released* are missing: A24 distributed Talk to Me ($92M) and Hereditary ($88M) but isn't on
  either. Present studio results as "produced by" and say distributed releases may be missing;
  if the user names a film you expect, check it with `movie` (see `production_companies`).
- **Themes** ("time travel", "heist", "zombies") are `keywords`, not genres.
- Check `resolved` in every result: it shows what each name matched, with `alternatives`. If the
  wrong person matched (two actors share a name), retry with the right id as a string.

## Examples

```bash
TMDB discover --args '{"year": 2015, "sort": "rating", "limit": 10}'
TMDB discover --args '{"year": 2015, "sort": "revenue", "limit": 10}'
TMDB discover --args '{"cast": ["Tom Hanks", "Meg Ryan"]}'
TMDB discover --args '{"companies": ["Pixar"], "sort": "revenue", "limit": 5}'
TMDB discover --args '{"released_from": "2011", "released_to": "2015", "sort": "revenue", "max_revenue": "152M", "exclude_companies": ["Paramount Pictures", "20th Century Fox"], "limit": 15}'
TMDB discover --args '{"genres": ["Science Fiction"], "released_from": "1990", "released_to": "1999", "certification": "PG-13", "sort": "rating"}'
TMDB discover --args '{"keywords": ["time travel"], "streaming_on": ["Netflix"]}'
TMDB person --args '{"person": "Clint Eastwood", "role": "director", "sort": "rating", "limit": 10}'
TMDB movie --args '{"title": "Apollo 13"}'
TMDB charts --args '{"chart": "now_playing", "limit": 10}'
```

## Answering

- **Default layout for movie lists** (unless the user asks for something else): a table with
  columns **Year | Movie Title | Rating | Gross | Score | Studio**, where Rating = `certification`
  (age rating, e.g. PG-13), Gross = `revenue_usd` (e.g. $151.5M, "—" when null), Score = `rating`
  (TMDB user score /10), Studio = first one or two `companies`. `discover`, `person` and `charts`
  rows carry all of these by default.

- Ratings are TMDB user scores (0–10), not IMDb / Rotten Tomatoes / Metacritic — say so when ranking.
- `revenue_usd` is worldwide lifetime gross; `null` means TMDB has no figure (not zero). No
  domestic or inflation-adjusted numbers, and no awards data.
- `where_to_watch` comes from JustWatch for the configured region (default US).
- Link titles with the `url` field when useful. Data source: TMDB ("This product uses the TMDB API
  but is not endorsed or certified by TMDB").

# tmdb: movie questions for Hermes

A [Hermes Agent](https://github.com/NousResearch/hermes-agent) plugin that answers movie questions from [The Movie Database (TMDB)](https://www.themoviedb.org/) API. You can ask things like:

- "What were the top movies of 2015?"
- "What are the best-rated Tom Hanks movies?"
- "Which movies did Tom Hanks and Meg Ryan make together?"
- "What are the highest-grossing Pixar films?"
- "Find PG-13 sci-fi from the 90s on Netflix."
- "What has Clint Eastwood directed, best first?"
- "Who directed Apollo 13, what did it make, and where can I stream it?"

This product uses the TMDB API but is not endorsed or certified by TMDB. Streaming availability comes from [JustWatch](https://www.justwatch.com/) through TMDB.

## Tools (toolset `tmdb`, read-only)

| Tool | Use it for |
|---|---|
| `tmdb_discover_movies` | Finding movies by filters, sorted. Filters cover release year or date range, cast, crew, studios, genres, keywords, age rating, TMDB user score and vote count, runtime, original language, origin country and streaming service. Results can be sorted by popularity, rating, revenue, release date, vote count or title. |
| `tmdb_search` | Looking up a movie, person, company, keyword or collection (franchise) by name, to find its id or tell same-named entries apart. |
| `tmdb_movie_details` | Everything about one movie: age rating, runtime, budget and revenue, director, writers, cast, studios, franchise, keywords, where to watch and an IMDb link. |
| `tmdb_person` | A person's biography and filmography, filtered by role (actor, director, writer or producer) and by years. |
| `tmdb_charts` | Trending (by day or by week), popular, top rated, now playing and upcoming movies. |

You pass names, not TMDB ids. The tools look up the ids for people, studios, keywords, genres and streaming services. Each response has a `resolved` block that shows each match and its alternatives, so the agent can spot a wrong match and retry with an id. Two actors called Chris Evans, or a studio spread across several companies, are typical cases.

## What the data can and can't answer

- **Revenue** is worldwide lifetime gross in USD, entered by TMDB users. It is often missing for smaller films; the tools return `null` there, not 0. There are no domestic, weekend or inflation-adjusted figures. Budget has the same limits.
- **Gross and budget filters:** `min_revenue`, `max_revenue`, `min_budget` and `max_budget` accept values like `"152M"` or `152000000`. TMDB can sort by revenue but not filter on it, so the tool reads each candidate movie's details. Movies with no figure never match.
  - With `sort=revenue`, it binary-searches the revenue-sorted pages to find the cut-off, so "top grossing under $152M" takes about 40 requests.
  - With any other sort, it reads movies in order until it has enough or has checked 300. If it stops early, `money_filter.complete` is false.
- **Origin country:** broad searches default to US-origin films (`TMDB_ORIGIN_COUNTRY`, `any` for worldwide). The default is skipped when the request names cast, crew, studios or an original language. "Jackie Chan movies" or "Korean films" would otherwise come back empty. The default appears in `defaults_applied`.
- **Ratings** are TMDB user scores from 0 to 10, not IMDb, Rotten Tomatoes or Metacritic. Sorting by rating applies a minimum vote count, so obscure titles with few votes don't top the list. Discover uses the highest of 1000, 200 or 50 votes that still fills the request; filmographies use 50.
- **Popularity** measures activity on TMDB now, not how popular a film was on release.
- **Studios:** a brand like Disney is several TMDB companies (Walt Disney Pictures, Walt Disney Animation Studios, Pixar, Marvel Studios, Lucasfilm Ltd.). TMDB's company search ranks poorly, and "Disney" puts Disney+ first. So studio and keyword names must match a TMDB name exactly or nearly (plural forms and suffixes like "Ltd." are ignored). Otherwise the tool returns the closest candidates for the agent to retry with.
- **Distributors:** TMDB only records *production* companies and has no distributor field. A studio filter therefore misses films the studio only distributed. A24 released Talk to Me ($92M) and Hereditary ($88M) but isn't listed on either, so neither shows up in "A24's highest-grossing movies". Treat studio results as "produced by", not "released by".
- **Crew filter:** `crew` matches any crew job, including "Thanks" credits. "Directed by" questions go through `tmdb_person` with `role=director`.
- **Awards** such as the Oscars are not in TMDB.

## Install (default Hermes profile)

```bash
hermes plugins install khaney64/tmdb-plugin --enable
```

Add the token to `~/.hermes/.env` (mode 600). Copy it from themoviedb.org: **Settings → API → API Read Access Token**. The v3 API key is not used.

```bash
TMDB_READ_ACCESS_TOKEN=eyJ...
# TMDB_REGION=US        # country for age ratings, charts and streaming services (default US)
# TMDB_LANGUAGE=en-US   # response language (default en-US)
# TMDB_ORIGIN_COUNTRY=US  # origin country for broad searches (default US; "any" for worldwide)
# How movie lists are laid out unless you ask otherwise (passed to the agent as answer_format):
# TMDB_ANSWER_FORMAT="Table with columns Year | Movie Title | Rating (age rating, certification) | Gross (revenue_usd) | Score (TMDB user score, rating) | Studio (companies)"
```

Hermes reads `.env` on every turn, so changes to `TMDB_ANSWER_FORMAT`, `TMDB_REGION` and `TMDB_ORIGIN_COUNTRY` take effect without a restart.

Then restart the gateway, which loads plugins at startup:

```bash
systemctl --user restart hermes-gateway
hermes plugins list            # tmdb: enabled
hermes tools list | grep tmdb  # the five tmdb_* tools
```

`hermes plugins enable tmdb` adds the `tmdb` toolset to any saved `platform_toolsets` lists. If a platform still lacks it, run `hermes tools` and turn it on there.

## Design

- `client.py` is a TMDB v3 client built on the Python standard library only, so the plugin installs no dependencies.
  - It authenticates with the read access token as a `Bearer` header, which keeps the credential out of URLs, logs and error messages.
  - It retries HTTP 429 up to twice, honouring `Retry-After`. TMDB's limit is about 40 requests per second.
- `tools.py` holds the five tools and the name-to-id lookups.
  - Genre, streaming-provider and name lookups are cached in memory for 6 to 24 hours.
  - The list tools (`tmdb_discover_movies`, `tmdb_person` and `tmdb_charts`) fetch every returned movie's details by default, five at a time: gross, budget, age rating, runtime, directors and studios. A trimmed copy of each movie's details is cached for 6 hours. Pass `include_details: false` to get a quicker list without them.
  - Results with more than 20 rows leave out each movie's overview, poster and cast, which keeps 100 rows around 15 KB.

## Claude Code

This repo is also a Claude Code plugin with a `tmdb` skill (`skills/tmdb/SKILL.md`). The skill runs the same tools through the command-line script below, so Claude Code answers movie questions the same way Hermes does.

```
/plugin install tmdb --marketplace khaney64/tmdb-plugin
```

Set the token where Claude Code can read it: a `TMDB_READ_ACCESS_TOKEN` environment variable, or the token on its own in `~/.tmdb/token`. The skill needs Python 3.10 or later on the machine and installs nothing.

Hermes ignores `.claude-plugin/` and `skills/`. It loads only `plugin.yaml` and `__init__.py`, and a `plugin.yaml` plugin gets skills only through `ctx.register_skill`, which this plugin doesn't call.

## Command line (other agents)

`scripts/tmdb_cli.py` runs the same tools without Hermes. Each command takes the same arguments as its tool, as one JSON object, and prints the tool's JSON:

```bash
python scripts/tmdb_cli.py discover --args '{"year": 2015, "sort": "revenue", "limit": 10}'
python scripts/tmdb_cli.py person --args '{"person": "Clint Eastwood", "role": "director"}'
echo '{"title": "Schindler'"'"'s List"}' | python scripts/tmdb_cli.py movie --args -
python scripts/tmdb_cli.py schema discover      # parameter definitions
```

- **Commands:** `discover`, `search`, `movie`, `person` and `charts`.
- **Exit codes:** 0 for a result, 1 for a tool error (`{"error": ...}`), 2 for bad usage.
- **Token:** read from `TMDB_READ_ACCESS_TOKEN`. If that isn't set, from the file named by `TMDB_TOKEN_FILE`, which defaults to `~/.tmdb/token`.

## Development

```bash
python -m pytest -q tests                                     # unit tests, no network
TMDB_READ_ACCESS_TOKEN=... python scripts/live_check.py       # ~120 real API calls
```

`tests/pytest.ini` makes `tests/` the rootdir, so pytest never imports the plugin's root `__init__.py` on its own. Hermes imports that file as a package.

## License

[MIT](LICENSE). TMDB data and images are subject to [TMDB's terms of use](https://www.themoviedb.org/api-terms-of-use).

"""Live check against the real TMDB API: probes API behaviour the tools rely on, then runs each tool.

    TMDB_READ_ACCESS_TOKEN=... python scripts/live_check.py

Reads the token from the environment only and never prints it. Makes roughly 120 requests.
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import tools  # noqa: E402
from client import TmdbClient, TmdbError  # noqa: E402


def heading(text: str) -> None:
    print(f"\n=== {text}")


def titles(rows, *fields, n=10) -> None:
    for row in rows[:n]:
        extra = " ".join(f"{f}={row.get(f)}" for f in fields)
        print(f"  {row.get('year')} {row.get('title')} [{row.get('id')}] {extra}")


def run_tool(name, tool, **args) -> dict:
    heading(f"{name} {json.dumps(args)}")
    result = json.loads(tools._handler(tool)(args))
    if "error" in result:
        print("  ERROR:", result["error"])
    return result


def probes(client: TmdbClient) -> None:
    heading("with_crew semantics: Quentin Tarantino (any crew job, or directing only?)")
    qt = client.get("/search/person", {"query": "Quentin Tarantino"})["results"][0]
    credits = client.get(f"/person/{qt['id']}/movie_credits")
    jobs: dict[int, set] = {}
    for c in credits.get("crew") or []:
        jobs.setdefault(c["id"], set()).add(c.get("job"))
    found = client.get("/discover/movie", {"with_crew": qt["id"], "sort_by": "popularity.desc"})
    not_directed = [(m["title"], sorted(jobs.get(m["id"], {"?"}))) for m in found["results"]
                    if "Director" not in jobs.get(m["id"], set())]
    print(f"  discover with_crew total={found['total_results']}; directed by him={len(found['results']) - len(not_directed)} "
          f"of first {len(found['results'])}")
    for title, job in not_directed[:6]:
        print(f"  not directed: {title} -> {job}")

    heading("discover page cap")
    for page in (500, 501):
        try:
            data = client.get("/discover/movie", {"page": page})
            print(f"  page {page}: ok, total_pages={data.get('total_pages')}")
        except TmdbError as ex:
            print(f"  page {page}: {ex}")

    heading("append_to_response keys on /movie/550")
    d = client.get("/movie/550", {"append_to_response": "credits,release_dates,keywords,watch/providers,external_ids"})
    print("  appended keys present:", [k for k in ("credits", "release_dates", "keywords", "watch/providers",
                                                    "external_ids") if k in d])

    heading("revenue completeness: 2015, top 40 by popularity")
    movies = client.get("/discover/movie", {"primary_release_year": 2015, "sort_by": "popularity.desc"})["results"]
    movies += client.get("/discover/movie", {"primary_release_year": 2015, "sort_by": "popularity.desc",
                                             "page": 2})["results"]
    zero_revenue = [m["title"] for m in movies
                    if not client.get(f"/movie/{m['id']}").get("revenue")]
    print(f"  {len(zero_revenue)} of {len(movies)} have no revenue figure: {zero_revenue[:8]}")

    heading("company search 'Disney' (first 10)")
    for c in client.get("/search/company", {"query": "Disney"})["results"][:10]:
        print(f"  {c['id']}: {c['name']} ({c.get('origin_country')})")

    heading("person search 'Chris Evans' (first 4)")
    for p in client.get("/search/person", {"query": "Chris Evans"})["results"][:4]:
        print(f"  {p['id']}: {p['name']} dept={p.get('known_for_department')} popularity={p.get('popularity')}")


def tool_runs() -> None:
    r = run_tool("discover", tools.discover_movies, year=2015, limit=10)
    titles(r.get("results", []), "rating", "votes")

    r = run_tool("discover", tools.discover_movies, year=2015, sort="rating", limit=10)
    titles(r.get("results", []), "rating", "votes")

    r = run_tool("discover", tools.discover_movies, year=2015, sort="revenue", limit=10)
    titles(r.get("results", []), "revenue_usd", "certification")

    r = run_tool("discover", tools.discover_movies, cast=["Tom Hanks"], sort="rating", limit=10)
    titles(r.get("results", []), "rating", "votes")

    r = run_tool("discover", tools.discover_movies, cast=["Tom Hanks", "Meg Ryan"])
    print("  resolved:", [(e["name"], e["id"]) for e in r.get("resolved", {}).get("cast", [])])
    titles(r.get("results", []))

    r = run_tool("discover", tools.discover_movies, companies=["Pixar"], sort="revenue", limit=5)
    print("  resolved:", r.get("resolved", {}).get("companies"))
    titles(r.get("results", []), "revenue_usd", "certification")

    r = run_tool("discover", tools.discover_movies, genres=["sci-fi"], released_from="1990", released_to="1999",
                 certification="PG-13", sort="rating", limit=5)
    titles(r.get("results", []), "rating")

    r = run_tool("discover", tools.discover_movies, keywords=["time travel"], streaming_on=["Netflix"], limit=5)
    print("  resolved:", r.get("resolved"))
    titles(r.get("results", []))

    r = run_tool("person", tools.person, person="Clint Eastwood", role="director", sort="rating", limit=8)
    print("  resolved:", r.get("resolved", {}).get("name"), "matching:", r.get("matching_credits"))
    titles(r.get("results", []), "rating", "roles")

    r = run_tool("person", tools.person, person="Tom Hanks", limit=5)
    titles(r.get("results", []), "roles")

    r = run_tool("movie_details", tools.movie_details, title="Apollo 13")
    movie = r.get("movie", {})
    print("  ", {k: movie.get(k) for k in ("title", "release_date", "certification", "budget_usd", "revenue_usd",
                                             "directors", "production_companies", "collection", "imdb_url")})
    print("   where_to_watch:", movie.get("where_to_watch"))
    print("   cast:", [c["name"] for c in movie.get("cast", [])[:5]])

    r = run_tool("search", tools.search, query="Disney", type="company", limit=5)
    print("  ", [(c["id"], c["name"]) for c in r.get("results", [])])

    for chart in ("trending_week", "now_playing"):
        r = run_tool("charts", tools.charts, chart=chart, limit=5)
        titles(r.get("results", []), "rating")

    r = run_tool("discover (bad genre)", tools.discover_movies, genres=["Space Opera"])

    run_tool("discover (brand, not a company)", tools.discover_movies, companies=["Disney"])

    r = run_tool("discover", tools.discover_movies, companies=[
        "Walt Disney Pictures", "Walt Disney Animation Studios", "Pixar", "Marvel Studios", "Lucasfilm"],
        sort="revenue", limit=5)
    print("  resolved:", [(e["name"], e.get("ids") or e["id"]) for e in r.get("resolved", {}).get("companies", [])])
    titles(r.get("results", []), "revenue_usd")

    r = run_tool("discover", tools.discover_movies, companies=["A24"], sort="rating", limit=5)
    print("  resolved:", r.get("resolved", {}).get("companies"), "defaults:", r.get("defaults_applied"))
    titles(r.get("results", []), "rating", "votes")

    r = run_tool("discover", tools.discover_movies, keywords=["zombies"], sort="rating", limit=5)
    print("  resolved:", [(e["name"], e["id"]) for e in r.get("resolved", {}).get("keywords", [])],
          "defaults:", r.get("defaults_applied"))
    titles(r.get("results", []), "rating", "votes")

    r = run_tool("discover", tools.discover_movies, original_language="ko", released_from="1990",
                 released_to="1999", sort="rating", limit=5)
    print("  defaults:", r.get("defaults_applied"))
    titles(r.get("results", []), "rating", "votes")


def main() -> int:
    token = os.environ.get(tools.TOKEN_ENV, "").strip()
    if not token:
        print(f"Set {tools.TOKEN_ENV} first.")
        return 2
    probes(TmdbClient(token))
    tool_runs()
    return 0


if __name__ == "__main__":
    sys.exit(main())

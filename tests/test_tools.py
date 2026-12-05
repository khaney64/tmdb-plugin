import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import tools  # noqa: E402
from client import TmdbError, TtlCache  # noqa: E402

GENRES = {"genres": [{"id": 28, "name": "Action"}, {"id": 35, "name": "Comedy"},
                     {"id": 878, "name": "Science Fiction"}, {"id": 10749, "name": "Romance"}]}
PEOPLE = {
    "Tom Hanks": [{"id": 31, "name": "Tom Hanks", "popularity": 50, "known_for_department": "Acting",
                   "known_for": [{"title": "Forrest Gump"}]}],
    "Meg Ryan": [{"id": 5344, "name": "Meg Ryan", "popularity": 20, "known_for_department": "Acting"}],
    "Chris Evans": [{"id": 1, "name": "Chris Evans", "popularity": 2, "known_for_department": "Writing"},
                    {"id": 16828, "name": "Chris Evans", "popularity": 60, "known_for_department": "Acting"},
                    {"id": 2, "name": "Chris Evansville", "popularity": 1}],
}


COMPANIES = {
    "pixar": [{"id": 3, "name": "Pixar", "origin_country": "US"}, {"id": 99, "name": "Pixar Canada"}],
    "disney": [{"id": 322033, "name": "Disney+"}, {"id": 99981, "name": "Disney Türkiye", "origin_country": "TR"}],
    "lucasfilm": [{"id": 11928, "name": "Luna-Film"}, {"id": 1, "name": "Lucasfilm Ltd."}],
    "a24": [{"id": 293354, "name": "A24"}, {"id": 41077, "name": "A24"}, {"id": 279130, "name": "A25"}],
}
KEYWORDS = {
    "time travel": [{"id": 4379, "name": "time travel"}, {"id": 279500, "name": "bike travel"}],
    "zombies": [{"id": 301112, "name": "us' zombies"}, {"id": 12377, "name": "zombie"}],
}


class FakeClient:
    def __init__(self, routes):
        self.routes = routes
        self.calls = []

    def get(self, path, params=None, ttl=None):
        self.calls.append((path, dict(params or {})))
        if path in self.routes:
            route = self.routes[path]
            return route(params or {}) if callable(route) else route
        if path.startswith("/movie/") and "/movie/*" in self.routes:  # any movie id: route(id)
            return self.routes["/movie/*"](int(path.rsplit("/", 1)[1]))
        raise AssertionError(f"unexpected call {path}")

    def params(self, path):
        return [p for called, p in self.calls if called == path]


def discover_page(params):
    page = params["page"]
    return {"page": page, "total_pages": 3, "total_results": 55,
            "results": [{"id": page * 100 + i, "title": f"Movie {page}-{i}", "release_date": "2015-06-01",
                         "vote_average": 7.1, "vote_count": 900, "popularity": 12.345, "genre_ids": [35, 99]}
                        for i in range(20 if page < 3 else 15)]}


def base_routes(**extra):
    routes = {
        "/genre/movie/list": GENRES,
        "/search/person": lambda p: {"results": PEOPLE.get(p["query"], [])},
        "/search/company": lambda p: {"results": COMPANIES.get(p["query"].lower(), [])},
        "/search/keyword": lambda p: {"results": KEYWORDS.get(p["query"].lower(), [])},
        "/watch/providers/movie": {"results": [
            {"provider_id": 8, "provider_name": "Netflix", "display_priority": 1},
            {"provider_id": 337, "provider_name": "Disney Plus", "display_priority": 2},
            {"provider_id": 1796, "provider_name": "Netflix basic with Ads", "display_priority": 30}]},
        "/discover/movie": discover_page,
        "/movie/*": lambda movie_id: {"revenue": 0, "budget": 0},  # details are fetched by default
    }
    routes.update(extra)
    return routes


@pytest.fixture
def fake(monkeypatch):
    def install(routes):
        client = FakeClient(routes)
        monkeypatch.setattr(tools, "_client", lambda: client)
        return client
    monkeypatch.setattr(tools, "_CACHE", TtlCache())
    for name in ("TMDB_REGION", "TMDB_LANGUAGE", "TMDB_ORIGIN_COUNTRY", "TMDB_ANSWER_FORMAT"):
        monkeypatch.delenv(name, raising=False)
    return install


def call(tool, **args):
    return json.loads(tools._handler(tool)(args))


# --- discover --------------------------------------------------------------------------------

def test_discover_resolves_names_and_joins_cast_with_and(fake):
    client = fake(base_routes())
    result = call(tools.discover_movies, cast=["Tom Hanks", "Meg Ryan"], limit=5)
    params = client.params("/discover/movie")[0]
    assert params["with_cast"] == "31,5344"
    assert params["sort_by"] == "popularity.desc"
    assert params["include_adult"] is False
    assert [r["id"] for r in result["resolved"]["cast"]] == [31, 5344]
    assert result["results"][0]["genres"] == ["Comedy", "99"]
    assert result["results"][0]["popularity"] == 12.3
    assert result["returned"] == 5


def test_discover_any_mode_joins_with_pipe_and_accepts_a_comma_string(fake):
    client = fake(base_routes())
    call(tools.discover_movies, cast="Tom Hanks, Meg Ryan", cast_mode="any", limit=1)
    assert client.params("/discover/movie")[0]["with_cast"] == "31|5344"


def test_person_match_prefers_the_most_popular_exact_name(fake):
    fake(base_routes())
    result = call(tools.discover_movies, cast=["Chris Evans"], limit=1)
    resolved = result["resolved"]["cast"][0]
    assert resolved["id"] == 16828
    assert [a["id"] for a in resolved["alternatives"]] == [1, 2]


def test_numeric_ids_pass_through_without_a_search(fake):
    client = fake(base_routes())
    call(tools.discover_movies, cast=["31"], limit=1)
    assert client.params("/search/person") == []
    assert client.params("/discover/movie")[0]["with_cast"] == "31"


def test_discover_maps_filters_to_tmdb_parameters(fake):
    client = fake(base_routes())
    result = call(tools.discover_movies, released_from="1990", released_to="1999", genres=["sci-fi", "comedy"],
                  companies=["Pixar"], keywords=["time travel"], certification_max="pg13", min_rating=6.5,
                  runtime_max=120, original_language="EN", streaming_on=["netflix"], limit=1)
    params = client.params("/discover/movie")[0]
    assert params["primary_release_date.gte"] == "1990-01-01"
    assert params["primary_release_date.lte"] == "1999-12-31"
    assert params["with_genres"] == "878,35"
    assert params["with_companies"] == "3"
    assert params["with_keywords"] == "4379"
    assert params["certification.lte"] == "PG-13"
    assert params["certification_country"] == "US"
    assert params["vote_average.gte"] == 6.5
    assert params["with_runtime.lte"] == 120
    assert params["with_original_language"] == "en"
    assert params["with_watch_providers"] == "8"
    assert params["watch_region"] == "US"
    assert "certification" not in params and "year" not in params
    assert result["resolved"]["companies"][0]["alternatives"] == [{"id": 99, "name": "Pixar Canada"}]


def test_streaming_service_partial_name_uses_display_priority(fake):
    client = fake(base_routes())
    call(tools.discover_movies, streaming_on=["Disney"], limit=1)
    assert client.params("/discover/movie")[0]["with_watch_providers"] == "337"


def test_rating_sort_uses_the_highest_vote_floor_that_fills_the_limit(fake):
    totals = {1000: 3, 200: 12, 50: 400}

    def discover(params):
        total = totals[params["vote_count.gte"]]
        return {"total_pages": 1, "total_results": total,
                "results": [{"id": i, "title": f"M{i}"} for i in range(min(total, 20))]}

    client = fake(base_routes(**{"/discover/movie": discover}))
    result = call(tools.discover_movies, year=2015, sort="rating", limit=10, origin_country="any")
    assert [p["vote_count.gte"] for p in client.params("/discover/movie")] == [1000, 200, 200]
    assert result["defaults_applied"] == {"min_votes": 200}
    assert result["returned"] == 10
    result = call(tools.discover_movies, year=2015, sort="rating", limit=100, origin_country="any")
    assert result["defaults_applied"] == {"min_votes": 50}


def test_rating_sort_keeps_the_callers_vote_floor(fake):
    client = fake(base_routes())
    result = call(tools.discover_movies, year=2015, sort="rating", min_votes=5, limit=1, origin_country="any")
    assert [p["vote_count.gte"] for p in client.params("/discover/movie")] == [5]
    assert result["defaults_applied"] == {}


# --- origin country default ------------------------------------------------------------------

def test_broad_searches_default_to_us_films(fake):
    client = fake(base_routes())
    result = call(tools.discover_movies, year=2015, genres=["Comedy"], limit=1)
    assert client.params("/discover/movie")[0]["with_origin_country"] == "US"
    assert result["defaults_applied"] == {"origin_country": "US"}


@pytest.mark.parametrize("args", [
    {"cast": ["Tom Hanks"]}, {"companies": ["Pixar"]}, {"original_language": "ko"}, {"origin_country": "any"},
])
def test_naming_people_studios_or_language_skips_the_origin_default(fake, args):
    client = fake(base_routes())
    result = call(tools.discover_movies, limit=1, **args)
    assert "with_origin_country" not in client.params("/discover/movie")[0]
    assert "origin_country" not in result["defaults_applied"]


def test_explicit_and_configured_origin_countries(fake, monkeypatch):
    client = fake(base_routes())
    call(tools.discover_movies, origin_country="jp", limit=1)
    assert client.params("/discover/movie")[0]["with_origin_country"] == "JP"
    monkeypatch.setenv("TMDB_ORIGIN_COUNTRY", "gb")
    call(tools.discover_movies, limit=1)
    assert client.params("/discover/movie")[1]["with_origin_country"] == "GB"
    monkeypatch.setenv("TMDB_ORIGIN_COUNTRY", "any")
    result = call(tools.discover_movies, limit=1)
    assert "with_origin_country" not in client.params("/discover/movie")[2]
    assert result["defaults_applied"] == {}


# --- money filters ---------------------------------------------------------------------------

def revenue_world(pages=10, per_page=20):
    """Movies 1..N sorted by revenue descending: movie i grossed (N + 1 - i) million."""
    count = pages * per_page

    def discover(params):
        page = params["page"]
        ids = range((page - 1) * per_page + 1, min(page * per_page, count) + 1)
        return {"total_pages": pages, "total_results": count,
                "results": [{"id": i, "title": f"M{i}", "release_date": "2013-01-01"} for i in ids]}

    def movie(movie_id):
        return {"revenue": (count + 1 - movie_id) * 1_000_000, "budget": movie_id * 100_000}

    return base_routes(**{"/discover/movie": discover, "/movie/*": movie})


def test_revenue_sort_with_a_cap_jumps_to_the_cut_off(fake):
    client = fake(revenue_world())
    result = call(tools.discover_movies, released_from="2011", released_to="2015", sort="revenue",
                  max_revenue="152M", limit=5)
    assert [r["id"] for r in result["results"]] == [49, 50, 51, 52, 53]
    assert result["results"][0]["revenue_usd"] == 152_000_000
    assert result["money_filter"]["complete"] is True
    assert result["total_results"] is None
    assert len(client.params("/discover/movie")) <= 7  # page 1 + ~4 probes + the scan, not 10 pages
    assert len([c for c in client.calls if c[0].startswith("/movie/")]) <= 30


def test_revenue_window_stops_at_the_lower_bound(fake):
    fake(revenue_world())
    result = call(tools.discover_movies, sort="revenue", min_revenue=150_000_000, max_revenue="$152 million", limit=50)
    assert [r["id"] for r in result["results"]] == [49, 50, 51]
    assert result["money_filter"]["complete"] is True


def test_revenue_cap_above_everything_starts_at_the_top(fake):
    fake(revenue_world())
    result = call(tools.discover_movies, sort="revenue", max_revenue="1B", limit=2)
    assert [r["id"] for r in result["results"]] == [1, 2]


def test_money_filter_on_another_sort_scans_and_skips_unknown_figures(fake):
    def movie(movie_id):
        if movie_id % 3 == 0:
            return {"revenue": 0}
        return {"revenue": 50_000_000 if movie_id % 2 else 500_000_000}

    client = fake(base_routes(**{"/movie/*": movie}))
    result = call(tools.discover_movies, sort="popularity", max_revenue="152M", limit=4, origin_country="any")
    assert [r["id"] for r in result["results"]] == [101, 103, 107, 109]  # odd, not a multiple of 3
    assert all(r["revenue_usd"] == 50_000_000 for r in result["results"])
    assert client.params("/discover/movie")[0]["sort_by"] == "popularity.desc"


def test_money_scan_reports_when_its_budget_runs_out(fake, monkeypatch):
    monkeypatch.setattr(tools, "MAX_SCANNED", 30)
    fake(base_routes(**{"/movie/*": lambda movie_id: {"revenue": 900_000_000}}))
    result = call(tools.discover_movies, max_revenue="152M", limit=5)
    assert result["results"] == []
    assert result["money_filter"]["complete"] is False
    assert result["money_filter"]["movies_checked"] == 40
    assert "narrow the other filters" in result["money_filter"]["note"]


def test_failed_detail_fetches_are_skipped_not_treated_as_the_boundary(fake):
    def movie(movie_id):
        if movie_id == 50:
            raise TmdbError("TMDB error 429: slow down", 429)
        return {"revenue": (201 - movie_id) * 1_000_000}

    routes = revenue_world()
    routes["/movie/*"] = movie
    fake(routes)
    result = call(tools.discover_movies, sort="revenue", max_revenue="152M", limit=3)
    assert [r["id"] for r in result["results"]] == [49, 51, 52]


def test_budget_filter(fake):
    fake(revenue_world())
    result = call(tools.discover_movies, sort="revenue", max_budget="0.5M", limit=10)
    assert [r["id"] for r in result["results"]] == [1, 2, 3, 4, 5]


@pytest.mark.parametrize("value, expected", [
    (152000000, 152_000_000), ("152M", 152_000_000), ("$152 million", 152_000_000),
    ("1.5B", 1_500_000_000), ("$1,200,000", 1_200_000), ("750k", 750_000),
])
def test_money_amounts(value, expected):
    assert tools._money_arg({"x": value}, "x") == expected


def test_bad_money_amount_is_a_tool_error(fake):
    fake(base_routes())
    assert "max_revenue must be a USD amount" in call(tools.discover_movies, max_revenue="lots")["error"]


def test_details_cover_every_row_and_large_results_are_compact(fake):
    client = fake(base_routes(**{"/movie/*": lambda movie_id: {"revenue": movie_id, "budget": 0}}))
    result = call(tools.discover_movies, include_details=True, limit=25)
    assert len([c for c in client.calls if c[0].startswith("/movie/")]) == 25
    assert all("revenue_usd" in r for r in result["results"])
    assert all("overview" not in r and "poster_url" not in r and "top_cast" not in r for r in result["results"])
    assert "compact" in result
    small = call(tools.discover_movies, include_details=True, limit=3)
    assert "overview" in small["results"][0] and "top_cast" in small["results"][0]
    assert "compact" not in small


MONEYED = {"revenue": 98_700_000, "budget": 20_000_000, "runtime": 129,
           "production_companies": [{"name": "Participant"}, {"name": "Anonymous Content"}],
           "release_dates": {"results": [{"iso_3166_1": "US", "release_dates": [{"type": 3, "certification": "R"}]}]},
           "credits": {"crew": [{"job": "Director", "name": "Tom McCarthy"}]}}


@pytest.mark.parametrize("tool, args", [
    (tools.discover_movies, {"limit": 2}),
    (tools.charts, {"chart": "popular", "limit": 2}),
    (tools.person, {"person": "Tom Hanks", "limit": 2}),
])
def test_list_tools_include_gross_rating_and_studio_by_default(fake, tool, args):
    routes = person_routes()
    routes.update({"/movie/popular": discover_page, "/movie/*": lambda movie_id: MONEYED})
    fake(routes)
    row = call(tool, **args)["results"][0]
    assert row["revenue_usd"] == 98_700_000
    assert row["certification"] == "R"
    assert row["companies"] == ["Participant", "Anonymous Content"]
    assert row["directors"] == ["Tom McCarthy"]


@pytest.mark.parametrize("tool, args", [
    (tools.discover_movies, {"limit": 2}),
    (tools.charts, {"chart": "popular", "limit": 2}),
    (tools.person, {"person": "Tom Hanks", "limit": 2}),
])
def test_details_can_be_turned_off(fake, tool, args):
    routes = person_routes()
    routes["/movie/popular"] = discover_page
    client = fake(routes)
    row = call(tool, include_details=False, **args)["results"][0]
    assert "revenue_usd" not in row
    assert not [c for c in client.calls if c[0].startswith("/movie/") and c[0] != "/movie/popular"]


def test_person_fetches_details_only_for_returned_credits(fake):
    client = fake(person_routes())
    result = call(tools.person, person="Tom Hanks", sort="release_date", limit=2)
    assert result["matching_credits"] == 5
    assert sorted(c[0] for c in client.calls if c[0].startswith("/movie/")) == ["/movie/9", "/movie/901"]


@pytest.mark.parametrize("tool, args", [
    (tools.discover_movies, {"limit": 1}),
    (tools.charts, {"chart": "popular", "limit": 1}),
    (tools.person, {"person": "Tom Hanks", "limit": 1}),
])
def test_configured_answer_format_is_passed_to_the_agent(fake, monkeypatch, tool, args):
    routes = person_routes()
    routes["/movie/popular"] = discover_page
    fake(routes)
    assert "answer_format" not in call(tool, **args)
    monkeypatch.setenv("TMDB_ANSWER_FORMAT", "Table: Year | Title | Gross")
    result = call(tool, **args)
    assert result["answer_format"] == "The user's saved preference for movie lists: Table: Year | Title | Gross"
    assert next(iter(result)) == "answer_format"


def test_details_are_cached_between_calls(fake):
    client = fake(base_routes(**{"/movie/*": lambda movie_id: {"revenue": 5}}))
    call(tools.discover_movies, include_details=True, limit=3)
    call(tools.discover_movies, include_details=True, limit=3)
    assert len([c for c in client.calls if c[0].startswith("/movie/")]) == 3


def test_company_without_an_exact_name_is_an_error_listing_candidates(fake):
    client = fake(base_routes())
    error = call(tools.discover_movies, companies=["Disney"])["error"]
    assert "No TMDB company is named 'Disney'. Closest: Disney+ (322033), Disney Türkiye (99981)" in error
    assert "Walt Disney Pictures" in error
    assert client.params("/discover/movie") == []


def test_near_exact_company_and_keyword_names_match(fake):
    client = fake(base_routes())
    result = call(tools.discover_movies, companies=["Lucasfilm"], keywords=["zombies"], limit=1)
    params = client.params("/discover/movie")[0]
    assert params["with_companies"] == "1"
    assert params["with_keywords"] == "12377"
    assert result["resolved"]["companies"][0]["name"] == "Lucasfilm Ltd."


def test_same_named_companies_are_all_included(fake):
    client = fake(base_routes())
    result = call(tools.discover_movies, companies=["A24", "Pixar"], limit=1)
    assert client.params("/discover/movie")[0]["with_companies"] == "293354|41077|3"
    assert result["resolved"]["companies"][0]["ids"] == [293354, 41077]
    assert result["resolved"]["companies"][0]["alternatives"] == [{"id": 279130, "name": "A25"}]
    call(tools.discover_movies, exclude_companies=["A24"], limit=1)
    assert client.params("/discover/movie")[1]["without_companies"] == "293354,41077"


def test_limit_spans_pages_and_stops_at_the_last_page(fake):
    client = fake(base_routes())
    result = call(tools.discover_movies, limit=100)
    assert [p["page"] for p in client.params("/discover/movie")] == [1, 2, 3]
    assert result["returned"] == 55
    assert result["total_results"] == 55


def test_revenue_sort_adds_details_with_unknown_money_as_null(fake):
    def details(params):
        assert params["append_to_response"] == "credits,release_dates"
        return {"budget": 0, "revenue": 1_500_000, "runtime": 101,
                "release_dates": {"results": [
                    {"iso_3166_1": "GB", "release_dates": [{"type": 3, "certification": "12A"}]},
                    {"iso_3166_1": "US", "release_dates": [{"type": 4, "certification": "R"},
                                                           {"type": 3, "certification": "PG-13"}]}]},
                "credits": {"cast": [{"name": "B", "order": 1}, {"name": "A", "order": 0}],
                            "crew": [{"job": "Director", "name": "D"}, {"job": "Director", "name": "D"}]},
                "production_companies": [{"name": "Studio"}]}
    routes = base_routes(**{f"/movie/{100 + i}": details for i in range(20)})
    client = fake(routes)
    result = call(tools.discover_movies, sort="revenue", limit=3)
    assert client.params("/discover/movie")[0]["sort_by"] == "revenue.desc"
    first = result["results"][0]
    assert first["revenue_usd"] == 1_500_000
    assert first["budget_usd"] is None
    assert first["certification"] == "PG-13"
    assert first["directors"] == ["D"]
    assert first["top_cast"] == ["A", "B"]


def test_unknown_genre_lists_the_valid_ones(fake):
    fake(base_routes())
    result = call(tools.discover_movies, genres=["Space Opera"])
    assert "Unknown genre 'Space Opera'" in result["error"]
    assert "Science Fiction" in result["error"]


def test_unresolvable_name_is_a_tool_error(fake):
    fake(base_routes())
    assert call(tools.discover_movies, cast=["Nobody Atall"]) == {"error": "No TMDB person matches 'Nobody Atall'"}


@pytest.mark.parametrize("args, message", [
    ({"sort": "best"}, "sort must be one of"),
    ({"cast": ["Tom Hanks"], "cast_mode": "both"}, "cast_mode must be 'all' or 'any'"),
    ({"released_from": "the 90s"}, "Dates must be YYYY or YYYY-MM-DD"),
    ({"min_rating": "high"}, "min_rating must be a number"),
])
def test_bad_arguments_are_tool_errors(fake, args, message):
    fake(base_routes())
    assert message in call(tools.discover_movies, **args)["error"]


def test_tmdb_failures_are_tool_errors(monkeypatch):
    def broken():
        raise TmdbError("TMDB error 401: Invalid API key", 401)
    monkeypatch.setattr(tools, "_client", broken)
    assert call(tools.charts, chart="popular") == {"error": "TMDB error 401: Invalid API key"}


def test_missing_token_is_reported_not_raised(monkeypatch):
    monkeypatch.delenv(tools.TOKEN_ENV, raising=False)
    assert tools._check_available() is False
    assert call(tools.search, query="Heat") == {"error": f"{tools.TOKEN_ENV} is not configured"}


# --- search / charts -------------------------------------------------------------------------

def test_search_people_returns_known_for(fake):
    fake(base_routes())
    result = call(tools.search, query="Chris Evans", type="person", limit=2)
    assert [r["id"] for r in result["results"]] == [1, 16828]
    assert result["results"][0]["known_for_department"] == "Writing"


def test_search_rejects_unknown_type(fake):
    fake(base_routes())
    assert "type must be one of" in call(tools.search, query="x", type="tv")["error"]


@pytest.mark.parametrize("chart, path, regional", [
    ("trending_week", "/trending/movie/week", False),
    ("top_rated", "/movie/top_rated", True),
    ("now_playing", "/movie/now_playing", True),
])
def test_charts_map_to_endpoints(fake, monkeypatch, chart, path, regional):
    monkeypatch.setenv("TMDB_REGION", "gb")
    client = fake(base_routes(**{path: discover_page}))
    result = call(tools.charts, chart=chart, limit=25)
    calls = client.params(path)
    assert [p["page"] for p in calls] == [1, 2]
    assert calls[0].get("region") == ("GB" if regional else None)
    assert len(result["results"]) == 25


# --- movie details ---------------------------------------------------------------------------

MOVIE = {
    "id": 568, "title": "Apollo 13", "original_title": "Apollo 13", "release_date": "1995-06-30",
    "runtime": 140, "budget": 52000000, "revenue": 355237933, "vote_average": 7.5, "vote_count": 6000,
    "popularity": 30.12, "genres": [{"id": 18, "name": "Drama"}], "imdb_id": "tt0112384",
    "production_companies": [{"name": "Imagine Entertainment"}], "belongs_to_collection": None,
    "credits": {"cast": [{"id": 31, "name": "Tom Hanks", "character": "Jim Lovell", "order": 0}],
                "crew": [{"job": "Director", "name": "Ron Howard"}, {"job": "Screenplay", "name": "William Broyles Jr."},
                         {"job": "Original Music Composer", "name": "James Horner"}]},
    "release_dates": {"results": [{"iso_3166_1": "US", "release_dates": [{"type": 3, "certification": "PG"}]}]},
    "keywords": {"keywords": [{"name": "nasa"}]},
    "watch/providers": {"results": {"US": {"link": "https://tmdb/watch", "flatrate": [{"provider_name": "Peacock"}],
                                           "rent": [{"provider_name": "Apple TV"}]}}},
}


def test_movie_details_by_title_picks_the_exact_match_with_most_votes(fake):
    search_results = {"results": [
        {"id": 1, "title": "Apollo 13: The Untold Story", "release_date": "1996-01-01", "vote_count": 5},
        {"id": 2, "title": "Apollo 13", "release_date": "2001-01-01", "vote_count": 3},
        {"id": 568, "title": "Apollo 13", "release_date": "1995-06-30", "vote_count": 6000}]}
    client = fake({"/search/movie": search_results, "/movie/568": MOVIE})
    result = call(tools.movie_details, title="apollo 13")
    movie = result["movie"]
    assert result["resolved"]["id"] == 568
    assert [a["id"] for a in result["resolved"]["alternatives"]] == [1, 2]
    assert client.params("/movie/568")[0]["append_to_response"] == \
        "credits,release_dates,keywords,watch/providers,external_ids"
    assert movie["certification"] == "PG"
    assert movie["directors"] == ["Ron Howard"]
    assert movie["writers"] == ["William Broyles Jr."]
    assert movie["composer"] == ["James Horner"]
    assert movie["revenue_usd"] == 355237933
    assert movie["where_to_watch"]["stream"] == ["Peacock"]
    assert movie["where_to_watch"]["rent"] == ["Apple TV"]
    assert movie["imdb_url"] == "https://www.imdb.com/title/tt0112384/"


def test_movie_details_by_id_skips_search(fake):
    client = fake({"/movie/568": MOVIE})
    result = call(tools.movie_details, movie_id=568)
    assert "resolved" not in result
    assert [c[0] for c in client.calls] == ["/movie/568"]


def test_movie_details_needs_an_id_or_title(fake):
    fake({})
    assert call(tools.movie_details) == {"error": "Give movie_id or title"}


# --- person ----------------------------------------------------------------------------------

def person_routes():
    return base_routes(**{"/person/31": {
        "id": 31, "name": "Tom Hanks", "known_for_department": "Acting", "imdb_id": "nm0000158",
        "biography": "word " * 400,
        "movie_credits": {
            "cast": [
                {"id": 13, "title": "Forrest Gump", "release_date": "1994-07-06", "vote_average": 8.5,
                 "vote_count": 27000, "popularity": 60, "character": "Forrest Gump"},
                {"id": 568, "title": "Apollo 13", "release_date": "1995-06-30", "vote_average": 7.5,
                 "vote_count": 6000, "popularity": 30, "character": "Jim Lovell"},
                {"id": 900, "title": "Oscars Night", "release_date": "2001-03-01", "vote_average": 9,
                 "vote_count": 300, "popularity": 1, "character": "Himself"},
                {"id": 901, "title": "Tiny Film", "release_date": "2010-01-01", "vote_average": 10,
                 "vote_count": 3, "popularity": 0.5, "character": ""},
            ],
            "crew": [
                {"id": 9, "title": "That Thing You Do!", "release_date": "1996-10-04", "vote_average": 6.9,
                 "vote_count": 800, "popularity": 10, "job": "Director"},
                {"id": 9, "title": "That Thing You Do!", "release_date": "1996-10-04", "vote_average": 6.9,
                 "vote_count": 800, "popularity": 10, "job": "Screenplay"},
                {"id": 77, "title": "Upcoming", "release_date": "", "vote_average": 0, "vote_count": 0,
                 "popularity": 5, "job": "Producer"},
            ]},
    }})


def test_person_director_role_filters_by_job(fake):
    fake(person_routes())
    result = call(tools.person, person="Tom Hanks", role="director")
    assert [(r["title"], r["roles"]) for r in result["results"]] == [("That Thing You Do!", ["Director"])]
    assert result["person"]["imdb_url"] == "https://www.imdb.com/name/nm0000158/"
    assert len(result["person"]["biography"]) <= tools.BIOGRAPHY_CHARS + 1


def test_person_any_role_merges_jobs_and_drops_self_appearances(fake):
    fake(person_routes())
    rows = call(tools.person, person="Tom Hanks", sort="release_date")["results"]
    assert [r["id"] for r in rows] == [901, 9, 568, 13, 77]
    assert rows[1]["roles"] == ["Director", "Screenplay"]
    assert rows[0]["roles"] == ["Actor"]
    with_self = call(tools.person, person="Tom Hanks", include_self=True)["results"]
    assert 900 in [r["id"] for r in with_self]


def test_person_rating_sort_applies_a_vote_floor_and_year_range(fake):
    fake(person_routes())
    result = call(tools.person, person="Tom Hanks", role="actor", sort="rating", year_from=1990, year_to=1999)
    assert [r["id"] for r in result["results"]] == [13, 568]
    assert result["defaults_applied"] == {"min_votes": tools.PERSON_RATING_VOTE_FLOOR}


def test_person_title_sort_is_ascending_by_default(fake):
    fake(person_routes())
    titles = [r["title"] for r in call(tools.person, person="31", sort="title")["results"]]
    assert titles == sorted(titles, key=str.casefold)


# --- registration ----------------------------------------------------------------------------

def test_registers_every_tool_in_the_tmdb_toolset():
    registered = []

    class Ctx:
        def register_tool(self, **kwargs):
            registered.append(kwargs)

    tools.register_tools(Ctx())
    assert [r["name"] for r in registered] == [
        "tmdb_discover_movies", "tmdb_search", "tmdb_movie_details", "tmdb_person", "tmdb_charts"]
    assert {r["toolset"] for r in registered} == {"tmdb"}
    assert all(r["schema"]["name"] == r["name"] for r in registered)
    assert all(r["check_fn"] is tools._check_available for r in registered)

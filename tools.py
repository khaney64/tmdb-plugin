"""TMDB movie tools for Hermes (toolset ``tmdb``).

The tools take names (people, studios, genres, keywords, streaming services) rather than TMDB ids
and resolve them here, so a question costs the model one tool call. Each response carries a
``resolved`` block naming what every name matched, with alternatives, so a wrong match (two actors
with the same name, a studio with many companies) is visible and can be retried with an id.
"""

from __future__ import annotations

import json
import os
import re
from concurrent.futures import ThreadPoolExecutor

try:
    from .client import IMAGE_BASE, TmdbClient, TmdbError, TtlCache
except ImportError:  # imported as a top-level module (tests, scripts/live_check.py)
    from client import IMAGE_BASE, TmdbClient, TmdbError, TtlCache

try:
    from agent.secret_scope import get_secret
except ImportError:  # outside Hermes (tests, scripts)
    def get_secret(name, default=None):
        return os.environ.get(name, default)

TOOLSET = "tmdb"
TOKEN_ENV = "TMDB_READ_ACCESS_TOKEN"
DEFAULT_REGION = "US"
DEFAULT_LANGUAGE = "en-US"
DEFAULT_ORIGIN_COUNTRY = "US"
ANY_COUNTRY = {"ANY", "ALL", "*", "WORLDWIDE"}
TMDB_WEB = "https://www.themoviedb.org"
REFERENCE_TTL_SECONDS = 24 * 3600
LOOKUP_TTL_SECONDS = 6 * 3600
MAX_LIMIT = 100
DETAIL_WORKERS = 5
MAX_PAGE = 500  # TMDB rejects page > 500
MAX_SCANNED = 300  # movies whose details a money-filtered scan may read
COMPACT_ABOVE = 20
COMPACT_DROPS = ("overview", "poster_url", "top_cast")
MONEY = re.compile(r"(\d+(?:\.\d+)?)\s*(k|m|mm|million|b|bn|billion)?")
MONEY_UNITS = {"": 1, "k": 1e3, "m": 1e6, "mm": 1e6, "million": 1e6, "b": 1e9, "bn": 1e9, "billion": 1e9}
RATING_VOTE_FLOORS = (1000, 200, 50)
PERSON_RATING_VOTE_FLOOR = 50
MAX_ALTERNATIVES = 4
OVERVIEW_CHARS = 300
BIOGRAPHY_CHARS = 800

SORT_FIELDS = {"popularity": "popularity", "rating": "vote_average", "revenue": "revenue",
               "release_date": "primary_release_date", "vote_count": "vote_count", "title": "title"}
GENRE_ALIASES = {"sci-fi": "science fiction", "scifi": "science fiction", "sf": "science fiction",
                 "science-fiction": "science fiction", "animated": "animation", "cartoon": "animation",
                 "kids": "family", "musical": "music", "suspense": "thriller", "doc": "documentary"}
WRITER_JOBS = {"Screenplay", "Writer", "Story", "Novel", "Author", "Characters", "Teleplay"}
PRODUCER_JOBS = {"Producer", "Executive Producer", "Co-Producer"}
ROLE_JOBS = {"director": {"Director"}, "writer": WRITER_JOBS, "producer": PRODUCER_JOBS}
PERSON_ROLES = ("any", "actor", "director", "writer", "producer", "crew")
PERSON_SORTS = {"popularity": "popularity", "rating": "rating", "release_date": "release_date",
                "vote_count": "votes", "title": "title"}
COMPANY_HINT = (". Studio brands span several companies: Disney is 'Walt Disney Pictures', 'Walt Disney Animation "
                "Studios', 'Pixar', 'Marvel Studios' and 'Lucasfilm Ltd.'; Warner is 'Warner Bros. Pictures'; "
                "Paramount is 'Paramount Pictures'; Fox is '20th Century Fox' (renamed '20th Century Studios' "
                "in 2020) and 'Fox Searchlight Pictures'.")
CORPORATE_SUFFIX = re.compile(r"\b(ltd|inc|llc|corp|corporation|co|company|gmbh|plc)\b\.?")
SELF_CHARACTER = re.compile(r"^\s*(self|himself|herself|themselves|themself)\b", re.IGNORECASE)
CHARTS = {"trending_day": "/trending/movie/day", "trending_week": "/trending/movie/week",
          "popular": "/movie/popular", "top_rated": "/movie/top_rated",
          "now_playing": "/movie/now_playing", "upcoming": "/movie/upcoming"}
SEARCH_KINDS = ("movie", "person", "company", "keyword", "collection")
DATE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
YEAR = re.compile(r"^\d{4}$")

_CACHE = TtlCache()


class ToolInputError(ValueError):
    """A problem with the arguments the model passed; reported back to it as a tool error."""


def tool_error(message: str) -> str:
    return json.dumps({"error": str(message)}, ensure_ascii=False)


def _secret(name: str, default: str | None = None) -> str | None:
    try:
        return get_secret(name, default)
    except Exception:
        return default


def _token() -> str:
    return (_secret(TOKEN_ENV) or "").strip()


def _client() -> TmdbClient:
    token = _token()
    if not token:
        raise TmdbError(f"{TOKEN_ENV} is not configured")
    return TmdbClient(token, cache=_CACHE)


def _region() -> str:
    return ((_secret("TMDB_REGION") or "").strip() or DEFAULT_REGION).upper()


def _language() -> str:
    return (_secret("TMDB_LANGUAGE") or "").strip() or DEFAULT_LANGUAGE


def _check_available() -> bool:
    return bool(_token())


# --- argument helpers -------------------------------------------------------------------------

def _as_list(value) -> list[str]:
    """A list argument; a plain string is split on commas and pipes ("Tom Hanks, Meg Ryan")."""
    if value is None:
        return []
    items = value if isinstance(value, (list, tuple)) else re.split(r"[,|]", str(value))
    return [str(item).strip() for item in items if str(item).strip()]


def _limit(value, default: int, maximum: int = MAX_LIMIT) -> int:
    if value is None:
        return default
    try:
        return max(1, min(int(value), maximum))
    except (TypeError, ValueError):
        raise ToolInputError(f"limit must be a number, got {value!r}") from None


def _number(args: dict, name: str):
    value = args.get(name)
    if value is None or value == "":
        return None
    try:
        return float(value) if "." in str(value) else int(value)
    except (TypeError, ValueError):
        raise ToolInputError(f"{name} must be a number, got {value!r}") from None


def _mode(args: dict, name: str, default: str) -> str:
    mode = str(args.get(name) or default).lower()
    if mode not in ("all", "any"):
        raise ToolInputError(f"{name} must be 'all' or 'any', got {mode!r}")
    return mode


def _join(ids, mode: str) -> str:
    return ("," if mode == "all" else "|").join(str(i) for i in ids)


def _date_bound(value, end: bool) -> str | None:
    """A YYYY or YYYY-MM-DD bound; a bare year means its first (from) or last (to) day."""
    if value is None or value == "":
        return None
    text = str(value).strip()
    if YEAR.match(text):
        return f"{text}-12-31" if end else f"{text}-01-01"
    if DATE.match(text):
        return text
    raise ToolInputError(f"Dates must be YYYY or YYYY-MM-DD, got {value!r}")


def _certification(value) -> str | None:
    if value is None or value == "":
        return None
    text = str(value).strip().upper().replace(" ", "")
    return re.sub(r"^(PG|NC)(\d+)$", r"\1-\2", text)


# --- formatting -------------------------------------------------------------------------------

def _year(release_date) -> int | None:
    text = str(release_date or "")
    return int(text[:4]) if text[:4].isdigit() else None


def _image(path, size: str = "w342") -> str | None:
    return f"{IMAGE_BASE}{size}{path}" if path else None


def _clip(text, limit: int) -> str:
    text = (text or "").strip()
    return text if len(text) <= limit else text[:limit].rsplit(" ", 1)[0] + "…"


def _money(value) -> int | None:
    """Budget/revenue in USD; TMDB stores 0 when nobody has entered the figure."""
    return value if isinstance(value, int) and value > 0 else None


def _movie_row(movie: dict, genre_names: dict) -> dict:
    row = {
        "id": movie.get("id"),
        "title": movie.get("title"),
        "release_date": movie.get("release_date") or None,
        "year": _year(movie.get("release_date")),
        "rating": movie.get("vote_average"),
        "votes": movie.get("vote_count"),
        "popularity": round(movie.get("popularity") or 0, 1),
        "genres": [genre_names.get(g, str(g)) for g in movie.get("genre_ids") or []],
        "original_language": movie.get("original_language"),
        "overview": _clip(movie.get("overview"), OVERVIEW_CHARS),
        "url": f"{TMDB_WEB}/movie/{movie.get('id')}",
        "poster_url": _image(movie.get("poster_path")),
    }
    if movie.get("original_title") and movie.get("original_title") != movie.get("title"):
        row["original_title"] = movie["original_title"]
    return row


def _release_certification(release_dates: dict | None, region: str) -> str | None:
    """The region's rating (e.g. PG-13), preferring the theatrical release (type 3)."""
    for country in (release_dates or {}).get("results") or []:
        if country.get("iso_3166_1") != region:
            continue
        rated = [d for d in country.get("release_dates") or [] if d.get("certification")]
        rated.sort(key=lambda d: (d.get("type") != 3, d.get("type") or 9))
        return rated[0]["certification"] if rated else None
    return None


def _crew_names(credits: dict | None, jobs, limit: int | None = None) -> list[str]:
    names: list[str] = []
    for member in (credits or {}).get("crew") or []:
        if member.get("job") in jobs and member.get("name") not in names:
            names.append(member.get("name"))
    return names[:limit] if limit else names


def _cast(credits: dict | None, limit: int) -> list[dict]:
    cast = sorted((credits or {}).get("cast") or [], key=lambda c: c.get("order", 999))
    return [{"id": c.get("id"), "name": c.get("name"), "character": c.get("character") or None}
            for c in cast[:limit]]


# --- lookups ----------------------------------------------------------------------------------

def _alternatives(results: list, match: dict, describe) -> list[dict]:
    return [describe(r) for r in results if r is not match][:MAX_ALTERNATIVES]


def _normalized(text: str) -> str:
    """Name for loose comparison: no punctuation (except + and &, so 'Disney+' stays distinct from
    'Disney') or company suffix, and each word singular, so 'Lucasfilm' matches 'Lucasfilm Ltd.'
    and 'zombies' matches 'zombie'."""
    words = re.findall(r"\w+|[+&]", CORPORATE_SUFFIX.sub(" ", text.casefold()))
    return " ".join(w[:-1] if len(w) > 3 and w.endswith("s") and not w.endswith("ss") else w for w in words)


def _describe_person(person: dict) -> dict:
    return {"id": person.get("id"), "name": person.get("name"),
            "known_for_department": person.get("known_for_department"),
            "known_for": [k.get("title") or k.get("name") for k in person.get("known_for") or []][:3]}


def _describe_named(item: dict) -> dict:
    described = {"id": item.get("id"), "name": item.get("name")}
    if item.get("origin_country"):
        described["origin_country"] = item["origin_country"]
    return described


def _resolve(client, kind: str, name: str) -> dict:
    """Map a person/company/keyword name (or a numeric TMDB id) to an id, with the runners-up.

    People: the most popular exact name, else TMDB's best match (person search ranks well).
    Companies and keywords: only an exact or near-exact name. Their search ranks poorly ('Disney'
    puts Disney+ and Disney Türkiye before Walt Disney Pictures), so anything else is an error that
    lists the candidates. Same-named companies (TMDB has two 'A24's) are all kept, in ``ids``."""
    if name.isdigit():
        return {"input": name, "id": int(name)}
    params = {"query": name}
    if kind == "person":
        params.update(include_adult=False, language=_language())
    results = (client.get(f"/search/{kind}", params, ttl=LOOKUP_TTL_SECONDS).get("results") or [])
    if not results:
        raise ToolInputError(f"No TMDB {kind} matches {name!r}")
    wanted = name.casefold()
    exact = [r for r in results if (r.get("name") or "").casefold() == wanted]
    if kind == "person":
        match = max(exact, key=lambda r: r.get("popularity") or 0) if exact else results[0]
        resolved = {"input": name, **_describe_person(match)}
        alternatives = _alternatives(results, match, _describe_person)
    else:
        matches = exact or [r for r in results if _normalized(r.get("name") or "") == _normalized(name)]
        if not matches:
            closest = ", ".join("{} ({})".format(r.get("name"), r.get("id")) for r in results[:6])
            raise ToolInputError(f"No TMDB {kind} is named {name!r}. Closest: {closest}. Retry with an exact "
                                 f"name or id{COMPANY_HINT if kind == 'company' else '.'}")
        resolved = {"input": name, **_describe_named(matches[0])}
        if len(matches) > 1:
            resolved["ids"] = [m.get("id") for m in matches]
        alternatives = [_describe_named(r) for r in results if r not in matches][:MAX_ALTERNATIVES]
    if alternatives:
        resolved["alternatives"] = alternatives
    return resolved


def _ids(entries: list[dict], mode: str) -> str:
    """Join resolved ids; same-named companies count as one, so they are OR'd in 'any' mode only
    (TMDB cannot group, so 'all' keeps each entry's first id)."""
    if mode == "all":
        return _join([e["id"] for e in entries], mode)
    return _join([i for e in entries for i in e.get("ids") or [e["id"]]], mode)


def _genre_names(client) -> dict[int, str]:
    data = client.get("/genre/movie/list", {"language": _language()}, ttl=REFERENCE_TTL_SECONDS)
    return {g["id"]: g["name"] for g in data.get("genres") or []}


def _genre_ids(client, names: list[str]) -> list[int]:
    genres = _genre_names(client)
    by_name = {name.casefold(): gid for gid, name in genres.items()}
    ids = []
    for name in names:
        if name.isdigit():
            ids.append(int(name))
            continue
        key = GENRE_ALIASES.get(name.casefold(), name.casefold())
        if key not in by_name:
            raise ToolInputError(f"Unknown genre {name!r}. TMDB movie genres: {', '.join(sorted(genres.values()))}. "
                                 "For themes such as 'time travel' or 'heist' use keywords instead.")
        ids.append(by_name[key])
    return ids


def _provider_ids(client, names: list[str], region: str) -> list[dict]:
    data = client.get("/watch/providers/movie", {"watch_region": region, "language": _language()},
                      ttl=REFERENCE_TTL_SECONDS)
    providers = data.get("results") or []
    resolved = []
    for name in names:
        if name.isdigit():
            resolved.append({"input": name, "id": int(name)})
            continue
        wanted = name.casefold()
        matches = [p for p in providers if (p.get("provider_name") or "").casefold() == wanted]
        if not matches:
            matches = sorted((p for p in providers if wanted in (p.get("provider_name") or "").casefold()),
                             key=lambda p: p.get("display_priority") or 999)
        if not matches:
            raise ToolInputError(f"No streaming service named {name!r} in region {region}")
        resolved.append({"input": name, "id": matches[0]["provider_id"], "name": matches[0]["provider_name"]})
    return resolved


def _paged(client, path: str, params: dict, limit: int) -> tuple[list[dict], int]:
    results: list[dict] = []
    total = 0
    page = 1
    while len(results) < limit:
        data = client.get(path, {**params, "page": page})
        total = data.get("total_results") or total
        batch = data.get("results") or []
        results.extend(batch)
        if not batch or page >= (data.get("total_pages") or 1):
            break
        page += 1
    return results[:limit], total


def _summary(client, movie_id: int, region: str) -> dict:
    """Money, certification, runtime, directors, top cast and companies for one movie. Cached in
    trimmed form: full details with credits run to tens of KB each."""
    key = f"summary:{movie_id}:{region}:{_language()}"
    cached = _CACHE.get(key)
    if cached is not None:
        return cached
    details = client.get(f"/movie/{movie_id}", {"language": _language(), "append_to_response": "credits,release_dates"})
    summary = {
        "budget_usd": _money(details.get("budget")),
        "revenue_usd": _money(details.get("revenue")),
        "runtime_minutes": details.get("runtime") or None,
        "certification": _release_certification(details.get("release_dates"), region),
        "directors": _crew_names(details.get("credits"), {"Director"}),
        "top_cast": [c["name"] for c in _cast(details.get("credits"), 5)],
        "companies": [c.get("name") for c in details.get("production_companies") or []],
    }
    _CACHE.set(key, summary, LOOKUP_TTL_SECONDS)
    return summary


def _summaries(client, movie_ids: list[int], region: str) -> dict[int, dict]:
    def fetch(movie_id):
        try:
            return movie_id, _summary(client, movie_id, region)
        except TmdbError as ex:
            return movie_id, {"details_error": str(ex)}

    with ThreadPoolExecutor(max_workers=DETAIL_WORKERS) as pool:
        return dict(pool.map(fetch, movie_ids))


def _wants_details(args: dict) -> bool:
    """Gross, budget, age rating, director and studio are on by default (cached per movie)."""
    value = args.get("include_details")
    return True if value is None else bool(value) and str(value).lower() != "false"


def _add_details(client, rows: list[dict], region: str, summaries: dict | None = None) -> None:
    if summaries is None:
        summaries = _summaries(client, [r["id"] for r in rows], region)
    for row in rows:
        row.update(summaries.get(row["id"]) or {})


def _finish_list(result: dict) -> dict:
    """Trim long lists and pass on the operator's answer format (TMDB_ANSWER_FORMAT)."""
    rows = result.get("results") or []
    if len(rows) > COMPACT_ABOVE:
        for row in rows:
            for field in COMPACT_DROPS:
                row.pop(field, None)
        result["compact"] = f"Over {COMPACT_ABOVE} results: overview, poster_url and top_cast omitted."
    answer_format = (_secret("TMDB_ANSWER_FORMAT") or "").strip()
    if answer_format:  # first key, so the agent reads it before the rows
        return {"answer_format": f"The user's saved preference for movie lists: {answer_format}", **result}
    return result


def _money_arg(args: dict, name: str) -> int | None:
    """A USD amount: 152000000, '152M', '$152 million', '1.5B'."""
    value = args.get(name)
    if value is None or value == "":
        return None
    text = str(value).strip().lower().replace("$", "").replace(",", "").replace("usd", "").strip()
    match = MONEY.fullmatch(text)
    if not match:
        raise ToolInputError(f"{name} must be a USD amount such as 152000000 or '152M', got {value!r}")
    return int(float(match.group(1)) * MONEY_UNITS[match.group(2) or ""])


def _in_bounds(summary: dict, bounds: dict) -> bool:
    """Unknown money (TMDB has no figure) never satisfies a money filter."""
    for field, (low, high) in bounds.items():
        value = summary.get(field)
        if value is None or (low is not None and value < low) or (high is not None and value > high):
            return False
    return True


def _scan(client, params: dict, bounds: dict, limit: int, region: str, start_page: int = 1,
          before=None, after=None) -> tuple[list[tuple[dict, dict]], int, bool]:
    """Walk discover pages from ``start_page``, fetching each movie's summary, keeping those within
    ``bounds``. ``before``/``after`` (revenue -> bool) skip movies ahead of a sorted revenue window
    and end the walk past it. Returns (movie, summary) pairs, movies scanned, and whether the whole
    candidate range was covered (False when the scan budget ran out first)."""
    kept: list[tuple[dict, dict]] = []
    scanned = 0
    page = start_page
    while True:
        data = client.get("/discover/movie", {**params, "page": page})
        movies = data.get("results") or []
        summaries = _summaries(client, [m["id"] for m in movies], region)
        for movie in movies:
            scanned += 1
            summary = summaries[movie["id"]]
            if "details_error" in summary:  # e.g. rate limited: skip it, don't mistake it for no revenue
                continue
            revenue = summary.get("revenue_usd")
            if before and before(revenue):
                continue
            if after and after(revenue):
                return kept, scanned, True
            if _in_bounds(summary, bounds):
                kept.append((movie, summary))
                if len(kept) >= limit:
                    return kept, scanned, True
        last_page = min(data.get("total_pages") or 1, MAX_PAGE)
        if not movies or page >= last_page:
            return kept, scanned, True
        if scanned >= MAX_SCANNED:
            return kept, scanned, False
        page += 1


def _revenue_window_start(client, params: dict, region: str, before) -> int | None:
    """First page whose last movie is not ahead of the revenue window, by binary search over the
    revenue-sorted pages (about 9 probes for TMDB's 500-page maximum). None if no page reaches it."""
    def last_revenue(page: int):
        movies = client.get("/discover/movie", {**params, "page": page}).get("results") or []
        return _summary(client, movies[-1]["id"], region).get("revenue_usd") if movies else None

    first = client.get("/discover/movie", {**params, "page": 1})
    pages = min(first.get("total_pages") or 1, MAX_PAGE)
    if not first.get("results") or before(last_revenue(pages)):
        return None
    low, high = 1, pages
    while low < high:
        middle = (low + high) // 2
        if before(last_revenue(middle)):
            low = middle + 1
        else:
            high = middle
    return low


# --- tools ------------------------------------------------------------------------------------

def discover_movies(args: dict) -> dict:
    client = _client()
    region = _region()
    params: dict = {"language": _language(), "include_adult": False, "include_video": False}
    resolved: dict = {}
    defaults: dict = {}

    if args.get("year"):
        params["primary_release_year"] = _number(args, "year")
    params["primary_release_date.gte"] = _date_bound(args.get("released_from"), end=False)
    params["primary_release_date.lte"] = _date_bound(args.get("released_to"), end=True)

    for field, kind, param, default_mode in (("cast", "person", "with_cast", "all"),
                                             ("crew", "person", "with_crew", "all"),
                                             ("companies", "company", "with_companies", "any"),
                                             ("keywords", "keyword", "with_keywords", "all")):
        names = _as_list(args.get(field))
        if names:
            entries = [_resolve(client, kind, n) for n in names]
            resolved[field] = entries
            params[param] = _ids(entries, _mode(args, f"{field}_mode", default_mode))
    for field, kind, param in (("exclude_companies", "company", "without_companies"),
                               ("exclude_keywords", "keyword", "without_keywords")):
        names = _as_list(args.get(field))
        if names:
            entries = [_resolve(client, kind, n) for n in names]
            resolved[field] = entries
            params[param] = _join([i for e in entries for i in e.get("ids") or [e["id"]]], "all")

    genres = _as_list(args.get("genres"))
    if genres:
        params["with_genres"] = _join(_genre_ids(client, genres), _mode(args, "genres_mode", "all"))
    excluded_genres = _as_list(args.get("exclude_genres"))
    if excluded_genres:
        params["without_genres"] = _join(_genre_ids(client, excluded_genres), "all")

    certification_country = str(args.get("certification_country") or region).upper()
    for field, param in (("certification", "certification"), ("certification_min", "certification.gte"),
                         ("certification_max", "certification.lte")):
        value = _certification(args.get(field))
        if value:
            params[param] = value
            params["certification_country"] = certification_country

    for field, param in (("min_rating", "vote_average.gte"), ("max_rating", "vote_average.lte"),
                         ("min_votes", "vote_count.gte"), ("runtime_min", "with_runtime.gte"),
                         ("runtime_max", "with_runtime.lte")):
        params[param] = _number(args, field)
    params["with_original_language"] = (str(args.get("original_language") or "").strip().lower() or None)
    origin = str(args.get("origin_country") or "").strip().upper()
    if origin:
        params["with_origin_country"] = None if origin in ANY_COUNTRY else origin
    elif not any(args.get(f) for f in ("cast", "crew", "companies", "original_language")):
        # Broad list questions default to the configured origin country (US); naming people, studios
        # or a language means the user already chose (Jackie Chan, Studio Ghibli, Korean films).
        origin = ((_secret("TMDB_ORIGIN_COUNTRY") or "").strip() or DEFAULT_ORIGIN_COUNTRY).upper()
        if origin not in ANY_COUNTRY:
            params["with_origin_country"] = origin
            defaults["origin_country"] = origin

    services = _as_list(args.get("streaming_on"))
    if services:
        providers = _provider_ids(client, services, region)
        resolved["streaming_on"] = providers
        params["with_watch_providers"] = _join([p["id"] for p in providers], "any")
        params["watch_region"] = region
        monetization = _as_list(args.get("watch_monetization"))
        if monetization:
            params["with_watch_monetization_types"] = _join(monetization, "any")

    sort = str(args.get("sort") or "popularity").lower()
    if sort not in SORT_FIELDS:
        raise ToolInputError(f"sort must be one of {', '.join(SORT_FIELDS)}, got {sort!r}")
    order = str(args.get("order") or ("asc" if sort == "title" else "desc")).lower()
    if order not in ("asc", "desc"):
        raise ToolInputError(f"order must be 'asc' or 'desc', got {order!r}")
    params["sort_by"] = f"{SORT_FIELDS[sort]}.{order}"
    params = {k: v for k, v in params.items() if v is not None}
    limit = _limit(args.get("limit"), 20)
    bounds = {}
    for field, low_arg, high_arg in (("revenue_usd", "min_revenue", "max_revenue"),
                                     ("budget_usd", "min_budget", "max_budget")):
        low, high = _money_arg(args, low_arg), _money_arg(args, high_arg)
        if low is not None or high is not None:
            bounds[field] = (low, high)

    if sort == "rating" and "vote_count.gte" not in params:
        # Highest vote floor that still fills the request: 1000 keeps 'best of 2015' to films people
        # saw; niche filters (1990s Korean films) fall back to lower floors instead of returning nothing.
        for floor in RATING_VOTE_FLOORS:
            params["vote_count.gte"] = floor
            first = client.get("/discover/movie", {**params, "page": 1})
            if (first.get("total_results") or 0) >= limit:
                break
        defaults["min_votes"] = floor

    money_filter = None
    if bounds:
        # TMDB can sort by revenue but not filter on it, so money filters read each movie's details.
        low, high = bounds.get("revenue_usd", (None, None))
        before = after = None
        start = 1
        if sort == "revenue" and "revenue_usd" in bounds:
            if order == "desc":
                before = (lambda r: r is not None and r > high) if high is not None else None
                after = lambda r: r is None or (low is not None and r < low)  # noqa: E731
            else:
                before = lambda r: r is None or (low is not None and r < low)  # noqa: E731
                after = (lambda r: r is not None and r > high) if high is not None else None
            if before:
                start = _revenue_window_start(client, params, region, before)
        if start is None:
            pairs, scanned, complete = [], 0, True
        else:
            pairs, scanned, complete = _scan(client, params, bounds, limit, region, start, before, after)
        movies = [m for m, _ in pairs]
        summaries = {m["id"]: s for m, s in pairs}
        total = None
        money_filter = {"bounds": {k: {"min": lo, "max": hi} for k, (lo, hi) in bounds.items()},
                        "movies_checked": scanned, "complete": complete}
        if not complete:
            money_filter["note"] = (f"Stopped after checking {scanned} movies; narrow the other filters "
                                    "(years, genres, min_votes) or sort by revenue to search further.")
    else:
        movies, total = _paged(client, "/discover/movie", params, limit)
        summaries = None

    genre_names = _genre_names(client)
    rows = [_movie_row(m, genre_names) for m in movies]
    if summaries is not None or _wants_details(args) or sort == "revenue":
        _add_details(client, rows, region, summaries)

    hidden = {"language", "include_adult", "include_video"}
    result = {"total_results": total, "returned": len(rows),
              "tmdb_filters": {k: v for k, v in params.items() if k not in hidden},
              "resolved": resolved, "defaults_applied": defaults, "results": rows}
    if money_filter:
        result["money_filter"] = money_filter
    return _finish_list(result)


def search(args: dict) -> dict:
    client = _client()
    query = str(args.get("query") or "").strip()
    if not query:
        raise ToolInputError("query is required")
    kind = str(args.get("type") or "movie").lower()
    if kind not in SEARCH_KINDS:
        raise ToolInputError(f"type must be one of {', '.join(SEARCH_KINDS)}, got {kind!r}")
    params: dict = {"query": query}
    if kind in ("movie", "person", "collection"):
        params.update(include_adult=False, language=_language())
    if kind == "movie":
        params["primary_release_year"] = _number(args, "year")
    data = client.get(f"/search/{kind}", params, ttl=LOOKUP_TTL_SECONDS)
    results = (data.get("results") or [])[:_limit(args.get("limit"), 10, 20)]
    if kind == "movie":
        genre_names = _genre_names(client)
        rows = [_movie_row(m, genre_names) for m in results]
    elif kind == "person":
        rows = [{**_describe_person(p), "popularity": round(p.get("popularity") or 0, 1)} for p in results]
    else:
        rows = [_describe_named(r) for r in results]
    return {"type": kind, "query": query, "total_results": data.get("total_results"), "results": rows}


def _find_movie(client, title: str, year) -> tuple[int, dict]:
    data = client.get("/search/movie", {"query": title, "primary_release_year": year, "include_adult": False,
                                        "language": _language()}, ttl=LOOKUP_TTL_SECONDS)
    results = data.get("results") or []
    if not results:
        raise ToolInputError(f"No TMDB movie matches {title!r}" + (f" from {year}" if year else ""))
    wanted = title.casefold()
    exact = [m for m in results if wanted in ((m.get("title") or "").casefold(),
                                              (m.get("original_title") or "").casefold())]
    match = max(exact, key=lambda m: m.get("vote_count") or 0) if exact else results[0]

    def describe(m):
        return {"id": m.get("id"), "title": m.get("title"), "year": _year(m.get("release_date"))}

    resolved = {"input": title, **describe(match)}
    alternatives = _alternatives(results, match, describe)
    if alternatives:
        resolved["alternatives"] = alternatives
    return match["id"], resolved


def movie_details(args: dict) -> dict:
    client = _client()
    region = _region()
    movie_id = _number(args, "movie_id")
    resolved = None
    if movie_id is None:
        title = str(args.get("title") or "").strip()
        if not title:
            raise ToolInputError("Give movie_id or title")
        movie_id, resolved = _find_movie(client, title, _number(args, "year"))
    append = ["credits", "release_dates", "keywords", "watch/providers", "external_ids"]
    if args.get("include_recommendations"):
        append.append("recommendations")
    d = client.get(f"/movie/{int(movie_id)}", {"language": _language(), "append_to_response": ",".join(append)})

    credits = d.get("credits")
    imdb_id = d.get("imdb_id") or (d.get("external_ids") or {}).get("imdb_id")
    providers = ((d.get("watch/providers") or {}).get("results") or {}).get(region) or {}
    collection = d.get("belongs_to_collection") or {}
    movie = {
        "id": d.get("id"),
        "title": d.get("title"),
        "original_title": d.get("original_title"),
        "tagline": d.get("tagline") or None,
        "overview": d.get("overview"),
        "release_date": d.get("release_date") or None,
        "status": d.get("status"),
        "runtime_minutes": d.get("runtime") or None,
        "certification": _release_certification(d.get("release_dates"), region),
        "certification_region": region,
        "genres": [g.get("name") for g in d.get("genres") or []],
        "rating": d.get("vote_average"),
        "votes": d.get("vote_count"),
        "popularity": round(d.get("popularity") or 0, 1),
        "budget_usd": _money(d.get("budget")),
        "revenue_usd": _money(d.get("revenue")),
        "directors": _crew_names(credits, {"Director"}),
        "writers": _crew_names(credits, WRITER_JOBS),
        "producers": _crew_names(credits, {"Producer"}, 5),
        "composer": _crew_names(credits, {"Original Music Composer"}, 2),
        "cinematographer": _crew_names(credits, {"Director of Photography"}, 2),
        "cast": _cast(credits, 10),
        "production_companies": [c.get("name") for c in d.get("production_companies") or []],
        "production_countries": [c.get("name") for c in d.get("production_countries") or []],
        "original_language": d.get("original_language"),
        "collection": collection.get("name"),
        "collection_id": collection.get("id"),
        "keywords": [k.get("name") for k in (d.get("keywords") or {}).get("keywords") or []][:15],
        "where_to_watch": {
            "region": region,
            "stream": [p.get("provider_name") for p in providers.get("flatrate") or []],
            "free": [p.get("provider_name") for p in (providers.get("free") or []) + (providers.get("ads") or [])],
            "rent": [p.get("provider_name") for p in providers.get("rent") or []],
            "buy": [p.get("provider_name") for p in providers.get("buy") or []],
            "link": providers.get("link"),
            "source": "JustWatch",
        },
        "imdb_id": imdb_id,
        "imdb_url": f"https://www.imdb.com/title/{imdb_id}/" if imdb_id else None,
        "homepage": d.get("homepage") or None,
        "url": f"{TMDB_WEB}/movie/{d.get('id')}",
        "poster_url": _image(d.get("poster_path"), "w500"),
    }
    if args.get("include_recommendations"):
        movie["recommendations"] = [
            {"id": r.get("id"), "title": r.get("title"), "year": _year(r.get("release_date")),
             "rating": r.get("vote_average")}
            for r in ((d.get("recommendations") or {}).get("results") or [])[:10]]
    result = {"movie": movie}
    if resolved:
        result["resolved"] = resolved
    return result


def person(args: dict) -> dict:
    client = _client()
    name = str(args.get("person") or "").strip()
    if not name:
        raise ToolInputError("person is required (a name or TMDB person id)")
    role = str(args.get("role") or "any").lower()
    if role not in PERSON_ROLES:
        raise ToolInputError(f"role must be one of {', '.join(PERSON_ROLES)}, got {role!r}")
    sort = str(args.get("sort") or "popularity").lower()
    if sort not in PERSON_SORTS:
        raise ToolInputError(f"sort must be one of {', '.join(PERSON_SORTS)}, got {sort!r}")
    order = str(args.get("order") or ("asc" if sort == "title" else "desc")).lower()
    if order not in ("asc", "desc"):
        raise ToolInputError(f"order must be 'asc' or 'desc', got {order!r}")

    resolved = _resolve(client, "person", name)
    d = client.get(f"/person/{resolved['id']}",
                   {"language": _language(), "append_to_response": "movie_credits,external_ids"})
    credits = d.get("movie_credits") or {}
    movies: dict[int, dict] = {}

    def add(credit: dict, label: str) -> None:
        row = movies.setdefault(credit.get("id"), {
            "id": credit.get("id"), "title": credit.get("title"),
            "release_date": credit.get("release_date") or None, "year": _year(credit.get("release_date")),
            "rating": credit.get("vote_average"), "votes": credit.get("vote_count"),
            "popularity": round(credit.get("popularity") or 0, 1), "roles": [],
            "url": f"{TMDB_WEB}/movie/{credit.get('id')}"})
        if label not in row["roles"]:
            row["roles"].append(label)

    if role in ("any", "actor"):
        for credit in credits.get("cast") or []:
            character = (credit.get("character") or "").strip()
            if SELF_CHARACTER.match(character) and not args.get("include_self"):
                continue
            add(credit, f"Actor ({character})" if character else "Actor")
    if role != "actor":
        for credit in credits.get("crew") or []:
            job = credit.get("job") or credit.get("department") or "Crew"
            if role in ("any", "crew") or job in ROLE_JOBS[role]:
                add(credit, job)

    rows = list(movies.values())
    year_from, year_to = _number(args, "year_from"), _number(args, "year_to")
    if year_from or year_to:
        rows = [r for r in rows if r["year"] and (not year_from or r["year"] >= year_from)
                and (not year_to or r["year"] <= year_to)]
    defaults = {}
    min_votes = _number(args, "min_votes")
    if min_votes is None and sort == "rating":
        min_votes = PERSON_RATING_VOTE_FLOOR
        defaults["min_votes"] = min_votes
    if min_votes:
        rows = [r for r in rows if (r["votes"] or 0) >= min_votes]

    key = PERSON_SORTS[sort]
    dated = [r for r in rows if r.get(key) not in (None, "")]
    undated = [r for r in rows if r.get(key) in (None, "")]
    dated.sort(key=lambda r: r[key].casefold() if isinstance(r[key], str) and key == "title" else r[key],
               reverse=order == "desc")
    rows = dated + undated

    matching = len(rows)
    rows = rows[:_limit(args.get("limit"), 25)]
    if _wants_details(args):
        _add_details(client, rows, _region())
    imdb_id = d.get("imdb_id") or (d.get("external_ids") or {}).get("imdb_id")
    return _finish_list({
        "person": {
            "id": d.get("id"), "name": d.get("name"), "known_for_department": d.get("known_for_department"),
            "birthday": d.get("birthday"), "deathday": d.get("deathday"),
            "place_of_birth": d.get("place_of_birth"), "biography": _clip(d.get("biography"), BIOGRAPHY_CHARS),
            "imdb_url": f"https://www.imdb.com/name/{imdb_id}/" if imdb_id else None,
            "url": f"{TMDB_WEB}/person/{d.get('id')}", "profile_url": _image(d.get("profile_path"), "w185"),
        },
        "resolved": resolved, "role": role, "defaults_applied": defaults,
        "matching_credits": matching, "results": rows,
    })


def charts(args: dict) -> dict:
    client = _client()
    chart = str(args.get("chart") or "").lower()
    if chart not in CHARTS:
        raise ToolInputError(f"chart must be one of {', '.join(CHARTS)}, got {chart!r}")
    params: dict = {"language": _language()}
    if chart.startswith(("popular", "top_rated", "now_playing", "upcoming")):
        params["region"] = _region()
    movies, total = _paged(client, CHARTS[chart], params, _limit(args.get("limit"), 20))
    genre_names = _genre_names(client)
    rows = [_movie_row(m, genre_names) for m in movies]
    if _wants_details(args):
        _add_details(client, rows, _region())
    return _finish_list({"chart": chart, "region": params.get("region"), "total_results": total,
                         "results": rows})


# --- registration -----------------------------------------------------------------------------

def _handler(tool):
    def handle(args: dict, **kw) -> str:
        try:
            return json.dumps(tool(args or {}), ensure_ascii=False)
        except (TmdbError, ValueError) as ex:
            return tool_error(str(ex))
    return handle


NAMES = {"type": "array", "items": {"type": "string"}}
DETAILS_PARAM = {"type": "boolean", "description": (
    "Default true: each row also gets certification (age rating), revenue_usd, budget_usd, runtime, "
    "directors, top_cast and companies (one cached call per movie). Set false for a quicker bare list.")}
ANSWER_FORMAT_NOTE = ("When a result has answer_format, it is the user's own saved layout for movie "
                      "lists: present the movies that way, with every column it names (commentary may "
                      "follow the table), unless the user asks for a different layout in this conversation.")
MODE = {"type": "string", "enum": ["all", "any"]}

DISCOVER_SCHEMA = {
    "name": "tmdb_discover_movies",
    "description": (
        "Find movies on TMDB matching filters, sorted. Covers questions like 'top movies of 2015', "
        "'Tom Hanks movies with Meg Ryan', 'highest-grossing Pixar films', 'PG-13 sci-fi from the 90s "
        "on Netflix'. Pass names, not ids: people, studios, keywords and streaming services are "
        "resolved for you, and `resolved` shows each match with alternatives. If a match is wrong "
        "(e.g. two actors with one name), call again with the right id as a string. Studios and "
        "keywords must match a TMDB name (near) exactly; otherwise the error lists candidates to retry "
        "with. Sort guide: 'best'/'highest rated' -> rating (unless min_votes is set, the highest vote "
        "floor of 1000/200/50 that still fills the limit is applied); 'biggest'/'highest grossing'/"
        "'box office' -> revenue (results then include revenue_usd, worldwide lifetime gross, null when "
        "TMDB has no figure); 'popular' -> popularity, which measures CURRENT activity on TMDB, not "
        "popularity at release. Gross/budget conditions ('grossed under $152M', 'budget over $100M') "
        "-> min_revenue/max_revenue/min_budget/max_budget; with sort=revenue they jump straight to the "
        "cut-off, so 'top grossing under X' is one call. For a span of years use released_from/"
        "released_to in ONE call, not a call per year. Broad searches default to US-origin films "
        "(defaults_applied.origin_country; say so in the answer); naming cast, crew, companies or "
        "original_language skips that default; set origin_country ONLY when the user names a country or "
        "asks for international/foreign/worldwide films ('any'). Ratings are TMDB "
        "user scores (0-10), not IMDb/Rotten Tomatoes. 20 results by default; raise limit for more "
        f"(over {COMPACT_ABOVE} results, rows omit overview/poster/cast to stay readable). Rows carry "
        "certification (age rating), revenue_usd, budget_usd, directors and companies by default. "
        f"{ANSWER_FORMAT_NOTE}"),
    "parameters": {
        "type": "object",
        "properties": {
            "year": {"type": "integer", "description": "Primary release year, e.g. 2015."},
            "released_from": {"type": "string", "description": "Released on/after: YYYY or YYYY-MM-DD (a decade like the 90s is 1990 to 1999)."},
            "released_to": {"type": "string", "description": "Released on/before: YYYY or YYYY-MM-DD."},
            "cast": {**NAMES, "description": "Actor names (or TMDB person ids), e.g. ['Tom Hanks', 'Meg Ryan']."},
            "cast_mode": {**MODE, "description": "all (default): every actor appears; any: at least one."},
            "crew": {**NAMES, "description": "Crew names, matching ANY crew job (writing, producing, even 'Thanks' credits). For 'directed by X' use tmdb_person with role=director instead, which filters by job."},
            "crew_mode": {**MODE, "description": "all (default) or any."},
            "companies": {**NAMES, "description": "Production companies by their TMDB name, e.g. ['Pixar'], ['A24']. A brand is several companies: Disney = ['Walt Disney Pictures', 'Walt Disney Animation Studios', 'Pixar', 'Marvel Studios', 'Lucasfilm Ltd.'] with companies_mode=any. TMDB records PRODUCTION companies only (no distributor field), so films a studio only distributed are missing (e.g. A24 released Talk to Me and Hereditary but did not produce them): say 'produced by', and note that distributed releases may be missing."},
            "companies_mode": {**MODE, "description": "any (default): made by at least one; all: co-produced by every one."},
            "exclude_companies": {**NAMES, "description": "Companies to exclude."},
            "genres": {**NAMES, "description": "Genres, e.g. ['Comedy', 'Romance']: Action, Adventure, Animation, Comedy, Crime, Documentary, Drama, Family, Fantasy, History, Horror, Music, Mystery, Romance, Science Fiction, TV Movie, Thriller, War, Western."},
            "genres_mode": {**MODE, "description": "all (default) or any."},
            "exclude_genres": {**NAMES, "description": "Genres to exclude, e.g. ['Animation']."},
            "keywords": {**NAMES, "description": "TMDB keywords for themes/subjects, e.g. ['time travel'], ['heist'], ['based on novel or book']."},
            "keywords_mode": {**MODE, "description": "all (default) or any."},
            "exclude_keywords": {**NAMES, "description": "Keywords to exclude."},
            "certification": {"type": "string", "description": "Exact age rating, e.g. 'PG-13' (US by default)."},
            "certification_min": {"type": "string", "description": "At least this rating, e.g. 'PG'."},
            "certification_max": {"type": "string", "description": "At most this rating, e.g. 'PG-13' for 'family friendly-ish'."},
            "certification_country": {"type": "string", "description": "Country whose ratings apply (default the configured region, US)."},
            "min_rating": {"type": "number", "description": "Minimum TMDB user score, 0-10."},
            "max_rating": {"type": "number", "description": "Maximum TMDB user score, 0-10."},
            "min_votes": {"type": "integer", "description": "Minimum number of TMDB votes; use it to skip obscure titles (blockbusters have 10000+)."},
            "runtime_min": {"type": "integer", "description": "Minimum runtime in minutes."},
            "runtime_max": {"type": "integer", "description": "Maximum runtime in minutes."},
            "original_language": {"type": "string", "description": "ISO 639-1 original language, e.g. 'ko' for Korean films."},
            "origin_country": {"type": "string", "description": "Leave unset unless the user names a country ('JP') or asks for international/foreign/worldwide films ('any'): broad searches default to the user's chosen country (US), except when cast, crew, companies or original_language is given."},
            "min_revenue": {"type": "string", "description": "Worldwide gross at least this many USD, e.g. '100M' or 100000000. Movies with no TMDB revenue figure are excluded."},
            "max_revenue": {"type": "string", "description": "Worldwide gross at most this many USD, e.g. '152M' for 'grossed under 152 million'."},
            "min_budget": {"type": "string", "description": "Budget at least this many USD, e.g. '100M'."},
            "max_budget": {"type": "string", "description": "Budget at most this many USD, e.g. '5M' for low-budget films."},
            "streaming_on": {**NAMES, "description": "Streaming services in the configured region (any of them), e.g. ['Netflix'], ['Disney Plus']."},
            "watch_monetization": {"type": "array", "items": {"type": "string", "enum": ["flatrate", "free", "ads", "rent", "buy"]}, "description": "With streaming_on: how it is offered (flatrate = subscription)."},
            "sort": {"type": "string", "enum": list(SORT_FIELDS), "description": "popularity (default), rating, revenue, release_date, vote_count or title."},
            "order": {"type": "string", "enum": ["desc", "asc"], "description": "desc (default; asc for title)."},
            "limit": {"type": "integer", "description": f"Results to return (default 20, max {MAX_LIMIT})."},
            "include_details": DETAILS_PARAM,
        },
    },
}

SEARCH_SCHEMA = {
    "name": "tmdb_search",
    "description": (
        "Search TMDB by name to find ids or tell apart same-named things: movies (with year), people "
        "(with known_for), companies/studios, keywords or collections (franchises)."),
    "parameters": {
        "type": "object",
        "properties": {
            "query": {"type": "string", "description": "Text to search for."},
            "type": {"type": "string", "enum": list(SEARCH_KINDS), "description": "movie (default), person, company, keyword or collection."},
            "year": {"type": "integer", "description": "Movie release year, to narrow a title search."},
            "limit": {"type": "integer", "description": "Results to return (default 10, max 20)."},
        },
        "required": ["query"],
    },
}

MOVIE_DETAILS_SCHEMA = {
    "name": "tmdb_movie_details",
    "description": (
        "Everything about one movie: release date, runtime, age rating, genres, TMDB user score, budget "
        "and worldwide revenue (USD, null when unknown), director, writers, producers, composer, top "
        "cast, studios, franchise, keywords, where to stream/rent/buy in the configured region, IMDb "
        "link. Give movie_id, or title (plus year when there are remakes)."),
    "parameters": {
        "type": "object",
        "properties": {
            "movie_id": {"type": "integer", "description": "TMDB movie id."},
            "title": {"type": "string", "description": "Movie title, when the id is unknown."},
            "year": {"type": "integer", "description": "Release year, to pick the right title."},
            "include_recommendations": {"type": "boolean", "description": "Also list 10 movies TMDB recommends for fans of this one."},
        },
    },
}

PERSON_SCHEMA = {
    "name": "tmdb_person",
    "description": (
        "A person's biography and movie filmography, filtered by role and years and sorted. Use for "
        "'movies directed by X', 'Tom Hanks's best-rated films', 'what did X write in the 2000s'. "
        "Appearances as themselves (documentaries, award shows) are left out unless include_self. "
        f"{ANSWER_FORMAT_NOTE}"),
    "parameters": {
        "type": "object",
        "properties": {
            "person": {"type": "string", "description": "Name or TMDB person id."},
            "role": {"type": "string", "enum": list(PERSON_ROLES), "description": "any (default), actor, director, writer, producer or crew."},
            "year_from": {"type": "integer", "description": "Released in or after this year."},
            "year_to": {"type": "integer", "description": "Released in or before this year."},
            "sort": {"type": "string", "enum": list(PERSON_SORTS), "description": "popularity (default), rating (50-vote floor unless min_votes), release_date, vote_count or title."},
            "order": {"type": "string", "enum": ["desc", "asc"], "description": "desc (default; asc for title)."},
            "min_votes": {"type": "integer", "description": "Minimum TMDB votes."},
            "include_self": {"type": "boolean", "description": "Include appearances as self/himself/herself."},
            "include_details": DETAILS_PARAM,
            "limit": {"type": "integer", "description": f"Credits to return (default 25, max {MAX_LIMIT})."},
        },
        "required": ["person"],
    },
}

CHARTS_SCHEMA = {
    "name": "tmdb_charts",
    "description": (
        "TMDB movie charts: trending_day / trending_week (worldwide buzz), popular, top_rated (all-time "
        "by user score), now_playing (in theatres) and upcoming, the last four for the configured region. "
        f"{ANSWER_FORMAT_NOTE}"),
    "parameters": {
        "type": "object",
        "properties": {
            "chart": {"type": "string", "enum": list(CHARTS), "description": "Which chart."},
            "include_details": DETAILS_PARAM,
            "limit": {"type": "integer", "description": f"Results to return (default 20, max {MAX_LIMIT})."},
        },
        "required": ["chart"],
    },
}

TOOLS = (
    (DISCOVER_SCHEMA, discover_movies),
    (SEARCH_SCHEMA, search),
    (MOVIE_DETAILS_SCHEMA, movie_details),
    (PERSON_SCHEMA, person),
    (CHARTS_SCHEMA, charts),
)


def register_tools(ctx) -> None:
    for schema, tool in TOOLS:
        ctx.register_tool(
            name=schema["name"], toolset=TOOLSET, schema=schema, handler=_handler(tool),
            check_fn=_check_available, emoji="🎬")

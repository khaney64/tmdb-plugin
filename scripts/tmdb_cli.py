"""Command-line front end to the tmdb tools, for Claude Code skills and other non-Hermes callers.

    python scripts/tmdb_cli.py <command> --args '<json object>'
    python scripts/tmdb_cli.py <command> --args -          # read the JSON object from stdin
    python scripts/tmdb_cli.py schema [<command>]          # parameter definitions

Commands map one-to-one to the Hermes tools and take the same arguments: discover
(tmdb_discover_movies), search, movie (tmdb_movie_details), person and charts. Prints the tool's
JSON to stdout; exits 1 when the result is an error and 2 on bad usage.

The token comes from TMDB_READ_ACCESS_TOKEN, else from the file named by TMDB_TOKEN_FILE
(default ~/.tmdb/token).
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import tools  # noqa: E402

COMMANDS = {
    "discover": (tools.discover_movies, tools.DISCOVER_SCHEMA),
    "search": (tools.search, tools.SEARCH_SCHEMA),
    "movie": (tools.movie_details, tools.MOVIE_DETAILS_SCHEMA),
    "person": (tools.person, tools.PERSON_SCHEMA),
    "charts": (tools.charts, tools.CHARTS_SCHEMA),
}
DEFAULT_TOKEN_FILE = Path.home() / ".tmdb" / "token"


def load_token_file() -> None:
    """Fall back to a token file when the environment variable is not set (e.g. before a new
    terminal picks up ``setx``). The token is only placed in this process's environment."""
    if os.environ.get(tools.TOKEN_ENV, "").strip():
        return
    path = Path(os.environ.get("TMDB_TOKEN_FILE") or DEFAULT_TOKEN_FILE).expanduser()
    try:
        token = path.read_text(encoding="utf-8").strip()
    except OSError:
        return
    if token:
        os.environ[tools.TOKEN_ENV] = token


def parse_arguments(text: str) -> dict:
    try:
        value = json.loads(text or "{}")
    except ValueError as ex:
        raise ValueError(f"--args is not valid JSON: {ex}") from None
    if not isinstance(value, dict):
        raise ValueError("--args must be a JSON object, e.g. '{\"year\": 2015}'")
    return value


def usage_error(message: str) -> int:
    print(json.dumps({"error": message}, ensure_ascii=False))
    return 2


def main(argv: list[str] | None = None, stdin=None) -> int:
    for stream in (sys.stdin, sys.stdout):  # Windows defaults pipes to the ANSI code page
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(prog="tmdb_cli.py", description=__doc__.split("\n\n")[0])
    parser.add_argument("command", choices=[*COMMANDS, "schema"])
    parser.add_argument("name", nargs="?", help="with schema: the command to describe")
    parser.add_argument("--args", default="{}", help="JSON object of tool arguments, or - for stdin")
    options = parser.parse_args(argv)

    if options.command == "schema":
        names = [options.name] if options.name else list(COMMANDS)
        unknown = [n for n in names if n not in COMMANDS]
        if unknown:
            return usage_error(f"Unknown command {unknown[0]!r}; choose from {', '.join(COMMANDS)}")
        schemas = {n: {"description": COMMANDS[n][1]["description"], "parameters": COMMANDS[n][1]["parameters"]}
                   for n in names}
        print(json.dumps(schemas, indent=2, ensure_ascii=False))
        return 0
    if options.name:
        return usage_error(f"Unexpected argument {options.name!r}; pass tool arguments with --args")

    text = (stdin or sys.stdin).read() if options.args == "-" else options.args
    try:
        arguments = parse_arguments(text)
    except ValueError as ex:
        return usage_error(str(ex))
    load_token_file()
    tool, _ = COMMANDS[options.command]
    output = tools._handler(tool)(arguments)
    print(output)
    return 1 if "error" in json.loads(output) else 0


if __name__ == "__main__":
    sys.exit(main())

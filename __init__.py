"""tmdb: read-only movie lookup tools over the TMDB API for Hermes. See README.md."""

from .tools import register_tools


def register(ctx) -> None:
    """Plugin entry point, called by the Hermes plugin loader."""
    register_tools(ctx)


__all__ = ["register"]

import io
import json
import os
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))

import tmdb_cli  # noqa: E402
import tools  # noqa: E402


@pytest.fixture
def received(monkeypatch):
    """Replace the discover tool with one that records its arguments."""
    calls = []

    def fake_discover(args):
        calls.append(args)
        return {"results": [{"title": "Room"}], "note": "café"}

    monkeypatch.setitem(tmdb_cli.COMMANDS, "discover", (fake_discover, tools.DISCOVER_SCHEMA))
    monkeypatch.setenv(tools.TOKEN_ENV, "env-token")
    return calls


def run(capsys, argv, stdin=None):
    code = tmdb_cli.main(argv, stdin=stdin)
    return code, json.loads(capsys.readouterr().out)


def test_runs_the_tool_with_the_json_arguments(capsys, received):
    code, output = run(capsys, ["discover", "--args", '{"year": 2015, "sort": "rating"}'])
    assert code == 0
    assert received == [{"year": 2015, "sort": "rating"}]
    assert output == {"results": [{"title": "Room"}], "note": "café"}


def test_reads_arguments_from_stdin(capsys, received):
    code, _ = run(capsys, ["discover", "--args", "-"], stdin=io.StringIO('{"cast": ["Tom Hanks"]}'))
    assert code == 0
    assert received == [{"cast": ["Tom Hanks"]}]


def test_no_arguments_means_an_empty_object(capsys, received):
    assert run(capsys, ["discover"])[0] == 0
    assert received == [{}]


def test_tool_errors_exit_1_with_the_error_json(capsys, monkeypatch):
    monkeypatch.setenv(tools.TOKEN_ENV, "env-token")
    code, output = run(capsys, ["search", "--args", '{"query": "x", "type": "tv"}'])
    assert code == 1
    assert "type must be one of" in output["error"]


@pytest.mark.parametrize("argv, message", [
    (["discover", "--args", "{year: 2015}"], "--args is not valid JSON"),
    (["discover", "--args", "[2015]"], "--args must be a JSON object"),
    (["discover", "extra"], "Unexpected argument 'extra'"),
    (["schema", "nope"], "Unknown command 'nope'"),
])
def test_bad_usage_exits_2(capsys, received, argv, message):
    code, output = run(capsys, argv)
    assert code == 2
    assert message in output["error"]
    assert received == []


def test_unknown_command_is_rejected_by_argparse():
    with pytest.raises(SystemExit) as ex:
        tmdb_cli.main(["boxoffice"])
    assert ex.value.code == 2


def test_schema_describes_every_command_or_one(capsys):
    code, output = run(capsys, ["schema"])
    assert code == 0
    assert list(output) == ["discover", "search", "movie", "person", "charts"]
    assert "cast" in output["discover"]["parameters"]["properties"]
    _, output = run(capsys, ["schema", "person"])
    assert list(output) == ["person"]
    assert output["person"]["parameters"]["required"] == ["person"]


def test_token_file_is_used_when_the_variable_is_unset(monkeypatch, tmp_path):
    token_file = tmp_path / "token"
    token_file.write_text("file-token\n", encoding="utf-8")
    monkeypatch.delenv(tools.TOKEN_ENV, raising=False)
    monkeypatch.setenv("TMDB_TOKEN_FILE", str(token_file))
    tmdb_cli.load_token_file()
    assert os.environ[tools.TOKEN_ENV] == "file-token"


def test_environment_variable_wins_over_the_token_file(monkeypatch, tmp_path):
    token_file = tmp_path / "token"
    token_file.write_text("file-token", encoding="utf-8")
    monkeypatch.setenv(tools.TOKEN_ENV, "env-token")
    monkeypatch.setenv("TMDB_TOKEN_FILE", str(token_file))
    tmdb_cli.load_token_file()
    assert os.environ[tools.TOKEN_ENV] == "env-token"


def test_missing_token_file_leaves_the_tool_to_report_it(capsys, monkeypatch, tmp_path):
    monkeypatch.delenv(tools.TOKEN_ENV, raising=False)
    monkeypatch.setenv("TMDB_TOKEN_FILE", str(tmp_path / "absent"))
    code, output = run(capsys, ["charts", "--args", '{"chart": "popular"}'])
    assert code == 1
    assert output == {"error": f"{tools.TOKEN_ENV} is not configured"}

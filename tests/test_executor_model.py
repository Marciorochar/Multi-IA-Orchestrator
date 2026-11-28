"""Which Claude model the executor asks for. No real CLI is run."""
import asyncio
import io
import json
import subprocess
import sys

import pytest

from multi_ia.adapters.claude_code import (
    DEFAULT_MODEL, READONLY_ARGS, ClaudeCodeExecutor, validate_model,
)
from multi_ia.cli import build_parser, main
from multi_ia.contracts import AgentRequest
from multi_ia.web import ExperimentalWebSession, run_experimental_web


@pytest.fixture
def cli(tmp_path):
    """A fake Claude CLI that records its arguments."""
    record = tmp_path / "args.json"
    script = tmp_path / "fake_claude.py"
    script.write_text(
        "import json, sys\n"
        "sys.stdin.read()\n"
        f"open({str(record)!r}, 'w').write(json.dumps(sys.argv[1:]))\n"
        "print(json.dumps({'subtype': 'success', 'is_error': False,\n"
        "                  'result': 'ok', 'session_id': 's'}))\n",
        encoding="utf-8",
    )
    return [sys.executable, str(script)], record


def run_executor(command, workdir, **kwargs):
    request = AgentRequest("r", 1, "executor", {"instructions": "x"})
    executor = ClaudeCodeExecutor(workdir, command=command, **kwargs)
    return asyncio.run(executor.run(request))


def test_default_model_is_sonnet():
    assert DEFAULT_MODEL == "claude-sonnet-5-5"


@pytest.mark.parametrize("kwargs,expected", [
    ({}, "claude-sonnet-5-5"),
    ({"model": None}, "claude-sonnet-5-5"),
    ({"model": "claude-haiku-5-5"}, "claude-haiku-5-5"),
    ({"model": "opus"}, "opus"),
])
def test_executor_always_names_the_model_after_the_restrictions(
        tmp_path, cli, kwargs, expected):
    assert run_executor(cli[0], tmp_path, **kwargs).status == "completed"

    args = json.loads(cli[1].read_text())
    assert args == [*READONLY_ARGS, "--model", expected]


@pytest.mark.parametrize("bad", [
    "", " ", "--dangerously-skip-permissions", "-p", "a b", "opus&calc",
    "opus|x", "%PATH%", 'x"y', "x\ny", "módulo", "a" * 101, 5,
])
def test_unsafe_model_names_are_refused(tmp_path, bad):
    with pytest.raises(ValueError, match="invalid_executor_model"):
        validate_model(bad)
    with pytest.raises(ValueError, match="invalid_executor_model"):
        ClaudeCodeExecutor(tmp_path, command=["claude"], model=bad)


def test_both_commands_accept_the_option():
    parser = build_parser()
    terminal = parser.parse_args(
        ["experimental", "--goal", "g", "--repo", ".", "--executor-model", "m1"])
    web = parser.parse_args(["experimental-web", "--executor-model", "m2"])
    assert (terminal.executor_model, web.executor_model) == ("m1", "m2")
    assert parser.parse_args(["experimental-web"]).executor_model is None


@pytest.fixture
def repo(tmp_path):
    path = tmp_path / "project"
    path.mkdir()
    for args in (["init", "-q"], ["config", "user.email", "t@example.invalid"],
                 ["config", "user.name", "t"]):
        subprocess.run(["git", *args], cwd=path, check=True, capture_output=True)
    (path / "app.py").write_text("x = 1\n", encoding="utf-8")
    subprocess.run(["git", "add", "-A"], cwd=path, check=True, capture_output=True)
    subprocess.run(["git", "commit", "-q", "-m", "i"], cwd=path, check=True,
                   capture_output=True)
    return path


@pytest.mark.parametrize("extra,expected", [
    ((), "claude-sonnet-5-5"),
    (("--executor-model", "claude-haiku-5-5"), "claude-haiku-5-5"),
])
def test_terminal_run_uses_and_reports_the_model(
        monkeypatch, repo, cli, capsys, extra, expected):
    monkeypatch.setattr("multi_ia.experimental.claude_command", lambda: cli[0])
    monkeypatch.setattr("multi_ia.adapters.manual.copy_to_clipboard", lambda t: False)
    monkeypatch.setattr(sys, "stdin", io.StringIO("sim\nplano\nFIM\ns\n"))

    code = main(["experimental", "--goal", "g", "--repo", str(repo),
                 "--auditor", "humano", *extra])

    output = capsys.readouterr().out
    assert code == 0
    assert json.loads(cli[1].read_text())[-2:] == ["--model", expected]
    before_consent = output.partition('Digite "sim"')[0]
    assert f"Modelo do executor: {expected}" in before_consent
    assert f'"executor_model": "{expected}"' in output
    # The read-only gate was only run with the default model.
    assert ("gate_claude.py" in before_consent) is (expected != DEFAULT_MODEL)


def test_terminal_run_refuses_a_bad_model_before_consent(monkeypatch, repo, capsys):
    monkeypatch.setattr("multi_ia.experimental.claude_command",
                        lambda: pytest.fail("claude"))
    monkeypatch.setattr(sys, "stdin", io.StringIO("sim\n"))

    code = main(["experimental", "--goal", "g", "--repo", str(repo),
                 "--executor-model=--dangerously-skip-permissions"])

    output = capsys.readouterr().out
    assert code == 2
    assert "invalid_executor_model" in output and 'Digite "sim"' not in output


@pytest.mark.parametrize("kwargs,expected", [
    ({}, "claude-sonnet-5-5"),
    ({"executor_model": "claude-haiku-5-5"}, "claude-haiku-5-5"),
])
def test_web_session_builds_the_executor_with_the_model(tmp_path, kwargs, expected):
    session = ExperimentalWebSession(**kwargs)

    executor = session._executor_factory(tmp_path, ["claude"])

    assert executor.model == expected


def test_web_command_refuses_a_bad_model(capsys):
    code = run_experimental_web(port=0, open_browser=False, executor_model="a b")
    assert code == 2
    assert '"reason": "invalid_executor_model"' in capsys.readouterr().out


def test_web_command_announces_the_model(monkeypatch, capsys):
    def stop(self, *args, **kwargs):
        raise KeyboardInterrupt

    monkeypatch.setattr("multi_ia.web.ExperimentalWebServer.serve_forever", stop)

    assert run_experimental_web(port=0, open_browser=False) == 0

    assert "Modelo do executor: claude-sonnet-5-5" in capsys.readouterr().out

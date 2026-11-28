"""The API auditor inside the experimental run. No real agent or network is used."""
import io
import json
import subprocess
import sys

import pytest

from multi_ia import experimental
from multi_ia.adapters.claude_code import ClaudeCodeExecutor
from multi_ia.audit_bundle import INPUT_LIMIT
from multi_ia.cli import main
from multi_ia.contracts import AgentRequest
from multi_ia.launcher import run_launcher

KEY = "test-key-not-real-0123456789"


def git(repo, *args):
    subprocess.run(["git", *args], cwd=repo, check=True, capture_output=True)


@pytest.fixture
def repo(tmp_path):
    path = tmp_path / "project"
    path.mkdir()
    git(path, "init", "-q")
    git(path, "config", "user.email", "test@example.invalid")
    git(path, "config", "user.name", "test")
    (path / "calc.py").write_text("VERSION = 'first'\n", encoding="utf-8")
    (path / "server.pem").write_text("PEM-CONTENT\n", encoding="utf-8")
    git(path, "add", "-A")
    git(path, "commit", "-q", "-m", "init")
    return path


@pytest.fixture
def claude(tmp_path):
    """A fake Claude CLI that records the environment and what it can read."""
    record = tmp_path / "claude-record.json"
    script = tmp_path / "fake_claude.py"
    script.write_text(
        "import json, os, sys\n"
        "sys.stdin.read()\n"
        f"open({str(record)!r}, 'w', encoding='utf-8').write(json.dumps({{\n"
        "    'calc': open('calc.py', encoding='utf-8').read(),\n"
        "    'keys': sorted(k for k in os.environ if k.upper() in\n"
        "                   ('GEMINI_API_KEY', 'GOOGLE_API_KEY'))}))\n"
        "print(json.dumps({'subtype': 'success', 'is_error': False,\n"
        "                  'result': 'relatorio', 'session_id': 's'}))\n",
        encoding="utf-8",
    )
    return [sys.executable, str(script)], record


def decision(approved, feedback="ok"):
    text = json.dumps({"approved": approved, "feedback": feedback})
    usage = {"total_input_tokens": 100, "total_output_tokens": 10,
             "total_tool_use_tokens": 0}
    return {"status": "completed", "usage": usage,
            "steps": [{"type": "model_output",
                       "content": [{"type": "text", "text": text}]}]}


class Api:
    def __init__(self, *responses):
        self.responses, self.bodies = list(responses), []

    def __call__(self, body, **kwargs):
        self.bodies.append(body)
        return self.responses.pop(0)

    def data(self, index=0):
        return json.loads(self.bodies[index]["input"].partition("\nDADOS:\n")[2])


class RecordingStdin(io.StringIO):
    """Runs a callback when the n-th line is read."""

    def __init__(self, text, at=0, callback=None):
        super().__init__(text)
        self.count, self.at, self.callback = 0, at, callback

    def readline(self, *args):
        self.count += 1
        if self.count == self.at:
            self.callback()
        return super().readline(*args)


def run(monkeypatch, repo, claude, api, typed, *, enabled=True, key=KEY,
        extra=(), stdin=None):
    monkeypatch.setattr(experimental, "GEMINI_AUDITOR_ENABLED", enabled)
    monkeypatch.setattr(experimental, "claude_command",
                        lambda: claude[0] if claude else pytest.fail("claude"))
    monkeypatch.setattr(experimental, "call_interaction", api)
    monkeypatch.setattr("multi_ia.adapters.manual.copy_to_clipboard", lambda t: False)
    monkeypatch.setattr(sys, "stdin", stdin or io.StringIO(typed))
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    if key:
        monkeypatch.setenv("GEMINI_API_KEY", key)
    return main(["experimental", "--goal", "revisar", "--repo", str(repo), *extra])


# Disabled until the live gate passes ----------------------------------------

def test_the_auditor_ships_disabled():
    assert experimental.GEMINI_AUDITOR_ENABLED is False
    assert experimental.default_auditor() == "humano"


def test_choosing_gemini_while_disabled_stops_before_consent(
        monkeypatch, repo, capsys):
    code = run(monkeypatch, repo, None, Api(), "sim\n", enabled=False,
               extra=("--auditor", "gemini"))
    output = capsys.readouterr().out
    assert code == 2
    assert "gemini_not_verified" in output and 'Digite "sim"' not in output


def test_disabled_default_keeps_the_human_audit(monkeypatch, repo, claude, capsys):
    code = run(monkeypatch, repo, claude, Api(), "sim\nplano\nFIM\ns\n",
               enabled=False)
    output = capsys.readouterr().out
    assert code == 0 and '"approved_by": "human"' in output
    assert "Google" not in output


def test_launcher_does_not_ask_while_disabled(monkeypatch, repo):
    calls = []
    monkeypatch.setattr(sys, "stdin", io.StringIO(f"{repo}\nobjetivo\n\n"))
    run_launcher(runner=lambda goal, path, **kw: calls.append(kw["auditor"]) or 0)
    assert calls == ["humano"]


@pytest.mark.parametrize("answer,expected", [
    ("1", "gemini"), ("2", "humano"), ("x\n\n1", "gemini"),
])
def test_launcher_asks_which_auditor_when_enabled(monkeypatch, repo, answer, expected):
    calls = []
    monkeypatch.setattr(experimental, "GEMINI_AUDITOR_ENABLED", True)
    monkeypatch.setattr(sys, "stdin",
                        io.StringIO(f"{repo}\nobjetivo\n{answer}\n\n"))
    run_launcher(runner=lambda goal, path, **kw: calls.append(kw["auditor"]) or 0)
    assert calls == [expected]


# Enabled ---------------------------------------------------------------------

def test_preflight_is_shown_before_consent(monkeypatch, repo, capsys):
    api = Api()
    code = run(monkeypatch, repo, None, api, "n\n")
    output = capsys.readouterr().out
    before, _, _ = output.partition('Digite "sim"')
    assert code == 2 and "consent_declined" in output and api.bodies == []
    for text in ("Arquivos para o Gemini: 1", "  + calc.py", "server.pem",
                 "tokens", "US$",
                 "Google", "aprovação é automática"):
        assert text in before, text
    assert "PEM-CONTENT" not in output and KEY not in output
    assert "A auditoria é feita por você" not in output


def test_gemini_approval_completes_the_run(monkeypatch, repo, claude, capsys):
    api = Api(decision(True))
    code = run(monkeypatch, repo, claude, api, "sim\nplano\nFIM\n")
    output = capsys.readouterr().out
    assert code == 0
    assert '"approved_by": "gemini-4-neon"' in output
    assert "relatorio" in output and "APROVADO" in output
    assert api.data()["files"] == [
        {"path": "calc.py", "content": api.data()["files"][0]["content"]}]
    assert "PEM-CONTENT" not in api.bodies[0]["input"]
    assert KEY not in output


def test_rejection_goes_back_to_the_planner(monkeypatch, repo, claude, capsys):
    api = Api(decision(False, "faltou o caso zero"), decision(True))
    code = run(monkeypatch, repo, claude, api, "sim\nplano 1\nFIM\nplano 2\nFIM\n")
    output = capsys.readouterr().out
    assert code == 0 and len(api.bodies) == 2
    second_request = output.split("PLANEJADOR · ciclo 2")[1]
    assert "faltou o caso zero" in second_request
    assert api.data(1)["instructions"] == "plano 2"


def test_auditor_failure_is_reported_without_approval(
        monkeypatch, repo, claude, capsys):
    broken = {"status": "incomplete", "usage": {}, "steps": []}
    code = run(monkeypatch, repo, claude, Api(broken), "sim\nplano\nFIM\n")
    output = capsys.readouterr().out
    assert code == 2
    assert '"reason": "gemini_incomplete"' in output and "approved_by" not in output


@pytest.mark.parametrize("key,reason", [
    (None, "gemini_key_missing"), ("bad key", "gemini_key_invalid"),
])
def test_key_problems_stop_before_claude(monkeypatch, repo, capsys, key, reason):
    code = run(monkeypatch, repo, None, Api(), "sim\n", key=key)
    assert code == 2 and reason in capsys.readouterr().out


def test_too_much_content_stops_before_claude(monkeypatch, repo, capsys):
    (repo / "big.txt").write_text("a" * (INPUT_LIMIT * 3 + 300), encoding="utf-8")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "big")
    code = run(monkeypatch, repo, None, Api(), "sim\n")
    output = capsys.readouterr().out
    assert code == 2 and "gemini_input_too_large" in output
    assert 'Digite "sim"' not in output


def test_both_copies_come_from_the_commit_pinned_at_start(
        monkeypatch, repo, claude, capsys):
    def commit_during_the_wait():
        (repo / "calc.py").write_text("VERSION = 'second'\n", encoding="utf-8")
        git(repo, "add", "-A")
        git(repo, "commit", "-q", "-m", "later")

    api = Api(decision(True))
    stdin = RecordingStdin("sim\nplano\nFIM\n", at=2, callback=commit_during_the_wait)

    assert run(monkeypatch, repo, claude, api, "", stdin=stdin) == 0

    record = json.loads(claude[1].read_text(encoding="utf-8"))
    assert "first" in record["calc"]
    assert "first" in api.data()["files"][0]["content"]


def test_human_auditor_can_still_be_chosen(monkeypatch, repo, claude, capsys):
    code = run(monkeypatch, repo, claude, Api(), "sim\nplano\nFIM\ns\n",
               key=None, extra=("--auditor", "humano"))
    assert code == 0 and '"approved_by": "human"' in capsys.readouterr().out


def test_claude_never_receives_google_keys(monkeypatch, tmp_path, repo, claude):
    import asyncio

    monkeypatch.setenv("GEMINI_API_KEY", KEY)
    monkeypatch.setenv("GOOGLE_API_KEY", KEY)
    work = tmp_path / "work"
    work.mkdir()
    (work / "calc.py").write_text("x\n", encoding="utf-8")
    request = AgentRequest("r", 1, "executor", {"instructions": "x"})

    result = asyncio.run(ClaudeCodeExecutor(work, command=claude[0]).run(request))

    assert result.status == "completed"
    assert json.loads(claude[1].read_text(encoding="utf-8"))["keys"] == []

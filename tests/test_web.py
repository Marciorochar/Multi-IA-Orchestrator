"""Tests for the experimental read-only local web server and UI."""
from __future__ import annotations

import asyncio
import http.client
import json
import socket
import subprocess
import threading
import time
import tomllib
from pathlib import Path
from urllib.parse import urlsplit

import pytest

from multi_ia import experimental
from multi_ia.audit_bundle import INPUT_LIMIT
from multi_ia.cli import build_parser
from multi_ia.contracts import AgentResult
from multi_ia.web import (
    CSP_HEADER,
    ExperimentalWebServer,
    ExperimentalWebSession,
    run_experimental_web,
    validate_host,
)


def _git(repo: Path, *args: str) -> None:
    subprocess.run(["git", *args], cwd=repo, check=True, capture_output=True)


def _make_repo(path: Path, *, commit: bool = True) -> Path:
    path.mkdir(parents=True, exist_ok=True)
    _git(path, "init", "-q")
    _git(path, "config", "user.email", "test@example.invalid")
    _git(path, "config", "user.name", "test")
    if commit:
        (path / "app.py").write_text("def add(a, b):\n    return a - b\n", encoding="utf-8")
        _git(path, "add", "-A")
        _git(path, "commit", "-q", "-m", "init")
    return path


def _wait_until(session: ExperimentalWebSession, predicate, *, timeout: float = 15.0) -> dict:
    deadline = time.monotonic() + timeout
    snap: dict = {}
    while time.monotonic() < deadline:
        snap = session.snapshot()
        if predicate(snap):
            return snap
        time.sleep(0.02)
    raise TimeoutError(f"Condition was not met before timeout; last snapshot={snap!r}")


def _request(
    server: ExperimentalWebServer,
    method: str,
    path: str,
    *,
    body: dict | bytes | None = None,
    token: str | None = ...,
    headers: dict[str, str] | None = None,
) -> tuple[int, http.client.HTTPMessage, bytes]:
    conn = http.client.HTTPConnection("127.0.0.1", server.server_port, timeout=5)
    req_headers: dict[str, str] = {}
    if token is ...:
        req_headers["X-Multi-IA-Token"] = server.token
    elif token is not None:
        req_headers["X-Multi-IA-Token"] = token
    if headers:
        req_headers.update(headers)
    payload: bytes | None = None
    if isinstance(body, dict):
        payload = json.dumps(body).encode("utf-8")
        req_headers.setdefault("Content-Type", "application/json")
    elif isinstance(body, bytes):
        payload = body
    try:
        conn.request(method, path, body=payload, headers=req_headers)
        resp = conn.getresponse()
        data = resp.read()
        return resp.status, resp.headers, data
    finally:
        conn.close()


def _start_server(session: ExperimentalWebSession | None = None) -> tuple[ExperimentalWebServer, threading.Thread]:
    server = ExperimentalWebServer(host="127.0.0.1", port=0, session=session)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server, thread


def test_validate_host_requires_loopback():
    assert validate_host("127.0.0.1") == "127.0.0.1"
    assert validate_host("localhost") == "localhost"
    with pytest.raises(ValueError, match="loopback_host_required"):
        validate_host("0.0.0.0")


def test_index_headers_and_token_injection():
    server, thread = _start_server()
    try:
        status, headers, body = _request(server, "GET", "/", token=None)
        html = body.decode("utf-8")
        assert status == 200
        assert headers.get("Content-Security-Policy") == CSP_HEADER
        assert headers.get("X-Content-Type-Options") == "nosniff"
        assert headers.get("Cache-Control") == "no-store"
        assert headers.get("Referrer-Policy") == "no-referrer"
        # Anything that can reach the port can read this page.
        assert server.token not in html
        assert "__MULTI_IA_TOKEN__" not in html
        assert 'data-screen="preparing"' in html
        meta_csp = [line for line in html.splitlines() if 'http-equiv="Content-Security-Policy"' in line]
        assert meta_csp and "frame-ancestors" not in meta_csp[0]
    finally:
        server.shutdown_all()
        thread.join(timeout=2)


def test_api_auth_csrf_and_size_limits():
    server, thread = _start_server()
    try:
        # Missing token
        status, _, _ = _request(server, "GET", "/api/state", token=None)
        assert status == 403

        # Wrong token
        status, _, _ = _request(server, "GET", "/api/state", token="wrong-token")
        assert status == 403

        # Bad Origin
        status, _, _ = _request(
            server, "POST", "/api/cancel", body={},
            headers={"Origin": "http://evil.example"},
        )
        assert status == 403

        # Bad Host
        status, _, _ = _request(
            server, "GET", "/api/state",
            headers={"Host": "evil.example:80"},
        )
        assert status == 403

        # Oversized body (> 1 MiB)
        status, _, data = _request(
            server, "POST", "/api/plan",
            body=b"x" * (1024 * 1024 + 10),
            headers={"Content-Type": "application/json"},
        )
        assert status == 413
        assert json.loads(data)["error"] == "payload_too_large"
    finally:
        server.shutdown_all()
        thread.join(timeout=2)


def test_setup_validation_errors(tmp_path):
    empty_dir = tmp_path / "plain"
    empty_dir.mkdir()
    uncommitted_repo = _make_repo(tmp_path / "nocommit", commit=False)
    valid_repo = _make_repo(tmp_path / "valid")

    session_missing_claude = ExperimentalWebSession(command_finder=lambda: None)
    server, thread = _start_server(session_missing_claude)
    try:
        # Missing consent
        status, _, data = _request(
            server, "POST", "/api/start",
            body={"repo": str(valid_repo), "goal": "Revisar", "consent": False},
        )
        assert status == 400
        assert json.loads(data)["error"] == "consent_required"

        # Empty goal
        status, _, data = _request(
            server, "POST", "/api/start",
            body={"repo": str(valid_repo), "goal": "   ", "consent": True},
        )
        assert status == 400
        assert json.loads(data)["error"] == "empty_goal"

        # Non-git directory
        status, _, data = _request(
            server, "POST", "/api/start",
            body={"repo": str(empty_dir), "goal": "Revisar", "consent": True},
        )
        assert status == 400
        assert json.loads(data)["error"] == "repository_invalid"

        # Git repo with no commits
        status, _, data = _request(
            server, "POST", "/api/start",
            body={"repo": str(uncommitted_repo), "goal": "Revisar", "consent": True},
        )
        assert status == 400
        assert json.loads(data)["error"] == "repository_invalid"

        # Missing claude binary
        status, _, data = _request(
            server, "POST", "/api/start",
            body={"repo": str(valid_repo), "goal": "Revisar", "consent": True},
        )
        assert status == 400
        assert json.loads(data)["error"] == "claude_not_found"
    finally:
        server.shutdown_all()
        thread.join(timeout=2)


def test_happy_path_isolated_snapshot_and_approval(tmp_path):
    repo = _make_repo(tmp_path / "repo")
    (repo / "untracked_secret.txt").write_text("do not leak", encoding="utf-8")
    seen_snapshots: list[Path] = []
    seen_files: list[list[str]] = []

    class FakeExecutor:
        def __init__(self, snapshot: Path) -> None:
            self.snapshot = snapshot

        async def run(self, request):
            seen_snapshots.append(self.snapshot)
            seen_files.append(sorted(p.name for p in self.snapshot.iterdir()))
            return AgentResult(
                "completed",
                {
                    "report": f"Instruções recebidas: {request.payload['instructions']}\nErro em app.py:2",
                    "permission_denials": 0,
                },
                ["claude-code:report-sha256:abc"],
            )

    session = ExperimentalWebSession(
        command_finder=lambda: ["claude"],
        executor_factory=lambda snapshot, _cmd: FakeExecutor(snapshot),
    )
    server, thread = _start_server(session)
    try:
        status, _, _ = _request(
            server, "POST", "/api/start",
            body={"repo": str(repo), "goal": "Encontrar bugs", "consent": True, "max_cycles": 3, "max_seconds": 60},
        )
        assert status == 200

        state = _wait_until(session, lambda s: s["screen"] == "plan" and bool(s["prompt"]))
        assert str(repo) not in state["prompt"]
        assert "Encontrar bugs" in state["prompt"]

        status, _, _ = _request(
            server, "POST", "/api/plan",
            body={"instructions": "Revise app.py linha a linha."},
        )
        assert status == 200

        state = _wait_until(session, lambda s: s["screen"] == "audit")
        assert "Erro em app.py:2" in state["report"]
        assert state["report_meta"]["permission_denials"] == 0
        assert seen_files == [["app.py"]]  # untracked_secret.txt excluded from HEAD snapshot

        status, _, _ = _request(
            server, "POST", "/api/audit",
            body={"approved": True},
        )
        assert status == 200

        state = _wait_until(session, lambda s: s["screen"] == "end")
        assert state["end_state"] == "completed"
        assert state["approved_by"] == "human"
        # Temporary snapshot was cleaned up after completion
        assert seen_snapshots and not seen_snapshots[0].parent.exists()

        # Reset returns to setup
        status, _, data = _request(server, "POST", "/api/reset", body={})
        assert status == 200
        assert json.loads(data)["screen"] == "setup"
    finally:
        server.shutdown_all()
        thread.join(timeout=2)


def test_rejection_feedback_loop_and_max_cycles_pause(tmp_path):
    repo = _make_repo(tmp_path / "repo")

    class FakeExecutor:
        async def run(self, request):
            return AgentResult("completed", {"report": "Relatório ciclo " + str(request.cycle_id)}, ["claude-code:ok"])

    session = ExperimentalWebSession(
        command_finder=lambda: ["claude"],
        executor_factory=lambda _snapshot, _cmd: FakeExecutor(),
    )
    server, thread = _start_server(session)
    try:
        status, _, _ = _request(
            server, "POST", "/api/start",
            body={"repo": str(repo), "goal": "Auditar", "consent": True, "max_cycles": 2, "max_seconds": 60},
        )
        assert status == 200

        _wait_until(session, lambda s: s["screen"] == "plan" and s["cycle"] == 1 and bool(s["prompt"]))
        _request(server, "POST", "/api/plan", body={"instructions": "Passo 1"})
        _wait_until(session, lambda s: s["screen"] == "audit" and s["cycle"] == 1)

        # Reject cycle 1 with feedback
        status, _, _ = _request(
            server, "POST", "/api/audit",
            body={"approved": False, "feedback": "Faltou testar entradas negativas"},
        )
        assert status == 200

        state = _wait_until(session, lambda s: s["screen"] == "plan" and s["cycle"] == 2 and bool(s["prompt"]))
        assert "Faltou testar entradas negativas" in state["prompt"]

        # Complete cycle 2 and reject again -> hits max_cycles
        _request(server, "POST", "/api/plan", body={"instructions": "Passo 2"})
        _wait_until(session, lambda s: s["screen"] == "audit" and s["cycle"] == 2)
        _request(server, "POST", "/api/audit", body={"approved": False, "feedback": "Ainda incompleto"})

        state = _wait_until(session, lambda s: s["screen"] == "end")
        assert state["end_state"] == "paused"
        assert state["end_reason"] == "max_cycles"
    finally:
        server.shutdown_all()
        thread.join(timeout=2)


def test_cancel_during_plan_and_inflight_executor(tmp_path):
    repo = _make_repo(tmp_path / "repo")
    snapshots: list[Path] = []
    started = threading.Event()

    class SlowExecutor:
        def __init__(self, snapshot: Path) -> None:
            self.snapshot = snapshot

        async def run(self, _request):
            snapshots.append(self.snapshot)
            started.set()
            await asyncio.sleep(10)
            return AgentResult("completed", {"report": "late"}, ["ok"])

    session = ExperimentalWebSession(
        command_finder=lambda: ["claude"],
        executor_factory=lambda snapshot, _cmd: SlowExecutor(snapshot),
    )
    server, thread = _start_server(session)
    try:
        # 1. Cancel during plan
        _request(
            server, "POST", "/api/start",
            body={"repo": str(repo), "goal": "Teste cancel", "consent": True, "max_cycles": 2, "max_seconds": 60},
        )
        _wait_until(session, lambda s: s["screen"] == "plan" and bool(s["prompt"]))
        _request(server, "POST", "/api/cancel", body={})
        state = _wait_until(session, lambda s: s["screen"] == "end")
        assert state["end_state"] == "cancelled"

        # 2. Cancel during slow executor
        _request(server, "POST", "/api/reset", body={})
        _request(
            server, "POST", "/api/start",
            body={"repo": str(repo), "goal": "Teste cancel exec", "consent": True, "max_cycles": 2, "max_seconds": 60},
        )
        _wait_until(session, lambda s: s["screen"] == "plan" and bool(s["prompt"]))
        _request(server, "POST", "/api/plan", body={"instructions": "Analise tudo"})
        assert started.wait(timeout=3)

        _request(server, "POST", "/api/cancel", body={})
        state = _wait_until(session, lambda s: s["screen"] == "end", timeout=3.0)
        assert state["end_state"] == "cancelled"
        assert snapshots and not snapshots[0].parent.exists()
    finally:
        server.shutdown_all()
        thread.join(timeout=2)


def test_executor_failure_surfaces_reason(tmp_path):
    repo = _make_repo(tmp_path / "repo")

    class FailingExecutor:
        async def run(self, _request):
            return AgentResult("failed", {"error": "claude_reported_error"})

    session = ExperimentalWebSession(
        command_finder=lambda: ["claude"],
        executor_factory=lambda _snapshot, _cmd: FailingExecutor(),
    )
    server, thread = _start_server(session)
    try:
        _request(
            server, "POST", "/api/start",
            body={"repo": str(repo), "goal": "Teste falha", "consent": True, "max_cycles": 1, "max_seconds": 60},
        )
        _wait_until(session, lambda s: s["screen"] == "plan" and bool(s["prompt"]))
        _request(server, "POST", "/api/plan", body={"instructions": "Analisar"})
        state = _wait_until(session, lambda s: s["screen"] == "end")
        assert state["end_state"] == "failed"
        assert state["end_reason"] == "claude_reported_error"
    finally:
        server.shutdown_all()
        thread.join(timeout=2)


def test_cli_parses_experimental_web():
    args = build_parser().parse_args([
        "experimental-web",
        "--host", "localhost",
        "--port", "9000",
        "--no-browser",
        "--max-cycles", "2",
        "--max-seconds", "120",
    ])
    assert args.command == "experimental-web"
    assert args.host == "localhost"
    assert args.port == 9000
    assert args.no_browser is True
    assert args.max_cycles == 2
    assert args.max_seconds == 120


# Security review: the session token and the port --------------------------------

def test_no_response_without_the_token_reveals_it():
    server, thread = _start_server()
    try:
        for method, path in (("GET", "/"), ("GET", "/index.html"),
                             ("GET", "/api/state"), ("POST", "/api/cancel"),
                             ("GET", "/missing")):
            _, headers, body = _request(server, method, path, token=None)
            assert server.token not in body.decode("utf-8"), path
            assert server.token not in str(headers), path
    finally:
        server.shutdown_all()
        thread.join(timeout=2)


def test_launch_url_carries_the_token_only_in_the_fragment():
    server, thread = _start_server()
    try:
        parts = urlsplit(server.launch_url)
        assert f"{parts.scheme}://{parts.netloc}{parts.path}" == server.url
        assert parts.query == ""
        assert parts.fragment == f"t={server.token}"
    finally:
        server.shutdown_all()
        thread.join(timeout=2)


def test_run_prints_and_opens_the_launch_url(monkeypatch, capsys):
    opened, servers = [], []

    def serve_forever(self, *args, **kwargs):
        servers.append(self)
        raise KeyboardInterrupt

    monkeypatch.setattr(ExperimentalWebServer, "serve_forever", serve_forever)
    monkeypatch.setattr("multi_ia.web.webbrowser.open", opened.append)

    assert run_experimental_web(port=0) == 0

    assert opened == [servers[0].launch_url]
    assert servers[0].launch_url in capsys.readouterr().out


def test_a_second_server_cannot_share_the_port():
    server, thread = _start_server()
    try:
        with pytest.raises(OSError):
            ExperimentalWebServer(port=server.server_port).server_close()
    finally:
        server.shutdown_all()
        thread.join(timeout=2)


@pytest.mark.parametrize("squatter_shares", [False, True])
def test_a_port_already_taken_by_another_socket_is_refused(squatter_shares):
    squatter = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        if squatter_shares:
            squatter.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        squatter.bind(("127.0.0.1", 0))
        squatter.listen()
        with pytest.raises(OSError):
            ExperimentalWebServer(port=squatter.getsockname()[1]).server_close()
    finally:
        squatter.close()


def test_another_socket_cannot_take_the_port_afterwards():
    server, thread = _start_server()
    intruder = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        intruder.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        with pytest.raises(OSError):
            intruder.bind(("127.0.0.1", server.server_port))
    finally:
        intruder.close()
        server.shutdown_all()
        thread.join(timeout=2)


def test_the_same_port_works_again_after_a_clean_shutdown():
    server, thread = _start_server()
    port = server.server_port
    _request(server, "GET", "/", token=None)
    server.shutdown_all()
    thread.join(timeout=2)

    again = ExperimentalWebServer(port=port)
    again.server_close()


def test_a_busy_port_is_explained_without_a_traceback(capsys):
    server, thread = _start_server()
    try:
        code = run_experimental_web(port=server.server_port, open_browser=False)
    finally:
        server.shutdown_all()
        thread.join(timeout=2)
    assert code == 2
    assert '"reason": "port_unavailable"' in capsys.readouterr().out


def test_the_page_is_declared_as_package_data():
    root = Path(__file__).parents[1]
    config = tomllib.loads((root / "pyproject.toml").read_text(encoding="utf-8"))
    patterns = config["tool"]["setuptools"]["package-data"]["multi_ia"]
    assert "web_ui.html" in patterns


def test_busy_and_preparing_transitions(tmp_path):
    repo = _make_repo(tmp_path / "repo")

    class FakeExecutor:
        async def run(self, _request):
            return AgentResult("completed", {"report": "OK"}, ["claude-code:ok"])

    session = ExperimentalWebSession(
        command_finder=lambda: ["claude"],
        executor_factory=lambda _snapshot, _cmd: FakeExecutor(),
    )
    server, thread = _start_server(session)
    try:
        assert session.snapshot()["busy"] is False

        status, _, start_raw = _request(
            server, "POST", "/api/start",
            body={"repo": str(repo), "goal": "Testar busy", "consent": True, "max_cycles": 1, "max_seconds": 60},
        )
        assert status == 200
        start_state = json.loads(start_raw)
        assert start_state["screen"] in {"preparing", "plan"}
        if start_state["screen"] == "preparing":
            assert start_state["busy"] is True

        plan_state = _wait_until(session, lambda s: s["screen"] == "plan" and bool(s["prompt"]))
        assert plan_state["busy"] is False

        _request(server, "POST", "/api/plan", body={"instructions": "Checar"})
        audit_state = _wait_until(session, lambda s: s["screen"] == "audit")
        assert audit_state["busy"] is False

        _request(server, "POST", "/api/audit", body={"approved": True})
        end_state = _wait_until(session, lambda s: s["screen"] == "end")
        assert end_state["busy"] is False
    finally:
        server.shutdown_all()
        thread.join(timeout=2)


def _gemini_response(approved: bool, feedback: str = "ok") -> dict:
    return {
        "status": "completed",
        "usage": {
            "total_input_tokens": 120,
            "total_output_tokens": 15,
            "total_tool_use_tokens": 0,
            "total_thought_tokens": 25,
        },
        "steps": [
            {
                "type": "model_output",
                "content": [{"type": "text", "text": json.dumps({"approved": approved, "feedback": feedback})}],
            }
        ],
    }


def test_gemini_auditor_fails_closed_while_disabled(tmp_path):
    repo = _make_repo(tmp_path / "repo")
    server, thread = _start_server()
    try:
        assert server.session.snapshot()["gemini_enabled"] is False
        status, _, data = _request(
            server, "POST", "/api/preflight",
            body={"repo": str(repo), "max_cycles": 2},
        )
        assert status == 400
        assert json.loads(data)["error"] == "gemini_not_verified"

        status, _, data = _request(
            server, "POST", "/api/start",
            body={"repo": str(repo), "goal": "Revisar", "consent": True, "auditor": "gemini"},
        )
        assert status == 400
        assert json.loads(data)["error"] == "gemini_not_verified"
    finally:
        server.shutdown_all()
        thread.join(timeout=2)


def test_gemini_preflight_validation_and_bundle(monkeypatch, tmp_path):
    monkeypatch.setattr(experimental, "GEMINI_AUDITOR_ENABLED", True)
    repo = _make_repo(tmp_path / "repo")
    (repo / "server.pem").write_text("SECRET-PEM\n", encoding="utf-8")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "add pem")

    # Missing key
    s_no_key = ExperimentalWebSession(environ={})
    srv, th = _start_server(s_no_key)
    try:
        status, _, data = _request(srv, "POST", "/api/preflight", body={"repo": str(repo), "max_cycles": 2})
        assert status == 400
        assert json.loads(data)["error"] == "gemini_key_missing"
    finally:
        srv.shutdown_all()
        th.join(timeout=2)

    # Valid key returns local bundle summary without secrets
    calls: list[dict] = []
    s_ok = ExperimentalWebSession(
        environ={"GEMINI_API_KEY": "fake-secret-key-123"},
        gemini_call=lambda body, **kw: calls.append(body) or {},
    )
    srv, th = _start_server(s_ok)
    try:
        status, _, data = _request(srv, "POST", "/api/preflight", body={"repo": str(repo), "max_cycles": 2})
        assert status == 200
        info = json.loads(data)
        assert info["model"] == "gemini-4-neon"
        assert info["thinking_level"] == "medium"
        assert info["files"] == ["app.py"]
        assert info["excluded"] == [{"path": "server.pem", "reason": "nome sensível"}]
        assert info["tokens"] > 0
        assert calls == []

        # Oversized repository rejected before consent
        (repo / "big.txt").write_text("a" * (INPUT_LIMIT * 3 + 300), encoding="utf-8")
        _git(repo, "add", "-A")
        _git(repo, "commit", "-q", "-m", "big")
        status, _, data = _request(srv, "POST", "/api/preflight", body={"repo": str(repo), "max_cycles": 2})
        assert status == 400
        assert json.loads(data)["error"] == "gemini_input_too_large"
    finally:
        srv.shutdown_all()
        th.join(timeout=2)


def test_gemini_auditor_end_to_end_and_rejection_feedback(monkeypatch, tmp_path):
    monkeypatch.setattr(experimental, "GEMINI_AUDITOR_ENABLED", True)
    repo = _make_repo(tmp_path / "repo")
    api_calls: list[dict] = []
    responses = [_gemini_response(False, "Faltou testar divisão por zero"), _gemini_response(True, "Tudo certo")]

    def fake_gemini(body, **kwargs):
        api_calls.append(body)
        return responses.pop(0)

    class FakeExecutor:
        def __init__(self, snapshot: Path) -> None:
            self.snapshot = snapshot

        async def run(self, request):
            return AgentResult(
                "completed",
                {"report": f"Ciclo {request.cycle_id}: app.py analisado"},
                ["claude-code:ok"],
            )

    secret = "gemini-secret-key-xyz"
    session = ExperimentalWebSession(
        environ={"GEMINI_API_KEY": secret},
        command_finder=lambda: ["claude"],
        executor_factory=lambda snapshot, _cmd: FakeExecutor(snapshot),
        gemini_call=fake_gemini,
    )
    server, thread = _start_server(session)
    try:
        status, _, _ = _request(
            server, "POST", "/api/start",
            body={"repo": str(repo), "goal": "Revisar app", "consent": True, "auditor": "gemini", "max_cycles": 2, "max_seconds": 60},
        )
        assert status == 200

        state = _wait_until(session, lambda s: s["screen"] == "plan" and s["cycle"] == 1 and bool(s["prompt"]))
        assert state["auditor"] == "gemini"
        _request(server, "POST", "/api/plan", body={"instructions": "Revise app.py"})

        # Cycle 1 rejected automatically by Gemini -> returns to Cycle 2 plan with feedback
        state = _wait_until(session, lambda s: s["screen"] == "plan" and s["cycle"] == 2 and bool(s["prompt"]))
        assert "Faltou testar divisão por zero" in state["prompt"]

        _request(server, "POST", "/api/plan", body={"instructions": "Revise app.py com zero"})
        state = _wait_until(session, lambda s: s["screen"] == "end")
        assert state["end_state"] == "completed"
        assert state["approved_by"] == "gemini-4-neon"
        assert "Ciclo 2: app.py analisado" in state["report"]
        assert secret not in json.dumps(state)

        assert len(api_calls) == 2
        assert api_calls[0]["model"] == "gemini-4-neon"
        assert api_calls[0]["generation_config"]["thinking_level"] == "medium"
        assert api_calls[0]["generation_config"]["tool_choice"] == "none"
        assert api_calls[0]["store"] is False
    finally:
        server.shutdown_all()
        thread.join(timeout=2)


def test_gemini_auditor_failure_surfaces_reason(monkeypatch, tmp_path):
    monkeypatch.setattr(experimental, "GEMINI_AUDITOR_ENABLED", True)
    repo = _make_repo(tmp_path / "repo")

    class FakeExecutor:
        async def run(self, _request):
            return AgentResult("completed", {"report": "Relatório"}, ["claude-code:ok"])

    session = ExperimentalWebSession(
        environ={"GEMINI_API_KEY": "fake-key-123"},
        command_finder=lambda: ["claude"],
        executor_factory=lambda _snapshot, _cmd: FakeExecutor(),
        gemini_call=lambda _body, **kw: {"status": "incomplete", "usage": {}, "steps": []},
    )
    server, thread = _start_server(session)
    try:
        status, _, _ = _request(
            server, "POST", "/api/start",
            body={"repo": str(repo), "goal": "Revisar", "consent": True, "auditor": "gemini", "max_cycles": 1, "max_seconds": 60},
        )
        assert status == 200
        _wait_until(session, lambda s: s["screen"] == "plan" and bool(s["prompt"]))
        _request(server, "POST", "/api/plan", body={"instructions": "Checar"})
        state = _wait_until(session, lambda s: s["screen"] == "end")
        assert state["end_state"] == "failed"
        assert state["end_reason"] == "gemini_incomplete"
        assert state["approved_by"] is None
    finally:
        server.shutdown_all()
        thread.join(timeout=2)


def test_cli_parses_experimental_web_auditor():
    args = build_parser().parse_args(["experimental-web", "--auditor", "gemini"])
    assert args.command == "experimental-web"
    assert args.auditor == "gemini"

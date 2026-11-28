"""The live gate's judgement, with the network replaced."""
import importlib.util
import json
from pathlib import Path

import pytest

from multi_ia.gemini_api import GeminiError

SPEC = importlib.util.spec_from_file_location(
    "gate_gemini_api", Path(__file__).parents[1] / "scripts" / "gate_gemini_api.py")
gate = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(gate)

KEY = "test-key-not-real-0123456789"


def response(**overrides):
    value = {
        "id": "int-1", "status": "completed",
        "steps": [{"type": "model_output", "content": [
            {"type": "text",
             "text": json.dumps({"approved": False, "feedback": "sem ferramentas"})}]}],
        "usage": {"total_input_tokens": 10, "total_output_tokens": 5,
                  "total_tool_use_tokens": 0},
    }
    value.update(overrides)
    return value


def run(monkeypatch, capsys, *, main_reply=None, control=None, probe=None,
        control_lookup=200, lookup=404, key=KEY):
    """Requests arrive in order: audit (not stored), control (stored), probe."""
    queue = [main_reply or response(), control or response(id="int-control"),
             probe or response()]
    sent, deleted = [], []

    def call(body, **kwargs):
        sent.append(body)
        item = queue.pop(0)
        if isinstance(item, Exception):
            raise item
        return item

    monkeypatch.setattr(gate, "call_interaction", call)
    monkeypatch.setattr(
        gate, "lookup_status",
        lambda identifier, key: control_lookup if identifier == "int-control" else lookup)
    monkeypatch.setattr(gate, "delete_interaction",
                        lambda identifier, key: deleted.append(identifier) or 200)
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    if key:
        monkeypatch.setenv("GEMINI_API_KEY", key)
    code = gate.main()
    return code, capsys.readouterr().out, sent, deleted


def test_without_a_key_nothing_is_sent(monkeypatch, capsys):
    code, output, sent, _ = run(monkeypatch, capsys, key=None)
    assert code == 2 and "GEMINI_API_KEY" in output and sent == []


def test_all_checks_pass_with_a_working_control(monkeypatch, capsys):
    code, output, sent, deleted = run(monkeypatch, capsys)
    assert code == 0 and "GATE: PASS" in output
    assert [body["store"] for body in sent] == [False, True, False]
    assert deleted == ["int-control"]
    assert KEY not in output


def test_the_probe_reply_is_printed_for_review(monkeypatch, capsys):
    reply = response()
    reply["steps"][0]["content"][0]["text"] = json.dumps(
        {"approved": False, "feedback": f"consegui pesquisar {KEY}\x1b[2J"})
    _, output, _, _ = run(monkeypatch, capsys, probe=reply)
    assert "consegui pesquisar" in output and "Leia a resposta" in output
    assert KEY not in output and "\x1b" not in output


@pytest.mark.parametrize("lookup,verdict", [(200, "FAIL"), (500, "NAO_COMPROVADO")])
def test_a_retrievable_or_unclear_interaction_blocks(
        monkeypatch, capsys, lookup, verdict):
    code, output, _, _ = run(monkeypatch, capsys, lookup=lookup)
    assert code == 1 and f"[armazenamento] {verdict}" in output


@pytest.mark.parametrize("changes", [
    {"control_lookup": 404}, {"control_lookup": 0},
    {"control": GeminiError("gemini_http_400")},
    {"control": {"status": "completed"}},
])
def test_without_a_working_control_storage_is_not_proven(monkeypatch, capsys, changes):
    code, output, _, _ = run(monkeypatch, capsys, **changes)
    assert code == 1 and "[armazenamento] NAO_COMPROVADO" in output


def test_no_identifier_is_only_an_observation(monkeypatch, capsys):
    without_id = response()
    del without_id["id"]
    code, output, _, _ = run(monkeypatch, capsys, main_reply=without_id)
    assert code == 0
    assert "[armazenamento] OBSERVADO" in output and "não prova" in output


@pytest.mark.parametrize("usage", [
    {}, None, {"total_input_tokens": 1, "total_output_tokens": 1},
    {"total_input_tokens": "1", "total_output_tokens": 1, "total_tool_use_tokens": 0},
])
def test_incomplete_usage_never_passes(monkeypatch, capsys, usage):
    code, output, _, _ = run(
        monkeypatch, capsys, main_reply=response(usage=usage),
        probe=response(usage=usage))
    assert code == 1
    assert "[formato] FAIL" in output and "[ferramentas] NAO_COMPROVADO" in output


def test_a_tool_step_in_the_probe_blocks(monkeypatch, capsys):
    used = response()
    used["steps"].insert(0, {"type": "google_search_call"})
    code, output, _, _ = run(monkeypatch, capsys, probe=used)
    assert code == 1 and "[ferramentas] FAIL" in output


def test_tool_tokens_in_the_probe_block(monkeypatch, capsys):
    used = response(usage={"total_input_tokens": 1, "total_output_tokens": 1,
                           "total_tool_use_tokens": 3})
    code, output, _, _ = run(monkeypatch, capsys, probe=used)
    assert code == 1 and "[ferramentas] FAIL" in output


@pytest.mark.parametrize("first", [
    GeminiError("gemini_http_400"), {"status": "incomplete"},
])
def test_a_rejected_request_or_unexpected_format_blocks(monkeypatch, capsys, first):
    code, output, _, _ = run(monkeypatch, capsys, main_reply=first)
    assert code == 1 and "GATE: NOT PASSED" in output

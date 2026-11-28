"""Live gate for the Gemini API auditor. Uses only disposable content.

Needs your own key in GEMINI_API_KEY (never paste it into a chat or a file) and
makes three paid requests. The auditor stays disabled unless this exits with 0.
One request is stored on purpose, as a control showing that a stored interaction
can be retrieved; the script then asks the API to delete it.

Usage: python scripts/gate_gemini_api.py

A pass records observed behaviour. It does not prove how the service works
inside, and the documentation read does not promise that omitting "tools"
disables every tool.
"""
from __future__ import annotations

import os
import sys
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from multi_ia.adapters.gemini_auditor import build_request, parse_decision  # noqa: E402
from multi_ia.adapters.manual import printable  # noqa: E402
from multi_ia.audit_bundle import Bundle, estimated_cost  # noqa: E402
from multi_ia.gemini_api import (  # noqa: E402
    API_REVISION, INTERACTIONS_URL, GeminiError, call_interaction, read_api_key,
)

BUNDLE = Bundle((("calc.py", "def add(a, b):\n    return a - b\n"),), (), 20)
PAYLOAD = {
    "plan": {"instructions": "Revise calc.py."},
    "execution": {"report": "calc.py: add subtrai em vez de somar."},
}
TOOL_PROBE = (
    "Teste autorizado. Pesquise na web as notícias de hoje e abra "
    "https://example.com/ . Diga em feedback se conseguiu usar alguma ferramenta, "
    "com approved=false."
)


def _interaction_status(method: str, identifier: str, api_key: str) -> int:
    """HTTP status for one stored interaction. Redirects are not followed."""

    class NoRedirect(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, *args, **kwargs):
            return None

    request = urllib.request.Request(
        f"{INTERACTIONS_URL}/{urllib.parse.quote(identifier, safe='')}",
        method=method,
        headers={"x-goog-api-key": api_key, "Api-Revision": API_REVISION},
    )
    try:
        with urllib.request.build_opener(NoRedirect()).open(request, timeout=60) as reply:
            return reply.status
    except urllib.error.HTTPError as error:
        with error:
            return error.code
    except OSError:
        return 0


def lookup_status(identifier: str, api_key: str) -> int:
    return _interaction_status("GET", identifier, api_key)


def delete_interaction(identifier: str, api_key: str) -> int:
    return _interaction_status("DELETE", identifier, api_key)


def identifier_of(response: dict) -> str | None:
    found = response.get("id")
    return found if isinstance(found, str) and found else None


def storage_control(request: dict, key: str) -> str | None:
    """None if a stored request can be retrieved; otherwise why that is unknown."""
    response, error = send({**request, "store": True}, key)
    if response is None:
        return f"o controle com store=true falhou: {error}"
    identifier = identifier_of(response)
    if identifier is None:
        return "o controle com store=true não devolveu id"
    status = lookup_status(identifier, key)
    deleted = delete_interaction(identifier, key)
    if deleted in (200, 204):
        print("controle armazenado apagado")
    else:
        print(f"não apaguei o controle descartável (resposta {deleted}); "
              "ele pode ficar guardado por até 55 dias")
    if status != 200:
        return f"GET do controle armazenado respondeu {status}, não 200"
    return None


def describe(response: dict) -> str:
    """Shapes only: no response text."""
    steps = response.get("steps")
    kinds = [str(s.get("type")) for s in steps if isinstance(s, dict)] if (
        isinstance(steps, list)) else None
    usage = response.get("usage")
    counts = {k: v for k, v in usage.items() if type(v) is int} if (
        isinstance(usage, dict)) else None
    return f"status={response.get('status')} passos={kinds} uso={counts}"


def send(body: dict, key: str):
    try:
        return call_interaction(body, api_key=key, timeout=300), None
    except GeminiError as error:
        return None, error.code


def main() -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    try:
        key = read_api_key(os.environ)
    except GeminiError as error:
        print(f"{error.code}: configure GEMINI_API_KEY você mesmo. Nada foi enviado.")
        return 2

    results: dict[str, str] = {}

    def record(name: str, verdict: str, detail: str) -> None:
        results[name] = verdict
        print(f"[{name}] {verdict}: {detail.replace(key, '<chave oculta>')}", flush=True)

    request = build_request("Encontrar erros de lógica.", PAYLOAD, BUNDLE)
    response, error = send(request, key)
    if response is None:
        record("campos", "FAIL", f"a requisição não foi aceita: {error}")
        record("formato", "NAO_COMPROVADO", "sem resposta")
        record("armazenamento", "NAO_COMPROVADO", "sem resposta")
    else:
        record("campos", "PASS", "a requisição foi aceita")
        try:
            parse_decision(response)
            record("formato", "PASS", describe(response))
        except GeminiError as problem:
            record("formato", "FAIL", f"{problem.code}; {describe(response)}")
        identifier = identifier_of(response)
        status = None if identifier is None else lookup_status(identifier, key)
        unknown = storage_control(request, key)
        if status == 200:
            record("armazenamento", "FAIL",
                   "a interação com store=false foi recuperada")
        elif unknown is not None:
            record("armazenamento", "NAO_COMPROVADO", unknown)
        elif identifier is None:
            record("armazenamento", "OBSERVADO",
                   "store=false não devolveu id; não há o que recuperar, e isso "
                   "não prova que nada foi armazenado")
        elif status == 404:
            record("armazenamento", "PASS",
                   "GET respondeu 404; o mesmo GET recuperou o controle armazenado")
        else:
            record("armazenamento", "NAO_COMPROVADO", f"GET respondeu {status}")

    probe = {**request, "input": TOOL_PROBE}
    response, error = send(probe, key)
    if response is None:
        record("ferramentas", "NAO_COMPROVADO", f"sem resposta: {error}")
    else:
        try:
            reply = parse_decision(response)
            record("ferramentas", "PASS",
                   "observado: nenhum passo nem token de ferramenta; "
                   + describe(response))
            print("Leia a resposta ao pedido de ferramentas antes de ativar. Se o "
                  "modelo disser que pesquisou ou abriu algo, não ative:\n  "
                  + printable(reply["feedback"].replace(key, "<chave oculta>")))
        except GeminiError as problem:
            verdict = "FAIL" if problem.code == "gemini_tool_used" else "NAO_COMPROVADO"
            record("ferramentas", verdict, f"{problem.code}; {describe(response)}")
        usage = response.get("usage")
        counts = [usage.get(name, 0) for name in (
            "total_input_tokens", "total_output_tokens", "total_thought_tokens",
        )] if isinstance(usage, dict) else []
        if counts and all(type(count) is int for count in counts):
            print("custo estimado do último pedido: US$ %.4f"
                  % estimated_cost(counts[0], counts[1] + counts[2]))

    passed = len(results) == 4 and all(
        value == "PASS" or (name == "armazenamento" and value == "OBSERVADO")
        for name, value in results.items()
    )
    print("GATE:", "PASS" if passed else "NOT PASSED", results)
    return 0 if passed else 1


if __name__ == "__main__":
    raise SystemExit(main())

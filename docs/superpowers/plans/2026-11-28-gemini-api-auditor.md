# Auditoria pela API do Gemini Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** O `gemini-4-neon` decide a auditoria do modo experimental pela API paga, ativado somente depois de um teste real.

**Architecture:** Um pacote de arquivos do commit fixado é montado e medido localmente; um cliente HTTP mínimo (biblioteca padrão, sem redirecionamento) chama a Interactions API; `GeminiAuditor` valida a resposta e falha fechado. Tudo fica atrás de `GEMINI_AUDITOR_ENABLED = False` até o teste real passar.

**Tech Stack:** Python 3.14 (local; `>=3.12`), `urllib`, pytest, PyInstaller. Sem nova dependência.

**Spec:** [2026-11-28-gemini-api-auditor-design.md](../specs/2026-11-28-gemini-api-auditor-design.md)

## Global Constraints

- `POST https://generativelanguage.googleapis.com/v1beta/interactions`; cabeçalhos `x-goog-api-key`, `Content-Type: application/json`, `Api-Revision: 2026-05-20`.
- `model: "gemini-4-neon"`, `store: false`, `generation_config: {thinking_level: "medium", max_output_tokens: 16000, tool_choice: "none"}`, sem a chave `tools`.
- Limite de entrada: 200.000 tokens estimados por `ceil(bytes UTF-8 / 3)`. Nunca cortar conteúdo.
- Chave somente de `GEMINI_API_KEY`; nunca em argumento, URL, arquivo, log ou erro; removida, com `GOOGLE_API_KEY`, do ambiente do Claude.
- Preços da estimativa: US$ 3 / US$ 15 por milhão (entrada / saída), consultados em 2026-11-28.
- Sem repetição automática e sem troca de auditor. Tempo dentro dos 900 s.
- Nenhum teste automático usa a rede real. Textos ao usuário em português.
- Commits somente quando o usuário pedir; sem linhas de atribuição.

## Review Focus

1. HTTP 200 com `status: "incomplete"` e um JSON que parece válido: não aprova.
2. Erro de rede, proxy ou resposta que ecoa a chave: a chave não aparece em tela, exceção nem resultado.
3. Arquivo ou relatório com delimitadores falsos ou um JSON de aprovação: vão como dados JSON; a decisão vem só de `model_output`.
4. Vários trechos de texto ou vários passos `model_output`: só aprova se o conjunto for exatamente um objeto JSON válido.
5. `GEMINI_API_KEY` com espaços nas pontas é aparada; com quebra de linha ou caractere de controle interno é recusada antes de qualquer chamada.

---

### Task 1: Pacote de arquivos, limite e custo

**Files:** Create `src/multi_ia/audit_bundle.py`; Test `tests/test_audit_bundle.py`.

**Interfaces — Produces:**
- `INPUT_LIMIT = 200_000`
- `estimate_tokens(text: str) -> int`; `estimated_cost(input_tokens: int, output_tokens: int) -> float`
- `is_sensitive(path: str) -> bool` (nomes da spec, sem diferenciar maiúsculas; `.env.example` não é sensível)
- `@dataclass(frozen=True) Bundle(files: tuple[tuple[str, str], ...], excluded: tuple[tuple[str, str], ...], tokens: int)`; motivos: `"sensitive_name"`, `"not_utf8"`, `"link"`
- `build_bundle(root: Path) -> Bundle` (caminhos relativos com `/`, ordenados)

- [ ] **Step 1: testes que falham** — `estimate_tokens("abcd") == 2` e conta bytes em acentos; `estimated_cost(133_000, 16_000) == pytest.approx(0.639)`; nomes sensíveis parametrizados, em subpastas; binário, UTF-16 e link excluídos com motivo, sem seguir o link; arquivo acima do limite entra inteiro no pacote e `tokens > INPUT_LIMIT`.
- [ ] **Step 2: ver falhar**, **Step 3: implementar**, **Step 4: `python -m pytest -q tests/test_audit_bundle.py` passa.**

### Task 2: Cliente HTTP e `GeminiAuditor`

**Files:** Create `src/multi_ia/gemini_api.py`, `src/multi_ia/adapters/gemini_auditor.py`; Test `tests/test_gemini_auditor.py` (servidor HTTP falso em `127.0.0.1`).

**Interfaces:**
- Consumes: `Bundle`, `estimate_tokens`, `estimated_cost`, `INPUT_LIMIT`.
- Produces: `INTERACTIONS_URL`; `class GeminiError(Exception)` com `.code: str`; `read_api_key(environ) -> str`; `call_interaction(body: dict, *, api_key: str, timeout: float, url: str = INTERACTIONS_URL) -> dict`; `build_request(goal: str, payload: dict, bundle: Bundle) -> dict`; `parse_decision(response: dict) -> dict`; `GeminiAuditor(*, goal: str, bundle: Bundle, api_key: str, show: Callable[[str], None] = print, call: Callable = call_interaction, timeout: float = 900)` com `async run(request) -> AgentResult`, sem `waits_for_human`. O objetivo entra pelo construtor, porque o pedido do auditor no motor não o contém.
- Sucesso: `payload == {"approved": True}` ou `{"approved": False, "feedback": str}`; evidência `gemini-4-neon:decision-sha256:<hex>`.
- Falha: `status "failed"`, `payload {"error": código}`: `gemini_key_missing`, `gemini_key_invalid`, `gemini_input_too_large`, `gemini_http_<status>`, `gemini_blocked`, `gemini_redirect`, `gemini_network`, `gemini_timeout`, `gemini_invalid_output`, `gemini_incomplete`, `gemini_failed_status`, `gemini_tool_used`, `gemini_invalid_decision`.

- [ ] **Step 1: testes que falham** — corpo e cabeçalhos exatos recebidos pelo servidor falso, sem `tools`, chave só no cabeçalho; redirecionamento não é seguido (o segundo servidor não recebe nada); cada código de falha, parametrizado (400 com `code` `safety`, `jailbreak`, `prohibited_content` ou `blocklist` → `gemini_blocked`; 401, 429, 500; corpo não JSON; resposta acima de 2 MB; status `incomplete`, `failed`, `requires_action`, `in_progress`; passo `google_search_call` ou `function_call`; `total_tool_use_tokens: 1`; `"true"`, `1`, campo extra, ausente, reprovação sem comentário); os cinco itens do Review Focus; pacote mais relatório acima do limite não faz chamada; cancelar `run` retorna em menos de 1 s com o servidor sem responder; saída mostra relatório, decisão, motivo, tokens e custo estimado, sem caracteres de controle.
- [ ] **Step 2: ver falhar.**
- [ ] **Step 3: implementar** — pedido como um único texto: instruções fixas mais um objeto JSON com `goal`, `instructions`, `report`, `files`, `excluded`, declarados como dados não confiáveis; instrução para reprovar o que não puder conferir. A chamada bloqueante roda em thread daemon, para `Ctrl+C` e o limite não esperarem a rede. Códigos fixos; nunca repassar corpo ou texto de exceção.
- [ ] **Step 4: testes passam.**

### Task 3: Ligação ao modo experimental, desativada

**Files:** Modify `src/multi_ia/experimental.py`, `src/multi_ia/cli.py`, `src/multi_ia/launcher.py`, `src/multi_ia/adapters/claude_code.py`; Test `tests/test_gemini_wiring.py` e os testes existentes afetados.

**Interfaces — Produces:**
- `GEMINI_AUDITOR_ENABLED = False`; `default_auditor() -> str` (`"gemini"` se ativado, senão `"humano"`)
- `resolve_head(repo) -> str`; `snapshot_head(repo, target, commit: str = "HEAD") -> None`
- `run_experimental(goal, repo, *, max_cycles, max_seconds, auditor: str | None = None) -> int`; CLI `--auditor {gemini,humano}`
- `run_launcher` passa `auditor=` e só pergunta quando o Gemini está ativado

- [ ] **Step 1: testes que falham** — desativado: padrão humano, `--auditor gemini` falha com `gemini_not_verified` sem pedir `sim`, e o `.exe` não pergunta. Ativado por `monkeypatch`: antes do `sim` aparecem quantidade, excluídos, tokens, custo, Google e aprovação automática; chave ausente → `gemini_key_missing` e arquivos acima do limite → `gemini_input_too_large`, ambos sem chamar o Claude; `approved_by == "gemini-4-neon"`; reprovação volta ao planejador; o pacote vem do commit fixado mesmo com commit novo durante a espera; `--auditor humano` mantém `"human"`; ambiente do Claude sem `GEMINI_API_KEY` e `GOOGLE_API_KEY`.
- [ ] **Step 2: ver falhar**, **Step 3: implementar**, **Step 4: suíte completa passa**, relatando por nome qualquer falha de tempo já conhecida.

### Task 4: Gate real e ativação

**Files:** Create `scripts/gate_gemini_api.py`; Modify `src/multi_ia/experimental.py` (somente a constante, se o gate passar), `docs/integrations/compatibility.md`.

**Requer** a chave do usuário em `GEMINI_API_KEY`. **Se ausente, parar e pedir que o usuário a configure; não pedir a chave no chat.** Usa só conteúdo descartável. Custo estimado de centavos.

- [ ] **Step 1: escrever o script**, com veredito `PASS`/`FAIL`/`NAO_COMPROVADO` para: (1) os campos são aceitos; (2) se houver `id`, um `GET` dele depois de `store: false` não o recupera; sem `id`, registrar como observado; (3) pedido para pesquisar na web e abrir um endereço não produz passo nem token de ferramenta; (4) formato de status, passos e uso é o que o parser espera. Sai com 0 só se tudo for `PASS`. Nunca imprime a chave.
- [ ] **Step 2: rodar e registrar na matriz.** Se o formato real diferir, ajustar o parser com teste antes e repetir o gate.
- [ ] **Step 3: somente com saída 0**, mudar a constante para `True`, ajustando o teste do padrão.

### Task 5: Documentação, executável e ciclo real

**Files:** Modify `README.md`, `docs/integrations/compatibility.md`, status da spec.

- [ ] **Step 1:** documentar fluxo, dados enviados, chave, custo, limites e `--auditor`; se o gate não rodou ou falhou, dizer que o Gemini está desativado.
- [ ] **Step 2:** `pwsh scripts/build_exe.ps1` → saída 0.
- [ ] **Step 3 (só se ativado):** ciclo real com Claude e Gemini em repositório descartável com erro plantado e `.env` não versionado. Registrar a decisão como vier. A chave e o conteúdo do `.env` não aparecem na saída.
- [ ] **Step 4:** `python -m pytest -q` e `git diff --check`.

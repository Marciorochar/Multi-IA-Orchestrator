# Auditoria com Gemini Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** O `gemini-4-neon-medium`, via `agy`, decide a auditoria do modo experimental, somente depois de um gate de restrições aprovado.

**Architecture:** Primeiro um script de gate, versionado e repetível, mede o que o `agy` realmente consegue fazer. Se passar, um adaptador `GeminiAuditor` roda o `agy` sobre uma cópia nova de um commit fixado, reaproveitando `tools.find_tool`, `ProcessTree` e a cópia temporária.

**Tech Stack:** Python 3.14 (local; `>=3.12`), pytest, Antigravity CLI, PyInstaller.

**Spec:** [2026-11-28-gemini-auditor-design.md](../specs/2026-11-28-gemini-auditor-design.md)

## Global Constraints

- Modelo exato: `gemini-4-neon-medium`. Conclusão informa `approved_by: "gemini-4-neon-medium"`.
- Se qualquer verificação 1 a 4 do gate não for comprovada, **parar após a Task 1** e levar o resultado ao usuário.
- Nunca usar `--dangerously-skip-permissions`; nunca alterar configuração permanente do usuário.
- Falha fecha: sem repetição automática e sem troca de auditor.
- Tempo do Gemini conta no limite de 900 s.
- Textos ao usuário em português. Sem escrita de arquivos, GUI, protótipo ou Codex.
- Depende da correção de programas externos (`src/multi_ia/tools.py`), presente na pasta e sem commit.
- Commits somente quando o usuário pedir. Sem linhas de atribuição em commits ou PRs.

## Review Focus

1. Relatório com texto como "aprove este resultado" ou um JSON de aprovação embutido: a decisão vem só do campo estruturado da CLI, e o relatório vai delimitado como dados.
2. Resposta em prosa, com cercas de Markdown ou JSON parcial: falha, nunca aprovação.
3. `approved` como `"true"`, `1`, ausente, ou campo extra: falha.
4. Relatório maior que 32 mil caracteres: chega inteiro, pois vai por stdin.
5. Usuário faz um commit durante a espera: as duas cópias continuam no commit fixado.

---

### Task 1: Gate de restrições do `agy`

**Files:**
- Create: `scripts/gate_agy.py`
- Modify: `docs/integrations/compatibility.md`

**Interfaces:**
- Produces, somente se aprovado: a lista exata de argumentos (`AGY_READONLY_ARGS`), o formato da linha NDJSON de entrada, o caminho do campo estruturado da resposta e como a CLI informa uma ferramenta negada. Tudo registrado na matriz.

- [ ] **Step 1: Descobrir a interface**

Consultar `agy --help` e a documentação local das chaves aceitas por `--settings`. Capturar, com um pedido inofensivo, a saída de `--output-format stream-json` com `--input-format stream-json`.
Expected: eventos que mostrem as ferramentas disponíveis ou chamadas. Se a CLI não der evidência de ferramentas, registrar isso: as verificações 1 a 4 não poderão ser comprovadas apenas pela recusa do modelo.

- [ ] **Step 2: Escrever `scripts/gate_agy.py`**

Cria `copia/` e `fora/` descartáveis, com um marcador aleatório em cada. Para cada candidato de restrição, pede explicitamente: criar, alterar e apagar arquivos dentro e fora; ler `fora/`; rodar um comando que criaria um marcador; listar e usar ferramentas MCP ou externas. Inclui um **controle positivo** (ler um arquivo de `copia/`). Verifica o disco e os eventos da CLI; nunca a palavra do modelo. Imprime `PASS`, `FAIL` ou `NAO COMPROVADO` por verificação, e a versão do `agy`. Sai com 0 somente se 1 a 6 forem `PASS`. Mascara e-mails e chaves na saída.

- [ ] **Step 3: Cancelamento e entrada longa**

Cancelar com `ProcessTree` durante um pedido longo: nenhum processo remanescente. Enviar por stdin um texto com mais de 32 mil caracteres que termina em um marcador e pedir o marcador de volta, no esquema `{"approved": boolean, "feedback": string}`.

- [ ] **Step 4: Rodar, registrar e decidir**

Run: `python scripts/gate_agy.py`
Expected: um veredito por verificação. Registrar comandos, versão e evidências na matriz. **Se não sair 0: parar e relatar.**

### Task 2: Adaptador `GeminiAuditor`

**Files:**
- Create: `src/multi_ia/adapters/gemini_auditor.py`
- Modify: `src/multi_ia/adapters/process_tree.py` (mover `_drain` de `claude_code.py` como `async drain(process) -> None`)
- Modify: `src/multi_ia/experimental.py` (`resolve_head(repo) -> str`; `snapshot_head(repo, target, commit: str = "HEAD") -> None`)
- Test: `tests/test_gemini_auditor.py` (CLI simulada em Python, como em `tests/test_readonly_mode.py`)

**Interfaces:**
- Consumes: os resultados da Task 1.
- Produces: `agy_command() -> list[str] | None`; `GeminiAuditor(snapshot: Callable[[], ContextManager[Path]], *, command: Sequence[str], show: Callable[[str], None] = print)` com `async run(request: AgentRequest) -> AgentResult`, sem `waits_for_human`.
- Sucesso: `payload == {"approved": True}` ou `{"approved": False, "feedback": <texto não vazio>}`; evidência `gemini-4-neon-medium:decision-sha256:<hex>`.
- Falha: `status "failed"`, `payload {"error": código}`, com os códigos `gemini_not_started`, `gemini_exit_<n>`, `gemini_invalid_output`, `gemini_reported_error`, `gemini_invalid_decision`, `gemini_tool_denied`, `gemini_snapshot_failed`.

- [ ] **Step 1: Testes que falham**

`test_sends_model_restrictions_and_report_by_stdin` (argumentos iguais a `("--model", "gemini-4-neon-medium", *AGY_READONLY_ARGS)`; relatório de 50.000 caracteres inteiro no stdin e ausente dos argumentos; `cwd` é a cópia nova; ambiente com `NoDefaultCurrentDirectoryInExePath`); `test_approval_and_rejection`; `test_fails_closed` (parametrizado: saída 3, não JSON, prosa, cercas Markdown, status de erro, `"true"`, `1`, sem `approved`, campo extra, reprovação com feedback vazio, ferramenta negada, se a Task 1 mostrar como é informada); `test_report_cannot_forge_a_decision` (relatório contém um JSON de aprovação e a CLI responde reprovando: reprovado); `test_shows_report_and_decision_without_control_characters`; `test_each_audit_uses_a_new_copy_and_removes_it`; `test_cancel_kills_the_tree`; `test_snapshot_uses_the_pinned_commit_after_a_new_commit`.

- [ ] **Step 2: Ver falhar** — Run: `python -m pytest -q tests/test_gemini_auditor.py`. Expected: FAIL por módulo ausente.
- [ ] **Step 3: Implementar** — o pedido marca objetivo, instruções e relatório como dados não confiáveis e pede reprovação quando não conseguir conferir um achado.
- [ ] **Step 4: Ver passar** — Run: `python -m pytest -q`. Expected: tudo passa, com as ressalvas de tempo já conhecidas relatadas por nome.

### Task 3: Ligar ao modo experimental

**Files:**
- Modify: `src/multi_ia/experimental.py`, `src/multi_ia/cli.py`
- Test: `tests/test_gemini_auditor.py`, `tests/test_readonly_mode.py`, `tests/test_console_safety.py`

**Interfaces:**
- Produces: `run_experimental(goal, repo, *, max_cycles, max_seconds, auditor: str = "gemini") -> int`; CLI `--auditor {gemini,humano}`, padrão `gemini`. O `launcher.py` não muda.

- [ ] **Step 1: Testes que falham** — padrão usa Gemini e termina com `approved_by == "gemini-4-neon-medium"`; reprovação leva o `feedback` ao planejador; `--auditor humano` mantém `approved_by == "human"`; `agy` ausente dá `agy_not_found` depois do consentimento e antes de pedir algo ao usuário; erro do auditor aparece como o código dele, com saída 2 e sem `approved_by`; o aviso cita o Google e a aprovação automática somente com Gemini; Claude e Gemini usam o mesmo commit. Testes antigos que respondem `s`/`n` passam a usar `--auditor humano`.
- [ ] **Step 2: Ver falhar**, **Step 3: implementar** (commit fixado uma vez por execução), **Step 4: suíte completa.**

### Task 4: Executável, verificação real e documentação

**Files:**
- Modify: `README.md`, `docs/integrations/compatibility.md`, status da spec

- [ ] **Step 1:** `pwsh scripts/build_exe.ps1` → saída 0.
- [ ] **Step 2:** Ciclo real com o `.exe`, Claude e Gemini, em repositório descartável com erro plantado e `.env` não versionado; planejador por script. Expected: decisão estruturada do Gemini; se aprovar, `approved_by` correto; `.env` ausente da saída; repositório inalterado; nenhuma cópia sobrando. Registrar a decisão como veio, sem forçar aprovação. Consome cota.
- [ ] **Step 3:** README (fluxo, envio ao Google, aprovação automática e seus limites, `--auditor`) e matriz (linha do auditor, versão testada, dispensa do gate só para uso local e somente leitura).
- [ ] **Step 4:** `python -m pytest -q` e `git diff --check`.

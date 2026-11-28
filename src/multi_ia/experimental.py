"""Experimental read-only run with real tools, from the terminal only.

Manual planner (ChatGPT) -> Claude Code reading a copy of HEAD -> audit by a
person or, once its live gate has passed, by the Gemini API.
Nothing is persisted and the run cannot be resumed.
"""
from __future__ import annotations

import asyncio
import json
import os
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import time
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

from multi_ia.adapters.claude_code import (
    DEFAULT_MODEL, ClaudeCodeExecutor, claude_command, validate_model,
)
from multi_ia.adapters.gemini_auditor import MODEL as GEMINI_MODEL, GeminiAuditor
from multi_ia.adapters.manual import ManualAuditor, ManualPlanner, printable
from multi_ia.audit_bundle import INPUT_LIMIT, Bundle, build_bundle, estimated_cost
from multi_ia.console import discard_pending_input, on_console_close, process_alive
from multi_ia.engine import CycleOutcome, Orchestrator, OrchestratorState
from multi_ia.gemini_api import GeminiError, call_interaction, read_api_key
from multi_ia.policies import ExecutionPolicy
from multi_ia.tools import git_executable
from multi_ia.workspace import git_environment

WARNING = """MODO EXPERIMENTAL SOMENTE LEITURA
- O Claude Code lerá uma cópia temporária dos arquivos do último commit (HEAD).
  Arquivos não versionados e alterações sem commit ficam de fora.
- Segredos que estejam no commit podem ser lidos e enviados à Anthropic.
- O que você colar no ChatGPT vai para a OpenAI.
- O uso consome cota ou gera custo; o orquestrador não controla esse gasto.
- Use apenas repositórios em que você confia. Isto não é um sandbox.
{audit}
- Nada é salvo e não há como retomar.
Digite "sim" para continuar:"""

HUMAN_NOTE = "- A auditoria é feita por você."
GEMINI_NOTE = """- O relatório e os textos listados acima vão para o Google (API paga do Gemini),
  inclusive segredos que estejam dentro deles. store: false não elimina os
  registros de segurança previstos nos termos.
- O Gemini decide sozinho: a aprovação é automática, é opinião de um modelo e
  nenhum teste é executado.
- Confira os termos da API (18 anos ou mais; uso profissional ou comercial)."""

# Set to True only after scripts/gate_gemini_api.py passes with a real key.
GEMINI_AUDITOR_ENABLED = False
_EXCLUSION_REASONS = {
    "sensitive_name": "nome sensível", "not_utf8": "binário ou não UTF-8",
    "link": "link",
}


def default_auditor() -> str:
    return "gemini" if GEMINI_AUDITOR_ENABLED else "humano"


def resolve_head(repo: str | Path) -> str:
    """The commit that every copy in this run must come from."""
    try:
        found = subprocess.run(
            [git_executable(), "rev-parse", "--verify", "HEAD^{commit}"],
            cwd=Path(repo).resolve(strict=True), env=git_environment(),
            check=True, capture_output=True, text=True, timeout=60,
        )
    except (OSError, subprocess.SubprocessError):
        raise ValueError("repository_snapshot_failed") from None
    return found.stdout.strip()


def _bundle_for(repo: str | Path, commit: str) -> Bundle:
    """Read the committed text into memory; the copy is removed right away."""
    with temporary_snapshot() as workspace:
        tree = workspace / "tree"
        tree.mkdir()
        snapshot_head(repo, tree, commit)
        return build_bundle(tree)


def _show_preflight(bundle: Bundle, max_cycles: int) -> None:
    print(f"Arquivos para o Gemini: {len(bundle.files)}", flush=True)
    for path, _ in bundle.files:
        print(f"  + {printable(path)}")
    if bundle.excluded:
        print(f"Fora do envio: {len(bundle.excluded)}")
        for path, reason in bundle.excluded:
            print(f"  - {printable(path)} ({_EXCLUSION_REASONS[reason]})")
    cost = estimated_cost(bundle.tokens, 16_000)
    print(
        f"Estimativa dos arquivos: {bundle.tokens} tokens (limite {INPUT_LIMIT}), "
        "sem contar o relatório.\n"
        f"Custo estimado por auditoria: cerca de US$ {cost:.2f} com 16 mil tokens "
        f"de saída; até {max_cycles} auditorias. Estimativa, não é teto de cobrança.\n",
        flush=True,
    )


def snapshot_head(
    repo: str | Path, target: str | Path, commit: str = "HEAD",
) -> None:
    """Extract the files of a commit (HEAD by default), without .git, into target."""
    # The archive stays next to the target, inside the same disposable folder.
    with tempfile.TemporaryDirectory(
        prefix="multi-ia-archive-", dir=Path(target).parent
    ) as scratch:
        archive = Path(scratch) / "head.tar"
        try:
            subprocess.run(
                [git_executable(), "archive", "--format=tar", f"--output={archive}",
                 commit],
                cwd=Path(repo).resolve(strict=True), env=git_environment(),
                check=True, capture_output=True, timeout=120,
            )
            with tarfile.open(archive) as bundle:
                # Refuses entries and links that would leave the target.
                bundle.extractall(target, filter="data")
        except (OSError, subprocess.SubprocessError, tarfile.TarError):
            raise ValueError("repository_snapshot_failed") from None


_SNAPSHOT_NAME = re.compile(r"multi-ia-snapshot-(\d+)-.+")


def remove_stale_snapshots(root: str | Path | None = None) -> None:
    """Remove copies left by runs whose process no longer exists."""
    try:
        entries = list(Path(root or tempfile.gettempdir()).iterdir())
    except OSError:
        return
    for entry in entries:
        match = _SNAPSHOT_NAME.fullmatch(entry.name)
        if (match and entry.is_dir() and not entry.is_symlink()
                and not process_alive(int(match.group(1)))):
            shutil.rmtree(entry, ignore_errors=True)


@contextmanager
def temporary_snapshot(root: str | Path | None = None) -> Iterator[Path]:
    """A disposable folder for the project copy, named after this process."""
    workspace = Path(tempfile.mkdtemp(
        prefix=f"multi-ia-snapshot-{os.getpid()}-", dir=root
    ))

    def remove() -> None:
        # A process that is still exiting can briefly hold the folder open.
        for _ in range(5):
            shutil.rmtree(workspace, ignore_errors=True)
            if not workspace.exists():
                return
            time.sleep(0.2)

    try:
        with on_console_close(remove):
            yield workspace
    finally:
        remove()
        if workspace.exists():
            print(f"Atenção: apague manualmente a cópia temporária: {workspace}", flush=True)


def _report(state: str, reason: str | None, **extra) -> None:
    print(json.dumps(
        {"mode": "experimental-readonly", "state": state, "reason": reason, **extra},
        sort_keys=True,
    ), flush=True)


def _progress(event: dict) -> None:
    if event.get("type") == "stage_started" and event.get("role") == "executor":
        print("\nClaude Code analisando a cópia do projeto... (Ctrl+C cancela)", flush=True)


def _reason(outcome: CycleOutcome) -> str | None:
    for role in ("executor", "auditor"):
        result = outcome.results.get(role)
        if result is not None and result.status == "failed":
            return result.payload.get("error", outcome.reason)
    return outcome.reason


def run_experimental(
    goal: str, repo: str, *, max_cycles: int, max_seconds: float,
    auditor: str | None = None, executor_model: str | None = None,
) -> int:
    auditor = auditor or default_auditor()
    try:
        model = validate_model(executor_model)
    except ValueError as error:
        _report("failed", str(error))
        return 2
    try:
        if not goal.strip() or auditor not in {"gemini", "humano"}:
            raise ValueError("empty goal")
        policy = ExecutionPolicy(max_cycles=max_cycles, max_seconds=max_seconds, max_retries=0)
    except ValueError:
        _report("failed", "invalid_run_configuration")
        return 2

    use_gemini = auditor == "gemini"
    if use_gemini and not GEMINI_AUDITOR_ENABLED:
        _report("failed", "gemini_not_verified")
        return 2
    commit = api_key = bundle = None
    if use_gemini:
        # Everything here is local; nothing leaves the machine before consent.
        try:
            api_key = read_api_key(os.environ)
            commit = resolve_head(repo)
            remove_stale_snapshots()
            bundle = _bundle_for(repo, commit)
            if bundle.tokens > INPUT_LIMIT:
                raise GeminiError("gemini_input_too_large")
        except GeminiError as error:
            _report("failed", error.code)
            return 2
        except ValueError as error:
            _report("failed", str(error))
            return 2
        except Exception:
            _report("failed", "internal_failure")
            return 2
        _show_preflight(bundle, max_cycles)

    print(f"Modelo do executor: {model}")
    if model != DEFAULT_MODEL:
        print(f"O teste de somente leitura foi feito com {DEFAULT_MODEL}. Para este "
              f"modelo, rode: python scripts/gate_claude.py {model}")
    print(WARNING.format(audit=GEMINI_NOTE if use_gemini else HUMAN_NOTE), flush=True)
    # Pasted or typed-ahead text must not give consent.
    discard_pending_input()
    if sys.stdin.readline().strip().lower() != "sim":
        _report("cancelled", "consent_declined")
        return 2
    command = claude_command()
    if command is None:
        _report("failed", "claude_not_found")
        return 2

    try:
        remove_stale_snapshots()
        commit = commit or resolve_head(repo)
        with temporary_snapshot() as workspace:
            snapshot = workspace / "tree"
            snapshot.mkdir()
            snapshot_head(repo, snapshot, commit)
            reviewer = GeminiAuditor(
                goal=goal, bundle=bundle, api_key=api_key, call=call_interaction,
                show=lambda text: print(text, flush=True), timeout=max_seconds,
            ) if use_gemini else ManualAuditor()
            engine = Orchestrator(
                ManualPlanner(),
                ClaudeCodeExecutor(snapshot, command=command, model=model),
                reviewer, policy=policy, execution_mode="readonly",
                initial_payload={"goal": goal}, event_sink=_progress,
            )
            outcome = asyncio.run(engine.run(f"experimental-{uuid.uuid4().hex[:12]}"))
    except KeyboardInterrupt:
        _report("cancelled", "interrupted")
        return 2
    except ValueError as exc:
        _report("failed", str(exc))
        return 2
    except Exception:
        _report("failed", "internal_failure")
        return 2

    completed = outcome.state is OrchestratorState.COMPLETED
    approver = GEMINI_MODEL if use_gemini else "human"
    extra = {"approved_by": approver} if completed else {}
    _report(outcome.state.value, _reason(outcome), executor_model=model, **extra)
    return 0 if completed else 2

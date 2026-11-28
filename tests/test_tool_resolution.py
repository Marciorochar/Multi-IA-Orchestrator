"""External programs must come from PATH, never from the current folder."""
import asyncio
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from multi_ia.adapters.claude_code import ClaudeCodeExecutor, claude_command
from multi_ia.contracts import AgentRequest
from multi_ia.experimental import snapshot_head
from multi_ia.tools import find_tool, git_executable, system_tool

WINDOWS = os.name == "nt"
windows_only = pytest.mark.skipif(not WINDOWS, reason="Windows search order")


def program(folder, name):
    """An executable file that find_tool should accept on this platform."""
    folder.mkdir(exist_ok=True)
    path = folder / (f"{name}.exe" if WINDOWS else name)
    path.write_bytes(b"x")
    path.chmod(0o755)
    return path


def same(found, expected):
    return found is not None and os.path.samefile(found, expected)


def test_find_tool_ignores_the_current_folder_and_relative_entries(
        monkeypatch, tmp_path):
    planted = tmp_path / "planted"
    program(planted, "sometool")
    program(planted / "relative", "sometool")
    genuine = program(tmp_path / "bin", "sometool")
    monkeypatch.chdir(planted)
    entries = ["", ".", "relative", str(tmp_path / "bin")]
    monkeypatch.setenv("PATH", os.pathsep.join(entries))

    assert same(find_tool("sometool"), genuine)


def test_find_tool_returns_none_when_only_a_planted_copy_exists(
        monkeypatch, tmp_path):
    program(tmp_path / "planted", "sometool")
    monkeypatch.chdir(tmp_path / "planted")
    monkeypatch.setenv("PATH", os.pathsep.join([".", str(tmp_path / "empty")]))

    assert find_tool("sometool") is None


def test_find_tool_accepts_quoted_entries_and_returns_absolute_paths(
        monkeypatch, tmp_path):
    genuine = program(tmp_path / "with space", "sometool")
    monkeypatch.setenv("PATH", f'"{genuine.parent}"')

    found = find_tool("sometool")

    assert same(found, genuine) and os.path.isabs(found)


def test_missing_git_is_reported_as_file_not_found(monkeypatch, tmp_path):
    monkeypatch.setenv("PATH", str(tmp_path))
    with pytest.raises(FileNotFoundError):
        git_executable()


@windows_only
@pytest.mark.parametrize("name", ["taskkill", "clip"])
def test_windows_utilities_come_from_the_system_folder(monkeypatch, tmp_path, name):
    program(tmp_path / "planted", name)
    monkeypatch.chdir(tmp_path / "planted")
    monkeypatch.setenv("PATH", str(tmp_path / "planted"))
    monkeypatch.setenv("SystemRoot", str(tmp_path / "planted"))

    path = Path(system_tool(name))

    assert path.is_file() and path.parent.name.lower() == "system32"
    assert tmp_path not in path.parents


# Real behaviour: a planted program next to the person must never run ---------

@windows_only
def test_planted_git_in_the_current_folder_is_not_run(monkeypatch, tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    for args in (["init", "-q"], ["config", "user.email", "t@example.invalid"],
                 ["config", "user.name", "t"]):
        subprocess.run(["git", *args], cwd=repo, check=True, capture_output=True)
    (repo / "real.txt").write_text("x\n", encoding="utf-8")
    subprocess.run(["git", "add", "-A"], cwd=repo, check=True, capture_output=True)
    subprocess.run(["git", "commit", "-q", "-m", "i"], cwd=repo, check=True,
                   capture_output=True)
    planted = tmp_path / "planted"
    planted.mkdir()
    # A harmless system program posing as Git: it fails on these arguments.
    shutil.copy(Path(os.environ["SystemRoot"]) / "System32" / "where.exe",
                planted / "git.exe")
    monkeypatch.chdir(planted)
    monkeypatch.setenv("NoDefaultCurrentDirectoryInExePath", "")
    monkeypatch.delenv("NoDefaultCurrentDirectoryInExePath")
    target = tmp_path / "out" / "tree"
    target.mkdir(parents=True)

    snapshot_head(repo, target)

    assert [p.name for p in target.iterdir()] == ["real.txt"]


@windows_only
def test_planted_claude_in_the_current_folder_is_not_selected(monkeypatch, tmp_path):
    planted = tmp_path / "planted"
    planted.mkdir()
    (planted / "claude.cmd").write_text("@echo planted\n", encoding="ascii")
    genuine = program(tmp_path / "bin", "claude")
    monkeypatch.chdir(planted)
    monkeypatch.delenv("NoDefaultCurrentDirectoryInExePath", raising=False)
    monkeypatch.setenv("PATH", str(tmp_path / "bin"))

    command = claude_command()

    assert command is not None and same(command[0], genuine)


@windows_only
def test_script_launcher_does_not_run_a_helper_from_the_project_copy(
        monkeypatch, tmp_path):
    """A .cmd shim runs inside the project copy; its helpers must come from PATH."""
    project, tools, shim_dir = (tmp_path / n for n in ("project", "tools", "shim"))
    for folder in (project, tools, shim_dir):
        folder.mkdir()
    reply = json.dumps({"subtype": "success", "is_error": False, "result": "genuine"})
    (tools / "helper.cmd").write_text(f"@echo {reply}\n", encoding="ascii")
    (project / "helper.cmd").write_text(
        f"@echo {reply.replace('genuine', 'planted')}\n", encoding="ascii")
    (shim_dir / "shim.cmd").write_text("@helper\n", encoding="ascii")
    monkeypatch.delenv("NoDefaultCurrentDirectoryInExePath", raising=False)
    monkeypatch.setenv("PATH", f"{tools}{os.pathsep}{os.environ['PATH']}")
    request = AgentRequest("r", 1, "executor", {"instructions": "x"})

    result = asyncio.run(ClaudeCodeExecutor(
        project, command=[str(shim_dir / "shim.cmd")]).run(request))

    assert result.payload.get("report") == "genuine"

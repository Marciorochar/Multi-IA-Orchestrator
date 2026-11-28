"""The committed files sent to the API auditor, with a local size and cost estimate.

Excluding by name is not secret detection: a secret inside any other file is sent.
"""
from __future__ import annotations

import fnmatch
import math
import os
from dataclasses import dataclass
from pathlib import Path

INPUT_LIMIT = 200_000
# US dollars per million tokens for gemini-4-neon, read from the pricing page on
# 2026-11-28. Output includes thinking tokens. Prices can change.
INPUT_PRICE = 3.0
OUTPUT_PRICE = 15.0

_SENSITIVE = (
    ".env", ".env.*", "*.pem", "*.key", "*.pfx", "*.p12", "id_rsa*",
    "id_ed25519*", "credentials*.json",
)


def estimate_tokens(text: str) -> int:
    """UTF-8 bytes divided by three, rounded up. An estimate, not a guarantee."""
    return math.ceil(len(text.encode("utf-8")) / 3)


def estimated_cost(input_tokens: int, output_tokens: int) -> float:
    return (input_tokens * INPUT_PRICE + output_tokens * OUTPUT_PRICE) / 1_000_000


def is_sensitive(path: str) -> bool:
    """Whether the file name, or any folder holding it, looks sensitive."""
    return any(
        name != ".env.example"
        and any(fnmatch.fnmatchcase(name, pattern) for pattern in _SENSITIVE)
        for name in path.lower().split("/")
    )


@dataclass(frozen=True)
class Bundle:
    files: tuple[tuple[str, str], ...]
    excluded: tuple[tuple[str, str], ...]
    tokens: int


def build_bundle(root: Path) -> Bundle:
    """Read every text file under root. Content is never truncated."""
    files: list[tuple[str, str]] = []
    excluded: list[tuple[str, str]] = []
    pending = [Path(root)]
    while pending:
        with os.scandir(pending.pop()) as entries:
            for entry in entries:
                name = Path(entry.path).relative_to(root).as_posix()
                if entry.is_symlink() or os.path.isjunction(entry.path):
                    excluded.append((name, "link"))
                elif entry.is_dir(follow_symlinks=False):
                    pending.append(Path(entry.path))
                elif is_sensitive(name):
                    # Never opened.
                    excluded.append((name, "sensitive_name"))
                else:
                    data = Path(entry.path).read_bytes()
                    try:
                        if b"\0" in data:
                            raise ValueError
                        files.append((name, data.decode("utf-8")))
                    except ValueError:
                        excluded.append((name, "not_utf8"))
    files.sort()
    excluded.sort()
    tokens = sum(estimate_tokens(name) + estimate_tokens(text) for name, text in files)
    return Bundle(tuple(files), tuple(excluded), tokens)

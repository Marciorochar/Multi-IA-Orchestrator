"""Which committed files go to the auditor, and how large and costly that is."""
import os

import pytest

from multi_ia.audit_bundle import (
    INPUT_LIMIT, build_bundle, estimate_tokens, estimated_cost, is_sensitive,
)


def write(root, name, data=b"x\n"):
    path = root / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return path


def test_estimate_counts_utf8_bytes_and_rounds_up():
    assert estimate_tokens("") == 0
    assert estimate_tokens("abcd") == 2
    # Three accented characters are six bytes.
    assert estimate_tokens("ção") == 2
    assert estimate_tokens("ééé") == 2


def test_estimated_cost_uses_the_recorded_prices():
    assert estimated_cost(133_000, 16_000) == pytest.approx(0.639)


@pytest.mark.parametrize("path", [
    ".env", "a/.env", ".env.local", "a/.ENV.production", "x.pem", "dir/Y.KEY",
    "cert.pfx", "cert.p12", "id_rsa", "ssh/id_rsa.pub", "id_ed25519",
    "credentials.json", "cfg/credentials-prod.json",
    ".env/production", "app/.ENV.local/values.txt", "certs.pem/readme.txt",
])
def test_sensitive_names(path):
    assert is_sensitive(path) is True


@pytest.mark.parametrize("path", [
    ".env.example", "a/.env.example", "env.py", "keys.py", "docs/key.md",
    "pem.txt", "credentials.py", ".env.example/readme.txt", "env/config.py",
])
def test_ordinary_names(path):
    assert is_sensitive(path) is False


def test_bundle_lists_files_sorted_with_forward_slashes(tmp_path):
    write(tmp_path, "b.py", b"print(2)\n")
    write(tmp_path, "a/c.py", "# ção\n".encode())
    bundle = build_bundle(tmp_path)

    assert bundle.files == (("a/c.py", "# ção\n"), ("b.py", "print(2)\n"))
    assert bundle.excluded == ()
    assert bundle.tokens == sum(
        estimate_tokens(name) + estimate_tokens(text) for name, text in bundle.files
    )


def test_bundle_excludes_with_a_reason(tmp_path):
    write(tmp_path, "ok.txt")
    write(tmp_path, ".env", b"SECRET=1\n")
    write(tmp_path, "image.bin", b"\x00\x01\x02")
    write(tmp_path, "latin1.txt", "ação".encode("latin-1"))
    write(tmp_path, "wide.txt", "ok".encode("utf-16"))

    bundle = build_bundle(tmp_path)

    assert [name for name, _ in bundle.files] == ["ok.txt"]
    assert bundle.excluded == (
        (".env", "sensitive_name"), ("image.bin", "not_utf8"),
        ("latin1.txt", "not_utf8"), ("wide.txt", "not_utf8"),
    )
    assert "SECRET" not in str(bundle)


def test_bundle_never_follows_links(tmp_path):
    root, outside = tmp_path / "root", tmp_path / "outside"
    write(outside, "secret.txt", b"outside-content\n")
    write(root, "ok.txt")
    try:
        os.symlink(outside / "secret.txt", root / "file-link.txt")
        os.symlink(outside, root / "dir-link", target_is_directory=True)
    except OSError:
        pytest.skip("creating links needs a privilege this system does not grant")

    bundle = build_bundle(root)

    assert "outside-content" not in str(bundle)
    assert bundle.excluded == (("dir-link", "link"), ("file-link.txt", "link"))


def test_oversized_content_is_kept_whole_and_exceeds_the_limit(tmp_path):
    text = "a" * (INPUT_LIMIT * 3 + 30)
    write(tmp_path, "big.txt", text.encode())

    bundle = build_bundle(tmp_path)

    assert bundle.files[0][1] == text
    assert bundle.tokens > INPUT_LIMIT


@pytest.mark.skipif(os.name != "nt", reason="Windows junctions")
def test_bundle_never_follows_a_junction(tmp_path):
    import _winapi

    root, outside = tmp_path / "root", tmp_path / "outside"
    write(outside, "secret.txt", b"outside-content\n")
    write(root, "ok.txt")
    _winapi.CreateJunction(str(outside), str(root / "junction"))

    bundle = build_bundle(root)

    assert "outside-content" not in str(bundle)
    assert bundle.excluded == (("junction", "link"),)

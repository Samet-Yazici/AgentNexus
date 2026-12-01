from __future__ import annotations

import pytest


@pytest.fixture(autouse=True)
def isolated_home(tmp_path, monkeypatch):
    """Her test sahte bir HOME ile çalışır; gerçek ~/.claude asla görülmez."""
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    monkeypatch.delenv("CLAUDE_CONFIG_DIR", raising=False)
    # Kurulum kilidi/kurtarma verisi de gerçek bir kullanıcı override'ına gitmesin.
    monkeypatch.delenv("AGENTNEXUS_USER_DIR", raising=False)
    # Testler Claude Code'un içinden de koşturulabilir; sonuç ortama bağlı olmamalı.
    for name in ("CLAUDECODE", "CLAUDE_CODE_SESSION_ID", "AGENTNEXUS_SESSION", "CLAUDE_CODE_CHILD_SESSION"):
        monkeypatch.delenv(name, raising=False)
    return home


@pytest.fixture
def claude_dir(tmp_path):
    return tmp_path / "claude"


@pytest.fixture
def project(tmp_path):
    p = tmp_path / "project"
    p.mkdir()
    return p


def parse_frontmatter(text: str) -> dict[str, str]:
    assert text.startswith("---\n"), "missing frontmatter"
    block = text[4:].split("\n---\n", 1)[0]
    out = {}
    for line in block.splitlines():
        key, _, value = line.partition(":")
        value = value.strip()
        if value.startswith('"') and value.endswith('"'):
            value = value[1:-1].replace('\\"', '"').replace("\\\\", "\\")
        out[key.strip()] = value
    return out


def state_file(project, name: str):
    """Projenin durum dizinindeki dosya (v0.3.0: varsayılan olarak proje dışında)."""
    from agentnexus import state
    directory = state.state_dir(project)
    directory.mkdir(parents=True, exist_ok=True)
    return directory / name

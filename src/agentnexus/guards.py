"""Koruyucu kurallar: ajanların araç çağrıları için izin denetimi (saf fonksiyonlar).

Claude Code ajan ön bilgisindeki `PreToolUse` hook'ları bu kuralları çağırır
(`agentnexus hook guard-bash <rol>`, `agentnexus hook guard-write`). Hook 2 ile
çıkarsa Claude Code araç çağrısını engeller (2.1.332'de canlı doğrulandı).

Sınırlar — dürüstçe:

* Bu bir sandbox DEĞİLDİR. `orchestrator` için izin listesi sıkıdır; yazan
  ajanlar için ret listesi yalnız bilinen yıkıcı kalıpları yakalar ve örneğin
  `python -c` ile aşılabilir. Gerçek dosya sistemi yalıtımı Claude Code'un
  oturum düzeyindeki sandbox ayarıdır (kullanıcı kararı; AgentNexus ayar yazmaz).
* Hook'lar yalnız Claude Code onları çalıştırdığında etkilidir: kullanıcı
  kapsamı kurulum, güvenilen proje ya da `--agents` ile. `-p` + proje kapsamı
  kurulumda proje ajanlarının hook'ları çalışmaz.
* reviewer / security / researcher için koruma hook değil, aracın hiç
  verilmemesidir; o her yerde geçerlidir.
"""

from __future__ import annotations

import re
import shlex
import tempfile
from pathlib import Path

from agentnexus.memory import MEMORY_DIRNAME

# Orkestratörün çalıştırabileceği salt-okunur yardımcılar.
_READ_COMMANDS = frozenset({"ls", "pwd", "cat", "head", "tail", "wc", "grep", "which", "echo", "cd", "true",
                            "date", "stat"})
_GIT_READ_SUBCOMMANDS = frozenset({"status", "diff", "log", "show", "rev-parse", "ls-files", "blame", "describe"})
_CONTROL = frozenset({"&&", "||", ";", "|", "&"})
# AgentNexus'un CLI ile yönettiği durum dosyaları: ajanlar bunlara doğrudan yazmamalı.
STATE_FILES = ("tasks.json", "tasks.lock", "config.json", "metrics.jsonl")
GENERATED_MEMORY = ("task-board.md",)

# Yazan ajanlar için: geri alınamaz / yayımlayan / geçmişi bozan kalıplar.
_DESTRUCTIVE = (
    (re.compile(r"^git\s+(?:-C\s+\S+\s+)?push\b"), "git push publishes; only the user may ask for it"),
    (re.compile(r"^git\s+(?:-C\s+\S+\s+)?reset\b.*--hard"), "git reset --hard discards work"),
    (re.compile(r"^git\s+(?:-C\s+\S+\s+)?clean\b"), "git clean deletes untracked files"),
    (re.compile(r"^git\s+(?:-C\s+\S+\s+)?(?:rebase|filter-branch|filter-repo)\b"), "rewrites git history"),
    (re.compile(r"^git\s+(?:-C\s+\S+\s+)?commit\b.*--amend"), "rewrites git history"),
    (re.compile(r"^git\s+(?:-C\s+\S+\s+)?branch\s+.*-[dD]\b"), "deletes a branch"),
    (re.compile(r"^git\s+(?:-C\s+\S+\s+)?tag\s+.*-d\b"), "deletes a tag"),
    (re.compile(r"^git\s+(?:-C\s+\S+\s+)?stash\s+(?:drop|clear)\b"), "discards stashed work"),
    (re.compile(r"^git\s+(?:-C\s+\S+\s+)?(?:checkout|restore)\s+.*(?:--\s|\.\s*$)"), "discards working-tree changes"),
    (re.compile(r"^sudo\b"), "sudo is not allowed"),
    (re.compile(r"^(?:rm|rmdir)\b.*\s(?:/|~|\$HOME|\.\.|\.git)(?:/|\s|$)"), "deletes outside the task's files"),
    (re.compile(r"^rm\b.*\s-[a-zA-Z]*[rR][a-zA-Z]*\s+(?:\.|\*)\s*$"), "recursive delete of the working directory"),
    (re.compile(r"^(?:npm|pnpm|yarn)\s+publish\b|^twine\s+upload\b|^cargo\s+publish\b|^gh\s+release\b"),
     "publishing is not allowed"),
    (re.compile(r"^(?:mkfs|dd|shutdown|reboot|chown)\b"), "system-level command"),
)
_PIPE_TO_SHELL = re.compile(r"\|\s*(?:sudo\s+)?(?:sh|bash|zsh|python[0-9.]*)\b")
_STATE_PATH = re.compile(r"\.agentnexus[/\\](?:tasks\.json|tasks\.lock|config\.json|metrics\.jsonl)")
_CLAUDE_CONFIG_PATH = re.compile(r"(?:^|[\s/\\'\"=])\.claude[/\\](?:settings[^\s/\\]*\.json|agents|skills|commands|hooks)")


class Denied(Exception):
    """Araç çağrısı reddedildi; mesaj ajana gösterilir."""


def _segments(command: str) -> list[list[str]]:
    """Komutu denetim operatörlerinden bölerek sözcük listelerine ayırır.

    Ayrıştırılamayan, komut ikamesi ya da tehlikeli yönlendirme içeren komut
    `Denied` fırlatır (kapalı-başarısız).
    """
    if "`" in command or "$(" in command or "<(" in command or ">(" in command:
        raise Denied("command substitution is not allowed here")
    # Satır sonu kabukta komut ayırıcıdır; sözcük ayrıştırıcı onu boşluk sayar.
    command = command.replace("\r", "").replace("\n", " ; ")
    lexer = shlex.shlex(command, posix=True, punctuation_chars=True)
    lexer.whitespace_split = True
    try:
        tokens = list(lexer)
    except ValueError as exc:
        raise Denied(f"could not parse the command ({exc})") from exc
    segments: list[list[str]] = [[]]
    i = 0
    while i < len(tokens):
        tok = tokens[i]
        if tok in _CONTROL:
            segments.append([])
        elif tok and tok[0] in "<>":
            # Yönlendirme: yalnız /dev/null'a ya da başka bir akışa (2>&1) izin var.
            target = tokens[i + 1] if i + 1 < len(tokens) else ""
            if tok in (">&", "<&") and target in ("1", "2"):
                i += 1
            elif tok in (">", ">>") and target == "/dev/null":
                i += 1
            else:
                raise Denied("writing to files with shell redirection is not allowed here")
        elif tok and all(c in "();<>|&" for c in tok):
            # Alt kabuk, `|&`, `;;` gibi tanınmayan operatörler: kapalı-başarısız.
            raise Denied(f"shell operator {tok!r} is not allowed here")
        else:
            segments[-1].append(tok)
        i += 1
    return [s for s in segments if s]


def _git_subcommand(words: list[str]) -> tuple[str, list[str]]:
    rest = words[1:]
    while rest and rest[0] == "-C" and len(rest) >= 2:
        rest = rest[2:]
    if not rest or rest[0].startswith("-"):
        raise Denied("git options before the subcommand are not allowed (only -C <path>)")
    return rest[0], rest[1:]


def check_orchestrator_bash(command: str) -> None:
    """Orkestratör yalnız `agentnexus` ve salt-okunur komutları çalıştırabilir."""
    for words in _segments(command):
        head = words[0]
        if "=" in head and not head.startswith("="):
            raise Denied("environment assignments are not allowed here")
        if head == "agentnexus":
            continue
        if head == "git":
            sub, args = _git_subcommand(words)
            if sub == "branch" and all(a in ("--show-current", "-a", "--list", "-r", "-v", "-vv") for a in args):
                continue
            if sub not in _GIT_READ_SUBCOMMANDS:
                raise Denied(f"'git {sub}' is not read-only; delegate changes to a specialist agent")
            if any(a.startswith("--output") or a == "-o" for a in args):
                raise Denied("git --output writes a file")
            continue
        if head in _READ_COMMANDS:
            continue
        raise Denied(f"'{head}' is not available to the orchestrator; it may only run 'agentnexus …' and "
                     "read-only commands. Delegate this work to a specialist agent.")


def check_writer_bash(command: str) -> None:
    """Yazan ajanlar: bilinen yıkıcı / yayımlayan komutlar ve durum dosyası kurcalama reddedilir."""
    flat = " ".join(command.split())
    if _PIPE_TO_SHELL.search(flat) and re.search(r"\b(?:curl|wget)\b", flat):
        raise Denied("piping a download into a shell is not allowed")
    pieces = re.split(r"\s*(?:&&|\|\||;|\|)\s*", flat)
    for piece in pieces:
        piece = re.sub(r"^(?:[A-Za-z_][A-Za-z0-9_]*=\S*\s+)+", "", piece.strip())
        for pattern, reason in _DESTRUCTIVE:
            if pattern.search(piece):
                raise Denied(f"blocked: {reason}. If the user explicitly asked for this, they must run it "
                             "themselves.")
        first = piece.split(" ", 1)[0] if piece else ""
        # `echo x > dosya` gibi: ilk sözcük zararsız olsa da yönlendirme yazmadır.
        reads_only = (first in _READ_COMMANDS or first == "agentnexus") and ">" not in piece
        if _STATE_PATH.search(piece) and not reads_only:
            raise Denied("AgentNexus state files (.agentnexus/tasks.json, config.json, metrics.jsonl) are "
                         "managed by the 'agentnexus' command; do not modify them directly")
        if _CLAUDE_CONFIG_PATH.search(piece) and not reads_only:
            raise Denied("Claude Code configuration (.claude/settings, agents, skills) must not be modified "
                         "by AgentNexus agents")


def check_bash(role: str, command: str) -> None:
    if role == "orchestrator":
        check_orchestrator_bash(command)
    else:
        check_writer_bash(command)


def _inside(path: Path, root: Path) -> bool:
    try:
        path.relative_to(root)
        return True
    except ValueError:
        return False


def check_write(file_path: str, cwd: Path, project_root: Path | None, active_scopes: list[str] | None) -> None:
    """Write/Edit hedefi için dosya düzeyi denetim.

    `active_scopes`: aktif yazan görevlerin normalleştirilmiş kapsamlarının
    birleşimi (boş dize = tüm proje); aktif görev yoksa None (kapsam zorlanmaz).
    """
    if project_root is None:
        return  # AgentNexus projesi değil: zorlanacak bir şey yok
    root = project_root.resolve()
    raw = Path(file_path)
    target = (raw if raw.is_absolute() else Path(cwd) / raw).resolve()

    memory_dir = root / MEMORY_DIRNAME
    if _inside(target, memory_dir):
        rel = target.relative_to(memory_dir).as_posix()
        if rel.startswith("memory/") and rel.endswith(".md") and rel.split("/")[-1] not in GENERATED_MEMORY:
            return
        raise Denied(f".agentnexus/{rel} is managed by the 'agentnexus' command; use it instead of editing "
                     "the file (only .agentnexus/memory/*.md notes may be edited)")
    if _inside(target, root / ".claude"):
        raise Denied("Claude Code configuration under .claude/ must not be modified by AgentNexus agents")
    if not _inside(target, root):
        for tmp_root in {tempfile.gettempdir(), "/tmp", "/var/tmp"}:
            tmp = Path(tmp_root).resolve()
            # Geçici dizine yazmak serbest — proje de geçici dizinin içindeyse değil
            # (o zaman "proje dışı" kardeş dizinler de geçici dizinde olurdu).
            if _inside(target, tmp) and not _inside(root, tmp):
                return
        raise Denied(f"{target} is outside the project ({root}); agents may only write inside the project")
    if active_scopes is None:
        return
    rel = target.relative_to(root).as_posix()
    if rel == "CLAUDE.md" and "CLAUDE.md" not in active_scopes:
        raise Denied("CLAUDE.md holds the user's instructions; it may only be edited by a task that lists "
                     "CLAUDE.md explicitly in --files")
    folded = rel.casefold()
    for scope in active_scopes:
        s = scope.casefold()
        if s == "" or folded == s or folded.startswith(s + "/"):
            return
    shown = ", ".join(s or "(whole project)" for s in active_scopes)
    raise Denied(f"{rel} is outside the declared file scope of the running task(s) [{shown}]. Stop and report "
                 "which file you need; the orchestrator can widen the scope with "
                 "'agentnexus task scope <ID> --add <path>'.")

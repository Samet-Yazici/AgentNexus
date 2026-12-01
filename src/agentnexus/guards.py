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
import unicodedata
from pathlib import Path

from agentnexus.memory import MEMORY_DIRNAME

# Orkestratörün çalıştırabileceği salt-okunur yardımcılar.
# `cd` bilinçli olarak YOK: `cd başka && agentnexus …` başka bir projede komut çalıştırırdı.
_READ_COMMANDS = frozenset({"ls", "pwd", "cat", "head", "tail", "wc", "grep", "which", "echo", "true",
                            "date", "stat"})
# Orkestratörün çağırabileceği `agentnexus` alt komutları. Kurulumu, modeli ya da
# başka dizinleri değiştirenler (install, uninstall, init, orchestrator use…,
# metrics import-session, hook) kullanıcıya / giriş skill'ine aittir.
_ORCH_AGENTNEXUS = {
    "extensions": frozenset({"list"}),
    "task": None,  # alt komut ayrıca denetlenir
    "memory": frozenset({"append"}),
    "status": None, "doctor": None, "detect": None, "agents-json": None, "--version": None,
    "brief": None, "integrate": None,          # `integrate --apply` ayrıca reddedilir
    "workspace": frozenset({"list"}),
    "state": frozenset({"show", "check"}),
    "learn": frozenset({"status", "list", "show", "inspect", "doctor", "note"}),   # kararlar kullanıcınındır
    "metrics": frozenset({"summary", "invocation"}),
    "orchestrator": frozenset({"status"}),
    "models": frozenset({"check"}),
}
_ORCH_TASK_DENIED = frozenset({"approve"})  # kullanıcı onayı ajan tarafından verilemez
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
    (re.compile(r"^git\s+(?:-C\s+\S+\s+)?config\b.*\b(?:diff\.external|core\.pager|core\.fsmonitor|"
                r"core\.hookspath|core\.sshcommand|alias\.|credential\.|filter\.)", re.I),
     "git configuration that makes git run other programs"),
)
_USER_ONLY_CLI = re.compile(r"\bagentnexus(?:\.exe)?\b.*\b(?:task\s+approve|approval\s|config\s+test-command|"
                            r"config\s+set|orchestrator\s+(?:use|fallback|restore)|uninstall|install|"
                            r"integrate\s+.*--apply|state\s+(?:location|repair|migrate)|workspace\s+prune|"
                            r"learn\s+(?:approve|reject|disable|rollback|add|export)|"
                            r"learn\s+note\b.*--source[=\s]+['\"]?user)")
# Ajan kimliği hook girdisinden gelir; bir ajanın bu değişkenleri kendisi vermesi kimlik taklididir.
_IDENTITY_ENV = re.compile(r"(?:AGENTNEXUS_(?:AGENT_ID|AGENT_TYPE|SESSION|STATE|STATE_DIR|USER_DIR|MAIN_SESSION)|CLAUDE_CODE_SESSION_ID)\b")
_BRANCH_SWITCH = re.compile(r"^git\s+(?:-C\s+\S+\s+)?(?:switch\b|worktree\b|checkout\s+(?!--)(?:-[bB]\s+)?[A-Za-z0-9_./-]+\s*$)")
_GIT_INTERNALS = re.compile(r"(?:^|[\s/\\'\"=])\.git[/\\](?:hooks|config|info)\b", re.I)
_PIPE_TO_SHELL = re.compile(r"\|\s*(?:sudo\s+)?(?:sh|bash|zsh|python[0-9.]*)\b")
_STATE_PATH = re.compile(r"\.agentnexus[/\\](?:projects[/\\][^/\\\s]+[/\\])?(?:tasks\.json|tasks\.lock|"
                         r"config\.json|metrics\.jsonl|journal[^/\\\s]*\.jsonl|guard-state\.json|approval\.json|"
                         r"learning\b)",
                         re.I)
_CLAUDE_CONFIG_PATH = re.compile(r"(?:^|[\s/\\'\"=])\.claude[/\\](?:settings[^\s/\\]*\.json|agents|skills|commands|hooks)", re.I)


class Denied(Exception):
    """Araç çağrısı reddedildi; mesaj ajana gösterilir."""


def _segments(command: str) -> list[list[str]]:
    """Komutu denetim operatörlerinden bölerek sözcük listelerine ayırır.

    Ayrıştırılamayan, komut ikamesi ya da tehlikeli yönlendirme içeren komut
    `Denied` fırlatır (kapalı-başarısız).
    """
    if "`" in command or "$(" in command or "<(" in command or ">(" in command:
        raise Denied("command substitution is not allowed here")
    # bash ile shlex'in farklı yorumladığı tırnak biçimleri: `$'…'` (ANSI-C) ve
    # `$"…"`. Ayrışma, gizli komut demektir → kapalı-başarısız.
    if "$'" in command or '$"' in command:
        raise Denied("$'…' and $\"…\" quoting is not allowed here")
    if "\x00" in command:
        raise Denied("NUL byte in command")
    # Satır sonu kabukta komut ayırıcıdır; sözcük ayrıştırıcı onu boşluk sayar.
    command = command.replace("\r", "").replace("\n", " ; ")
    lexer = shlex.shlex(command, posix=True, punctuation_chars=True)
    lexer.whitespace_split = True
    # shlex varsayılan olarak `#` sonrasını YORUM sayıp atar; bash ise `x#; komut`
    # içindeki `#`i sözcüğün parçası sayar ve `komut`u çalıştırır. Yorum işlemeyi
    # kapat: `#` sıradan bir karakter olsun, satırın tamamı denetlensin.
    lexer.commenters = ""
    try:
        tokens = list(lexer)
    except ValueError as exc:
        raise Denied(f"could not parse the command ({exc})") from exc
    segments: list[list[str]] = [[]]
    i = 0
    while i < len(tokens):
        tok = tokens[i]
        pure = bool(tok) and all(c in "();<>|&" for c in tok)
        if tok in _CONTROL:
            segments.append([])
        elif pure and tok[0] in "<>":
            # Yönlendirme: yalnız /dev/null'a ya da başka bir akışa (2>&1) izin var.
            target = tokens[i + 1] if i + 1 < len(tokens) else ""
            if tok in (">&", "<&") and target in ("1", "2"):
                i += 1
            elif tok in (">", ">>") and target == "/dev/null":
                i += 1
            else:
                raise Denied("writing to files with shell redirection is not allowed here")
        elif pure:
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


def _check_orchestrator_agentnexus(words: list[str], cwd: Path | None, project_root: Path | None) -> None:
    """`agentnexus …` çağrısı: yalnız bu projede, yalnız orkestrasyon alt komutları."""
    args = words[1:]
    if "--" in args:
        # `task verify ID -- <komut>` keyfî komut çalıştırır. Orkestratör yalnız
        # sabitlenmiş test komutunu (`task verify ID`) çalıştırabilir.
        raise Denied("the orchestrator may not pass a command after '--'. Run 'agentnexus task verify <ID>' "
                     "(uses the project's pinned quality_gates.test_command) or have the implementing agent "
                     "run the tests")
    positional: list[str] = []
    i = 0
    while i < len(args):
        arg = args[i]
        name, eq, value = arg.partition("=")
        if name == "--claude-dir":
            raise Denied("--claude-dir is not available to the orchestrator")
        if name == "--project-dir":
            target = value if eq else (args[i + 1] if i + 1 < len(args) else "")
            if not eq:
                i += 1
            base = Path(cwd) if cwd is not None else None
            allowed_root = (project_root or base)
            if base is None or allowed_root is None:
                raise Denied("--project-dir cannot be checked here; omit it")
            resolved = (Path(target) if Path(target).is_absolute() else base / target).resolve()
            if resolved != allowed_root.resolve():
                raise Denied(f"--project-dir must be this project ({allowed_root}); the orchestrator works in "
                             "one project only")
        elif not arg.startswith("-"):
            positional.append(arg)
        i += 1
    if not positional:
        if all(a in ("--version", "-h", "--help") for a in args):
            return
        raise Denied("unrecognised agentnexus invocation")
    top = positional[0]
    if top not in _ORCH_AGENTNEXUS:
        raise Denied(f"'agentnexus {top}' is not an orchestration command; it is reserved for the user or the "
                     "/nexus entry skill")
    allowed_sub = _ORCH_AGENTNEXUS[top]
    sub = positional[1] if len(positional) > 1 else ""
    if allowed_sub is not None and sub not in allowed_sub:
        raise Denied(f"'agentnexus {top} {sub}'.strip() is reserved for the user".replace("'.strip()", "'"))
    if top == "task" and sub in _ORCH_TASK_DENIED:
        raise Denied("'agentnexus task approve' records the USER's approval and can only be run by the user")
    if top == "integrate" and "--apply" in args:
        raise Denied("'agentnexus integrate --apply' updates the USER's branch and is the user's decision; report "
                     "that integrated work is waiting instead")
    if top == "learn":
        _check_learn_args(args, "orchestrator")
    if top == "models" and "--live" in args:
        raise Denied("live model probes spend the user's quota; ask the user to run them")


def check_orchestrator_bash(command: str, cwd: Path | None = None, project_root: Path | None = None) -> None:
    """Orkestratör yalnız (bu projede) `agentnexus` ve salt-okunur komutları çalıştırabilir."""
    for words in _segments(command):
        head = words[0]
        if "=" in head and not head.startswith("="):
            raise Denied("environment assignments are not allowed here")
        if head == "agentnexus":
            _check_orchestrator_agentnexus(words, cwd, project_root)
            continue
        if head == "git":
            sub, args = _git_subcommand(words)
            if sub == "branch" and all(a in ("--show-current", "-a", "--list", "-r", "-v", "-vv") for a in args):
                continue
            if sub not in _GIT_READ_SUBCOMMANDS:
                raise Denied(f"'git {sub}' is not read-only; delegate changes to a specialist agent")
            if any(a.startswith("--output") or a == "-o" for a in args):
                raise Denied("git --output writes a file")
            if any(a in ("--ext-diff", "--textconv") or a.startswith("--exec") for a in args):
                raise Denied("git options that run external programs are not allowed here")
            continue
        if head in _READ_COMMANDS:
            continue
        raise Denied(f"'{head}' is not available to the orchestrator; it may only run 'agentnexus …' and "
                     "read-only commands. Delegate this work to a specialist agent.")


# `learn` alt komutları: kim neyi çalıştırabilir. Karar komutları her zaman kullanıcınındır.
_LEARN_USER_ONLY = frozenset({"approve", "reject", "disable", "rollback", "add"})
_LEARN_AGENT_DENIED = _LEARN_USER_ONLY | {"export"}


def _unquoted(text: str) -> str:
    """Satır devamı, tırnak ve ters bölü çıkarılmış metin: `AGENTNEXUS_MAIN_"SESSION"` ya da
    `agent\\<satır sonu>nexus` gibi bölünmüş yazımlar da görülür."""
    return re.sub(r"[\"'\\]", "", text.replace("\\\n", ""))


# Başka bir komutu çalıştıran sarmalayıcılar: ardındaki `agentnexus` çağrısı da denetlenir.
_WRAPPERS = frozenset({"env", "command", "exec", "nice", "nohup", "time", "timeout", "stdbuf", "builtin", "xargs"})
_SHELLS = frozenset({"sh", "bash", "zsh", "dash", "ksh"})


def _segments_of(command: str) -> list[list[str]]:
    """Komutun kabuk gibi sözcüklere ayrılmış bölümleri; ayrıştırılamazsa boş liste."""
    try:
        lexer = shlex.shlex(command.replace("\\\n", ""), posix=True, punctuation_chars=True)
        lexer.whitespace_split = True
        words = list(lexer)
    except ValueError:
        return []
    out: list[list[str]] = []
    segment: list[str] = []
    for word in words + [";"]:
        if word and set(word) <= set("&|;()<>"):
            if segment:
                out.append(segment)
            segment = []
        else:
            segment.append(word)
    return out


def _agentnexus_calls(command: str, depth: int = 0) -> list[list[str]]:
    """Komuttaki her `agentnexus …` çağrısının argümanları (kabuk tırnakları çözülmüş hâliyle).

    Düz metin kalıpları tırnaklarla (`'learn' "approve"`, `u''ser`) ve sarmalayıcılarla (`env X=1
    agentnexus …`, `bash -c "…"`) atlatılabilir; burada komut kabuğun yapacağı gibi sözcüklere ayrılır,
    sarmalayıcılar soyulur. Ayrıştırılamayan komut için boş liste döner; çağıran ayrıca
    `_hidden_agentnexus` ile "çağrı var ama tanınamadı" durumunu denetler.
    """
    if "agentnexus" not in _unquoted(command) or depth > 3:
        return []
    calls: list[list[str]] = []
    for segment in _segments_of(command):
        words = list(segment)
        while words:
            if re.match(r"^[A-Za-z_][A-Za-z0-9_]*=", words[0]):
                words.pop(0)
            elif Path(words[0]).name in _WRAPPERS:
                words.pop(0)
                while words and (words[0].startswith("-") or re.match(r"^[A-Za-z_][A-Za-z0-9_]*=", words[0])
                                 or re.match(r"^\d+[smhd]?$", words[0])):
                    words.pop(0)
            else:
                break
        if not words:
            continue
        name = Path(words[0]).name.lower()
        if name in ("agentnexus", "agentnexus.exe"):
            calls.append(words[1:])
        elif name in _SHELLS and "-c" in words[1:]:
            index = words.index("-c")
            if index + 1 < len(words):
                calls += _agentnexus_calls(words[index + 1], depth + 1)
        elif "agentnexus" in words[1:4] and name.startswith(("python", "py", "uv", "pipx")):
            calls.append(words[words.index("agentnexus") + 1:])
    return calls


# Komut adı olarak `agentnexus` (bir yolun parçası olan `.agentnexus/…` değil).
_CLI_WORD = re.compile(r"(?<![\w./\\-])agentnexus(?:\.exe)?(?![\w/\\.-])")


def mentions_cli(command: str) -> bool:
    return bool(_CLI_WORD.search(_unquoted(command)))


def _hidden_learn(command: str, calls: list[list[str]]) -> bool:
    """Komutta `agentnexus` ve `learn` geçiyor ama tanınan bir `learn` çağrısı yok mu?

    Öyleyse çağrı denetlenemeyen bir biçimde yazılmıştır (komut ikamesi, boru ile `xargs`,
    ayrıştırılamayan tırnaklar). Yazan ajanlarda bu, kullanıcıya ait bir komutu gizlemenin yoludur.
    Sezgisel bir denetimdir: `python -c` içinde parçalardan kurulan bir komutu göremez.
    """
    flat = _unquoted(command)
    if not _CLI_WORD.search(flat) or not re.search(r"\blearn\b", flat) or any("learn" in a for a in calls):
        return False
    segments = _segments_of(command)
    if not segments or "$(" in command or "`" in command or re.search(r"\bxargs\b", flat):
        return True
    return any(_CLI_WORD.search(" ".join(segment)) and "learn" in segment for segment in segments)


def _check_learn_args(args: list[str], role: str) -> None:
    """`agentnexus learn …`: kullanıcının kararları ve kullanıcı düzeltmesi ajanlarca verilemez."""
    if "learn" not in args:
        return
    rest = args[args.index("learn") + 1:]
    sub = next((a for a in rest if not a.startswith("-")), "")
    if any(ch in sub for ch in "$`") or not sub:
        raise Denied("write the 'agentnexus learn' subcommand literally")
    denied = _LEARN_USER_ONLY if role == "session" else _LEARN_AGENT_DENIED
    if sub in denied or (sub == "doctor" and "--repair" in rest) \
            or (sub == "export" and any(a == "--out" or a.startswith("--out=") for a in rest)):
        raise Denied(f"'agentnexus learn {sub}' is the USER's decision about what this project has learned; it "
                     "must be run by the user in a terminal outside Claude")
    if sub == "note" and role != "session":
        for i, arg in enumerate(rest):
            name, eq, inline = arg.partition("=")
            is_source = len(name) > 3 and "--source".startswith(name)     # kısaltılmış yazım da sayılır
            value = inline if (is_source and eq) else (
                rest[i + 1] if is_source and i + 1 < len(rest) else ("" if is_source else None))
            if value is not None and value != "agent":
                raise Denied("only the main session, which talks to the user, records a USER correction; record "
                             "your own lesson with 'agentnexus learn note --task <ID> --text …'")


def _check_config_args(args: list[str]) -> None:
    """`agentnexus config set|test-command`: ayarlar kullanıcının kararıdır (tırnaklı yazım da yakalanır)."""
    if "config" not in args:
        return
    sub = next((a for a in args[args.index("config") + 1:] if not a.startswith("-")), "")
    if sub in ("set", "test-command") or any(ch in sub for ch in "$`"):
        raise Denied("'agentnexus config' settings belong to the user; agents must not change them — ask the user")


def _check_cd_stays(command: str, cwd: Path | None, project_root: Path | None) -> None:
    """`cd <başka proje> && agentnexus …`: proje geçerli dizinden bulunur; ajan kendi projesinde kalır."""
    if cwd is None or project_root is None:
        return
    root = Path(project_root).resolve()
    from agentnexus.detect import belongs_to_project
    current = Path(cwd)
    if not belongs_to_project(current, root):
        raise Denied("an agent works in one project only; the current directory belongs to another project")
    for segment in _segments_of(command):
        if segment and segment[0] == "cd" and len(segment) > 1:
            target = segment[1]
            if any(ch in target for ch in "$`~"):
                raise Denied("with an agentnexus command, 'cd' must name a literal path inside this project")
            resolved = (Path(target) if Path(target).is_absolute() else current / target).resolve()
            if not belongs_to_project(resolved, root):
                raise Denied(f"an agent works in one project only ({root}); do not run agentnexus from "
                             "another directory")
            current = resolved


def _check_same_project(args: list[str], cwd: Path | None, project_root: Path | None) -> None:
    """Yazan ajan başka bir projenin durumuna `--project-dir` ile erişemez."""
    for i, arg in enumerate(args):
        target = args[i + 1] if arg == "--project-dir" and i + 1 < len(args) else (
            arg.split("=", 1)[1] if arg.startswith("--project-dir=") else None)
        if target is None:
            continue
        if cwd is None or project_root is None:
            return
        if any(ch in target for ch in "$`~"):
            raise Denied("--project-dir must be written literally")
        from agentnexus.state import canonical_root
        resolved = canonical_root(Path(target) if Path(target).is_absolute() else Path(cwd) / target)
        root = canonical_root(project_root)
        if resolved != root:
            raise Denied(f"--project-dir must be this project ({root}); an agent works in one project only")


def check_writer_bash(command: str, in_workspace: bool = False, cwd: Path | None = None,
                      project_root: Path | None = None) -> None:
    """Yazan ajanlar: bilinen yıkıcı / yayımlayan komutlar ve durum dosyası kurcalama reddedilir.

    `in_workspace`: ajan bir görev worktree'sinde çalışıyorsa dal değiştirmek ve
    worktree yönetmek de reddedilir (görev dalı ile çalışma alanı birbirine bağlıdır).
    """
    flat = " ".join(command.split())
    if _PIPE_TO_SHELL.search(flat) and re.search(r"\b(?:curl|wget)\b", flat):
        raise Denied("piping a download into a shell is not allowed")
    if _USER_ONLY_CLI.search(flat):
        raise Denied("this agentnexus command belongs to the user (approval, test-command pinning, "
                     "orchestrator model, installation, applying integrated work, moving state); agents must "
                     "not run it — ask the user")
    if _IDENTITY_ENV.search(_unquoted(flat)):
        raise Denied("AGENTNEXUS_* identity and state variables are set by AgentNexus; agents must not set or "
                     "override them")
    calls = _agentnexus_calls(command)
    for args in calls:
        _check_learn_args(args, "writer")
        _check_config_args(args)
        _check_same_project(args, cwd, project_root)
    if calls or mentions_cli(flat):
        _check_cd_stays(command, cwd, project_root)
        if re.search(r"\benv\s+(?:-\S*[iu]\S*|--ignore-environment|--unset)|\bunset\s", flat):
            raise Denied("do not clear or unset environment variables around an agentnexus command")
    if _hidden_learn(command, calls):
        raise Denied("this 'agentnexus learn' call cannot be checked in this form; write the command plainly "
                     "(no command substitution, pipes into it or generated command lines)")
    pieces = re.split(r"\s*(?:&&|\|\||;|\|)\s*", flat)
    for piece in pieces:
        piece = re.sub(r"^(?:[A-Za-z_][A-Za-z0-9_]*=\S*\s+)+", "", piece.strip())
        for pattern, reason in _DESTRUCTIVE:
            if pattern.search(piece):
                raise Denied(f"blocked: {reason}. If the user explicitly asked for this, they must run it "
                             "themselves.")
        if in_workspace and _BRANCH_SWITCH.search(piece):
            raise Denied("do not switch branches or manage worktrees: each task has its own branch and "
                         "workspace, prepared by AgentNexus")
        first = piece.split(" ", 1)[0] if piece else ""
        # `echo x > dosya` gibi: ilk sözcük zararsız olsa da yönlendirme yazmadır.
        reads_only = (first in _READ_COMMANDS or first == "agentnexus") and ">" not in piece
        if _STATE_PATH.search(piece) and not reads_only:
            raise Denied("AgentNexus state files (.agentnexus/tasks.json, config.json, metrics.jsonl) are "
                         "managed by the 'agentnexus' command; do not modify them directly")
        if _GIT_INTERNALS.search(piece) and not reads_only:
            raise Denied("git hooks and git configuration files must not be modified by AgentNexus agents")
        if _CLAUDE_CONFIG_PATH.search(piece) and not reads_only:
            raise Denied("Claude Code configuration (.claude/settings, agents, skills) must not be modified "
                         "by AgentNexus agents")


_SESSION_USER_ONLY = re.compile(r"\bagentnexus(?:\.exe)?\b.*\b(?:task\s+approve|approval\s+(?:set-passphrase|clear)|"
                                r"state\s+location|learn\s+(?:approve|reject|disable|rollback|add))\b")


def check_session_bash(command: str) -> None:
    """Ana oturum (AgentNexus becerisi çalışırken): yalnız AgentNexus'un kendi bütünlüğünü korur.

    Kullanıcının ana oturumda açıkça istediği işleri (commit, push, kurulum…)
    engellemez; yalnız (1) kullanıcının KENDİ terminalinde vermesi gereken onayları,
    (2) durum dosyalarına doğrudan yazmayı, (3) kimlik değişkeni taklidini reddeder.
    """
    flat = " ".join(command.split())
    if _SESSION_USER_ONLY.search(flat):
        raise Denied("this command records the USER's own decision (approval, passphrase, state location) and "
                     "must be run by the user in their own terminal, outside Claude Code")
    if _IDENTITY_ENV.search(_unquoted(flat)):
        raise Denied("AGENTNEXUS_* identity and state variables are set by AgentNexus; do not set or override them")
    for args in _agentnexus_calls(command):
        _check_learn_args(args, "session")
    for piece in re.split(r"\s*(?:&&|\|\||;|\|)\s*", flat):
        first = piece.strip().split(" ", 1)[0] if piece.strip() else ""
        reads_only = (first in _READ_COMMANDS or first == "agentnexus") and ">" not in piece
        if _STATE_PATH.search(piece) and not reads_only:
            raise Denied("AgentNexus state files are managed by the 'agentnexus' command; do not modify them "
                         "directly")


def check_bash(role: str, command: str, cwd: Path | None = None, project_root: Path | None = None,
               in_workspace: bool = False) -> None:
    calls = _agentnexus_calls(command)
    for args in calls:
        if any(a.partition("=")[0] == "--session" for a in args):
            raise Denied("--session is not an agent identity source; use the session supplied by the hook")
    if calls:
        _check_cd_stays(command, cwd, project_root)
    if role == "session" and calls:
        for args in calls:
            _check_same_project(args, cwd, project_root)
    if role == "orchestrator":
        check_orchestrator_bash(command, cwd, project_root)
    elif role == "session":
        check_session_bash(command)
    else:
        check_writer_bash(command, in_workspace, cwd, project_root)


def _inside(path: Path, root: Path) -> bool:
    try:
        path.relative_to(root)
        return True
    except ValueError:
        return False


def _key(name: str) -> str:
    """Dosya adı karşılaştırma anahtarı.

    macOS (APFS/HFS+) ve Windows dosya sistemleri büyük-küçük harfe ve Unicode
    biçimine duyarsızdır: `.AGENTNEXUS`, `.Claude`, `.agentnexuſ` aynı dizini
    gösterebilir. Korumalar bu yüzden NFKC + casefold anahtarıyla kıyaslar
    (Linux'ta muhafazakâr: gereğinden fazlasını reddeder, azını değil).
    """
    return unicodedata.normalize("NFKC", name).casefold().rstrip(" .")


_K_MEMORY_DIR = _key(MEMORY_DIRNAME)
_K_STATE = frozenset(_key(n) for n in STATE_FILES)
_K_GENERATED = frozenset(_key(n) for n in GENERATED_MEMORY)


def _protected_reason(keys: list[str]) -> str | None:
    """Yolun herhangi bir yerinde korunan bir dizin var mı? (proje kökünden bağımsız)"""
    for i, part in enumerate(keys):
        rest = keys[i + 1:]
        if part == ".git" and rest:
            return "the .git directory (hooks, config, objects) must not be modified by AgentNexus agents"
        if part == ".claude" and rest:
            return "Claude Code configuration under .claude/ must not be modified by AgentNexus agents"
        if part == _K_MEMORY_DIR and rest:
            is_note = (len(rest) == 2 and rest[0] == "memory" and rest[1].endswith(".md")
                       and rest[1] not in _K_GENERATED)
            if not is_note:
                return (f".agentnexus/{'/'.join(rest)} is managed by the 'agentnexus' command; use it instead "
                        "of editing the file (only .agentnexus/memory/*.md notes may be edited)")
    return None


def _session_data_path(raw: Path, target: Path, container: Path, directory: Path) -> bool:
    """Yalnız adlandırılmış veri alt ağacı; link/junction ile yapılandırmaya gidilmez."""
    import stat
    try:
        rel = raw.relative_to(directory)
        parts = directory.relative_to(container).parts + rel.parts
        if not rel.parts or ".." in parts:
            return False
        current = container
        for part in parts:
            current = current / part
            try:
                info = current.lstat()
            except FileNotFoundError:
                continue
            if stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & 0x400:
                return False
        target.relative_to(directory.resolve())
        reason = _protected_reason([_key(p) for p in rel.parts])
        if reason:
            raise Denied(reason)
        return True
    except ValueError:
        return False


def check_session_write(file_path: str, cwd: Path, project_root: Path | None, claude_dir: Path,
                        transcript_path=None, session_id=None) -> None:
    """Ana oturum: kullanıcı becerileri görev sahipliği veya kapsamı devralmaz.

    Nexus verileri, git ve Claude yapılandırması korunur. Claude'un bu oturuma
    ait hafıza alanı ve projenin .claude/memory|checkpoints verileri ayrıdır.
    Normal Claude izinleri devam eder; hook hiçbir aracı otomatik onaylamaz.
    """
    raw = Path(file_path)
    raw = raw if raw.is_absolute() else cwd / raw
    target = raw.resolve()
    from agentnexus.detect import find_project_root
    owner = find_project_root(target)
    if owner is not None and (project_root is None or owner != project_root.resolve()):
        raise Denied("the target belongs to another initialized project")
    if project_root is not None:
        from agentnexus.detect import belongs_to_project
        root = project_root.resolve()
        if _inside(target, root) and not belongs_to_project(target, root):
            raise Denied("the target belongs to another initialized project")
        for name in ("memory", "checkpoints"):
            if _session_data_path(raw, target, root, root / ".claude" / name):
                return
    # Hook girdisindeki mevcut ana transcript dizini, başka projenin hafızasına
    # izin vermeden Claude'un gerçek proje kodlamasını korur; onu tahmin etmeyiz.
    if isinstance(transcript_path, str) and isinstance(session_id, str) \
            and re.fullmatch(r"[A-Za-z0-9_-]{1,128}", session_id):
        transcript = Path(transcript_path)
        try:
            relative = transcript.relative_to(claude_dir)
        except ValueError:
            relative = None
        if relative is not None and len(relative.parts) == 3 and relative.parts[0] == "projects" \
                and transcript.name == session_id + ".jsonl" and ".." not in relative.parts:
            for name in ("memory", "checkpoints"):
                if _session_data_path(raw, target, claude_dir, transcript.parent / name):
                    from agentnexus.detect import find_project_root
                    owner = find_project_root(target)
                    if owner is not None and (project_root is None or owner != project_root.resolve()):
                        raise Denied("the target belongs to another initialized project")
                    return
    if _inside(target, claude_dir.resolve()):
        raise Denied("Claude Code configuration must not be modified by an AgentNexus session hook")
    # Kapsam ajanlara aittir; kullanıcı ana oturumunda kendi proje dosyalarını
    # düzenleyebilir. Ortak korunan adlar ve proje dışı sınırlar değişmez.
    check_write(file_path, cwd, project_root, None)


def check_write(file_path: str, cwd: Path, project_root: Path | None, active_scopes: list[str] | None,
                workspace_root: Path | None = None) -> None:
    """Write/Edit hedefi için dosya düzeyi denetim.

    `workspace_root`: hedef bir görev çalışma alanının (worktree) içindeyse o
    dizin. Korumalar ve kapsam o zaman çalışma alanına GÖRE uygulanır
    (`<proje>/.agentnexus/worktrees/<görev>/` öneki korunan yol sayılmaz, ama
    çalışma alanının içindeki `.git`, `.claude`, `.agentnexus` yine korunur).

    `active_scopes`: aktif yazan görevlerin normalleştirilmiş kapsamlarının
    birleşimi (boş dize = tüm proje); aktif görev yoksa None (kapsam zorlanmaz).

    Durum dosyası, `.claude/` ve `.git/` korumaları proje kökü bilinmese de
    (ör. oturum proje kökünün üstünde bir dizinde açılmışsa) uygulanır.
    """
    raw = Path(file_path)
    target = (raw if raw.is_absolute() else Path(cwd) / raw).resolve()
    if project_root is not None:
        from agentnexus.detect import belongs_to_project
        if _inside(target, project_root.resolve()) and not belongs_to_project(target, project_root):
            raise Denied("the target belongs to another initialized project; a task scope cannot grant access")
    if workspace_root is not None and _inside(target, workspace_root.resolve()):
        project_root = workspace_root
        keys = [_key(p) for p in target.relative_to(workspace_root.resolve()).parts]
        reason = _protected_reason(keys)
        if reason:
            raise Denied(reason)
        if _K_MEMORY_DIR in keys:
            raise Denied("project memory notes live in the main project's .agentnexus/memory, not in a task "
                         "workspace")
    else:
        keys = [_key(p) for p in target.parts]
        reason = _protected_reason(keys)
        if reason:
            raise Denied(reason)
        if _K_MEMORY_DIR in keys:
            # Korunan adları muhafazakâr tanımak izin vermek için yeterli değildir:
            # Linux'ta .AGENTNEXUS başka bir dizin olabilir.
            from agentnexus.fsutil import scope_contains
            if project_root is None:
                return
            try:
                memory_rel = target.relative_to(project_root.resolve()).as_posix()
            except ValueError:
                memory_rel = None
            if memory_rel is not None and scope_contains(memory_rel, f"{MEMORY_DIRNAME}/memory",
                                                        project_root.resolve()):
                return
    if project_root is None:
        return  # AgentNexus projesi değil: kapsam zorlanacak bir şey yok
    root = project_root.resolve()
    if not _inside(target, root):
        import tempfile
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
    folded = "/".join(_key(p) for p in target.relative_to(root).parts)
    scope_keys = ["/".join(_key(p) for p in s.split("/")) if s else "" for s in active_scopes]
    if folded == "claude.md" and "claude.md" not in scope_keys:
        raise Denied("CLAUDE.md holds the user's instructions; it may only be edited by a task that lists "
                     "CLAUDE.md explicitly in --files")
    from agentnexus.fsutil import scope_contains
    for s in active_scopes:
        if scope_contains(rel, s, root):
            return
    shown = ", ".join(s or "(whole project)" for s in active_scopes)
    raise Denied(f"{rel} is outside the declared file scope of the running task(s) [{shown}]. Stop and report "
                 "which file you need; the orchestrator can widen the scope with "
                 "'agentnexus task scope <ID> --add <path>'.")

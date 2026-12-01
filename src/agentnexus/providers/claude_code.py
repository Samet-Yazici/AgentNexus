"""Claude Code bağdaştırıcısı: ajanlar ve skill'ler."""

from __future__ import annotations

import os
import shutil
import subprocess
from dataclasses import dataclass
from importlib import resources
from pathlib import Path
from typing import Mapping

from agentnexus import __version__
from agentnexus.profiles import ORCHESTRATOR, ROLES, is_valid_model, model_family
from agentnexus.providers.base import Asset, DetectResult, ProviderAdapter

NAMESPACE = "nexus-"
ENTRY_SKILL = "nexus"


@dataclass(frozen=True)
class AgentSpec:
    role: str
    description: str
    tools: tuple[str, ...]
    # Ajan ön bilgisine eklenecek koruyucu PreToolUse hook'ları:
    # "bash:<rol>" → `agentnexus hook guard-bash <rol>`, "write" → `agentnexus hook guard-write`,
    # "read" → `agentnexus hook guard-read` (okumaları görev çalışma alanına yönlendirir).
    guards: tuple[str, ...] = ()
    # Düşünme eforu (Claude Code `effort`). None: oturumunkini devralır. Orkestratörde
    # sabitlenir: kullanıcının oturumu yüksek eforda olsa bile en pahalı modelin her
    # turu o eforla çalışmasın.
    effort: str | None = None


_READ = ("Read", "Grep", "Glob")

_EXTENSION_RULES = (
    "\n\n## Optional user skills\n\n"
    "Use a configured inline Skill when it fits this task; prefer the exact extension ID in your packet. "
    "Discover metadata with `agentnexus extensions list --query <topic> --limit 5 --json` if Bash is available; "
    "otherwise ask the orchestrator. The Skill guard rechecks availability and task identity. "
    "Return user-only, hooked, forked or unavailable skills and MCP-only tools to the main session. "
    "Keep the same workspace, file scope, tests and reviews; never install, enable, change providers, "
    "start a second orchestrator or bypass a denied call. Ask before paid or external side effects.\n"
)

AGENTS: tuple[AgentSpec, ...] = (
    AgentSpec(
        ORCHESTRATOR,
        "AgentNexus supreme orchestrator. Use for any non-trivial development request in a project: "
        "understands the objective, plans a dependency-checked task graph, selects and delegates to the "
        "nexus-* specialists, resolves their conflicts, validates results and gives final approval. "
        "Does not write code itself.",
        # Write/Edit bilinçli olarak yok: orkestratör iş yapmaz, devreder. Bash'i izin
        # listesiyle sınırlanır (agentnexus + salt-okunur komutlar). Read/Grep/Glob da
        # yok: her araç tanımı her turda bağlamda taşınır ve orkestratör kaynak kodu
        # kendisi okumamalıdır (araştırmacıya sorar; gerekirse `cat` yeter).
        ("Agent", "Bash"),
        ("bash:orchestrator",),
        "medium",
    ),
    AgentSpec(
        "architect",
        "AgentNexus software architect. Use for system design, module boundaries, "
        "technology trade-offs and turning goals into an ordered implementation plan. "
        "Records architecture and decisions in .agentnexus/memory.",
        _READ + ("Write", "Edit", "Skill"),
        ("write", "read", "skill"),
    ),
    AgentSpec(
        "developer",
        "AgentNexus implementation engineer. Use to implement a planned task with small, "
        "tested changes that follow the project's existing conventions.",
        _READ + ("Write", "Edit", "Bash", "Skill"),
        ("bash:writer", "write", "read", "skill"),
    ),
    AgentSpec(
        "debugger",
        "AgentNexus debugger. Use when a test fails, an error appears or behaviour diverges "
        "from expectations; reproduces, isolates the root cause, then applies a minimal fix.",
        _READ + ("Write", "Edit", "Bash", "Skill"),
        ("bash:writer", "write", "read", "skill"),
    ),
    AgentSpec(
        "reviewer",
        "AgentNexus code reviewer. Use after changes to check correctness, edge cases, "
        "readability and test coverage. Read-only by tool restriction: it has no Bash, Write or Edit "
        "tools and reports findings only.",
        # Canlı doğrulandı: `tools` içindeki Bash(desen) kısıt değildir; salt-okunurluk
        # ancak aracın hiç verilmemesiyle zorlanır.
        _READ,
    ),
    AgentSpec(
        "security",
        "AgentNexus security auditor. Use to review code and configuration for injection, "
        "secrets exposure, unsafe defaults, dependency and permission risks. Read-only by tool "
        "restriction: it has no Bash, Write or Edit tools.",
        _READ,
    ),
    AgentSpec(
        "researcher",
        "AgentNexus researcher. Use to investigate libraries, APIs, standards or unfamiliar "
        "code and return a concise, cited summary. Does not modify the project.",
        _READ + ("WebSearch", "WebFetch"),
        (),
        "low",
    ),
    AgentSpec(
        "database",
        "AgentNexus database specialist. Use for schema design, migrations, query performance "
        "and data integrity questions.",
        _READ + ("Write", "Edit", "Bash", "Skill"),
        ("bash:writer", "write", "read", "skill"),
    ),
    AgentSpec(
        "documentation",
        "AgentNexus technical writer. Use to write or update READMEs, guides, docstrings and "
        "changelogs so they match the actual code.",
        _READ + ("Write", "Edit", "Skill"),
        ("write", "read", "skill"),
        "low",
    ),
)

SKILLS: dict[str, str] = {
    "nexus": "AgentNexus entry point — use this FIRST, before creating or editing any file, whenever the "
    "user describes software to build or a new project to start (also in an empty directory), or asks to "
    "add, change, fix, test, refactor, continue or resume work in the current directory; and always when "
    "the directory contains .agentnexus/ (an AgentNexus-managed project: its tasks, quality gates and "
    "memory must be updated through this skill). Do not implement the request yourself. Detects the "
    "project type, initialises project memory with permission and hands the request to the "
    "nexus-orchestrator agent.",
    "nexus-init": "Initialize AgentNexus project memory (.agentnexus/) in the current repository. "
    "Use when starting AgentNexus in a project for the first time.",
    "nexus-scan": "Scan the current repository and record its architecture, stack and conventions "
    "in .agentnexus/memory/architecture.md.",
    "nexus-plan": "Turn a goal into a dependency-checked task graph (agentnexus task add) "
    "using the nexus-architect agent.",
    "nexus-dev": "Implement the next (or a named) task from the AgentNexus task graph with the "
    "nexus-developer agent, verify it through the quality gates and record progress.",
    "nexus-fix": "Diagnose and fix a bug or failing test with the nexus-debugger agent, "
    "root cause first.",
    "nexus-test": "Run the project's test suite and record results in "
    ".agentnexus/memory/test-results.md.",
    "nexus-audit": "Run a security and code-quality audit with the nexus-security and "
    "nexus-reviewer agents and record findings.",
    "nexus-brain": "Hand a development request in an already initialised AgentNexus project straight "
    "to the nexus-orchestrator agent (use /nexus for new or uninitialised directories).",
    "nexus-continue": "Resume work from AgentNexus project memory: detect interrupted tasks, verify "
    "existing work before repeating it, preserve completed tasks, then continue with the next step.",
    "nexus-status": "Summarize the project's AgentNexus memory: tasks, progress, decisions and "
    "latest test results.",
}

# Skill'e özgü ek ön bilgi (statik metin). `hooks`: Claude Code skill ön bilgisindeki
# kapsamlı hook'lar — settings.json'a dokunmaz; skill çağrıldığında oturum için
# kaydedilir. PostToolUse(Agent) kullanılır: 2.1.332'de skill'e özel SubagentStop
# kaydediliyor ama tetiklenmiyor (canlı doğrulandı). Komut yalnız bitmiş nexus-*
# alt ajanlarının metriklerini içe alır ve her zaman 0 ile çıkar.
# Resmî hook belgelerinde adı geçen StopFailure eşleştirici değerleri.
STOP_FAILURE_CATEGORIES = ("rate_limit", "model_not_found", "server_error", "billing_error",
                           "authentication_failed")

# Ana oturum becerileri için dar koruyucu: durum dosyalarına doğrudan yazmayı, kullanıcı
# onayı komutlarını ve kimlik değişkeni taklidini engeller. Ana oturumun kendi
# becerilerine ajan görev kapsamı uygulanmaz; alt ajanlar sıkı denetimde kalır.
# 2.1.332'de canlı doğrulandı: beceri ön bilgisindeki PreToolUse hook'u ana oturumda
# çalışır ve çağrıyı engelleyebilir (proje kapsamı beceride ve `-p` kipinde de).
_SESSION_GUARDS = (
    "  PreToolUse:\n"
    '    - matcher: "Bash"\n'
    "      hooks:\n"
    "        - type: command\n"
    '          command: "agentnexus hook guard-bash session"\n'
    "          timeout: 15\n"
    '    - matcher: "Write|Edit|MultiEdit|NotebookEdit"\n'
    "      hooks:\n"
    "        - type: command\n"
    '          command: "agentnexus hook guard-write session"\n'
    "          timeout: 15\n"
)

SKILL_EXTRA_FRONTMATTER: dict[str, str] = {
    "nexus": (
        'argument-hint: "[what you want to build, change, fix or continue]"\n'
        "hooks:\n"
        + _SESSION_GUARDS +
        "  PostToolUse:\n"
        '    - matcher: "Agent"\n'
        "      hooks:\n"
        "        - type: command\n"
        '          command: "agentnexus hook post-agent"\n'
        "          timeout: 30\n"
        "  Stop:\n"
        "    - hooks:\n"
        "        - type: command\n"
        '          command: "agentnexus hook post-agent"\n'
        "          timeout: 30\n"
        # StopFailure: tur bir API hatasıyla bittiğinde kategoriyi kaydeder. Olay ve
        # eşleştirici adları resmî belgelerden; gerçek bir kota hatası üretilemediği
        # için canlı doğrulanamadı (yanlışsa hook yalnızca hiç tetiklenmez).
        "  StopFailure:\n"
        + "".join(
            f'    - matcher: "{category}"\n'
            "      hooks:\n"
            "        - type: command\n"
            f'          command: "agentnexus hook stop-failure {category}"\n'
            "          timeout: 15\n"
            for category in STOP_FAILURE_CATEGORIES
        )
    ),
    "nexus-brain": 'argument-hint: "[request]"\nhooks:\n' + _SESSION_GUARDS,
}
for _name in ("nexus-continue", "nexus-dev", "nexus-fix", "nexus-plan", "nexus-test", "nexus-audit",
              "nexus-init", "nexus-scan"):
    SKILL_EXTRA_FRONTMATTER[_name] = "hooks:\n" + _SESSION_GUARDS


_ORCHESTRATOR_MODES = {
    "supreme": (
        "## Mode: supreme\n\n"
        "You run on the Fable tier. You hold final authority over strategy, critical architecture "
        "decisions and final approval.\n\n"
    ),
    "fallback": (
        "## Mode: fallback (Opus)\n\n"
        "Fable is not configured for this orchestrator (it was unavailable or the profile chose Opus). "
        "You hold full orchestration authority. Note in every critical approval summary that it was "
        "given in fallback mode, so it can be re-examined when Fable is restored "
        "(`agentnexus orchestrator use fable`).\n\n"
    ),
    "restricted": (
        "## Mode: RESTRICTED fallback\n\n"
        "Neither Fable nor Opus is configured for this orchestrator. Continue routine coordination "
        "(planning normal-priority tasks, delegating, validating, self-healing) but do **not** approve "
        "critical tasks or make critical architectural decisions: the CLI rejects an orchestrator "
        "approval from a restricted model. Leave such tasks in `reviewing`, record why in "
        "`decisions.md`, and tell the user they await approval by Fable/Opus or by the user "
        "in their own terminal (`agentnexus task approve <ID>`); never record an approval for the user.\n\n"
    ),
}


_WRITE_MATCHER = "Write|Edit|MultiEdit|NotebookEdit"
_READ_MATCHER = "Read|Grep|Glob"


def guard_hooks(spec: AgentSpec) -> list[dict]:
    """Ajanın PreToolUse koruyucu hook'ları (Claude Code hook yapısında)."""
    out = []
    for guard in spec.guards:
        if guard.startswith("bash:"):
            out.append({"matcher": "Bash", "hooks": [{
                "type": "command", "command": f"agentnexus hook guard-bash {guard[5:]}", "timeout": 15}]})
        elif guard == "write":
            out.append({"matcher": _WRITE_MATCHER, "hooks": [{
                "type": "command", "command": "agentnexus hook guard-write", "timeout": 15}]})
        elif guard == "read":
            out.append({"matcher": _READ_MATCHER, "hooks": [{
                "type": "command", "command": "agentnexus hook guard-read", "timeout": 15}]})
        elif guard == "skill":
            out.append({"matcher": "Skill", "hooks": [{
                "type": "command", "command": "agentnexus hook guard-skill", "timeout": 15}]})
    return out


def _hooks_yaml(spec: AgentSpec) -> str:
    entries = guard_hooks(spec)
    if not entries:
        return ""
    lines = ["hooks:", "  PreToolUse:"]
    for entry in entries:
        lines.append(f"    - matcher: {_yaml_str(entry['matcher'])}")
        lines.append("      hooks:")
        for hook in entry["hooks"]:
            lines.append("        - type: command")
            lines.append(f"          command: {_yaml_str(hook['command'])}")
            lines.append(f"          timeout: {hook['timeout']}")
    return "\n".join(lines) + "\n"


def orchestrator_mode(model: str) -> str:
    family = model_family(model)
    if family == "fable":
        return "supreme"
    if family == "opus":
        return "fallback"
    return "restricted"


_HEADER = (
    "<!-- Managed by AgentNexus v{version}. "
    "If you edit this file, AgentNexus will preserve your edits and stop updating it. -->\n\n"
)


def _template(*parts: str) -> str:
    ref = resources.files("agentnexus").joinpath("templates", "claude_code", *parts)
    return ref.read_text(encoding="utf-8")


def _yaml_str(value: str) -> str:
    # Ön bilgi değerlerini her zaman tırnaklı yaz; sabit metinler olduğu için
    # yalnız ters bölü ve çift tırnağı kaçırmak yeterli.
    return '"' + value.replace("\\", "\\\\").replace('"', '\\"') + '"'


class ClaudeCodeAdapter(ProviderAdapter):
    name = "claude-code"
    display_name = "Claude Code"

    def resolve_target_dir(
        self, scope: str, project_dir: Path | None, override: Path | None
    ) -> Path:
        if override is not None:
            return Path(override).expanduser()
        if scope == "project":
            return Path(project_dir or Path.cwd()) / ".claude"
        if scope == "user":
            env = os.environ.get("CLAUDE_CONFIG_DIR")
            return Path(env).expanduser() if env else Path.home() / ".claude"
        raise ValueError(f"unknown scope {scope!r}; expected 'user' or 'project'")

    def owns_path(self, relpath: str) -> bool:
        parts = relpath.split("/")
        if len(parts) == 2 and parts[0] == "agents":
            return parts[1].startswith(NAMESPACE) and parts[1].endswith(".md")
        if len(parts) == 3 and parts[0] == "skills":
            # `nexus` evrensel giriş noktası + `nexus-*` skill'leri.
            return (parts[1] == ENTRY_SKILL or parts[1].startswith(NAMESPACE)) and parts[2] == "SKILL.md"
        return False

    def render_assets(self, models: Mapping[str, str]) -> list[Asset]:
        missing = [s.role for s in AGENTS if s.role not in models]
        if missing:
            raise ValueError(f"no model configured for roles: {', '.join(missing)}")
        header = _HEADER.format(version=__version__)
        assets: list[Asset] = []
        for spec in AGENTS:
            model = models[spec.role]
            if not is_valid_model(model):
                raise ValueError(f"invalid model {model!r} for role {spec.role!r}")
            name = f"{NAMESPACE}{spec.role}"
            front = (
                "---\n"
                f"name: {name}\n"
                f"description: {_yaml_str(spec.description)}\n"
                f"tools: {', '.join(spec.tools)}\n"
                f"model: {model}\n"
                + (f"effort: {spec.effort}\n" if spec.effort else "")
                + _hooks_yaml(spec)
                + "---\n\n"
            )
            body = _template("agents", f"{spec.role}.md")
            if "Skill" in spec.tools:
                body += _EXTENSION_RULES
            if spec.role == ORCHESTRATOR:
                title, _, rest = body.partition("\n\n")
                body = title + "\n\n" + _ORCHESTRATOR_MODES[orchestrator_mode(model)] + rest
            assets.append(Asset(f"agents/{name}.md", front + header + body, "agent"))
        for name, description in SKILLS.items():
            front = (
                "---\n"
                f"name: {name}\n"
                f"description: {_yaml_str(description)}\n"
                + SKILL_EXTRA_FRONTMATTER.get(name, "")
                + "---\n\n"
            )
            body = _template("skills", f"{name}.md")
            assets.append(Asset(f"skills/{name}/SKILL.md", front + header + body, "skill"))
        return assets

    def agents_json(self, models: Mapping[str, str]) -> dict:
        """`claude --agents '<json>'` için aynı ajan tanımları (araçlar, model, hook'lar dahil).

        CLI'den verilen ajanlar güvenilir sayıldığından koruyucu hook'lar `-p`
        modunda da çalışır; proje düzeyi ajan dosyalarında çalışmazlar.
        """
        out: dict = {}
        bodies = {a.relpath: a.content for a in self.render_assets(models) if a.kind == "agent"}
        for spec in AGENTS:
            name = f"{NAMESPACE}{spec.role}"
            content = bodies[f"agents/{name}.md"]
            body = content.split("\n---\n", 1)[1].lstrip("\n")
            entry: dict = {"description": spec.description, "prompt": body, "tools": list(spec.tools),
                           "model": models[spec.role]}
            if spec.effort:
                entry["effort"] = spec.effort
            hooks = guard_hooks(spec)
            if hooks:
                entry["hooks"] = {"PreToolUse": hooks}
            out[name] = entry
        return out

    def detect(self) -> DetectResult:
        exe = shutil.which("claude")
        if exe is None:
            return DetectResult(False, "'claude' executable not found on PATH")
        try:
            proc = subprocess.run(
                [exe, "--version"],
                capture_output=True,
                text=True,
                timeout=15,
                check=False,
            )
        except (OSError, subprocess.SubprocessError) as exc:
            return DetectResult(False, f"could not run 'claude --version': {exc}")
        out = (proc.stdout or proc.stderr).strip().splitlines()
        first = out[0][:200] if out else ""
        if proc.returncode != 0:
            return DetectResult(False, f"'claude --version' exited with {proc.returncode}")
        return DetectResult(True, f"{exe} ({first})")

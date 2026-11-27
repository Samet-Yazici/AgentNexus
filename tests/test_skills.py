"""Skill metinleri ile deterministik CLI arasındaki tutarlılık.

Skill'ler prompt'tur; ancak andıkları her `agentnexus` alt komutu ve bayrağı
gerçekten var olmalı. Aksi hâlde model var olmayan bir komutu çalıştırmaya
çalışır ve deterministik kural hiç devreye girmez.
"""

import re

import pytest

from agentnexus.cli import build_parser
from agentnexus.profiles import resolve_models
from agentnexus.providers.claude_code import ClaudeCodeAdapter

from conftest import parse_frontmatter

_ASSETS = ClaudeCodeAdapter().render_assets(resolve_models("balanced"))
SKILLS = {a.relpath.split("/")[1]: a.content for a in _ASSETS if a.kind == "skill"}
AGENT_TEXT = {a.relpath.split("/")[1].removesuffix(".md"): a.content for a in _ASSETS if a.kind == "agent"}
# CLI'ye atıf yapan her metin: skill'ler + orkestratör ajanı.
CLI_TEXTS = dict(SKILLS) | {"agent:nexus-orchestrator": AGENT_TEXT["nexus-orchestrator"]}
_CMD = re.compile(r"agentnexus (task|metrics|orchestrator|models|hook|config|memory) ([a-z-]+)((?:[^`\n])*)")


def _subparsers(parser):
    for action in parser._actions:
        if action.__class__.__name__ == "_SubParsersAction":
            return action.choices
    return {}


def _options(parser):
    return {opt for action in parser._actions for opt in action.option_strings}


def test_every_referenced_cli_command_and_flag_exists():
    top = _subparsers(build_parser())
    checked = 0
    for name, text in CLI_TEXTS.items():
        for group, sub, rest in _CMD.findall(text):
            group_cmds = _subparsers(top[group])
            assert sub in group_cmds, f"{name}: 'agentnexus {group} {sub}' does not exist"
            flags_part = rest.split(" -- ")[0]
            for flag in re.findall(r"(?<![\w-])(--[a-z][a-z-]*)", flags_part):
                assert flag in _options(group_cmds[sub]), f"{name}: {group} {sub} has no {flag}"
            checked += 1
    assert checked > 30


_TOP = re.compile(r"agentnexus (brief|integrate|init|detect|status|doctor)((?:[^`\n])*)")
_GROUPS2 = re.compile(r"agentnexus (state|workspace) ([a-z-]+)((?:[^`\n])*)")


def test_every_referenced_top_level_command_and_flag_exists():
    """`brief`, `integrate`, `init`, `state …`, `workspace …`: istemlerde geçen her bayrak gerçek olmalı."""
    top = _subparsers(build_parser())
    checked = 0
    for name, text in CLI_TEXTS.items():
        for command, rest in _TOP.findall(text):
            for flag in re.findall(r"(?<![\w-])(--[a-z][a-z-]*)", rest.split(" -- ")[0]):
                assert flag in _options(top[command]), f"{name}: agentnexus {command} has no {flag}"
            checked += 1
        for group, sub, rest in _GROUPS2.findall(text):
            group_cmds = _subparsers(top[group])
            assert sub in group_cmds, f"{name}: 'agentnexus {group} {sub}' does not exist"
            for flag in re.findall(r"(?<![\w-])(--[a-z][a-z-]*)", rest):
                assert flag in _options(group_cmds[sub]), f"{name}: {group} {sub} has no {flag}"
            checked += 1
    assert checked > 15


def test_orchestrator_documents_enforcement_boundary_and_exit_codes():
    brain = AGENT_TEXT["nexus-orchestrator"]
    assert "Never fabricate evidence" in brain and "never use `task move` to skip a gate" in brain
    for code in ("`0` — done", "`5` — tests failed", "`4` — correction limit reached", "`3` — a gate failed",
                 "`7` — merge conflict", "exit 6"):
        assert code in brain
    assert "$ARGUMENTS" in SKILLS["nexus"] and "$ARGUMENTS" in SKILLS["nexus-brain"]


def test_skills_do_not_preapprove_tools():
    # `task verify -- <cmd>` runs arbitrary commands: pre-approving `agentnexus`
    # would let any command bypass Claude Code's permission prompt.
    for name, text in SKILLS.items():
        assert "allowed-tools" not in parse_frontmatter(text), name


@pytest.mark.parametrize("name", ["agent:nexus-orchestrator", "nexus-continue", "nexus-dev", "nexus-fix"])
def test_workflow_skills_forbid_fabricated_evidence_paths(name):
    text = CLI_TEXTS[name]
    # Başlatma ve bitirme yalnız CLI üzerinden: kapıları atlayan başka bir yol önerilmez.
    assert "agentnexus task begin" in text and "agentnexus task finish" in text
    assert "task move" not in text or "never use `task move`" in text


def test_continue_verifies_before_repeating_and_never_cleans_up():
    text = SKILLS["nexus-continue"]
    assert "Recover, do not repeat" in text and "Verify finished-looking work first" in text
    assert "Never run `git checkout`, `git reset`" in text
    assert "Completed tasks are final" in text

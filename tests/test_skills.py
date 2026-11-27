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


def test_orchestrator_documents_enforcement_boundary_and_exit_codes():
    brain = AGENT_TEXT["nexus-orchestrator"]
    assert "Enforced by the `agentnexus` CLI" in brain and "Your judgement" in brain
    for code in ("`6` file-scope conflict", "`3` quality gate failed", "`4` correction limit", "`5` tests failed"):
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
    assert "agentnexus task verify" in text or name == "nexus-continue"
    assert "agentnexus task start" in text


def test_continue_verifies_before_repeating_and_never_cleans_up():
    text = SKILLS["nexus-continue"]
    assert "Verify before repeating" in text
    assert "Never run `git checkout`, `git reset`" in text
    assert "Completed tasks are final" in text

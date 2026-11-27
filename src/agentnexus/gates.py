"""Kalite kapıları: bir görevin `completed` olabilmesi için ölçülebilir ölçütler.

Saf fonksiyonlardır; dosya okumaz, komut koşturmaz. Girdi olarak görev nesnesini
(`agentnexus.tasks.Task`) ve doğrulanmış ayarları alır. Böylece aynı kural hem
`task complete` komutunda hem de `task gates` raporunda birebir uygulanır.
"""

from __future__ import annotations

import shlex
from dataclasses import dataclass

from agentnexus.profiles import (
    APPROVER_ROLES,
    REVIEWER_ROLES,
    TEST_REQUIRED_ROLES,
    is_restricted_orchestrator,
)

PASS, FAIL, SKIP = "pass", "fail", "skip"


@dataclass
class GateResult:
    gate: str
    status: str  # pass | fail | skip
    detail: str

    def to_dict(self) -> dict:
        return {"gate": self.gate, "status": self.status, "detail": self.detail}


def tests_required(task, settings: dict) -> bool:
    if task.requires_tests is not None:
        return bool(task.requires_tests)
    if not settings["quality_gates"]["require_tests"]:
        return False
    # Atanmamış görev kod değiştirebilir; güvenli taraf: test iste.
    return task.agent is None or task.agent in TEST_REQUIRED_ROLES


def review_required(task, settings: dict) -> bool:
    if task.significant is not None:
        return bool(task.significant)
    return task.priority in settings["quality_gates"]["review_priorities"]


def _latest(items: list[dict], kind: str, roles: frozenset[str] | None = None) -> dict | None:
    matching = [e for e in items if e.get("kind") == kind and (roles is None or e.get("reviewer") in roles)]
    return matching[-1] if matching else None


_USER_ALTERNATIVE = "alternative: approve it yourself in a terminal with 'agentnexus task approve {id}'"


def _user_confirmation(evidence: dict, gate: str) -> GateResult:
    if evidence.get("verification_source") != "interactive-tty":
        return GateResult(gate, FAIL, "user verdict was not confirmed interactively (use 'agentnexus task approve')")
    return GateResult(gate, PASS, f"{evidence['id']}: approved by the user (interactive terminal, "
                                  f"{evidence.get('verified_at')})")


def _orchestrator_approval(task, evidence: dict, settings: dict) -> GateResult:
    configured = evidence.get("configured_model") or evidence.get("orchestrator_model")
    alternative = _USER_ALTERNATIVE.format(id=task.id)
    if not settings["quality_gates"]["require_verified_approval"]:
        # Açıkça gevşetilmiş ayar: yapılandırılmış modele güvenilir ve bu, sonuçta yazılır.
        if is_restricted_orchestrator(configured or ""):
            return GateResult("approval", FAIL, f"approval came from a restricted fallback orchestrator "
                                                f"({configured or 'model unknown'}); needs Fable/Opus; {alternative}")
        return GateResult("approval", PASS, f"{evidence['id']}: approved by orchestrator — configured model "
                                            f"{configured}, runtime model NOT verified "
                                            "(require_verified_approval is off)")
    runtime = evidence.get("verified_runtime_model")
    if not runtime:
        return GateResult(
            "approval", FAIL,
            f"orchestrator approval {evidence['id']} is unverified: the runtime model could not be confirmed from "
            f"the Claude Code session transcript (configured: {configured or 'unknown'}). Run 'agentnexus task "
            f"verify-approval {task.id}' from the same machine, or {alternative}")
    issuer = evidence.get("issuer_agent_type")
    if issuer not in ("nexus-orchestrator", "main-session"):
        return GateResult("approval", FAIL, f"the approval command was issued by '{issuer}', not by the "
                                            f"orchestrator; {alternative}")
    if is_restricted_orchestrator(runtime):
        return GateResult("approval", FAIL, f"approval was given by a restricted fallback model ({runtime}, "
                                            f"verified); needs Fable/Opus; {alternative}")
    return GateResult("approval", PASS,
                      f"{evidence['id']}: approved by {issuer} — runtime model {runtime} (verified from "
                      f"{evidence.get('verification_source')} at {evidence.get('verified_at')}), configured "
                      f"{configured}")


def approval_required(task, settings: dict) -> bool:
    return task.priority in settings["quality_gates"]["approval_priorities"]


def evaluate(task, settings: dict) -> list[GateResult]:
    results: list[GateResult] = []

    # 1. Testler: en son test kanıtı AgentNexus'un koştuğu ve geçen bir çalıştırma
    #    olmalı; son düzeltme denemesinden SONRA kaydedilmiş olmalı.
    if tests_required(task, settings):
        latest = _latest(task.evidence, "test")
        last_attempt = task.attempts[-1]["at"] if task.attempts else ""
        required_cmd = settings["quality_gates"].get("test_command")
        if latest is None:
            results.append(GateResult("tests", FAIL, "no test run recorded (use 'agentnexus task verify')"))
        elif latest.get("source") != "executed":
            results.append(GateResult("tests", FAIL, "latest test evidence was reported, not executed by AgentNexus"))
        elif latest.get("exit_code") != 0:
            results.append(
                GateResult("tests", FAIL, f"latest test run failed (exit {latest.get('exit_code')}, {latest['id']})")
            )
        elif last_attempt and latest.get("started_at", latest["at"]) <= last_attempt:
            results.append(GateResult("tests", FAIL, "code was corrected after the last passing test run started"))
        elif required_cmd and list(latest.get("command", [])) != list(required_cmd):
            results.append(GateResult(
                "tests", FAIL,
                f"latest run `{shlex.join(latest.get('command', []))}` is not the configured test command "
                f"`{shlex.join(required_cmd)}`"))
        else:
            note = "" if required_cmd else " (no quality_gates.test_command configured; command not checked)"
            results.append(GateResult("tests", PASS,
                                      f"{latest['id']}: `{shlex.join(latest['command'])}` exit 0{note}"))
    else:
        results.append(GateResult("tests", SKIP, "not required for this task"))

    # 2. Bağımsız inceleme: önemli görevlerde uygulayıcıdan farklı bir ajanın
    #    en son kararı "approve" olmalı.
    if review_required(task, settings):
        latest = _latest(task.evidence, "review", REVIEWER_ROLES)
        last_attempt = task.attempts[-1]["at"] if task.attempts else ""
        if latest is None:
            results.append(GateResult("review", FAIL,
                                      "significant change: independent review by "
                                      f"{', '.join(sorted(REVIEWER_ROLES))} required"))
        elif latest.get("reviewer") == task.agent:
            results.append(GateResult("review", FAIL, "review was not independent (reviewer is the implementer)"))
        elif latest.get("reviewer") == "user" and latest.get("verification_source") != "interactive-tty":
            results.append(GateResult("review", FAIL, "user review was not confirmed interactively "
                                                      "(use 'agentnexus task approve')"))
        elif last_attempt and latest["at"] <= last_attempt:
            results.append(GateResult("review", FAIL, "code was corrected after the last review"))
        elif latest.get("verdict") != "approve":
            results.append(GateResult("review", FAIL, f"latest review verdict: {latest.get('verdict')}"))
        else:
            results.append(GateResult("review", PASS, f"{latest['id']}: approved by {latest.get('reviewer')}"))
    else:
        results.append(GateResult("review", SKIP, "not a significant change"))

    # 3. Son onay: kritik görevlerde orkestratörün ya da kullanıcının en son kararı
    #    "approve" olmalı. Orkestratör onayı, GERÇEK çalışma modeli Claude Code
    #    transcript'inden doğrulanmış ve Fable/Opus ailesindense sayılır;
    #    kullanıcı onayı yalnız etkileşimli terminalde verilmişse sayılır.
    if approval_required(task, settings):
        latest = _latest(task.evidence, "review", APPROVER_ROLES)
        last_attempt = task.attempts[-1]["at"] if task.attempts else ""
        if latest is None:
            results.append(GateResult("approval", FAIL, "critical task: final approval by the orchestrator or the "
                                                         "user required"))
        elif latest.get("verdict") != "approve":
            results.append(GateResult("approval", FAIL, f"latest final-approval verdict: {latest.get('verdict')}"))
        elif last_attempt and latest["at"] <= last_attempt:
            results.append(GateResult("approval", FAIL, "code was corrected after the final approval"))
        elif latest.get("reviewer") == "user":
            results.append(_user_confirmation(latest, "approval"))
        else:
            results.append(_orchestrator_approval(task, latest, settings))
    else:
        results.append(GateResult("approval", SKIP, "not a critical task"))

    # 4. Engelleyici bulgular: açık kritik (ya da yapılandırılmış) bulgu kalmamalı.
    blocking = set(settings["quality_gates"]["blocking_severities"])
    open_blocking = [f for f in task.findings if f.get("status") == "open" and f.get("severity") in blocking]
    if open_blocking:
        ids = ", ".join(f"{f['id']} ({f['severity']})" for f in open_blocking)
        results.append(GateResult("findings", FAIL, f"unresolved blocking findings: {ids}"))
    else:
        results.append(GateResult("findings", PASS, "no unresolved blocking findings"))
    return results


def passed(results: list[GateResult]) -> bool:
    return all(r.status != FAIL for r in results)

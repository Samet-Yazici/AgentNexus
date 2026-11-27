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

PASS, FAIL, SKIP, WARN = "pass", "fail", "skip", "warn"
USER_SOURCES = ("interactive-tty", "passphrase")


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


def _current(task, kind: str, roles: frozenset[str] | None = None) -> list[dict]:
    """Görevin GÜNCEL turuna ait kanıtlar (önceki turlarınki sayılmaz)."""
    return [e for e in task.evidence
            if e.get("kind") == kind and e.get("epoch", 0) == task.epoch
            and (roles is None or e.get("reviewer") in roles)]


def _stale_note(task, kind: str, roles: frozenset[str] | None = None) -> str:
    older = [e for e in task.evidence if e.get("kind") == kind and e.get("epoch", 0) != task.epoch
             and (roles is None or e.get("reviewer") in roles)]
    if not older:
        return ""
    return (f" ({len(older)} earlier record(s) no longer count: they predate the last restart, correction "
            "or change request)")


def _fingerprint_problem(evidence: dict, fingerprint: str | None, what: str) -> str | None:
    """Kanıt alındığındaki dosya içeriği ile şimdiki içerik aynı mı?"""
    recorded = evidence.get("fingerprint")
    if recorded and fingerprint and recorded != fingerprint:
        return f"files in the task's scope changed after {what} ({evidence['id']}); run it again"
    return None


# Bu metni ajanlar da görür: onayın KULLANICIYA ait olduğunu ve ajanın onu çalıştırmaması gerektiğini söyler.
_USER_ALTERNATIVE = ("otherwise only the USER can approve it, in their own terminal ('agentnexus task approve "
                     "{id}'); agents must not run that command — report this to the user instead")


def _user_confirmation(evidence: dict, gate: str, settings: dict) -> GateResult:
    source = evidence.get("verification_source")
    if source not in USER_SOURCES:
        return GateResult(gate, FAIL, "user verdict was not confirmed interactively (use 'agentnexus task approve')")
    if settings["quality_gates"]["require_approval_passphrase"] and source != "passphrase":
        return GateResult(gate, FAIL, "this project requires the approval passphrase; terminal presence alone "
                                      "is not accepted (agentnexus approval set-passphrase, then task approve)")
    how = ("approval passphrase" if source == "passphrase"
           else "interactive terminal only — presence at a terminal, not authentication")
    return GateResult(gate, PASS, f"{evidence['id']}: approved by the user ({how}, {evidence.get('verified_at')})")


def _user_approved_this_round(task) -> bool:
    return any(e.get("reviewer") == "user" and e.get("verdict") == "approve"
               and e.get("verification_source") in USER_SOURCES for e in _current(task, "review"))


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


def evaluate(task, settings: dict, fingerprint: str | None = None,
             guards_observed: bool | None = None) -> list[GateResult]:
    """Kapıları değerlendirir.

    `fingerprint`: görevin dosya kapsamının şu anki içerik özeti (yoksa içerik
    karşılaştırması yapılmaz ve kapı yalnız tur/zaman kurallarına dayanır).
    """
    results: list[GateResult] = []
    last_attempt = task.attempts[-1]["at"] if task.attempts else ""

    # 1. Testler: güncel turun, en son BAŞLAYAN test kanıtı AgentNexus'un koştuğu ve
    #    geçen bir çalıştırma olmalı; son düzeltmeden sonra başlamış ve kapsamdaki
    #    dosyalar o zamandan beri değişmemiş olmalı.
    if tests_required(task, settings):
        runs = sorted(_current(task, "test"), key=lambda e: e.get("started_at", e["at"]))
        latest = runs[-1] if runs else None
        required_cmd = settings["quality_gates"].get("test_command")
        failed_cmds = [list(e.get("command", [])) for e in runs if e.get("exit_code") != 0]
        if latest is None:
            results.append(GateResult("tests", FAIL, "no test run recorded for the current round (use "
                                                     "'agentnexus task verify')" + _stale_note(task, "test")))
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
        elif not required_cmd and failed_cmds and list(latest.get("command", [])) != failed_cmds[-1]:
            # Komut sabitlenmemişse: başarısız olan komutla aynı komut geçmeli; yoksa
            # "pytest başarısız → `true` geçti" kapıyı açardı.
            results.append(GateResult(
                "tests", FAIL,
                f"the passing run used `{shlex.join(latest.get('command', []))}` but the failing run used "
                f"`{shlex.join(failed_cmds[-1])}`; run the same command (or pin quality_gates.test_command)"))
        elif _fingerprint_problem(latest, fingerprint, "the last passing test run"):
            results.append(GateResult("tests", FAIL, _fingerprint_problem(latest, fingerprint,
                                                                          "the last passing test run")))
        else:
            note = "" if required_cmd else " (no quality_gates.test_command configured; command not checked)"
            results.append(GateResult("tests", PASS,
                                      f"{latest['id']}: `{shlex.join(latest['command'])}` exit 0{note}"))
    else:
        results.append(GateResult("tests", SKIP, "not required for this task"))

    # 2. Bağımsız inceleme: önemli görevlerde güncel turda uygulayıcıdan farklı bir
    #    inceleyicinin onayı olmalı; herhangi bir inceleyicinin (hangi turda olursa
    #    olsun) son sözü "changes-requested" ise o inceleyici onaylamadan geçilmez.
    if review_required(task, settings):
        current = _current(task, "review", REVIEWER_ROLES)
        latest = current[-1] if current else None
        last_word: dict[str, dict] = {}
        for e in task.evidence:
            if e.get("kind") == "review" and e.get("reviewer") in REVIEWER_ROLES:
                last_word[e["reviewer"]] = e
        objecting = sorted(r for r, e in last_word.items() if e.get("verdict") != "approve")
        implementer = f"nexus-{task.agent}" if task.agent else None
        if objecting:
            results.append(GateResult("review", FAIL, "changes requested by " + ", ".join(objecting)
                                      + "; each of them must approve the corrected work"))
        elif latest is None:
            results.append(GateResult("review", FAIL,
                                      "significant change: independent review by "
                                      f"{', '.join(sorted(REVIEWER_ROLES))} required for the current round"
                                      + _stale_note(task, "review", REVIEWER_ROLES)))
        elif latest.get("reviewer") == task.agent:
            results.append(GateResult("review", FAIL, "review was not independent (reviewer is the implementer)"))
        elif latest.get("reviewer") == "user" and latest.get("verification_source") not in USER_SOURCES:
            results.append(GateResult("review", FAIL, "user review was not confirmed interactively "
                                                      "(use 'agentnexus task approve')"))
        elif implementer and latest.get("issuer_agent_type") == implementer:
            # Transcript'e göre kaydı uygulayıcı ajanın kendisi yazmış.
            results.append(GateResult("review", FAIL, f"the review record was written by the implementing agent "
                                                      f"({implementer}), not by an independent reviewer"))
        elif last_attempt and latest["at"] <= last_attempt:
            results.append(GateResult("review", FAIL, "code was corrected after the last review"))
        elif _fingerprint_problem(latest, fingerprint, "the last review"):
            results.append(GateResult("review", FAIL, _fingerprint_problem(latest, fingerprint, "the last review")))
        else:
            results.append(GateResult("review", PASS, f"{latest['id']}: approved by {latest.get('reviewer')}"))
    else:
        results.append(GateResult("review", SKIP, "not a significant change"))

    # 3. Son onay: kritik görevlerde orkestratörün ya da kullanıcının en son kararı
    #    "approve" olmalı. Orkestratör onayı, GERÇEK çalışma modeli Claude Code
    #    transcript'inden doğrulanmış ve Fable/Opus ailesindense sayılır;
    #    kullanıcı onayı yalnız etkileşimli terminalde verilmişse sayılır.
    if approval_required(task, settings):
        current = _current(task, "review", APPROVER_ROLES)
        latest = current[-1] if current else None
        if latest is None:
            results.append(GateResult("approval", FAIL, "critical task: final approval by the orchestrator or the "
                                                         "user required for the current round"
                                      + _stale_note(task, "review", APPROVER_ROLES)))
        elif latest.get("verdict") != "approve":
            results.append(GateResult("approval", FAIL, f"latest final-approval verdict: {latest.get('verdict')}"))
        elif last_attempt and latest["at"] <= last_attempt:
            results.append(GateResult("approval", FAIL, "code was corrected after the final approval"))
        elif _fingerprint_problem(latest, fingerprint, "the final approval"):
            results.append(GateResult("approval", FAIL, _fingerprint_problem(latest, fingerprint,
                                                                             "the final approval")))
        elif latest.get("reviewer") == "user":
            results.append(_user_confirmation(latest, "approval", settings))
        else:
            results.append(_orchestrator_approval(task, latest, settings))
    else:
        results.append(GateResult("approval", SKIP, "not a critical task"))

    # 4. Zorlama: AgentNexus'un koruyucu hook'ları (kapsam, durum dosyaları, komut
    #    kısıtları) bu oturumda gerçekten çalıştı mı? Claude Code onları her kipte
    #    çalıştırmaz (ör. `claude -p` + proje düzeyi ajan dosyaları). Çalışmadıysa
    #    bu SESSİZCE geçilmez: kritik görev yalnız kullanıcının onayıyla tamamlanır,
    #    diğerlerinde sonuç açıkça [WARN] yazar. `guards_observed is None`: CLI dışı
    #    değerlendirme (bilgi yok) → kapı değerlendirilmez.
    if guards_observed is not None:
        if not task.writes:
            results.append(GateResult("enforcement", SKIP, "read-only role: it has no mutating tools to guard"))
        elif guards_observed:
            results.append(GateResult("enforcement", PASS, "guard hooks ran in this task's session"))
        elif _user_approved_this_round(task):
            results.append(GateResult("enforcement", PASS, "guard hooks were NOT observed; accepted because the "
                                                           "user approved this task"))
        elif task.priority in settings["quality_gates"]["enforce_guards_for"]:
            results.append(GateResult(
                "enforcement", FAIL,
                "guard hooks were not observed in this task's session, so file-scope, state-file and command "
                "restrictions were NOT enforced (Claude Code does not run agent hooks in every mode — see "
                "'agentnexus doctor'). A task of this priority then needs the user's approval: "
                + _USER_ALTERNATIVE.format(id=task.id).removeprefix("otherwise ")))
        else:
            results.append(GateResult(
                "enforcement", WARN,
                "guard hooks were NOT observed in this task's session: file-scope, state-file and command "
                "restrictions were not enforced by AgentNexus for this work"))

    # 5. Engelleyici bulgular: açık kritik (ya da yapılandırılmış) bulgu kalmamalı.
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

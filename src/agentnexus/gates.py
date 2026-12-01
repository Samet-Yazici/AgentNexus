"""Kalite kapıları: bir görevin `completed` olabilmesi için ölçülebilir ölçütler.

Saf fonksiyonlardır; dosya okumaz, komut koşturmaz. Girdi olarak görev nesnesini
(`agentnexus.tasks.Task`) ve doğrulanmış ayarları alır. Böylece aynı kural hem
`task complete` komutunda hem de `task gates` raporunda birebir uygulanır.
"""

from __future__ import annotations

import fnmatch
import shlex
from dataclasses import dataclass
from pathlib import Path

from agentnexus.fsutil import scope_contains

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


def changed_tests(changed: list[dict] | None, settings: dict) -> list[str]:
    """Bu görevin değiştirdiği ya da sildiği, ÖNCEDEN VAR OLAN test dosyaları."""
    if not changed or not settings["quality_gates"].get("review_when_tests_change", True):
        return []
    globs = settings["quality_gates"].get("test_globs") or []
    out = []
    for item in changed:
        path = item.get("path", "")
        if item.get("status") in ("M", "D") and any(
                fnmatch.fnmatch(path, g) or fnmatch.fnmatch(path.rsplit("/", 1)[-1], g)
                or fnmatch.fnmatch(path, "*/" + g) for g in globs):
            out.append(path)
    return out


def review_required(task, settings: dict, changed: list[dict] | None = None) -> bool:
    if changed_tests(changed, settings):
        return True  # zayıflatılmış test olasılığı: öncelik ne olursa olsun bağımsız inceleme
    if task.significant is not None:
        return bool(task.significant)
    return task.priority in settings["quality_gates"]["review_priorities"]


def _in_scope(path: str, scopes: list[str], root: Path | None = None) -> bool:
    return any(scope_contains(path, scope, root) for scope in scopes)


def scope_gate(task, changed: list[dict], scope_root: Path | None = None) -> GateResult:
    """Görevin GERÇEKTEN değiştirdiği yollar, bildirdiği kapsamın içinde mi?

    Girdi, görev dalının git farkıdır: Bash ile yapılan değişiklikleri de görür.
    """
    scopes = task.write_scopes()
    paths = [c.get("path", "") for c in changed]
    outside = [p for p in paths if not _in_scope(p, scopes, scope_root)] if task.writes else paths
    if outside:
        shown = ", ".join(outside[:10]) + (f" (+{len(outside) - 10} more)" if len(outside) > 10 else "")
        return GateResult("scope", FAIL,
                          f"changed outside the declared files: {shown}. Revert them in the task workspace, or — "
                          f"if they belong to this task — widen the scope with 'agentnexus task scope {task.id} "
                          "--add <path>'")
    return GateResult("scope", PASS, f"{len(paths)} changed path(s), all inside the declared files")


def matching_failing_runs(task, green: dict) -> list[dict]:
    """Aynı komutun daha önce gerçekten başarısız olduğu koşular (eski tur olabilir)."""
    return sorted((e for e in task.evidence
                   if e.get("kind") in ("test", "baseline") and e.get("source") == "executed"
                   and e.get("exit_code") not in (0, None)
                   and (e.get("started_at") or e.get("at", ""))
                   < (green.get("started_at") or green.get("at", ""))
                   and list(e.get("command", [])) == list(green.get("command", []))
                   and not str(e.get("fingerprint") or "").startswith(("changed-during-test:", "uncommitted:"))),
                  key=lambda e: e.get("started_at") or e.get("at", ""))


def reproduction_gate(task, settings: dict) -> GateResult | None:
    """Hata düzeltmesinde "önce kırmızı, sonra yeşil": geçen koşudan önce başarısız bir koşu kayıtlı mı?"""
    if task.kind != "fix" or not settings["quality_gates"].get("require_reproduction_for_fixes", True) \
            or not tests_required(task, settings):
        return None
    waiver = next((e for e in reversed(task.evidence)
                   if e.get("kind") == "waiver" and e.get("waives") == "reproduction"), None)
    if waiver is not None:
        if task.priority == "critical":
            return GateResult("reproduction", FAIL, "a critical fix cannot waive the failing-run requirement")
        return GateResult("reproduction", WARN, f"{waiver['id']}: no failing run was required — "
                                                f"{waiver.get('reason', 'no reason given')}")
    passing = sorted((e for e in _current(task, "test") if e.get("exit_code") == 0
                      and e.get("source") == "executed"), key=lambda e: e.get("started_at", e["at"]))
    if not passing:
        return GateResult("reproduction", FAIL, "no passing run yet for this fix")
    green = passing[-1]
    reds = matching_failing_runs(task, green)
    if not reds:
        return GateResult(
            "reproduction", FAIL,
            "bug fix without a recorded failing run of the same test command. Add a test that fails without the "
            f"fix and run 'agentnexus task verify {task.id}' BEFORE fixing (it must fail once), then fix and "
            "verify again. If the bug cannot be reproduced by a test, record why: 'agentnexus task waive "
            f"{task.id} --reproduction --reason \"…\"'")
    return GateResult("reproduction", PASS, f"{reds[-1]['id']} failed before the fix, {green['id']} passes "
                                            "after it (same command)")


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
    if not recorded or not fingerprint:
        return (f"content fingerprint unavailable for {what} ({evidence['id']}); verify readable, bounded, "
                "link-free task files and run it again")
    if str(recorded).startswith(("changed-during-test:", "uncommitted:")):
        return f"content changed during {what} ({evidence['id']}); run it again"
    if recorded != fingerprint:
        return f"files in the task's scope changed after {what} ({evidence['id']}); run it again"
    return None


# Bu metni ajanlar da görür: onayın KULLANICIYA ait olduğunu ve ajanın onu çalıştırmaması gerektiğini söyler.
_USER_ALTERNATIVE = ("otherwise only the USER can approve it, by running 'agentnexus task approve {id}' in a "
                     "terminal application OUTSIDE Claude (in Claude Desktop the built-in terminal panel and '!' "
                     "commands run inside Claude and are refused: open Terminal, iTerm or PowerShell); agents must "
                     "not run that command — report this to the user instead")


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


def _independent_review_verified(task, evidence: dict, scope_root: Path | None = None) -> bool:
    if evidence.get("reviewer") == "user":
        return evidence.get("verification_source") in USER_SOURCES
    binding = evidence.get("verified_review")
    if scope_root is not None:
        from agentnexus.state import project_id
        if not isinstance(binding, dict) or binding.get("project_id") != project_id(scope_root):
            return False
    return (evidence.get("verification_source") == "claude-code-review-transcript"
            and evidence.get("review_agent_type") == "nexus-" + evidence.get("reviewer", "")
            and bool(evidence.get("review_report_id")) and isinstance(binding, dict)
            and bool(evidence.get("session")) and evidence.get("review_session") == evidence.get("session")
            and bool(binding.get("project_id"))
            and binding.get("task_id") == task.id and binding.get("epoch") == evidence.get("epoch")
            and bool(binding.get("fingerprint")) and binding.get("fingerprint") == evidence.get("fingerprint")
            and binding.get("verdict") == evidence.get("verdict"))


def evaluate(task, settings: dict, fingerprint: str | None = None,
             guards_observed: bool | None = None, changed: list[dict] | None = None,
             *, scope_root: Path | None = None) -> list[GateResult]:
    """Kapıları değerlendirir.

    `fingerprint`: görevin dosya kapsamının şu anki içerik özeti. Yazan görevde
    zorunlu kanıtın özeti yoksa kapı geçmez; saf çağrılarda da aynı kural geçerlidir.
    """
    results: list[GateResult] = []
    last_attempt = task.attempts[-1]["at"] if task.attempts else ""

    # 0. Kapsam: görev çalışma alanı varsa GERÇEK fark bildirilen dosyalarla karşılaştırılır.
    #    `changed is None`: ortak çalışma ağacı (fark bilinmiyor) → kapı değerlendirilmez.
    if changed is not None:
        results.append(scope_gate(task, changed, scope_root))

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

    # 1b. Hata düzeltmesi: önce kırmızı, sonra yeşil.
    reproduction = reproduction_gate(task, settings)
    if reproduction is not None:
        results.append(reproduction)

    # 2. Bağımsız inceleme: önemli görevlerde güncel turda uygulayıcıdan farklı bir
    #    inceleyicinin onayı olmalı; herhangi bir inceleyicinin (hangi turda olursa
    #    olsun) son sözü "changes-requested" ise o inceleyici onaylamadan geçilmez.
    touched_tests = changed_tests(changed, settings)
    if review_required(task, settings, changed):
        current = _current(task, "review", REVIEWER_ROLES)
        latest = current[-1] if current else None
        last_word: dict[str, dict] = {}
        for e in task.evidence:
            if e.get("kind") == "review" and e.get("reviewer") in REVIEWER_ROLES:
                last_word[e["reviewer"]] = e
        objectors = {e.get("reviewer") for e in task.evidence if e.get("kind") == "review"
                     and e.get("verdict") == "changes-requested"}
        objecting = sorted(r for r, e in last_word.items() if e.get("verdict") != "approve"
                           or (r in objectors and not _independent_review_verified(task, e, scope_root)))
        implementer = f"nexus-{task.agent}" if task.agent else None
        if objecting:
            results.append(GateResult("review", FAIL, "changes requested by " + ", ".join(objecting)
                                      + "; each of them must approve the corrected work"))
        elif latest is None:
            why = (f"existing test file(s) were changed ({', '.join(touched_tests[:5])})" if touched_tests
                   else "significant change")
            results.append(GateResult("review", FAIL,
                                      f"{why}: independent review by "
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
        elif task.writes and _fingerprint_problem(latest, fingerprint, "the last review"):
            results.append(GateResult("review", FAIL, _fingerprint_problem(latest, fingerprint, "the last review")))
        elif not _independent_review_verified(task, latest, scope_root):
            results.append(GateResult("review", FAIL, "independent review is unverified; give a fresh review packet "
                                      "to the named reviewer/security agent, then record its exact verdict "
                                      "and run 'agentnexus task verify-approval', or use 'agentnexus task approve' "
                                      "in your own terminal"))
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
        elif task.writes and _fingerprint_problem(latest, fingerprint, "the final approval"):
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

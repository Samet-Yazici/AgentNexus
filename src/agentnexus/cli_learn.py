"""`agentnexus learn …`: projenin öğrenme kayıtlarını göster, denetle, onayla, geri al, dışa aktar."""

from __future__ import annotations

import argparse
import json
import sys
from contextlib import contextmanager
from pathlib import Path

EXIT_OK, EXIT_ERROR = 0, 1
# Kullanıcının kendi kararı olan komutlar: yalnız kullanıcının kendi terminalinde çalışır.
USER_COMMANDS = ("approve", "reject", "disable", "rollback", "add")


def add_learn_parser(sub: argparse._SubParsersAction) -> None:
    p_learn = sub.add_parser("learn", help="what AgentNexus learned in this project: list, inspect, approve, "
                                           "reject, disable, roll back, export")
    lsub = p_learn.add_subparsers(dest="learn_command", required=True)

    def common(p: argparse.ArgumentParser, as_json: bool = True) -> argparse.ArgumentParser:
        p.add_argument("--project-dir", type=Path, default=None)
        if as_json:
            p.add_argument("--json", action="store_true")
        return p

    common(lsub.add_parser("status", help="counts by state, pending approvals, repeated failures, token use"))
    p = common(lsub.add_parser("list", help="learned rules (archived and invalid ones with --all)"))
    p.add_argument("--status", choices=("candidate", "verified", "active", "conflicting", "invalid", "archived"))
    p.add_argument("--all", action="store_true")
    p.add_argument("--task", default=None, help="only the rules that would be given to this task")
    p = common(lsub.add_parser("show", help="one rule: text, state, scope, source, confidence"))
    p.add_argument("rule_id")
    p = common(lsub.add_parser("inspect", help="one rule with its evidence, the confidence calculation and its "
                                               "history"))
    p.add_argument("rule_id")
    p = common(lsub.add_parser("approve", help="activate a rule (your own terminal only)"), as_json=False)
    p.add_argument("rule_id")
    for name, text in (("reject", "mark a rule as wrong; it is never proposed again (your own terminal only)"),
                       ("disable", "stop using a rule without judging it (your own terminal only)")):
        p = common(lsub.add_parser(name, help=text), as_json=False)
        p.add_argument("rule_id")
        p.add_argument("--reason", default="")
    p = common(lsub.add_parser("rollback", help="return a rule to its previous state (your own terminal only)"),
               as_json=False)
    p.add_argument("rule_id")
    p = common(lsub.add_parser("add", help="add a rule yourself; active at once (your own terminal only)"),
               as_json=False)
    p.add_argument("--text", required=True)
    p.add_argument("--files", action="append", default=[], help="paths the rule applies to (comma-separated or "
                                                                 "repeated); none = the whole project")
    p.add_argument("--kind", choices=("pitfall", "convention", "solution"), default="convention")
    p.add_argument("--role", action="append", default=[], help="only for this agent role (repeatable)")
    p = common(lsub.add_parser("note", help="record a learning candidate (agents: a lesson from a task; the main "
                                            "session: a correction the user gave)"), as_json=False)
    p.add_argument("--text", required=True)
    p.add_argument("--task", default=None)
    p.add_argument("--files", action="append", default=[])
    p.add_argument("--kind", choices=("pitfall", "convention", "solution"), default="pitfall")
    p.add_argument("--source", choices=("agent", "user"), default="agent")
    p = common(lsub.add_parser("export", help="print all learning records of this project as JSON (stays local)"),
               as_json=False)
    p.add_argument("--out", type=Path, default=None)
    p = common(lsub.add_parser("doctor", help="check the learning store: journal chain, stored text, stale rules, "
                                              "contradictions"))
    p.add_argument("--repair", action="store_true", help="set a damaged journal tail aside (nothing is deleted)")


def _line(rule: dict) -> str:
    flags = "".join([" stale" if rule.get("stale") else "", " high-risk" if rule.get("risk") == "high" else ""])
    files = ", ".join(rule["scope"]["files"][:2]) or "whole project"
    return (f"{rule['id']}  {rule['status']:<11} {rule['confidence']:>3}  {rule['source']:<8} {rule['kind']:<10} "
            f"[{files}]{flags}  {rule['text'][:90]}")


def _show(rule: dict, detail: bool, history: list[dict]) -> str:
    from agentnexus.learning import needs_approval
    out = [f"{rule['id']} — {rule['status']}" + (" (needs your approval: 'agentnexus learn approve "
                                               f"{rule['id']}')" if needs_approval(rule) else ""),
           f"  text:        {rule['text']}",
           f"  kind/source: {rule['kind']} / {rule['source']}",
           f"  scope:       {', '.join(rule['scope']['files']) or 'whole project'}"
           + (f" · roles: {', '.join(rule['scope']['roles'])}" if rule["scope"].get("roles") else ""),
           f"  project:     {rule.get('project')}",
           f"  tasks:       {', '.join(rule.get('tasks') or []) or '-'}",
           f"  commit:      {rule.get('commit') or '-'}",
           f"  confidence:  {rule['confidence']} / 100",
           f"  risk:        {rule['risk']}" + (f" ({'; '.join(rule['risk_reasons'])})" if rule.get("risk_reasons")
                                                else "")]
    if rule.get("stale"):
        out.append(f"  stale:       {rule['stale']}")
    if rule.get("conflicts_with"):
        out.append(f"  contradicts: {', '.join(rule['conflicts_with'])}")
    if rule.get("harmful"):
        out.append(f"  refused:     {rule['harmful']}")
    if rule.get("note"):
        out.append(f"  note:        {rule['note']}")
    if detail:
        out.append("  confidence calculation:")
        out += [f"    {points:+4d}  {label}" for label, points in rule.get("breakdown", [])] or ["    (no evidence)"]
        out.append("  evidence:")
        for e in rule.get("evidence", []):
            extra = " ".join(f"{k}={str(v)[:12] if k == 'commit' else v}" for k, v in e.items()
                             if k in ("task", "ref", "test", "commit"))
            out.append(f"    {e.get('at', '')[:19]}  {e.get('kind')}  {extra}")
        out.append("  history:")
        for snap in history:
            who = snap["actor"].get("agent_type") or ("session" if snap["actor"].get("session") else "cli")
            out.append(f"    {str(snap.get('at') or '')[:19]}  {snap['op'] or 'update':<18} -> "
                       f"{snap['rule'].get('status')} (confidence {snap['rule'].get('confidence')}) by {who}")
    return "\n".join(out)


def cmd_learn(args: argparse.Namespace) -> int:  # noqa: C901
    from agentnexus import learning, state
    from agentnexus.cli_tasks import _is_interactive, resolve_project_dir
    from agentnexus.fsutil import LockTimeout, atomic_write_text
    from agentnexus.memory import ConfigError
    from agentnexus.settings import load_settings

    project = resolve_project_dir(args.project_dir)
    cmd = args.learn_command
    as_json = getattr(args, "json", False)
    try:
        settings = load_settings(project)
        store = learning.LearningStore(project, settings)
        user_only = cmd in USER_COMMANDS or (cmd == "export" and args.out is not None) \
            or (cmd == "doctor" and args.repair)
        if user_only and not _is_interactive():
            print(f"agentnexus: 'learn {cmd}' records YOUR decision about what this project has learned and must "
                  "be run by you in a terminal application outside Claude (not from inside a Claude Code session, "
                  "a script or a pipe). In Claude Desktop the built-in terminal panel runs inside Claude and is "
                  f"refused on purpose.\n  agentnexus learn {cmd} "
                  + (f"{args.rule_id} " if hasattr(args, "rule_id") else "")
                  + f"--project-dir {state.canonical_root(project)}", file=sys.stderr)
            return EXIT_ERROR
        if cmd == "status":
            data = learning.summary(project, settings)
            if as_json:
                print(json.dumps(data, indent=2))
                return EXIT_OK
            counts = data["by_status"]
            print(f"learning: {'enabled' if data['enabled'] else 'DISABLED (config learning.enabled = false)'}"
                  f" · project {data['project']}")
            print(f"store:    {data['store']}" + ("" if data["exists"] else " (nothing learned yet)"))
            print("rules:    " + ", ".join(f"{counts[s]} {s}" for s in learning.STATUSES))
            if data["awaiting_approval"]:
                print(f"waiting for your approval: {', '.join(data['awaiting_approval'])} "
                      "('agentnexus learn approve <ID>' in your own terminal)")
            if data["conflicting"]:
                print(f"contradicting each other: {', '.join(data['conflicting'])} (approve one, reject the other)")
            if data["stale"]:
                print(f"need revalidation: {', '.join(data['stale'])}")
            print(f"failures: {data['failure_signatures']} distinct, {data['repeated_failures']} seen again in "
                  f"another task, {data['repeated_despite_rule']} although a rule was delivered")
            print(f"delivery: {data['deliveries']} task packet(s), about {data['delivered_tokens']} tokens in total "
                  f"(budget {data['packet_budget_tokens']} tokens, at most {data['max_rules_per_packet']} rules "
                  "per packet)")
            print(f"refused candidates (secrets or personal data, text not kept): {data['rejected_candidates']}"
                  f" · your decisions recorded: {data['user_decisions']}")
            return EXIT_OK
        if cmd == "list":
            book = store.load()
            rules = sorted(book.rules.values(), key=lambda r: r["id"])
            if args.task:
                from agentnexus.tasks import TaskStore
                task = TaskStore(project).load().get(args.task)
                rules = learning.select(book, list(task.files), task.agent)
            elif args.status:
                rules = [r for r in rules if r["status"] == args.status]
            elif not args.all:
                rules = [r for r in rules if r["status"] in learning.LIVE]
            if as_json:
                print(json.dumps(rules, indent=2, ensure_ascii=False))
            elif not rules:
                print("no learned rules" + ("" if args.all or args.status or args.task else
                                            " in use or under evaluation (--all shows archived and invalid ones)"))
            else:
                print("\n".join(_line(r) for r in rules))
            return EXIT_OK
        if cmd in ("show", "inspect"):
            book = store.load()
            rule = book.get(args.rule_id)
            history = list(book.iter_history(rule["id"], metadata=True)) if cmd == "inspect" else []
            if as_json:
                data = dict(rule)
                if cmd == "inspect":
                    data["history"] = [{k: s[k] for k in ("seq", "at", "op", "actor")}
                                       | {"status": s["rule"].get("status")} for s in history]
                print(json.dumps(data, indent=2, ensure_ascii=False))
            else:
                print(_show(rule, cmd == "inspect", history))
            return EXIT_OK
        if cmd == "export":
            book = store.load()
            text = json.dumps({"schema": learning.SCHEMA, "project": state.project_id(project),
                               "rules": sorted(book.rules.values(), key=lambda r: r["id"]),
                               "observations": book.observations, "deliveries": book.deliveries,
                               "rejected": book.rejected}, indent=2, ensure_ascii=False) + "\n"
            if args.out is None:
                sys.stdout.write(text)
            else:
                if Path(args.out).exists():
                    raise learning.LearningError(f"{args.out} already exists; choose a new file name (nothing is "
                                                 "overwritten)")
                atomic_write_text(args.out, text)
                print(f"exported to {args.out} (nothing was sent anywhere)")
            return EXIT_OK
        if cmd == "doctor":
            if args.repair and store.journal.is_file():
                with file_lock_for(store):
                    moved = state.repair_journal(store.journal)
                print(f"repaired: {moved} damaged byte(s) set aside next to the journal")
            report = learning.check(project, settings)
            if as_json:
                print(json.dumps(report, indent=2))
            else:
                print(f"store:   {report['store']} ({report['records']} record(s), {report['bytes']} bytes, "
                      f"{report['rules']} rule(s))")
                for problem in report["problems"]:
                    print(f"problem: {problem}")
                for note in report["notes"]:
                    print(f"note:    {note}")
                if report["awaiting_approval"]:
                    print(f"waiting for your approval: {', '.join(report['awaiting_approval'])}")
                if report["conflicting"]:
                    print(f"contradicting each other: {', '.join(report['conflicting'])}")
                if not report["problems"]:
                    print("ok: the learning journal is intact and no stored rule fails the safety screen")
            return EXIT_ERROR if report["problems"] else EXIT_OK
        if cmd == "note":
            if not learning.enabled(settings):
                print("learning is disabled in this project (config learning.enabled); nothing recorded")
                return EXIT_OK
            import os
            who = state.actor()
            task_id = commit = None
            if args.source == "user":
                # Olumlu kanıt gerekir: ana oturumun koruyucu hook'u bu çağrıyı imler (alt ajanlarınkini değil).
                if who.get("agent_id") or os.environ.get("AGENTNEXUS_MAIN_SESSION") != "1":
                    print("agentnexus: a user correction can only be recorded by the main Claude session through "
                          "an AgentNexus skill (its guard hook marks that call); a subagent records its own "
                          "lesson with 'learn note --task <ID>'. In your own terminal use 'agentnexus learn add "
                          "--text …' instead.", file=sys.stderr)
                    return EXIT_ERROR
                files = args.files
            else:
                if not args.task:
                    raise learning.LearningError("an agent note needs --task <ID> (the task it was learned in)")
            kind = "user-correction" if args.source == "user" else "agent-note"
            with store.transaction() as book:
                if args.source != "user":
                    # transaction konumdan bağımsız proje kilidini de tutar;
                    # görev yazıcıları durum/kapsamı kontrol ile kayıt arasında değiştiremez.
                    from agentnexus.tasks import ACTIVE, TaskStore
                    task = TaskStore(project).load().get(args.task)
                    if task.state not in ACTIVE:
                        raise learning.LearningError(f"{task.id} is {task.state}; a note is recorded while its "
                                                     "task is being worked on")
                    task_id, files = task.id, list(task.files)
                    noted = sum(1 for r in book.rules.values() if any(
                        e.get("kind") == "agent-note" and e.get("task") == task.id for e in r["evidence"]))
                    if noted >= learning.MAX_NOTES_PER_TASK:
                        raise learning.LearningError(f"{task.id} already has {noted} notes; a task records at "
                                                     f"most {learning.MAX_NOTES_PER_TASK}")
                result = book.propose(
                    text=args.text, kind="convention" if args.source == "user" and args.kind == "pitfall"
                    else args.kind, source=args.source, files=files,
                    roles=[], evidence={"kind": kind, "task": task_id, "commit": commit,
                                        "by": who.get("agent_type") or "session"}, root=store.root)
            return _report_proposal(result)
        # --- kullanıcının kendi kararları (yukarıda etkileşimli terminal denetlendi) ---
        if cmd == "add":
            shown = learning.clean_text(args.text)
            answer = input(f"Add this rule for {state.canonical_root(project)}?\n  {shown}\n  scope: "
                           f"{', '.join(args.files) or 'whole project'}\nType 'add' to activate it, anything else "
                           "cancels: ")
            if answer.strip().lower() != "add":
                print("cancelled; nothing changed")
                return EXIT_ERROR
            with store.transaction() as book:
                result = book.propose(text=args.text, kind=args.kind, source="user", files=args.files,
                                      roles=[r.removeprefix("nexus-") for r in args.role],
                                      evidence={"kind": "user-terminal", "ref": "add"}, root=store.root)
            return _report_proposal(result)
        if cmd == "approve":
            shown_book = store.load()
            rule = shown_book.get(args.rule_id)
            expected = shown_book.approval_digest(args.rule_id, store.root)
            if rule.get("harmful"):
                raise learning.LearningError(
                    f"{rule['id']} cannot be activated: {rule['harmful']}. Learned rules are advice and may "
                    "not weaken tests, gates, reviews or approvals")
            print(_show(rule, True, []))
            answer = input(f"\nType the rule id ({rule['id']}) to activate it for this project, anything else "
                           "cancels: ")
            if answer.strip().upper() != rule["id"]:
                print("cancelled; nothing changed")
                return EXIT_ERROR
            with store.transaction() as book:
                rule = book.approve(args.rule_id, store.root, expected_digest=expected)
            print(f"{rule['id']} is now {rule['status']}")
            return EXIT_OK
        with store.transaction() as book:
            if cmd == "reject":
                rule = book.reject(args.rule_id, args.reason)
            elif cmd == "disable":
                rule = book.disable(args.rule_id, args.reason)
            else:
                rule = book.rollback(args.rule_id)
        print(f"{rule['id']} is now {rule['status']}" + (f" ({rule['note']})" if rule.get("note") else ""))
        return EXIT_OK
    except (learning.LearningError, state.StateError, ConfigError, LockTimeout, OSError, ValueError) as exc:
        print(f"agentnexus: error: {exc}", file=sys.stderr)
        return EXIT_ERROR


@contextmanager
def file_lock_for(store):
    from agentnexus import learning
    from agentnexus.fsutil import file_lock
    with learning.state.project_lock(store.project_dir):
        store.dir.mkdir(parents=True, exist_ok=True)
        with file_lock(store.dir / learning.LOCK_NAME):
            yield


def _report_proposal(result: dict) -> int:
    rule = result.get("rule")
    if result["result"] == "recorded":
        print(f"recorded {rule['id']}: {rule['status']}, confidence {rule['confidence']}"
              + (" — the user decides whether later tasks receive it ('agentnexus learn approve "
                 f"{rule['id']}' in their own terminal)" if rule["status"] == "verified" else "") + (f", contradicts {', '.join(rule['conflicts_with'])}" if rule["conflicts_with"] else ""))
        return EXIT_OK
    if result["result"] == "merged":
        print(f"already known as {rule['id']} ({rule['status']}, confidence {rule['confidence']}); evidence added")
        return EXIT_OK
    if result["result"] == "dropped":
        print(f"not recorded: {result['reason']}")
        return EXIT_OK
    print(f"agentnexus: not recorded: {result['reason']}"
          + (f" (kept as {result['id']}, invalid, for your review)" if result.get("id") else ""), file=sys.stderr)
    return EXIT_ERROR


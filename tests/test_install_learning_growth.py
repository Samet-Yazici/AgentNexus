"""O06/O07: kurulum sırasında kullanıcı verisi ve büyüyen öğrenme geçmişi."""
from __future__ import annotations

import json
import os
import errno
import stat
import subprocess
import sys
import time
from pathlib import Path
import tracemalloc

import pytest

from agentnexus import installer, learning, state
from agentnexus.fsutil import sha256_file
from agentnexus.manifest import load_manifest
from agentnexus.memory import init_project
from agentnexus.profiles import resolve_models
from agentnexus.providers.claude_code import ClaudeCodeAdapter

ADAPTER = ClaudeCodeAdapter()


def plan(target, profile="balanced"):
    return installer.plan_install(ADAPTER, target, profile, resolve_models(profile))


@pytest.mark.parametrize("operation", ["create", "update"])
def test_edit_at_manifest_checkpoint_is_not_overwritten(claude_dir, monkeypatch, operation):
    if operation == "update":
        installer.apply_plan(plan(claude_dir, "economy"), ADAPTER)
    proposed = plan(claude_dir, "maximum")
    action = next(a for a in proposed.actions if a.kind == (installer.CREATE if operation == "create" else installer.UPDATE))
    path = claude_dir / action.relpath
    real = installer.save_manifest
    edited = False
    def interleaved(*args, **kwargs):
        nonlocal edited
        real(*args, **kwargs)
        if not edited:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("USER EDIT", encoding="utf-8")
            edited = True
    monkeypatch.setattr(installer, "save_manifest", interleaved)
    installer.apply_plan(proposed, ADAPTER)
    assert path.read_text(encoding="utf-8") == "USER EDIT"
    assert action.kind in (installer.PRESERVE, installer.CONFLICT)


def test_creation_race_at_publication_cannot_replace_a_user_file(claude_dir, monkeypatch):
    proposed = plan(claude_dir)
    action = next(a for a in proposed.actions if a.kind == installer.CREATE)
    target = claude_dir / action.relpath
    real = installer.atomic_write_text
    def interleaved(path, text):
        if text == action.content:
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text("USER AT PUBLICATION", encoding="utf-8")
        real(path, text)
    monkeypatch.setattr(installer, "atomic_write_text", interleaved)
    installer.apply_plan(proposed, ADAPTER)
    assert target.read_text(encoding="utf-8") == "USER AT PUBLICATION"


@pytest.mark.parametrize("operation", ["uninstall", "stale"])
def test_delete_check_race_keeps_the_edit_or_recovery_copy(claude_dir, monkeypatch, operation):
    installer.apply_plan(plan(claude_dir), ADAPTER)
    if operation == "uninstall":
        proposed = installer.plan_uninstall(ADAPTER, claude_dir)
        action = next(a for a in proposed.actions if a.kind == installer.REMOVE)
    else:
        from agentnexus.manifest import save_manifest
        target = claude_dir / "agents/nexus-old.md"
        target.write_text("old", encoding="utf-8")
        manifest = load_manifest(claude_dir)
        manifest.files["agents/nexus-old.md"] = sha256_file(target)
        save_manifest(claude_dir, manifest)
        proposed = plan(claude_dir)
        action = next(a for a in proposed.actions if a.kind == installer.REMOVE_STALE)
    path = claude_dir / action.relpath
    real = installer._still_as_planned
    changed = False
    def interleaved(root, item):
        nonlocal changed
        result = real(root, item)
        if item.relpath == action.relpath and result and not changed:
            path.write_text("USER DURING DELETE", encoding="utf-8")
            changed = True
        return result
    monkeypatch.setattr(installer, "_still_as_planned", interleaved)
    installer.apply_plan(proposed, ADAPTER)
    copies = ([path] if path.is_file() else []) + list(state.user_dir().rglob("*"))
    assert any(p.is_file() and p.read_bytes() == b"USER DURING DELETE" for p in copies)


def test_open_editor_inode_is_recoverable_after_upgrade(claude_dir):
    installer.apply_plan(plan(claude_dir, "economy"), ADAPTER)
    path = claude_dir / "agents/nexus-developer.md"
    with path.open("r+", encoding="utf-8") as editor:
        try:
            installer.apply_plan(plan(claude_dir, "maximum"), ADAPTER)
        except PermissionError:
            assert os.name == "nt"  # Windows paylaşım kipinde rename reddedilirse güvenli durur
        editor.seek(0)
        editor.write("LATE EDIT THROUGH OPEN HANDLE")
        editor.truncate()
    assert any(p.is_file() and p.read_bytes() == b"LATE EDIT THROUGH OPEN HANDLE"
               for p in [path, *state.user_dir().rglob("*")])


@pytest.fixture
def initialized(project):
    init_project(project)
    return project


def add_rule(project):
    with learning.LearningStore(project).transaction() as book:
        return book.propose(text="Keep amount values as integer cents", kind="convention", source="user",
                            files=["ledger.py"], roles=[], evidence={"kind": "user-terminal"}, root=project)["id"]


def legacy_history(project, count=3000):
    rule_id = add_rule(project)
    store = learning.LearningStore(project)
    rule = store.load().get(rule_id)
    previous = ""
    with store.journal.open("w", encoding="utf-8", newline="\n") as handle:
        for i in range(count):
            rule["note"] = "history " + str(i)
            record = {"type": "rule", "op": "update", "data": rule, "seq": i + 1,
                      "prev": previous, "at": "2026-12-01T00:00:00+00:00"}
            record["sha"] = state._record_sha(record)
            handle.write(json.dumps(record, ensure_ascii=False) + "\n")
            previous = record["sha"]
    return store, rule_id


def test_ordinary_learning_load_does_not_materialize_history(initialized):
    store, rule_id = legacy_history(initialized)
    tracemalloc.start()
    try:
        book = store.load()
        chosen = learning.select(book, ["ledger.py"], "developer")
        _, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    assert chosen and chosen[0]["id"] == rule_id
    assert peak < 4 * 1024 * 1024, peak
    assert len(book.snapshots[rule_id]) == 3000  # geçmiş yalnız açıkça istendiğinde


def test_rule_updates_grow_with_new_facts_instead_of_repeating_the_full_rule(initialized):
    rule_id = add_rule(initialized)
    store = learning.LearningStore(initialized)
    sizes = []
    for batch in range(2):
        with store.transaction() as book:
            for i in range(batch * 100, (batch + 1) * 100):
                rule = book.get(rule_id)
                book.add_evidence(rule, {"kind": "applied-ok", "task": f"T-{i:04d}"})
                book.save(rule, "applied")
        sizes.append(store.journal.stat().st_size)
    assert sizes[1] < sizes[0] * 2.5, sizes
    assert len(store.load().get(rule_id)["evidence"]) == 201


def test_learning_rotation_preserves_history_rollback_and_doctor(initialized, monkeypatch):
    monkeypatch.setattr(learning, "JOURNAL_ROTATE_BYTES", 1600, raising=False)
    rule_id = add_rule(initialized)
    store = learning.LearningStore(initialized)
    with store.transaction() as book:
        book.disable(rule_id, "retired")
    with store.transaction() as book:
        book.approve(rule_id, initialized)
    with store.transaction() as book:
        for i in range(20):
            rule = book.get(rule_id)
            book.add_evidence(rule, {"kind": "applied-ok", "task": f"T-{i:04d}"})
            book.save(rule, "applied")
    assert list(store.dir.glob("learning-*.jsonl"))
    assert len(store.load().snapshots[rule_id]) == 23
    assert learning.check(initialized, {})["problems"] == []
    with store.transaction() as book:
        book.rollback(rule_id)
    assert store.load().get(rule_id)["status"] == learning.ARCHIVED


def test_installer_does_not_apply_a_plan_from_an_older_manifest(claude_dir):
    stale = plan(claude_dir)
    installer.apply_plan(plan(claude_dir, "economy"), ADAPTER)
    before = load_manifest(claude_dir).to_json()
    with pytest.raises(installer.InstallError, match="changed after planning"):
        installer.apply_plan(stale, ADAPTER)
    assert load_manifest(claude_dir).to_json() == before


def test_manifest_created_during_checkpoint_is_not_overwritten(claude_dir, monkeypatch):
    from agentnexus.manifest import manifest_path
    proposed = plan(claude_dir)
    real = installer.save_manifest
    def interleaved(*args, **kwargs):
        path = manifest_path(claude_dir)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("USER MANIFEST", encoding="utf-8")
        real(*args, **kwargs)
    monkeypatch.setattr(installer, "save_manifest", interleaved)
    with pytest.raises(installer.InstallError, match="manifest changed"):
        installer.apply_plan(proposed, ADAPTER)
    assert manifest_path(claude_dir).read_text(encoding="utf-8") == "USER MANIFEST"


def test_upgrade_preserves_existing_permission_bits(claude_dir):
    installer.apply_plan(plan(claude_dir, "economy"), ADAPTER)
    path = claude_dir / "agents/nexus-developer.md"
    path.chmod(0o640)
    before = stat.S_IMODE(path.stat().st_mode)
    installer.apply_plan(plan(claude_dir, "maximum"), ADAPTER)
    assert stat.S_IMODE(path.stat().st_mode) == before


def test_publication_failure_restores_previous_file(claude_dir, monkeypatch):
    installer.apply_plan(plan(claude_dir, "economy"), ADAPTER)
    proposed = plan(claude_dir, "maximum")
    action = next(a for a in proposed.actions if a.kind == installer.UPDATE)
    path = claude_dir / action.relpath
    before = path.read_bytes()
    real = installer.os.link
    failed = False
    def fail_once(src, dst, *args, **kwargs):
        nonlocal failed
        if str(dst) == str(path) and not failed:
            failed = True
            raise OSError(errno.EIO, "controlled publication error")
        return real(src, dst, *args, **kwargs)
    monkeypatch.setattr(installer.os, "link", fail_once)
    with pytest.raises(OSError):
        installer.apply_plan(proposed, ADAPTER)
    assert path.read_bytes() == before
    assert not list(path.parent.glob(".agentnexus-stage-*"))


def test_cross_volume_recovery_stays_next_to_the_original_inode(claude_dir, monkeypatch):
    installer.apply_plan(plan(claude_dir, "economy"), ADAPTER)
    proposed = installer.plan_uninstall(ADAPTER, claude_dir)
    action = proposed.actions[0]
    path = claude_dir / action.relpath
    before = path.read_bytes()
    real = installer.os.replace
    def cross_volume(src, dst):
        if "install-recovery" in str(dst):
            raise OSError(errno.EXDEV, "controlled different filesystem")
        return real(src, dst)
    monkeypatch.setattr(installer.os, "replace", cross_volume)
    installer.apply_plan(proposed, ADAPTER)
    assert not path.exists() and action.recovery
    assert os.path.dirname(action.recovery) == str(path.parent)
    assert Path(action.recovery).read_bytes() == before


def test_parallel_installers_share_a_lock_and_keep_a_consistent_manifest(claude_dir, tmp_path):
    worker = tmp_path / "installer_worker.py"
    worker.write_text(
        "import sys,time\nfrom pathlib import Path\nfrom agentnexus import installer\n"
        "from agentnexus.profiles import resolve_models\n"
        "from agentnexus.providers.claude_code import ClaudeCodeAdapter\n"
        "target, events, who = Path(sys.argv[1]), Path(sys.argv[2]), sys.argv[3]\n"
        "adapter=ClaudeCodeAdapter()\np=installer.plan_install(adapter,target,'balanced',resolve_models('balanced'))\n"
        "real=installer.save_manifest\n"
        "def watched(*args,**kwargs):\n"
        "    if who=='1' and not (events/'release').exists(): (events/'violation').write_text('overlap')\n"
        "    (events/('entered'+who)).write_text('yes')\n"
        "    deadline=time.monotonic()+30\n"
        "    while who=='0' and not (events/'release').exists():\n"
        "        if time.monotonic()>deadline: raise RuntimeError('release timed out')\n"
        "        time.sleep(.01)\n"
        "    return real(*args,**kwargs)\n"
        "installer.save_manifest=watched\n(events/('attempt'+who)).write_text('yes')\n"
        "try: installer.apply_plan(p,adapter)\n"
        "except installer.InstallError as exc: print(str(exc)); raise SystemExit(1)\n", encoding="utf-8")
    events = tmp_path / "events"
    events.mkdir()
    env = {**os.environ, "PYTHONPATH": str(os.path.dirname(os.path.dirname(learning.__file__)))}
    processes = []
    def wait_file(name):
        deadline = time.monotonic() + 20
        while not (events / name).exists() and time.monotonic() < deadline:
            time.sleep(.01)
        assert (events / name).exists()
    try:
        processes.append(subprocess.Popen([sys.executable, str(worker), str(claude_dir), str(events), "0"],
                                           env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE))
        wait_file("entered0")
        processes.append(subprocess.Popen([sys.executable, str(worker), str(claude_dir), str(events), "1"],
                                           env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE))
        wait_file("attempt1")
        time.sleep(.25)
        assert not (events / "violation").exists()
        (events / "release").write_text("yes")
        results = [p.communicate(timeout=40) + (p.returncode,) for p in processes]
        assert [r[2] for r in results] == [0, 1], results
        manifest = load_manifest(claude_dir)
        assert len(manifest.files) == 20
        assert all(sha256_file(claude_dir / path) == digest for path, digest in manifest.files.items())
    finally:
        (events / "release").write_text("yes")
        for process in processes:
            if process.poll() is None:
                process.kill()
            process.communicate(timeout=10)


def rotate_history(project, monkeypatch):
    monkeypatch.setattr(learning, "JOURNAL_ROTATE_BYTES", 1200)
    rule_id = add_rule(project)
    store = learning.LearningStore(project)
    with store.transaction() as book:
        for i in range(15):
            rule = book.get(rule_id)
            book.add_evidence(rule, {"kind": "applied-ok", "task": f"T-{i:04d}"})
            book.save(rule, "applied")
    assert list(store.dir.glob("learning-*.jsonl"))
    return store, rule_id


@pytest.mark.parametrize("damage", ["missing", "prefix"])
def test_doctor_checks_referenced_archives(initialized, monkeypatch, damage):
    store, _ = rotate_history(initialized, monkeypatch)
    archive = next(store.dir.glob("learning-*.jsonl"))
    if damage == "missing":
        archive.unlink()
    else:
        raw = archive.read_bytes()
        archive.write_bytes(raw.replace(b"Keep amount", b"Lose amount", 1))
    report = learning.check(initialized, {})
    assert report["problems"] and any("archive" in p for p in report["problems"])


@pytest.mark.parametrize("boundary", ["archive", "publish"])
def test_failed_rotation_keeps_the_committed_events(initialized, monkeypatch, boundary):
    monkeypatch.setattr(learning, "JOURNAL_ROTATE_BYTES", 1200)
    rule_id = add_rule(initialized)
    store = learning.LearningStore(initialized)
    real_link, real_replace = learning.os.link, learning.os.replace
    def fail_link(src, dst, *args, **kwargs):
        if boundary == "archive" and str(dst).endswith(".jsonl"):
            raise OSError("controlled archive error")
        return real_link(src, dst, *args, **kwargs)
    def fail_replace(src, dst):
        if boundary == "publish" and str(dst) == str(store.journal):
            raise OSError("controlled checkpoint publication error")
        return real_replace(src, dst)
    with monkeypatch.context() as patch:
        patch.setattr(learning.os, "link", fail_link)
        patch.setattr(learning.os, "replace", fail_replace)
        with pytest.raises(OSError):
            with store.transaction() as book:
                for i in range(15):
                    rule = book.get(rule_id)
                    book.add_evidence(rule, {"kind": "applied-ok", "task": f"T-{i:04d}"})
                    book.save(rule, "applied")
    assert len(store.load().get(rule_id)["evidence"]) == 16
    with store.transaction():
        pass
    assert len(store.load().snapshots[rule_id]) == 16
    assert not learning.check(initialized, {})["problems"]


def test_rotation_backup_move_and_summary_keep_the_same_history(initialized, monkeypatch):
    from agentnexus.cli_state import _relocate
    from agentnexus.tasks import TaskStore
    store, rule_id = rotate_history(initialized, monkeypatch)
    with store.transaction() as book:
        book.emit("observation", "test", {"task": "A", "sig": "same"})
        book.emit("observation", "test", {"task": "B", "sig": "same"})
        book.emit("delivery", "packet", {"task": "A", "rules": [rule_id], "tokens": 20})
        book.disable(rule_id, "retired")
    before = learning.summary(initialized, {})
    assert before["repeated_failures"] == 1 and before["user_decisions"] == 1
    history = list(store.history(rule_id, metadata=True))
    backup = state.backup(initialized)
    assert list((backup / "learning").glob("learning-*.jsonl"))
    assert _relocate(initialized, TaskStore(initialized), "project") == 0
    assert list(store.history(rule_id, metadata=True)) == history
    after = learning.summary(initialized, {})
    assert after["deliveries"] == before["deliveries"] and after["delivered_tokens"] == before["delivered_tokens"]
    assert after["repeated_failures"] == 1 and after["user_decisions"] == 1
    with store.transaction() as book:
        book.rollback(rule_id)
    assert store.load().get(rule_id)["status"] == learning.ACTIVE


def test_loaded_view_and_its_lazy_history_have_a_consistent_cutoff(initialized):
    rule_id = add_rule(initialized)
    store = learning.LearningStore(initialized)
    first = store.load()
    with store.transaction() as book:
        book.disable(rule_id, "retired")
    assert first.get(rule_id)["status"] == learning.ACTIVE and len(first.snapshots[rule_id]) == 1
    assert store.load().get(rule_id)["status"] == learning.ARCHIVED
    assert len(store.load().snapshots[rule_id]) == 2


def test_doctor_compares_checkpoint_state_with_archived_history(initialized, monkeypatch):
    store, _ = rotate_history(initialized, monkeypatch)
    records, _ = state.read_journal(store.journal)
    assert len(records) == 1 and records[0]["type"] == "checkpoint"
    checkpoint = records[0]
    checkpoint["data"]["rules"][0]["text"] = "Keep another field sorted by value"
    checkpoint["sha"] = state._record_sha(checkpoint)
    store.journal.write_text(json.dumps(checkpoint) + "\n", encoding="utf-8")
    assert any("does not match" in problem for problem in learning.check(initialized, {})["problems"])


def test_hot_packet_reads_checkpoint_and_tail_without_replaying_archives(initialized, monkeypatch):
    from agentnexus.tasks import Task
    store, _ = rotate_history(initialized, monkeypatch)
    real = state.iter_journal
    def reject_archive_scan(path, *args, **kwargs):
        assert not path.name.startswith("learning-"), "hot path replayed archived history"
        return real(path, *args, **kwargs)
    monkeypatch.setattr(state, "iter_journal", reject_archive_scan)
    assert store.load().rules
    assert "Keep amount" in "\n".join(learning.packet_lines(initialized, Task("T-9000", "next", files=["ledger.py"]), {}))


@pytest.mark.parametrize("operation", ["doctor", "repair"])
def test_diagnostics_and_tail_repair_stream_large_legacy_history(initialized, operation):
    store, _ = legacy_history(initialized)
    if operation == "repair":
        with store.journal.open("ab") as handle:
            handle.write(b"broken" * 100000)
    tracemalloc.start()
    try:
        if operation == "doctor":
            report = learning.check(initialized, {})
            assert not report["problems"] and report["records"] == 3000
        else:
            with store.transaction():
                pass
        _, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    assert peak < 4 * 1024 * 1024, peak
    if operation == "repair":
        assert next(store.dir.glob("journal.corrupt-*")).read_bytes() == b"broken" * 100000


@pytest.mark.parametrize("field,value", [("project", "another-project"), ("archive", "../../outside.jsonl")])
def test_checkpoint_identity_and_archive_paths_fail_closed(initialized, monkeypatch, field, value):
    store, _ = rotate_history(initialized, monkeypatch)
    records, _ = state.read_journal(store.journal)
    checkpoint = records[0]
    if field == "project":
        checkpoint["data"][field] = value
    else:
        checkpoint[field] = value
    checkpoint["sha"] = state._record_sha(checkpoint)
    store.journal.write_text(json.dumps(checkpoint) + "\n", encoding="utf-8")
    with pytest.raises(learning.LearningError):
        store.load()
    assert learning.check(initialized, {})["problems"]


def test_new_files_are_not_partially_published_when_hardlinks_are_unavailable(claude_dir, monkeypatch):
    proposed = plan(claude_dir)
    action = next(a for a in proposed.actions if a.kind == installer.CREATE)
    path = claude_dir / action.relpath
    real = installer.os.link
    def unsupported(src, dst, *args, **kwargs):
        if str(dst) == str(path):
            raise OSError(errno.EPERM, "controlled unsupported publication")
        return real(src, dst, *args, **kwargs)
    with monkeypatch.context() as patch:
        patch.setattr(installer.os, "link", unsupported)
        with pytest.raises(OSError):
            installer.apply_plan(proposed, ADAPTER)
    assert not path.exists() and not list(path.parent.glob(".agentnexus-stage-*"))
    installer.apply_plan(plan(claude_dir), ADAPTER)
    assert len(load_manifest(claude_dir).files) == 20


def test_lazy_history_includes_pending_changes_without_persisting_them(initialized):
    rule_id = add_rule(initialized)
    store = learning.LearningStore(initialized)
    with pytest.raises(RuntimeError):
        with store.transaction() as book:
            book.disable(rule_id, "temporary")
            assert len(book.snapshots[rule_id]) == 2
            book.rollback(rule_id)
            assert book.get(rule_id)["status"] == learning.ACTIVE
            raise RuntimeError("abort")
    assert len(store.load().snapshots[rule_id]) == 1
    assert store.load().get(rule_id)["status"] == learning.ACTIVE


def test_first_transaction_checkpoints_a_long_legacy_journal(initialized):
    store, rule_id = legacy_history(initialized)
    before = store.journal.read_bytes()
    with store.transaction():
        pass
    first = next(state.iter_journal(store.journal))
    assert first["type"] == "checkpoint"
    assert next(store.dir.glob("learning-*.jsonl")).read_bytes() == before
    assert len(store.load().snapshots[rule_id]) == 3000


def test_large_checkpoint_is_not_rewritten_for_every_small_update(initialized, monkeypatch):
    monkeypatch.setattr(learning, "JOURNAL_ROTATE_BYTES", 1)
    rule_id = add_rule(initialized)
    store = learning.LearningStore(initialized)
    with store.transaction() as book:
        for i in range(200):
            rule = book.get(rule_id)
            book.add_evidence(rule, {"kind": "applied-ok", "task": f"T-{i:04d}"})
            book.save(rule, "applied")
    before = len(list(store.dir.glob("learning-*.jsonl")))
    assert before
    for i in range(10):
        with store.transaction() as book:
            rule = book.get(rule_id)
            rule["note"] = str(i)
            book.save(rule, "note")
    assert len(list(store.dir.glob("learning-*.jsonl"))) == before


def test_parallel_writers_and_rotations_keep_every_fact(initialized, tmp_path):
    add_rule(initialized)
    worker = tmp_path / "learning_worker.py"
    worker.write_text("import sys\nfrom pathlib import Path\nfrom agentnexus import learning\n"
        "learning.JOURNAL_ROTATE_BYTES=500\nproject=Path(sys.argv[1]); who=sys.argv[2]\n"
        "for i in range(5):\n"
        "    with learning.LearningStore(project).transaction() as book:\n"
        "        book.propose(text='Keep registry sorted by stable key',kind='convention',source='user',"
        "files=['mod'+who+'.py'],roles=[],evidence={'kind':'user-terminal','ref':str(i)},root=project)\n",
        encoding="utf-8")
    env = {**os.environ, "PYTHONPATH": str(Path(learning.__file__).resolve().parents[1])}
    processes = [subprocess.Popen([sys.executable, str(worker), str(initialized), str(i)], env=env,
                                 stdout=subprocess.PIPE, stderr=subprocess.PIPE) for i in range(6)]
    try:
        results = [p.communicate(timeout=40) + (p.returncode,) for p in processes]
        assert all(code == 0 for _, _, code in results), results
        store = learning.LearningStore(initialized)
        assert list(store.dir.glob("learning-*.jsonl"))
        rules = store.load().rules
        assert len(rules) == 7
        assert all(len(r["evidence"]) == 5 for r in rules.values() if r["scope"]["files"] != ["ledger.py"])
        report = learning.check(initialized, {})
        assert not report["problems"] and report["records"] == 31
    finally:
        for process in processes:
            if process.poll() is None:
                process.kill()
            process.communicate(timeout=10)


def test_failed_creation_receipt_does_not_adopt_an_identical_user_file(claude_dir, monkeypatch):
    proposed = plan(claude_dir)
    action = next(a for a in proposed.actions if a.kind == installer.CREATE)
    path = claude_dir / action.relpath
    real = installer.save_manifest
    calls = 0
    def interleaved(*args, **kwargs):
        nonlocal calls
        calls += 1
        if calls == 2:
            raise KeyboardInterrupt("stopped before clearing failed intent")
        real(*args, **kwargs)
        if calls == 1:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(action.content, encoding="utf-8")
    with monkeypatch.context() as patch:
        patch.setattr(installer, "save_manifest", interleaved)
        with pytest.raises(KeyboardInterrupt):
            installer.apply_plan(proposed, ADAPTER)
    resumed = plan(claude_dir)
    assert action.relpath in [a.relpath for a in resumed.by_kind(installer.CONFLICT)]
    installer.apply_plan(resumed, ADAPTER)
    installer.apply_plan(installer.plan_uninstall(ADAPTER, claude_dir), ADAPTER)
    assert path.is_file()


@pytest.mark.parametrize("left,right", [("Claude", "claude"), ("CAFÉ", "cafe\u0301")])
def test_install_lock_key_covers_case_and_unicode_aliases(tmp_path, left, right):
    assert installer._target_key(tmp_path / left) == installer._target_key(tmp_path / right)


def test_unknown_future_learning_format_is_rejected(initialized):
    add_rule(initialized)
    store = learning.LearningStore(initialized)
    records, _ = state.read_journal(store.journal)
    record = records[0]
    record["journal_format"] = 99
    record["sha"] = state._record_sha(record)
    store.journal.write_text(json.dumps(record) + "\n", encoding="utf-8")
    with pytest.raises(learning.LearningError, match="unsupported.*format"):
        store.load()
    assert learning.check(initialized, {})["problems"]


def test_last_record_memory_scales_with_the_last_row_not_the_archive_size(tmp_path):
    path = tmp_path / "large-tail.jsonl"
    record = {"seq": 7, "prev": "", "data": {"text": "x" * (5 * 1024 * 1024)}}
    record["sha"] = state._record_sha(record)
    # last_record yalnız kuyruğu doğrular; geçmişin tamamını doctor doğrular.
    with path.open("wb") as handle:
        handle.seek(32 * 1024 * 1024)
        handle.write(b"\n" + json.dumps(record).encode() + b"\n")
    tracemalloc.start()
    try:
        found = state.last_record(path)
        _, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    assert found["seq"] == 7 and len(found["data"]["text"]) == 5 * 1024 * 1024
    assert peak < 48 * 1024 * 1024, peak


def test_interrupted_create_retains_its_inode_receipt_until_commit(claude_dir, monkeypatch):
    proposed = plan(claude_dir)
    original = installer.save_manifest
    calls = 0
    def crash_after_publication(*args, **kwargs):
        nonlocal calls
        calls += 1
        if calls == 2:
            raise KeyboardInterrupt("published but not committed")
        original(*args, **kwargs)
    with monkeypatch.context() as patch:
        patch.setattr(installer, "save_manifest", crash_after_publication)
        with pytest.raises(KeyboardInterrupt):
            installer.apply_plan(proposed, ADAPTER)
    partial = load_manifest(claude_dir)
    relpath = partial.pending[0]
    receipt = partial.pending_identities[relpath]
    stage, destination = claude_dir / receipt["stage"], claude_dir / relpath
    assert stage.samefile(destination)
    prepared_inode = stage.stat().st_ino
    content = destination.read_bytes()
    destination.unlink()
    destination.write_bytes(content)
    assert destination.stat().st_ino != prepared_inode
    resumed = plan(claude_dir)
    assert relpath in [a.relpath for a in resumed.by_kind(installer.CONFLICT)]
    installer.apply_plan(resumed, ADAPTER)
    assert not stage.exists()
    installer.apply_plan(installer.plan_uninstall(ADAPTER, claude_dir), ADAPTER)
    assert destination.read_bytes() == content

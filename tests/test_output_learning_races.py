"""O03/O05: sınırlı çıktı belleği ve kilit altında öğrenme kararları."""
from __future__ import annotations

import json
import os
import subprocess
import sys
import time
import tracemalloc
from contextlib import contextmanager
from pathlib import Path

import pytest

from agentnexus import learning, state, verify
from agentnexus.cli import main
from agentnexus.memory import init_project
from agentnexus.tasks import TaskStore, now_utc

PY = sys.executable


def cli(project, *args):
    return main([*map(str, args), "--project-dir", str(project)])


@pytest.fixture
def active(project, monkeypatch):
    init_project(project)
    monkeypatch.setenv("AGENTNEXUS_SESSION", "race-session")
    with TaskStore(project).transaction() as board:
        task, _ = board.add("learn", agent="developer", files=["ledger.py"], now=now_utc())
        board.start(task.id, session="race-session", now=now_utc())
    return project


def propose(project, text="Keep ledger amounts as integer cents"):
    with learning.LearningStore(project).transaction() as book:
        return book.propose(text=text, kind="convention", source="agent", files=["ledger.py"], roles=[],
                            evidence={"kind": "agent-note", "task": "T-0001"}, root=project)["rule"]["id"]


@pytest.mark.parametrize("mib", [1, 16, 64])
def test_output_allocation_stays_bounded(project, mib):
    command = [PY, "-c", "import os; chunk=b'x'*65536+b'\\n'; "
               f"[os.write(1,chunk) for _ in range({mib}*16)]; print('finished')"]
    tracemalloc.start()
    try:
        evidence = verify.run_verification(command, project, 30)
        _, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    assert evidence["exit_code"] == 0 and evidence["tail"].endswith("finished")
    assert peak < 8 * 1024 * 1024, f"{mib} MiB output used {peak} Python bytes"


def test_output_quota_terminates_instead_of_recording_a_pass(project, monkeypatch):
    monkeypatch.setattr(verify, "MAX_OUTPUT_BYTES", 32768, raising=False)
    with pytest.raises(verify.VerifyError, match="output.*limit"):
        verify.run_verification([PY, "-c", "import os; os.write(1,b'x'*65536)"], project, 10)


def test_oversized_line_and_identifier_are_not_recorded_as_fragments(project):
    evidence = verify.run_verification([PY, "-c", "import os; "
        "os.write(1,b'FAILED '+b'x'*65536+b'\\nFAILED tests/a.py::valid\\n')"], project, 10)
    assert evidence["failing"] == ["tests/a.py::valid"]
    assert "x" * 512 not in evidence["tail"]
    assert evidence["output_limited"] is True


def test_parallel_agent_notes_cannot_exceed_task_quota(active, tmp_path):
    ready = tmp_path / "ready"
    ready.mkdir()
    worker = tmp_path / "note_worker.py"
    worker.write_text(
        "import sys\nfrom pathlib import Path\nfrom contextlib import contextmanager\n"
        "from agentnexus.learning import LearningStore\nfrom agentnexus.cli import main\n"
        "project, ready, index = sys.argv[1:]\noriginal = LearningStore.transaction\n"
        "@contextmanager\ndef synchronized(self, timeout=90):\n"
        "    (Path(ready)/index).write_text('ready')\n"
        "    with original(self, timeout=90) as book:\n        yield book\n"
        "LearningStore.transaction = synchronized\n"
        "word = chr(97+int(index))*3\n"
        "raise SystemExit(main(['learn','note','--task','T-0001','--project-dir',project,'--text',"
        "f'Preserve data{word} order{word} index{word}']))\n", encoding="utf-8")
    env = {**os.environ, "PYTHONPATH": str(Path(learning.__file__).resolve().parents[1])}
    processes = []
    try:
        with state.project_lock(active):
            processes = [subprocess.Popen([PY, str(worker), str(active), str(ready), str(i)], env=env,
                                          stdout=subprocess.PIPE, stderr=subprocess.PIPE) for i in range(20)]
            deadline = time.monotonic() + 45
            while len(list(ready.iterdir())) < 20 and time.monotonic() < deadline:
                time.sleep(.02)
            assert len(list(ready.iterdir())) == 20
        results = [p.communicate(timeout=90) + (p.returncode,) for p in processes]
        assert sum(code == 0 for _, _, code in results) == learning.MAX_NOTES_PER_TASK, results
        assert all(code in (0, 1) for _, _, code in results)
        store = learning.LearningStore(active)
        assert len(store.load().rules) == learning.MAX_NOTES_PER_TASK
        records, good = state.read_journal(store.journal)
        assert len(records) == learning.MAX_NOTES_PER_TASK and good == store.journal.stat().st_size
    finally:
        for process in processes:
            if process.poll() is None:
                process.kill()
            process.communicate(timeout=10)


@pytest.mark.parametrize("change", ["recover", "scope"])
def test_agent_note_uses_task_state_inside_the_learning_transaction(active, monkeypatch, change):
    original = learning.LearningStore.transaction
    @contextmanager
    def interleaved(store, timeout=10):
        with TaskStore(active).transaction() as board:
            if change == "recover":
                board.recover(["T-0001"], session="race-session", now=now_utc())
            else:
                board.add_scope("T-0001", ["invoice.py"], now_utc(), session="race-session")
        with original(store, timeout) as book:
            yield book
    monkeypatch.setattr(learning.LearningStore, "transaction", interleaved)
    code = cli(active, "learn", "note", "--task", "T-0001", "--text", "Keep ledger amounts as integer cents")
    rules = learning.LearningStore(active).load().rules
    if change == "recover":
        assert code == 1 and not rules
    else:
        assert code == 0
        assert next(iter(rules.values()))["scope"]["files"] == ["ledger.py", "invoice.py"]


@pytest.mark.parametrize("change", ["text", "files", "roles", "disable", "evidence", "dependencies"])
def test_approval_cannot_activate_a_rule_changed_during_the_prompt(active, monkeypatch, capsys, change):
    rule_id = propose(active)
    monkeypatch.setattr("agentnexus.cli_tasks._is_interactive", lambda: True)
    def answer(prompt):
        if change == "dependencies":
            (active / "requirements.txt").write_text("example==2\n", encoding="utf-8")
        else:
            with learning.LearningStore(active).transaction() as book:
                rule = book.get(rule_id)
                if change == "text":
                    rule["text"] = "Keep invoice values as decimal strings"
                elif change in ("files", "roles"):
                    rule["scope"][change] = ["invoice.py"] if change == "files" else ["security"]
                elif change == "disable":
                    book.disable(rule_id, "withdrawn")
                else:
                    book.add_evidence(rule, {"kind": "agent-note", "task": "T-0002"})
                book.save(rule, "concurrent-update")
        return rule_id
    monkeypatch.setattr("builtins.input", answer)
    assert cli(active, "learn", "approve", rule_id) == 1
    assert "changed" in capsys.readouterr().err
    current = learning.LearningStore(active).load().get(rule_id)
    assert not current["approved"] and current["status"] != learning.ACTIVE


def test_unrelated_rule_does_not_invalidate_the_reviewed_approval(active, monkeypatch):
    rule_id = propose(active)
    monkeypatch.setattr("agentnexus.cli_tasks._is_interactive", lambda: True)
    def answer(prompt):
        propose(active, "Display stellar coordinates with celestial precision")
        return rule_id.lower()
    monkeypatch.setattr("builtins.input", answer)
    assert cli(active, "learn", "approve", rule_id) == 0
    assert learning.LearningStore(active).load().get(rule_id)["status"] == learning.ACTIVE


@pytest.mark.parametrize("chunk", [1, 7, 8192])
def test_stream_boundaries_preserve_utf8_crlf_failures_and_private_key_redaction(project, monkeypatch, chunk):
    monkeypatch.setattr(verify, "READ_BYTES", chunk, raising=False)
    body = "SENSITIVE_PEM_BODY" * 4
    text = ("FAILED tests/şema.py::test_öğe\r\n-----BEGIN RSA PRIVATE KEY-----\r\n" + body +
            "\r\n-----END RSA PRIVATE KEY-----\r\nnormal şema ✓\r\n")
    monkeypatch.setenv("OUTPUT_FIXTURE", text)
    evidence = verify.run_verification([PY, "-c", "import os; os.write(1,os.environ['OUTPUT_FIXTURE'].encode())"],
                                       project, 10)
    assert evidence["failing"] == ["tests/şema.py::test_öğe"]
    assert "normal şema ✓" in evidence["tail"] and body not in json.dumps(evidence)
    assert "REDACTED" in evidence["tail"]


@pytest.mark.parametrize("prefix", ["password=\n", "api_key\n=\n", "Authorization: Bearer\n"])
def test_multiline_credential_prefix_is_masked_before_truncation(project, monkeypatch, prefix):
    monkeypatch.setenv("OUTPUT_FIXTURE", prefix + "sensitive_value_to_omit\nnormal output\n")
    evidence = verify.run_verification([PY, "-c", "import os; os.write(1,os.environ['OUTPUT_FIXTURE'].encode())"],
                                       project, 10)
    assert "sensitive_value_to_omit" not in evidence["tail"]
    assert "normal output" in evidence["tail"]


@pytest.mark.parametrize("prefix", ["-----BEGIN PRIVATE KEY-----\n", "password=\n", "api_key\n"])
def test_secret_continuing_from_stdout_into_stderr_is_not_exposed(project, monkeypatch, prefix):
    monkeypatch.setenv("STDOUT_FIXTURE", prefix)
    monkeypatch.setenv("STDERR_FIXTURE", ("=\n" if prefix == "api_key\n" else "") +
                       "sensitive_value_to_omit\n-----END PRIVATE KEY-----\n")
    evidence = verify.run_verification([PY, "-c", "import os; "
        "os.write(1,os.environ['STDOUT_FIXTURE'].encode()); os.write(2,os.environ['STDERR_FIXTURE'].encode())"],
        project, 10)
    assert "sensitive_value_to_omit" not in evidence["tail"]


def test_output_quota_is_shared_by_stdout_and_stderr(project, monkeypatch):
    monkeypatch.setattr(verify, "MAX_OUTPUT_BYTES", 32768, raising=False)
    with pytest.raises(verify.VerifyError, match="output.*limit"):
        verify.run_verification([PY, "-c", "import os; os.write(1,b'x'*20000); os.write(2,b'y'*20000)"],
                                project, 10)


def test_both_pipes_drain_without_deadlock_and_keep_failure_order(project):
    evidence = verify.run_verification([PY, "-c", "import os; "
        "os.write(1,b'FAILED tests/first.py::one\\n'+b'normal\\n'*50000); "
        "os.write(2,b'FAILED tests/second.py::two\\n'+b'error output\\n'*50000)"], project, 15)
    assert evidence["exit_code"] == 0
    assert evidence["failing"] == ["tests/first.py::one", "tests/second.py::two"]
    assert len(evidence["tail"]) <= verify.TAIL_CHARS


def test_giant_key_line_does_not_leave_body_after_the_line_limit(project):
    # Aynı büyük veriyi çocuk süreçte üret; Windows ortam değişkeni sınırına takılmasın.
    script = project / "output_fixture.py"
    script.write_text("import os; os.write(1,b'x'*32768+"
        "b'-----BEGIN PRIVATE KEY-----\\n'+b'SENSITIVE_BODY\\n'*2000+"
        "b'-----END PRIVATE KEY-----\\nFAILED tests/valid.py::one\\n')", encoding="utf-8")
    evidence = verify.run_verification([PY, str(script)], project, 10)
    assert "SENSITIVE_BODY" not in json.dumps(evidence)
    assert evidence["failing"] == ["tests/valid.py::one"]


def test_repeated_lines_use_constant_redaction_work(monkeypatch):
    capture = verify._OutputCapture()
    original = capture._redact_line
    calls = []
    def counted(raw):
        calls.append(raw)
        return original(raw)
    monkeypatch.setattr(capture, "_redact_line", counted)
    capture.feed("same output\n" * 10000 + "FAILED tests/final.py::one\n", final=True)
    assert len(calls) <= 6
    assert capture.failing == ["tests/final.py::one"]
    assert capture.tail() == "\n".join(["same output"] * 19 + ["FAILED tests/final.py::one"])


@pytest.mark.parametrize("text", [
    "same output\n" * 1000 + "FAILED tests/end.py::one\n",
    "api_token\n" + "\n" * 30 + "=\n=\nprivate_value\nprivate_value\n",
    "api_token=\n" + "\n" * 30 + "hidden_value\n" * 30,
    "x" * 20000 + "\n" + ("y" * 20000 + "\n") * 3,
    "-----BEGIN PRIVATE KEY-----\n" + "PRIVATE_BODY\n" * 50 + "-----END PRIVATE KEY-----\n",
    "".join(f"FAILED tests/a.py::case_{i}\n" for i in range(50)) + "FAILED tests/a.py::case_49\n" * 30,
], ids=["repeated", "separator-context", "pending-value", "oversized", "pem", "failure-limit"])
def test_repeated_line_batch_matches_incremental_secret_context(text):
    batch, incremental = verify._OutputCapture(), verify._OutputCapture()
    batch.feed(text, final=True)
    for line in text.splitlines(keepends=True):
        incremental.feed(line)
    incremental.feed("", final=True)
    assert batch.tail() == incremental.tail()
    assert batch.failing == incremental.failing
    assert batch.pending_secret == incremental.pending_secret
    assert batch.limited == incremental.limited
    assert batch.leading_separator == incremental.leading_separator


def test_many_failure_ids_remain_bounded_and_unique(project):
    evidence = verify.run_verification([PY, "-c", "for i in range(200): print(f'FAILED tests/a.py::case_{i}')"],
                                       project, 10)
    assert evidence["failing"] == [f"tests/a.py::case_{i}" for i in range(verify.MAX_FAILING)]
    assert len(evidence["tail"]) <= verify.TAIL_CHARS


def test_conflict_partner_changed_during_approval_requires_new_review(active, monkeypatch):
    target = propose(active, "Call refresh_values with a timeout in ledger.py")
    partner = propose(active, "Never call refresh_values with a timeout in ledger.py")
    assert partner in learning.LearningStore(active).load().get(target)["conflicts_with"]
    monkeypatch.setattr("agentnexus.cli_tasks._is_interactive", lambda: True)
    def answer(prompt):
        with learning.LearningStore(active).transaction() as book:
            other = book.get(partner)
            other["text"] = "Never use the previous cache without invalidation"
            book.save(other, "concurrent-update")
        return target
    monkeypatch.setattr("builtins.input", answer)
    assert cli(active, "learn", "approve", target) == 1
    assert learning.LearningStore(active).load().get(partner)["status"] != learning.ARCHIVED


def test_long_failure_name_is_omitted_instead_of_truncated_to_a_different_test(project):
    evidence = verify.run_verification([PY, "-c", "print('FAILED '+('a'*2000)); print('FAILED real::test')"],
                                       project, 10)
    assert evidence["failing"] == ["real::test"]
    assert evidence["output_limited"] is True


def test_invalid_utf8_is_replaced_without_losing_valid_multibyte_text(project, monkeypatch):
    monkeypatch.setattr(verify, "READ_BYTES", 1, raising=False)
    evidence = verify.run_verification([PY, "-c", "import os; os.write(1,b'\\xff'+bytes([195,167])+b'\\r\\n')"],
                                       project, 10)
    assert evidence["tail"] == "\ufffdç"


def test_public_pem_block_is_not_mistaken_for_a_private_key(project, monkeypatch):
    monkeypatch.setattr(verify, "READ_BYTES", 7, raising=False)
    monkeypatch.setenv("OUTPUT_FIXTURE", "-----BEGIN CERTIFICATE-----\nPUBLIC_BODY\n-----END CERTIFICATE-----\n")
    evidence = verify.run_verification([PY, "-c", "import os; os.write(1,os.environ['OUTPUT_FIXTURE'].encode())"],
                                       project, 10)
    assert "PUBLIC_BODY" in evidence["tail"]


@pytest.mark.parametrize("mib", [1, 16])
def test_output_memory_with_many_short_lines_is_bounded(project, mib):
    command = [PY, "-c", "import os; chunk=b'line\\n'*13000; "
               f"[os.write(2,chunk) for _ in range({mib}*16)]; print('FAILED final::test')"]
    tracemalloc.start()
    try:
        evidence = verify.run_verification(command, project, 30)
        _, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    assert peak < 8 * 1024 * 1024 and evidence["failing"] == ["final::test"]


def test_output_limit_stops_the_process_before_it_can_keep_working(project, monkeypatch):
    monkeypatch.setattr(verify, "MAX_OUTPUT_BYTES", 32768, raising=False)
    marker = project / "survived.txt"
    script = project / "flood.py"
    script.write_text("import os,time\nfrom pathlib import Path\nos.write(1,b'x'*65536)\n"
                      "time.sleep(.5)\nPath('survived.txt').write_text('survived')\n", encoding="utf-8")
    with pytest.raises(verify.VerifyError, match="output.*limit"):
        verify.run_verification([PY, str(script)], project, 10)
    time.sleep(.7)
    assert not marker.exists()


def test_reader_error_is_fail_closed_and_stops_the_process(project, monkeypatch):
    marker = project / "survived.txt"
    script = project / "reader_error.py"
    script.write_text("import os,time\nfrom pathlib import Path\nos.write(1,b'line\\n')\n"
                      "time.sleep(.5)\nPath('survived.txt').write_text('survived')\n", encoding="utf-8")
    def fail_read(*args, **kwargs):
        raise OSError("controlled reader failure")
    monkeypatch.setattr(verify._OutputCapture, "feed", fail_read)
    with pytest.raises(verify.VerifyError, match="could not read verification output"):
        verify.run_verification([PY, str(script)], project, 10)
    time.sleep(.7)
    assert not marker.exists()


def test_cli_output_limit_never_records_a_passing_test(active, monkeypatch, capsys):
    monkeypatch.setattr(verify, "MAX_OUTPUT_BYTES", 32768, raising=False)
    assert main(["task", "verify", "T-0001", "--project-dir", str(active), "--",
                 PY, "-c", "import os; os.write(1,b'x'*65536)"]) == 1
    assert "output limit" in capsys.readouterr().out
    assert not TaskStore(active).load().get("T-0001").evidence


def test_combined_failure_limit_is_visible_in_evidence(project):
    evidence = verify.run_verification([PY, "-c", "import sys; "
        "[print(f'FAILED first::{i}') for i in range(30)]; "
        "[print(f'FAILED second::{i}',file=sys.stderr) for i in range(30)]"], project, 10)
    assert len(evidence["failing"]) == verify.MAX_FAILING and evidence["output_limited"] is True


def test_line_cache_includes_the_pending_secret_context(project, monkeypatch):
    monkeypatch.setenv("OUTPUT_FIXTURE", "Bearer\nBearer\nsensitive_value\n")
    evidence = verify.run_verification([PY, "-c", "import os; os.write(1,os.environ['OUTPUT_FIXTURE'].encode())"],
                                       project, 10)
    assert evidence["tail"].splitlines() == ["Bearer", "[REDACTED]", "[REDACTED]"]

"""Claude Code hook işleyicileri (`agentnexus hook …`).

Bu modül bilerek HAFİFTİR: Claude Code her korunan araç çağrısında ayrı bir süreç
başlatır, bu yüzden yalnız gerçekten gereken modüller — ve çoğu işlev içinde,
gerektiği anda — içe aktarılır. `agentnexus.entry` hook çağrılarını tam komut
satırı ayrıştırıcısını kurmadan doğrudan buraya yönlendirir.
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

EXIT_OK = 0
HOOK_COMMANDS = ("post-agent", "subagent-stop", "guard-bash", "guard-write", "guard-read", "guard-skill", "stop-failure")
GUARD_ROLES = ("orchestrator", "writer", "session")


class _Lazy:
    """İlk kullanımda içe aktarılan adlar (hook süreci yalnız kullandığını yükler)."""

    def __getattr__(self, name: str):
        if name in ("Denied", "check_bash", "check_write", "check_session_write"):
            from agentnexus import guards
            value = getattr(guards, name)
        elif name in ("TaskStore", "TaskError"):
            from agentnexus import tasks
            value = getattr(tasks, name)
        elif name == "find_project_root":
            from agentnexus.detect import find_project_root as value
        elif name == "metrics":
            from agentnexus import metrics as value
        else:
            raise AttributeError(name)
        setattr(self, name, value)
        return value


_L = _Lazy()


def claude_home(explicit: Path | None = None) -> Path:
    if explicit is not None:
        return explicit.expanduser()
    env = os.environ.get("CLAUDE_CONFIG_DIR")
    return Path(env).expanduser() if env else Path.home() / ".claude"



def run(argv: list[str]) -> int:
    """`agentnexus hook <komut> [rol]` — ayrıştırıcı kurmadan."""
    if not argv or argv[0] not in HOOK_COMMANDS:
        print("agentnexus hook: expected one of: " + ", ".join(HOOK_COMMANDS), file=sys.stderr)
        return 2
    cmd = argv[0]
    if cmd == "guard-bash":
        if len(argv) != 2 or argv[1] not in GUARD_ROLES:
            print("agentnexus hook guard-bash: expected a role: " + ", ".join(GUARD_ROLES), file=sys.stderr)
            return 2
        return _hook_guard_bash(argv[1])
    if cmd == "guard-write":
        if len(argv) > 2 or (len(argv) == 2 and argv[1] not in ("writer", "session")):
            print("agentnexus hook guard-write: expected writer or session", file=sys.stderr)
            return EXIT_BLOCK
        return _hook_guard_write(argv[1] if len(argv) == 2 else "writer")
    if cmd == "guard-skill" and len(argv) != 1:
        return EXIT_BLOCK
    if cmd == "stop-failure" and len(argv) != 2:
        print("agentnexus hook stop-failure: expected a category", file=sys.stderr)
        return 2
    return _dispatch(cmd, argv[1] if len(argv) > 1 else None)


EXIT_BLOCK = 2  # Claude Code: PreToolUse hook'u 2 ile çıkarsa araç çağrısı engellenir


def _read_hook_input(limit: int = 5_000_000) -> dict:
    """Hook JSON'unu stdin'den UTF-8 olarak okur.

    Metin modunda okumak Windows'ta yerel kod sayfasını kullanır ve ASCII dışı
    yol içeren girdiyi bozar; bu yüzden baytlar okunup UTF-8 çözülür.
    """
    stream = getattr(sys.stdin, "buffer", None)
    raw = stream.read(limit) if stream is not None else sys.stdin.read(limit)
    text = raw.decode("utf-8", errors="replace") if isinstance(raw, bytes) else raw
    data = json.loads(text) if text.strip() else {}
    return data if isinstance(data, dict) else {}


def cmd_hook(args) -> int:
    cmd = args.hook_command
    if cmd == "guard-bash":
        return _hook_guard_bash(args.role)
    if cmd == "guard-write":
        return _hook_guard_write(getattr(args, "role", "writer"))
    return _dispatch(cmd, getattr(args, "category", None))


def _dispatch(cmd: str, category: str | None) -> int:
    if cmd == "guard-skill":
        return _hook_guard_skill()
    if cmd == "guard-write":
        return _hook_guard_write()
    if cmd == "guard-read":
        return _hook_guard_read()
    # Aşağıdaki işleyiciler gözlem amaçlıdır: asla engellemez, her zaman 0 döner.
    try:
        data = _read_hook_input()
        if cmd == "post-agent":
            _post_agent(data)
        elif cmd == "stop-failure":
            _stop_failure(data, category or "unknown")
        else:
            _subagent_stop(data)
    except Exception as exc:  # noqa: BLE001 - gözlem hook'u oturumu asla bozmamalı
        print(f"agentnexus hook: {exc}", file=sys.stderr)
    return EXIT_OK


_KEEP_ALIVE_EVERY = 300  # saniye
GUARD_STATE_NAME = "guard-state.json"


def guard_state_path(root: Path) -> Path:
    from agentnexus import state
    return state.state_dir(root) / GUARD_STATE_NAME

# İz her koruyucu çağrısında (saniyede en fazla bir kez) tazelenir. Daha seyrek
# tazelemek, önceki görevin izinden hemen sonra başlayan görevde "hook gözlenmedi"
# yanlış sonucunu veriyordu (canlı doğrulamada görüldü).
_GUARD_MARK_EVERY = 1  # saniye


def mark_guard(root: Path | None, session_id, kind: str, agent_type=None, effort=None) -> None:
    """Koruyucu hook'un bu oturumda GERÇEKTEN çalıştığının izi.

    Claude Code ajan hook'larını her kipte çalıştırmaz; AgentNexus bunu ancak
    hook çalıştığında bıraktığı bu izden bilebilir. `task complete` izi arar:
    yoksa zorlama yapılmamış demektir ve bu sessizce geçilmez.
    En iyi çaba: hata araç çağrısını etkilemez.
    """
    if root is None or not isinstance(session_id, str) or not session_id:
        return
    try:
        from agentnexus.fsutil import atomic_write_text, file_lock
        from agentnexus.tasks import iso, now_utc, parse_iso
        path = guard_state_path(root)
        path.parent.mkdir(parents=True, exist_ok=True)
        now = now_utc()
        state: dict = {}
        if path.is_file():
            loaded = json.loads(path.read_text(encoding="utf-8"))
            state = loaded if isinstance(loaded, dict) else {}
        sessions = state.setdefault("sessions", {})
        entry = sessions.get(session_id) if isinstance(sessions.get(session_id), dict) else None
        label = f"{kind}:{agent_type}" if isinstance(agent_type, str) else kind
        if entry and label in entry.get("seen", []) and \
                (now - parse_iso(entry["last"])).total_seconds() < _GUARD_MARK_EVERY:
            return
        with file_lock(path.parent / "guard.lock", timeout=1.0):
            if path.is_file():
                loaded = json.loads(path.read_text(encoding="utf-8"))
                state = loaded if isinstance(loaded, dict) else {}
            sessions = state.setdefault("sessions", {})
            entry = sessions.get(session_id) if isinstance(sessions.get(session_id), dict) else {"first": iso(now),
                                                                                              "seen": []}
            entry["last"] = iso(now)
            if label not in entry["seen"]:
                entry["seen"] = (entry["seen"] + [label])[-40:]
            # Etiket başına son zaman: hangi AJANIN korunduğu ayrı ayrı bilinir (ana oturum
            # becerisinin hook'u, ajanların hook'u çalışmış sayılmaz).
            labels = entry.get("labels") if isinstance(entry.get("labels"), dict) else {}
            labels[label] = iso(now)
            entry["labels"] = dict(sorted(labels.items(), key=lambda kv: kv[1])[-40:])
            level = effort.get("level") if isinstance(effort, dict) else effort
            if isinstance(level, str) and isinstance(agent_type, str):
                efforts = entry.get("effort") if isinstance(entry.get("effort"), dict) else {}
                efforts[agent_type] = level[:16]
                entry["effort"] = efforts
            sessions[session_id] = entry
            for old in sorted(sessions, key=lambda k: sessions[k].get("last", ""))[:-50]:
                del sessions[old]  # en fazla 50 oturum tut
            atomic_write_text(path, json.dumps(state, indent=1) + "\n")
    except Exception:  # noqa: BLE001
        return


def guards_observed(root: Path, session: str | None, since: str | None) -> bool:
    """Bu oturumda, `since` anından beri bir AJAN koruyucu hook'u çalıştı mı?

    Yalnız ana oturum becerisinin hook'u (`…-session`, ajan türü yok) yeterli
    sayılmaz: o, yazan ajanların kapsam/komut kısıtlarının uygulandığını göstermez.
    """
    if not session:
        return False
    try:
        state = json.loads(guard_state_path(root).read_text(encoding="utf-8"))
        entry = state["sessions"][session]
        labels = entry.get("labels")
        if isinstance(labels, dict):
            return any(":" in label and (since is None or at >= since) for label, at in labels.items())
        return bool(entry.get("last")) and (since is None or entry["last"] >= since)  # v0.2.x izi
    except (OSError, ValueError, KeyError, TypeError):
        return False


def _keep_alive(root: Path | None, session_id) -> None:
    """Bir ajanın araç çağrısı canlılık kanıtıdır: o oturumun aktif görevlerinin
    nabzını (en fazla 5 dakikada bir) tazeler. Böylece nabız atamayan (Bash'i
    olmayan) ya da atmayı unutan ajanların görevi "kesintiye uğramış" görünmez.
    En iyi çaba: hiçbir hata araç çağrısını etkilemez.
    """
    if root is None or not isinstance(session_id, str) or not session_id:
        return
    try:
        from agentnexus.tasks import now_utc, parse_iso
        store = _L.TaskStore(root, lock_timeout=1.0)
        now = now_utc()
        due = [t.id for t in store.load().active()
               if t.session == session_id
               and (not t.heartbeat_at or (now - parse_iso(t.heartbeat_at)).total_seconds() > _KEEP_ALIVE_EVERY)]
        if not due:
            return
        with store.transaction() as board:
            for task_id in due:
                task = board.tasks.get(task_id)
                if task is not None and task.session == session_id:
                    board._touch(task, now)
    except Exception:  # noqa: BLE001
        return


# --- çalışma alanı ve ajan sahipliği (hook tarafı) --------------------------------

def _hook_json(updated_input: dict, allow: bool = False) -> None:
    """Araç girdisini yeniden yazar. `allow`: çağrıyı ayrıca otomatik onaylar (yalnız orkestratörün
    izin listesinden geçmiş komutları için). İzin kararı verilmezse kullanıcının normal izin akışı sürer."""
    out: dict = {"hookEventName": "PreToolUse", "updatedInput": updated_input}
    if allow:
        out["permissionDecision"] = "allow"
    print(json.dumps({"hookSpecificOutput": out}))


def _workspace_of_path(root: Path, target: Path) -> tuple[str, Path] | None:
    """Hedef bir görev çalışma alanının içindeyse (görev adı, çalışma alanı kökü)."""
    from agentnexus import state
    base = (root / ".agentnexus" / state.WORKTREES_DIRNAME).resolve()
    try:
        rel = target.resolve().relative_to(base)
    except ValueError:
        return None
    if not rel.parts:
        return None
    return rel.parts[0], base / rel.parts[0]


def _ws(task) -> Path | None:
    ws = task.workspace
    if isinstance(ws, dict) and ws.get("mode") == "worktree" and ws.get("path") and not ws.get("removed"):
        return Path(ws["path"])
    return None


def _role(agent_type) -> str | None:
    return agent_type.removeprefix("nexus-") if isinstance(agent_type, str) else None


def _agent_task(root: Path, data: dict, target: Path | None = None, claim: bool = True):
    """Bu araç çağrısını yapan ajanın görevi (yoksa None) — gerekirse görevi ajana bağlar.

    Sıra: (1) hedef yol bir görev çalışma alanındaysa o görev; (2) ajanın bu turda
    zaten üstlendiği görev; (3) oturumda, rolüne uygun ve henüz üstlenilmemiş TEK
    görev. Belirsizse (ör. aynı role iki paralel görev) None döner: ilk yola özgü
    çağrı belirler. Başka bir ajan örneğinin görevi `_L.Denied` verir.
    """
    agent_id, session = data.get("agent_id"), data.get("session_id")
    if not isinstance(agent_id, str) or not agent_id:
        return None  # ana oturum ya da kimlik vermeyen ortam: v0.2.x oturum kuralı geçerli
    store = _L.TaskStore(root, lock_timeout=2.0)
    board = store.load()
    mine = [t for t in board.active() if t.writes and (not session or t.session in (None, session))]
    chosen = None
    hit = _workspace_of_path(root, target) if target is not None else None
    if hit is not None:
        chosen = next((t for t in mine if t.id == hit[0]), None)
        if chosen is None:
            raise _L.Denied(f"{hit[1]} is not the workspace of a task that is active in this session")
        held = [t for t in board.claimed_by(agent_id) if t.id != chosen.id]
        if held and (board.current_claim(chosen) or {}).get("agent_id") != agent_id:
            # Bir ajan örneği bir turda tek görev yürütür: başka bir görevin çalışma alanına
            # yazarak onu da üstlenemez (o görevin asıl ajanını dışarıda bırakırdı).
            raise _L.Denied(f"{hit[1]} is the workspace of {chosen.id}, but you are working on {held[0].id}; "
                            "stay in your own task workspace")
    if chosen is None:
        held = board.claimed_by(agent_id)
        if len(held) == 1:
            return held[0]
        if not held:
            role = _role(data.get("agent_type"))
            free = [t for t in mine if board.current_claim(t) is None
                    and (t.agent == role or (t.attempts and t.attempts[-1].get("agent") == role))]
            if len(free) == 1:
                chosen = free[0]
    if chosen is None:
        return None
    current = board.current_claim(chosen)
    if current is not None and current.get("agent_id") == agent_id:
        return chosen
    if not claim and current is None:
        return chosen
    from agentnexus.tasks import now_utc
    try:
        with store.transaction(f"claim {chosen.id}") as locked:
            task, _ = locked.claim(chosen.id, agent_id=agent_id, agent_type=data.get("agent_type"),
                                   session=session, now=now_utc())
    except _L.TaskError as exc:
        raise _L.Denied(str(exc)) from exc
    return task


def _hook_guard_bash(role: str) -> int:
    try:
        data = _read_hook_input()
        tool_input = data.get("tool_input") or {}
        command = tool_input.get("command")
        if not isinstance(command, str):
            return EXIT_OK
        cwd = Path(data["cwd"]) if isinstance(data.get("cwd"), str) else None
        root = _L.find_project_root(cwd) if cwd is not None else None
        _keep_alive(root, data.get("session_id"))
        mark_guard(root, data.get("session_id"), f"bash-{role}", data.get("agent_type"), data.get("effort"))
        if role == "session":
            _L.check_bash(role, command, cwd, root)
            if not data.get("agent_id") and "learn" in command and "note" in command:
                # Kullanıcı düzeltmesini yalnız ANA oturum kaydedebilir. Alt ajanların hook girdisinde
                # `agent_id` bulunur; bulunmuyorsa çağrı ana oturumdandır ve CLI'ye bu imle bildirilir.
                from agentnexus.guards import _agentnexus_calls, _segments_of
                segments = _segments_of(command)
                calls = _agentnexus_calls(command)
                # İm yalnız TEK BAŞINA yazılmış `agentnexus learn note` çağrısına verilir; zincirlenmiş
                # başka bir komut (ör. projenin test betiği) imi devralamaz.
                if len(segments) == 1 and len(calls) == 1 and segments[0][0] == "agentnexus" \
                        and "learn" in calls[0] and "note" in calls[0][calls[0].index("learn"):]:
                    _hook_json({**tool_input, "command": f"AGENTNEXUS_MAIN_SESSION=1 {command.lstrip()}"})
            return EXIT_OK
        if role == "orchestrator":
            _L.check_bash(role, command, cwd, root)
            agent_id = data.get("agent_id")
            if isinstance(agent_id, str) and agent_id and "agentnexus" in command:
                # Kimlik hook girdisinden gelir; CLI günlüğe "kim yaptı"yı böyle yazar.
                import shlex

                from agentnexus.guards import _segments
                prefix = f"export AGENTNEXUS_AGENT_ID={shlex.quote(agent_id)}"
                if isinstance(data.get("agent_type"), str):
                    prefix += f" AGENTNEXUS_AGENT_TYPE={shlex.quote(data['agent_type'])}"
                # Yalnız `agentnexus` (ve zararsız `echo`/`true`) içeren komut ayrıca onay istemeden
                # çalışır. İçinde `cat`, `git` gibi başka bir komut varsa kullanıcının normal izin
                # akışı korunur: hook, dosya okuma iznini kullanıcı yerine vermez.
                only_cli = all(words[0] in ("agentnexus", "echo", "true") for words in _segments(command))
                _hook_json({**tool_input, "command": f"{prefix}; {command}"}, allow=only_cli)
            return EXIT_OK
        # Yazan ajan: önce genel yasaklar, sonra (varsa) görev çalışma alanı.
        task = None
        workspace = None
        if root is not None:
            import re
            import shlex
            lead = re.match(r"\s*cd\s+(\"[^\"]+\"|'[^']+'|\S+)\s*(?:&&|;)", command)
            target = None
            if lead:
                raw = lead.group(1).strip("\"'")
                target = Path(raw) if Path(raw).is_absolute() else (cwd / raw if cwd else None)
            try:
                task = _agent_task(root, data, target)
            except (OSError, ValueError, _L.TaskError) as exc:
                print(f"agentnexus hook: task store unreadable ({exc}); workspace not enforced", file=sys.stderr)
            workspace = _ws(task) if task is not None else None
        _L.check_bash(role, command, cwd, root, in_workspace=workspace is not None)
        rewritten = command
        if workspace is not None and workspace.is_dir():
            stripped = command.lstrip()
            inside = False
            if lead and target is not None:
                try:
                    target.resolve().relative_to(workspace.resolve())
                    inside = True
                except ValueError:
                    inside = False
            if not inside and not stripped.startswith("agentnexus "):
                # Komut görevin çalışma alanında koşar; kullanıcının izin akışı değişmez.
                rewritten = f"cd {shlex.quote(str(workspace))} && {command}"
        agent_id = data.get("agent_id")
        from agentnexus.guards import _agentnexus_calls, mentions_cli
        if isinstance(agent_id, str) and agent_id and (mentions_cli(command) or _agentnexus_calls(command)):
            # CLI çağrıyı bir ALT AJANIN yaptığını bilir (ör. kullanıcı düzeltmesi kaydını reddeder).
            import shlex as _shlex
            prefix = f"export AGENTNEXUS_AGENT_ID={_shlex.quote(agent_id)}"
            if isinstance(data.get("agent_type"), str):
                prefix += f" AGENTNEXUS_AGENT_TYPE={_shlex.quote(data['agent_type'])}"
            rewritten = f"{prefix}; {rewritten}"
        if rewritten != command:
            _hook_json({**tool_input, "command": rewritten})
    except _L.Denied as exc:
        print(f"AgentNexus guard ({role}): {exc}", file=sys.stderr)
        return EXIT_BLOCK
    except Exception as exc:  # noqa: BLE001
        if role == "orchestrator":
            # İzin listesi: denetlenemeyen komut çalıştırılmaz (kapalı-başarısız).
            print(f"AgentNexus guard (orchestrator): could not check the command ({exc}); blocked",
                  file=sys.stderr)
            return EXIT_BLOCK
        print(f"agentnexus hook: {exc}", file=sys.stderr)
    return EXIT_OK


def _hook_guard_write(mode: str = "writer") -> int:
    try:
        data = _read_hook_input()
        tool_input = data.get("tool_input") or {}
        file_path = tool_input.get("file_path") or tool_input.get("notebook_path")
        cwd = data.get("cwd")
        if not isinstance(file_path, str) or not isinstance(cwd, str):
            return EXIT_OK
        # Proje kökü: oturumun cwd'sinden, bulunamazsa HEDEF dosyanın konumundan aranır
        # (oturum proje kökünün üstünde bir dizinde açılmış olabilir).
        raw_target = Path(file_path)
        target = raw_target if raw_target.is_absolute() else Path(cwd) / raw_target
        root = _L.find_project_root(Path(cwd)) or _L.find_project_root(target.parent)
        # Oturum becerisinin hook'u alt ajanlarda da çalışabilir. Ajan metadata'sı
        # varsa, boş/bozuk olsa bile ana oturum iznine düşürme.
        if mode == "session" and all(data.get(key) is None for key in ("agent_id", "agent_type")):
            mark_guard(root, data.get("session_id"), "write-session")
            _L.check_session_write(file_path, Path(cwd), root, claude_home(),
                                   data.get("transcript_path"), data.get("session_id"))
            return EXIT_OK
        scopes: list[str] | None = None
        workspace_root: Path | None = None
        redirect: str | None = None
        if root is not None:
            _keep_alive(root, data.get("session_id"))
            mark_guard(root, data.get("session_id"), "write", data.get("agent_type"))
            try:
                hit = _workspace_of_path(root, target)
                if hit is not None and hit[0].startswith("_"):
                    raise _L.Denied("that directory is AgentNexus's own integration checkout; work in your task "
                                 "workspace")
                task = _agent_task(root, data, target)
                active = [t for t in _L.TaskStore(root).load().active() if t.writes]
                # Hook girdisi oturumu söyler: başka bir terminalin (oturumun) görev kapsamı bu
                # ajana yazma izni vermez. Oturuma ait görev bulunamazsa tüm aktif görevlere düşülür.
                session_id = data.get("session_id")
                mine = [t for t in active if session_id and t.session == session_id] or active
                if hit is not None:
                    owner = next((t for t in mine if t.id == hit[0]), None)
                    if owner is None:
                        raise _L.Denied(f"{hit[1]} is not the workspace of a task that is active in this session")
                    workspace_root, scopes = hit[1], owner.write_scopes()
                elif task is not None and _ws(task) is not None:
                    # Ajanın görevi kendi çalışma alanında: ana proje dizinine yazmak işi karıştırırdı.
                    try:
                        rel = target.resolve().relative_to(root.resolve())
                        redirect = str(_ws(task) / rel)
                    except ValueError:
                        redirect = None
                    scopes = []
                elif task is not None:
                    scopes = task.write_scopes()   # ajanın kendi görevinin kapsamı (ortak ağaç)
                else:
                    shared = [t for t in mine if _ws(t) is None]
                    if shared:
                        scopes = sorted({s for t in shared for s in t.write_scopes()})
                    elif mine:
                        scopes = []                 # yalnız worktree görevleri var: ana ağaca yazılmaz
            except (_L.TaskError, OSError, ValueError) as exc:
                # Görev deposu okunamıyorsa kapsam zorlanamaz; durum dosyası ve
                # proje dışı kuralları yine uygulanır.
                print(f"agentnexus hook: task store unreadable ({exc}); scope not enforced", file=sys.stderr)
        try:
            _L.check_write(file_path, Path(cwd), root, scopes, workspace_root)
        except _L.Denied as exc:
            if redirect is not None and "outside the declared file scope" in str(exc):
                raise _L.Denied(f"this task works in its own workspace, not in the main project directory. Write "
                             f"to {redirect} instead") from exc
            raise
    except _L.Denied as exc:
        print(f"AgentNexus guard (write): {exc}", file=sys.stderr)
        return EXIT_BLOCK
    except Exception as exc:  # noqa: BLE001
        print(f"agentnexus hook: {exc}", file=sys.stderr)
        if mode == "session":
            return EXIT_BLOCK
    return EXIT_OK


def _hook_guard_skill() -> int:
    """Yeni Skill aracı yalnız mevcut göreve ve güncel, doğrudan beceriye erişir."""
    try:
        data = _read_hook_input()
        name = (data.get("tool_input") or {}).get("skill")
        cwd = data.get("cwd")
        if not isinstance(name, str) or not isinstance(cwd, str) \
                or not isinstance(data.get("agent_id"), str) or not data["agent_id"]:
            raise _L.Denied("a skill invocation needs the current task agent identity")
        root = _L.find_project_root(Path(cwd))
        if root is None:
            raise _L.Denied("a skill invocation needs an initialized task project")
        from agentnexus.extensions import inventory, MAX_ITEMS
        listing = inventory(root, claude_home(), query=name, limit=MAX_ITEMS)
        item = next((i for i in listing["items"] if i["id"] == name and i["kind"] == "skill"), None)
        if item is None or not item["model_invocable"] or item["has_hooks"] or item["context"] != "inline":
            raise _L.Denied("extension unavailable, user-only, hooked or forked; return it to the main session")
        task = _agent_task(root, data)
        if task is None:
            raise _L.Denied("a skill invocation needs this agent's active task")
        # Beceri çağrısı tek başına yazma/Bash koruması çalıştı kanıtı değildir.
        mark_guard(root, data.get("session_id"), "skill")
        return EXIT_OK
    except Exception as exc:
        print(f"AgentNexus guard (skill): {exc}", file=sys.stderr)
        return EXIT_BLOCK


def _hook_guard_read() -> int:
    """Yazan ajanın Read/Grep/Glob çağrılarını görev çalışma alanına yönlendirir. Asla engellemez.

    Ajanın çalışma dizini ana proje dizinidir; yol verilmeyen aramalar ve ana ağaca
    göreli yollar, ajanın kendi çalışma alanındaki karşılığına çevrilir. Böylece ajan,
    kendi yaptığı değişiklikleri ve bağımlı olduğu bütünleşmiş işi görür.
    """
    try:
        data = _read_hook_input()
        cwd = data.get("cwd")
        tool_input = data.get("tool_input")
        if not isinstance(cwd, str) or not isinstance(tool_input, dict):
            return EXIT_OK
        root = _L.find_project_root(Path(cwd))
        if root is None:
            return EXIT_OK
        mark_guard(root, data.get("session_id"), "read", data.get("agent_type"))
        raw = tool_input.get("file_path") or tool_input.get("path")
        target = None
        if isinstance(raw, str) and raw:
            target = Path(raw) if Path(raw).is_absolute() else Path(cwd) / raw
        task = _agent_task(root, data, target, claim=False)
        workspace = _ws(task) if task is not None else None
        if workspace is None or not workspace.is_dir():
            return EXIT_OK
        resolved_root, resolved_ws = root.resolve(), workspace.resolve()
        updated = dict(tool_input)
        changed = False
        for key in ("file_path", "path"):
            value = tool_input.get(key)
            if value is None and key == "path" and data.get("tool_name") in ("Grep", "Glob"):
                updated[key], changed = str(workspace), True
                continue
            if not isinstance(value, str) or not value:
                continue
            path = (Path(value) if Path(value).is_absolute() else Path(cwd) / value).resolve()
            try:
                rel = path.relative_to(resolved_root)
            except ValueError:
                continue
            if rel.parts and rel.parts[0] == ".agentnexus":
                continue  # paketler, bellek notları ve çalışma alanlarının kendisi yerinde okunur
            try:
                path.relative_to(resolved_ws)
                continue
            except ValueError:
                pass
            updated[key], changed = str(workspace / rel), True
        if changed:
            _hook_json(updated)
    except Exception as exc:  # noqa: BLE001 - okuma yönlendirmesi oturumu asla bozmamalı
        print(f"agentnexus hook: {exc}", file=sys.stderr)
    return EXIT_OK


def _subagent_stop(data: dict) -> None:
    agent_type = data.get("agent_type")
    transcript = data.get("agent_transcript_path")
    cwd = data.get("cwd")
    if not (isinstance(agent_type, str) and agent_type.startswith("nexus-")):
        return
    if not (isinstance(transcript, str) and isinstance(cwd, str)):
        return
    root = _L.find_project_root(Path(cwd))
    if root is None:
        return  # başlatılmamış proje: hiçbir şey yazma
    path = Path(transcript)
    agent_id = str(data.get("agent_id") or path.stem.removeprefix("agent-"))
    events, _ = _L.metrics.load_events(root)
    if any(e.get("agent_id") == agent_id for e in events if e.get("event") == "agent_invocation"):
        return
    if not path.is_file():
        return
    configured = _L.metrics.configured_models(root, claude_home())
    _L.metrics.import_transcript(root, path, agent_type=agent_type, agent_id=agent_id,
                              session=data.get("session_id"), configured=configured)


_API_ERROR_TEXT = "terminated early due to an API error"


def _post_agent(data: dict) -> None:
    """PostToolUse(Agent) ya da Stop: oturumun bitmiş nexus-* alt ajanlarını içe alır.

    Claude Code 2.1.332'de skill'e özel SubagentStop hook'u kaydediliyor ama
    tetiklenmiyor (canlı doğrulandı); skill'e özel PostToolUse ve Stop çalışıyor.
    Arka planda başlatılmış bir orkestratör PostToolUse anında bitmemiş olabilir;
    tur sonundaki Stop onu yakalar.
    """
    if data.get("tool_name") != "Agent" and data.get("hook_event_name") not in ("Stop", "SubagentStop"):
        return
    transcript, cwd = data.get("transcript_path"), data.get("cwd")
    if not (isinstance(transcript, str) and isinstance(cwd, str)):
        return
    root = _L.find_project_root(Path(cwd))
    if root is None:
        return
    # Belgelenmiş hata metni: yedek zinciri olmayan alt ajan API hatasıyla sonlanınca
    # üst oturum bu metni görür. Yapılandırılmış bir alan belgelenmemiştir.
    response = data.get("tool_response")
    if isinstance(response, dict):
        agent_type = response.get("agentType")
        content = json.dumps(response.get("content"))[:20000]
        if isinstance(agent_type, str) and agent_type.startswith("nexus-") and _API_ERROR_TEXT in content:
            _L.metrics.record(root, "agent_failure", agent=agent_type, category="api_error",
                           session=data.get("session_id"), source="agent-tool-result",
                           resolved_model=response.get("resolvedModel"))
    session_dir = Path(transcript).with_suffix("")
    if not (session_dir / "subagents").is_dir():
        return
    configured = _L.metrics.configured_models(root, claude_home())
    _L.metrics.import_session(root, session_dir, configured=configured, only_finished=True)


_FAILURE_CATEGORIES = frozenset({"rate_limit", "server_error", "model_not_found", "billing_error",
                                 "authentication_failed", "unknown"})


def _stop_failure(data: dict, category: str) -> None:
    """StopFailure: tur bir API hatasıyla bitti. Kategori hook eşleştiricisinden gelir."""
    cwd = data.get("cwd")
    if not isinstance(cwd, str):
        return
    root = _L.find_project_root(Path(cwd))
    if root is None:
        return
    _L.metrics.record(root, "api_failure", category=category if category in _FAILURE_CATEGORIES else "unknown",
                   session=data.get("session_id"), agent=data.get("agent_type"), source="stop-failure-hook")

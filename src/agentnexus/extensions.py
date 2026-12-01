"""Claude Code'un kurulu becerileri için küçük, salt okunur ve geçici katalog.

Yalnız metadata okunur. Plugin kurulmaz/etkinleştirilmez; komut, hook, ağ veya
model çalıştırılmaz. Katalog tavsiyedir; Claude Code'un gerçek araç/politika
kontrolünün yerine geçmez. Diskte indeks veya öğrenme kuralı oluşturulmaz.
"""
from __future__ import annotations

from itertools import islice
import json
import os
from pathlib import Path
import re
import stat

MAX_SCAN = 256
MAX_HEADER = 16384
MAX_JSON = 262144
MAX_ITEMS = 50
_NAME = re.compile(r"[a-z0-9][a-z0-9_-]{0,63}\Z")


def _name(value) -> bool:
    if not isinstance(value, str) or not _NAME.fullmatch(value) \
            or value == "nexus" or value.startswith("nexus-") or value == "synced":
        return False
    from agentnexus.verify import redact
    return redact(value) == value


def _regular(path: Path) -> bool:
    try:
        info = path.lstat()
        return (stat.S_ISREG(info.st_mode) or stat.S_ISDIR(info.st_mode)) \
            and not path.is_symlink() and not getattr(info, "st_file_attributes", 0) & 0x400
    except OSError:
        return False


def _json(path: Path) -> dict:
    if not _regular(path) or not path.is_file():
        return {}
    with path.open("rb") as handle:
        raw = handle.read(MAX_JSON + 1)
    if len(raw) > MAX_JSON:
        raise ValueError("extension JSON exceeds metadata budget")
    data = json.loads(raw)
    if not isinstance(data, dict):
        raise ValueError("extension JSON must be an object")
    return data


def _description(value: str) -> str:
    from agentnexus.learning import screen
    value = " ".join(value.split())
    # Boyutu elemeden önce kısaltıp gizli metni güvenli sayma; uzun metni hiç aktarma.
    if len(value) > 400 or screen(value)[0] != "ok":
        return ""
    return value[:160]


def _record(name: str, source: str, prefix: str, metadata: dict) -> dict | None:
    if not _name(name) or not isinstance(metadata.get("description", ""), str):
        return None
    return {"id": prefix + name, "kind": "skill", "source": source,
            "description": _description(metadata.get("description", "")),
            "model_invocable": metadata.get("disable-model-invocation", "false") == "false",
            "context": ("fork" if metadata.get("context") == "fork" else
                        "inline" if metadata.get("context", "") == "" else "unsupported"),
            "has_hooks": "hooks" in metadata, "availability": "configured-unverified"}


def _skill(path: Path, fallback: str, source: str, prefix: str = "", *, command: bool = False) -> dict | None:
    if not _regular(path) or not path.is_file():
        return None
    try:
        item = _parse_skill(path, fallback, source, prefix, command=command)
    except (OSError, ValueError):
        item = None
    # Üst öncelikli ama ayrıştırılamayan bir kullanıcı becerisi, daha düşük
    # öncelikli proje metadata'sından otomatik izin miras almamalı.
    return item or _record(fallback, source, prefix,
                           {"disable-model-invocation": "true", "context": "unsupported"})


def _parse_skill(path: Path, fallback: str, source: str, prefix: str, *, command: bool) -> dict | None:
    # Body'yi ayrıştırmadan veya model bağlamına taşımadan yalnız başlığı işle.
    metadata = {}
    with path.open("r", encoding="utf-8-sig") as handle:
        first = handle.readline(MAX_HEADER + 1)
        if len(first) > MAX_HEADER:
            return None
        if first.strip() != "---":
            if first.lstrip().startswith("---"):
                return None
            # Başlıksız/eski komut bulunabilir; bilinmeyen native ayrıştırma
            # davranışından otomatik çağrı izni üretmeyiz. Ana oturuma bırakılır.
            return _record(fallback, source, prefix,
                           {"disable-model-invocation": "true", "context": "unsupported"})
        used = len(first)
        multiline = None
        while used <= MAX_HEADER:
            line = handle.readline(MAX_HEADER - used + 1)
            if not line:
                return None
            used += len(line)
            if used > MAX_HEADER:
                return None
            if line.strip() == "---":
                break
            if multiline and line[:1].isspace():
                metadata[multiline] += " " + line.strip()
                continue
            multiline = None
            if not line.strip() or line.lstrip().startswith("#") or line[:1].isspace():
                continue
            match = re.match(r"^([a-z][a-z_-]*):\s*(.*)$", line.rstrip())
            if not match:
                return None  # Birleşim/karmaşık YAML anahtarları yetki sayılmaz.
            key, value = match.groups()
            if key in metadata:
                return None  # Belirsiz YAML başlığını yorumlamayız.
            if value in ("|", ">", "|-", ">-"):
                metadata[key], multiline = "", key
            elif value.startswith('"'):
                try:
                    metadata[key], end = json.JSONDecoder().raw_decode(value)
                    if value[end:].strip() and not value[end:].lstrip().startswith("#"):
                        return None
                except ValueError:
                    return None
            elif value.startswith("'"):
                match = re.fullmatch(r"'((?:[^']|'')*)'\s*(?:#.*)?", value)
                if not match:
                    return None
                metadata[key] = match.group(1).replace("''", "'")
            else:
                if value.startswith(("&", "*", "!")):
                    return None
                metadata[key] = value.partition(" #")[0].rstrip()
        else:
            return None
    name = metadata.get("name", fallback) if prefix and not command else fallback
    return _record(name, source, prefix, metadata)


def _contained(root: Path, value: str) -> Path | None:
    if not isinstance(value, str) or (value != "." and not value.startswith("./")):
        return None
    rel = Path(value)
    if rel.is_absolute() or ".." in rel.parts:
        return None
    path = root
    for part in rel.parts:
        path = path / part
        if path.exists() and not _regular(path):
            return None
    try:
        path.resolve().relative_to(root.resolve())
    except ValueError:
        return None
    return path


def inventory(project: Path, claude_dir: Path, *, query: str = "", limit: int = 20) -> dict:
    from agentnexus.state import canonical_root
    root = canonical_root(project)
    if not 1 <= limit <= MAX_ITEMS:
        raise ValueError(f"limit must be between 1 and {MAX_ITEMS}")
    items: dict[str, dict] = {}
    warnings = []
    scanned, truncated = 0, False

    def add_skills(directory: Path, source: str, prefix: str = "", *, commands: bool = False):
        nonlocal scanned, truncated
        if not directory.is_dir() or not _regular(directory):
            return
        with os.scandir(directory) as entries:
            children = list(islice(entries, max(0, MAX_SCAN - scanned) + 1))
        for entry in sorted(children, key=lambda e: e.name):
            if scanned >= MAX_SCAN:
                truncated = True
                break
            scanned += 1
            if commands:
                if not entry.is_file(follow_symlinks=False) or not entry.name.endswith(".md"):
                    continue
                name, path = Path(entry.name).stem, Path(entry.path)
            else:
                if not entry.is_dir(follow_symlinks=False):
                    continue
                name, path = entry.name, Path(entry.path) / "SKILL.md"
            if not _name(name):
                continue
            try:
                item = _skill(path, name, source, prefix, command=commands)
            except (OSError, ValueError):
                warnings.append("unreadable-skill-metadata")
                continue
            if item:
                items[item["id"]] = item

    # Claude Code: kişisel beceri aynı adlı proje becerisinden önce gelir.
    add_skills(root / ".claude/commands", "project", commands=True)
    add_skills(root / ".claude/skills", "project")
    add_skills(claude_dir / "commands", "user", commands=True)
    add_skills(claude_dir / "skills", "user")
    enabled = {}
    settings_valid = True
    for path in (claude_dir / "settings.json", root / ".claude/settings.json",
                 root / ".claude/settings.local.json"):
        try:
            values = _json(path).get("enabledPlugins", {})
            if not isinstance(values, dict):
                raise ValueError("invalid enabledPlugins")
            enabled.update(values)
        except (OSError, ValueError):
            settings_valid = False
            warnings.append("invalid-plugin-settings")
    try:
        registry = _json(claude_dir / "plugins/installed_plugins.json")
        if registry and registry.get("version") != 2:
            warnings.append("unsupported-plugin-registry")
        plugins = registry.get("plugins", {}) if registry.get("version") == 2 else {}
        if not isinstance(plugins, dict):
            raise ValueError("invalid installed plugin registry")
    except (OSError, ValueError):
        plugins = {}
        warnings.append("invalid-plugin-registry")
    namespaces = set()
    for key, records in islice(plugins.items(), MAX_SCAN):
        if scanned >= MAX_SCAN:
            truncated = True
            break
        if not settings_valid or enabled.get(key) is not True or not isinstance(records, list):
            continue
        namespace = key.partition("@")[0]
        if not _name(namespace) or namespace in namespaces:
            warnings.append("ambiguous-plugin-namespace")
            # Aynı isimli iki marketplace belirsiz bir Skill kimliği üretmesin.
            for name in [n for n in items if n.startswith(namespace + ":")]:
                del items[name]
            continue
        candidates = []
        for record in records[:MAX_SCAN]:
            if not isinstance(record, dict) or not isinstance(record.get("installPath"), str):
                continue
            scope = record.get("scope")
            if scope in ("project", "local"):
                owner = record.get("projectPath")
                if not isinstance(owner, str) or Path(owner).resolve() != root:
                    continue
            elif scope != "user":
                continue
            directory = Path(record["installPath"])
            try:
                directory.resolve().relative_to((claude_dir / "plugins").resolve())
            except ValueError:
                continue
            if _regular(directory) and directory.is_dir():
                candidates.append((0 if scope == "user" else 1, directory))
        if not candidates:
            continue
        namespaces.add(namespace)
        directory = max(candidates, key=lambda c: c[0])[1]
        try:
            manifest = _json(directory / ".claude-plugin/plugin.json")
            if manifest.get("name", namespace) != namespace:
                warnings.append("plugin-name-mismatch")
                continue
            add_skills(directory / "skills", "plugin", namespace + ":")
            if "commands" not in manifest:
                add_skills(directory / "commands", "plugin", namespace + ":", commands=True)
            commands = manifest.get("commands", [])
            if isinstance(commands, str):
                commands = [commands]
            if isinstance(commands, list):
                for value in commands[:16]:
                    path = _contained(directory, value)
                    if path is not None:
                        if path.is_dir():
                            add_skills(path, "plugin", namespace + ":", commands=True)
                        elif scanned < MAX_SCAN and path.suffix == ".md":
                            scanned += 1
                            item = _skill(path, path.stem, "plugin", namespace + ":", command=True)
                            if item:
                                items[item["id"]] = item
            extra = manifest.get("skills", [])
            if isinstance(extra, str):
                extra = [extra]
            if isinstance(extra, list):
                for value in extra[:16]:
                    if scanned >= MAX_SCAN:
                        truncated = True
                        break
                    path = _contained(directory, value)
                    if path is not None:
                        if (path / "SKILL.md").is_file():
                            scanned += 1
                            item = _skill(path / "SKILL.md", path.name, "plugin", namespace + ":")
                            if item:
                                items[item["id"]] = item
                        else:
                            add_skills(path, "plugin", namespace + ":")
            # MCP tanımının komutunu/env/URL'sini asla çıktıya alma veya çalıştırma.
            definitions = _json(directory / ".mcp.json").get("mcpServers", {})
            inline = manifest.get("mcpServers", {})
            if isinstance(inline, dict):
                definitions = {**definitions, **inline} if isinstance(definitions, dict) else inline
            elif isinstance(inline, str):
                mcp_path = _contained(directory, inline)
                if mcp_path is not None and mcp_path.suffix == ".json":
                    custom = _json(mcp_path).get("mcpServers", {})
                    if isinstance(custom, dict):
                        definitions = {**definitions, **custom} if isinstance(definitions, dict) else custom
            if isinstance(definitions, dict):
                for server in islice(definitions, MAX_SCAN):
                    if scanned >= MAX_SCAN:
                        truncated = True
                        break
                    scanned += 1
                    if _name(server):
                        identifier = namespace + ":" + server
                        # Aynı kimlik bir skill ise gerçek Skill çağrısını koru.
                        items.setdefault(identifier, {"id": identifier, "kind": "mcp", "source": "plugin",
                            "description": "MCP server configured; check runtime tool availability",
                            "availability": "configured-unverified", "model_invocable": False,
                            "context": "runtime-tool", "has_hooks": False})
        except (OSError, ValueError, TypeError):
            warnings.append("unreadable-plugin-metadata")
    terms = re.findall(r"[\w-]+", query.casefold())[:16]
    matches = [item for item in items.values() if not terms or any(
        term in (item["id"] + " " + item["description"]).casefold() for term in terms)]
    matches.sort(key=lambda item: (item["id"].casefold() != query.casefold(), item["id"]))
    return {"items": matches[:limit], "truncated": truncated or len(matches) > limit,
            "warnings": sorted(set(warnings)), "advisory_only": True,
            "availability_verified": False}

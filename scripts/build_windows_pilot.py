"""Build a local, offline Windows pilot ZIP from a previously built wheel.

Usage: python scripts/build_windows_pilot.py --wheel-dir dist --output-dir dist/pilot
No package installation, model call, network request or publication is performed.
"""
from __future__ import annotations

import argparse
from email.parser import BytesParser
import hashlib
import json
from pathlib import Path
import shutil
import subprocess
import tempfile
from zipfile import ZipFile, ZIP_DEFLATED


def build(wheel_dir: Path, output_dir: Path) -> Path:
    wheels = list(wheel_dir.glob("agentnexus-*-py3-none-any.whl"))
    if len(wheels) != 1:
        raise ValueError("wheel-dir must contain exactly one AgentNexus universal wheel")
    wheel = wheels[0]
    with ZipFile(wheel) as archive:
        names = archive.namelist()
        metadata_paths = [n for n in names if n.endswith(".dist-info/METADATA")]
        if len(metadata_paths) != 1:
            raise ValueError("wheel metadata is missing or ambiguous")
        metadata = BytesParser().parsebytes(archive.read(metadata_paths[0]))
        if metadata["Name"] != "agentnexus" or metadata["Requires-Python"] != ">=3.10":
            raise ValueError("unexpected package metadata")
        if any("extra ==" not in r for r in metadata.get_all("Requires-Dist", [])):
            raise ValueError("unexpected runtime dependency")
        if len([n for n in names if "/templates/claude_code/agents/" in n]) != 9 \
                or len([n for n in names if "/templates/claude_code/skills/" in n]) != 11:
            raise ValueError("wheel must contain nine agents and eleven skills")
        for name in names:
            if not (name.startswith("agentnexus/") or ".dist-info/" in name) \
                    or any(p in name.split("/") for p in ("..", "__pycache__", ".DS_Store")):
                raise ValueError(f"unexpected wheel member: {name}")
        version = metadata["Version"]
        if not version or any(c not in "0123456789abcdefghijklmnopqrstuvwxyz.+" for c in version):
            raise ValueError("unexpected wheel version")
    root = Path(__file__).resolve().parents[1]
    revision = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=root, text=True).strip()
    dirty = bool(subprocess.check_output(["git", "status", "--porcelain"], cwd=root, text=True).strip())
    output_dir.mkdir(parents=True, exist_ok=True)
    bundle_name = f"AgentNexus-Windows-Pilot-{version}"
    result = output_dir / f"{bundle_name}.zip"
    if result.exists():
        raise FileExistsError(result)
    with tempfile.TemporaryDirectory(prefix=".pilot-build-", dir=output_dir) as temporary:
        staging = Path(temporary)
        payload = staging / bundle_name
        payload.mkdir()
        shutil.copyfile(wheel, payload / wheel.name)
        template_dir = root / "scripts/windows_pilot"
        for name in ("windows_kontrol.py", "WINDOWS-KONTROL.cmd"):
            shutil.copyfile(template_dir / name, payload / name)
        readme = (template_dir / "ONCE-OKU.txt").read_text(encoding="utf-8")
        for key, value in {"version": version, "wheel": wheel.name, "source_revision": revision}.items():
            readme = readme.replace("{" + key + "}", value)
        (payload / "ONCE-OKU.txt").write_text(readme, encoding="utf-8")
        hashes = {p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in sorted(payload.iterdir())}
        manifest = {"version": version, "source_revision": revision, "source_uncommitted": dirty,
                    "wheel": wheel.name, "files_sha256": hashes, "runtime_dependencies": [],
                    "platform_evidence": "docs/PLATFORMS.md; native Windows is checked by WINDOWS-KONTROL.cmd"}
        (payload / "PAKET.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n",
                                            encoding="utf-8")
        built = staging / result.name
        with ZipFile(built, "w", compression=ZIP_DEFLATED, compresslevel=9) as archive:
            for path in sorted(payload.iterdir()):
                archive.write(path, arcname=f"{bundle_name}/{path.name}")
        # Exclusive creation prevents a simultaneous build from replacing an existing ZIP.
        with result.open("xb") as destination, built.open("rb") as source:
            shutil.copyfileobj(source, destination)
    print(result)
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--wheel-dir", type=Path, required=True)
    parser.add_argument("--output-dir", type=Path, required=True)
    args = parser.parse_args()
    build(args.wheel_dir, args.output_dir)

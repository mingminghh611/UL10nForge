"""Assemble and verify local distribution packages; never publish them."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
import subprocess
import tempfile
import zipfile

ROOT = Path(__file__).resolve().parents[1]
DIST = ROOT / "dist"
SEVEN = Path(r"C:\Program Files\7-Zip\7z.exe")
VERSION = "1.0.7"
NAME = f"UL10nForge-v{VERSION}"
NOTES = f"docs/RELEASE_NOTES_v{VERSION}.md"
EXCLUDE = {"__pycache__", ".pytest_cache", ".git", ".serena"}
UPDATE = """关闭游戏和 UL10nForge，把本包解压到原启动脚本所在目录，覆盖同名文件。
启动工作台后从工作台重新启动游戏，更新插件和字体。保留原模型、运行环境和个人项目。
详情见 docs/RELEASE_NOTES_v1.0.7.md。
"""


def collect(*folders):
    return {p.relative_to(ROOT).as_posix() for folder in folders
            for p in (ROOT / folder).rglob("*") if p.is_file()
            and not EXCLUDE.intersection(p.parts) and p.suffix.lower() not in {".pyc", ".pyo", ".log", ".db"}}


def make_zip(dest, names, update=False):
    with zipfile.ZipFile(dest, "x", zipfile.ZIP_DEFLATED, compresslevel=2) as archive:
        for name in sorted(names):
            archive.write(ROOT / name, name)
        if update:
            archive.writestr("更新说明.txt", UPDATE.encode("utf-8-sig"))
    with zipfile.ZipFile(dest) as archive:
        bad = archive.testzip()
        assert bad is None, bad
        assert not any(n.startswith(("models/", "runtime/llama")) for n in archive.namelist())
        with tempfile.TemporaryDirectory() as temp:
            archive.extractall(temp)
            for name in names:
                original = ROOT / name
                assert original.read_bytes() == (Path(temp) / name).read_bytes(), name
            if not update:
                subprocess.run([str(Path(temp) / "runtime/python/python.exe"), "-B", "main.py", "--help"],
                               cwd=temp, check=True, stdout=subprocess.DEVNULL)
    print(dest.name, "testzip + extracted", len(names), "matched", flush=True)


def build():
    DIST.mkdir(exist_ok=True)
    patch = collect("ul10n", "docs") | {
        "README.md", NOTES, "启动UL10nForge.bat", "main.py", "requirements.txt",
        "fonts/TMP_Font_AssetBundles/manifest.json", "BepInEx-LICENSE.txt", "XUnity.AutoTranslator-LICENSE.txt",
    }
    core = patch | collect("runtime/python", "fonts", "resources/hook_kits")
    full = core | collect("models", "runtime/llama-cuda", "runtime/llama-vulkan")
    assert len([p for p in full if p.endswith(".gguf")]) == 2
    assert len([p for p in full if p.endswith("llama-server.exe")]) == 2
    assert len([p for p in patch if p.endswith(".dll")]) == 4
    with tempfile.TemporaryDirectory(dir=DIST) as temp:
        stage = Path(temp)
        files = stage / "files.txt"
        files.write_text("\n".join(sorted(full)) + "\n", encoding="utf-8")
        base = NAME + "-Full.7z"
        subprocess.run([SEVEN, "a", "-t7z", "-v1850m", "-mx=1", "-mmt=on", "-scsUTF-8",
                        "-xr!__pycache__", "-xr!*.pyc", "-xr!.pytest_cache", "-xr!.git",
                        stage / base, "@" + str(files)], cwd=ROOT, check=True)
        parts = sorted(stage.glob(base + ".*"))
        assert all(0 < p.stat().st_size <= 1850 * 1024**2 < 2_000_000_000 for p in parts)
        print("volumes", [p.stat().st_size for p in parts], flush=True)
        for doc in ("README.md", NOTES):
            body = (ROOT / doc).read_text("utf-8")
            assert f".{len(parts):03}" in body and f"共 {len(parts)} 卷" in body, doc
        subprocess.run([SEVEN, "t", parts[0]], check=True)
        listing = subprocess.check_output([SEVEN, "l", "-slt", "-sccUTF-8", parts[0]], encoding="utf-8")
        archived = {line[7:].replace("\\", "/") for line in listing.splitlines() if line.startswith("Path = ")}
        assert full <= archived, sorted(full - archived)[:10]
        assert not any(EXCLUDE.intersection(Path(f).parts) or f.endswith(".pyc") for f in archived)
        patchfile = stage / (NAME + "-UpdatePatch.zip")
        corefile = stage / (NAME + "-Core.zip")
        make_zip(patchfile, patch, True)
        make_zip(corefile, core)
        report = {}
        for package in [patchfile, corefile, *parts]:
            with package.open("rb") as fp:
                digest = hashlib.file_digest(fp, "sha256").hexdigest()
            report[package.name] = dict(bytes=package.stat().st_size, sha256=digest)
        for package in [patchfile, corefile, *parts]:
            package.replace(DIST / package.name)
        (DIST / "packages.json").write_text(json.dumps(report, indent=2))
        print("Verified", len(full), "full package files", flush=True)


if __name__ == "__main__":
    build()

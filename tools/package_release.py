"""Assemble and verify local distribution packages; never publish them."""
from __future__ import annotations

import argparse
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
EXCLUDE = {"__pycache__", ".pytest_cache", ".git", ".serena", ".removed", "superpowers"}
MODELS = {"Hy-MT3-1.8B-Q8_0.gguf", "Qwen3.5-4B-Q4_K_M.gguf"}
UPDATE = """UL10nForge v1.0.7 更新说明

已安装旧版：退出游戏和后台，将 UpdatePatch.zip 解压到启动脚本所在目录，覆盖同名文件（保留模型与运行环境）。
首次安装：仅在线接口选 Core.zip；离线完整版请将 Full.7z.001 至 .003（共 3 卷）放在同一目录，用 7-Zip 解压 .001。
双击 启动UL10nForge.bat，并在工作台重新启动游戏以刷新插件配置。

核心更新：
1. 安全加固：静态扫描严格只读/限速/防损坏包与防词库污染，移除运行时 PowerShell，新增 UNC/SSRF/CSP 与第三方代理 DLL 冲突保护。
2. 兼容性修复：解决部分 IL2CPP/Mono 游戏启动报错、黑屏、输入框与交互无响应问题；增强 Unity 6 / 团结引擎 / 旧版 Unity 检测，支持 Mono 纯 IMGUI/TextMesh 自动适配及新版 IL2CPP metadata（> v106）/ IL2CPP IMGUI 明确预检提示与一键修复。
3. 体验升级：修复选择游戏目录无响应与旧版对白串译，支持工作台快速改译、整理串译、多段语境与本地 GGUF 模型库；新增 ModelScope 国内模型下载链接。
完整说明见 docs/RELEASE_NOTES_v1.0.7.md。
"""


def collect(*folders):
    selected = set()
    for folder in folders:
        paths = ((ROOT / folder / name for name in MODELS) if folder == "models"
                 else (ROOT / folder).rglob("*"))
        for p in paths:
            rel = p.relative_to(ROOT)
            if (not p.is_file() or p.is_symlink() or EXCLUDE.intersection(rel.parts)
                    or p.suffix.lower() in {".pyc", ".pyo", ".log", ".db", ".part", ".tmp", ".bak"}):
                continue
            selected.add(rel.as_posix())
    return selected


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


def build(dest=DIST):
    dest.mkdir(exist_ok=True, parents=True)
    if any(dest.glob(NAME + "-*")):
        raise FileExistsError(f"输出目录已有同版本产物，请指定新目录：{dest}")
    patch = collect("ul10n", "docs") | {
        "README.md", NOTES, "启动UL10nForge.bat", "main.py", "requirements.txt",
        "fonts/TMP_Font_AssetBundles/manifest.json", "BepInEx-LICENSE.txt", "XUnity.AutoTranslator-LICENSE.txt",
    }
    core = patch | collect("runtime/python", "fonts", "resources/hook_kits")
    full = core | collect("models", "runtime/llama-cuda", "runtime/llama-vulkan")
    assert len([p for p in full if p.endswith(".gguf")]) == 2
    assert len([p for p in full if p.endswith("llama-server.exe")]) == 2
    assert len([p for p in patch if p.endswith(".dll")]) == 4
    with tempfile.TemporaryDirectory(dir=dest) as temp:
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
            package.rename(dest / package.name)
        (dest / "packages.json").write_text(json.dumps(report, indent=2), encoding="utf-8")
        (dest / "SHA256SUMS.txt").write_text(
            "".join(f"{info['sha256']}  {name}\n" for name, info in report.items()), encoding="ascii"
        )
        (dest / "更新说明.txt").write_text(UPDATE, encoding="utf-8-sig")
        print("Verified", len(full), "full package files", flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--output", type=Path, default=DIST)
    build(parser.parse_args().output.resolve())

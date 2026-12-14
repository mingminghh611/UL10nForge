"""Verify extracted Windows packages and an in-place update under a disposable profile."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import socket
import subprocess
import tempfile
import time
import zipfile

import httpx

NAME = "UL10nForge-v1.0.7"
SEVEN = Path(r"C:\Program Files\7-Zip\7z.exe")


def smoke(root: Path, profile: Path, offline: bool):
    py = root / "runtime/python/python.exe"
    env = dict(os.environ, USERPROFILE=str(profile), PYTHONNOUSERSITE="1",
               PYTHONUTF8="1", PYTHONPATH="", PYTHONHOME="")
    subprocess.run(["powershell.exe", "-NoProfile", "-Command",
                    "& '.\\启动UL10nForge.bat' --help; exit $LASTEXITCODE"],
                   cwd=root, env=env, check=True, timeout=60, stdout=subprocess.DEVNULL,
                   stdin=subprocess.DEVNULL, creationflags=subprocess.CREATE_NO_WINDOW)
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    cmd = [str(py), "-B", "main.py", "--no-browser", "--no-overlay", "--port", str(port)]
    proc = subprocess.Popen(cmd, cwd=root, env=env, creationflags=subprocess.CREATE_NO_WINDOW)
    try:
        with httpx.Client(base_url=f"http://127.0.0.1:{port}", trust_env=False, timeout=30) as c:
            for _ in range(120):
                if proc.poll() is not None:
                    raise RuntimeError(f"launcher exited {proc.returncode}")
                try:
                    health = c.get("/api/health")
                    break
                except httpx.ConnectError:
                    time.sleep(.1)
            else:
                raise TimeoutError("server did not start")
            assert health.json() == {"application": "UL10nForge", "build": "1.0.7-r2"}
            assert "rev=r2" in c.get("/").raise_for_status().text
            assert "bindWorkbench()" in c.get("/static/app.js").raise_for_status().text
            assert not c.get("/api/projects").json()["projects"]
            models = c.get("/api/local-models").raise_for_status().json()
            assert len(models["models"]) == (2 if offline else 0)
            assert (profile / ".ul10nforge/global.db").is_file()
            again = subprocess.run(cmd, env=env, cwd=root, timeout=30, check=True,
                                   stdout=subprocess.PIPE, encoding="utf-8",
                                   creationflags=subprocess.CREATE_NO_WINDOW)
            assert "已在运行" in again.stdout
            if offline:
                try:
                    rsp = c.post("/api/runtime/start", json={"role": "translate"}, timeout=120)
                    runtime = rsp.raise_for_status().json()["runtime"]["roles"]["translate"]
                    assert runtime["state"] == "ready"
                    print("extracted engine", runtime["label"], runtime["backend"], flush=True)
                finally:
                    c.post("/api/runtime/stop", json={"role": "all"}).raise_for_status()
    finally:
        if proc.poll() is None:
            proc.terminate()
        proc.wait(timeout=15)


def verify(dest: Path, old: Path):
    report = json.loads((dest / "packages.json").read_text("utf-8"))
    assert len(report) == 5
    for name, meta in report.items():
        file = dest / name
        assert file.stat().st_size == meta["bytes"]
        with file.open("rb") as stream:
            assert hashlib.file_digest(stream, "sha256").hexdigest() == meta["sha256"]
    print("5 SHA-256 digests verified", flush=True)
    for variant in ("Core", "UpdatePatch", "Full"):
        with tempfile.TemporaryDirectory(prefix="汉化 验收 ") as tmp:
            profile = Path(tmp) / "player"
            profile.mkdir()
            app = Path(tmp) / "本地发行版"
            app.mkdir()
            if variant == "Full":
                subprocess.run([SEVEN, "x", "-y", "-o" + str(app), dest / f"{NAME}-Full.7z.001"],
                               check=True, stdout=subprocess.DEVNULL)
            else:
                if variant == "UpdatePatch":
                    with zipfile.ZipFile(old) as archive:
                        archive.extractall(app)
                    sentinel = app / "models/my notes.txt"
                    sentinel.parent.mkdir(exist_ok=True)
                    sentinel.write_text("preserve", encoding="utf-8")
                    prefs = app / "runtime/python/LICENSE.txt"
                    before = prefs.read_bytes()
                with zipfile.ZipFile(dest / f"{NAME}-{variant}.zip") as archive:
                    archive.extractall(app)
                if variant == "UpdatePatch":
                    assert sentinel.read_text("utf-8") == "preserve"
                    assert prefs.read_bytes() == before
            smoke(app, profile, variant == "Full")
            print(variant, "portable launcher, HTTP, assets, model discovery and second launch OK", flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("output", type=Path)
    parser.add_argument("--previous-core", type=Path, default=Path("dist") / f"{NAME}-Core.zip")
    args = parser.parse_args()
    verify(args.output.resolve(), args.previous_core.resolve())

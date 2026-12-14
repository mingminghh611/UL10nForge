"""v1.0.4 deep regression suite: non-ASCII HarmonyX bridge, non-Unity guard, Galgame capture & zero-stutter stack."""
from __future__ import annotations

import os
import struct
import subprocess
import sys
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from ul10n.core.db import ProjectStore
from ul10n.core.game_detector import detect_game, detect_non_unity_engine
from ul10n.core.hook_deployer import (
    _build_xuat_config,
    deploy_hook,
    ensure_ascii_launch_dir,
    get_xuat_paths,
    inspect_hook_diagnostics,
)
from ul10n.core.models import Entry, STATUS_EDITED, STATUS_PENDING, STATUS_SKIPPED, STATUS_TRANSLATED
from ul10n.server.app import create_app


APP_ROOT = Path(__file__).resolve().parents[1]


def _make_fake_mono_game(game_dir: Path, exe_name: str = "GalDemo.exe", unity_ver: str = "6000.3.7f1") -> Path:
    game_dir.mkdir(parents=True, exist_ok=True)
    stem = Path(exe_name).stem
    data = game_dir / f"{stem}_Data"
    managed = data / "Managed"
    managed.mkdir(parents=True, exist_ok=True)
    # Minimal valid x64 PE header
    pe = bytearray(0x200)
    pe[0:2] = b"MZ"
    struct.pack_into("<I", pe, 0x3C, 0x80)
    pe[0x80:0x84] = b"PE\x00\x00"
    struct.pack_into("<H", pe, 0x84, 0x8664)
    (game_dir / exe_name).write_bytes(bytes(pe))
    (game_dir / "UnityPlayer.dll").write_bytes(unity_ver.encode("ascii"))
    (data / "globalgamemanagers").write_bytes(unity_ver.encode("ascii"))
    (managed / "UnityEngine.CoreModule.dll").write_bytes(b"UnityEngine")
    (managed / "Unity.TextMeshPro.dll").write_bytes(b"TMP_FontAsset m_CharacterTable m_GlyphTable CreateFontAsset InternalDynamicOS")
    (managed / "Assembly-CSharp.dll").write_bytes(b"DialogueController")
    return game_dir


def _make_fake_coppercube_game(game_dir: Path) -> Path:
    game_dir.mkdir(parents=True, exist_ok=True)
    # Build minimal valid PE with `flce0650` overlay matching CopperCube single-file EXE (e.g. Rotten.exe)
    pe = bytearray(0x400)
    pe[0:2] = b"MZ"
    struct.pack_into("<I", pe, 0x3C, 0x80)
    pe[0x80:0x84] = b"PE\x00\x00"
    struct.pack_into("<H", pe, 0x84, 0x014C)  # x86
    struct.pack_into("<H", pe, 0x86, 1)       # 1 section
    struct.pack_into("<H", pe, 0x94, 0xE0)    # optional header size
    sec_off = 0x80 + 24 + 0xE0
    pe[sec_off : sec_off + 8] = b".text\x00\x00\x00"
    struct.pack_into("<II", pe, sec_off + 16, 0x200, 0x200)  # raw_size=0x200, raw_ptr=0x200 -> end=0x400
    pe[0x220:0x235] = b"AttacksActorsWithTags"
    overlay = b"flce0650" + b"\x00" * 64
    (game_dir / "RottenClone.exe").write_bytes(bytes(pe) + overlay)
    return game_dir


def test_non_unity_detection_and_deploy_launch_blocking(tmp_path: Path):
    """Non-Unity games (CopperCube/Godot/Ren'Py/etc.) must be identified clearly and blocked from BepInEx injection."""
    cc_dir = _make_fake_coppercube_game(tmp_path / "RottenClone")
    info = detect_game(cc_dir)
    assert info.is_unity is False
    assert "CopperCube" in info.engine_hint

    # Direct deploy_hook must refuse non-Unity folders instead of silently dumping BepInEx
    with pytest.raises(ValueError, match="不是 Unity"):
        deploy_hook(info, app_root=APP_ROOT, project_id="rotten123", server_port=18765)
    assert not (cc_dir / "BepInEx").exists()

    # Other common non-Unity engines
    rp_dir = tmp_path / "RenpyVN"
    (rp_dir / "renpy").mkdir(parents=True)
    assert detect_non_unity_engine(rp_dir) == "Ren'Py"

    rm_dir = tmp_path / "RpgMakerGame"
    (rm_dir / "www" / "data").mkdir(parents=True)
    assert detect_non_unity_engine(rm_dir) == "RPG Maker"

    godot_dir = tmp_path / "GodotGame"
    godot_dir.mkdir()
    (godot_dir / "game.pck").write_bytes(b"GDPC\x00\x00\x00\x02")
    assert detect_non_unity_engine(godot_dir) == "Godot Engine"

    # Full FastAPI open / diagnostics / deploy / launch flow on non-Unity game
    app = create_app(app_root=APP_ROOT, data_dir=tmp_path / "appdata")
    with TestClient(app) as client:
        r_open = client.post("/api/projects/open", json={"game_dir": str(cc_dir)})
        assert r_open.status_code == 200
        body = r_open.json()
        assert body["project"]["is_unity"] is False
        assert "CopperCube" in body["project"]["engine_hint"]
        assert body["diagnostics"]["healthy"] is False
        assert any(i["code"] == "not_unity" for i in body["diagnostics"]["issues"])

        pid = body["project"]["id"]
        assert client.post(f"/api/projects/{pid}/deploy", json={}).status_code == 400
        assert client.post(f"/api/projects/{pid}/launch", json={}).status_code == 400


@pytest.mark.skipif(sys.platform != "win32", reason="NTFS directory junction test is Windows-only")
def test_non_ascii_japanese_path_ascii_junction_bridge(tmp_path: Path):
    """Japanese/non-ASCII game folder must get a pure-ASCII NTFS junction without touching target files."""
    jp_dir = _make_fake_mono_game(tmp_path / "パパ活パンデミクス", exe_name="PapakatsuPandemics.exe")
    sentinel = jp_dir / "save_keep.txt"
    sentinel.write_text("important", encoding="utf-8")

    junc_root = Path(os.environ.get("ProgramData", r"C:\ProgramData")) / "UL10nForge" / "run_test_tmp"
    try:
        launch_dir, used_bridge, note = ensure_ascii_launch_dir(
            jp_dir, "testjp01", junction_roots=(junc_root,)
        )
        assert used_bridge is True
        assert str(launch_dir).isascii()
        assert (launch_dir / "PapakatsuPandemics.exe").is_file()
        assert (launch_dir / "save_keep.txt").read_text(encoding="utf-8") == "important"
        assert "纯英文" in note

        # Second call reuses the exact same junction cleanly
        launch_dir2, used_bridge2, _ = ensure_ascii_launch_dir(
            jp_dir, "testjp01", junction_roots=(junc_root,)
        )
        assert used_bridge2 is True
        assert launch_dir2 == launch_dir
    finally:
        # Remove ONLY the junction reparse point and verify original Japanese folder is untouched!
        junc = junc_root / "testjp01"
        if junc.exists():
            subprocess.run(["cmd", "/c", "rmdir", str(junc)], capture_output=True)
        if junc_root.exists():
            try:
                junc_root.rmdir()
            except OSError:
                pass
        assert sentinel.is_file()
        assert sentinel.read_text(encoding="utf-8") == "important"


def test_bepinex_log_diagnostics_catches_real_failures(tmp_path: Path):
    """Diagnostics must catch HarmonyX Illegal byte sequence, SPAM DETECTED, and FromLanguage=en traps."""
    jp_dir = _make_fake_mono_game(tmp_path / "パパ活テスト", exe_name="Demo.exe")
    bep_dir = jp_dir / "BepInEx"
    (bep_dir / "config").mkdir(parents=True)
    (bep_dir / "LogOutput.log").write_text(
        "[Error  :  HarmonyX] Failed to patch virtual void UnityEngine.UI.Text::set_text(string value): "
        "System.ExecutionEngineException: String conversion error: Illegal byte sequence encounted in the input.\n"
        "  at System.Reflection.RuntimeAssembly.get_code_base\n"
        "[Error  :XUnity.AutoTranslator] SPAM DETECTED: Text that is 'scrolling in' is being translated. Shutting down plugin.\n",
        encoding="utf-8",
    )
    (bep_dir / "config" / "AutoTranslatorConfig.ini").write_text(
        "[General]\nLanguage=zh\nFromLanguage=en\n", encoding="utf-8"
    )

    diag = inspect_hook_diagnostics(jp_dir, loader="bepinex", is_unity=True, runtime_type="mono", executable=str(jp_dir / "Demo.exe"))
    codes = {i["code"] for i in diag["issues"]}
    assert diag["healthy"] is False
    assert diag["non_ascii_path"] is True
    assert "harmony_non_ascii_crash" in codes
    assert "xuat_spam_shutdown" in codes
    assert "from_lang_mismatch" in codes


def test_galgame_english_ui_buttons_never_lock_from_language_to_en(tmp_path: Path):
    """Galgame with English UI prefabs (START/LOAD/SAVE/CONFIG) + dynamic Japanese dialogue MUST keep FromLanguage=auto."""
    game_dir = _make_fake_mono_game(tmp_path / "GalVN_Game", exe_name="GalVN.exe")
    app = create_app(app_root=APP_ROOT, data_dir=tmp_path / "appdata")
    with TestClient(app) as client:
        r_open = client.post("/api/projects/open", json={"game_dir": str(game_dir)})
        pid = r_open.json()["project"]["id"]
        svc = app.state.services
        store = svc.project_store(pid)
        # Simulate static UI scan capturing only English buttons while Japanese dialogue is loaded dynamically
        store.bulk_import_pairs(
            [(w, "") for w in ("START", "LOAD", "SAVE", "CONFIG", "AUTO", "SKIP", "BACKLOG", "SYSTEM", "VOLUME")],
            source="prescan",
        )
        r_dep = client.post(f"/api/projects/{pid}/deploy", json={})
        assert r_dep.status_code == 200
        assert r_dep.json()["deploy"]["source_lang"] == "auto"

        cfg = get_xuat_paths(game_dir)["config"].read_text(encoding="utf-8")
        assert "FromLanguage=auto" in cfg
        # Galgame capture, low-latency endpoint, anti-softlock & anti-stutter settings
        assert "Endpoint=UL10nForgeTranslate" in cfg
        assert "FallbackEndpoint=CustomTranslate" in cfg
        assert "DelaySeconds=0.1" in cfg
        assert f"MaxBatchSize={min(4, svc.settings().local_concurrency)}" in cfg
        assert "MaxCharactersPerTranslation=1200" in cfg
        assert "TextGetterCompatibilityMode=True" in cfg
        assert "DisableTextMeshProScrollInEffects=False" in cfg
        assert "IgnoreVirtualTextSetterCallingRules=False" in cfg
        assert "EnableTextMesh=False" in cfg
        assert "CacheRegexLookups=True" in cfg
        assert "CacheRegexPatternResults=True" in cfg
        assert "CacheWhitespaceDifferences=True" in cfg
        assert "CacheParsedTranslations=True" in cfg
        assert "EnableTextureScanOnSceneLoad=False" in cfg
        assert (game_dir / "BepInEx" / "plugins" / "XUnity.AutoTranslator" / "Translators" / "UL10nForgeTranslate.dll").is_file()

        # Explicit user selection of `ja` must still be honored
        r_lang = client.patch(f"/api/projects/{pid}/source-lang", json={"source_lang": "ja"})
        assert r_lang.status_code == 200
        assert r_lang.json()["effective_source_lang"] == "ja"
        cfg2 = get_xuat_paths(game_dir)["config"].read_text(encoding="utf-8")
        assert "FromLanguage=ja" in cfg2


def test_project_store_single_pass_stats_and_burst_throttle(tmp_path: Path):
    """ProjectStore.stats() must match exact counts in a single pass and throttle burst live queries."""
    store = ProjectStore(tmp_path / "perf.db")
    try:
        store.bulk_import_pairs([(f"Line {i}", f"译文 {i}" if i % 2 == 0 else "") for i in range(40)], source="prescan")
        store.upsert_entry("Live A", "实时A", status=STATUS_TRANSLATED, source="xuat_live")
        store.upsert_entry("Edited B", "精修B", status=STATUS_EDITED, source="xuat_live", locked=True)
        store.upsert_entry("Skip C", "", status=STATUS_SKIPPED, source="prescan", locked=True)

        st = store.stats()
        assert st["total"] == 43
        assert st[STATUS_TRANSLATED] == 21
        assert st[STATUS_EDITED] == 1
        assert st[STATUS_PENDING] == 20
        assert st[STATUS_SKIPPED] == 1
        assert st["live"] == 2
        assert st["static"] == 41
        assert st["done"] == 22

        # Burst max_stale_sec returns immediately without re-scanning SQLite even right after a write
        store.upsert_entry("Live Burst", "突发译文", status=STATUS_TRANSLATED, source="xuat_live")
        st_throttled = store.stats(max_stale_sec=2.0)
        assert st_throttled["total"] == 43  # served from burst cache
        st_exact = store.stats()
        assert st_exact["total"] == 44      # exact call refreshes cleanly
    finally:
        store.close()


def test_recompiled_fontguard_v104_binaries_have_additive_scene_guard():
    """All 3 shipped UL10nForge.FontGuard DLLs must exist, embed RunSceneLoadedPass, and keep Mono lean."""
    fg_dir = APP_ROOT / "ul10n" / "resources" / "font_guard"
    for name in (
        "UL10nForge.FontGuard.Mono.dll",
        "UL10nForge.FontGuard.IL2CPP.dll",
        "UL10nForge.FontGuard.Melon.dll",
    ):
        p = fg_dir / name
        assert p.is_file(), f"Missing {p}"
        raw = p.read_bytes()
        assert b"RunSceneLoadedPass" in raw
        assert b"IsAdditiveLoadMode" in raw
        assert b"1.0.7" in raw
        if "Mono" in name:
            assert b"v2.0.50727" in raw
            assert b"System.Core" not in raw
            assert b"TextGetterCompatPatch" in raw
            assert b"SafeReplaceTextWithOriginalPrefix" in raw


def test_cloud_and_local_concurrency_settings_clamping_pool_and_llama_args(tmp_path: Path, monkeypatch):
    """End-to-end check: settings validation, httpx.Limits scaling, pool eviction, and llama-server --parallel."""
    from ul10n.engine.llm_client import LLMClient
    from ul10n.engine.runtime_manager import LlamaRuntimeManager, ManagedServer

    app = create_app(app_root=APP_ROOT, data_dir=tmp_path / "appdata")
    with TestClient(app) as client:
        # 1. Recommended defaults
        s0 = client.get("/api/settings").json()["settings"]
        assert s0["cloud_concurrency"] == 5
        assert s0["local_concurrency"] == 2

        # 2. All user-selectable presets persist cleanly
        for cc in (1, 3, 5, 10, 15, 20):
            r = client.put("/api/settings", json={"cloud_concurrency": cc})
            assert r.status_code == 200
            assert r.json()["settings"]["cloud_concurrency"] == cc
        for lc in (1, 2, 3, 4, 5):
            r = client.put("/api/settings", json={"local_concurrency": lc})
            assert r.status_code == 200
            assert r.json()["settings"]["local_concurrency"] == lc

        # 3. Out-of-range values clamp safely without error
        r_clamp = client.put("/api/settings", json={"cloud_concurrency": 999, "local_concurrency": 99})
        assert r_clamp.status_code == 200
        assert r_clamp.json()["settings"]["cloud_concurrency"] == 20
        assert r_clamp.json()["settings"]["local_concurrency"] == 5

        r_min = client.put("/api/settings", json={"cloud_concurrency": 0, "local_concurrency": -3})
        assert r_min.status_code == 200
        assert r_min.json()["settings"]["cloud_concurrency"] == 1
        assert r_min.json()["settings"]["local_concurrency"] == 1

        # 4. Pooled cloud LLMClient scales httpx.Limits & semaphore to 20 and evicts on change
        client.put(
            "/api/settings",
            json={
                "cloud_concurrency": 20,
                "translate_role": {
                    "mode": "api",
                    "base_url": "https://api.example.com/v1",
                    "api_key": "sk-test",
                    "model": "deepseek-chat",
                },
            },
        )
        svc = app.state.services
        cli20 = svc.runtime.acquire_live_translate_client(svc.settings())
        assert cli20.max_concurrency == 20
        assert cli20._limits.max_connections >= 28
        assert cli20._limits.max_keepalive_connections >= 24

        client.put("/api/settings", json={"cloud_concurrency": 3})
        cli3 = svc.runtime.acquire_live_translate_client(svc.settings())
        assert cli3 is not cli20
        assert cli3.max_concurrency == 3

        # 5. Local llama-server receives exact --parallel and scaled --ctx-size, and restarts on change
        captured_cmds: list[list[str]] = []

        class _FakeProc:
            def __init__(self):
                self.returncode = None
                self.terminated = False

            def poll(self):
                return self.returncode

            def terminate(self):
                self.terminated = True
                self.returncode = 0

            def wait(self, timeout=None):
                return 0

        fake_procs: list[_FakeProc] = []

        def _fake_popen(cmd, **kwargs):
            captured_cmds.append(list(cmd))
            p = _FakeProc()
            fake_procs.append(p)
            return p

        class _OkResp:
            status_code = 200

        rt = LlamaRuntimeManager(APP_ROOT)
        try:
            (tmp_path / "m.gguf").write_bytes(b"GGUF")
            (tmp_path / "llama-server.exe").write_bytes(b"MZ")
            monkeypatch.setattr(rt, "discover_model", lambda role: tmp_path / "m.gguf")
            monkeypatch.setattr(rt, "resolve_server_binary", lambda hw: (tmp_path / "llama-server.exe", "Vulkan", -1))
            monkeypatch.setattr("ul10n.engine.runtime_manager.subprocess.Popen", _fake_popen)
            monkeypatch.setattr("ul10n.engine.runtime_manager.httpx.get", lambda *a, **k: _OkResp())

            srv2 = rt.ensure_local_server("translate", hardware_mode="auto", parallel_slots=2)
            assert srv2.parallel_slots == 2
            assert "--parallel" in captured_cmds[-1]
            assert captured_cmds[-1][captured_cmds[-1].index("--parallel") + 1] == "2"
            assert captured_cmds[-1][captured_cmds[-1].index("--ctx-size") + 1] == "2048"
            assert "--threads" in captured_cmds[-1]

            # Changing parallel_slots from 2 -> 5 restarts server cleanly with --parallel 5 --ctx-size 5120
            srv5 = rt.ensure_local_server("translate", hardware_mode="auto", parallel_slots=5)
            assert fake_procs[0].terminated is True
            assert srv5.parallel_slots == 5
            assert captured_cmds[-1][captured_cmds[-1].index("--parallel") + 1] == "5"
            assert captured_cmds[-1][captured_cmds[-1].index("--ctx-size") + 1] == "5120"
        finally:
            rt.stop_all()


def test_true_parallel_execution_for_cloud_20_and_local_4_batches(tmp_path: Path, monkeypatch):
    """High-intensity concurrency proof: actually measure peak in-flight threads for cloud=15 and local=4."""
    import json as _json
    import threading as _threading
    from ul10n.engine.llm_client import ChatResult

    game_dir = _make_fake_mono_game(tmp_path / "ConcBench", exe_name="ConcBench.exe")
    app = create_app(app_root=APP_ROOT, data_dir=tmp_path / "appdata")

    class _MeteredClient:
        def __init__(self, *, is_cloud: bool, model: str, max_conc: int):
            self.is_cloud = is_cloud
            self.model = model
            self.max_concurrency = max_conc
            self.total_tokens = 0
            self._lock = _threading.Lock()
            self._sem = _threading.BoundedSemaphore(max_conc)
            self.active = 0
            self.peak = 0
            self.calls = 0

        def chat(self, messages, temperature=0.2, max_tokens=1024):
            with self._sem:
                with self._lock:
                    self.active += 1
                    self.calls += 1
                    if self.active > self.peak:
                        self.peak = self.active
                try:
                    time.sleep(0.035)
                    user_msg = messages[-1]["content"]
                    if self.is_cloud and user_msg.strip().startswith("{"):
                        payload = _json.loads(user_msg)
                        out = {k: f"云端中文_{v}" for k, v in payload.items()}
                        return ChatResult(content=_json.dumps(out, ensure_ascii=False), prompt_tokens=30, completion_tokens=20)
                    last_line = user_msg.splitlines()[-1].strip()
                    return ChatResult(content=f"本地中文_{last_line}", prompt_tokens=6, completion_tokens=4)
                finally:
                    with self._lock:
                        self.active -= 1

        def close(self):
            pass

    with TestClient(app) as client:
        pid = client.post("/api/projects/open", json={"game_dir": str(game_dir)}).json()["project"]["id"]
        svc = app.state.services
        store = svc.project_store(pid)

        # Case A: Cloud batch at concurrency = 15 over 180 entries (12 chunks of 15) -> true high parallelism!
        store.bulk_import_pairs([(f"Quest objective item alpha {i}", "") for i in range(180)], source="prescan")
        client.put(
            "/api/settings",
            json={
                "cloud_concurrency": 15,
                "translate_role": {
                    "mode": "api",
                    "base_url": "https://api.example.com/v1",
                    "api_key": "sk-test",
                    "model": "deepseek-chat",
                },
            },
        )
        metered_cloud = _MeteredClient(is_cloud=True, model="deepseek-chat", max_conc=15)
        monkeypatch.setattr(svc.runtime, "create_client_for_role", lambda role, cfg, **kw: metered_cloud)

        r_start = client.post(f"/api/projects/{pid}/tasks/translate", json={"include_failed": True})
        assert r_start.status_code == 200
        deadline = time.monotonic() + 15.0
        while time.monotonic() < deadline:
            t_st = client.get("/api/tasks/current").json()["task"]
            if t_st and t_st["status"] in ("completed", "failed", "cancelled"):
                break
            time.sleep(0.05)
        assert t_st["status"] == "completed", f"Task failed: {t_st}"
        assert metered_cloud.peak >= 6, f"Expected true cloud batch concurrency >=6, got peak={metered_cloud.peak}"
        assert metered_cloud.peak <= 15
        assert store.stats()["translated"] == 180

        # Case A2: Cloud batch at max concurrency = 20 over 300 entries (20 chunks of 15) -> hits 12..20 parallel!
        store.clear_entries()
        store.bulk_import_pairs([(f"High concurrency line beta {i}", "") for i in range(300)], source="prescan")
        client.put("/api/settings", json={"cloud_concurrency": 20})
        metered_cloud20 = _MeteredClient(is_cloud=True, model="deepseek-chat", max_conc=20)
        monkeypatch.setattr(svc.runtime, "create_client_for_role", lambda role, cfg, **kw: metered_cloud20)

        r_start20 = client.post(f"/api/projects/{pid}/tasks/translate", json={"include_failed": True})
        assert r_start20.status_code == 200
        deadline = time.monotonic() + 15.0
        while time.monotonic() < deadline:
            t_st20 = client.get("/api/tasks/current").json()["task"]
            if t_st20 and t_st20["status"] in ("completed", "failed", "cancelled"):
                break
            time.sleep(0.05)
        assert t_st20["status"] == "completed", f"Task failed: {t_st20}"
        assert metered_cloud20.peak >= 12, f"Expected cloud=20 peak >=12, got {metered_cloud20.peak}"
        assert metered_cloud20.peak <= 20
        assert store.stats()["translated"] == 300

        # Case A3: Cloud batch at concurrency = 1 -> strictly sequential (peak == 1)!
        store.clear_entries()
        store.bulk_import_pairs([(f"Single thread line gamma {i}", "") for i in range(45)], source="prescan")
        client.put("/api/settings", json={"cloud_concurrency": 1})
        metered_cloud1 = _MeteredClient(is_cloud=True, model="deepseek-chat", max_conc=1)
        monkeypatch.setattr(svc.runtime, "create_client_for_role", lambda role, cfg, **kw: metered_cloud1)

        r_start1 = client.post(f"/api/projects/{pid}/tasks/translate", json={"include_failed": True})
        assert r_start1.status_code == 200
        deadline = time.monotonic() + 15.0
        while time.monotonic() < deadline:
            t_st1 = client.get("/api/tasks/current").json()["task"]
            if t_st1 and t_st1["status"] in ("completed", "failed", "cancelled"):
                break
            time.sleep(0.05)
        assert t_st1["status"] == "completed", f"Task failed: {t_st1}"
        assert metered_cloud1.peak == 1
        assert store.stats()["translated"] == 45

        # Case B: Local batch at concurrency = 4 over 24 entries -> peak must hit 4 (not capped at 1 or 2)
        store.clear_entries()
        store.bulk_import_pairs([(f"Local dialogue sentence {i}", "") for i in range(24)], source="prescan")
        client.put(
            "/api/settings",
            json={
                "local_concurrency": 4,
                "translate_role": {"mode": "local", "base_url": "", "api_key": "", "model": ""},
            },
        )
        metered_local = _MeteredClient(is_cloud=False, model="HY-MT3-1.8B", max_conc=4)
        monkeypatch.setattr(svc.runtime, "create_client_for_role", lambda role, cfg, **kw: metered_local)

        r_start2 = client.post(f"/api/projects/{pid}/tasks/translate", json={"include_failed": True})
        assert r_start2.status_code == 200
        deadline = time.monotonic() + 15.0
        while time.monotonic() < deadline:
            t_st2 = client.get("/api/tasks/current").json()["task"]
            if t_st2 and t_st2["status"] in ("completed", "failed", "cancelled"):
                break
            time.sleep(0.05)
        assert t_st2["status"] == "completed", f"Task failed: {t_st2}"
        assert metered_local.peak == 4, f"Expected exact local concurrency peak=4, got {metered_local.peak}"
        assert store.stats()["translated"] == 24


def test_fast_endpoint_il2cpp_melon_cleanup_and_vn_control_tags(tmp_path: Path, monkeypatch):
    """Verify UL10nForgeTranslate.dll across Mono/IL2CPP/Melon, VN control-tag freeze, and 2-item cloud micro-batch."""
    import json as _json
    from ul10n.core.hook_deployer import uninstall_hook
    from ul10n.core.models import GameInfo
    from ul10n.core.quality import protect_inline_markup, restore_inline_markup
    from ul10n.engine.llm_client import ChatResult

    # 1. VN dialogue control-tag protection (prevents dialogue-advancement soft-locks from corrupted tags!)
    vn_line = "Wait a second... [wait=0.5][em1]Hero[/em1]{w=0.3} are you ready?[p]"
    masked, outer, frozen = protect_inline_markup(vn_line)
    for tag in ("[wait=0.5]", "[em1]", "[/em1]", "{w=0.3}", "[p]"):
        assert tag not in masked
        assert any(raw == tag for _tok, raw in frozen)
    restored = restore_inline_markup(masked.replace("Wait a second...", "等一下……").replace("Hero", "勇者").replace("are you ready?", "你准备好了吗？"), outer, frozen)
    for tag in ("[wait=0.5]", "[em1]", "[/em1]", "{w=0.3}", "[p]"):
        assert tag in restored

    # Normal spaced English bracket UI text must NOT be frozen!
    ui_line = "[Press E to open door]"
    masked_ui, _o2, frozen_ui = protect_inline_markup(ui_line)
    assert masked_ui == ui_line and not frozen_ui

    # 2. IL2CPP BepInEx & MelonLoader deploy + config differences + clean uninstall
    il2_dir = tmp_path / "Il2FastGame"
    (il2_dir / "Il2FastGame_Data" / "il2cpp_data" / "Metadata").mkdir(parents=True)
    (il2_dir / "Il2FastGame.exe").write_bytes(b"MZ")
    (il2_dir / "GameAssembly.dll").write_bytes(b"MZ")
    info_il2 = GameInfo(
        game_dir=str(il2_dir),
        name="Il2FastGame",
        executable=str(il2_dir / "Il2FastGame.exe"),
        data_dir=str(il2_dir / "Il2FastGame_Data"),
        runtime_type="il2cpp",
        arch="x64",
        unity_version="2022.3.61f1",
        is_unity=True,
    )
    res_bep = deploy_hook(info_il2, app_root=APP_ROOT, project_id="pil2", server_port=18765, live_concurrency=10)
    bep_ep = il2_dir / "BepInEx" / "plugins" / "XUnity.AutoTranslator" / "Translators" / "UL10nForgeTranslate.dll"
    assert bep_ep.is_file()
    cfg_il2 = get_xuat_paths(il2_dir, "bepinex")["config"].read_text(encoding="utf-8")
    assert "Endpoint=UL10nForgeTranslate" in cfg_il2
    assert "MaxConcurrency=10" in cfg_il2
    assert "DelaySeconds=0.1" in cfg_il2  # XUnity strictly rejects < 0.1f in InitializationContext.SetTranslationDelay!
    assert "TextGetterCompatibilityMode=False" in cfg_il2  # IL2CPP does not support TextGetterCompatHooks
    assert "IgnoreVirtualTextSetterCallingRules=True" in cfg_il2
    assert "DisableTextMeshProScrollInEffects=False" in cfg_il2
    uninstall_hook(il2_dir, res_bep.manifest)
    assert not bep_ep.exists()

    # 3. 2-item speaker + dialogue live POST micro-batches into ONE single cloud API call (50% latency cut!)
    mono_dir = _make_fake_mono_game(tmp_path / "TwoLineVN", exe_name="TwoLineVN.exe")
    app = create_app(app_root=APP_ROOT, data_dir=tmp_path / "appdata2")
    call_count = {"n": 0}

    class _BatchSpy:
        is_cloud = True
        model = "deepseek-chat"
        total_tokens = 40

        def chat(self, messages, temperature=0.2, max_tokens=1024):
            call_count["n"] += 1
            payload = _json.loads(messages[-1]["content"])
            return ChatResult(
                content=_json.dumps({k: f"译_{v}" for k, v in payload.items()}, ensure_ascii=False),
                prompt_tokens=20,
                completion_tokens=20,
            )

        def close(self):
            pass

    with TestClient(app) as client:
        pid = client.post("/api/projects/open", json={"game_dir": str(mono_dir)}).json()["project"]["id"]
        client.put(
            "/api/settings",
            json={
                "cloud_concurrency": 10,
                "translate_role": {
                    "mode": "api",
                    "base_url": "https://api.example.com/v1",
                    "api_key": "sk-test",
                    "model": "deepseek-chat",
                },
            },
        )
        svc = app.state.services
        monkeypatch.setattr(svc.runtime, "create_client_for_role", lambda role, cfg, **kw: _BatchSpy())

        resp = client.post(
            f"/xuat/translate/{pid}",
            json={"texts": ["Alice", "Good morning, let us head to the shrine!"]},
        )
        assert resp.status_code == 200
        trs = resp.json()["translations"]
        assert len(trs) == 2
        assert trs[0] == "译_Alice"
        assert "译_Good morning" in trs[1]
        assert call_count["n"] == 1, f"Expected 1 micro-batched cloud call for 2 lines, got {call_count['n']}"



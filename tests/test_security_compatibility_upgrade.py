"""Security & Game Compatibility Upgrade Test Suite."""
from __future__ import annotations

import gc
import struct
from pathlib import Path
from unittest.mock import patch

import pytest

from ul10n.core.text_scanner import (
    _looks_like_noise_display,
    _scan_length_prefixed_utf8,
    scan_unity_static_texts_detailed,
)

APP_ROOT = Path(__file__).resolve().parents[1]


# ── Task 1: Static Scanner Absolute Safety & Anti-Pollution ────────────


def test_static_scanner_blocks_corrupt_encrypted_bundles_and_releases_handles(tmp_path: Path):
    """Corrupt/encrypted bundles must be skipped before UnityPy parsing and all handles closed immediately."""
    game_dir = tmp_path / "CorruptGame"
    data_dir = game_dir / "CorruptGame_Data"
    aa_dir = data_dir / "StreamingAssets" / "aa" / "StandaloneWindows64"
    aa_dir.mkdir(parents=True)
    (game_dir / "CorruptGame.exe").write_bytes(b"MZ")
    gm = data_dir / "globalgamemanagers"
    gm.write_bytes(b"\x00" * 32 + b"2022.3.20f1\x00")
    sh0 = data_dir / "sharedassets0.assets"
    sh0.write_bytes(b"\xde\xad\xbe\xef" * 64)
    enc_bundle = aa_dir / "ui_encrypted.bundle"
    enc_bundle.write_bytes(b"FAKE_XOR_ENCRYPTED_BUNDLE_PAYLOAD" * 16)

    import UnityPy

    loaded_paths: list[str] = []
    real_load = UnityPy.load

    def tracking_load(*args, **kwargs):
        loaded_paths.extend(str(a) for a in args)
        return real_load(*args, **kwargs)

    gc.disable()
    try:
        with patch.object(UnityPy, "load", side_effect=tracking_load):
            rep = scan_unity_static_texts_detailed(game_dir)
        # Encrypted/non-Unity bundle must be rejected before handing to UnityPy C-extensions
        assert not any("ui_encrypted.bundle" in p for p in loaded_paths)
        assert rep.texts == []
        # All files must be unlocked immediately (zero lingering FDs)
        gm.rename(data_dir / "globalgamemanagers.renamed")
        sh0.rename(data_dir / "sharedassets0.assets.renamed")
        enc_bundle.rename(aa_dir / "ui_encrypted.bundle.renamed")
    finally:
        gc.enable()
        gc.collect()


def test_static_scanner_skips_oversized_assets_and_respects_time_budget(tmp_path: Path, monkeypatch):
    """Static scanner must bound single/total asset sizes and wall-clock scan time."""
    from ul10n.core import text_scanner

    game_dir = tmp_path / "HugeGame"
    data_dir = game_dir / "HugeGame_Data"
    data_dir.mkdir(parents=True)
    (game_dir / "HugeGame.exe").write_bytes(b"MZ")
    (data_dir / "globalgamemanagers").write_bytes(b"\x00" * 32 + b"2022.3.20f1\x00")
    big = data_dir / "sharedassets0.assets"
    big.write_bytes(b"\x00" * 4096)

    monkeypatch.setattr(text_scanner, "_MAX_SINGLE_ASSET_BYTES", 1024)
    files = text_scanner._collect_safe_asset_files(data_dir)
    assert big not in files
    assert (data_dir / "globalgamemanagers") in files


def test_static_scanner_blocks_symlink_or_outside_data_dir(tmp_path: Path):
    """Static scanner must never open or traverse files resolving outside *_Data."""
    from ul10n.core import text_scanner

    outside = tmp_path / "secret.txt"
    outside.write_text("top-secret", encoding="utf-8")
    data_dir = tmp_path / "Game" / "Game_Data"
    data_dir.mkdir(parents=True)
    assert text_scanner._is_safe_regular_file(outside, data_dir) is False

    inside = data_dir / "level0"
    inside.write_bytes(b"ok")
    assert text_scanner._is_safe_regular_file(inside, data_dir) is True


def test_static_scanner_filters_keycaps_literals_guids_and_font_noise():
    """Keycaps, boolean/null literals, GUIDs, hex colors & shader/font names must never pollute static scan."""
    for bad in (
        "E",
        "F",
        "[E]",
        "[Space]",
        "[Enter]",
        "(Return)",
        "WASD",
        "LMB",
        "RMB",
        "Ctrl+C",
        "true",
        "false",
        "null",
        "NaN",
        "550e8400-e29b-41d4-a716-446655440000",
        "#FF00AA",
        "NotoSans SDF",
        "TextMeshPro/Mobile/Distance Field",
        "{0}",
        "%s",
        "{{A}}",
    ):
        assert _looks_like_noise_display(bad) is True, f"Should filter noisy token: {bad!r}"

    for good in (
        "Press E to interact",
        "New Game",
        "Start Mission",
        "Continue",
        "Save Progress",
        "Hello, welcome back!",
        "Return",
        "Enter",
        "Delete",
        "Home",
        "End",
        "Space",
    ):
        assert _looks_like_noise_display(good) is False, f"Should keep valid UI text: {good!r}"


def test_il2cpp_raw_utf8_scan_bounds_and_drops_trailing_metadata():
    """IL2CPP raw display scan must skip leading noise/metadata before counting max_items and keep real display text."""
    def _lp(s: str) -> bytes:
        b = s.encode("utf-8")
        pad = (-len(b)) & 3
        return struct.pack("<I", len(b)) + b + (b"\x00" * pad)

    raw = (
        b"\x00" * 28
        + _lp("UI_Title_01")
        + _lp("New Text")
        + _lp("LiberationSans SDF Material")
        + _lp("Press E to open the gate")
        + _lp("TextMeshPro/Mobile/Distance Field")
        + _lp("Extra trailing debug text 1")
        + _lp("Extra trailing debug text 2")
    )
    extracted = _scan_length_prefixed_utf8(raw)
    assert extracted[0] == "Press E to open the gate"
    assert len(extracted) <= 2
    assert not any("LiberationSans" in s or "Distance Field" in s or "UI_Title_01" in s for s in extracted)


# ── Task 2: Application, Deployment & Zero-PowerShell Security Hardening ──


def test_ascii_launch_bridge_uses_native_winapi_without_powershell(tmp_path: Path):
    """Creating an ASCII launch junction must NEVER invoke powershell.exe / -EncodedCommand."""
    import os
    import subprocess

    from ul10n.core.hook_deployer import ensure_ascii_launch_dir

    jp_dir = tmp_path / "テスト_ゲーム"
    jp_dir.mkdir(parents=True)
    sentinel = jp_dir / "game.txt"
    sentinel.write_text("safe", encoding="utf-8")
    junc_root = tmp_path / "run_root"

    with patch.object(subprocess, "run", side_effect=AssertionError("Must not spawn subprocess/PowerShell!")):
        launch_dir, used, _note = ensure_ascii_launch_dir(jp_dir, "proj_sec", junction_roots=(junc_root,))
    try:
        assert used is True
        assert str(launch_dir).isascii()
        assert (launch_dir / "game.txt").read_text(encoding="utf-8") == "safe"
    finally:
        if os.path.lexists(launch_dir) and launch_dir != jp_dir:
            try:
                os.rmdir(launch_dir)
            except OSError:
                pass
        assert sentinel.read_text(encoding="utf-8") == "safe"


def test_safe_extract_zip_blocks_symlinks_and_zip_bombs(tmp_path: Path):
    """_safe_extract_zip must reject Unix symlink zip entries and oversized zip bombs."""
    import zipfile

    from ul10n.core.hook_deployer import _safe_extract_zip

    # 1. Symlink entry in zip
    sym_zip = tmp_path / "symlink.zip"
    with zipfile.ZipFile(sym_zip, "w") as zf:
        zi = zipfile.ZipInfo("evil_link")
        zi.create_system = 3  # Unix
        zi.external_attr = (0o120777 << 16)
        zf.writestr(zi, "../outside.txt")
    with pytest.raises(ValueError, match="符号链接"):
        _safe_extract_zip(sym_zip, tmp_path / "dest1")

    # 2. Zip bomb exceeding max uncompressed bytes
    bomb_zip = tmp_path / "bomb.zip"
    with zipfile.ZipFile(bomb_zip, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("big.bin", b"\x00" * (2 * 1024 * 1024))
    with patch("ul10n.core.hook_deployer._MAX_ZIP_EXTRACT_BYTES", 512 * 1024):
        with pytest.raises(ValueError, match="体积超限"):
            _safe_extract_zip(bomb_zip, tmp_path / "dest2")

    # 3. NTFS mixed-case existing directory must NOT trigger false-positive symlink rejection
    dest3 = tmp_path / "dest3"
    (dest3 / "bepinex" / "core").mkdir(parents=True)
    case_zip = tmp_path / "case.zip"
    with zipfile.ZipFile(case_zip, "w") as zf:
        zf.writestr("BepInEx/core/ok.txt", "hello")
    written, _created = _safe_extract_zip(case_zip, dest3)
    assert "BepInEx/core/ok.txt" in written
    assert (dest3 / "bepinex" / "core" / "ok.txt").read_text(encoding="utf-8") == "hello"


def test_deploy_blocks_overwriting_foreign_proxy_dll_and_loader_mismatch(tmp_path: Path):
    """Deploying BepInEx must NOT silently clobber an unknown non-BepInEx winhttp.dll."""
    from ul10n.core.game_detector import detect_game
    from ul10n.core.hook_deployer import deploy_hook

    game_dir = tmp_path / "CustomProxyGame"
    (game_dir / "CustomProxyGame_Data" / "Managed").mkdir(parents=True)
    (game_dir / "CustomProxyGame.exe").write_bytes(b"MZ" + b"\x00" * 64)
    (game_dir / "UnityPlayer.dll").write_bytes(b"MZ" + b"\x00" * 64)
    foreign_dll = game_dir / "winhttp.dll"
    foreign_dll.write_bytes(b"FOREIGN_THIRD_PARTY_PROXY_DLL")

    info = detect_game(game_dir)
    with pytest.raises(RuntimeError, match="winhttp\\.dll"):
        deploy_hook(info, app_root=APP_ROOT, project_id="fp1", server_port=18765, loader="bepinex")
    # Original foreign DLL must remain untouched
    assert foreign_dll.read_bytes() == b"FOREIGN_THIRD_PARTY_PROXY_DLL"

    # However, if doorstop_config.ini exists (e.g. broken BepInEx install whose core was wiped by AV),
    # redeploying BepInEx must be allowed so repair succeeds cleanly.
    (game_dir / "doorstop_config.ini").write_text("[General]\nenabled=true\n", encoding="utf-8")
    res = deploy_hook(info, app_root=APP_ROOT, project_id="fp1", server_port=18765, loader="bepinex")
    assert res.loader == "bepinex"
    assert (game_dir / "BepInEx" / "core").is_dir()


def test_server_blocks_unc_device_paths_extended_ssrf_and_emits_csp(tmp_path: Path):
    """Server must block UNC/device paths (NTLM leak), extended cloud metadata IPs, and emit strict CSP."""
    from fastapi.testclient import TestClient

    from ul10n.server.app import _validate_api_base_url, create_app

    for bad_url in (
        "http://100.100.100.200/latest/meta-data/",
        "http://[fd00:ec2::254]/latest/meta-data/",
        "http://[fe80::1]/v1",
    ):
        with pytest.raises(ValueError):
            _validate_api_base_url(bad_url)

    app = create_app(app_root=APP_ROOT, data_dir=tmp_path / "data")
    with TestClient(app) as client:
        for evil_path in (
            r"\\attacker.example\share\game",
            "//attacker.example/share/game",
            r"\\.\PhysicalDrive0",
            r"\\?\C:\Windows",
        ):
            r = client.post("/api/projects/open", json={"game_dir": evil_path})
            assert r.status_code == 400, f"Expected 400 for {evil_path!r}, got {r.status_code}"

        r_idx = client.get("/")
        assert r_idx.status_code == 200
        csp = r_idx.headers.get("Content-Security-Policy") or ""
        assert "script-src 'self'" in csp
        assert "frame-ancestors 'none'" in csp
        assert r_idx.headers.get("Referrer-Policy") == "no-referrer"


def test_is_translatable_protects_keycaps_and_literals_without_blocking_ui():
    """Keycaps and boolean/null literals must be skipped so Enum.Parse/KeyCode interactions never break."""
    from ul10n.core.quality import is_translatable

    for skip in (
        "E", "F", "X", "[E]", "[Space]", "[Enter]", "(Return)", "Ctrl+C",
        "WASD", "LMB", "RMB", "ESC", "F12", "true", "false", "null", "NaN", "60fps",
    ):
        assert is_translatable(skip) is False, f"Should not translate technical/keycap token: {skip!r}"

    for keep in (
        "Play", "Yes", "No", "On", "Off", "Return", "Enter", "Delete", "Home", "End", "Space", "None",
        "Press E to open", "Save Game", "こんにちは",
    ):
        assert is_translatable(keep) is True, f"Should keep valid UI/dialogue text: {keep!r}"


# ── Task 3: Recompiled C# Plugin Safety Verification ───────────────────


def test_rebuilt_csharp_plugins_embed_crash_and_softlock_fixes():
    """Verify all 4 recompiled C# plugins contain Unity 6 / InputField / IL2CPP / Hook safety fixes."""
    fg_dir = APP_ROOT / "ul10n" / "resources" / "font_guard"
    for name in (
        "UL10nForge.FontGuard.Mono.dll",
        "UL10nForge.FontGuard.IL2CPP.dll",
        "UL10nForge.FontGuard.Melon.dll",
    ):
        raw = (fg_dir / name).read_bytes()
        assert b"IsOwnedByInputField" in raw
        assert b"UnloadAssetBundleSafe" in raw
        assert "FindObjectsByType".encode("utf-16le") in raw
        assert "isActiveAndEnabled".encode("utf-16le") in raw
        if "IL2CPP" in name:
            assert b"_loggedIl2CppFontFallbackSkip" in raw
            assert "add_willRenderCanvases".encode("utf-16le") in raw
            assert "add_onBeforeRender".encode("utf-16le") in raw
            assert "add_onPreCull".encode("utf-16le") in raw
        if "Mono" in name:
            assert b"v2.0.50727" in raw
            assert b"System.Core" not in raw
            assert "XUnity.AutoTranslator.Plugin.Core.Hooks".encode("utf-16le") in raw

    ep_raw = (APP_ROOT / "ul10n" / "resources" / "xuat_endpoint" / "UL10nForgeTranslate.dll").read_bytes()
    assert b"v2.0.50727" in ep_raw
    assert b"System.Core" not in ep_raw
    assert "http:// or https://".encode("utf-16le") in ep_raw


# ── Task 4: Unity Detection, Config & Broad Compatibility Upgrade ──────


def _make_fake_pe(path: Path, machine: int, tail_utf16: str = "") -> None:
    buf = bytearray(0x100)
    buf[0:2] = b"MZ"
    struct.pack_into("<I", buf, 0x3C, 0x80)
    buf[0x80:0x84] = b"PE\x00\x00"
    struct.pack_into("<H", buf, 0x84, machine)
    if tail_utf16:
        buf.extend(tail_utf16.encode("utf-16le"))
    path.write_bytes(bytes(buf))


def test_detector_handles_monolithic_unity5_tuanjie_arm64_helper_exes_and_nested_anticheat(tmp_path: Path):
    """Detector must probe monolithic .exe versions, Tuanjie suffixes, ARM64, filter helper EXEs, and detect nested anti-cheat."""
    from ul10n.core.game_detector import detect_game

    # 1. Monolithic Unity 2017.x (no UnityPlayer.dll) + helper EXEs + nested EasyAntiCheat
    g1 = tmp_path / "OldUnity"
    (g1 / "OldUnity_Data" / "Managed").mkdir(parents=True)
    (g1 / "Alpha_Data").mkdir(parents=True)  # decoy *_Data without matching exe
    _make_fake_pe(g1 / "BugSplatHD64.exe", 0x8664)
    _make_fake_pe(g1 / "ZFGameBrowser.exe", 0x8664)
    _make_fake_pe(g1 / "OldUnity.exe", 0x8664, tail_utf16="FileVersion\x002017.4.40f1\x00")
    (g1 / "EasyAntiCheat").mkdir()
    (g1 / "EasyAntiCheat" / "EasyAntiCheat_EOS.exe").write_bytes(b"MZ")

    info1 = detect_game(g1)
    assert info1.is_unity is True
    assert Path(info1.executable).name == "OldUnity.exe"
    assert Path(info1.data_dir).name == "OldUnity_Data"
    assert info1.unity_version == "2017.4.40f1"
    assert "EasyAntiCheat" in info1.protection_warning

    # 2. Tuanjie suffix + ARM64 PE detection
    g2 = tmp_path / "Arm64Tuanjie"
    (g2 / "Arm64Tuanjie_Data" / "il2cpp_data").mkdir(parents=True)
    (g2 / "GameAssembly.dll").write_bytes(b"MZ")
    _make_fake_pe(g2 / "UnityPlayer.dll", 0xAA64)
    _make_fake_pe(g2 / "Arm64Tuanjie.exe", 0xAA64)
    (g2 / "Arm64Tuanjie_Data" / "globalgamemanagers").write_bytes(b"\x002022.3.48t3\x00")

    info2 = detect_game(g2)
    assert info2.arch == "arm64"
    assert info2.unity_version == "2022.3.48t3"


def test_mono_legacy_unity_disables_uielements_and_sets_hide_manager_game_object(tmp_path: Path):
    """Legacy Mono (<2019 without UIElementsModule) disables EnableUIElements and sets HideManagerGameObject = true."""
    from ul10n.core.font_compat import inspect_game_font_profile
    from ul10n.core.game_detector import detect_game
    from ul10n.core.hook_deployer import deploy_hook, refresh_hook_config

    g = tmp_path / "Unity2018Mono"
    managed = g / "Unity2018Mono_Data" / "Managed"
    managed.mkdir(parents=True)
    for dll in ("mscorlib.dll", "System.dll", "UnityEngine.dll", "UnityEngine.CoreModule.dll", "UnityEngine.UI.dll", "Assembly-CSharp.dll"):
        (managed / dll).write_bytes(b"MZ")
    _make_fake_pe(g / "Unity2018Mono.exe", 0x8664)
    (g / "Unity2018Mono_Data" / "globalgamemanagers").write_bytes(b"\x002018.4.36f1\x00")

    prof = inspect_game_font_profile(g, "mono", "2018.4.36f1")
    assert prof.has_ui_elements is False

    info = detect_game(g)
    deploy_hook(info, app_root=APP_ROOT, project_id="u18m", server_port=18765)
    bep_cfg_path = g / "BepInEx" / "config" / "BepInEx.cfg"
    bep_cfg = bep_cfg_path.read_text(encoding="utf-8")
    assert "HideManagerGameObject = true" in bep_cfg
    assert "UnityLogListening = false" in bep_cfg
    xuat_cfg = (g / "BepInEx" / "config" / "AutoTranslatorConfig.ini").read_text(encoding="utf-8")
    assert "EnableUIElements=False" in xuat_cfg

    # Self-healing refresh upgrades stale HideManagerGameObject = false -> true
    bep_cfg_path.write_text(bep_cfg.replace("HideManagerGameObject = true", "HideManagerGameObject = false"), encoding="utf-8")
    refresh_hook_config(info, app_root=APP_ROOT, project_id="u18m", server_port=18765)
    assert "HideManagerGameObject = true" in bep_cfg_path.read_text(encoding="utf-8")


def test_diagnostics_detects_new_crash_softlock_port_and_missing_loader_signatures(tmp_path: Path):
    """inspect_hook_diagnostics must surface IL2CPP interop, TextGetter NRE, Canvas rebuild, arch, port, and missing-loader issues."""
    from ul10n.core.hook_deployer import inspect_hook_diagnostics

    g = tmp_path / "DiagGame"
    (g / "DiagGame_Data" / "il2cpp_data").mkdir(parents=True)
    bep = g / "BepInEx"
    (bep / "config").mkdir(parents=True)
    (bep / "LogOutput.log").write_text(
        "[Error] System.BadImageFormatException: Could not load file or assembly\n"
        "[Error] Il2CppInterop.Runtime.Il2CppException: MissingMethodException in interop\n"
        "[Error] NullReferenceException at TextGetterCompatModeHelper.ReplaceTextWithOriginal\n"
        "[Error] InvalidOperationException: Trying to add TMP for graphic rebuild while we are already inside a graphic rebuild loop.\n",
        encoding="utf-8",
    )
    (bep / "config" / "AutoTranslatorConfig.ini").write_text(
        "[UL10nForge]\nUrl=http://127.0.0.1:19999/xuat/translate/p1\n",
        encoding="utf-8",
    )

    diag = inspect_hook_diagnostics(
        g,
        loader="bepinex",
        is_unity=True,
        runtime_type="il2cpp",
        executable=str(g / "DiagGame.exe"),
        expected_server_port=18765,
        hook_deployed=True,
    )
    codes = {i["code"] for i in diag["issues"]}
    assert diag["healthy"] is False
    assert "arch_mismatch" in codes
    assert "il2cpp_interop_corrupt" in codes
    assert "textgetter_softlock" in codes
    assert "canvas_rebuild_loop" in codes
    assert "port_mismatch" in codes
    assert "missing_loader_files" in codes


# ── Task 5: Self-Healing Repair & Safe Game Launch ─────────────────────


def test_repair_hook_restores_missing_loader_and_clears_corrupt_il2cpp_interop(tmp_path: Path):
    """repair-hook must redeploy missing core loader files and clear corrupt BepInEx/interop cache."""
    from fastapi.testclient import TestClient

    from ul10n.server.app import create_app

    g = tmp_path / "BrokenIl2Cpp"
    (g / "BrokenIl2Cpp_Data" / "il2cpp_data").mkdir(parents=True)
    _make_fake_pe(g / "BrokenIl2Cpp.exe", 0x8664)
    _make_fake_pe(g / "UnityPlayer.dll", 0x8664)
    (g / "GameAssembly.dll").write_bytes(b"MZ")
    (g / "BrokenIl2Cpp_Data" / "globalgamemanagers").write_bytes(b"\x002022.3.61f1\x00")

    app = create_app(app_root=APP_ROOT, data_dir=tmp_path / "data")
    with TestClient(app) as client:
        pid = client.post("/api/projects/open", json={"game_dir": str(g)}).json()["project"]["id"]
        r_dep = client.post(f"/api/projects/{pid}/deploy", json={})
        assert r_dep.status_code == 200

        # Simulate antivirus deleting winhttp.dll + corrupt IL2CPP interop cache + error log
        (g / "winhttp.dll").unlink()
        interop_dir = g / "BepInEx" / "interop"
        interop_dir.mkdir(parents=True, exist_ok=True)
        (interop_dir / "corrupt.dll").write_bytes(b"bad")
        (g / "BepInEx" / "LogOutput.log").write_text(
            "[Error] Il2CppInterop: MissingMethodException in interop\n",
            encoding="utf-8",
        )

        r_diag = client.get(f"/api/projects/{pid}/diagnostics")
        pre_codes = {i["code"] for i in r_diag.json()["diagnostics"]["issues"]}
        assert "missing_loader_files" in pre_codes
        assert "il2cpp_interop_corrupt" in pre_codes

        r_rep = client.post(f"/api/projects/{pid}/repair-hook")
        assert r_rep.status_code == 200
        assert (g / "winhttp.dll").is_file()
        assert not interop_dir.exists()
        assert r_rep.json()["diagnostics"]["healthy"] is True


def test_launch_selects_real_unity_exe_and_blocks_arm64(tmp_path: Path):
    """launch must use detect_game().executable (never helper EXEs like ZFGameBrowser.exe) and reject ARM64."""
    import subprocess
    from fastapi.testclient import TestClient

    from ul10n.server.app import create_app

    g = tmp_path / "HelperExeGame"
    (g / "RealGame_Data" / "Managed").mkdir(parents=True)
    _make_fake_pe(g / "BugSplatHD64.exe", 0x8664)
    _make_fake_pe(g / "ZFGameBrowser.exe", 0x8664)
    _make_fake_pe(g / "RealGame.exe", 0x8664)
    (g / "RealGame_Data" / "globalgamemanagers").write_bytes(b"\x002022.3.15f1\x00")

    app = create_app(app_root=APP_ROOT, data_dir=tmp_path / "data")
    launched: list[list[str]] = []
    with TestClient(app) as client:
        pid = client.post("/api/projects/open", json={"game_dir": str(g)}).json()["project"]["id"]
        with patch.object(subprocess, "Popen", side_effect=lambda cmd, **kw: launched.append(list(cmd))):
            r = client.post(f"/api/projects/{pid}/launch", json={})
        assert r.status_code == 200
        assert r.json()["executable"] == "RealGame.exe"
        assert launched and Path(launched[0][0]).name == "RealGame.exe"

        # ARM64 game must be rejected cleanly with 400
        g_arm = tmp_path / "ArmGame"
        (g_arm / "ArmGame_Data" / "il2cpp_data").mkdir(parents=True)
        _make_fake_pe(g_arm / "UnityPlayer.dll", 0xAA64)
        _make_fake_pe(g_arm / "ArmGame.exe", 0xAA64)
        (g_arm / "GameAssembly.dll").write_bytes(b"MZ")
        pid_arm = client.post("/api/projects/open", json={"game_dir": str(g_arm)}).json()["project"]["id"]
        r_arm = client.post(f"/api/projects/{pid_arm}/launch", json={})
        assert r_arm.status_code == 400


# ── Task 6: Repository-Wide Static Security Audit Gate ─────────────────


def test_static_security_audit_passes_with_zero_findings():
    """Automated Python AST + C# + Web static security scan must report zero issues."""
    import importlib.util

    spec = importlib.util.spec_from_file_location("static_security_audit", APP_ROOT / "tools" / "static_security_audit.py")
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    findings = mod.run_audit()
    assert findings == [], f"Static security audit reported issues: {findings}"


# ── Task 7: Unity 6000.6 IL2CPP Metadata v108 & IMGUI/TextMesh Auto-Detection ──


def test_il2cpp_metadata_v108_preflight_and_log_diagnostics(tmp_path: Path):
    """Unity 6000.6+ IL2CPP metadata v108 must be detected pre-flight and from logs without misleading cache-corrupt advice."""
    from ul10n.core.font_compat import read_il2cpp_metadata_version
    from ul10n.core.hook_deployer import inspect_hook_diagnostics

    g = tmp_path / "Unity66Game"
    meta = g / "Unity66Game_Data" / "il2cpp_data" / "Metadata" / "global-metadata.dat"
    meta.parent.mkdir(parents=True)
    meta.write_bytes(
        struct.pack("<Ii", 0xFAB11BAF, 108)
        + b"\x00OnGUI\x00GUIStyle\x00GUILayout\x00GUIContent\x00TextMesh\x00"
    )
    (g / "Unity66Game.exe").write_bytes(b"MZ")
    (g / "GameAssembly.dll").write_bytes(b"MZ")

    assert read_il2cpp_metadata_version(g) == 108

    # 1. Pre-flight (before any BepInEx log exists) must already warn about v108 & IL2CPP IMGUI
    diag_pre = inspect_hook_diagnostics(g, loader="bepinex", runtime_type="il2cpp", arch="x64")
    codes_pre = [i["code"] for i in diag_pre["issues"]]
    assert "il2cpp_metadata_unsupported" in codes_pre
    assert "il2cpp_imgui_unsupported" in codes_pre
    assert "il2cpp_interop_corrupt" not in codes_pre
    assert diag_pre["healthy"] is False

    # 2. Post-launch with exact BepInEx 6.0.0-be.793 v108 failure log must NOT misdiagnose as corrupt cache
    log = g / "BepInEx" / "LogOutput.log"
    log.parent.mkdir(parents=True)
    log.write_text(
        "[Error  :InteropManager] Failed to generate Il2Cpp interop assemblies: "
        "System.FormatException: Unsupported metadata version found! We support 23-106, got 108\n"
        "[Fatal  :   BepInEx] Unable to execute IL2CPP chainloader, no plugins will be loaded\n",
        encoding="utf-8",
    )
    diag_post = inspect_hook_diagnostics(g, loader="bepinex", runtime_type="il2cpp", arch="x64")
    codes_post = [i["code"] for i in diag_post["issues"]]
    assert codes_post.count("il2cpp_metadata_unsupported") == 1
    assert "il2cpp_interop_corrupt" not in codes_post


def test_mono_imgui_and_textmesh_primary_game_auto_enables_hooks(tmp_path: Path):
    """Mono games using IMGUI (OnGUI/GUIStyle) & TextMesh without UGUI/TMP must auto-enable EnableIMGUI & EnableTextMesh."""
    from ul10n.core.font_compat import inspect_game_font_profile
    from ul10n.core.game_detector import detect_game
    from ul10n.core.hook_deployer import deploy_hook

    g = tmp_path / "ImguiMonoGame"
    managed = g / "ImguiMonoGame_Data" / "Managed"
    managed.mkdir(parents=True)
    _make_fake_pe(g / "ImguiMonoGame.exe", 0x8664)
    _make_fake_pe(g / "UnityPlayer.dll", 0x8664)
    (g / "ImguiMonoGame_Data" / "globalgamemanagers").write_bytes(b"\x002022.3.20f1\x00")
    for dll in ("mscorlib.dll", "System.dll", "UnityEngine.dll", "UnityEngine.CoreModule.dll", "UnityEngine.IMGUIModule.dll"):
        (managed / dll).write_bytes(b"MZ")
    (managed / "Assembly-CSharp.dll").write_bytes(
        b"MZ\x00OnGUI\x00GUIStyle\x00GUILayout\x00GUIContent\x00TextMesh\x00"
    )

    prof = inspect_game_font_profile(g, "mono", "2022.3.20f1")
    assert prof.has_imgui_primary is True
    assert prof.has_textmesh_primary is True

    info = detect_game(g)
    res = deploy_hook(info, app_root=APP_ROOT, project_id="imgui1", server_port=18765, loader="bepinex")
    ini = Path(res.config_path).read_text(encoding="utf-8")
    assert "EnableIMGUI=True" in ini
    assert "EnableTextMesh=True" in ini


def test_standard_mono_ugui_tmp_game_keeps_imgui_and_textmesh_disabled(tmp_path: Path):
    """Normal Mono games with UGUI/TMP must keep EnableIMGUI=False and EnableTextMesh=False to prevent stutter/debug noise."""
    from ul10n.core.font_compat import inspect_game_font_profile
    from ul10n.core.game_detector import detect_game
    from ul10n.core.hook_deployer import deploy_hook

    g = tmp_path / "StandardMonoGame"
    managed = g / "StandardMonoGame_Data" / "Managed"
    managed.mkdir(parents=True)
    _make_fake_pe(g / "StandardMonoGame.exe", 0x8664)
    _make_fake_pe(g / "UnityPlayer.dll", 0x8664)
    (g / "StandardMonoGame_Data" / "globalgamemanagers").write_bytes(b"\x002022.3.20f1\x00")
    for dll in ("mscorlib.dll", "System.dll", "UnityEngine.dll", "UnityEngine.CoreModule.dll", "UnityEngine.UI.dll", "Unity.TextMeshPro.dll"):
        (managed / dll).write_bytes(b"MZ")
    (managed / "Assembly-CSharp.dll").write_bytes(
        b"MZ\x00OnGUI\x00GUIStyle\x00TextMesh\x00TextMeshProUGUI\x00UnityEngine.UI\x00"
    )

    prof = inspect_game_font_profile(g, "mono", "2022.3.20f1")
    assert prof.has_imgui_primary is False
    assert prof.has_textmesh_primary is False

    info = detect_game(g)
    res = deploy_hook(info, app_root=APP_ROOT, project_id="std1", server_port=18765, loader="bepinex")
    ini = Path(res.config_path).read_text(encoding="utf-8")
    assert "EnableIMGUI=False" in ini
    assert "EnableTextMesh=False" in ini


def test_il2cpp_never_enables_imgui_hook_even_when_imgui_primary():
    """XUnity IL2CPP has no IMGUIHooks; EnableIMGUI and EnableTextMesh must stay False on IL2CPP."""
    from ul10n.core.hook_deployer import _build_xuat_config

    ini = _build_xuat_config(
        endpoint_url="http://127.0.0.1:18765/xuat/translate/p1",
        fallback_tmp_font_rel="",
        is_il2cpp=True,
        enable_imgui=True,
        enable_textmesh=True,
    )
    assert "EnableIMGUI=False" in ini
    assert "EnableTextMesh=False" in ini






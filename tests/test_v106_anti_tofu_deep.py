"""v1.0.6 Deep Anti-Tofu, Path Safety & Repair-Hook Regression Tests."""
from __future__ import annotations

import hashlib
import zipfile
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from ul10n import VERSION
from ul10n.core.font_compat import (
    ensure_dual_schema_bundle,
    font_stamp_signature,
)
from ul10n.core.fonts import resolve_bundle_file
from ul10n.core.hook_deployer import (
    _safe_extract_zip,
    inspect_hook_diagnostics,
)
from ul10n.server.app import create_app

APP_ROOT = Path(__file__).resolve().parents[1]


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def test_version_is_current():
    assert VERSION == "1.0.7"


def test_modern_tmp_bundle_preserved_byte_for_byte(tmp_path: Path):
    """Modern Unity 2020/2021/2022/6000 bundles MUST NOT be re-packed by UnityPy when require_legacy_schema=False."""
    bundle_src, _opt = resolve_bundle_file(APP_ROOT, "2021.3.40f1", "lxgwwenkai")
    assert bundle_src is not None and bundle_src.is_file()
    dst = tmp_path / bundle_src.name

    rewritten = ensure_dual_schema_bundle(
        bundle_src,
        dst,
        target_assembly="Unity.TextMeshPro",
        require_legacy_schema=False,
    )
    assert rewritten is False
    assert dst.stat().st_size == bundle_src.stat().st_size
    assert _sha256(dst) == _sha256(bundle_src), "Modern AssetBundle must remain byte-identical to pristine source!"


def test_legacy_tmp_bundle_still_gets_dual_schema_when_required(tmp_path: Path):
    """When require_legacy_schema=True on a pure modern 1.1.0 bundle, dual-schema legacy fields are populated."""
    bundle_src, _opt = resolve_bundle_file(APP_ROOT, "2021.3.40f1", "lxgwwenkai")
    assert bundle_src is not None and bundle_src.is_file()
    dst = tmp_path / bundle_src.name

    rewritten = ensure_dual_schema_bundle(
        bundle_src,
        dst,
        target_assembly="Unity.TextMeshPro",
        require_legacy_schema=True,
    )
    assert rewritten is True
    assert dst.is_file() and dst.stat().st_size > 100_000


def test_font_stamp_signature_v4_invalidates_corrupted_v3_bundles():
    import json

    sig = font_stamp_signature(
        font_id="lxgwwenkai",
        bundle_name="lxgwwenkai_sdf_u2021",
        tmp_schema="modern_110",
        tmp_assembly="Unity.TextMeshPro",
        src_mtime=12345.0,
    )
    assert len(sig) == 16
    v3_payload = json.dumps(
        {
            "v": 3,
            "font_id": "lxgwwenkai",
            "bundle_name": "lxgwwenkai_sdf_u2021",
            "tmp_schema": "modern_110",
            "tmp_assembly": "Unity.TextMeshPro",
            "src_mtime": 12345,
        },
        sort_keys=True,
    )
    v3_sig = hashlib.sha256(v3_payload.encode("utf-8")).hexdigest()[:16]
    assert sig != v3_sig, "v4 stamp must invalidate previously deployed v3 bundles so they auto-heal!"


def test_fontguard_v106_dlls_contain_il2cpp_anti_tofu_fixes():
    """All 3 compiled FontGuard v1.0.6 DLLs must include Harmony FontHelper patch, Stage E0 fontNames, and IL2CPP-safe font APIs."""
    fg_dir = APP_ROOT / "ul10n" / "resources" / "font_guard"
    for name in (
        "UL10nForge.FontGuard.Mono.dll",
        "UL10nForge.FontGuard.IL2CPP.dll",
        "UL10nForge.FontGuard.Melon.dll",
    ):
        raw = (fg_dir / name).read_bytes()
        assert VERSION.encode("ascii") in raw
        for sym in (
            b"SafeXUnityGetTextFontPrefix",
            b"PatchLoadedUnityFontFallbacks",
            b"CreateUnityFontFromSpecificFile",
            b"CreateUnityFontFromOsArray",
            b"LoadAssetBundleSafe",
        ):
            assert sym in raw, f"{name} missing {sym!r}"
        for lit in (
            "Internal_CreateFontFromPath",
            "Internal_CreateDynamicFont",
            "LoadFromMemory",
            "FontHelper",
            "GetTextFont",
        ):
            assert lit.encode("utf-16le") in raw, f"{name} missing literal {lit!r}"
        if "Mono" in name:
            assert b"v2.0.50727" in raw
            assert b"System.Core" not in raw


def test_diagnostics_catches_sarahs_house_bundle_and_unstrip_errors(tmp_path: Path):
    """Real Sarah's House BepInEx log failures must surface clear actionable diagnostics."""
    game_dir = tmp_path / "SarahsHouseMock"
    (game_dir / "SarahsHouse_Data").mkdir(parents=True)
    (game_dir / "UnityPlayer.dll").write_bytes(b"MZ")
    (game_dir / "GameAssembly.dll").write_bytes(b"MZ")
    log_path = game_dir / "BepInEx" / "LogOutput.log"
    log_path.parent.mkdir(parents=True)
    log_path.write_text(
        "[Error  :XUnity.AutoTranslator] Could not load asset bundle while loading font: BepInEx\\Translation\\zh\\Fonts\\lxgwwenkai_sdf_u2021\n"
        "[Error  :XUnity.AutoTranslator] Could not load fallback font for TextMesh Pro: BepInEx\\Translation\\zh\\Fonts\\lxgwwenkai_sdf_u2021\n"
        "[Error  :XUnity.AutoTranslator] Il2CppInterop.Runtime.Il2CppException: System.Exception: Method unstripping failed\n"
        "  at UnityEngine.Font.CreateDynamicFontFromOSFont(String fontname, Int32 size)\n",
        encoding="utf-8",
    )

    diag = inspect_hook_diagnostics(
        game_dir,
        loader="bepinex",
        runtime_type="il2cpp",
        is_unity=True,
    )
    assert diag["healthy"] is False
    codes = {i["code"] for i in diag["issues"]}
    assert "font_bundle_load_failed" in codes
    assert "ugui_font_unstrip_failed" in codes


def test_safe_extract_zip_blocks_sibling_prefix_traversal(tmp_path: Path):
    """Zip-slip check must use Path.is_relative_to (not str.startswith) so sibling prefix dirs cannot be escaped into."""
    dest = tmp_path / "game"
    dest.mkdir()
    bad_zip = tmp_path / "bad.zip"
    with zipfile.ZipFile(bad_zip, "w") as zf:
        zf.writestr("../game_evil/pwn.txt", "nope")
    with pytest.raises(ValueError):
        _safe_extract_zip(bad_zip, dest)
    assert not (tmp_path / "game_evil" / "pwn.txt").exists()


def test_repair_hook_endpoint_refreshes_fonts_and_archives_stale_log(tmp_path: Path):
    """POST /api/projects/{id}/repair-hook force-repairs fonts/FontGuard and clears stale runtime log warnings."""
    game_dir = tmp_path / "FakeIl2CppGame"
    data_dir = game_dir / "FakeIl2CppGame_Data"
    (data_dir / "il2cpp_data" / "Metadata").mkdir(parents=True)
    (game_dir / "UnityPlayer.dll").write_bytes(b"MZ" + b"2021.3.40f1")
    (game_dir / "GameAssembly.dll").write_bytes(b"MZ")
    (game_dir / "FakeIl2CppGame.exe").write_bytes(b"MZ")
    (data_dir / "globalgamemanagers").write_bytes(b"\x00" * 32 + b"2021.3.40f1\x00")

    app = create_app(app_root=APP_ROOT, data_dir=tmp_path / "appdata")
    with TestClient(app) as client:
        r_open = client.post("/api/projects/open", json={"game_dir": str(game_dir)})
        assert r_open.status_code == 200
        pid = r_open.json()["project"]["id"]

        # Deploy first, then inject a fake corrupted bundle + old error log
        r_dep = client.post(f"/api/projects/{pid}/deploy", json={})
        assert r_dep.status_code == 200

        log_path = game_dir / "BepInEx" / "LogOutput.log"
        log_path.write_text(
            "[Error  :XUnity.AutoTranslator] Could not load asset bundle while loading font: foo\n"
            "Method unstripping failed UnityEngine.Font.CreateDynamicFontFromOSFont\n",
            encoding="utf-8",
        )
        diag_before = client.get(f"/api/projects/{pid}/diagnostics").json()["diagnostics"]
        assert diag_before["healthy"] is False

        r_rep = client.post(f"/api/projects/{pid}/repair-hook")
        assert r_rep.status_code == 200
        body = r_rep.json()
        assert body["ok"] is True
        assert body["diagnostics"]["healthy"] is True
        assert (game_dir / "BepInEx" / "LogOutput.prev.log").is_file()
        assert not log_path.exists()

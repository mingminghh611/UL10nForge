"""Regression tests for v1.0.3: 4-layer anti-tofu fonts, inline rich-text freezing, and zero-stutter live sync."""
from __future__ import annotations

from pathlib import Path

from fastapi.testclient import TestClient

from ul10n import VERSION
from ul10n.core.font_compat import inspect_game_font_profile
from ul10n.core.hook_deployer import deploy_hook, get_xuat_paths
from ul10n.core.models import GameInfo, RoleEndpointConfig
from ul10n.core.quality import check_translation_quality, protect_inline_markup, restore_inline_markup
from ul10n.engine.llm_client import ChatResult
from ul10n.server.app import create_app

APP_ROOT = Path(__file__).resolve().parents[1]


def test_inline_richtext_color_tag_freeze_and_quality_attribute_guard():
    # Screenshot 2 regression: {0}<color=yellow>Back</color> must freeze <color=yellow> so LLM cannot translate "yellow"
    src = "{0}<color=yellow>Back</color>"
    masked, outer, frozen = protect_inline_markup(src)
    assert "<color=yellow>" not in masked
    assert "yellow" not in masked
    assert masked == "{0}⟦S0⟧Back⟦S1⟧"
    restored = restore_inline_markup("{0}⟦S0⟧返回⟦S1⟧", outer, frozen)
    assert restored == "{0}<color=yellow>返回</color>"

    # Quality gate must REJECT tampered rich-text tag attributes such as <color=黄色>
    bad = check_translation_quality("{0}<color=yellow>Back", "{0}<color=黄色>返回")
    assert bad.passed is False
    assert any("标签属性" in r for r in bad.reasons)

    good = check_translation_quality("{0}<color=yellow>Back", "{0}<color=yellow>返回")
    assert good.passed is True


def test_unity6_il2cpp_and_mono_4_layer_font_deployment_and_framework_trimming(tmp_path: Path):
    # 1. Unity 6000.0 IL2CPP game must ship ALL 4 layers: OS fallback, u2022 FallbackBundle, TTF, and LegacySdf pack
    g_u6 = tmp_path / "CurseLikeU6"
    meta = g_u6 / "CurseLikeU6_Data" / "il2cpp_data" / "Metadata"
    meta.mkdir(parents=True)
    (g_u6 / "CurseLikeU6.exe").write_bytes(b"MZ")
    (g_u6 / "GameAssembly.dll").write_bytes(b"MZ")
    (meta / "global-metadata.dat").write_bytes(
        b"TMP_FontAsset\x00m_CharacterTable\x00m_GlyphTable\x00m_AtlasPopulationMode\x00CreateFontAsset\x00InternalDynamicOS\x00"
    )
    info_u6 = GameInfo(
        game_dir=str(g_u6),
        name="CurseLikeU6",
        executable=str(g_u6 / "CurseLikeU6.exe"),
        data_dir=str(g_u6 / "CurseLikeU6_Data"),
        runtime_type="il2cpp",
        arch="x64",
        unity_version="6000.0.23f1",
    )
    deploy_hook(info_u6, app_root=APP_ROOT, project_id="p_u6", server_port=18765)

    fg_ini = (g_u6 / "BepInEx" / "config" / "ul10n_fontguard.ini").read_text(encoding="utf-8")
    assert "FallbackBundle=BepInEx\\Translation\\zh\\Fonts\\notoserif_sdf_u2022" in fg_ini
    assert "LegacySdf=BepInEx\\Translation\\zh\\Fonts\\ul10n_legacy_sdf.dat" in fg_ini
    assert "FontTtf=BepInEx\\Translation\\zh\\Fonts\\NotoSerifCJKsc-Medium.ttf" in fg_ini
    assert "EnableUiToolkit=True" in fg_ini
    assert (g_u6 / "BepInEx" / "Translation" / "zh" / "Fonts" / "notoserif_sdf_u2022").is_file()
    assert (g_u6 / "BepInEx" / "Translation" / "zh" / "Fonts" / "ul10n_legacy_sdf.dat").is_file()

    # 2. Modern Mono game without NGUI / FairyGUI trims those unused XUAT framework hooks
    g_mono = tmp_path / "ModernMono"
    managed = g_mono / "ModernMono_Data" / "Managed"
    managed.mkdir(parents=True)
    (g_mono / "ModernMono.exe").write_bytes(b"MZ")
    for dll in ("UnityEngine.dll", "UnityEngine.CoreModule.dll", "UnityEngine.UI.dll", "mscorlib.dll", "Assembly-CSharp.dll"):
        (managed / dll).write_bytes(b"MZ")
    (managed / "Unity.TextMeshPro.dll").write_bytes(b"TMP_FontAsset\x00m_CharacterTable\x00m_GlyphTable\x00")
    prof = inspect_game_font_profile(g_mono, "mono", "2022.3.61f1")
    assert prof.has_ngui is False
    assert prof.has_fairygui is False

    info_mono = GameInfo(
        game_dir=str(g_mono),
        name="ModernMono",
        executable=str(g_mono / "ModernMono.exe"),
        data_dir=str(g_mono / "ModernMono_Data"),
        runtime_type="mono",
        arch="x64",
        unity_version="2022.3.61f1",
    )
    deploy_hook(info_mono, app_root=APP_ROOT, project_id="p_mono", server_port=18765)
    xuat_ini = (g_mono / "BepInEx" / "config" / "AutoTranslatorConfig.ini").read_text(encoding="utf-8")
    assert "EnableNGUI=False" in xuat_ini
    assert "EnableFairyGUI=False" in xuat_ini
    assert "EnableTextMeshPro=True" in xuat_ini


def test_live_xuat_avoids_midgame_file_rewrite_stutter_and_flushes_on_shutdown(tmp_path: Path):
    assert tuple(int(x) for x in VERSION.split(".")) >= (1, 0, 3)
    game_dir = tmp_path / "SmoothGame"
    managed = game_dir / "SmoothGame_Data" / "Managed"
    managed.mkdir(parents=True)
    (game_dir / "SmoothGame.exe").write_bytes(b"MZ")
    (managed / "Unity.TextMeshPro.dll").write_bytes(b"TMP_FontAsset\x00m_CharacterTable\x00")

    app = create_app(app_root=APP_ROOT, data_dir=tmp_path / "data")
    svc = app.state.services
    cfg = svc.settings()
    cfg.translate_role = RoleEndpointConfig(
        mode="api", base_url="https://api.example.com/v1", api_key="sk-x", model="fake-chat"
    )
    svc.global_store.save_settings(cfg)
    proj, _ = svc.open_game_dir(str(game_dir))
    svc.deploy_project_hook(proj.id)

    curated = get_xuat_paths(game_dir, proj.loader)["curated_file"]
    initial_content = curated.read_text(encoding="utf-8")

    class _FakeClient:
        model = "fake-chat"
        is_cloud = True

        def chat(self, messages, **_kw):
            return ChatResult(content="进入古老的遗迹大厅")

        def close(self):
            pass

    svc.runtime.create_client_for_role = lambda role, settings, **kw: _FakeClient()  # type: ignore[assignment]

    with TestClient(app) as client:
        r = client.get(
            f"/xuat/translate/{proj.id}",
            params={"from": "en", "to": "zh", "text": "Enter the ancient ruin hall"},
        )
        assert r.status_code == 200
        assert r.text == "进入古老的遗迹大厅"
        # During active gameplay, live translation must NOT rewrite 00_UL10nForge.txt (no FileSystemWatcher hitch!)
        assert curated.read_text(encoding="utf-8") == initial_content
        assert proj.id in svc._live_dirty_projects

    # After TestClient exits -> lifespan triggers svc.shutdown() -> flushes dirty live translations cleanly!
    final_content = curated.read_text(encoding="utf-8")
    assert "Enter the ancient ruin hall=进入古老的遗迹大厅" in final_content

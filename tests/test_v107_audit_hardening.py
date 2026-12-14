"""v1.0.7 Deep Security, Reliability, Unity Compatibility & UI Contract Tests."""
from __future__ import annotations

import csv
import io
from pathlib import Path
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient

from ul10n import VERSION
from ul10n.core.db import GlobalStore, ProjectStore
from ul10n.core.exporter import export_entries_as_format
from ul10n.core.font_compat import inspect_game_font_profile
from ul10n.core.fonts import resolve_bundle_file
from ul10n.core.game_detector import detect_game
from ul10n.core.hook_deployer import deploy_hook
from ul10n.core.models import (
    AppSettings,
    Entry,
    GameContext,
    GameProject,
    RoleEndpointConfig,
    STATUS_TRANSLATED,
    is_safe_regex_pattern,
)
from ul10n.core.quality import (
    check_translation_quality,
    clean_model_output,
    extract_placeholders,
    extract_tags,
    protect_inline_markup,
    restore_missing_tags,
)
from ul10n.core.xuat_codec import compile_xuat_regex_entry, export_xuat_file
from ul10n.engine.context_builder import parse_context_term_pairs
from ul10n.engine.llm_client import _is_loopback, strip_thinking_blocks
from ul10n.server.app import _url_origin, _validate_api_base_url, create_app
from ul10n.server.state import _validate_project_id

APP_ROOT = Path(__file__).resolve().parents[1]


# ── 1. Security Hardening (C1/C2/C4/ReDoS/CSV/SSRF) ────────────────────


def test_api_key_exfiltration_blocked_on_origin_change(tmp_path: Path):
    """Changing base_url to a different origin while keeping masked key must NOT reuse/leak saved real API key."""
    app = create_app(app_root=APP_ROOT, data_dir=tmp_path / "data")
    with TestClient(app) as client:
        # Save initial real key for deepseek
        r_set = client.put(
            "/api/settings",
            json={
                "translate_role": {
                    "mode": "api",
                    "base_url": "https://api.deepseek.com/v1",
                    "model": "deepseek-chat",
                    "api_key": "sk-real-secret-999999",
                }
            },
        )
        assert r_set.status_code == 200
        masked = r_set.json()["settings"]["translate_role"]["api_key"]
        assert masked.startswith("••••")

        # Attempt 1: PUT /api/settings redirecting base_url to attacker origin with masked key
        # Must NOT preserve/copy the stored real key across origins (wipes stored key to "")
        r_exfil = client.put(
            "/api/settings",
            json={
                "translate_role": {
                    "mode": "api",
                    "base_url": "https://attacker.example/v1",
                    "model": "deepseek-chat",
                    "api_key": masked,
                }
            },
        )
        assert r_exfil.status_code == 200
        assert app.state.services.settings().translate_role.api_key == ""

        # Re-store real key for deepseek before testing /api/runtime/models & /api/runtime/test
        client.put(
            "/api/settings",
            json={
                "translate_role": {
                    "mode": "api",
                    "base_url": "https://api.deepseek.com/v1",
                    "model": "deepseek-chat",
                    "api_key": "sk-real-secret-999999",
                }
            },
        )

        # Attempt 2: POST /api/runtime/models with attacker origin + masked key
        r_models = client.post(
            "/api/runtime/models",
            json={
                "role": "translate",
                "base_url": "https://attacker.example/v1",
                "api_key": masked,
            },
        )
        assert r_models.status_code == 400

        # Attempt 3: POST /api/runtime/test with attacker origin + masked key
        r_test = client.post(
            "/api/runtime/test",
            json={
                "mode": "api",
                "role": "translate",
                "base_url": "https://attacker.example/v1",
                "model": "deepseek-chat",
                "api_key": masked,
            },
        )
        assert r_test.status_code == 400

        # Same-origin update with masked key is still allowed and preserves the real key
        r_ok = client.put(
            "/api/settings",
            json={
                "translate_role": {
                    "mode": "api",
                    "base_url": "https://api.deepseek.com/v1",
                    "model": "deepseek-reasoner",
                    "api_key": masked,
                }
            },
        )
        assert r_ok.status_code == 200
        assert app.state.services.settings().translate_role.api_key == "sk-real-secret-999999"


def test_ssrf_and_loopback_validation():
    assert _is_loopback("http://127.0.0.1:11434/v1") is True
    assert _is_loopback("http://[::1]:11434/v1") is True
    assert _is_loopback("http://localhost:8080/v1") is True
    assert _is_loopback("http://192.168.1.25:11434/v1") is True
    # Spoofed hostname MUST NOT be treated as loopback
    assert _is_loopback("https://127.0.0.1.evil.com/v1") is False
    assert _is_loopback("https://localhost.evil.com/v1") is False
    assert _is_loopback("https://api.deepseek.com/v1") is False

    # SSRF / bad schemes blocked
    for bad in (
        "file:///etc/passwd",
        "gopher://127.0.0.1:6379/_INFO",
        "http://user:pass@api.deepseek.com/v1",
        "http://169.254.169.254/latest/meta-data/",
        "http://metadata.google.internal/computeMetadata/v1/",
    ):
        with pytest.raises(ValueError):
            _validate_api_base_url(bad)

    assert _validate_api_base_url("https://api.deepseek.com/v1") == "https://api.deepseek.com/v1"
    assert _validate_api_base_url("http://127.0.0.1:11434/v1") == "http://127.0.0.1:11434/v1"
    assert _url_origin("https://API.DeepSeek.com:443/v1") == ("https", "api.deepseek.com", 443)


def test_project_id_traversal_blocked(tmp_path: Path):
    """Path traversal project IDs must be rejected before touching SQLite files."""
    for bad_id in ("../global", "..\\global", "a/b", "a\\b", "", "bad id", "x" * 65):
        with pytest.raises(ValueError):
            _validate_project_id(bad_id)

    app = create_app(app_root=APP_ROOT, data_dir=tmp_path / "data")
    with TestClient(app) as client:
        r = client.delete("/api/projects/..%5Cglobal")
        assert r.status_code in (400, 404)
        assert (tmp_path / "data" / "global.db").is_file()


def test_local_origin_guard_protects_xuat_and_rejects_bad_host(tmp_path: Path):
    app = create_app(app_root=APP_ROOT, data_dir=tmp_path / "data")
    with TestClient(app) as client:
        # Cross-site browser Origin on /xuat/translate must be rejected
        r_origin = client.get(
            "/xuat/translate?text=Hello",
            headers={"Origin": "https://evil.example"},
        )
        assert r_origin.status_code == 403

        # Sec-Fetch-Site: cross-site on /xuat/translate must be rejected
        r_sfs = client.post(
            "/xuat/translate",
            json={"texts": ["Hello"]},
            headers={"Sec-Fetch-Site": "cross-site"},
        )
        assert r_sfs.status_code == 403

        # Non-local Host header (DNS rebinding) must be rejected fail-closed
        r_host = client.get(
            "/api/projects",
            headers={"Host": "attacker.example:17860"},
        )
        assert r_host.status_code == 403

        # Oversized batch on /xuat/translate rejected with 413
        r_big = client.post(
            "/xuat/translate",
            json={"texts": ["Hi"] * 80},
        )
        assert r_big.status_code == 413


def test_redos_regex_filter_and_settings_clamping():
    assert is_safe_regex_pattern(r"^CV:\s*") is True
    assert is_safe_regex_pattern(r"\[[A-Z0-9_]+\]") is True
    assert is_safe_regex_pattern(r"(a+)+$") is False
    assert is_safe_regex_pattern(r"([a-z]+)*$") is False
    assert is_safe_regex_pattern(r"(.*)\1") is False
    assert is_safe_regex_pattern("a" * 300) is False

    cfg = AppSettings.from_dict(
        {
            "server_port": 999999,
            "theme": "rainbow",
            "hardware_mode": "quantum",
            "translate_role": {"temperature": 99.0, "max_tokens": 9999999},
        }
    )
    assert 1024 <= cfg.server_port <= 65535
    assert cfg.theme == "dark"
    assert cfg.hardware_mode == "auto"
    assert 0.0 <= cfg.translate_role.temperature <= 2.0
    assert 64 <= cfg.translate_role.max_tokens <= 32768


def test_csv_formula_neutralization_and_atomic_xuat_export(tmp_path: Path):
    proj = GameProject(id="p1", name="TestGame", game_dir=str(tmp_path))
    entries = [
        Entry(id=1, original="=CMD|' /C calc'!A0", translation="+SUM(1,2)", status=STATUS_TRANSLATED),
        Entry(id=2, original="Line1\nLine2", translation="第一行\n第二行", status=STATUS_TRANSLATED),
    ]
    csv_bytes, _, _ = export_entries_as_format(proj, entries, "csv")
    rows = list(csv.reader(io.StringIO(csv_bytes.decode("utf-8-sig"))))
    assert rows[1][0].startswith("'=")
    assert rows[1][1].startswith("'+")

    txt_bytes, _, _ = export_entries_as_format(proj, entries, "txt")
    assert "Line1\\nLine2=第一行\\n第二行" in txt_bytes.decode("utf-8")

    # Atomic export leaves no .tmp orphan and preserves exact content
    out = tmp_path / "_AutoGeneratedTranslations.txt"
    stat = export_xuat_file(entries, out)
    assert stat.exported == 2
    assert out.is_file()
    assert not list(tmp_path.glob("*.tmp"))

    # Sequential XUAT regex compilation protects digit-adjacent ${n}
    reg = compile_xuat_regex_entry("Health %d points", "生命值 %d0 点")
    assert reg is not None
    assert reg.startswith('r:"')
    assert "${1}0" in reg


def test_db_like_escaping_and_memory_target_lang(tmp_path: Path):
    gs = GlobalStore(tmp_path / "global.db")
    try:
        gs.put_memory("100% Ready", "已就绪 100%", "zh-CN", source="manual")
        gs.put_memory("1000 Ready", "一千就绪", "zh-CN", source="manual")
        gs.put_memory("100% Ready", "準備完了 100%", "ja", source="manual")

        # Literal % must not act as SQL wildcard matching "1000 Ready"
        hits = gs.list_memory(query="100%")
        assert hits and all("%" in h["original"] for h in hits)

        # Updating zh-CN memory must not clobber ja memory for the same src_hash
        h_val = hits[0]["src_hash"]
        upd = gs.update_memory(h_val, "完全就绪 100%", target_lang="zh-CN")
        assert upd is not None and upd["translation"] == "完全就绪 100%"
        assert gs.get_memory("100% Ready", "zh-CN") == "完全就绪 100%"
        assert gs.get_memory("100% Ready", "ja") == "準備完了 100%"
    finally:
        gs.close()


# ── 2. Unity Compatibility, Quality Gate & LLM Robustness ──────────────


def test_unity_china_version_detection_and_forward_only_bundle_selection(tmp_path: Path):
    game_dir = tmp_path / "TuanjieGame"
    data_dir = game_dir / "TuanjieGame_Data"
    (data_dir / "Managed").mkdir(parents=True)
    (game_dir / "TuanjieGame.exe").write_bytes(b"MZ")
    (data_dir / "globalgamemanagers").write_bytes(b"\x00" * 32 + b"2022.3.15f1c1\x00")

    info = detect_game(game_dir)
    assert info.is_unity is True
    assert info.unity_version == "2022.3.15f1c1"

    # Forward-only font bundle fallback: Unity 2018 must NEVER receive a Unity 2022 bundle
    bundle_path, _opt = resolve_bundle_file(APP_ROOT, "2018.4.36f1", "lxgwwenkai")
    if bundle_path is not None:
        assert "u2022" not in bundle_path.name
        assert "u2021" not in bundle_path.name
        assert "u2020" not in bundle_path.name


def test_il2cpp_metadata_ui_toolkit_detection(tmp_path: Path):
    """IL2CPP builds include UIElements/UILabel metadata even when unused; must stay disabled to prevent crashes/black screens."""
    game_dir = tmp_path / "UIToolkitIl2Cpp"
    meta = game_dir / "UIToolkitIl2Cpp_Data" / "il2cpp_data" / "Metadata" / "global-metadata.dat"
    meta.parent.mkdir(parents=True)
    meta.write_bytes(
        b"\xaf\x1b\xb1\xfa"
        + b"\x00" * 64
        + b"UnityEngine.UIElements.UIDocument\x00TextElement\x00UILabel\x00FairyGUI\x00"
    )

    compat = inspect_game_font_profile(game_dir, "il2cpp", "2022.3.20f1")
    assert compat.has_ui_elements is False
    assert compat.has_ngui is False
    assert compat.has_fairygui is False

    from ul10n.core.hook_deployer import _build_xuat_config

    ini = _build_xuat_config(
        endpoint_url="http://127.0.0.1:18765/xuat/translate/p1",
        fallback_tmp_font_rel="",
        is_il2cpp=True,
        enable_ui_elements=True,
        enable_ngui=True,
        enable_fairygui=True,
    )
    assert "EnableUIElements=False" in ini
    assert "EnableNGUI=False" in ini
    assert "EnableFairyGUI=False" in ini


def test_dual_loader_conflict_blocked(tmp_path: Path):
    game_dir = tmp_path / "ConflictGame"
    (game_dir / "ConflictGame_Data").mkdir(parents=True)
    (game_dir / "GameAssembly.dll").write_bytes(b"MZ")
    (game_dir / "UnityPlayer.dll").write_bytes(b"MZ")
    (game_dir / "ConflictGame.exe").write_bytes(b"MZ")
    (game_dir / "MelonLoader").mkdir()
    (game_dir / "version.dll").write_bytes(b"MZ")

    info = detect_game(game_dir)
    with pytest.raises(RuntimeError, match="MelonLoader"):
        deploy_hook(
            info,
            app_root=APP_ROOT,
            project_id="conflict1",
            server_port=17860,
            loader="bepinex",
        )


def test_quality_gate_v107_fixes():
    # 1. TMP <#hex> color tag & <sprite "Sheet"> recognized and outer <#hex> restored
    orig = '<#FF0000>Danger</color> <sprite "Icons" name="hp">'
    tags = extract_tags(orig)
    assert any(t.startswith("<#FF0000") for t in tags)
    assert any(t.startswith("<sprite") for t in tags)
    restored = restore_missing_tags("<#FF0000>Danger</color>", "危险")
    assert restored == "<#FF0000>危险</color>"

    # 2. English UI labels like [Locked]/[Completed] MUST NOT be frozen as ⟦S0⟧
    prot, _o1, segs = protect_inline_markup("[Locked] Door")
    assert "[Locked]" in prot and not segs
    prot2, _o2, segs2 = protect_inline_markup("[Completed]")
    assert "[Completed]" in prot2 and not segs2
    # Actual VN control tags like [wait=0.5] ARE still protected
    prot3, _o3, segs3 = protect_inline_markup("Hello[wait=0.5]world")
    assert segs3 and "⟦S0⟧" in prot3

    # 3. Percentage range "50%-100%" is NOT a printf %- placeholder
    assert extract_placeholders("Damage reduced by 50%-100%.") == []
    assert check_translation_quality("Damage reduced by 50%-100%.", "伤害降低 50%-100%。").passed is True

    # 4. Hallucinated extra placeholder {1} is caught
    q_extra = check_translation_quality("Found {0} gold", "获得了 {0} 金币和 {1}")
    assert q_extra.passed is False

    # 5. All reasoning tag variants stripped cleanly (including unmatched leading </think>)
    assert strip_thinking_blocks("<thought>internal plan</thought>开始游戏") == "开始游戏"
    assert strip_thinking_blocks("reasoning trace...\n</think>\n继续游戏") == "继续游戏"
    assert strip_thinking_blocks("<think>truncated without close") == ""
    assert clean_model_output("<reasoning>check</reasoning>保存进度") == "保存进度"


def test_context_builder_extracts_non_ascii_proper_nouns():
    ctx = GameContext(
        characters=["霧島 = 雾岛", "あきら（明）", "김철수=金哲洙", "Иван=伊万"],
        terms=["星見学園=星见学园"],
    )
    pairs = parse_context_term_pairs(ctx)
    pair_map = dict((src, dst) for src, dst, _ in pairs)
    assert pair_map.get("霧島") == "雾岛"
    assert pair_map.get("あきら") == "明"
    assert pair_map.get("김철수") == "金哲洙"
    assert pair_map.get("Иван") == "伊万"
    assert pair_map.get("星見学園") == "星见学园"


def test_v107_csharp_dlls_contain_sc_probe_and_il2cpp_gc_rooting():
    fg_dir = APP_ROOT / "ul10n" / "resources" / "font_guard"
    for name in (
        "UL10nForge.FontGuard.Mono.dll",
        "UL10nForge.FontGuard.IL2CPP.dll",
        "UL10nForge.FontGuard.Melon.dll",
    ):
        raw = (fg_dir / name).read_bytes()
        assert VERSION.encode("ascii") in raw
        # Zero additive-scene FindObjectsOfTypeAll overhead / stutter regression
        assert b"RunIncrementalFontAssetPass" not in raw
        if "IL2CPP" in name:
            assert b"_sceneLoadedIl2Cpp" in raw
            assert "willRenderCanvases".encode("utf-16le") in raw
        if "Mono" in name:
            assert b"v2.0.50727" in raw
            assert b"System.Core" not in raw
            assert "Febucci.".encode("utf-16le") in raw

    ep = APP_ROOT / "ul10n" / "resources" / "xuat_endpoint" / "UL10nForgeTranslate.dll"
    ep_raw = ep.read_bytes()
    assert b"v2.0.50727" in ep_raw
    assert b"System.Core" not in ep_raw


def test_v107_differential_audit_regressions(tmp_path: Path):
    """Explicit regression guards for every P0/P1/P2 finding from the v1.0.7 differential audit."""
    from ul10n.core.quality import ExclusionMatcher, restore_inline_markup

    # P0 #1: TMP <#RRGGBB>...</color> must peel without TypeError and never peel mismatched <b>...</color>
    masked, outer, frozen = protect_inline_markup("<#FF0000>Alert</color>")
    assert masked == "Alert"
    assert outer == [("<#FF0000>", "</color>")]
    assert restore_inline_markup("警告", outer, frozen) == "<#FF0000>警告</color>"
    m_bad, o_bad, f_bad = protect_inline_markup("<b>Alert</color>")
    assert o_bad == []  # mismatched pair MUST NOT be peeled

    # P0 #2: Two-step reason_role API-key exfiltration bypass blocked
    app = create_app(app_root=APP_ROOT, data_dir=tmp_path / "data_p0")
    with TestClient(app) as client:
        r0 = client.put(
            "/api/settings",
            json={
                "translate_role": {
                    "mode": "api",
                    "base_url": "https://api.deepseek.com/v1",
                    "model": "deepseek-chat",
                    "api_key": "sk-secret-555555",
                }
            },
        )
        masked_tr = r0.json()["settings"]["translate_role"]["api_key"]
        # Step 1: Try copying masked translate key into reason_role with empty base_url
        client.put(
            "/api/settings",
            json={"reason_role": {"base_url": "", "api_key": masked_tr}},
        )
        # Step 2: Point reason_role to attacker URL while omitting api_key
        client.put(
            "/api/settings",
            json={"reason_role": {"base_url": "https://attacker.example/v1", "model": "x"}},
        )
        assert app.state.services.settings().reason_role.api_key == ""

    # P1 #3: IL2CPP DLL pins _attachedTickManaged statically
    il2_raw = (APP_ROOT / "ul10n" / "resources" / "font_guard" / "UL10nForge.FontGuard.IL2CPP.dll").read_bytes()
    assert b"_attachedTickManaged" in il2_raw

    # P1 #4: Unknown Unity version fallback prefers oldest compatible u2019 (NOT u6000)
    b_unk, _opt = resolve_bundle_file(APP_ROOT, "", "lxgwwenkai")
    if b_unk is not None:
        assert "u6000" not in b_unk.name

    # P1 #5: allow_remote=True allows non-loopback Host while still blocking cross-site Origin
    app_rem = create_app(app_root=APP_ROOT, data_dir=tmp_path / "data_rem", allow_remote=True)
    with TestClient(app_rem) as client:
        r_lan = client.get("/api/projects", headers={"Host": "192.168.1.50:17860"})
        assert r_lan.status_code == 200
        r_xsite = client.post(
            "/xuat/translate",
            json={"texts": ["Hello"]},
            headers={"Host": "192.168.1.50:17860", "Origin": "https://evil.example"},
        )
        assert r_xsite.status_code == 403

    # P1 #6: AST ReDoS filter catches nested groups, quantified alternations, and ExclusionMatcher enforces it
    for evil_re in ("((a+))+$", "(a|a)+$", "(a|aa)+$", "(a{1,5})+$", "a+a+a+a+b"):
        assert is_safe_regex_pattern(evil_re) is False
    em = ExclusionMatcher([r"re:((a+))+$"], [])
    assert em.match_source("aaaaaaaaaaaaaaaaaaaaaaaaaaaa!") is None  # did not compile as ReDoS regex

    # P1 #7: Invalid port and integer/hex/octal obfuscated IPv4 literals rejected
    for bad_url in (
        "http://example.com:99999/v1",
        "http://2852039166/latest/meta-data/",
        "http://0xa9fea9fe/latest/meta-data/",
        "http://0251.0376.0251.0376/latest/meta-data/",
    ):
        with pytest.raises(ValueError):
            _validate_api_base_url(bad_url)

    # P2 #10: Odd-sized UnityPlayer.dll UTF-16LE version detection
    odd_game = tmp_path / "OddPlayer"
    (odd_game / "OddPlayer_Data").mkdir(parents=True)
    (odd_game / "OddPlayer.exe").write_bytes(b"MZ")
    ver_utf16 = "FileVersion\x002022.3.42f1c1\x00".encode("utf-16le")
    # Make file size explicitly odd by prepending 1 byte
    (odd_game / "UnityPlayer.dll").write_bytes(b"M" + b"\x00" * 100 + ver_utf16)
    assert detect_game(odd_game).unity_version == "2022.3.42f1c1"

    # Round 2 P0 #1: Zero-width chars, trailing-dot metadata FQDN & shortened decimal IPv4 blocked
    for evil_url in (
        "http://169.254.169.254\u200b/v1",
        "http://metadata.google.internal./v1",
        "http://169.254.43518/v1",
        "http://169.16689662/v1",
    ):
        with pytest.raises(ValueError):
            _validate_api_base_url(evil_url)

    # Round 2 P0 #2: Atomic group, possessive repeat & polynomial repeat chains rejected
    for evil_re2 in ("(?>(a+)+b)", "(?:(a+)+b)++", ".*a.*a.*a.*a.*a.*b", "a{1,100000}a{1,100000}a{1,100000}b"):
        assert is_safe_regex_pattern(evil_re2) is False

    # Round 2 P1 #5 & P2 #7: multi-span restore safety, VN control tag parity, and 20%crit non-printf
    assert restore_missing_tags("<color=#FF0000>Attack</color> and <color=#00FF00>Defense</color>", "攻击和防御") == "攻击和防御"
    assert check_translation_quality("[wait=0.5]Hello there, traveler!", "你好，旅者！").passed is False
    assert check_translation_quality("[wait=0.5]Hello there, traveler!", "[wait=0.5]你好，旅者！").passed is True
    assert check_translation_quality("Gain +20%crit chance now.", "现在获得 +20%暴击率。").passed is True

    # Round 2 P2 #6: _role_cfg preserves custom reason_role.model when reason_role.base_url is blank
    from ul10n.engine.runtime_manager import LlamaRuntimeManager

    cfg_m = AppSettings(
        theme="system",
        translate_role=RoleEndpointConfig(
            mode="api", base_url="https://api.deepseek.com/v1", api_key="sk-abc", model="deepseek-chat"
        ),
        reason_role=RoleEndpointConfig(mode="api", base_url="", api_key="", model="deepseek-reasoner"),
    )
    eff_rs = LlamaRuntimeManager._role_cfg(cfg_m, "reason")
    assert eff_rs.base_url == "https://api.deepseek.com/v1"
    assert eff_rs.model == "deepseek-reasoner"
    assert eff_rs.api_key == "sk-abc"
    assert AppSettings.from_dict({"theme": "system"}).theme == "system"


def test_web_frontend_assets_and_security_headers(tmp_path: Path):
    app = create_app(app_root=APP_ROOT, data_dir=tmp_path / "data")
    with TestClient(app) as client:
        r_idx = client.get("/")
        assert r_idx.status_code == 200
        assert 'meta name="ul10n-token"' in r_idx.text
        assert f"?v={VERSION}" in r_idx.text
        assert 'id="gp-steps"' in r_idx.text
        assert 'id="sse-status-pill"' in r_idx.text
        assert 'id="fp-custom-input"' in r_idx.text
        assert 'id="sec-engine"' in r_idx.text
        assert 'id="sec-processes"' in r_idx.text
        assert 'id="sec-preferences"' in r_idx.text
        assert 'id="btn-reset-settings"' in r_idx.text
        assert 'id="settings-reload-bar"' in r_idx.text
        assert 'class="proc-table"' in r_idx.text
        assert "黑曜暗夜" not in r_idx.text
        assert r_idx.headers.get("X-Content-Type-Options") == "nosniff"
        assert r_idx.headers.get("X-Frame-Options") == "DENY"

        r_js = client.get(f"/static/app.js?v={VERSION}")
        assert r_js.status_code == 200
        assert "downloadFile(" in r_js.text
        assert "renderTaskSteps(" in r_js.text
        assert "flashInlineSaved(" in r_js.text

        r_css = client.get(f"/static/styles.css?v={VERSION}")
        assert r_css.status_code == 200
        assert "prefers-reduced-motion" in r_css.text
        assert "radial-gradient" not in r_css.text
        assert "backdrop-filter" not in r_css.text


def test_v107_stability_and_audit_hardening_regressions(tmp_path: Path):
    """Regression suite for game-crash/black-screen fixes, live reliability, DB repair, and UI contracts."""
    from ul10n.core.models import STATUS_EDITED
    from ul10n.core.text_scanner import _DISPLAY_SCRIPTS, _looks_like_noise_display
    from ul10n.engine.llm_client import LLMClient
    from ul10n.engine.translator import _description_index
    import time

    # 1. Static scanner hardening: never scrape generic UILabel scripts, Smart Strings, or engine tokens
    assert "UILabel" not in _DISPLAY_SCRIPTS
    for noisy in (
        "{0:plural:1 item|{} items}",
        "{count:choose(1|2):one|two}",
        "EventSystem",
        "Main Camera",
        "1920x1080",
        "Direct3D 11",
        "Default",
        "Packages/com.unity.ugui/Runtime",
    ):
        assert _looks_like_noise_display(noisy) is True, f"Expected noise filter to reject {noisy!r}"
    assert _looks_like_noise_display("Press E to open the door") is False

    # 2. _description_index ignores common English sentence-start stopwords
    _intro, idx = _description_index("There is a secret. While exploring, Raven unlocks the gate.")
    assert "there" not in idx
    assert "while" not in idx
    assert "raven" in idx

    # 3. LLMClient propagates TimeoutError directly without wrapping in RuntimeError
    cli = LLMClient("http://127.0.0.1:1", max_retries=2)
    try:
        with cli.deadline(time.monotonic() - 1.0):
            with pytest.raises(TimeoutError):
                cli.chat([{"role": "user", "content": "Hello"}])
    finally:
        cli.close()

    # 4. DB repair_dialogue handles 3-paragraph, whitespace-blank-line & xuat_import entries;
    #    bulk_import_pairs allows approved bundle entry to upgrade unlocked AI entry
    store = ProjectStore(tmp_path / "repair.db")
    try:
        store.upsert_entry("Hello there.", "前文1\n \n前文2\n\n你好呀。", source="xuat_import")
        assert store.repair_dialogue() == {"corrections": 1, "duplicates": 0}
        res_rep = store.repair_dialogue(apply=True)
        assert res_rep["corrections"] == 1
        assert store.get_by_original("Hello there.").translation == "你好呀。"

        store.upsert_entry("Start Game", "旧机翻开始", source="xuat_live", status=STATUS_TRANSLATED, locked=False)
        imp = store.bulk_import_pairs(
            [("Start Game", "开始游戏")],
            source="xuat_import",
            approvals={"Start Game": (STATUS_EDITED, True)},
        )
        assert imp["updated"] == 1
        row = store.get_by_original("Start Game")
        assert row.translation == "开始游戏" and row.locked is True and row.status == STATUS_EDITED
    finally:
        store.close()

    # 5. API pick-folder accepts empty JSON {} without 422, and live_cache_hits works with active exclusion rules
    app = create_app(app_root=APP_ROOT, data_dir=tmp_path / "api_data")
    svc = app.state.services
    with TestClient(app) as client:
        with patch("ul10n.server.app._pick_folder_native", return_value=""):
            r_pick = client.post("/api/projects/pick-folder", json={})
            assert r_pick.status_code == 200
            assert r_pick.json() == {"path": "", "cancelled": True}

        game_dir = tmp_path / "ExclGame"
        game_dir.mkdir()
        proj, _ = svc.open_game_dir(str(game_dir))
        st = svc.project_store(proj.id)
        svc.save_exclusion_rules(proj.id, ["BLOCKED_KEY"], [])
        ent_ok = st.upsert_entry("Open Door", "开门", status=STATUS_TRANSLATED, source="xuat_live")
        ent_locked = st.upsert_entry("BLOCKED_KEY", "已锁人工译文", status=STATUS_TRANSLATED, source="xuat_live", locked=True)
        svc.put_cached_entry(proj.id, ent_ok)
        svc.put_cached_entry(proj.id, ent_locked)
        svc.get_live_exclusion_matcher(proj.id)
        svc._legacy_tmp_cache[proj.id] = False
        # Non-excluded entry hits zero-SQLite hot cache even though exclusion rules exist
        assert svc.live_cache_hits(proj.id, ["Open Door"]) == ["开门"]
        # Locked entry matching source exclusion rule keeps its translation without overwrite/SSE spam
        r_locked = client.get(f"/xuat/translate/{proj.id}", params={"text": "BLOCKED_KEY"})
        assert r_locked.status_code == 200
        assert r_locked.text == "已锁人工译文"

    # 6. Frontend regression guards: afterSave never intercepts undo/skip/exclude, sticky header overflow visible
    js_txt = (APP_ROOT / "ul10n" / "web" / "app.js").read_text(encoding="utf-8")
    css_txt = (APP_ROOT / "ul10n" / "web" / "styles.css").read_text(encoding="utf-8")
    assert 'ev.target.closest(".btn-term-row, .btn-retrans-row")' in js_txt
    assert "showQuick(null);" in js_txt
    assert ".editor-list-card { padding: 0; overflow: visible; }" in css_txt

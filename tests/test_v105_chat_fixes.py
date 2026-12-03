"""Regression tests for v1.0.5 user-reported fixes:
1. Kimi (Moonshot) fixed-temperature & thinking parameter compatibility.
2. Hy-MT3 prompt leakage eradication, quality guard hardening & never returning corrupted text to game.
3. Per-project content exclusion rules (source skip + output pollution rejection + existing cleanup).
4. Live overlay HUD show-original setting & status synchronization.
"""
from __future__ import annotations

from pathlib import Path
from unittest.mock import patch

import httpx
from fastapi.testclient import TestClient

from ul10n.core.models import (
    Entry,
    GameContext,
    STATUS_EDITED,
    STATUS_FAILED,
    STATUS_PENDING,
    STATUS_SKIPPED,
    STATUS_TRANSLATED,
)
from ul10n.core.quality import (
    ExclusionMatcher,
    check_translation_quality,
    clean_model_output,
    is_noisy_context_line,
    is_short_ui_button,
)
from ul10n.engine import llm_client as lc
from ul10n.engine.llm_client import CLOUD_PROVIDER_PRESETS, ChatResult, LLMClient
from ul10n.engine.translator import TranslationPipeline, build_translation_messages
from ul10n.overlay.hud import InGameOverlayHUD
from ul10n.server.app import create_app

APP_ROOT = Path(__file__).resolve().parents[1]


def _json_resp(status: int, payload: dict, url: str = "https://api.moonshot.cn/v1/chat/completions") -> httpx.Response:
    return httpx.Response(status, json=payload, request=httpx.Request("POST", url))


def test_kimi_fixed_temperature_and_thinking_compat():
    # 1. Kimi preset exists
    assert any(p["id"] == "moonshot" and "moonshot.cn" in p["base_url"] for p in CLOUD_PROVIDER_PRESETS)

    # 2. Known Kimi K2.5/K2.6/K3 models proactively omit temperature & disable thinking on 1st call
    with patch.object(lc.urllib.request, "getproxies", return_value={}):
        cli = LLMClient("https://api.moonshot.cn/v1", "sk-kimi", "kimi-k2.6", max_retries=1)
        seen: list[dict] = []

        def fake_post(self_http, url, headers=None, json=None):
            seen.append(dict(json))
            if "temperature" in json and json["temperature"] != 1:
                return _json_resp(
                    400,
                    {"error": {"message": "invalid temperature: only 1 is allowed for this model", "type": "invalid_request_error"}},
                    url=url,
                )
            return _json_resp(200, {"choices": [{"message": {"content": "OK"}, "finish_reason": "stop"}]}, url=url)

        try:
            with patch.object(httpx.Client, "post", fake_post):
                reply = cli.test_connection()
            assert reply == "OK"
            assert len(seen) == 1
            assert "temperature" not in seen[0]
            assert seen[0].get("thinking") == {"type": "disabled"}
        finally:
            cli.close()

    # 3. Relay rejecting `thinking` auto-drops it and remembers for future calls
    with patch.object(lc.urllib.request, "getproxies", return_value={}):
        cli = LLMClient("https://relay.example.com/v1", "sk-kimi", "kimi-k2.5", max_retries=1)
        seen2: list[dict] = []

        def fake_post_relay(self_http, url, headers=None, json=None):
            seen2.append(dict(json))
            if "thinking" in json:
                return _json_resp(400, {"error": {"message": "unknown field: thinking"}}, url=url)
            return _json_resp(200, {"choices": [{"message": {"content": "开始游戏"}, "finish_reason": "stop"}]}, url=url)

        try:
            with patch.object(httpx.Client, "post", fake_post_relay):
                r1 = cli.chat([{"role": "user", "content": "Start"}])
                r2 = cli.chat([{"role": "user", "content": "Start"}])
            assert r1.content == "开始游戏" and r2.content == "开始游戏"
            assert "thinking" in seen2[0]
            assert "thinking" not in seen2[1]
            assert "thinking" not in seen2[2]  # learned compat: zero wasted 400 on 2nd call!
        finally:
            cli.close()

    # 4. Custom alias hitting Moonshot's exact 400 `invalid temperature: only 1 is allowed` -> omit -> if still 400, set 1.0
    with patch.object(lc.urllib.request, "getproxies", return_value={}):
        cli = LLMClient("https://relay.example.com/v1", "sk-kimi", "custom-kimi-alias", max_retries=1)
        seen3: list[dict] = []

        def fake_post_strict_temp(self_http, url, headers=None, json=None):
            seen3.append(dict(json))
            # Strict gateway that rejects both 0.0 AND omitted temperature, requiring explicit temperature=1
            if json.get("temperature") != 1.0:
                return _json_resp(
                    400,
                    {"error": {"message": "invalid temperature: only 1 is allowed for this model", "type": "invalid_request_error"}},
                    url=url,
                )
            return _json_resp(200, {"choices": [{"message": {"content": "OK"}, "finish_reason": "stop"}]}, url=url)

        try:
            with patch.object(httpx.Client, "post", fake_post_strict_temp):
                assert cli.test_connection() == "OK"
                assert cli.test_connection() == "OK"
            assert seen3[0].get("temperature") == 0.0
            assert "temperature" not in seen3[1]
            assert seen3[2].get("temperature") == 1.0
            assert seen3[3].get("temperature") == 1.0  # learned fixed temp applied immediately!
        finally:
            cli.close()


def test_hymt3_prompt_leakage_eradication_and_quality_guards(tmp_path: Path):
    ctx = GameContext(game_name="GalTest", genre="校园恋爱", setting="教室", style="自然口语")
    msgs = build_translation_messages(
        "教室の中はざわざわと騒がしい。",
        target_lang="zh-CN",
        model_name="Hy-MT3-1.8B-Q8_0",
        glossary_hits=[],
        context=ctx,
        prev_originals=["CV: あきら", "廊下を歩いて教室に向かった。"],
        short_ui=True,
    )
    prompt = msgs[0]["content"]
    # Must NEVER inject English prompt bait or noisy CV credits into Hy-MT3
    assert "Style:" not in prompt
    assert "concise UI button" not in prompt
    assert "⟦S0⟧" not in prompt
    assert "<color=" not in prompt
    assert "CV: あきら" not in prompt
    assert "廊下を歩いて教室に向かった。" in prompt
    assert "校园恋爱" in prompt

    # Minimal retry mode strips all context/neighbors cleanly
    retry_msgs = build_translation_messages(
        "教室の中はざわざわと騒がしい。",
        target_lang="zh-CN",
        model_name="Hy-MT3-1.8B-Q8_0",
        glossary_hits=[],
        context=ctx,
        prev_originals=["廊下を歩いて教室に向かった。"],
        minimal_mode=True,
    )
    retry_prompt = retry_msgs[0]["content"]
    assert "校园恋爱" not in retry_prompt
    assert "廊下を歩いて" not in retry_prompt
    assert "教室の中はざわざわと騒がしい。" in retry_prompt

    # Short UI detector must not misclassify Japanese narrative lines or CV labels
    assert is_short_ui_button("教室の中はざわざわと騒がしい") is False
    assert is_short_ui_button("CV: あきら") is False
    assert is_short_ui_button("セーブ") is True
    assert is_short_ui_button("Settings") is True
    assert is_noisy_context_line("CV: あきら") is True
    assert is_noisy_context_line("教室の中はざわざわと騒がしい。") is False

    # Quality guard catches ALL exact prompt-leakage samples from user screenshots!
    leaked_1 = (
        "CV: あきら\n"
        "Style: 简洁UI按钮/标签 (2-4汉字)\n"
        "Translate: 有人和朋友一起笑着吵闹……也有人摆弄手机打发时间。"
    )
    q1 = check_translation_quality(
        "友達と笑いながら騒いでいるやつもいれば……スマホをいじって時間を潰しているやつもいる。",
        leaked_1,
    )
    assert q1.passed is False

    leaked_2 = (
        "CV: 声优名\n"
        "⟦S0⟧: 点击\n"
        "按钮: 快进\n"
        "标签: <color=粉色>恋爱冒险</color>\n"
        "UI: 宿舍生活"
    )
    q2 = check_translation_quality("教室の中はざわざわと騒がしい。", leaked_2)
    assert q2.passed is False

    q3 = check_translation_quality("教室の中はざわざわと騒がしい。", "Style: 按钮/标签 (2-4字)")
    assert q3.passed is False

    q4 = check_translation_quality("教室の中はざわざわと騒がしい。", "教室里很吵闹 ⟦S0⟧")
    assert q4.passed is False

    q5 = check_translation_quality("教室の中はざわざわと騒がしい。", "<color=粉色>教室里很吵闹</color>")
    assert q5.passed is False

    assert check_translation_quality("教室の中はざわざわと騒がしい。", "教室里叽叽喳喳一片喧闹。").passed is True
    assert clean_model_output("Translate: 教室里一片喧闹。") == "教室里一片喧闹。"

    # End-to-end: corrupted attempt 0 triggers minimal retry -> succeeds; double failure falls back to original!
    app = create_app(app_root=APP_ROOT, data_dir=tmp_path / "data")
    svc = app.state.services
    store = svc.project_store("p_leak")

    class FlakyHyMT:
        model = "Hy-MT3-1.8B-Q8_0"
        is_cloud = False

        def __init__(self, replies):
            self.replies = list(replies)
            self.prompts = []

        def chat(self, messages, **_kw):
            self.prompts.append(messages[-1]["content"])
            return ChatResult(content=self.replies.pop(0))

        def close(self):
            pass

    pipe = TranslationPipeline(svc.global_store, store)
    c_recover = FlakyHyMT([leaked_2, "教室里叽叽喳喳一片喧闹。"])
    oc_ok = pipe.translate_one("教室の中はざわざわと騒がしい。", c_recover, source="xuat_live")
    assert oc_ok.ok is True
    assert oc_ok.translation == "教室里叽叽喳喳一片喧闹。"
    assert len(c_recover.prompts) == 2

    c_always_bad = FlakyHyMT([leaked_1, leaked_2])
    src_line = "友達と笑いながら騒いでいるやつもいれば、スマホをいじっているやつもいる。"
    oc_fail = pipe.translate_one(src_line, c_always_bad, source="xuat_live")
    assert oc_fail.ok is False
    assert oc_fail.entry.status == STATUS_FAILED
    # Must NEVER push corrupted leakage into the running game; returns original as safe fallback!
    assert oc_fail.translation == src_line
    svc.shutdown()


def test_per_project_content_exclusion_rules_live_cleanup_and_bundle(tmp_path: Path):
    game_dir = tmp_path / "ExclGame"
    (game_dir / "ExclGame_Data" / "Managed").mkdir(parents=True)
    app = create_app(app_root=APP_ROOT, data_dir=tmp_path / "data")
    svc = app.state.services

    with TestClient(app) as client:
        pid = client.post("/api/projects/open", json={"game_dir": str(game_dir)}).json()["project"]["id"]
        store = svc.project_store(pid)

        # Seed existing entries: one source to exclude, one polluted AI translation, one manually locked edit
        store.upsert_entry("CV: あきら", "声优：明", status=STATUS_TRANSLATED, source="xuat_live")
        store.upsert_entry("教室の中はざわざわと騒がしい。", "杂音垃圾_BAD_TOKEN", status=STATUS_TRANSLATED, source="xuat_live")
        store.upsert_entry("CV: LockedManual", "手动保留", status=STATUS_EDITED, source="xuat_live", locked=True)

        # Save exclusion rules via API with apply_existing=True
        r_save = client.put(
            f"/api/projects/{pid}/exclusions",
            json={
                "source_patterns": "CV:\nre:^DEBUG_\n# comment line",
                "output_patterns": ["BAD_TOKEN", "Style:"],
                "apply_existing": True,
            },
        )
        assert r_save.status_code == 200
        body = r_save.json()
        assert body["source_skipped"] == 1
        assert body["output_cleaned"] == 1
        assert body["rules"]["source_patterns"] == ["CV:", "re:^DEBUG_"]
        assert body["rules"]["output_patterns"] == ["BAD_TOKEN", "Style:"]

        # Verify DB effects (locked manual edit untouched!)
        e_cv = store.get_by_original("CV: あきら")
        assert e_cv is not None and e_cv.status == STATUS_SKIPPED and e_cv.translation == ""
        e_bad = store.get_by_original("教室の中はざわざわと騒がしい。")
        assert e_bad is not None and e_bad.status == STATUS_PENDING and e_bad.translation == ""
        e_lock = store.get_by_original("CV: LockedManual")
        assert e_lock is not None and e_lock.status == STATUS_EDITED and e_lock.translation == "手动保留"

        # Live XUAT request matching source rule skips LLM completely (0 LLM calls!)
        calls = {"n": 0}

        class SpyClient:
            model = "Hy-MT3-1.8B-Q8_0"
            is_cloud = False

            def chat(self, messages, **_kw):
                calls["n"] += 1
                if calls["n"] == 1:
                    return ChatResult(content="包含 BAD_TOKEN 的异常译文")
                return ChatResult(content="教室里吵吵闹闹的。")

            def close(self):
                pass

        with patch.object(svc.runtime, "create_client_for_role", return_value=SpyClient()):
            r_skip = client.get(f"/xuat/translate/{pid}", params={"text": "DEBUG_PANEL_99"})
            assert r_skip.status_code == 200
            assert r_skip.text == "DEBUG_PANEL_99"
            assert calls["n"] == 0

            # Output exclusion rejects attempt 0 ("BAD_TOKEN") and retries cleanly!
            r_clean = client.get(f"/xuat/translate/{pid}", params={"text": "教室の中はざわざわと騒がしい。"})
            assert r_clean.status_code == 200
            assert r_clean.text == "教室里吵吵闹闹的。"
            assert calls["n"] == 2

        # Portable bundle preserves exclusion_rules cleanly
        raw_bundle, _fname = svc.export_project_bundle(pid)
        import json as _json
        parsed_bundle = _json.loads(raw_bundle.decode("utf-8"))
        assert parsed_bundle["exclusion_rules"]["source_patterns"] == ["CV:", "re:^DEBUG_"]
        assert parsed_bundle["exclusion_rules"]["output_patterns"] == ["BAD_TOKEN", "Style:"]


def test_overlay_show_original_setting_and_hud_sync(tmp_path: Path):
    app = create_app(app_root=APP_ROOT, data_dir=tmp_path / "data")
    svc = app.state.services
    hud = InGameOverlayHUD(svc, hotkey_label="Alt+L", show_original=True)
    svc.overlay = hud

    with TestClient(app) as client:
        # Default is True
        s0 = client.get("/api/settings").json()["settings"]
        assert s0["overlay_show_original"] is True
        assert client.get("/api/overlay/status").json()["show_original"] is True

        # Toggle via Settings API -> persists and syncs to overlay HUD command queue
        r1 = client.put("/api/settings", json={"overlay_show_original": False})
        assert r1.status_code == 200
        assert r1.json()["settings"]["overlay_show_original"] is False
        assert hud.show_original is False
        assert client.get("/api/overlay/status").json()["show_original"] is False

        cmd, val = hud._cmd_q.get_nowait()
        assert cmd == "set_show_original" and val is False

        # Re-enable
        r2 = client.put("/api/settings", json={"overlay_show_original": True})
        assert r2.status_code == 200 and r2.json()["settings"]["overlay_show_original"] is True
        assert hud.show_original is True

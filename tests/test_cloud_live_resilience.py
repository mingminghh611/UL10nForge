"""Regression tests for cloud API real-time translation resilience (proxy, SSL, thinking models, 400 compat)."""
from __future__ import annotations

import ssl
from pathlib import Path
from unittest.mock import patch

import httpx
from fastapi.testclient import TestClient

from ul10n.core.models import RoleEndpointConfig
from ul10n.engine import llm_client as lc
from ul10n.engine.llm_client import LLMClient, _build_proxy_mounts, _normalize_proxy_url, _sanitize_api_key
from ul10n.server.app import create_app


def _make_json_response(status: int, payload: dict, url: str = "https://api.example.com/v1/chat/completions") -> httpx.Response:
    req = httpx.Request("POST", url)
    return httpx.Response(status, json=payload, request=req)


def test_windows_proxy_normalization_and_missing_socksio_fallback():
    # Windows registry turns `127.0.0.1:7890` into `https://127.0.0.1:7890` which breaks httpx TLS-to-proxy
    assert _normalize_proxy_url("https://127.0.0.1:7890") == "http://127.0.0.1:7890"
    assert _normalize_proxy_url("https://localhost:7897") == "http://localhost:7897"
    assert _normalize_proxy_url("socks://127.0.0.1:7891") == "socks5://127.0.0.1:7891"
    assert _normalize_proxy_url("https://corp-proxy.example.com:8443") == "https://corp-proxy.example.com:8443"

    # Even if socksio is missing (e.g. UpdatePatch applied onto older runtime), LLMClient MUST NOT raise ImportError
    with (
        patch.object(lc.urllib.request, "getproxies", return_value={"all": "socks5://127.0.0.1:10808"}),
        patch.object(lc, "_has_socksio", return_value=False),
    ):
        mounts = _build_proxy_mounts(True, None)
        assert mounts == {}
        cli = LLMClient("https://api.deepseek.com/v1", "sk-test", "deepseek-chat")
        try:
            assert cli._using_proxy is False
        finally:
            cli.close()


def test_api_key_and_base_url_sanitization():
    assert _sanitize_api_key("  Bearer sk-abc123\u200b\n ") == "sk-abc123"
    assert _sanitize_api_key("bearer   sk-xyz ") == "sk-xyz"
    cli = LLMClient('  "https://api.deepseek.com/v1/" \u200b ', "Bearer sk-clean\ufeff", " deepseek-chat ")
    try:
        assert cli.url == "https://api.deepseek.com/v1/chat/completions"
        assert cli.api_key == "sk-clean"
        assert cli.model == "deepseek-chat"
    finally:
        cli.close()


def test_proxy_failure_auto_falls_back_to_direct():
    with patch.object(
        lc.urllib.request,
        "getproxies",
        return_value={"http": "http://127.0.0.1:7890", "https": "https://127.0.0.1:7890"},
    ):
        cli = LLMClient("https://api.deepseek.com/v1", "sk-test", "deepseek-chat", max_retries=1)
        assert cli._using_proxy is True
        calls = []

        def fake_post(self_http, url, headers=None, json=None):
            calls.append((cli._force_direct, url))
            if not cli._force_direct:
                raise httpx.ProxyError("proxy refused connection")
            return _make_json_response(
                200,
                {
                    "choices": [{"message": {"content": "开始游戏"}, "finish_reason": "stop"}],
                    "usage": {"prompt_tokens": 10, "completion_tokens": 4},
                },
                url=url,
            )

        try:
            with patch.object(httpx.Client, "post", fake_post):
                res = cli.chat([{"role": "user", "content": "Start Game"}])
            assert res.content == "开始游戏"
            assert cli._force_direct is True
            assert len(calls) == 2
            assert calls[0][0] is False and calls[1][0] is True
        finally:
            cli.close()


def test_thinking_model_length_truncation_expands_max_tokens():
    with patch.object(lc.urllib.request, "getproxies", return_value={}):
        cli = LLMClient("https://generativelanguage.googleapis.com/v1beta/openai", "sk-gem", "gemini-2.5-flash")
        seen_max_tokens: list[int] = []

        def fake_post(self_http, url, headers=None, json=None):
            seen_max_tokens.append(int(json.get("max_tokens", 0)))
            if len(seen_max_tokens) == 1:
                # Simulated thinking model spending all budget on hidden reasoning
                return _make_json_response(
                    200,
                    {"choices": [{"message": {"content": ""}, "finish_reason": "length"}]},
                    url=url,
                )
            return _make_json_response(
                200,
                {"choices": [{"message": {"content": "新游戏"}, "finish_reason": "stop"}]},
                url=url,
            )

        try:
            with patch.object(httpx.Client, "post", fake_post):
                res = cli.chat([{"role": "user", "content": "New Game"}], max_tokens=256)
            assert res.content == "新游戏"
            assert seen_max_tokens[0] == 256
            assert seen_max_tokens[1] >= 2048
        finally:
            cli.close()


def test_400_temperature_incompatibility_and_stale_keepalive_recovery():
    with patch.object(lc.urllib.request, "getproxies", return_value={}):
        # Reactive 400 fallback for an unknown/future fixed-temperature model
        cli = LLMClient("https://api.openai.com/v1", "sk-test", "custom-fixed-temp-model", max_retries=2)
        seen_payloads: list[dict] = []
        attempt_idx = {"n": 0}

        def fake_post(self_http, url, headers=None, json=None):
            attempt_idx["n"] += 1
            seen_payloads.append(dict(json))
            if attempt_idx["n"] == 1:
                raise httpx.RemoteProtocolError("Server disconnected without sending a response.")
            if "temperature" in json:
                return _make_json_response(
                    400,
                    {"error": {"message": "Unsupported value: 'temperature' does not support 0.2"}},
                    url=url,
                )
            return _make_json_response(
                200,
                {"choices": [{"message": {"content": "继续冒险"}, "finish_reason": "stop"}]},
                url=url,
            )

        try:
            with patch.object(httpx.Client, "post", fake_post):
                res = cli.chat([{"role": "user", "content": "Continue Adventure"}], temperature=0.2)
            assert res.content == "继续冒险"
            assert "temperature" in seen_payloads[1]
            assert "temperature" not in seen_payloads[2]
        finally:
            cli.close()

        # Proactive OpenAI reasoning model (gpt-5-mini) omits temperature & uses max_completion_tokens on attempt 1
        cli2 = LLMClient("https://api.openai.com/v1", "sk-test", "gpt-5-mini", max_retries=1)
        proactive_payloads: list[dict] = []

        def fake_post2(self_http, url, headers=None, json=None):
            proactive_payloads.append(dict(json))
            return _make_json_response(
                200,
                {"choices": [{"message": {"content": "继续冒险"}, "finish_reason": "stop"}]},
                url=url,
            )

        try:
            with patch.object(httpx.Client, "post", fake_post2):
                res2 = cli2.chat([{"role": "user", "content": "Continue Adventure"}], temperature=0.2)
            assert res2.content == "继续冒险"
            assert "temperature" not in proactive_payloads[0]
            assert proactive_payloads[0].get("max_completion_tokens") == 1024
        finally:
            cli2.close()


def test_xuat_live_cloud_translation_under_broken_proxy(tmp_path: Path):
    game_dir = tmp_path / "SampleGame"
    game_dir.mkdir()
    (game_dir / "SampleGame.exe").write_bytes(b"MZ")
    data_dir = tmp_path / "data"

    app = create_app(app_root=Path(__file__).resolve().parents[1], data_dir=data_dir)
    svc = app.state.services
    cfg = svc.settings()
    cfg.translate_role = RoleEndpointConfig(
        mode="api",
        base_url="https://api.deepseek.com/v1",
        api_key="Bearer sk-live-test",
        model="deepseek-chat",
    )
    svc.global_store.save_settings(cfg)
    proj, _ = svc.open_game_dir(str(game_dir))

    with (
        patch.object(
            lc.urllib.request,
            "getproxies",
            return_value={"http": "http://127.0.0.1:7890", "https": "https://127.0.0.1:7890"},
        ),
        patch.object(
            httpx.Client,
            "post",
            lambda self_http, url, headers=None, json=None: (
                (_ for _ in ()).throw(ssl.SSLError("WRONG_VERSION_NUMBER"))
                if self_http._mounts
                else _make_json_response(
                    200,
                    {"choices": [{"message": {"content": "按下按钮打开密室大门"}, "finish_reason": "stop"}]},
                    url=url,
                )
            ),
        ),
    ):
        with TestClient(app) as client:
            r = client.get(
                f"/xuat/translate/{proj.id}",
                params={"from": "auto", "to": "zh", "text": "Press the button to open the secret chamber"},
            )
            assert r.status_code == 200
            assert r.text == "按下按钮打开密室大门"

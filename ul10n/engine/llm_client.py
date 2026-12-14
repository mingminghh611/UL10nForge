"""Unified OpenAI-compatible LLM client for local llama-server and cloud APIs."""
from __future__ import annotations

import ipaddress
import json
import os
import re
import ssl
from functools import lru_cache
import threading
import time
import urllib.request
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlparse

import httpx

_RETRY_CODES = frozenset({408, 429, 500, 502, 503, 504})
_LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})
_THINK_BLOCK_RE = re.compile(
    r"<(?:think|thought|thinking|reasoning)>.*?</(?:think|thought|thinking|reasoning)>|\[THINK\].*?\[/THINK\]",
    re.DOTALL | re.IGNORECASE,
)
_THINK_OPEN_RE = re.compile(r"<(?:think|thought|thinking|reasoning)>|\[THINK\]", re.IGNORECASE)
_THINK_CLOSE_RE = re.compile(r"</(?:think|thought|thinking|reasoning)>|\[/THINK\]", re.IGNORECASE)
_VERSIONED_API_SUFFIX_RE = re.compile(r"/(?:v\d+(?:beta|alpha)?(?:/openai)?|openai)$", re.IGNORECASE)
_INVISIBLE_CHARS_RE = re.compile(r"[\x00-\x1f\x7f\u200b-\u200f\ufeff]")
_SOCKS_SCHEMES = ("socks://", "socks4://", "socks4a://", "socks5://", "socks5h://")
_FIXED_TEMP_ERR_RE = re.compile(r"only\s+([0-9]+(?:\.[0-9]+)?)\s+is\s+allowed", re.IGNORECASE)
_KIMI_FIXED_TEMP_MODEL_RE = re.compile(
    r"(?:^|[/:\-_])kimi-k(?:2\.[5-9]|2-thinking|3(?:\.\d+)?)",
    re.IGNORECASE,
)
_KIMI_THINKING_TOGGLE_MODEL_RE = re.compile(
    r"(?:^|[/:\-_])(?:kimi-k(?:2\.[5-9]|3(?:\.\d+)?)|glm-4\.[5-9]|doubao-seed)",
    re.IGNORECASE,
)
_OPENAI_REASONING_MODEL_RE = re.compile(
    r"(?:^|[/:\-_])(?:o1|o3|o4-mini|gpt-5)(?:$|[\-_.\d])",
    re.IGNORECASE,
)
_GEMINI_THINKING_MODEL_RE = re.compile(r"(?:^|[/:\-_])gemini-(?:2\.5|3)", re.IGNORECASE)

CLOUD_PROVIDER_PRESETS: tuple[dict[str, str], ...] = (
    {
        "id": "deepseek",
        "name": "DeepSeek 官方",
        "base_url": "https://api.deepseek.com/v1",
        "model": "deepseek-chat",
        "reason_model": "deepseek-chat",
        "hint": "高性价比首选，自动命中前缀缓存",
    },
    {
        "id": "moonshot",
        "name": "Kimi / 月之暗面 Moonshot",
        "base_url": "https://api.moonshot.cn/v1",
        "model": "kimi-k2.5",
        "reason_model": "kimi-k2.5",
        "hint": "支持 Kimi K2.5 / K2.6 / K3 系列，已自动兼容固定温度与思考开关",
    },
    {
        "id": "siliconflow",
        "name": "硅基流动 SiliconFlow",
        "base_url": "https://api.siliconflow.cn/v1",
        "model": "deepseek-ai/DeepSeek-V3",
        "reason_model": "Qwen/Qwen2.5-72B-Instruct",
        "hint": "国内直连速度快，支持多款开源模型",
    },
    {
        "id": "dashscope",
        "name": "阿里云百炼 / 通义千问",
        "base_url": "https://dashscope.aliyuncs.com/compatible-mode/v1",
        "model": "qwen-plus",
        "reason_model": "qwen-max",
        "hint": "中文润色自然，国内稳定低延迟",
    },
    {
        "id": "zhipu",
        "name": "智谱 GLM",
        "base_url": "https://open.bigmodel.cn/api/paas/v4",
        "model": "glm-4-flash",
        "reason_model": "glm-4-plus",
        "hint": "Flash 档免费/低价极速，适合大批量翻译",
    },
    {
        "id": "volcengine",
        "name": "火山方舟（豆包）",
        "base_url": "https://ark.cn-beijing.volces.com/api/v3",
        "model": "",
        "reason_model": "",
        "hint": "请填入方舟控制台创建的推理接入点 ID（ep-...）",
    },
    {
        "id": "gemini",
        "name": "Google Gemini (OpenAI 兼容)",
        "base_url": "https://generativelanguage.googleapis.com/v1beta/openai",
        "model": "gemini-2.5-flash",
        "reason_model": "gemini-2.5-pro",
        "hint": "日韩英多语种语义理解极强",
    },
    {
        "id": "openai",
        "name": "OpenAI 官方",
        "base_url": "https://api.openai.com/v1",
        "model": "gpt-4o-mini",
        "reason_model": "gpt-4o",
        "hint": "经典稳定，支持海外或中转地址",
    },
    {
        "id": "openrouter",
        "name": "OpenRouter",
        "base_url": "https://openrouter.ai/api/v1",
        "model": "deepseek/deepseek-chat",
        "reason_model": "google/gemini-2.5-flash",
        "hint": "一站式聚合全球主流模型",
    },
    {
        "id": "ollama",
        "name": "本机 Ollama 服务",
        "base_url": "http://127.0.0.1:11434/v1",
        "model": "qwen2.5:7b",
        "reason_model": "qwen2.5:7b",
        "hint": "对接本机已安装的 Ollama 模型",
    },
)


def _sanitize_api_key(api_key: str) -> str:
    """Clean pasted API keys (strip whitespace, zero-width/control chars, accidental 'Bearer ' prefix)."""
    k = _INVISIBLE_CHARS_RE.sub("", api_key or "").strip()
    if k.lower().startswith("bearer "):
        k = k[7:].strip()
    return k


def _sanitize_base_url(base_url: str) -> str:
    """Clean pasted Base URLs (strip whitespace, quotes, invisible/control chars)."""
    return _INVISIBLE_CHARS_RE.sub("", base_url or "").strip().strip('"').strip("'").rstrip("/")


def _has_socksio() -> bool:
    try:
        import socksio  # noqa: F401
        return True
    except Exception:
        return False


def _normalize_proxy_url(raw_url: str) -> str:
    """Fix Windows registry proxy quirks that break httpx.

    1. Python's `urllib.request.getproxies_registry()` converts Windows `ProxyServer=127.0.0.1:7890`
       into `{'https': 'https://127.0.0.1:7890'}`. Local proxies (Clash/v2rayN/Mihomo) speak plain
       HTTP CONNECT, so `https://127.0.0.1:*` triggers `SSL: WRONG_VERSION_NUMBER` in httpx!
    2. Windows `socks=127.0.0.1:7891` becomes `socks://127.0.0.1:7891`; httpcore expects `socks5://`.
    """
    u = (raw_url or "").strip()
    if not u:
        return ""
    if "://" not in u:
        u = f"http://{u}"
    parsed = urlparse(u)
    scheme = (parsed.scheme or "").lower()
    host = (parsed.hostname or "").lower()
    if scheme == "https" and host in _LOOPBACK_HOSTS:
        u = "http://" + u[len("https://"):]
    elif scheme == "socks":
        u = "socks5://" + u[len("socks://"):]
    return u


@lru_cache(maxsize=4)
def _trusted_context(path: str, modified_ns: int, size: int) -> ssl.SSLContext:
    return ssl.create_default_context(cafile=path)


def _certificate_context(path: str) -> ssl.SSLContext:
    stat = os.stat(path)
    return _trusted_context(os.path.abspath(path), stat.st_mtime_ns, stat.st_size)


def _resolve_ssl_verify(is_loopback: bool) -> bool | ssl.SSLContext:
    if is_loopback:
        return False
    # Ignore broken SSL_CERT_FILE / REQUESTS_CA_BUNDLE env vars on Windows; prefer valid certifi bundle.
    for env_key in ("SSL_CERT_FILE", "REQUESTS_CA_BUNDLE"):
        val = (os.environ.get(env_key) or "").strip()
        if val and os.path.isfile(val):
            try:
                return _certificate_context(val)
            except Exception:
                pass
    try:
        import certifi
        ca = certifi.where()
        if ca and os.path.isfile(ca):
            return _certificate_context(ca)
    except Exception:
        pass
    return True


def _build_proxy_mounts(verify: bool | ssl.SSLContext, limits: httpx.Limits | None) -> dict[str, httpx.BaseTransport]:
    """Build sanitized httpx transport mounts from OS/env proxies without crashing on missing socksio."""
    try:
        raw_proxies = urllib.request.getproxies() or {}
    except Exception:
        return {}
    if not raw_proxies:
        return {}

    no_raw = str(raw_proxies.get("no") or "")
    no_hosts = [h.strip() for h in no_raw.split(",") if h.strip()]
    if "*" in no_hosts:
        return {}

    socks_ok = _has_socksio()
    http_fallback = ""
    for k in ("https", "http"):
        cand = _normalize_proxy_url(str(raw_proxies.get(k) or ""))
        if cand and not cand.lower().startswith(_SOCKS_SCHEMES):
            http_fallback = cand
            break

    mounts: dict[str, httpx.BaseTransport] = {}
    for scheme in ("http", "https", "all"):
        raw = str(raw_proxies.get(scheme) or "").strip()
        if not raw:
            continue
        norm = _normalize_proxy_url(raw)
        if not norm:
            continue
        if norm.lower().startswith(_SOCKS_SCHEMES) and not socks_ok:
            # Missing socksio in older runtime: fall back to HTTP proxy if available, else skip SOCKS
            if http_fallback:
                norm = http_fallback
            else:
                continue
        try:
            transport = httpx.HTTPTransport(proxy=norm, verify=verify, limits=limits)
            mounts[f"{scheme}://"] = transport
        except Exception:
            continue

    if not mounts:
        return {}

    # Always bypass loopback hosts and honor NO_PROXY entries
    bypass_transport = httpx.HTTPTransport(verify=verify, limits=limits)
    for lh in ("127.0.0.1", "localhost"):
        mounts[f"all://{lh}"] = bypass_transport
    for host in no_hosts:
        if host.lower() in ("<local>", "localhost", "127.0.0.1"):
            continue
        if "://" in host:
            mounts[host] = bypass_transport
        elif host.startswith(".") or re.match(r"^[0-9.:]+$", host):
            mounts[f"all://*{host}" if host.startswith(".") else f"all://{host}"] = bypass_transport
        else:
            mounts[f"all://*{host}"] = bypass_transport
    return mounts


def _create_httpx_client(
    *,
    timeout: float,
    is_loopback: bool,
    force_direct: bool = False,
    limits: httpx.Limits | None = None,
) -> tuple[httpx.Client, bool]:
    """Create a resilient httpx.Client; returns `(client, using_proxy)`."""
    verify = _resolve_ssl_verify(is_loopback)
    eff_limits = limits or httpx.Limits(max_connections=24, max_keepalive_connections=16)
    if not is_loopback and not force_direct:
        mounts = _build_proxy_mounts(verify, eff_limits)
        if mounts:
            try:
                return (
                    httpx.Client(
                        timeout=timeout,
                        trust_env=False,
                        verify=verify,
                        mounts=mounts,
                        limits=eff_limits,
                    ),
                    True,
                )
            except Exception:
                pass
    return (
        httpx.Client(
            timeout=timeout,
            trust_env=False,
            verify=verify,
            limits=eff_limits,
        ),
        False,
    )


def _is_proxy_or_connect_failure(exc: Exception) -> bool:
    if isinstance(exc, (httpx.ProxyError, httpx.ConnectError, httpx.ConnectTimeout, ssl.SSLError)):
        return True
    cause = getattr(exc, "__cause__", None) or getattr(exc, "__context__", None)
    if isinstance(cause, ssl.SSLError):
        return True
    msg = str(exc).lower()
    return any(k in msg for k in ("proxy", "wrong_version_number", "socks", "certificate verify failed"))


def normalize_models_url(base_url: str) -> str:
    """Resolve OpenAI-compatible `/models` endpoint URL from user-supplied Base URL."""
    chat_url = normalize_chat_url(base_url)
    if not chat_url:
        return ""
    if chat_url.endswith("/chat/completions"):
        return chat_url[: -len("/chat/completions")] + "/models"
    return chat_url.rstrip("/") + "/models"


def fetch_available_models(base_url: str, api_key: str = "", *, timeout: float = 12.0) -> list[str]:
    """Fetch available model IDs from an OpenAI-compatible `/models` endpoint."""
    url = normalize_models_url(base_url)
    if not url:
        raise ValueError("请先填写接口地址（Base URL）")
    loopback = _is_loopback(url)
    clean_key = _sanitize_api_key(api_key)
    headers = {"Accept": "application/json"}
    if clean_key:
        headers["Authorization"] = f"Bearer {clean_key}"

    cli, using_proxy = _create_httpx_client(timeout=timeout, is_loopback=loopback, force_direct=False)
    try:
        try:
            resp = cli.get(url, headers=headers)
        except Exception as exc:
            if using_proxy and _is_proxy_or_connect_failure(exc):
                cli.close()
                cli, _ = _create_httpx_client(timeout=timeout, is_loopback=loopback, force_direct=True)
                resp = cli.get(url, headers=headers)
            else:
                raise
        if resp.status_code >= 400:
            raise ValueError(_friendly_http_error(resp.status_code, resp.text[:200]))
        data = resp.json()
    finally:
        cli.close()
    raw_list = data.get("data") if isinstance(data, dict) else (data if isinstance(data, list) else [])
    ids: list[str] = []
    seen: set[str] = set()
    for item in raw_list or []:
        mid = str(item.get("id") or item.get("name") or "").strip() if isinstance(item, dict) else str(item).strip()
        if mid and mid not in seen:
            seen.add(mid)
            ids.append(mid)
    ids.sort(key=str.casefold)
    return ids


def normalize_chat_url(base_url: str) -> str:
    """Normalize OpenAI-compatible base URLs across OpenAI, DeepSeek, Gemini, Volcengine, Zhipu, etc."""
    url = _sanitize_base_url(base_url)
    if not url:
        return ""
    if url.endswith("/chat/completions"):
        return url
    path = urlparse(url).path.rstrip("/")
    if _VERSIONED_API_SUFFIX_RE.search(path):
        return url + "/chat/completions"
    return url + "/v1/chat/completions"


def _is_loopback(url: str) -> bool:
    """Strictly check via urlparse + ipaddress (prevents `127.0.0.1.evil.com` spoof and supports `[::1]`/LAN Ollama)."""
    try:
        parsed = urlparse(url or "")
    except ValueError:
        return False
    host = (parsed.hostname or "").casefold()
    if not host:
        return False
    if host in _LOOPBACK_HOSTS:
        return True
    try:
        ip = ipaddress.ip_address(host)
        return ip.is_loopback or (ip.is_private and parsed.scheme.lower() == "http")
    except ValueError:
        return False


def is_hy_mt_model(model_name: str) -> bool:
    low = (model_name or "").casefold()
    return "hy-mt" in low or "hymt" in low


def is_kimi_fixed_temp_model(model_name: str) -> bool:
    """Return True for Kimi K2.5/K2.6/K3/thinking or OpenAI o1/o3/o4/gpt-5 models with fixed temperature."""
    m = (model_name or "").strip()
    return bool(_KIMI_FIXED_TEMP_MODEL_RE.search(m) or _OPENAI_REASONING_MODEL_RE.search(m))


def is_kimi_thinking_toggle_model(model_name: str) -> bool:
    """Return True for models supporting `thinking: {'type': 'disabled'}` (Kimi K2.5+/K3, GLM-4.5+, Doubao-Seed)."""
    return bool(_KIMI_THINKING_TOGGLE_MODEL_RE.search((model_name or "").strip()))


def strip_thinking_blocks(text: str) -> str:
    """Remove all reasoning/think tag blocks (including unmatched leading `...</think>` and unclosed `<think>`)."""
    s = _THINK_BLOCK_RE.sub("", text or "")
    # Unmatched closing tag (llama.cpp / DeepSeek prompt template prefilled `<think>` in assistant prefix)
    m_close = _THINK_CLOSE_RE.search(s)
    if m_close and not _THINK_OPEN_RE.search(s[: m_close.start()]):
        s = s[m_close.end() :]
    # Unclosed opening tag when model hits max_tokens mid-thought (return prefix or empty string)
    m_open = _THINK_OPEN_RE.search(s)
    if m_open:
        return s[: m_open.start()].strip()
    return s.strip()


def repair_curly_json_quotes(text: str) -> str:
    """Repair Chinese curly quotes mistakenly used as JSON structural delimiters."""
    repaired = re.sub(r'([{\[:,]\s*)“', r'\1"', text)
    repaired = re.sub(r'”(\s*[,}\]:])', r'"\1', repaired)
    return repaired


def extract_json_object(text: str) -> dict[str, Any] | None:
    """Extract first valid JSON object from model output, tolerating think blocks, fences & curly quotes."""
    s = strip_thinking_blocks(text)
    if s.startswith("```"):
        s = re.sub(r"^```(?:json)?\s*|\s*```$", "", s).strip()
    start = s.find("{")
    end = s.rfind("}")
    if start < 0 or end <= start:
        return None
    candidate = s[start : end + 1]
    for variant in (candidate, repair_curly_json_quotes(candidate)):
        try:
            obj = json.loads(variant)
            if isinstance(obj, dict):
                return obj
        except ValueError:
            continue
    return None


def extract_json_array(text: str) -> list[dict[str, Any]] | None:
    """Extract first valid JSON array of objects from model output, tolerating think blocks, fences & curly quotes."""
    s = strip_thinking_blocks(text)
    if s.startswith("```"):
        s = re.sub(r"^```(?:json)?\s*|\s*```$", "", s).strip()
    start = s.find("[")
    end = s.rfind("]")
    if start < 0 or end <= start:
        return None
    candidate = s[start : end + 1]
    for variant in (candidate, repair_curly_json_quotes(candidate)):
        try:
            obj = json.loads(variant)
            if isinstance(obj, list):
                return [item for item in obj if isinstance(item, dict)]
        except ValueError:
            continue
    return None


def _extract_message_content(msg: dict[str, Any]) -> str:
    raw = msg.get("content")
    if isinstance(raw, str):
        return raw
    if isinstance(raw, list):
        parts: list[str] = []
        for item in raw:
            if isinstance(item, dict) and item.get("type") == "text":
                parts.append(str(item.get("text") or ""))
            elif isinstance(item, str):
                parts.append(item)
        return "".join(parts)
    return ""


def _friendly_http_error(status_code: int, body_snippet: str) -> str:
    hints = {
        401: "API Key 无效或未授权，请检查设置中的 API Key",
        402: "云端 API 账户余额不足或配额已用尽",
        403: "无权访问该模型或接口，请检查权限与地区限制",
        404: "接口地址或模型名称不存在，请检查 Base URL 与模型名",
        429: "触发云端 API 速率限制，请稍后再试",
    }
    hint = hints.get(status_code)
    snippet = (body_snippet or "").strip().replace("\n", " ")[:180]
    if hint:
        return f"{hint} (HTTP {status_code})" + (f"：{snippet}" if snippet else "")
    return f"模型请求失败 (HTTP {status_code}): {snippet}"


@dataclass(frozen=True)
class ChatResult:
    content: str
    prompt_tokens: int = 0
    completion_tokens: int = 0


class LLMClient:
    """Thread-safe OpenAI-compatible HTTP client with resilient proxy/SSL handling, keep-alive pooling & token accounting."""

    def __init__(
        self,
        base_url: str,
        api_key: str = "",
        model: str = "local",
        *,
        timeout: float = 90.0,
        max_retries: int | None = None,
        max_concurrency: int = 0,
    ):
        self.base_url = _sanitize_base_url(base_url)
        self.url = normalize_chat_url(self.base_url)
        self.api_key = _sanitize_api_key(api_key)
        self.model = (model or "local").strip() or "local"
        self.timeout = float(timeout)
        self.is_loopback = _is_loopback(self.url)
        self.is_cloud = not self.is_loopback
        self.max_retries = (3 if self.is_cloud else 2) if max_retries is None else max_retries
        self._budget = threading.local()
        self._usage_lock = threading.Lock()
        self._client_lock = threading.Lock()
        self._compat_lock = threading.Lock()
        self._omit_temperature = is_kimi_fixed_temp_model(self.model)
        self._fixed_temperature: float | None = None
        self._use_max_completion_tokens = bool(_OPENAI_REASONING_MODEL_RE.search(self.model))
        self._auto_disable_thinking = is_kimi_thinking_toggle_model(self.model)
        self._auto_reasoning_effort: str | None = (
            "none" if _GEMINI_THINKING_MODEL_RE.search(self.model) else None
        )
        self._disable_thinking_unsupported = False
        self._reasoning_effort_unsupported = False
        self._retired_clients: list[httpx.Client] = []
        self.max_concurrency = max(0, int(max_concurrency or 0))
        self._semaphore = threading.BoundedSemaphore(self.max_concurrency) if self.max_concurrency > 0 else None
        self.total_prompt_tokens = 0
        self.total_completion_tokens = 0
        self.total_requests = 0
        self._force_direct = False
        conn_cap = max(32, self.max_concurrency + 8)
        keep_cap = max(24, self.max_concurrency + 4)
        self._limits = httpx.Limits(max_connections=conn_cap, max_keepalive_connections=keep_cap)
        self._client, self._using_proxy = _create_httpx_client(
            timeout=self.timeout,
            is_loopback=self.is_loopback,
            force_direct=False,
            limits=self._limits,
        )

    @property
    def total_tokens(self) -> int:
        with self._usage_lock:
            return self.total_prompt_tokens + self.total_completion_tokens

    def _rebuild_client(self, *, force_direct: bool | None = None) -> httpx.Client:
        """Replace underlying httpx.Client without closing `old` mid-flight while sibling workers use it."""
        with self._client_lock:
            if force_direct is not None:
                self._force_direct = force_direct
            old = self._client
            new_cli, using_proxy = _create_httpx_client(
                timeout=self.timeout,
                is_loopback=self.is_loopback,
                force_direct=self._force_direct,
                limits=self._limits,
            )
            self._client = new_cli
            self._using_proxy = using_proxy
            if old is not None:
                self._retired_clients.append(old)
                if len(self._retired_clients) > 4:
                    oldest = self._retired_clients.pop(0)
                    try:
                        oldest.close()
                    except Exception:
                        pass
        return new_cli

    def close(self) -> None:
        with self._client_lock:
            cli = self._client
            retired = list(self._retired_clients)
            self._retired_clients.clear()
        for c in [cli, *retired]:
            if c is None:
                continue
            try:
                c.close()
            except Exception:
                pass

    def _post_with_400_compat(
        self,
        cli: httpx.Client,
        headers: dict[str, str],
        payload: dict[str, Any],
        max_tokens: int,
    ) -> tuple[httpx.Response, dict[str, Any]]:
        """Send POST and auto-adapt HTTP 400 parameter incompatibilities (Kimi fixed temp / thinking / max_completion_tokens)."""
        cur_payload = dict(payload)

        def send():
            remaining = self._remaining()
            if remaining is not None and remaining < self.timeout:
                return cli.post(self.url, headers=headers, json=cur_payload, timeout=remaining)
            return cli.post(self.url, headers=headers, json=cur_payload)

        resp = send()
        if resp.status_code != 400:
            return resp, cur_payload

        tried_omit_temp = "temperature" not in cur_payload
        tried_fixed_temp = False

        for _ in range(4):
            if resp.status_code != 400:
                break
            raw_body = resp.text or ""
            body_low = raw_body.lower()
            mutated = False

            if "max_tokens" in body_low and "max_completion_tokens" in body_low and "max_tokens" in cur_payload:
                cur_payload["max_completion_tokens"] = cur_payload.pop("max_tokens", max_tokens)
                cur_payload.pop("temperature", None)
                tried_omit_temp = True
                with self._compat_lock:
                    self._use_max_completion_tokens = True
                    self._omit_temperature = True
                mutated = True
            elif "thinking" in cur_payload and any(
                kw in body_low for kw in ("thinking", "unknown", "extra", "unrecognized", "not allowed", "unsupported")
            ):
                cur_payload.pop("thinking", None)
                with self._compat_lock:
                    self._disable_thinking_unsupported = True
                mutated = True
            elif "reasoning_effort" in cur_payload and any(
                kw in body_low for kw in ("reasoning_effort", "reasoning", "unknown", "extra", "unrecognized", "invalid", "unsupported")
            ):
                cur_payload.pop("reasoning_effort", None)
                with self._compat_lock:
                    self._reasoning_effort_unsupported = True
                mutated = True
            elif "temperature" in body_low:
                m_allowed = _FIXED_TEMP_ERR_RE.search(raw_body)
                allowed_temp: float | None = None
                if m_allowed:
                    try:
                        allowed_temp = float(m_allowed.group(1))
                    except ValueError:
                        allowed_temp = None

                if "temperature" in cur_payload and not tried_omit_temp:
                    # Per Kimi/OpenAI docs: omit fixed parameter first instead of passing explicitly
                    cur_payload.pop("temperature", None)
                    tried_omit_temp = True
                    with self._compat_lock:
                        self._omit_temperature = True
                    mutated = True
                elif allowed_temp is not None and not tried_fixed_temp:
                    # Fallback for gateways/relays that require the fixed value explicitly (e.g. only 1 is allowed)
                    cur_payload["temperature"] = allowed_temp
                    tried_fixed_temp = True
                    with self._compat_lock:
                        self._omit_temperature = False
                        self._fixed_temperature = allowed_temp
                    mutated = True
                elif "temperature" in cur_payload:
                    cur_payload.pop("temperature", None)
                    with self._compat_lock:
                        self._omit_temperature = True
                    mutated = True
            else:
                for fixed_key in ("top_p", "presence_penalty", "frequency_penalty", "n"):
                    if fixed_key in cur_payload and fixed_key in body_low:
                        cur_payload.pop(fixed_key, None)
                        mutated = True
                        break

            if not mutated:
                break
            resp = send()

        return resp, cur_payload

    @contextmanager
    def deadline(self, expires: float):
        """Share one monotonic deadline across queueing, retries and quality passes."""
        prior = getattr(self._budget, "expires", None)
        self._budget.expires = expires
        try:
            yield
        finally:
            self._budget.expires = prior

    def _remaining(self) -> float | None:
        expires = getattr(self._budget, "expires", None)
        if expires is None:
            return None
        remaining = expires - time.monotonic()
        if remaining <= 0:
            raise TimeoutError("实时翻译等待超时")
        return remaining

    def chat(
        self,
        messages: list[dict[str, str]],
        *,
        temperature: float = 0.2,
        max_tokens: int = 1024,
        extra: dict[str, Any] | None = None,
    ) -> ChatResult:
        if self._semaphore is not None and not self._semaphore.acquire(timeout=self._remaining()):
            raise TimeoutError("实时翻译槽位繁忙")
        try:
            return self._chat_unlocked(
                messages, temperature=temperature, max_tokens=max_tokens, extra=extra
            )
        finally:
            if self._semaphore is not None:
                self._semaphore.release()

    def _chat_unlocked(
        self,
        messages: list[dict[str, str]],
        *,
        temperature: float = 0.2,
        max_tokens: int = 1024,
        extra: dict[str, Any] | None = None,
    ) -> ChatResult:
        headers = {"Content-Type": "application/json"}
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"

        with self._compat_lock:
            omit_temp = self._omit_temperature
            fixed_temp = self._fixed_temperature
            use_mct = self._use_max_completion_tokens
            auto_no_think = self._auto_disable_thinking and not self._disable_thinking_unsupported
            auto_effort = self._auto_reasoning_effort if not self._reasoning_effort_unsupported else None

        payload: dict[str, Any] = {
            "model": self.model,
            "messages": messages,
        }
        if fixed_temp is not None:
            payload["temperature"] = fixed_temp
        elif not omit_temp:
            payload["temperature"] = temperature
        payload["max_completion_tokens" if use_mct else "max_tokens"] = max_tokens
        if auto_no_think:
            payload["thinking"] = {"type": "disabled"}
        if auto_effort:
            payload["reasoning_effort"] = auto_effort
        if extra:
            payload.update(extra)

        last_err: Exception | None = None
        switched_direct = False
        expanded_thinking = False
        attempt = 0
        while attempt <= self.max_retries:
            with self._client_lock:
                cli = self._client
                using_proxy = self._using_proxy
            try:
                resp, used_payload = self._post_with_400_compat(cli, headers, payload, max_tokens)
                if resp.status_code in _RETRY_CODES:
                    retry_after = 0.0
                    raw_ra = resp.headers.get("Retry-After")
                    if raw_ra:
                        try:
                            retry_after = min(15.0, max(0.5, float(raw_ra)))
                        except ValueError:
                            retry_after = 0.0
                    err_msg = _friendly_http_error(resp.status_code, resp.text[:200])
                    if attempt < self.max_retries:
                        delay = retry_after if retry_after > 0 else min(10.0, 1.0 * (2**attempt))
                        rem = self._remaining()
                        if rem is not None:
                            delay = min(delay, max(0.0, rem - 0.5))
                        if delay > 0:
                            time.sleep(delay)
                        attempt += 1
                        continue
                    raise RuntimeError(err_msg)
                if resp.status_code >= 400:
                    raise ValueError(_friendly_http_error(resp.status_code, resp.text[:240]))
                try:
                    data = resp.json()
                except ValueError as json_exc:
                    last_err = RuntimeError(
                        f"云端接口返回非 JSON 数据：{resp.text[:160].strip() or json_exc}"
                    )
                    if attempt < self.max_retries:
                        delay = min(4.0, 0.8 * (2**attempt))
                        rem = self._remaining()
                        if rem is not None:
                            delay = min(delay, max(0.0, rem - 0.5))
                        if delay > 0:
                            time.sleep(delay)
                        attempt += 1
                        continue
                    raise last_err from json_exc
                if not isinstance(data, dict):
                    raise RuntimeError(f"云端接口响应格式异常：{str(data)[:160]}")

                choice = (data.get("choices") or [{}])[0]
                msg = choice.get("message") or {}
                content = _extract_message_content(msg)
                finish_reason = str(choice.get("finish_reason") or "").lower()

                # Thinking/reasoning models (cloud AND local Ollama/LM Studio qwen3/deepseek-r1/qwq)
                # can exhaust small max_tokens on internal reasoning and emit empty content.
                has_reasoning = bool(msg.get("reasoning_content") or msg.get("reasoning"))
                if (
                    not content.strip()
                    and (finish_reason == "length" or has_reasoning)
                    and not expanded_thinking
                ):
                    expanded_thinking = True
                    tok_key = "max_completion_tokens" if "max_completion_tokens" in used_payload else "max_tokens"
                    cur_cap = int(used_payload.get(tok_key) or max_tokens)
                    payload = dict(used_payload)
                    payload[tok_key] = max(cur_cap * 4, 2048)
                    continue

                usage = data.get("usage") or {}
                p_tok = int(usage.get("prompt_tokens") or 0)
                c_tok = int(usage.get("completion_tokens") or 0)
                with self._usage_lock:
                    self.total_prompt_tokens += p_tok
                    self.total_completion_tokens += c_tok
                    self.total_requests += 1
                return ChatResult(
                    content=content,
                    prompt_tokens=p_tok,
                    completion_tokens=c_tok,
                )
            except (ValueError, TimeoutError):
                raise
            except Exception as exc:
                last_err = exc
                # If system proxy failed (dead Clash/v2rayN, MITM SSL error, blocked domestic API),
                # immediately switch to direct connection and retry without burning a retry slot!
                if self.is_cloud and using_proxy and not switched_direct and _is_proxy_or_connect_failure(exc):
                    switched_direct = True
                    self._rebuild_client(force_direct=True)
                    continue
                # Stale keep-alive socket on pooled client: refresh transport before retrying
                if isinstance(exc, (httpx.RemoteProtocolError, httpx.ReadError)):
                    self._rebuild_client()
                if attempt < self.max_retries:
                    delay = min(8.0, 0.8 * (2**attempt))
                    rem = self._remaining()
                    if rem is not None:
                        delay = min(delay, max(0.0, rem - 0.5))
                    if delay > 0:
                        time.sleep(delay)
                attempt += 1
        raise RuntimeError(f"无法连接模型服务：{last_err}")

    def test_connection(self) -> str:
        """Quick minimal-token smoke call returning model reply snippet."""
        res = self.chat(
            [{"role": "user", "content": "OK"}],
            temperature=0.0,
            max_tokens=64,
        )
        return res.content.strip() or "OK"

"""Core domain models for UL10nForge v2."""
from __future__ import annotations

from dataclasses import asdict, dataclass, field
import re
from typing import Any

STATUS_PENDING = "pending"
STATUS_TRANSLATED = "translated"
STATUS_EDITED = "edited"
STATUS_FLAGGED = "flagged"
STATUS_FAILED = "failed"
STATUS_SKIPPED = "skipped"

VALID_STATUSES = frozenset({
    STATUS_PENDING,
    STATUS_TRANSLATED,
    STATUS_EDITED,
    STATUS_FLAGGED,
    STATUS_FAILED,
    STATUS_SKIPPED,
})


@dataclass
class GameInfo:
    """Detected Unity game metadata (pure read-only inspection)."""
    game_dir: str
    name: str
    executable: str = ""
    data_dir: str = ""
    runtime_type: str = "unknown"   # mono | il2cpp | unknown
    arch: str = "x64"               # x64 | x86
    unity_version: str = ""
    is_unity: bool = False
    recommended_loader: str = "bepinex"  # bepinex | melonloader
    protection_warning: str = ""
    engine_hint: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class GameProject:
    """Registered game project entry in GlobalStore."""
    id: str
    name: str
    game_dir: str
    runtime_type: str = "unknown"
    arch: str = "x64"
    unity_version: str = ""
    loader: str = "bepinex"
    hook_deployed: bool = False
    last_opened: str = ""
    created_at: str = ""
    source_lang: str = "auto"       # auto | en | ja | ko | ru | fr | de | es

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class Entry:
    """Single display text translation entry."""
    id: int | None
    original: str
    translation: str = ""
    status: str = STATUS_PENDING
    source: str = "xuat_live"       # xuat_live | prescan | xuat_import | manual
    locked: bool = False
    review_level: str = ""          # PASS | FIXED | MINOR | MAJOR | CRITICAL | ""
    review_reason: str = ""
    quality_note: str = ""
    updated_at: str = ""
    prev_translation: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class GlossaryItem:
    """Terminology pair (project-scoped or global)."""
    id: int | None
    term: str
    translation: str
    category: str = "术语"
    note: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


_BACKREF_RE = re.compile(r"(?<!\\)\\[1-9]")


def _ast_has_redos(nodes: Any, in_quantifier: bool = False, state: list[int] | None = None) -> bool:
    """Walk Python regex AST (`re._parser`) to reject nested quantifiers, quantified alternations, backrefs, and polynomial repeat chains."""
    try:
        from re import _parser as sre_parse  # type: ignore[attr-defined]
    except Exception:
        import sre_parse  # type: ignore[no-redef]

    if state is None:
        state = [0]  # [total_large_or_unbounded_repeats]
    repeat_ops = {sre_parse.MAX_REPEAT, sre_parse.MIN_REPEAT}
    possessive_op = getattr(sre_parse, "POSSESSIVE_REPEAT", None)
    if possessive_op is not None:
        repeat_ops.add(possessive_op)
    atomic_op = getattr(sre_parse, "ATOMIC_GROUP", None)

    for op, av in nodes:
        if op in (sre_parse.GROUPREF, sre_parse.GROUPREF_EXISTS):
            return True
        if op in repeat_ops:
            min_r, max_r, sub = av
            is_multi = (max_r == sre_parse.MAXREPEAT) or (max_r > 1)
            if is_multi and in_quantifier:
                return True
            if max_r == sre_parse.MAXREPEAT or max_r > 10:
                state[0] += 1
                if state[0] >= 3:
                    return True
            if _ast_has_redos(sub, in_quantifier=(in_quantifier or is_multi), state=state):
                return True
        elif op == sre_parse.SUBPATTERN:
            if _ast_has_redos(av[3], in_quantifier=in_quantifier, state=state):
                return True
        elif atomic_op is not None and op == atomic_op:
            if _ast_has_redos(av, in_quantifier=in_quantifier, state=state):
                return True
        elif op == sre_parse.BRANCH:
            if in_quantifier:
                return True
            for branch in av[1]:
                if _ast_has_redos(branch, in_quantifier=in_quantifier, state=state):
                    return True
        elif op in (sre_parse.ASSERT, sre_parse.ASSERT_NOT):
            if _ast_has_redos(av[1], in_quantifier=in_quantifier, state=state):
                return True
    return False


def is_safe_regex_pattern(body: str) -> bool:
    """Reject empty, overly long, invalid, or ReDoS-prone regexes via regex AST analysis."""
    if not body or len(body) > 256:
        return False
    if _BACKREF_RE.search(body):
        return False
    try:
        try:
            from re import _parser as sre_parse  # type: ignore[attr-defined]
        except Exception:
            import sre_parse  # type: ignore[no-redef]
        parsed = sre_parse.parse(body)
        if _ast_has_redos(parsed):
            return False
        re.compile(body, re.IGNORECASE)
    except Exception:
        return False
    return True


def _normalize_pattern_lines(raw: Any) -> list[str]:
    items: list[str] = []
    from_str = isinstance(raw, str)
    if from_str:
        raw_list = raw.splitlines()
    elif isinstance(raw, (list, tuple)):
        raw_list = [str(x) for x in raw]
    else:
        raw_list = []
    seen: set[str] = set()
    for line in raw_list:
        s = line.strip()
        if not s or len(s) > 260:
            continue
        if from_str and (s.startswith("#") or s.startswith("//")):
            continue
        if s.lower().startswith("re:"):
            if not is_safe_regex_pattern(s[3:].strip()):
                continue
        key = s.casefold()
        if key not in seen:
            seen.add(key)
            items.append(s)
    return items[:200]


@dataclass
class ExclusionRules:
    """Per-project content exclusion rules: skip matching source texts & reject polluted outputs."""
    source_patterns: list[str] = field(default_factory=list)
    output_patterns: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "source_patterns": list(self.source_patterns),
            "output_patterns": list(self.output_patterns),
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any] | None) -> ExclusionRules:
        if not isinstance(data, dict):
            return cls()
        return cls(
            source_patterns=_normalize_pattern_lines(data.get("source_patterns")),
            output_patterns=_normalize_pattern_lines(data.get("output_patterns")),
        )


@dataclass
class GameContext:
    """Structured game profile inferred by reasoning model."""
    game_name: str = ""
    genre: str = ""
    setting: str = ""
    summary: str = ""
    style: str = ""
    characters: list[str] = field(default_factory=list)
    terms: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)

    @property
    def is_ready(self) -> bool:
        return bool(self.genre or self.setting or self.summary or self.style or self.notes)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any] | None) -> GameContext:
        if not isinstance(data, dict):
            return cls()

        def _fmt_item(x: Any) -> str:
            if isinstance(x, dict):
                name = str(x.get("term") or x.get("name") or x.get("key") or "").strip()
                desc = str(x.get("desc") or x.get("description") or x.get("translation") or x.get("note") or "").strip()
                if name and desc:
                    return f"{name}：{desc}"
                return name or desc
            return str(x).strip()

        def _as_list(val: Any) -> list[Any]:
            return list(val) if isinstance(val, (list, tuple)) else []

        return cls(
            game_name=str(data.get("game_name", "") or "").strip(),
            genre=str(data.get("genre", "") or "").strip(),
            setting=str(data.get("setting", "") or "").strip(),
            summary=str(data.get("summary", "") or "").strip(),
            style=str(data.get("style", "") or "").strip(),
            characters=[s for s in (_fmt_item(x) for x in _as_list(data.get("characters"))) if s],
            terms=[s for s in (_fmt_item(x) for x in _as_list(data.get("terms"))) if s],
            notes=[s for s in (_fmt_item(x) for x in _as_list(data.get("notes"))) if s],
        )


@dataclass
class RoleEndpointConfig:
    """Endpoint config for one logical role (translate or reason)."""
    mode: str = "local"             # local | api
    base_url: str = ""
    api_key: str = ""
    model: str = ""
    temperature: float = 0.2
    max_tokens: int = 1024
    local_model: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any] | None) -> RoleEndpointConfig:
        if not isinstance(data, dict):
            return cls()
        mode = str(data.get("mode", "local") or "local").strip().lower()
        if mode not in ("local", "api"):
            mode = "local"
        try:
            temp = float(data.get("temperature", 0.2))
        except (TypeError, ValueError):
            temp = 0.2
        temp = max(0.0, min(2.0, temp))
        try:
            max_toks = int(data.get("max_tokens", 1024))
        except (TypeError, ValueError):
            max_toks = 1024
        max_toks = max(64, min(32768, max_toks))
        return cls(
            mode=mode,
            base_url=str(data.get("base_url", "") or "").strip(),
            api_key=str(data.get("api_key", "") or "").strip(),
            local_model=str(data.get("local_model") or "").strip(),
            model=str(data.get("model", "") or "").strip(),
            temperature=temp,
            max_tokens=max_toks,
        )


CLOUD_CONCURRENCY_OPTIONS: tuple[int, ...] = (1, 3, 5, 10, 15, 20)
LOCAL_CONCURRENCY_OPTIONS: tuple[int, ...] = (1, 2, 3, 4, 5)
DEFAULT_CLOUD_CONCURRENCY = 5
DEFAULT_LOCAL_CONCURRENCY = 2


def normalize_cloud_concurrency(value: Any) -> int:
    try:
        n = int(value)
    except (TypeError, ValueError):
        return DEFAULT_CLOUD_CONCURRENCY
    return max(1, min(20, n))


def normalize_local_concurrency(value: Any) -> int:
    try:
        n = int(value)
    except (TypeError, ValueError):
        return DEFAULT_LOCAL_CONCURRENCY
    return max(1, min(5, n))


@dataclass
class AppSettings:
    """Application settings persisted in global.db."""
    theme: str = "dark"             # dark | light
    target_lang: str = "zh-CN"
    hardware_mode: str = "auto"     # auto | gpu | cpu
    server_port: int = 18765
    auto_sync_xuat: bool = True
    disable_reasoning: bool = False  # True = skip context inference & AI review, direct translate -> deploy
    sound_effects: bool = True       # Subtle UI feedback chimes
    font_id: str = "notoserif"       # Selected in-game Chinese font (notoserif | lxgwwenkai | fusionpixel)
    quote_style: str = "auto"        # auto | corner (「…」) | curly (“…”)
    overlay_hotkey: str = "Alt+L"    # Global in-game HUD toggle hotkey
    overlay_show_original: bool = True  # Show original text pane & column in live floating HUD
    cloud_concurrency: int = DEFAULT_CLOUD_CONCURRENCY  # 1..20 (recommended: 5)
    local_concurrency: int = DEFAULT_LOCAL_CONCURRENCY  # 1..5  (recommended: 2)
    translate_role: RoleEndpointConfig = field(
        default_factory=lambda: RoleEndpointConfig(mode="local", temperature=0.25, max_tokens=1024)
    )
    reason_role: RoleEndpointConfig = field(
        default_factory=lambda: RoleEndpointConfig(mode="local", temperature=0.15, max_tokens=1536)
    )

    def to_dict(self) -> dict[str, Any]:
        return {
            "theme": self.theme,
            "target_lang": self.target_lang,
            "hardware_mode": self.hardware_mode,
            "server_port": self.server_port,
            "auto_sync_xuat": self.auto_sync_xuat,
            "disable_reasoning": self.disable_reasoning,
            "sound_effects": self.sound_effects,
            "font_id": self.font_id,
            "quote_style": self.quote_style,
            "overlay_hotkey": self.overlay_hotkey,
            "overlay_show_original": bool(self.overlay_show_original),
            "cloud_concurrency": normalize_cloud_concurrency(self.cloud_concurrency),
            "local_concurrency": normalize_local_concurrency(self.local_concurrency),
            "translate_role": self.translate_role.to_dict(),
            "reason_role": self.reason_role.to_dict(),
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any] | None) -> AppSettings:
        if not isinstance(data, dict):
            return cls()
        quote_style = str(data.get("quote_style", "auto") or "auto").strip().lower()
        if quote_style not in ("auto", "corner", "curly"):
            quote_style = "auto"
        theme = str(data.get("theme", "dark") or "dark").strip().lower()
        if theme not in ("dark", "light", "system"):
            theme = "dark"
        hw = str(data.get("hardware_mode", "auto") or "auto").strip().lower()
        if hw not in ("auto", "gpu", "cpu"):
            hw = "auto"
        try:
            port = int(data.get("server_port", 18765) or 18765)
        except (TypeError, ValueError):
            port = 18765
        if not (1024 <= port <= 65535):
            port = 18765
        return cls(
            theme=theme,
            target_lang=str(data.get("target_lang", "zh-CN") or "zh-CN"),
            hardware_mode=hw,
            server_port=port,
            auto_sync_xuat=bool(data.get("auto_sync_xuat", True)),
            disable_reasoning=bool(data.get("disable_reasoning", False)),
            sound_effects=bool(data.get("sound_effects", True)),
            font_id=str(data.get("font_id", "notoserif") or "notoserif"),
            quote_style=quote_style,
            overlay_hotkey=str(data.get("overlay_hotkey", "Alt+L") or "Alt+L").strip() or "Alt+L",
            overlay_show_original=bool(data.get("overlay_show_original", True)),
            cloud_concurrency=normalize_cloud_concurrency(data.get("cloud_concurrency", DEFAULT_CLOUD_CONCURRENCY)),
            local_concurrency=normalize_local_concurrency(data.get("local_concurrency", DEFAULT_LOCAL_CONCURRENCY)),
            translate_role=RoleEndpointConfig.from_dict(data.get("translate_role")),
            reason_role=RoleEndpointConfig.from_dict(data.get("reason_role")),
        )

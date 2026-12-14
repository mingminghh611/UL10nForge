"""Strict, read-only, 100%-safe static text scanner for Unity games.

Design principle — zero pollution & zero risk:
- ONLY scans strictly whitelisted player-facing Unity display components (`TextMeshProUGUI`,
  `TextMeshPro`, `TMP_Text`, `Text`, `TextMesh`) and official structured localization tables
  (`StringTable` from Unity Localization, `LanguageSourceAsset`/`LanguageSource` from I2 Localization).
- Also safely inspects bounded Addressables UI/Localization `.bundle` files under
  `*_Data/StreamingAssets/aa/` using the exact same strict whitelist.
- NEVER scrapes custom MonoBehaviours, arbitrary ScriptableObjects, TextAssets, JSON files,
  Assembly-CSharp.dll, or IL2CPP global-metadata.dat.
- 100% read-only: never modifies any original file in `game_dir`.
"""
from __future__ import annotations

import re
import struct
import time
from dataclasses import dataclass, field
from pathlib import Path

from ul10n.core.quality import is_translatable

# Strictly Unity native display text components — never include generic names like UILabel
# that can collide with custom game scripts and pull non-UI/state strings into global dictionaries.
_DISPLAY_SCRIPTS = frozenset({
    "TextMeshProUGUI",
    "TextMeshPro",
    "TMP_Text",
    "Text",
    "TextMesh",
})
# Strictly official structured localization table MonoBehaviour classes (zero code pollution)
_LOCALIZATION_SCRIPTS = frozenset({
    "StringTable",
    "LanguageSourceAsset",
    "LanguageSource",
})

_MAX_SINGLE_BUNDLE_BYTES = 48 * 1024 * 1024
_MAX_TOTAL_BUNDLE_BYTES = 192 * 1024 * 1024
_BUNDLE_SCAN_TIME_BUDGET_SEC = 5.0

_ASSET_PATTERNS = (
    "globalgamemanagers",
    "globalgamemanagers.assets",
    "mainData",
    "level*",
    "sharedassets*.assets",
    "resources.assets",
    "data.unity3d",
)

_CODE_TOKEN_RE = re.compile(r"^[A-Za-z0-9_./:@#$-]+$")
_CAMEL_IDENT_RE = re.compile(r"^[a-z][a-zA-Z0-9]*[A-Z][a-zA-Z0-9]*$|^[A-Z][a-z0-9]+[A-Z][A-Za-z0-9]+$")
_ASSEMBLY_QUALIFIED_RE = re.compile(
    r",\s*(?:Assembly-CSharp|UnityEngine|Unity\.|mscorlib|System\b|netstandard|Newtonsoft)",
    re.IGNORECASE,
)
_UNITY_INTERNAL_RE = re.compile(
    r"^(?:"
    r"UnityEngine\.|UnityEditor\.|Unity\.|System\.|TMPro\.|com\.unity\.|"
    r"Assets/|Resources/|Packages/|Library/|StreamingAssets/|Prefabs/|Sounds/|Audio/|Sprites/|Textures/|Shaders/|Materials/|Animations?/|Scenes?/|Fonts\s*&\s*Materials/|"
    r"Hidden/|Standard(?:\s*\(Specular setup\))?$|Universal Render Pipeline|Sprites/Default|"
    r"\[[A-Za-z0-9_]+\.[A-Za-z0-9_]+\(\)\]|"
    r"\[(?:DEBUG|INFO|WARN|ERROR|TRACE|StyleSelectorPart)[:\s\]]|"
    r"-\[(?:stringId|debug)\b|"
    r"<map\s+value=|\^\(|yyyy['\-]MM|"
    r"[A-Za-z0-9_]+_[A-Za-z0-9_]+(?:[:\s]|$)|"
    r"(?:Mouse [XY]|Mouse ScrollWheel|Fire[123]|Horizontal|Vertical|Submit|Cancel)$|"
    r"(?:\d{3,4}\s*[x×]\s*\d{3,4}(?:\s*@?\s*\d+\s*Hz)?|\d+\s*Hz)$|"
    r"(?:Direct3D|DirectX|Vulkan|OpenGL|Metal)(?:\s*\d+(?:\.\d+)?)?$|"
    r"(?:Left|Right)(?:Shift|Control|Alt|Command|Bracket|Arrow)$|"
    r"(?:Alpha|Keypad|Joystick(?:Button)?)\d+$|"
    r"Example\s*<sprite=|The\s*<(?:#|color=)[^>]+>count is:|"
    r"Lorem ipsum\b|Some random text\b|"
    r"http://|https://|www\."
    r")",
    re.IGNORECASE,
)
_SMART_STRING_RE = re.compile(r"\{[^{}\n]*:(?:plural|choose|list|p|c)\s*(?:\([^)]*\))?:", re.IGNORECASE)
_DEBUG_LOG_RE = re.compile(
    r"(?:"
    r"NullReferenceException|ArgumentException|InvalidOperationException|StackTrace|"
    r"LiberationSans SDF|\(Instance\)$|\(Clone\)$|"
    r"\.(?:cs|dll|exe|png|jpg|jpeg|wav|ogg|mp3|prefab|asset|mat|shader|fbx|ttf|otf|json|xml|txt)$"
    r")",
    re.IGNORECASE,
)
_PLACEHOLDER_DEFAULT_TEXTS = frozenset({
    "New Text",
    "Text",
    "Button",
    "Label",
    "Toggle",
    "Placeholder",
    "Enter text...",
    "Option A",
    "Option B",
    "Option C",
    "Dropdown",
    "Sample Text",
    "Lorem ipsum",
    "Highlighted",
    "Pressed",
    "Selected",
    "Disabled",
    "ITEM NAME",
    "A) New Label",
    "B) New Label",
    "C) New Label",
    "D) New Label",
    "Default",
    "None",
    "True",
    "False",
    "Null",
    "Empty",
    "Unknown",
    "Undefined",
    "NaN",
    "Infinity",
    "Debug",
    "TODO",
    "FIXME",
    "Untitled",
    "Main Camera",
    "Directional Light",
    "EventSystem",
    "Canvas",
    "GameObject",
    "Transform",
    "AudioListener",
})
_HTML_TAG_STRIP_RE = re.compile(r"</?[a-zA-Z][^>]*>")
_VOWELS = frozenset("aeiouyAEIOUY")


@dataclass
class StaticScanReport:
    """Breakdown of read-only pure-static UI & official localization table scan results."""

    texts: list[str] = field(default_factory=list)
    by_source: dict[str, int] = field(default_factory=dict)
    truncated: bool = False

    @property
    def total(self) -> int:
        return len(self.texts)


def _has_binary_or_surrogate(text: str) -> bool:
    for ch in text:
        code = ord(ch)
        if 0xD800 <= code <= 0xDFFF or code == 0xFFFD:
            return True
        if code < 32 and ch not in ("\n", "\r", "\t"):
            return True
    return False


_COMMON_EN_WORDS = frozenset({
    "the", "to", "of", "and", "a", "in", "is", "it", "you", "that", "for", "on",
    "are", "with", "as", "be", "at", "this", "have", "from", "or", "by", "not",
    "but", "your", "all", "can", "my", "we", "do", "will", "no", "if", "so", "up",
})


def _looks_like_keyboard_gibberish(plain: str) -> bool:
    tokens = re.findall(r"[A-Za-z]+", plain)
    if len(tokens) < 6:
        return False
    no_vowel = sum(1 for w in tokens if len(w) >= 3 and not any(c in _VOWELS for c in w))
    if no_vowel / len(tokens) >= 0.35:
        return True
    weird_clusters = sum(1 for w in tokens if re.search(r"[bcdfghjklmnpqrstvwxz]{4,}", w, re.I))
    if weird_clusters / len(tokens) >= 0.35:
        return True
    # Lowercase multi-word key-mash with zero common English words & high awkward cluster ratio
    if len(tokens) >= 8 and sum(1 for w in tokens if w.islower()) / len(tokens) >= 0.85:
        if not any(w in _COMMON_EN_WORDS for w in tokens):
            odd = sum(
                1 for w in tokens
                if (len(w) == 1 and w not in ("a", "i"))
                or re.search(r"[bcdfghjklmnpqrstvwxz]{3,}|[jqxz][bcdfghjklmnpqrstvwxz]|[bcdfghjklmnpqrstvwxz][jqxz]", w)
            )
            if odd / len(tokens) >= 0.30:
                return True
    return False


def _scan_length_prefixed_utf8(raw: bytes) -> list[str]:
    """Extract 4-byte aligned length-prefixed UTF-8 strings from a UI component body."""
    out: list[str] = []
    n = len(raw)
    i = 28  # skip m_GameObject(12) + m_Enabled(4) + m_Script(12)
    while i + 4 <= n:
        ln = struct.unpack_from("<I", raw, i)[0]
        if 2 <= ln <= 1500 and i + 4 + ln <= n:
            chunk = raw[i + 4 : i + 4 + ln]
            try:
                text = chunk.decode("utf-8", errors="strict")
                if not _has_binary_or_surrogate(text):
                    stripped = text.strip()
                    if stripped and any(c.isalpha() for c in stripped):
                        out.append(stripped)
                    i += 4 + ((ln + 3) & ~3)
                    continue
            except UnicodeDecodeError:
                pass
        i += 4
    return out


def _looks_like_noise_display(text: str) -> bool:
    """Filter non-display identifiers, placeholders, gibberish, and engine noise."""
    s = text.strip()
    if len(s) < 2 or len(s) > 1500 or _has_binary_or_surrogate(s) or not is_translatable(s):
        return True
    if _ASSEMBLY_QUALIFIED_RE.search(s) or _UNITY_INTERNAL_RE.search(s) or _DEBUG_LOG_RE.search(s) or _SMART_STRING_RE.search(s):
        return True
    plain = _HTML_TAG_STRIP_RE.sub(" ", s).strip()
    if not plain or _looks_like_keyboard_gibberish(plain):
        return True
    if len(plain) >= 5 and len(set(plain.casefold())) <= 2:
        return True
    # Reject single code identifiers (e.g. "UI_Button_01", "SetQuality")
    if " " not in s and "\n" not in s and _CODE_TOKEN_RE.match(s):
        if "_" in s or "/" in s or "." in s or ":" in s or "\\" in s:
            return True
        if _CAMEL_IDENT_RE.match(s):
            return True
        if len(s) >= 16 and not s.isalpha():
            return True
    if s in _PLACEHOLDER_DEFAULT_TEXTS or plain in _PLACEHOLDER_DEFAULT_TEXTS:
        return True
    return False


def _resolve_script_class(
    obj,
    env_by_name: dict[str, object],
    cache: dict[tuple[str, int, int], str],
) -> str:
    """Return `m_ClassName` for a MonoBehaviour via its `m_Script` PPtr."""
    raw = obj.get_raw_data()
    if not raw or len(raw) < 28:
        return ""
    fid, pid = struct.unpack_from("<iq", raw, 16)
    sf = obj.assets_file
    sf_name = Path(getattr(sf, "name", "") or "").name.casefold()
    key = (sf_name, fid, pid)
    if key in cache:
        return cache[key]

    cls_name = ""
    try:
        target_sf = None
        if fid == 0:
            target_sf = sf
        elif 0 < fid <= len(sf.externals):
            ext_name = Path(sf.externals[fid - 1].path).name.casefold()
            target_sf = env_by_name.get(ext_name)
        if target_sf is not None:
            ms = target_sf.objects.get(pid)
            if ms is not None and ms.type.name == "MonoScript":
                cls_name = str(getattr(ms.read(), "m_ClassName", "") or "")
    except Exception:
        cls_name = ""
    cache[key] = cls_name
    return cls_name


_PREFERRED_SOURCE_LOCALES = ("en", "ja", "ko", "ru")


def _extract_localization_table_texts(cls_name: str, tree: dict) -> list[str]:
    """Extract strictly verified player-facing strings from Unity Localization or I2 Localization."""
    out: list[str] = []
    if cls_name == "StringTable":
        # Avoid flooding max_entries with FR/DE/ES/PT duplicate tables when a StringTable has locale metadata
        loc_meta = tree.get("m_LocaleId")
        loc_code = ""
        if isinstance(loc_meta, dict):
            loc_code = str(loc_meta.get("m_Code") or "").strip().lower()
        elif isinstance(loc_meta, str):
            loc_code = loc_meta.strip().lower()
        t_name = str(tree.get("m_Name") or "").strip().lower()
        if loc_code:
            base_loc = loc_code.split("-", 1)[0].split("_", 1)[0]
            # Always skip Chinese target tables and non-supported secondary locales (keep EN/JA/KO/RU/FR/DE/ES source games!)
            if base_loc in ("zh", "pt", "it", "pl", "tr", "vi", "th", "ar", "nl", "uk"):
                return out
        elif any(t_name.endswith(suf) for suf in ("_pt", "_it", "_pl", "_tr", "_vi", "_th", "_zh", "_zh-cn", "_zh-hans", "_zh-hant")):
            return out

        rows = tree.get("m_TableData")
        if isinstance(rows, list):
            for row in rows:
                if isinstance(row, dict):
                    val = row.get("m_Localized")
                    if isinstance(val, str) and val.strip():
                        out.append(val)
    elif cls_name in ("LanguageSourceAsset", "LanguageSource"):
        msrc = tree.get("mSource")
        if isinstance(msrc, dict):
            # Prefer English / Japanese / Korean source column index from mLanguages when present
            pref_indices: list[int] = []
            mlangs = msrc.get("mLanguages")
            if isinstance(mlangs, list):
                for pref in _PREFERRED_SOURCE_LOCALES:
                    for idx, linfo in enumerate(mlangs):
                        if not isinstance(linfo, dict):
                            continue
                        code = str(linfo.get("Code") or linfo.get("Name") or "").strip().lower()
                        if code.startswith(pref) and idx not in pref_indices:
                            pref_indices.append(idx)
            terms = msrc.get("mTerms")
            if isinstance(terms, list):
                for item in terms:
                    if not isinstance(item, dict):
                        continue
                    langs = item.get("Languages")
                    if isinstance(langs, list):
                        order = pref_indices + [i for i in range(len(langs)) if i not in pref_indices]
                        for i in order:
                            if 0 <= i < len(langs):
                                txt = langs[i]
                                if isinstance(txt, str) and txt.strip() and is_translatable(txt):
                                    out.append(txt)
                                    break
    return out


def _scan_unitypy_env(
    env,
    *,
    add_fn,
    max_entries: int,
    report: StaticScanReport,
    shared_env_by_name: dict[str, object] | None = None,
) -> dict[str, object]:
    """Scan one loaded UnityPy environment with strict component/table class whitelisting."""
    env_by_name: dict[str, object] = dict(shared_env_by_name) if shared_env_by_name else {}
    for k, af in env.files.items():
        env_by_name[Path(k).name.casefold()] = af
    script_cache: dict[tuple[str, int, int], str] = {}

    for obj in env.objects:
        if len(report.texts) >= max_entries:
            report.truncated = True
            break
        otype = obj.type.name

        # Native Unity TextMesh component (non-MonoBehaviour)
        if otype == "TextMesh":
            try:
                tree = obj.read_typetree()
                val = tree.get("m_Text") or ""
                if isinstance(val, str):
                    add_fn(val, "ui")
            except Exception:
                pass
            continue

        if otype != "MonoBehaviour":
            continue

        # ALWAYS resolve MonoScript class name first so custom/internal game scripts are NEVER scraped
        cls_name = _resolve_script_class(obj, env_by_name, script_cache)
        st = getattr(obj, "serialized_type", None)
        node = getattr(st, "node", None) if st else None
        root_type = str(getattr(node, "m_Type", "") or "") if node is not None else ""

        # Strict Whitelist A: Official Unity Localization / I2 Localization structured tables
        if cls_name in _LOCALIZATION_SCRIPTS and node is not None:
            try:
                tree = obj.read_typetree()
                if isinstance(tree, dict):
                    for s in _extract_localization_table_texts(cls_name, tree):
                        if not add_fn(s, "localization"):
                            break
            except Exception:
                pass
            continue

        # Strict Whitelist B: Unity native UI display text components ONLY
        is_display_cls = cls_name in _DISPLAY_SCRIPTS or (not cls_name and root_type in _DISPLAY_SCRIPTS)
        if not is_display_cls:
            continue

        if node is not None:
            child_names = {c.m_Name for c in getattr(node, "m_Children", []) or []}
            if "m_text" in child_names or "m_Text" in child_names:
                try:
                    tree = obj.read_typetree()
                    val = tree.get("m_text") or tree.get("m_Text") or ""
                    if isinstance(val, str):
                        add_fn(val, "ui")
                except Exception:
                    pass
                continue

        # Stripped IL2CPP build fallback — ONLY for confirmed native `_DISPLAY_SCRIPTS` components.
        # Filter out UnityEvent (`m_OnCullStateChanged`) callback names & assembly-qualified tokens,
        # and stop after extracting the component's single display string (`m_Text` / `m_text`).
        raw = obj.get_raw_data()
        if not raw:
            continue
        raw_strings = _scan_length_prefixed_utf8(raw)
        # If an assembly-qualified UnityEvent signature appears, strings immediately before/after it are callback names
        filtered_raw: list[str] = []
        skip_next = False
        for idx, s in enumerate(raw_strings):
            if _ASSEMBLY_QUALIFIED_RE.search(s):
                # Drop immediately preceding method-name token if it was a single ASCII identifier
                if filtered_raw and " " not in filtered_raw[-1] and filtered_raw[-1].isascii():
                    filtered_raw.pop()
                skip_next = True
                continue
            if skip_next and " " not in s and s.isascii():
                skip_next = False
                continue
            skip_next = False
            filtered_raw.append(s)
        for s in filtered_raw:
            if not _looks_like_noise_display(s):
                add_fn(s, "ui")
                break
    return env_by_name


def _collect_safe_addressable_bundles(data_dir: Path) -> list[Path]:
    """Collect bounded `.bundle` files under `StreamingAssets/aa` (strictly skipping huge media packs)."""
    aa_dir = data_dir / "StreamingAssets" / "aa"
    if not aa_dir.is_dir():
        return []
    cands: list[tuple[int, int, Path]] = []
    try:
        for p in aa_dir.rglob("*.bundle"):
            if not p.is_file():
                continue
            try:
                sz = p.stat().st_size
            except OSError:
                continue
            if sz <= 0 or sz > _MAX_SINGLE_BUNDLE_BYTES:
                continue
            low = p.name.casefold()
            # Prioritize localization / UI / scene / prefab bundles ahead of generic asset packs
            prio = 0 if any(k in low for k in ("localiz", "string", "table", "ui", "menu", "scene", "hud")) else 1
            cands.append((prio, sz, p))
    except OSError:
        return []

    cands.sort(key=lambda x: (x[0], x[1]))
    chosen: list[Path] = []
    total_bytes = 0
    for _prio, sz, p in cands:
        if total_bytes + sz > _MAX_TOTAL_BUNDLE_BYTES:
            continue
        chosen.append(p)
        total_bytes += sz
        if len(chosen) >= 80:
            break
    return chosen


def scan_unity_static_texts_detailed(
    game_dir: str | Path,
    *,
    max_entries: int = 3000,
) -> StaticScanReport:
    """Strictly read-only, 100%-safe scan of static Unity UI components & official localization tables.

    Only extracts display strings from `TextMeshProUGUI`, `TextMeshPro`, `TMP_Text`,
    `Text`, `TextMesh`, Unity `StringTable`, and I2 `LanguageSourceAsset`/`LanguageSource`.
    Everything dynamic/scripted is delegated to XUAT's Hook.
    """
    report = StaticScanReport(by_source={"ui": 0})
    seen: set[str] = set()

    def _add(text: str, bucket: str = "ui") -> bool:
        if len(report.texts) >= max_entries:
            report.truncated = True
            return False
        s = text.strip()
        if not s or s in seen or _looks_like_noise_display(s):
            return True
        seen.add(s)
        report.texts.append(s)
        report.by_source[bucket] = report.by_source.get(bucket, 0) + 1
        return True

    root = Path(game_dir).resolve()
    from ul10n.core.game_detector import _find_unity_layout

    _, data_dir = _find_unity_layout(root)
    if data_dir is None:
        return report

    try:
        import UnityPy  # noqa: PLC0415
    except ImportError:
        return report

    from contextlib import ExitStack
    from fsspec.implementations.local import LocalFileSystem

    class ScanFiles(LocalFileSystem):
        # UnityPy readers can remain in object cycles long after the scan.
        cachable = False

        def __init__(self, handles):
            super().__init__()
            self.handles = handles

        def open(self, path, mode="rb", **kwargs):
            if mode != "rb":
                raise ValueError("扫描仅允许只读打开")
            return self.handles.enter_context(super().open(path, mode, **kwargs))

    files: list[Path] = []
    for pat in _ASSET_PATTERNS:
        files.extend(
            p for p in data_dir.glob(pat)
            if p.is_file() and not p.name.endswith((".resS", ".resource"))
        )

    with ExitStack() as handles:
        base_env_map: dict[str, object] = {}
        if files:
            try:
                env = UnityPy.load(*[str(f) for f in sorted(set(files))], fs=ScanFiles(handles))
                base_env_map = _scan_unitypy_env(env, add_fn=_add, max_entries=max_entries, report=report)
            except Exception:
                pass

        # Safe, strictly bounded read-only pass over Addressables `.bundle` archives (UI & Localization tables only)
        # Pass `base_env_map` so MonoScript references pointing back to globalgamemanagers/resources resolve cleanly!
        if len(report.texts) < max_entries:
            bundles = _collect_safe_addressable_bundles(data_dir)
            deadline = time.monotonic() + _BUNDLE_SCAN_TIME_BUDGET_SEC
            for bpath in bundles:
                if len(report.texts) >= max_entries or time.monotonic() >= deadline:
                    break
                try:
                    b_env = UnityPy.load(str(bpath), fs=ScanFiles(handles))
                    _scan_unitypy_env(
                        b_env,
                        add_fn=_add,
                        max_entries=max_entries,
                        report=report,
                        shared_env_by_name=base_env_map,
                    )
                except Exception:
                    continue
    return report


def scan_unity_display_texts(game_dir: str | Path, *, max_entries: int = 2000) -> list[str]:
    """Read-only pure-static UI scan returning deduplicated display strings."""
    return scan_unity_static_texts_detailed(game_dir, max_entries=max_entries).texts

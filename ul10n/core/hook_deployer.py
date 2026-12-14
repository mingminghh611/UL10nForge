"""One-click safe deployment and clean uninstallation of BepInEx / MelonLoader + XUAT + Fonts.

Never modifies any original game binary or asset file. Tracks every deployed file
in a manifest so uninstall restores the game directory to 100% original state.
"""
from __future__ import annotations

import ctypes
import os
import re
import shutil
import sys
import zipfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from ul10n.core.font_compat import (
    GameFontProfile,
    MAX_SUPPORTED_IL2CPP_METADATA_VERSION,
    ensure_dual_schema_bundle,
    export_legacy_sdf_pack,
    font_stamp_signature,
    inspect_game_font_profile,
    read_il2cpp_metadata_version,
    resolve_available_ugui_font,
)
from ul10n.core.fonts import DEFAULT_FONT_ID, resolve_bundle_file, resolve_sdf_source_bundle
from ul10n.core.models import GameInfo


@dataclass(frozen=True)
class DeployResult:
    loader: str
    runtime_type: str
    arch: str
    config_path: str
    translation_dir: str
    font_bundle: str
    files_written: int
    manifest: dict[str, Any]


def _find_kit(kits_dir: Path, prefix: str) -> Path:
    matches = sorted(kits_dir.glob(f"{prefix}*.zip"))
    if not matches:
        raise FileNotFoundError(f"缺少 Hook 套件压缩包：{prefix}*.zip（位于 {kits_dir}）")
    return matches[-1]


def _select_kit_zips(kits_dir: Path, runtime_type: str, arch: str, loader: str) -> tuple[Path, Path]:
    """Return `(loader_zip, xuat_zip)` matching runtime, arch, and loader choice."""
    is_il2cpp = runtime_type == "il2cpp"
    arch_tag = "x86" if arch == "x86" else "x64"

    if loader == "melonloader":
        if arch_tag != "x64":
            raise ValueError("MelonLoader 备用方案当前仅内置 64 位版本，请改用 BepInEx。")
        if not is_il2cpp:
            raise ValueError("Mono 游戏请使用 BepInEx 5（兼容性最佳）。")
        return (
            _find_kit(kits_dir, "MelonLoader.x64"),
            _find_kit(kits_dir, "XUnity.AutoTranslator-MelonMod-IL2CPP"),
        )

    # Default: BepInEx 5 (Mono) or BepInEx 6 Bleeding Edge (IL2CPP)
    if is_il2cpp:
        return (
            _find_kit(kits_dir, f"BepInEx-Unity.IL2CPP-win-{arch_tag}"),
            _find_kit(kits_dir, "XUnity.AutoTranslator-BepInEx-IL2CPP"),
        )
    return (
        _find_kit(kits_dir, f"BepInEx_win_{arch_tag}_5"),
        _find_kit(kits_dir, "XUnity.AutoTranslator-BepInEx-5"),
    )


def _copy_file_checked(src: Path, dst: Path) -> None:
    """Copy a file with a clear Chinese error if Windows reports it is locked by a running game."""
    dst.parent.mkdir(parents=True, exist_ok=True)
    try:
        shutil.copy2(src, dst)
    except PermissionError as exc:
        raise RuntimeError(
            f"无法更新 {dst.name}：文件正在被占用（游戏可能仍在运行，请先完全关闭游戏窗口后再重试）。"
        ) from exc
    except OSError as exc:
        if getattr(exc, "winerror", None) in (5, 32, 33):
            raise RuntimeError(
                f"无法更新 {dst.name}：文件正在被占用（游戏可能仍在运行，请先完全关闭游戏窗口后再重试）。"
            ) from exc
        raise


_MAX_ZIP_EXTRACT_FILES = 512
_MAX_ZIP_EXTRACT_BYTES = 256 * 1024 * 1024


def _has_symlink_ancestor(path: Path, stop_root: Path) -> bool:
    """Return True if `path` or any parent up to (not including) `stop_root` is a symlink/junction."""
    cur = path
    stop_norm = os.path.normcase(str(stop_root.resolve()))
    is_junc = getattr(os.path, "isjunction", None)
    while True:
        if os.path.normcase(str(cur)) == stop_norm:
            return False
        if os.path.lexists(cur):
            try:
                if cur.is_symlink() or (callable(is_junc) and is_junc(cur)):
                    return True
            except OSError:
                return True
        if cur.parent == cur:
            return False
        cur = cur.parent


def _safe_extract_zip(
    zip_path: Path, dest_root: Path, *, skip_existing: bool = False
) -> tuple[list[str], list[str]]:
    """Safely extract zip into dest_root (zip-slip, symlink & zip-bomb protected).

    Returns `(written_files, newly_created_files)` so uninstall ONLY deletes files
    created by UL10nForge and never clobbers pre-existing player mods/loaders.
    """
    root = dest_root.resolve()
    written: list[str] = []
    created: list[str] = []
    file_count = 0
    total_bytes = 0
    with zipfile.ZipFile(zip_path, "r") as zf:
        for info in zf.infolist():
            if info.is_dir():
                continue
            file_count += 1
            if file_count > _MAX_ZIP_EXTRACT_FILES:
                raise ValueError(f"压缩包文件数量超限（>{_MAX_ZIP_EXTRACT_FILES}）：{zip_path.name}")
            if ((info.external_attr >> 16) & 0o170000) == 0o120000:
                raise ValueError(f"压缩包包含不安全的符号链接：{info.filename}")
            if info.file_size < 0 or total_bytes + info.file_size > _MAX_ZIP_EXTRACT_BYTES:
                raise ValueError(f"压缩包解压体积超限（>{_MAX_ZIP_EXTRACT_BYTES // (1024 * 1024)}MB）：{zip_path.name}")
            rel = info.filename.replace("\\", "/").lstrip("/")
            if not rel or ":" in rel or ".." in Path(rel).parts:
                raise ValueError(f"压缩包包含不安全路径：{info.filename}")
            raw_target = root / rel
            if _has_symlink_ancestor(raw_target, root):
                raise ValueError(f"目标路径包含符号链接或目录联接：{info.filename}")
            target = raw_target.resolve()
            if not target.is_relative_to(root):
                raise ValueError(f"压缩包路径逃逸：{info.filename}")
            existed = target.exists()
            if skip_existing and existed:
                continue
            target.parent.mkdir(parents=True, exist_ok=True)
            try:
                with zf.open(info, "r") as src, target.open("wb") as dst:
                    while True:
                        chunk = src.read(65536)
                        if not chunk:
                            break
                        total_bytes += len(chunk)
                        if total_bytes > _MAX_ZIP_EXTRACT_BYTES:
                            raise ValueError(
                                f"压缩包解压体积超限（>{_MAX_ZIP_EXTRACT_BYTES // (1024 * 1024)}MB）：{zip_path.name}"
                            )
                        dst.write(chunk)
            except PermissionError as exc:
                raise RuntimeError(
                    f"无法写入 {target.name}：文件正在被占用（请先完全关闭游戏窗口后再重试）。"
                ) from exc
            except OSError as exc:
                if getattr(exc, "winerror", None) in (5, 32, 33):
                    raise RuntimeError(
                        f"无法写入 {target.name}：文件正在被占用（请先完全关闭游戏窗口后再重试）。"
                    ) from exc
                raise
            written.append(rel)
            if not existed:
                created.append(rel)
    return written, created


def _normalize_from_lang(source_lang: str | None) -> str:
    """Normalize source language for XUAT `FromLanguage=` (supports auto/en/ja/ko/ru/fr/de/es)."""
    s = (source_lang or "auto").strip().lower()
    if s in ("ja", "jp", "ja-jp"):
        return "ja"
    if s in ("ko", "kr", "ko-kr"):
        return "ko"
    if s in ("ru", "ru-ru"):
        return "ru"
    if s in ("en", "en-us", "en-gb"):
        return "en"
    if s in ("fr", "de", "es", "pt", "it"):
        return s
    return "auto"


def _build_xuat_config(
    *,
    endpoint_url: str,
    fallback_tmp_font_rel: str,
    override_font_name: str = "Microsoft YaHei",
    target_lang: str = "zh",
    source_lang: str = "auto",
    offline_only: bool = False,
    is_il2cpp: bool = False,
    enable_ui_elements: bool | None = None,
    enable_ngui: bool | None = None,
    enable_fairygui: bool | None = None,
    enable_textmesh: bool = False,
    enable_imgui: bool = False,
    live_concurrency: int = 8,
    use_fast_endpoint: bool = True,
) -> str:
    """Build AutoTranslatorConfig.ini tuned for low-latency live translation, zero dialogue soft-locks & zero stutter."""
    lang = "zh" if target_lang.lower().startswith("zh") else target_lang
    from_lang = _normalize_from_lang(source_lang)
    eff_live_conc = max(1, min(20, int(live_concurrency or 8)))
    if offline_only:
        endpoint_line = "Endpoint="
        fallback_line = "FallbackEndpoint="
        custom_block = ""
    elif use_fast_endpoint:
        endpoint_line = "Endpoint=UL10nForgeTranslate"
        fallback_line = "FallbackEndpoint=CustomTranslate"
        custom_block = (
            "\n[UL10nForge]\n"
            f"Url={endpoint_url}\n"
            f"MaxConcurrency={eff_live_conc}\n"
            # XUAT waits for the slowest item. Do not queue twelve lines behind two local slots.
            f"MaxBatchSize={min(4, eff_live_conc)}\n"
            "DelaySeconds=0.1\n"
            "\n[Custom]\n"
            f"Url={endpoint_url}\n"
            "EnableShortDelay=True\n"
            "DisableSpamChecks=True\n"
        )
    else:
        endpoint_line = "Endpoint=CustomTranslate"
        fallback_line = "FallbackEndpoint="
        custom_block = (
            "\n[Custom]\n"
            f"Url={endpoint_url}\n"
            "EnableShortDelay=True\n"
            "DisableSpamChecks=True\n"
        )
    # On stripped IL2CPP games, probing stripped UI modules triggers Il2CppInterop resolution errors.
    # CRITICAL PERF FIX: Keep EnableTextMesh=False by default (matching XUnity's own default), because
    # EnableTextMesh=True installs a global Harmony hook on `GameObject.SetActive(bool)` that runs
    # `GetComponentsInChildren(TextMesh)` on every object activation in the game (major walking stutter!).
    # CRITICAL GAMEPLAY / UI SOFT-LOCK FIX:
    # - TextGetterCompatibilityMode=True on Mono (not implemented on IL2CPP): returns original text when
    #   game C# scripts read `.text` (`dialogueText.text == line`, `switch (button.text)`), preventing
    #   stuck dialogue boxes and dead UI buttons!
    # - DisableTextMeshProScrollInEffects=False (XUnity's own safe default): prevents hooking
    #   `maxVisibleCharacters` to 99999 which crashes typewriter coroutines indexing `text[maxVisibleCharacters]`
    #   or checking `maxVisibleCharacters == totalChars`!
    # - IgnoreVirtualTextSetterCallingRules=False on Mono (avoids conflicting with TextGetterCompatibilityMode),
    #   True on IL2CPP.
    # Hard IL2CPP safety invariant: never enable UIElements / NGUI / FairyGUI / TextMesh hooks on IL2CPP,
    # as Il2CppInterop Harmony patches on stripped/optional UI modules frequently cause boot crashes & black screens.
    extra_fw = "False" if is_il2cpp else ("True" if (enable_ui_elements is None or enable_ui_elements) else "False")
    tm_fw = "True" if (enable_textmesh and not is_il2cpp) else "False"
    imgui_fw = "True" if (enable_imgui and not is_il2cpp) else "False"
    ngui_fw = "False" if is_il2cpp else ("True" if (enable_ngui is None or enable_ngui) else "False")
    fairy_fw = "False" if is_il2cpp else ("True" if (enable_fairygui is None or enable_fairygui) else "False")
    text_getter_compat = "False" if is_il2cpp else "True"
    ignore_virtual_setter = "True" if is_il2cpp else "False"
    return (
        "[Service]\n"
        f"{endpoint_line}\n"
        f"{fallback_line}\n"
        "\n"
        "[General]\n"
        f"Language={lang}\n"
        f"FromLanguage={from_lang}\n"
        "\n"
        "[Files]\n"
        "Directory=Translation\\{Lang}\\Text\n"
        "OutputFile=Translation\\{Lang}\\Text\\_AutoGeneratedTranslations.txt\n"
        "\n"
        "[TextFrameworks]\n"
        "EnableUGUI=True\n"
        f"EnableUIElements={extra_fw}\n"
        f"EnableNGUI={ngui_fw}\n"
        "EnableTextMeshPro=True\n"
        f"EnableTextMesh={tm_fw}\n"
        f"EnableFairyGUI={fairy_fw}\n"
        f"EnableIMGUI={imgui_fw}\n"
        "\n"
        "[Behaviour]\n"
        "MaxCharactersPerTranslation=1200\n"
        "IgnoreWhitespaceInDialogue=True\n"
        "IgnoreWhitespaceInNGUI=True\n"
        "MinDialogueChars=20\n"
        "ForceSplitTextAfterCharacters=0\n"
        "CopyToClipboard=False\n"
        "EnableUIResizing=True\n"
        "EnableBatching=True\n"
        "UseStaticTranslations=True\n"
        f"OverrideFont={override_font_name}\n"
        "OverrideFontTextMeshPro=\n"
        f"FallbackFontTextMeshPro={fallback_tmp_font_rel}\n"
        "ResizeUILineSpacingScale=0.85\n"
        "ForceUIResizing=False\n"
        "HandleRichText=True\n"
        f"TextGetterCompatibilityMode={text_getter_compat}\n"
        f"IgnoreVirtualTextSetterCallingRules={ignore_virtual_setter}\n"
        "EnableTextAssetRedirector=False\n"
        "EnableSafeMode=True\n"
        "EnableSilentMode=True\n"
        "EnableTranslationScoping=False\n"
        "DisableTextMeshProScrollInEffects=False\n"
        "TemplateAllNumberAway=True\n"
        "CacheRegexLookups=True\n"
        "CacheRegexPatternResults=True\n"
        "CacheWhitespaceDifferences=True\n"
        "CacheParsedTranslations=True\n"
        "ReloadTranslationsOnFileChange=True\n"
        "\n"
        "[Texture]\n"
        "EnableTextureTranslation=False\n"
        "EnableTextureScanOnSceneLoad=False\n"
        "EnableSpriteRendererHooking=False\n"
        "EnableSpriteHooking=False\n"
        "\n"
        "[ResourceRedirector]\n"
        "EnableTextAssetRedirector=False\n"
        "CacheMetadataForAllFiles=False\n"
        f"{custom_block}"
    )


def _safe_bepinex_cfg_text(*, is_il2cpp: bool = False) -> str:
    """Minimal safe BepInEx.cfg avoiding console clutter, Unity-log hook conflicts, and Mono manager destruction."""
    chainloader = "" if is_il2cpp else "[Chainloader]\nHideManagerGameObject = true\n\n"
    return (
        f"{chainloader}"
        "[Logging]\n"
        "UnityLogListening = false\n"
        "\n"
        "[Logging.Console]\n"
        "Enabled = false\n"
        "\n"
        "[Logging.Disk]\n"
        "Enabled = true\n"
        "LogLevels = Fatal, Error, Warning, Message, Info\n"
    )


def _resolve_fast_endpoint_dll(app_root: Path, loader: str) -> tuple[Path | None, str]:
    """Return `(src_dll_path, dest_relative_posix_path)` for UL10nForgeTranslate.dll."""
    src = app_root / "ul10n" / "resources" / "xuat_endpoint" / "UL10nForgeTranslate.dll"
    if loader == "melonloader":
        return (src if src.is_file() else None), "UserLibs/Translators/UL10nForgeTranslate.dll"
    return (
        (src if src.is_file() else None),
        "BepInEx/plugins/XUnity.AutoTranslator/Translators/UL10nForgeTranslate.dll",
    )


def _sync_fast_endpoint_dll(
    game_dir: Path, app_root: Path, loader: str
) -> tuple[bool, list[str], list[str]]:
    """Install/upgrade UL10nForgeTranslate.dll into XUnity's Translators folder."""
    src, rel = _resolve_fast_endpoint_dll(app_root, loader)
    if src is None or not src.is_file():
        return False, [], []
    dst = game_dir / rel
    existed = dst.exists()
    dst.parent.mkdir(parents=True, exist_ok=True)
    if (not existed) or (dst.stat().st_size != src.stat().st_size) or (dst.read_bytes() != src.read_bytes()):
        _copy_file_checked(src, dst)
    return True, [rel], ([] if existed else [rel])


def _resolve_fontguard_dll(app_root: Path, loader: str, runtime_type: str) -> tuple[Path | None, str]:
    """Return `(src_dll_path, dest_relative_posix_path)` for the matching UL10nForge.FontGuard DLL."""
    fg_dir = app_root / "ul10n" / "resources" / "font_guard"
    if loader == "melonloader":
        src = fg_dir / "UL10nForge.FontGuard.Melon.dll"
        return (src if src.is_file() else None), "Mods/UL10nForge.FontGuard.Melon.dll"
    if runtime_type == "il2cpp":
        src = fg_dir / "UL10nForge.FontGuard.IL2CPP.dll"
        return (
            (src if src.is_file() else None),
            "BepInEx/plugins/UL10nForge.FontGuard/UL10nForge.FontGuard.IL2CPP.dll",
        )
    src = fg_dir / "UL10nForge.FontGuard.Mono.dll"
    return (
        (src if src.is_file() else None),
        "BepInEx/plugins/UL10nForge.FontGuard/UL10nForge.FontGuard.Mono.dll",
    )


def _fontguard_ini_rel(loader: str) -> str:
    if loader == "melonloader":
        return "AutoTranslator/ul10n_fontguard.ini"
    return "BepInEx/config/ul10n_fontguard.ini"


def _build_fontguard_ini(
    *,
    font_ttf_rel: str,
    os_font_name: str,
    legacy_sdf_rel: str,
    fallback_bundle_rel: str = "",
    is_il2cpp: bool = False,
) -> str:
    _ = is_il2cpp
    return (
        "[FontGuard]\n"
        f"FontTtf={font_ttf_rel}\n"
        f"OsFont={os_font_name}\n"
        f"FallbackBundle={fallback_bundle_rel}\n"
        f"LegacySdf={legacy_sdf_rel}\n"
        "EnableDynamicTmp=True\n"
        "EnableLegacySdf=True\n"
        "EnableUiToolkit=True\n"
        "EnableLegacyTextFix=True\n"
    )


def _should_prefer_unity6_os_fallback(profile: GameFontProfile) -> bool:
    """Unity 6000.0–6000.2 lacks a 6000.0 bundle (u6000 is 6000.3); prefer native TMP 3.2+ OS/TTF dynamic fallback."""
    ver = profile.unity_tuple
    if ver is None:
        return False
    return (6000, 0, 0) <= ver < (6000, 3, 0) and profile.supports_os_create_font


def _needs_legacy_bundle(profile: GameFontProfile) -> bool:
    if profile.unity_tuple and profile.unity_tuple[0] >= 2020:
        return False
    return profile.tmp_schema != "modern_110"


def _sync_fonts_and_guard(
    game_dir: Path,
    game_info: GameInfo,
    *,
    app_root: Path,
    chosen_loader: str,
    runtime_type: str,
    font_id: str,
    paths: dict[str, Path],
) -> tuple[str, str, str, list[str], list[str], GameFontProfile]:
    """Deploy/upgrade fonts, legacy SDF pack, and UL10nForge.FontGuard into `game_dir`.

    Returns `(fallback_tmp_rel, override_ugui_font, bundle_name, written_files, created_files, profile)`.
    """
    written: list[str] = []
    created: list[str] = []

    profile = inspect_game_font_profile(game_dir, runtime_type, game_info.unity_version)
    bundle_src, font_opt = resolve_bundle_file(app_root, game_info.unity_version, font_id)
    override_ugui_font = resolve_available_ugui_font(font_opt.ugui_font)

    paths["font_dir"].mkdir(parents=True, exist_ok=True)
    stamp_path = paths["font_dir"] / ".ul10n_font_stamp"
    prev_stamp = ""
    if stamp_path.is_file():
        try:
            prev_stamp = stamp_path.read_text(encoding="utf-8", errors="ignore").strip()
        except OSError:
            prev_stamp = ""

    bundle_name = ""
    fallback_tmp_rel = ""
    fallback_bundle_rel = ""
    use_u6_os = _should_prefer_unity6_os_fallback(profile)
    src_mtime = bundle_src.stat().st_mtime if (bundle_src is not None and bundle_src.is_file()) else 0.0
    cur_stamp = "107:" + font_stamp_signature(
        font_id=font_opt.id,
        bundle_name=bundle_src.name if (bundle_src is not None and bundle_src.is_file()) else "",
        tmp_schema=profile.tmp_schema,
        tmp_assembly=profile.tmp_assembly,
        src_mtime=src_mtime,
    )

    # Always place the best matching pre-baked SDF AssetBundle on disk (including u2022 for Unity 6000.0-6000.2)
    # so FontGuard Layer 3 always has a direct AssetBundle backup even if dynamic CreateFontAsset is stripped!
    if bundle_src is not None and bundle_src.is_file():
        bundle_name = bundle_src.name
        bundle_dst = paths["font_dir"] / bundle_name
        existed = bundle_dst.exists()
        if (not existed) or (prev_stamp != cur_stamp):
            ensure_dual_schema_bundle(
                bundle_src,
                bundle_dst,
                target_assembly=profile.tmp_assembly,
                require_legacy_schema=_needs_legacy_bundle(profile),
            )
        rel = bundle_dst.relative_to(game_dir).as_posix()
        written.append(rel)
        if not existed:
            created.append(rel)
        fallback_bundle_rel = rel.replace("/", "\\")

    if use_u6_os:
        # Native TMP 4.0 / Unity 6 dynamic OS fallback for XUAT; FontGuard layers 2/3/4 guarantee zero tofu
        fallback_tmp_rel = override_ugui_font
    else:
        fallback_tmp_rel = fallback_bundle_rel

    # Always ensure user's chosen .ttf is present in game's Fonts dir (used by FontGuard Layer 2 dynamic TMP!)
    ttf_rel = ""
    ttf_src = font_opt.preview_ttf_path
    if ttf_src is not None and ttf_src.is_file():
        ttf_dst = paths["font_dir"] / ttf_src.name
        existed = ttf_dst.exists()
        if (not existed) or (ttf_dst.stat().st_size != ttf_src.stat().st_size):
            _copy_file_checked(ttf_src, ttf_dst)
        rel_ttf = ttf_dst.relative_to(game_dir).as_posix()
        written.append(rel_ttf)
        if not existed:
            created.append(rel_ttf)
        ttf_rel = rel_ttf.replace("/", "\\")

    # Always export the engine-version-agnostic SDF pack (`ul10n_legacy_sdf.dat`, cached via stamp)
    # so FontGuard Layer 4 can build a native Legacy 1.x OR Modern 1.1.0 TMP_FontAsset in memory
    # even when BOTH CreateFontAsset AND AssetBundle loading fail!
    legacy_sdf_rel = ""
    sdf_src, _ = resolve_sdf_source_bundle(app_root, font_opt.id)
    if sdf_src is not None and sdf_src.is_file():
        legacy_dst = paths["font_dir"] / "ul10n_legacy_sdf.dat"
        existed = legacy_dst.exists()
        if (not existed) or (prev_stamp != cur_stamp):
            if export_legacy_sdf_pack(sdf_src, legacy_dst):
                rel_sdf = legacy_dst.relative_to(game_dir).as_posix()
                written.append(rel_sdf)
                if not existed:
                    created.append(rel_sdf)
                legacy_sdf_rel = rel_sdf.replace("/", "\\")
        elif legacy_dst.is_file():
            rel_sdf = legacy_dst.relative_to(game_dir).as_posix()
            written.append(rel_sdf)
            legacy_sdf_rel = rel_sdf.replace("/", "\\")

    # Write stamp file so repeated refresh_hook_config calls stay <2ms
    stamp_existed = stamp_path.exists()
    try:
        stamp_path.write_text(cur_stamp, encoding="utf-8", newline="\n")
        rel_stamp = stamp_path.relative_to(game_dir).as_posix()
        written.append(rel_stamp)
        if not stamp_existed:
            created.append(rel_stamp)
    except OSError:
        pass

    # Deploy UL10nForge.FontGuard runtime plugin + config
    fg_src, fg_rel = _resolve_fontguard_dll(app_root, chosen_loader, runtime_type)
    if fg_src is not None and fg_src.is_file():
        fg_dst = game_dir / fg_rel
        fg_existed = fg_dst.exists()
        fg_dst.parent.mkdir(parents=True, exist_ok=True)
        if (not fg_existed) or (fg_dst.stat().st_size != fg_src.stat().st_size) or (fg_dst.read_bytes() != fg_src.read_bytes()):
            _copy_file_checked(fg_src, fg_dst)
        written.append(fg_rel)
        if not fg_existed:
            created.append(fg_rel)

        fg_ini_rel = _fontguard_ini_rel(chosen_loader)
        fg_ini_dst = game_dir / fg_ini_rel
        fg_ini_existed = fg_ini_dst.exists()
        fg_ini_dst.parent.mkdir(parents=True, exist_ok=True)
        fg_ini_dst.write_text(
            _build_fontguard_ini(
                font_ttf_rel=ttf_rel,
                os_font_name=override_ugui_font,
                legacy_sdf_rel=legacy_sdf_rel,
                fallback_bundle_rel=fallback_bundle_rel,
                is_il2cpp=(runtime_type == "il2cpp"),
            ),
            encoding="utf-8",
            newline="\n",
        )
        written.append(fg_ini_rel)
        if not fg_ini_existed:
            created.append(fg_ini_rel)

    return fallback_tmp_rel, override_ugui_font, bundle_name, written, created, profile


def get_xuat_paths(game_dir: str | Path, loader: str = "bepinex") -> dict[str, Path]:
    """Return canonical XUAT config, translation dir, auto-generated file, and curated export file."""
    root = Path(game_dir).resolve()
    if loader == "melonloader":
        base = root / "AutoTranslator"
        cfg = base / "Config.ini"
        tr_dir = base / "Translation" / "zh" / "Text"
        font_dir = base / "Translation" / "zh" / "Fonts"
    else:
        base = root / "BepInEx"
        cfg = base / "config" / "AutoTranslatorConfig.ini"
        tr_dir = base / "Translation" / "zh" / "Text"
        font_dir = base / "Translation" / "zh" / "Fonts"
    return {
        "base": base,
        "config": cfg,
        "translation_dir": tr_dir,
        "auto_file": tr_dir / "_AutoGeneratedTranslations.txt",
        "curated_file": tr_dir / "00_UL10nForge.txt",
        "font_dir": font_dir,
    }


def deploy_hook(
    game_info: GameInfo,
    *,
    app_root: Path,
    project_id: str,
    server_port: int,
    loader: str | None = None,
    target_lang: str = "zh-CN",
    source_lang: str = "auto",
    font_id: str = DEFAULT_FONT_ID,
    live_concurrency: int = 8,
    previous_manifest: dict[str, Any] | None = None,
) -> DeployResult:
    """Deploy BepInEx/MelonLoader + XUAT + Chinese Font fallback into a Unity game directory."""
    game_dir = Path(game_info.game_dir).resolve()
    if not game_dir.is_dir():
        raise FileNotFoundError(f"游戏目录不存在：{game_dir}")
    has_unity_evidence = bool(
        game_info.is_unity
        or game_info.data_dir
        or game_info.runtime_type in ("mono", "il2cpp")
        or (game_dir / "UnityPlayer.dll").is_file()
        or any(p.is_dir() and p.name.endswith("_Data") for p in game_dir.iterdir())
    )
    if not has_unity_evidence:
        hint = f"（识别为 {game_info.engine_hint}）" if game_info.engine_hint else ""
        raise ValueError(
            f"当前目录不是 Unity 引擎游戏{hint}：未找到 UnityPlayer.dll 或 *_Data 目录。"
            "UL10nForge 仅支持 Unity 引擎游戏，已阻止无效注入。"
        )

    chosen_loader = (loader or game_info.recommended_loader or "bepinex").lower()
    if game_info.arch == "arm64":
        raise ValueError("检测到 ARM64 架构游戏，当前内置 BepInEx / MelonLoader 仅支持 Windows x64 / x86。")
    runtime_type = game_info.runtime_type if game_info.runtime_type in ("mono", "il2cpp") else "mono"
    arch = game_info.arch if game_info.arch in ("x64", "x86") else "x64"

    kits_dir = app_root / "resources" / "hook_kits"
    loader_zip, xuat_zip = _select_kit_zips(kits_dir, runtime_type, arch, chosen_loader)

    previous = previous_manifest or getattr(game_info, "_deployment", {}) or {}
    prev_files = {
        str(x).replace("\\", "/").casefold()
        for x in (*(previous.get("files") or []), *(previous.get("created_files") or []))
    }

    # Detect if player already had third-party mods/loaders/proxy DLLs installed
    if chosen_loader == "bepinex":
        if (game_dir / "MelonLoader").is_dir() and (game_dir / "version.dll").is_file():
            raise RuntimeError(
                "检测到游戏目录已安装 MelonLoader（version.dll），同时安装 BepInEx 会导致双注入启动崩溃。"
                "请先卸载 MelonLoader，或在工作台选择 MelonLoader 接入。"
            )
        if (
            (game_dir / "winhttp.dll").is_file()
            and not (game_dir / "BepInEx" / "core").is_dir()
            and not (game_dir / "doorstop_config.ini").is_file()
            and "winhttp.dll" not in prev_files
        ):
            raise RuntimeError(
                "检测到游戏目录已存在非 BepInEx 的第三方 winhttp.dll（可能是其他 Mod、画质补丁或平台插件），"
                "为避免覆盖导致游戏启动报错已停止部署。请先备份/移出该文件，或对 64 位 IL2CPP 游戏改用 MelonLoader。"
            )
        if (game_dir / "BepInEx" / "core").is_dir():
            has_bep5 = (game_dir / "BepInEx" / "core" / "BepInEx.Preloader.dll").is_file()
            has_bep6_il2 = (game_dir / "BepInEx" / "core" / "BepInEx.Unity.IL2CPP.dll").is_file()
            if runtime_type == "il2cpp" and has_bep5 and not has_bep6_il2:
                raise RuntimeError(
                    "检测到游戏目录已存在 BepInEx 5 (Mono) 文件，但当前游戏为 IL2CPP 运行时，混合部署会导致启动崩溃。"
                    "请先备份并清理旧的 BepInEx 目录后重新接入。"
                )
            if runtime_type == "mono" and has_bep6_il2 and not has_bep5:
                raise RuntimeError(
                    "检测到游戏目录已存在 BepInEx 6 (IL2CPP) 文件，但当前游戏为 Mono 运行时，混合部署会导致启动崩溃。"
                    "请先备份并清理旧的 BepInEx 目录后重新接入。"
                )
        plugins_dir = game_dir / "BepInEx" / "plugins"
        other_plugins = [
            p for p in (plugins_dir.iterdir() if plugins_dir.is_dir() else [])
            if not p.name.lower().startswith(("xunity.", "ul10nforge.", "readme (autotranslator)"))
        ]
        preexisting_loader = (game_dir / "BepInEx" / "core").is_dir() and bool(other_plugins)
    else:
        if (game_dir / "BepInEx" / "core").is_dir() and (game_dir / "winhttp.dll").is_file():
            raise RuntimeError(
                "检测到游戏目录已安装 BepInEx（winhttp.dll），同时安装 MelonLoader 会导致双注入启动崩溃。"
                "请先卸载 BepInEx，或在工作台改用 BepInEx 接入。"
            )
        if (
            (game_dir / "version.dll").is_file()
            and not (game_dir / "MelonLoader").is_dir()
            and "version.dll" not in prev_files
        ):
            raise RuntimeError(
                "检测到游戏目录已存在非 MelonLoader 的第三方 version.dll，为避免覆盖导致启动崩溃已停止部署。"
                "请改用 BepInEx 接入，或先备份/移出该文件。"
            )
        mods_dir = game_dir / "Mods"
        other_mods = [
            p for p in (mods_dir.iterdir() if mods_dir.is_dir() else [])
            if not p.name.lower().startswith(("xunity.", "ul10nforge."))
        ]
        preexisting_loader = (game_dir / "MelonLoader").is_dir() and bool(other_mods)

    # Pre-flight write check so read-only / UAC-protected directories fail cleanly before partial extraction
    probe = game_dir / f".ul10n_write_probe_{os.getpid()}.tmp"
    try:
        probe.write_bytes(b"")
    except OSError as exc:
        raise RuntimeError(
            f"游戏目录无写入权限（{game_dir}）：请将游戏移出受保护的系统目录，或调整文件夹权限后重试。"
        ) from exc
    finally:
        if probe.exists():
            try:
                probe.unlink()
            except OSError:
                pass

    written_files: list[str] = []
    created_files: list[str] = []
    w_loader, c_loader = _safe_extract_zip(loader_zip, game_dir, skip_existing=preexisting_loader)
    written_files.extend(w_loader)
    created_files.extend(c_loader)
    w_xuat, c_xuat = _safe_extract_zip(xuat_zip, game_dir, skip_existing=False)
    written_files.extend(w_xuat)
    created_files.extend(c_xuat)

    paths = get_xuat_paths(game_dir, chosen_loader)
    paths["translation_dir"].mkdir(parents=True, exist_ok=True)
    paths["font_dir"].mkdir(parents=True, exist_ok=True)
    paths["config"].parent.mkdir(parents=True, exist_ok=True)

    fallback_tmp_rel, override_ugui_font, bundle_name, w_fonts, c_fonts, font_profile = _sync_fonts_and_guard(
        game_dir,
        game_info,
        app_root=app_root,
        chosen_loader=chosen_loader,
        runtime_type=runtime_type,
        font_id=font_id,
        paths=paths,
    )
    written_files.extend(w_fonts)
    created_files.extend(c_fonts)

    if not paths["auto_file"].exists():
        paths["auto_file"].write_text("", encoding="utf-8", newline="\n")
        rel_auto = paths["auto_file"].relative_to(game_dir).as_posix()
        written_files.append(rel_auto)
        created_files.append(rel_auto)

    # Optional offline Cpp2IL pre-placement for MelonLoader (avoids GitHub download failure)
    if chosen_loader == "melonloader":
        kits_dir = app_root / "resources" / "hook_kits"
        cpp2il_cands = sorted(kits_dir.glob("Cpp2IL*.exe")) if kits_dir.is_dir() else []
        if cpp2il_cands:
            cpp2il_dst = (
                game_dir
                / "MelonLoader"
                / "Dependencies"
                / "Il2CppAssemblyGenerator"
                / "Cpp2IL"
                / "Cpp2IL.exe"
            )
            cpp2il_dst.parent.mkdir(parents=True, exist_ok=True)
            existed = cpp2il_dst.exists()
            shutil.copy2(cpp2il_cands[0], cpp2il_dst)
            rel_cpp = cpp2il_dst.relative_to(game_dir).as_posix()
            written_files.append(rel_cpp)
            if not existed:
                created_files.append(rel_cpp)

    # Write safe BepInEx.cfg on fresh BepInEx deploy (disables UnityLogListening & hides Mono manager GO)
    if chosen_loader == "bepinex" and not preexisting_loader:
        bep_cfg = game_dir / "BepInEx" / "config" / "BepInEx.cfg"
        if not bep_cfg.exists():
            bep_cfg.write_text(_safe_bepinex_cfg_text(is_il2cpp=(runtime_type == "il2cpp")), encoding="utf-8", newline="\n")
            rel_bep = bep_cfg.relative_to(game_dir).as_posix()
            written_files.append(rel_bep)
            created_files.append(rel_bep)

    has_fast_ep, w_ep, c_ep = _sync_fast_endpoint_dll(game_dir, app_root, chosen_loader)
    written_files.extend(w_ep)
    created_files.extend(c_ep)

    endpoint_url = f"http://127.0.0.1:{int(server_port)}/xuat/translate/{project_id}"
    cfg_text = _build_xuat_config(
        endpoint_url=endpoint_url,
        fallback_tmp_font_rel=fallback_tmp_rel,
        override_font_name=override_ugui_font,
        target_lang=target_lang,
        source_lang=source_lang,
        is_il2cpp=(runtime_type == "il2cpp"),
        enable_ui_elements=font_profile.has_ui_elements,
        enable_ngui=font_profile.has_ngui,
        enable_fairygui=font_profile.has_fairygui,
        enable_textmesh=font_profile.has_textmesh_primary,
        enable_imgui=font_profile.has_imgui_primary,
        live_concurrency=live_concurrency,
        use_fast_endpoint=has_fast_ep,
    )
    cfg_existed = paths["config"].exists()
    paths["config"].write_text(cfg_text, encoding="utf-8", newline="\n")
    rel_cfg = paths["config"].relative_to(game_dir).as_posix()
    written_files.append(rel_cfg)
    if not cfg_existed:
        created_files.append(rel_cfg)
    if not paths["curated_file"].exists():
        created_files.append(paths["curated_file"].relative_to(game_dir).as_posix())

    unique_files = list(dict.fromkeys(written_files))
    # Standalone callers can reuse the same detection result. AppServices
    # supplies the persisted manifest when creating a new detection result.
    previous = previous_manifest or getattr(game_info, "_deployment", {})
    if previous.get("loader") == chosen_loader and previous.get("root") in (None, str(game_dir)):
        created_files.extend(previous.get("created_files") or [])
    unique_created = list(dict.fromkeys(created_files))
    manifest = {
        "root": str(game_dir),
        "loader": chosen_loader,
        "runtime_type": runtime_type,
        "arch": arch,
        "loader_zip": loader_zip.name,
        "xuat_zip": xuat_zip.name,
        "font_bundle": bundle_name,
        "preexisting_loader": preexisting_loader,
        "files": unique_files,
        "created_files": unique_created,
    }
    game_info._deployment = manifest
    return DeployResult(
        loader=chosen_loader,
        runtime_type=runtime_type,
        arch=arch,
        config_path=str(paths["config"]),
        translation_dir=str(paths["translation_dir"]),
        font_bundle=bundle_name,
        files_written=len(unique_files),
        manifest=manifest,
    )


def refresh_hook_config(
    game_info: GameInfo,
    *,
    app_root: Path,
    project_id: str,
    server_port: int,
    loader: str | None = None,
    target_lang: str = "zh",
    source_lang: str = "auto",
    preexisting_loader: bool = False,
    font_id: str = DEFAULT_FONT_ID,
    live_concurrency: int = 8,
    manifest: dict[str, Any] | None = None,
) -> None:
    """Refresh deployed files and track new files for uninstall.
    Self-healing config refresh called before launching an already-deployed game.

    Ensures AutoTranslatorConfig.ini reflects the latest safe IL2CPP/Unity-version rules and
    patches BepInEx.cfg (when managed by UL10nForge) to keep UnityLogListening=false.
    """
    game_dir = Path(game_info.game_dir).resolve()
    if not game_dir.is_dir():
        return
    chosen_loader = (loader or game_info.recommended_loader or "bepinex").lower()
    if chosen_loader == "melonloader" and (game_info.runtime_type != "il2cpp" or game_info.arch != "x64"):
        chosen_loader = "bepinex"

    paths = get_xuat_paths(game_dir, chosen_loader)
    paths["translation_dir"].mkdir(parents=True, exist_ok=True)
    paths["config"].parent.mkdir(parents=True, exist_ok=True)
    created = [paths[k].relative_to(game_dir).as_posix() for k in ("config", "auto_file")
               if not paths[k].exists()]
    if not paths["auto_file"].exists():
        paths["auto_file"].write_text("", encoding="utf-8", newline="\n")

    runtime_type = game_info.runtime_type if game_info.runtime_type in ("mono", "il2cpp") else "mono"
    fallback_tmp_rel, override_ugui_font, _bundle_name, _w_f, _c_f, font_profile = _sync_fonts_and_guard(
        game_dir,
        game_info,
        app_root=app_root,
        chosen_loader=chosen_loader,
        runtime_type=runtime_type,
        font_id=font_id,
        paths=paths,
    )

    if chosen_loader == "bepinex" and (not preexisting_loader or game_info.runtime_type == "il2cpp"):
        bep_cfg = game_dir / "BepInEx" / "config" / "BepInEx.cfg"
        if bep_cfg.is_file():
            try:
                raw_bep = bep_cfg.read_text(encoding="utf-8", errors="ignore")
                patched = raw_bep.replace("UnityLogListening = true", "UnityLogListening = false")
                # Also silence BepInEx popup console window (stay strictly inside [Logging.Console] section!)
                patched = re.sub(
                    r"(\[Logging\.Console\][^\[]*?\nEnabled\s*=\s*)true\b",
                    r"\1false",
                    patched,
                    count=1,
                    flags=re.IGNORECASE,
                )
                if runtime_type == "mono" and not preexisting_loader:
                    if re.search(r"(?im)^HideManagerGameObject\s*=", patched):
                        patched = re.sub(
                            r"(?im)^(HideManagerGameObject\s*=\s*)false\b",
                            r"\1true",
                            patched,
                            count=1,
                        )
                    elif "[Chainloader]" in patched:
                        patched = patched.replace("[Chainloader]\n", "[Chainloader]\nHideManagerGameObject = true\n", 1)
                    else:
                        patched = "[Chainloader]\nHideManagerGameObject = true\n\n" + patched
                if patched != raw_bep:
                    bep_cfg.write_text(patched, encoding="utf-8", newline="\n")
            except OSError:
                pass
        else:
            created.append(bep_cfg.relative_to(game_dir).as_posix())
            bep_cfg.write_text(_safe_bepinex_cfg_text(is_il2cpp=(runtime_type == "il2cpp")), encoding="utf-8", newline="\n")

    has_fast_ep, _w_ep, _c_ep = _sync_fast_endpoint_dll(game_dir, app_root, chosen_loader)
    endpoint_url = f"http://127.0.0.1:{int(server_port)}/xuat/translate/{project_id}"
    cfg_text = _build_xuat_config(
        endpoint_url=endpoint_url,
        fallback_tmp_font_rel=fallback_tmp_rel,
        override_font_name=override_ugui_font,
        target_lang=target_lang,
        source_lang=source_lang,
        is_il2cpp=(runtime_type == "il2cpp"),
        enable_ui_elements=font_profile.has_ui_elements,
        enable_ngui=font_profile.has_ngui,
        enable_fairygui=font_profile.has_fairygui,
        enable_textmesh=font_profile.has_textmesh_primary,
        enable_imgui=font_profile.has_imgui_primary,
        live_concurrency=live_concurrency,
        use_fast_endpoint=has_fast_ep,
    )
    paths["config"].write_text(cfg_text, encoding="utf-8", newline="\n")
    if manifest is None:
        manifest = getattr(game_info, "_deployment", None)
    if manifest and manifest.get("loader") == chosen_loader:
        owned = manifest.get("created_files") or []
        manifest["created_files"] = list(dict.fromkeys([*owned, *created, *_c_f, *_c_ep]))


def _prune_empty_parents(start: Path, stop_root: Path) -> None:
    """Remove empty directories upward until `stop_root`, never touching non-empty user mod dirs."""
    cur = start.resolve()
    stop = stop_root.resolve()
    while cur != stop and cur.is_relative_to(stop):
        if cur.is_dir():
            try:
                if any(cur.iterdir()):
                    break
                cur.rmdir()
            except OSError:
                break
        cur = cur.parent


def uninstall_hook(game_dir: str | Path, manifest: dict[str, Any] | None) -> int:
    """Safely remove ONLY files installed by UL10nForge and prune empty dirs (preserves other mods)."""
    root = Path(game_dir).resolve()
    removed = 0
    touched_dirs: set[Path] = set()

    if not manifest or manifest.get("root") not in (None, str(root)):
        return 0
    owned = manifest.get("created_files")
    if not isinstance(owned, list):
        return 0
    failures = []
    for rel in dict.fromkeys(name for name in owned if isinstance(name, str)):
        path = Path(rel)
        if path.anchor or ".." in path.parts or ":" in rel:
            continue
        target = root / path
        try:
            # Never traverse a link or junction, even if it leads back inside the game.
            if target.resolve() != target or not target.is_file():
                continue
            target.unlink()
            removed += 1
            touched_dirs.add(target.parent)
        except (OSError, RuntimeError):
            failures.append(rel)
    for directory in sorted(touched_dirs, key=lambda p: len(p.parts), reverse=True):
        _prune_empty_parents(directory, root)
    if failures:
        raise OSError(f"有 {len(failures)} 个文件无法移除，请关闭游戏后重试：{failures[0]}")
    return removed


def build_standalone_patch_zip(
    game_info: GameInfo,
    *,
    app_root: Path,
    curated_dict_text: str,
    loader: str | None = None,
    target_lang: str = "zh-CN",
    source_lang: str = "auto",
    font_id: str = DEFAULT_FONT_ID,
) -> bytes:
    """Build a standalone, zero-dependency offline Chinese patch `.zip` ready to share."""
    import io

    chosen_loader = (loader or game_info.recommended_loader or "bepinex").lower()
    runtime_type = game_info.runtime_type if game_info.runtime_type in ("mono", "il2cpp") else "mono"
    arch = game_info.arch if game_info.arch in ("x64", "x86") else "x64"

    kits_dir = app_root / "resources" / "hook_kits"
    loader_zip, xuat_zip = _select_kit_zips(kits_dir, runtime_type, arch, chosen_loader)
    profile = inspect_game_font_profile(game_info.game_dir, runtime_type, game_info.unity_version)
    bundle_src, font_opt = resolve_bundle_file(app_root, game_info.unity_version, font_id)
    # Distributable standalone patches must use a universal Windows CJK font instead of the builder's local registry font
    override_ugui_font = font_opt.ugui_font if font_opt.ugui_font in ("Microsoft YaHei", "SimHei", "SimSun", "KaiTi") else "Microsoft YaHei"
    bundle_name = bundle_src.name if bundle_src is not None else ""
    ttf_src = font_opt.preview_ttf_path

    base_prefix = "AutoTranslator" if chosen_loader == "melonloader" else "BepInEx"
    cfg_rel = "AutoTranslator/Config.ini" if chosen_loader == "melonloader" else "BepInEx/config/AutoTranslatorConfig.ini"
    tr_prefix = f"{base_prefix}/Translation/zh/Text"
    font_prefix = f"{base_prefix}/Translation/zh/Fonts"

    import tempfile

    buf = io.BytesIO()
    added: set[str] = set()
    with tempfile.TemporaryDirectory(prefix="ul10n_patch_") as stage_dir, zipfile.ZipFile(
        buf, "w", compression=zipfile.ZIP_DEFLATED
    ) as out_zf:
        stage = Path(stage_dir)
        for src_zip in (loader_zip, xuat_zip):
            with zipfile.ZipFile(src_zip, "r") as in_zf:
                for info in in_zf.infolist():
                    if info.is_dir():
                        continue
                    rel = info.filename.replace("\\", "/").lstrip("/")
                    if not rel or ".." in Path(rel).parts or rel in added:
                        continue
                    out_zf.writestr(rel, in_zf.read(info.filename))
                    added.add(rel)

        fallback_tmp_rel = ""
        fallback_bundle_rel = ""
        use_u6_os = _should_prefer_unity6_os_fallback(profile)
        if bundle_name and bundle_src is not None and bundle_src.is_file():
            staged_bundle = stage / bundle_name
            ensure_dual_schema_bundle(
                bundle_src,
                staged_bundle,
                target_assembly=profile.tmp_assembly,
                require_legacy_schema=_needs_legacy_bundle(profile),
            )
            rel = f"{font_prefix}/{bundle_name}"
            out_zf.write(staged_bundle, arcname=rel)
            added.add(rel)
            fallback_bundle_rel = rel.replace("/", "\\")

        fallback_tmp_rel = override_ugui_font if use_u6_os else fallback_bundle_rel

        ttf_rel = ""
        if ttf_src is not None and ttf_src.is_file():
            rel = f"{font_prefix}/{ttf_src.name}"
            out_zf.write(ttf_src, arcname=rel)
            added.add(rel)
            ttf_rel = rel.replace("/", "\\")

        legacy_sdf_rel = ""
        sdf_src, _ = resolve_sdf_source_bundle(app_root, font_opt.id)
        if sdf_src is not None and sdf_src.is_file():
            staged_sdf = stage / "ul10n_legacy_sdf.dat"
            if export_legacy_sdf_pack(sdf_src, staged_sdf):
                rel_sdf = f"{font_prefix}/ul10n_legacy_sdf.dat"
                out_zf.write(staged_sdf, arcname=rel_sdf)
                added.add(rel_sdf)
                legacy_sdf_rel = rel_sdf.replace("/", "\\")

        fg_src, fg_rel = _resolve_fontguard_dll(app_root, chosen_loader, runtime_type)
        if fg_src is not None and fg_src.is_file():
            out_zf.write(fg_src, arcname=fg_rel)
            added.add(fg_rel)
            fg_ini_rel = _fontguard_ini_rel(chosen_loader)
            out_zf.writestr(
                fg_ini_rel,
                _build_fontguard_ini(
                    font_ttf_rel=ttf_rel,
                    os_font_name=override_ugui_font,
                    legacy_sdf_rel=legacy_sdf_rel,
                    fallback_bundle_rel=fallback_bundle_rel,
                    is_il2cpp=(runtime_type == "il2cpp"),
                ).encode("utf-8"),
            )
            added.add(fg_ini_rel)

        if chosen_loader == "bepinex":
            out_zf.writestr("BepInEx/config/BepInEx.cfg", _safe_bepinex_cfg_text(is_il2cpp=(runtime_type == "il2cpp")).encode("utf-8"))
        elif chosen_loader == "melonloader":
            cpp2il_cands = sorted(kits_dir.glob("Cpp2IL*.exe")) if kits_dir.is_dir() else []
            if cpp2il_cands:
                cpp_rel = "MelonLoader/Dependencies/Il2CppAssemblyGenerator/Cpp2IL/Cpp2IL.exe"
                if cpp_rel not in added:
                    out_zf.write(cpp2il_cands[0], arcname=cpp_rel)
                    added.add(cpp_rel)

        cfg_text = _build_xuat_config(
            endpoint_url="",
            fallback_tmp_font_rel=fallback_tmp_rel,
            override_font_name=override_ugui_font,
            target_lang=target_lang,
            source_lang=source_lang,
            offline_only=True,
            is_il2cpp=(runtime_type == "il2cpp"),
            enable_ui_elements=profile.has_ui_elements,
            enable_ngui=profile.has_ngui,
            enable_fairygui=profile.has_fairygui,
            enable_textmesh=profile.has_textmesh_primary,
            enable_imgui=profile.has_imgui_primary,
        )
        out_zf.writestr(cfg_rel, cfg_text.encode("utf-8"))
        out_zf.writestr(f"{tr_prefix}/00_UL10nForge.txt", curated_dict_text.encode("utf-8"))
        out_zf.writestr(f"{tr_prefix}/_AutoGeneratedTranslations.txt", b"")

        readme = (
            f"《{game_info.name}》中文离线汉化补丁\n"
            f"由 UL10nForge 自动生成（无损插件模式，不修改游戏原文件）\n\n"
            "【安装方法】\n"
            "1. 将压缩包内所有文件解压到游戏根目录（与游戏主程序 .exe 同级）。\n"
            "2. 请确保游戏所在文件夹路径为纯英文（不含日文假名/特殊字符，避免 Unity Mono 钩子异常）。\n"
            "3. 直接启动游戏即可体验中文，无需联网，无需安装其他软件。\n\n"
            "【卸载方法】\n"
            f"删除 {base_prefix} 文件夹及 winhttp.dll / doorstop_config.ini（或 version.dll / dobby.dll）即可完全还原。\n"
        )
        out_zf.writestr("安装说明.txt", readme.encode("utf-8"))

    return buf.getvalue()


# ── Pure-ASCII Launch Bridge (Fixes Unity Mono HarmonyX Non-ASCII Crash) & Health Diagnostics ──


def has_non_ascii_path(path: str | Path) -> bool:
    """Return True if the path string contains any non-ASCII character (e.g. Japanese kana or CJK)."""
    return not str(path).isascii()


def _try_windows_short_path(path: Path) -> Path | None:
    """Fallback to Windows 8.3 short path when NTFS 8.3 naming is enabled and yields pure ASCII."""
    if sys.platform != "win32":
        return None
    try:
        buf = ctypes.create_unicode_buffer(1024)
        n = ctypes.windll.kernel32.GetShortPathNameW(str(path), buf, len(buf))
        if 0 < n < len(buf):
            cand = Path(buf.value)
            if cand.is_dir() and str(cand).isascii():
                return cand
    except Exception:
        pass
    return None


def ensure_ascii_launch_dir(
    game_dir: str | Path,
    project_id: str,
    *,
    junction_roots: tuple[Path, ...] | None = None,
) -> tuple[Path, bool, str]:
    """Guarantee a pure-ASCII launch directory for Unity games stored under non-ASCII paths.

    Unity Mono (`MonoBleedingEdge`, especially Unity 6000.x on GBK/CP936 Windows) throws
    `ExecutionEngineException: Illegal byte sequence` inside `RuntimeAssembly.get_code_base()`
    when the game directory contains Japanese kana or non-ANSI characters, breaking ALL HarmonyX
    hooks silently. Creating a zero-copy, zero-admin NTFS Directory Junction at a pure-ASCII
    path fixes `Assembly.CodeBase` at the OS level with zero file duplication.

    Returns `(launch_dir, used_ascii_bridge, note)`.
    """
    real_dir = Path(game_dir).resolve()
    if not has_non_ascii_path(real_dir) or sys.platform != "win32":
        return real_dir, False, ""

    safe_id = re.sub(r"[^A-Za-z0-9_-]", "", project_id or "")[:24] or "game"
    if junction_roots is None:
        roots: list[Path] = []
        prog_data = os.environ.get("ProgramData") or r"C:\ProgramData"
        if prog_data.isascii():
            roots.append(Path(prog_data) / "UL10nForge" / "run")
        drive = real_dir.drive
        if drive and drive.isascii():
            roots.append(Path(f"{drive}\\") / "UL10nForge_Run")
        public_dir = os.environ.get("PUBLIC") or r"C:\Users\Public"
        if public_dir.isascii():
            roots.append(Path(public_dir) / "UL10nForge_Run")
    else:
        roots = [Path(r) for r in junction_roots]

    try:
        import _winapi  # type: ignore[import-not-found]
        create_junction = getattr(_winapi, "CreateJunction", None)
    except Exception:
        create_junction = None

    if create_junction is not None:
        for base in roots:
            if not str(base).isascii():
                continue
            junc = base / safe_id
            try:
                base.mkdir(parents=True, exist_ok=True)
                if os.path.lexists(junc):
                    try:
                        if junc.resolve() == real_dir and junc.is_dir():
                            return junc, True, f"已通过纯英文通道启动（{junc}）"
                    except OSError:
                        pass
                    # os.rmdir on Windows calls RemoveDirectoryW — safely removes junction reparse point ONLY
                    try:
                        os.rmdir(junc)
                    except OSError:
                        continue
                create_junction(str(real_dir), str(junc))
                if junc.is_dir() and str(junc).isascii():
                    return junc, True, f"已自动创建纯英文启动通道（{junc}）以规避 Mono 路径钩子崩溃"
            except Exception:
                continue

    short_dir = _try_windows_short_path(real_dir)
    if short_dir is not None:
        return short_dir, True, f"已使用系统短路径启动（{short_dir}）"

    return real_dir, False, "未能创建纯英文启动通道，建议将游戏目录重命名为纯英文"


def inspect_hook_diagnostics(
    game_dir: str | Path,
    *,
    loader: str = "bepinex",
    is_unity: bool = True,
    engine_hint: str = "",
    runtime_type: str = "mono",
    executable: str = "",
    arch: str = "x64",
    expected_server_port: int | None = None,
    hook_deployed: bool = False,
) -> dict[str, Any]:
    """Read-only runtime & environment health diagnostics for a game project."""
    root = Path(game_dir)
    issues: list[dict[str, str]] = []

    if not root.is_dir():
        issues.append({
            "code": "dir_missing",
            "severity": "error",
            "title": "游戏目录不存在",
            "detail": f"找不到目录：{root}",
        })
        return {"healthy": False, "issues": issues, "non_ascii_path": has_non_ascii_path(root), "log_checked": False}

    if not is_unity:
        hint = engine_hint or "非 Unity 引擎"
        issues.append({
            "code": "not_unity",
            "severity": "error",
            "title": f"不支持的游戏引擎（{hint}）",
            "detail": "未检测到 UnityPlayer.dll 或 *_Data 目录。UL10nForge 仅支持 Unity 引擎游戏，静态提取与实时翻译插件无法在该引擎生效。",
        })
        return {"healthy": False, "issues": issues, "non_ascii_path": has_non_ascii_path(root), "log_checked": False}

    if (arch or "").lower() == "arm64":
        issues.append({
            "code": "arm64_unsupported",
            "severity": "error",
            "title": "检测到 ARM64 架构游戏（当前暂不支持注入）",
            "detail": "当前内置的 BepInEx / MelonLoader 套件仅支持 Windows x64 / x86 Unity 游戏，ARM64 原生程序无法加载。",
        })

    # Pre-flight IL2CPP metadata version & IMGUI-only framework checks (strictly read-only)
    il2cpp_meta_unsupported = False
    if (runtime_type or "").lower() == "il2cpp":
        meta_ver = read_il2cpp_metadata_version(root)
        if meta_ver is not None and meta_ver > MAX_SUPPORTED_IL2CPP_METADATA_VERSION:
            il2cpp_meta_unsupported = True
            issues.append({
                "code": "il2cpp_metadata_unsupported",
                "severity": "error",
                "title": f"暂不支持新版 Unity IL2CPP 元数据格式（v{meta_ver}，当前加载器上限 v{MAX_SUPPORTED_IL2CPP_METADATA_VERSION}）",
                "detail": (
                    f"该游戏使用较新的 Unity 6（如 6000.6+，global-metadata.dat v{meta_ver}），"
                    f"当前内置的 BepInEx 6 / Cpp2IL 最高仅支持至 v{MAX_SUPPORTED_IL2CPP_METADATA_VERSION}，"
                    "会导致实时翻译插件全部无法加载（并非贴图文字）。需等待上游 BepInEx / Cpp2IL 正式发布支持版本后升级套件。"
                ),
            })
        prof = inspect_game_font_profile(root, "il2cpp")
        if prof.has_imgui_primary:
            issues.append({
                "code": "il2cpp_imgui_unsupported",
                "severity": "warn",
                "title": "检测到该 IL2CPP 游戏主要使用 IMGUI（OnGUI）绘制界面",
                "detail": (
                    "XUnity.AutoTranslator 的 IL2CPP 版本原生未实现 IMGUI 钩子（仅 Mono 版支持），"
                    "因此由 OnGUI 绘制的英文界面与对话可能无法被实时捕获。"
                ),
            })

    chosen_loader = (loader or "bepinex").lower()
    if not hook_deployed:
        if chosen_loader == "bepinex" and (root / "winhttp.dll").is_file() and not (root / "BepInEx" / "core").is_dir():
            issues.append({
                "code": "foreign_proxy_dll",
                "severity": "warn",
                "title": "游戏目录已存在第三方 winhttp.dll",
                "detail": "目录中已有非 BepInEx 的 winhttp.dll，直接覆盖可能导致游戏报错；请先确认该文件用途，或对 64 位 IL2CPP 游戏改用 MelonLoader。",
            })
        elif chosen_loader == "melonloader" and (root / "version.dll").is_file() and not (root / "MelonLoader").is_dir():
            issues.append({
                "code": "foreign_proxy_dll",
                "severity": "warn",
                "title": "游戏目录已存在第三方 version.dll",
                "detail": "目录中已有非 MelonLoader 的 version.dll，建议改用 BepInEx 接入以避免冲突。",
            })
    else:
        # Check for missing core loader/XUnity files (e.g. Steam verify or antivirus quarantine)
        if chosen_loader == "melonloader":
            required_files = [
                root / "version.dll",
                root / "MelonLoader",
                root / "UserLibs" / "XUnity.AutoTranslator.Plugin.Core.dll",
            ]
        else:
            required_files = [
                root / "winhttp.dll",
                root / "BepInEx" / "core",
                root / "BepInEx" / "plugins" / "XUnity.AutoTranslator" / "XUnity.AutoTranslator.Plugin.Core.dll",
            ]
        if any(not p.exists() for p in required_files):
            issues.append({
                "code": "missing_loader_files",
                "severity": "error",
                "title": "部分汉化插件核心文件缺失（可能被安全软件隔离或 Steam 校验还原）",
                "detail": "请点击「一键修复」自动补全缺失的加载器与翻译插件文件，并将游戏目录加入安全软件白名单。",
            })

    non_ascii_dir = has_non_ascii_path(root)
    exe_name = Path(executable).name if executable else ""
    non_ascii_exe = bool(exe_name and not exe_name.isascii())

    if non_ascii_exe:
        issues.append({
            "code": "non_ascii_exe",
            "severity": "warn",
            "title": "游戏主程序文件名含非英文字符",
            "detail": f"主程序 {exe_name} 包含非英文字符，部分 Unity Mono 版本会导致实时翻译钩子失效；建议优先点击本工具「启动游戏」测试。",
        })
    elif non_ascii_dir:
        issues.append({
            "code": "non_ascii_path",
            "severity": "info",
            "title": "游戏目录含非英文/日文字符（启动时已自动兼容）",
            "detail": "请务必点击 UL10nForge 的「启动游戏」按钮（将自动通过纯英文通道启动，彻底避免 Mono/HarmonyX 钩子崩溃）；切勿直接双击目录内 exe。",
        })

    # Inspect loader log (read-only tail) for real runtime failures
    log_path = (
        root / "MelonLoader" / "Latest.log"
        if chosen_loader == "melonloader"
        else root / "BepInEx" / "LogOutput.log"
    )
    log_checked = False
    if log_path.is_file():
        log_checked = True
        try:
            raw = log_path.read_bytes()
            if len(raw) > 256 * 1024:
                raw = raw[-256 * 1024 :]
            log_text = raw.decode("utf-8", errors="ignore")
        except OSError:
            log_text = ""

        if "BadImageFormatException" in log_text:
            issues.append({
                "code": "arch_mismatch",
                "severity": "error",
                "title": "上次运行时检测到 32/64 位架构不匹配（BadImageFormatException）",
                "detail": "加载器或插件位数与游戏主程序不匹配。请点击「一键修复」重新按当前游戏架构部署插件。",
            })

        m_meta = re.search(
            r"Unsupported metadata version found!\s*We support\s*([0-9\-]+),\s*got\s*(\d+)",
            log_text,
            re.IGNORECASE,
        )
        if m_meta:
            if not il2cpp_meta_unsupported:
                il2cpp_meta_unsupported = True
                issues.append({
                    "code": "il2cpp_metadata_unsupported",
                    "severity": "error",
                    "title": f"暂不支持新版 Unity IL2CPP 元数据格式（v{m_meta.group(2)}，当前加载器支持 {m_meta.group(1)}）",
                    "detail": (
                        "BepInEx / Cpp2IL 日志报告元数据版本超出当前加载器上限，导致插件链全部未加载（并非贴图文字，点击一键修复无法绕过）。"
                        "需等待上游 BepInEx / Cpp2IL 发布新版后升级插件套件。"
                    ),
                })
        elif (
            ("Il2CppInterop" in log_text or "Cpp2IL" in log_text or "Il2CppAssemblyGenerator" in log_text)
            and any(
                k in log_text
                for k in ("MissingMethodException", "TypeLoadException", "EntryPointNotFoundException", "Failed to generate")
            )
        ):
            issues.append({
                "code": "il2cpp_interop_corrupt",
                "severity": "error",
                "title": "IL2CPP 互操作缓存异常或游戏已更新导致启动报错",
                "detail": "日志检测到 Il2CppInterop/Cpp2IL 报错。点击「一键修复」将自动清理损坏的 interop/cache 缓存，下次启动将重新生成。",
            })
        elif "Unable to execute IL2CPP chainloader, no plugins will be loaded" in log_text and not il2cpp_meta_unsupported:
            issues.append({
                "code": "il2cpp_chainloader_failed",
                "severity": "error",
                "title": "IL2CPP 插件链加载失败（实时翻译插件未运行）",
                "detail": "BepInEx 日志显示 IL2CPP Chainloader 未能执行、所有插件未加载。请先尝试「一键修复」，或检查游戏目录中的 BepInEx/LogOutput.log。",
            })

        if "TextGetterCompatModeHelper" in log_text and "NullReferenceException" in log_text:
            issues.append({
                "code": "textgetter_softlock",
                "severity": "error",
                "title": "检测到对话/交互文本读取异常（可能导致点不动或卡死）",
                "detail": "日志记录了 XUnity TextGetterCompatModeHelper 空引用异常。请点击「一键修复」更新最新版 FontGuard 守护插件。",
            })

        if "graphic rebuild while we are already inside a graphic rebuild loop" in log_text:
            issues.append({
                "code": "canvas_rebuild_loop",
                "severity": "error",
                "title": "检测到 Canvas UI 重绘冲突（可能导致按钮无响应或界面冻结）",
                "detail": "请点击「一键修复」升级最新版无重绘冲突的 FontGuard 守护插件。",
            })

        if "Illegal byte sequence" in log_text or "RuntimeAssembly.get_code_base" in log_text:
            issues.append({
                "code": "harmony_non_ascii_crash",
                "severity": "error",
                "title": "上次运行时 HarmonyX 实时钩子因路径编码全部失效",
                "detail": "BepInEx 日志记录了 Illegal byte sequence (get_code_base) 异常，导致所有实时翻译钩子挂载失败。请通过 UL10nForge 点击「启动游戏」（自动启用纯英文通道），或将游戏目录移至纯英文路径。",
            })
        else:
            patch_fails = len(re.findall(r"(?:Failed to patch|An error occurred while patching)", log_text))
            if patch_fails >= 3:
                issues.append({
                    "code": "harmony_patch_failures",
                    "severity": "error",
                    "title": f"检测到 {patch_fails} 处实时翻译钩子挂载失败",
                    "detail": f"请检查 {log_path.name} 中的 HarmonyX 报错；若为 IL2CPP 游戏可尝试切换 MelonLoader，若目录含非英文字符请通过本工具「启动游戏」。",
                })

        if "SPAM DETECTED" in log_text or "Shutting down plugin" in log_text:
            issues.append({
                "code": "xuat_spam_shutdown",
                "severity": "error",
                "title": "XUnity 自动翻译上次因高频刷新被安全熔断",
                "detail": "日志检测到 SPAM DETECTED，游戏内逐字动画或高频 UI 触发了熔断保护。重新点击「启动游戏」将应用最新的抗熔断与高性能缓存配置。",
            })

        if "Error occurred during the initialization of the selected translate endpoint" in log_text:
            issues.append({
                "code": "endpoint_init_failed",
                "severity": "error",
                "title": "实时翻译端点初始化失败",
                "detail": "XUnity 日志记录翻译端点初始化报错（导致实时翻译未生效）。请重新点击「启动游戏」自动更新 UL10nForgeTranslate 插件与配置文件。",
            })

        if "Shutting down translator endpoint" in log_text or "HasFailedDueToConsecutiveErrors" in log_text:
            issues.append({
                "code": "endpoint_errors",
                "severity": "warn",
                "title": "实时翻译接口曾连续报错",
                "detail": "请检查翻译引擎是否已就绪，若使用云端 API 请在设置页点击「测试连通」确认 Key 与网络正常。",
            })

        if "Could not load asset bundle while loading font" in log_text or "Could not load fallback font for TextMesh Pro" in log_text:
            issues.append({
                "code": "font_bundle_load_failed",
                "severity": "error",
                "title": "上次运行时中文字体包加载失败（可能导致方块缺字）",
                "detail": "日志记录 TextMesh Pro 字体包加载失败。请点击「启动游戏」自动刷新最新版原厂字体包与 FontGuard 守护插件。",
            })

        if "CreateDynamicFontFromOSFont" in log_text and "Method unstripping failed" in log_text:
            issues.append({
                "code": "ugui_font_unstrip_failed",
                "severity": "error",
                "title": "上次运行时 UGUI 系统字体接口被 IL2CPP 裁剪导致报错/缺字",
                "detail": "日志记录 UnityEngine.Font.CreateDynamicFontFromOSFont 被裁剪。请点击「启动游戏」自动部署最新版 FontGuard 热修补插件以彻底修复。",
            })

    # Also check deployed AutoTranslatorConfig.ini for stale FromLanguage=en or server port mismatch
    cfg_path = get_xuat_paths(root, loader)["config"]
    if cfg_path.is_file():
        try:
            cfg_txt = cfg_path.read_text(encoding="utf-8", errors="ignore")
            has_jp_dir = bool(re.search(r"[\u3040-\u30ff]", str(root)))
            if has_jp_dir and re.search(r"(?m)^FromLanguage\s*=\s*en\s*$", cfg_txt):
                issues.append({
                    "code": "from_lang_mismatch",
                    "severity": "warn",
                    "title": "实时配置源语言被锁定为英文，可能忽略日文对白",
                    "detail": "重新点击「启动游戏」将自动刷新为 FromLanguage=auto，确保界面与日文对白全部被捕获。",
                })
            if expected_server_port is not None:
                m_port = re.search(r"(?m)^Url\s*=\s*https?://(?:127\.0\.0\.1|localhost):(\d+)/xuat/translate", cfg_txt)
                if m_port and int(m_port.group(1)) != int(expected_server_port):
                    issues.append({
                        "code": "port_mismatch",
                        "severity": "warn",
                        "title": f"游戏内翻译配置端口（{m_port.group(1)}）与当前工作台端口（{expected_server_port}）不一致",
                        "detail": "点击「一键修复」或通过工作台「启动游戏」将自动同步最新端口配置。",
                    })
        except OSError:
            pass

    has_error = any(i["severity"] == "error" for i in issues)
    return {
        "healthy": not has_error,
        "issues": issues,
        "non_ascii_path": non_ascii_dir or non_ascii_exe,
        "log_checked": log_checked,
        "runtime_type": runtime_type,
    }

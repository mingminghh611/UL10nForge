"""Pure-Python Unity game detector (zero UnityPy dependency).

Inspects a game directory read-only to identify:
- Main executable & *_Data folder
- Architecture (x64 vs x86) from PE COFF header
- Scripting runtime (IL2CPP vs Mono)
- Unity version (e.g. 2022.3.15f1, 6000.0.23f1) from globalgamemanagers / data.unity3d / UnityPlayer.dll
"""
from __future__ import annotations

import re
import struct
from pathlib import Path

from ul10n.core.models import GameInfo

_UNITY_VER_RE = re.compile(rb"(?:^|[^\d.])((?:20\d{2}|600\d|[45])\.\d+\.\d+[abfpct]\d+(?:[ct]\d+)?)(?![A-Za-z0-9])")
_UNITY_VER_UTF16_RE = re.compile(r"((?:20\d{2}|600\d|[45])\.\d+\.\d+[abfpct]\d+(?:[ct]\d+)?)")
_IGNORE_EXES = frozenset({
    "unitycrashhandler.exe",
    "unitycrashhandler64.exe",
    "unitycrashhandler32.exe",
    "unins000.exe",
    "uninstall.exe",
    "crashreport.exe",
    "crashreporter.exe",
    "crashreportclient.exe",
    "zfgamebrowser.exe",
    "bssndrpt.exe",
    "bssndrpt64.exe",
    "bugsplathd.exe",
    "bugsplathd64.exe",
    "vcredist_x64.exe",
    "vcredist_x86.exe",
    "vc_redist.x64.exe",
    "vc_redist.x86.exe",
    "dxsetup.exe",
})


def detect_pe_arch(exe_path: Path) -> str:
    """Read Windows PE COFF machine header to distinguish x64 from x86."""
    try:
        with exe_path.open("rb") as f:
            dos = f.read(64)
            if len(dos) < 64 or dos[:2] != b"MZ":
                return "x64"
            pe_offset = struct.unpack_from("<I", dos, 0x3C)[0]
            f.seek(pe_offset)
            sig_and_machine = f.read(6)
            if len(sig_and_machine) < 6 or sig_and_machine[:4] != b"PE\x00\x00":
                return "x64"
            machine = struct.unpack_from("<H", sig_and_machine, 4)[0]
            if machine == 0x014C:
                return "x86"
            if machine == 0x8664:
                return "x64"
            if machine == 0xAA64:
                return "arm64"
    except OSError:
        pass
    return "x64"


def _probe_tail_version(bin_path: Path) -> str:
    """Scan binary tail (.rsrc VS_VERSION_INFO) for ASCII or UTF-16LE Unity version string."""
    if not bin_path.is_file():
        return ""
    try:
        size = bin_path.stat().st_size
        with bin_path.open("rb") as f:
            tail_sz = min(size, 512 * 1024)
            seek_pos = max(0, (size - tail_sz) & ~1)
            f.seek(seek_pos)
            tail = f.read()
        m = _UNITY_VER_RE.search(tail)
        if m:
            return m.group(1).decode("ascii", errors="ignore")
        for aligned in (tail, tail[1:]):
            m16 = _UNITY_VER_UTF16_RE.search(aligned.decode("utf-16le", errors="ignore"))
            if m16:
                return m16.group(1)
    except OSError:
        pass
    return ""


def _probe_unity_version(game_dir: Path, data_dir: Path | None, exe: Path | None = None) -> str:
    candidates: list[Path] = []
    if data_dir:
        candidates.extend([
            data_dir / "globalgamemanagers",
            data_dir / "mainData",
            data_dir / "data.unity3d",
            data_dir / "level0",
        ])
    player_dll = game_dir / "UnityPlayer.dll"
    candidates.append(player_dll)

    for path in candidates:
        if not path.is_file():
            continue
        try:
            with path.open("rb") as f:
                chunk = f.read(256 * 1024)
            m = _UNITY_VER_RE.search(chunk)
            if m:
                return m.group(1).decode("ascii", errors="ignore")
        except OSError:
            continue

    # Fallback: UnityPlayer.dll (Unity 2018+) or monolithic game .exe (Unity 4.x/5.x/2017.x) tail VS_VERSION_INFO
    for tail_bin in (player_dll, exe):
        if tail_bin is not None:
            ver = _probe_tail_version(tail_bin)
            if ver:
                return ver
    return ""


def _is_valid_unity_data_dir(d: Path) -> bool:
    return any(
        (d / marker).exists()
        for marker in ("globalgamemanagers", "mainData", "data.unity3d", "Managed", "il2cpp_data", "level0")
    )


def _find_unity_layout(game_dir: Path) -> tuple[Path | None, Path | None]:
    """Locate (executable, *_Data) inside game_dir, preferring verified Unity data folders with matching exe."""
    data_dirs = sorted(
        (p for p in game_dir.iterdir() if p.is_dir() and p.name.endswith("_Data")),
        key=lambda p: (
            0 if _is_valid_unity_data_dir(p) else 1,
            0 if (game_dir / f"{p.name[:-5]}.exe").is_file() else 1,
            p.name.casefold(),
        ),
    )
    if data_dirs:
        data_dir = data_dirs[0]
        stem = data_dir.name[:-5]
        exe = game_dir / f"{stem}.exe"
        if exe.is_file():
            return exe, data_dir
        # Fallback: pick any non-crash-handler .exe in game_dir
        for cand in sorted(game_dir.glob("*.exe")):
            if cand.name.casefold() not in _IGNORE_EXES:
                return cand, data_dir
        return None, data_dir

    # Not a standard Unity layout — still locate main exe if present
    for cand in sorted(game_dir.glob("*.exe")):
        if cand.name.casefold() not in _IGNORE_EXES:
            return cand, None
    return None, None


_SKIP_SEARCH_DIRS = frozenset({
    "bepinex", "melonloader", "dotnet", "mods", "userlibs",
    "monobleedingedge", "mono", "__macosx", ".git",
})


def _has_unity_markers(folder: Path) -> bool:
    if (folder / "UnityPlayer.dll").is_file():
        return True
    try:
        return any(p.is_dir() and p.name.endswith("_Data") for p in folder.iterdir())
    except OSError:
        return False


def _resolve_player_root(root: Path, max_depth: int = 3) -> Path:
    """Resolve nested wrapper directories (e.g. `Flabby Pizza/Flabby Pizza/Flabby Pizza.exe`)."""
    if _has_unity_markers(root):
        return root
    queue: list[tuple[Path, int]] = [(root, 0)]
    while queue:
        cur, depth = queue.pop(0)
        if depth >= max_depth:
            continue
        try:
            children = sorted(
                (p for p in cur.iterdir() if p.is_dir() and p.name.casefold() not in _SKIP_SEARCH_DIRS and not p.name.endswith("_Data")),
                key=lambda p: p.name.casefold(),
            )
        except OSError:
            continue
        for child in children:
            if _has_unity_markers(child):
                return child
            queue.append((child, depth + 1))
    return root


_PROTECTION_PATTERNS = (
    ("easyanticheat", "EasyAntiCheat"),
    ("battleye", "BattlEye"),
    ("beclient", "BattlEye"),
    ("gameguard", "nProtect GameGuard"),
    ("nprotect", "nProtect"),
    ("xigncode", "XIGNCODE3"),
    ("wellbia", "XIGNCODE3"),
    ("ace-base", "ACE 反作弊"),
    ("mhyprot", "反作弊保护"),
    ("hoyokprotect", "反作弊保护"),
    ("neacsafe", "NEAC 反作弊"),
    ("vgk", "Vanguard"),
    ("denuvo", "Denuvo"),
    ("anticheat", "反作弊模块"),
)


def detect_protection_markers(root: Path) -> str:
    """Detect known anti-cheat or anti-tamper modules in a game folder (pure read-only warning)."""
    try:
        entries = list(root.iterdir())
    except OSError:
        return ""
    candidates: list[Path] = list(entries)
    for p in entries:
        if not p.is_dir() or p.is_symlink():
            continue
        low_dir = p.name.casefold()
        if low_dir in _SKIP_SEARCH_DIRS:
            continue
        try:
            if p.name.endswith("_Data"):
                plug_dir = p / "Plugins"
                if plug_dir.is_dir() and not plug_dir.is_symlink():
                    candidates.extend(plug_dir.iterdir())
                    for sub in plug_dir.iterdir():
                        if sub.is_dir() and not sub.is_symlink():
                            candidates.extend(sub.iterdir())
            else:
                candidates.extend(p.iterdir())
        except OSError:
            continue
    for p in candidates:
        low = p.name.casefold()
        for pat, label in _PROTECTION_PATTERNS:
            if pat in low:
                return f"检测到保护/反作弊模块 {p.name}（{label}），游戏可能禁止加载第三方汉化插件"
        if p.is_file() and low.endswith("protect.dll"):
            return f"检测到保护模块 {p.name}，游戏可能禁止加载第三方汉化插件"
    return ""


def detect_non_unity_engine(root: Path, exe: Path | None = None) -> str:
    """Identify common non-Unity engines (read-only, <5ms) so users get an exact, honest diagnosis."""
    try:
        names = {p.name.casefold() for p in root.iterdir()}
    except OSError:
        names = set()

    # Folder-level markers first (zero binary I/O)
    if (root / "Engine" / "Binaries").is_dir() or any(n.endswith(".pak") for n in names):
        return "Unreal Engine"
    if (root / "renpy").is_dir() or any(n.endswith(".rpa") for n in names):
        return "Ren'Py"
    if (root / "data.win").is_file() or "audiogroup1.dat" in names:
        return "GameMaker"
    if (root / "www" / "data").is_dir() or (root / "data" / "System.json").is_file() or any(
        n.startswith("game.rgss") for n in names
    ):
        return "RPG Maker"
    if (root / "resources" / "app.asar").is_file() or "nw.dll" in names or "nw.exe" in names:
        return "Electron / NW.js"
    if any(n.endswith(".pck") for n in names):
        return "Godot Engine"
    if any(n.endswith(".xp3") for n in names):
        return "KiriKiri (吉里吉里)"

    # Lightweight PE / overlay inspection on the main executable
    if exe and exe.is_file():
        try:
            size = exe.stat().st_size
            with exe.open("rb") as f:
                head = f.read(min(size, 4 * 1024 * 1024))
                tail = b""
                if size > 4 * 1024 * 1024:
                    f.seek(max(0, size - 64 * 1024))
                    tail = f.read(64 * 1024)
            # CopperCube embeds `flce` packed world overlay & AttacksActorsWithTags / irrlicht-style strings
            if b"AttacksActorsWithTags" in head or b"CopperCube" in head or b"flce06" in head or b"flce06" in tail:
                return "CopperCube 引擎"
            if b"GDPC" in tail or b"Godot Engine" in head:
                return "Godot Engine"
            if b"UnrealEngine" in head or b"UE4Game" in head or b"UE5Game" in head:
                return "Unreal Engine"
            if b"GameMaker" in head or b"YoYo Games" in head:
                return "GameMaker"
            if b"electron.asar" in head or b"Chrome/Electron" in head:
                return "Electron / Chromium"
            if b"pyi-runtime-tmpdir" in head or b"MEI\x0c\x0b\x0a" in tail:
                return "PyInstaller 打包程序"
            # Check PE overlay magic (e.g. CopperCube `flce` right after last PE section)
            if len(head) >= 64 and head[:2] == b"MZ":
                pe_off = struct.unpack_from("<I", head, 0x3C)[0]
                if pe_off + 24 < len(head) and head[pe_off : pe_off + 4] == b"PE\x00\x00":
                    num_sec = struct.unpack_from("<H", head, pe_off + 6)[0]
                    opt_sz = struct.unpack_from("<H", head, pe_off + 20)[0]
                    sec_off = pe_off + 24 + opt_sz
                    max_end = 0
                    for i in range(min(num_sec, 32)):
                        off = sec_off + i * 40
                        if off + 24 > len(head):
                            break
                        raw_sz, raw_ptr = struct.unpack_from("<II", head, off + 16)
                        if raw_ptr + raw_sz > max_end:
                            max_end = raw_ptr + raw_sz
                    if 0 < max_end < size - 8:
                        with exe.open("rb") as f2:
                            f2.seek(max_end)
                            ov = f2.read(16)
                        if ov.startswith(b"flce"):
                            return "CopperCube 引擎"
                        if ov.startswith(b"GDPC"):
                            return "Godot Engine"
        except OSError:
            pass
        return "非 Unity 单文件/其他引擎"
    return "非 Unity 目录"


def detect_game(game_dir: str | Path) -> GameInfo:
    """Inspect a game folder (auto-descending nested wrappers) and return Unity metadata."""
    selected = Path(game_dir).resolve()
    if not selected.is_dir():
        return GameInfo(game_dir=str(selected), name=selected.name, is_unity=False)

    root = _resolve_player_root(selected)
    exe, data_dir = _find_unity_layout(root)
    is_unity = data_dir is not None or (root / "UnityPlayer.dll").is_file()

    # Determine runtime (IL2CPP vs Mono)
    runtime_type = "unknown"
    if (root / "GameAssembly.dll").is_file() or (
        data_dir is not None and (data_dir / "il2cpp_data").is_dir()
    ):
        runtime_type = "il2cpp"
    elif (
        (root / "MonoBleedingEdge").is_dir()
        or (root / "Mono").is_dir()
        or (data_dir is not None and (data_dir / "Managed").is_dir())
    ):
        runtime_type = "mono"

    player_dll = root / "UnityPlayer.dll"
    arch_target = player_dll if player_dll.is_file() else exe
    arch = detect_pe_arch(arch_target) if arch_target and arch_target.is_file() else "x64"
    unity_version = _probe_unity_version(root, data_dir, exe) if is_unity else ""
    name = exe.stem if exe else root.name
    protection_warning = detect_protection_markers(root) if is_unity else ""
    engine_hint = "" if is_unity else detect_non_unity_engine(root, exe)

    return GameInfo(
        game_dir=str(root),
        name=name,
        executable=str(exe) if exe else "",
        data_dir=str(data_dir) if data_dir else "",
        runtime_type=runtime_type,
        arch=arch,
        unity_version=unity_version,
        is_unity=is_unity,
        recommended_loader="bepinex",
        protection_warning=protection_warning,
        engine_hint=engine_hint,
    )


# Exact Unity build versions of the shipped TMP SDF AssetBundles (sorted newest -> oldest).
# Unity AssetBundles are forward-compatible (game_version >= bundle_version), never backward-compatible.
_TMP_BUNDLE_SUFFIXES_BY_MIN_VERSION: tuple[tuple[tuple[int, int, int], str], ...] = (
    ((6000, 3, 0), "u6000"),
    ((2022, 3, 61), "u2022"),
    ((2021, 3, 33), "u2021"),
    ((2019, 1, 0), "u2019"),
)


def _parse_unity_tuple(unity_version: str) -> tuple[int, int, int] | None:
    m = re.match(r"^(\d+)\.(\d+)\.(\d+)", (unity_version or "").strip())
    if not m:
        return None
    return int(m.group(1)), int(m.group(2)), int(m.group(3))


def select_tmp_bundle_name(unity_version: str, font_prefix: str = "notoserif_sdf") -> str:
    """Pick the newest pre-built TMP SDF AssetBundle whose build version <= game's Unity version.

    Returns empty string for Unity < 2019.1.0 (e.g. Unity 5.x/2017/2018) so we never feed
    an incompatible Unity 2019+ AssetBundle into an older engine.
    """
    prefix = (font_prefix or "notoserif_sdf").strip() or "notoserif_sdf"
    ver = _parse_unity_tuple(unity_version)
    if ver is None:
        return f"{prefix}_u2019"
    if ver < (2019, 1, 0):
        return ""
    for min_ver, suffix in _TMP_BUNDLE_SUFFIXES_BY_MIN_VERSION:
        if ver >= min_ver:
            return f"{prefix}_{suffix}"
    return ""

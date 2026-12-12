"""Rebuild the four bundled plugins from local SDK and hook kit references only."""
from pathlib import Path
import shutil
import subprocess
import tempfile
import zipfile

ROOT = Path(__file__).resolve().parents[1]
KITS = ROOT / "resources/hook_kits"
SRC = ROOT / "ul10n/plugins"
OUT = ROOT / "ul10n/resources"
CSC = Path("C:/Windows/Microsoft.NET/Framework64/v3.5/csc.exe")
CLR = CSC.parents[1] / "v2.0.50727"
NET6 = Path.home() / ".nuget/packages/microsoft.netcore.app.ref/6.0.36/ref/net6.0"
FLAGS = ["/nologo", "/noconfig", "/nostdlib", "/target:library", "/warnaserror+", "/optimize+"]


def references(work, prefix, *names):
    with zipfile.ZipFile(sorted(KITS.glob(prefix + "*.zip"))[-1]) as archive:
        for name in names:
            data = archive.read(name + ".dll")
            path = work / (Path(name).name + ".dll")
            path.write_bytes(data)
            yield path


def compile_dll(work, name, src, refs, modern=False):
    if modern:
        assert (NET6 / "System.Runtime.dll").is_file(), NET6
        sdk = subprocess.check_output(["dotnet", "--version"], text=True).strip()
        compiler = Path(shutil.which("dotnet")).parent / "sdk" / sdk / "Roslyn/bincore/csc.dll"
        command = ["dotnet", compiler, *FLAGS, "/define:NET6_0", "/deterministic+", "/utf8output"]
        refs = [*NET6.glob("*.dll"), *refs]
    else:
        command = [CSC, *FLAGS, "/codepage:65001"]
        refs = [CLR / "mscorlib.dll", CLR / "System.dll", *refs]
    dest = work / (name + ".dll")
    subprocess.run([*command, f"/out:{dest}", *(f"/r:{p}" for p in refs), *src], check=True)
    print(name, dest.stat().st_size)
    return dest


def build(work):
    fg = SRC / "font_guard"
    common = fg / "FontGuardCore.cs"
    ep_refs = references(work, "XUnity.AutoTranslator-BepInEx-5",
                         "BepInEx/plugins/XUnity.AutoTranslator/XUnity.AutoTranslator.Plugin.Core",
                         "BepInEx/core/XUnity.Common")
    ep = compile_dll(work, "UL10nForgeTranslate", [SRC / "xuat_endpoint/UL10nForgeTranslate.cs"], ep_refs)
    # Only the class hierarchy of BaseUnityPlugin is needed at compile time.
    shim = work / "UnityEngine.cs"
    shim.write_text("namespace UnityEngine { public class Object {} public class Component:Object {} "
                    "public class Behaviour:Component {} public class MonoBehaviour:Behaviour {} }")
    unity = compile_dll(work, "UnityEngine", [shim], [])
    mono_refs = references(work, "BepInEx_win_x64", "BepInEx/core/BepInEx")
    mono = compile_dll(work, "UL10nForge.FontGuard.Mono", [common, fg / "BepInEx5Entry.cs"],
                       [unity, *mono_refs])
    il_refs = references(work, "BepInEx-Unity.IL2CPP-win-x64", "BepInEx/core/BepInEx.Core",
                         "BepInEx/core/BepInEx.Unity.IL2CPP", "BepInEx/core/Il2CppInterop.Runtime")
    il = compile_dll(work, "UL10nForge.FontGuard.IL2CPP", [common, fg / "BepInEx6Il2CppEntry.cs"],
                     il_refs, True)
    melon_refs = references(work, "MelonLoader.x64", "MelonLoader/net6/MelonLoader")
    melon = compile_dll(work, "UL10nForge.FontGuard.Melon", [common, fg / "MelonEntry.cs"], melon_refs, True)
    for binary in (ep, mono, il, melon):
        shutil.copyfile(binary, OUT / ("xuat_endpoint" if binary == ep else "font_guard") / binary.name)


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as temp:
        build(Path(temp))

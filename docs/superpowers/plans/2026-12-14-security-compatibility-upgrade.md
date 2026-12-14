# UL10nForge Security & Game Compatibility Upgrade Implementation Plan

> **For agentic workers:** Implementing directly on branch `security_compatibility_upgrade` with TDD, root-cause fixes, C# plugin rebuilds, static security scanning, and full verification before completion.

**Goal:** Guarantee 100% safe read-only static scanning, eliminate static-security/AV risks, fix Unity game startup crashes and unresponsive-interaction/dialogue soft-locks across Mono & IL2CPP, and significantly broaden Unity game compatibility & self-healing diagnostics.

**Architecture:** Harden the pipeline across all four boundaries: (1) bounded, symlink-proof, zero-pollution read-only static asset scanning; (2) zero-PowerShell native Win32 APIs, SSRF/UNC/CSP/zip-bomb/foreign-DLL defenses, and interaction-safe token filtering; (3) safer C# runtime plugins (`FontGuard` Mono/IL2CPP/Melon + `UL10nForgeTranslate`) that never crash early init, never mutate Canvas during graphic rebuilds, never break `TextGetterCompatMode` or `InputField`, and support Unity 6 APIs; (4) smarter Unity layout/version/anti-cheat detection, safer BepInEx/XUAT defaults, and log-driven self-healing repair.

**Tech Stack:** Python 3.12, FastAPI, SQLite, UnityPy, `_winapi`/`winreg`, C# (.NET 3.5 `csc.exe` & .NET 6 Roslyn via `tools/build_plugins.py`), pytest.

## Global Constraints

- Keep `VERSION = "1.0.7"` and preserve all 89 existing test contracts (including `EnableSafeMode=True`, `EnableUIResizing=True`, Mono `TextGetterCompatibilityMode=True`, IL2CPP `TextGetterCompatibilityMode=False`, and `verify_plugins.ps1` assembly version `1.0.7.0`).
- Never modify any original game binary or asset file; static scanning MUST remain strictly read-only and release all file handles before returning.
- Never invoke `powershell` (especially `-EncodedCommand`) in production Python code.
- All 4 compiled C# plugins MUST build cleanly with `/warnaserror+` and pass `tools/verify_plugins.ps1`.

## Review Focus

1. **Symlink / Junction / Encrypted-Bundle Attack or Hang During Static Scan:** A game directory containing symlinks pointing outside `game_dir`, huge multi-GB `.assets`/`.bundle` packs, or XOR-encrypted/corrupt headers must never escape `data_dir`, never leak open file handles, never OOM, and must finish cleanly within bounded time.
2. **Foreign Third-Party Proxy DLL (`winhttp.dll` / `version.dll`) Overwrite:** A game that already ships a non-BepInEx `winhttp.dll` (e.g., ReShade, custom mod, emulator) must not have that DLL silently overwritten during deployment; UL10nForge must detect and refuse/warn cleanly.
3. **Keycap / Technical Token Translation Breaking Interactions:** Single-letter key prompts (`E`, `F`), keycaps (`[E]`, `WASD`, `LMB`), or boolean/null literals (`true`, `false`, `null`) must not be translated so `Enum.Parse(typeof(KeyCode), ...)` and game state checks never fail.
4. **C# Runtime Crashes & UI Freezes on IL2CPP / Unity 6 / Mono:** Early plugin init (`Load`/`OnLateInitializeMelon`), `Canvas.willRenderCanvases` graphic-rebuild mutations, stripped `CreateDynamicFontFromOSFont(string, int)` fallthrough, non-`_text_Hook` XUnity hook frames (`TextField_htmlText_Hook`), inactive/null-font `TMP_Text.ForceMeshUpdate`, and leaked failed `AssetBundle` handles must all be eliminated.
5. **Windows NTLM Leak (UNC Paths) & Extended Cloud Metadata SSRF:** Passing `\\attacker\share` or `\\.\pipe\...` to `/api/projects/open`, or Alibaba/AWS-IPv6 metadata IPs (`100.100.100.200`, `fd00:ec2::254`) to LLM base URLs, must be rejected fail-closed.

---

### Task 1: Static Scanner Absolute Safety & Anti-Pollution Hardening

**Files:**
- Modify: `ul10n/core/text_scanner.py`
- Test: `tests/test_security_compatibility_upgrade.py`

**Interfaces:**
- Preserves `scan_unity_static_texts_detailed(game_dir, *, max_entries=3000) -> StaticScanReport` and `scan_unity_display_texts(game_dir, *, max_entries=2000) -> list[str]`.
- Adds safe bounds constants `_MAX_SINGLE_ASSET_BYTES`, `_MAX_TOTAL_ASSET_BYTES`, `_TOTAL_SCAN_TIME_BUDGET_SEC`, `_is_safe_regular_file(path, root) -> bool`, `_looks_like_valid_unity_bundle_header(path) -> bool`.

- [ ] **Step 1:** Write failing tests in `tests/test_security_compatibility_upgrade.py` covering:
  - Read-only & symlink-escape rejection in `ScanFiles` / asset collection.
  - Size cap / time budget / corrupt-encrypted bundle resilience (no crash, bounded return, zero lingering open handles).
  - Anti-pollution filtering of keycaps (`E`, `[E]`, `WASD`, `LMB`), literals (`true`, `false`, `null`), GUIDs, hex colors, shader/font names, and bounded IL2CPP raw string extraction.
- [ ] **Step 2:** Run pytest on the new tests to confirm they fail.
- [ ] **Step 3:** Harden `ul10n/core/text_scanner.py`:
  - Enforce `ScanFiles.open()` containment inside `data_dir` + strictly `"rb"` mode.
  - Skip symlinks/junctions during asset and bundle discovery.
  - Enforce `_MAX_SINGLE_ASSET_BYTES` (128 MiB), `_MAX_TOTAL_ASSET_BYTES` (384 MiB), and `_TOTAL_SCAN_TIME_BUDGET_SEC` (10.0s) across ALL scanned files, prioritizing metadata/scene files (`globalgamemanagers`, `mainData`, `level*`, `resources.assets`, `sharedassets*`, `data.unity3d`).
  - Scan main assets in small per-file `ExitStack` batches after loading lightweight script metadata (`globalgamemanagers`/`resources.assets`) so handles close immediately and memory stays flat.
  - Pre-validate `.bundle` headers (`UnityFS` / `UnityWeb` / `UnityRaw`) before calling `UnityPy.load()`.
  - Expand `_looks_like_noise_display()` and bound `_scan_length_prefixed_utf8()` to prevent keycap/code/font/shader pollution.
- [ ] **Step 4:** Re-run pytest and verify Task 1 tests + existing scanner tests pass.

---

### Task 2: Application, Deployment & Zero-PowerShell Security Hardening

**Files:**
- Modify: `ul10n/core/hook_deployer.py`
- Modify: `ul10n/engine/runtime_manager.py`
- Modify: `ul10n/server/app.py`
- Modify: `ul10n/core/quality.py`
- Test: `tests/test_security_compatibility_upgrade.py`

**Interfaces:**
- `ensure_ascii_launch_dir(...)` uses `_winapi.CreateJunction(str(real_dir), str(junc))` (zero PowerShell).
- `_detect_gpu_info()` reads Windows Registry Display Adapters via `winreg` (zero PowerShell).
- `_safe_extract_zip(...)` enforces entry count/size limits and rejects zip symlinks & existing symlink targets.
- `_validate_local_game_dir(raw_path: str) -> Path` in `ul10n/server/app.py` rejects UNC (`\\...`, `//...`) and Win32 device (`\\.\`, `\\?\`) paths.
- `_validate_api_base_url(url: str) -> str` also rejects `100.100.100.200`, `fd00:ec2::254`, IPv6 ULA/reserved metadata addresses.
- `is_translatable(text: str) -> bool` rejects single ASCII letters, keycaps, technical units, and boolean/null literals.

- [ ] **Step 1:** Write failing tests covering:
  - `_winapi.CreateJunction` ASCII bridge works without `powershell` subprocesses.
  - Zip-bomb & zip-symlink extraction rejected by `_safe_extract_zip`.
  - Foreign `winhttp.dll` / `version.dll` not overwritten by `deploy_hook`; read-only dir check.
  - UNC & Win32 device paths blocked on `/api/projects/open`.
  - Alibaba/AWS-IPv6 metadata SSRF blocked by `_validate_api_base_url`.
  - CSP & `Referrer-Policy` headers on `/` and `/static/*`.
  - `is_translatable()` rejects `"E"`, `"[E]"`, `"WASD"`, `"LMB"`, `"true"`, `"null"`, `"60fps"` while preserving `"Play"`, `"Yes"`, `"No"`, `"Press E to open"`.
- [ ] **Step 2:** Run pytest to verify failure.
- [ ] **Step 3:** Implement all hardening changes across `hook_deployer.py`, `runtime_manager.py`, `app.py`, and `quality.py`.
- [ ] **Step 4:** Run pytest and confirm Task 2 + all existing tests pass.

---

### Task 3: C# Runtime Plugins — Startup Crash, UI Freeze & Interaction Soft-Lock Fixes

**Files:**
- Modify: `ul10n/plugins/font_guard/BepInEx5Entry.cs`
- Modify: `ul10n/plugins/font_guard/BepInEx6Il2CppEntry.cs`
- Modify: `ul10n/plugins/font_guard/MelonEntry.cs`
- Modify: `ul10n/plugins/font_guard/FontGuardCore.cs`
- Modify: `ul10n/plugins/xuat_endpoint/UL10nForgeTranslate.cs`
- Rebuild: `ul10n/resources/font_guard/*.dll`, `ul10n/resources/xuat_endpoint/UL10nForgeTranslate.dll`
- Test: `tools/verify_plugins.ps1`, `tests/test_security_compatibility_upgrade.py`

- [ ] **Step 1:** Update `BepInEx5Entry.cs`:
  - Skip ALL XUnity hook wrapper frames (`XUnity.AutoTranslator.Plugin.Core.Hooks` namespace or `*_Hook` type names) in `SafeReplaceTextWithOriginalPrefix`.
  - Protect `InputField` / `TMP_InputField` components and wrap `Update` / `OnSceneLoadedGeneric` in `try/catch`.
  - Retry `TextGetterCompatPatch.Install` if XUnity loads after `Awake`.
- [ ] **Step 2:** Update `BepInEx6Il2CppEntry.cs` & `MelonEntry.cs`:
  - Defer first `RunGuardPass` out of `Load()` / `OnLateInitializeMelon()` to safe main-thread `Application.onBeforeRender` / `OnUpdate` / `SceneManager.sceneLoaded`.
  - Remove unsafe `Canvas.willRenderCanvases` UI mutation callback.
  - Wrap scene-loaded and tick handlers in `try/catch`.
- [ ] **Step 3:** Update `FontGuardCore.cs`:
  - On `NET6_0` (IL2CPP), prevent `SafeXUnityGetTextFontPrefix` from falling through to stripped `CreateDynamicFontFromOSFont(string, int)` when OS font creation fails.
  - Support Unity 6 `Object.FindObjectsByType(Type, FindObjectsSortMode)` and `FindObjectsOfType(Type, bool)` in `FindSceneObjects`.
  - Guard `RefreshActiveTmpTexts()` with `isActiveAndEnabled`, non-null `font`, and CJK presence check.
  - Unload failed AssetBundles in `LoadTmpFontFromAssetBundle()` (`bundle.Unload(true)`).
  - Support `Texture2D.Apply(bool)` / `Apply()` fallback in `CreateTmpFromSdfPack()`.
  - Skip `Text` components owned by `InputField` in `GuardLegacyTextComponents()`.
- [ ] **Step 4:** Update `UL10nForgeTranslate.cs`:
  - Validate `http`/`https` URI scheme only and harden response error handling.
- [ ] **Step 5:** Rebuild all 4 DLLs via `python tools/build_plugins.py` and verify via `powershell -File tools/verify_plugins.ps1` + binary symbol tests.

---

### Task 4: Unity Game Detection, Loader Config & Broad Compatibility Upgrade

**Files:**
- Modify: `ul10n/core/game_detector.py`
- Modify: `ul10n/core/font_compat.py`
- Modify: `ul10n/core/hook_deployer.py`
- Test: `tests/test_security_compatibility_upgrade.py`

- [ ] **Step 1:** Write failing tests for:
  - Monolithic Unity 5.x/2017.x `.exe` version fallback + Tuanjie `t\d+` version suffix + ARM64 (`0xAA64`) detection.
  - Helper EXE filtering (`ZFGameBrowser.exe`, `BugSplatHD64.exe`, `vcredist_x64.exe`) and multi-`*_Data` matching.
  - Nested anti-cheat directory detection (`EasyAntiCheat/`, `BattlEye/`, `GameGuard/`).
  - Mono Unity < 2019 without `UnityEngine.UIElementsModule.dll` disables `EnableUIElements=False`.
  - `BepInEx.cfg` includes `[Chainloader]\nHideManagerGameObject = true` on Mono; `refresh_hook_config` patches it cleanly.
  - Expanded `inspect_hook_diagnostics` catches `arm64_unsupported`, `foreign_proxy_dll`, `arch_mismatch`, `il2cpp_interop_corrupt`, `textgetter_softlock`, `canvas_rebuild_loop`, `port_mismatch`, and `missing_loader_files`.
- [ ] **Step 2:** Run pytest to verify failure.
- [ ] **Step 3:** Implement upgrades in `game_detector.py`, `font_compat.py`, and `hook_deployer.py`.
- [ ] **Step 4:** Run pytest and verify Task 4 + all existing tests pass.

---

### Task 5: Self-Healing Repair & Safe Game Launch

**Files:**
- Modify: `ul10n/server/app.py`
- Modify: `ul10n/server/state.py`
- Test: `tests/test_security_compatibility_upgrade.py`

- [ ] **Step 1:** Write failing tests for:
  - `repair-hook` re-deploys missing core loader/XUnity files (e.g., after Steam file verify / AV quarantine) and clears corrupt `BepInEx/interop` + `BepInEx/cache` when IL2CPP interop errors are present in `LogOutput.log`.
  - `launch` uses `detect_game(game_dir).executable` (never launches `ZFGameBrowser.exe` / `CrashReporter.exe`), rejects ARM64 with a clear error, and verifies executable stays inside `launch_dir`.
  - `get_project_diagnostics` passes active `server_port` so `port_mismatch` is detected.
- [ ] **Step 2:** Run pytest to verify failure.
- [ ] **Step 3:** Implement self-healing repair & launch safety in `app.py` and `state.py`.
- [ ] **Step 4:** Run pytest and verify Task 5 + all existing tests pass.

---

### Task 6: Static Security Audit Script & Full Codebase Security Scan

**Files:**
- Create: `tools/static_security_audit.py`
- Test: `tests/test_security_compatibility_upgrade.py`

- [ ] **Step 1:** Create `tools/static_security_audit.py` scanning all Python (`ul10n/`, `main.py`), C# (`ul10n/plugins/`), and JS (`ul10n/web/`) files via AST + regex rules for:
  - `eval`/`exec`/`compile`/`pickle`/`marshal`/`yaml.load`/`__import__`
  - `shell=True`, `os.system`, `os.popen`, `powershell`, `-EncodedCommand`
  - Unparameterized SQL formatting, `verify=False` on non-loopback HTTP, hardcoded secrets/tokens
  - Unsafe DOM sinks (`eval`, `document.write`, unescaped dynamic `innerHTML`)
  - Unsafe C# patterns (`Process.Start`, `Assembly.LoadFrom` on untrusted network URLs, unguarded `StackFrame(4)`)
- [ ] **Step 2:** Run `python tools/static_security_audit.py` and `pyflakes ul10n main.py`, fix any findings until ZERO errors/warnings remain.
- [ ] **Step 3:** Add a pytest test asserting `tools/static_security_audit.py` passes with 0 findings so future regressions are gated automatically.

---

### Task 7: Final Verification, Differential Review & Clean Commits

- [ ] **Step 1:** Run `python tools/build_plugins.py` and `powershell -ExecutionPolicy Bypass -File tools/verify_plugins.ps1`.
- [ ] **Step 2:** Run `python tools/static_security_audit.py` and `pyflakes ul10n main.py`.
- [ ] **Step 3:** Run full `pytest -v` (confirm 100% pass, 0 failures, 0 skipped).
- [ ] **Step 4:** Inspect `git status` and `git diff` line-by-line (differential review for regressions, security, cleanliness).
- [ ] **Step 5:** Commit logical slices cleanly on branch `security_compatibility_upgrade`.

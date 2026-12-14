using System;
using System.Diagnostics;
using System.IO;
using System.Reflection;
using BepInEx;

namespace UL10nForge.FontGuard
{
    [BepInPlugin("com.ul10nforge.fontguard", "UL10nForge FontGuard", "1.0.7")]
    [BepInDependency("gravydevsupreme.xunity.autotranslator", BepInDependency.DependencyFlags.SoftDependency)]
    public sealed class FontGuardMonoPlugin : BaseUnityPlugin
    {
        private static readonly double[] StartupDelaysSec = new double[] { 0.8, 2.5, 6.0, 12.0 };
        private bool _startupDone;
        private int _stepIndex;
        private DateTime _nextCheckUtc = DateTime.MinValue;

        private void Awake()
        {
            // Patch XUnity 5.x's TextGetterCompatModeHelper.ReplaceTextWithOriginal BEFORE any game
            // MonoBehaviour.Start()/Update() executes. Fixes the upstream NullReferenceException
            // (`new StackFrame(4).GetMethod().DeclaringType`) when Dialogue.Update() reads `.text`
            // at shallow native-to-managed stack depth, which otherwise soft-locks click-to-advance
            // dialogues and player interactions.
            TextGetterCompatPatch.Install(
                delegate(string msg) { Logger.LogInfo(msg); },
                delegate(string msg) { Logger.LogWarning(msg); }
            );
            try
            {
                string cfgPath = Path.Combine(Paths.ConfigPath, "ul10n_fontguard.ini");
                FontGuardConfig cfg = FontGuardConfig.Load(cfgPath, Paths.GameRootPath);
                FontGuardCore.Initialize(
                    cfg,
                    delegate(string msg) { Logger.LogInfo(msg); },
                    delegate(string msg) { Logger.LogWarning(msg); }
                );
                if (cfg.EnableLegacyTextFix)
                {
                    FontGuardCore.InstallXUnityFontPatch();
                }
            }
            catch
            {
            }
        }

        private void Start()
        {
            try
            {
                TextGetterCompatPatch.Install(
                    delegate(string msg) { Logger.LogInfo(msg); },
                    delegate(string msg) { Logger.LogWarning(msg); }
                );
                string cfgPath = Path.Combine(Paths.ConfigPath, "ul10n_fontguard.ini");
                FontGuardConfig cfg = FontGuardConfig.Load(cfgPath, Paths.GameRootPath);
                FontGuardCore.Initialize(
                    cfg,
                    delegate(string msg) { Logger.LogInfo(msg); },
                    delegate(string msg) { Logger.LogWarning(msg); }
                );
                FontGuardCore.RunGuardPass(true);
                HookSceneLoaded();
                _stepIndex = 0;
                _nextCheckUtc = DateTime.UtcNow.AddSeconds(StartupDelaysSec[0]);
            }
            catch (Exception ex)
            {
                Logger.LogWarning("[UL10nForge.FontGuard] Start skipped: " + ex.Message);
                _startupDone = true;
            }
        }

        private void Update()
        {
            if (_startupDone || DateTime.UtcNow < _nextCheckUtc) return;

            try
            {
                if (!TextGetterCompatPatch.IsInstalled)
                {
                    TextGetterCompatPatch.Install(
                        delegate(string msg) { Logger.LogInfo(msg); },
                        delegate(string msg) { Logger.LogWarning(msg); }
                    );
                }
                FontGuardCore.RunGuardPass(!FontGuardCore.IsTmpHealthy);
            }
            catch (Exception ex)
            {
                Logger.LogWarning("[UL10nForge.FontGuard] Update guard pass skipped: " + ex.Message);
            }
            _stepIndex++;
            if (_stepIndex >= StartupDelaysSec.Length)
            {
                _startupDone = true;
                FontGuardCore.DisableUnityBehaviour(this);
                return;
            }
            _nextCheckUtc = DateTime.UtcNow.AddSeconds(StartupDelaysSec[_stepIndex]);
        }

        private void HookSceneLoaded()
        {
            try
            {
                Type smType = FontGuardCore.FindType("UnityEngine.SceneManagement.SceneManager");
                if (smType == null) return;
                MethodInfo addMi = smType.GetMethod("add_sceneLoaded", BindingFlags.Public | BindingFlags.Static);
                if (addMi == null) return;
                ParameterInfo[] ps = addMi.GetParameters();
                if (ps.Length != 1) return;
                Type unityActionType = ps[0].ParameterType;
                Type[] genArgs = unityActionType.GetGenericArguments();
                if (genArgs == null || genArgs.Length != 2) return;
                MethodInfo handler = typeof(FontGuardMonoPlugin).GetMethod("OnSceneLoadedGeneric", BindingFlags.NonPublic | BindingFlags.Static).MakeGenericMethod(genArgs);
                Delegate del = Delegate.CreateDelegate(unityActionType, handler);
                addMi.Invoke(null, new object[] { del });
            }
            catch
            {
            }
        }

        private static void OnSceneLoadedGeneric<TScene, TMode>(TScene scene, TMode mode)
        {
            try
            {
                FontGuardCore.RunSceneLoadedPass(FontGuardCore.IsAdditiveLoadMode(mode));
            }
            catch
            {
            }
        }
    }

    /// <summary>
    /// Safe, null-proof Harmony Prefix replacement for XUnity's
    /// `TextGetterCompatModeHelper.ReplaceTextWithOriginal(object instance, ref string __result)`.
    ///
    /// Upstream XUnity 5.6.3.1 runs:
    ///   `Assembly obj = new StackFrame(4).GetMethod().DeclaringType?.Assembly;`
    /// When a MonoBehaviour's Update()/OnClick() reads `.text` at shallow stack depth (e.g. frames 0..3),
    /// `new StackFrame(4).GetMethod()` returns null and throws NullReferenceException, crashing
    /// dialogue advance loops (e.g. `if (textDisplay.text == sentences[index]) NextSentence()`) and
    /// permanently locking game input/interactions.
    /// </summary>
    internal static class TextGetterCompatPatch
    {
        private static bool _installed;
        internal static bool IsInstalled { get { return _installed; } }
        private static Assembly _selfAsm;
        private static Assembly _xuatAsm;
        private static Type _helperType;
        private static FieldInfo _isGettingTextField;
        private static FieldInfo _compatModeField;
        private static PropertyInfo _compatModeProp;
        private static MethodInfo _getInfoMethod;
        private static PropertyInfo _isTranslatedProp;
        private static PropertyInfo _originalTextProp;

        internal static void Install(Action<string> logInfo, Action<string> logWarn)
        {
            if (_installed) return;
            try
            {
                _selfAsm = typeof(TextGetterCompatPatch).Assembly;
                _helperType = FontGuardCore.FindType("XUnity.AutoTranslator.Plugin.Core.Utilities.TextGetterCompatModeHelper");
                if (_helperType == null) return;

                _xuatAsm = _helperType.Assembly;
                MethodInfo target = _helperType.GetMethod(
                    "ReplaceTextWithOriginal",
                    BindingFlags.Public | BindingFlags.NonPublic | BindingFlags.Static
                );
                if (target == null) return;

                _isGettingTextField = _helperType.GetField("IsGettingText", BindingFlags.Public | BindingFlags.NonPublic | BindingFlags.Static);

                Type settingsType = _xuatAsm.GetType("XUnity.AutoTranslator.Plugin.Core.Configuration.Settings", false);
                if (settingsType != null)
                {
                    _compatModeField = settingsType.GetField("TextGetterCompatibilityMode", BindingFlags.Public | BindingFlags.NonPublic | BindingFlags.Static);
                    _compatModeProp = settingsType.GetProperty("TextGetterCompatibilityMode", BindingFlags.Public | BindingFlags.NonPublic | BindingFlags.Static);
                }

                Type infoType = _xuatAsm.GetType("XUnity.AutoTranslator.Plugin.Core.TextTranslationInfo", false);
                if (infoType != null)
                {
                    _isTranslatedProp = infoType.GetProperty("IsTranslated", BindingFlags.Public | BindingFlags.NonPublic | BindingFlags.Instance);
                    _originalTextProp = infoType.GetProperty("OriginalText", BindingFlags.Public | BindingFlags.NonPublic | BindingFlags.Instance);
                }

                // Prefer direct ExtensionDataHelper.GetExtensionData<TextTranslationInfo>(object) — faster & avoids IsSpammingComponent overhead
                Type extDataHelperType = FontGuardCore.FindType("XUnity.Common.Utilities.ExtensionDataHelper");
                if (extDataHelperType != null && infoType != null)
                {
                    MethodInfo gen = extDataHelperType.GetMethod("GetExtensionData", BindingFlags.Public | BindingFlags.NonPublic | BindingFlags.Static);
                    if (gen != null && gen.IsGenericMethodDefinition)
                    {
                        _getInfoMethod = gen.MakeGenericMethod(infoType);
                    }
                }
                if (_getInfoMethod == null)
                {
                    Type extType = _xuatAsm.GetType("XUnity.AutoTranslator.Plugin.Core.Extensions.ComponentExtensions", false);
                    if (extType != null)
                    {
                        _getInfoMethod = extType.GetMethod(
                            "GetTextTranslationInfo",
                            BindingFlags.Public | BindingFlags.NonPublic | BindingFlags.Static,
                            null,
                            new Type[] { typeof(object) },
                            null
                        );
                    }
                }

                if (_getInfoMethod == null || _isTranslatedProp == null || _originalTextProp == null)
                {
                    if (logWarn != null) logWarn("[UL10nForge.FontGuard] TextGetterCompatPatch skipped: XUnity metadata not found.");
                    return;
                }

                Type harmonyType = FontGuardCore.FindType("HarmonyLib.Harmony");
                Type harmonyMethodType = FontGuardCore.FindType("HarmonyLib.HarmonyMethod");
                if (harmonyType == null || harmonyMethodType == null)
                {
                    if (logWarn != null) logWarn("[UL10nForge.FontGuard] TextGetterCompatPatch skipped: HarmonyLib not loaded.");
                    return;
                }

                object harmony = Activator.CreateInstance(harmonyType, new object[] { "com.ul10nforge.textgetterfix" });
                MethodInfo prefixMi = typeof(TextGetterCompatPatch).GetMethod(
                    "SafeReplaceTextWithOriginalPrefix",
                    BindingFlags.NonPublic | BindingFlags.Static
                );
                object prefixHm = Activator.CreateInstance(harmonyMethodType, new object[] { prefixMi });

                MethodInfo patchMi = null;
                MethodInfo[] methods = harmonyType.GetMethods(BindingFlags.Public | BindingFlags.Instance);
                for (int i = 0; i < methods.Length; i++)
                {
                    MethodInfo m = methods[i];
                    if (m.Name != "Patch") continue;
                    ParameterInfo[] ps = m.GetParameters();
                    if (ps.Length >= 2 && ps[0].ParameterType == typeof(MethodBase) && ps[1].ParameterType == harmonyMethodType)
                    {
                        patchMi = m;
                        break;
                    }
                }
                if (patchMi == null) return;

                ParameterInfo[] pps = patchMi.GetParameters();
                object[] invokeArgs = new object[pps.Length];
                invokeArgs[0] = target;
                invokeArgs[1] = prefixHm;
                patchMi.Invoke(harmony, invokeArgs);

                _installed = true;
                if (logInfo != null)
                {
                    logInfo("[UL10nForge.FontGuard] Patched XUnity TextGetterCompatModeHelper.ReplaceTextWithOriginal (safe stack-walk active).");
                }
            }
            catch (Exception ex)
            {
                if (logWarn != null)
                {
                    logWarn("[UL10nForge.FontGuard] TextGetterCompatPatch install warning: " + ex.Message);
                }
            }
        }

        private static bool IsCompatModeEnabled()
        {
            try
            {
                if (_compatModeField != null)
                {
                    object v = _compatModeField.GetValue(null);
                    if (v is bool) return (bool)v;
                }
                if (_compatModeProp != null)
                {
                    object v = _compatModeProp.GetValue(null, null);
                    if (v is bool) return (bool)v;
                }
            }
            catch
            {
            }
            return true;
        }

        private static bool IsKnownUiFrameworkCaller(Type dt, Assembly asm)
        {
            if (dt != null)
            {
                string full = dt.FullName ?? "";
                if (full.StartsWith("Febucci.", StringComparison.OrdinalIgnoreCase)
                    || full.StartsWith("TMPro.", StringComparison.OrdinalIgnoreCase)
                    || full.StartsWith("FairyGUI.", StringComparison.OrdinalIgnoreCase)
                    || dt.Name == "UILabel"
                    || dt.Name == "NGUIText"
                    || dt.Name == "SuperTextMesh")
                {
                    return true;
                }
            }
            if (asm == null) return false;
            string fn = asm.FullName;
            if (string.IsNullOrEmpty(fn)) return false;
            return fn.StartsWith("Unity.TextMeshPro", StringComparison.OrdinalIgnoreCase)
                || fn.StartsWith("UnityEngine.UI,", StringComparison.OrdinalIgnoreCase)
                || fn.StartsWith("UnityEngine.UI.", StringComparison.OrdinalIgnoreCase)
                || fn.StartsWith("UnityEngine.TextRenderingModule", StringComparison.OrdinalIgnoreCase)
                || fn.StartsWith("UnityEngine.UIElementsModule", StringComparison.OrdinalIgnoreCase)
                || fn.StartsWith("TextMeshPro", StringComparison.OrdinalIgnoreCase)
                || fn.StartsWith("FairyGUI", StringComparison.OrdinalIgnoreCase)
                || fn.StartsWith("NGUI", StringComparison.OrdinalIgnoreCase);
        }

        private static bool IsReflectionOrDetourFrame(Type dt, Assembly asm)
        {
            if (dt == null) return true;
            if (dt.Namespace == "System.Reflection") return true;
            string tn = dt.Name ?? "";
            if (tn == "RuntimeMethodHandle" || tn == "MonoMethod" || tn == "RuntimeMethodInfo") return true;
            if (asm == null) return false;
            string fn = asm.FullName;
            if (string.IsNullOrEmpty(fn)) return false;
            return fn.StartsWith("0Harmony", StringComparison.OrdinalIgnoreCase)
                || fn.StartsWith("MonoMod", StringComparison.OrdinalIgnoreCase)
                || fn.StartsWith("Harmony", StringComparison.OrdinalIgnoreCase);
        }

        /// <summary>
        /// Uses positional Harmony bindings (`__0` = instance, `__1` = ref string __result) because
        /// the target method is `void` and its 2nd parameter is literally named `__result`.
        /// Always returns `false` to skip XUnity's buggy `new StackFrame(4).GetMethod().DeclaringType`.
        /// </summary>
        [System.Runtime.CompilerServices.MethodImpl(System.Runtime.CompilerServices.MethodImplOptions.NoInlining)]
        private static bool SafeReplaceTextWithOriginalPrefix(object __0, ref string __1)
        {
            try
            {
                if (__0 == null) return false;
                if (!IsCompatModeEnabled()) return false;
                if (_isGettingTextField != null)
                {
                    object getting = _isGettingTextField.GetValue(null);
                    if (getting is bool && (bool)getting) return false;
                }

                object info = _getInfoMethod.Invoke(null, new object[] { __0 });
                if (info == null) return false;

                object isTrObj = _isTranslatedProp.GetValue(info, null);
                if (!(isTrObj is bool) || !(bool)isTrObj) return false;

                string orig = _originalTextProp.GetValue(info, null) as string;
                if (orig == null) return false;

                Type instType = __0.GetType();
                Assembly compAsm = instType.Assembly;

                Assembly callerAsm = null;
                Type callerType = null;

                // Single stack-trace capture (O(N) instead of O(N^2) per-frame StackFrame allocations)
                StackFrame[] frames = null;
                try { frames = new StackTrace(1, false).GetFrames(); }
                catch { frames = null; }
                if (frames != null)
                {
                    int limit = frames.Length > 18 ? 18 : frames.Length;
                    for (int i = 0; i < limit; i++)
                    {
                        StackFrame sf = frames[i];
                        MethodBase mb = (sf != null) ? sf.GetMethod() : null;
                        if (mb == null) break;

                        Type dt = mb.DeclaringType;
                        if (dt == null) continue;
                        if (dt == typeof(TextGetterCompatPatch)) continue;
                        if (dt == _helperType) continue;

                        Assembly a = dt.Assembly;
                        if (IsReflectionOrDetourFrame(dt, a)) continue;

                        if (a == _xuatAsm
                            && ((dt.Namespace != null && dt.Namespace.StartsWith("XUnity.AutoTranslator.Plugin.Core.Hooks", StringComparison.Ordinal))
                                || (dt.Name != null && dt.Name.EndsWith("_Hook", StringComparison.Ordinal))))
                        {
                            continue;
                        }

                        string mName = mb.Name ?? "";
                        if (mName == "get_text" || mName.IndexOf("get_text", StringComparison.Ordinal) >= 0)
                        {
                            if (dt == instType || dt.IsAssignableFrom(instType) || a == compAsm)
                            {
                                continue;
                            }
                        }

                        callerAsm = a;
                        callerType = dt;
                        break;
                    }
                }

                // Reached native boundary without a managed caller -> keep translated text safely
                if (callerAsm == null || callerType == null) return false;

                // Internal XUnity or FontGuard reads -> keep translated text
                if (callerAsm == _xuatAsm || callerAsm == _selfAsm) return false;

                // Component reading its own text (including custom subclasses like UguiNovelText or UILabel) -> keep translated text
                if (callerType == instType) return false;

                // Standard UI framework & Asset Store text plugins (Text Animator, NGUI, SuperTextMesh) -> keep translated text
                if (IsKnownUiFrameworkCaller(callerType, callerAsm)) return false;

                // External game script caller (Assembly-CSharp, custom .asmdef, Fungus, Yarn, Naninovel, etc.) -> return OriginalText!
                __1 = orig;
            }
            catch
            {
                // Never allow a getter compat hook to crash game Update/Coroutine loops!
            }
            return false;
        }
    }
}

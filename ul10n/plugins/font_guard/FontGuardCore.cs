using System;
using System.Collections;
using System.Collections.Generic;
using System.IO;
using System.IO.Compression;
using System.Reflection;
using System.Text;

#if NET6_0
[assembly: System.Runtime.Versioning.TargetFramework(".NETCoreApp,Version=v6.0")]
#endif
[assembly: AssemblyVersion("1.0.7.0")]
[assembly: AssemblyFileVersion("1.0.7.0")]

namespace UL10nForge.FontGuard
{
    internal sealed class FontGuardConfig
    {
        public string GameRoot = "";
        public string FontTtf = "";
        public string OsFont = "Microsoft YaHei";
        public string LegacySdf = "";
        public string FallbackBundle = "";
        public bool EnableDynamicTmp = true;
        public bool EnableLegacySdf = true;
        public bool EnableUiToolkit = true;
        public bool EnableLegacyTextFix = true;

        public static FontGuardConfig Load(string iniPath, string fallbackGameRoot)
        {
            FontGuardConfig cfg = new FontGuardConfig();
            cfg.GameRoot = fallbackGameRoot ?? "";
            if (string.IsNullOrEmpty(iniPath) || !File.Exists(iniPath))
            {
                return cfg;
            }
            try
            {
                string[] lines = File.ReadAllLines(iniPath, Encoding.UTF8);
                for (int i = 0; i < lines.Length; i++)
                {
                    string raw = lines[i];
                    if (string.IsNullOrEmpty(raw)) continue;
                    string line = raw.Trim();
                    if (line.Length == 0 || line[0] == '#' || line[0] == ';' || line[0] == '[') continue;
                    int eq = line.IndexOf('=');
                    if (eq <= 0) continue;
                    string k = line.Substring(0, eq).Trim();
                    string v = line.Substring(eq + 1).Trim();
                    if (k.Equals("GameRoot", StringComparison.OrdinalIgnoreCase) && v.Length > 0) cfg.GameRoot = v;
                    else if (k.Equals("FontTtf", StringComparison.OrdinalIgnoreCase)) cfg.FontTtf = v;
                    else if (k.Equals("OsFont", StringComparison.OrdinalIgnoreCase) && v.Length > 0) cfg.OsFont = v;
                    else if (k.Equals("LegacySdf", StringComparison.OrdinalIgnoreCase)) cfg.LegacySdf = v;
                    else if (k.Equals("FallbackBundle", StringComparison.OrdinalIgnoreCase)) cfg.FallbackBundle = v;
                    else if (k.Equals("EnableDynamicTmp", StringComparison.OrdinalIgnoreCase)) cfg.EnableDynamicTmp = !v.Equals("False", StringComparison.OrdinalIgnoreCase);
                    else if (k.Equals("EnableLegacySdf", StringComparison.OrdinalIgnoreCase)) cfg.EnableLegacySdf = !v.Equals("False", StringComparison.OrdinalIgnoreCase);
                    else if (k.Equals("EnableUiToolkit", StringComparison.OrdinalIgnoreCase)) cfg.EnableUiToolkit = !v.Equals("False", StringComparison.OrdinalIgnoreCase);
                    else if (k.Equals("EnableLegacyTextFix", StringComparison.OrdinalIgnoreCase)) cfg.EnableLegacyTextFix = !v.Equals("False", StringComparison.OrdinalIgnoreCase);
                }
            }
            catch
            {
            }
            return cfg;
        }

        public string ResolvePath(string relOrAbs)
        {
            if (string.IsNullOrEmpty(relOrAbs)) return "";
            if (Path.IsPathRooted(relOrAbs)) return relOrAbs;
            if (string.IsNullOrEmpty(GameRoot)) return relOrAbs;
            return Path.Combine(GameRoot, relOrAbs);
        }
    }

    internal static class FontGuardCore
    {
        private static readonly Dictionary<string, Type> TypeCache = new Dictionary<string, Type>(StringComparer.Ordinal);
        private static readonly Dictionary<int, object> OsFontCache = new Dictionary<int, object>();
        private static readonly List<object> ManagedTmpFallbacks = new List<object>();
        private static readonly Dictionary<int, bool> PatchedFontIds = new Dictionary<int, bool>();
        private static readonly Dictionary<int, bool> PatchedUnityFontIds = new Dictionary<int, bool>();
        private static readonly Dictionary<int, bool> PatchedUiToolkitFontIds = new Dictionary<int, bool>();
        private static readonly Dictionary<int, bool> HealedShaderIds = new Dictionary<int, bool>();
        // Strictly Simplified-Chinese-only codepoints ABSENT from Japanese JIS X 0208
        // (avoids Japanese Joyo Kanji like 的/中/文/是 fooling HasCjkGlyphs on JP Unity games!)
        private static readonly uint[] CjkProbeCodepoints = new uint[] { 0x8FD9u, 0x4EECu, 0x8BF4u, 0x6CA1u, 0x8BF7u, 0x8BA9u }; // 这 们 说 没 请 让

        private static object _managedUiToolkitFont;
        private static object _cachedLiveShader;
        private static DateTime _lastScenePassUtc = DateTime.MinValue;
        private static bool _hasObservedLegacyText;
        private static int _legacyScanCount;
        private static int _dynamicAttempts;
        private static bool _dynamicSucceeded;
        private static int _bundleAttempts;
        private static bool _bundleSucceeded;
        private static int _sdfPackAttempts;
        private static bool _sdfPackSucceeded;
        private static int _uiToolkitAttempts;
        private static bool _uiToolkitSucceeded;
        private static bool _loggedTmpSummary;
        private static bool _loggedTmpDiagWarn;
        private static bool _xuatFontPatchAttempted;
        private static bool _xuatFontPatchInstalled;
#if NET6_0
        private static bool _loggedIl2CppFontFallbackSkip;
#endif
        private static int _patchedUnityFontsLoggedCount;
        private static FontGuardConfig _config;
        private static Action<string> _logInfo;
        private static Action<string> _logWarn;
        private static MethodInfo _unityOpEquality;
        private static bool _unityOpEqualityChecked;
        private static MethodInfo _il2CppTypeFrom;
        private static bool _il2CppTypeChecked;
        private static MethodInfo _getInstanceIdMi;
        private static bool _getInstanceIdChecked;

        public static bool IsTmpHealthy { get; private set; }

        public static void DisableUnityBehaviour(object behaviour)
        {
            if (behaviour == null) return;
            try
            {
                SetPropOrField(behaviour, behaviour.GetType(), "enabled", false);
            }
            catch
            {
            }
        }

        public static void Initialize(FontGuardConfig config, Action<string> logInfo, Action<string> logWarn)
        {
            _config = config ?? new FontGuardConfig();
            _logInfo = logInfo ?? delegate { };
            _logWarn = logWarn ?? delegate { };
        }

        public static void RunSceneLoadedPass(bool isAdditive)
        {
            if (_config == null) return;
            DateTime now = DateTime.UtcNow;
            // CRITICAL PERF FIX ("走路卡顿"): On additive map-chunk loads once TMP is healthy,
            // NEVER run FindObjectsOfType scene component scans — only run a throttled, cached
            // asset-only pass so dynamically streamed UI/dialogue fonts still get CJK fallbacks.
            if (isAdditive && IsTmpHealthy)
            {
                if ((now - _lastScenePassUtc).TotalSeconds < 4.0) return;
                _lastScenePassUtc = now;
                RunIncrementalFontAssetPass();
                return;
            }
            if (IsTmpHealthy && (now - _lastScenePassUtc).TotalSeconds < 2.5)
            {
                return;
            }
            _lastScenePassUtc = now;
            RunGuardPass(false);
        }

        private static void RunIncrementalFontAssetPass()
        {
            try
            {
                if (ManagedTmpFallbacks.Count > 0)
                {
                    Type tmpFontType = FindType("TMPro.TMP_FontAsset");
                    if (tmpFontType != null)
                    {
                        List<object> allFonts = FindAllLoadedObjects(tmpFontType);
                        for (int i = 0; i < allFonts.Count; i++)
                        {
                            object gameFont = allFonts[i];
                            if (IsUnityNull(gameFont) || IsManagedTmpFont(gameFont)) continue;
                            int fid = GetUnityInstanceId(gameFont);
                            if (fid != 0 && PatchedFontIds.ContainsKey(fid)) continue;
                            object perList = GetOrInitPerFontFallbackList(gameFont);
                            if (perList != null)
                            {
                                bool anyHere = false;
                                for (int j = 0; j < ManagedTmpFallbacks.Count; j++)
                                {
                                    object mf = ManagedTmpFallbacks[j];
                                    if (!IsUnityNull(mf) && ListAddItem(perList, mf)) anyHere = true;
                                }
                                if (fid != 0 && (anyHere || ListContainsUnityObj(perList, ManagedTmpFallbacks[0])))
                                {
                                    PatchedFontIds[fid] = true;
                                }
                            }
                        }
                    }
                }
                if (_config.EnableUiToolkit) GuardUiToolkit();
                if (_config.EnableLegacyTextFix) PatchLoadedUnityFontFallbacks();
            }
            catch
            {
            }
        }

        public static bool IsAdditiveLoadMode(object mode)
        {
            if (mode == null) return false;
            try
            {
                return Convert.ToInt32(mode) == 1; // UnityEngine.SceneManagement.LoadSceneMode.Additive == 1
            }
            catch
            {
                return false;
            }
        }

        public static void RunGuardPass(bool forceRefreshMeshes)
        {
            if (_config == null) return;

            // Install Harmony patch for XUnity's FontHelper.GetTextFont(int) so IL2CPP stripped
            // Font.CreateDynamicFontFromOSFont(string, int) NEVER crashes UGUI text discovery!
            if (_config.EnableLegacyTextFix && !_xuatFontPatchInstalled)
            {
                try { InstallXUnityFontPatch(); }
                catch (Exception ex) { SafeWarn("XUnity FontHelper patch error: " + UnwrapEx(ex)); }
            }

            try { GuardTextMeshPro(forceRefreshMeshes); }
            catch (Exception ex) { SafeWarn("TMP guard pass error: " + UnwrapEx(ex)); }

            if (_config.EnableUiToolkit)
            {
                try { GuardUiToolkit(); }
                catch (Exception ex) { SafeWarn("UI Toolkit guard error: " + UnwrapEx(ex)); }
            }

            if (_config.EnableLegacyTextFix)
            {
                // Stage E0: Patch fontNames CJK fallback chain on ALL loaded dynamic UnityEngine.Font assets
                // (fixes embedded Inter/Roboto/Arial fonts even when game scripts reset .font every frame!)
                try { PatchLoadedUnityFontFallbacks(); }
                catch (Exception ex) { SafeWarn("UnityEngine.Font fallback patch error: " + UnwrapEx(ex)); }

                // Run full legacy component scans during startup (first 5 passes), and on later scene
                // loads whenever the game was observed to use legacy TextMesh / UGUI Text / NGUI.
                if (_legacyScanCount < 5 || _hasObservedLegacyText)
                {
                    _legacyScanCount++;
                    try { GuardLegacyTextComponents(); }
                    catch (Exception ex) { SafeWarn("Legacy text guard error: " + UnwrapEx(ex)); }
                }
            }
        }

        // ── Harmony Patch: XUnity FontHelper.GetTextFont(int) (Fixes IL2CPP Stripped Font Crash) ──

        public static void InstallXUnityFontPatch()
        {
            if (_xuatFontPatchInstalled) return;
            Type helperType = FindType("XUnity.AutoTranslator.Plugin.Core.Fonts.FontHelper");
            if (helperType == null) return; // XUnity not loaded yet; retry on next pass

            if (_xuatFontPatchAttempted) return;

            try
            {
                MethodInfo target = helperType.GetMethod(
                    "GetTextFont",
                    BindingFlags.Public | BindingFlags.NonPublic | BindingFlags.Static,
                    null,
                    new Type[] { typeof(int) },
                    null
                );
                if (target == null || target.ReturnType == typeof(void)) return;

                Type harmonyType = FindType("HarmonyLib.Harmony");
                Type harmonyMethodType = FindType("HarmonyLib.HarmonyMethod");
                if (harmonyType == null || harmonyMethodType == null) return;
                _xuatFontPatchAttempted = true;

                MethodInfo genPrefix = typeof(FontGuardCore).GetMethod(
                    "SafeXUnityGetTextFontPrefix",
                    BindingFlags.NonPublic | BindingFlags.Static
                );
                if (genPrefix == null || !genPrefix.IsGenericMethodDefinition) return;

                MethodInfo concretePrefix = genPrefix.MakeGenericMethod(target.ReturnType);
                object harmony = Activator.CreateInstance(harmonyType, new object[] { "com.ul10nforge.fontguard.xuatfont" });
                object prefixHm = Activator.CreateInstance(harmonyMethodType, new object[] { concretePrefix });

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

                _xuatFontPatchInstalled = true;
                SafeInfo("Patched XUnity FontHelper.GetTextFont(int) (IL2CPP-safe CJK font provider active).");
            }
            catch (Exception ex)
            {
                SafeWarn("XUnity FontHelper patch skipped: " + UnwrapEx(ex));
            }
        }

        private static bool SafeXUnityGetTextFontPrefix<TFont>(int size, ref TFont __result) where TFont : class
        {
            try
            {
                Type fontType = FindType("UnityEngine.Font") ?? typeof(TFont);
                object f = GetOrCreateOsFont(fontType, size);
                if (!IsUnityNull(f) && f is TFont)
                {
                    __result = (TFont)f;
                    return false;
                }
            }
            catch
            {
            }
#if NET6_0
            // On IL2CPP, falling through to XUnity's FontHelper.GetTextFont(int) invokes stripped
            // Font.CreateDynamicFontFromOSFont(string, int), throwing Il2CppInterop unstripping exceptions
            // on every UGUI Text update. Return null safely instead of crashing the game!
            __result = null;
            if (!_loggedIl2CppFontFallbackSkip)
            {
                _loggedIl2CppFontFallbackSkip = true;
                SafeWarn("IL2CPP OS font creation returned null; suppressed fallback to stripped CreateDynamicFontFromOSFont(string, int).");
            }
            return false;
#else
            return true;
#endif
        }

        private static string UnwrapEx(Exception ex)
        {
            if (ex == null) return "";
            while (ex is TargetInvocationException && ex.InnerException != null)
            {
                ex = ex.InnerException;
            }
            return ex.GetType().Name + ": " + ex.Message;
        }

        private static void SafeInfo(string msg)
        {
            try { if (_logInfo != null) _logInfo("[UL10nForge.FontGuard] " + msg); } catch { }
        }

        private static void SafeWarn(string msg)
        {
            try { if (_logWarn != null) _logWarn("[UL10nForge.FontGuard] " + msg); } catch { }
        }

        // ── Reflection & Mono/IL2CPP Interop Helpers ────────────────────────

        public static Type FindType(string fullName)
        {
            if (string.IsNullOrEmpty(fullName)) return null;
            Type cached;
            if (TypeCache.TryGetValue(fullName, out cached))
            {
                return cached;
            }
            Assembly[] asms = AppDomain.CurrentDomain.GetAssemblies();
            for (int i = 0; i < asms.Length; i++)
            {
                try
                {
                    Type t = asms[i].GetType(fullName, false);
                    if (t != null)
                    {
                        TypeCache[fullName] = t;
                        return t;
                    }
                }
                catch
                {
                }
            }
            return null;
        }

        private static bool IsUnityNull(object obj)
        {
            if (obj == null) return true;
            try
            {
                Type uObj = FindType("UnityEngine.Object");
                if (uObj != null && uObj.IsInstanceOfType(obj))
                {
                    if (!_unityOpEqualityChecked)
                    {
                        _unityOpEqualityChecked = true;
                        _unityOpEquality = uObj.GetMethod("op_Equality", BindingFlags.Public | BindingFlags.Static, null, new Type[] { uObj, uObj }, null);
                    }
                    if (_unityOpEquality != null)
                    {
                        object eq = _unityOpEquality.Invoke(null, new object[] { obj, null });
                        if (eq is bool && (bool)eq) return true;
                    }
                    if (obj.Equals(null)) return true;
                }
            }
            catch
            {
            }
            return false;
        }

        private static int GetUnityInstanceId(object obj)
        {
            if (IsUnityNull(obj)) return 0;
            try
            {
                Type uObj = FindType("UnityEngine.Object");
                if (uObj != null && uObj.IsInstanceOfType(obj))
                {
                    if (!_getInstanceIdChecked)
                    {
                        _getInstanceIdChecked = true;
                        _getInstanceIdMi = uObj.GetMethod("GetInstanceID", BindingFlags.Public | BindingFlags.Instance, null, Type.EmptyTypes, null);
                    }
                    if (_getInstanceIdMi != null)
                    {
                        return Convert.ToInt32(_getInstanceIdMi.Invoke(obj, null));
                    }
                }
            }
            catch
            {
            }
            return obj.GetHashCode();
        }

        private static void DontDestroy(object obj)
        {
            if (IsUnityNull(obj)) return;
            try
            {
                Type uObj = FindType("UnityEngine.Object");
                if (uObj == null) return;
                MethodInfo mi = uObj.GetMethod("DontDestroyOnLoad", BindingFlags.Public | BindingFlags.Static, null, new Type[] { uObj }, null);
                if (mi != null) mi.Invoke(null, new object[] { obj });
            }
            catch
            {
            }
        }

        private static object ToUnityTypeArg(Type clrType, Type expectedParamType)
        {
            if (clrType == null) return null;
            if (expectedParamType == typeof(Type) || expectedParamType.IsAssignableFrom(typeof(Type)))
            {
                return clrType;
            }
            if (!_il2CppTypeChecked)
            {
                _il2CppTypeChecked = true;
                Type il2 = FindType("Il2CppInterop.Runtime.Il2CppType");
                if (il2 != null)
                {
                    _il2CppTypeFrom = il2.GetMethod("From", BindingFlags.Public | BindingFlags.Static, null, new Type[] { typeof(Type) }, null);
                }
            }
            if (_il2CppTypeFrom != null)
            {
                return _il2CppTypeFrom.Invoke(null, new object[] { clrType });
            }
            return clrType;
        }

        private static object ConvertArrayArg(Array managedArray, Type expectedParamType)
        {
            if (managedArray == null) return null;
            if (expectedParamType.IsInstanceOfType(managedArray)) return managedArray;
            try
            {
                MethodInfo op = expectedParamType.GetMethod("op_Implicit", BindingFlags.Public | BindingFlags.Static, null, new Type[] { managedArray.GetType() }, null);
                if (op != null) return op.Invoke(null, new object[] { managedArray });
            }
            catch
            {
            }
            try
            {
                ConstructorInfo ctor = expectedParamType.GetConstructor(new Type[] { managedArray.GetType() });
                if (ctor != null) return ctor.Invoke(new object[] { managedArray });
            }
            catch
            {
            }
            try
            {
                ConstructorInfo lenCtor = expectedParamType.GetConstructor(new Type[] { typeof(long) })
                    ?? expectedParamType.GetConstructor(new Type[] { typeof(int) });
                MethodInfo setItem = expectedParamType.GetMethod("set_Item", BindingFlags.Public | BindingFlags.Instance);
                if (lenCtor != null && setItem != null)
                {
                    ParameterInfo lp = lenCtor.GetParameters()[0];
                    object il2Arr = lenCtor.Invoke(new object[] { lp.ParameterType == typeof(long) ? (object)(long)managedArray.Length : (object)managedArray.Length });
                    ParameterInfo idxP = setItem.GetParameters()[0];
                    for (int i = 0; i < managedArray.Length; i++)
                    {
                        object idxObj = idxP.ParameterType == typeof(long) ? (object)(long)i : (object)i;
                        setItem.Invoke(il2Arr, new object[] { idxObj, managedArray.GetValue(i) });
                    }
                    return il2Arr;
                }
            }
            catch
            {
            }
            return managedArray;
        }

        private static object GetPropOrField(object instance, Type type, string name)
        {
            if (type == null) return null;
            BindingFlags flags = (instance == null ? BindingFlags.Static : BindingFlags.Instance) | BindingFlags.Public | BindingFlags.NonPublic;
            try
            {
                PropertyInfo p = type.GetProperty(name, flags);
                if (p != null && p.CanRead && p.GetIndexParameters().Length == 0)
                {
                    return p.GetValue(instance, null);
                }
            }
            catch
            {
            }
            try
            {
                FieldInfo f = type.GetField(name, flags);
                if (f != null) return f.GetValue(instance);
            }
            catch
            {
            }
            return null;
        }

        private static bool SetPropOrField(object instance, Type type, string name, object value)
        {
            if (type == null) return false;
            BindingFlags flags = (instance == null ? BindingFlags.Static : BindingFlags.Instance) | BindingFlags.Public | BindingFlags.NonPublic;
            try
            {
                PropertyInfo p = type.GetProperty(name, flags);
                if (p != null && p.CanWrite && p.GetIndexParameters().Length == 0)
                {
                    object coerced = CoerceValue(value, p.PropertyType);
                    p.SetValue(instance, coerced, null);
                    return true;
                }
            }
            catch
            {
            }
            try
            {
                FieldInfo f = type.GetField(name, flags);
                if (f != null)
                {
                    object coerced = CoerceValue(value, f.FieldType);
                    f.SetValue(instance, coerced);
                    return true;
                }
            }
            catch
            {
            }
            return false;
        }

        private static Type GetMemberValueType(Type type, string name, bool isStatic)
        {
            if (type == null) return null;
            BindingFlags flags = (isStatic ? BindingFlags.Static : BindingFlags.Instance) | BindingFlags.Public | BindingFlags.NonPublic;
            try
            {
                PropertyInfo p = type.GetProperty(name, flags);
                if (p != null && p.GetIndexParameters().Length == 0) return p.PropertyType;
            }
            catch
            {
            }
            try
            {
                FieldInfo f = type.GetField(name, flags);
                if (f != null) return f.FieldType;
            }
            catch
            {
            }
            return null;
        }

        private static object CoerceValue(object value, Type targetType)
        {
            if (value == null) return null;
            if (targetType.IsInstanceOfType(value)) return value;
            if (targetType.IsEnum)
            {
                return Enum.ToObject(targetType, Convert.ToInt32(value));
            }
            if (targetType == typeof(float)) return Convert.ToSingle(value);
            if (targetType == typeof(int)) return Convert.ToInt32(value);
            if (targetType == typeof(uint)) return Convert.ToUInt32(value);
            if (targetType == typeof(bool)) return Convert.ToBoolean(value);
            if (value is Array)
            {
                return ConvertArrayArg((Array)value, targetType);
            }
            return value;
        }

        private static List<object> SnapshotList(object listObj)
        {
            List<object> result = new List<object>();
            if (listObj == null) return result;
            Array arr = listObj as Array;
            if (arr != null)
            {
                for (int i = 0; i < arr.Length; i++) result.Add(arr.GetValue(i));
                return result;
            }
            Type t = listObj.GetType();
            try
            {
                PropertyInfo countProp = t.GetProperty("Count", BindingFlags.Public | BindingFlags.Instance)
                    ?? t.GetProperty("Length", BindingFlags.Public | BindingFlags.Instance);
                MethodInfo getItem = t.GetMethod("get_Item", BindingFlags.Public | BindingFlags.Instance, null, new Type[] { typeof(int) }, null);
                if (countProp != null && getItem != null)
                {
                    int n = Convert.ToInt32(countProp.GetValue(listObj, null));
                    for (int i = 0; i < n; i++)
                    {
                        result.Add(getItem.Invoke(listObj, new object[] { i }));
                    }
                    return result;
                }
            }
            catch
            {
            }
            IEnumerable en = listObj as IEnumerable;
            if (en != null)
            {
                foreach (object item in en) result.Add(item);
            }
            return result;
        }

        private static bool ListContainsUnityObj(object listObj, object target)
        {
            if (listObj == null || IsUnityNull(target)) return false;
            int targetId = GetUnityInstanceId(target);
            List<object> snap = SnapshotList(listObj);
            for (int i = 0; i < snap.Count; i++)
            {
                object cur = snap[i];
                if (IsUnityNull(cur)) continue;
                if (object.ReferenceEquals(cur, target) || cur.Equals(target)) return true;
                if (targetId != 0 && GetUnityInstanceId(cur) == targetId) return true;
            }
            return false;
        }

        private static bool ListInsertItem(object listObj, int index, object item)
        {
            if (listObj == null || IsUnityNull(item)) return false;
            if (ListContainsUnityObj(listObj, item)) return false;
            try
            {
                MethodInfo insMi = listObj.GetType().GetMethod("Insert", BindingFlags.Public | BindingFlags.Instance);
                if (insMi != null)
                {
                    insMi.Invoke(listObj, new object[] { index, item });
                    return true;
                }
            }
            catch
            {
            }
            return ListAddItem(listObj, item);
        }

        private static bool ListAddItem(object listObj, object item)
        {
            if (listObj == null || IsUnityNull(item)) return false;
            if (ListContainsUnityObj(listObj, item)) return false;
            try
            {
                MethodInfo addMi = listObj.GetType().GetMethod("Add", BindingFlags.Public | BindingFlags.Instance);
                if (addMi != null)
                {
                    addMi.Invoke(listObj, new object[] { item });
                    return true;
                }
            }
            catch
            {
            }
            return false;
        }

        private static List<object> FindAllLoadedObjects(Type targetType)
        {
            List<object> empty = new List<object>();
            if (targetType == null) return empty;
            try
            {
                Type resType = FindType("UnityEngine.Resources");
                if (resType != null)
                {
                    MethodInfo[] methods = resType.GetMethods(BindingFlags.Public | BindingFlags.Static);
                    for (int i = 0; i < methods.Length; i++)
                    {
                        MethodInfo m = methods[i];
                        if (m.Name != "FindObjectsOfTypeAll" || m.IsGenericMethod) continue;
                        ParameterInfo[] ps = m.GetParameters();
                        if (ps.Length != 1) continue;
                        object typeArg = ToUnityTypeArg(targetType, ps[0].ParameterType);
                        object raw = m.Invoke(null, new object[] { typeArg });
                        return SnapshotList(raw);
                    }
                }
            }
            catch
            {
            }
            return empty;
        }

        private static List<object> FindSceneObjects(Type targetType)
        {
            List<object> empty = new List<object>();
            if (targetType == null) return empty;
            try
            {
                Type uObj = FindType("UnityEngine.Object");
                if (uObj != null)
                {
                    MethodInfo[] methods = uObj.GetMethods(BindingFlags.Public | BindingFlags.Static);
                    // Unity 6 (6000.x) preferred API: Object.FindObjectsByType(Type, FindObjectsSortMode)
                    for (int i = 0; i < methods.Length; i++)
                    {
                        MethodInfo m = methods[i];
                        if (m.Name != "FindObjectsByType" || m.IsGenericMethod) continue;
                        ParameterInfo[] ps = m.GetParameters();
                        if (ps.Length == 2 && ps[1].ParameterType.IsEnum)
                        {
                            object typeArg = ToUnityTypeArg(targetType, ps[0].ParameterType);
                            object sortMode = CoerceValue(0, ps[1].ParameterType); // FindObjectsSortMode.None == 0
                            object raw = m.Invoke(null, new object[] { typeArg, sortMode });
                            return SnapshotList(raw);
                        }
                    }
                    // Classic Unity 5.x - 2022.x API: Object.FindObjectsOfType(Type)
                    for (int i = 0; i < methods.Length; i++)
                    {
                        MethodInfo m = methods[i];
                        if (m.Name != "FindObjectsOfType" || m.IsGenericMethod) continue;
                        ParameterInfo[] ps = m.GetParameters();
                        if (ps.Length != 1) continue;
                        object typeArg = ToUnityTypeArg(targetType, ps[0].ParameterType);
                        object raw = m.Invoke(null, new object[] { typeArg });
                        return SnapshotList(raw);
                    }
                    // Stripped fallback: Object.FindObjectsOfType(Type, bool includeInactive)
                    for (int i = 0; i < methods.Length; i++)
                    {
                        MethodInfo m = methods[i];
                        if (m.Name != "FindObjectsOfType" || m.IsGenericMethod) continue;
                        ParameterInfo[] ps = m.GetParameters();
                        if (ps.Length == 2 && ps[1].ParameterType == typeof(bool))
                        {
                            object typeArg = ToUnityTypeArg(targetType, ps[0].ParameterType);
                            object raw = m.Invoke(null, new object[] { typeArg, false });
                            return SnapshotList(raw);
                        }
                    }
                }
            }
            catch
            {
            }
            return empty;
        }

        private static bool IsOwnedByInputField(object component)
        {
            if (IsUnityNull(component)) return false;
            try
            {
                Type compType = component.GetType();
                MethodInfo getParent = null;
                MethodInfo[] ms = compType.GetMethods(BindingFlags.Public | BindingFlags.Instance);
                for (int i = 0; i < ms.Length; i++)
                {
                    MethodInfo m = ms[i];
                    if (m.Name == "GetComponentInParent" && !m.IsGenericMethod && m.GetParameters().Length == 1)
                    {
                        Type p0 = m.GetParameters()[0].ParameterType;
                        if (p0 == typeof(Type) || p0.Name == "Type")
                        {
                            getParent = m;
                            break;
                        }
                    }
                }
                if (getParent == null) return false;
                Type paramType = getParent.GetParameters()[0].ParameterType;
                Type uguiInput = FindType("UnityEngine.UI.InputField");
                if (uguiInput != null)
                {
                    object parentInput = getParent.Invoke(component, new object[] { ToUnityTypeArg(uguiInput, paramType) });
                    if (!IsUnityNull(parentInput)) return true;
                }
                Type tmpInput = FindType("TMPro.TMP_InputField");
                if (tmpInput != null)
                {
                    object parentTmpInput = getParent.Invoke(component, new object[] { ToUnityTypeArg(tmpInput, paramType) });
                    if (!IsUnityNull(parentTmpInput)) return true;
                }
            }
            catch
            {
            }
            return false;
        }

        private static char FindFirstCjkChar(string text)
        {
            if (string.IsNullOrEmpty(text)) return '\0';
            for (int i = 0; i < text.Length; i++)
            {
                char c = text[i];
                if ((c >= 0x4E00 && c <= 0x9FFF) || (c >= 0x3400 && c <= 0x4DBF) || (c >= 0x3000 && c <= 0x303F) || (c >= 0xFF00 && c <= 0xFFEF))
                {
                    return c;
                }
            }
            return '\0';
        }

        // ── Real CJK Glyph Verification (Never fooled by Latin/Icon fallbacks!) ──

        private static bool HasCjkGlyphs(object fontAsset)
        {
            if (IsUnityNull(fontAsset)) return false;
            Type t = fontAsset.GetType();
            int hits = 0;

            object clt = GetPropOrField(fontAsset, t, "characterLookupTable") ?? GetPropOrField(fontAsset, t, "m_CharacterLookupDictionary");
            if (clt != null)
            {
                MethodInfo containsKey = clt.GetType().GetMethod("ContainsKey", BindingFlags.Public | BindingFlags.Instance);
                if (containsKey != null)
                {
                    Type kt = containsKey.GetParameters()[0].ParameterType;
                    for (int i = 0; i < CjkProbeCodepoints.Length; i++)
                    {
                        try
                        {
                            object k = kt == typeof(uint) ? (object)CjkProbeCodepoints[i] : (object)(int)CjkProbeCodepoints[i];
                            if ((bool)containsKey.Invoke(clt, new object[] { k })) hits++;
                        }
                        catch
                        {
                        }
                    }
                    if (hits >= 2) return true;
                }
            }

            object cd = GetPropOrField(fontAsset, t, "characterDictionary") ?? GetPropOrField(fontAsset, t, "m_characterDictionary");
            if (cd != null)
            {
                MethodInfo containsKey = cd.GetType().GetMethod("ContainsKey", BindingFlags.Public | BindingFlags.Instance);
                if (containsKey != null)
                {
                    Type kt = containsKey.GetParameters()[0].ParameterType;
                    hits = 0;
                    for (int i = 0; i < CjkProbeCodepoints.Length; i++)
                    {
                        try
                        {
                            object k = kt == typeof(uint) ? (object)CjkProbeCodepoints[i] : (object)(int)CjkProbeCodepoints[i];
                            if ((bool)containsKey.Invoke(cd, new object[] { k })) hits++;
                        }
                        catch
                        {
                        }
                    }
                    if (hits >= 2) return true;
                }
            }

            try
            {
                MethodInfo[] ms = t.GetMethods(BindingFlags.Public | BindingFlags.Instance);
                for (int mIdx = 0; mIdx < ms.Length; mIdx++)
                {
                    MethodInfo m = ms[mIdx];
                    if (m.Name != "HasCharacter") continue;
                    ParameterInfo[] ps = m.GetParameters();
                    if (ps.Length == 3 && ps[0].ParameterType == typeof(char) && ps[1].ParameterType == typeof(bool) && ps[2].ParameterType == typeof(bool))
                    {
                        hits = 0;
                        for (int i = 0; i < CjkProbeCodepoints.Length; i++)
                        {
                            if ((bool)m.Invoke(fontAsset, new object[] { (char)CjkProbeCodepoints[i], false, false })) hits++;
                        }
                        if (hits >= 2) return true;
                        break;
                    }
                    if (ps.Length == 1 && ps[0].ParameterType == typeof(char))
                    {
                        hits = 0;
                        for (int i = 0; i < CjkProbeCodepoints.Length; i++)
                        {
                            if ((bool)m.Invoke(fontAsset, new object[] { (char)CjkProbeCodepoints[i] })) hits++;
                        }
                        if (hits >= 2) return true;
                        break;
                    }
                }
            }
            catch
            {
            }

            return false;
        }

        // ── TextMeshPro 4-Layer Unbreakable Fallback Guard ──────────────────

        private static void GuardTextMeshPro(bool forceRefreshMeshes)
        {
            Type tmpFontType = FindType("TMPro.TMP_FontAsset");
            if (tmpFontType == null) return;
            Type tmpSettingsType = FindType("TMPro.TMP_Settings");
            Type fontType = FindType("UnityEngine.Font");

            object liveShader = FindLiveTmpShader(tmpSettingsType, tmpFontType);
            object fallbackList = GetOrInitTmpSettingsFallbackList(tmpSettingsType);

            // Layer 1: Heal shaders & verify whether an existing fallback ALREADY genuinely provides CJK glyphs
            int bestExistingCjkGlyphCount = 0;
            bool hasExistingCjkFallback = false;
            if (fallbackList != null)
            {
                List<object> existing = SnapshotList(fallbackList);
                for (int i = 0; i < existing.Count; i++)
                {
                    object f = existing[i];
                    if (IsUnityNull(f)) continue;
                    HealTmpMaterialShader(f, liveShader, false);
                    object fat = GetPropOrField(f, f.GetType(), "fontAssetType");
                    if (fat != null)
                    {
                        try { if (Convert.ToInt32(fat) == 0 && GetTmpGlyphCount(f) > 0) SetPropOrField(f, f.GetType(), "fontAssetType", 1); } catch { }
                    }
                    if (HasCjkGlyphs(f))
                    {
                        hasExistingCjkFallback = true;
                        int gc = GetTmpGlyphCount(f);
                        if (gc > bestExistingCjkGlyphCount) bestExistingCjkGlyphCount = gc;
                    }
                }
            }

            bool addedAny = false;

            // Layer 2: Dynamic multi-atlas TTF + OS CJK fallback (100% Unicode coverage, bounded retries!)
            if (_config.EnableDynamicTmp && !_dynamicSucceeded && _dynamicAttempts < 5 && HasCreateFontAsset(tmpFontType))
            {
                if (!IsUnityNull(liveShader) || fallbackList != null || _dynamicAttempts >= 2)
                {
                    _dynamicAttempts++;
                    string ttfPath = _config.ResolvePath(_config.FontTtf);
                    if (!string.IsNullOrEmpty(ttfPath) && File.Exists(ttfPath))
                    {
                        object dynChosen = CreateDynamicTmpFromFile(tmpFontType, fontType, ttfPath, liveShader);
                        if (!IsUnityNull(dynChosen))
                        {
                            ManagedTmpFallbacks.Add(dynChosen);
                            _dynamicSucceeded = true;
                            SafeInfo("Layer 2a Dynamic TTF TMP fallback ready: " + Path.GetFileName(ttfPath));
                        }
                    }

                    object dynOs = CreateDynamicTmpOsFallback(tmpFontType, fontType, liveShader);
                    if (!IsUnityNull(dynOs))
                    {
                        ManagedTmpFallbacks.Add(dynOs);
                        _dynamicSucceeded = true;
                        SafeInfo("Layer 2b Dynamic OS CJK TMP fallback ready.");
                    }
                }
            }

            // Layer 3: Direct AssetBundle.LoadFromFile fallback if XUnity & Layer 2 didn't yield a CJK fallback
            bool haveAnyCjk = hasExistingCjkFallback || ManagedTmpFallbacks.Count > 0;
            if (!haveAnyCjk && !_bundleSucceeded && _bundleAttempts < 4 && !string.IsNullOrEmpty(_config.FallbackBundle))
            {
                if (!IsUnityNull(liveShader) || fallbackList != null || _bundleAttempts >= 2)
                {
                    _bundleAttempts++;
                    string bPath = _config.ResolvePath(_config.FallbackBundle);
                    if (!string.IsNullOrEmpty(bPath) && File.Exists(bPath))
                    {
                        object bFont = LoadTmpFontFromAssetBundle(tmpFontType, bPath, liveShader);
                        if (!IsUnityNull(bFont))
                        {
                            ManagedTmpFallbacks.Add(bFont);
                            _bundleSucceeded = true;
                            haveAnyCjk = true;
                            SafeInfo("Layer 3 Direct AssetBundle TMP fallback ready: " + Path.GetFileName(bPath) + " (" + GetTmpGlyphCount(bFont) + " glyphs)");
                        }
                    }
                }
            }

            // Layer 4: Engine-version-agnostic in-memory SDF pack builder (supports BOTH Legacy TMP 1.x AND Modern TMP 1.1.0!)
            if (_config.EnableLegacySdf && !haveAnyCjk && !_sdfPackSucceeded && _sdfPackAttempts < 4)
            {
                if (!IsUnityNull(liveShader) || _sdfPackAttempts >= 2)
                {
                    _sdfPackAttempts++;
                    string sdfPath = _config.ResolvePath(_config.LegacySdf);
                    if (!string.IsNullOrEmpty(sdfPath) && File.Exists(sdfPath))
                    {
                        object memFont = CreateTmpFromSdfPack(tmpFontType, sdfPath, liveShader);
                        if (!IsUnityNull(memFont))
                        {
                            ManagedTmpFallbacks.Add(memFont);
                            _sdfPackSucceeded = true;
                            haveAnyCjk = true;
                            SafeInfo("Layer 4 In-Memory SDF TMP fallback ready (" + GetTmpGlyphCount(memFont) + " glyphs).");
                        }
                    }
                }
            }

            // Stage D: Register ALL managed CJK fallbacks into BOTH TMP_Settings.fallbackFontAssets AND every loaded TMP_FontAsset!
            if (ManagedTmpFallbacks.Count > 0)
            {
                bool preferFront = bestExistingCjkGlyphCount < 1000;
                if (fallbackList != null)
                {
                    for (int i = 0; i < ManagedTmpFallbacks.Count; i++)
                    {
                        object mf = ManagedTmpFallbacks[i];
                        if (IsUnityNull(mf)) continue;
                        HealTmpMaterialShader(mf, liveShader, false);
                        bool inserted = (preferFront && i == 0)
                            ? ListInsertItem(fallbackList, 0, mf)
                            : ListAddItem(fallbackList, mf);
                        if (inserted) addedAny = true;
                    }
                }

                List<object> allFonts = FindAllLoadedObjects(tmpFontType);
                for (int i = 0; i < allFonts.Count; i++)
                {
                    object gameFont = allFonts[i];
                    if (IsUnityNull(gameFont) || IsManagedTmpFont(gameFont)) continue;
                    int fid = GetUnityInstanceId(gameFont);
                    if (fid != 0 && PatchedFontIds.ContainsKey(fid)) continue;

                    object perList = GetOrInitPerFontFallbackList(gameFont);
                    if (perList != null)
                    {
                        bool anyHere = false;
                        for (int j = 0; j < ManagedTmpFallbacks.Count; j++)
                        {
                            object mf = ManagedTmpFallbacks[j];
                            if (IsUnityNull(mf)) continue;
                            if (ListAddItem(perList, mf))
                            {
                                addedAny = true;
                                anyHere = true;
                            }
                        }
                        if (fid != 0 && (anyHere || ListContainsUnityObj(perList, ManagedTmpFallbacks[0])))
                        {
                            PatchedFontIds[fid] = true;
                        }
                    }
                }
            }

            IsTmpHealthy = hasExistingCjkFallback || ManagedTmpFallbacks.Count > 0;

            if (addedAny || (forceRefreshMeshes && IsTmpHealthy))
            {
                RefreshActiveTmpTexts();
            }

            if (IsTmpHealthy && !_loggedTmpSummary)
            {
                _loggedTmpSummary = true;
                int finalCount = fallbackList != null ? SnapshotList(fallbackList).Count : ManagedTmpFallbacks.Count;
                SafeInfo(
                    "TMP guard active: globalFallbacks=" + finalCount
                    + ", managedFallbacks=" + ManagedTmpFallbacks.Count
                    + ", patchedGameFonts=" + PatchedFontIds.Count
                    + ", existingCjk=" + hasExistingCjkFallback
                    + ", dynamic=" + _dynamicSucceeded
                    + ", directBundle=" + _bundleSucceeded
                    + ", inMemorySdf=" + _sdfPackSucceeded
                );
            }
            else if (!IsTmpHealthy && !_loggedTmpDiagWarn && (_dynamicAttempts >= 3 || _bundleAttempts >= 3 || _sdfPackAttempts >= 3))
            {
                _loggedTmpDiagWarn = true;
                SafeWarn(
                    "TMP guard still waiting for a valid CJK fallback: liveShader=" + (!IsUnityNull(liveShader))
                    + ", fallbackList=" + (fallbackList != null)
                    + ", dynAttempts=" + _dynamicAttempts
                    + ", bundleAttempts=" + _bundleAttempts
                    + ", sdfAttempts=" + _sdfPackAttempts
                );
            }
        }

        private static bool IsManagedTmpFont(object fontAsset)
        {
            int fid = GetUnityInstanceId(fontAsset);
            for (int i = 0; i < ManagedTmpFallbacks.Count; i++)
            {
                object mf = ManagedTmpFallbacks[i];
                if (object.ReferenceEquals(mf, fontAsset) || mf.Equals(fontAsset)) return true;
                if (fid != 0 && GetUnityInstanceId(mf) == fid) return true;
            }
            return false;
        }

        private static object GetOrInitTmpSettingsFallbackList(Type tmpSettingsType)
        {
            if (tmpSettingsType == null) return null;
            try
            {
                object inst = GetPropOrField(null, tmpSettingsType, "instance");
                if (IsUnityNull(inst)) return null;
                object list = GetPropOrField(null, tmpSettingsType, "fallbackFontAssets")
                    ?? GetPropOrField(inst, tmpSettingsType, "m_fallbackFontAssets");
                if (list != null) return list;

                Type listType = GetMemberValueType(tmpSettingsType, "m_fallbackFontAssets", false)
                    ?? GetMemberValueType(tmpSettingsType, "fallbackFontAssets", true);
                if (listType != null)
                {
                    object created = Activator.CreateInstance(listType);
                    if (SetPropOrField(inst, tmpSettingsType, "m_fallbackFontAssets", created))
                    {
                        return created;
                    }
                }
            }
            catch
            {
            }
            return null;
        }

        private static object GetOrInitPerFontFallbackList(object fontAsset)
        {
            if (IsUnityNull(fontAsset)) return null;
            Type t = fontAsset.GetType();
            string[] names = new string[] { "fallbackFontAssetTable", "m_FallbackFontAssetTable", "fallbackFontAssets" };
            for (int i = 0; i < names.Length; i++)
            {
                object list = GetPropOrField(fontAsset, t, names[i]);
                if (list != null) return list;
            }
            for (int i = 0; i < names.Length; i++)
            {
                try
                {
                    Type listType = GetMemberValueType(t, names[i], false);
                    if (listType != null)
                    {
                        object created = Activator.CreateInstance(listType);
                        if (SetPropOrField(fontAsset, t, names[i], created))
                        {
                            return created;
                        }
                    }
                }
                catch
                {
                }
            }
            return null;
        }

        private static object FindLiveTmpShader(Type tmpSettingsType, Type tmpFontType)
        {
            if (!IsUnityNull(_cachedLiveShader) && IsShaderSupported(_cachedLiveShader))
            {
                return _cachedLiveShader;
            }
            try
            {
                if (tmpSettingsType != null)
                {
                    object defFont = GetPropOrField(null, tmpSettingsType, "defaultFontAsset");
                    object sh = ExtractSupportedShaderFromFont(defFont);
                    if (!IsUnityNull(sh))
                    {
                        _cachedLiveShader = sh;
                        return sh;
                    }
                }
            }
            catch
            {
            }

            try
            {
                List<object> loaded = FindAllLoadedObjects(tmpFontType);
                for (int i = 0; i < loaded.Count; i++)
                {
                    if (IsManagedTmpFont(loaded[i])) continue;
                    object sh = ExtractSupportedShaderFromFont(loaded[i]);
                    if (!IsUnityNull(sh))
                    {
                        _cachedLiveShader = sh;
                        return sh;
                    }
                }
            }
            catch
            {
            }

            // Also inspect live TMP_Text components in the active scene (handles URP/HDRP or custom TMP shaders)
            try
            {
                Type tmpTextType = FindType("TMPro.TMP_Text");
                if (tmpTextType != null)
                {
                    List<object> texts = FindSceneObjects(tmpTextType);
                    int scanMax = texts.Count > 32 ? 32 : texts.Count;
                    for (int i = 0; i < scanMax; i++)
                    {
                        object txt = texts[i];
                        if (IsUnityNull(txt)) continue;
                        object mat = GetPropOrField(txt, tmpTextType, "fontSharedMaterial")
                            ?? GetPropOrField(txt, tmpTextType, "fontMaterial");
                        if (IsUnityNull(mat)) continue;
                        object sh = GetPropOrField(mat, mat.GetType(), "shader");
                        if (IsShaderSupported(sh))
                        {
                            _cachedLiveShader = sh;
                            return sh;
                        }
                    }
                }
            }
            catch
            {
            }

            Type shaderType = FindType("UnityEngine.Shader");
            if (shaderType != null)
            {
                MethodInfo findMi = shaderType.GetMethod("Find", BindingFlags.Public | BindingFlags.Static, null, new Type[] { typeof(string) }, null);
                if (findMi != null)
                {
                    string[] names = new string[]
                    {
                        "TextMeshPro/Mobile/Distance Field",
                        "TextMeshPro/Distance Field",
                        "TextMeshPro/Mobile/Distance Field Overlay"
                    };
                    for (int i = 0; i < names.Length; i++)
                    {
                        try
                        {
                            object sh = findMi.Invoke(null, new object[] { names[i] });
                            if (IsShaderSupported(sh))
                            {
                                _cachedLiveShader = sh;
                                return sh;
                            }
                        }
                        catch
                        {
                        }
                    }
                }
            }
            return null;
        }

        private static object ExtractSupportedShaderFromFont(object fontAsset)
        {
            if (IsUnityNull(fontAsset)) return null;
            object mat = GetPropOrField(fontAsset, fontAsset.GetType(), "material");
            if (IsUnityNull(mat)) return null;
            object sh = GetPropOrField(mat, mat.GetType(), "shader");
            if (IsShaderSupported(sh)) return sh;
            return null;
        }

        private static bool IsShaderSupported(object shader)
        {
            if (IsUnityNull(shader)) return false;
            try
            {
                object nameObj = GetPropOrField(shader, shader.GetType(), "name");
                string nm = nameObj as string ?? "";
                if (nm.IndexOf("InternalErrorShader", StringComparison.OrdinalIgnoreCase) >= 0) return false;
                object sup = GetPropOrField(shader, shader.GetType(), "isSupported");
                if (sup is bool) return (bool)sup;
                return true;
            }
            catch
            {
                return false;
            }
        }

        private static void HealTmpMaterialShader(object fontAsset, object liveShader, bool forceUseLiveShader)
        {
            if (IsUnityNull(fontAsset) || IsUnityNull(liveShader)) return;
            try
            {
                Type ft = fontAsset.GetType();
                object mat = GetPropOrField(fontAsset, ft, "material");
                object tex = GetPropOrField(fontAsset, ft, "atlasTexture") ?? GetPropOrField(fontAsset, ft, "atlas");
                if (IsUnityNull(tex))
                {
                    List<object> atList = SnapshotList(GetPropOrField(fontAsset, ft, "atlasTextures"));
                    if (atList.Count > 0 && !IsUnityNull(atList[0])) tex = atList[0];
                }

                if (IsUnityNull(mat))
                {
                    Type matType = FindType("UnityEngine.Material");
                    Type shaderType = FindType("UnityEngine.Shader");
                    if (matType != null && shaderType != null)
                    {
                        ConstructorInfo mc = matType.GetConstructor(new Type[] { shaderType });
                        if (mc != null)
                        {
                            mat = mc.Invoke(new object[] { liveShader });
                            SetPropOrField(fontAsset, ft, "material", mat);
                            DontDestroy(mat);
                            SafeInfo("Reconstructed missing TMP material using game's live TMP shader.");
                        }
                    }
                }
                if (IsUnityNull(mat)) return;

                Type mt = mat.GetType();
                object curShader = GetPropOrField(mat, mt, "shader");
                int matId = GetUnityInstanceId(mat);
                bool needsSwap = forceUseLiveShader || !IsShaderSupported(curShader);
                if (needsSwap && (matId == 0 || !HealedShaderIds.ContainsKey(matId)))
                {
                    SetPropOrField(mat, mt, "shader", liveShader);
                    if (matId != 0) HealedShaderIds[matId] = true;
                    SafeInfo("Healed TMP fallback material shader to game's live TMP shader.");
                }

                if (!IsUnityNull(tex))
                {
                    Type texBase = FindType("UnityEngine.Texture");
                    MethodInfo getTex = mt.GetMethod("GetTexture", BindingFlags.Public | BindingFlags.Instance, null, new Type[] { typeof(string) }, null);
                    MethodInfo setTex = texBase != null
                        ? mt.GetMethod("SetTexture", BindingFlags.Public | BindingFlags.Instance, null, new Type[] { typeof(string), texBase }, null)
                        : null;
                    if (setTex != null)
                    {
                        object curTex = getTex != null ? getTex.Invoke(mat, new object[] { "_MainTex" }) : null;
                        if (IsUnityNull(curTex))
                        {
                            setTex.Invoke(mat, new object[] { "_MainTex", tex });
                        }
                    }
                }
            }
            catch
            {
            }
        }

        private static int GetTmpGlyphCount(object fontAsset)
        {
            if (IsUnityNull(fontAsset)) return 0;
            Type t = fontAsset.GetType();
            object ct = GetPropOrField(fontAsset, t, "characterTable");
            if (ct != null)
            {
                int n = SnapshotList(ct).Count;
                if (n > 0) return n;
            }
            object gl = GetPropOrField(fontAsset, t, "m_glyphInfoList");
            if (gl != null)
            {
                int n = SnapshotList(gl).Count;
                if (n > 0) return n;
            }
            object cd = GetPropOrField(fontAsset, t, "characterDictionary");
            if (cd != null)
            {
                object cnt = GetPropOrField(cd, cd.GetType(), "Count");
                if (cnt != null)
                {
                    try { return Convert.ToInt32(cnt); } catch { }
                }
            }
            return 0;
        }

        private static bool HasCreateFontAsset(Type tmpFontType)
        {
            if (tmpFontType == null) return false;
            MethodInfo[] ms = tmpFontType.GetMethods(BindingFlags.Public | BindingFlags.Static);
            for (int i = 0; i < ms.Length; i++)
            {
                if (ms[i].Name == "CreateFontAsset") return true;
            }
            return false;
        }

        // ── Layer 2: Universal Dynamic Multi-Atlas TMP Font Builder ─────────

        private static object InvokeCreateFontAssetWithFont(Type tmpFontType, Type fontType, object srcFont)
        {
            if (tmpFontType == null || fontType == null || IsUnityNull(srcFont)) return null;
            MethodInfo[] methods = tmpFontType.GetMethods(BindingFlags.Public | BindingFlags.Static);
            int[] preferredArities = new int[] { 9, 8, 7, 1 };
            for (int a = 0; a < preferredArities.Length; a++)
            {
                int want = preferredArities[a];
                for (int i = 0; i < methods.Length; i++)
                {
                    MethodInfo m = methods[i];
                    if (m.Name != "CreateFontAsset") continue;
                    ParameterInfo[] ps = m.GetParameters();
                    if (ps.Length != want || !ps[0].ParameterType.IsAssignableFrom(fontType)) continue;
                    object[] args = BuildDynamicCreateArgs(ps, srcFont, false);
                    if (args == null) continue;
                    try
                    {
                        object created = m.Invoke(null, args);
                        if (!IsUnityNull(created)) return created;
                    }
                    catch
                    {
                    }
                }
            }
            return null;
        }

        private static object InvokeCreateFontAssetWithFilePath(Type tmpFontType, string filePath)
        {
            if (tmpFontType == null || string.IsNullOrEmpty(filePath) || !File.Exists(filePath)) return null;
            MethodInfo[] methods = tmpFontType.GetMethods(BindingFlags.Public | BindingFlags.Static);
            int[] preferredArities = new int[] { 9, 8, 7 };
            for (int a = 0; a < preferredArities.Length; a++)
            {
                int want = preferredArities[a];
                for (int i = 0; i < methods.Length; i++)
                {
                    MethodInfo m = methods[i];
                    if (m.Name != "CreateFontAsset") continue;
                    ParameterInfo[] ps = m.GetParameters();
                    if (ps.Length != want || ps[0].ParameterType != typeof(string) || ps[1].ParameterType != typeof(int)) continue;
                    object[] args = BuildDynamicCreateArgs(ps, filePath, true);
                    if (args == null) continue;
                    try
                    {
                        object created = m.Invoke(null, args);
                        if (!IsUnityNull(created)) return created;
                    }
                    catch
                    {
                    }
                }
            }
            return null;
        }

        private static object[] BuildDynamicCreateArgs(ParameterInfo[] ps, object firstArg, bool hasFaceIndexAt1)
        {
            object[] args = new object[ps.Length];
            args[0] = firstArg;
            if (ps.Length == 1) return args;

            int intOrdinal = 0;
            for (int i = 1; i < ps.Length; i++)
            {
                Type pt = ps[i].ParameterType;
                string pname = (ps[i].Name ?? "").ToLowerInvariant();
                if (pt == typeof(bool))
                {
                    args[i] = true;
                }
                else if (pt.IsEnum)
                {
                    string ename = pt.Name.ToLowerInvariant();
                    if (ename.IndexOf("rendermode", StringComparison.Ordinal) >= 0)
                    {
                        args[i] = CoerceValue(4165, pt); // GlyphRenderMode.SDFAA
                    }
                    else if (ename.IndexOf("population", StringComparison.Ordinal) >= 0)
                    {
                        args[i] = CoerceValue(1, pt); // AtlasPopulationMode.Dynamic
                    }
                    else
                    {
                        args[i] = CoerceValue(0, pt);
                    }
                }
                else if (pt == typeof(int))
                {
                    if (pname.IndexOf("face", StringComparison.Ordinal) >= 0 || (hasFaceIndexAt1 && i == 1))
                    {
                        args[i] = 0;
                    }
                    else if (pname.IndexOf("pad", StringComparison.Ordinal) >= 0)
                    {
                        args[i] = 5;
                    }
                    else if (pname.IndexOf("width", StringComparison.Ordinal) >= 0 || pname.IndexOf("height", StringComparison.Ordinal) >= 0)
                    {
                        args[i] = 1024;
                    }
                    else if (pname.IndexOf("size", StringComparison.Ordinal) >= 0 || pname.IndexOf("point", StringComparison.Ordinal) >= 0)
                    {
                        args[i] = 44;
                    }
                    else
                    {
                        int idx = hasFaceIndexAt1 ? (intOrdinal - 1) : intOrdinal;
                        if (hasFaceIndexAt1 && intOrdinal == 0) args[i] = 0;
                        else if (idx == 0) args[i] = 44;
                        else if (idx == 1) args[i] = 5;
                        else args[i] = 1024;
                    }
                    intOrdinal++;
                }
                else
                {
                    return null;
                }
            }
            return args;
        }

        private static object CreateDynamicTmpFromFile(Type tmpFontType, Type fontType, string filePath, object liveShader)
        {
            if (tmpFontType == null || string.IsNullOrEmpty(filePath) || !File.Exists(filePath)) return null;
            object created = null;
            object srcFont = null;

            created = InvokeCreateFontAssetWithFilePath(tmpFontType, filePath);

            if (IsUnityNull(created) && fontType != null)
            {
                srcFont = CreateUnityFontFromSpecificFile(fontType, filePath);
                if (!IsUnityNull(srcFont))
                {
                    created = InvokeCreateFontAssetWithFont(tmpFontType, fontType, srcFont);
                }
            }

            if (IsUnityNull(created)) return null;

            ConfigureDynamicTmp(created, srcFont, "UL10nForge_Dyn_" + Path.GetFileNameWithoutExtension(filePath), liveShader);
            if (!SmokeTestDynamicTmp(created))
            {
                SafeWarn("Dynamic TMP font failed CJK smoke test for: " + Path.GetFileName(filePath));
                return null;
            }
            return created;
        }

        private static object CreateDynamicTmpOsFallback(Type tmpFontType, Type fontType, object liveShader)
        {
            string[] osPaths = FindWindowsCjkFontFiles(fontType);
            for (int i = 0; i < osPaths.Length; i++)
            {
                object f = CreateDynamicTmpFromFile(tmpFontType, fontType, osPaths[i], liveShader);
                if (!IsUnityNull(f)) return f;
            }

            if (fontType != null)
            {
                // IL2CPP-safe OS Font creation (array overload -> Internal_CreateDynamicFont -> single-string overload)
                try
                {
                    object osFont = CreateUnityFontFromOsArray(fontType, 44);
                    if (!IsUnityNull(osFont))
                    {
                        object created = InvokeCreateFontAssetWithFont(tmpFontType, fontType, osFont);
                        if (!IsUnityNull(created))
                        {
                            ConfigureDynamicTmp(created, osFont, "UL10nForge_OSFont_Multi", liveShader);
                            if (SmokeTestDynamicTmp(created)) return created;
                        }
                    }
                }
                catch
                {
                }
            }

            try
            {
                MethodInfo m = tmpFontType.GetMethod("CreateFontAsset", BindingFlags.Public | BindingFlags.Static, null, new Type[] { typeof(string), typeof(string), typeof(int) }, null);
                if (m != null)
                {
                    string[] families = BuildPreferredOsFontFamilies();
                    for (int i = 0; i < families.Length; i++)
                    {
                        if (string.IsNullOrEmpty(families[i])) continue;
                        try
                        {
                            object f = m.Invoke(null, new object[] { families[i], "", 44 });
                            if (!IsUnityNull(f))
                            {
                                ConfigureDynamicTmp(f, null, "UL10nForge_OS_" + families[i], liveShader);
                                if (SmokeTestDynamicTmp(f)) return f;
                            }
                        }
                        catch
                        {
                        }
                    }
                }
            }
            catch
            {
            }
            return null;
        }

        private static string[] FindWindowsCjkFontFiles(Type fontType)
        {
            List<string> paths = new List<string>();
            string[] preferredNames = new string[] { "msyh.ttc", "msyh.ttf", "simhei.ttf", "simsun.ttc", "deng.ttf" };

            try
            {
                if (fontType != null)
                {
                    MethodInfo mi = fontType.GetMethod("GetPathsToOSFonts", BindingFlags.Public | BindingFlags.Static, null, Type.EmptyTypes, null);
                    if (mi != null)
                    {
                        List<object> osList = SnapshotList(mi.Invoke(null, null));
                        for (int p = 0; p < preferredNames.Length; p++)
                        {
                            for (int i = 0; i < osList.Count; i++)
                            {
                                string s = osList[i] as string;
                                if (!string.IsNullOrEmpty(s) && s.EndsWith(preferredNames[p], StringComparison.OrdinalIgnoreCase) && File.Exists(s))
                                {
                                    if (!paths.Contains(s)) paths.Add(s);
                                }
                            }
                        }
                    }
                }
            }
            catch
            {
            }

            string winDir = Environment.GetEnvironmentVariable("WINDIR");
            if (string.IsNullOrEmpty(winDir)) winDir = @"C:\Windows";
            if (!string.IsNullOrEmpty(winDir))
            {
                string fontsDir = Path.Combine(winDir, "Fonts");
                for (int p = 0; p < preferredNames.Length; p++)
                {
                    string full = Path.Combine(fontsDir, preferredNames[p]);
                    if (File.Exists(full) && !paths.Contains(full)) paths.Add(full);
                }
            }
            return paths.ToArray();
        }

        private static void ConfigureDynamicTmp(object tmpFont, object srcFont, string assetName, object liveShader)
        {
            Type t = tmpFont.GetType();
            SetPropOrField(tmpFont, t, "name", assetName);
            SetPropOrField(tmpFont, t, "isMultiAtlasTexturesEnabled", true);
            SetPropOrField(tmpFont, t, "atlasPopulationMode", 1);
            HealTmpMaterialShader(tmpFont, liveShader, false);
            DontDestroy(tmpFont);
            if (!IsUnityNull(srcFont)) DontDestroy(srcFont);
            object mat = GetPropOrField(tmpFont, t, "material");
            if (!IsUnityNull(mat)) DontDestroy(mat);
            object atlasTexs = GetPropOrField(tmpFont, t, "atlasTextures");
            List<object> texList = SnapshotList(atlasTexs);
            for (int i = 0; i < texList.Count; i++) DontDestroy(texList[i]);
        }

        private static bool SmokeTestDynamicTmp(object tmpFont)
        {
            if (IsUnityNull(tmpFont)) return false;
            const string probe = "这们说没请让的一是在中文测试「」";
            try
            {
                Type t = tmpFont.GetType();
                MethodInfo[] ms = t.GetMethods(BindingFlags.Public | BindingFlags.Instance);
                for (int i = 0; i < ms.Length; i++)
                {
                    MethodInfo m = ms[i];
                    if (m.Name != "TryAddCharacters") continue;
                    ParameterInfo[] ps = m.GetParameters();
                    if (ps.Length == 1 && ps[0].ParameterType == typeof(string))
                    {
                        m.Invoke(tmpFont, new object[] { probe });
                        if (HasCjkGlyphs(tmpFont)) return true;
                        continue;
                    }
                    if (ps.Length == 2 && ps[0].ParameterType == typeof(string) && ps[1].ParameterType == typeof(bool))
                    {
                        m.Invoke(tmpFont, new object[] { probe, false });
                        if (HasCjkGlyphs(tmpFont)) return true;
                        continue;
                    }
                    if (ps.Length == 2 && ps[0].ParameterType == typeof(string) && (ps[1].IsOut || ps[1].ParameterType.IsByRef))
                    {
                        object[] args = new object[] { probe, null };
                        m.Invoke(tmpFont, args);
                        if (HasCjkGlyphs(tmpFont)) return true;
                        continue;
                    }
                    if (ps.Length == 3 && ps[0].ParameterType == typeof(string) && (ps[1].IsOut || ps[1].ParameterType.IsByRef) && ps[2].ParameterType == typeof(bool))
                    {
                        object[] args = new object[] { probe, null, false };
                        m.Invoke(tmpFont, args);
                        if (HasCjkGlyphs(tmpFont)) return true;
                        continue;
                    }
                }
            }
            catch
            {
            }
            return HasCjkGlyphs(tmpFont);
        }

        // ── Layer 3: Direct AssetBundle.LoadFromFile / LoadFromMemory TMP Fallback ──

        private static object LoadAssetBundleSafe(Type abType, string bundlePath)
        {
            if (abType == null || string.IsNullOrEmpty(bundlePath) || !File.Exists(bundlePath)) return null;
            try
            {
                MethodInfo loadMi = abType.GetMethod("LoadFromFile", BindingFlags.Public | BindingFlags.Static, null, new Type[] { typeof(string) }, null);
                if (loadMi != null)
                {
                    object b = loadMi.Invoke(null, new object[] { bundlePath });
                    if (!IsUnityNull(b)) return b;
                }
            }
            catch
            {
            }

            // Fallback to LoadFromMemory (handles non-ASCII game paths or stripped LoadFromFile in IL2CPP)
            try
            {
                byte[] bytes = File.ReadAllBytes(bundlePath);
                if (bytes == null || bytes.Length == 0) return null;
                MethodInfo[] ms = abType.GetMethods(BindingFlags.Public | BindingFlags.Static);
                for (int i = 0; i < ms.Length; i++)
                {
                    MethodInfo m = ms[i];
                    if (m.Name != "LoadFromMemory") continue;
                    ParameterInfo[] ps = m.GetParameters();
                    if (ps.Length == 1)
                    {
                        object arg0 = ConvertArrayArg(bytes, ps[0].ParameterType);
                        object b = m.Invoke(null, new object[] { arg0 });
                        if (!IsUnityNull(b)) return b;
                    }
                    else if (ps.Length == 2 && ps[1].ParameterType == typeof(uint))
                    {
                        object arg0 = ConvertArrayArg(bytes, ps[0].ParameterType);
                        object b = m.Invoke(null, new object[] { arg0, 0u });
                        if (!IsUnityNull(b)) return b;
                    }
                }
            }
            catch
            {
            }
            return null;
        }

        private static void UnloadAssetBundleSafe(Type abType, object bundle, bool unloadAllLoadedObjects)
        {
            if (abType == null || IsUnityNull(bundle)) return;
            try
            {
                MethodInfo unloadMi = abType.GetMethod("Unload", BindingFlags.Public | BindingFlags.Instance, null, new Type[] { typeof(bool) }, null);
                if (unloadMi != null)
                {
                    unloadMi.Invoke(bundle, new object[] { unloadAllLoadedObjects });
                }
            }
            catch
            {
            }
        }

        private static object LoadTmpFontFromAssetBundle(Type tmpFontType, string bundlePath, object liveShader)
        {
            if (tmpFontType == null || string.IsNullOrEmpty(bundlePath) || !File.Exists(bundlePath)) return null;
            Type abType = null;
            object bundle = null;
            try
            {
                abType = FindType("UnityEngine.AssetBundle");
                if (abType == null) return null;
                bundle = LoadAssetBundleSafe(abType, bundlePath);
                if (IsUnityNull(bundle)) return null;

                object loadedArr = null;
                MethodInfo[] abMs = abType.GetMethods(BindingFlags.Public | BindingFlags.Instance);
                for (int i = 0; i < abMs.Length; i++)
                {
                    MethodInfo m = abMs[i];
                    if (m.Name == "LoadAllAssets" && !m.IsGenericMethod && m.GetParameters().Length == 1)
                    {
                        object typeArg = ToUnityTypeArg(tmpFontType, m.GetParameters()[0].ParameterType);
                        loadedArr = m.Invoke(bundle, new object[] { typeArg });
                        break;
                    }
                }
                List<object> assets = SnapshotList(loadedArr);
                for (int i = 0; i < assets.Count; i++)
                {
                    object f = assets[i];
                    if (IsUnityNull(f) || !tmpFontType.IsInstanceOfType(f)) continue;
                    HealTmpMaterialShader(f, liveShader, true);
                    InvokeReadFontDefinition(f);
                    if (HasCjkGlyphs(f))
                    {
                        DontDestroy(f);
                        object mat = GetPropOrField(f, f.GetType(), "material");
                        if (!IsUnityNull(mat)) DontDestroy(mat);
                        List<object> texs = SnapshotList(GetPropOrField(f, f.GetType(), "atlasTextures"));
                        for (int k = 0; k < texs.Count; k++) DontDestroy(texs[k]);
                        return f;
                    }
                }
                UnloadAssetBundleSafe(abType, bundle, true);
            }
            catch (Exception ex)
            {
                UnloadAssetBundleSafe(abType, bundle, true);
                SafeWarn("Layer 3 AssetBundle direct load skipped: " + UnwrapEx(ex));
            }
            return null;
        }

        private static void InvokeReadFontDefinition(object fontAsset)
        {
            if (IsUnityNull(fontAsset)) return;
            Type t = fontAsset.GetType();
            string[] names = new string[] { "ReadFontAssetDefinition", "ReadFontDefinition" };
            for (int i = 0; i < names.Length; i++)
            {
                try
                {
                    MethodInfo mi = t.GetMethod(names[i], BindingFlags.Public | BindingFlags.NonPublic | BindingFlags.Instance, null, Type.EmptyTypes, null);
                    if (mi != null)
                    {
                        mi.Invoke(fontAsset, null);
                        return;
                    }
                }
                catch
                {
                }
            }
        }

        // ── Layer 4: Engine-Version-Agnostic In-Memory SDF Builder (Legacy 1.x + Modern 1.1.0) ──

        private sealed class SdfGlyphRec
        {
            public int Id;
            public float X, YTop, W, H, XOffset, YOffset, XAdvance, Scale;
        }

        private static object CreateTmpFromSdfPack(Type tmpFontType, string packPath, object liveShader)
        {
            if (tmpFontType == null || IsUnityNull(liveShader) || !File.Exists(packPath)) return null;
            Type texType = FindType("UnityEngine.Texture2D");
            Type texFmtType = FindType("UnityEngine.TextureFormat");
            Type matType = FindType("UnityEngine.Material");
            Type shaderType = FindType("UnityEngine.Shader");
            Type soType = FindType("UnityEngine.ScriptableObject");
            if (texType == null || texFmtType == null || matType == null || shaderType == null || soType == null) return null;

            int atlasW, atlasH;
            float gradScale;
            string faceName;
            float[] faceVals = new float[19];
            int charCount;
            SdfGlyphRec[] glyphs;
            byte[] pixels;

            using (FileStream fs = File.OpenRead(packPath))
            using (GZipStream gz = new GZipStream(fs, CompressionMode.Decompress))
            using (BinaryReader br = new BinaryReader(gz, Encoding.UTF8))
            {
                byte[] magic = br.ReadBytes(8);
                if (magic.Length != 8 || Encoding.ASCII.GetString(magic) != "UL10NSDF") return null;
                uint ver = br.ReadUInt32();
                if (ver != 1) return null;
                atlasW = br.ReadInt32();
                atlasH = br.ReadInt32();
                gradScale = br.ReadSingle();
                ushort nameLen = br.ReadUInt16();
                faceName = Encoding.UTF8.GetString(br.ReadBytes(nameLen));
                for (int i = 0; i < 19; i++) faceVals[i] = br.ReadSingle();
                charCount = br.ReadInt32();

                int glyphCount = br.ReadInt32();
                glyphs = new SdfGlyphRec[glyphCount];
                for (int i = 0; i < glyphCount; i++)
                {
                    SdfGlyphRec r = new SdfGlyphRec();
                    r.Id = br.ReadInt32();
                    r.X = br.ReadSingle();
                    r.YTop = br.ReadSingle();
                    r.W = br.ReadSingle();
                    r.H = br.ReadSingle();
                    r.XOffset = br.ReadSingle();
                    r.YOffset = br.ReadSingle();
                    r.XAdvance = br.ReadSingle();
                    r.Scale = br.ReadSingle();
                    glyphs[i] = r;
                }

                int pixelLen = br.ReadInt32();
                if (pixelLen != atlasW * atlasH) return null;
                pixels = br.ReadBytes(pixelLen);
                if (pixels.Length != pixelLen) return null;
            }

            ConstructorInfo texCtor = texType.GetConstructor(new Type[] { typeof(int), typeof(int), texFmtType, typeof(bool) });
            if (texCtor == null) return null;
            object tex = texCtor.Invoke(new object[] { atlasW, atlasH, Enum.ToObject(texFmtType, 1), false });
            SetPropOrField(tex, texType, "name", "UL10nForge_MemSDF_Atlas");
            MethodInfo loadRaw = null;
            MethodInfo[] texMs = texType.GetMethods(BindingFlags.Public | BindingFlags.Instance);
            for (int i = 0; i < texMs.Length; i++)
            {
                if (texMs[i].Name == "LoadRawTextureData" && texMs[i].GetParameters().Length == 1)
                {
                    ParameterInfo p0 = texMs[i].GetParameters()[0];
                    if (p0.ParameterType == typeof(byte[]) || p0.ParameterType.Name.IndexOf("StructArray", StringComparison.Ordinal) >= 0)
                    {
                        loadRaw = texMs[i];
                        break;
                    }
                }
            }
            if (loadRaw == null) return null;
            loadRaw.Invoke(tex, new object[] { ConvertArrayArg(pixels, loadRaw.GetParameters()[0].ParameterType) });
            MethodInfo applyMi2 = texType.GetMethod("Apply", BindingFlags.Public | BindingFlags.Instance, null, new Type[] { typeof(bool), typeof(bool) }, null);
            if (applyMi2 != null)
            {
                applyMi2.Invoke(tex, new object[] { false, true });
            }
            else
            {
                MethodInfo applyMi1 = texType.GetMethod("Apply", BindingFlags.Public | BindingFlags.Instance, null, new Type[] { typeof(bool) }, null);
                if (applyMi1 != null)
                {
                    applyMi1.Invoke(tex, new object[] { false });
                }
                else
                {
                    MethodInfo applyMi0 = texType.GetMethod("Apply", BindingFlags.Public | BindingFlags.Instance, null, Type.EmptyTypes, null);
                    if (applyMi0 != null) applyMi0.Invoke(tex, null);
                }
            }

            ConstructorInfo matCtor = matType.GetConstructor(new Type[] { shaderType });
            if (matCtor == null) return null;
            object mat = matCtor.Invoke(new object[] { liveShader });
            SetPropOrField(mat, matType, "name", "UL10nForge_MemSDF_Mat");
            MethodInfo setTex = matType.GetMethod("SetTexture", BindingFlags.Public | BindingFlags.Instance, null, new Type[] { typeof(string), FindType("UnityEngine.Texture") }, null);
            MethodInfo setFloat = matType.GetMethod("SetFloat", BindingFlags.Public | BindingFlags.Instance, null, new Type[] { typeof(string), typeof(float) }, null);
            if (setTex != null) setTex.Invoke(mat, new object[] { "_MainTex", tex });
            if (setFloat != null)
            {
                setFloat.Invoke(mat, new object[] { "_TextureWidth", (float)atlasW });
                setFloat.Invoke(mat, new object[] { "_TextureHeight", (float)atlasH });
                setFloat.Invoke(mat, new object[] { "_GradientScale", gradScale });
                setFloat.Invoke(mat, new object[] { "_ScaleRatioA", 1f });
                setFloat.Invoke(mat, new object[] { "_ScaleRatioB", 1f });
                setFloat.Invoke(mat, new object[] { "_ScaleRatioC", 1f });
                setFloat.Invoke(mat, new object[] { "_WeightBold", 0.75f });
                setFloat.Invoke(mat, new object[] { "_WeightNormal", 0f });
            }

            object fontAsset = CreateScriptableObject(soType, tmpFontType);
            if (IsUnityNull(fontAsset)) return null;

            Type modernCharType = FindType("TMPro.TMP_Character");
            Type modernGlyphType = FindType("UnityEngine.TextCore.Glyph");
            Type modernFaceType = FindType("UnityEngine.TextCore.FaceInfo");
            if (modernCharType != null && modernGlyphType != null && modernFaceType != null
                && GetMemberValueType(tmpFontType, "m_CharacterTable", false) != null)
            {
                if (PopulateModernTmpFontAsset(fontAsset, tmpFontType, tex, texType, mat, atlasW, atlasH, faceName, faceVals, glyphs, modernFaceType, modernGlyphType, modernCharType))
                {
                    DontDestroy(tex);
                    DontDestroy(mat);
                    DontDestroy(fontAsset);
                    return fontAsset;
                }
            }

            Type legacyFaceType = FindType("TMPro.FaceInfo");
            Type legacyGlyphType = FindType("TMPro.TMP_Glyph");
            if (legacyFaceType != null && legacyGlyphType != null)
            {
                if (PopulateLegacyTmpFontAsset(fontAsset, tmpFontType, tex, mat, faceName, faceVals, charCount, glyphs, legacyFaceType, legacyGlyphType))
                {
                    DontDestroy(tex);
                    DontDestroy(mat);
                    DontDestroy(fontAsset);
                    return fontAsset;
                }
            }
            return null;
        }

        private static object CreateScriptableObject(Type soType, Type targetType)
        {
            MethodInfo[] soMs = soType.GetMethods(BindingFlags.Public | BindingFlags.Static);
            for (int i = 0; i < soMs.Length; i++)
            {
                if (soMs[i].Name == "CreateInstance" && !soMs[i].IsGenericMethod && soMs[i].GetParameters().Length == 1)
                {
                    Type p0t = soMs[i].GetParameters()[0].ParameterType;
                    if (p0t == typeof(Type) || p0t.Name == "Type")
                    {
                        return soMs[i].Invoke(null, new object[] { ToUnityTypeArg(targetType, p0t) });
                    }
                }
            }
            return null;
        }

        private static bool PopulateModernTmpFontAsset(
            object fontAsset,
            Type tmpFontType,
            object tex,
            Type texType,
            object mat,
            int atlasW,
            int atlasH,
            string faceName,
            float[] fv,
            SdfGlyphRec[] glyphs,
            Type faceType,
            Type glyphType,
            Type charType)
        {
            try
            {
                Type rectType = FindType("UnityEngine.TextCore.GlyphRect");
                Type metricsType = FindType("UnityEngine.TextCore.GlyphMetrics");
                if (rectType == null || metricsType == null) return false;

                object face = Activator.CreateInstance(faceType);
                SetPropOrField(face, faceType, "familyName", faceName);
                SetPropOrField(face, faceType, "styleName", "Regular");
                SetPropOrField(face, faceType, "pointSize", (int)Math.Round(fv[0]));
                SetPropOrField(face, faceType, "scale", fv[1] > 0f ? fv[1] : 1f);
                SetPropOrField(face, faceType, "lineHeight", fv[2]);
                SetPropOrField(face, faceType, "baseline", fv[3]);
                SetPropOrField(face, faceType, "ascentLine", fv[4]);
                SetPropOrField(face, faceType, "capLine", fv[5]);
                SetPropOrField(face, faceType, "descentLine", fv[6]);
                SetPropOrField(face, faceType, "meanLine", fv[7]);
                SetPropOrField(face, faceType, "superscriptOffset", fv[8]);
                SetPropOrField(face, faceType, "subscriptOffset", fv[9]);
                SetPropOrField(face, faceType, "subscriptSize", fv[10]);
                SetPropOrField(face, faceType, "underlineOffset", fv[11]);
                SetPropOrField(face, faceType, "underlineThickness", fv[12]);
                SetPropOrField(face, faceType, "strikethroughOffset", fv[13]);
                SetPropOrField(face, faceType, "strikethroughThickness", fv[14]);
                SetPropOrField(face, faceType, "tabWidth", fv[15]);

                SetPropOrField(fontAsset, tmpFontType, "name", "UL10nForge_MemSDF_Modern");
                SetPropOrField(fontAsset, tmpFontType, "m_Version", "1.1.0");
                SetPropOrField(fontAsset, tmpFontType, "faceInfo", face);
                SetPropOrField(fontAsset, tmpFontType, "m_FaceInfo", face);
                SetPropOrField(fontAsset, tmpFontType, "atlasPopulationMode", 0);
                SetPropOrField(fontAsset, tmpFontType, "m_AtlasPopulationMode", 0);
                SetPropOrField(fontAsset, tmpFontType, "m_AtlasWidth", atlasW);
                SetPropOrField(fontAsset, tmpFontType, "m_AtlasHeight", atlasH);
                SetPropOrField(fontAsset, tmpFontType, "m_AtlasPadding", (int)Math.Round(fv[16]));
                SetPropOrField(fontAsset, tmpFontType, "m_AtlasRenderMode", 4165);
                SetPropOrField(fontAsset, tmpFontType, "material", mat);

                Array texArr = Array.CreateInstance(texType, 1);
                texArr.SetValue(tex, 0);
                SetPropOrField(fontAsset, tmpFontType, "atlasTextures", texArr);
                SetPropOrField(fontAsset, tmpFontType, "m_AtlasTextures", texArr);
                SetPropOrField(fontAsset, tmpFontType, "m_AtlasTextureIndex", 0);

                object glyphList = GetPropOrField(fontAsset, tmpFontType, "glyphTable") ?? GetPropOrField(fontAsset, tmpFontType, "m_GlyphTable");
                if (glyphList == null)
                {
                    Type glt = GetMemberValueType(tmpFontType, "m_GlyphTable", false) ?? GetMemberValueType(tmpFontType, "glyphTable", false);
                    if (glt != null)
                    {
                        glyphList = Activator.CreateInstance(glt);
                        SetPropOrField(fontAsset, tmpFontType, "m_GlyphTable", glyphList);
                    }
                }
                object charList = GetPropOrField(fontAsset, tmpFontType, "characterTable") ?? GetPropOrField(fontAsset, tmpFontType, "m_CharacterTable");
                if (charList == null)
                {
                    Type clt = GetMemberValueType(tmpFontType, "m_CharacterTable", false) ?? GetMemberValueType(tmpFontType, "characterTable", false);
                    if (clt != null)
                    {
                        charList = Activator.CreateInstance(clt);
                        SetPropOrField(fontAsset, tmpFontType, "m_CharacterTable", charList);
                    }
                }
                if (glyphList == null || charList == null) return false;

                ConstructorInfo rectCtor = rectType.GetConstructor(new Type[] { typeof(int), typeof(int), typeof(int), typeof(int) });
                ConstructorInfo metCtor = metricsType.GetConstructor(new Type[] { typeof(float), typeof(float), typeof(float), typeof(float), typeof(float) });
                ConstructorInfo glyphCtor = glyphType.GetConstructor(new Type[] { typeof(uint), metricsType, rectType, typeof(float), typeof(int) });
                ConstructorInfo charCtor = charType.GetConstructor(new Type[] { typeof(uint), glyphType })
                    ?? charType.GetConstructor(new Type[] { typeof(uint), tmpFontType, glyphType });
                MethodInfo glyphAdd = glyphList.GetType().GetMethod("Add", BindingFlags.Public | BindingFlags.Instance);
                MethodInfo charAdd = charList.GetType().GetMethod("Add", BindingFlags.Public | BindingFlags.Instance);
                if (rectCtor == null || metCtor == null || glyphCtor == null || charCtor == null || glyphAdd == null || charAdd == null)
                {
                    return false;
                }
                bool charCtorHas3 = charCtor.GetParameters().Length == 3;

                for (int i = 0; i < glyphs.Length; i++)
                {
                    SdfGlyphRec r = glyphs[i];
                    uint idx = (uint)(i + 1);
                    int rx = (int)Math.Round(r.X);
                    int rw = (int)Math.Round(r.W);
                    int rh = (int)Math.Round(r.H);
                    int ry = atlasH - (int)Math.Round(r.YTop) - rh;
                    if (ry < 0) ry = 0;

                    object rect = rectCtor.Invoke(new object[] { rx, ry, rw, rh });
                    object met = metCtor.Invoke(new object[] { r.W, r.H, r.XOffset, r.YOffset, r.XAdvance });
                    object gObj = glyphCtor.Invoke(new object[] { idx, met, rect, r.Scale > 0f ? r.Scale : 1f, 0 });
                    glyphAdd.Invoke(glyphList, new object[] { gObj });

                    object cObj = charCtorHas3
                        ? charCtor.Invoke(new object[] { (uint)r.Id, fontAsset, gObj })
                        : charCtor.Invoke(new object[] { (uint)r.Id, gObj });
                    charAdd.Invoke(charList, new object[] { cObj });
                }

                // Ensure m_UsedGlyphRects / m_FreeGlyphRects are non-null for TMP 2.1+/3.x ReadFontAssetDefinition()
                string[] rectLists = new string[] { "m_UsedGlyphRects", "m_FreeGlyphRects" };
                for (int rIdx = 0; rIdx < rectLists.Length; rIdx++)
                {
                    if (GetPropOrField(fontAsset, tmpFontType, rectLists[rIdx]) == null)
                    {
                        Type rlt = GetMemberValueType(tmpFontType, rectLists[rIdx], false);
                        if (rlt != null)
                        {
                            try { SetPropOrField(fontAsset, tmpFontType, rectLists[rIdx], Activator.CreateInstance(rlt)); } catch { }
                        }
                    }
                }

                InvokeReadFontDefinition(fontAsset);
                return HasCjkGlyphs(fontAsset);
            }
            catch (Exception ex)
            {
                SafeWarn("Layer 4 Modern SDF build failed: " + UnwrapEx(ex));
                return false;
            }
        }

        private static bool PopulateLegacyTmpFontAsset(
            object fontAsset,
            Type tmpFontType,
            object tex,
            object mat,
            string faceName,
            float[] fv,
            int charCount,
            SdfGlyphRec[] glyphs,
            Type faceInfoType,
            Type glyphType)
        {
            try
            {
                object face = Activator.CreateInstance(faceInfoType);
                SetPropOrField(face, faceInfoType, "Name", faceName);
                SetPropOrField(face, faceInfoType, "PointSize", fv[0]);
                SetPropOrField(face, faceInfoType, "Scale", fv[1]);
                SetPropOrField(face, faceInfoType, "LineHeight", fv[2]);
                SetPropOrField(face, faceInfoType, "Baseline", fv[3]);
                SetPropOrField(face, faceInfoType, "Ascender", fv[4]);
                SetPropOrField(face, faceInfoType, "CapHeight", fv[5]);
                SetPropOrField(face, faceInfoType, "Descender", fv[6]);
                SetPropOrField(face, faceInfoType, "CenterLine", fv[7]);
                SetPropOrField(face, faceInfoType, "SuperscriptOffset", fv[8]);
                SetPropOrField(face, faceInfoType, "SubscriptOffset", fv[9]);
                SetPropOrField(face, faceInfoType, "SubSize", fv[10]);
                SetPropOrField(face, faceInfoType, "Underline", fv[11]);
                SetPropOrField(face, faceInfoType, "UnderlineThickness", fv[12]);
                SetPropOrField(face, faceInfoType, "strikethrough", fv[13]);
                SetPropOrField(face, faceInfoType, "strikethroughThickness", fv[14]);
                SetPropOrField(face, faceInfoType, "TabWidth", fv[15]);
                SetPropOrField(face, faceInfoType, "Padding", fv[16]);
                SetPropOrField(face, faceInfoType, "AtlasWidth", fv[17]);
                SetPropOrField(face, faceInfoType, "AtlasHeight", fv[18]);
                SetPropOrField(face, faceInfoType, "CharacterCount", charCount);

                Array glyphArr = Array.CreateInstance(glyphType, glyphs.Length);
                for (int i = 0; i < glyphs.Length; i++)
                {
                    SdfGlyphRec r = glyphs[i];
                    object g = Activator.CreateInstance(glyphType);
                    SetPropOrField(g, glyphType, "id", r.Id);
                    SetPropOrField(g, glyphType, "x", r.X);
                    SetPropOrField(g, glyphType, "y", r.YTop);
                    SetPropOrField(g, glyphType, "width", r.W);
                    SetPropOrField(g, glyphType, "height", r.H);
                    SetPropOrField(g, glyphType, "xOffset", r.XOffset);
                    SetPropOrField(g, glyphType, "yOffset", r.YOffset);
                    SetPropOrField(g, glyphType, "xAdvance", r.XAdvance);
                    SetPropOrField(g, glyphType, "scale", r.Scale);
                    glyphArr.SetValue(g, i);
                }

                SetPropOrField(fontAsset, tmpFontType, "name", "UL10nForge_MemSDF_Legacy");
                SetPropOrField(fontAsset, tmpFontType, "fontAssetType", 1);
                SetPropOrField(fontAsset, tmpFontType, "atlas", tex);
                SetPropOrField(fontAsset, tmpFontType, "material", mat);

                MethodInfo addFace = tmpFontType.GetMethod("AddFaceInfo", BindingFlags.Public | BindingFlags.Instance);
                if (addFace != null) addFace.Invoke(fontAsset, new object[] { face });

                MethodInfo addGlyphs = tmpFontType.GetMethod("AddGlyphInfo", BindingFlags.Public | BindingFlags.Instance);
                if (addGlyphs != null)
                {
                    Type gp = addGlyphs.GetParameters()[0].ParameterType;
                    addGlyphs.Invoke(fontAsset, new object[] { ConvertArrayArg(glyphArr, gp) });
                }

                Type kerningType = FindType("TMPro.KerningTable");
                if (kerningType != null)
                {
                    object kt = Activator.CreateInstance(kerningType);
                    MethodInfo addKern = tmpFontType.GetMethod("AddKerningInfo", BindingFlags.Public | BindingFlags.Instance);
                    if (addKern != null) addKern.Invoke(fontAsset, new object[] { kt });
                    else SetPropOrField(fontAsset, tmpFontType, "m_kerningInfo", kt);
                }

                InvokeReadFontDefinition(fontAsset);
                return HasCjkGlyphs(fontAsset) || GetTmpGlyphCount(fontAsset) > 100;
            }
            catch (Exception ex)
            {
                SafeWarn("Layer 4 Legacy SDF build failed: " + UnwrapEx(ex));
                return false;
            }
        }

        private static void RefreshActiveTmpTexts()
        {
            try
            {
                Type tmpTextType = FindType("TMPro.TMP_Text");
                if (tmpTextType == null) return;

                MethodInfo fmu2 = tmpTextType.GetMethod("ForceMeshUpdate", BindingFlags.Public | BindingFlags.Instance, null, new Type[] { typeof(bool), typeof(bool) }, null);
                MethodInfo fmu1 = fmu2 == null ? tmpTextType.GetMethod("ForceMeshUpdate", BindingFlags.Public | BindingFlags.Instance, null, new Type[] { typeof(bool) }, null) : null;
                MethodInfo fmu0 = (fmu2 == null && fmu1 == null) ? tmpTextType.GetMethod("ForceMeshUpdate", BindingFlags.Public | BindingFlags.Instance, null, Type.EmptyTypes, null) : null;
                MethodInfo setDirty = tmpTextType.GetMethod("SetAllDirty", BindingFlags.Public | BindingFlags.Instance, null, Type.EmptyTypes, null);
                if (fmu2 == null && fmu1 == null && fmu0 == null && setDirty == null) return;

                List<object> texts = FindSceneObjects(tmpTextType);
                int maxRefresh = texts.Count > 512 ? 512 : texts.Count;
                for (int i = 0; i < maxRefresh; i++)
                {
                    object t = texts[i];
                    if (IsUnityNull(t)) continue;
                    try
                    {
                        object activeObj = GetPropOrField(t, tmpTextType, "isActiveAndEnabled");
                        if (activeObj is bool && !(bool)activeObj) continue;
                        if (IsUnityNull(GetPropOrField(t, tmpTextType, "font"))) continue;
                        string curTxt = GetPropOrField(t, tmpTextType, "text") as string;
                        if (FindFirstCjkChar(curTxt) == '\0') continue;
                        if (IsOwnedByInputField(t)) continue;
                        if (fmu2 != null) fmu2.Invoke(t, new object[] { false, true });
                        else if (fmu1 != null) fmu1.Invoke(t, new object[] { false });
                        else if (fmu0 != null) fmu0.Invoke(t, null);
                        else if (setDirty != null) setDirty.Invoke(t, null);
                    }
                    catch
                    {
                    }
                }
            }
            catch
            {
            }
        }

        // ── Stage E1: UI Toolkit (UIElements) TextSettings + Per-Font Fallback ──

        private static void GuardUiToolkit()
        {
            Type tsType = FindType("UnityEngine.TextCore.Text.TextSettings");
            Type faType = FindType("UnityEngine.TextCore.Text.FontAsset");
            if (tsType == null || faType == null) return;

            if (!_uiToolkitSucceeded && _uiToolkitAttempts < 4)
            {
                _uiToolkitAttempts++;
                Type fontType = FindType("UnityEngine.Font");
                string ttfPath = _config.ResolvePath(_config.FontTtf);
                if (!string.IsNullOrEmpty(ttfPath) && File.Exists(ttfPath))
                {
                    _managedUiToolkitFont = CreateDynamicTextCoreFont(faType, fontType, ttfPath);
                }
                if (IsUnityNull(_managedUiToolkitFont))
                {
                    string[] osPaths = FindWindowsCjkFontFiles(fontType);
                    for (int i = 0; i < osPaths.Length && IsUnityNull(_managedUiToolkitFont); i++)
                    {
                        _managedUiToolkitFont = CreateDynamicTextCoreFont(faType, fontType, osPaths[i]);
                    }
                }
                if (IsUnityNull(_managedUiToolkitFont) && fontType != null)
                {
                    try
                    {
                        object osFont = CreateUnityFontFromOsArray(fontType, 44);
                        if (!IsUnityNull(osFont))
                        {
                            object fa = InvokeCreateFontAssetWithFont(faType, fontType, osFont);
                            if (!IsUnityNull(fa))
                            {
                                SetPropOrField(fa, fa.GetType(), "isMultiAtlasTexturesEnabled", true);
                                DontDestroy(osFont);
                                DontDestroy(fa);
                                _managedUiToolkitFont = fa;
                            }
                        }
                    }
                    catch
                    {
                    }
                }
                if (!IsUnityNull(_managedUiToolkitFont))
                {
                    _uiToolkitSucceeded = true;
                    SafeInfo("UI Toolkit dynamic fallback font ready.");
                }
            }

            if (IsUnityNull(_managedUiToolkitFont)) return;
            List<object> settingsList = FindAllLoadedObjects(tsType);
            for (int i = 0; i < settingsList.Count; i++)
            {
                object ts = settingsList[i];
                if (IsUnityNull(ts)) continue;
                Type curTsType = ts.GetType();
                object fb = GetPropOrField(ts, curTsType, "fallbackFontAssets")
                    ?? GetPropOrField(ts, curTsType, "m_FallbackFontAssets");
                if (fb == null)
                {
                    Type listType = GetMemberValueType(curTsType, "m_FallbackFontAssets", false)
                        ?? GetMemberValueType(curTsType, "fallbackFontAssets", false);
                    if (listType != null)
                    {
                        try
                        {
                            object created = Activator.CreateInstance(listType);
                            if (SetPropOrField(ts, curTsType, "m_FallbackFontAssets", created)
                                || SetPropOrField(ts, curTsType, "fallbackFontAssets", created))
                            {
                                fb = created;
                            }
                        }
                        catch
                        {
                        }
                    }
                }
                if (fb != null) ListAddItem(fb, _managedUiToolkitFont);
            }

            // Also patch per-FontAsset fallbackFontAssetTable for UI Toolkit fonts
            int managedId = GetUnityInstanceId(_managedUiToolkitFont);
            List<object> allUiFonts = FindAllLoadedObjects(faType);
            for (int i = 0; i < allUiFonts.Count; i++)
            {
                object uf = allUiFonts[i];
                if (IsUnityNull(uf) || object.ReferenceEquals(uf, _managedUiToolkitFont)) continue;
                int fid = GetUnityInstanceId(uf);
                if (fid != 0 && (fid == managedId || PatchedUiToolkitFontIds.ContainsKey(fid))) continue;
                object perList = GetOrInitPerFontFallbackList(uf);
                if (perList != null)
                {
                    bool added = ListAddItem(perList, _managedUiToolkitFont);
                    if (fid != 0 && (added || ListContainsUnityObj(perList, _managedUiToolkitFont)))
                    {
                        PatchedUiToolkitFontIds[fid] = true;
                    }
                }
            }
        }

        private static object CreateDynamicTextCoreFont(Type faType, Type fontType, string filePath)
        {
            if (faType == null || string.IsNullOrEmpty(filePath) || !File.Exists(filePath)) return null;
            try
            {
                object direct = InvokeCreateFontAssetWithFilePath(faType, filePath);
                if (!IsUnityNull(direct))
                {
                    SetPropOrField(direct, direct.GetType(), "isMultiAtlasTexturesEnabled", true);
                    DontDestroy(direct);
                    return direct;
                }
                if (fontType == null) return null;
                object src = CreateUnityFontFromSpecificFile(fontType, filePath);
                if (IsUnityNull(src)) return null;
                object fa = InvokeCreateFontAssetWithFont(faType, fontType, src);
                if (IsUnityNull(fa)) return null;
                SetPropOrField(fa, fa.GetType(), "isMultiAtlasTexturesEnabled", true);
                DontDestroy(src);
                DontDestroy(fa);
                return fa;
            }
            catch
            {
                return null;
            }
        }

        // ── Stage E0: Patch fontNames CJK Fallback Chain on ALL Loaded Dynamic UnityEngine.Font Assets ──

        private static string[] BuildPreferredOsFontFamilies()
        {
            List<string> fams = new List<string>();
            string[] defaults = new string[]
            {
                _config != null ? _config.OsFont : "Microsoft YaHei",
                "Microsoft YaHei",
                "Microsoft YaHei UI",
                "SimHei",
                "DengXian",
                "SimSun",
                "Yu Gothic",
                "Meiryo"
            };
            for (int i = 0; i < defaults.Length; i++)
            {
                string s = defaults[i];
                if (string.IsNullOrEmpty(s)) continue;
                bool exists = false;
                for (int j = 0; j < fams.Count; j++)
                {
                    if (fams[j].Equals(s, StringComparison.OrdinalIgnoreCase))
                    {
                        exists = true;
                        break;
                    }
                }
                if (!exists) fams.Add(s);
            }
            return fams.ToArray();
        }

        private static bool HasAnyCjkOsFontName(List<string> names)
        {
            if (names == null || names.Count == 0) return false;
            string[] cjkKnown = new string[] { "Microsoft YaHei", "SimHei", "DengXian", "SimSun", "NSimSun", "FangSong", "KaiTi", "Noto Sans", "WenKai", "Source Han" };
            for (int i = 0; i < names.Count; i++)
            {
                string cur = names[i];
                if (string.IsNullOrEmpty(cur)) continue;
                if (_config != null && !string.IsNullOrEmpty(_config.OsFont)
                    && cur.IndexOf(_config.OsFont, StringComparison.OrdinalIgnoreCase) >= 0)
                {
                    return true;
                }
                for (int k = 0; k < cjkKnown.Length; k++)
                {
                    if (cur.IndexOf(cjkKnown[k], StringComparison.OrdinalIgnoreCase) >= 0) return true;
                }
            }
            return false;
        }

        private static void PatchLoadedUnityFontFallbacks()
        {
            Type fontType = FindType("UnityEngine.Font");
            if (fontType == null) return;

            List<object> loadedFonts = FindAllLoadedObjects(fontType);
            if (loadedFonts.Count == 0) return;

            string[] cjkFamilies = BuildPreferredOsFontFamilies();
            int newlyPatched = 0;

            for (int i = 0; i < loadedFonts.Count; i++)
            {
                object f = loadedFonts[i];
                if (IsUnityNull(f)) continue;
                int fid = GetUnityInstanceId(f);
                if (fid != 0 && PatchedUnityFontIds.ContainsKey(fid)) continue;

                try
                {
                    object dynObj = GetPropOrField(f, fontType, "dynamic");
                    if (dynObj is bool && !(bool)dynObj)
                    {
                        // Static bitmap font — do not touch fontNames
                        if (fid != 0) PatchedUnityFontIds[fid] = true;
                        continue;
                    }

                    List<object> rawNames = SnapshotList(GetPropOrField(f, fontType, "fontNames"));
                    List<string> curNames = new List<string>();
                    for (int n = 0; n < rawNames.Count; n++)
                    {
                        string s = rawNames[n] as string;
                        if (!string.IsNullOrEmpty(s)) curNames.Add(s);
                    }

                    if (curNames.Count == 0 && !(dynObj is bool && (bool)dynObj))
                    {
                        continue;
                    }

                    if (HasAnyCjkOsFontName(curNames))
                    {
                        if (fid != 0) PatchedUnityFontIds[fid] = true;
                        continue;
                    }

                    List<string> merged = new List<string>();
                    for (int n = 0; n < curNames.Count; n++) merged.Add(curNames[n]);
                    for (int k = 0; k < cjkFamilies.Length; k++)
                    {
                        string cand = cjkFamilies[k];
                        bool dup = false;
                        for (int m = 0; m < merged.Count; m++)
                        {
                            if (merged[m].Equals(cand, StringComparison.OrdinalIgnoreCase))
                            {
                                dup = true;
                                break;
                            }
                        }
                        if (!dup) merged.Add(cand);
                    }

                    if (SetPropOrField(f, fontType, "fontNames", merged.ToArray()))
                    {
                        newlyPatched++;
                        if (fid != 0) PatchedUnityFontIds[fid] = true;
                    }
                }
                catch
                {
                }
            }

            if (newlyPatched > 0)
            {
                _patchedUnityFontsLoggedCount += newlyPatched;
                SafeInfo("Stage E0 patched " + newlyPatched + " loaded dynamic UnityEngine.Font asset(s) with CJK OS fallback chain (total=" + _patchedUnityFontsLoggedCount + ").");
            }
        }

        private static object CreateUnityFontFromSpecificFile(Type fontType, string filePath)
        {
            if (fontType == null || string.IsNullOrEmpty(filePath) || !File.Exists(filePath)) return null;

            // Path 1: public Font(string nameOrPath)
            try
            {
                ConstructorInfo ctor = fontType.GetConstructor(new Type[] { typeof(string) });
                if (ctor != null)
                {
                    object f = ctor.Invoke(new object[] { filePath });
                    if (!IsUnityNull(f)) return f;
                }
            }
            catch
            {
            }

            // Path 2 (IL2CPP stripped .ctor(string)): new Font() + Font.Internal_CreateFontFromPath(Font self, string fontPath)
            try
            {
                ConstructorInfo defCtor = fontType.GetConstructor(Type.EmptyTypes);
                MethodInfo icfp = fontType.GetMethod(
                    "Internal_CreateFontFromPath",
                    BindingFlags.Public | BindingFlags.NonPublic | BindingFlags.Static,
                    null,
                    new Type[] { fontType, typeof(string) },
                    null
                );
                if (defCtor != null && icfp != null)
                {
                    object f = defCtor.Invoke(null);
                    if (!IsUnityNull(f))
                    {
                        icfp.Invoke(null, new object[] { f, filePath });
                        if (!IsUnityNull(f)) return f;
                    }
                }
            }
            catch
            {
            }

            return null;
        }

        private static object CreateUnityFontFromOsArray(Type fontType, int size)
        {
            if (fontType == null) return null;
            int safeSize = size <= 0 ? 24 : (size < 12 ? 12 : (size > 72 ? 72 : size));
            string[] families = BuildPreferredOsFontFamilies();

            // Path 1 (Preferred on both Mono & IL2CPP): Font.CreateDynamicFontFromOSFont(string[]/Il2CppStringArray, int)
            try
            {
                MethodInfo[] ms = fontType.GetMethods(BindingFlags.Public | BindingFlags.Static);
                for (int i = 0; i < ms.Length; i++)
                {
                    MethodInfo m = ms[i];
                    if (m.Name != "CreateDynamicFontFromOSFont") continue;
                    ParameterInfo[] ps = m.GetParameters();
                    if (ps.Length == 2 && ps[0].ParameterType != typeof(string) && ps[1].ParameterType == typeof(int))
                    {
                        object arrArg = ConvertArrayArg(families, ps[0].ParameterType);
                        object f = m.Invoke(null, new object[] { arrArg, safeSize });
                        if (!IsUnityNull(f)) return f;
                    }
                }
            }
            catch
            {
            }

            // Path 2 (IL2CPP fallback): new Font() + Font.Internal_CreateDynamicFont(Font, string[]/Il2CppStringArray, int)
            try
            {
                ConstructorInfo defCtor = fontType.GetConstructor(Type.EmptyTypes);
                if (defCtor != null)
                {
                    MethodInfo[] ms = fontType.GetMethods(BindingFlags.Public | BindingFlags.NonPublic | BindingFlags.Static);
                    for (int i = 0; i < ms.Length; i++)
                    {
                        MethodInfo m = ms[i];
                        if (m.Name != "Internal_CreateDynamicFont") continue;
                        ParameterInfo[] ps = m.GetParameters();
                        if (ps.Length == 3 && ps[0].ParameterType.IsAssignableFrom(fontType) && ps[2].ParameterType == typeof(int))
                        {
                            object f = defCtor.Invoke(null);
                            if (!IsUnityNull(f))
                            {
                                object arrArg = ConvertArrayArg(families, ps[1].ParameterType);
                                m.Invoke(null, new object[] { f, arrArg, safeSize });
                                if (!IsUnityNull(f)) return f;
                            }
                        }
                    }
                }
            }
            catch
            {
            }

            // Path 3 (Legacy / Mono single-string overload): Font.CreateDynamicFontFromOSFont(string, int)
            try
            {
                MethodInfo mi = fontType.GetMethod("CreateDynamicFontFromOSFont", BindingFlags.Public | BindingFlags.Static, null, new Type[] { typeof(string), typeof(int) }, null);
                if (mi != null)
                {
                    for (int i = 0; i < families.Length; i++)
                    {
                        if (string.IsNullOrEmpty(families[i])) continue;
                        try
                        {
                            object f = mi.Invoke(null, new object[] { families[i], safeSize });
                            if (!IsUnityNull(f)) return f;
                        }
                        catch
                        {
                        }
                    }
                }
            }
            catch
            {
            }

            return null;
        }

        // ── Stage E2: 3D TextMesh, UGUI Text & NGUI UILabel Safety Net ──────

        private static bool UnityFontSupportsCjk(object curFont, Type fontType, MethodInfo hasCharMi, char cjk)
        {
            if (IsUnityNull(curFont)) return false;
            if (hasCharMi != null)
            {
                try
                {
                    return (bool)hasCharMi.Invoke(curFont, new object[] { cjk });
                }
                catch
                {
                }
            }
            // Fallback heuristic ONLY when Font.HasCharacter(char) was stripped in IL2CPP:
            try
            {
                object dynObj = GetPropOrField(curFont, fontType, "dynamic");
                if (dynObj is bool && (bool)dynObj)
                {
                    List<object> rawNames = SnapshotList(GetPropOrField(curFont, fontType, "fontNames"));
                    List<string> curNames = new List<string>();
                    for (int i = 0; i < rawNames.Count; i++)
                    {
                        string s = rawNames[i] as string;
                        if (!string.IsNullOrEmpty(s)) curNames.Add(s);
                    }
                    if (HasAnyCjkOsFontName(curNames)) return true;
                }
            }
            catch
            {
            }
            return false;
        }

        private static void GuardLegacyTextComponents()
        {
            Type fontType = FindType("UnityEngine.Font");
            if (fontType == null) return;
            MethodInfo hasCharMi = fontType.GetMethod("HasCharacter", BindingFlags.Public | BindingFlags.Instance, null, new Type[] { typeof(char) }, null);

            Type tmType = FindType("UnityEngine.TextMesh");
            if (tmType != null)
            {
                Type mrType = FindType("UnityEngine.MeshRenderer");
                List<object> tms = FindSceneObjects(tmType);
                if (tms.Count > 0) _hasObservedLegacyText = true;
                for (int i = 0; i < tms.Count; i++)
                {
                    object tm = tms[i];
                    if (IsUnityNull(tm)) continue;
                    string txt = GetPropOrField(tm, tmType, "text") as string;
                    char cjk = FindFirstCjkChar(txt);
                    if (cjk == '\0') continue;
                    object curFont = GetPropOrField(tm, tmType, "font");
                    if (UnityFontSupportsCjk(curFont, fontType, hasCharMi, cjk)) continue;
                    int fsize = 24;
                    object fsObj = GetPropOrField(tm, tmType, "fontSize");
                    if (fsObj != null) { try { fsize = Convert.ToInt32(fsObj); } catch { } }
                    object osFont = GetOrCreateOsFont(fontType, fsize);
                    if (IsUnityNull(osFont)) continue;
                    object oldMat = !IsUnityNull(curFont) ? GetPropOrField(curFont, fontType, "material") : null;
                    object newMat = GetPropOrField(osFont, fontType, "material");
                    SetPropOrField(tm, tmType, "font", osFont);
                    if (mrType != null && !IsUnityNull(newMat))
                    {
                        try
                        {
                            MethodInfo getComp = null;
                            MethodInfo[] tmMs = tmType.GetMethods(BindingFlags.Public | BindingFlags.Instance);
                            for (int k = 0; k < tmMs.Length; k++)
                            {
                                if (tmMs[k].Name == "GetComponent" && !tmMs[k].IsGenericMethod && tmMs[k].GetParameters().Length == 1)
                                {
                                    Type p0t = tmMs[k].GetParameters()[0].ParameterType;
                                    if (p0t == typeof(Type) || p0t.Name == "Type")
                                    {
                                        getComp = tmMs[k];
                                        break;
                                    }
                                }
                            }
                            if (getComp != null)
                            {
                                object mr = getComp.Invoke(tm, new object[] { ToUnityTypeArg(mrType, getComp.GetParameters()[0].ParameterType) });
                                if (!IsUnityNull(mr))
                                {
                                    object curMat = GetPropOrField(mr, mrType, "sharedMaterial");
                                    if (IsUnityNull(curMat) || IsUnityNull(oldMat) || curMat.Equals(oldMat))
                                    {
                                        SetPropOrField(mr, mrType, "sharedMaterial", newMat);
                                    }
                                }
                            }
                        }
                        catch
                        {
                        }
                    }
                }
            }

            Type uiTextType = FindType("UnityEngine.UI.Text");
            if (uiTextType != null)
            {
                List<object> texts = FindSceneObjects(uiTextType);
                if (texts.Count > 0) _hasObservedLegacyText = true;
                for (int i = 0; i < texts.Count; i++)
                {
                    object ut = texts[i];
                    if (IsUnityNull(ut)) continue;
                    if (IsOwnedByInputField(ut)) continue;
                    string txt = GetPropOrField(ut, uiTextType, "text") as string;
                    char cjk = FindFirstCjkChar(txt);
                    if (cjk == '\0') continue;
                    object curFont = GetPropOrField(ut, uiTextType, "font");
                    if (UnityFontSupportsCjk(curFont, fontType, hasCharMi, cjk)) continue;
                    int fsize = 24;
                    object fsObj = GetPropOrField(ut, uiTextType, "fontSize");
                    if (fsObj != null) { try { fsize = Convert.ToInt32(fsObj); } catch { } }
                    object osFont = GetOrCreateOsFont(fontType, fsize);
                    if (!IsUnityNull(osFont))
                    {
                        SetPropOrField(ut, uiTextType, "font", osFont);
                    }
                }
            }

            Type uiLabelType = FindType("UILabel");
            if (uiLabelType != null)
            {
                List<object> labels = FindSceneObjects(uiLabelType);
                if (labels.Count > 0) _hasObservedLegacyText = true;
                for (int i = 0; i < labels.Count; i++)
                {
                    object lbl = labels[i];
                    if (IsUnityNull(lbl)) continue;
                    string txt = GetPropOrField(lbl, uiLabelType, "text") as string;
                    char cjk = FindFirstCjkChar(txt);
                    if (cjk == '\0') continue;
                    object curFont = GetPropOrField(lbl, uiLabelType, "trueTypeFont");
                    if (!IsUnityNull(curFont))
                    {
                        if (UnityFontSupportsCjk(curFont, fontType, hasCharMi, cjk)) continue;
                    }
                    else
                    {
                        // NGUI bitmapFont fallback: if UILabel uses a bitmap font (trueTypeFont == null),
                        // check if bitmapFont is present and switch to dynamic trueTypeFont for CJK rendering.
                        object bmp = GetPropOrField(lbl, uiLabelType, "bitmapFont");
                        if (IsUnityNull(bmp)) continue;
                    }
                    int fsize = 24;
                    object fsObj = GetPropOrField(lbl, uiLabelType, "fontSize");
                    if (fsObj != null) { try { fsize = Convert.ToInt32(fsObj); } catch { } }
                    object osFont = GetOrCreateOsFont(fontType, fsize);
                    if (!IsUnityNull(osFont))
                    {
                        if (SetPropOrField(lbl, uiLabelType, "trueTypeFont", osFont) &&
                            IsUnityNull(curFont) && !IsUnityNull(GetPropOrField(lbl, uiLabelType, "trueTypeFont")))
                        {
                            SetPropOrField(lbl, uiLabelType, "bitmapFont", null);
                        }
                    }
                }
            }
        }

        private static object GetOrCreateOsFont(Type fontType, int size)
        {
            if (fontType == null) return null;
            int bucket = size <= 0 ? 24 : (size < 14 ? 14 : (size > 64 ? 64 : size));
            object cached;
            if (OsFontCache.TryGetValue(bucket, out cached) && !IsUnityNull(cached))
            {
                return cached;
            }
            if (OsFontCache.Count > 32)
            {
                // Pick the closest valid cached size bucket instead of an arbitrary dictionary entry
                object best = null;
                int bestDiff = int.MaxValue;
                foreach (KeyValuePair<int, object> kv in OsFontCache)
                {
                    if (IsUnityNull(kv.Value)) continue;
                    int diff = Math.Abs(kv.Key - bucket);
                    if (diff < bestDiff)
                    {
                        bestDiff = diff;
                        best = kv.Value;
                    }
                }
                return best;
            }

            // 1) Preferred: OS multi-family dynamic font (IL2CPP-safe array overload -> Internal_CreateDynamicFont -> single-string)
            object f = CreateUnityFontFromOsArray(fontType, bucket);

            // 2) Fallback: chosen bundled TTF file if OS font creation APIs were all stripped
            if (IsUnityNull(f) && _config != null)
            {
                string ttfPath = _config.ResolvePath(_config.FontTtf);
                if (!string.IsNullOrEmpty(ttfPath) && File.Exists(ttfPath))
                {
                    f = CreateUnityFontFromSpecificFile(fontType, ttfPath);
                }
            }

            if (!IsUnityNull(f))
            {
                DontDestroy(f);
                OsFontCache[bucket] = f;
                return f;
            }
            return null;
        }
    }
}

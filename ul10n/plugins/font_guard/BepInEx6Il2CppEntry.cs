using System;
using System.IO;
using System.Reflection;
using BepInEx;
using BepInEx.Unity.IL2CPP;
using Il2CppInterop.Runtime;

namespace UL10nForge.FontGuard
{
    [BepInPlugin("com.ul10nforge.fontguard", "UL10nForge FontGuard", "1.0.7")]
    [BepInDependency("gravydevsupreme.xunity.autotranslator", BepInDependency.DependencyFlags.SoftDependency)]
    public sealed class FontGuardIl2CppPlugin : BasePlugin
    {
        private static readonly double[] StartupDelaysSec = new double[] { 0.8, 2.5, 6.0, 12.0 };
        private static int _tickStep;
        private static bool _inTick;
        private static DateTime _nextTickUtc = DateTime.MinValue;
        private static MethodInfo _detachTickMi;
        private static Delegate _attachedTickManaged;
        private static object _attachedTickDel;
        // Root sceneLoaded delegates statically so .NET 6 GC never collects the native-to-managed trampoline!
        private static Delegate _sceneLoadedManaged;
        private static object _sceneLoadedIl2Cpp;

        public override void Load()
        {
            try
            {
                string cfgPath = Path.Combine(Paths.ConfigPath, "ul10n_fontguard.ini");
                FontGuardConfig cfg = FontGuardConfig.Load(cfgPath, Paths.GameRootPath);
                FontGuardCore.Initialize(
                    cfg,
                    delegate(string msg) { Log.LogInfo(msg); },
                    delegate(string msg) { Log.LogWarning(msg); }
                );
                // Install XUnity FontHelper.GetTextFont(int) IL2CPP-safe patch immediately so even
                // the very first UGUI Text translation cannot crash on stripped Font.CreateDynamicFontFromOSFont(string, int)!
                if (cfg.EnableLegacyTextFix)
                {
                    FontGuardCore.InstallXUnityFontPatch();
                }
                // Hook scene loads & deferred main-thread startup ticks.
                // NEVER run synchronous scene/TMP/font mutations inside Load() before Unity finishes early init!
                HookSceneLoaded();
                HookDeferredStartupTick();
            }
            catch (Exception ex)
            {
                Log.LogWarning("[UL10nForge.FontGuard] Load skipped: " + ex.Message);
            }
        }

        private bool HookDeferredStartupTick()
        {
            _tickStep = 0;
            _nextTickUtc = DateTime.UtcNow.AddSeconds(StartupDelaysSec[0]);

            // Try Canvas.willRenderCanvases FIRST (safe UI pre-layout hook, avoids SRP/URP/HDRP black screens).
            // Fall back to Application.onBeforeRender and then Camera.onPreCull if earlier events are stripped.
            if (TryAttachZeroArgEvent("UnityEngine.Canvas", "add_willRenderCanvases", "remove_willRenderCanvases"))
            {
                return true;
            }
            if (TryAttachZeroArgEvent("UnityEngine.Application", "add_onBeforeRender", "remove_onBeforeRender"))
            {
                return true;
            }
            return TryAttachOneArgEvent("UnityEngine.Camera", "add_onPreCull", "remove_onPreCull");
        }

        private bool TryAttachOneArgEvent(string typeName, string addMethod, string removeMethod)
        {
            try
            {
                Type hostType = FontGuardCore.FindType(typeName);
                if (hostType == null) return false;
                MethodInfo addMi = hostType.GetMethod(addMethod, BindingFlags.Public | BindingFlags.Static);
                if (addMi == null) return false;
                ParameterInfo[] ps = addMi.GetParameters();
                if (ps.Length != 1) return false;
                Type delType = ps[0].ParameterType;
                MethodInfo invokeMi = delType.GetMethod("Invoke", BindingFlags.Public | BindingFlags.Instance);
                if (invokeMi == null) return false;
                ParameterInfo[] invokePs = invokeMi.GetParameters();
                if (invokePs.Length != 1) return false;

                Type argType = invokePs[0].ParameterType;
                MethodInfo handler = typeof(FontGuardIl2CppPlugin)
                    .GetMethod("OnOneArgStartupTick", BindingFlags.NonPublic | BindingFlags.Static)
                    .MakeGenericMethod(argType);
                Type actionType = typeof(Action<>).MakeGenericType(argType);
                Delegate managed = Delegate.CreateDelegate(actionType, handler);

                MethodInfo convertMi = typeof(DelegateSupport)
                    .GetMethod("ConvertDelegate", BindingFlags.Public | BindingFlags.Static)
                    .MakeGenericMethod(delType);
                object il2Del = convertMi.Invoke(null, new object[] { managed });
                if (il2Del == null) return false;

                addMi.Invoke(null, new object[] { il2Del });
                _attachedTickManaged = managed;
                _attachedTickDel = il2Del;
                _detachTickMi = hostType.GetMethod(removeMethod, BindingFlags.Public | BindingFlags.Static);
                return true;
            }
            catch
            {
                return false;
            }
        }

        private static void OnOneArgStartupTick<T>(T _unused)
        {
            OnStartupTick();
        }

        private bool TryAttachZeroArgEvent(string typeName, string addMethod, string removeMethod)
        {
            try
            {
                Type hostType = FontGuardCore.FindType(typeName);
                if (hostType == null) return false;
                MethodInfo addMi = hostType.GetMethod(addMethod, BindingFlags.Public | BindingFlags.Static);
                if (addMi == null) return false;
                ParameterInfo[] ps = addMi.GetParameters();
                if (ps.Length != 1) return false;
                Type delType = ps[0].ParameterType;

                Action managed = OnStartupTick;
                MethodInfo convertMi = typeof(DelegateSupport)
                    .GetMethod("ConvertDelegate", BindingFlags.Public | BindingFlags.Static)
                    .MakeGenericMethod(delType);
                object il2Del = convertMi.Invoke(null, new object[] { managed });
                if (il2Del == null) return false;

                addMi.Invoke(null, new object[] { il2Del });
                _attachedTickManaged = managed;
                _attachedTickDel = il2Del;
                _detachTickMi = hostType.GetMethod(removeMethod, BindingFlags.Public | BindingFlags.Static);
                return true;
            }
            catch
            {
                return false;
            }
        }

        private static void OnStartupTick()
        {
            if (_inTick || DateTime.UtcNow < _nextTickUtc) return;
            _inTick = true;
            try
            {
                FontGuardCore.RunGuardPass(!FontGuardCore.IsTmpHealthy);
            }
            catch
            {
            }
            finally
            {
                _inTick = false;
            }

            _tickStep++;
            if (_tickStep >= StartupDelaysSec.Length)
            {
                // Detach cleanly so steady-state per-frame overhead is literally 0ms!
                try
                {
                    if (_detachTickMi != null && _attachedTickDel != null)
                    {
                        _detachTickMi.Invoke(null, new object[] { _attachedTickDel });
                    }
                }
                catch
                {
                }
                _detachTickMi = null;
                _attachedTickDel = null;
                _attachedTickManaged = null;
                _nextTickUtc = DateTime.MaxValue;
                return;
            }
            _nextTickUtc = DateTime.UtcNow.AddSeconds(StartupDelaysSec[_tickStep]);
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

                MethodInfo handler = typeof(FontGuardIl2CppPlugin)
                    .GetMethod("OnSceneLoadedGeneric", BindingFlags.NonPublic | BindingFlags.Static)
                    .MakeGenericMethod(genArgs);
                Type actionType = typeof(Action<,>).MakeGenericType(genArgs);
                Delegate managedDel = Delegate.CreateDelegate(actionType, handler);

                MethodInfo convertMi = typeof(DelegateSupport)
                    .GetMethod("ConvertDelegate", BindingFlags.Public | BindingFlags.Static)
                    .MakeGenericMethod(unityActionType);
                object il2cppDel = convertMi.Invoke(null, new object[] { managedDel });
                _sceneLoadedManaged = managedDel;
                _sceneLoadedIl2Cpp = il2cppDel;
                addMi.Invoke(null, new object[] { il2cppDel });
            }
            catch (Exception ex)
            {
                Log.LogWarning("[UL10nForge.FontGuard] SceneLoaded hook skipped: " + ex.Message);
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
}

using System;
using System.IO;
using System.Reflection;
using BepInEx;

namespace UL10nForge.FontGuard
{
    [BepInPlugin("com.ul10nforge.fontguard", "UL10nForge FontGuard", "1.0.4")]
    [BepInDependency("gravydevsupreme.xunity.autotranslator", BepInDependency.DependencyFlags.SoftDependency)]
    public sealed class FontGuardMonoPlugin : BaseUnityPlugin
    {
        private static readonly double[] StartupDelaysSec = new double[] { 0.5, 2.2, 5.5 };
        private bool _startupDone;
        private int _stepIndex;
        private DateTime _nextCheckUtc = DateTime.MinValue;

        private void Start()
        {
            try
            {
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

            FontGuardCore.RunGuardPass(!FontGuardCore.IsTmpHealthy);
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
            FontGuardCore.RunSceneLoadedPass(FontGuardCore.IsAdditiveLoadMode(mode));
        }
    }
}

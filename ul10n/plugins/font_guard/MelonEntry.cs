using System;
using System.IO;
using MelonLoader;

[assembly: MelonInfo(typeof(UL10nForge.FontGuard.FontGuardMelonMod), "UL10nForge FontGuard", "1.0.7", "UL10nForge")]
[assembly: MelonGame(null, null)]

namespace UL10nForge.FontGuard
{
    public sealed class FontGuardMelonMod : MelonMod
    {
        private static readonly double[] StartupDelaysSec = new double[] { 0.8, 2.5, 6.0, 12.0 };
        private int _stepIndex;
        private DateTime _nextCheckUtc = DateTime.MaxValue;

        public override void OnLateInitializeMelon()
        {
            try
            {
                string gameRoot = AppDomain.CurrentDomain.BaseDirectory ?? "";
                string cfgPath = Path.Combine(Path.Combine(gameRoot, "AutoTranslator"), "ul10n_fontguard.ini");
                FontGuardConfig cfg = FontGuardConfig.Load(cfgPath, gameRoot);
                FontGuardCore.Initialize(
                    cfg,
                    delegate(string msg) { LoggerInstance.Msg(msg); },
                    delegate(string msg) { LoggerInstance.Warning(msg); }
                );
                if (cfg.EnableLegacyTextFix)
                {
                    FontGuardCore.InstallXUnityFontPatch();
                }
                // Defer first guard pass to OnUpdate / OnSceneWasLoaded so Unity graphics & TMP finish initializing first
                _stepIndex = 0;
                _nextCheckUtc = DateTime.UtcNow.AddSeconds(StartupDelaysSec[0]);
            }
            catch (Exception ex)
            {
                LoggerInstance.Warning("[UL10nForge.FontGuard] Init skipped: " + ex.Message);
            }
        }

        public override void OnUpdate()
        {
            if (_stepIndex >= StartupDelaysSec.Length || DateTime.UtcNow < _nextCheckUtc) return;
            try
            {
                FontGuardCore.RunGuardPass(_stepIndex == 0 || !FontGuardCore.IsTmpHealthy);
            }
            catch (Exception ex)
            {
                LoggerInstance.Warning("[UL10nForge.FontGuard] OnUpdate guard pass skipped: " + ex.Message);
            }
            _stepIndex++;
            _nextCheckUtc = _stepIndex < StartupDelaysSec.Length
                ? DateTime.UtcNow.AddSeconds(StartupDelaysSec[_stepIndex])
                : DateTime.MaxValue;
        }

        public override void OnSceneWasLoaded(int buildIndex, string sceneName)
        {
            try
            {
                FontGuardCore.RunSceneLoadedPass(false);
            }
            catch
            {
            }
        }
    }
}

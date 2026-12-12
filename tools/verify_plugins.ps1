$ErrorActionPreference = 'Stop'
$plugins = @(Get-ChildItem -LiteralPath "$PSScriptRoot\..\ul10n\resources" -Filter *.dll -Recurse)
if ($plugins.Count -ne 4) { throw "Expected four plugins" }
foreach ($file in $plugins) {
    $bytes = [IO.File]::ReadAllBytes($file.FullName)
    $assembly = [Reflection.Assembly]::ReflectionOnlyLoad($bytes)
    $refs = $assembly.GetReferencedAssemblies()
    $strings = [Text.Encoding]::ASCII.GetString($bytes)
    $name = $assembly.GetName()
    if ($name.Version.ToString() -ne "1.0.7.0" -or $name.Name -ne $file.BaseName) { throw $name }
    if ($file.Name -match 'Mono|Translate') {
        if ($assembly.ImageRuntimeVersion -ne 'v2.0.50727' -or $refs.Name -contains 'System.Core' -or $refs.Name -contains 'UnityEngine') { throw $name }
    } elseif ($strings -notmatch '\.NETCoreApp,Version=v6\.0' -or !($refs | Where-Object { $_.Name -eq 'System.Runtime' -and $_.Version.Major -eq 6 })) { throw $name }
    $symbols = if ($file.Name -match 'Translate') { 'EncodeTextsJson','DecodeTranslationsJson' } else { 'InstallXUnityFontPatch','SafeXUnityGetTextFontPrefix','CreateDynamicTmpOsFallback' }
    foreach ($symbol in $symbols) { if (!$strings.Contains($symbol)) { throw $symbol } }
    "$name $($assembly.ImageRuntimeVersion) refs=$($refs.Name -join ',')"
}

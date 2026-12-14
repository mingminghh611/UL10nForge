// Windows-only. Run against tools/qa_server.py --native, never a player's service.
const {chromium} = require(process.env.PLAYWRIGHT_PATH || "playwright");
const {execFile} = require("node:child_process");
const assert = require("node:assert/strict");
const path = require("node:path");
const qa = require("../dist/qa.json");
const script = `$ProgressPreference='SilentlyContinue'
$ErrorActionPreference='Stop'
Add-Type -AssemblyName UIAutomationClient
Add-Type -AssemblyName UIAutomationTypes
$qa=Get-Content dist/qa.json -Raw | ConvertFrom-Json
$server=$qa.server_pid
$ae=[System.Windows.Automation.AutomationElement]
$scope=[System.Windows.Automation.TreeScope]
$dialog=$null
for ($i=0;$i -lt 35 -and !$dialog;$i++){
  $proc=Get-CimInstance Win32_Process -Filter "ParentProcessId=$server AND Name='python.exe'" | Where-Object {$_.CommandLine -like '*folder_picker.py*'} | Select-Object -First 1
  if($proc){
    $condition = New-Object System.Windows.Automation.PropertyCondition($ae::ProcessIdProperty, [int]$proc.ProcessId)
    $wins=$ae::RootElement.FindAll($scope::Children,$condition)
    foreach($win in $wins){ if($win.Current.ClassName -eq '#32770'){ $dialog=$win; break } }
  }
  if(!$dialog){Start-Sleep -Milliseconds 180}
}
if(!$dialog){throw 'No matching picker dialog'}
Start-Sleep -Milliseconds 500
$button=$null
for($retry=0;$retry -lt 30 -and !$button;$retry++){
  foreach ($el in $dialog.FindAll($scope::Descendants,[System.Windows.Automation.Condition]::TrueCondition)) {
    if ($el.Current.ClassName -eq 'Button' -and $el.Current.AutomationId -eq $env:QA_PICKER_BUTTON) {
      $button=$el; break
    }
  }
  if(!$button){Start-Sleep -Milliseconds 100}
}
if(!$button){throw "Picker action unavailable"}
$native=Add-Type -Name PickerButton -Namespace Qa -PassThru -MemberDefinition '[System.Runtime.InteropServices.DllImport("user32.dll")] public static extern bool PostMessageW(System.IntPtr handle, uint msg, System.IntPtr w, System.IntPtr l);'
if (!$native::PostMessageW([IntPtr]$button.Current.NativeWindowHandle,0x00F5,[IntPtr]::Zero,[IntPtr]::Zero)) {throw "Cannot invoke picker action"}`;
const invoke = require("node:util").promisify(execFile);

(async () => {
  const browser = await chromium.launch();
  try {
    const p = await browser.newPage();
    const errors = [];
    p.on("pageerror", e => errors.push(e.message));
    p.on("response", r => { if (r.status() >= 400) errors.push(r.status()); });
    await p.goto(qa.url);
    const pick = async (id, cancel) => {
      const response = p.waitForResponse(r => r.url().endsWith("/pick-folder"));
      response.catch(() => {});
      await p.click(id);
      assert.ok(await p.isDisabled(id));
      await invoke("powershell.exe", ["-NoProfile", "-EncodedCommand", Buffer.from(script, "utf16le").toString("base64")],
        {windowsHide:true, timeout:25000, env:{...process.env, QA_PICKER_BUTTON: cancel ? "2" : "1"}});
      const data = await (await response).json();
      assert.equal(data.cancelled, cancel);
      if (!cancel) assert.equal(path.resolve(data.path), path.resolve(qa.game));
      await p.waitForSelector(id+":not(:disabled)", {state:"attached"});
      console.log(id, cancel ? "cancelled" : "selected", data.path);
    };
    await pick("#btn-empty-pick",true);
    await p.fill("#input-empty-path",qa.game);
    assert.match(await p.innerText("#empty-open-status"), /已取消/);
    await pick("#btn-empty-pick",false);
    await p.waitForSelector("#tab-workbench");
    await p.click("#btn-open-game");
    await p.fill("#modal-path-input",qa.game);
    await pick("#btn-modal-native-pick",true);
    assert.ok(await p.isVisible("#modal-open-path"));
    await pick("#btn-modal-native-pick",false);
    await p.waitForSelector("#modal-open-path",{state:"hidden"});
    await p.keyboard.press("Control+o");
    await p.fill("#modal-path-input",'"'+path.join(qa.game,"Harbor.exe")+'"');
    await p.keyboard.press("Enter");
    await p.waitForSelector("#modal-open-path",{state:"hidden"});
    assert.equal(await p.innerText("#wb-game-name"),"Harbor");
    assert.deepEqual(errors,[]);
    console.log("Ctrl+O, quoted .exe, Enter and project title passed");
  } finally {
    await browser.close();
  }
})().catch(e=>{console.error(e);process.exitCode=1});

// Run from repo root against tools/qa_server.py using a disposable Chromium profile.
const { chromium } = require(process.env.PLAYWRIGHT_PATH || "playwright");
const fs = require("node:fs");
const assert = require("node:assert/strict");
const {url, game} = JSON.parse(fs.readFileSync("dist/qa.json"));
const delay = ms => new Promise(resolve => setTimeout(resolve, ms));
(async () => {
  const browser = await chromium.launch();
  const page = await browser.newPage({viewport:{width:1280,height:800}});
  page.setDefaultTimeout(5500);
  const errors = [], actions = [], layouts = [];
  const hits = new Set();
  page.on("pageerror", e => errors.push(e.message));
  page.on("console", m => { if (m.type() === "error") errors.push(m.text()); });
  page.on("response", r => { if (r.status() >= 400) errors.push([r.status(),r.url()]); });
  page.on("dialog", d => d.accept());
  const el = s => page.locator(s).first();
  const click = async (s, ms=95) => {
    await el(s).click();
    actions.push(s);
    await delay(ms);
  };
  const fill = (s, text) => el(s).fill(text);
  const select = async (s,v) => {await el(s).selectOption(v); await delay(140);};
  const key = k => page.keyboard.press(k);
  const nav = async tab => {
    await click('.nav-item[data-tab="'+tab+'"]:visible');
    await el("#tab-"+tab).waitFor();
  };
  const more = async s => {await click("#btn-wb-more"); await click(s);};
  const idle = async () => {
    for (let i=0;i<150;i++) {
      const {task} = await (await page.request.get(url+"/api/tasks/current")).json();
      if (!task || !["running","cancelling"].includes(task.status)) {
        if (task?.status === "failed") throw Error(task.message);
        await delay(240);
        return;
      }
      await delay(150);
    }
    throw Error("Task did not complete");
  };
  const download = async selector => {
    const result = page.waitForEvent("download", {timeout:60000});
    await click(selector);
    const dl = await result;
    const path = await dl.path();
    assert.ok(fs.statSync(path).size > 0);
    return path;
  };
  const screen = async tab => {
    const width = page.viewportSize().width;
    const issues = await page.evaluate(() => {
      const nodes = [...document.querySelectorAll("button,input,textarea,select,.content,.tab-view,.card,.setting-row,.simple-row,.entry-row")];
      return nodes.filter(n=>n.offsetWidth && (n.getBoundingClientRect().right>innerWidth+1 || n.getBoundingClientRect().left < -1 ||
        (n.tagName === "DIV" && n.scrollWidth>n.clientWidth+2))).map(n=>n.id||n.className);
    });
    layouts.push([width,tab,[...new Set(issues)]]);
    await page.screenshot({path:"dist/"+tab+width+".png"});
  };
  try {
    await page.addInitScript(() => {
      window.clicks = [];
      document.addEventListener("click",ev => {
        const b = ev.target.closest("button");
        if (b?.id) window.clicks.push(b.id);
      },true);
    });
    await page.goto(url);
    const css = fs.readFileSync("ul10n/web/styles.css","utf8").replace(/\/\*[\s\S]*?\*\//g,"");
    const invalid = await page.evaluate(css=>{
      const invalid = [];
      for(const match of css.matchAll(/([^{}]+)\{([^{}]*)\}/g)){
        const selector = match[1].trim();
        if (!/^(from|to|[\d.]+%)$/.test(selector) && !selector.endsWith("::-moz-progress-bar")) {
          try {new CSSStyleSheet().insertRule(selector+" {}");}
          catch {invalid.push(selector);}
        }
        for (const d of match[2].split(";").filter(x=>x.trim())){
          if(!CSS.supports(d.trim())) invalid.push(d);
        }
      }
      return invalid;
    },css);
    assert.deepEqual(invalid,[]);
    await page.waitForFunction(()=>!document.querySelector("#view-empty").hidden || !document.querySelector("#tab-workbench").hidden);
    if (await el("#view-empty").isVisible()) {
      await click("#btn-empty-open-path");
      await fill("#input-empty-path",game);
      await key("Enter");
      await el("#tab-workbench").waitFor();
    }
    await click("#btn-open-game");
    await key("Shift+Tab");
    assert.ok(await page.evaluate(()=>document.activeElement.closest(".modal-backdrop")!==null));
    await key("Escape");
    await click("#btn-open-game");
    await fill("#modal-path-input",game);
    await click("#btn-modal-open-confirm");
    await el("#modal-open-path").waitFor({state:"hidden"});
    await click("#btn-open-game");await click("#btn-modal-native-pick");
    await el("#modal-open-path").waitFor({state:"hidden"});
    await click("#engine-status-btn");await nav("workbench");
    await click("#btn-theme");
    await click("#btn-sound");
    await click("#btn-cmd");
    await key("Escape");
    await click("#btn-quick-add");
    await click("#btn-confirm-import");
    await fill("#import-textarea",["Lighthouse route=灯塔路线","Press to begin=按下开始","Go to the forest.", "Go over the bridge.", "Find the sailor.",...Array.from({length:57},(_,i)=>"Harbor sign "+i+"=港口标记 "+i)].join("\n"));
    await click("#btn-confirm-import",350);
    await el("#modal-import").waitFor({state:"hidden"});
    await select("#wb-source-lang","ja");
    await select("#wb-source-lang","auto");
    await click("#btn-edit-context");
    await fill("#ctx-genre","冒险");
    await fill("#ctx-terms","Harbor=海港");
    const longStory = "The keeper has been away for years.\n\n".repeat(450) + "Ethan returns.";
    await fill("#ctx-summary", longStory);
    await page.screenshot({path:"dist/context.png"});
    await key("Control+s");
    await el("#modal-context").waitFor({state:"hidden"});
    await click("#btn-edit-context");
    assert.equal(await el("#ctx-summary").inputValue(),longStory);
    await fill("#ctx-summary","旅人沿海岸前往灯塔。");
    await click("#btn-save-context");
    if(await el("#btn-sync-ctx-glossary").isVisible()) await click("#btn-sync-ctx-glossary");
    await click("#btn-scan-texts",250);
    for (const width of [1280,390,768]) {
      await page.setViewportSize({width,height:800});
      for(const tab of ["workbench","editor","glossary","settings"]) {await nav(tab);await screen(tab); if(width===390 && tab==="settings") await click("#btn-reset-settings-mobile");}
    }
    await page.setViewportSize({width:1280,height:800});
    await nav("workbench");
    for(const status of ["done","pending","attention","all"]){
      await click('[data-kpi-status="'+status+'"]');
      assert.ok(await el('[data-status="'+status+'"].active').isVisible());
      await nav("workbench");
    }
    await click("#btn-repair-dialogue");
    await click("#feed-only-live"); await click("#feed-only-live",350);
    await click(".feed-row");
    await fill("#quick-translation","第一版校对"); await key("Control+s"); await delay(350);
    assert.equal(await el("#quick-translation").inputValue(),"第一版校对");
    await fill("#quick-translation","第二版校对");await click("#btn-quick-save",400);
    await click("#btn-quick-editor");await el(".entry-textarea").waitFor();
    assert.equal(await el(".entry-textarea").inputValue(),"第二版校对");
    assert.equal(await page.locator(".entry-row").count(),1);
    await nav("workbench");
    await click("#btn-goto-editor");
    for(const attr of ["source","status","extra"]){
      const sel = "button[data-"+attr+"]";
      for(const val of (await page.locator(sel).evaluateAll((els,a)=>els.map(x=>x.dataset[a]),attr)).reverse()){
        await click(sel.slice(0,-1)+'="'+val+'"]');
      }
    }
    await select("#editor-page-size","40");
    await click("#btn-next-page");
    await click("#btn-prev-page");
    await fill("#editor-page-jump","2"); await key("Enter");
    await key("/"); await fill("#editor-search","Lighthouse route"); await delay(450);
    const ta = ".entry-textarea";
    await page.route("**/entries/*",async route=>{
      if(route.request().method()==="PATCH") await delay(280);
      await route.continue();
    });
    await fill(ta,"第一版航线");await key("Control+Enter");
    await fill(ta,"第二版航线");await key("Control+Enter");
    await delay(950);
    assert.equal(await el(ta).getAttribute("data-orig-val"),"第二版航线");
    await click(".btn-undo-row",300);
    await click(".btn-retrans-row",600);
    await fill(ta,"灯塔小路");
    const termSaved = page.waitForResponse(r => r.url().endsWith("/glossary") && r.request().method() === "POST");
    await click(".btn-term-row");
    assert.ok((await termSaved).ok());
    assert.equal(await el(ta).getAttribute("data-orig-val"),"灯塔小路");
    await click(".btn-skip-row",220);await click(".btn-unskip-row",220);
    await click(".row-check");await click("#btn-bulk-clear");
    for(const act of ["lock","unlock","skip","unskip","retranslate"]){
      if(!await el(".row-check").isChecked()) await click(".row-check");
      await click('[data-bulk-act="'+act+'"]',250);
      await idle();
    }
    await click("#btn-open-replace");await fill("#replace-find","港口标记");await fill("#replace-with","海港标记");
    await click("#btn-confirm-replace");
    await click("#btn-open-exclusions");await fill("#excl-source-text","IGNORE_");await click("#btn-confirm-exclusions");
    await click(".btn-excl-row");await delay(350);
    await click("#btn-editor-add");await fill("#import-textarea","The keeper returns.");await click("#btn-confirm-import");
    await click("#btn-editor-translate");await idle();
    await click("#btn-editor-export");
    await select("#export-scope","all");
    for(const fmt of ["json","txt","bilingual","md","csv"]){
      const selector = '[data-export-fmt="'+fmt+'"]';
      const before = await el(selector).innerHTML();
      await download(selector);
      assert.equal(await el(selector).innerHTML(),before);
    }
    const bundle = await download("#btn-export-bundle");
    await download("#btn-export-patch");
    const chooser = page.waitForEvent("filechooser");
    await click("#btn-import-bundle");
    await (await chooser).setFiles({name:"test.ul10n.json",mimeType:"application/json",buffer:fs.readFileSync(bundle)});
    await el("#modal-export").waitFor({state:"hidden"});
    await nav("glossary");
    for(const [term,button] of [["bridge","#btn-dismiss-glossary-impact"],["forest","#btn-apply-glossary-impact"]]){
      await fill("#term-src",term);await fill("#term-dst","新译法");
      await click("#form-add-term button");
      await click(button);
      await idle();
    }
    for(const tab of ["project-glossary","global-glossary"]){
      await click('[data-subtab="'+tab+'"]');
      await fill("#term-src","Lantern");await fill("#term-dst","灯笼");
      await click("#form-add-term button");
      await fill("#glossary-search","Lantern");await delay(360);
      await fill(".term-dst-edit","提灯");await key("Enter");await delay(250);
      await click("[data-del-term]");
      await fill("#glossary-search","");await delay(300);
      await click("#btn-glossary-import");await fill("#glossary-import-text","Seaside=海边");await click("#btn-confirm-glossary-import");
      await click("#btn-glossary-clear");
    }
    await click('[data-subtab="global-memory"]');
    await fill("#memory-search","Lighthouse");await delay(400);
    await fill(".mem-tr-input","灯塔航线");await key("Enter");await delay(200);
    await click("[data-del-mem]");
    await nav("settings");
    for(const section of ["sec-preferences","sec-fonts","sec-processes","sec-engine"]) await click('[data-anchor="'+section+'"]');
    const section = async name => {
      await click('[data-anchor="sec-'+name+'"]');
      assert.ok(await el("#sec-"+name).isVisible());
    };
    await section("preferences");
    for(const v of ["light","dark","system"]) await click('#seg-theme [data-val="'+v+'"]');
    for(const v of ["corner","curly","auto"]) await click('#seg-quote-style [data-val="'+v+'"]');
    for(const id of ["auto-sync","sound-effects","overlay-show-original"]){
      for(let i=0;i<2;i++) await click("label.switch:has(#chk-"+id+")");
    }
    await click("#btn-preview-sfx");await select("#sel-overlay-hotkey","F8");
    await section("engine");
    await select("#sel-cloud-concurrency","3");
    for(const role of ["tr","rs"]){
      await click('[data-toggle-secret="api-'+role+'-key"]');
      await click("#btn-fetch-"+role+"-models");
      await click("#btn-test-"+role+"-api",500);
    }
    await click("#btn-save-settings");
    await section("fonts");
    await fill("#fp-custom-input","测试字体");await click("#btn-fp-use-game");
    for(const option of await page.locator(".font-option-card").all()) {await option.click();await delay(200);}
    await section("engine");
    await click('label.switch:has(#chk-disable-reasoning)');
    await nav("workbench");
    await click("#btn-edit-context");assert.equal(await el("#ctx-summary").inputValue(),"旅人沿海岸前往灯塔。");await key("Escape");
    await click("#wb-direct-pill");
    await click('label.switch:has(#chk-disable-reasoning)');
    await click('#seg-mode [data-val="local"]',350);
    await click("#btn-refresh-models");
    const modelChooser = page.waitForEvent("filechooser");
    await click("#btn-add-model");
    const header = Buffer.alloc(64);header.write("GGUF");header[4]=3;
    await (await modelChooser).setFiles({name:"模型验收.gguf",mimeType:"application/octet-stream",buffer:header});
    await el('[data-remove-model="模型验收.gguf"]').waitFor();
    await select("#local-rs","模型验收.gguf");
    await select("#local-tr","Hy-MT3-1.8B-Q8_0.gguf");
    await nav("workbench");await nav("settings");
    assert.equal(await el("#local-rs").inputValue(),"模型验收.gguf");
    await select("#local-rs","");
    await click('[data-remove-model="模型验收.gguf"]');
    assert.equal(await page.locator('[data-remove-model="模型验收.gguf"]').count(),0);
    await page.screenshot({path:"dist/models.png"});
    await click('#seg-hardware [data-val="cpu"]');
    await click('#seg-hardware [data-val="auto"]');
    const startModel = async id => {
      const response = page.waitForResponse(r=>r.url().endsWith("/api/runtime/start"),{timeout:90000});
      await click(id); assert.ok((await response).ok()); await delay(400);
    };
    await section("processes");
    await startModel("#btn-warm-tr");
    await section("engine");
    await select("#sel-local-concurrency","3");
    await startModel("#btn-reload-runtime");
    await section("processes");
    await click("#btn-stop-tr");await click("#btn-stop-rs");
    await section("engine");
    await click('#seg-mode [data-val="api"]',300);
    await click("#btn-reset-settings");
    await nav("workbench");
    await click("#btn-open-export");await key("Escape");
    await click("#btn-infer-context");await idle();
    await click("#btn-start-review");await idle();
    await more("#btn-review-full");await idle();
    await click("#btn-start-translate");await idle();
    await click("#btn-quick-add");await fill("#import-textarea",Array.from({length:45},(_,i)=>"Walk across the distant hills to village "+String.fromCharCode(65+Math.floor(i/26),65+i%26)).join("\n"));
    await click("#btn-confirm-import",300);
    await click("#btn-start-translate",0); await click("#btn-cancel-task");await idle();
    await click("#btn-auto-localize");await idle();
    await click("#btn-launch-game",1500);
    assert.ok(fs.existsSync(game+"/launched.txt"));
    fs.writeFileSync(game+"/BepInEx/LogOutput.log","Could not load fallback font for TextMesh Pro");
    await click("#btn-open-game");await click("#btn-modal-native-pick");
    await el("#modal-open-path").waitFor({state:"hidden"});
    await click("#btn-repair-hook",1000);
    await click("#btn-toggle-overlay",1000);
    await nav("editor");await click("#btn-editor-overlay");
    await nav("workbench");await more("#btn-uninstall-hook");await delay(800);
    await more("#btn-open-clear");await click("#btn-confirm-clear-rescan",400);
    await more("#btn-open-clear");await click("#btn-confirm-clear-only",400);
    await more("#btn-delete-project");await el("#view-empty").waitFor();
    await fill("#input-empty-path","");await click("#btn-empty-open-path");await click("#btn-empty-pick");await el("#tab-workbench").waitFor();
    assert.deepEqual(errors,[]);
    assert.ok(layouts.every(row=>row[2].length===0));
    assert.deepEqual(await page.evaluate(()=>[...document.querySelectorAll("button[id]")].map(b=>b.id).filter(id=>!window.clicks.includes(id))),[]);
  } finally {
    const missing = await page.evaluate(()=>[...document.querySelectorAll("button[id]")].map(b=>b.id).filter(id=>!window.clicks.includes(id)));
    const report={actions:actions.length,last:actions.slice(-3),errors,layouts,missing};
    console.log(JSON.stringify(report));
    fs.writeFileSync("dist/browser.json",JSON.stringify(report,null,2));
    await page.screenshot({path:"dist/last.png"});
    await browser.close();
  }
})().catch(e=>{console.error(e);process.exitCode=1});

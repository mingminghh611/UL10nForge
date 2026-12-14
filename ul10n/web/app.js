/* UL10nForge v3 — Zero-build modern ES Module frontend with studio motion & acoustic micro-SFX */

const state = {
  tab: "workbench",
  projects: [],
  project: null,
  stats: null,
  context: null,
  exclusions: { source_patterns: [], output_patterns: [] },
  settings: null,
  fonts: [],
  presets: [],
  runtime: null,
  task: null,
  liveFeed: [],
  freshEntryIds: new Set(),
  glossaryImpact: null, // { term, translation, count }
  editor: {
    source: "all",
    status: "all",
    extraFilter: "",
    search: "",
    offset: 0,
    limit: 40,
    total: 0,
    entries: [],
    selected: new Set(),
  },
  glossarySubtab: "project-glossary",
};

const $ = (sel) => document.querySelector(sel);
const $$ = (sel) => Array.from(document.querySelectorAll(sel));

const SESSION_TOKEN = document.querySelector('meta[name="ul10n-token"]')?.getAttribute("content") || "";

const STATUS_LABELS = {
  pending: "待翻译",
  translated: "已翻译",
  edited: "已修改",
  flagged: "需处理",
  failed: "失败",
  skipped: "不翻译",
};

const TASK_STAGE_LABELS = {
  auto: "自动汉化",
  translate: "批量翻译",
  review: "智能审校",
  context: "语境识别",
};

const SOURCE_LANG_LABELS = {
  auto: "自动检测",
  en: "英文",
  ja: "日文",
  ko: "韩文",
  ru: "俄文",
  fr: "法文",
  de: "德文",
  es: "西文",
};

/* ── HTTP & Toast Helpers ──────────────────────────────────────────── */

let settingsQueue = Promise.resolve();
function api(path, options = {}) {
  if (path !== "/api/settings" || options.method !== "PUT") return request(path, options);
  const next = settingsQueue.then(() => request(path, options));
  settingsQueue = next.catch(() => {});
  return next;
}

async function request(path, options) {
  const headers = {
    "Content-Type": "application/json",
    ...(SESSION_TOKEN ? { "X-UL10n-Token": SESSION_TOKEN } : {}),
    ...(options.headers || {}),
  };
  const init = { ...options, headers };
  if (init.body && typeof init.body !== "string" && !(init.body instanceof Blob)) {
    init.body = JSON.stringify(init.body);
  }
  const resp = await fetch(path, init);
  const data = await resp.json().catch(() => {
    throw new Error(`服务返回了无法读取的数据 (${resp.status})`);
  });
  if (!resp.ok) {
    if (resp.status === 403 && String(data.detail || "").includes("会话令牌")) {
      toast("后台服务已重启，正在自动刷新同步页面…");
      setTimeout(() => window.location.reload(), 700);
    }
    throw new Error(data.detail || `请求失败 (${resp.status})`);
  }
  if (data.font_sync_error) toast("设置已保存，插件同步失败：" + data.font_sync_error, "err");
  return data;
}

function toast(message, type = "ok") {
  if (type === "err") sfx.error();
  const stack = $("#toast-stack");
  const el = document.createElement("div");
  el.className = `toast ${type}`;
  el.textContent = message;
  while (stack.childElementCount >= 2) stack.firstElementChild.remove();
  stack.appendChild(el);
  el.setAttribute("role", type === "err" ? "alert" : "status");
  setTimeout(() => {
    el.style.opacity = "0";
    el.style.transform = "translateX(14px)";
    el.style.transition = "opacity 0.2s ease, transform 0.2s ease";
    setTimeout(() => el.remove(), 220);
  }, 3400);
}

/* ── Acoustic Studio Micro-SFX Engine (Warm Filtered Web Audio) ────── */

const sfx = (() => {
  let ctx = null;
  let lastLiveAt = 0;

  function getCtx() {
    if (typeof window === "undefined") return null;
    const AC = window.AudioContext || window.webkitAudioContext;
    if (!AC) return null;
    if (!ctx) ctx = new AC();
    if (ctx.state === "suspended") ctx.resume().catch(() => {});
    return ctx;
  }

  function isEnabled(force = false) {
    if (force) return true;
    return state.settings ? state.settings.sound_effects !== false : true;
  }

  function voice(
    freq,
    { delay = 0, duration = 0.16, gain = 0.036, type = "sine", endFreq = null, cutoff = 2600, q = 0.7 } = {}
  ) {
    try {
      const c = getCtx();
      if (!c) return;
      const t0 = c.currentTime + delay;
      const osc = c.createOscillator();
      const filter = c.createBiquadFilter();
      const g = c.createGain();

      osc.type = type;
      osc.frequency.setValueAtTime(freq, t0);
      if (endFreq && endFreq !== freq) {
        osc.frequency.exponentialRampToValueAtTime(endFreq, t0 + duration);
      }

      filter.type = "lowpass";
      filter.frequency.setValueAtTime(cutoff, t0);
      filter.Q.setValueAtTime(q, t0);

      g.gain.setValueAtTime(0.0001, t0);
      g.gain.linearRampToValueAtTime(gain, t0 + 0.007);
      g.gain.exponentialRampToValueAtTime(0.0001, t0 + duration);

      osc.connect(filter);
      filter.connect(g);
      g.connect(c.destination);
      osc.start(t0);
      osc.stop(t0 + duration + 0.03);
    } catch {
      // Ignore audio errors in unsupported or restricted environments
    }
  }

  return {
    tap() {
      if (!isEnabled()) return;
      voice(620, { duration: 0.042, gain: 0.022, type: "triangle", endFreq: 460, cutoff: 1800 });
      voice(1240, { duration: 0.026, gain: 0.009, type: "sine", cutoff: 2400 });
    },
    toggle(on, { force = false } = {}) {
      if (!isEnabled(force)) return;
      if (on) {
        voice(587.33, { duration: 0.09, gain: 0.028, type: "triangle", cutoff: 2200 });
        voice(880.0, { delay: 0.042, duration: 0.14, gain: 0.026, type: "sine", cutoff: 2800 });
      } else {
        voice(659.25, { duration: 0.08, gain: 0.024, type: "triangle", cutoff: 1900 });
        voice(440.0, { delay: 0.04, duration: 0.12, gain: 0.022, type: "sine", cutoff: 1600 });
      }
    },
    save() {
      if (!isEnabled()) return;
      // Soft crystalline major-9th pluck
      voice(659.25, { duration: 0.15, gain: 0.028, type: "triangle", cutoff: 2600 });
      voice(987.77, { delay: 0.05, duration: 0.22, gain: 0.026, type: "sine", cutoff: 3200 });
      voice(1479.98, { delay: 0.09, duration: 0.26, gain: 0.014, type: "sine", cutoff: 3600 });
    },
    done({ force = false } = {}) {
      if (!isEnabled(force)) return;
      // Warm ascending pentatonic harp bloom
      const notes = [523.25, 659.25, 783.99, 987.77, 1174.66];
      notes.forEach((f, idx) => {
        voice(f, {
          delay: idx * 0.055,
          duration: 0.28 + idx * 0.04,
          gain: idx === notes.length - 1 ? 0.022 : 0.026,
          type: idx === 0 ? "triangle" : "sine",
          cutoff: 3000,
        });
      });
    },
    launch() {
      if (!isEnabled()) return;
      voice(440.0, { duration: 0.16, gain: 0.028, type: "triangle", cutoff: 2000 });
      voice(659.25, { delay: 0.055, duration: 0.2, gain: 0.028, type: "sine", cutoff: 2600 });
      voice(1174.66, { delay: 0.11, duration: 0.3, gain: 0.022, type: "sine", cutoff: 3200 });
    },
    live() {
      if (!isEnabled()) return;
      const now = Date.now();
      if (now - lastLiveAt < 2200) return;
      lastLiveAt = now;
      voice(880.0, { duration: 0.08, gain: 0.012, type: "sine", endFreq: 1046.5, cutoff: 2200 });
    },
    error() {
      if (!isEnabled()) return;
      voice(210, { duration: 0.11, gain: 0.036, type: "triangle", endFreq: 180, cutoff: 900 });
      voice(155, { delay: 0.095, duration: 0.16, gain: 0.032, type: "triangle", endFreq: 138, cutoff: 760 });
    },
  };
})();

/* ── Smooth Animated Stat Counter ──────────────────────────────────── */

const _numAnimTargets = new WeakMap();
const _REDUCED_MOTION_MQ =
  typeof window !== "undefined" && window.matchMedia
    ? window.matchMedia("(prefers-reduced-motion: reduce)")
    : null;

function animateNum(el, nextVal) {
  if (!el) return;
  const target = Number(nextVal) || 0;
  const prev = Number(el.dataset.numVal ?? el.textContent) || 0;
  el.dataset.numVal = String(target);
  if (prev === target || _REDUCED_MOTION_MQ?.matches) {
    el.textContent = String(target);
    return;
  }
  const prevRaf = _numAnimTargets.get(el);
  if (prevRaf) cancelAnimationFrame(prevRaf);
  const t0 = performance.now();
  const dur = 260;
  const step = (now) => {
    const p = Math.min(1, (now - t0) / dur);
    const eased = 1 - Math.pow(1 - p, 3);
    el.textContent = String(Math.round(prev + (target - prev) * eased));
    if (p < 1) {
      _numAnimTargets.set(el, requestAnimationFrame(step));
    } else {
      el.textContent = String(target);
    }
  };
  _numAnimTargets.set(el, requestAnimationFrame(step));
}

function applyHotkeyLabels(hotkey) {
  const hk = hotkey || "Alt+L";
  $$(".hud-hk-text").forEach((el) => {
    el.textContent = hk;
  });
}

function applySoundUI(enabled) {
  const on = enabled !== false;
  const btn = $("#btn-sound");
  if (btn) {
    btn.classList.toggle("muted", !on);
    btn.title = on ? "界面音效：已开启（点击静音）" : "界面音效：已静音（点击开启）";
  }
  const icoOn = $("#icon-sound-on");
  const icoOff = $("#icon-sound-off");
  if (icoOn) icoOn.toggleAttribute("hidden", !on);
  if (icoOff) icoOff.toggleAttribute("hidden", on);
  const chk = $("#chk-sound-effects");
  if (chk) chk.checked = on;
}

function applyReasoningMode(disabled) {
  const off = Boolean(disabled);
  $("#btn-infer-context").hidden = off;

  const ctxCard = $("#wb-context-card");
  if (ctxCard) ctxCard.hidden = false;

  const directPill = $("#wb-direct-pill");
  if (directPill) directPill.hidden = !off;

  const btnReview = $("#btn-start-review");
  if (btnReview) btnReview.hidden = off;

  const btnReviewFull = $("#btn-review-full");
  if (btnReviewFull) btnReviewFull.hidden = off;

  const pillReviewed = $("#pill-reviewed");
  if (pillReviewed) pillReviewed.hidden = off;
  if (off && state.editor.status === "reviewed") {
    state.editor.status = "all";
    $$("#editor-filters .pill").forEach((b) => b.classList.toggle("active", b.dataset.status === "all"));
  }

  const cardRs = $("#card-rs-wrap");
  if (cardRs) cardRs.hidden = off;

  const apiRs = $("#api-rs-block");
  if (apiRs) apiRs.hidden = off;

  const clearCtxWrap = $("#clear-context-wrap");
  if (clearCtxWrap) clearCtxWrap.hidden = false;

  const navLbl = $("#nav-editor-label");
  if (navLbl) navLbl.textContent = off ? "译文编辑" : "译文审校";

  const engEyebrow = $("#settings-engine-eyebrow");
  if (engEyebrow) engEyebrow.textContent = off ? "翻译引擎" : "推理与翻译引擎";

  const step2 = $("#empty-step-2");
  if (step2) step2.innerHTML = off ? "<span>2</span> 快速批量翻译" : "<span>2</span> 语境术语翻译与审校";

  const autoBtn = $("#btn-auto-localize");
  if (autoBtn) {
    autoBtn.title = off
      ? "自动完成：安全扫描文本 → 批量翻译 → 接入游戏（已跳过背景识别与审校）"
      : "自动完成：安全扫描文本 → 识别游戏背景 → 批量翻译 → 审校 → 接入游戏";
  }

  const chk = $("#chk-disable-reasoning");
  if (chk) chk.checked = off;
}

function escapeHtml(s) {
  return String(s ?? "")
    .replaceAll("&", "&amp;")
    .replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;")
    .replaceAll('"', "&quot;")
    .replaceAll("'", "&#39;");
}

const SVG_WARN_ICO =
  '<svg class="banner-ico" viewBox="0 0 18 18" fill="none" aria-hidden="true"><path d="M9 2.4L16 14.8H2L9 2.4z" stroke="currentColor" stroke-width="1.5" stroke-linejoin="round"/><path d="M9 7v3.6M9 12.8h.01" stroke="currentColor" stroke-width="1.6" stroke-linecap="round"/></svg>';
const SVG_INFO_ICO =
  '<svg class="banner-ico" viewBox="0 0 18 18" fill="none" aria-hidden="true"><circle cx="9" cy="9" r="6.8" stroke="currentColor" stroke-width="1.5"/><path d="M9 8.2v4.1M9 5.6h.01" stroke="currentColor" stroke-width="1.6" stroke-linecap="round"/></svg>';

let _projReqSeq = 0;
let _entriesReqSeq = 0;
let _glossaryReqSeq = 0;

const _SYS_LIGHT_MQ =
  typeof window !== "undefined" && window.matchMedia
    ? window.matchMedia("(prefers-color-scheme: light)")
    : null;

function _effectiveThemeIsLight(theme) {
  if (theme === "light") return true;
  if (theme === "dark") return false;
  return Boolean(_SYS_LIGHT_MQ?.matches);
}

function applyTheme(theme) {
  const t = theme === "light" || theme === "system" ? theme : "dark";
  document.documentElement.setAttribute("data-theme", t);
  const isLight = _effectiveThemeIsLight(t);
  $("#icon-sun").toggleAttribute("hidden", !isLight);
  $("#icon-moon").toggleAttribute("hidden", isLight);
  $$("#seg-theme button").forEach((b) => b.classList.toggle("active", b.dataset.val === t));
}

if (_SYS_LIGHT_MQ?.addEventListener) {
  _SYS_LIGHT_MQ.addEventListener("change", () => {
    if (document.documentElement.getAttribute("data-theme") === "system") {
      applyTheme("system");
    }
  });
}

const _savedTimers = new WeakMap();
function flashInlineSaved(rowKey) {
  const el = document.querySelector(`[data-setting-row="${rowKey}"] .inline-saved`);
  if (!el) return;
  el.classList.add("visible");
  const prev = _savedTimers.get(el);
  if (prev) clearTimeout(prev);
  _savedTimers.set(
    el,
    setTimeout(() => {
      el.classList.remove("visible");
    }, 1600)
  );
}

function showReloadBanner(show, text = "") {
  const bar = $("#settings-reload-bar");
  if (!bar) return;
  bar.hidden = !show;
  if (show && text) {
    const lbl = $("#settings-reload-text");
    if (lbl) lbl.textContent = text;
  }
}

/* ── Navigation ────────────────────────────────────────────────────── */

function switchTab(tab) {
  if (state.tab !== tab) $(".content").scrollTop = 0;
  state.tab = tab;
  $$(".nav-item").forEach((btn) => btn.classList.toggle("active", btn.dataset.tab === tab));

  const hasProject = Boolean(state.project);
  const showEmpty = !hasProject && (tab === "workbench" || tab === "editor");

  $("#view-empty").hidden = !showEmpty;
  $("#tab-workbench").hidden = showEmpty || tab !== "workbench";
  $("#tab-editor").hidden = showEmpty || tab !== "editor";
  $("#tab-glossary").hidden = tab !== "glossary";
  $("#tab-settings").hidden = tab !== "settings";

  if (tab !== "editor") {
    $("#editor-bulk-dock").hidden = true;
  } else if (hasProject) {
    loadEntries();
  }
  if (tab === "glossary") loadGlossaryView();
  if (tab === "settings") renderSettings();
  if (tab === "workbench" && hasProject) renderLiveFeed();
}

/* ── Data Loading & Rendering ──────────────────────────────────────── */

async function bootstrap() {
  const [projRes, setRes, taskRes, fontRes, presetRes] = await Promise.all([
    api("/api/projects"),
    api("/api/settings"),
    api("/api/tasks/current"),
    api("/api/fonts").catch(() => ({ fonts: [] })),
    api("/api/runtime/presets").catch(() => ({ presets: [] })),
  ]);

  state.settings = setRes.settings;
  state.runtime = setRes.runtime;
  state.fonts = fontRes.fonts || [];
  state.presets = presetRes.presets || [];
  registerFontFaces(state.fonts);
  renderPresetOptions();
  applyTheme(state.settings.theme);
  applySoundUI(state.settings.sound_effects);
  applyReasoningMode(state.settings.disable_reasoning);
  applyHotkeyLabels(state.settings.overlay_hotkey || "Alt+L");
  renderRuntime();
  renderSettings();

  if (!$("#model-library").hidden) await updateModels(() => api("/api/local-models"));
  state.projects = projRes.projects || [];
  renderProjectSelector();

  if (projRes.active_project_id) {
    await selectProject(projRes.active_project_id);
  } else {
    switchTab("workbench");
  }

  if (taskRes.task && taskRes.task.status === "running") {
    applyTaskState(taskRes.task);
  }

  connectEvents();
}

function renderPresetOptions() {
  const sel = $("#api-preset-select");
  if (!sel) return;
  const opts = [`<option value="">自定义 OpenAI 兼容接口…</option>`];
  for (const p of state.presets) {
    opts.push(`<option value="${escapeHtml(p.id)}">${escapeHtml(p.name)}</option>`);
  }
  sel.innerHTML = opts.join("");
}

function renderProjectSelector() {
  const sel = $("#project-select");
  if (!state.projects.length) {
    sel.innerHTML = `<option value="">尚未打开游戏</option>`;
    return;
  }
  sel.innerHTML = state.projects
    .map(
      (p) =>
        `<option value="${escapeHtml(p.id)}" ${state.project && state.project.id === p.id ? "selected" : ""}>${escapeHtml(p.name)}</option>`
    )
    .join("");
}

async function selectProject(projectId) {
  if (state.project?.id !== projectId && quickDirty() && !confirm("当前译文尚未保存，放弃修改并切换游戏？")) {
    renderProjectSelector();
    return;
  }
  const reqSeq = ++_projReqSeq;
  try {
    const [data, recent] = await Promise.all([
      api(`/api/projects/${encodeURIComponent(projectId)}`),
      api(`/api/projects/${encodeURIComponent(projectId)}/entries?limit=32&source=${$("#feed-only-live").checked ? "live" : "all"}`),
    ]);
    if (reqSeq !== _projReqSeq) return;
    if (state.project?.id !== projectId) {
      pinnedEntry = null;
      showQuick(null);
      ++_entriesReqSeq;
      ++_glossaryReqSeq;
      $("#editor-list").replaceChildren();
      $("#glossary-list").replaceChildren();
    }
    state.project = data.project;
    state.stats = data.stats;
    state.context = data.context;
    state.exclusions = data.exclusions || { source_patterns: [], output_patterns: [] };
    state.liveFeed = recent.entries || [];
    state.editor.offset = 0;
    state.editor.selected.clear();
    state.glossaryImpact = null;
    renderGlossaryImpactBanner();
    renderExclusionBadge();
    renderProjectSelector();
    renderWorkbench();
    switchTab(state.tab);
    return true;
  } catch (err) {
    if (reqSeq !== _projReqSeq) return;
    renderProjectSelector();
    toast(err.message, "err");
  }
}

function renderExclusionBadge() {
  const badge = $("#cnt-exclusions");
  if (!badge) return;
  const ex = state.exclusions || {};
  const cnt = (ex.source_patterns?.length || 0) + (ex.output_patterns?.length || 0);
  badge.textContent = String(cnt);
  badge.hidden = cnt <= 0;
}

function renderWorkbench() {
  const p = state.project;
  const st = state.stats || {
    total: 0,
    done: 0,
    pending: 0,
    flagged: 0,
    failed: 0,
    translated: 0,
    edited: 0,
    reviewed: 0,
    attention: 0,
    skipped: 0,
    static: 0,
    live: 0,
    percent: 0,
  };
  if (!p) return;

  $("#wb-game-name").textContent = p.name;
  const parts = [];
  if (p.unity_version) parts.push(`Unity ${p.unity_version}`);
  if (p.runtime_type && p.runtime_type !== "unknown") parts.push(p.runtime_type.toUpperCase());
  if (p.arch) parts.push(p.arch);
  $("#wb-game-meta").textContent = parts.length ? parts.join(" · ") : "已就绪 · 支持词典导入与实时翻译";

  const srcSel = $("#wb-source-lang");
  if (srcSel) srcSel.value = p.source_lang || "auto";

  const hookPill = $("#wb-hook-pill");
  const isUnity = p.is_unity !== false;
  if (!isUnity) {
    hookPill.textContent = p.engine_hint ? `非 Unity（${p.engine_hint}）` : "非 Unity 引擎";
    hookPill.classList.remove("deployed");
  } else {
    hookPill.textContent = p.hook_deployed ? "已接入 · 可直接游玩" : "待启动时自动接入";
    hookPill.classList.toggle("deployed", Boolean(p.hook_deployed));
  }

  const diagIssues = Array.isArray(p.diagnostics?.issues) ? p.diagnostics.issues : [];
  const severeIssues = diagIssues.filter((i) => i.severity === "error" || i.severity === "warn");
  const infoIssues = diagIssues.filter((i) => i.severity === "info");

  const protWarn = $("#wb-protection-warn");
  if (protWarn) {
    const warnLines = [];
    if (p.protection_warning) warnLines.push(p.protection_warning);
    for (const iss of severeIssues.slice(0, 2)) {
      warnLines.push(`${iss.title}：${iss.detail}`);
    }
    const REPAIRABLE_CODES = new Set([
      "font_bundle_load_failed",
      "ugui_font_unstrip_failed",
      "endpoint_init_failed",
      "xuat_spam_shutdown",
      "from_lang_mismatch",
      "missing_loader_files",
      "arch_mismatch",
      "il2cpp_interop_corrupt",
      "textgetter_softlock",
      "canvas_rebuild_loop",
      "port_mismatch",
    ]);
    const canRepair = isUnity && severeIssues.some((i) => REPAIRABLE_CODES.has(i.code));
    if (warnLines.length) {
      protWarn.innerHTML = `<span class="banner-text">${SVG_WARN_ICO}${escapeHtml(warnLines.join(" ｜ "))}</span>`
        + (canRepair ? `<button type="button" class="btn btn-sm banner-fix-btn" id="btn-repair-hook">一键修复字体与插件</button>` : "");
      protWarn.hidden = false;
      const fixBtn = $("#btn-repair-hook");
      if (fixBtn) {
        fixBtn.addEventListener("click", async () => {
          sfx.tap();
          fixBtn.disabled = true;
          fixBtn.textContent = "修复中…";
          try {
            const res = await api(`/api/projects/${p.id}/repair-hook`, { method: "POST" });
            if (state.project?.id !== p.id) return;
            if (res.project) state.project = res.project;
            renderWorkbench();
            sfx.save();
            toast("已更新原厂字体包与 FontGuard 守护插件，重启游戏即可生效");
          } catch (err) {
            fixBtn.disabled = false;
            fixBtn.textContent = "一键修复字体与插件";
            toast(err.message, "err");
          }
        });
      }
    } else {
      protWarn.hidden = true;
    }
  }

  // Dynamic-load & non-ASCII ASCII-bridge expectation banner
  const dynHint = $("#wb-dynamic-hint");
  if (dynHint) {
    if (!isUnity) {
      dynHint.hidden = true;
    } else if (infoIssues.length) {
      const iss = infoIssues[0];
      dynHint.innerHTML = `<span class="banner-text">${SVG_INFO_ICO}${escapeHtml(`${iss.title}：${iss.detail}`)}</span>`;
      dynHint.hidden = false;
    } else if (st.total < 25 && st.live === 0) {
      dynHint.innerHTML = `<span class="banner-text">${SVG_INFO_ICO}${escapeHtml(
        "提示：该游戏采用动态加载剧情或外置剧本，只读预扫描仅提取静态界面文本。启动游戏后，画面中出现的对白会自动实时翻译并缓存。"
      )}</span>`;
      dynHint.hidden = false;
    } else {
      dynHint.hidden = true;
    }
  }

  $("#btn-uninstall-hook").hidden = !p.hook_deployed;

  const loaderWrap = $("#wb-loader-wrap");
  if (loaderWrap) {
    const isIl2cpp = p.runtime_type === "il2cpp" && p.arch === "x64";
    loaderWrap.hidden = !isIl2cpp;
    if (isIl2cpp) $("#wb-loader-select").value = p.loader || "bepinex";
  }

  const pct = Math.max(0, Math.min(100, st.percent || 0));
  $("#wb-progress").value = pct;
  $("#wb-pct").textContent = `${pct}%`;

  animateNum($("#st-total"), st.total ?? 0);
  animateNum($("#st-done"), st.done ?? 0);
  animateNum($("#st-pending"), st.pending ?? 0);
  animateNum($("#st-flagged"), (st.flagged || 0) + (st.failed || 0));

  const badge = $("#nav-entry-badge");
  badge.hidden = !st.total;
  badge.textContent = st.total;

  // Sync editor filter counts
  $$("[data-count]").forEach((el) => {
    const key = el.dataset.count;
    el.textContent = st[key] ?? 0;
  });

  renderContextCard();
  renderLiveFeed();
  applyReasoningMode(state.settings?.disable_reasoning);
}

function renderContextCard() {
  const ctx = state.context || {};
  const box = $("#wb-context-body");
  const syncBtn = $("#btn-sync-ctx-glossary");
  const chars = (ctx.characters || []).slice(0, 8);
  const terms = (ctx.terms || []).slice(0, 8);
  if (syncBtn) syncBtn.hidden = !(chars.length || terms.length);

  const hasInfo = Boolean(ctx.genre || ctx.setting || ctx.summary || ctx.style || terms.length || chars.length || ctx.notes?.length);
  if (!hasInfo) {
    box.innerHTML = `<p class="muted-hint">可粘贴英文简介，设置角色译名和翻译要求。</p>`;
    return;
  }
  const tags = [ctx.genre, ctx.setting, ctx.style].filter(Boolean);
  const notes = (ctx.notes || []).slice(0, 4);
  box.innerHTML = `
    <div class="ctx-tags">${tags.map((t) => `<span class="ctx-tag">${escapeHtml(t)}</span>`).join("")}</div>
    ${ctx.summary ? `<p class="ctx-summary">${escapeHtml(ctx.summary.slice(0, 155)) + (ctx.summary.length > 155 ? "…" : "")}</p>` : ""}
    ${chars.length ? `<div class="muted-hint">角色：${escapeHtml(chars.join("、"))}</div>` : ""}
    ${terms.length ? `<div class="ctx-terms-wrap">${terms.map((t) => `<span class="ctx-term-chip">${escapeHtml(t)}</span>`).join("")}</div>` : ""}
    ${notes.length ? `<div class="muted-hint">要点：${escapeHtml(notes.join("；"))}</div>` : ""}
  `;
}

let quick = null;
let pinnedEntry = null;
let feedPointer = false;

function quickDirty() {
  return quick && $("#quick-translation").value !== quick.translation;
}

function showQuick(entry, focus = false) {
  quick = entry ? { ...entry, pid: state.project.id } : null;
  const ta = $("#quick-translation");
  ta.disabled = !quick || quick.status === "skipped";
  ta.value = quick?.translation || "";
  $("#quick-original").textContent = quick?.original || "选择词条，在此修改译文。";
  $("#quick-state").textContent = quick ? STATUS_LABELS[quick.status] : "";
  $("#btn-quick-editor").disabled = !quick;
  $("#btn-quick-save").disabled = ta.disabled;
  $$(".feed-row").forEach(row => row.classList.toggle("current", Number(row.dataset.id) === quick?.id));
  if (focus) {
    if (!ta.disabled) {
      ta.focus();
    } else if ($("#live-feed")?.contains(document.activeElement)) {
      // Avoid leaving focus trapped inside #live-feed when clicking a skipped row (would freeze live updates)
      $("#btn-quick-editor")?.focus();
    }
  }
}

function renderLiveFeed() {
  const box = $("#live-feed");
  if (feedPointer || box.contains(document.activeElement)) return;
  const liveOnly = $("#feed-only-live").checked;
  const liveKeys = new Set(state.liveFeed.filter(e => e.source === "xuat_live").map(e => e.original.trim().replace(/\s+/g, " ")));
  const rows = state.liveFeed.filter(e => {
    if (liveOnly) return e.source === "xuat_live";
    return !(e.source === "xuat_import" && e.original.endsWith("\r") && liveKeys.has(e.original.trim().replace(/\s+/g, " ")));
  }).slice(0, 24);
  const same = rows.find(e => e.id === quick?.id);
  if (!quick || (!quickDirty() && document.activeElement !== $("#quick-translation"))) {
    showQuick(same || rows[0]);
  }
  box.innerHTML = rows.map(item => {
    const label = item.source === "xuat_live" ? "实时" : item.source === "xuat_import" ? "导入" : "静态";
    return `<button type="button" class="feed-row ${item.id === quick?.id ? "current" : ""}" data-id="${item.id}">
      <span class="feed-orig">${escapeHtml(item.original)}</span>
      <span class="feed-tr">${escapeHtml(item.translation || "—")}</span>
      <span class="badge">${label}</span>
      <span class="badge ${escapeHtml(item.status)}">${escapeHtml(STATUS_LABELS[item.status] || item.status)}</span>
    </button>`;
  }).join("") || '<div class="feed-empty">' + (liveOnly ? "还没有实时词条" : "启动游戏或导入词条后，在这里校对译文。") + '</div>';
  state.freshEntryIds.clear();
}

function openEditor(id = null) {
  pinnedEntry = id;
  Object.assign(state.editor, {offset: 0, search: "", status: "all", source: "all", extraFilter: ""});
  $("#editor-search").value = "";
  $("#editor-search").placeholder = id ? "正在查看词条 #" + id + " · 输入关键词重新搜索" : "搜索原文或译文… (按 / 聚焦)";
  $$("#editor-sources button,#editor-filters .pill,#editor-extra-filters .pill").forEach(b =>
    b.classList.toggle("active", b.dataset.status === "all" || b.dataset.source === "all" || b.dataset.extra === ""));
  switchTab("editor");
}

function bindWorkbench() {
  const ta = $("#quick-translation");
  window.addEventListener("beforeunload", ev => {
    if (quickDirty() || $(".entry-textarea.dirty")) {
      ev.preventDefault();
      ev.returnValue = "";
    }
  });
  ta.addEventListener("input", () => {
    $("#quick-state").textContent = quickDirty() ? "未保存" : STATUS_LABELS[quick.status];
  });
  ta.addEventListener("keydown", (ev) => {
    if ((ev.ctrlKey || ev.metaKey) && ev.key === "Enter") {
      ev.preventDefault();
      $("#btn-quick-save")?.click();
    }
  });
  const feed = $("#live-feed");
  feed.addEventListener("pointerdown", () => { feedPointer = true; });
  for (const ev of ["pointerup", "pointercancel"]) document.addEventListener(ev, () => { feedPointer = false; });
  feed.addEventListener("click", ev => {
    const row = ev.target.closest(".feed-row");
    if (!row) return;
    const item = state.liveFeed.find(e => e.id === Number(row.dataset.id));
    if (!item) return toast("列表已更新，请重新选择", "err");
    if (quickDirty() && quick.id === item.id) return ta.focus();
    if (quickDirty() && !confirm("放弃当前未保存的译文？")) return;
    showQuick(item, true);
    if (innerWidth < 961) $(".inspector").scrollIntoView({block:"center"});
  });
  $("#feed-only-live").onchange = () => {
    renderLiveFeed();
    scheduleLiveSync({immediate: true});
  };
  $("#btn-quick-editor").onclick = () => {
    if (quickDirty()) return toast("请先保存当前译文", "err");
    if (quick) openEditor(quick.id);
  };
  $("#btn-quick-save").onclick = async () => {
    const target = quick;
    if (!target || ta.disabled || ta.readOnly) return;
    if (!ta.value.trim()) return toast("请先输入译文", "err");
    if (!quickDirty()) return toast("译文没有变化");
    ta.readOnly = true;
    $("#quick-state").textContent = "正在保存…";
    try {
      const result = await api(`/api/projects/${target.pid}/entries/${target.id}`, {method:"PATCH", body:{translation:ta.value}});
      if (state.project?.id !== target.pid) return;
      if (quick?.id === target.id) showQuick(result.entry);
      state.liveFeed = [result.entry, ...state.liveFeed.filter(e => e.id !== target.id)];
      state.stats = result.stats;
      renderWorkbench();
      toast("译文已保存");
    } catch (err) {
      $("#quick-state").textContent = "保存失败";
      toast(err.message, "err");
    } finally { ta.readOnly = false; }
  };
  $("#btn-repair-dialogue").onclick = async ev => {
    const btn = ev.currentTarget;
    const pid = state.project.id;
    const url = `/api/projects/${pid}/dialogue-repair`;
    btn.disabled = true;
    btn.textContent = "正在检查…";
    try {
      const {duplicates, corrections} = await api(url, {method:"POST"});
      if (pid !== state.project?.id) return;
      if (!duplicates && !corrections) return toast("没有发现旧版串译或重复导入");
      if (quickDirty()) return toast("请先保存正在校对的译文", "err");
      if (!confirm(`发现 ${corrections} 条疑似串译和 ${duplicates} 条重复导入。\n保留实时译文最后一段，合并重复项。手改和锁定的词条保持不变。可在编辑器还原原译。继续吗？`)) return;
      await api(url + "?apply=true", {method:"POST"});
      if (pid === state.project?.id) {
        showQuick(null);
        scheduleLiveSync({immediate:true});
        toast("整理完成。已运行的游戏请退出后重新启动。");
      }
    } catch (err) { toast(err.message, "err"); }
    finally { btn.disabled = false; btn.textContent = "整理串译…"; }
  };
}

function renderRuntime() {
  const rt = state.runtime;
  if (!rt) return;
  const tr = rt.roles?.translate || {};
  const rs = rt.roles?.reason || {};

  const missingRuntime = rt.local_available === false;
  const online = tr.mode === "api";
  $("#local-unavailable").hidden = !missingRuntime;
  $("#model-process-hint").textContent = online ? "在线模式无需启动本地进程" :
    missingRuntime ? "请安装完整包，或在翻译引擎中选择在线 API" : "管理本地模型的内存占用";
  $("#btn-warm-tr").disabled = online || missingRuntime || ["missing", "starting", "ready"].includes(tr.state);
  $("#btn-stop-tr").disabled = online;
  $("#btn-stop-rs").disabled = rs.mode === "api";
  const dot = $("#engine-dot");
  dot.className = "dot " + (tr.state || "idle");

  const labelMap = {
    ready: tr.mode === "api" ? "云端翻译已配置" : `翻译引擎就绪`,
    starting: "正在加载模型…",
    idle: "本地引擎待命",
    missing: "未检测到模型",
    unconfigured: "请配置在线 API",
  };
  $("#engine-label").textContent = missingRuntime && !online ? "需要配置翻译引擎" : labelMap[tr.state] || "引擎待命";
  $("#engine-sub").textContent = online ? tr.label : missingRuntime ? "选择在线 API" : (tr.backend || "点击设置");

  $("#card-tr-name").textContent = tr.label || "未检测到翻译模型";
  const trState = tr.state || "idle";
  const trText = { ready: "运行中", starting: "启动中…", idle: "未启动", missing: "缺失", unconfigured: "未配置" }[trState] || trState;
  const trBadge = $("#card-tr-state");
  trBadge.textContent = trText;
  trBadge.className = `status-text ${trState}`;
  const trDot = $("#card-tr-dot");
  if (trDot) trDot.className = `status-dot ${trState}`;

  $("#card-rs-name").textContent = rs.label || "未检测到推理模型";
  const rsState = rs.state || "idle";
  const rsText = { ready: "运行中", starting: "启动中…", idle: "按需待命", missing: "缺失", unconfigured: "未配置" }[rsState] || rsState;
  const rsBadge = $("#card-rs-state");
  rsBadge.textContent = rsText;
  rsBadge.className = `status-text ${rsState}`;
  const rsDot = $("#card-rs-dot");
  if (rsDot) rsDot.className = `status-dot ${rsState}`;

  if (rt.gpu_name) {
    $("#set-gpu-hint").textContent = `已识别显卡：${rt.gpu_name}（支持 CUDA / Vulkan，自动回退 CPU）`;
  }
}

let taskPollTimer = null;
let taskPollInFlight = false;
let sseConnected = false;
let doneHideTimer = null;
let liveSyncTimer = null;
let liveSyncInFlight = false;
let liveSyncQueued = false;
let lastProgressSyncAt = 0;
let liveFrame = 0;

function formatEta(remaining, speedPerMin) {
  if (!remaining || remaining <= 0 || !speedPerMin || speedPerMin <= 0) return "";
  const secs = Math.max(1, Math.round((remaining / speedPerMin) * 60));
  if (secs < 60) return ` · 约剩 ${secs}秒`;
  const mins = Math.floor(secs / 60);
  const remSec = secs % 60;
  return remSec ? ` · 约剩 ${mins}分${remSec}秒` : ` · 约剩 ${mins}分钟`;
}

function scheduleLiveSync({ immediate = false } = {}) {
  if (!state.project) return;
  const run = async () => {
    liveSyncTimer = null;
    if (!state.project) return;
    if (liveSyncInFlight) {
      liveSyncQueued = true;
      return;
    }
    liveSyncInFlight = true;
    const pid = state.project.id;
    try {
      const [data, recent] = await Promise.all([
        immediate ? api(`/api/projects/${pid}?activate=false`) : null,
        api(`/api/projects/${pid}/entries?limit=32&source=${$("#feed-only-live").checked ? "live" : "all"}`),
      ]);
      if (!state.project || state.project.id !== pid) return;
      if (sseConnected) updateSsePill(true);
      if (data) {
        state.project = data.project;
        state.context = data.context;
      }
      state.stats = recent.stats;
      state.liveFeed = recent.entries || [];
      renderWorkbench();
      const editingNow =
        Boolean(document.querySelector(".entry-textarea.dirty")) ||
        Boolean(document.activeElement && document.activeElement.closest("#editor-list"));
      if (state.tab === "editor" && !editingNow) {
        await loadEntries({ skipWorkbench: true });
      }
    } catch (err) {
      updateSsePill(false, "同步失败");
      // ignore transient sync errors
    } finally {
      liveSyncInFlight = false;
      if (liveSyncQueued) {
        liveSyncQueued = false;
        scheduleLiveSync();
      }
    }
  };
  clearTimeout(liveSyncTimer);
  if (immediate) {
    run();
  } else {
    liveSyncTimer = setTimeout(run, 350);
  }
}

function applyTaskState(nextTask, { fromHttpStart = false } = {}) {
  if (!nextTask) {
    state.task = null;
    renderTaskProgress();
    return;
  }
  const prev = state.task;
  if (prev && prev.task_id === nextTask.task_id) {
    const prevTerminal = prev.status !== "running";
    if (prevTerminal && nextTask.status === "running") return;
    if ((nextTask.seq ?? 0) < (prev.seq ?? 0)) return;
    if (fromHttpStart && prevTerminal) return;
  }
  const transitionedToDone =
    nextTask.status === "completed" &&
    (!prev || prev.task_id !== nextTask.task_id || prev.status === "running");

  state.task = nextTask;
  renderTaskProgress({ showDoneBanner: transitionedToDone });

  if (state.task.status === "running") {
    if (!taskPollTimer) {
      taskPollTimer = setInterval(async () => {
        if (sseConnected || taskPollInFlight) return;
        taskPollInFlight = true;
        try {
          const res = await api("/api/tasks/current");
          if (!res.task || res.task.status !== "running") {
            clearInterval(taskPollTimer);
            taskPollTimer = null;
            applyTaskState(res.task);
            scheduleLiveSync({ immediate: true });
          } else {
            applyTaskState(res.task);
            const now = Date.now();
            if (now - lastProgressSyncAt > 2000) {
              lastProgressSyncAt = now;
              scheduleLiveSync();
            }
          }
        } catch {
          // ignore transient poll errors
        } finally {
          taskPollInFlight = false;
        }
      }, 1500);
    }
  } else if (taskPollTimer) {
    clearInterval(taskPollTimer);
    taskPollTimer = null;
  }
}

const AUTO_STEP_ORDER = ["scan", "context", "translate", "review", "deploy"];

function detectAutoStep(msg = "") {
  const m = String(msg || "");
  if (m.includes("接入") || m.includes("插件") || m.includes("部署") || m.includes("字体")) return "deploy";
  if (m.includes("审校")) return "review";
  if (m.includes("翻译") || m.includes("批量")) return "translate";
  if (m.includes("语境") || m.includes("背景")) return "context";
  return "scan";
}

function renderTaskSteps(task) {
  const stepsWrap = $("#gp-steps");
  if (!stepsWrap) return;
  const isAuto = Boolean(task && task.kind === "auto");
  stepsWrap.hidden = !isAuto;
  if (!isAuto) return;

  const noReason = Boolean(state.settings?.disable_reasoning);
  const doneAll = task.status === "completed";
  const activeStep = doneAll ? "" : detectAutoStep(task.message);
  const activeIdx = AUTO_STEP_ORDER.indexOf(activeStep);

  stepsWrap.querySelectorAll(".gp-step").forEach((el) => {
    const key = el.dataset.step;
    const skipped = noReason && (key === "context" || key === "review");
    el.hidden = skipped;
    if (skipped) return;
    const idx = AUTO_STEP_ORDER.indexOf(key);
    el.classList.toggle("is-done", doneAll || (activeIdx >= 0 && idx < activeIdx));
    el.classList.toggle("is-active", !doneAll && key === activeStep);
  });
}

function renderTaskProgress({ showDoneBanner = false } = {}) {
  const bar = $("#global-progress");
  const fill = $("#gp-fill");
  const cancelBtn = $("#btn-cancel-task");
  const progressPanel = $("#wb-progress-panel");
  const t = state.task;

  if (progressPanel) {
    progressPanel.classList.toggle("is-running", Boolean(t && t.status === "running"));
  }

  if (t && t.status === "running") {
    clearTimeout(doneHideTimer);
    doneHideTimer = null;
    bar.hidden = false;
    bar.classList.remove("is-done");
    cancelBtn.hidden = false;
    cancelBtn.disabled = false;
    cancelBtn.textContent = "停止";

    $("#gp-stage").textContent = TASK_STAGE_LABELS[t.kind] || "处理中";
    $("#gp-text").textContent = t.message || "处理中…";
    renderTaskSteps(t);
    if (t.total > 0) {
      fill.classList.remove("indeterminate");
      const pct = Math.max(2, Math.min(100, t.percent || 0));
      fill.style.width = "";
      fill.style.transform = `scaleX(${pct / 100})`;
      const speed = t.speed_per_min > 0 ? ` · ${t.speed_per_min} 条/分` : "";
      const eta = formatEta(t.total - t.current, t.speed_per_min);
      $("#gp-metrics").textContent = `${t.current} / ${t.total} (${pct}%)${speed}${eta}`;
    } else {
      fill.classList.add("indeterminate");
      fill.style.transform = "";
      $("#gp-metrics").textContent = "准备中…";
    }
    return;
  }

  if (t && t.status === "completed" && showDoneBanner) {
    clearTimeout(doneHideTimer);
    bar.hidden = false;
    bar.classList.add("is-done");
    cancelBtn.hidden = true;
    fill.classList.remove("indeterminate");
    fill.style.width = "";
    fill.style.transform = "scaleX(1)";
    renderTaskSteps(t);
    $("#gp-stage").textContent = "已完成";
    $("#gp-text").textContent = t.message || "处理完成";
    $("#gp-metrics").textContent = "100%";
    doneHideTimer = setTimeout(() => {
      if (!state.task || state.task.status !== "running") {
        bar.hidden = true;
        bar.classList.remove("is-done");
      }
    }, 2600);
    return;
  }

  if (!doneHideTimer) {
    bar.hidden = true;
    bar.classList.remove("is-done");
    fill.classList.remove("indeterminate");
    renderTaskSteps(null);
  }
}

/* ── Editor (View, Multi-Select Bulk Actions, Page Jump & Inline Edit) ─ */

function buildEntryBadgesHtml(e) {
  const srcBadge =
    e.source === "xuat_live"
      ? `<span class="badge live">实时</span>`
      : `<span class="badge static">静态</span>`;
  const hideReview = Boolean(state.settings?.disable_reasoning);
  const revBadge =
    !hideReview && e.status !== "skipped" && e.review_level === "FIXED"
      ? `<span class="badge translated">已审校·已修正</span>`
      : !hideReview && e.status !== "skipped" && e.review_level === "PASS"
      ? `<span class="badge">已审校</span>`
      : "";
  const lockBadge = e.locked && e.status !== "skipped" ? `<span class="badge">已锁</span>` : "";
  const stLabel = STATUS_LABELS[e.status] || e.status || "";
  return (
    srcBadge +
    `<span class="badge ${escapeHtml(e.status)}">${escapeHtml(stLabel)}</span>` +
    revBadge +
    lockBadge
  );
}

function updateBulkDock() {
  const dock = $("#editor-bulk-dock");
  const count = state.editor.selected.size;
  if (!dock) return;
  const visible = state.tab === "editor" && count > 0;
  dock.hidden = !visible;
  if (visible) {
    $("#bulk-selected-count").textContent = `已选 ${count} 条`;
  }
  const pageIds = state.editor.entries.map((e) => e.id);
  const chkAll = $("#chk-select-page");
  if (chkAll) {
    chkAll.checked = pageIds.length > 0 && pageIds.every((id) => state.editor.selected.has(id));
  }
}

async function loadEntries({ skipWorkbench = false } = {}) {
  if (!state.project) return;
  const reqSeq = ++_entriesReqSeq;
  const pid = state.project.id;
  const q = new URLSearchParams({
    source: state.editor.source,
    status: state.editor.status,
    extra_filter: state.editor.extraFilter || "",
    search: state.editor.search,
    offset: String(state.editor.offset),
    limit: String(state.editor.limit),
  });
  try {
    if (pinnedEntry) q.set("entry_id", pinnedEntry);
    const data = await api(`/api/projects/${pid}/entries?${q}`);
    if (reqSeq !== _entriesReqSeq || !state.project || state.project.id !== pid) return;
    if (skipWorkbench && document.querySelector(".entry-textarea:is(.dirty,:focus)")) return;
    state.editor.entries = data.entries || [];
    state.editor.total = data.total || 0;
    state.stats = data.stats;
    if (!skipWorkbench) renderWorkbench();
    renderEditorList();
    if (pinnedEntry && !skipWorkbench) $("#editor-list .entry-textarea")?.focus();
  } catch (err) {
    if (reqSeq !== _entriesReqSeq) return;
    toast(err.message, "err");
  }
}

function renderEditorList() {
  const rowProject = state.project.id;
  const list = $("#editor-list");
  const entries = state.editor.entries;
  const entryMap = new Map(entries.map((e) => [e.id, e]));

  if (!entries.length) {
    const emptyHint =
      state.editor.source === "live"
        ? "暂无游戏内实时翻译记录。启动游戏游玩时，画面中出现的动态与剧情文本会自动捕获并实时显示在这里。"
        : "当前筛选下没有词条。可在工作台点击「扫描静态文本」、启动游戏实时捕获，或点击右上角「+ 添加」。";
    list.innerHTML = `<div class="feed-empty" style="margin:18px">${emptyHint}</div>`;
  } else {
    list.innerHTML = entries
      .map((e) => {
        const noteHtml = e.review_reason
          ? `<div class="entry-note">审校提示：${escapeHtml(e.review_reason)}</div>`
          : e.quality_note
          ? `<div class="entry-note fail">提示：${escapeHtml(e.quality_note)}</div>`
          : "";
        const isSkipped = e.status === "skipped";
        const isSel = state.editor.selected.has(e.id);
        const hasPrev = Boolean(!isSkipped && (e.prev_translation || "").trim() && e.prev_translation !== e.translation);
        const prevDiffHtml = hasPrev
          ? `<div class="entry-prev-diff" title="上一版译文">上版：${escapeHtml(e.prev_translation)}</div>`
          : `<div class="entry-prev-diff" hidden></div>`;
        const skipToggleHtml = isSkipped
          ? `<button class="row-btn btn-unskip-row" title="恢复翻译此条">恢复</button>`
          : `<button class="row-btn btn-skip-row" title="标记为不翻译，游戏中保留原文">不翻</button>`;
        const taVal = isSkipped ? "" : e.translation;
        const taPlaceholder = isSkipped ? "已设为不翻译，游戏中将保留原文" : "输入译文…";
        return `
          <div class="entry-row ${isSel ? "is-selected" : ""}" data-id="${e.id}" data-source="${escapeHtml(e.source || "")}">
            <label class="row-check-wrap">
              <input type="checkbox" aria-label="选择词条 ${e.id}" class="row-check" ${isSel ? "checked" : ""} />
            </label>
            <div>
              <div class="entry-orig">${escapeHtml(e.original)}</div>
              ${noteHtml}
            </div>
            <div class="entry-tr-wrap">
              <textarea aria-label="词条 ${e.id} 译文" class="entry-textarea ${isSkipped ? "is-skipped" : ""}" rows="1" ${isSkipped ? "disabled" : ""} data-orig-val="${escapeHtml(taVal)}" placeholder="${taPlaceholder}">${escapeHtml(taVal)}</textarea>
              ${prevDiffHtml}
              <div class="entry-badges">${buildEntryBadgesHtml(e)}</div>
            </div>
            <div class="entry-actions">
              ${isSkipped ? "" : `<button class="row-btn btn-save-row" title="保存并同步到游戏 (Ctrl+Enter)">保存</button>`}
              ${isSkipped ? "" : `<button class="row-btn btn-retrans-row" title="重新翻译">重译</button>`}
              ${isSkipped ? "" : `<button class="row-btn btn-undo-row" ${hasPrev ? "" : "hidden"} title="还原为：${escapeHtml(e.prev_translation || "")}">还原</button>`}
              ${isSkipped ? "" : `<button class="row-btn btn-term-row" title="将本条或选定词加入术语表">术语</button>`}
              ${skipToggleHtml}
              <button class="row-btn btn-excl-row" title="将原文加入本游戏排除规则">排除</button>
            </div>
          </div>
        `;
      })
      .join("");
  }

  // Batched layout measurement to avoid N× forced reflow on 40–100 rows
  const allTextareas = $$("#editor-list .entry-textarea");
  allTextareas.forEach((ta) => {
    ta.style.height = "auto";
  });
  const measuredHeights = allTextareas.map((ta) => Math.max(36, ta.scrollHeight));
  allTextareas.forEach((ta, i) => {
    ta.style.height = measuredHeights[i] + "px";
  });

  $$(".entry-row").forEach((row) => {
    const id = Number(row.dataset.id);
    const entryObj = entryMap.get(id);
    const chk = row.querySelector(".row-check");
    const ta = row.querySelector(".entry-textarea");
    const saveBtn = row.querySelector(".btn-save-row");
    const retransBtn = row.querySelector(".btn-retrans-row");
    const undoBtn = row.querySelector(".btn-undo-row");
    const termBtn = row.querySelector(".btn-term-row");
    const skipBtn = row.querySelector(".btn-skip-row");
    const unskipBtn = row.querySelector(".btn-unskip-row");
    const exclBtn = row.querySelector(".btn-excl-row");
    const prevDiffEl = row.querySelector(".entry-prev-diff");

    const syncPrevUI = (entry) => {
      const hasPrev = Boolean(
        entry &&
        entry.status !== "skipped" &&
        (entry.prev_translation || "").trim() &&
        entry.prev_translation !== entry.translation
      );
      if (undoBtn) {
        undoBtn.hidden = !hasPrev;
        undoBtn.title = hasPrev ? `还原为：${entry.prev_translation}` : "";
      }
      if (prevDiffEl) {
        prevDiffEl.hidden = !hasPrev;
        prevDiffEl.textContent = hasPrev ? `上版：${entry.prev_translation}` : "";
      }
    };

    if (chk) {
      chk.addEventListener("change", () => {
        if (chk.checked) {
          state.editor.selected.add(id);
          row.classList.add("is-selected");
        } else {
          state.editor.selected.delete(id);
          row.classList.remove("is-selected");
        }
        sfx.tap();
        updateBulkDock();
      });
    }

    const autoResize = () => {
      ta.style.height = "auto";
      ta.style.height = Math.max(36, ta.scrollHeight) + "px";
    };

    // Keep the focused textarea in place until pointerup. A blur used to change
    // the button widths between mousedown and click and lose the intended target.
    row.addEventListener("mousedown", ev => {
      if (ev.target.closest(".row-btn") && document.activeElement === ta) ev.preventDefault();
    });
    let afterSave = null;
    row.addEventListener("click", ev => {
      // Only flush dirty drafts before additive/retranslate actions — NEVER before 还原 / 不翻 / 排除
      // (auto-saving before 还原 overwrites prev_translation and destroys the real previous translation!).
      const action = ev.target.closest(".btn-term-row, .btn-retrans-row");
      if (!action || (!saveInFlight && !ta.classList.contains("dirty"))) return;
      ev.stopImmediatePropagation();
      if (!afterSave) {
        afterSave = action;
        action.setAttribute("aria-busy", "true");
        toast("保存后执行“" + action.textContent.trim() + "”");
        if (!saveInFlight) saveEntry();
      }
    }, true);

    let saveFlashTimer = null;
    let saveInFlight = false;
    let saveQueued = false;
    let suppressBlurSave = false;
    const saveEntry = async ({ force = false } = {}) => {
      if (!saveBtn) return;
      if (saveInFlight) {
        saveQueued = true;
        return;
      }
      const val = ta.value;
      const dirty = val !== ta.dataset.origVal;
      if (!dirty && !force) return;
      if (!dirty && !val.trim()) {
        ta.focus();
        return toast("请先输入译文", "err");
      }
      saveInFlight = true;
      saveBtn.disabled = true;
      saveBtn.textContent = "保存中…";
      try {
        const res = await api(`/api/projects/${rowProject}/entries/${id}`, {
          method: "PATCH",
          body: { translation: val },
        });
        ta.dataset.origVal = res.entry.translation;
        if (ta.value !== val) {
          ta.classList.add("dirty");
          saveBtn.classList.add("save-active");
          saveBtn.textContent = "保存";
          saveQueued = true;
          return;
        }
        if (rowProject !== state.project?.id) return;
        ta.classList.remove("dirty");
        saveBtn.classList.remove("save-active");
        state.stats = res.stats;
        if (entryObj) Object.assign(entryObj, res.entry);
        renderWorkbench();
        const badges = row.querySelector(".entry-badges");
        badges.innerHTML = buildEntryBadgesHtml(res.entry);
        syncPrevUI(res.entry);
        row.classList.remove("just-saved");
        void row.offsetWidth;
        row.classList.add("just-saved");
        setTimeout(() => row.classList.remove("just-saved"), 950);
        clearTimeout(saveFlashTimer);
        saveBtn.textContent = "已保存";
        saveFlashTimer = setTimeout(() => {
          if (saveBtn) saveBtn.textContent = "保存";
        }, 1200);
        sfx.save();
        toast("译文已保存");
      } catch (err) {
        saveBtn.textContent = "保存";
        toast(err.message, "err");
      } finally {
        saveInFlight = false;
        saveBtn.disabled = false;
        if (saveQueued) {
          saveQueued = false;
          if (ta.value !== ta.dataset.origVal) await saveEntry();
        }
        if (afterSave && !saveInFlight) {
          const action = afterSave;
          afterSave = null;
          action.removeAttribute("aria-busy");
          if (row.isConnected && !ta.classList.contains("dirty") && rowProject === state.project?.id) action.click();
        }
      }
    };

    ta.addEventListener("input", () => {
      autoResize();
      const dirty = ta.value !== ta.dataset.origVal;
      ta.classList.toggle("dirty", dirty);
      if (saveBtn) {
        saveBtn.classList.toggle("save-active", dirty);
        if (dirty) {
          clearTimeout(saveFlashTimer);
          saveBtn.textContent = "保存";
        }
      }
    });

    ta.addEventListener("keydown", (ev) => {
      if (ev.isComposing) return;
      if (ev.altKey && ["ArrowUp","ArrowDown"].includes(ev.key)) {
        ev.preventDefault();
        const rows = allTextareas.filter(t => !t.disabled);
        const next = rows[rows.indexOf(ta) + (ev.key === "ArrowDown" ? 1 : -1)];
        if (next) next.focus();
        else toast("已到本页边界");
        return;
      }
      if ((ev.ctrlKey || ev.metaKey) && ["enter","s"].includes(ev.key.toLowerCase())) {
        ev.preventDefault();
        saveEntry({ force: true });
      }
    });
    ta.addEventListener("blur", () => {
      if (suppressBlurSave || !ta.isConnected || !row.isConnected) return;
      if (!saveInFlight && ta.value !== ta.dataset.origVal) saveEntry({ force: false });
    });

    if (saveBtn) {
      saveBtn.addEventListener("mousedown", (ev) => ev.preventDefault());
      saveBtn.addEventListener("click", () => saveEntry({ force: true }));
    }

    if (retransBtn) {
      retransBtn.addEventListener("click", async () => {
        ta.readOnly = true;
        retransBtn.disabled = true;
        retransBtn.textContent = "翻译中…";
        try {
          const res = await api(`/api/projects/${rowProject}/entries/${id}/retranslate`, {
            method: "POST",
            body: {},
          });
          ta.value = res.entry.translation;
          ta.dataset.origVal = res.entry.translation;
          ta.classList.remove("dirty");
          autoResize();
          if (state.project?.id !== rowProject) return;
          state.stats = res.stats;
          if (entryObj) Object.assign(entryObj, res.entry);
          row.querySelector(".entry-badges").innerHTML = buildEntryBadgesHtml(res.entry);
          syncPrevUI(res.entry);
          renderWorkbench();
          if (res.ok) sfx.save();
          toast(res.ok ? "重译完成并同步" : `重译提醒：${res.note}`, res.ok ? "ok" : "err");
        } catch (err) {
          toast(err.message, "err");
        } finally {
          ta.readOnly = false;
          retransBtn.disabled = false;
          retransBtn.textContent = "重译";
        }
      });
    }

    if (undoBtn) {
      undoBtn.addEventListener("click", async () => {
        suppressBlurSave = true;
        try {
          const res = await api(`/api/projects/${rowProject}/entries/${id}/restore`, { method: "POST" });
          if (state.project?.id !== rowProject) return;
          ta.value = res.entry?.translation ?? ta.dataset.origVal;
          ta.dataset.origVal = ta.value;
          ta.classList.remove("dirty");
          state.stats = res.stats;
          sfx.save();
          loadEntries();
          toast("已还原上一版译文并同步");
        } catch (err) {
          suppressBlurSave = false;
          toast(err.message, "err");
        }
      });
    }

    if (termBtn && entryObj) {
      termBtn.addEventListener("click", async () => {
        const origText = (entryObj.original || "").trim();
        const trText = (ta.value || "").trim();
        if (!origText) return;
        // Short phrase with translation -> add directly; long sentence -> prefill Glossary tab so user trims exact term
        if (origText.length <= 28 && trText && trText.length <= 28) {
          try {
            const res = await api(`/api/projects/${rowProject}/glossary`, {
              method: "POST",
              body: { term: origText, translation: trText, category: "术语" },
            });
            if (rowProject !== state.project?.id) return;
            sfx.save();
            if ((res.impacted_count || 0) > 0) {
              state.glossaryImpact = { term: origText, translation: trText, count: res.impacted_count };
              toast(`已加入术语表（发现 ${res.impacted_count} 条旧译可在术语页一键同步）`);
            } else {
              toast(`已加入术语表：${origText} → ${trText}`);
            }
          } catch (err) {
            toast(err.message, "err");
          }
        } else {
          sfx.tap();
          state.glossarySubtab = "project-glossary";
          $$(".subtab").forEach((b) => b.classList.toggle("active", b.dataset.subtab === "project-glossary"));
          switchTab("glossary");
          $("#term-src").value = origText.slice(0, 60);
          $("#term-dst").value = trText.slice(0, 60);
          $("#term-src").focus();
          toast("已带入术语表单，请截取需要固定的专名后添加");
        }
      });
    }

    if (skipBtn) {
      skipBtn.addEventListener("click", async () => {
        suppressBlurSave = true;
        try {
          const res = await api(`/api/projects/${rowProject}/entries/${id}/skip`, { method: "POST" });
          if (state.project?.id !== rowProject) return;
          ta.dataset.origVal = ta.value;
          ta.classList.remove("dirty");
          state.stats = res.stats;
          sfx.tap();
          loadEntries();
          toast("已设为不翻译，游戏中将保留原文");
        } catch (err) {
          suppressBlurSave = false;
          toast(err.message, "err");
        }
      });
    }

    if (unskipBtn) {
      unskipBtn.addEventListener("click", async () => {
        try {
          const res = await api(`/api/projects/${rowProject}/entries/${id}/unskip`, { method: "POST" });
          if (state.project?.id !== rowProject) return;
          state.stats = res.stats;
          sfx.tap();
          loadEntries();
          toast("已恢复该词条");
        } catch (err) {
          toast(err.message, "err");
        }
      });
    }

    if (exclBtn && entryObj) {
      exclBtn.addEventListener("click", async () => {
        let line = (entryObj.original || "").trim();
        if (!line) return;
        if (line.length > 200) {
          toast("该词条较长，请在排除规则窗口中输入要匹配的关键词");
          $("#btn-open-exclusions")?.click();
          return;
        }
        // Wrap multiline or prefix-sensitive literals (#, //, re:) as single-line exact regex so modal round-trip stays intact
        if (/[\r\n]/.test(line) || /^(?:re:|#|\/\/)/i.test(line)) {
          const escaped = line
            .replace(/[.*+?^${}()|[\]\\]/g, "\\$&")
            .replace(/\r/g, "\\r")
            .replace(/\n/g, "\\n");
          line = `re:^${escaped}$`;
        }
        if (line.length > 256) {
          toast("转义后规则超出长度上限，请在排除规则窗口中手动添加关键词", "err");
          $("#btn-open-exclusions")?.click();
          return;
        }
        const curSrc = Array.isArray(state.exclusions?.source_patterns)
          ? [...state.exclusions.source_patterns]
          : [];
        const curOut = Array.isArray(state.exclusions?.output_patterns)
          ? [...state.exclusions.output_patterns]
          : [];
        if (!curSrc.includes(line)) curSrc.push(line);
        suppressBlurSave = true;
        try {
          const res = await api(`/api/projects/${rowProject}/exclusions`, {
            method: "PUT",
            body: {
              source_patterns: curSrc,
              output_patterns: curOut,
              apply_existing: true,
            },
          });
          if (rowProject !== state.project?.id) return;
          state.exclusions = res.rules || { source_patterns: curSrc, output_patterns: curOut };
          if (res.stats) state.stats = res.stats;
          renderExclusionBadge();
          renderWorkbench();
          loadEntries({ skipWorkbench: true });
          sfx.tap();
          toast("已加入原文排除规则并跳过");
        } catch (err) {
          toast(err.message, "err");
        }
      });
    }
  });

  // Pagination + Page Jump
  const { offset, limit, total } = state.editor;
  const totalPages = Math.max(1, Math.ceil(total / limit));
  const curPage = Math.min(totalPages, Math.floor(offset / limit) + 1);
  const start = total ? offset + 1 : 0;
  const end = Math.min(offset + limit, total);
  $("#editor-page-info").textContent = `显示 ${start}–${end} / 共 ${total} 条`;
  $("#editor-page-jump").value = String(curPage);
  $("#editor-page-jump").max = String(totalPages);
  $("#editor-page-total").textContent = `/ ${totalPages}`;
  $("#btn-prev-page").disabled = offset <= 0;
  $("#btn-next-page").disabled = offset + limit >= total;
  updateBulkDock();
}

/* ── Glossary & Memory (with Impact Propagation) ───────────────────── */

const GLOSSARY_CATS = ["术语", "角色", "地名", "物品", "UI"];

function renderGlossaryImpactBanner() {
  const banner = $("#glossary-impact-banner");
  const info = state.glossaryImpact;
  if (!banner) return;
  if (!info || !info.count || !state.project || state.glossarySubtab !== "project-glossary") {
    banner.hidden = true;
    return;
  }
  $("#glossary-impact-text").textContent =
    `检测到 ${info.count} 条已译词条包含「${info.term}」但尚未使用新译名「${info.translation}」，可一键按新术语统一重译并同步到游戏。`;
  banner.hidden = false;
}

async function refreshGlossaryCounts() {
  try {
    const pid = state.project ? encodeURIComponent(state.project.id) : "";
    const sum = await api(`/api/glossary/summary?project_id=${pid}`);
    $("#cnt-proj-glossary").textContent = sum.project_glossary ?? 0;
    $("#cnt-glob-glossary").textContent = sum.global_glossary ?? 0;
    $("#cnt-global-memory").textContent = sum.global_memory ?? 0;
  } catch {
    // ignore
  }
}

function queueEdits(save) {
  let pending = Promise.resolve();
  return () => {
    pending = pending.then(save).catch(err => toast(err.message, "err"));
    return pending;
  };
}

async function loadGlossaryView() {
  const reqSeq = ++_glossaryReqSeq;
  const sub = state.glossarySubtab;
  const isMem = sub === "global-memory";
  $("#panel-glossary").hidden = isMem;
  $("#panel-memory").hidden = !isMem;
  $("#btn-glossary-import").hidden = isMem;
  renderGlossaryImpactBanner();
  refreshGlossaryCounts();

  if (isMem) {
    const q = encodeURIComponent($("#memory-search").value.trim());
    let data;
    try {
      data = await api(`/api/memory?search=${q}`);
    } catch (err) {
      if (reqSeq === _glossaryReqSeq) toast(err.message, "err");
      return;
    }
    if (reqSeq !== _glossaryReqSeq) return;
    const list = $("#memory-list");
    if (!data.items.length) {
      list.innerHTML = `<div class="feed-empty">暂无跨游戏翻译记忆。确认或修改译文后会自动沉淀到这里。</div>`;
      return;
    }
    list.innerHTML = data.items
      .map(
        (m) => `
        <div class="simple-row" data-mem-hash="${escapeHtml(m.src_hash)}" data-mem-lang="${escapeHtml(m.target_lang || "")}">
          <span class="feed-orig" title="${escapeHtml(m.original)}">${escapeHtml(m.original)}</span>
          <input class="inline-edit-input mem-tr-input" value="${escapeHtml(m.translation)}" data-orig="${escapeHtml(m.translation)}" />
          <span class="badge">${m.source === "manual" ? "已修改" : "AI"}</span>
          <button class="btn-icon-sm danger-hover" data-del-mem="${escapeHtml(m.src_hash)}" data-del-lang="${escapeHtml(m.target_lang || "")}">删除</button>
        </div>
      `
      )
      .join("");
    $$(".mem-tr-input").forEach((inp) => {
      const saveMem = queueEdits(async () => {
        const val = inp.value.trim();
        if (!val || val === inp.dataset.orig) {
          inp.value = inp.dataset.orig;
          return;
        }
        const rowEl = inp.closest(".simple-row");
        const hash = rowEl.dataset.memHash;
        const target_lang = rowEl.dataset.memLang || undefined;
        try {
          await api(`/api/memory/${hash}`, { method: "PATCH", body: { translation: val, target_lang } });
          inp.dataset.orig = val;
          const badge = rowEl.querySelector(".badge");
          if (badge) badge.textContent = "已修改";
          sfx.save();
          toast("翻译记忆已更新");
        } catch (err) {
          toast(err.message, "err");
          if (inp.value.trim() === val) inp.value = inp.dataset.orig;
        }
      });
      inp.addEventListener("blur", saveMem);
      inp.addEventListener("keydown", (e) => {
        if (e.key === "Enter") {
          e.preventDefault();
          inp.blur();
        }
      });
    });
    $$("[data-del-mem]").forEach((b) =>
      b.addEventListener("click", async () => {
        try {
          const langQ = b.dataset.delLang ? `?target_lang=${encodeURIComponent(b.dataset.delLang)}` : "";
          await api(`/api/memory/${encodeURIComponent(b.dataset.delMem)}${langQ}`, { method: "DELETE" });
          sfx.tap();
          loadGlossaryView();
        } catch (err) {
          toast(err.message, "err");
        }
      })
    );
    return;
  }

  if (sub === "project-glossary" && !state.project) {
    $("#glossary-list").innerHTML = `<div class="feed-empty">请先打开一个游戏项目。</div>`;
    return;
  }
  const baseUrl = sub === "project-glossary" ? `/api/projects/${state.project.id}/glossary` : "/api/glossary";
  const q = encodeURIComponent($("#glossary-search").value.trim());
  let data;
  try {
    data = await api(`${baseUrl}?search=${q}`);
  } catch (err) {
    if (reqSeq === _glossaryReqSeq) toast(err.message, "err");
    return;
  }
  if (reqSeq !== _glossaryReqSeq) return;
  const list = $("#glossary-list");
  if (!data.items.length) {
    list.innerHTML = `<div class="feed-empty">${q ? "未找到匹配的术语。" : "暂无术语。添加角色名或专有名词后，实时翻译与审校会自动保持精准一致。"}</div>`;
    return;
  }
  list.innerHTML = data.items
    .map((g) => {
      const catOpts = GLOSSARY_CATS.map(
        (c) => `<option value="${c}" ${g.category === c ? "selected" : ""}>${c}</option>`
      ).join("");
      return `
        <div class="simple-row" data-term-id="${g.id}">
          <input class="inline-edit-input term-src-edit" value="${escapeHtml(g.term)}" data-orig="${escapeHtml(g.term)}" />
          <input class="inline-edit-input term-dst-edit" value="${escapeHtml(g.translation)}" data-orig="${escapeHtml(g.translation)}" />
          <select class="inline-edit-select term-cat-edit" data-orig="${escapeHtml(g.category)}">${catOpts}</select>
          <button class="btn-icon-sm danger-hover" data-del-term="${g.id}">删除</button>
        </div>
      `;
    })
    .join("");

  $$("#glossary-list .simple-row").forEach((row) => {
    const id = row.dataset.termId;
    const srcInp = row.querySelector(".term-src-edit");
    const dstInp = row.querySelector(".term-dst-edit");
    const catSel = row.querySelector(".term-cat-edit");
    const saveTerm = queueEdits(async () => {
      const term = srcInp.value.trim();
      const translation = dstInp.value.trim();
      const category = catSel.value;
      if (term === srcInp.dataset.orig && translation === dstInp.dataset.orig && category === catSel.dataset.orig) {
        return;
      }
      if (!term || !translation) {
        srcInp.value = srcInp.dataset.orig;
        dstInp.value = dstInp.dataset.orig;
        return toast("原文和译名均不能为空", "err");
      }
      try {
        const res = await api(`${baseUrl}/${id}`, { method: "PUT", body: { term, translation, category } });
        if (reqSeq !== _glossaryReqSeq) return;
        srcInp.dataset.orig = term;
        dstInp.dataset.orig = translation;
        catSel.dataset.orig = category;
        sfx.save();
        if (sub === "project-glossary" && (res.impacted_count || 0) > 0) {
          state.glossaryImpact = { term, translation, count: res.impacted_count };
          renderGlossaryImpactBanner();
          toast(`术语已更新（发现 ${res.impacted_count} 条旧译可一键同步）`);
        } else {
          toast("术语已更新");
        }
      } catch (err) {
        toast(err.message, "err");
        if (srcInp.value.trim() !== term || dstInp.value.trim() !== translation) return;
        srcInp.value = srcInp.dataset.orig;
        dstInp.value = dstInp.dataset.orig;
        catSel.value = catSel.dataset.orig;
      }
    });
    [srcInp, dstInp].forEach((inp) => {
      inp.addEventListener("blur", saveTerm);
      inp.addEventListener("keydown", (e) => {
        if (e.key === "Enter") {
          e.preventDefault();
          inp.blur();
        }
      });
    });
    catSel.addEventListener("change", saveTerm);
  });

  $$("[data-del-term]").forEach((b) =>
    b.addEventListener("click", async () => {
      try {
        await api(`${baseUrl}/${encodeURIComponent(b.dataset.delTerm)}`, { method: "DELETE" });
        sfx.tap();
        loadGlossaryView();
      } catch (err) {
        toast(err.message, "err");
      }
    })
  );
}

/* ── Settings & Font Studio ────────────────────────────────────────── */

function registerFontFaces(fonts) {
  let styleEl = document.getElementById("ul10n-font-faces");
  if (!styleEl) {
    styleEl = document.createElement("style");
    styleEl.id = "ul10n-font-faces";
    document.head.appendChild(styleEl);
  }
  const safeIdRe = /^[A-Za-z0-9_-]{1,64}$/;
  const safeUrlRe = /^\/[A-Za-z0-9_./-]{1,200}$/;
  const rules = (fonts || [])
    .filter((f) => f.has_preview && safeIdRe.test(String(f.id || "")) && safeUrlRe.test(String(f.preview_url || "")))
    .map(
      (f) =>
        `@font-face { font-family: "ul10n-font-${f.id}"; src: url("${f.preview_url}"); font-display: swap; }`
    );
  styleEl.textContent = rules.join("\n");
}

function applyFontPreview(fontOpt) {
  const line = $("#fp-sample-line");
  const cap = $("#font-preview-caption");
  if (!fontOpt) return;
  const family = fontOpt.has_preview
    ? `"ul10n-font-${fontOpt.id}", "Microsoft YaHei", sans-serif`
    : `"Microsoft YaHei", sans-serif`;
  if (line) line.style.fontFamily = family;
  if (cap) {
    cap.textContent = `${fontOpt.name} · ${fontOpt.desc || fontOpt.tag}`;
  }
}

function renderFontPicker() {
  const box = $("#font-picker-list");
  if (!box) return;
  const fonts = state.fonts || [];
  if (!fonts.length) {
    box.innerHTML = `<div class="muted-hint">未检测到可用字体包</div>`;
    return;
  }
  const activeId = state.settings?.font_id || fonts[0].id;
  const activeOpt = fonts.find((f) => f.id === activeId) || fonts[0];

  box.innerHTML = fonts
    .map((f) => {
      const isAct = f.id === activeOpt.id;
      const nameStyle = f.has_preview
        ? `style='font-family: "ul10n-font-${escapeHtml(f.id)}", sans-serif'`
        : "";
      return `
        <button type="button" class="font-option-card ${isAct ? "active" : ""}" data-font-id="${escapeHtml(f.id)}" role="radio" aria-checked="${isAct}">
          <div class="font-option-main">
            <div class="font-option-head">
              <span class="font-option-name" ${nameStyle}>${escapeHtml(f.name)}</span>
              <span class="font-option-tag">${escapeHtml(f.tag)}</span>
            </div>
            <span class="font-option-desc">${escapeHtml(f.desc)}</span>
          </div>
          <span class="font-option-radio" aria-hidden="true"></span>
        </button>
      `;
    })
    .join("");

  applyFontPreview(activeOpt);

  $$("#font-picker-list .font-option-card").forEach((btn) => {
    btn.addEventListener("click", async () => {
      const fid = btn.dataset.fontId;
      const opt = fonts.find((f) => f.id === fid);
      if (!opt) return;
      if (state.settings?.font_id === fid) {
        sfx.tap();
        applyFontPreview(opt);
        return;
      }
      sfx.tap();
      const prevFontId = state.settings?.font_id || activeId;
      if (state.settings) state.settings.font_id = fid;
      renderFontPicker();
      try {
        const res = await api("/api/settings", {
          method: "PUT",
          body: { font_id: fid },
        });
        state.settings = res.settings;
        renderFontPicker();
        sfx.save();
        if (res.font_sync_error) {
          toast(`字体已切换为「${opt.name}」，但同步到游戏失败：${res.font_sync_error}`, "err");
        } else if (res.font_synced) {
          toast(`游戏显示字体已切换为「${opt.name}」并同步到当前游戏（重启游戏生效）`);
        } else {
          toast(`游戏显示字体已切换为「${opt.name}」`);
        }
      } catch (err) {
        if (state.settings) state.settings.font_id = prevFontId;
        renderFontPicker();
        toast(err.message, "err");
      }
    });
  });
}

let apiDraftVersion = 0;
let savedDraftVersion = 0;

let modelFiles = [];
function renderModels() {
  const supported = Object.hasOwn(state.settings?.translate_role || {}, "local_model");
  $("#restart-notice").hidden = supported;
  $("#model-library").hidden = !supported;
  $("#btn-repair-dialogue").hidden = !supported;
  if (!supported) return;
  for (const [id, role] of [["#local-tr","translate_role"],["#local-rs","reason_role"]]) {
    const selected = state.settings[role].local_model || "";
    const select = $(id);
    select.replaceChildren(new Option("自动选择", ""));
    for (const m of modelFiles) select.add(new Option(m.name, m.name));
    if (selected && !modelFiles.some(m => m.name === selected)) select.add(new Option(selected + "（未找到）", selected));
    select.value = selected;
  }
  $("#model-list").innerHTML = modelFiles.map(m =>
    `<div class="model-line"><span>${escapeHtml(m.name)}</span><span>${(m.bytes / 1048576).toFixed(0)} MB</span>
      <button class="btn btn-ghost btn-sm" data-remove-model="${escapeHtml(m.name)}">移除</button></div>`
  ).join("") || '<p class="muted-hint">目录中没有 GGUF 文件。</p>';
}

async function updateModels(operation) {
  const status = $("#model-feedback");
  try {
    const data = await operation();
    modelFiles = data.models;
    state.runtime = data.runtime;
    renderModels();
    renderRuntime();
    return true;
  } catch (err) {
    status.textContent = err.message;
    toast(err.message, "err");
    return false;
  }
}

function bindModelLibrary() {
  const url = "/api/local-models";
  const status = $("#model-feedback");
  const input = $("#model-files");
  $("#btn-refresh-models").onclick = async () => {
    if (await updateModels(() => api(url))) status.textContent = "已刷新，共 " + modelFiles.length + " 个本地模型";
  };
  $("#btn-add-model").onclick = () => input.click();
  input.onchange = async () => {
    const files = [...input.files];
    input.value = "";
    if (!files.length) return;
    $("#btn-add-model").disabled = true;
    let done = 0;
    let failed = 0;
    try {
      for (const file of files) {
        status.textContent = "正在复制 " + file.name + "…";
        const ok = await updateModels(() => api(url + "?name=" + encodeURIComponent(file.name), {
          method: "POST", headers: {"Content-Type":"application/octet-stream"}, body: file,
        }));
        if (ok) done++;
        else failed++;
      }
      if (failed === 0 && done > 0) {
        status.textContent = "已添加 " + done + " 个模型，请在上方选择用途。";
      } else if (done > 0) {
        status.textContent = "已添加 " + done + " 个模型，" + failed + " 个复制失败。";
      } else {
        status.textContent = "模型添加失败，请确认文件为有效 .gguf 且未超过上限。";
      }
    } finally { $("#btn-add-model").disabled = false; }
  };
  $("#model-list").onclick = async e => {
    const name = e.target.closest("[data-remove-model]")?.dataset.removeModel;
    if (!name || !confirm("将 " + name + " 移到 models/.removed/ ？可从该目录重新添加。")) return;
    if (await updateModels(() => api(url + "?name=" + encodeURIComponent(name), {method:"DELETE"}))) {
      status.textContent = name + " 已移到 models/.removed/";
    }
  };
  for (const [id, role] of [["#local-tr","translate_role"],["#local-rs","reason_role"]]) {
    const select = $(id);
    select.onchange = async () => {
      select.disabled = true;
      try {
        const res = await api("/api/settings", {method:"PUT", body:{[role]:{local_model:select.value}}});
        state.settings = res.settings;
        state.runtime = res.runtime;
        renderRuntime();
        status.textContent = "已保存。下次启动时加载所选模型。";
      } catch (err) { toast(err.message, "err"); }
      finally { select.disabled = false; renderModels(); }
    };
  }
}

function renderSettings() {
  const s = state.settings;
  if (!s) return;
  renderModels();
  const mode = s.translate_role?.mode || "local";
  $$("#seg-mode button").forEach((b) => b.classList.toggle("active", b.dataset.val === mode));
  $("#settings-local-panel").hidden = mode !== "local";
  $("#settings-api-panel").hidden = mode !== "api";

  $$("#seg-hardware button").forEach((b) => b.classList.toggle("active", b.dataset.val === s.hardware_mode));
  $$("#seg-quote-style button").forEach((b) => b.classList.toggle("active", b.dataset.val === (s.quote_style || "auto")));
  $("#chk-disable-reasoning").checked = Boolean(s.disable_reasoning);
  $("#chk-auto-sync").checked = Boolean(s.auto_sync_xuat);
  $("#chk-sound-effects").checked = s.sound_effects !== false;
  const hkSel = $("#sel-overlay-hotkey");
  if (hkSel) hkSel.value = s.overlay_hotkey || "Alt+L";
  const showOrigChk = $("#chk-overlay-show-original");
  if (showOrigChk) showOrigChk.checked = s.overlay_show_original !== false;
  const cloudConcSel = $("#sel-cloud-concurrency");
  if (cloudConcSel) cloudConcSel.value = String(s.cloud_concurrency || 5);
  const localConcSel = $("#sel-local-concurrency");
  if (localConcSel) localConcSel.value = String(s.local_concurrency || 2);

  if (apiDraftVersion === savedDraftVersion) {
    $("#api-tr-url").value = s.translate_role?.base_url || "";
    $("#api-tr-model").value = s.translate_role?.model || "";
    $("#api-tr-key").value = s.translate_role?.api_key || "";
    $("#api-rs-url").value = s.reason_role?.base_url || "";
    $("#api-rs-model").value = s.reason_role?.model || "";
    $("#api-rs-key").value = s.reason_role?.api_key || "";
  }

  applyTheme(s.theme);
  applySoundUI(s.sound_effects);
  applyReasoningMode(s.disable_reasoning);
  applyHotkeyLabels(s.overlay_hotkey || "Alt+L");
  renderFontPicker();
  renderRuntime();
}

async function saveSettingsFromUI({ silent = false } = {}) {
  const mode = $("#seg-mode button.active")?.dataset.val || "local";
  const hardware_mode = $("#seg-hardware button.active")?.dataset.val || "auto";
  const theme = $("#seg-theme button.active")?.dataset.val || "dark";
  const quote_style = $("#seg-quote-style button.active")?.dataset.val || "auto";
  const overlay_hotkey = $("#sel-overlay-hotkey")?.value || "Alt+L";
  const overlay_show_original = $("#chk-overlay-show-original")
    ? Boolean($("#chk-overlay-show-original").checked)
    : true;
  const cloud_concurrency = Number($("#sel-cloud-concurrency")?.value || 5) || 5;
  const local_concurrency = Number($("#sel-local-concurrency")?.value || 2) || 2;
  const rsUrl = $("#api-rs-url").value.trim();
  const rsModel = $("#api-rs-model").value.trim();
  const rsKey = $("#api-rs-key").value.trim();
  const trUrl = $("#api-tr-url").value.trim();
  const trModel = $("#api-tr-model").value.trim();
  const trKey = $("#api-tr-key").value.trim();

  const payload = {
    theme,
    hardware_mode,
    quote_style,
    overlay_hotkey,
    overlay_show_original,
    cloud_concurrency,
    local_concurrency,
    disable_reasoning: $("#chk-disable-reasoning").checked,
    sound_effects: $("#chk-sound-effects").checked,
    auto_sync_xuat: $("#chk-auto-sync").checked,
    font_id: state.settings?.font_id || "notoserif",
    translate_role: {
      ...(state.settings?.translate_role || {}),
      mode,
      base_url: trUrl,
      model: trModel,
      api_key: trKey,
    },
    reason_role: {
      ...(state.settings?.reason_role || {}),
      mode,
      base_url: rsUrl,
      model: rsModel,
      api_key: rsKey,
    },
  };
  try {
    const version = apiDraftVersion;
    const res = await api("/api/settings", { method: "PUT", body: payload });
    savedDraftVersion = version;
    state.settings = res.settings;
    state.runtime = res.runtime;
    renderSettings();
    if (!silent) {
      sfx.save();
      toast("设置已保存并立即生效");
    }
    return true;
  } catch (err) {
    toast(err.message, "err");
    return false;
  }
}

/* ── SSE Live Stream ───────────────────────────────────────────────── */

let _eventSource = null;
let _sseReconnectTimer = null;
let _sseReconnectDelay = 1200;

function updateSsePill(connected, label = "重连中…") {
  const pill = $("#sse-status-pill");
  if (!pill) return;
  pill.hidden = Boolean(connected);
  if (!connected) {
    const lbl = pill.querySelector(".sse-label");
    if (lbl) lbl.textContent = label;
  }
}

function connectEvents() {
  if (_eventSource) {
    try {
      _eventSource.close();
    } catch {
      // ignore
    }
    _eventSource = null;
  }
  clearTimeout(_sseReconnectTimer);
  _sseReconnectTimer = null;

  const es = new EventSource("/api/events");
  _eventSource = es;
  let openedOnce = false;

  es.onopen = async () => {
    sseConnected = true;
    _sseReconnectDelay = 1200;
    updateSsePill(true);
    if (!openedOnce) {
      openedOnce = true;
      return;
    }
    try {
      const cur = await api("/api/tasks/current");
      applyTaskState(cur.task);
      scheduleLiveSync({ immediate: true });
    } catch {
      // ignore reconnect sync errors
    }
  };

  es.onerror = () => {
    sseConnected = false;
    if (es.readyState === EventSource.CLOSED) {
      updateSsePill(false, "已断开");
      clearTimeout(_sseReconnectTimer);
      const waitMs = _sseReconnectDelay;
      _sseReconnectDelay = Math.min(15000, Math.round(_sseReconnectDelay * 1.7));
      _sseReconnectTimer = setTimeout(() => {
        if (_eventSource === es) connectEvents();
      }, waitMs);
    } else {
      updateSsePill(false, "重连中…");
    }
  };

  es.onmessage = (ev) => {
    let msg;
    try {
      msg = JSON.parse(ev.data);
    } catch {
      return;
    }
    if (msg.type === "hello") {
      sseConnected = true;
      updateSsePill(true);
      state.runtime = msg.data.runtime;
      applyTaskState(msg.data.task);
      renderRuntime();
    } else if (msg.type === "runtime_status") {
      state.runtime = msg.data;
      renderRuntime();
    } else if (msg.type === "task_progress") {
      applyTaskState(msg.data);
      const now = Date.now();
      if (state.project && now - lastProgressSyncAt > 1200) {
        lastProgressSyncAt = now;
        scheduleLiveSync();
      }
    } else if (msg.type === "task_done") {
      applyTaskState(msg.data);
      if (msg.data.status === "completed") sfx.done();
      if (msg.data.message) {
        toast(msg.data.message, msg.data.status === "failed" ? "err" : "ok");
      }
      if (state.project && msg.data.project_id === state.project.id) {
        scheduleLiveSync({ immediate: true });
      }
    } else if (msg.type === "live_entry") {
      const entry = msg.data.entry;
      if (state.project && msg.data.project_id === state.project.id && entry) {
        state.freshEntryIds.add(entry.id);
        state.liveFeed = [entry, ...state.liveFeed.filter((x) => x.id !== entry.id)].slice(0, 30);
        if (msg.data.stats) state.stats = msg.data.stats;
        if (!msg.data.from_cache && entry.source === "xuat_live") sfx.live();
        if (!liveFrame) {
          liveFrame = requestAnimationFrame(() => {
            liveFrame = 0;
            renderWorkbench();
          });
        }
        scheduleLiveSync();
      }
    } else if (msg.type === "context_updated") {
      if (state.project && msg.data.project_id === state.project.id) {
        state.context = msg.data.context;
        renderContextCard();
      }
    }
  };
}

window.addEventListener("pagehide", () => {
  clearTimeout(_sseReconnectTimer);
  if (_eventSource) {
    try {
      _eventSource.close();
    } catch {
      // ignore
    }
    _eventSource = null;
  }
});

/* ── Modals & Actions ──────────────────────────────────────────────── */

let _modalPrevFocus = null;

function openModal(id) {
  const modal = $(`#${id}`);
  if (!modal) return;
  if (!_modalPrevFocus && document.activeElement instanceof HTMLElement) {
    _modalPrevFocus = document.activeElement;
  }
  modal.hidden = false;
  // Prioritize form controls over the top-right ✕ close button so Enter never dismisses the modal by accident
  const firstInput =
    modal.querySelector("input:not([type=hidden]):not(:disabled), textarea:not(:disabled), select:not(:disabled)") ||
    modal.querySelector("button:not([data-close-modal]):not(:disabled)") ||
    modal.querySelector("button:not(:disabled)");
  if (firstInput instanceof HTMLElement) {
    requestAnimationFrame(() => firstInput.focus());
  }
}

function closeModal(id) {
  const modal = $(`#${id}`);
  if (modal) modal.hidden = true;
  if (!document.querySelector(".modal-backdrop:not([hidden])") && _modalPrevFocus) {
    const prev = _modalPrevFocus;
    _modalPrevFocus = null;
    if (prev.isConnected) prev.focus();
  }
}

function closeAllModals() {
  $$(".modal-backdrop").forEach((m) => (m.hidden = true));
  if (_modalPrevFocus) {
    const prev = _modalPrevFocus;
    _modalPrevFocus = null;
    if (prev.isConnected) prev.focus();
  }
}

async function downloadFile(url, fallbackName, btn = null) {
  if (btn) btn.disabled = true;
  try {
    const resp = await fetch(url, {
      headers: SESSION_TOKEN ? { "X-UL10n-Token": SESSION_TOKEN } : {},
    });
    if (!resp.ok) {
      let msg = `导出失败 (${resp.status})`;
      try {
        const data = await resp.json();
        if (data?.detail) msg = data.detail;
      } catch {
        // ignore non-json error body
      }
      throw new Error(msg);
    }
    const blob = await resp.blob();
    let filename = fallbackName;
    const disp = resp.headers.get("Content-Disposition") || "";
    const utf8Match = /filename\*=UTF-8''([^;\n]+)/i.exec(disp);
    const asciiMatch = /filename="([^"]+)"/i.exec(disp);
    if (utf8Match) {
      try {
        filename = decodeURIComponent(utf8Match[1]);
      } catch {
        filename = fallbackName;
      }
    } else if (asciiMatch) {
      filename = asciiMatch[1];
    }
    const objUrl = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = objUrl;
    a.download = filename;
    document.body.appendChild(a);
    a.click();
    a.remove();
    setTimeout(() => URL.revokeObjectURL(objUrl), 10000);
    return true;
  } catch (err) {
    toast(err.message, "err");
    return false;
  } finally {
    if (btn) {
      btn.disabled = false;
    }
  }
}

let openingGame = false;
function openFeedback(message, busy = false, error = false) {
  openingGame = busy;
  for (const element of [$("#empty-open-status"), $("#modal-open-status")]) {
    element.textContent = message;
    element.classList.toggle("failed", error);
  }
  for (const btn of [$("#btn-empty-pick"), $("#btn-modal-native-pick"), $("#btn-empty-open-path"),
                     $("#btn-modal-open-confirm"), $("#btn-open-game")]) {
    btn.disabled = busy;
  }
  if (error) toast(message, "err");
}

async function openGameDir(dirPath, browse = false) {
  if (openingGame) return;
  const modal = $("#modal-open-path");
  const inModal = !modal.hidden;
  const input = inModal ? $("#modal-path-input") : $("#input-empty-path");
  if (quickDirty()) {
    if (inModal) closeModal("modal-open-path");
    switchTab("workbench");
    $("#quick-translation").focus();
    return toast("请先保存正在校对的译文，再打开游戏。", "err");
  }
  try {
    if (browse) {
      openFeedback("等待系统选择文件夹… 如果窗口被遮挡，请按 Alt+Tab 切换。", true);
      const res = await api("/api/projects/pick-folder", { method: "POST", body: {game_dir: input.value.trim()} });
      if (inModal && modal.hidden) return openFeedback("");
      if (!res.path) {
        input.focus();
        return openFeedback("已取消选择。可以重新浏览或直接粘贴路径。");
      }
      dirPath = res.path;
      input.value = dirPath;
    }
    const path = dirPath?.trim();
    if (!path) {
      input.focus();
      return openFeedback("请填写游戏目录或选择文件夹。", false, true);
    }
    openFeedback("正在读取游戏目录和词条…", true);
    const res = await api("/api/projects/open", { method: "POST", body: { game_dir: path } });
    const projRes = await api("/api/projects");
    state.projects = projRes.projects || [];
    if (!await selectProject(res.project.id)) return openFeedback("未能切换游戏，请重新打开。", false, true);
    switchTab("workbench");
    openFeedback("");
    closeModal("modal-open-path");
    const imp = res.imported?.added || 0;
    sfx.save();
    toast(imp ? `已打开「${res.project.name}」，读取词条 ${imp} 条` : `已打开「${res.project.name}」`);
  } catch (err) {
    openFeedback(err.message || "打开失败，请检查选择的路径。", false, true);
    input.focus();
  }
}

function nativePickAndOpen() {
  return openGameDir("", true);
}

function openCmdPalette() {
  const noReason = Boolean(state.settings?.disable_reasoning);
  const soundOn = state.settings?.sound_effects !== false;
  const hk = state.settings?.overlay_hotkey || "Alt+L";
  const actions = [
    { label: "打开 Unity 游戏文件夹", run: () => openModal("modal-open-path") },
    { label: "前往工作台", run: () => switchTab("workbench") },
    { label: noReason ? "前往译文编辑（查看与修改译文）" : "前往译文审校（查看与修改译文）", run: () => switchTab("editor") },
    { label: "前往术语与记忆", run: () => switchTab("glossary") },
    { label: "前往设置", run: () => switchTab("settings") },
    {
      label: noReason ? "恢复推理与智能审校模式" : "关闭推理与审校（切换为极速直翻）",
      run: () => {
        const chk = $("#chk-disable-reasoning");
        if (chk) {
          chk.checked = !noReason;
          chk.dispatchEvent(new Event("change"));
        }
      },
    },
    { label: soundOn ? "关闭界面交互音效（静音）" : "开启界面交互音效", run: () => $("#btn-sound").click() },
    { label: "切换深色 / 浅色外观", run: () => $("#btn-theme").click() },
  ];
  if (state.project) {
    const projActions = [
      {
        label: noReason
          ? "一键自动汉化（安全扫描+翻译+接入）"
          : "一键自动汉化（安全扫描+语境+翻译+审校+接入）",
        run: () => $("#btn-auto-localize").click(),
      },
      { label: "导出文本、便携工程包 (.ul10n.json) 与离线补丁", run: () => openModal("modal-export") },
      { label: `呼出 / 隐藏游戏内悬浮编辑窗 (${hk})`, run: () => $("#btn-toggle-overlay").click() },
      { label: "管理当前游戏内容排除规则", run: () => $("#btn-open-exclusions")?.click() },
      { label: "批量查找替换译文", run: () => openModal("modal-replace") },
      { label: "启动当前游戏（自动接入并同步最新词典）", run: () => $("#btn-launch-game").click() },
      { label: "扫描安全静态文本", run: () => $("#btn-scan-texts").click() },
      { label: "开始批量翻译待翻词条", run: () => $("#btn-start-translate").click() },
      { label: "清空当前游戏翻译与扫描记录", run: () => openModal("modal-clear") },
    ];
    if (!noReason) {
      projActions.splice(
        7,
        0,
        { label: "智能审校（筛选高风险词条并克制修正）", run: () => $("#btn-start-review").click() },
        { label: "深度全量审校（不跳过短文本）", run: () => $("#btn-review-full").click() },
        { label: "自动识别游戏语境", run: () => $("#btn-infer-context").click() }
      );
    }
    actions.unshift(...projActions);
  }
  let filtered = [];
  let activeIdx = 0;

  const updateActive = () => {
    $$("#cmd-list .cmd-item").forEach((el, idx) => {
      const on = idx === activeIdx;
      el.classList.toggle("is-active", on);
      if (on) el.scrollIntoView({ block: "nearest" });
    });
  };

  const runSelected = (idx) => {
    const item = filtered[idx];
    if (!item) return;
    sfx.tap();
    closeModal("modal-cmd");
    item.run();
  };

  const render = (q = "") => {
    const low = q.trim().toLowerCase();
    filtered = actions.filter((a) => !low || a.label.toLowerCase().includes(low));
    activeIdx = 0;
    if (!filtered.length) {
      $("#cmd-list").innerHTML = `<div class="cmd-empty">未找到匹配的指令</div>`;
      return;
    }
    $("#cmd-list").innerHTML = filtered
      .map(
        (a, i) =>
          `<button type="button" class="cmd-item ${i === 0 ? "is-active" : ""}" data-idx="${i}">${escapeHtml(a.label)}</button>`
      )
      .join("");
    $$("#cmd-list .cmd-item").forEach((btn) => {
      btn.addEventListener("mouseenter", () => {
        activeIdx = Number(btn.dataset.idx);
        updateActive();
      });
      btn.addEventListener("click", () => runSelected(Number(btn.dataset.idx)));
    });
  };
  const cmdInput = $("#cmd-input");
  cmdInput.value = "";
  render();
  openModal("modal-cmd");
  cmdInput.focus();
  cmdInput.oninput = (e) => render(e.target.value);
  cmdInput.onkeydown = (e) => {
    if (!filtered.length) return;
    if (e.key === "ArrowDown") {
      e.preventDefault();
      activeIdx = (activeIdx + 1) % filtered.length;
      updateActive();
    } else if (e.key === "ArrowUp") {
      e.preventDefault();
      activeIdx = (activeIdx - 1 + filtered.length) % filtered.length;
      updateActive();
    } else if (e.key === "Enter") {
      e.preventDefault();
      runSelected(activeIdx);
    }
  };
}

/* ── Event Bindings ────────────────────────────────────────────────── */

function sharedReviewKey() {
  const url = $("#api-rs-url").value.trim();
  const trUrl = $("#api-tr-url").value.trim();
  if (url && url.replace(/\/+$/, "") !== trUrl.replace(/\/+$/, "")) return "";
  return $("#api-tr-key").value.trim();
}

function bindEvents() {
  bindWorkbench();
  bindModelLibrary();
  const unpin = () => {
    pinnedEntry = null;
    $("#editor-search").placeholder = "搜索原文或译文… (按 / 聚焦)";
  };
  $("#editor-search").addEventListener("input", unpin);
  $$("#editor-sources,#editor-filters,#editor-extra-filters,[data-kpi-status]").forEach(el => el.addEventListener("click", unpin, true));
  $("#settings-api-panel").addEventListener("input", () => ++apiDraftVersion);
  $$(".nav-item").forEach((btn) =>
    btn.addEventListener("click", () => {
      if (state.tab !== btn.dataset.tab) sfx.tap();
      if (btn.dataset.tab === "editor" && pinnedEntry) return openEditor();
      switchTab(btn.dataset.tab);
    })
  );

  $("#wb-direct-pill").addEventListener("click", () => {
    sfx.tap();
    switchTab("settings");
    activateAnchor(settingsAnchors[0]);
  });

  $("#project-select").addEventListener("change", (e) => {
    if (e.target.value) {
      sfx.tap();
      selectProject(e.target.value);
    }
  });

  // Clickable KPI stat cards -> jump straight to filtered Editor view
  $$("[data-kpi-status]").forEach((card) => {
    card.addEventListener("click", () => {
      if (!state.project) return;
      sfx.tap();
      const stKey = card.dataset.kpiStatus || "all";
      state.editor.status = stKey;
      state.editor.source = "all";
      state.editor.extraFilter = "";
      state.editor.search = "";
      state.editor.offset = 0;
      const searchEl = $("#editor-search");
      if (searchEl) searchEl.value = "";
      $$("#editor-sources button").forEach((b) => b.classList.toggle("active", b.dataset.source === "all"));
      $$("#editor-filters .pill").forEach((b) => b.classList.toggle("active", b.dataset.status === stKey));
      $$("#editor-extra-filters .pill").forEach((b) => b.classList.toggle("active", b.dataset.extra === ""));
      switchTab("editor");
    });
  });

  $("#wb-source-lang").addEventListener("change", async (e) => {
    if (!state.project) return;
    const prevLang = state.project.source_lang || "auto";
    e.target.disabled = true;
    const source_lang = e.target.value;
    try {
      const res = await api(`/api/projects/${state.project.id}/source-lang`, {
        method: "PATCH",
        body: { source_lang },
      });
      if (state.project?.id !== res.project.id) return;
      Object.assign(state.project, res.project);
      if (res.sync_error) return toast("源语言已保存，插件未同步：" + res.sync_error, "err");
      sfx.save();
      toast(`源语言已改为${SOURCE_LANG_LABELS[source_lang] || source_lang}`);
    } catch (err) {
      e.target.value = prevLang;
      toast(err.message, "err");
    } finally {
      e.target.disabled = false;
    }
  });

  $("#btn-open-game").addEventListener("click", () => {
    sfx.tap();
    if (!openingGame) openFeedback("");
    openModal("modal-open-path");
  });
  $("#btn-empty-pick").addEventListener("click", nativePickAndOpen);
  $("#btn-modal-native-pick").addEventListener("click", nativePickAndOpen);
  $("#btn-empty-open-path").addEventListener("click", () => openGameDir($("#input-empty-path").value));
  $("#input-empty-path").addEventListener("keydown", (e) => {
    if (!e.isComposing && e.key === "Enter") openGameDir(e.target.value);
  });
  $("#modal-path-input").addEventListener("keydown", (e) => {
    if (!e.isComposing && e.key === "Enter") openGameDir(e.target.value);
  });
  $("#btn-modal-open-confirm").addEventListener("click", () => openGameDir($("#modal-path-input").value));

  const setSoundEnabled = async (enabled, { fromSettings = false } = {}) => {
    const next = Boolean(enabled);
    if (state.settings) state.settings.sound_effects = next;
    applySoundUI(next);
    if (next) sfx.toggle(true, { force: true });
    try {
      const res = await api("/api/settings", { method: "PUT", body: { sound_effects: next } });
      state.settings = res.settings;
      if (fromSettings) flashInlineSaved("sound_effects");
    } catch (err) {
      if (state.settings) state.settings.sound_effects = !next;
      applySoundUI(!next);
      toast(err.message, "err");
    }
  };

  $("#btn-sound").addEventListener("click", () => {
    const current = state.settings ? state.settings.sound_effects !== false : true;
    setSoundEnabled(!current);
  });

  $("#chk-sound-effects").addEventListener("change", (e) => {
    setSoundEnabled(e.target.checked, { fromSettings: true });
  });

  $("#btn-preview-sfx").addEventListener("click", () => {
    sfx.done({ force: true });
  });

  $("#chk-disable-reasoning").addEventListener("change", async (e) => {
    const disabled = Boolean(e.target.checked);
    sfx.toggle(disabled);
    applyReasoningMode(disabled);
    try {
      const res = await api("/api/settings", {
        method: "PUT",
        body: { disable_reasoning: disabled },
      });
      state.settings = res.settings;
      state.runtime = res.runtime;
      renderRuntime();
      applyReasoningMode(res.settings.disable_reasoning);
      flashInlineSaved("disable_reasoning");
    } catch (err) {
      e.target.checked = !disabled;
      applyReasoningMode(!disabled);
      toast(err.message, "err");
    }
  });

  $("#chk-auto-sync").addEventListener("change", async (e) => {
    const enabled = Boolean(e.target.checked);
    sfx.toggle(enabled);
    try {
      const res = await api("/api/settings", { method: "PUT", body: { auto_sync_xuat: enabled } });
      state.settings = res.settings;
      flashInlineSaved("auto_sync_xuat");
    } catch (err) {
      e.target.checked = !enabled;
      toast(err.message, "err");
    }
  });

  $("#sel-overlay-hotkey")?.addEventListener("change", async (e) => {
    const prev = state.settings?.overlay_hotkey || "Alt+L";
    const hk = e.target.value;
    sfx.tap();
    try {
      const res = await api("/api/settings", { method: "PUT", body: { overlay_hotkey: hk } });
      state.settings = res.settings;
      applyHotkeyLabels(res.settings.overlay_hotkey || hk);
      flashInlineSaved("overlay_hotkey");
    } catch (err) {
      e.target.value = prev;
      toast(err.message, "err");
    }
  });

  $("#chk-overlay-show-original")?.addEventListener("change", async (e) => {
    const enabled = Boolean(e.target.checked);
    sfx.toggle(enabled);
    try {
      const res = await api("/api/settings", { method: "PUT", body: { overlay_show_original: enabled } });
      state.settings = res.settings;
      flashInlineSaved("overlay_show_original");
    } catch (err) {
      e.target.checked = !enabled;
      toast(err.message, "err");
    }
  });

  $("#sel-cloud-concurrency")?.addEventListener("change", async (e) => {
    const prev = state.settings?.cloud_concurrency || 5;
    const val = Number(e.target.value) || 5;
    sfx.tap();
    try {
      const res = await api("/api/settings", { method: "PUT", body: { cloud_concurrency: val } });
      state.settings = res.settings;
      state.runtime = res.runtime;
      flashInlineSaved("cloud_concurrency");
    } catch (err) {
      e.target.value = String(prev);
      toast(err.message, "err");
    }
  });

  $("#sel-local-concurrency")?.addEventListener("change", async (e) => {
    const prev = state.settings?.local_concurrency || 2;
    const val = Number(e.target.value) || 2;
    const wasRunning = ["ready", "starting"].includes(state.runtime?.roles?.translate?.state || "");
    sfx.tap();
    try {
      const res = await api("/api/settings", { method: "PUT", body: { local_concurrency: val } });
      state.settings = res.settings;
      state.runtime = res.runtime;
      renderRuntime();
      flashInlineSaved("local_concurrency");
      if (wasRunning) {
        showReloadBanner(true, `本地并发槽位已改为 ${val}，旧进程已停止，点击立即重载生效`);
      }
    } catch (err) {
      e.target.value = String(prev);
      toast(err.message, "err");
    }
  });

  $("#btn-theme").addEventListener("click", async () => {
    const cur = document.documentElement.getAttribute("data-theme") || "dark";
    const next = _effectiveThemeIsLight(cur) ? "dark" : "light";
    applyTheme(next);
    sfx.toggle(next === "light");
    if (state.settings) {
      try {
        const res = await api("/api/settings", { method: "PUT", body: { theme: next } });
        state.settings = res.settings;
      } catch (err) {
        applyTheme(state.settings.theme);
        toast(err.message, "err");
      }
    }
  });

  $("#btn-cmd").addEventListener("click", openCmdPalette);
  $("#engine-status-btn").addEventListener("click", () => {
    sfx.tap();
    switchTab("settings");
    activateAnchor(settingsAnchors[0]);
  });

  $("#btn-cancel-task").addEventListener("click", async () => {
    const btn = $("#btn-cancel-task");
    btn.disabled = true;
    btn.textContent = "停止中…";
    try {
      await api("/api/tasks/cancel", { method: "POST" });
      const cur = await api("/api/tasks/current");
      applyTaskState(cur.task);
    } catch (err) {
      toast("停止任务失败：" + err.message, "err");
    } finally {
      btn.disabled = false;
      btn.textContent = "停止";
    }
  });

  // Workbench "更多" popover
  const moreMenu = $("#wb-more-menu");
  const moreBtn = $("#btn-wb-more");
  const closeMoreMenu = () => {
    if (moreMenu) moreMenu.hidden = true;
    if (moreBtn) moreBtn.setAttribute("aria-expanded", "false");
  };
  moreBtn.addEventListener("click", (e) => {
    e.stopPropagation();
    sfx.tap();
    moreMenu.hidden = !moreMenu.hidden;
    if (!moreMenu.hidden) {
      moreMenu.style.transform = "";
      const bounds = moreMenu.getBoundingClientRect();
      const dx = Math.max(8 - bounds.left, Math.min(0, innerWidth - bounds.right - 8));
      const dy = bounds.bottom > innerHeight && bounds.top > bounds.height + 48
        ? -bounds.height - moreBtn.offsetHeight - 8 : 0;
      moreMenu.style.transform = `translate(${dx}px,${dy}px)`;
    }
    moreBtn.setAttribute("aria-expanded", String(!moreMenu.hidden));
  });
  moreMenu.addEventListener("click", (e) => {
    if (e.target.closest("button")) closeMoreMenu();
    else e.stopPropagation();
  });
  document.addEventListener("click", closeMoreMenu);

  // Workbench actions
  $("#btn-auto-localize").addEventListener("click", async () => {
    if (!state.project) return;
    if (state.project.is_unity === false) return toast("请选择 Unity 游戏目录", "err");
    try {
      const noReason = Boolean(state.settings?.disable_reasoning);
      const res = await api(`/api/projects/${state.project.id}/tasks/auto`, {
        method: "POST",
        body: { run_review: !noReason, deploy_hook: true, review_limit: 200 },
      });
      sfx.launch();
      applyTaskState(res.task, { fromHttpStart: true });
    } catch (err) {
      toast(err.message, "err");
    }
  });

  $("#wb-loader-select").addEventListener("change", async (e) => {
    if (!state.project) return;
    const prevLoader = state.project.loader || "bepinex";
    const loader = e.target.value;
    try {
      toast(`正在切换为 ${loader === "melonloader" ? "MelonLoader" : "BepInEx 6"}…`);
      await api(`/api/projects/${state.project.id}/deploy`, {
        method: "POST",
        body: { loader },
      });
      await selectProject(state.project.id);
      sfx.save();
      toast("已切换加载器并完成接入");
    } catch (err) {
      e.target.value = prevLoader;
      toast(err.message, "err");
    }
  });

  $("#btn-launch-game").addEventListener("click", async () => {
    if (!state.project) return;
    if (state.project.is_unity === false) return toast("请选择 Unity 游戏目录", "err");
    const btn = $("#btn-launch-game");
    const prevText = btn.textContent;
    btn.disabled = true;
    btn.textContent = "启动中…";
    try {
      const borderless = Boolean($("#chk-launch-borderless")?.checked);
      const res = await api(`/api/projects/${state.project.id}/launch`, {
        method: "POST",
        body: { borderless },
      });
      if (res.auto_deployed) {
        await selectProject(state.project.id);
      }
      sfx.launch();
      const hk = state.settings?.overlay_hotkey || "Alt+L";
      const prefix = res.auto_deployed ? "已自动接入插件并启动" : "已同步词典并启动";
      const bridgeTag = res.ascii_bridge ? "（已自动启用纯英文启动通道）" : "";
      toast(`${prefix} ${res.executable}${bridgeTag}，游戏中按 ${hk} 可呼出悬浮改译窗`);
    } catch (err) {
      toast(err.message, "err");
    } finally {
      btn.disabled = false;
      btn.textContent = prevText;
    }
  });

  $("#btn-open-clear").addEventListener("click", () => {
    if (!state.project) return;
    openModal("modal-clear");
  });

  const runClearRecords = async (rescan) => {
    if (!state.project) return;
    const clear_game_dict = Boolean($("#clear-game-dict")?.checked);
    const clear_context = !$("#clear-context-wrap").hidden && $("#clear-context").checked;
    try {
      const res = await api(`/api/projects/${state.project.id}/clear`, {
        method: "POST",
        body: { clear_game_dict, clear_context, rescan },
      });
      closeModal("modal-clear");
      await selectProject(state.project.id);
      if (state.tab === "editor") loadEntries();
      sfx.save();
      const msg = rescan
        ? `已清空 ${res.cleared} 条旧记录，并重新安全扫出 ${res.rescanned} 条文本`
        : `已彻底清空 ${res.cleared} 条记录，当前已归零`;
      toast(msg);
    } catch (err) {
      toast(err.message, "err");
    }
  };
  $("#btn-confirm-clear-only").addEventListener("click", () => runClearRecords(false));
  $("#btn-confirm-clear-rescan").addEventListener("click", () => runClearRecords(true));

  $("#btn-delete-project").addEventListener("click", async () => {
    if (!state.project) return;
    if (!confirm(`确定从工作台移除「${state.project.name}」的记录？游戏原文件不受任何影响。`)) return;
    try {
      await api(`/api/projects/${state.project.id}`, { method: "DELETE" });
      const projRes = await api("/api/projects");
      state.projects = projRes.projects || [];
      if (projRes.active_project_id) {
        await selectProject(projRes.active_project_id);
      } else {
        state.project = null;
        state.stats = null;
        state.context = null;
        state.liveFeed = [];
        showQuick(null);
        state.exclusions = { source_patterns: [], output_patterns: [] };
        state.glossaryImpact = null;
        renderExclusionBadge();
        renderGlossaryImpactBanner();
        const badge = $("#nav-entry-badge");
        if (badge) {
          badge.hidden = true;
          badge.textContent = "0";
        }
        renderProjectSelector();
        switchTab("workbench");
      }
      toast("已移除该项目记录");
    } catch (err) {
      toast(err.message, "err");
    }
  });

  $("#btn-sync-ctx-glossary").addEventListener("click", async () => {
    if (!state.project) return;
    try {
      const res = await api(`/api/projects/${state.project.id}/context/sync-glossary`, { method: "POST" });
      sfx.save();
      toast(res.added > 0 ? `已将 ${res.added} 条语境专名导入本游戏术语表` : "语境中的专名已在术语表中");
    } catch (err) {
      toast(err.message, "err");
    }
  });

  // Export text, Portable Bundle (.ul10n.json) & Standalone Patch
  const openExport = () => {
    if (!state.project) return;
    sfx.tap();
    openModal("modal-export");
  };
  $("#btn-open-export").addEventListener("click", openExport);
  $("#btn-editor-export").addEventListener("click", openExport);

  $$("[data-export-fmt]").forEach((btn) => {
    btn.addEventListener("click", async () => {
      if (!state.project) return;
      const fmt = btn.dataset.exportFmt;
      const scope = $("#export-scope")?.value || "done";
      const url = `/api/projects/${state.project.id}/export-text?fmt=${encodeURIComponent(fmt)}&scope=${encodeURIComponent(scope)}`;
      const ok = await downloadFile(url, `${state.project.name}.${fmt}`, btn);
      if (ok) {
        sfx.done();
        toast(`已导出 ${fmt.toUpperCase()} 文件`);
      }
    });
  });

  $("#btn-export-bundle").addEventListener("click", async (e) => {
    if (!state.project) return;
    const ok = await downloadFile(
      `/api/projects/${state.project.id}/export-bundle`,
      `${state.project.name}.ul10n.json`,
      e.currentTarget
    );
    if (ok) {
      sfx.done();
      toast("已导出便携汉化工程包 (.ul10n.json)");
    }
  });

  $("#btn-import-bundle").addEventListener("click", () => {
    if (!state.project) return;
    $("#input-import-bundle").value = "";
    $("#input-import-bundle").click();
  });

  $("#input-import-bundle").addEventListener("change", async (e) => {
    const file = e.target.files?.[0];
    if (!file || !state.project) return;
    try {
      const pid = state.project.id;
      const raw = await file.text();
      if (state.project?.id !== pid) return toast("项目已切换，请重新选择工程包", "err");
      const bundle = JSON.parse(raw);
      const res = await api(`/api/projects/${state.project.id}/import-bundle`, {
        method: "POST",
        body: { bundle },
      });
      closeModal("modal-export");
      await selectProject(state.project.id);
      sfx.done();
      toast(
        `工程包导入完成：新增词条 ${res.entries_added}、补全 ${res.entries_updated}、新增术语 ${res.glossary_added}`
      );
    } catch (err) {
      toast(`工程包导入失败：${err.message}`, "err");
    }
  });

  $("#btn-export-patch").addEventListener("click", async (e) => {
    if (!state.project) return;
    const btn = e.currentTarget;
    toast("正在打包独立离线中文补丁 (.zip)…");
    const ok = await downloadFile(
      `/api/projects/${state.project.id}/export-patch`,
      `${state.project.name}_CN_Patch.zip`,
      btn
    );
    if (ok) {
      sfx.done();
      toast("独立离线中文补丁 (.zip) 打包完成");
    }
  });

  // Content Exclusion Rules modal
  const openExclusionsModal = async () => {
    if (!state.project) return;
    try {
      const res = await api(`/api/projects/${state.project.id}/exclusions`);
      state.exclusions = res.rules || { source_patterns: [], output_patterns: [] };
      renderExclusionBadge();
    } catch {
      // use cached state
    }
    const ex = state.exclusions || { source_patterns: [], output_patterns: [] };
    $("#excl-source-text").value = (ex.source_patterns || []).join("\n");
    $("#excl-output-text").value = (ex.output_patterns || []).join("\n");
    $("#excl-apply-existing").checked = true;
    openModal("modal-exclusions");
    $("#excl-source-text").focus();
  };
  $("#btn-open-exclusions")?.addEventListener("click", openExclusionsModal);

  $("#btn-confirm-exclusions")?.addEventListener("click", async () => {
    if (!state.project) return;
    const btn = $("#btn-confirm-exclusions");
    btn.disabled = true;
    try {
      const res = await api(`/api/projects/${state.project.id}/exclusions`, {
        method: "PUT",
        body: {
          source_patterns: $("#excl-source-text").value,
          output_patterns: $("#excl-output-text").value,
          apply_existing: $("#excl-apply-existing").checked,
        },
      });
      state.exclusions = res.rules || { source_patterns: [], output_patterns: [] };
      if (res.stats) state.stats = res.stats;
      renderExclusionBadge();
      renderWorkbench();
      if (state.tab === "editor") loadEntries();
      closeModal("modal-exclusions");
      sfx.save();
      const notes = [];
      if (res.source_skipped > 0) notes.push(`跳过 ${res.source_skipped} 条原文`);
      if (res.output_cleaned > 0) notes.push(`清理 ${res.output_cleaned} 条异常译文`);
      toast(notes.length ? `排除规则已保存并同步（${notes.join("，")}）` : "内容排除规则已保存");
    } catch (err) {
      toast(err.message, "err");
    } finally {
      btn.disabled = false;
    }
  });

  // Bulk find & replace
  $("#btn-open-replace").addEventListener("click", () => {
    if (!state.project) return;
    $("#replace-find").value = "";
    $("#replace-with").value = "";
    openModal("modal-replace");
    $("#replace-find").focus();
  });

  $("#btn-confirm-replace").addEventListener("click", async () => {
    if (!state.project) return;
    const find = $("#replace-find").value;
    const replace = $("#replace-with").value;
    if (!find) return toast("请输入要查找的内容", "err");
    try {
      const res = await api(`/api/projects/${state.project.id}/replace`, {
        method: "POST",
        body: { find, replace, only_unlocked: $("#replace-only-unlocked").checked },
      });
      closeModal("modal-replace");
      state.stats = res.stats;
      renderWorkbench();
      scheduleLiveSync({ immediate: true });
      if (state.tab === "editor") loadEntries();
      if (res.replaced > 0) sfx.save();
      toast(res.replaced > 0 ? `已批量替换 ${res.replaced} 条译文并同步` : "未匹配到包含该词组的译文");
    } catch (err) {
      toast(err.message, "err");
    }
  });

  $("#btn-scan-texts").addEventListener("click", async () => {
    if (!state.project) return;
    const btn = $("#btn-scan-texts");
    const prevLabel = btn.textContent;
    btn.disabled = true;
    btn.textContent = "扫描中…";
    try {
      const res = await api(`/api/projects/${state.project.id}/scan`, { method: "POST" });
      await selectProject(state.project.id);
      sfx.done();
      const locCnt = res.by_source?.localization || 0;
      const locNote = locCnt > 0 ? `（含官方本地化表 ${locCnt} 条）` : "";
      const truncNote = res.truncated ? " · 已达单次扫描安全上限" : "";
      toast(
        res.added > 0
          ? `安全扫描完成，新增 ${res.added} 条词条${locNote}${truncNote}`
          : `安全扫描完成，当前共 ${res.stats.total} 条词条${locNote}`
      );
    } catch (err) {
      toast(err.message, "err");
    } finally {
      btn.disabled = false;
      btn.textContent = prevLabel;
    }
  });

  $("#btn-uninstall-hook").addEventListener("click", async () => {
    if (!state.project || !confirm("确定卸载该游戏的汉化插件？原游戏文件不会受任何影响。")) return;
    try {
      await api(`/api/projects/${state.project.id}/uninstall`, { method: "POST" });
      await selectProject(state.project.id);
      sfx.save();
      toast("已按文件清单干净卸载");
    } catch (err) {
      toast(err.message, "err");
    }
  });

  const startTranslate = async () => {
    if (!state.project) return;
    const pid = state.project.id;
    try {
      if (state.stats?.total && !state.stats.pending && !state.stats.failed) {
        const { stats } = await api(`/api/projects/${pid}/entries?limit=1`);
        if (state.project?.id !== pid) return;
        if (stats.total && !stats.pending && !stats.failed) return toast("当前没有待翻译或失败的词条");
      }
      const res = await api(`/api/projects/${pid}/tasks/translate`, {
        method: "POST",
        body: { include_failed: true },
      });
      sfx.launch();
      applyTaskState(res.task, { fromHttpStart: true });
    } catch (err) {
      toast(err.message, "err");
    }
  };
  $("#btn-start-translate").addEventListener("click", startTranslate);
  $("#btn-editor-translate").addEventListener("click", startTranslate);

  $("#btn-start-review").addEventListener("click", async () => {
    if (!state.project) return;
    try {
      const res = await api(`/api/projects/${state.project.id}/tasks/review`, {
        method: "POST",
        body: { limit: 300, only_unreviewed: true, mode: "smart" },
      });
      sfx.launch();
      applyTaskState(res.task, { fromHttpStart: true });
    } catch (err) {
      toast(err.message, "err");
    }
  });

  $("#btn-review-full").addEventListener("click", async () => {
    if (!state.project) return;
    try {
      const res = await api(`/api/projects/${state.project.id}/tasks/review`, {
        method: "POST",
        body: { limit: 500, only_unreviewed: false, mode: "full" },
      });
      sfx.launch();
      applyTaskState(res.task, { fromHttpStart: true });
    } catch (err) {
      toast(err.message, "err");
    }
  });

  $("#btn-infer-context").addEventListener("click", async () => {
    if (!state.project) return;
    try {
      const res = await api(`/api/projects/${state.project.id}/tasks/context`, { method: "POST" });
      sfx.launch();
      applyTaskState(res.task, { fromHttpStart: true });
    } catch (err) {
      toast(err.message, "err");
    }
  });

  const toggleOverlay = async () => {
    try {
      const res = await api("/api/overlay/toggle", { method: "POST" });
      sfx.toggle(Boolean(res.visible));
      toast(res.visible ? `已呼出悬浮编辑窗（游戏中也可按 ${res.hotkey} 切换）` : `已隐藏悬浮编辑窗（按 ${res.hotkey} 随时呼出）`);
    } catch (err) {
      toast(err.message, "err");
    }
  };
  $("#btn-toggle-overlay").addEventListener("click", toggleOverlay);
  $("#btn-editor-overlay").addEventListener("click", toggleOverlay);

  $("#btn-goto-editor").addEventListener("click", () => {
    sfx.tap();
    openEditor();
  });
  $("#btn-quick-add").addEventListener("click", () => openModal("modal-import"));
  $("#btn-editor-add").addEventListener("click", () => openModal("modal-import"));

  $("#btn-confirm-import").addEventListener("click", async () => {
    if (!state.project) return;
    const content = $("#import-textarea").value;
    if (!content.trim()) return toast("请填写要导入的内容", "err");
    try {
      const res = await api(`/api/projects/${state.project.id}/import-text`, {
        method: "POST",
        body: { content },
      });
      $("#import-textarea").value = "";
      closeModal("modal-import");
      state.stats = res.stats;
      renderWorkbench();
      scheduleLiveSync({ immediate: true });
      if (state.tab === "editor") loadEntries();
      sfx.save();
      toast(`已添加 ${res.imported.added} 条词条`);
    } catch (err) {
      toast(err.message, "err");
    }
  });

  // Edit context modal (now includes `terms`!)
  const updateDescriptionCount = () => {
    $("#ctx-count").textContent = $("#ctx-summary").value.length.toLocaleString() + " 字符";
  };
  $("#ctx-summary").oninput = updateDescriptionCount;
  $("#btn-edit-context").addEventListener("click", () => {
    const c = state.context || {};
    $("#ctx-genre").value = c.genre || "";
    $("#ctx-setting").value = c.setting || "";
    $("#ctx-style").value = c.style || "";
    $("#ctx-summary").value = c.summary || "";
    $("#ctx-characters").value = (c.characters || []).join("\n");
    $("#ctx-terms").value = (c.terms || []).join("\n");
    $("#ctx-notes").value = (c.notes || []).join("\n");
    updateDescriptionCount();
    openModal("modal-context");
  });

  $("#btn-save-context").addEventListener("click", async () => {
    if (!state.project) return;
    // Match "每行一条" spec strictly so character/term titles containing commas are never split
    const splitLines = (v) => v.split(/\r?\n/).map((s) => s.trim()).filter(Boolean);
    const body = {
      game_name: state.project.name,
      genre: $("#ctx-genre").value.trim(),
      setting: $("#ctx-setting").value.trim(),
      style: $("#ctx-style").value.trim(),
      summary: $("#ctx-summary").value.trim(),
      characters: splitLines($("#ctx-characters").value),
      terms: splitLines($("#ctx-terms").value),
      notes: splitLines($("#ctx-notes").value),
    };
    try {
      const res = await api(`/api/projects/${state.project.id}/context`, { method: "PUT", body });
      state.context = res.context;
      renderContextCard();
      closeModal("modal-context");
      sfx.save();
      toast("游戏语境已保存");
    } catch (err) {
      toast(err.message, "err");
    }
  });

  // Editor filters, search, multi-select bulk dock & page jump
  let searchTimer = null;
  $("#editor-search").addEventListener("input", (e) => {
    clearTimeout(searchTimer);
    searchTimer = setTimeout(() => {
      state.editor.search = e.target.value;
      state.editor.offset = 0;
      loadEntries();
    }, 200);
  });

  $$("#editor-sources button").forEach((btn) => {
    btn.addEventListener("click", () => {
      sfx.tap();
      $$("#editor-sources button").forEach((b) => b.classList.remove("active"));
      btn.classList.add("active");
      state.editor.source = btn.dataset.source;
      state.editor.offset = 0;
      loadEntries();
    });
  });

  $$("#editor-filters .pill").forEach((pill) => {
    pill.addEventListener("click", () => {
      sfx.tap();
      $$("#editor-filters .pill").forEach((b) => b.classList.remove("active"));
      pill.classList.add("active");
      state.editor.status = pill.dataset.status;
      state.editor.offset = 0;
      loadEntries();
    });
  });

  $$("#editor-extra-filters .pill").forEach((pill) => {
    pill.addEventListener("click", () => {
      sfx.tap();
      $$("#editor-extra-filters .pill").forEach((b) => b.classList.remove("active"));
      pill.classList.add("active");
      state.editor.extraFilter = pill.dataset.extra || "";
      state.editor.offset = 0;
      loadEntries();
    });
  });

  $("#chk-select-page").addEventListener("change", (e) => {
    const on = e.target.checked;
    for (const entry of state.editor.entries) {
      if (on) state.editor.selected.add(entry.id);
      else state.editor.selected.delete(entry.id);
    }
    $$("#editor-list .entry-row").forEach((row) => {
      const id = Number(row.dataset.id);
      const sel = state.editor.selected.has(id);
      row.classList.toggle("is-selected", sel);
      const chk = row.querySelector(".row-check");
      if (chk) chk.checked = sel;
    });
    sfx.tap();
    updateBulkDock();
  });

  $("#btn-bulk-clear").addEventListener("click", () => {
    state.editor.selected.clear();
    $$("#editor-list .entry-row").forEach((row) => {
      row.classList.remove("is-selected");
      const chk = row.querySelector(".row-check");
      if (chk) chk.checked = false;
    });
    sfx.tap();
    updateBulkDock();
  });

  $$("[data-bulk-act]").forEach((btn) => {
    btn.addEventListener("click", async () => {
      if (!state.project || !state.editor.selected.size) return;
      const action = btn.dataset.bulkAct;
      const entry_ids = Array.from(state.editor.selected);
      try {
        const res = await api(`/api/projects/${state.project.id}/entries/bulk`, {
          method: "POST",
          body: { entry_ids, action },
        });
        state.editor.selected.clear();
        if (res.task) {
          sfx.launch();
          applyTaskState(res.task, { fromHttpStart: true });
          updateBulkDock();
        } else {
          state.stats = res.stats;
          sfx.save();
          loadEntries();
          toast(`批量操作完成，共处理 ${res.changed} 条词条`);
        }
      } catch (err) {
        toast(err.message, "err");
      }
    });
  });

  $("#editor-page-size").addEventListener("change", (e) => {
    state.editor.limit = Number(e.target.value) || 40;
    state.editor.offset = 0;
    sfx.tap();
    loadEntries();
  });

  $("#editor-page-jump").addEventListener("change", (e) => {
    const totalPages = Math.max(1, Math.ceil(state.editor.total / state.editor.limit));
    const page = Math.max(1, Math.min(totalPages, Number(e.target.value) || 1));
    state.editor.offset = (page - 1) * state.editor.limit;
    sfx.tap();
    loadEntries();
  });

  $("#btn-prev-page").addEventListener("click", () => {
    state.editor.offset = Math.max(0, state.editor.offset - state.editor.limit);
    sfx.tap();
    loadEntries();
  });
  $("#btn-next-page").addEventListener("click", () => {
    state.editor.offset += state.editor.limit;
    sfx.tap();
    loadEntries();
  });

  // Glossary & Memory
  $$(".subtab").forEach((btn) =>
    btn.addEventListener("click", () => {
      sfx.tap();
      $$(".subtab").forEach((b) => b.classList.remove("active"));
      btn.classList.add("active");
      state.glossarySubtab = btn.dataset.subtab;
      loadGlossaryView();
    })
  );

  $("#btn-dismiss-glossary-impact").addEventListener("click", () => {
    state.glossaryImpact = null;
    renderGlossaryImpactBanner();
  });

  $("#btn-apply-glossary-impact").addEventListener("click", async () => {
    const info = state.glossaryImpact;
    if (!state.project || !info) return;
    try {
      const res = await api(`/api/projects/${state.project.id}/glossary/retranslate-impacted`, {
        method: "POST",
        body: { term: info.term, translation: info.translation },
      });
      state.glossaryImpact = null;
      renderGlossaryImpactBanner();
      sfx.launch();
      applyTaskState(res.task, { fromHttpStart: true });
    } catch (err) {
      toast(err.message, "err");
    }
  });

  $("#form-add-term").addEventListener("submit", async (e) => {
    e.preventDefault();
    const isProj = state.glossarySubtab === "project-glossary";
    if (isProj && !state.project) return toast("请先打开一个游戏项目", "err");
    const term = $("#term-src").value.trim();
    const translation = $("#term-dst").value.trim();
    const url = isProj ? `/api/projects/${state.project.id}/glossary` : "/api/glossary";
    try {
      const res = await api(url, {
        method: "POST",
        body: { term, translation, category: $("#term-cat").value },
      });
      $("#term-src").value = "";
      $("#term-dst").value = "";
      if (isProj && (res.impacted_count || 0) > 0) {
        state.glossaryImpact = { term, translation, count: res.impacted_count };
      }
      loadGlossaryView();
      sfx.save();
      toast(
        isProj && (res.impacted_count || 0) > 0
          ? `术语已添加（发现 ${res.impacted_count} 条旧译可一键同步）`
          : "术语已添加"
      );
    } catch (err) {
      toast(err.message, "err");
    }
  });

  let glosTimer = null;
  $("#glossary-search").addEventListener("input", () => {
    clearTimeout(glosTimer);
    glosTimer = setTimeout(loadGlossaryView, 180);
  });

  $("#btn-glossary-import").addEventListener("click", () => {
    if (state.glossarySubtab === "project-glossary" && !state.project) {
      return toast("请先打开一个游戏项目", "err");
    }
    $("#glossary-import-text").value = "";
    openModal("modal-glossary-import");
    $("#glossary-import-text").focus();
  });

  $("#btn-confirm-glossary-import").addEventListener("click", async () => {
    const content = $("#glossary-import-text").value;
    if (!content.trim()) return toast("请输入要导入的术语内容", "err");
    const isProj = state.glossarySubtab === "project-glossary";
    if (isProj && !state.project) return toast("请先打开一个游戏项目", "err");
    const url = isProj ? `/api/projects/${state.project.id}/glossary/import` : "/api/glossary/import";
    try {
      const res = await api(url, { method: "POST", body: { content } });
      closeModal("modal-glossary-import");
      loadGlossaryView();
      sfx.save();
      toast(res.imported > 0 ? `已批量导入 ${res.imported} 条术语` : "未识别到「原文=译名」格式的行");
    } catch (err) {
      toast(err.message, "err");
    }
  });

  $("#btn-glossary-clear").addEventListener("click", async () => {
    const sub = state.glossarySubtab;
    if (sub === "project-glossary" && !state.project) {
      return toast("请先打开一个游戏项目", "err");
    }
    const labels = {
      "project-glossary": `本游戏（${state.project?.name || ""}）的全部术语`,
      "global-glossary": "全局术语库的全部术语",
      "global-memory": "跨游戏翻译记忆的全部记录",
    };
    if (!confirm(`确定一键清空${labels[sub]}？此操作不可撤销。`)) return;
    const url =
      sub === "project-glossary"
        ? `/api/projects/${state.project.id}/glossary`
        : sub === "global-glossary"
        ? "/api/glossary"
        : "/api/memory";
    try {
      const res = await api(url, { method: "DELETE" });
      state.glossaryImpact = null;
      loadGlossaryView();
      toast(`已清空 ${res.removed ?? 0} 条记录`);
    } catch (err) {
      toast(err.message, "err");
    }
  });

  let memTimer = null;
  $("#memory-search").addEventListener("input", () => {
    clearTimeout(memTimer);
    memTimer = setTimeout(loadGlossaryView, 220);
  });

  // Settings controls & Cloud API Presets + Model Fetcher
  $("#api-preset-select").addEventListener("change", (e) => {
    const pid = e.target.value;
    const preset = state.presets.find((p) => p.id === pid);
    if (!preset) return;
    sfx.tap();
    $("#api-tr-url").value = preset.base_url || "";
    if (preset.model) $("#api-tr-model").value = preset.model;
    $("#api-preset-hint").textContent = `${preset.name}：${preset.hint || "已自动填入推荐配置，粘贴 API Key 并保存即可。"}`;
    toast(`已套用「${preset.name}」预设，请确认 API Key 后点保存`);
  });

  const bindFetchModels = (btnSel, role, urlSel, keySel, listSel, inputSel) => {
    $(btnSel).addEventListener("click", async () => {
      const btn = $(btnSel);
      const prevLabel = btn.textContent;
      btn.disabled = true;
      btn.textContent = "拉取中…";
      try {
        const res = await api("/api/runtime/models", {
          method: "POST",
          body: {
            role,
            base_url: $(urlSel).value.trim() || (role === "reason" ? $("#api-tr-url").value.trim() : ""),
            api_key: $(keySel).value.trim() || (role === "reason" ? sharedReviewKey() : ""),
          },
        });
        const models = res.models || [];
        $(listSel).innerHTML = models.map((m) => `<option value="${escapeHtml(m)}"></option>`).join("");
        sfx.save();
        toast(models.length ? `已拉取 ${models.length} 个可用模型，点击模型输入框即可挑选` : "接口未返回可用模型列表");
        if (models.length && !$(inputSel).value.trim()) {
          $(inputSel).value = models[0];
          apiDraftVersion++;
        }
      } catch (err) {
        toast(err.message, "err");
      } finally {
        btn.disabled = false;
        btn.textContent = prevLabel;
      }
    });
  };
  bindFetchModels("#btn-fetch-tr-models", "translate", "#api-tr-url", "#api-tr-key", "#api-tr-model-list", "#api-tr-model");
  bindFetchModels("#btn-fetch-rs-models", "reason", "#api-rs-url", "#api-rs-key", "#api-rs-model-list", "#api-rs-model");

  $$(".segmented").forEach((seg) => {
    const btns = Array.from(seg.querySelectorAll("button"));
    btns.forEach((btn, idx) => {
      btn.addEventListener("keydown", (ev) => {
        if (ev.key === "ArrowRight" || ev.key === "ArrowLeft") {
          ev.preventDefault();
          const nextIdx = (idx + (ev.key === "ArrowRight" ? 1 : -1) + btns.length) % btns.length;
          btns[nextIdx].focus();
          btns[nextIdx].click();
        }
      });
      btn.addEventListener("click", async () => {
        const val = btn.dataset.val;
        const prevBtn = seg.querySelector("button.active");
        const prevVal = prevBtn?.dataset.val;
        sfx.tap();
        btns.forEach((b) => b.classList.remove("active"));
        btn.classList.add("active");

        if (seg.id === "seg-mode") {
          const isLocal = val === "local";
          $("#settings-local-panel").hidden = !isLocal;
          $("#settings-api-panel").hidden = isLocal;
          if (val !== prevVal) {
            try {
              const res = await api("/api/settings", {
                method: "PUT",
                body: {
                  translate_role: { mode: val },
                  reason_role: { mode: val },
                },
              });
              state.settings = res.settings;
              state.runtime = res.runtime;
              renderRuntime();
              showReloadBanner(false);
              flashInlineSaved("mode");
            } catch (err) {
              renderSettings();
              toast(err.message, "err");
            }
          }
        } else if (seg.id === "seg-hardware") {
          if (val !== prevVal) {
            const wasRunning = ["ready", "starting"].includes(state.runtime?.roles?.translate?.state || "");
            try {
              const res = await api("/api/settings", { method: "PUT", body: { hardware_mode: val } });
              state.settings = res.settings;
              state.runtime = res.runtime;
              renderRuntime();
              flashInlineSaved("hardware_mode");
              if (wasRunning) {
                showReloadBanner(true, "硬件加速模式已更改，旧进程已停止，点击立即重载生效");
              }
            } catch (err) {
              renderSettings();
              toast(err.message, "err");
            }
          }
        } else if (seg.id === "seg-quote-style") {
          if (val !== prevVal) {
            try {
              const res = await api("/api/settings", { method: "PUT", body: { quote_style: val } });
              state.settings = res.settings;
              flashInlineSaved("quote_style");
            } catch (err) {
              renderSettings();
              toast(err.message, "err");
            }
          }
        } else if (seg.id === "seg-theme") {
          applyTheme(val);
          if (val !== prevVal) {
            try {
              const res = await api("/api/settings", { method: "PUT", body: { theme: val } });
              state.settings = res.settings;
              flashInlineSaved("theme");
            } catch (err) {
              renderSettings();
              toast(err.message, "err");
            }
          }
        }
      });
    });
  });

  // Settings category anchor navigation (click + ArrowUp/ArrowDown keyboard support)
  const settingsAnchors = $$("#settings-anchor-list .settings-anchor");
  const activateAnchor = (anchorBtn, { scroll = true } = {}) => {
    settingsAnchors.forEach((a) => {
      const on = a === anchorBtn;
      a.classList.toggle("active", on);
      a.setAttribute("aria-selected", String(on));
    });
    $$(".settings-section").forEach(section => { section.hidden = section.id !== anchorBtn.dataset.anchor; });
    if (scroll) $(".content").scrollTop = 0;
  };
  activateAnchor(settingsAnchors[0], {scroll:false});
  settingsAnchors.forEach((btn, idx) => {
    btn.addEventListener("click", () => {
      sfx.tap();
      activateAnchor(btn, { scroll: true });
    });
    btn.addEventListener("keydown", (ev) => {
      if (ev.key === "ArrowDown" || ev.key === "ArrowUp" || ev.key === "ArrowRight" || ev.key === "ArrowLeft") {
        ev.preventDefault();
        const delta = (ev.key === "ArrowDown" || ev.key === "ArrowRight") ? 1 : -1;
        const nextIdx = (idx + delta + settingsAnchors.length) % settingsAnchors.length;
        settingsAnchors[nextIdx].focus();
        activateAnchor(settingsAnchors[nextIdx], { scroll: true });
      }
    });
  });

  // Inline reload button for pipeline changes affecting running local models
  $("#btn-reload-runtime")?.addEventListener("click", async () => {
    const btn = $("#btn-reload-runtime");
    btn.disabled = true;
    btn.textContent = "重载中…";
    try {
      await api("/api/runtime/stop", { method: "POST", body: { role: "translate" } });
      const res = await api("/api/runtime/start", { method: "POST", body: { role: "translate" } });
      state.runtime = res.runtime;
      renderRuntime();
      showReloadBanner(false);
      sfx.done();
      toast("本地翻译模型已按新配置重载就绪");
    } catch (err) {
      toast(err.message, "err");
    } finally {
      btn.disabled = false;
      btn.textContent = "立即重载";
    }
  });

  // Restore Defaults (preserves user's cloud API credentials)
  const resetSettingsDefaults = async () => {
    if (!confirm("将偏好、外观、热键、硬件与并发设置恢复为默认值？（已填的云端 API 凭据将保留）")) return;
    try {
      const res = await api("/api/settings", {
        method: "PUT",
        body: {
          theme: "dark",
          hardware_mode: "auto",
          quote_style: "auto",
          overlay_hotkey: "Alt+L",
          overlay_show_original: true,
          sound_effects: true,
          auto_sync_xuat: true,
          disable_reasoning: false,
          local_concurrency: 2,
          cloud_concurrency: 5,
          font_id: "notoserif",
        },
      });
      state.settings = res.settings;
      state.runtime = res.runtime;
      showReloadBanner(false);
      renderSettings();
      sfx.save();
      toast("已恢复默认设置");
    } catch (err) {
      toast(err.message, "err");
    }
  };
  $("#btn-reset-settings")?.addEventListener("click", resetSettingsDefaults);
  $("#btn-reset-settings-mobile")?.addEventListener("click", resetSettingsDefaults);

  $("#btn-save-settings").addEventListener("click", saveSettingsFromUI);

  $("#btn-warm-tr").addEventListener("click", async event => {
    const button = event.currentTarget;
    button.disabled = true;
    button.textContent = "启动中…";
    toast("正在启动本地翻译引擎…");
    try {
      const res = await api("/api/runtime/start", { method: "POST", body: { role: "translate" } });
      state.runtime = res.runtime;
      renderRuntime();
      sfx.done();
      toast("翻译引擎已就绪");
    } catch (err) {
      toast(err.message, "err");
    } finally {
      button.textContent = "启动";
      renderRuntime();
    }
  });

  $("#btn-stop-tr").addEventListener("click", async () => {
    try {
      const res = await api("/api/runtime/stop", { method: "POST", body: { role: "translate" } });
      state.runtime = res.runtime;
      renderRuntime();
      sfx.tap();
      toast("翻译引擎已停止");
    } catch (err) {
      toast(err.message, "err");
    }
  });

  $("#btn-stop-rs").addEventListener("click", async () => {
    try {
      const res = await api("/api/runtime/stop", { method: "POST", body: { role: "reason" } });
      state.runtime = res.runtime;
      renderRuntime();
      sfx.tap();
      toast("审校模型显存已释放");
    } catch (err) {
      toast(err.message, "err");
    }
  });

  // API key show/hide toggles
  $$("[data-toggle-secret]").forEach((btn) => {
    btn.addEventListener("click", () => {
      const inp = $(`#${btn.dataset.toggleSecret}`);
      if (!inp) return;
      const show = inp.type === "password";
      inp.type = show ? "text" : "password";
      btn.setAttribute("aria-pressed", String(show));
      sfx.tap();
    });
  });

  // Interactive Font Studio custom preview
  const fpDefaultLine = $("#fp-sample-line")?.textContent || "";
  $("#fp-custom-input")?.addEventListener("input", (e) => {
    const line = $("#fp-sample-line");
    if (!line) return;
    const val = e.target.value.trim();
    line.textContent = val || fpDefaultLine;
  });

  $("#btn-fp-use-game")?.addEventListener("click", async () => {
    if (!state.project) return toast("请先打开一个游戏项目", "err");
    const cjkRe = /[\u4e00-\u9fff]/;
    const pool = (state.liveFeed || []).filter((x) => cjkRe.test(x.translation || "") && (x.translation || "").length >= 6);
    let sample = pool.length ? pool[Math.floor(Math.random() * pool.length)].translation : "";
    if (!sample) {
      try {
        const res = await api(`/api/projects/${state.project.id}/entries?status=translated&limit=15`);
        const items = (res.entries || []).filter((x) => cjkRe.test(x.translation || ""));
        if (items.length) sample = items[Math.floor(Math.random() * items.length)].translation;
      } catch (err) {
        return toast(err.message, "err");
      }
    }
    if (!sample) return toast("当前游戏暂无已译中文句，可先输入自定义文字预览", "err");
    const inp = $("#fp-custom-input");
    const line = $("#fp-sample-line");
    if (inp) inp.value = sample;
    if (line) line.textContent = sample;
    sfx.tap();
  });

  $("#btn-test-tr-api").addEventListener("click", async () => {
    const btn = $("#btn-test-tr-api");
    btn.disabled = true;
    btn.textContent = "测试中…";
    try {
      const res = await api("/api/runtime/test", {
        method: "POST",
        body: {
          mode: "api",
          role: "translate",
          base_url: $("#api-tr-url").value.trim(),
          model: $("#api-tr-model").value.trim(),
          api_key: $("#api-tr-key").value.trim(),
        },
      });
      // Auto-save working cloud API config so users (especially Core edition) never leave mode stuck on "local"
      const saved = await saveSettingsFromUI({ silent: true });
      sfx.save();
      toast(
        saved
          ? `翻译接口连接成功，已自动保存云端配置：${res.reply}`
          : `翻译接口连接成功：${res.reply}`
      );
    } catch (err) {
      toast(err.message, "err");
    } finally {
      btn.disabled = false;
      btn.textContent = "测试连接";
    }
  });

  $("#btn-test-rs-api").addEventListener("click", async () => {
    const btn = $("#btn-test-rs-api");
    btn.disabled = true;
    btn.textContent = "测试中…";
    try {
      const rsUrl = $("#api-rs-url").value.trim();
      const rsModel = $("#api-rs-model").value.trim();
      const rsKey = $("#api-rs-key").value.trim();
      const res = await api("/api/runtime/test", {
        method: "POST",
        body: {
          mode: "api",
          role: "reason",
          base_url: rsUrl || $("#api-tr-url").value.trim(),
          model: rsModel || $("#api-tr-model").value.trim(),
          api_key: rsKey || sharedReviewKey(),
        },
      });
      const saved = await saveSettingsFromUI({ silent: true });
      sfx.save();
      toast(
        saved
          ? `审校接口连接成功，已自动保存云端配置：${res.reply}`
          : `审校接口连接成功：${res.reply}`
      );
    } catch (err) {
      toast(err.message, "err");
    } finally {
      btn.disabled = false;
      btn.textContent = "测试审校接口";
    }
  });

  // Modal closing & global shortcuts
  $$("[data-close-modal]").forEach((btn) =>
    btn.addEventListener("click", () => closeModal(btn.dataset.closeModal))
  );
  $$(".modal-backdrop").forEach((bd) => {
    bd.addEventListener("click", (e) => {
      if (e.target === bd) closeModal(bd.id);
    });
  });

  document.addEventListener("keydown", (e) => {
    if (e.isComposing || e.defaultPrevented) return;
    const dialog = document.querySelector(".modal-backdrop:not([hidden])");
    if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "o") {
      e.preventDefault();
      if (!dialog && !openingGame) $("#btn-open-game").click();
      return;
    }
    if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "s") {
      e.preventDefault();
      if (dialog) {
        const submit = dialog.querySelector(".modal-foot .btn-primary");
        if (submit && dialog.id === "modal-context") submit.click();
      } else if (state.tab === "settings") saveSettingsFromUI();
      else if (state.tab === "workbench" && quick) $("#btn-quick-save").click();
      else if (state.tab === "editor") {
        const dirty = $(".entry-textarea.dirty");
        if (dirty) dirty.closest(".entry-row").querySelector(".btn-save-row").click();
        else toast("没有未保存的译文");
      } else document.activeElement?.blur();
      return;
    }
    if (dialog && e.key === "Tab") {
      const items = [...dialog.querySelectorAll("input,textarea,select,button,a[href],[tabindex='0']")]
        .filter(el => !el.disabled && el.getClientRects().length);
      const edge = e.shiftKey ? items[0] : items.at(-1);
      if (document.activeElement === edge || !dialog.contains(document.activeElement)) {
        e.preventDefault();
        (e.shiftKey ? items.at(-1) : items[0])?.focus();
      }
      return;
    }
    if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "k") {
      if (dialog) { e.preventDefault(); return; }
      e.preventDefault();
      openCmdPalette();
    } else if (e.key === "Escape") {
      closeAllModals();
      closeMoreMenu();
    } else if (
      e.key === "/" &&
      state.tab === "editor" &&
      !document.querySelector(".modal-backdrop:not([hidden])") &&
      document.activeElement?.tagName !== "INPUT" &&
      document.activeElement?.tagName !== "TEXTAREA" &&
      document.activeElement?.tagName !== "SELECT" &&
      !document.activeElement?.isContentEditable
    ) {
      e.preventDefault();
      $("#editor-search").focus();
    }
  });
}

bindEvents();
bootstrap().catch((err) => toast(`初始化失败：${err.message}`, "err"));

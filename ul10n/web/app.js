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

async function api(path, options = {}) {
  const headers = {
    "Content-Type": "application/json",
    ...(SESSION_TOKEN ? { "X-UL10n-Token": SESSION_TOKEN } : {}),
    ...(options.headers || {}),
  };
  const init = { ...options, headers };
  if (init.body && typeof init.body !== "string") {
    init.body = JSON.stringify(init.body);
  }
  const resp = await fetch(path, init);
  const data = await resp.json().catch(() => ({}));
  if (!resp.ok) {
    if (resp.status === 403 && String(data.detail || "").includes("会话令牌")) {
      toast("后台服务已重启，正在自动刷新同步页面…");
      setTimeout(() => window.location.reload(), 700);
    }
    throw new Error(data.detail || `请求失败 (${resp.status})`);
  }
  return data;
}

function toast(message, type = "ok") {
  if (type === "err") sfx.error();
  const stack = $("#toast-stack");
  const el = document.createElement("div");
  el.className = `toast ${type}`;
  el.textContent = message;
  stack.appendChild(el);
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

function animateNum(el, nextVal) {
  if (!el) return;
  const target = Number(nextVal) || 0;
  const prev = Number(el.dataset.numVal ?? el.textContent) || 0;
  el.dataset.numVal = String(target);
  if (prev === target) {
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
  if (icoOn) icoOn.hidden = !on;
  if (icoOff) icoOff.hidden = on;
  const chk = $("#chk-sound-effects");
  if (chk) chk.checked = on;
}

function applyReasoningMode(disabled) {
  const off = Boolean(disabled);
  const heroGrid = $("#wb-hero-grid");
  if (heroGrid) heroGrid.classList.toggle("no-context", off);

  const ctxCard = $("#wb-context-card");
  if (ctxCard) ctxCard.hidden = off;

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
  if (clearCtxWrap) clearCtxWrap.hidden = off;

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
    .replaceAll('"', "&quot;");
}

function applyTheme(theme) {
  const t = theme === "light" ? "light" : "dark";
  document.documentElement.setAttribute("data-theme", t);
  $("#icon-sun").hidden = t === "dark";
  $("#icon-moon").hidden = t === "light";
  $$("#seg-theme button").forEach((b) => b.classList.toggle("active", b.dataset.val === t));
}

/* ── Navigation ────────────────────────────────────────────────────── */

function switchTab(tab) {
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
  const [data, recent] = await Promise.all([
    api(`/api/projects/${projectId}`),
    api(`/api/projects/${projectId}/entries?limit=12`),
  ]);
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
    if (p.protection_warning) warnLines.push(`⚠ ${p.protection_warning}`);
    for (const iss of severeIssues.slice(0, 2)) {
      warnLines.push(`⚠ ${iss.title}：${iss.detail}`);
    }
    const REPAIRABLE_CODES = new Set([
      "font_bundle_load_failed",
      "ugui_font_unstrip_failed",
      "endpoint_init_failed",
      "xuat_spam_shutdown",
      "from_lang_mismatch",
    ]);
    const canRepair = isUnity && severeIssues.some((i) => REPAIRABLE_CODES.has(i.code));
    if (warnLines.length) {
      protWarn.innerHTML = `<span class="banner-text">${escapeHtml(warnLines.join(" ｜ "))}</span>`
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
      dynHint.textContent = `💡 ${iss.title}：${iss.detail}`;
      dynHint.hidden = false;
    } else if (st.total < 25 && st.live === 0) {
      dynHint.textContent =
        "💡 提示：该游戏采用动态加载剧情或外置剧本，安全预扫描仅提取界面文本。启动游戏游玩时，画面中出现的对白将自动实时拦截翻译（首次约 0.3 秒，之后永久离线秒出）。";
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

  // Progress ring
  const pct = Math.max(0, Math.min(100, st.percent || 0));
  const circumference = 263.89;
  $("#wb-ring-fg").style.strokeDashoffset = String(circumference * (1 - pct / 100));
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

  const hasInfo = Boolean(ctx.genre || ctx.setting || ctx.summary || ctx.style);
  if (!hasInfo) {
    box.innerHTML = `<p class="muted-hint">尚未生成语境档案。点击「自动识别」将根据游戏文本归纳类型、文风与专名。</p>`;
    return;
  }
  const tags = [ctx.genre, ctx.setting, ctx.style].filter(Boolean);
  box.innerHTML = `
    <div class="ctx-tags">${tags.map((t) => `<span class="ctx-tag">${escapeHtml(t)}</span>`).join("")}</div>
    ${ctx.summary ? `<p class="ctx-summary">${escapeHtml(ctx.summary)}</p>` : ""}
    ${chars.length ? `<div class="muted-hint">角色：${escapeHtml(chars.join("、"))}</div>` : ""}
    ${terms.length ? `<div class="ctx-terms-wrap">${terms.map((t) => `<span class="ctx-term-chip">${escapeHtml(t)}</span>`).join("")}</div>` : ""}
  `;
}

function renderLiveFeed() {
  const box = $("#live-feed");
  if (!state.liveFeed.length) {
    box.innerHTML = `<div class="feed-empty">接入游戏并启动后，画面中出现的文本会自动实时翻译并显示在这里；点击任意一条即可立即修改译文。</div>`;
    return;
  }
  box.innerHTML = state.liveFeed
    .slice(0, 12)
    .map((item) => {
      const isNew = state.freshEntryIds.has(item.id);
      return `
        <div class="feed-row ${isNew ? "is-new" : ""}" data-orig="${escapeHtml(item.original)}">
          <span class="feed-orig">${escapeHtml(item.original)}</span>
          <span class="feed-tr">${escapeHtml(item.translation || "（等待译文）")}</span>
          <span class="badge ${item.source === "xuat_live" ? "live" : "static"}">${item.source === "xuat_live" ? "实时" : "静态"}</span>
          <span class="badge ${escapeHtml(item.status)}">${STATUS_LABELS[item.status] || item.status}</span>
        </div>
      `;
    })
    .join("");

  if (state.freshEntryIds.size) {
    setTimeout(() => state.freshEntryIds.clear(), 1200);
  }

  $$(".feed-row").forEach((row) => {
    row.addEventListener("click", () => {
      sfx.tap();
      state.editor.search = row.dataset.orig || "";
      state.editor.source = "all";
      state.editor.status = "all";
      state.editor.extraFilter = "";
      state.editor.offset = 0;
      $("#editor-search").value = state.editor.search;
      $$("#editor-sources button").forEach((b) => b.classList.toggle("active", b.dataset.source === "all"));
      $$("#editor-filters .pill").forEach((b) => b.classList.toggle("active", b.dataset.status === "all"));
      $$("#editor-extra-filters .pill").forEach((b) => b.classList.toggle("active", b.dataset.extra === ""));
      switchTab("editor");
    });
  });
}

function renderRuntime() {
  const rt = state.runtime;
  if (!rt) return;
  const tr = rt.roles?.translate || {};
  const rs = rt.roles?.reason || {};

  const dot = $("#engine-dot");
  dot.className = "dot " + (tr.state || "idle");

  const labelMap = {
    ready: tr.mode === "api" ? "云端翻译已配置" : `翻译引擎就绪`,
    starting: "正在加载模型…",
    idle: "本地引擎待命",
    missing: "未检测到模型",
    unconfigured: "请配置在线 API",
  };
  $("#engine-label").textContent = labelMap[tr.state] || "引擎待命";
  $("#engine-sub").textContent = tr.mode === "api" ? tr.label : (tr.backend ? `${tr.backend} 加速` : "点击预热或设置");

  $("#card-tr-name").textContent = tr.label || "未检测到翻译模型";
  const trBadge = $("#card-tr-state");
  trBadge.textContent = { ready: "运行中", starting: "启动中…", idle: "未启动", missing: "缺失" }[tr.state] || tr.state;
  trBadge.className = `badge ${tr.state || ""}`;

  $("#card-rs-name").textContent = rs.label || "未检测到推理模型";
  const rsBadge = $("#card-rs-state");
  rsBadge.textContent = { ready: "运行中", starting: "启动中…", idle: "按需待命", missing: "缺失" }[rs.state] || rs.state;
  rsBadge.className = `badge ${rs.state || ""}`;

  if (rt.gpu_name) {
    $("#set-gpu-hint").textContent = `已识别显卡：${rt.gpu_name}（支持 CUDA / Vulkan 自动加速与 CPU 回退）`;
  }
}

let taskPollTimer = null;
let doneHideTimer = null;
let liveSyncTimer = null;
let liveSyncInFlight = false;
let liveSyncQueued = false;
let lastProgressSyncAt = 0;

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
        api(`/api/projects/${pid}`),
        api(`/api/projects/${pid}/entries?limit=12`),
      ]);
      if (!state.project || state.project.id !== pid) return;
      state.project = data.project;
      state.stats = data.stats;
      state.context = data.context;
      state.liveFeed = recent.entries || [];
      renderWorkbench();
      if (state.tab === "editor" && !document.querySelector(".entry-textarea.dirty")) {
        await loadEntries({ skipWorkbench: true });
      }
    } catch {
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
        }
      }, 1500);
    }
  } else if (taskPollTimer) {
    clearInterval(taskPollTimer);
    taskPollTimer = null;
  }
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
    if (t.total > 0) {
      fill.classList.remove("indeterminate");
      const pct = Math.max(2, Math.min(100, t.percent || 0));
      fill.style.width = `${pct}%`;
      const speed = t.speed_per_min > 0 ? ` · ${t.speed_per_min} 条/分` : "";
      const eta = formatEta(t.total - t.current, t.speed_per_min);
      $("#gp-metrics").textContent = `${t.current} / ${t.total} (${pct}%)${speed}${eta}`;
    } else {
      fill.classList.add("indeterminate");
      fill.style.width = "36%";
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
    fill.style.width = "100%";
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
  return (
    srcBadge +
    `<span class="badge ${escapeHtml(e.status)}">${STATUS_LABELS[e.status] || e.status}</span>` +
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
  const q = new URLSearchParams({
    source: state.editor.source,
    status: state.editor.status,
    extra_filter: state.editor.extraFilter || "",
    search: state.editor.search,
    offset: String(state.editor.offset),
    limit: String(state.editor.limit),
  });
  const data = await api(`/api/projects/${state.project.id}/entries?${q}`);
  state.editor.entries = data.entries || [];
  state.editor.total = data.total || 0;
  state.stats = data.stats;
  if (!skipWorkbench) renderWorkbench();
  renderEditorList();
}

function renderEditorList() {
  const list = $("#editor-list");
  const entries = state.editor.entries;

  if (!entries.length) {
    const emptyHint =
      state.editor.source === "live"
        ? "暂无游戏内实时翻译记录。启动游戏游玩时，画面中出现的动态与剧情文本会自动捕获并实时显示在这里。"
        : "当前筛选下没有词条。可在工作台点击「扫描安全文本」、启动游戏实时捕获，或点击右上角「+ 添加」。";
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
        const skipToggleHtml = isSkipped
          ? `<button class="row-btn btn-unskip-row" title="恢复翻译此条">恢复</button>`
          : `<button class="row-btn btn-skip-row" title="标记为不翻译，游戏中保留原文">不翻</button>`;
        const taVal = isSkipped ? "" : e.translation;
        const taPlaceholder = isSkipped ? "已设为不翻译，游戏中将保留原文" : "输入译文…";
        return `
          <div class="entry-row ${isSel ? "is-selected" : ""}" data-id="${e.id}" data-source="${escapeHtml(e.source || "")}">
            <label class="row-check-wrap">
              <input type="checkbox" class="row-check" ${isSel ? "checked" : ""} />
            </label>
            <div>
              <div class="entry-orig">${escapeHtml(e.original)}</div>
              ${noteHtml}
            </div>
            <div class="entry-tr-wrap">
              <textarea class="entry-textarea ${isSkipped ? "is-skipped" : ""}" rows="1" ${isSkipped ? "disabled" : ""} data-orig-val="${escapeHtml(taVal)}" placeholder="${taPlaceholder}">${escapeHtml(taVal)}</textarea>
              <div class="entry-badges">${buildEntryBadgesHtml(e)}</div>
            </div>
            <div class="entry-actions">
              ${isSkipped ? "" : `<button class="row-btn btn-save-row" title="保存并同步到游戏 (Ctrl+Enter)">保存</button>`}
              ${isSkipped ? "" : `<button class="row-btn btn-retrans-row" title="重新翻译">重译</button>`}
              ${hasPrev ? `<button class="row-btn btn-undo-row" title="还原为：${escapeHtml(e.prev_translation)}">还原</button>` : ""}
              ${skipToggleHtml}
            </div>
          </div>
        `;
      })
      .join("");
  }

  $$(".entry-row").forEach((row) => {
    const id = Number(row.dataset.id);
    const chk = row.querySelector(".row-check");
    const ta = row.querySelector(".entry-textarea");
    const saveBtn = row.querySelector(".btn-save-row");
    const retransBtn = row.querySelector(".btn-retrans-row");
    const undoBtn = row.querySelector(".btn-undo-row");
    const skipBtn = row.querySelector(".btn-skip-row");
    const unskipBtn = row.querySelector(".btn-unskip-row");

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
    autoResize();

    let saveFlashTimer = null;
    const saveEntry = async ({ force = false } = {}) => {
      if (!saveBtn) return;
      const val = ta.value;
      const dirty = val !== ta.dataset.origVal;
      if (!dirty && !force) return;
      if (!dirty && !val.trim()) {
        ta.focus();
        return toast("请先输入译文", "err");
      }
      saveBtn.disabled = true;
      saveBtn.textContent = "保存中…";
      try {
        const res = await api(`/api/projects/${state.project.id}/entries/${id}`, {
          method: "PATCH",
          body: { translation: val },
        });
        ta.dataset.origVal = res.entry.translation;
        ta.classList.remove("dirty");
        saveBtn.classList.remove("save-active");
        state.stats = res.stats;
        renderWorkbench();
        const badges = row.querySelector(".entry-badges");
        badges.innerHTML = buildEntryBadgesHtml(res.entry);
        clearTimeout(saveFlashTimer);
        saveBtn.textContent = "已保存";
        saveFlashTimer = setTimeout(() => {
          if (saveBtn) saveBtn.textContent = "保存";
        }, 1200);
        sfx.save();
        toast("译文已保存并热同步到游戏");
      } catch (err) {
        saveBtn.textContent = "保存";
        toast(err.message, "err");
      } finally {
        saveBtn.disabled = false;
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
      if ((ev.ctrlKey || ev.metaKey) && ev.key === "Enter") {
        ev.preventDefault();
        saveEntry({ force: true });
      }
    });
    ta.addEventListener("blur", () => {
      if (ta.value !== ta.dataset.origVal) saveEntry({ force: false });
    });

    if (saveBtn) {
      saveBtn.addEventListener("mousedown", (ev) => ev.preventDefault());
      saveBtn.addEventListener("click", () => saveEntry({ force: true }));
    }

    if (retransBtn) {
      retransBtn.addEventListener("click", async () => {
        retransBtn.disabled = true;
        retransBtn.textContent = "翻译中…";
        try {
          const res = await api(`/api/projects/${state.project.id}/entries/${id}/retranslate`, {
            method: "POST",
            body: {},
          });
          ta.value = res.entry.translation;
          ta.dataset.origVal = res.entry.translation;
          autoResize();
          state.stats = res.stats;
          row.querySelector(".entry-badges").innerHTML = buildEntryBadgesHtml(res.entry);
          renderWorkbench();
          if (res.ok) sfx.save();
          toast(res.ok ? "重译完成并同步" : `重译提醒：${res.note}`, res.ok ? "ok" : "err");
        } catch (err) {
          toast(err.message, "err");
        } finally {
          retransBtn.disabled = false;
          retransBtn.textContent = "重译";
        }
      });
    }

    if (undoBtn) {
      undoBtn.addEventListener("click", async () => {
        try {
          const res = await api(`/api/projects/${state.project.id}/entries/${id}/restore`, { method: "POST" });
          state.stats = res.stats;
          sfx.save();
          loadEntries();
          toast("已还原上一版译文并同步");
        } catch (err) {
          toast(err.message, "err");
        }
      });
    }

    if (skipBtn) {
      skipBtn.addEventListener("click", async () => {
        try {
          const res = await api(`/api/projects/${state.project.id}/entries/${id}/skip`, { method: "POST" });
          state.stats = res.stats;
          sfx.tap();
          loadEntries();
          toast("已设为不翻译，游戏中将保留原文");
        } catch (err) {
          toast(err.message, "err");
        }
      });
    }

    if (unskipBtn) {
      unskipBtn.addEventListener("click", async () => {
        try {
          const res = await api(`/api/projects/${state.project.id}/entries/${id}/unskip`, { method: "POST" });
          state.stats = res.stats;
          sfx.tap();
          loadEntries();
          toast("已恢复该词条");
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

async function loadGlossaryView() {
  const sub = state.glossarySubtab;
  const isMem = sub === "global-memory";
  $("#panel-glossary").hidden = isMem;
  $("#panel-memory").hidden = !isMem;
  $("#btn-glossary-import").hidden = isMem;
  renderGlossaryImpactBanner();
  refreshGlossaryCounts();

  if (isMem) {
    const q = encodeURIComponent($("#memory-search").value.trim());
    const data = await api(`/api/memory?search=${q}`);
    const list = $("#memory-list");
    if (!data.items.length) {
      list.innerHTML = `<div class="feed-empty">暂无跨游戏翻译记忆。确认或修改译文后会自动沉淀到这里。</div>`;
      return;
    }
    list.innerHTML = data.items
      .map(
        (m) => `
        <div class="simple-row" data-mem-hash="${escapeHtml(m.src_hash)}">
          <span class="feed-orig" title="${escapeHtml(m.original)}">${escapeHtml(m.original)}</span>
          <input class="inline-edit-input mem-tr-input" value="${escapeHtml(m.translation)}" data-orig="${escapeHtml(m.translation)}" />
          <span class="badge">${m.source === "manual" ? "已修改" : "AI"}</span>
          <button class="btn-icon-sm danger-hover" data-del-mem="${escapeHtml(m.src_hash)}">删除</button>
        </div>
      `
      )
      .join("");
    $$(".mem-tr-input").forEach((inp) => {
      const saveMem = async () => {
        const val = inp.value.trim();
        if (!val || val === inp.dataset.orig) {
          inp.value = inp.dataset.orig;
          return;
        }
        const hash = inp.closest(".simple-row").dataset.memHash;
        try {
          await api(`/api/memory/${hash}`, { method: "PATCH", body: { translation: val } });
          inp.dataset.orig = val;
          const badge = inp.closest(".simple-row").querySelector(".badge");
          if (badge) badge.textContent = "已修改";
          sfx.save();
          toast("翻译记忆已更新");
        } catch (err) {
          toast(err.message, "err");
          inp.value = inp.dataset.orig;
        }
      };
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
        await api(`/api/memory/${b.dataset.delMem}`, { method: "DELETE" });
        sfx.tap();
        loadGlossaryView();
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
  const data = await api(`${baseUrl}?search=${q}`);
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
    const saveTerm = async () => {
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
        srcInp.value = srcInp.dataset.orig;
        dstInp.value = dstInp.dataset.orig;
        catSel.value = catSel.dataset.orig;
      }
    };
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
      await api(`${baseUrl}/${b.dataset.delTerm}`, { method: "DELETE" });
      sfx.tap();
      loadGlossaryView();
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
  const rules = (fonts || [])
    .filter((f) => f.has_preview && f.preview_url)
    .map(
      (f) =>
        `@font-face { font-family: "ul10n-font-${f.id}"; src: url("${f.preview_url}"); font-display: swap; }`
    );
  styleEl.textContent = rules.join("\n");
}

function applyFontPreview(fontOpt) {
  const stage = $("#font-preview-stage");
  const cap = $("#font-preview-caption");
  if (!stage || !fontOpt) return;
  const family = fontOpt.has_preview
    ? `"ul10n-font-${fontOpt.id}", "Microsoft YaHei", sans-serif`
    : `"Microsoft YaHei", sans-serif`;
  stage.style.fontFamily = family;
  if (cap) {
    cap.textContent = `当前预览：${fontOpt.name}（${fontOpt.tag}）· 切换后自动同步到游戏`;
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
        toast(err.message, "err");
      }
    });
  });
}

function renderSettings() {
  const s = state.settings;
  if (!s) return;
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

  $("#api-tr-url").value = s.translate_role?.base_url || "";
  $("#api-tr-model").value = s.translate_role?.model || "";
  $("#api-tr-key").value = s.translate_role?.api_key || "";
  $("#api-rs-url").value = s.reason_role?.base_url || "";
  $("#api-rs-model").value = s.reason_role?.model || "";
  $("#api-rs-key").value = s.reason_role?.api_key || "";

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
    const res = await api("/api/settings", { method: "PUT", body: payload });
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

function connectEvents() {
  const es = new EventSource("/api/events");
  let openedOnce = false;
  es.onopen = async () => {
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
  es.onmessage = (ev) => {
    let msg;
    try {
      msg = JSON.parse(ev.data);
    } catch {
      return;
    }
    if (msg.type === "hello") {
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
        renderWorkbench();
        if (state.tab === "editor") {
          scheduleLiveSync();
        }
      }
    } else if (msg.type === "context_updated") {
      if (state.project && msg.data.project_id === state.project.id) {
        state.context = msg.data.context;
        renderContextCard();
      }
    }
  };
}

/* ── Modals & Actions ──────────────────────────────────────────────── */

function openModal(id) {
  $(`#${id}`).hidden = false;
}
function closeModal(id) {
  $(`#${id}`).hidden = true;
}

async function openGameDir(dirPath) {
  if (!dirPath || !dirPath.trim()) return;
  try {
    const res = await api("/api/projects/open", { method: "POST", body: { game_dir: dirPath.trim() } });
    const projRes = await api("/api/projects");
    state.projects = projRes.projects || [];
    await selectProject(res.project.id);
    switchTab("workbench");
    closeModal("modal-open-path");
    const imp = res.imported?.added || 0;
    sfx.save();
    toast(imp ? `已打开「${res.project.name}」，安全读取词条 ${imp} 条` : `已打开「${res.project.name}」`);
  } catch (err) {
    toast(err.message, "err");
  }
}

async function nativePickAndOpen() {
  try {
    const res = await api("/api/projects/pick-folder", { method: "POST" });
    if (res.path) await openGameDir(res.path);
  } catch (err) {
    toast(err.message, "err");
  }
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
    { label: "切换黑曜暗夜 / 宣纸雅白外观", run: () => $("#btn-theme").click() },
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
  const render = (q = "") => {
    const low = q.trim().toLowerCase();
    const list = actions.filter((a) => !low || a.label.toLowerCase().includes(low));
    $("#cmd-list").innerHTML = list
      .map((a, i) => `<button class="cmd-item" data-idx="${i}">${escapeHtml(a.label)}</button>`)
      .join("");
    $$(".cmd-item").forEach((btn) =>
      btn.addEventListener("click", () => {
        sfx.tap();
        closeModal("modal-cmd");
        list[Number(btn.dataset.idx)].run();
      })
    );
  };
  $("#cmd-input").value = "";
  render();
  openModal("modal-cmd");
  $("#cmd-input").focus();
  $("#cmd-input").oninput = (e) => render(e.target.value);
}

/* ── Event Bindings ────────────────────────────────────────────────── */

function bindEvents() {
  $$(".nav-item").forEach((btn) =>
    btn.addEventListener("click", () => {
      if (state.tab !== btn.dataset.tab) sfx.tap();
      switchTab(btn.dataset.tab);
    })
  );

  $("#wb-direct-pill").addEventListener("click", () => {
    sfx.tap();
    switchTab("settings");
  });

  $("#project-select").addEventListener("change", (e) => {
    if (e.target.value) {
      sfx.tap();
      selectProject(e.target.value);
    }
  });

  $("#wb-source-lang").addEventListener("change", async (e) => {
    if (!state.project) return;
    const source_lang = e.target.value;
    try {
      const res = await api(`/api/projects/${state.project.id}/source-lang`, {
        method: "PATCH",
        body: { source_lang },
      });
      state.project = res.project;
      sfx.save();
      toast(`已将游戏源语言设为「${SOURCE_LANG_LABELS[source_lang] || source_lang}」并同步插件配置`);
    } catch (err) {
      toast(err.message, "err");
    }
  });

  $("#btn-open-game").addEventListener("click", () => {
    sfx.tap();
    openModal("modal-open-path");
  });
  $("#btn-empty-pick").addEventListener("click", nativePickAndOpen);
  $("#btn-modal-native-pick").addEventListener("click", nativePickAndOpen);
  $("#btn-empty-open-path").addEventListener("click", () => openGameDir($("#input-empty-path").value));
  $("#input-empty-path").addEventListener("keydown", (e) => {
    if (e.key === "Enter") openGameDir(e.target.value);
  });
  $("#btn-modal-open-confirm").addEventListener("click", () => openGameDir($("#modal-path-input").value));

  const setSoundEnabled = async (enabled) => {
    const next = Boolean(enabled);
    if (state.settings) state.settings.sound_effects = next;
    applySoundUI(next);
    if (next) sfx.toggle(true, { force: true });
    await api("/api/settings", { method: "PUT", body: { sound_effects: next } }).catch(() => {});
  };

  $("#btn-sound").addEventListener("click", () => {
    const current = state.settings ? state.settings.sound_effects !== false : true;
    setSoundEnabled(!current);
  });

  $("#chk-sound-effects").addEventListener("change", (e) => {
    setSoundEnabled(e.target.checked);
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
      toast(disabled ? "已关闭推理与审校，切换为直翻模式" : "已恢复游戏背景识别与审校功能");
    } catch (err) {
      e.target.checked = !disabled;
      applyReasoningMode(!disabled);
      toast(err.message, "err");
    }
  });

  $("#chk-auto-sync").addEventListener("change", async (e) => {
    const enabled = Boolean(e.target.checked);
    sfx.toggle(enabled);
    if (state.settings) state.settings.auto_sync_xuat = enabled;
    await api("/api/settings", { method: "PUT", body: { auto_sync_xuat: enabled } }).catch(() => {});
  });

  $("#chk-overlay-show-original")?.addEventListener("change", async (e) => {
    const enabled = Boolean(e.target.checked);
    sfx.toggle(enabled);
    if (state.settings) state.settings.overlay_show_original = enabled;
    try {
      const res = await api("/api/settings", { method: "PUT", body: { overlay_show_original: enabled } });
      state.settings = res.settings;
      toast(enabled ? "悬浮窗已开启显示原文" : "悬浮窗已切换为仅译文模式");
    } catch (err) {
      toast(err.message, "err");
    }
  });

  $("#sel-cloud-concurrency")?.addEventListener("change", async (e) => {
    const val = Number(e.target.value) || 5;
    sfx.tap();
    try {
      const res = await api("/api/settings", { method: "PUT", body: { cloud_concurrency: val } });
      state.settings = res.settings;
      state.runtime = res.runtime;
      toast(`云端 API 并发数已设为 ${res.settings.cloud_concurrency} 并立即生效`);
    } catch (err) {
      toast(err.message, "err");
    }
  });

  $("#sel-local-concurrency")?.addEventListener("change", async (e) => {
    const val = Number(e.target.value) || 2;
    sfx.tap();
    try {
      const res = await api("/api/settings", { method: "PUT", body: { local_concurrency: val } });
      state.settings = res.settings;
      state.runtime = res.runtime;
      renderRuntime();
      toast(`本地模型并发数已设为 ${res.settings.local_concurrency}（下次翻译自动按新槽位启动）`);
    } catch (err) {
      toast(err.message, "err");
    }
  });

  $("#btn-theme").addEventListener("click", async () => {
    const next = document.documentElement.getAttribute("data-theme") === "dark" ? "light" : "dark";
    applyTheme(next);
    sfx.toggle(next === "light");
    if (state.settings) {
      state.settings.theme = next;
      await api("/api/settings", { method: "PUT", body: { theme: next } }).catch(() => {});
    }
  });

  $("#btn-cmd").addEventListener("click", openCmdPalette);
  $("#engine-status-btn").addEventListener("click", () => {
    sfx.tap();
    switchTab("settings");
  });

  $("#btn-cancel-task").addEventListener("click", async () => {
    const btn = $("#btn-cancel-task");
    btn.disabled = true;
    btn.textContent = "停止中…";
    try {
      await api("/api/tasks/cancel", { method: "POST" });
      const cur = await api("/api/tasks/current");
      applyTaskState(cur.task);
    } catch {
      applyTaskState(null);
    } finally {
      btn.disabled = false;
      btn.textContent = "停止";
    }
  });

  // Workbench "更多 ▾" popover
  const moreMenu = $("#wb-more-menu");
  const closeMoreMenu = () => {
    if (moreMenu) moreMenu.hidden = true;
  };
  $("#btn-wb-more").addEventListener("click", (e) => {
    e.stopPropagation();
    sfx.tap();
    moreMenu.hidden = !moreMenu.hidden;
  });
  moreMenu.addEventListener("click", (e) => {
    if (e.target.closest("button")) closeMoreMenu();
    else e.stopPropagation();
  });
  document.addEventListener("click", closeMoreMenu);

  // Workbench actions
  $("#btn-auto-localize").addEventListener("click", async () => {
    if (!state.project) return;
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
      toast(err.message, "err");
    }
  });

  $("#btn-launch-game").addEventListener("click", async () => {
    if (!state.project) return;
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
    const clear_context = Boolean($("#clear-context")?.checked);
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
    btn.addEventListener("click", () => {
      if (!state.project) return;
      const fmt = btn.dataset.exportFmt;
      const scope = $("#export-scope")?.value || "done";
      const url = `/api/projects/${state.project.id}/export-text?fmt=${encodeURIComponent(fmt)}&scope=${encodeURIComponent(scope)}`;
      const a = document.createElement("a");
      a.href = url;
      a.download = "";
      document.body.appendChild(a);
      a.click();
      a.remove();
      sfx.done();
      toast(`已开始导出 ${fmt.toUpperCase()} 文件`);
    });
  });

  $("#btn-export-bundle").addEventListener("click", () => {
    if (!state.project) return;
    const a = document.createElement("a");
    a.href = `/api/projects/${state.project.id}/export-bundle`;
    a.download = "";
    document.body.appendChild(a);
    a.click();
    a.remove();
    sfx.done();
    toast("已导出便携汉化工程包 (.ul10n.json)");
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
      const raw = await file.text();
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

  $("#btn-export-patch").addEventListener("click", () => {
    if (!state.project) return;
    const a = document.createElement("a");
    a.href = `/api/projects/${state.project.id}/export-patch`;
    a.download = "";
    document.body.appendChild(a);
    a.click();
    a.remove();
    sfx.done();
    toast("正在打包独立离线中文补丁 (.zip)…");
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
      btn.textContent = "扫描安全文本";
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
    try {
      const res = await api(`/api/projects/${state.project.id}/tasks/translate`, {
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
    switchTab("editor");
  });
  $("#btn-quick-add").addEventListener("click", () => openModal("modal-import"));
  $("#btn-editor-add").addEventListener("click", () => openModal("modal-import"));

  $("#btn-confirm-import").addEventListener("click", async () => {
    if (!state.project) return;
    const content = $("#import-textarea").value;
    if (!content.trim()) return;
    try {
      const res = await api(`/api/projects/${state.project.id}/import-text`, {
        method: "POST",
        body: { content },
      });
      $("#import-textarea").value = "";
      closeModal("modal-import");
      state.stats = res.stats;
      renderWorkbench();
      if (state.tab === "editor") loadEntries();
      sfx.save();
      toast(`已添加 ${res.imported.added} 条词条`);
    } catch (err) {
      toast(err.message, "err");
    }
  });

  // Edit context modal (now includes `terms`!)
  $("#btn-edit-context").addEventListener("click", () => {
    const c = state.context || {};
    $("#ctx-genre").value = c.genre || "";
    $("#ctx-setting").value = c.setting || "";
    $("#ctx-style").value = c.style || "";
    $("#ctx-summary").value = c.summary || "";
    $("#ctx-characters").value = (c.characters || []).join("，");
    $("#ctx-terms").value = (c.terms || []).join("，");
    $("#ctx-notes").value = (c.notes || []).join("，");
    openModal("modal-context");
  });

  $("#btn-save-context").addEventListener("click", async () => {
    if (!state.project) return;
    const splitList = (v) => v.split(/[,，、]/).map((s) => s.trim()).filter(Boolean);
    const body = {
      game_name: state.project.name,
      genre: $("#ctx-genre").value.trim(),
      setting: $("#ctx-setting").value.trim(),
      style: $("#ctx-style").value.trim(),
      summary: $("#ctx-summary").value.trim(),
      characters: splitList($("#ctx-characters").value),
      terms: splitList($("#ctx-terms").value),
      notes: splitList($("#ctx-notes").value),
    };
    const res = await api(`/api/projects/${state.project.id}/context`, { method: "PUT", body });
    state.context = res.context;
    renderContextCard();
    closeModal("modal-context");
    sfx.save();
    toast("游戏语境已保存");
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
    sfx.tap();
    renderEditorList();
  });

  $("#btn-bulk-clear").addEventListener("click", () => {
    state.editor.selected.clear();
    sfx.tap();
    renderEditorList();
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
      btn.disabled = true;
      btn.textContent = "拉取中…";
      try {
        const res = await api("/api/runtime/models", {
          method: "POST",
          body: {
            role,
            base_url: $(urlSel).value.trim() || (role === "reason" ? $("#api-tr-url").value.trim() : ""),
            api_key: $(keySel).value.trim() || (role === "reason" ? $("#api-tr-key").value.trim() : ""),
          },
        });
        const models = res.models || [];
        $(listSel).innerHTML = models.map((m) => `<option value="${escapeHtml(m)}"></option>`).join("");
        sfx.save();
        toast(models.length ? `已拉取 ${models.length} 个可用模型，点击模型输入框即可挑选` : "接口未返回可用模型列表");
        if (models.length && !$(inputSel).value.trim()) {
          $(inputSel).value = models[0];
        }
      } catch (err) {
        toast(err.message, "err");
      } finally {
        btn.disabled = false;
        btn.textContent = "拉取模型列表";
      }
    });
  };
  bindFetchModels("#btn-fetch-tr-models", "translate", "#api-tr-url", "#api-tr-key", "#api-tr-model-list", "#api-tr-model");
  bindFetchModels("#btn-fetch-rs-models", "reason", "#api-rs-url", "#api-rs-key", "#api-rs-model-list", "#api-rs-model");

  $$(".segmented").forEach((seg) => {
    seg.querySelectorAll("button").forEach((btn) => {
      btn.addEventListener("click", () => {
        sfx.tap();
        seg.querySelectorAll("button").forEach((b) => b.classList.remove("active"));
        btn.classList.add("active");
        if (seg.id === "seg-mode") {
          const isLocal = btn.dataset.val === "local";
          $("#settings-local-panel").hidden = !isLocal;
          $("#settings-api-panel").hidden = isLocal;
        }
        if (seg.id === "seg-theme") applyTheme(btn.dataset.val);
      });
    });
  });

  $("#btn-save-settings").addEventListener("click", saveSettingsFromUI);

  $("#btn-warm-tr").addEventListener("click", async () => {
    toast("正在启动本地翻译引擎…");
    try {
      const res = await api("/api/runtime/start", { method: "POST", body: { role: "translate" } });
      state.runtime = res.runtime;
      renderRuntime();
      sfx.done();
      toast("翻译引擎已就绪");
    } catch (err) {
      toast(err.message, "err");
    }
  });

  $("#btn-stop-tr").addEventListener("click", async () => {
    const res = await api("/api/runtime/stop", { method: "POST", body: { role: "translate" } });
    state.runtime = res.runtime;
    renderRuntime();
    sfx.tap();
    toast("翻译引擎已停止");
  });

  $("#btn-stop-rs").addEventListener("click", async () => {
    const res = await api("/api/runtime/stop", { method: "POST", body: { role: "reason" } });
    state.runtime = res.runtime;
    renderRuntime();
    sfx.tap();
    toast("审校模型显存已释放");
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
          api_key: rsKey || $("#api-tr-key").value.trim(),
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
      if (e.target === bd) bd.hidden = true;
    });
  });

  document.addEventListener("keydown", (e) => {
    if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "k") {
      e.preventDefault();
      openCmdPalette();
    } else if (e.key === "Escape") {
      $$(".modal-backdrop").forEach((m) => (m.hidden = true));
      closeMoreMenu();
    } else if (
      e.key === "/" &&
      state.tab === "editor" &&
      document.activeElement.tagName !== "INPUT" &&
      document.activeElement.tagName !== "TEXTAREA"
    ) {
      e.preventDefault();
      $("#editor-search").focus();
    }
  });
}

bindEvents();
bootstrap().catch((err) => toast(`初始化失败：${err.message}`, "err"));

"""Unified translation pipeline shared by real-time XUAT requests and batch dictionary jobs.

Key optimizations:
- Pre-compiled word-boundary `GlossaryMatcher` (zero false positives on short Latin words, <0.1ms live).
- Project glossary priority over built-ins & cross-game memory (prevents cross-game semantic hijack).
- KV-Cache / Prompt-Cache friendly prompt split (game-invariant `system`, per-line dynamic `user`).
- Safe outer rich-text tag peel & inline `<sprite=...>` freeze masking (slashes retry latency).
- XUAT `{{A}}` dynamic-number guidance, compact UI button length cues, and quote-style normalization.
"""
from __future__ import annotations

import json
import re
from functools import lru_cache
import threading
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass
from typing import Callable

from ul10n.core.db import GlobalStore, ProjectStore
from ul10n.core.models import (
    Entry,
    GameContext,
    GlossaryItem,
    STATUS_EDITED,
    STATUS_FAILED,
    STATUS_SKIPPED,
    STATUS_TRANSLATED,
)
from ul10n.core.quality import (
    ExclusionMatcher,
    GlossaryMatcher,
    apply_quote_style,
    check_translation_quality,
    has_extra_paragraph,
    clean_model_output,
    extract_placeholders,
    is_noisy_context_line,
    is_safe_for_global_memory,
    is_short_ui_button,
    is_translatable,
    lookup_builtin_ui,
    protect_inline_markup,
    restore_inline_markup,
    restore_missing_tags,
)
from ul10n.engine.context_builder import parse_context_term_pairs
from ul10n.engine.llm_client import LLMClient, extract_json_object, is_hy_mt_model

_TARGET_LANG_NAMES = {
    "zh-cn": "Simplified Chinese",
    "zh": "Simplified Chinese",
    "zh-tw": "Traditional Chinese",
    "en": "English",
    "ja": "Japanese",
    "ko": "Korean",
}


@dataclass(frozen=True)
class TranslationOutcome:
    entry: Entry
    translation: str
    from_cache: bool
    ok: bool
    note: str = ""


def build_glossary_matcher(
    project_terms: list[GlossaryItem],
    global_terms: list[GlossaryItem] | None = None,
    context: GameContext | None = None,
) -> GlossaryMatcher:
    """Compile a fast word-boundary GlossaryMatcher with strict project > global > context priority."""
    proj_pairs = [(g.term, g.translation) for g in (project_terms or [])]
    glob_pairs = [(g.term, g.translation) for g in (global_terms or [])]
    ctx_pairs = (
        [(src, dst) for src, dst, _cat in parse_context_term_pairs(context)]
        if context and (context.characters or context.terms)
        else []
    )
    return GlossaryMatcher(
        project_pairs=proj_pairs,
        global_pairs=glob_pairs,
        context_pairs=ctx_pairs,
    )


def _match_glossary(
    source_text: str,
    terms: list[GlossaryItem],
    context: GameContext | None = None,
    limit: int = 10,
    matcher: GlossaryMatcher | None = None,
) -> list[tuple[str, str]]:
    """Match explicit glossary entries AND GameContext characters/terms with word-boundary safety."""
    if matcher is not None:
        return matcher.match(source_text, limit=limit)
    compiled = build_glossary_matcher(terms, [], context)
    return compiled.match(source_text, limit=limit)


_DESC_STOPWORDS = frozenset({
    "there", "after", "while", "where", "these", "those", "their", "which",
    "about", "every", "other", "under", "before", "should", "would", "could",
    "because", "through", "between", "without", "during", "against", "since",
    "until", "although", "however", "inside", "outside", "within", "across",
    "along", "around", "behind", "below", "beside", "beyond", "still", "never",
    "always", "maybe", "please", "thank", "thanks", "sorry", "hello", "welcome",
})


@lru_cache(maxsize=12)
def _description_index(summary: str) -> tuple[str, dict[str, str]]:
    """Index pasted store descriptions once, keeping inference independent of their length."""
    index = {}
    intro = ""
    for paragraph in re.split(r"[\r\n]+|(?<=[.!?。！？])\s+", summary):
        line = paragraph.strip()
        if not line:
            continue
        intro = intro or line[:132]
        for word in re.findall(r"[A-Za-z]{5,}", line):
            low = word.casefold()
            if word[0].isupper() and low not in _DESC_STOPWORDS:
                index.setdefault(low, line[:132])
    return intro, index


def context_excerpt(context: GameContext, source: str) -> str:
    intro, index = _description_index(context.summary)
    for word in re.findall(r"[A-Za-z]{5,}", source):
        match = index.get(word.casefold())
        if match and match.casefold() not in source.casefold():
            return match
    return intro if intro and intro.casefold() not in source.casefold() else ""


def build_translation_messages(
    source_text: str,
    *,
    target_lang: str,
    model_name: str,
    glossary_hits: list[tuple[str, str]],
    context: GameContext,
    fix_hint: str = "",
    prev_originals: list[str] | None = None,
    short_ui: bool = False,
    minimal_mode: bool = False,
) -> list[dict[str, str]]:
    """Build KV-cache-friendly prompts for Hy-MT3 or general instruction LLMs."""
    lang_key = target_lang.casefold()
    lang_name = _TARGET_LANG_NAMES.get(lang_key, "Simplified Chinese")
    neighbors = [
        s.strip().replace("\n", " ")[:120]
        for s in (prev_originals or [])
        if s and s.strip() and not is_noisy_context_line(s)
    ][-2:]

    if is_hy_mt_model(model_name):
        # Hy-MT3 (1.8B) is a specialized translation model trained on concise official templates.
        # NEVER inject English metadata keys (`Style:`, `Adjacent lines`, `tokens (⟦S0⟧)`, `<color=...>`)
        # which cause 1.8B models to translate/echo the prompt itself into the game dialogue!
        is_zh_target = lang_key in ("zh-cn", "zh", "zh-tw")
        zh_label = "繁体中文" if lang_key == "zh-tw" else "简体中文"
        has_special_tokens = ("⟦S" in source_text) or bool(extract_placeholders(source_text))
        lines: list[str] = []

        if is_zh_target:
            has_ref = False
            if not minimal_mode:
                if context.is_ready:
                    ctx_parts = [p.strip()[:96] for p in (context.genre, context.setting, context.style) if p and p.strip()]
                    excerpt = context_excerpt(context, source_text)
                    if excerpt:
                        ctx_parts.append(excerpt)
                    if context.notes:
                        ctx_parts.append(context.notes[0][:64])
                    if ctx_parts:
                        lines.append("背景：" + " / ".join(ctx_parts))
                        has_ref = True
                if neighbors and not fix_hint:
                    lines.append("上文：" + " | ".join(neighbors))
                    has_ref = True
                if glossary_hits:
                    lines.append("参考下面的翻译：")
                    for src, dst in glossary_hits:
                        lines.append(f"{src} 翻译成 {dst}")
                    has_ref = True
                if has_ref:
                    lines.append("")

            if has_ref:
                inst = f"参考上面的信息，将以下文本翻译为{zh_label}，注意不需要翻译上文，只需要输出翻译后的结果，不要额外解释："
            else:
                inst = f"将以下文本翻译为{zh_label}，注意只需要输出翻译后的结果，不要额外解释："
            if has_special_tokens:
                inst += "保留其中的占位符和格式标记不要改动。"
            lines.extend([inst, "", source_text])
            return [{"role": "user", "content": "\n".join(lines)}]

        if not minimal_mode and glossary_hits:
            lines.append("Reference the following translations:")
            for src, dst in glossary_hits:
                lines.append(f"{src} translates to {dst}")
            lines.append("")
        inst_en = f"Translate the following segment into {lang_name}, without additional explanation."
        if has_special_tokens:
            inst_en += " Keep all placeholders and format markers intact."
        lines.extend([inst_en, "", source_text])
        return [{"role": "user", "content": "\n".join(lines)}]

    # General instruction LLM (Qwen3.5 / DeepSeek / OpenAI / Gemini):
    # Keep `system` 100% invariant per game so llama-server KV cache & cloud Prompt Caching stay hot!
    sys_lines = [
        f"将游戏文本译为{lang_name}。只输出当前句译文。保留占位符、标签、按键名和换行。菜单用简短措辞。",
    ]
    if context.is_ready:
        intro, _ = _description_index(context.summary)
        ctx_bits = [
            context.genre,
            context.setting,
            context.style,
            intro,
        ]
        ctx_str = " / ".join(b[:96] for b in ctx_bits if b)
        if ctx_str:
            sys_lines.append("语境：" + ctx_str)
        if context.notes:
            sys_lines.append("要点：" + "；".join(n[:40] for n in context.notes[:2]))

    # Dynamic per-sentence hints go in `user` BEFORE `source_text` (source_text always stays on last line)
    user_parts: list[str] = []
    if context.is_ready:
        excerpt = context_excerpt(context, source_text)
        intro, _ = _description_index(context.summary)
        if excerpt and excerpt != intro:
            user_parts.append("相关背景：" + excerpt)
    if glossary_hits:
        user_parts.append("术语：" + "，".join(f"{s}={t}" for s, t in glossary_hits))
    if fix_hint:
        user_parts.append("修正：" + fix_hint)
    if user_parts:
        user_content = "\n".join(user_parts) + "\n\n" + source_text
    else:
        user_content = source_text

    return [
        {"role": "system", "content": "\n".join(sys_lines)},
        {"role": "user", "content": user_content},
    ]


def _build_cloud_batch_messages(
    originals: list[str],
    *,
    target_lang: str,
    glossary_hits: list[tuple[str, str]],
    context: GameContext,
) -> list[dict[str, str]]:
    """Compact JSON-keyed batch prompt saving 70-85% cloud input tokens with strict ID alignment."""
    lang_name = _TARGET_LANG_NAMES.get(target_lang.casefold(), "Simplified Chinese")
    sys_lines = [
        f"你是中文游戏本地化译者，将下列游戏文本自然准确地批量译为{lang_name}（避免机翻腔，短按钮尽量2~4字精炼）。",
        "规则：严格保留占位符({0}/{{A}}/%s)、标记(⟦S0⟧)、富文本标签(<color=...>)、按键名、数字与换行(\\n)；"
        "{{A}}/{{B}}代表运行时数字请配自然量词；按编号逐条翻译，只输出严格JSON对象 {\"1\":\"译文1\",...}，不遗漏不解释。",
    ]
    if context.is_ready:
        ctx_bits = [
            context.genre,
            context.setting,
            context.style,
            context_excerpt(context, " ".join(originals)),
        ]
        ctx_str = " / ".join(b[:96] for b in ctx_bits if b)
        if ctx_str:
            sys_lines.append("语境：" + ctx_str)
        if context.notes:
            sys_lines.append("要点：" + "；".join(n[:40] for n in context.notes[:2]))
    if glossary_hits:
        sys_lines.append("术语：" + "，".join(f"{s}={t}" for s, t in glossary_hits))

    payload = {str(i): text for i, text in enumerate(originals, start=1)}
    return [
        {"role": "system", "content": "\n".join(sys_lines)},
        {"role": "user", "content": json.dumps(payload, ensure_ascii=False)},
    ]


class TranslationPipeline:
    """Translates single entries (live XUAT) or batches with memory, glossary, and quality gate."""

    def __init__(
        self,
        global_store: GlobalStore,
        project_store: ProjectStore,
        *,
        target_lang: str = "zh-CN",
        temperature: float = 0.2,
        max_tokens: int = 1024,
        quote_style: str = "auto",
    ):
        self.global_store = global_store
        self.project_store = project_store
        self.target_lang = target_lang
        self.temperature = temperature
        self.max_tokens = max_tokens
        self.quote_style = quote_style or "auto"

    def _combined_glossary(self) -> list[GlossaryItem]:
        proj = self.project_store.list_glossary()
        glob = self.global_store.list_glossary()
        return proj + glob

    def _resolve_matcher(
        self,
        context: GameContext,
        glossary: list[GlossaryItem] | None,
        glossary_matcher: GlossaryMatcher | None,
    ) -> GlossaryMatcher:
        if glossary_matcher is not None:
            return glossary_matcher
        if glossary is not None:
            return build_glossary_matcher(glossary, [], context)
        return build_glossary_matcher(
            self.project_store.list_glossary(),
            self.global_store.list_glossary(),
            context,
        )

    def _resolve_exclusion_matcher(
        self, exclusion_matcher: ExclusionMatcher | None
    ) -> ExclusionMatcher:
        if exclusion_matcher is not None:
            return exclusion_matcher
        rules = self.project_store.load_exclusion_rules()
        return ExclusionMatcher(rules.source_patterns, rules.output_patterns)

    def _try_safe_memory_hit(
        self,
        original: str,
        matcher: GlossaryMatcher,
        excl: ExclusionMatcher | None = None,
    ) -> str | None:
        """Return cross-game memory hit ONLY when safe (no project glossary conflict or ambiguous 1-word risk)."""
        if matcher.has_project_hit(original):
            return None
        mem_entry = self.global_store.get_memory_entry(original, self.target_lang)
        if not mem_entry:
            return None
        mem_tr, mem_src = mem_entry
        if mem_src != "manual" and not is_safe_for_global_memory(original, "ai"):
            return None
        if not check_translation_quality(original, mem_tr, exclusion_matcher=excl).passed:
            return None
        return apply_quote_style(mem_tr, self.quote_style)

    def _maybe_store_memory(self, original: str, translation: str, matcher: GlossaryMatcher) -> None:
        """Persist to cross-game memory ONLY when context-independent and safe against semantic drift."""
        if not is_safe_for_global_memory(original, "ai"):
            return
        if matcher.has_project_hit(original):
            return
        self.global_store.put_memory(original, translation, self.target_lang, source="ai")

    def translate_one(
        self,
        original: str,
        client: LLMClient | None,
        *,
        source: str = "xuat_live",
        force_retranslate: bool = False,
        fix_hint: str = "",
        context: GameContext | None = None,
        glossary: list[GlossaryItem] | None = None,
        glossary_matcher: GlossaryMatcher | None = None,
        exclusion_matcher: ExclusionMatcher | None = None,
        prev_originals: list[str] | None = None,
    ) -> TranslationOutcome:
        """Translate a single string with full cache/glossary/exclusion/quality/persistence loop."""
        # 1. Non-translatable short-circuit
        if not is_translatable(original):
            entry = self.project_store.upsert_entry(
                original, original, status=STATUS_SKIPPED, source=source
            )
            return TranslationOutcome(entry, original, from_cache=True, ok=True)

        excl = self._resolve_exclusion_matcher(exclusion_matcher)

        # 1b. User-configured source exclusion short-circuit (always keep original untouched)
        src_excl_rule = excl.match_source(original)
        if src_excl_rule and not force_retranslate:
            entry = self.project_store.upsert_entry(
                original,
                "",
                status=STATUS_SKIPPED,
                source=source,
                quality_note=f"命中原文排除规则: {src_excl_rule}",
            )
            return TranslationOutcome(entry, original, from_cache=True, ok=True)

        # 2. Existing project entry cache (skipped / locked / edited / translated always wins unless force)
        existing = self.project_store.get_by_original(original)
        if existing and not force_retranslate:
            if existing.status == STATUS_SKIPPED:
                return TranslationOutcome(existing, original, from_cache=True, ok=True)
            if existing.locked or existing.status in (STATUS_EDITED, STATUS_TRANSLATED):
                if existing.translation:
                    # Bypass polluted non-locked AI translations matching user output exclusion rules
                    polluted = (
                        not existing.locked
                        and existing.status == STATUS_TRANSLATED
                        and (has_extra_paragraph(original, existing.translation) or excl.match_output(original, existing.translation) is not None)
                    )
                    if not polluted:
                        if source == "xuat_live" and existing.id:
                            existing = self.project_store.mark_live_seen(existing.id) or existing
                        return TranslationOutcome(existing, existing.translation, from_cache=True, ok=True)

        ctx = context if context is not None else self.project_store.load_context()
        matcher = self._resolve_matcher(ctx, glossary, glossary_matcher)

        # 3. Exact project glossary match (beats built-ins and cross-game memory!)
        if not force_retranslate:
            exact_term = matcher.exact_project_lookup(original)
            if exact_term:
                entry = self.project_store.upsert_entry(
                    original, exact_term, status=STATUS_TRANSLATED, source=source, quality_note=""
                )
                return TranslationOutcome(entry, exact_term, from_cache=True, ok=True)

        # 4. Authoritative built-in UI vocabulary
        if not force_retranslate:
            builtin = lookup_builtin_ui(original)
            if builtin:
                entry = self.project_store.upsert_entry(
                    original, builtin, status=STATUS_TRANSLATED, source=source, quality_note=""
                )
                return TranslationOutcome(entry, builtin, from_cache=True, ok=True)

        # 5. Context-safe cross-game global memory
        if not force_retranslate:
            mem_hit = self._try_safe_memory_hit(original, matcher, excl)
            if mem_hit:
                entry = self.project_store.upsert_entry(
                    original, mem_hit, status=STATUS_TRANSLATED, source=source, quality_note=""
                )
                return TranslationOutcome(entry, mem_hit, from_cache=True, ok=True)

        if client is None:
            entry = self.project_store.upsert_entry(
                original, "", status=STATUS_FAILED, source=source, quality_note="翻译引擎未就绪"
            )
            return TranslationOutcome(entry, original, from_cache=False, ok=False, note="翻译引擎未就绪")

        # 6. Model translation with safe tag peel/freeze + quality gate + 1 targeted retry
        hits = matcher.match(original, limit=10)
        masked_src, outer_tags, frozen_tokens = protect_inline_markup(original)
        short_ui = is_short_ui_button(original)
        is_hymt = is_hy_mt_model(client.model)

        candidate = ""
        last_check = None
        current_hint = fix_hint
        base_temp = max(0.0, min(1.0, float(self.temperature)))
        for attempt in range(2):
            messages = build_translation_messages(
                masked_src,
                target_lang=self.target_lang,
                model_name=client.model,
                glossary_hits=hits,
                context=ctx,
                fix_hint=current_hint,
                prev_originals=None,
                short_ui=short_ui,
                minimal_mode=(attempt > 0 and is_hymt),
            )
            temp = base_temp if attempt == 0 else max(0.1, base_temp * 0.5)
            is_live_fast = (source == "xuat_live")
            if getattr(client, "is_cloud", False):
                min_floor = 256 if is_live_fast else 512
            else:
                min_floor = 128 if is_live_fast else 192
            cap_max = max(int(self.max_tokens), min_floor)
            dyn_max = max(min_floor, min(cap_max, max(len(masked_src) * 3 + 96, min_floor)))
            res = client.chat(messages, temperature=temp, max_tokens=dyn_max)
            cleaned = clean_model_output(res.content)
            unmasked = restore_inline_markup(cleaned, outer_tags, frozen_tokens)
            candidate = apply_quote_style(restore_missing_tags(original, unmasked), self.quote_style)
            last_check = check_translation_quality(original, candidate, exclusion_matcher=excl)
            if last_check.passed:
                break
            current_hint = f"上次译文存在问题（{last_check.note}），请严格修正并只输出准确中文译文。"

        if last_check and last_check.passed:
            entry = self.project_store.upsert_entry(
                original,
                candidate,
                status=STATUS_TRANSLATED,
                source=source,
                quality_note="",
                review_level="" if force_retranslate else None,
                review_reason="" if force_retranslate else None,
                preserve_locked=not force_retranslate,
            )
            if entry.translation == candidate and not entry.locked:
                self._maybe_store_memory(original, candidate, matcher)
            return TranslationOutcome(entry, candidate, from_cache=False, ok=True)

        note = last_check.note if last_check else "翻译未通过质量检查"
        entry = self.project_store.upsert_entry(
            original,
            "" if has_extra_paragraph(original, candidate) else candidate,
            status=STATUS_FAILED,
            source=source,
            quality_note=note,
            preserve_locked=not force_retranslate,
        )
        # Never push failed/corrupted/prompt-leaked translations into the running game; fall back to original!
        return TranslationOutcome(entry, original, from_cache=False, ok=False, note=note)

    def translate_batch_cloud(
        self,
        entries: list[Entry],
        client: LLMClient,
        *,
        force_retranslate: bool = False,
        context: GameContext | None = None,
        glossary: list[GlossaryItem] | None = None,
        glossary_matcher: GlossaryMatcher | None = None,
        exclusion_matcher: ExclusionMatcher | None = None,
        live: bool = False,
        max_items_per_batch: int = 15,
        max_chars_per_batch: int = 1600,
        max_workers: int = 1,
        is_cancelled: Callable[[], bool] | None = None,
        on_item: Callable[[TranslationOutcome], None] | None = None,
        on_wait_live: Callable[[], None] | None = None,
    ) -> list[TranslationOutcome]:
        """Token-efficient JSON-keyed batch translation for cloud APIs with true multi-worker concurrency."""
        outcomes: list[TranslationOutcome] = []
        out_lock = threading.Lock()
        ctx = context if context is not None else self.project_store.load_context()
        matcher = self._resolve_matcher(ctx, glossary, glossary_matcher)
        excl = self._resolve_exclusion_matcher(exclusion_matcher)
        need_llm: list[Entry] = []

        def _record(oc: TranslationOutcome) -> None:
            with out_lock:
                outcomes.append(oc)
                if on_item:
                    on_item(oc)

        # Step 1: Resolve zero-token local hits first (respecting project glossary & exclusion rules)
        for entry in entries:
            if is_cancelled and is_cancelled():
                return outcomes
            orig = entry.original
            if not is_translatable(orig):
                upd = self.project_store.upsert_entry(orig, orig, status=STATUS_SKIPPED, source=entry.source)
                _record(TranslationOutcome(upd, orig, from_cache=True, ok=True))
                continue
            src_excl = excl.match_source(orig)
            if src_excl and not force_retranslate:
                upd = self.project_store.upsert_entry(
                    orig,
                    "",
                    status=STATUS_SKIPPED,
                    source=entry.source,
                    quality_note=f"命中原文排除规则: {src_excl}",
                )
                _record(TranslationOutcome(upd, orig, from_cache=True, ok=True))
                continue
            if not force_retranslate:
                existing = self.project_store.get_by_original(orig)
                if existing and existing.status == STATUS_SKIPPED:
                    _record(TranslationOutcome(existing, orig, from_cache=True, ok=True))
                    continue
                if existing and (existing.locked or existing.status in (STATUS_EDITED, STATUS_TRANSLATED)) and existing.translation:
                    polluted = (
                        not existing.locked
                        and existing.status == STATUS_TRANSLATED
                        and (has_extra_paragraph(orig, existing.translation) or excl.match_output(orig, existing.translation) is not None)
                    )
                    if not polluted:
                        _record(TranslationOutcome(existing, existing.translation, from_cache=True, ok=True))
                        continue
                exact_term = matcher.exact_project_lookup(orig)
                if exact_term:
                    upd = self.project_store.upsert_entry(orig, exact_term, status=STATUS_TRANSLATED, source=entry.source, quality_note="")
                    _record(TranslationOutcome(upd, exact_term, from_cache=True, ok=True))
                    continue
                builtin = lookup_builtin_ui(orig)
                if builtin:
                    upd = self.project_store.upsert_entry(orig, builtin, status=STATUS_TRANSLATED, source=entry.source, quality_note="")
                    _record(TranslationOutcome(upd, builtin, from_cache=True, ok=True))
                    continue
                mem_hit = self._try_safe_memory_hit(orig, matcher, excl)
                if mem_hit:
                    upd = self.project_store.upsert_entry(orig, mem_hit, status=STATUS_TRANSLATED, source=entry.source, quality_note="")
                    _record(TranslationOutcome(upd, mem_hit, from_cache=True, ok=True))
                    continue
            need_llm.append(entry)

        # Step 2: Pack remaining entries into character- & count-bounded batches
        chunks: list[list[Entry]] = []
        cur: list[Entry] = []
        cur_chars = 0
        for e in need_llm:
            elen = len(e.original)
            if cur and (len(cur) >= max_items_per_batch or cur_chars + elen > max_chars_per_batch):
                chunks.append(cur)
                cur = []
                cur_chars = 0
            cur.append(e)
            cur_chars += elen
        if cur:
            chunks.append(cur)

        base_temp = max(0.0, min(1.0, float(self.temperature)))

        def _process_chunk(chunk: list[Entry]) -> None:
            if is_cancelled and is_cancelled():
                return
            if on_wait_live:
                on_wait_live()
            if is_cancelled and is_cancelled():
                return
            if len(chunk) == 1:
                oc = self.translate_one(
                    chunk[0].original,
                    client,
                    source=chunk[0].source,
                    force_retranslate=force_retranslate,
                    context=ctx,
                    glossary=glossary,
                    glossary_matcher=matcher,
                    exclusion_matcher=excl,
                )
                _record(oc)
                return

            masked_pack = [protect_inline_markup(e.original) for e in chunk]
            masked_originals = [m[0] for m in masked_pack]
            joined_src = "\n".join(e.original for e in chunk)
            hits = matcher.match(joined_src, limit=14)
            messages = _build_cloud_batch_messages(
                masked_originals,
                target_lang=self.target_lang,
                glossary_hits=hits,
                context=ctx,
            )
            batch_max_tokens = min(
                max(int(self.max_tokens), 2048),
                max(512, sum(len(s) for s in masked_originals) * 3 + 128 * len(masked_originals)),
            )
            parsed: dict | None = None
            try:
                res = client.chat(messages, temperature=base_temp, max_tokens=batch_max_tokens)
                parsed = extract_json_object(res.content)
            except TimeoutError:
                if live:
                    raise
                parsed = None
            except Exception:
                if live:
                    raise
                parsed = None

            for idx, (e, (_msrc, outer_tags, frozen_tokens)) in enumerate(zip(chunk, masked_pack), start=1):
                if is_cancelled and is_cancelled():
                    break
                raw_tr = None
                if isinstance(parsed, dict):
                    raw_tr = parsed.get(str(idx))
                    if raw_tr is None:
                        raw_tr = parsed.get(idx)  # type: ignore[arg-type]

                if isinstance(raw_tr, str) and raw_tr.strip():
                    unmasked = restore_inline_markup(clean_model_output(raw_tr), outer_tags, frozen_tokens)
                    candidate = apply_quote_style(restore_missing_tags(e.original, unmasked), self.quote_style)
                    if check_translation_quality(e.original, candidate, exclusion_matcher=excl).passed:
                        upd = self.project_store.upsert_entry(
                            e.original,
                            candidate,
                            status=STATUS_TRANSLATED,
                            source=e.source,
                            quality_note="",
                            review_level="" if force_retranslate else None,
                            review_reason="" if force_retranslate else None,
                            preserve_locked=not force_retranslate,
                        )
                        if upd.translation == candidate and not upd.locked:
                            self._maybe_store_memory(e.original, candidate, matcher)
                        _record(TranslationOutcome(upd, candidate, from_cache=False, ok=True))
                        continue

                # Strict per-item fallback guarantees zero dropped or corrupted entries (still bounded by live deadline)
                try:
                    oc = self.translate_one(
                        e.original,
                        client,
                        source=e.source,
                        force_retranslate=force_retranslate,
                        context=ctx,
                        glossary=glossary,
                        glossary_matcher=matcher,
                        exclusion_matcher=excl,
                    )
                    _record(oc)
                except TimeoutError:
                    if live:
                        note = "批量响应缺失且单条补翻超时"
                        upd = self.project_store.upsert_entry(
                            e.original, "", status=STATUS_FAILED, source=e.source, quality_note=note,
                        )
                        _record(TranslationOutcome(upd, e.original, from_cache=False, ok=False, note=note))
                    else:
                        raise

        # Step 3: Execute chunks sequentially or concurrently up to user's cloud_concurrency!
        eff_workers = max(1, min(int(max_workers or 1), len(chunks), 20))
        if eff_workers <= 1 or len(chunks) <= 1:
            for chunk in chunks:
                if is_cancelled and is_cancelled():
                    break
                _process_chunk(chunk)
        else:
            with ThreadPoolExecutor(max_workers=eff_workers) as pool:
                futs = [pool.submit(_process_chunk, ch) for ch in chunks]
                for fut in as_completed(futs):
                    fut.result()

        return outcomes

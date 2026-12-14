"""Bounded live inference. HTTP waiters never occupy inference workers."""
from __future__ import annotations

import asyncio
from concurrent.futures import Future, ThreadPoolExecutor
from contextlib import nullcontext
from collections import Counter
import logging
import threading
import time

from ul10n.core.font_compat import sanitize_for_legacy_static_atlas
from ul10n.core.models import (
    AppSettings, Entry, STATUS_EDITED, STATUS_FAILED, STATUS_SKIPPED, STATUS_TRANSLATED,
)
from ul10n.core.quality import (
    apply_quote_style, check_translation_quality, has_extra_paragraph, is_safe_for_global_memory,
    is_translatable, lookup_builtin_ui,
)
from ul10n.engine.llm_client import LLMClient, is_hy_mt_model
from ul10n.engine.translator import TranslationPipeline
from ul10n.server.state import AppServices

_LOG = logging.getLogger(__name__)
LIVE_TIMEOUT = 18.0
MAX_PENDING = 256


class LiveDispatcher:
    def __init__(self, services: AppServices):
        self.services = services
        self._pool = ThreadPoolExecutor(max_workers=20, thread_name_prefix="live")
        self._lock = threading.Lock()
        self._pending: dict[tuple[str, str], Future[str]] = {}

        self._preparing = Counter()
        self._maintenance = set()
        self._lookup = ThreadPoolExecutor(max_workers=8, thread_name_prefix="lookup")

    def close(self):
        self._lookup.shutdown(wait=True, cancel_futures=True)
        self._pool.shutdown(wait=True, cancel_futures=True)

    def exclusive(self, operation, pid, **kwargs):
        """Do not clear or close a store while a reader can still publish to it."""
        with self._lock:
            if pid in self._maintenance or self._preparing[pid] or any(k[0] == pid for k in self._pending):
                raise RuntimeError("实时翻译或项目维护尚未完成，请稍后重试")
            self._maintenance.add(pid)
        try:
            return operation(pid, **kwargs)
        finally:
            with self._lock:
                self._maintenance.discard(pid)

    def _resolve(self, project_id: str | None) -> str:
        svc = self.services
        if project_id:
            return project_id if svc.global_store.get_project(project_id) else ""
        if svc.active_project_id and svc.global_store.get_project(svc.active_project_id):
            return svc.active_project_id
        projects = svc.global_store.list_projects()
        if projects:
            return projects[0].id
        scratch_dir = svc.data_dir / "_default_game"
        scratch_dir.mkdir(parents=True, exist_ok=True)
        scratch, _ = svc.open_game_dir(str(scratch_dir))
        return scratch.id

    def _fast(self, pid: str, text: str, cfg: AppSettings) -> tuple[bool, str]:
        """Sub-millisecond zero-LLM resolution for cached, excluded, glossary, builtin, or safe memory hits."""
        svc = self.services
        store = svc.project_store(pid)
        excl = svc.get_live_exclusion_matcher(pid)

        # 1. O(1) hot in-memory entry cache -> fallback SQLite lookup
        existing = svc.get_cached_entry(pid, text)
        if existing is None:
            existing = store.get_by_original(text)
            if existing is not None:
                svc.put_cached_entry(pid, existing)

        # 1a. Per-project source exclusion short-circuit (respect locked OR manually edited entries)
        src_excl_rule = excl.match_source(text)
        if src_excl_rule and not (existing and (existing.locked or existing.status == STATUS_EDITED)):
            if not existing or existing.status != STATUS_SKIPPED:
                skip_entry = store.upsert_entry(
                    text,
                    "",
                    status=STATUS_SKIPPED,
                    source="xuat_live",
                    quality_note=f"命中原文排除规则: {src_excl_rule}",
                )
                svc.put_cached_entry(pid, skip_entry)
                svc.bus.publish(
                    "live_entry",
                    {
                        "project_id": pid,
                        "entry": skip_entry.to_dict(),
                        "stats": store.stats(max_stale_sec=0.5),
                        "from_cache": True,
                    },
                )
            return True, text

        if existing and existing.status == STATUS_SKIPPED:
            return True, text
        if existing and existing.translation and (
            existing.locked or existing.status in (STATUS_EDITED, STATUS_TRANSLATED)
        ):
            polluted = (
                not existing.locked
                and existing.status == STATUS_TRANSLATED
                and (has_extra_paragraph(text, existing.translation) or excl.match_output(text, existing.translation) is not None)
            )
            if not polluted:
                if existing.source != "xuat_live" and existing.id:
                    live_entry = store.mark_live_seen(existing.id) or existing
                    svc.put_cached_entry(pid, live_entry)
                    svc.bus.publish(
                        "live_entry",
                        {
                            "project_id": pid,
                            "entry": live_entry.to_dict(),
                            "stats": store.stats(max_stale_sec=0.5),
                            "from_cache": True,
                        },
                    )
                    return True, live_entry.translation
                return True, existing.translation

        # 2. Non-translatable short-circuit
        if not is_translatable(text):
            return True, text

        _ctx, _glossary, matcher = svc.get_live_translation_bundle(pid)

        # 3. Exact project glossary hit (beats built-in UI & cross-game memory!)
        exact_term = matcher.exact_project_lookup(text)
        if exact_term:
            entry = store.upsert_entry(
                text, exact_term, status=STATUS_TRANSLATED, source="xuat_live", quality_note=""
            )
            svc.put_cached_entry(pid, entry)
            svc.mark_live_dirty(pid)
            svc.bus.publish(
                "live_entry",
                {"project_id": pid, "entry": entry.to_dict(), "stats": store.stats(max_stale_sec=0.5), "from_cache": True},
            )
            return True, entry.translation or text

        # 4. Built-in authoritative UI vocabulary
        builtin = lookup_builtin_ui(text)
        if builtin:
            entry = store.upsert_entry(
                text, builtin, status=STATUS_TRANSLATED, source="xuat_live", quality_note=""
            )
            svc.put_cached_entry(pid, entry)
            svc.mark_live_dirty(pid)
            svc.bus.publish(
                "live_entry",
                {"project_id": pid, "entry": entry.to_dict(), "stats": store.stats(max_stale_sec=0.5), "from_cache": True},
            )
            return True, entry.translation or text

        # 5. Context-safe cross-game memory (skipped if sentence contains any project-specific term!)
        if not matcher.has_project_hit(text):
            mem_entry = svc.global_store.get_memory_entry(text, cfg.target_lang)
            if mem_entry:
                mem_tr, mem_src = mem_entry
                if (mem_src == "manual" or is_safe_for_global_memory(text, "ai")) and check_translation_quality(
                    text, mem_tr, exclusion_matcher=excl
                ).passed:
                    styled = apply_quote_style(mem_tr, cfg.quote_style)
                    entry = store.upsert_entry(
                        text, styled, status=STATUS_TRANSLATED, source="xuat_live", quality_note=""
                    )
                    svc.put_cached_entry(pid, entry)
                    svc.mark_live_dirty(pid)
                    svc.bus.publish(
                        "live_entry",
                        {"project_id": pid, "entry": entry.to_dict(), "stats": store.stats(max_stale_sec=0.5), "from_cache": True},
                    )
                    return True, entry.translation or text

        return False, ""

    def _prepare(self, project_id, items, deadline):
        pid = self._resolve(project_id)
        with self._lock:
            if not pid or pid in self._maintenance or time.monotonic() >= deadline:
                return {}, {}, False
            self._preparing[pid] += 1
        try:
            if not self.services.global_store.get_project(pid):
                return {}, {}, False
            return self._dispatch(pid, items, deadline)
        finally:
            with self._lock:
                self._preparing[pid] -= 1
                if not self._preparing[pid]:
                    del self._preparing[pid]

    def _dispatch(self, pid, items, deadline):
        cfg = self.services.settings()
        resolved = {}
        for line in dict.fromkeys(items):
            if not line:
                resolved[line] = ""
                continue
            hit, value = self._fast(pid, line, cfg)
            if hit:
                resolved[line] = value
        legacy = self.services.is_legacy_static_tmp_project(pid)
        leaders = []
        waiting = {}
        with self._lock:
            for line in dict.fromkeys(items):
                if line in resolved:
                    continue
                key = (pid, line)
                future = self._pending.get(key)
                if future is None:
                    if len(self._pending) >= MAX_PENDING:
                        continue
                    future = self._pending[key] = Future()
                    leaders.append(line)
                waiting[line] = future

        # Claim every key before submitting. Overlapping batches never wait on
        # each other inside a worker, even when their input order is reversed.
        cloud = cfg.translate_role.mode == "api" and not is_hy_mt_model(cfg.translate_role.model)
        size = 4 if cloud else 1
        submitted = 0
        try:
            for start in range(0, len(leaders), size):
                chunk = leaders[start:start + size]
                self._pool.submit(self._run, pid, chunk, cfg, deadline)
                submitted = start + len(chunk)
        except Exception:
            # Roll back any unsubmitted pending keys so exclusive() never deadlocks
            for line in leaders[submitted:]:
                with self._lock:
                    fut = self._pending.pop((pid, line), None)
                if fut is not None and not fut.done():
                    fut.set_result(line)
            raise
        return resolved, waiting, legacy

    async def translate(self, project_id: str | None, items: list[str]) -> list[str]:
        if not items:
            return []
        if project_id:
            with self._lock:
                if project_id not in self._maintenance:
                    hits = self.services.live_cache_hits(project_id, items)
                    if hits is not None:
                        return hits
        deadline = time.monotonic() + LIVE_TIMEOUT
        loop = asyncio.get_running_loop()
        try:
            results, pending, legacy = await asyncio.wait_for(
                loop.run_in_executor(self._lookup, self._prepare, project_id, items, deadline),
                LIVE_TIMEOUT,
            )
        except Exception:
            _LOG.exception("Live lookup failed")
            return items
        if pending:
            waiting = {line: asyncio.wrap_future(f) for line, f in pending.items()}
            done, _ = await asyncio.wait(waiting.values(), timeout=max(0, deadline - time.monotonic()))
            results.update((line, fut.result()) for line, fut in waiting.items() if fut in done)
        output = [results.get(line, line) for line in items]
        return [sanitize_for_legacy_static_atlas(t) for t in output] if legacy else output

    def _run(self, pid, lines, cfg, deadline):
        svc = self.services
        values = {}
        svc.begin_live_request()
        client = None
        try:
            if time.monotonic() >= deadline:
                return
            store = svc.project_store(pid)
            ctx, terms, matcher = svc.get_live_translation_bundle(pid)
            pipeline = TranslationPipeline(
                svc.global_store, store, target_lang=cfg.target_lang,
                temperature=cfg.translate_role.temperature, max_tokens=cfg.translate_role.max_tokens,
                quote_style=cfg.quote_style,
            )
            options = dict(context=ctx, glossary=terms, glossary_matcher=matcher,
                           exclusion_matcher=svc.get_live_exclusion_matcher(pid))
            client = svc.runtime.acquire_live_translate_client(cfg)
            budget = client.deadline(deadline) if isinstance(client, LLMClient) else nullcontext()
            with budget:
                if len(lines) == 1:
                    line = lines[0]
                    outcomes = [pipeline.translate_one(
                        line, client, source="xuat_live", **options,
                    )]
                else:
                    outcomes = pipeline.translate_batch_cloud(
                        [Entry(id=None, original=t, source="xuat_live") for t in lines],
                        client, **options, live=True,
                    )
            for outcome in outcomes:
                entry = outcome.entry
                line = entry.original
                values[line] = self._publish(pid, entry, outcome.from_cache)
        except Exception as exc:
            _LOG.warning("Live inference failed (%s)", type(exc).__name__)
            for line in lines:
                if line in values:
                    continue
                try:
                    entry = svc.project_store(pid).upsert_entry(
                        line, "", status=STATUS_FAILED, source="xuat_live", quality_note=str(exc)[:120],
                    )
                    values[line] = self._publish(pid, entry, False)
                except Exception:
                    _LOG.exception("Could not record live failure")
        finally:
            svc.end_live_request()
            for line in lines:
                with self._lock:
                    future = self._pending.pop((pid, line))
                future.set_result(values.get(line, line))
            if client and not getattr(client, "_pooled", False):
                client.close()

    def _publish(self, pid, entry, cached):
        svc = self.services
        ok = entry.status in (STATUS_EDITED, STATUS_TRANSLATED)
        if ok and not cached:
            svc.mark_live_dirty(pid)
        svc._publish_entry_update(pid, entry, from_cache=cached, max_stale_sec=0.5)
        if ok and not entry.locked and entry.status == STATUS_TRANSLATED and has_extra_paragraph(entry.original, entry.translation):
            return entry.original
        return entry.translation if ok and entry.translation else entry.original

"""Application service container tying together stores, runtime manager, hot caches, and task runner."""
from __future__ import annotations

from collections import OrderedDict
from datetime import datetime
import json
import logging
import re
import threading
from pathlib import Path
from typing import Any

_LOG = logging.getLogger(__name__)
_SAFE_PROJECT_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")


def _validate_project_id(project_id: str) -> str:
    pid = (project_id or "").strip()
    if not pid or not _SAFE_PROJECT_ID_RE.fullmatch(pid):
        raise ValueError(f"非法的项目标识：{project_id!r}")
    return pid

from ul10n.core.db import GlobalStore, ProjectStore, project_id_for_dir
from ul10n.core.font_compat import inspect_game_font_profile
from ul10n.core.game_detector import detect_game
from ul10n.core.hook_deployer import (
    build_standalone_patch_zip,
    deploy_hook,
    get_xuat_paths,
    inspect_hook_diagnostics,
    refresh_hook_config,
    uninstall_hook,
)
from ul10n.core.models import (
    AppSettings,
    Entry,
    ExclusionRules,
    GameContext,
    GameProject,
    GlossaryItem,
    STATUS_EDITED,
    STATUS_PENDING,
    STATUS_SKIPPED,
    STATUS_TRANSLATED,
)
from ul10n.core.quality import (
    ExclusionMatcher,
    GlossaryMatcher,
)
from ul10n.core.text_scanner import scan_unity_static_texts_detailed
from ul10n.core.xuat_codec import (
    ExportStats,
    export_xuat_file,
    parse_xuat_file,
    prune_xuat_auto_file,
    render_xuat_dict_text,
)
from ul10n.engine.runtime_manager import LlamaRuntimeManager
from ul10n.engine.tasks import EventBus, TaskManager
from ul10n.engine.translator import TranslationPipeline, build_glossary_matcher

_LIVE_ENTRY_CACHE_MAX = 8000


class AppServices:
    """Central dependency container for the FastAPI application & in-game overlay."""

    def __init__(
        self,
        app_root: str | Path,
        data_dir: str | Path | None = None,
    ):
        self.app_root = Path(app_root).resolve()
        self.data_dir = Path(data_dir).resolve() if data_dir else (Path.home() / ".ul10nforge")
        self.global_store = GlobalStore(self.data_dir)
        self.listening_port: int | None = None
        self.bus = EventBus()
        self.tasks = TaskManager(self.bus)
        self.runtime = LlamaRuntimeManager(
            self.app_root,
            on_status_change=lambda _: self.bus.publish("runtime_status", self.runtime_status()),
        )
        self._closed = threading.Event()
        self._store_lock = threading.RLock()
        self._project_stores: dict[str, ProjectStore] = {}
        self.active_project_id: str | None = None
        self.overlay: Any = None

        # Live-first priority preemption + Singleflight dedup for concurrent in-game XUAT requests
        self._live_cond = threading.Condition()
        self._live_active_count = 0
        self._sync_lock = threading.Lock()
        self._sync_timers: dict[str, threading.Timer] = {}
        self._live_dirty_projects: set[str] = set()
        self._export_locks: dict[str, threading.Lock] = {}

        # Hot in-memory caches: compiled GlossaryMatcher + ExclusionMatcher + live entry dict (<0.05ms XUAT hits)
        self._live_cache_lock = threading.Lock()
        self._live_ctx_cache: dict[str, tuple[GameContext, list[GlossaryItem], GlossaryMatcher]] = {}
        self._live_excl_cache: dict[str, tuple[ExclusionRules, ExclusionMatcher]] = {}
        self._live_entry_cache: dict[str, dict[str, Entry]] = {}
        self._legacy_tmp_cache: dict[str, bool] = {}

        # Restore most recently opened project if available
        projects = self.global_store.list_projects()
        if projects:
            self.active_project_id = projects[0].id

    # ── Live-First Priority & Singleflight Helpers ────────────────────────

    def begin_live_request(self) -> None:
        with self._live_cond:
            self._live_active_count += 1

    def end_live_request(self) -> None:
        with self._live_cond:
            self._live_active_count = max(0, self._live_active_count - 1)
            if self._live_active_count == 0:
                self._live_cond.notify_all()

    def wait_if_live_busy(self, cancel: threading.Event | None = None, timeout: float = 0.25) -> None:
        """Yield batch translation slot briefly whenever the player has an active in-game request."""
        with self._live_cond:
            while self._live_active_count > 0:
                if cancel and cancel.is_set():
                    return
                self._live_cond.wait(timeout=timeout)

    def get_live_translation_bundle(
        self, project_id: str
    ) -> tuple[GameContext, list[GlossaryItem], GlossaryMatcher]:
        """Return cached `(GameContext, combined_glossary, compiled_GlossaryMatcher)` in <0.05ms."""
        with self._live_cache_lock:
            cached = self._live_ctx_cache.get(project_id)
            if cached is not None:
                return cached
        store = self.project_store(project_id)
        ctx = store.load_context()
        proj_terms = store.list_glossary()
        glob_terms = self.global_store.list_glossary()
        matcher = build_glossary_matcher(proj_terms, glob_terms, ctx)
        bundle = (ctx, proj_terms + glob_terms, matcher)
        with self._live_cache_lock:
            self._live_ctx_cache[project_id] = bundle
        return bundle

    def get_live_context_and_glossary(self, project_id: str) -> tuple[GameContext, list[GlossaryItem]]:
        """Backward-compatible wrapper returning `(GameContext, project+global glossary)`."""
        ctx, terms, _matcher = self.get_live_translation_bundle(project_id)
        return ctx, terms

    def invalidate_translation_cache(self, project_id: str | None = None) -> None:
        """Invalidate cached context/glossary/exclusion matchers (pass None when global glossary changes)."""
        with self._live_cache_lock:
            if project_id is None:
                self._live_ctx_cache.clear()
                self._live_excl_cache.clear()
            else:
                self._live_ctx_cache.pop(project_id, None)
                self._live_excl_cache.pop(project_id, None)

    def get_live_exclusion_matcher(self, project_id: str) -> ExclusionMatcher:
        """Return pre-compiled per-project ExclusionMatcher in <0.02ms."""
        with self._live_cache_lock:
            cached = self._live_excl_cache.get(project_id)
            if cached is not None:
                return cached[1]
        rules = self.project_store(project_id).load_exclusion_rules()
        matcher = ExclusionMatcher(rules.source_patterns, rules.output_patterns)
        with self._live_cache_lock:
            self._live_excl_cache[project_id] = (rules, matcher)
        return matcher

    def get_exclusion_rules(self, project_id: str) -> ExclusionRules:
        return self.project_store(project_id).load_exclusion_rules()

    def save_exclusion_rules(
        self,
        project_id: str,
        source_patterns: list[str] | str,
        output_patterns: list[str] | str,
        *,
        apply_existing: bool = True,
    ) -> dict[str, Any]:
        """Persist per-project content exclusion rules and optionally clean existing entries & sync to game."""
        project = self.global_store.get_project(project_id)
        if not project:
            raise FileNotFoundError("未找到该项目")
        rules = ExclusionRules.from_dict(
            {"source_patterns": source_patterns, "output_patterns": output_patterns}
        )
        store = self.project_store(project_id)
        store.save_exclusion_rules(rules)
        matcher = ExclusionMatcher(rules.source_patterns, rules.output_patterns)
        with self._live_cache_lock:
            self._live_excl_cache[project_id] = (rules, matcher)

        source_skipped = 0
        output_cleaned = 0
        if apply_existing and not matcher.is_empty:
            for e in store.all_entries():
                if e.id is None:
                    continue
                if e.locked and e.status == STATUS_EDITED:
                    continue
                src_hit = matcher.match_source(e.original)
                if src_hit:
                    if e.status != STATUS_SKIPPED or (e.translation or "").strip():
                        store.update_entry_by_id(
                            e.id,
                            translation="",
                            status=STATUS_SKIPPED,
                            locked=False,
                            quality_note=f"命中原文排除规则: {src_hit}",
                            review_level="",
                            review_reason="",
                        )
                        source_skipped += 1
                    continue
                if (
                    e.status in (STATUS_TRANSLATED, "flagged", "failed")
                    and not e.locked
                    and (e.translation or "").strip()
                ):
                    out_hit = matcher.match_output(e.original, e.translation)
                    if out_hit:
                        store.update_entry_by_id(
                            e.id,
                            translation="",
                            status=STATUS_PENDING,
                            locked=False,
                            quality_note=f"已按译文排除规则清理: {out_hit}",
                            review_level="",
                            review_reason="",
                        )
                        output_cleaned += 1

        if source_skipped or output_cleaned:
            self.invalidate_entry_cache(project_id)
            self._sync_xuat_if_enabled(project)
        else:
            self.invalidate_entry_cache(project_id)

        return {
            "rules": rules.to_dict(),
            "source_skipped": source_skipped,
            "output_cleaned": output_cleaned,
            "stats": store.stats(),
        }

    def add_exclusion_pattern(
        self,
        project_id: str,
        pattern: str,
        *,
        target: str = "source",
        apply_existing: bool = True,
    ) -> dict[str, Any]:
        """Append one exclusion pattern (`source` or `output`) and apply immediately."""
        p = (pattern or "").strip()
        if not p:
            raise ValueError("排除内容不能为空")
        cur = self.get_exclusion_rules(project_id)
        src_list = list(cur.source_patterns)
        out_list = list(cur.output_patterns)
        if target == "output":
            out_list.append(p)
        else:
            src_list.append(p)
        return self.save_exclusion_rules(
            project_id, src_list, out_list, apply_existing=apply_existing
        )

    def live_cache_hits(self, project_id: str, items: list[str]) -> list[str] | None:
        """Resolve an already-seen batch without SQLite, worker handoff or model configuration."""
        from ul10n.core.quality import has_extra_paragraph

        with self._live_cache_lock:
            rules = self._live_excl_cache.get(project_id)
            bucket = self._live_entry_cache.get(project_id)
            if not bucket or not rules or self._legacy_tmp_cache.get(project_id) is not False:
                return None
            excl = rules[1]
            values = []
            for original in items:
                entry = bucket.get(original)
                if not entry or entry.source != "xuat_live" or not entry.translation:
                    return None
                if entry.status not in (STATUS_EDITED, STATUS_TRANSLATED):
                    return None
                if not excl.is_empty:
                    if not (entry.locked or entry.status == STATUS_EDITED):
                        if excl.match_source(original) is not None or excl.match_output(original, entry.translation) is not None:
                            return None
                if entry.status == STATUS_TRANSLATED and not entry.locked and has_extra_paragraph(original, entry.translation):
                    return None
                values.append(entry.translation)
                if isinstance(bucket, OrderedDict):
                    bucket.move_to_end(original)
            return values

    def get_cached_entry(self, project_id: str, original: str) -> Entry | None:
        with self._live_cache_lock:
            bucket = self._live_entry_cache.get(project_id)
            if bucket is None:
                return None
            entry = bucket.get(original)
            if entry is not None and isinstance(bucket, OrderedDict):
                bucket.move_to_end(original)
            return entry

    def put_cached_entry(self, project_id: str, entry: Entry) -> None:
        if not entry or not entry.original:
            return
        with self._live_cache_lock:
            bucket = self._live_entry_cache.get(project_id)
            if bucket is None:
                bucket = OrderedDict()
                self._live_entry_cache[project_id] = bucket
            bucket[entry.original] = entry
            if isinstance(bucket, OrderedDict):
                bucket.move_to_end(entry.original)
                while len(bucket) > _LIVE_ENTRY_CACHE_MAX:
                    bucket.popitem(last=False)

    def invalidate_entry_cache(self, project_id: str | None = None) -> None:
        with self._live_cache_lock:
            if project_id is None:
                self._live_entry_cache.clear()
            else:
                self._live_entry_cache.pop(project_id, None)

    def settings(self) -> AppSettings:
        return self.global_store.load_settings()

    def runtime_status(self) -> dict[str, Any]:
        return self.runtime.status_snapshot(self.settings())

    def _project_db_path(self, project_id: str, suffix: str = "") -> Path:
        pid = _validate_project_id(project_id)
        projects_root = (self.data_dir / "projects").resolve()
        db_path = (projects_root / f"{pid}.db{suffix}").resolve()
        if not db_path.is_relative_to(projects_root):
            raise ValueError(f"非法的项目数据库路径：{project_id!r}")
        return db_path

    def project_store(self, project_id: str) -> ProjectStore:
        pid = _validate_project_id(project_id)
        with self._store_lock:
            store = self._project_stores.get(pid)
            if store is None:
                db_path = self._project_db_path(pid)
                store = ProjectStore(db_path)
                self._project_stores[pid] = store
            return store

    def resolve_effective_source_lang(self, project: GameProject) -> str:
        """Resolve concrete XUAT `FromLanguage` value.

        CRITICAL: When `source_lang == "auto"`, ALWAYS emit `auto` into AutoTranslatorConfig.ini!
        In XUnity.AutoTranslator (`LanguageHelper.IsTranslatable`), `FromLanguage=auto` accepts ALL
        source scripts (ja/en/ko/ru/mixed), whereas auto-locking to `en` from English UI buttons
        (START/LOAD/SAVE/CONFIG) causes XUnity to silently drop 100% of Japanese/Korean Galgame
        dialogue lines! When the user explicitly selects a language, honor that choice.
        """
        explicit = (project.source_lang or "auto").strip().lower()
        if explicit and explicit != "auto":
            return explicit
        return "auto"

    def get_project_diagnostics(self, project: GameProject) -> dict[str, Any]:
        """Run read-only engine, path-encoding, and BepInEx/MelonLoader log health diagnostics."""
        info = detect_game(project.game_dir)
        cfg = self.settings()
        diag = inspect_hook_diagnostics(
            project.game_dir,
            loader=project.loader,
            is_unity=info.is_unity,
            engine_hint=info.engine_hint,
            runtime_type=info.runtime_type,
            executable=info.executable,
            arch=info.arch,
            expected_server_port=(self.listening_port or cfg.server_port),
            hook_deployed=project.hook_deployed,
        )
        diag["is_unity"] = info.is_unity
        diag["engine_hint"] = info.engine_hint
        diag["protection_warning"] = info.protection_warning
        return diag

    def remove_project(self, project_id: str) -> None:
        """Remove a project cleanly, closing its SQLite handle and deleting its project DB."""
        pid = _validate_project_id(project_id)
        if self.tasks.running_project_id() == pid:
            raise RuntimeError("该项目当前有后台任务正在运行，请先暂停任务后再移除。")
        self.invalidate_translation_cache(pid)
        self.invalidate_entry_cache(pid)
        with self._live_cache_lock:
            self._legacy_tmp_cache.pop(pid, None)
        with self._sync_lock:
            self._live_dirty_projects.discard(pid)
            timer = self._sync_timers.pop(pid, None)
            if timer:
                timer.cancel()
            self._export_locks.pop(pid, None)
        with self._store_lock:
            st = self._project_stores.pop(pid, None)
            if st is not None:
                try:
                    st.close()
                except Exception:
                    pass
        self.global_store.delete_project(pid)
        if self.active_project_id == pid:
            rest = self.global_store.list_projects()
            self.active_project_id = rest[0].id if rest else None
        for suffix in ("", "-wal", "-shm"):
            fp = self._project_db_path(pid, suffix)
            if fp.is_file():
                try:
                    fp.unlink()
                except OSError as exc:
                    _LOG.warning("Failed to remove project DB file %s: %s", fp, exc)

    def clear_project_records(
        self,
        project_id: str,
        *,
        clear_game_dict: bool = True,
        clear_context: bool = True,
        rescan: bool = False,
    ) -> dict[str, Any]:
        """Clear all saved translation entries (and optionally game dict files & context)."""
        project = self.global_store.get_project(project_id)
        if not project:
            raise FileNotFoundError("未找到该项目")
        store = self.project_store(project_id)
        cleared = store.clear_entries()
        if clear_context:
            store.set_kv("game_context", {})
        self.invalidate_translation_cache(project_id)
        self.invalidate_entry_cache(project_id)
        # Mark prescan version done so reopening won't unexpectedly re-run unless user scans
        store.set_kv("prescan_version", 2)

        cleared_dict_files = 0
        if clear_game_dict and Path(project.game_dir).is_dir():
            paths = get_xuat_paths(project.game_dir, project.loader)
            if paths["curated_file"].is_file():
                try:
                    paths["curated_file"].write_text(
                        "// Generated by UL10nForge v2 — cleared\n",
                        encoding="utf-8",
                        newline="\n",
                    )
                    cleared_dict_files += 1
                except OSError:
                    pass
            if paths["auto_file"].is_file():
                try:
                    paths["auto_file"].write_text("", encoding="utf-8", newline="\n")
                    cleared_dict_files += 1
                except OSError:
                    pass

        rescanned = 0
        if rescan:
            scan_res = self.scan_game_texts(project_id)
            rescanned = scan_res.get("added", 0)

        return {
            "cleared": cleared,
            "cleared_dict_files": cleared_dict_files,
            "rescanned": rescanned,
            "stats": store.stats(),
            "context": store.load_context().to_dict(),
        }

    # ── Project & Scanner Lifecycle ───────────────────────────────────────

    def open_game_dir(self, game_dir: str) -> tuple[GameProject, dict[str, int]]:
        info = detect_game(game_dir)
        pid = project_id_for_dir(info.game_dir)
        existing = self.global_store.get_project(pid)
        loader = existing.loader if existing else info.recommended_loader
        src_lang = existing.source_lang if existing else "auto"
        paths = get_xuat_paths(info.game_dir, loader)
        hook_deployed = bool(
            (existing and existing.hook_deployed) or paths["config"].is_file()
        )
        project = self.global_store.upsert_project(
            GameProject(
                id=pid,
                name=info.name,
                game_dir=info.game_dir,
                runtime_type=info.runtime_type,
                arch=info.arch,
                unity_version=info.unity_version,
                loader=loader,
                hook_deployed=hook_deployed,
                source_lang=src_lang,
            )
        )
        self.active_project_id = pid
        import_stats = self.import_xuat_from_game(pid)
        store = self.project_store(pid)
        if store.get_kv("prescan_version") != 2 and info.is_unity:
            scan_res = self.scan_game_texts(pid)
            import_stats["added"] += scan_res["added"]
            store.set_kv("prescan_version", 2)
        return project, import_stats

    def scan_game_texts(self, project_id: str) -> dict[str, Any]:
        """Strictly read-only 100%-safe scan of Unity UI components & official localization tables."""
        project = self.global_store.get_project(project_id)
        if not project:
            return {"added": 0, "updated": 0, "skipped": 0, "by_source": {}, "truncated": False}
        report = scan_unity_static_texts_detailed(project.game_dir)
        if not report.texts:
            return {
                "added": 0,
                "updated": 0,
                "skipped": 0,
                "by_source": report.by_source,
                "truncated": report.truncated,
            }
        pairs = [(t, "") for t in report.texts]
        res = self.project_store(project_id).bulk_import_pairs(pairs, source="prescan")
        self.project_store(project_id).set_kv("prescan_version", 2)
        self.invalidate_entry_cache(project_id)
        return {**res, "by_source": report.by_source, "truncated": report.truncated}

    def import_xuat_from_game(self, project_id: str) -> dict[str, int]:
        project = self.global_store.get_project(project_id)
        if not project:
            return {"added": 0, "updated": 0, "skipped": 0}
        store = self.project_store(project_id)
        paths = get_xuat_paths(project.game_dir, project.loader)
        tr_dir = paths["translation_dir"]
        totals = {"added": 0, "updated": 0, "skipped": 0}
        if not tr_dir.is_dir():
            return totals
        files = sorted(tr_dir.glob("*.txt"), key=lambda p: p.name.casefold())
        for fp in files:
            pairs = parse_xuat_file(fp)
            if pairs:
                res = store.bulk_import_pairs(pairs, source="xuat_import")
                for k in totals:
                    totals[k] += res[k]
        if totals["added"] or totals["updated"]:
            self.invalidate_entry_cache(project_id)
        return totals

    def is_legacy_static_tmp_project(self, project_id: str) -> bool:
        """Return True ONLY for legacy TMP 1.0–1.3 games that lack dynamic FontEngine."""
        with self._live_cache_lock:
            cached = self._legacy_tmp_cache.get(project_id)
            if cached is not None:
                return cached
        project = self.global_store.get_project(project_id)
        is_legacy = False
        if project and project.game_dir:
            try:
                prof = inspect_game_font_profile(
                    project.game_dir, project.runtime_type, project.unity_version
                )
                is_legacy = bool(prof.tmp_schema == "legacy_1x" and not prof.supports_dynamic_tmp)
            except Exception:
                is_legacy = False
        with self._live_cache_lock:
            self._legacy_tmp_cache[project_id] = is_legacy
        return is_legacy

    def export_xuat_to_game(self, project_id: str) -> ExportStats | None:
        project = self.global_store.get_project(project_id)
        if not project:
            return None
        store = self.project_store(project_id)
        paths = get_xuat_paths(project.game_dir, project.loader)
        if not Path(project.game_dir).is_dir():
            return None
        legacy_sanitize = self.is_legacy_static_tmp_project(project_id)
        with self._sync_lock:
            lock = self._export_locks.setdefault(project_id, threading.Lock())
        with lock:
            paths["translation_dir"].mkdir(parents=True, exist_ok=True)
            if not paths["auto_file"].exists():
                paths["auto_file"].write_text("", encoding="utf-8")
            entries = store.all_entries()
            # Prune managed/edited/skipped keys out of _AutoGeneratedTranslations.txt so XUAT
            # hot-reload ALWAYS reflects manual edits & skips with zero alphabetical shadowing!
            managed_keys = {
                e.original
                for e in entries
                if e.status in (STATUS_TRANSLATED, STATUS_EDITED, STATUS_SKIPPED)
            }
            prune_xuat_auto_file(paths["auto_file"], managed_keys)
            return export_xuat_file(
                entries,
                paths["curated_file"],
                sanitize_legacy_symbols=legacy_sanitize,
            )

    def _sync_xuat_if_enabled(self, project: GameProject) -> None:
        cfg = self.settings()
        if not cfg.auto_sync_xuat:
            return
        paths = get_xuat_paths(project.game_dir, project.loader)
        if project.hook_deployed or paths["translation_dir"].is_dir():
            self.export_xuat_to_game(project.id)

    def mark_live_dirty(self, project_id: str) -> None:
        """Record that live translations occurred without triggering mid-game XUAT FileSystemWatcher stalls.

        Live translations are already cached in XUAT RAM + `_AutoGeneratedTranslations.txt` and persisted
        in SQLite; flushing `00_UL10nForge.txt` on shutdown/launch/manual-edit eliminates gameplay hitches.
        """
        with self._sync_lock:
            self._live_dirty_projects.add(project_id)

    def schedule_xuat_sync(self, project_id: str, delay: float = 1.2) -> None:
        """Debounced write of live translations to `00_UL10nForge.txt` for instant persistence & IL2CPP hot-reload."""
        if not self.settings().auto_sync_xuat:
            return

        def _flush() -> None:
            with self._sync_lock:
                self._sync_timers.pop(project_id, None)
            proj = self.global_store.get_project(project_id)
            if proj:
                try:
                    self._sync_xuat_if_enabled(proj)
                except Exception:
                    pass

        with self._sync_lock:
            prev = self._sync_timers.pop(project_id, None)
            if prev is not None:
                prev.cancel()
            t = threading.Timer(delay, _flush)
            t.daemon = True
            self._sync_timers[project_id] = t
            t.start()

    def _publish_entry_update(self, project_id: str, entry: Entry, *, from_cache: bool = True, max_stale_sec: float = 0.0) -> None:
        self.put_cached_entry(project_id, entry)
        store = self.project_store(project_id)
        self.bus.publish(
            "live_entry",
            {
                "project_id": project_id,
                "entry": entry.to_dict(),
                "stats": store.stats(max_stale_sec=max_stale_sec),
                "from_cache": from_cache,
            },
        )

    # ── Shared Entry & Glossary Actions (Used by Both WebUI & Alt+L Overlay HUD) ──

    def add_project_glossary_term(
        self, project_id: str, term: str, translation: str, category: str = "术语", note: str = ""
    ) -> tuple[GlossaryItem | None, int]:
        """Add/update a project glossary term, invalidate live matcher, and return impacted count."""
        if not self.global_store.get_project(project_id):
            return None, 0
        t, tr = term.strip(), translation.strip()
        if not t or not tr:
            return None, 0
        store = self.project_store(project_id)
        item = store.upsert_glossary(t, tr, category=category, note=note)
        self.invalidate_translation_cache(project_id)
        impacted = len(store.find_glossary_impacted(t, tr))
        return item, impacted

    def save_manual_translation(self, project_id: str, entry_id: int, translation: str) -> Entry | None:
        """Save a manual edit, lock it, record global memory, and hot-sync into the game."""
        project = self.global_store.get_project(project_id)
        if not project:
            return None
        store = self.project_store(project_id)
        tr = translation
        new_status = "edited" if tr.strip() else "pending"
        entry = store.update_entry_by_id(
            entry_id,
            translation=tr,
            status=new_status,
            locked=bool(tr.strip()),
            review_level="",
            quality_note="",
            review_reason="",
        )
        if not entry:
            return None
        cfg = self.settings()
        if entry.translation.strip():
            _, _, matcher = self.get_live_translation_bundle(project_id)
            if not matcher.has_project_hit(entry.original):
                self.global_store.put_memory(
                    entry.original, entry.translation.strip(), cfg.target_lang, source="manual"
                )
        self._sync_xuat_if_enabled(project)
        self._publish_entry_update(project_id, entry, from_cache=True)
        return entry

    def restore_entry_translation(self, project_id: str, entry_id: int) -> Entry | None:
        """Restore `prev_translation` for an entry and hot-sync back into the game."""
        project = self.global_store.get_project(project_id)
        if not project:
            return None
        store = self.project_store(project_id)
        entry = store.restore_prev_translation(entry_id)
        if not entry:
            return None
        cfg = self.settings()
        if entry.translation.strip():
            _, _, matcher = self.get_live_translation_bundle(project_id)
            if not matcher.has_project_hit(entry.original):
                self.global_store.put_memory(
                    entry.original, entry.translation.strip(), cfg.target_lang, source="manual"
                )
        self._sync_xuat_if_enabled(project)
        self._publish_entry_update(project_id, entry, from_cache=True)
        return entry

    def skip_entry(self, project_id: str, entry_id: int) -> Entry | None:
        """Mark an entry as not-translated: clear translation (saving to prev_translation) & sync."""
        project = self.global_store.get_project(project_id)
        if not project:
            return None
        store = self.project_store(project_id)
        entry = store.update_entry_by_id(
            entry_id,
            translation="",
            status=STATUS_SKIPPED,
            locked=True,
            quality_note="",
            review_level="",
            review_reason="",
        )
        if not entry:
            return None
        self._sync_xuat_if_enabled(project)
        self._publish_entry_update(project_id, entry, from_cache=True)
        return entry

    def unskip_entry(self, project_id: str, entry_id: int) -> Entry | None:
        """Restore a skipped entry back to translated (from prev_translation) or pending."""
        project = self.global_store.get_project(project_id)
        if not project:
            return None
        store = self.project_store(project_id)
        cur = store.get_by_id(entry_id)
        if not cur:
            return None
        restored_tr = (cur.prev_translation or "").strip()
        next_status = STATUS_TRANSLATED if restored_tr else STATUS_PENDING
        entry = store.update_entry_by_id(
            entry_id,
            translation=restored_tr,
            status=next_status,
            locked=False,
            quality_note="",
            review_reason="",
        )
        if not entry:
            return None
        self._sync_xuat_if_enabled(project)
        self._publish_entry_update(project_id, entry, from_cache=True)
        return entry

    def retranslate_entry_now(
        self, project_id: str, entry_id: int, fix_hint: str = ""
    ) -> tuple[Entry | None, bool, str]:
        """Force-retranslate one entry with AI and hot-sync into the game."""
        project = self.global_store.get_project(project_id)
        if not project:
            return None, False, "项目不存在"
        store = self.project_store(project_id)
        entry = store.get_by_id(entry_id)
        if not entry:
            return None, False, "条目不存在"
        cfg = self.settings()
        ctx, glossary, matcher = self.get_live_translation_bundle(project_id)
        excl_matcher = self.get_live_exclusion_matcher(project_id)
        pipeline = TranslationPipeline(
            self.global_store,
            store,
            target_lang=cfg.target_lang,
            temperature=cfg.translate_role.temperature,
            max_tokens=cfg.translate_role.max_tokens,
            quote_style=cfg.quote_style,
        )
        client = self.runtime.create_client_for_role("translate", cfg)
        try:
            outcome = pipeline.translate_one(
                entry.original,
                client,
                source=entry.source,
                force_retranslate=True,
                fix_hint=fix_hint,
                context=ctx,
                glossary=glossary,
                glossary_matcher=matcher,
                exclusion_matcher=excl_matcher,
            )
        finally:
            client.close()
        if outcome.ok:
            self._sync_xuat_if_enabled(project)
        self._publish_entry_update(project_id, outcome.entry, from_cache=False)
        return outcome.entry, outcome.ok, outcome.note

    # ── Portable `.ul10n.json` Project Bundle Export / Import ─────────────

    def export_project_bundle(self, project_id: str) -> tuple[bytes, str]:
        """Export a portable `.ul10n.json` package (context + glossary + curated entries) for sharing."""
        project = self.global_store.get_project(project_id)
        if not project:
            raise FileNotFoundError("未找到该项目")
        store = self.project_store(project_id)
        entries = [
            e
            for e in store.all_entries((STATUS_TRANSLATED, STATUS_EDITED))
            if (e.translation or "").strip()
        ]
        payload = {
            "format": "ul10nforge-bundle",
            "schema_version": 1,
            "game_name": project.name,
            "unity_version": project.unity_version,
            "source_lang": project.source_lang,
            "exported_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            "context": store.load_context().to_dict(),
            "exclusion_rules": store.load_exclusion_rules().to_dict(),
            "glossary": [
                {
                    "term": g.term,
                    "translation": g.translation,
                    "category": g.category,
                    "note": g.note,
                }
                for g in store.list_glossary()
            ],
            "entries": [
                {
                    "original": e.original,
                    "translation": e.translation,
                    "status": e.status,
                    "locked": e.locked,
                }
                for e in entries
            ],
        }
        raw = json.dumps(payload, ensure_ascii=False, indent=2).encode("utf-8")
        safe_name = "".join(c for c in project.name if c not in r'\/:*?"<>|').strip() or "UnityGame"
        return raw, f"{safe_name}.ul10n.json"

    def import_project_bundle(self, project_id: str, payload: dict[str, Any]) -> dict[str, Any]:
        """Safely import a `.ul10n.json` bundle into an open project without clobbering locked edits."""
        project = self.global_store.get_project(project_id)
        if not project:
            raise FileNotFoundError("未找到该项目")
        if not isinstance(payload, dict) or payload.get("format") != "ul10nforge-bundle":
            raise ValueError("无效的汉化工程包格式（缺少 ul10nforge-bundle 标识）")

        store = self.project_store(project_id)
        imported_context = False
        raw_ctx = payload.get("context")
        if isinstance(raw_ctx, dict):
            cur_ctx = store.load_context()
            incoming_ctx = GameContext.from_dict(raw_ctx)
            if (not (cur_ctx.is_ready or cur_ctx.characters or cur_ctx.terms)
                    and (incoming_ctx.is_ready or incoming_ctx.characters or incoming_ctx.terms)):
                store.save_context(incoming_ctx)
                imported_context = True

        existing_terms = {g.term.strip().casefold() for g in store.list_glossary()}
        glossary_added = 0
        raw_glossary = payload.get("glossary")
        for g in (raw_glossary if isinstance(raw_glossary, list) else []):
            if not isinstance(g, dict):
                continue
            t = str(g.get("term") or "").strip()
            tr = str(g.get("translation") or "").strip()
            if not t or not tr or t.casefold() in existing_terms:
                continue
            store.upsert_glossary(
                t,
                tr,
                category=str(g.get("category") or "术语"),
                note=str(g.get("note") or "工程包导入"),
            )
            existing_terms.add(t.casefold())
            glossary_added += 1

        pairs: list[tuple[str, str]] = []
        approvals: dict[str, tuple[str, bool]] = {}
        raw_entries = payload.get("entries")
        for item in (raw_entries if isinstance(raw_entries, list) else []):
            if not isinstance(item, dict):
                continue
            orig = str(item.get("original") or "")
            tr = str(item.get("translation") or "")
            if orig and tr and orig not in approvals:
                pairs.append((orig, tr))
                status = STATUS_EDITED if item.get("status") == STATUS_EDITED else STATUS_TRANSLATED
                approvals[orig] = (status, item.get("locked", status == STATUS_EDITED) is True)

        raw_excl = payload.get("exclusion_rules")
        if isinstance(raw_excl, dict):
            cur_excl = store.load_exclusion_rules()
            inc_excl = ExclusionRules.from_dict(raw_excl)
            merged_excl = ExclusionRules.from_dict(
                {
                    "source_patterns": cur_excl.source_patterns + inc_excl.source_patterns,
                    "output_patterns": cur_excl.output_patterns + inc_excl.output_patterns,
                }
            )
            store.save_exclusion_rules(merged_excl)

        entry_res = store.bulk_import_pairs(pairs, source="xuat_import", approvals=approvals)
        self.invalidate_translation_cache(project_id)
        self.invalidate_entry_cache(project_id)
        if entry_res["added"] or entry_res["updated"]:
            self._sync_xuat_if_enabled(project)

        return {
            "entries_added": entry_res["added"],
            "entries_updated": entry_res["updated"],
            "entries_skipped": entry_res["skipped"],
            "glossary_added": glossary_added,
            "context_imported": imported_context,
            "stats": store.stats(),
            "context": store.load_context().to_dict(),
        }

    # ── Hook Deployment & Standalone Offline Patch Export ─────────────────

    def deploy_project_hook(self, project_id: str, loader: str | None = None) -> dict[str, Any]:
        project = self.global_store.get_project(project_id)
        if not project:
            raise FileNotFoundError("未找到该项目")
        target_loader = (loader or project.loader or "bepinex").lower()
        # Cleanly uninstall previous loader first if user switches BepInEx <-> MelonLoader
        if project.hook_deployed and project.loader and target_loader != project.loader.lower():
            try:
                self.uninstall_project_hook(project_id)
            except Exception as exc:
                raise RuntimeError(
                    f"切换加载器（{project.loader} -> {target_loader}）前卸载旧插件失败，请先关闭游戏后重试：{exc}"
                ) from exc
        info = detect_game(project.game_dir)
        cfg = self.settings()
        eff_src_lang = self.resolve_effective_source_lang(project)
        live_conc = cfg.cloud_concurrency if cfg.translate_role.mode == "api" else cfg.local_concurrency
        store = self.project_store(project_id)
        result = deploy_hook(
            info,
            app_root=self.app_root,
            project_id=project_id,
            server_port=self.listening_port or cfg.server_port,
            loader=target_loader,
            target_lang=cfg.target_lang,
            source_lang=eff_src_lang,
            font_id=cfg.font_id,
            live_concurrency=live_conc,
            previous_manifest=store.get_kv("hook_manifest"),
        )
        store.set_kv("hook_manifest", result.manifest)
        self.global_store.set_hook_deployed(project_id, True, loader=result.loader)
        self.export_xuat_to_game(project_id)
        return {
            "loader": result.loader,
            "runtime_type": result.runtime_type,
            "arch": result.arch,
            "files_written": result.files_written,
            "font_bundle": result.font_bundle,
            "source_lang": eff_src_lang,
        }

    def refresh_project_hook_config(self, project_id: str) -> None:
        project = self.global_store.get_project(project_id)
        if not project or not Path(project.game_dir).is_dir():
            return
        info = detect_game(project.game_dir)
        cfg = self.settings()
        manifest = self.project_store(project_id).get_kv("hook_manifest") or {}
        eff_src_lang = self.resolve_effective_source_lang(project)
        live_conc = cfg.cloud_concurrency if cfg.translate_role.mode == "api" else cfg.local_concurrency
        refresh_hook_config(
            info,
            app_root=self.app_root,
            project_id=project_id,
            server_port=self.listening_port or cfg.server_port,
            loader=project.loader,
            target_lang=cfg.target_lang,
            source_lang=eff_src_lang,
            manifest=manifest,
            preexisting_loader=bool(manifest.get("preexisting_loader", False)),
            font_id=cfg.font_id,
            live_concurrency=live_conc,
        )

        if manifest:
            self.project_store(project_id).set_kv("hook_manifest", manifest)

    def uninstall_project_hook(self, project_id: str) -> dict[str, Any]:
        project = self.global_store.get_project(project_id)
        if not project:
            raise FileNotFoundError("未找到该项目")
        store = self.project_store(project_id)
        manifest = store.get_kv("hook_manifest")
        if not manifest or not isinstance(manifest.get("created_files"), list):
            raise RuntimeError("缺少本工具的部署清单，已保留游戏目录中的文件")
        if manifest.get("root") not in (None, str(Path(project.game_dir).resolve())):
            raise RuntimeError("部署清单与游戏目录不匹配，已保留所有文件和部署记录")
        with self._sync_lock:
            self._live_dirty_projects.discard(project_id)
            timer = self._sync_timers.pop(project_id, None)
            if timer:
                timer.cancel()
            lock = self._export_locks.setdefault(project_id, threading.Lock())
        with lock:
            removed = uninstall_hook(project.game_dir, manifest)
        store.set_kv("hook_manifest", None)
        self.global_store.set_hook_deployed(project_id, False)
        return {"removed_files": removed}

    def export_standalone_patch(self, project_id: str) -> tuple[bytes, str]:
        """Build a standalone offline Chinese patch zip and return `(zip_bytes, filename)`."""
        project = self.global_store.get_project(project_id)
        if not project:
            raise FileNotFoundError("未找到该项目")
        info = detect_game(project.game_dir)
        cfg = self.settings()
        store = self.project_store(project_id)
        dict_text, _exported, _skipped, _regex = render_xuat_dict_text(
            store.all_entries(),
            sanitize_legacy_symbols=self.is_legacy_static_tmp_project(project_id),
        )
        eff_src_lang = self.resolve_effective_source_lang(project)
        zip_bytes = build_standalone_patch_zip(
            info,
            app_root=self.app_root,
            curated_dict_text=dict_text,
            loader=project.loader,
            target_lang=cfg.target_lang,
            source_lang=eff_src_lang,
            font_id=cfg.font_id,
        )
        safe_name = "".join(c for c in project.name if c not in r'\/:*?"<>|').strip() or "UnityGame"
        return zip_bytes, f"{safe_name}_中文离线补丁.zip"

    def shutdown(self) -> None:
        if self._closed.is_set():
            return
        self._closed.set()
        with self._sync_lock:
            for t in self._sync_timers.values():
                t.cancel()
            self._sync_timers.clear()
            dirty_pids = list(self._live_dirty_projects)
            self._live_dirty_projects.clear()
        for pid in dirty_pids:
            try:
                proj = self.global_store.get_project(pid)
                if proj:
                    self._sync_xuat_if_enabled(proj)
            except Exception:
                pass
        if self.overlay is not None:
            try:
                self.overlay.stop()
            except Exception:
                pass
        self.tasks.cancel()
        self.tasks.wait_idle(timeout=5.0)
        self.runtime.stop_all()
        with self._store_lock:
            for st in self._project_stores.values():
                try:
                    st.close()
                except Exception:
                    pass
            self._project_stores.clear()
        self.global_store.close()

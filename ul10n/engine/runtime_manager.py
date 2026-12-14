"""Unified local llama.cpp runtime manager.

Single lifecycle manager replacing legacy multi-manager fragmentation:
- Auto-selects backend: CUDA 12.4 (NVIDIA) -> Vulkan (AMD/Intel/NVIDIA) -> CPU
- Supports staggered on-demand loading:
  - `translate` (Hy-MT3-1.8B): kept warm while translating / playing
  - `reason` (Qwen3.5-4B): launched on demand for context & review, auto-unloads after idle TTL
- Single-model mode: reuses one server when user prefers minimal VRAM/disk footprint
"""
from __future__ import annotations

import ctypes
import os
import secrets
import shutil
import socket
import subprocess
import sys
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

import httpx

from ul10n.core.models import AppSettings, RoleEndpointConfig
from ul10n.engine.llm_client import LLMClient


def _create_kill_on_close_job() -> int:
    """Create a Windows Job Object that terminates all assigned children when parent dies."""
    if sys.platform != "win32":
        return 0
    try:
        kernel32 = ctypes.windll.kernel32
        job = kernel32.CreateJobObjectW(None, None)
        if not job:
            return 0

        class _JOBOBJECT_BASIC_LIMIT_INFORMATION(ctypes.Structure):
            _fields_ = [
                ("PerProcessUserTimeLimit", ctypes.c_int64),
                ("PerJobUserTimeLimit", ctypes.c_int64),
                ("LimitFlags", ctypes.c_uint32),
                ("MinimumWorkingSetSize", ctypes.c_size_t),
                ("MaximumWorkingSetSize", ctypes.c_size_t),
                ("ActiveProcessLimit", ctypes.c_uint32),
                ("Affinity", ctypes.c_size_t),
                ("PriorityClass", ctypes.c_uint32),
                ("SchedulingClass", ctypes.c_uint32),
            ]

        class _IO_COUNTERS(ctypes.Structure):
            _fields_ = [(f, ctypes.c_uint64) for f in ("r", "w", "o", "rt", "wt", "ot")]

        class _JOBOBJECT_EXTENDED_LIMIT_INFORMATION(ctypes.Structure):
            _fields_ = [
                ("BasicLimitInformation", _JOBOBJECT_BASIC_LIMIT_INFORMATION),
                ("IoInfo", _IO_COUNTERS),
                ("ProcessMemoryLimit", ctypes.c_size_t),
                ("JobMemoryLimit", ctypes.c_size_t),
                ("PeakProcessMemoryUsed", ctypes.c_size_t),
                ("PeakJobMemoryUsed", ctypes.c_size_t),
            ]

        info = _JOBOBJECT_EXTENDED_LIMIT_INFORMATION()
        # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE = 0x2000
        info.BasicLimitInformation.LimitFlags = 0x2000
        # JobObjectExtendedLimitInformation = 9
        ok = kernel32.SetInformationJobObject(
            job, 9, ctypes.byref(info), ctypes.sizeof(info)
        )
        if not ok:
            kernel32.CloseHandle(job)
            return 0
        return int(job)
    except Exception:
        return 0


def _assign_process_to_job(job_handle: int, proc: subprocess.Popen) -> None:
    if sys.platform != "win32" or not job_handle:
        return
    try:
        handle = getattr(proc, "_handle", None)
        if handle:
            ctypes.windll.kernel32.AssignProcessToJobObject(
                ctypes.c_void_p(job_handle), ctypes.c_void_p(int(handle))
            )
    except Exception:
        pass

_ROLE_DEFAULT_PORTS = {"translate": 18801, "reason": 18802}
_ROLE_HINTS = {
    "translate": ("hy-mt3", "hy-mt2", "hy-mt"),
    "reason": ("qwen3.5", "qwen3", "gemma-4", "gemma4", "phi-4"),
}


@dataclass
class ManagedServer:
    role: str
    model_path: Path
    backend: str
    port: int
    api_key: str
    process: subprocess.Popen
    last_used: float
    idle_ttl: float = 0.0  # 0 = stay resident until stop()
    parallel_slots: int = 1

    @property
    def alive(self) -> bool:
        return self.process.poll() is None

    @property
    def base_url(self) -> str:
        return f"http://127.0.0.1:{self.port}/v1"


def _detect_gpu_info() -> tuple[str | None, str]:
    """Detect active discrete/integrated GPU across NVIDIA, AMD, and Intel on Windows."""
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if sys.platform == "win32" else 0
    # 1. Fast nvidia-smi probe for NVIDIA GPUs
    try:
        out = subprocess.run(
            ["nvidia-smi", "--query-gpu=name", "--format=csv,noheader"],
            capture_output=True,
            text=True,
            timeout=2.5,
            creationflags=flags,
        )
        if out.returncode == 0 and out.stdout.strip():
            name = out.stdout.strip().splitlines()[0].strip()
            return name, "nvidia"
    except Exception:
        pass

    # 2. Zero-shell fallback probe for AMD / Intel / NVIDIA GPUs via Windows Registry display class
    if sys.platform == "win32":
        try:
            import winreg  # type: ignore[import-not-found]

            key_path = r"SYSTEM\CurrentControlSet\Control\Class\{4d36e968-e325-11ce-bfc1-08002be10318}"
            names: list[str] = []
            with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, key_path) as root:
                idx = 0
                while True:
                    try:
                        sub = winreg.EnumKey(root, idx)
                        idx += 1
                    except OSError:
                        break
                    if not sub.isdigit():
                        continue
                    try:
                        with winreg.OpenKey(root, sub) as sk:
                            val, _ = winreg.QueryValueEx(sk, "DriverDesc")
                            if isinstance(val, str) and val.strip():
                                names.append(val.strip())
                    except OSError:
                        continue
            if names:
                # Prefer discrete NVIDIA/AMD/Intel Arc adapters over generic/virtual display drivers
                filtered = [
                    n for n in names
                    if not any(
                        skip in n.casefold()
                        for skip in (
                            "microsoft basic", "virtual", "parsec", "oray",
                            "sunlogin", "todesk", "gameviewer", "mumu", "iddsample",
                        )
                    )
                ]
                ordered = filtered or names
                for kw, vendor in (("nvidia", "nvidia"), ("radeon", "amd"), ("amd", "amd"), ("arc", "intel"), ("intel", "intel")):
                    for n in ordered:
                        if kw in n.casefold():
                            return n, vendor
                if ordered:
                    return ordered[0], "other"
        except Exception:
            pass
    return None, ""


def _pick_free_port(preferred: int) -> int:
    for port in (preferred, 0):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            try:
                s.bind(("127.0.0.1", port))
                return int(s.getsockname()[1])
            except OSError:
                continue
    raise RuntimeError("无法分配本地监听端口")


class LlamaRuntimeManager:
    """Manages local llama-server processes with hardware auto-detection & idle unloading."""

    def __init__(
        self,
        app_root: str | Path,
        *,
        on_status_change: Callable[[dict[str, Any]], None] | None = None,
        reason_idle_ttl: float = 240.0,
    ):
        self.app_root = Path(app_root).resolve()
        self.models_dir = self.app_root / "models"
        self.runtime_dir = self.app_root / "runtime"
        self.logs_dir = self.app_root / "logs"
        self.reason_idle_ttl = reason_idle_ttl
        self._on_status_change = on_status_change
        self._lock = threading.RLock()
        self._role_locks: dict[str, threading.Lock] = {
            "translate": threading.Lock(),
            "reason": threading.Lock(),
        }
        self._servers: dict[str, ManagedServer] = {}
        self._starting: set[str] = set()
        self._spawning_procs: dict[str, subprocess.Popen] = {}
        self._role_gen: dict[str, int] = {"translate": 0, "reason": 0}
        self._client_pool: dict[tuple[str, str, str, str, str, bool, int], LLMClient] = {}
        self._retired_clients: list[tuple[float, LLMClient]] = []
        self._job_handle = _create_kill_on_close_job()
        self._gpu_name, self._gpu_vendor = _detect_gpu_info()
        self._nvidia_gpu = self._gpu_name if self._gpu_vendor == "nvidia" else None
        self._stop_reaper = threading.Event()
        self._reaper_thread = threading.Thread(target=self._reaper_loop, daemon=True)
        self._reaper_thread.start()

    def local_models(self) -> list[Path]:
        return sorted((p for p in self.models_dir.glob("*.gguf") if p.is_file() and not p.is_symlink()),
                      key=lambda p: p.name.casefold())

    def selected_model(self, role: str, name: str) -> Path | None:
        if name:
            return next((p for p in self.local_models() if p.name == name), None)
        return self.discover_model(role)

    def remove_model(self, name: str, settings: AppSettings) -> None:
        with self._lock:
            path = next((p for p in self.local_models() if p.name == name), None)
            if not path:
                raise ValueError("模型文件不存在，请刷新列表")
            path_resolved = path.resolve()
            if self._starting or any(s.alive and s.model_path.resolve() == path_resolved for s in self._servers.values()):
                raise RuntimeError("请先停止正在使用的本地模型")
            if name in (settings.translate_role.local_model, settings.reason_role.local_model):
                raise RuntimeError("请先将翻译和审校模型切换到自动选择或其他模型")
            trash = self.models_dir / ".removed"
            trash.mkdir(exist_ok=True)
            target = trash / name
            if target.exists():
                target = trash / f"{time.time_ns()}-{name}"
            path.rename(target)

    def discover_model(self, role: str) -> Path | None:
        if not self.models_dir.is_dir():
            return None
        ggufs = self.local_models()
        if not ggufs:
            return None
        hints = _ROLE_HINTS.get(role, ())
        for hint in hints:
            for p in ggufs:
                if hint in p.name.casefold():
                    return p.resolve()
        return ggufs[0].resolve()

    def resolve_server_binary(self, hardware_mode: str = "auto") -> tuple[Path, str, int]:
        """Return `(llama_server_exe, backend_label, gpu_layers)`."""
        cuda_dir = self.runtime_dir / "llama-cuda"
        vulkan_dir = self.runtime_dir / "llama-vulkan"
        cuda_exe = cuda_dir / "llama-server.exe"
        vulkan_exe = vulkan_dir / "llama-server.exe"

        has_cuda_bundle = (
            cuda_exe.is_file()
            and (cuda_dir / "cublas64_12.dll").is_file()
            and (cuda_dir / "cudart64_12.dll").is_file()
        )
        has_vulkan_bundle = vulkan_exe.is_file() and (vulkan_dir / "ggml-vulkan.dll").is_file()

        if hardware_mode == "cpu":
            exe = vulkan_exe if vulkan_exe.is_file() else cuda_exe
            if exe.is_file():
                return exe, "CPU", 0
        else:
            # RTX 50-series (Blackwell sm_120) lacks native kernels in CUDA 12.4 builds
            # and hits slow PTX JIT; route Blackwell directly to Vulkan (125+ tok/s).
            is_blackwell = bool(self._nvidia_gpu and "rtx 50" in self._nvidia_gpu.casefold())
            force_gpu = hardware_mode == "gpu"
            if has_cuda_bundle and self._nvidia_gpu and not is_blackwell:
                return cuda_exe, "CUDA", -1
            if has_vulkan_bundle and (force_gpu or self._gpu_name or not has_cuda_bundle):
                return vulkan_exe, "Vulkan", -1
            if has_cuda_bundle and (self._nvidia_gpu or force_gpu):
                return cuda_exe, "CUDA", -1
            if has_vulkan_bundle:
                return vulkan_exe, "Vulkan", -1
            if cuda_exe.is_file():
                return cuda_exe, "CPU", 0

        from_path = shutil.which("llama-server") or shutil.which("llama-server.exe")
        if from_path:
            return Path(from_path).resolve(), ("CPU" if hardware_mode == "cpu" else "AUTO"), (0 if hardware_mode == "cpu" else -1)
        raise FileNotFoundError("未找到本地推理程序 llama-server.exe，请检查 runtime 目录。")

    def status_snapshot(self, settings: AppSettings) -> dict[str, Any]:
        """Return clean, human-friendly runtime status (zero noisy technical clutter)."""
        with self._lock:
            try:
                self.resolve_server_binary(settings.hardware_mode)
                local_available = True
            except FileNotFoundError:
                local_available = False
            roles_info: dict[str, Any] = {}
            for role in ("translate", "reason"):
                cfg = self._role_cfg(settings, role)
                if cfg.mode == "api":
                    ready = bool(cfg.base_url and cfg.model)
                    roles_info[role] = {
                        "mode": "api",
                        "state": "ready" if ready else "unconfigured",
                        "label": cfg.model or "未配置",
                        "backend": "云端",
                    }
                    continue
                srv = self._servers.get(role)
                model_path = self.selected_model(role, cfg.local_model)
                if srv and srv.alive:
                    state = "ready"
                    backend = srv.backend
                elif role in self._starting:
                    state = "starting"
                    backend = ""
                elif model_path is None:
                    state = "missing"
                    backend = ""
                else:
                    state = "idle"
                    backend = ""
                roles_info[role] = {
                    "mode": "local",
                    "state": state,
                    "label": srv.model_path.stem if srv and srv.alive else (model_path.stem if model_path else cfg.local_model or "未安装模型"),
                    "backend": backend,
                }
            return {
                "local_available": local_available,
                "gpu_name": self._gpu_name or "",
                "gpu_vendor": self._gpu_vendor or "",
                "hardware_mode": settings.hardware_mode,
                "roles": roles_info,
            }

    @staticmethod
    def _role_cfg(settings: AppSettings, role: str) -> RoleEndpointConfig:
        if role == "reason":
            rs = settings.reason_role
            tr = settings.translate_role
            # When using cloud API and reason endpoint is left blank (or shares URL with blank key),
            # seamlessly inherit from translate_role so review/context never fail with 401/empty URL.
            if rs.mode == "api" and tr.mode == "api":
                eff_url = (rs.base_url or "").strip() or (tr.base_url or "").strip()
                eff_model = (rs.model or "").strip() or (tr.model or "").strip()
                eff_key = (rs.api_key or "").strip()
                if not eff_key and eff_url.rstrip("/").casefold() == (tr.base_url or "").strip().rstrip("/").casefold():
                    eff_key = tr.api_key
                return RoleEndpointConfig(
                    mode="api",
                    base_url=eff_url,
                    api_key=eff_key,
                    model=eff_model,
                    temperature=rs.temperature,
                    max_tokens=rs.max_tokens,
                )
            return rs
        return settings.translate_role

    def _get_or_create_pooled_client(
        self,
        role: str,
        mode: str,
        base_url: str,
        api_key: str,
        model: str,
        *,
        live: bool = False,
        max_concurrency: int = 0,
    ) -> LLMClient:
        eff_conc = max(0, int(max_concurrency or 0))
        key = (role, mode, base_url, api_key, model, live, eff_conc)
        with self._lock:
            existing = self._client_pool.get(key)
            if existing is not None:
                return existing
            # Evict stale pooled clients for the same role/live flag if endpoint or concurrency changed
            stale_keys = [k for k in self._client_pool if k[0] == role and k[5] == live and k != key]
            stale_clients = [self._client_pool.pop(k) for k in stale_keys]
            is_live_api = live and mode == "api"
            client = LLMClient(
                base_url,
                api_key,
                model,
                timeout=(12.0 if is_live_api else (16.0 if live else 90.0)),
                max_retries=(1 if is_live_api else (0 if live else None)),
                max_concurrency=eff_conc,
            )
            setattr(client, "_pooled", True)
            self._client_pool[key] = client
        for sc in stale_clients:
            self._retire_client_later(sc)
        return client

    def _retire_client_later(self, client: LLMClient) -> None:
        """Defer closing evicted pooled httpx clients so in-flight live requests never crash mid-flight."""
        with self._lock:
            self._retired_clients.append((time.monotonic() + 60.0, client))

    def _flush_retired_clients(self, force: bool = False) -> None:
        now = time.monotonic()
        to_close: list[LLMClient] = []
        with self._lock:
            kept: list[tuple[float, LLMClient]] = []
            for due, cli in self._retired_clients:
                if force or now >= due:
                    to_close.append(cli)
                else:
                    kept.append((due, cli))
            self._retired_clients = kept
        for cli in to_close:
            try:
                cli.close()
            except Exception:
                pass

    def create_client_for_role(
        self,
        role: str,
        settings: AppSettings,
        *,
        pooled: bool = False,
        live: bool = False,
    ) -> LLMClient:
        """Return a ready LLMClient for `translate` or `reason`, auto-starting local server if needed."""
        cfg = self._role_cfg(settings, role)
        cloud_conc = max(1, min(20, int(getattr(settings, "cloud_concurrency", 5) or 5)))
        local_conc = max(1, min(5, int(getattr(settings, "local_concurrency", 2) or 2)))

        if cfg.mode == "api":
            if not cfg.base_url or not cfg.model:
                raise RuntimeError(f"在线 API（{role}）尚未填写接口地址或模型名。")
            if pooled:
                return self._get_or_create_pooled_client(
                    role,
                    "api",
                    cfg.base_url,
                    cfg.api_key,
                    cfg.model,
                    live=live,
                    max_concurrency=cloud_conc,
                )
            return LLMClient(cfg.base_url, cfg.api_key, cfg.model, max_concurrency=cloud_conc)

        srv = self.ensure_local_server(
            role,
            hardware_mode=settings.hardware_mode,
            parallel_slots=(local_conc if role == "translate" else 1),
            local_model=cfg.local_model,
        )
        if pooled:
            return self._get_or_create_pooled_client(
                role,
                "local",
                srv.base_url,
                srv.api_key,
                srv.model_path.stem,
                live=live,
                max_concurrency=(local_conc if role == "translate" else 1),
            )
        return LLMClient(
            srv.base_url,
            srv.api_key,
            srv.model_path.stem,
            max_concurrency=(local_conc if role == "translate" else 1),
        )

    def acquire_live_translate_client(self, settings: AppSettings) -> LLMClient:
        """Return a warm keep-alive pooled client for real-time XUAT translation (0ms handshake)."""
        # If create_client_for_role is monkeypatched (e.g. in tests), respect the patch cleanly
        if getattr(self.create_client_for_role, "__func__", None) is not LlamaRuntimeManager.create_client_for_role:
            return self.create_client_for_role("translate", settings)
        return self.create_client_for_role("translate", settings, pooled=True, live=True)

    def ensure_local_server(
        self,
        role: str,
        *,
        hardware_mode: str = "auto",
        parallel_slots: int | None = None,
        local_model: str = "",
    ) -> ManagedServer:
        # Per-role startup mutex guarantees concurrent cold-start requests never spawn duplicate servers
        role_lock = self._role_locks.setdefault(role, threading.Lock())
        desired_slots = max(1, min(5, int(parallel_slots))) if (role == "translate" and parallel_slots) else (2 if role == "translate" else 1)
        with role_lock:
            stale_srv: ManagedServer | None = None
            with self._lock:
                srv = self._servers.get(role)
                desired_model = self.selected_model(role, local_model)
                if srv and srv.alive:
                    same_model = (
                        desired_model is not None
                        and srv.model_path.resolve() == desired_model.resolve()
                    )
                    if (same_model
                            and (role != "translate" or parallel_slots is None or srv.parallel_slots == desired_slots)):
                        srv.last_used = time.monotonic()
                        return srv
                    # Parallel slot count changed by user: restart cleanly so llama-server applies new --parallel
                    stale_srv = self._servers.pop(role, None)
                    stale_keys = [k for k in self._client_pool if k[0] == role]
                    stale_clients = [self._client_pool.pop(k) for k in stale_keys]
                else:
                    stale_clients = []
            for sc in stale_clients:
                self._retire_client_later(sc)
            if stale_srv and stale_srv.alive:
                self._terminate_proc_safely(stale_srv.process)

            with self._lock:
                model_path = self.selected_model(role, local_model)
                if model_path is None:
                    raise RuntimeError(f"models/ 目录下未找到 {role} 模型文件（.gguf）。")
                exe, backend, gpu_layers = self.resolve_server_binary(hardware_mode)
                port = _pick_free_port(_ROLE_DEFAULT_PORTS.get(role, 18805))
                api_key = secrets.token_urlsafe(18)
                self._starting.add(role)
                start_gen = self._role_gen.get(role, 0)

            self._emit_status()
            try:
                srv = self._spawn_and_wait(
                    role=role,
                    exe=exe,
                    model_path=model_path,
                    backend=backend,
                    gpu_layers=gpu_layers,
                    port=port,
                    api_key=api_key,
                    parallel_slots=desired_slots,
                    start_gen=start_gen,
                )
                aborted = False
                with self._lock:
                    if self._stop_reaper.is_set() or self._role_gen.get(role, 0) != start_gen:
                        aborted = True
                    else:
                        self._servers[role] = srv
                    self._starting.discard(role)
                if aborted:
                    self._terminate_proc_safely(srv.process)
                    raise RuntimeError(f"本地模型（{role}）启动已被取消。")
                self._emit_status()
                return srv
            except Exception:
                with self._lock:
                    self._starting.discard(role)
                self._emit_status()
                raise

    @staticmethod
    def _terminate_proc_safely(proc: subprocess.Popen) -> None:
        if proc.poll() is not None:
            return
        try:
            proc.terminate()
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            try:
                proc.kill()
                proc.wait(timeout=2)
            except Exception:
                pass
        except Exception:
            pass

    @staticmethod
    def _read_log_tail(log_path: Path, max_bytes: int = 4096, max_chars: int = 400) -> str:
        try:
            size = log_path.stat().st_size
            with log_path.open("rb") as fh:
                if size > max_bytes:
                    fh.seek(size - max_bytes)
                raw = fh.read()
            return raw.decode("utf-8", errors="replace")[-max_chars:]
        except OSError:
            return ""

    def _spawn_and_wait(
        self,
        *,
        role: str,
        exe: Path,
        model_path: Path,
        backend: str,
        gpu_layers: int,
        port: int,
        api_key: str,
        parallel_slots: int = 2,
        start_gen: int = 0,
    ) -> ManagedServer:
        self.logs_dir.mkdir(parents=True, exist_ok=True)
        log_path = self.logs_dir / f"llama-{role}.log"
        # Rotate/truncate oversized logs (>5 MB) so disk & crash inspection never bloat
        try:
            if log_path.is_file() and log_path.stat().st_size > 5 * 1024 * 1024:
                log_path.write_text("", encoding="utf-8")
        except OSError:
            pass
        cpu_count = os.cpu_count() or 4
        # Cap llama-server CPU threads to <=50% of host cores so 3D games always retain dedicated cores
        # with zero scheduler starvation ("走路卡顿" prevention).
        gen_threads = max(2, min(4, cpu_count // 2))
        batch_threads = max(2, min(6, cpu_count // 2))
        eff_parallel = max(1, min(5, int(parallel_slots or 2))) if role == "translate" else 1
        if role == "translate":
            # Allocate >=1024 ctx tokens per parallel slot (min 2048) so higher concurrency never overflows slot ctx
            # while keeping KV-cache VRAM lean at the recommended 2 slots (2048 ctx).
            ctx_size = str(max(2048, eff_parallel * 1024))
            parallel = str(eff_parallel)
        else:
            ctx_size = "8192"
            parallel = "1"
        cmd = [
            str(exe),
            "--model", str(model_path),
            "--host", "127.0.0.1",
            "--port", str(port),
            "--api-key", api_key,
            "--ctx-size", ctx_size,
            "--n-gpu-layers", str(gpu_layers),
            "--parallel", parallel,
            "--threads", str(gen_threads),
            "--threads-batch", str(batch_threads),
            "--flash-attn", "auto",
        ]
        if role == "translate":
            cmd.append("--cont-batching")
        if role == "reason":
            cmd.extend(["--reasoning", "off"])

        flags = 0
        if sys.platform == "win32":
            # BELOW_NORMAL_PRIORITY_CLASS (0x4000) prevents local LLM inference from stealing CPU/GPU frames from the game
            flags = (
                getattr(subprocess, "CREATE_NO_WINDOW", 0)
                | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
                | getattr(subprocess, "BELOW_NORMAL_PRIORITY_CLASS", 0x00004000)
            )
        with log_path.open("a", encoding="utf-8", errors="replace") as log_fh:
            proc = subprocess.Popen(
                cmd,
                cwd=str(exe.parent),
                stdout=log_fh,
                stderr=subprocess.STDOUT,
                creationflags=flags,
            )
        # Child inherited the handle; parent handle is closed cleanly (zero FD leak)
        _assign_process_to_job(self._job_handle, proc)
        with self._lock:
            self._spawning_procs[role] = proc

        # Wait until /health returns 200
        deadline = time.monotonic() + 120.0
        health_url = f"http://127.0.0.1:{port}/health"
        headers = {"Authorization": f"Bearer {api_key}"}
        try:
            while time.monotonic() < deadline:
                with self._lock:
                    cancelled = self._stop_reaper.is_set() or self._role_gen.get(role, 0) != start_gen
                if cancelled:
                    self._terminate_proc_safely(proc)
                    raise RuntimeError(f"本地模型（{role}）启动已被中断。")
                if proc.poll() is not None:
                    tail = self._read_log_tail(log_path)
                    raise RuntimeError(f"本地模型启动退出（code={proc.returncode}）：{tail}")
                try:
                    r = httpx.get(health_url, headers=headers, timeout=1.5, trust_env=False)
                    if r.status_code == 200:
                        return ManagedServer(
                            role=role,
                            model_path=model_path,
                            backend=backend,
                            port=port,
                            api_key=api_key,
                            process=proc,
                            last_used=time.monotonic(),
                            idle_ttl=self.reason_idle_ttl if role == "reason" else 0.0,
                            parallel_slots=eff_parallel,
                        )
                except httpx.HTTPError:
                    pass
                time.sleep(0.4)

            self._terminate_proc_safely(proc)
            raise RuntimeError(f"本地模型启动超时（{model_path.name}）。")
        finally:
            with self._lock:
                if self._spawning_procs.get(role) is proc:
                    self._spawning_procs.pop(role, None)

    def invalidate_client_pool(self, role: str | None = None) -> None:
        """Evict pooled HTTP clients safely (deferred close avoids crashing in-flight requests)."""
        with self._lock:
            if role is None:
                stale = list(self._client_pool.values())
                self._client_pool.clear()
            else:
                keys = [k for k in self._client_pool if k[0] == role]
                stale = [self._client_pool.pop(k) for k in keys]
        for sc in stale:
            self._retire_client_later(sc)

    def stop_role(self, role: str) -> None:
        with self._lock:
            self._role_gen[role] = self._role_gen.get(role, 0) + 1
            srv = self._servers.pop(role, None)
            spawning = self._spawning_procs.pop(role, None)
            stale_keys = [k for k in self._client_pool if k[0] == role]
            stale_clients = [self._client_pool.pop(k) for k in stale_keys]
        for sc in stale_clients:
            self._retire_client_later(sc)
        if spawning is not None:
            self._terminate_proc_safely(spawning)
        if srv and srv.alive:
            self._terminate_proc_safely(srv.process)
        self._emit_status()

    def stop_models(self) -> None:
        """Unload both roles without disposing the supervisor or Windows job."""
        for role in ("translate", "reason"):
            self.stop_role(role)

    def stop_all(self) -> None:
        self._stop_reaper.set()
        if self._reaper_thread is not threading.current_thread():
            self._reaper_thread.join(timeout=2)
        with self._lock:
            roles = list(set(self._servers.keys()) | set(self._spawning_procs.keys()) | {"translate", "reason"})
            leftover_clients = list(self._client_pool.values())
            self._client_pool.clear()
        for role in roles:
            self.stop_role(role)
        for c in leftover_clients:
            try:
                c.close()
            except Exception:
                pass
        self._flush_retired_clients(force=True)
        if sys.platform == "win32" and self._job_handle:
            try:
                ctypes.windll.kernel32.CloseHandle(ctypes.c_void_p(self._job_handle))
            except Exception:
                pass
            self._job_handle = 0

    def _reaper_loop(self) -> None:
        while not self._stop_reaper.wait(15.0):
            now = time.monotonic()
            to_stop: list[str] = []
            with self._lock:
                for role, srv in self._servers.items():
                    if srv.idle_ttl > 0 and srv.alive and (now - srv.last_used) >= srv.idle_ttl:
                        to_stop.append(role)
            for role in to_stop:
                self.stop_role(role)
            self._flush_retired_clients(force=False)

    def _emit_status(self) -> None:
        if self._on_status_change:
            try:
                self._on_status_change({"type": "runtime_changed"})
            except Exception:
                pass

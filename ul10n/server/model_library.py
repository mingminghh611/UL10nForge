"""Local GGUF library. Only publish complete copies and never overwrite the original."""
from __future__ import annotations

import asyncio
import os
from pathlib import Path
import re
import shutil
import tempfile

from fastapi import HTTPException, Request


def register_model_library(app, services):
    runtime = services.runtime

    @app.get("/api/local-models")
    async def library():
        return {
            "models": [{"name": p.name, "bytes": p.stat().st_size} for p in runtime.local_models()],
            "runtime": services.runtime_status(),
        }

    @app.post("/api/local-models")
    async def add_model(request: Request, name: str):
        if (not re.fullmatch(r'[^\\/:*?"<>|\x00-\x1f]{1,200}\.gguf', name, re.I)
                or name != name.strip() or name.startswith(".") or Path(name).is_reserved()):
            raise HTTPException(400, "请选择单个完整的 .gguf 模型文件")
        directory = runtime.models_dir
        target = directory / name
        size = request.headers.get("content-length", "")
        if not size.isdecimal() or int(size) < 24:
            raise HTTPException(400, "文件为空或不完整")
        temp = None
        try:
            directory.mkdir(exist_ok=True, parents=True)
            if target.exists():
                raise HTTPException(409, "同名模型已存在，请直接选择或先改名")
            if int(size) > shutil.disk_usage(directory).free:
                raise HTTPException(400, "模型目录所在磁盘空间不足")
            with tempfile.NamedTemporaryFile(dir=directory, delete=False, suffix=".part") as stream:
                temp = Path(stream.name)
                header = bytearray()
                async for block in request.stream():
                    if len(header) < 8:
                        header.extend(block[:8 - len(header)])
                        if len(header) == 8 and (header[:4] != b"GGUF" or int.from_bytes(header[4:], "little") not in (2, 3)):
                            raise HTTPException(400, "无法识别 GGUF 文件头，请使用 GGUF v2 或 v3")
                    if block:
                        await asyncio.to_thread(stream.write, block)
                if stream.tell() != int(size):
                    raise HTTPException(400, "文件传输未完成，请重试")
            # Same volume, atomic no-replace even for concurrent requests with the same name.
            if os.name == "nt":
                temp.rename(target)
            else:
                os.link(temp, target)
        except FileExistsError as exc:
            raise HTTPException(409, "同名模型已存在") from exc
        except OSError as exc:
            raise HTTPException(400, f"无法写入模型目录：{exc}") from exc
        finally:
            if temp is not None:
                temp.unlink(missing_ok=True)
        return await library()

    @app.delete("/api/local-models")
    async def remove_model(name: str):
        try:
            runtime.remove_model(name, services.settings())
        except (OSError, RuntimeError, ValueError) as exc:
            raise HTTPException(409, str(exc)) from exc
        return await library()

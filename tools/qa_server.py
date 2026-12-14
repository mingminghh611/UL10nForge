"""Disposable loopback FastAPI test instance with a controllable model origin."""
import json
import os
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import threading
import time

import uvicorn

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import ul10n.server.app as api

calls = []


class Model(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def reply(self, data, code=200):
        payload = json.dumps(data, ensure_ascii=False).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def do_GET(self):
        self.reply({"calls": len(calls), "data": [{"id": "qa-chat"}]})

    def do_POST(self):
        data = json.loads(self.rfile.read(int(self.headers["content-length"])))
        content = data["messages"][-1]["content"]
        calls.append(1)
        if "outage" in content:
            time.sleep(.15)
            self.reply({"error": {"message": "test outage"}}, 503)
            return
        time.sleep(.15)
        result = "穿过森林去灯塔。"
        if content.startswith("{"):
            rows = json.loads(content)
            result = json.dumps({k: result for k in rows}, ensure_ascii=False)
        if "genre" in str(data["messages"]):
            result = '{"genre":"冒险","setting":"海边","style":"简洁","summary":"旅人去灯塔","terms":[]}'
        self.reply({"choices": [{"message": {"content": result}, "finish_reason": "stop"}]})


def serve(temp):
    game = (temp / "验收 空格" if "--native" in sys.argv else temp) / "Harbor"
    (game / "Harbor_Data/Managed").mkdir(parents=True)
    (game / "Harbor_Data/globalgamemanagers").write_bytes(b"\x00" * 20 + b"2022.3.12f1\x00")
    (game / "UnityPlayer.dll").touch()
    (game / "Harbor_Data/Managed/Assembly-CSharp.dll").touch()
    source = temp / "fixture.cs"
    source.write_text('class Game { static void Main(){System.IO.File.WriteAllText("launched.txt","ok");} }')
    subprocess.run([r"C:\Windows\Microsoft.NET\Framework64\v3.5\csc.exe", "/nologo", "/platform:x64",
                    "/target:winexe", f"/out:{game / 'Harbor.exe'}", source], check=True)
    # Avoid an unattended native file picker blocking the test desktop.
    if "--native" not in sys.argv:
        api._pick_folder_native = lambda initial="": str(game)
    mock = ThreadingHTTPServer(("127.0.0.1", 0), Model)
    threading.Thread(target=mock.serve_forever, daemon=True).start()
    origin = f"http://127.0.0.1:{mock.server_port}"
    app = api.create_app(data_dir=temp / "data")
    svc = app.state.services
    # Keep additions/removals away from the player's installed model library.
    svc.runtime.models_dir = temp / "models"
    svc.runtime.models_dir.mkdir()
    for model in (ROOT / "models").glob("*.gguf"):
        (svc.runtime.models_dir / model.name).hardlink_to(model)
    cfg = svc.settings()
    cfg.translate_role.mode = cfg.reason_role.mode = "api"
    cfg.translate_role.model = cfg.reason_role.model = "qa-chat"
    cfg.translate_role.base_url = cfg.reason_role.base_url = origin + "/v1"
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        cfg.server_port = sock.getsockname()[1]
        svc.global_store.save_settings(cfg)
        server = uvicorn.Server(uvicorn.Config(app, log_level="warning"))
        @app.post("/qa/stop")
        async def stop():
            server.should_exit = True
            return {}
        state = dict(server_pid=os.getpid(), url=f"http://127.0.0.1:{cfg.server_port}", game=str(game), origin=origin)
        (ROOT / "dist/qa.json").write_text(json.dumps(state))
        server.run(sockets=[sock])
    mock.shutdown()
    mock.server_close()


if __name__ == "__main__":
    with tempfile.TemporaryDirectory(prefix="forge_qa_") as work:
        serve(Path(work))

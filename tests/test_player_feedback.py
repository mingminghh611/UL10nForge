"""Regression cases for dialogue bleed, line wrapping and local model selection."""
from pathlib import Path
import subprocess
import sys
from unittest.mock import patch

from fastapi.testclient import TestClient

from ul10n.core.models import GameContext
from ul10n.core.quality import check_translation_quality, is_translatable
from ul10n.engine.translator import build_translation_messages
from ul10n.server.app import create_app


def test_native_picker_launch_and_error_states(tmp_path):
    app = create_app(app_root=tmp_path, data_dir=tmp_path / "data")
    with TestClient(app) as c:
        url = "/api/projects/pick-folder"
        with patch("ul10n.server.app.subprocess.run") as run:
            run.return_value = subprocess.CompletedProcess([], 0, "", "")
            assert c.post(url).json() == {"cancelled": True, "path": ""}
            args = run.call_args.args[0]
            assert args[0] == sys.executable
            script = Path(args[3])
            assert script.name == "folder_picker.py"
            compile(script.read_text("utf8"), script.name, "exec")
            run.return_value = subprocess.CompletedProcess([], 1, "", "SyntaxError")
            assert c.post(url).status_code == 409
            run.side_effect = subprocess.TimeoutExpired("picker", 180)
            assert c.post(url).status_code == 409
            run.side_effect = None
            run.return_value = subprocess.CompletedProcess([], 0, "D:/游戏 文件夹", "")
            assert c.post(url).json()["path"] == "D:/游戏 文件夹"


def test_context_uses_late_name_without_copying_description():
    intro = "Heading. " + "Fog fills the city. " * 650
    context = GameContext(summary=intro + "Ethan is the caretaker of this old house.")
    msg = build_translation_messages(
        "Where is Ethan?", target_lang="zh-CN", model_name="deepseek-chat",
        glossary_hits=[], context=context,
    )
    msg_other = build_translation_messages(
        "Open the door.", target_lang="zh-CN", model_name="deepseek-chat",
        glossary_hits=[], context=context,
    )
    # System prompt stays invariant per game (preserves KV / Prompt Caching); dynamic excerpt lives in user prompt
    assert msg[0]["content"] == msg_other[0]["content"] and len(msg[0]["content"]) < 360
    assert "caretaker" in msg[1]["content"] and msg[1]["content"].endswith("Where is Ethan?")


def test_live_source_is_isolated():
    src = "You will step into the shoes of Ethan."
    msg = build_translation_messages(
        src, target_lang="zh-CN", model_name="deepseek-chat",
        glossary_hits=[], context=GameContext(), prev_originals=["The previous line."],
    )
    assert msg[-1]["content"] == src
    assert not check_translation_quality(src, "故事的答案。 / 旁白。\n\n你将扮演伊桑。").passed
    assert check_translation_quality("Yes.\n\nNo.", "是。\n\n否。").passed
    assert not is_translatable("{{A}}%")
    assert is_translatable("{{A}}% health")


def test_live_retry_and_warm_cache(tmp_path):
    from ul10n.engine.llm_client import ChatResult

    app = create_app(app_root=tmp_path, data_dir=tmp_path / "data")
    svc = app.state.services
    game = tmp_path / "Game"
    game.mkdir()
    src = "You will step into the shoes of Ethan."
    with TestClient(app) as c:
        project, _ = svc.open_game_dir(str(game))
        route = f"/xuat/translate/{project.id}"
        with patch.object(svc.runtime, "acquire_live_translate_client") as acquire:
            model = acquire.return_value
            model.model = "deepseek-chat"
            model.chat.side_effect = [
                ChatResult(content="这是上一句。\n\n你将扮演伊桑。"),
                ChatResult(content="你将扮演伊桑。"),
            ]
            assert c.get(route, params={"text":src}).text == "你将扮演伊桑。"
            assert model.chat.call_count == 2
            assert acquire.call_count == 1
        with patch.object(svc.global_store, "get_project", side_effect=AssertionError("cache miss")):
            data = c.post(route, json={"texts":[src, src]}).json()
            assert data["translations"] == ["你将扮演伊桑。"] * 2
        store = svc.project_store(project.id)
        row = store.get_by_original(src)
        c.patch(f"/api/projects/{project.id}/entries/{row.id}", json={"translation":"你是伊桑。"}).raise_for_status()
        assert c.get(route, params={"text":src}).text == "你是伊桑。"


def test_repair_and_reimport(tmp_path: Path):
    from ul10n.core.db import ProjectStore
    store = ProjectStore(tmp_path / "game.db")
    src = "You will step into the shoes of Ethan."
    mixed = "这正是我们的故事试图解答的问题。\n\n你将扮演伊桑。"
    alias = src.replace("step into", "step\ninto") + "\r\r"
    try:
        store.upsert_entry(src, mixed, source="xuat_live")
        store.upsert_entry(alias, mixed + "\r\r", source="xuat_import")
        store.upsert_entry("Manual text", mixed, source="xuat_live", status="edited", locked=True)
        assert store.repair_dialogue() == {"corrections": 1, "duplicates": 1}
        assert store.get_by_original(src).translation == mixed
        store.repair_dialogue(apply=True)
        fixed = store.get_by_original(src)
        assert fixed.translation == "你将扮演伊桑。" and fixed.prev_translation == mixed
        assert store.get_by_original("Manual text").translation == mixed
        assert store.bulk_import_pairs([(alias, mixed), (src, mixed)])["skipped"] == 2
        assert store.repair_dialogue() == {"corrections": 0, "duplicates": 0}
    finally:
        store.close()


def test_local_model_library(tmp_path: Path):
    app = create_app(app_root=tmp_path, data_dir=tmp_path / "data")
    with TestClient(app) as c:
        url = "/api/local-models"
        params = {"name": "玩家的模型.gguf"}
        blob = b"GGUF\x03\0\0\0" + bytes(40)
        assert c.post(url, params=params, content=b"junk").status_code == 400
        assert c.post(url, params=params, content=blob).is_success
        assert c.post(url, params=params, content=blob).status_code == 409
        cfg = {"translate_role": {"local_model": params["name"], "model": "cloud"}}
        saved = c.put("/api/settings", json=cfg).json()
        assert saved["runtime"]["roles"]["translate"]["label"] == "玩家的模型"
        assert saved["settings"]["translate_role"]["model"] == "cloud"
        assert c.delete(url, params=params).status_code == 409
        assert c.put("/api/settings", json={"translate_role": {"local_model": ""}}).is_success
        assert c.delete(url, params=params).is_success
        assert not c.get(url).json()["models"]
        assert (tmp_path / "models/.removed" / params["name"]).read_bytes() == blob

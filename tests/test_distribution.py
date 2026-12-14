"""Player-facing launch, portable project and release checks."""
import json
from pathlib import Path
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient

import main
from ul10n.server.app import create_app
from ul10n.core.models import GameContext


def test_conflicting_service_does_not_open_browser(monkeypatch):
    monkeypatch.setattr("sys.argv", ["main.py", "--port", "19271"])
    monkeypatch.setattr(main, "_is_port_listening", lambda *a: True)
    monkeypatch.setattr(main, "_is_our_instance", lambda *a: False, raising=False)
    with patch("webbrowser.open") as browser, pytest.raises(SystemExit) as error:
        main.main()
    assert error.value.code == 2
    browser.assert_not_called()


def test_cli_port_is_used_for_hook_without_changing_user_preferences(tmp_path):
    app = create_app(app_root=tmp_path, data_dir=tmp_path / "data")
    svc = app.state.services
    with TestClient(app) as c:
        assert c.get("/api/health").json()["application"] == "UL10nForge"
        pid = svc.open_game_dir(str(tmp_path))[0].id
        svc.listening_port = 19435
        with patch("ul10n.server.state.deploy_hook", side_effect=RuntimeError("capture")) as deploy:
            with pytest.raises(RuntimeError, match="capture"):
                svc.deploy_project_hook(pid)
        assert deploy.call_args.kwargs["server_port"] == 19435
        assert svc.settings().server_port == 18765


def test_portable_bundle_retains_approved_text(tmp_path):
    app = create_app(app_root=tmp_path, data_dir=tmp_path / "data")
    svc = app.state.services
    with TestClient(app):
        first, second = tmp_path / "first", tmp_path / "second"
        first.mkdir()
        second.mkdir()
        source = svc.open_game_dir(str(first))[0].id
        dest = svc.open_game_dir(str(second))[0].id
        a, b = svc.project_store(source), svc.project_store(dest)
        a.save_context(GameContext(characters=["Ethan=伊桑"]))
        for key, value in (("Heading", "标题\n\n副标题"), ("CPU", "CPU"), ("Leave", "离开")):
            a.upsert_entry(key, value, source="manual", status="edited", locked=True)
        a.upsert_entry("Preserve", "保留", status="translated", locked=True)
        b.upsert_entry("Leave", "", status="skipped")
        b.upsert_entry("Heading", "", status="pending", source="prescan")
        raw, _ = svc.export_project_bundle(source)
        payload = json.loads(raw)
        assert "api_key" not in payload and "game_dir" not in payload
        svc.import_project_bundle(dest, payload)
        assert b.load_context().characters == ["Ethan=伊桑"]
        assert b.get_by_original("Heading").translation == "标题\n\n副标题"
        assert b.get_by_original("Heading").locked
        assert b.get_by_original("CPU").translation == "CPU"
        assert b.get_by_original("CPU").status == "edited"
        assert b.get_by_original("Preserve").locked
        assert b.get_by_original("Leave").status == "skipped"
        assert svc.import_project_bundle(dest, payload)["entries_added"] == 0


def test_core_engine_readiness_and_wrong_mode(tmp_path):
    app = create_app(app_root=tmp_path, data_dir=tmp_path / "data")
    with patch("ul10n.engine.runtime_manager.shutil.which", return_value=None), TestClient(app) as c:
        status = c.get("/api/runtime/status").json()
        assert status.get("runtime", status)["local_available"] is False
        c.put("/api/settings", json={"translate_role": {"mode": "api"}}).raise_for_status()
        with patch.object(app.state.services.runtime, "ensure_local_server") as start:
            assert c.post("/api/runtime/start", json={"role": "translate"}).status_code == 409
            start.assert_not_called()


def test_release_only_ships_intended_models(tmp_path, monkeypatch):
    from tools import package_release as release

    monkeypatch.setattr(release, "ROOT", tmp_path)
    folder = tmp_path / "models"
    (folder / ".removed").mkdir(parents=True)
    for file in ("personal.gguf", ".removed/backup.gguf", "partial.part", "my notes.txt"):
        (folder / file).write_bytes(b"private")
    assert not release.collect("models")

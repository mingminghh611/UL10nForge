"""Regressions for overlapping XUAT requests and desktop edits."""
from concurrent.futures import ThreadPoolExecutor
from threading import Event
from types import SimpleNamespace
import time

import pytest
from fastapi.testclient import TestClient

from ul10n.core.hook_deployer import uninstall_hook
from ul10n.server.app import create_app


@pytest.fixture
def live(tmp_path, monkeypatch):
    app = create_app(data_dir=tmp_path / "db")
    svc = app.state.services
    project, _ = svc.open_game_dir(str(tmp_path))
    cfg = svc.settings()
    cfg.translate_role.mode = "api"
    cfg.translate_role.model = "chat"
    svc.global_store.save_settings(cfg)
    model = SimpleNamespace(model="chat", _pooled=True)
    monkeypatch.setattr(svc.runtime, "acquire_live_translate_client", lambda cfg: model)
    with TestClient(app) as client:
        yield client, svc, project.id, model


LINES = ["Follow the white raven.", "Turn left at the crossing."]


def test_overlapping_batch_get_and_repeat(live):
    client, _, pid, model = live
    calls = []
    def chat(*args, **kwargs):
        calls.append(1)
        time.sleep(.2)
        return SimpleNamespace(content='{"1":"跟着白鸦走。","2":"在路口左转。"}')
    model.chat = chat
    url = f"/xuat/translate/{pid}"
    with ThreadPoolExecutor(10) as pool:
        jobs = [pool.submit(client.post, url, json={"texts": LINES + LINES}) for _ in range(8)]
        time.sleep(.05)
        result = client.get(url, params={"text": LINES[0]})
    assert len(calls) == 1
    assert result.text == "跟着白鸦走。"
    assert all(j.result().json()["translations"] == ["跟着白鸦走。", "在路口左转。"] * 2 for j in jobs)


def test_failure_is_shared_and_next_request_recovers(live):
    client, svc, pid, model = live
    calls = []
    def chat(*args, **kwargs):
        calls.append(1)
        time.sleep(.08)
        raise TimeoutError("unavailable")
    model.chat = chat
    url = f"/xuat/translate/{pid}"
    with ThreadPoolExecutor(6) as pool:
        results = list(pool.map(lambda _: client.post(url, json={"texts": LINES}), range(6)))
    assert all(r.json()["translations"] == LINES for r in results)
    assert len(calls) == 1
    assert svc.project_store(pid).stats()["failed"] == 2
    model.chat = lambda *a, **k: SimpleNamespace(content="跟着白鸦走。")
    assert client.post(url, json={"text": LINES[0]}).json()["translation"] == "跟着白鸦走。"


def test_manual_edit_wins_inflight(live):
    client, svc, pid, model = live
    store = svc.project_store(pid)
    entry = store.upsert_entry(LINES[0])
    started, release = Event(), Event()
    def chat(*a, **k):
        started.set()
        release.wait(3)
        return SimpleNamespace(content="跟着白鸦走。")
    model.chat = chat
    with ThreadPoolExecutor(1) as pool:
        result = pool.submit(client.get, f"/xuat/translate/{pid}", params={"text": LINES[0]})
        assert started.wait(2)
        path = f"/api/projects/{pid}/entries/{entry.id}"
        assert client.patch(path, json={"translation": "跟紧白鸦。"}).is_success
        release.set()
    assert result.result().text == "跟紧白鸦。"
    assert client.get(f"/api/projects/{pid}/entries?status=done").json()["total"] == 1
    assert not client.patch(path, json={"translation": ""}).json()["entry"]["locked"]


def test_stale_project_does_not_fall_through(live):
    client, svc, pid, _ = live
    assert client.get("/xuat/translate/deleted", params={"text": "Play"}).text == "Play"
    assert not svc.project_store(pid).get_by_original("Play")


def test_stop_roles_is_reversible(live):
    client, svc, _, _ = live
    assert client.post("/api/runtime/stop", json={"role": "all"}).is_success
    assert not svc.runtime._stop_reaper.is_set()


def test_uninstall_preserves_unowned_files(tmp_path):
    folder = tmp_path / "BepInEx/Translation"
    folder.mkdir(parents=True)
    player = folder / "player.txt"
    player.write_text("mine")
    assert uninstall_hook(tmp_path, None) == 0
    assert player.is_file()
    uninstall_hook(tmp_path, {"files": ["BepInEx/Translation/player.txt"], "created_files": []})
    assert player.read_text() == "mine"

def test_live_deadline_bounds_queue_and_shields_leader(live, monkeypatch):
    import ul10n.server.live as dispatch
    from ul10n.engine.llm_client import LLMClient
    client, svc, pid, model = live
    monkeypatch.setattr(dispatch, "LIVE_TIMEOUT", .15)
    line = "Wait by the shore."
    release = Event()
    calls = []

    def chat(*args, **kwargs):
        calls.append(1)
        release.wait(1)
        return SimpleNamespace(content="在岸边等候。")

    model.chat = chat
    url = f"/xuat/translate/{pid}"
    try:
        assert client.get(url, params={"text": line}).text == line
        assert client.get(url, params={"text": line}).text == line
    finally:
        release.set()
    assert len(calls) == 1
    for _ in range(100):
        if svc.get_cached_entry(pid, line):
            break
        time.sleep(.01)
    assert client.get(url, params={"text": line}).text == "在岸边等候。"

    pooled = LLMClient("http://127.0.0.1:1", max_concurrency=1)
    try:
        with pooled._semaphore, pooled.deadline(time.monotonic() + .03):
            with pytest.raises(TimeoutError):
                pooled.chat([])
    finally:
        pooled.close()


def test_project_refresh_and_unicode(live):
    client, svc, pid, _ = live
    svc.active_project_id = None
    assert client.get(f"/api/projects/{pid}?activate=false").is_success
    assert svc.active_project_id is None
    url = f"/xuat/translate/{pid}"
    assert client.post(url, content=b'{"texts":[null]}').status_code == 400
    assert client.post(url, content=b'{"texts":[').status_code == 400
    payload = '{"texts":["123","😀",""]}'.encode("utf-8-sig")
    assert client.post(url, content=payload).json()["translations"] == ["123", "😀", ""]
    assert client.post("/api/projects/open", json={"game_dir": " "}).status_code == 400


def test_manual_memory_has_priority(live):
    _, svc, _, _ = live
    db = svc.global_store
    db.put_memory("Keep walking.", "继续走。", source="manual")
    db.put_memory("Keep walking.", "接着走。", source="ai")
    assert db.get_memory("Keep walking.") == "继续走。"

def test_scanner_releases_files_before_return(tmp_path):
    import gc
    from ul10n.core.text_scanner import scan_unity_static_texts_detailed

    folder = tmp_path / "Sample_Data"
    folder.mkdir()
    asset = folder / "globalgamemanagers"
    asset.write_bytes(bytes(20) + b"2022.3.12f1\x00")
    gc.disable()
    try:
        scan_unity_static_texts_detailed(tmp_path)
        asset.rename(folder / "released")
    finally:
        gc.enable()
        gc.collect()

def test_cannot_clear_or_delete_while_preparing(live, monkeypatch):
    client, svc, pid, _ = live
    entered, resume = Event(), Event()
    original = svc.get_live_exclusion_matcher

    def delayed(pid):
        entered.set()
        resume.wait(3)
        return original(pid)

    monkeypatch.setattr(svc, "get_live_exclusion_matcher", delayed)
    with ThreadPoolExecutor(1) as pool:
        response = pool.submit(client.get, f"/xuat/translate/{pid}", params={"text": "Play"})
        try:
            assert entered.wait(2)
            assert client.post(f"/api/projects/{pid}/clear", json={}).status_code == 409
            assert client.delete(f"/api/projects/{pid}").status_code == 409
        finally:
            resume.set()
        assert response.result().is_success
    assert client.delete(f"/api/projects/{pid}").is_success

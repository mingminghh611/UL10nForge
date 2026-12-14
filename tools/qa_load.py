"""Measure a real HTTP round trip. Run only against the temporary QA server."""
import json
import statistics
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import sys

import httpx

qa = json.loads(Path("dist/qa.json").read_text())
results = {}
client = httpx.Client(base_url=qa["url"], trust_env=False, timeout=100)


def request(path, method="GET", **options):
    response = client.request(method, path, **options)
    response.raise_for_status()
    return response.json()


def measure(name, texts, n, expected_calls, originals=False):
    def count():
        return request(qa["origin"])["calls"]

    def run(_):
        start = time.perf_counter()
        output = request(route, "POST", json={"texts": texts})["translations"]
        ms = (time.perf_counter() - start) * 1000
        assert len(output) == len(texts)
        assert (output == texts) == originals, output
        return ms

    before = count()
    with ThreadPoolExecutor(max_workers=24) as pool:
        timings = sorted(pool.map(run, range(n)))
    calls = count() - before
    results[name] = dict(n=n, calls=calls, p50=round(statistics.median(timings), 2),
                         p95=round(timings[int(.95*n)-1], 2), max=round(max(timings), 2))
    print(name, results[name], flush=True)
    assert calls == expected_calls


try:
    pid = request("/api/projects/open", "POST", json={"game_dir": qa["game"]})["project"]["id"]
    route = f"/xuat/translate/{pid}"
    stamp = str(time.monotonic_ns()).translate(str.maketrans("0123456789", "abcdefghij"))
    if "--local" in sys.argv:
        try:
            request("/api/settings", "PUT", json={"translate_role": {"mode": "local"}, "hardware_mode": "auto"})
            rt = request("/api/runtime/start", "POST", json={"role": "translate"})["runtime"]
            print(rt["roles"]["translate"], flush=True)
            for text in [
                "The wind carries a distant whisper.", "港に戻りましょう。", "작은 배가 보입니다.", "Откройте ворота.",
                "Daylight, after all, seems safe. And yet…",
                "When the streets are bustling, when life goes on around you. What terrors might lurk in plain sight?",
                "This… is the question our story seeks to answer.",
                "You will step into the shoes of Ethan.",
                "A diligent worker, a caring cousin, and a devoted grandson.",
                "You will follow him through the ordinary events of his life… and you would be wise to remember..",
            ]:
                start = time.perf_counter()
                rsp = client.get(route, params={"text": text})
                rsp.raise_for_status()
                results[text] = [rsp.text, round((time.perf_counter()-start)*1000, 2)]
                print(text, results[text], flush=True)
                assert rsp.text and rsp.text != text and "\n\n" not in rsp.text
            Path("dist/local.json").write_text(json.dumps(results, ensure_ascii=False), encoding="utf-8")
        finally:
            request("/api/runtime/stop", "POST", json={"role": "all"})
            request("/api/settings", "PUT", json={"translate_role": {"mode": "api"}})
    else:
        texts = ["Follow the trail to " + stamp, "Search for the ship at " + stamp]
        measure("singleflight", texts + texts, 24, 1)
        measure("cache", texts, 480, 0)
        measure("outage", ["Service outage " + stamp, "Another outage " + stamp], 24, 1, True)
        measure("recovery", ["Return to shore " + stamp], 24, 1)
        Path("dist/load.json").write_text(json.dumps(results))
finally:
    client.close()

"""Replay public synthetic prompts on two installed Ollama models, without downloading weights."""

import argparse
import hashlib
import http.client
import json
import math
import statistics
from pathlib import Path
from time import perf_counter

HERE = Path(__file__).resolve().parent
MODELS = ("qwen3.5:4b", "qwen3.5:9b")
OPTIONS = {"temperature": 0, "num_predict": 1, "num_ctx": 1024, "seed": 42}
PROMPT = json.loads((HERE / "mlx/metrics.json").read_text(encoding="utf-8"))["prompt"]
LABEL = {"A": "research", "B": "chat"}


def api(path, body=None):
    conn = http.client.HTTPConnection("127.0.0.1", 11434, timeout=90)
    try:
        if body is None:
            conn.request("GET", path)
        else:
            conn.request("POST", path, json.dumps(body), {"Content-Type": "application/json"})
        response = conn.getresponse()
        if response.status != 200:
            raise RuntimeError(f"Ollama returned {response.status}")
        return json.load(response)
    finally:
        conn.close()


def query(model, text):
    messages = [{"role": "system", "content": PROMPT}, {"role": "user", "content": text}]
    start = perf_counter()
    answer = api("/api/chat", dict(model=model, messages=messages, think=False, stream=False,
                                   options=OPTIONS, keep_alive="30s"))
    if not answer["done"] or answer["model"] != model:
        raise ValueError("Unexpected Ollama response")
    token = answer["message"]["content"].strip()
    return LABEL.get(token, "invalid"), round((perf_counter() - start) * 1000, 2)


def summary(rows):
    latencies = sorted(r["ms"] for r in rows)
    return {
        "correct": sum(r["label"] == r["predicted"] for r in rows),
        "invalid": sum(r["predicted"] == "invalid" for r in rows),
        "missed": sum(r["label"] == "research" and r["predicted"] == "chat" for r in rows),
        "unnecessary": sum(r["label"] == "chat" and r["predicted"] == "research" for r in rows),
        "median_ms": statistics.median(latencies),
        "p95_ms": latencies[math.ceil(len(rows) * 0.95) - 1],
    }


def run(capture):
    receipt = HERE / "ollama-results.json"
    report = {} if capture else json.loads(receipt.read_text(encoding="utf-8"))
    if capture:
        installed = {m["name"]: m["digest"] for m in api("/api/tags")["models"]}
        report = {"version": api("/api/version")["version"], "models": {}}
    for model in MODELS:
        if capture:
            if model not in installed:
                raise ValueError(f"Install {model} first")
            report["models"][model] = {"digest": installed[model]}
            query(model, "请回顾昨天的培训内容。")  # Exclude model loading.
        for split in ("test", "audit"):
            path = HERE / "data" / (split + ".jsonl")
            data = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]
            predictions = []
            if capture:
                for row in data:
                    pred, ms = query(model, row["text"])
                    predictions.append(dict(id=row["id"], label=row["label"], predicted=pred, ms=ms))
            else:
                predictions = report["models"][model][split]["rows"]
                for row, pred in zip(data, predictions, strict=True):
                    if (row["id"], row["label"]) != (pred["id"], pred["label"]) or pred["predicted"] not in ("research", "chat", "invalid"):
                        raise ValueError("Unexpected label or case ID")
                    if not math.isfinite(pred["ms"]) or pred["ms"] < 0:
                        raise ValueError("Invalid request duration")
            result = {"sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
                      "summary": summary(predictions), "rows": predictions}
            if capture:
                report["models"][model][split] = result
            elif result != report["models"][model][split]:
                raise ValueError("Stale data or inconsistent metrics")
            print(model, split, result["summary"], flush=True)
        if capture:
            api("/api/generate", {"model": model, "keep_alive": 0, "stream": False})
    settings = {"options": OPTIONS, "prompt": PROMPT, "think": False}
    if capture:
        report["settings"] = settings
        receipt.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    elif report["settings"] != settings or set(report["models"]) != set(MODELS):
        raise ValueError("Changed settings or models")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--capture", action="store_true", help="Run both local models and replace the report")
    run(parser.parse_args().capture)

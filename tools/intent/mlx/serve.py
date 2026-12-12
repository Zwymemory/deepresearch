"""Serve the local MLX research intent score on POST http://127.0.0.1:8897/intent."""

import argparse
import json
import math
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

from weights import BASE, MODEL, REV, ROOT, SHA256, digest, verify

ADDRESS = ("127.0.0.1", 8897)
MODEL_NAME = "qwen3.5-4b-lora"
MAX_BODY = 16384


def verify_adapter(adapter, data, expected_config, prompt):
    report = json.loads((adapter / "metrics.json").read_text())
    config = json.loads((adapter / "adapter_config.json").read_text())
    if (
        report["model"] != MODEL
        or report["revision"] != REV
        or report["weights_sha256"] != SHA256["model.safetensors"]
        or report["adapter_sha256"] != digest(adapter / "adapters.safetensors")
        or report["adapter"] != expected_config
        or config != expected_config
        or report["prompt"] != prompt
        or report["choices"] != {"A": "research", "B": "chat"}
        or report["data_sha256"]
        != {split: digest(data / f"{split}.jsonl") for split in ("train", "dev", "test")}
    ):
        raise ValueError("Adapter, model, data or prompt mismatch")


def load_classifier(adapter):
    from experiment import ADAPTER, DATA, SYSTEM, choices, load, mx, project, tokenize

    verify()
    verify_adapter(adapter, DATA, ADAPTER, SYSTEM)
    model, tokenizer = load(str(BASE), adapter_path=str(adapter))
    options = choices(tokenizer)

    def classify(text):
        ids = tokenize(tokenizer, text)
        # Use the same scoring rule as experiment.py. Accept all 512 code points, without
        # silently truncating to the short synthetic training examples' token limit.
        output = model.model(mx.array([ids]))
        logits = project(model, output, mx.array([len(ids) - 1]), options)
        return mx.softmax(logits, axis=-1)[0, 0].item()

    return classify


def unique_fields(pairs):
    fields = dict(pairs)
    if len(fields) != len(pairs):
        raise ValueError("Duplicate field")
    return fields


def parse_request(body):
    obj = json.loads(body.decode("utf-8"), object_pairs_hook=unique_fields)
    if not isinstance(obj, dict) or set(obj) != {"text"}:
        raise ValueError("Expected text only")
    text = obj["text"]
    if not isinstance(text, str) or not text.strip() or len(text) > 512:
        raise ValueError("Invalid input")
    text.encode("utf-8")  # Reject isolated surrogate escapes before tokenization.
    return text


class Handler(BaseHTTPRequestHandler):
    timeout = 5

    def log_message(self, *_):
        pass  # Do not log local queries, URLs or client identities.

    def respond(self, status, payload):
        body = json.dumps(payload, allow_nan=False).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def send_error(self, code, message=None, explain=None):
        self.respond(code, {"error": "request_rejected"})

    def do_POST(self):
        if self.path != "/intent":
            return self.send_error(404)
        if self.headers.get_content_type() != "application/json":
            return self.send_error(415)
        lengths = self.headers.get_all("Content-Length", [])
        if "Transfer-Encoding" in self.headers or len(lengths) != 1:
            return self.send_error(400)
        if not lengths[0].isascii() or not lengths[0].isdigit() or len(lengths[0]) > 5:
            return self.send_error(400)
        size = int(lengths[0])
        if size > MAX_BODY:
            return self.send_error(413)
        try:
            body = self.rfile.read(size)
            if len(body) != size:
                return self.send_error(400)
            text = parse_request(body)
        except (ValueError, RecursionError, OSError):
            return self.send_error(400)
        try:
            score = self.server.classify(text)
            if not math.isfinite(score) or not 0 <= score <= 1:
                raise ValueError("Invalid score")
        except Exception:
            return self.respond(503, {"error": "unavailable"})
        self.respond(200, {"probability": score, "model": MODEL_NAME})


class IntentServer(HTTPServer):
    def handle_error(self, request, client_address):
        # Never write request-scoped exceptions or client addresses to a log.
        print("Intent request failed", flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--adapter",
        type=Path,
        default=ROOT / "adapter",
        help="Directory containing adapter weights, config and metrics.json",
    )
    args = parser.parse_args()
    classifier = load_classifier(args.adapter)
    with IntentServer(ADDRESS, Handler) as server:
        server.classify = classifier
        print("Ready on http://127.0.0.1:8897/intent", flush=True)
        server.serve_forever()


if __name__ == "__main__":
    main()

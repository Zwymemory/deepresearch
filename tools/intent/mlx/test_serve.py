"""No network, MLX installation or model download required."""

import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock

from serve import Handler, parse_request, verify_adapter
from weights import MODEL, REV, SHA256, digest


class ContractTests(unittest.TestCase):
    def test_only_one_nonempty_text_field_up_to_512_code_points(self):
        text = "📚" * 512
        self.assertEqual(parse_request(json.dumps({"text": text}).encode()), text)
        for invalid in (
            b'{"text": ""}',
            b'{"text":" ","text":"ok"}',
            b'{"text":123}',
            b'{"text":"ok","extra":true}',
            b'{"text":"\\ud800"}',
            b'{"text":"\xff"}',
            b"[]",
            json.dumps({"text": text + "x"}).encode(),
        ):
            with self.subTest(length=len(invalid)), self.assertRaises(ValueError):
                parse_request(invalid)

    def test_adapter_cannot_silently_switch_model_prompt_or_training_data(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            config = {"num_layers": 1}
            (root / "adapter_config.json").write_text(json.dumps(config))
            weights = root / "adapters.safetensors"
            weights.write_bytes(b"synthetic adapter")
            files = {}
            for name in ("train", "dev", "test"):
                path = root / f"{name}.jsonl"
                path.write_text(name)
                files[name] = digest(path)
            receipt = {
                "model": MODEL,
                "revision": REV,
                "weights_sha256": SHA256["model.safetensors"],
                "adapter_sha256": digest(weights),
                "adapter": config,
                "prompt": "fixture",
                "choices": {"A": "research", "B": "chat"},
                "data_sha256": files,
            }
            (root / "metrics.json").write_text(json.dumps(receipt))
            verify_adapter(root, root, config, "fixture")
            with self.assertRaises(ValueError):
                verify_adapter(root, root, config, "new prompt")
            for name in ("train.jsonl", "adapters.safetensors", "adapter_config.json"):
                path = root / name
                original = path.read_bytes()
                path.write_bytes(b"{}")
                with self.subTest(name=name), self.assertRaises(ValueError):
                    verify_adapter(root, root, config, "fixture")
                path.write_bytes(original)
            (root / "metrics.json").write_text(json.dumps({**receipt, "revision": "changed"}))
            with self.assertRaises(ValueError):
                verify_adapter(root, root, config, "fixture")

    def test_http_contract_without_a_model_or_listener(self):
        def post(payload, classifier, *, path="/intent", media="application/json"):
            headers = (
                f"POST {path} HTTP/1.1\r\nHost: localhost\r\n"
                f"Content-Type: {media}\r\nContent-Length: {len(payload)}\r\n\r\n"
            )
            connection = Mock()
            connection.makefile.return_value = io.BytesIO(headers.encode() + payload)
            response = io.BytesIO()
            connection.sendall.side_effect = response.write
            Handler(connection, ("127.0.0.1", 0), Mock(classify=classifier))
            head, body = response.getvalue().split(b"\r\n\r\n", 1)
            return int(head.split()[1]), json.loads(body)

        scorer = Mock(return_value=0.375)
        valid = b'{"text":"synthetic"}'
        self.assertEqual(
            post(valid, scorer),
            (200, {"probability": 0.375, "model": "qwen3.5-4b-lora"}),
        )
        self.assertEqual(post(valid, scorer, path="/")[0], 404)
        self.assertEqual(post(valid, scorer, media="text/plain")[0], 415)
        self.assertEqual(post(b"x" * 16385, scorer)[0], 413)
        self.assertEqual(post(b'{"text":null}', scorer)[0], 400)
        scorer.assert_called_once_with("synthetic")
        for bad_score in (float("nan"), -1, 1.01, RuntimeError("hidden model details")):
            scorer.side_effect = [bad_score]
            self.assertEqual(post(valid, scorer), (503, {"error": "unavailable"}))

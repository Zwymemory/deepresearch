"""Fetch the pinned MLX model only when explicitly requested, then verify every file."""

import argparse
import hashlib
import re
import subprocess
from pathlib import Path

ROOT = Path.home() / "Library/Caches/deepresearch-intent"
MODEL = "mlx-community/Qwen3.5-4B-MLX-4bit"
REV = "32f3e8ecf65426fc3306969496342d504bfa13f3"
BASE = ROOT / f"model-{REV}"
FILES = {
    "chat_template.jinja",
    "config.json",
    "model.safetensors",
    "model.safetensors.index.json",
    "tokenizer.json",
    "tokenizer_config.json",
    "vocab.json",
}


def read_checksums(path):
    checksums = {}
    for line in path.read_text().splitlines():
        checksum, name = line.split()
        if name not in FILES or name in checksums or not re.fullmatch("[a-f0-9]{64}", checksum):
            raise ValueError("Invalid model manifest")
        checksums[name] = checksum
    if checksums.keys() != FILES:
        raise ValueError("Incomplete model manifest")
    return checksums


SHA256 = read_checksums(Path(__file__).with_name("checksums.sha256"))


def digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def verify(download=False):
    for name, expected in SHA256.items():
        path = BASE / name
        if not path.exists() and download:
            BASE.mkdir(parents=True, exist_ok=True)
            temp = BASE / (name + ".part")
            subprocess.run(
                [
                    "curl",
                    "--fail",
                    "--location",
                    "--retry",
                    "3",
                    "--continue-at",
                    "-",
                    "--output",
                    str(temp),
                    f"https://huggingface.co/{MODEL}/resolve/{REV}/{name}",
                ],
                check=True,
            )
            if digest(temp) != expected:
                raise ValueError(f"Unexpected SHA-256 for {temp}")
            temp.replace(path)
        elif not path.exists():
            raise FileNotFoundError("Run weights.py --download first")
        elif digest(path) != expected:
            raise ValueError(f"Unexpected SHA-256 for {path}")
    if set(BASE.glob("model*.safetensors")) != {BASE / "model.safetensors"}:
        raise ValueError("Unexpected model shard")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--download", action="store_true")
    verify(parser.parse_args().download)
    print(f"Verified {len(SHA256)} files for {MODEL} @ {REV}")

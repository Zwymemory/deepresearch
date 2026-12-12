"""Run the frozen A/B models on all 40 cases, including those bypassed by Java."""

import argparse
import json
from pathlib import Path

from verify import HERE, read_rows, verify_predictions
from weights import BASE, ROOT, digest, verify


def compare(adapter: Path, capture: bool):
    data = HERE.parent / "data/audit.jsonl"
    output = HERE / "audit-models.json"
    rows = read_rows(data)
    metadata = {"setSha256": digest(data)}
    if capture:
        from experiment import ADAPTER, DATA, SYSTEM, classify, load, metrics, predictions, write_json
        from serve import verify_adapter

        verify()
        verify_adapter(adapter, DATA, ADAPTER, SYSTEM)
        results = [{"id": row["id"], "gold": row["label"]} for row in rows]
        metadata["adapterSha256"] = digest(adapter / "adapters.safetensors")
        for key, path in (("base", None), ("lora", str(adapter))):
            model, tokenizer = load(str(BASE), adapter_path=path)
            scores = classify(model, tokenizer, rows)
            metadata[key] = metrics(scores, rows)
            for row, prediction in zip(results, predictions(scores), strict=True):
                row[key] = prediction
            del model
        write_json(output, dict(metadata, rows=results))
    report = json.loads(output.read_text(encoding="utf-8"))
    if metadata["setSha256"] != report["setSha256"]:
        raise ValueError("Evaluation set changed")
    if not capture:
        training = json.loads((HERE / "metrics.json").read_text(encoding="utf-8"))
        if report["adapterSha256"] != training["adapter_sha256"]:
            raise ValueError("Unexpected adapter")
    verify_predictions(rows, report["rows"], report)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--capture", action="store_true", help="Replace the local audit-models.json")
    parser.add_argument("--adapter", type=Path, default=ROOT / "adapter")
    args = parser.parse_args()
    compare(args.adapter, args.capture)

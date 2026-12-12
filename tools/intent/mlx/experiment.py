"""Train a Qwen LoRA binary router and compare it with the same frozen backbone."""

import argparse
import json
import math
import os
import platform
from importlib.metadata import version
from pathlib import Path
from time import perf_counter

os.environ["HF_HUB_OFFLINE"] = "1"
os.environ["TRANSFORMERS_OFFLINE"] = "1"

import mlx.core as mx
import mlx.nn as nn
import mlx.optimizers as optim
import numpy as np
from mlx.utils import tree_flatten
from mlx_lm import load
from mlx_lm.tuner.utils import linear_to_lora_layers
from weights import BASE, MODEL, REV, ROOT, SHA256, digest, verify

DATA = Path(__file__).resolve().parents[1] / "data"
LABELS = ("research", "chat")
SYSTEM = (
    "判断用户当前的请求。只回答 A 或 B。"
    "A 表示需要查网页、检索知识库、核实最新信息或启动研究。"
    "B 表示普通对话、回忆历史、仅用已有内容回答或解释概念。"
    "注意区分引用、否定和实际请求。"
)
SEED, EPOCHS, BATCH, LR = 42, 6, 4, 0.0002
ADAPTER = {
    "fine_tune_type": "lora",
    "num_layers": 1,
    "lora_parameters": {
        "rank": 8,
        "scale": 4.0,
        "dropout": 0.0,
        "keys": ["self_attn.q_proj", "self_attn.v_proj", "self_attn.o_proj", "mlp.down_proj"],
    },
}


def write_json(path, obj):
    path.write_text(json.dumps(obj, indent=2, ensure_ascii=False, allow_nan=False) + "\n")


def dataset():
    splits, hashes = {}, {}
    seen = {"id": set(), "text": set(), "group": set()}
    for name in ("train", "dev", "test"):
        path = DATA / f"{name}.jsonl"
        hashes[name] = digest(path)
        rows = [json.loads(line) for line in path.read_text().splitlines()]
        if {r["label"] for r in rows} != set(LABELS):
            raise ValueError(f"Unexpected labels in {name}")
        for key in seen:
            values = {r[key].strip() for r in rows}
            if "" in values or values & seen[key] or (key != "group" and len(values) != len(rows)):
                raise ValueError(f"Empty, duplicate or overlapping {key} in {name}")
            seen[key].update(values)
        splits[name] = rows
    return splits, hashes


def tokenize(tokenizer, text):
    return tokenizer.apply_chat_template(
        [{"role": "system", "content": SYSTEM}, {"role": "user", "content": text}],
        add_generation_prompt=True,
        enable_thinking=False,
    )


def batch_tokens(tokenizer, rows):
    ids = [tokenize(tokenizer, row["text"]) for row in rows]
    width = max(map(len, ids))
    if width > 256:
        raise ValueError("Intent exceeds the experiment's 256-token limit")
    # Only the logit at the last real token matters. Causal attention cannot see right padding.
    inputs = [seq + [tokenizer.pad_token_id] * (width - len(seq)) for seq in ids]
    return mx.array(inputs), mx.array([len(seq) - 1 for seq in ids])


def choices(tokenizer):
    tokens = [tokenizer.encode(t, add_special_tokens=False) for t in ("A", "B")]
    if any(len(t) != 1 for t in tokens) or tokens[0] == tokens[1]:
        raise ValueError("Expected distinct single-token choices")
    return mx.array([t[0] for t in tokens])


def project(model, states, positions, tokens):
    # The pinned Qwen has tied output embeddings. Compute only the final position.
    final = states[mx.arange(len(positions)), positions]
    return model.model.embed_tokens.as_linear(final)[:, tokens].astype(mx.float32)


def classify(model, tokenizer, rows):
    scores = []
    for start in range(0, len(rows), BATCH):
        inputs, positions = batch_tokens(tokenizer, rows[start : start + BATCH])
        scores.extend(project(model, model.model(inputs), positions, choices(tokenizer)).tolist())
    return mx.array(scores)


def frozen_prefix(model, tokenizer, rows):
    """Cache frozen layers in memory once, without artifacts containing training inputs."""
    inputs, positions = batch_tokens(tokenizer, rows)
    chunks = []
    for start in range(0, len(rows), BATCH):
        x = model.model.embed_tokens(inputs[start : start + BATCH])
        for layer in model.layers[:-1]:
            x = layer(x, mask=None if layer.is_linear else "causal")
        mx.eval(x)
        chunks.append(x)
        if start % 32 == 0:
            print("Cached prefix", start + len(x), "/", len(rows))
    return mx.concatenate(chunks), positions, targets(rows)


def tail_scores(model, features, positions, tokens):
    hidden = model.layers[-1](features, mask="causal")
    return project(model, model.model.norm(hidden), positions, tokens)


def targets(rows):
    return mx.array([LABELS.index(row["label"]) for row in rows])


def metrics(scores, rows):
    truth = targets(rows)
    loss = nn.losses.cross_entropy(scores, truth, reduction="mean").item()
    if not math.isfinite(loss):
        raise ArithmeticError("Invalid evaluation loss")
    matrix = [[0, 0], [0, 0]]
    for gold, pred in zip(truth.tolist(), scores.argmax(axis=1).tolist(), strict=True):
        matrix[gold][pred] += 1
    (tp, fn), (fp, tn) = matrix
    return {
        "n": len(rows),
        "accuracy": round((tp + tn) / len(rows), 6),
        "research_precision": round(tp / max(1, tp + fp), 6),
        "research_recall": round(tp / (tp + fn), 6),
        "macro_f1": round(sum(k / (2 * k + fp + fn) for k in (tp, tn)), 6),
        "matrix": matrix,
        "cross_entropy": round(loss, 6),
    }


def train(model, tokenizer, splits, out):
    train_rows, dev_rows = splits["train"], splits["dev"]
    tokens = choices(tokenizer)
    rng = np.random.default_rng(SEED)
    model.freeze()
    if len(model.layers) != 32 or model.layers[-1].is_linear:
        raise ValueError("Unexpected decoder layout")
    x, positions, y = frozen_prefix(model, tokenizer, train_rows)
    dx, dp, _ = frozen_prefix(model, tokenizer, dev_rows)
    mx.eval(x, positions, y, dx, dp)
    # The cache must give the same A/B logits as the complete decoder.
    check, ends = batch_tokens(tokenizer, train_rows)
    reference = project(model, model.model(check[:BATCH]), ends[:BATCH], tokens)
    replay = tail_scores(model, x[:BATCH], positions[:BATCH], tokens)
    if not mx.allclose(reference, replay).item():
        raise ArithmeticError("Cached logits differ from the full decoder")
    mx.random.seed(SEED)
    linear_to_lora_layers(model, ADAPTER["num_layers"], ADAPTER["lora_parameters"])
    trainable = dict(tree_flatten(model.trainable_parameters()))
    if len(trainable) != 8 or not all(k.endswith((".lora_a", ".lora_b")) for k in trainable):
        raise ValueError("Unexpected trainable parameters")
    count = sum(p.size for p in trainable.values())
    print("Trainable parameters", count)
    write_json(out / "adapter_config.json", ADAPTER)

    def loss_fn(net, inputs, ends, labels):
        logits = tail_scores(net, inputs, ends, tokens)
        return nn.losses.cross_entropy(logits, labels, reduction="mean")

    optimizer = optim.Adam(learning_rate=LR)
    value_grad = nn.value_and_grad(model, loss_fn)
    history = []
    best_loss = math.inf
    start = perf_counter()
    for epoch in range(1, EPOCHS + 1):
        order = rng.permutation(len(train_rows))
        total = 0.0
        for i in range(0, len(order), BATCH):
            idx = mx.array(order[i : i + BATCH].astype(np.int32))
            loss, grads = value_grad(model, x[idx], positions[idx], y[idx])
            clipped, _ = optim.clip_grad_norm(grads, max_norm=1.0)
            optimizer.update(model, clipped)
            mx.eval(model.trainable_parameters(), optimizer.state, loss)
            total += len(idx) * loss.item()
        scores = mx.concatenate(
            [
                tail_scores(model, dx[i : i + BATCH], dp[i : i + BATCH], tokens)
                for i in range(0, len(dev_rows), BATCH)
            ]
        )
        dev = metrics(scores, dev_rows)
        history.append({"epoch": epoch, "train_loss": round(total / len(order), 6), "dev": dev})
        print(history[-1])
        if dev["cross_entropy"] < best_loss:
            best_loss = dev["cross_entropy"]
            best_epoch = epoch
            mx.save_safetensors(
                str(out / "adapters.safetensors"), dict(tree_flatten(model.trainable_parameters()))
            )
    return {
        "trainable_parameters": count,
        "selected_epoch": best_epoch,
        "epochs": history,
        "optimizer_and_dev_seconds": round(perf_counter() - start, 3),
    }


def predictions(scores):
    result = []
    for logits, probabilities in zip(
        scores.tolist(), mx.softmax(scores, axis=-1).tolist(), strict=True
    ):
        result.append(
            {
                "label": LABELS[int(logits[1] > logits[0])],
                "logits": dict(zip(LABELS, logits, strict=True)),
                "scores": dict(zip(LABELS, probabilities, strict=True)),
            }
        )
    return result


def run(out):
    verify()
    splits, hashes = dataset()
    out.mkdir(parents=True, exist_ok=False)
    model, tokenizer = load(str(BASE))
    print("Loaded", MODEL, "on", mx.default_device())
    start = perf_counter()
    training = train(model, tokenizer, splits, out)
    training["training_seconds_including_prefix"] = round(perf_counter() - start, 3)
    del model, tokenizer
    mx.clear_cache()
    # Both held-out scores are computed after selection, with fresh model loads.
    evaluations = {}
    rows = [{"id": r["id"], "gold": r["label"]} for r in splits["test"]]
    for name, adapter in (("base", None), ("lora", str(out))):
        model, tokenizer = load(str(BASE), adapter_path=adapter)
        start = perf_counter()
        scores = classify(model, tokenizer, splits["test"])
        mx.eval(scores)
        elapsed = perf_counter() - start
        evaluations[name] = metrics(scores, splits["test"])
        evaluations[name]["inference_seconds"] = round(elapsed, 3)
        for row, result in zip(rows, predictions(scores), strict=True):
            row[name] = result
        print(name, evaluations[name])
        del model, tokenizer
        mx.clear_cache()
    results_file = out / "test-predictions.jsonl"
    results_file.write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows))
    report = {
        "predictions_sha256": digest(results_file),
        "peak_mlx_bytes": mx.get_peak_memory(),
        "model": MODEL,
        "revision": REV,
        "weights_sha256": SHA256["model.safetensors"],
        "adapter_sha256": digest(out / "adapters.safetensors"),
        "python": platform.python_version(),
        "versions": {
            k: version(k) for k in ("mlx", "mlx-lm", "mlx-metal", "transformers", "numpy")
        },
        "data_sha256": hashes,
        "counts": {k: len(v) for k, v in splits.items()},
        "prompt": SYSTEM,
        "choices": {"A": LABELS[0], "B": LABELS[1]},
        "matrix_order": "rows=truth, columns=prediction; research, chat",
        "seed": SEED,
        "batch_size": BATCH,
        "adam_learning_rate": LR,
        "clip_grad_norm": 1.0,
        "adapter": ADAPTER,
        "selection": "minimum dev cross_entropy",
        **training,
        "test": evaluations,
    }
    write_json(out / "metrics.json", report)
    print("Completed", out)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, default=ROOT / "adapter")
    run(parser.parse_args().out)

"""对比本机 Ollama 小模型的翻译延迟与显存占用。

用法：
    python scripts/bench_model.py qwen2.5:1.5b qwen2.5:3b
"""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
import time
from pathlib import Path

import requests

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from gamesub.config import AppConfig  # noqa: E402
from gamesub.translator import OllamaTranslator  # noqa: E402

LINES = [
    "Hey, you finally made it. I was starting to think you'd bailed on me.",
    "The gate's locked. We'll have to find another way around.",
    "Stay close and keep your head down. This place is crawling with guards.",
    "You've got to be kidding me. That thing is huge!",
    "Take this. It's not much, but it might save your life out there.",
    "We're out of time. Move! Now!",
    "Press [E] to pick up the item.",
    "Quest updated: Find the missing caravan.",
    "It's a piece of cake. Don't sweat it.",
    "The enemy has breached the eastern wall! All units, fall back to the citadel!",
    "Hold the line! Reinforcements are on their way!",
    "Wait... you're telling me the princess is in another castle?",
]


def ollama_ps() -> str:
    try:
        result = subprocess.run(["ollama", "ps"], capture_output=True, text=True, timeout=15)
        return result.stdout.strip()
    except Exception:  # noqa: BLE001
        return ""


def bench(model: str, num_gpu: int, num_ctx: int, url: str) -> None:
    cfg = AppConfig(model=model, ollama_url=url, num_gpu=num_gpu, num_ctx=num_ctx)
    translator = OllamaTranslator(cfg)
    started = time.perf_counter()
    translator.warmup()
    warmup = time.perf_counter() - started
    print(f"\n=== {model}  (num_gpu={num_gpu}, num_ctx={num_ctx}) ===")
    print(f"warmup: {warmup:.2f}s")
    times: list[float] = []
    for line in LINES:
        started = time.perf_counter()
        try:
            out = translator.translate(line)
        except Exception as exc:  # noqa: BLE001
            print(f"  FAIL {line[:40]!r}: {exc}")
            continue
        elapsed = (time.perf_counter() - started) * 1000.0
        times.append(elapsed)
        print(f"  {elapsed:6.0f} ms | {line[:52]:52s} => {out}")
    if times:
        times_sorted = sorted(times)
        avg = sum(times) / len(times)
        p95 = times_sorted[min(len(times_sorted) - 1, int(len(times_sorted) * 0.95))]
        print(f"avg {avg:.0f} ms · p95 {p95:.0f} ms · n={len(times)}")
    ps = ollama_ps()
    if ps:
        print(ps)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("models", nargs="*", default=["qwen2.5:1.5b"])
    parser.add_argument("--url", default="http://127.0.0.1:11434")
    parser.add_argument("--num-gpu", type=int, default=-1)
    parser.add_argument("--num-ctx", type=int, default=1024)
    args = parser.parse_args()
    try:
        requests.get(f"{args.url.rstrip('/')}/api/tags", timeout=3).raise_for_status()
    except Exception as exc:  # noqa: BLE001
        print(f"无法连接 Ollama：{exc}")
        return 1
    for model in args.models:
        bench(model, args.num_gpu, args.num_ctx, args.url)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

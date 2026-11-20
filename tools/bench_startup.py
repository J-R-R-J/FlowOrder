"""启动耗时基准：主进程到 /api/nodes 可用的时间。

用法：python tools/bench_startup.py [--runs 3]
数据目录固定在工作区 .testdata/startup，避免写用户 AppData。
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / ".testdata" / "startup"
PORT = 34123


def once(index: int) -> dict[str, float]:
    DATA.mkdir(parents=True, exist_ok=True)
    command = [
        sys.executable,
        "-u",
        str(ROOT / "main.py"),
        "--no-window",
        "--port",
        str(PORT),
        "--data-dir",
        str(DATA),
    ]
    started = time.perf_counter()
    process = subprocess.Popen(
        command,
        cwd=str(ROOT),
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    try:
        deadline = time.time() + 30
        first_ready = 0.0
        while time.time() < deadline:
            line = process.stdout.readline()
            if not line:
                if process.poll() is not None:
                    break
                continue
            if "地址：" in line:
                first_ready = time.perf_counter() - started
                break
        if not first_ready:
            raise RuntimeError(f"启动失败（run {index}）")
        api_started = time.perf_counter()
        with urllib.request.urlopen(f"http://127.0.0.1:{PORT}/api/nodes", timeout=10) as response:
            payload = json.load(response)
        api_ms = (time.perf_counter() - api_started) * 1000
        return {
            "ready_ms": round(first_ready * 1000, 1),
            "api_ms": round(api_ms, 1),
            "nodes": len(payload.get("nodes") or []),
        }
    finally:
        process.terminate()
        try:
            process.wait(timeout=10)
        except subprocess.TimeoutExpired:
            process.kill()


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--runs", type=int, default=3)
    args = parser.parse_args()
    results = []
    for index in range(args.runs):
        result = once(index)
        results.append(result)
        print(result)
    best = min(item["ready_ms"] for item in results)
    print(f"best ready: {best} ms; nodes={results[-1]['nodes']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

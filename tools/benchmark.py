from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor, as_completed
import json
import math
import time
import uuid

import httpx


def percentile(samples: list[float], ratio: float) -> float:
    ordered = sorted(samples)
    if not ordered:
        return 0.0
    index = max(0, math.ceil(len(ordered) * ratio) - 1)
    return round(ordered[index], 2)


def main() -> None:
    parser = argparse.ArgumentParser(description="CartMerge 50% 热点购物车压测")
    parser.add_argument("--url", default="http://127.0.0.1:8760")
    parser.add_argument("--requests", type=int, default=120)
    parser.add_argument("--workers", type=int, default=8)
    args = parser.parse_args()
    if args.requests < 2 or args.requests % 2 or args.workers < 1:
        parser.error("requests 须为不小于 2 的偶数，workers 至少为 1")

    base_url = args.url.rstrip("/")
    hot_count = args.requests // 2
    prefix = f"benchmark-{uuid.uuid4().hex[:12]}"
    hot_cart_id = f"{prefix}-hot"
    tasks = [
        (index, hot_cart_id if index < hot_count else f"{prefix}-{index}", index < hot_count)
        for index in range(args.requests)
    ]

    def submit(task: tuple[int, str, bool]) -> dict:
        index, cart_id, hot = task
        body = {
            "node": "A",
            "cart_id": cart_id,
            "request_id": f"{prefix}-{index}",
            "operation": {"kind": "add", "sku": "banana", "added_by": "压测脚本"},
        }
        started = time.perf_counter()
        try:
            response = httpx.post(f"{base_url}/api/operation", json=body, timeout=10)
            response.raise_for_status()
            return {"ok": True, "hot": hot, "latency_ms": (time.perf_counter() - started) * 1000}
        except (httpx.HTTPError, ValueError) as exc:
            return {"ok": False, "hot": hot, "latency_ms": (time.perf_counter() - started) * 1000,
                    "error": str(exc)}

    started = time.perf_counter()
    results = []
    with ThreadPoolExecutor(max_workers=min(args.workers, args.requests)) as executor:
        futures = [executor.submit(submit, task) for task in tasks]
        for future in as_completed(futures):
            results.append(future.result())
    elapsed = time.perf_counter() - started

    try:
        status_response = httpx.get(
            f"{base_url}/api/status", params={"cart_id": hot_cart_id}, timeout=10
        )
        status_response.raise_for_status()
        status = status_response.json()
        hot_node = next(node for node in status["nodes"] if node["node"] == "A")
        actual_hot_quantity = hot_node["cart"]["quantity"]
    except (httpx.HTTPError, KeyError, StopIteration, ValueError) as exc:
        parser.exit(2, f"热点购物车最终状态读取失败：{exc}\n")

    latencies = [result["latency_ms"] for result in results]
    successful = sum(result["ok"] for result in results)
    successful_hot = sum(result["ok"] and result["hot"] for result in results)
    output = {
        "requests": args.requests,
        "workers": min(args.workers, args.requests),
        "hot_share": 0.5,
        "hot_requests": hot_count,
        "successful": successful,
        "failed": args.requests - successful,
        "successful_hot_requests": successful_hot,
        "actual_hot_quantity": actual_hot_quantity,
        "hot_count_matches_successes": actual_hot_quantity == successful_hot,
        "elapsed_seconds": round(elapsed, 3),
        "throughput_requests_per_second": round(successful / elapsed, 2) if elapsed else 0,
        "latency_p50_ms": percentile(latencies, 0.50),
        "latency_p95_ms": percentile(latencies, 0.95),
        "errors": [result["error"] for result in results if not result["ok"]][:10],
    }
    print(json.dumps(output, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()

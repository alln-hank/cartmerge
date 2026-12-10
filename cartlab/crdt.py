from __future__ import annotations

import hashlib
import json
from typing import Any

CATALOG = {
    "banana": {"name": "香蕉", "price_cents": 500, "emoji": "🍌"},
    "yogurt": {"name": "原味酸奶", "price_cents": 800, "emoji": "🥛"},
    "bread": {"name": "全麦面包", "price_cents": 1200, "emoji": "🍞"},
    "coffee": {"name": "咖啡豆", "price_cents": 5800, "emoji": "☕"},
    "orange": {"name": "橙子", "price_cents": 700, "emoji": "🍊"},
}


def canonical(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def empty_state() -> dict:
    return {"adds": {}, "removed": [], "vv": {}, "requests": {}}


def fingerprint(operation: dict) -> str:
    return hashlib.sha256(canonical(operation).encode("utf-8")).hexdigest()


def visible_tags(state: dict, sku: str | None = None) -> list[str]:
    removed = set(state["removed"])
    return sorted(
        tag for tag, item in state["adds"].items()
        if tag not in removed and (sku is None or item["sku"] == sku)
    )


def apply(state: dict, operation: dict, request_id: str, actor: str, counter: int) -> tuple[dict, bool]:
    kind = operation.get("kind")
    sku = operation.get("sku")
    if kind not in {"add", "remove"} or sku not in CATALOG:
        raise ValueError("未知的购物车操作或商品")
    observed = sorted(set(operation.get("observed", [])))
    normalized = {"kind": kind, "sku": sku, "observed": observed}
    if kind == "add":
        normalized["added_by"] = operation.get("added_by", actor)
    digest = fingerprint(normalized)

    if request_id in state["requests"]:
        if state["requests"][request_id] != [digest]:
            raise ValueError("请求 ID 已用于不同操作")
        return state, True

    result = merge(state, empty_state())
    if kind == "add":
        if observed:
            raise ValueError("加购请求不能包含删除标记")
        tag = f"{request_id}:{digest[:16]}"
        result["adds"][tag] = {"sku": sku, "added_by": normalized["added_by"]}
    else:
        for tag in observed:
            item = result["adds"].get(tag)
            if item is None or item["sku"] != sku or tag in result["removed"]:
                raise ValueError("删除标记无效，请先重新读取购物车")
        result["removed"] = sorted(set(result["removed"]) | set(observed))

    result["vv"][actor] = max(counter, result["vv"].get(actor, 0))
    result["requests"][request_id] = [digest]
    return result, False


def merge(left: dict, right: dict) -> dict:
    adds = dict(left["adds"])
    for tag, item in right["adds"].items():
        if tag in adds and adds[tag] != item:
            raise ValueError("商品实例标记冲突")
        adds[tag] = item

    requests = {key: set(value) for key, value in left["requests"].items()}
    for key, value in right["requests"].items():
        requests.setdefault(key, set()).update(value)

    actors = left["vv"].keys() | right["vv"].keys()
    return {
        "adds": adds,
        "removed": sorted(set(left["removed"]) | set(right["removed"])),
        "vv": {actor: max(left["vv"].get(actor, 0), right["vv"].get(actor, 0)) for actor in actors},
        "requests": {key: sorted(value) for key, value in requests.items()},
    }


def view(state: dict) -> dict:
    items = []
    for sku, product in CATALOG.items():
        tags = visible_tags(state, sku)
        if tags:
            members = [state["adds"][tag]["added_by"] for tag in tags]
            items.append({"sku": sku, **product, "quantity": len(tags), "tags": tags, "members": members})
    return {
        "items": items,
        "quantity": sum(item["quantity"] for item in items),
        "total_cents": sum(item["quantity"] * item["price_cents"] for item in items),
        "vv": state["vv"],
        "tombstones": len(state["removed"]),
        "state_hash": hashlib.sha256(canonical(state).encode("utf-8")).hexdigest(),
        "raw": state,
    }


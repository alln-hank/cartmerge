from __future__ import annotations

import argparse
import asyncio
import base64
import hashlib
import json
import os
import subprocess
import sys
import time
import uuid
from urllib.parse import quote
from contextlib import asynccontextmanager
from pathlib import Path

import httpx
from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, Response
from fastapi.staticfiles import StaticFiles

ROOT = Path(__file__).resolve().parents[1]
NODE_IDS = ("A", "B", "C", "D")
NODE_PORTS = {node: 8761 + index for index, node in enumerate(NODE_IDS)}


class Lab:
    def __init__(self, data_dir: Path):
        self.data_dir = data_dir
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.processes: dict[str, subprocess.Popen] = {}
        self.blocked: set[tuple[str, str]] = set()
        self.delay_ms = 0
        self.copies = 1
        self.reorder = False
        self.manual = False
        self.drop_reply: set[str] = set()
        self.queue: list[dict] = []
        self.recent: list[dict] = []
        self.sequence = 0
        self.write_round: dict[tuple[str, str], int] = {}
        self.attempts: list[dict] = []
        self.relay_error: str | None = None
        self.cart_id = "demo"
        self.migration: dict | None = None
        self.stop_event = asyncio.Event()
        self.relay_task: asyncio.Task | None = None
        self.background_tasks: list[asyncio.Task] = []

    def url(self, node: str) -> str:
        if node not in NODE_PORTS:
            raise ValueError("未知副本")
        return f"http://127.0.0.1:{NODE_PORTS[node]}"

    async def node_call(self, node: str, path: str, body: dict | None = None, method: str | None = None):
        method = method or ("POST" if body is not None else "GET")
        async with httpx.AsyncClient(timeout=10.0) as client:
            response = await client.request(method, self.url(node) + path, json=body)
        try:
            payload = response.json()
        except ValueError:
            payload = {"detail": response.text}
        return response.status_code, payload

    async def start_node(self, node: str, joining: bool = False):
        current = self.processes.get(node)
        if current and current.poll() is None:
            return
        db_path = self.data_dir / f"node-{node}.sqlite3"
        command = [sys.executable, "-m", "cartmerge.replica", "--id", node,
                   "--port", str(NODE_PORTS[node]), "--database", str(db_path),
                   "--manager", "http://127.0.0.1:8760"]
        if joining:
            command.append("--joining")
        log = open(self.data_dir / f"node-{node}.log", "ab")
        try:
            process = subprocess.Popen(command, cwd=ROOT, stdout=log, stderr=log,
                                       creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        finally:
            log.close()
        self.processes[node] = process
        for _ in range(80):
            if process.poll() is not None:
                raise RuntimeError(f"副本 {node} 启动失败，请检查数据目录中的日志")
            try:
                code, _ = await self.node_call(node, "/health")
                if code == 200:
                    await self.node_call(node, "/sync-now", {})
                    return
            except httpx.HTTPError:
                pass
            await asyncio.sleep(0.1)
        raise RuntimeError(f"副本 {node} 启动超时")

    async def stop_node(self, node: str):
        process = self.processes.get(node)
        if process and process.poll() is None:
            process.terminate()
            try:
                await asyncio.to_thread(process.wait, 4)
            except subprocess.TimeoutExpired:
                process.kill()
                await asyncio.to_thread(process.wait, 2)
        if self.migration and self.migration.get("target") == node:
            self.migration["status"] = "interrupted"

    async def close(self):
        self.stop_event.set()
        for task in self.background_tasks:
            task.cancel()
        for node in NODE_IDS:
            await self.stop_node(node)

    async def sync_all(self):
        calls = []
        for node in "ABC":
            if await self.is_online(node):
                calls.append(self.node_call(node, "/sync-now", {}))
        if calls:
            await asyncio.gather(*calls, return_exceptions=True)

    async def is_online(self, node: str) -> bool:
        process = self.processes.get(node)
        if not process or process.poll() is not None:
            return False
        try:
            code, _ = await self.node_call(node, "/health")
            return code == 200
        except httpx.HTTPError:
            return False

    async def enqueue(self, source: str, carts: dict, reason: str = "write"):
        for target in NODE_IDS:
            if target == source or target == "D" and not await self.is_online("D"):
                continue
            if (source, target) in self.blocked:
                self._record_packet(source, target, carts, reason, "blocked", 0)
                continue
            link = (source, target)
            if reason == "repair" and any(
                packet["reason"] == "repair" and (packet["source"], packet["target"]) == link
                for packet in self.queue
            ):
                continue
            delay = self.delay_ms / 1000
            if self.reorder and reason in {"write", "retry"}:
                link = (source, target)
                self.write_round[link] = self.write_round.get(link, 0) + 1
                if self.write_round[link] % 2:
                    delay += 2
            for copy_number in range(self.copies):
                self.sequence += 1
                wait = delay + copy_number * 0.03
                packet = {"id": self.sequence, "source": source, "target": target, "reason": reason,
                          "copy": copy_number + 1, "copies": self.copies, "due": time.monotonic() + wait,
                          "created_at": time.time(), "status": "queued", "cart_ids": list(carts), "carts": carts}
                self.queue.append(packet)

    def _record_packet(self, source: str, target: str, carts: dict, reason: str, status: str, copy_number: int):
        self.sequence += 1
        self.recent.insert(0, {"id": self.sequence, "source": source, "target": target,
                               "reason": reason, "copy": copy_number, "status": status,
                               "cart_ids": list(carts)})
        del self.recent[100:]

    async def deliver_packet(self, packet: dict):
        code, result = await self.node_call(packet["target"], "/merge", {"carts": packet["carts"]})
        packet["status"] = "delivered" if code == 200 else "offline"
        packet["delivered_at"] = time.time()
        packet["changed"] = result.get("changed", []) if isinstance(result, dict) else []
        self.recent.insert(0, {key: value for key, value in packet.items() if key != "carts"})
        del self.recent[100:]

    async def relay(self):
        while not self.stop_event.is_set():
            if not self.manual:
                due_packets = [packet for packet in self.queue if packet["due"] <= time.monotonic()]
                if due_packets:
                    packet = min(due_packets, key=lambda item: (item["due"], item["id"]))
                    self.queue.remove(packet)
                    link = (packet["source"], packet["target"])
                    try:
                        if link in self.blocked:
                            packet["status"] = "blocked"
                            self.recent.insert(0, {key: value for key, value in packet.items() if key != "carts"})
                        elif await self.is_online(packet["target"]):
                            await self.deliver_packet(packet)
                        else:
                            packet["status"] = "offline"
                            self.recent.insert(0, {key: value for key, value in packet.items() if key != "carts"})
                    except httpx.HTTPError as exc:
                        packet["status"] = "failed"
                        packet["error"] = str(exc)
                        self.recent.insert(0, {key: value for key, value in packet.items() if key != "carts"})
                        self.relay_error = f"{packet['source']}→{packet['target']}: {exc}"
                    except Exception as exc:
                        packet["status"] = "failed"
                        packet["error"] = str(exc)
                        self.recent.insert(0, {key: value for key, value in packet.items() if key != "carts"})
                        self.relay_error = f"{packet['source']}→{packet['target']}: {type(exc).__name__}: {exc}"
                    del self.recent[100:]
                    continue
            await asyncio.sleep(0.03)

    def network_view(self):
        return {"blocked": [list(pair) for pair in sorted(self.blocked)], "delay_ms": self.delay_ms,
                "copies": self.copies, "reorder": self.reorder, "manual": self.manual,
                "queued": len(self.queue), "relay_error": self.relay_error}

    def migration_view(self):
        if not self.migration:
            return None
        return {key: value for key, value in self.migration.items() if key != "chunks"}


lab: Lab | None = None


@asynccontextmanager
async def lifespan(_: FastAPI):
    global lab
    data_dir = Path(os.environ.get("CARTMERGE_DATA_DIR", str(ROOT / ".cartmerge-data"))).resolve()
    lab = Lab(data_dir)
    for node in "ABC":
        await lab.start_node(node)
    lab.relay_task = asyncio.create_task(lab.relay())
    lab.background_tasks.append(lab.relay_task)
    yield
    await lab.close()


app = FastAPI(title="CartMerge 控制台", lifespan=lifespan)
app.add_middleware(CORSMiddleware, allow_origins=["http://localhost:5173", "http://127.0.0.1:5173"],
                   allow_credentials=True, allow_methods=["*"], allow_headers=["*"])


@app.get("/api/health")
def api_health():
    return {"ok": True, "service": "CartMerge"}


@app.post("/internal/transport")
async def internal_transport(body: dict):
    assert lab is not None
    await lab.enqueue(body["source"], body["carts"], body.get("reason", "write"))
    return {"accepted": True}


@app.get("/api/status")
async def api_status(cart_id: str | None = None):
    assert lab is not None
    selected_cart = cart_id or lab.cart_id

    async def read_node(node: str):
        online = await lab.is_online(node)
        if not online:
            return {"node": node, "online": False, "ready": False, "cart": None}
        try:
            code, health = await lab.node_call(node, "/health")
            _, current = await lab.node_call(node, f"/state?cart_id={selected_cart}")
            return {"node": node, "online": code == 200, "ready": health.get("ready", False),
                    "actor": health.get("actor"), **current}
        except httpx.HTTPError:
            return {"node": node, "online": False, "ready": False, "cart": None}

    nodes = await asyncio.gather(*(read_node(node) for node in NODE_IDS))
    active = [node for node in nodes if node["online"] and node["ready"]]
    return {"cart_id": selected_cart, "nodes": nodes,
            "converged": bool(active) and len({node["cart"]["state_hash"] for node in active}) == 1,
            "network": lab.network_view(), "migration": lab.migration_view()}


@app.post("/api/experiment/new")
async def api_new_experiment(body: dict | None = None):
    assert lab is not None
    if await lab.is_online("D"):
        await lab.stop_node("D")
    lab.cart_id = f"cart-{uuid.uuid4().hex[:10]}"
    lab.blocked.clear()
    lab.delay_ms, lab.copies, lab.reorder, lab.manual = 0, 1, False, False
    lab.drop_reply.clear()
    lab.queue.clear()
    lab.recent.clear()
    lab.attempts.clear()
    lab.migration = None
    for node in "ABC":
        if not await lab.is_online(node):
            await lab.start_node(node)
        await lab.node_call(node, "/clock", {"offset": 0})
    if body is None or body.get("seed", True):
        await lab.node_call("A", "/operate", {"cart_id": lab.cart_id,
            "request_id": uuid.uuid4().hex, "operation": {"kind": "add", "sku": "banana", "added_by": "家庭成员 A"}})
        await asyncio.sleep(0.1)
        await lab.sync_all()
    return {"cart_id": lab.cart_id}


@app.post("/api/operation")
async def api_operation(body: dict):
    assert lab is not None
    node = body.get("node", "A")
    cart_id = body.get("cart_id", lab.cart_id)
    attempt = {"request_id": body["request_id"], "node": node, "cart_id": cart_id,
               "started_at": time.time(), "status": "sending", "duplicate": False}
    lab.attempts.append(attempt)
    del lab.attempts[:-80]
    payload = {"cart_id": cart_id, "operation": body["operation"], "request_id": body["request_id"]}
    code, result = await lab.node_call(node, "/operate", payload)
    attempt["node_reply_at"] = time.time()
    attempt["node_committed"] = code == 200
    attempt["duplicate"] = bool(result.get("duplicate")) if isinstance(result, dict) else False
    if node in lab.drop_reply and code == 200:
        lab.drop_reply.discard(node)
        attempt["status"] = "response_lost"
        attempt["client_finished_at"] = time.time()
        raise HTTPException(status_code=504, detail={"ambiguous": True, "request_id": body["request_id"],
                                                     "message": "节点已提交，响应在途中丢失"})
    if code >= 400:
        attempt["status"] = "rejected"
        attempt["client_finished_at"] = time.time()
        raise HTTPException(status_code=code, detail=result.get("detail", result))
    attempt["status"] = "deduplicated" if attempt["duplicate"] else "acknowledged"
    attempt["client_finished_at"] = time.time()
    return result


@app.post("/api/network")
async def api_network(body: dict):
    assert lab is not None
    if body.get("heal"):
        lab.blocked.clear()
        lab.delay_ms, lab.copies, lab.reorder, lab.manual = 0, 1, False, False
        lab.queue.clear()
        await lab.sync_all()
    if "isolate" in body:
        node = body["isolate"]
        if node not in NODE_IDS:
            raise HTTPException(status_code=400, detail="未知副本")
        lab.blocked.update((source, target) for source in NODE_IDS for target in NODE_IDS
                           if source != target and node in {source, target})
    if "reconnect" in body:
        node = body["reconnect"]
        lab.blocked = {pair for pair in lab.blocked if node not in pair}
        await lab.sync_all()
    if "link" in body:
        link = body["link"]
        pairs = [(link["source"], link["target"])]
        if link.get("both"):
            pairs.append((link["target"], link["source"]))
        for pair in pairs:
            if link.get("open"):
                lab.blocked.discard(tuple(pair))
            else:
                lab.blocked.add(tuple(pair))
    if "delay_ms" in body:
        lab.delay_ms = max(0, min(120000, int(body["delay_ms"])))
    if "copies" in body:
        lab.copies = max(1, min(3, int(body["copies"])))
    if "reorder" in body:
        lab.reorder = bool(body["reorder"])
        lab.write_round.clear()
    if "manual" in body:
        lab.manual = bool(body["manual"])
    return lab.network_view()


@app.get("/api/dispatch")
def api_dispatch():
    assert lab is not None
    return {"pending": [{key: value for key, value in packet.items() if key != "carts"} for packet in lab.queue],
            "recent": lab.recent[:30], "network": lab.network_view()}


@app.get("/api/operations")
def api_operations():
    assert lab is not None
    return {"attempts": list(reversed(lab.attempts[-80:]))}


@app.post("/api/dispatch/packet")
async def api_packet(body: dict):
    assert lab is not None
    packet = next((item for item in lab.queue if item["id"] == body["id"]), None)
    if packet is None:
        raise HTTPException(status_code=404, detail="消息不在待投递队列")
    action = body.get("action")
    if action == "drop":
        lab.queue.remove(packet)
        packet["status"] = "dropped"
        lab.recent.insert(0, {key: value for key, value in packet.items() if key != "carts"})
    elif action == "delay":
        packet["due"] = time.monotonic() + max(0, body.get("delay_ms", 0)) / 1000
    elif action == "duplicate":
        duplicate = dict(packet, id=lab.sequence + 1, copy=1, copies=1, due=time.monotonic())
        lab.sequence += 1
        lab.queue.append(duplicate)
    elif action == "deliver":
        lab.queue.remove(packet)
        await lab.deliver_packet(packet)
    else:
        raise HTTPException(status_code=400, detail="未知的消息操作")
    return {"ok": True, "action": action}


@app.post("/api/node")
async def api_node(body: dict):
    assert lab is not None
    node, action = body["node"], body["action"]
    if action == "stop":
        await lab.stop_node(node)
    elif action == "start":
        await lab.start_node(node, joining=bool(body.get("joining", node == "D")))
    else:
        raise HTTPException(status_code=400, detail="未知副本操作")
    return {"ok": True}


@app.post("/api/fault/reply")
def api_drop_reply(body: dict):
    assert lab is not None
    node = body["node"]
    if body.get("enabled", True):
        lab.drop_reply.add(node)
    else:
        lab.drop_reply.discard(node)
    return {"enabled": node in lab.drop_reply}


@app.post("/api/fault/clock")
async def api_clock(body: dict):
    assert lab is not None
    code, result = await lab.node_call(body["node"], "/clock", {"offset": body["offset"]})
    if code >= 400:
        raise HTTPException(status_code=code, detail=result)
    return result


@app.post("/api/cas")
async def api_cas(body: dict):
    assert lab is not None
    code, result = await lab.node_call(body.get("node", "A"), "/cas", body)
    if code >= 400:
        raise HTTPException(status_code=code, detail=result.get("detail", result))
    return result


@app.get("/api/cas")
async def api_cas_read(node: str = "A", key: str = "example"):
    assert lab is not None
    code, result = await lab.node_call(node, f"/cas?key={quote(key, safe='')}")
    if code >= 400:
        raise HTTPException(status_code=code, detail=result.get("detail", result))
    return result


@app.post("/api/migration/start")
async def api_migration_start(body: dict | None = None):
    assert lab is not None
    body = body or {}
    source, target = body.get("source", "A"), body.get("target", "D")
    if not await lab.is_online(target):
        await lab.start_node(target, joining=True)
    _, snapshot = await lab.node_call(source, "/snapshot")
    raw = json.dumps(snapshot["carts"], ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()
    total = 8
    chunks = [raw[index * len(raw) // total:(index + 1) * len(raw) // total] for index in range(total)]
    job = uuid.uuid4().hex
    code, result = await lab.node_call(target, "/migration/prepare", {"job": job, "total": total,
        "digest": hashlib.sha256(raw).hexdigest()})
    if code >= 400:
        raise HTTPException(status_code=code, detail=result)
    lab.migration = {"job": job, "source": source, "target": target, "status": "paused",
                     "sent": 0, "total": total,
                     "chunks": [base64.b64encode(chunk).decode("ascii") for chunk in chunks]}
    if body.get("pause_after") == 4:
        for _ in range(4):
            await migration_step()
    return lab.migration_view()


async def migration_step():
    assert lab is not None
    migration = lab.migration
    if not migration or migration["status"] not in {"paused", "interrupted"}:
        raise HTTPException(status_code=409, detail="当前没有可继续的迁移任务")
    target = migration["target"]
    if not await lab.is_online(target):
        await lab.start_node(target, joining=True)
    part = migration["sent"]
    if part >= migration["total"]:
        return {key: value for key, value in migration.items() if key != "chunks"}
    code, result = await lab.node_call(target, "/migration/chunk", {
        "job": migration["job"], "part": part, "data": migration["chunks"][part]})
    if code >= 400:
        migration["status"] = "interrupted"
        raise HTTPException(status_code=code, detail=result)
    migration["sent"] += 1
    migration["status"] = "paused"
    return lab.migration_view()


@app.post("/api/migration/step")
async def api_migration_step():
    return await migration_step()


@app.post("/api/migration/commit")
async def api_migration_commit():
    assert lab is not None
    migration = lab.migration
    if not migration or migration["sent"] != migration["total"]:
        raise HTTPException(status_code=409, detail="迁移分片尚未收齐")
    code, result = await lab.node_call(migration["target"], "/migration/commit", {"job": migration["job"]})
    if code >= 400:
        raise HTTPException(status_code=code, detail=result)
    migration["status"] = "complete"
    migration.pop("chunks", None)
    await lab.sync_all()
    return migration


@app.get("/")
def home():
    built_index = ROOT / "web" / "dist" / "index.html"
    source_index = ROOT / "web" / "index.html"
    return FileResponse(built_index if built_index.exists() else source_index)


@app.get("/favicon.ico")
def favicon():
    return Response(status_code=204)


if (ROOT / "web" / "dist").is_dir():
    app.mount("/assets", StaticFiles(directory=ROOT / "web" / "dist" / "assets"), name="assets")


def main():
    import uvicorn
    parser = argparse.ArgumentParser()
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8760)
    args = parser.parse_args()
    uvicorn.run(app, host=args.host, port=args.port, log_level="info")


if __name__ == "__main__":
    main()

from __future__ import annotations

import argparse
import asyncio
import json
import time
from contextlib import asynccontextmanager

import httpx
from fastapi import FastAPI, HTTPException, Request

from . import crdt
from .store import Store

store: Store | None = None
manager_url = "http://127.0.0.1:8760"
node_id = "A"
sync_wakeup: asyncio.Event | None = None


async def send_snapshot(cart_ids: list[str] | None = None, reason: str = "repair") -> None:
    assert store is not None
    if not store.ready:
        return
    if cart_ids is None:
        carts = store.snapshot()
    else:
        carts = {cart_id: store.read(cart_id) for cart_id in cart_ids}
    if not carts:
        return
    try:
        async with httpx.AsyncClient(timeout=2.0) as client:
            await client.post(f"{manager_url}/internal/transport", json={"source": node_id, "carts": carts, "reason": reason})
    except httpx.HTTPError:
        pass


async def sync_loop() -> None:
    assert sync_wakeup is not None
    while True:
        try:
            await asyncio.wait_for(sync_wakeup.wait(), timeout=10.0)
            sync_wakeup.clear()
            await send_snapshot(reason="write")
        except asyncio.TimeoutError:
            await send_snapshot(reason="repair")


@asynccontextmanager
async def lifespan(_: FastAPI):
    global store, sync_wakeup
    parser = argparse.ArgumentParser()
    parser.add_argument("--id", required=True)
    parser.add_argument("--port", required=True, type=int)
    parser.add_argument("--database", required=True)
    parser.add_argument("--manager", required=True)
    parser.add_argument("--joining", action="store_true")
    args, _ = parser.parse_known_args()
    global manager_url, node_id
    manager_url, node_id = args.manager, args.id
    store = Store(args.database, node_id, joining=args.joining)
    sync_wakeup = asyncio.Event()
    task = asyncio.create_task(sync_loop())
    yield
    task.cancel()
    store.close()


app = FastAPI(title="CartMerge Replica", lifespan=lifespan)


@app.get("/health")
def health():
    assert store is not None
    return {"node": node_id, "actor": store.actor, "ready": store.ready}


@app.get("/state")
def state(cart_id: str = "demo"):
    assert store is not None
    data = store.read(cart_id)
    return {"node": node_id, "ready": store.ready, "cart_id": cart_id, "cart": crdt.view(data),
            "clock_offset": store.clock_offset, "counter": int(store.meta("counter"))}


@app.get("/snapshot")
def snapshot():
    assert store is not None
    return {"carts": store.snapshot()}


@app.post("/operate")
async def operate(body: dict):
    assert store is not None and sync_wakeup is not None
    try:
        result = store.operate(body["cart_id"], body["operation"], body["request_id"])
    except RuntimeError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    except (KeyError, ValueError, TypeError) as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    await send_snapshot([body["cart_id"]], reason="write")
    return result


@app.post("/merge")
async def merge_snapshot(body: dict):
    assert store is not None and sync_wakeup is not None
    try:
        changed = store.merge_snapshot(body["carts"])
    except RuntimeError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    except (KeyError, ValueError, TypeError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if changed:
        sync_wakeup.set()
    return {"changed": changed}


@app.post("/sync-now")
async def sync_now():
    assert sync_wakeup is not None
    sync_wakeup.set()
    return {"ok": True}


@app.post("/clock")
def set_clock(body: dict):
    assert store is not None
    offset = body.get("offset")
    if type(offset) is not int or not -3600 <= offset <= 3600:
        raise HTTPException(status_code=400, detail="时钟偏移范围无效")
    store.clock_offset = offset
    return {"offset": offset, "wall_time": time.time() + offset}


@app.get("/cas")
def cas_read(key: str):
    assert store is not None
    row = store.db.execute("SELECT value,version FROM cas WHERE key=?", (key,)).fetchone()
    return {"value": None, "version": 0} if row is None else {"value": json.loads(row[0]), "version": row[1]}


@app.post("/cas")
def cas(body: dict):
    assert store is not None
    try:
        result = store.cas(body["key"], body["expected"], body["value"])
    except (KeyError, ValueError, RuntimeError, TypeError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if not result["swapped"]:
        raise HTTPException(status_code=409, detail=result)
    return result


@app.post("/migration/prepare")
def migration_prepare(body: dict):
    assert store is not None
    store.prepare_import(body["job"], body["total"], body["digest"])
    return {"ready": store.ready}


@app.post("/migration/chunk")
def migration_chunk(body: dict):
    assert store is not None
    try:
        received = store.put_chunk(body["job"], body["part"], body["data"])
    except (KeyError, ValueError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"received": received}


@app.post("/migration/commit")
async def migration_commit(body: dict):
    assert store is not None and sync_wakeup is not None
    try:
        store.commit_import(body["job"])
    except (KeyError, ValueError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    sync_wakeup.set()
    return {"ready": store.ready}


def main() -> None:
    import uvicorn

    parser = argparse.ArgumentParser()
    parser.add_argument("--id", required=True)
    parser.add_argument("--port", type=int, required=True)
    parser.add_argument("--database", required=True)
    parser.add_argument("--manager", required=True)
    parser.add_argument("--joining", action="store_true")
    args = parser.parse_args()
    uvicorn.run(app, host="127.0.0.1", port=args.port, log_level="warning",
                factory=False, lifespan="on", timeout_keep_alive=2,
                # Arguments are read by lifespan so one module can host every replica process.
                )


if __name__ == "__main__":
    main()

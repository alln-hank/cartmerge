from __future__ import annotations

import base64
import hashlib
import json
import sqlite3
import threading
import uuid
from pathlib import Path

from . import crdt


class Store:
    def __init__(self, path: str, node_id: str, joining: bool = False):
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        self.node_id = node_id
        self.lock = threading.RLock()
        self.db = sqlite3.connect(path, check_same_thread=False)
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.execute("PRAGMA synchronous=FULL")
        self.db.executescript("""
            CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS carts (cart_id TEXT PRIMARY KEY, state TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS events (seq INTEGER PRIMARY KEY AUTOINCREMENT, kind TEXT, detail TEXT);
            CREATE TABLE IF NOT EXISTS cas (key TEXT PRIMARY KEY, value TEXT, version INTEGER NOT NULL);
            CREATE TABLE IF NOT EXISTS import_meta (job TEXT PRIMARY KEY, total INTEGER, digest TEXT);
            CREATE TABLE IF NOT EXISTS import_chunks (job TEXT, part INTEGER, data BLOB, PRIMARY KEY(job, part));
        """)
        with self.db:
            self.db.execute("INSERT OR IGNORE INTO meta VALUES ('actor', ?)", (f"{node_id}@{uuid.uuid4().hex[:10]}",))
            self.db.execute("INSERT OR IGNORE INTO meta VALUES ('counter', '0')")
            self.db.execute("INSERT OR IGNORE INTO meta VALUES ('ready', ?)", ("0" if joining else "1",))
        self.actor = self.meta("actor")
        self.clock_offset = 0

    def meta(self, key: str) -> str:
        with self.lock:
            return self.db.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()[0]

    @property
    def ready(self) -> bool:
        return self.meta("ready") == "1"

    def read(self, cart_id: str) -> dict:
        with self.lock:
            row = self.db.execute("SELECT state FROM carts WHERE cart_id=?", (cart_id,)).fetchone()
            return json.loads(row[0]) if row else crdt.empty_state()

    def _put(self, cart_id: str, state: dict) -> None:
        self.db.execute(
            "INSERT INTO carts VALUES (?, ?) ON CONFLICT(cart_id) DO UPDATE SET state=excluded.state",
            (cart_id, crdt.canonical(state)),
        )

    def operate(self, cart_id: str, operation: dict, request_id: str) -> dict:
        with self.lock, self.db:
            if not self.ready:
                raise RuntimeError("副本尚未完成迁移")
            row = self.db.execute("SELECT state FROM carts WHERE cart_id=?", (cart_id,)).fetchone()
            state = json.loads(row[0]) if row else crdt.empty_state()
            counter = int(self.meta("counter")) + 1
            updated, duplicate = crdt.apply(state, operation, request_id, self.actor, counter)
            if not duplicate:
                self._put(cart_id, updated)
                self.db.execute("UPDATE meta SET value=? WHERE key='counter'", (str(counter),))
            self.db.execute("INSERT INTO events(kind,detail) VALUES (?,?)", (
                "retry" if duplicate else "write",
                crdt.canonical({"cart_id": cart_id, "request_id": request_id, "operation": operation}),
            ))
            return {"duplicate": duplicate, "node": self.node_id, "persisted": True, "durable_replicas": 1,
                    "cart": crdt.view(updated)}

    def merge_snapshot(self, carts: dict) -> list[str]:
        changed = []
        with self.lock, self.db:
            if not self.ready:
                raise RuntimeError("副本尚未完成迁移")
            for cart_id, remote in carts.items():
                row = self.db.execute("SELECT state FROM carts WHERE cart_id=?", (cart_id,)).fetchone()
                local = json.loads(row[0]) if row else crdt.empty_state()
                joined = crdt.merge(local, remote)
                if crdt.canonical(joined) != crdt.canonical(local):
                    self._put(cart_id, joined)
                    changed.append(cart_id)
        return changed

    def snapshot(self) -> dict:
        with self.lock:
            return {cart_id: json.loads(state) for cart_id, state in self.db.execute("SELECT cart_id,state FROM carts")}

    def cas(self, key: str, expected: int, value) -> dict:
        with self.lock, self.db:
            if not self.ready:
                raise RuntimeError("副本尚未完成迁移")
            row = self.db.execute("SELECT value,version FROM cas WHERE key=?", (key,)).fetchone()
            current = {"value": json.loads(row[0]), "version": row[1]} if row else {"value": None, "version": 0}
            if current["version"] != expected:
                return {"swapped": False, **current}
            next_version = expected + 1
            self.db.execute(
                "INSERT INTO cas VALUES (?,?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value,version=excluded.version",
                (key, crdt.canonical(value), next_version),
            )
            return {"swapped": True, "value": value, "version": next_version}

    def prepare_import(self, job: str, total: int, digest: str) -> None:
        with self.lock, self.db:
            self.db.execute("UPDATE meta SET value='0' WHERE key='ready'")
            self.db.execute("DELETE FROM import_meta")
            self.db.execute("DELETE FROM import_chunks")
            self.db.execute("INSERT INTO import_meta VALUES (?,?,?)", (job, total, digest))

    def put_chunk(self, job: str, part: int, encoded: str) -> int:
        data = base64.b64decode(encoded, validate=True)
        with self.lock, self.db:
            row = self.db.execute("SELECT total FROM import_meta WHERE job=?", (job,)).fetchone()
            if not row or part < 0 or part >= row[0]:
                raise ValueError("迁移分片编号无效")
            self.db.execute("INSERT OR REPLACE INTO import_chunks VALUES (?,?,?)", (job, part, data))
            return self.db.execute("SELECT COUNT(*) FROM import_chunks WHERE job=?", (job,)).fetchone()[0]

    def commit_import(self, job: str) -> None:
        with self.lock, self.db:
            row = self.db.execute("SELECT total,digest FROM import_meta WHERE job=?", (job,)).fetchone()
            if not row:
                raise ValueError("迁移任务不存在")
            chunks = self.db.execute("SELECT part,data FROM import_chunks WHERE job=? ORDER BY part", (job,)).fetchall()
            if len(chunks) != row[0] or [part for part, _ in chunks] != list(range(row[0])):
                raise ValueError("迁移分片尚未收齐")
            raw = b"".join(data for _, data in chunks)
            if hashlib.sha256(raw).hexdigest() != row[1]:
                raise ValueError("迁移快照校验失败")
            for cart_id, remote in json.loads(raw).items():
                old_row = self.db.execute("SELECT state FROM carts WHERE cart_id=?", (cart_id,)).fetchone()
                local = json.loads(old_row[0]) if old_row else crdt.empty_state()
                self._put(cart_id, crdt.merge(local, remote))
            self.db.execute("UPDATE meta SET value='1' WHERE key='ready'")
            self.db.execute("DELETE FROM import_meta")
            self.db.execute("DELETE FROM import_chunks")

    def close(self) -> None:
        with self.lock:
            self.db.close()

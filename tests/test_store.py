import base64
import hashlib
import json
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from cartmerge import crdt
from cartmerge.store import Store


class StoreTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.database = Path(self.temp.name) / "node.sqlite3"
        self.store = Store(self.database, "A")

    def tearDown(self):
        self.store.close()
        self.temp.cleanup()

    def test_retry_returns_duplicate_without_adding_another_item(self):
        operation = {"kind": "add", "sku": "banana", "added_by": "手机端"}
        first = self.store.operate("cart-1", operation, "same-request")
        retried = self.store.operate("cart-1", operation, "same-request")

        self.assertFalse(first["duplicate"])
        self.assertTrue(retried["duplicate"])
        self.assertEqual(retried["cart"]["quantity"], 1)
        self.assertEqual(self.store.meta("counter"), "1")

    def test_failed_remove_rolls_back_cart_and_counter(self):
        with self.assertRaisesRegex(ValueError, "删除标记无效"):
            self.store.operate(
                "cart-1",
                {"kind": "remove", "sku": "banana", "observed": ["missing-tag"]},
                "bad-remove",
            )

        self.assertEqual(self.store.read("cart-1"), crdt.empty_state())
        self.assertEqual(self.store.meta("counter"), "0")

    def test_reopened_store_keeps_actor_state_and_request_receipt(self):
        first = self.store.operate(
            "cart-1", {"kind": "add", "sku": "banana", "added_by": "手机端"}, "persistent-request"
        )
        actor = self.store.actor
        self.store.close()
        self.store = Store(self.database, "A")

        self.assertEqual(self.store.actor, actor)
        retried = self.store.operate(
            "cart-1", {"kind": "add", "sku": "banana", "added_by": "手机端"}, "persistent-request"
        )
        self.assertTrue(retried["duplicate"])
        self.assertEqual(retried["cart"]["state_hash"], first["cart"]["state_hash"])

    def test_only_one_concurrent_cas_on_same_version_succeeds(self):
        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(
                lambda value: self.store.cas("coupon", 0, value), ["phone", "desktop"]
            ))

        self.assertEqual(sum(result["swapped"] for result in results), 1)
        self.assertEqual(self.store.db.execute(
            "SELECT version FROM cas WHERE key='coupon'"
        ).fetchone()[0], 1)

    def test_incomplete_or_corrupt_import_does_not_open_replica(self):
        self.store.close()
        joining_path = Path(self.temp.name) / "joining.sqlite3"
        self.store = Store(joining_path, "D", joining=True)
        raw = json.dumps({"cart-1": crdt.empty_state()}, separators=(",", ":")).encode()
        digest = hashlib.sha256(raw).hexdigest()
        encoded = base64.b64encode(raw).decode("ascii")
        self.store.prepare_import("job", 2, digest)
        self.store.put_chunk("job", 0, encoded)

        with self.assertRaisesRegex(ValueError, "尚未收齐"):
            self.store.commit_import("job")
        self.assertFalse(self.store.ready)

        self.store.put_chunk("job", 1, base64.b64encode(b"bad").decode("ascii"))
        with self.assertRaisesRegex(ValueError, "校验失败"):
            self.store.commit_import("job")
        self.assertFalse(self.store.ready)
        self.assertEqual(self.store.snapshot(), {})

    def test_complete_import_commits_state_and_marks_node_ready(self):
        self.store.close()
        joining_path = Path(self.temp.name) / "joining.sqlite3"
        self.store = Store(joining_path, "D", joining=True)
        source_state = crdt.apply(
            crdt.empty_state(),
            {"kind": "add", "sku": "bread", "added_by": "电脑端"},
            "bread-request",
            "B",
            1,
        )[0]
        snapshot = {"cart-1": source_state}
        raw = json.dumps(snapshot, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()
        self.store.prepare_import("job", 1, hashlib.sha256(raw).hexdigest())
        self.store.put_chunk("job", 0, base64.b64encode(raw).decode("ascii"))

        self.store.commit_import("job")

        self.assertTrue(self.store.ready)
        self.assertEqual(crdt.view(self.store.read("cart-1"))["quantity"], 1)


if __name__ == "__main__":
    unittest.main()

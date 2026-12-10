import copy
import random
import unittest

from cartmerge import crdt


def add(state, actor, request_id, added_by=None):
    operation = {"kind": "add", "sku": "banana"}
    if added_by is not None:
        operation["added_by"] = added_by
    return crdt.apply(state, operation, request_id, actor, 1)[0]


class CartCRDTTests(unittest.TestCase):
    def test_independent_adds_merge_as_two_items(self):
        left = add(crdt.empty_state(), "A", "left-add", "手机端")
        right = add(crdt.empty_state(), "B", "right-add", "电脑端")

        merged = crdt.merge(left, right)
        item = crdt.view(merged)["items"][0]

        self.assertEqual(item["quantity"], 2)
        self.assertEqual(set(item["members"]), {"手机端", "电脑端"})

    def test_observed_remove_keeps_a_concurrent_new_item(self):
        initial = add(crdt.empty_state(), "A", "old-item")
        old_tag = crdt.visible_tags(initial, "banana")[0]
        deleted = crdt.apply(
            initial,
            {"kind": "remove", "sku": "banana", "observed": [old_tag]},
            "remove-old",
            "A",
            2,
        )[0]
        concurrent_add = add(initial, "B", "new-item")

        merged = crdt.merge(deleted, concurrent_add)

        self.assertEqual(crdt.view(merged)["quantity"], 1)
        self.assertEqual(crdt.visible_tags(merged, "banana"), [
            tag for tag in crdt.visible_tags(concurrent_add, "banana") if tag != old_tag
        ])

    def test_late_old_snapshot_does_not_resurrect_deleted_item(self):
        initial = add(crdt.empty_state(), "A", "item")
        tag = crdt.visible_tags(initial, "banana")[0]
        removed = crdt.apply(
            initial,
            {"kind": "remove", "sku": "banana", "observed": [tag]},
            "remove-item",
            "A",
            2,
        )[0]

        merged = crdt.merge(removed, initial)

        self.assertEqual(crdt.view(merged)["quantity"], 0)
        self.assertEqual(merged["removed"], [tag])

    def test_same_request_retried_on_an_isolated_replica_has_one_effect(self):
        left = add(crdt.empty_state(), "A", "same-request", "手机端")
        right = add(crdt.empty_state(), "B", "same-request", "手机端")

        merged = crdt.merge(left, right)

        self.assertEqual(crdt.view(merged)["quantity"], 1)
        self.assertEqual(len(merged["adds"]), 1)

    def test_reusing_request_id_with_different_content_is_rejected(self):
        state = add(crdt.empty_state(), "A", "request-1")

        with self.assertRaisesRegex(ValueError, "请求 ID"):
            crdt.apply(
                state,
                {"kind": "add", "sku": "orange", "added_by": "手机端"},
                "request-1",
                "A",
                2,
            )

    def test_merge_obeys_join_laws_for_generated_states(self):
        randomizer = random.Random(24301)
        replicas = {actor: crdt.empty_state() for actor in "ABC"}
        snapshots = []

        for index in range(60):
            actor = randomizer.choice("ABC")
            state = replicas[actor]
            visible = crdt.visible_tags(state, "banana")
            if visible and randomizer.random() < 0.35:
                operation = {"kind": "remove", "sku": "banana", "observed": visible[:1]}
            else:
                operation = {"kind": "add", "sku": "banana", "added_by": actor}
            replicas[actor] = crdt.apply(
                state, operation, f"generated-{index}", actor, index + 1
            )[0]
            if randomizer.random() < 0.4:
                target = randomizer.choice("ABC")
                replicas[target] = crdt.merge(replicas[target], replicas[actor])
            snapshots.append(copy.deepcopy(replicas[actor]))

        left, middle, right = replicas.values()
        self.assertEqual(crdt.merge(left, middle), crdt.merge(middle, left))
        self.assertEqual(
            crdt.merge(crdt.merge(left, middle), right),
            crdt.merge(left, crdt.merge(middle, right)),
        )
        self.assertEqual(crdt.merge(left, left), left)

        expected = crdt.merge(crdt.merge(left, middle), right)
        randomizer.shuffle(snapshots)
        merged = crdt.empty_state()
        for snapshot in snapshots * 2:
            merged = crdt.merge(merged, snapshot)
        self.assertEqual(merged, expected)


if __name__ == "__main__":
    unittest.main()

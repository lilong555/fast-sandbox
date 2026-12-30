"""Exercise the cache check without Kubernetes or a guest."""

import copy
import unittest
from wait_template import available, wait


def pool():
    return {
        "metadata": {"generation": 2, "uid": "pool-a"},
        "spec": {"warmImages": ["selected", "other"]},
        "status": {
            "readyPods": 1,
            "conditions": [
                {"type": t, "status": "True", "observedGeneration": 2}
                for t in ("RuntimeReady", "InfraReady")
            ],
            "warmImages": [
                {"image": i, "observedGeneration": 2, "desiredFastlets": 1, "cachedFastlets": 1}
                for i in ("other", "selected")
            ],
        },
    }


class Clock:
    def __init__(self):
        self.t = 0

    def time(self):
        return self.t

    def sleep(self, delay):
        self.t += delay


class ImageReadiness(unittest.TestCase):
    def test_current_template(self):
        obj = pool()
        before = copy.deepcopy(obj)
        self.assertTrue(available(obj, "selected"))
        self.assertEqual(before, obj)

    def test_wait_for_selected_image(self):
        obj = pool()
        rows = obj["status"]["warmImages"]
        item = rows.pop()
        self.assertFalse(available(obj, "selected"))
        rows.extend((item, item))
        self.assertFalse(available(obj, "selected"))

    def test_not_current(self):
        for record in [
            {"desiredFastlets": 0, "cachedFastlets": 0},
            {"desiredFastlets": 2},
            {"cachedFastlets": 0},
            {"failedFastlets": 1},
            {"pullingFastlets": 1},
            {"observedGeneration": 1},
        ]:
            obj = pool()
            obj["status"]["warmImages"][1].update(record)
            with self.subTest(record=record):
                self.assertFalse(available(obj, "selected"))

    def test_pool_and_conditions(self):
        for change in [
            lambda p: p.pop("status"),
            lambda p: p["status"].update(readyPods=0),
            lambda p: p["status"].update(readyPods=2),
            lambda p: p["status"]["conditions"].pop(),
            lambda p: p["status"]["conditions"][0].update(status="Unknown"),
            lambda p: p["status"]["conditions"][1].update(observedGeneration=1),
            lambda p: p["metadata"].update(deletionTimestamp="now"),
            lambda p: p["spec"].pop("warmImages"),
        ]:
            obj = pool()
            change(obj)
            self.assertFalse(available(obj, "selected"))

    def test_convergence(self):
        tick = Clock()
        pending = pool()
        pending["status"]["warmImages"][1].update(cachedFastlets=0, pullingFastlets=1)
        stream = iter([pending, pending, pool()])
        value = wait(lambda _: next(stream), "selected", 5, tick.time, tick.sleep)
        self.assertEqual(value, {"cached": True, "elapsed_s": 2, "samples": 3})

    def test_replaced_pool(self):
        tick = Clock()
        pending = pool()
        pending.pop("status")
        replaced = pool()
        replaced["metadata"]["uid"] = "pool-b"
        stream = iter([pending, replaced])
        with self.assertRaisesRegex(ValueError, "replaced"):
            wait(lambda _: next(stream), "selected", 5, tick.time, tick.sleep)

    def test_timeout(self):
        tick = Clock()
        pending = pool()
        pending.pop("status")
        with self.assertRaises(TimeoutError):
            wait(lambda _: pending, "selected", 2.5, tick.time, tick.sleep)
        self.assertEqual(tick.t, 2.5)

    def test_unrequested(self):
        with self.assertRaisesRegex(ValueError, "does not request"):
            wait(lambda _: pool(), "unlisted", 5)

    def test_slow_read(self):
        tick = Clock()

        def late(_):
            tick.sleep(5)
            return pool()

        with self.assertRaises(TimeoutError):
            wait(late, "selected", 2, tick.time, tick.sleep)


if __name__ == "__main__":
    unittest.main()

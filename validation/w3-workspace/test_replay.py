"""Mutation checks for the comparison rules, independent of either workspace."""

import json
import unittest

from replay import CASE, OPS, WIRE, Session, check_bytes, check_stream


class Rules(unittest.TestCase):
    def test_output_order(self):
        events = [
            {"type": "stdout", "text": "one "},
            {"type": "stderr", "text": "note\n"},
            {"type": "stdout", "text": "two"},
            {"type": "execution_complete", "exit_code": 0},
        ]
        expected = {"stdout": "one two", "stderr": "note\n", "exit": 0}

        def verify(indices):
            check_stream("".join(json.dumps(events[i]) + "\n\n" for i in indices), expected)

        verify([0, 1, 2, 3])
        verify([1, 0, 2, 3])
        for bad in ([2, 1, 0, 3], [0, 1, 2], [0, 1, 2, 3, 3], [0, 1, 3, 2]):
            with self.subTest(order=bad), self.assertRaises(AssertionError):
                verify(bad)
        for key, value in [("stdout", "sample "), ("stderr", "note\n"), ("exit", 0)]:
            with self.subTest(field=key), self.assertRaises(AssertionError):
                check_stream(WIRE["exec7"]["stdout_first"], {**OPS["exec7"]["expect"], key: value})

    def test_one_byte_changed(self):
        check_bytes(b"AB", OPS["witness"])
        with self.assertRaises(AssertionError):
            check_bytes(b"AC", OPS["witness"])

    def test_sequence_and_error(self):
        session = Session("direct", CASE["cases"][3])
        result = {"exec0": OPS["exec0"]["expect"], "exec7": {"error": "missing_terminal"}}
        session.seen = ["exec0", "exec7", "delete"]
        session.verify(result)
        with self.assertRaises(AssertionError):
            session.verify({**result, "exec7": {"error": "timeout"}})
        with self.assertRaises(AssertionError):
            session.verify({**result, "exec7": OPS["exec7"]["expect"]})
        for seen in (
            ["exec7", "exec0", "delete"],
            ["exec0", "exec7"],
            ["exec0", "exec0", "exec7", "delete"],
            ["exec0", "exec7", "witness", "delete"],
        ):
            session.seen = seen
            with self.subTest(seen=seen), self.assertRaises(AssertionError):
                session.verify(result)

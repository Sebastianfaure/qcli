import io
import json
import unittest
from unittest import mock

import _setup  # noqa: F401
from qcli.chat import Session
from qcli.server import Connection
from qcli.tools import Toolbox


def sse(*chunks):
    return [f"data: {json.dumps(c)}\n".encode() for c in chunks] + [b"data: [DONE]\n"]


class ChatTest(unittest.TestCase):
    def setUp(self):
        self.s = Session(Connection(), Toolbox({}, []), stats=False, markdown=False)

    def read(self, lines):
        class Spin:
            def stop(self): pass
            def update(self, m): pass
        with mock.patch("sys.stdout", new=io.StringIO()) as out:
            res = self.s._read_stream(lines, Spin())
        return res, out.getvalue()

    def test_text_usage_and_thinking(self):
        (text, calls, info), out = self.read(sse(
            {"choices": [{"delta": {"reasoning_content": "hmm"}}]},
            {"choices": [{"delta": {"content": "Hel"}}]},
            {"choices": [{"delta": {"content": "lo"}}]},
            {"choices": [], "usage": {"prompt_tokens": 10, "completion_tokens": 3},
             "timings": {"predicted_per_second": 12.5, "predicted_n": 3}}))
        self.assertEqual(text, "Hello")
        self.assertEqual(out, "Hello\n")
        self.assertEqual(calls, [])
        self.assertEqual(info, {"tokens": 3, "thought": 1, "tps": 12.5})
        self.assertEqual(self.s.ctx_used, 13)

    def test_tool_call_assembled_from_fragments(self):
        (text, calls, _), _ = self.read(sse(
            {"choices": [{"delta": {"tool_calls": [{"index": 0, "id": "c1", "function": {"name": "add", "arguments": '{"a"'}}]}}]},
            {"choices": [{"delta": {"tool_calls": [{"index": 0, "function": {"arguments": ": 1}"}}]}}]}))
        self.assertEqual(calls[0]["function"], {"name": "add", "arguments": '{"a": 1}'})
        self.assertEqual(calls[0]["id"], "c1")

    def test_cut_point_keeps_recent_and_current_turn(self):
        h = []
        for i in range(5):
            h += [{"role": "user", "content": f"q{i}"}, {"role": "assistant", "content": f"a{i}"}]
        self.s.history = h
        cut = self.s._cut_point(False)
        self.assertEqual(h[cut]["role"], "user")
        self.assertGreaterEqual(len(h) - cut, 4)
        self.s.history = h + [{"role": "user", "content": "now"}, {"role": "tool", "content": "x" * 10}]
        cut = self.s._cut_point(True)
        self.assertLessEqual(cut, len(h))
        self.assertEqual(self.s._cut_point.__func__(type("S", (), {"history": h[:2]})(), False), 0)


if __name__ == "__main__":
    unittest.main()

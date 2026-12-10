import os
import sys
import tempfile
import unittest
from unittest import mock

import _setup  # noqa: F401
from qcli import mcp
from qcli.tools import Toolbox

FAKE = os.path.join(os.path.dirname(__file__), "fake_mcp.py")


class MCPTest(unittest.TestCase):
    def setUp(self):
        self.servers = mcp.start_all({"calc": {"command": sys.executable, "args": [FAKE],
                                               "autoApprove": ["add"]},
                                      "off": {"command": "nope", "disabled": True},
                                      "broken": {"command": "/no/such/binary"}},
                                     tempfile.mkdtemp(), lambda *a: self.report.append(a))

    report = []

    def tearDown(self):
        for s in self.servers:
            s.close()

    def test_tools_listed_across_pages_and_called(self):
        (calc,) = self.servers
        self.assertEqual([t.name for t in calc.tools], ["add", "fail"])
        box = Toolbox({}, self.servers)
        self.assertEqual(box.call("calc__add", '{"a": 2, "b": 40}'), "42")
        with mock.patch("qcli.ui.ask_tty", return_value="n"):
            self.assertEqual(box.call("calc__fail", "{}"), "The user declined this tool call.")
        with mock.patch("qcli.ui.ask_tty", return_value="a"):
            self.assertEqual(box.call("calc__fail", "{}"), "error: nope")   # isError from the server
        self.assertIn("calc__fail", box.always)                              # [a]lways remembered
        self.assertEqual(box.call("calc__add", "not json"), "error: the tool arguments were not a valid JSON object")

    def test_broken_server_reported_not_fatal(self):
        names = [r[0] for r in self.report]
        self.assertIn("broken", names)
        self.assertNotIn("off", names)


if __name__ == "__main__":
    unittest.main()

import os
import tempfile
import unittest

import _setup  # noqa: F401
from qcli import builtin


class BuiltinTest(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.f = os.path.join(self.dir, "a.py")
        with open(self.f, "w") as fh:
            fh.write("one\ntwo\nthree\n")

    def test_read_with_offset(self):
        out = builtin.read_file(self.f, offset=2, limit=1)
        self.assertIn("2  two", out)
        self.assertIn("1 more lines", out)

    def test_edit_requires_unique_match(self):
        self.assertIn("exactly once", builtin.edit_file(self.f, "o", "0"))
        builtin.edit_file(self.f, "two", "TWO")
        self.assertIn("TWO", open(self.f).read())

    def test_search_and_list(self):
        self.assertIn("a.py:3: three", builtin.search_files("thr", self.dir))
        self.assertIn("a.py", builtin.list_dir(self.dir))

    def test_shell_and_write(self):
        out = builtin.run_shell("echo hi; exit 3")
        self.assertIn("exit code 3", out)
        self.assertIn("hi", out)
        p = os.path.join(self.dir, "sub", "new.txt")
        builtin.write_file(p, "x")
        self.assertEqual(open(p).read(), "x")

    def test_auto_approve_defaults(self):
        tools = {t.name: t for t in builtin.tools(["read_file"])}
        self.assertTrue(tools["read_file"].auto)
        self.assertFalse(tools["run_shell"].auto)
        self.assertIn("$ ls", tools["run_shell"].preview({"command": "ls"}))


if __name__ == "__main__":
    unittest.main()

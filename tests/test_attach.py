import os
import tempfile
import unittest

import _setup  # noqa: F401
from qcli import attach


class AttachTest(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.txt = os.path.join(self.dir, "notes.md")
        with open(self.txt, "w") as f:
            f.write("hello notes")
        self.bin = os.path.join(self.dir, "x.bin")
        with open(self.bin, "wb") as f:
            f.write(b"\x00\x01binary")

    def test_at_mention_attaches_file(self):
        text, attached, skipped = attach.expand(f"summarize @{self.txt} please")
        self.assertIn("hello notes", text)
        self.assertEqual([p for p, _ in attached], [self.txt])

    def test_email_and_missing_paths_left_alone(self):
        text, attached, _ = attach.expand("mail me@example.com about @nothing-here")
        self.assertEqual(text, "mail me@example.com about @nothing-here")
        self.assertEqual(attached, [])

    def test_binary_skipped_and_folder_listed(self):
        text, attached, skipped = attach.expand(f"look @{self.dir}/", [self.bin])
        self.assertEqual(skipped[0][0], self.bin)
        self.assertIn("notes.md", text)

    def test_large_file_cut(self):
        big = os.path.join(self.dir, "big.txt")
        with open(big, "w") as f:
            f.write("x" * (attach.MAX_BYTES + 10))
        _, attached, _ = attach.expand("", [big])
        self.assertIn("cut off", attached[0][1])


if __name__ == "__main__":
    unittest.main()

import os
import shutil
import unittest

import _setup  # noqa: F401
from qcli import history


@unittest.skipUnless(shutil.which("gpg"), "gpg not installed")
class HistoryTest(unittest.TestCase):
    def test_round_trip_and_privacy(self):
        answers = iter(["pw", "pw"])
        h = history.History(True, ask=lambda p: next(answers))
        h.save({"messages": [{"role": "user", "content": "secret plan"}], "model": "tiny"})
        raw = h.path.read_bytes()
        self.assertNotIn(b"secret", raw)
        self.assertEqual(os.stat(h.path).st_mode & 0o777, 0o600)
        again = history.History(True, ask=lambda p: "pw")
        (path, data), = again.recent()
        self.assertEqual(data["title"], "secret plan")

    def test_wrong_passphrase_rejected(self):
        blob = history.encrypt("right", b"x")
        with self.assertRaises(history.HistoryError):
            history.decrypt("wrong", blob)


if __name__ == "__main__":
    unittest.main()

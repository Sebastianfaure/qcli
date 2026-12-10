import unittest

import _setup  # noqa: F401
from qcli import hardware

LIST = """Available devices:
  Vulkan0: Intel(R) Iris(R) Xe Graphics (ADL GT2) (11372 MiB, 3265 MiB free)
  Vulkan1: Intel(R) Arc(tm) A370M Graphics (DG2) (4048 MiB, 3643 MiB free)
"""


class HardwareTest(unittest.TestCase):
    def test_parse_devices(self):
        d = hardware.parse_devices(LIST)
        self.assertEqual([x["id"] for x in d], ["Vulkan0", "Vulkan1"])
        self.assertEqual(d[1]["free"], 3643)

    def test_candidates(self):
        devs = hardware.parse_devices(LIST)
        small = dict(hardware.candidates(5355, devs))     # 9B: too big for the Arc alone
        self.assertIn("CPU", small)
        self.assertFalse(any(v == ["-dev", "Vulkan1", "-ngl", "99"] for v in small.values()))
        self.assertTrue(any("-ts" in v for v in small.values()))
        tiny = dict(hardware.candidates(2580, devs))       # 4B fits the Arc
        self.assertIn(["-dev", "Vulkan1", "-ngl", "99"], tiny.values())

    def test_bench_args_use_slashes(self):
        self.assertEqual(hardware._bench_args(["-dev", "Vulkan1,Vulkan0", "-ts", "3,2", "-ngl", "99"]),
                         ["-dev", "Vulkan1/Vulkan0", "-ts", "3/2", "-ngl", "99"])


if __name__ == "__main__":
    unittest.main()

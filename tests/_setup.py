"""Shared test setup: point qcli at throwaway folders before it is imported."""
import os
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
_tmp = tempfile.mkdtemp(prefix="qcli-test-")
os.environ["QCLI_DATA"] = os.path.join(_tmp, "data")
os.environ["QCLI_CONFIG"] = os.path.join(_tmp, "config")
os.environ["NO_COLOR"] = "1"

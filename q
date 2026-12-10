#!/usr/bin/env python3
"""q - private, local, uncensored Qwen. See README.md."""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.realpath(__file__)))

from qcli.main import main  # noqa: E402

if __name__ == "__main__":
    main()

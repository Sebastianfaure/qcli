"""Entry point. The `q` launcher runs this file under the name "q" (see ../q)."""
import os
import sys

# Run as a script, Python puts this folder first on sys.path; the repo root belongs there instead.
sys.path[0] = os.path.dirname(os.path.dirname(os.path.realpath(__file__)))

from qcli.main import main  # noqa: E402

if __name__ == "__main__":
    main()

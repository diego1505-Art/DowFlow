"""Make the project root importable from the tests in this folder.

The tests import the application modules directly (``import app``,
``import android_entry``, ...). Run from the project root they were found in the
current directory; in ``test/`` the script directory is the one Python puts on
``sys.path``, so the root has to be added by the tests themselves.
"""

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

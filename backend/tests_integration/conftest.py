"""Make the backend package importable for the integration tests.

``pytest`` (the binary, as CI runs it) does not put the working
directory on ``sys.path``, only ``python -m pytest`` does. Without this,
``from app.core.db import ...`` fails with ``ModuleNotFoundError: app``
when the suite is run as plain ``pytest tests_integration/``.
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

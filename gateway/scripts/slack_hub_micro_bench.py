#!/usr/bin/env python3
"""Thin wrapper so gateway operators can run Slack hub micro-benchmarks.

Delegates to ``slack_hub.bench`` in ``integrations/slack-hub``.
"""

from __future__ import annotations

import sys
from pathlib import Path

_REPO_ROOT = Path(__file__).resolve().parents[2]
_HUB_SRC = _REPO_ROOT / "integrations" / "slack-hub" / "src"
_SDK_SRC = _REPO_ROOT / "sdk" / "python" / "src"
for path in (_HUB_SRC, _SDK_SRC):
    if str(path) not in sys.path:
        sys.path.insert(0, str(path))

from slack_hub.bench import main  # noqa: E402

if __name__ == "__main__":
    main()

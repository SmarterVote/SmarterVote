"""Writing JSON exactly as the frontend's format check expects it."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path
from typing import Any

from officials_discovery.model import SourceProblem

WEB = Path(__file__).resolve().parents[1] / "web"


def prettier_json(data: Any, target: Path) -> str:
    """Serialize as Prettier would, so the frontend's format check stays green."""
    prettier = WEB / "node_modules" / "prettier" / "bin" / "prettier.cjs"
    if not prettier.exists():
        raise SourceProblem("Prettier is not installed: run `npm ci` in web/ first")
    raw = json.dumps(data, ensure_ascii=False, indent=2) + "\n"
    result = subprocess.run(
        ["node", str(prettier), "--stdin-filepath", str(target)],
        input=raw.encode("utf-8"),
        capture_output=True,
        cwd=WEB,
        check=False,
    )
    if result.returncode:
        raise SourceProblem(f"Prettier failed: {result.stderr.decode('utf-8', 'replace')}")
    return result.stdout.decode("utf-8")

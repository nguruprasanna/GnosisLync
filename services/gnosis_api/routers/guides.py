"""User guides (Markdown under docs/user-guide), served to the Studio's Help page."""

import re
from pathlib import Path
from typing import Any

from fastapi import APIRouter

from gnosis_api.problems import ApiProblem

GUIDES_DIR = Path(__file__).resolve().parents[3] / "docs" / "user-guide"
router = APIRouter(prefix="/v1/guides", tags=["help"])


def _title(path: Path) -> str:
    for line in path.read_text(encoding="utf-8").splitlines():
        if line.startswith("# "):
            return line[2:].strip()
    return path.stem  # pragma: no cover - every guide starts with a title


@router.get("")
def list_guides() -> dict[str, Any]:
    files = sorted(GUIDES_DIR.glob("*.md")) if GUIDES_DIR.is_dir() else []
    return {"guides": [{"slug": f.stem, "title": _title(f)} for f in files]}


@router.get("/{slug}")
def get_guide(slug: str) -> dict[str, Any]:
    if not re.fullmatch(r"[a-z0-9-]{1,80}", slug) or not (GUIDES_DIR / f"{slug}.md").is_file():
        raise ApiProblem(404, "NOT_FOUND", "Guide not found")
    path = GUIDES_DIR / f"{slug}.md"
    return {"slug": slug, "title": _title(path), "markdown": path.read_text(encoding="utf-8")}

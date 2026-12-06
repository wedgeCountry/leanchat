from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Request

from ..deps import get_current_user
from ..models import VisitIn
from ..types import UserIdentity
from ..visit_stack import SINGLE_USER_STACK_KEY

router = APIRouter(prefix="/api", tags=["visits"])


def _is_local_path(path: str) -> bool:
    # only local paths (optionally with fragment); never "//host" or a scheme
    return path.startswith("/") and not path.startswith("//") and "\\" not in path


@router.post("/visits")
def record_visit(payload: VisitIn, request: Request, user: UserIdentity = Depends(get_current_user)) -> dict[str, bool]:
    """Keeps a visited in-app view (same URL, different state) in the session's
    page-visit stack (limit: ``visit_stack_size``), so that navigating back out of
    the app leads to the most recently visited page."""
    if not _is_local_path(payload.path):
        raise HTTPException(status_code=422, detail="Nur lokale Pfade erlaubt")
    request.app.state.visit_stacks.push(SINGLE_USER_STACK_KEY, payload.path)
    return {"ok": True}

"""Canonical grading-pipeline API routes.

This router exposes the existing full grading workflow under
``/grading-pipeline`` while legacy ``/premium-grading`` routes remain mounted
for compatibility.
"""

from fastapi import APIRouter

from app.api.routes_premium_grading import router as workflow_router

router = APIRouter(prefix="/grading-pipeline", tags=["Grading Pipeline"])
router.include_router(workflow_router)


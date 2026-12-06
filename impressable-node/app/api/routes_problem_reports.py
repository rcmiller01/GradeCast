"""A tester reports a problem with one of their own comics (alpha plan M2.11).

The page sends the comic and the tester's words. The server adds the comic's latest job and what had
become of it, so the report carries enough to find the job. See ``app/services/problem_reports.py``.
The path sits under ``/capture-submissions``, which the route policy opens to ordinary accounts;
another account's comic answers "not found", like every other route there.
"""
from typing import Optional

from fastapi import APIRouter, Depends, Request, Response
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.core.auth import get_current_user
from app.core.database import get_db
from app.core.limiter import limiter
from app.services import problem_reports

router = APIRouter(prefix="/capture-submissions", tags=["Problem reports"])


class ProblemReportBody(BaseModel):
    category: str = Field(max_length=40)
    # Longer than the service allows, so that a long report is refused with the service's own sentence.
    message: str = Field(max_length=20000)
    # The page's own id for this report: sending it again keeps one report, not two.
    client_report_id: str = Field(min_length=8, max_length=64, pattern=r"^[A-Za-z0-9_-]+$")
    page_state: Optional[str] = Field(None, max_length=40)


@router.post("/{submission_id}/problem-report", status_code=201)
@limiter.limit("30/hour")
def report_a_problem(request: Request, response: Response, submission_id: str, body: ProblemReportBody,
                     user: dict = Depends(get_current_user), db: Session = Depends(get_db)):
    """Keep the report, then try once to email it to the support address. The answer is the reference."""
    response.headers["Cache-Control"] = "no-store"
    row = problem_reports.file(db, user["user_id"], submission_id, category=body.category, message=body.message,
                               client_report_id=body.client_report_id, page_state=body.page_state)
    db.commit()                      # kept before any email is tried: a mail fault cannot lose it
    if problem_reports.email_owner(db, row):
        db.commit()
    return problem_reports.receipt(row)

"""Operator tools for other people's accounts: invite codes, switching an account off or on
(alpha plan M1.5), and reading the problems testers report (M2.11). Every route here is operator-only by the route policy's default; an ordinary
account gets "Not found". ``scripts/accounts.py`` offers the same on the command line.
"""
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.core.auth import get_current_user
from app.core.database import get_db
from app.core.limiter import limiter
from app.services import accounts, intake_switch
from app.core.type_guards import IntNotBool

router = APIRouter(prefix="/admin", tags=["Admin Accounts"])


class PauseRequest(BaseModel):
    reason: Optional[str] = Field(None, max_length=200)


class InviteCreate(BaseModel):
    label: Optional[str] = Field(None, max_length=200)
    expires_in_days: Optional[IntNotBool] = Field(accounts.INVITE_DEFAULT_DAYS, ge=1, le=365)


def _private(response: Response) -> None:
    response.headers["Cache-Control"] = "no-store"


@router.post("/invites", status_code=201)
@limiter.limit("60/hour")
def create_invite(request: Request, response: Response, body: InviteCreate,
                  user: dict = Depends(get_current_user), db: Session = Depends(get_db)):
    """Issue one sign-up code. The answer is the only time the code is shown."""
    _private(response)
    row, code = accounts.create_invite(db, user["user_id"], body.label, body.expires_in_days)
    db.commit()
    return {"id": row.id, "code": code, "label": row.label,
            "expires_at": row.expires_at.isoformat() if row.expires_at else None}


@router.get("/invites")
def list_invites(response: Response, user: dict = Depends(get_current_user), db: Session = Depends(get_db)):
    _private(response)
    return {"invites": accounts.list_invites(db)}


@router.post("/invites/{invite_id}/revoke")
def revoke_invite(invite_id: str, response: Response, user: dict = Depends(get_current_user),
                  db: Session = Depends(get_db)):
    _private(response)
    if not accounts.revoke_invite(db, invite_id):
        raise HTTPException(status_code=404, detail="Invite not found")
    db.commit()
    return {"message": "Invite revoked"}


@router.get("/accounts")
def list_accounts(response: Response, user: dict = Depends(get_current_user), db: Session = Depends(get_db)):
    _private(response)
    return {"accounts": accounts.list_accounts(db)}


@router.post("/accounts/{sub}/disable")
def disable_account(sub: str, response: Response, user: dict = Depends(get_current_user)):
    """Switch an account off: its tokens stop at once. Its records are kept."""
    _private(response)
    accounts.set_enabled(sub, False)
    return {"message": "Account disabled"}


@router.post("/accounts/{sub}/enable")
def enable_account(sub: str, response: Response, user: dict = Depends(get_current_user)):
    _private(response)
    accounts.set_enabled(sub, True)
    return {"message": "Account enabled"}


@router.get("/intake")
def intake_status(response: Response, user: dict = Depends(get_current_user), db: Session = Depends(get_db)):
    """The stop switch: are testers able to start new grading jobs?"""
    _private(response)
    return intake_switch.status(db)


@router.post("/intake/pause")
def pause_intake(response: Response, body: Optional[PauseRequest] = None, user: dict = Depends(get_current_user),
                 db: Session = Depends(get_db)):
    """Stop new grading jobs for ordinary accounts, now. Photos already uploaded stay saved."""
    _private(response)
    intake_switch.set_paused(db, True, (body.reason if body else None), user["user_id"])
    db.commit()
    return intake_switch.status(db)


@router.post("/intake/resume")
def resume_intake(response: Response, user: dict = Depends(get_current_user), db: Session = Depends(get_db)):
    _private(response)
    intake_switch.set_paused(db, False, None, user["user_id"])
    db.commit()
    return intake_switch.status(db)


@router.get("/watch")
def watch(response: Response, user: dict = Depends(get_current_user), db: Session = Depends(get_db)):
    """What the watch sees right now: readings and what needs attention. Nothing is sent from here."""
    from app.services import alpha_watch

    _private(response)
    return alpha_watch.snapshot(db)


@router.get("/problem-reports")
def problem_reports_list(response: Response, state: str = "unread",
                         user: dict = Depends(get_current_user), db: Session = Depends(get_db)):
    """What testers reported, newest first, each with its comic, job and account (alpha plan M2.11).

    ``state=unread`` (the default) leaves out the ones already marked read; ``state=all`` shows both.
    """
    from app.services import problem_reports

    _private(response)
    return problem_reports.listing(db, unread_only=state != "all")


@router.post("/problem-reports/{report_id}/read")
def problem_report_read(report_id: str, response: Response,
                        user: dict = Depends(get_current_user), db: Session = Depends(get_db)):
    """Mark one report read. It leaves the unread list and the watch's count; it is not deleted."""
    from app.services import problem_reports

    _private(response)
    row = problem_reports.mark_read(db, report_id)
    db.commit()
    return row

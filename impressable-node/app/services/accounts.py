"""Accounts for people other than the owner: invite codes, sign-up, password reset, switching an
account off, and deleting one (alpha plan M1.5).

- **Invite codes.** In strict mode sign-up needs a code an operator issued. A code looks like
  ``GC-XXXX-XXXX-XXXX``, is stored only as a hash, works once, can expire and can be revoked. It is
  spent in the same transaction that creates the account, so a failed sign-up does not spend it.
- **Password reset.** A link is emailed; it works once and for one hour. Using it proves the mailbox,
  so it also confirms the account, and it signs the account out everywhere.
- **Off and on.** An operator can disable an account: its tokens stop at once and its records stay.
- **Deletion.** An account deletes itself with its password. Its stored files are removed first, then
  every row that carries its id, in one transaction. What is left is one ``account_deletions`` row
  that names no one, and the number of included books it used, kept under a keyed one-way code of
  its email so that joining again does not renew them (Robert, 10 Nov 2026). Backups and replicas
  are outside this process; see the runbook.

The routes are in ``api/auth.py`` (sign-up, links, deletion) and ``api/routes_admin_accounts.py``
(operator only). ``scripts/accounts.py`` gives the operator the same tools on the command line.
"""
import hashlib
import hmac
import logging
import os
import secrets
from datetime import datetime, timedelta, timezone
from typing import Optional

from fastapi import HTTPException
from sqlalchemy import select, tuple_, update
from sqlalchemy.orm import Session

from app.core.route_policy import operator_ids
from app.models import db_models
from app.models.db_models import AccountDeletion, AllowanceMemory, InviteCode, User, VerificationToken
from app.services import local_auth_service
from app.services.local_auth_service import as_utc

logger = logging.getLogger(__name__)

INVITE_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"      # no 0, O, 1 or I: they are misread
INVITE_DEFAULT_DAYS = 14
RESET_LINK_MINUTES = 60
JOB_STATES_IN_PROGRESS = ("queued", "running")


def _now() -> datetime:
    return datetime.now(timezone.utc)


def refusal(status: int, code: str, message: str) -> HTTPException:
    return HTTPException(status_code=status, detail={"code": code, "message": message})


# --- the first account of a self-hosted copy -------------------------------------------------------

MIN_PASSWORD_LENGTH = 8          # the same rule as sign-up (app/api/auth.py)


def create_first_user(db: Session, email: str, password: str) -> User:
    """The owner's account on a new self-hosted copy (alpha plan M3, 3.6), confirmed at once: no invite
    code, no published terms and no mail service are needed. Only while there are no accounts at all;
    everyone after the owner joins with an invite. The caller commits."""
    if db.query(User.id).first() is not None:
        raise refusal(409, "accounts_exist", "There are accounts already. Everyone after the first joins with "
                      "an invite code: python scripts/accounts.py invite")
    if len(password or "") < MIN_PASSWORD_LENGTH:
        raise refusal(400, "password_too_short", f"The password needs {MIN_PASSWORD_LENGTH} characters or more.")
    # Checked and written as sign-in reads it: sign-in refuses reserved names such as example.test, and
    # an account made with one could never sign in.
    from pydantic import EmailStr, TypeAdapter, ValidationError

    try:
        email = TypeAdapter(EmailStr).validate_python(email.strip())
    except ValidationError as exc:
        reason = exc.errors()[0].get("msg", "not an email address")
        raise refusal(400, "email_invalid", f"Sign-in would not accept that email address ({reason}).")
    user = local_auth_service.new_user(db, email, password)
    user.email_verified = True
    user.account_status = "CONFIRMED"
    db.flush()
    return user


# --- invite codes ---------------------------------------------------------------------------------

def _invite_hash(code: Optional[str]) -> Optional[str]:
    """The stored form of a code as a person might type it: any case, with or without dashes."""
    body = "".join(ch for ch in (code or "").upper() if ch.isalnum())
    if body.startswith("GC"):
        body = body[2:]
    if len(body) != 12 or any(ch not in INVITE_ALPHABET for ch in body):
        return None
    return hashlib.sha256(f"gradecast-invite-v1:{body}".encode()).hexdigest()


def create_invite(db: Session, created_by: str, label: Optional[str] = None,
                  expires_in_days: Optional[int] = INVITE_DEFAULT_DAYS) -> tuple[InviteCode, str]:
    """Issue one code. Returns the row and the code itself, which is not stored and cannot be shown again."""
    body = "".join(secrets.choice(INVITE_ALPHABET) for _ in range(12))
    code = f"GC-{body[:4]}-{body[4:8]}-{body[8:]}"
    now = _now()
    row = InviteCode(code_hash=_invite_hash(code), label=(label or "").strip()[:200] or None, created_by=created_by,
                     created_at=now, expires_at=now + timedelta(days=expires_in_days) if expires_in_days else None)
    db.add(row)
    db.flush()
    return row, code


def invite_state(row: InviteCode, now: Optional[datetime] = None) -> str:
    if row.used_at is not None:
        return "used"
    if row.revoked_at is not None:
        return "revoked"
    if row.expires_at is not None and as_utc(row.expires_at) <= (now or _now()):
        return "expired"
    return "unused"


def list_invites(db: Session) -> list[dict]:
    rows = db.query(InviteCode).order_by(InviteCode.created_at.desc()).all()
    emails = dict(db.query(User.sub, User.email).filter(User.sub.in_([row.used_by for row in rows if row.used_by])).all())
    iso = lambda value: as_utc(value).isoformat() if value else None
    return [{"id": row.id, "label": row.label, "state": invite_state(row), "created_at": iso(row.created_at),
             "expires_at": iso(row.expires_at), "used_at": iso(row.used_at), "used_by_email": emails.get(row.used_by)}
            for row in rows]


def revoke_invite(db: Session, invite_id: str) -> bool:
    row = db.get(InviteCode, invite_id)
    if row is None:
        return False
    if row.used_at is None and row.revoked_at is None:
        row.revoked_at = _now()
    return True


def register_with_invite(email: str, password: str, code: Optional[str], username: Optional[str] = None,
                         given_name: Optional[str] = None, family_name: Optional[str] = None, *,
                         accepted_terms_version: Optional[str] = None, accepted_privacy_version: Optional[str] = None,
                         training_opt_in: bool = False) -> User:
    """Create an unconfirmed account, spend the invite code and record what was agreed to, together or
    not at all. The terms and the privacy notice in force must be named (alpha plan M1.6)."""
    from app.services import consent

    from app.services import email_service

    # The confirm link would point nowhere, or there is nothing final to agree to, or a real mail service
    # has no sender address so the confirm email cannot go (M2.12): refuse rather than create an account
    # its owner cannot confirm.
    if not web_app_origin() or not consent.ready() or email_service.sender_problem():
        raise refusal(503, "signup_not_configured", "Sign-up is not set up yet.")
    current = check_accepted_terms(accepted_terms_version, accepted_privacy_version)
    code_hash = _invite_hash(code)
    if code_hash is None:
        raise _invite_invalid()
    with local_auth_service.get_db_session() as db:
        invite = usable_invite(db, code)
        user = local_auth_service.new_user(db, email, password, username, given_name, family_name)
        spend_invite(db, invite, user, current, training_opt_in)
        db.commit()
        db.refresh(user)
        try:
            local_auth_service._send_verification_email(db, user)
        except Exception as exc:  # the account exists; the person can ask for the link again
            logger.warning("Verification email was not sent: %s", type(exc).__name__)
        db.expunge(user)
        return user


def _invite_invalid() -> HTTPException:
    return refusal(400, "invite_invalid", "This invite code is not valid. Ask for a new one.")


def check_accepted_terms(accepted_terms_version: Optional[str], accepted_privacy_version: Optional[str]) -> dict:
    """The versions in force, when the person named them; else 400 ``terms_not_accepted``."""
    from app.services import consent

    current = consent.current_versions()
    if (accepted_terms_version, accepted_privacy_version) != (current.get("terms"), current.get("privacy")):
        raise HTTPException(status_code=400, detail={
            "code": "terms_not_accepted", "current": current,
            "message": "Read and accept the current Terms of Use and Privacy Notice to create an account."})
    return current


def usable_invite(db: Session, code: Optional[str]) -> InviteCode:
    """The unused invite a typed code names; else 400 ``invite_invalid``."""
    code_hash = _invite_hash(code)
    invite = db.query(InviteCode).filter(InviteCode.code_hash == code_hash).first() if code_hash else None
    if invite is None or invite_state(invite) != "unused":
        raise _invite_invalid()
    return invite


def spend_invite(db: Session, invite: InviteCode, user: User, current: dict, training_opt_in: bool) -> None:
    """Spend the invite on a new account and record what it agreed to, in the caller's transaction.
    The caller commits; a failure rolls the account back with it."""
    from app.services import consent

    spent = db.execute(
        update(InviteCode)
        .where(InviteCode.id == invite.id, InviteCode.used_at.is_(None), InviteCode.revoked_at.is_(None))
        .values(used_at=_now(), used_by=user.sub)
        .execution_options(synchronize_session=False)
    ).rowcount
    if spent != 1:          # another sign-up spent it between the read and the write
        db.rollback()
        raise _invite_invalid()
    consent.record_signup(db, user.sub, current["terms"], current["privacy"], training_opt_in)
    carry_over_allowance(db, user)


# --- password reset -------------------------------------------------------------------------------

def _send(to_email: str, subject: str, html: str) -> None:
    """Send now and wait for it. A failed send is logged and never fails the request."""
    import asyncio

    from app.services.email_service import send_email

    try:
        try:
            asyncio.get_running_loop()
        except RuntimeError:
            asyncio.run(send_email(to_email, subject, html))
        else:                   # called on the event loop: hand it over and return
            asyncio.get_running_loop().create_task(send_email(to_email, subject, html))
    except Exception as exc:
        logger.warning("Email was not sent: %s", type(exc).__name__)


def web_app_origin() -> str:
    """Where the web app is served; the emailed links point there. Empty when it was never set."""
    return (os.getenv("APP_BASE_URL") or "").rstrip("/")


def _link(path: str, raw_token: str) -> str:
    return f"{web_app_origin() or 'http://localhost:5031'}{path}?token={raw_token}"


def _new_token(db: Session, user: User, kind: str, lifetime: timedelta) -> str:
    raw = secrets.token_urlsafe(32)
    db.add(VerificationToken(user_id=user.id, token_hash=local_auth_service.hash_token(raw), token_type=kind,
                             expires_at=_now() + lifetime))
    return raw


def request_password_reset(email: str) -> None:
    """Email a reset link if the address has an enabled account. Says nothing either way."""
    with local_auth_service.get_db_session() as db:
        user = db.query(User).filter(User.email == email).first()
        if user is None or not user.enabled:
            return
        raw = _new_token(db, user, "password_reset", timedelta(minutes=RESET_LINK_MINUTES))
        db.commit()
        to_email = user.email
    _send(to_email, "Reset your GradeCast password", f"""
        <h2>Reset your password</h2>
        <p>Choose a new password here: <a href="{_link('/auth/reset-password', raw)}">Reset password</a></p>
        <p>This link works once and expires in {RESET_LINK_MINUTES} minutes. If you did not ask for it, ignore this email.</p>
        """)


def fresh_link(email: str, kind: str) -> str:
    """A new confirm-email or reset-password link for an account, for the operator to pass on by hand
    when email delivery is not set up. ``kind`` is ``verify`` or ``reset``."""
    with local_auth_service.get_db_session() as db:
        user = db.query(User).filter(User.email == email).first()
        if user is None:
            raise HTTPException(status_code=404, detail="Account not found")
        if kind == "verify":
            raw = _new_token(db, user, "email_verify", timedelta(hours=local_auth_service.VERIFICATION_TOKEN_EXPIRE_HOURS))
            path = "/auth/verify-email"
        elif kind == "reset":
            raw, path = _new_token(db, user, "password_reset", timedelta(minutes=RESET_LINK_MINUTES)), "/auth/reset-password"
        else:
            raise ValueError("kind must be verify or reset")
        db.commit()
    return _link(path, raw)


def reset_password(token: str, new_password: str) -> None:
    """Set a new password from an emailed link, confirm the account and sign it out everywhere."""
    invalid = refusal(400, "reset_link_invalid", "This reset link is not valid any more. Ask for a new one.")
    with local_auth_service.get_db_session() as db:
        now = _now()
        row = db.query(VerificationToken).filter(
            VerificationToken.token_hash == local_auth_service.hash_token(token),
            VerificationToken.token_type == "password_reset").first()
        if row is None or row.used_at is not None or as_utc(row.expires_at) <= now:
            raise invalid
        user = db.query(User).filter(User.id == row.user_id).first()
        if user is None or not user.enabled:
            raise invalid
        user.password_hash = local_auth_service.hash_password(new_password)
        user.email_verified, user.account_status = True, "CONFIRMED"      # the link proved the mailbox
        for other in db.query(VerificationToken).filter(
                VerificationToken.user_id == user.id, VerificationToken.token_type == "password_reset",
                VerificationToken.used_at.is_(None)):
            other.used_at = now
        db.commit()
        user_id = user.id
    local_auth_service.end_all_sessions(user_id)


# --- included books across a deleted account ----------------------------------------------------------

def _email_code(email: str) -> str:
    """A keyed one-way code of an email address. The key is ALLOWANCE_MEMORY_KEY, or the token-signing
    secret when that is not set, so the table alone cannot be searched for an address. Changing the
    key forgets every remembered number."""
    key = (os.getenv("ALLOWANCE_MEMORY_KEY") or os.getenv("JWT_SECRET_KEY") or "gradecast-allowance-memory").encode()
    return hmac.new(key, f"allowance-v1:{email.strip().lower()}".encode(), hashlib.sha256).hexdigest()


def remember_allowance(db: Session, user: User) -> None:
    """Before an account is deleted: keep how many included books it used, under the code of its email."""
    from app.services import entitlements

    used = entitlements.hosted_books(db, user.sub)["used"]
    if used <= 0:
        return
    code = _email_code(user.email)
    row = db.get(AllowanceMemory, code)
    if row is None:
        db.add(AllowanceMemory(email_hash=code, books_used=used, remembered_at=_now()))
    else:
        row.books_used, row.remembered_at = used, _now()


def carry_over_allowance(db: Session, user: User) -> None:
    """At sign-up: if this email used included books in an account that was deleted, the new account
    starts with them already used. The remembered number then lives in the account's own ledger."""
    from app.services import entitlements

    row = db.get(AllowanceMemory, _email_code(user.email))
    if row is None:
        return
    entitlements.ensure_account(db, user.sub, user.email)
    db.add(db_models.HostedBookLedger(user_id=user.sub, kind="consume", books=row.books_used,
                                      reason="carried_over", created_at=_now()))
    db.delete(row)


# --- off and on -----------------------------------------------------------------------------------

def list_accounts(db: Session) -> list[dict]:
    operators = operator_ids()
    iso = lambda value: as_utc(value).isoformat() if value else None
    return [{"sub": user.sub, "email": user.email, "username": user.username, "enabled": bool(user.enabled),
             "status": user.account_status, "email_verified": bool(user.email_verified),
             "operator": user.sub in operators, "created_at": iso(user.created_at),
             "last_login_at": iso(user.last_login_at)}
            for user in db.query(User).order_by(User.created_at.asc()).all()]


def set_enabled(sub: str, enabled: bool) -> None:
    """Switch an account off or on. Off ends its sessions at once; its records are kept."""
    if not enabled and sub in operator_ids():
        raise refusal(409, "operator_account", "An operator account cannot be disabled here.")
    with local_auth_service.get_db_session() as db:
        user = db.query(User).filter(User.sub == sub).first()
        if user is None:
            raise HTTPException(status_code=404, detail="Account not found")
        user.enabled = enabled
        db.commit()
        user_id = user.id
    if not enabled:
        local_auth_service.end_all_sessions(user_id)


# --- deletion -------------------------------------------------------------------------------------

def delete_account(db: Session, store, sub: str, reason: str = "self") -> dict:
    """Remove an account: its stored files, then every row that carries its id. Returns what was removed.

    Refused for an operator and while one of the account's books is being graded. The files go
    first: if anything fails after that, the rows are still there and the request can be repeated,
    whereas rows gone and files left would strand photos nobody can reach to delete. Copies on the
    Mac replica are removed by the replica, from the tombstones written here (``capture_replica_deletions``).
    """
    from app.services import apple_grants, capture_replica_deletions
    from app.services.capture_intake import _opaque_user_key

    user = db.query(User).filter(User.sub == sub).with_for_update().first()
    if user is None:
        raise HTTPException(status_code=404, detail="Account not found")
    if sub in operator_ids():
        raise refusal(409, "operator_account", "An operator account cannot be deleted here.")
    theirs = [user.sub, user.id]
    tables = db_models.Base.metadata.tables
    jobs = tables["capture_jobs"]
    if db.execute(jobs.select().where(jobs.c.user_id.in_(theirs), jobs.c.state.in_(JOB_STATES_IN_PROGRESS)).limit(1)).first():
        raise refusal(409, "grading_in_progress", "A book is still being graded. Delete the account when it has finished.")

    manual_apple_revocation = apple_grants.revoke_for_account(db, user.id)
    remember_allowance(db, user)        # the one thing kept: a number under a one-way code of the email
    storage_key = _opaque_user_key(user.sub)
    # The Mac replica's copies go too: a tombstone per book, which the replica applies and confirms.
    submissions = tables["capture_submissions"]
    capture_replica_deletions.record(db, db.execute(select(submissions.c.user_id, submissions.c.id).where(
        submissions.c.user_id.in_(theirs))).all(), "account_deleted")
    keys = set(store.list_keys(f"users/{storage_key}/"))
    for table, columns in (("capture_assets", ("object_key",)), ("capture_artifacts", ("object_key",)),
                           ("capture_jobs", ("manifest_object_key", "result_object_key", "durable_result_object_key"))):
        source = tables[table]
        for row in db.execute(source.select().where(source.c.user_id.in_(theirs))).mappings():
            keys.update(row[column] for column in columns if row[column])
    objects_deleted = sum(1 for key in sorted(keys) if store.delete(key))

    rows_deleted = {}
    # Hand-offs predate account resolution. Match linked identities before the sweep deletes them.
    identities = tables["oauth_identities"]
    handoffs = tables["oauth_handoffs"]
    owned_pairs = select(identities.c.provider, identities.c.subject).where(identities.c.user_id == user.id)
    count = db.execute(handoffs.delete().where(
        tuple_(handoffs.c.provider, handoffs.c.subject).in_(owned_pairs))).rowcount
    if count:
        rows_deleted[handoffs.name] = count
    for table in reversed(db_models.Base.metadata.sorted_tables):      # dependants first
        if "user_id" in table.c:
            count = db.execute(table.delete().where(table.c.user_id.in_(theirs))).rowcount
        else:       # a table with no account id of its own that hangs off one that has (price history of a comic)
            count = 0
            for key in table.foreign_keys:
                parent = key.column.table
                if "user_id" in parent.c:
                    owned = select(key.column).where(parent.c.user_id.in_(theirs))
                    count += db.execute(table.delete().where(key.parent.in_(owned))).rowcount
        if count:
            rows_deleted[table.name] = count
    invites = tables["invite_codes"]
    db.execute(invites.update().where(invites.c.used_by == user.sub).values(used_by=None))
    users = tables["users"]
    rows_deleted["users"] = db.execute(users.delete().where(users.c.id == user.id)).rowcount
    db.add(AccountDeletion(storage_key=storage_key, deleted_at=_now(), reason=reason, rows_deleted=rows_deleted,
                           objects_deleted=objects_deleted))
    db.commit()
    return {"rows_deleted": rows_deleted, "objects_deleted": objects_deleted,
            "manual_apple_revocation": manual_apple_revocation}

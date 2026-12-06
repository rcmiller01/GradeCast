"""Terms, the privacy notice and the optional training choice (alpha plan M1.6, decision D8).

**Documents.** The terms and the privacy notice are two files, ``terms.md`` and ``privacy.md``, in
``app/config/legal`` (or ``LEGAL_DOCUMENTS_DIR``). Each starts with a small header (``Title``,
``Version``, ``Status``), then a blank line, then the text. Sign-up is refused in strict mode until
both say ``Status: final`` and neither has a blank left to fill (``[[ ... ]]``).

**What is recorded.** ``account_consents`` is append-only. Sign-up adds three rows in the transaction
that creates the account: the terms version, the privacy version, and the training choice. Changing
the choice in Settings adds a row; nothing is overwritten.

**The rule for training use.** Whose audits may leave the database as training labels:

- an operator's (the owner's own work): always;
- a registered account's: only while its latest training choice is "yes";
- a registered account with no recorded choice: never;
- data under an id that is not a registered account at all (the owner's history from before
  accounts existed): unchanged, as before.

Every export of labels from the database goes through ``excluded_from_training``. It refuses to
answer when it cannot tell who the owner is, because guessing would silently drop the owner's own
audits from the export.
"""
import os
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterable, Optional

from sqlalchemy import inspect
from sqlalchemy.orm import Session

from app.core.route_policy import operator_ids
from app.models.db_models import AccountConsent, User

DEFAULT_DOCUMENTS_DIR = Path(__file__).resolve().parents[1] / "config" / "legal"
DOCUMENT_NAMES = ("terms", "privacy")
BLANK_MARK = "[["


class OwnerUnknown(RuntimeError):
    """The operator ids are not known here, so the owner's account cannot be told from a tester's."""


class TrainingUseRefused(RuntimeError):
    """This account has not agreed to training use."""


# --- the documents --------------------------------------------------------------------------------

def documents_dir() -> Path:
    return Path(os.getenv("LEGAL_DOCUMENTS_DIR") or DEFAULT_DOCUMENTS_DIR)


def documents(folder: Optional[Path] = None) -> dict:
    """{name: {name, title, version, status, text}} for the documents that exist."""
    found = {}
    for name in DOCUMENT_NAMES:
        path = Path(folder or documents_dir()) / f"{name}.md"
        if not path.is_file():
            continue
        head, _, text = path.read_text(encoding="utf-8").partition("\n\n")
        fields = dict((key.strip().lower(), value.strip()) for key, _, value in
                      (line.partition(":") for line in head.splitlines()) if value.strip())
        found[name] = {"name": name, "title": fields.get("title", name.title()), "version": fields.get("version", ""),
                       "status": fields.get("status", "draft").lower(), "text": text.strip()}
    return found


def ready(folder: Optional[Path] = None) -> bool:
    """True when both documents are final, versioned and have no blank left to fill."""
    found = documents(folder)
    return set(found) == set(DOCUMENT_NAMES) and all(
        item["status"] == "final" and item["version"] and BLANK_MARK not in item["text"] for item in found.values())


def current_versions(folder: Optional[Path] = None) -> dict:
    return {name: item["version"] for name, item in documents(folder).items()}


# --- what an account agreed to ----------------------------------------------------------------------

def _now() -> datetime:
    return datetime.now(timezone.utc)


def record_signup(db: Session, user_sub: str, terms_version: str, privacy_version: str, training_opt_in: bool) -> None:
    """Record the two acceptances and the training choice. The caller commits, with the new account."""
    now = _now()
    db.add_all([
        AccountConsent(user_id=user_sub, kind="terms", version=terms_version, granted=True, source="signup", recorded_at=now),
        AccountConsent(user_id=user_sub, kind="privacy", version=privacy_version, granted=True, source="signup", recorded_at=now),
        AccountConsent(user_id=user_sub, kind="training", version=privacy_version, granted=bool(training_opt_in),
                       source="signup", recorded_at=now),
    ])


def set_training_choice(db: Session, user_sub: str, opted_in: bool, source: str = "settings") -> None:
    """Add the account's new choice. Earlier choices stay on record."""
    db.add(AccountConsent(user_id=user_sub, kind="training", version=current_versions().get("privacy", ""),
                          granted=bool(opted_in), source=source, recorded_at=_now()))


def _latest_training_row(db: Session, user_sub: str) -> Optional[AccountConsent]:
    return (db.query(AccountConsent).filter(AccountConsent.user_id == user_sub, AccountConsent.kind == "training")
            .order_by(AccountConsent.id.desc()).first())


def training_choice(db: Session, user_sub: str) -> dict:
    row = _latest_training_row(db, user_sub)
    recorded = row.recorded_at if row else None
    if recorded is not None and recorded.tzinfo is None:
        recorded = recorded.replace(tzinfo=timezone.utc)
    return {"opted_in": bool(row.granted) if row else False, "recorded_at": recorded.isoformat() if recorded else None,
            "operator": user_sub in operator_ids()}


# --- the rule for training use -----------------------------------------------------------------------

def excluded_from_training(db: Session, owners: Optional[Iterable[str]] = None) -> set:
    """The registered accounts whose audits must not be exported as training labels.

    ``owners`` are the ids that count as the owner's; by default the operator ids from the
    environment. Raises ``OwnerUnknown`` when there are registered accounts and no owner is known.
    A database with no ``users`` table (an old offline snapshot) has no registered accounts.
    """
    tables = set(inspect(db.connection()).get_table_names())
    if User.__tablename__ not in tables:
        return set()
    registered = {sub for (sub,) in db.query(User.sub).all()}
    known = set(owners) if owners is not None else operator_ids()
    if registered and not known:
        raise OwnerUnknown(
            "No operator id is known here. Set OPERATOR_USER_IDS (or pass the owner's id) before exporting, "
            "or the owner's own audits would be skipped as if they belonged to an account that never opted in.")
    opted_in = {}
    if AccountConsent.__tablename__ in tables:
        for user_id, granted in (db.query(AccountConsent.user_id, AccountConsent.granted)
                                 .filter(AccountConsent.kind == "training").order_by(AccountConsent.id.asc()).all()):
            opted_in[user_id] = bool(granted)          # the latest row wins
    return {sub for sub in registered if sub not in known and not opted_in.get(sub, False)}


def may_train_on(db: Session, user_id: str, owners: Optional[Iterable[str]] = None) -> bool:
    return user_id not in excluded_from_training(db, owners)


def require_training_use(db: Session, user_id: str, owners: Optional[Iterable[str]] = None) -> None:
    if not may_train_on(db, user_id, owners):
        raise TrainingUseRefused("This account has not agreed to training use; its audits cannot be exported.")

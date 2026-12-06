"""SQLAlchemy ORM models for PostgreSQL database."""

from __future__ import annotations

import itertools
import time
from datetime import datetime
from typing import Any
from uuid import uuid4

from pgvector.sqlalchemy import Vector
from sqlalchemy import false as sa_false
from sqlalchemy import true as sa_true
from sqlalchemy import (
    JSON,
    BigInteger,
    Boolean,
    CheckConstraint,
    Column,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    Numeric,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy import Uuid as UUID  # dialect-agnostic: UUID on PostgreSQL, CHAR(32) on the SQLite test database
from sqlalchemy.dialects.postgresql import ARRAY
from sqlalchemy.orm import relationship

from app.core.database import Base


def generate_uuid():
    """Generate UUID for primary keys."""
    return str(uuid4())


_change_counter = itertools.count(time.time_ns())


def next_change_seq() -> int:
    """Process-local stand-in for the change feed position.

    On PostgreSQL the ``collection_change_seq`` sequence and the BEFORE INSERT OR UPDATE
    trigger from migration 026 overwrite this value, so every write path (ORM, bulk Core
    update, raw SQL) gets a database-assigned position. This callable only numbers rows
    where there is no trigger (the SQLite test database).
    """
    return next(_change_counter)


class ProviderCredential(Base):
    """Ciphertext only; encryption key is managed outside the database."""

    __tablename__ = "provider_credentials"
    user_id = Column(String(100), primary_key=True)
    provider = Column(String(30), primary_key=True)
    ciphertext = Column(Text, nullable=False)
    suffix = Column(String(4), nullable=False)
    updated_at = Column(DateTime(timezone=True), nullable=False)
    # What the live check found (services/own_key.py, migration 037). NULL state: stored before keys were checked.
    state = Column(String(20), nullable=True)
    checked_at = Column(DateTime(timezone=True), nullable=True)
    detail = Column(JSON, nullable=True)


class Collection(Base):
    """Collections table - replaces IndexedDB collection store."""

    __tablename__ = "collections"

    id = Column(UUID(as_uuid=False), primary_key=True, default=generate_uuid)
    user_id = Column(String(100), nullable=False, index=True)

    # Comic identity
    title = Column(Text, nullable=False, index=True)
    issue_number = Column(Text)
    publisher = Column(Text)
    year = Column(Integer)
    volume = Column(Text)
    variant = Column(Text)
    gcd_issue_id = Column(Integer, index=True)

    # Collection state
    state = Column(String(20), nullable=False, default="owned", index=True)
    state_details = Column(JSON)  # acquisition_cost, sale_price, location, etc.

    # Grading information
    grade = Column(Numeric(3, 1))
    grade_source = Column(String(20))
    grade_confidence = Column(Numeric(3, 2))
    certification_number = Column(Text)
    grading_state = Column(String(20), default="fuzzy")

    # Premium job linkage (idempotent upsert key for auto-save on finalize)
    job_id = Column(String(36), unique=True, index=True)

    # Multiple copies support
    copy_id = Column(String(50))

    # Images
    cover_image_url = Column(Text)
    cover_embedding = Column(Vector(1536))  # pgvector for similarity search

    # Pricing
    fmv_value = Column(Numeric(10, 2))
    fmv_currency = Column(String(10), default="USD")
    fmv_last_updated = Column(DateTime(timezone=True))
    purchase_price = Column(Numeric(10, 2))
    purchase_date = Column(DateTime(timezone=True))

    # Additional data
    notes = Column(Text)
    tags = Column(ARRAY(Text).with_variant(JSON(), "sqlite"))  # JSON on the SQLite test database
    extra_data = Column(JSON)  # Renamed from 'metadata' (reserved by SQLAlchemy)

    # Soft delete: set while the comic sits in Recently deleted (30 days). Every ORM
    # read hides these rows (see app/core/database.py); only app/services/recently_deleted.py
    # opts back in with execution_options(include_deleted=True).
    deleted_at = Column(DateTime(timezone=True), index=True)

    # Change feed position (mobile/wire_contract_v1.md, "Collection change feed"): set by the
    # database trigger on every insert and update; shared sequence with collection_events.
    change_seq = Column(BigInteger, nullable=False, default=next_change_seq, onupdate=next_change_seq)

    # When each user-editable field was last edited (client time, clamped to server time):
    # {"notes": "<iso>", ...}. Decides "newest edit wins" for edits that arrive out of order.
    field_edited_at = Column(JSON)

    # Timestamps
    created_at = Column(
        DateTime(timezone=True), default=datetime.utcnow, nullable=False
    )
    updated_at = Column(
        DateTime(timezone=True),
        default=datetime.utcnow,
        onupdate=datetime.utcnow,
        nullable=False,
    )

    # Constraints
    __table_args__ = (
        Index("ix_collections_user_change_seq", "user_id", "change_seq"),
        CheckConstraint(
            "state IN ('owned', 'wishlist', 'disposed')", name="valid_state"
        ),
        CheckConstraint(
            "grade_source IN ('ai_fuzzy', 'ai_full', 'ai_premium', 'manual', 'certified')",
            name="valid_grade_source",
        ),
        CheckConstraint(
            "grading_state IN ('fuzzy', 'full', 'premium', 'regraded')",
            name="valid_grading_state",
        ),
    )

    # Relationships
    scans = relationship(
        "Scan", back_populates="collection_item", cascade="all, delete-orphan"
    )
    fmv_history = relationship(
        "FMVHistory", back_populates="collection_item", cascade="all, delete-orphan"
    )
    cover_images = relationship(
        "CollectionCoverImage",
        back_populates="collection_item",
        cascade="all, delete-orphan",
    )



class CollectionEvent(Base):
    """Append-only collection activity log (deleted, restored, purged).

    item_id has no foreign key on purpose: entries must outlive a hard delete.
    """

    __tablename__ = "collection_events"

    id = Column(UUID(as_uuid=False), primary_key=True, default=generate_uuid)
    user_id = Column(String(100), nullable=False, index=True)
    item_id = Column(String(36), index=True)
    event = Column(String(40), nullable=False)
    at = Column(DateTime(timezone=True), default=datetime.utcnow, nullable=False, index=True)
    detail = Column(JSON)
    change_seq = Column(BigInteger, nullable=False, default=next_change_seq, onupdate=next_change_seq)

    __table_args__ = (Index("ix_collection_events_user_change_seq", "user_id", "change_seq"),)


class CollectionOp(Base):
    """A write operation already applied for an account, keyed by the client's op_id.

    A retry of the same op_id returns the stored result instead of applying it again.
    """

    __tablename__ = "collection_ops"

    user_id = Column(String(100), primary_key=True)
    op_id = Column(String(64), primary_key=True)
    type = Column(String(20), nullable=False)
    item_id = Column(String(36))
    result = Column(JSON, nullable=False)
    created_at = Column(DateTime(timezone=True), default=datetime.utcnow, nullable=False, index=True)


class GCDCleanCoverRef(Base):
    """Catalog clean-cover references keyed to local GCD issue metadata."""

    __tablename__ = "gcd_clean_cover_refs"

    id = Column(UUID(as_uuid=False), primary_key=True, default=generate_uuid)
    gcd_issue_id = Column(Integer, nullable=False, index=True)
    gcd_series_id = Column(Integer, index=True)
    side = Column(String(10), nullable=False, index=True)

    provider = Column(String(50), nullable=False)
    source_url = Column(Text, nullable=False)
    image_uri = Column(Text)
    local_cache_path = Column(Text)
    image_sha256 = Column(String(64), index=True)

    width = Column(Integer)
    height = Column(Integer)
    variant_name = Column(Text)
    variant_number = Column(Text)

    match_status = Column(String(30), nullable=False, default="pending", index=True)
    match_confidence = Column(Float)
    verified_at = Column(DateTime(timezone=True))
    notes = Column(Text)
    extra_data = Column(JSON)

    created_at = Column(
        DateTime(timezone=True), default=datetime.utcnow, nullable=False, index=True
    )
    updated_at = Column(
        DateTime(timezone=True),
        default=datetime.utcnow,
        onupdate=datetime.utcnow,
        nullable=False,
    )

    __table_args__ = (
        CheckConstraint("side IN ('front', 'back')", name="valid_clean_cover_side"),
        CheckConstraint(
            "match_status IN ('pending', 'verified', 'rejected', 'needs_review')",
            name="valid_clean_cover_match_status",
        ),
        UniqueConstraint(
            "gcd_issue_id",
            "side",
            "source_url",
            name="uq_gcd_clean_cover_issue_side_source",
        ),
    )


class CollectionCoverImage(Base):
    """User-owned front/back cover image pointers for collection copies."""

    __tablename__ = "collection_cover_images"

    id = Column(UUID(as_uuid=False), primary_key=True, default=generate_uuid)
    collection_item_id = Column(
        UUID(as_uuid=False),
        ForeignKey("collections.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    user_id = Column(String(100), nullable=False, index=True)
    gcd_issue_id = Column(Integer, index=True)
    side = Column(String(10), nullable=False, index=True)

    image_uri = Column(Text, nullable=False)
    storage_backend = Column(String(30), nullable=False, default="local")
    mime_type = Column(String(100))
    file_size_bytes = Column(Integer)
    width = Column(Integer)
    height = Column(Integer)
    image_sha256 = Column(String(64), index=True)

    capture_source = Column(String(40))
    capture_metadata = Column(JSON)
    is_primary = Column(Boolean, nullable=False, default=True, index=True)

    created_at = Column(
        DateTime(timezone=True), default=datetime.utcnow, nullable=False, index=True
    )
    updated_at = Column(
        DateTime(timezone=True),
        default=datetime.utcnow,
        onupdate=datetime.utcnow,
        nullable=False,
    )

    __table_args__ = (
        CheckConstraint(
            "side IN ('front', 'back')",
            name="valid_collection_cover_image_side",
        ),
        UniqueConstraint(
            "collection_item_id",
            "side",
            "image_sha256",
            name="uq_collection_cover_image_copy_side_hash",
        ),
    )

    collection_item = relationship("Collection", back_populates="cover_images")


class Scan(Base):
    """Scans/grading history table."""

    __tablename__ = "scans"

    id = Column(UUID(as_uuid=False), primary_key=True, default=generate_uuid)
    user_id = Column(String(100), nullable=False, index=True)
    collection_item_id = Column(
        UUID(as_uuid=False),
        ForeignKey("collections.id", ondelete="SET NULL"),
        index=True,
    )

    # Image data
    image_url = Column(Text, nullable=False)
    view = Column(String(20))  # 'front_cover', 'back_cover', 'interior', 'spine'

    # Grading results
    grade_result = Column(JSON, nullable=False)  # Full AnalysisResult
    defects = Column(JSON)
    dimension_scores = Column(JSON)

    # Confidence and quality
    confidence_score = Column(Numeric(3, 2))
    confidence_display = Column(String(50))
    grade_range = Column(JSON)

    # ROI data
    roi_data = Column(JSON)

    # Model metadata
    model_version = Column(String(50))
    mode = Column(String(20))

    created_at = Column(
        DateTime(timezone=True), default=datetime.utcnow, nullable=False, index=True
    )

    # Relationships
    collection_item = relationship("Collection", back_populates="scans")


class ComicIdentificationCache(Base):
    """Comic identification cache for GCD/API lookups."""

    __tablename__ = "comic_identification_cache"

    id = Column(UUID(as_uuid=False), primary_key=True, default=generate_uuid)

    # Identity keys
    title = Column(Text, nullable=False, index=True)
    issue_number = Column(Text)
    publisher = Column(Text)
    year = Column(Integer)
    volume = Column(Text)

    # External IDs
    metron_id = Column(Integer)
    gcd_id = Column(Integer, index=True)
    gcd_issue_id = Column(Integer, index=True)
    marvel_id = Column(Text)

    # Additional info
    cover_url = Column(Text)
    series_info = Column(JSON)
    extra_data = Column(JSON)  # Renamed from 'metadata' (reserved by SQLAlchemy)

    last_updated = Column(
        DateTime(timezone=True), default=datetime.utcnow, nullable=False
    )

    __table_args__ = (
        UniqueConstraint(
            "title", "issue_number", "publisher", "volume", name="unique_comic_identity"
        ),
    )


class FMVHistory(Base):
    """FMV history tracking - price snapshots over time."""

    __tablename__ = "fmv_history"

    id = Column(UUID(as_uuid=False), primary_key=True, default=generate_uuid)
    collection_item_id = Column(
        UUID(as_uuid=False),
        ForeignKey("collections.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )

    grade = Column(Numeric(3, 1))
    value = Column(Numeric(10, 2))
    currency = Column(String(10), default="USD")
    source = Column(String(50))  # 'ebay', 'gpa', 'heritage', 'manual'

    recorded_at = Column(
        DateTime(timezone=True), default=datetime.utcnow, nullable=False, index=True
    )

    # Relationships
    collection_item = relationship("Collection", back_populates="fmv_history")


class MarketDataPoint(Base):
    """Market data points - from existing migration 001."""

    __tablename__ = "market_data_points"

    id = Column(Integer, primary_key=True, autoincrement=True)
    source = Column(String(50), nullable=False)
    source_id = Column(String(100), nullable=False)
    title = Column(Text, nullable=False)
    issue_key = Column(String(100), index=True)
    grade = Column(String(20))
    price = Column(Numeric(10, 2), nullable=False)
    currency = Column(String(10), default="USD")
    date_sold = Column(DateTime(timezone=True), nullable=False, index=True)
    url = Column(Text)
    recorded_at = Column(
        DateTime(timezone=True), default=datetime.utcnow, nullable=False
    )

    __table_args__ = (
        UniqueConstraint("source", "source_id", name="unique_market_data"),
    )


class UserAccount(Base):
    """User accounts - from existing migration 002."""

    __tablename__ = "user_accounts"

    id = Column(Integer, primary_key=True, autoincrement=True)
    user_id = Column(String(100), nullable=False, unique=True, index=True)
    email = Column(String(255))
    tier = Column(String(20), nullable=False, default="free", index=True)
    tier_expires_at = Column(DateTime(timezone=True))
    created_at = Column(
        DateTime(timezone=True), default=datetime.utcnow, nullable=False
    )

    # Soft unlock tracking
    soft_unlock_active = Column(Boolean, default=False)
    soft_unlock_expires_at = Column(DateTime(timezone=True))

    __table_args__ = (
        CheckConstraint("tier IN ('free', 'pro', 'pro_plus')", name="valid_tier"),
    )


class UsageCounter(Base):
    """Usage counters - from existing migration 002."""

    __tablename__ = "usage_counters"

    id = Column(Integer, primary_key=True, autoincrement=True)
    user_id = Column(String(100), nullable=False)
    month = Column(String(7), nullable=False)  # YYYY-MM format

    # Grading counts
    fuzzy_grades = Column(Integer, default=0)
    full_grades = Column(Integer, default=0)

    # Collection metrics
    books_uploaded = Column(Integer, default=0)
    collection_size = Column(Integer, default=0)

    # Engagement tracking
    locked_panel_views = Column(Integer, default=0)

    __table_args__ = (
        UniqueConstraint("user_id", "month", name="unique_usage_month"),
        {"schema": None},
    )


class HostedBookLedger(Base):
    """Books an account may grade on our model key: grants, consumptions, refunds (migration 028).

    The balance is always computed from these rows, never stored. Partial unique indexes keep it
    honest under retries: one first-run grant per account, one consumption per job, and one
    consumption per submission (a book is charged once however many jobs it took; migration 029).
    """

    __tablename__ = "hosted_book_ledger"

    id = Column(Integer, primary_key=True, autoincrement=True)
    user_id = Column(String(100), nullable=False, index=True)
    kind = Column(String(16), nullable=False)
    books = Column(Integer, nullable=False)
    job_id = Column(String(64))
    submission_id = Column(String(36))
    reason = Column(String(64), nullable=False)
    created_at = Column(DateTime(timezone=True), nullable=False)

    __table_args__ = (
        CheckConstraint("kind IN ('grant', 'consume', 'refund')", name="hosted_book_kind"),
        CheckConstraint("books > 0", name="hosted_book_positive"),
        Index("uq_hosted_book_first_run", "user_id", unique=True,
              postgresql_where=Column("reason") == "first_run", sqlite_where=Column("reason") == "first_run"),
        Index("uq_hosted_book_consume_job", "job_id", unique=True,
              postgresql_where=Column("kind") == "consume", sqlite_where=Column("kind") == "consume"),
        Index("uq_hosted_book_consume_submission", "submission_id", unique=True,
              postgresql_where=Column("kind") == "consume", sqlite_where=Column("kind") == "consume"),
    )


class InviteCode(Base):
    """A sign-up code an operator issued (alpha plan M1.5, migration 030).

    Only the hash is stored; the code is shown once, when it is made. A code works once.
    """

    __tablename__ = "invite_codes"

    id = Column(String(36), primary_key=True, default=generate_uuid)
    code_hash = Column(String(64), nullable=False)
    label = Column(String(200))                      # the operator's own note: who it is for
    created_by = Column(String(100), nullable=False)
    created_at = Column(DateTime(timezone=True), nullable=False)
    expires_at = Column(DateTime(timezone=True))
    revoked_at = Column(DateTime(timezone=True))
    used_at = Column(DateTime(timezone=True))
    used_by = Column(String(100))                    # the new account's sub; cleared if that account is deleted

    __table_args__ = (Index("uq_invite_codes_code_hash", "code_hash", unique=True),)


class ServiceSwitch(Base):
    """A switch an operator can flip while the service runs (alpha plan M1.8, migration 033).

    ``intake_paused``: while on, ordinary accounts cannot start new grading jobs. The state is read
    from here on every admission, so a flip takes effect at once and holds across restarts.
    """

    __tablename__ = "service_switches"

    name = Column(String(40), primary_key=True)
    is_on = Column(Boolean, nullable=False, default=False)
    reason = Column(String(200))
    changed_by = Column(String(100))
    changed_at = Column(DateTime(timezone=True))


class WatchAlert(Base):
    """What the watch last said about one condition (alpha plan M1.8, migration 033), so an alert is
    sent when a problem starts, repeated only now and then while it lasts, and cleared once."""

    __tablename__ = "watch_alerts"

    key = Column(String(60), primary_key=True)
    active = Column(Boolean, nullable=False, default=False)
    since = Column(DateTime(timezone=True))
    last_sent_at = Column(DateTime(timezone=True))
    detail = Column(Text)


class BackupRun(Base):
    """One run of the nightly backup, as the backup itself reported it (alpha plan M1.8, migration 033).
    The watch reads the latest rows: how old the last good backup is and how many failed in a row."""

    __tablename__ = "backup_runs"

    id = Column(Integer, primary_key=True, autoincrement=True)
    finished_at = Column(DateTime(timezone=True), nullable=False, index=True)
    ok = Column(Boolean, nullable=False)
    offsite = Column(Boolean, nullable=False, default=False)     # did an encrypted copy leave the house?
    size_bytes = Column(BigInteger)
    free_gb = Column(Float)                                      # space left where the backups are kept
    detail = Column(String(300))


class AllowanceMemory(Base):
    """How many included books a deleted account had used, so that joining again with the same email
    does not renew them (Robert, 10 Nov 2026; migration 032).

    The key is a keyed one-way code of the email address, not the address. A row exists only while
    no account holds that address: sign-up carries the number into the new account and removes it.
    """

    __tablename__ = "allowance_memory"

    email_hash = Column(String(64), primary_key=True)
    books_used = Column(Integer, nullable=False)
    remembered_at = Column(DateTime(timezone=True), nullable=False)


class AccountConsent(Base):
    """What an account agreed to, and when (alpha plan M1.6, migration 031). Append-only.

    ``kind`` is ``terms`` or ``privacy`` (an accepted document version) or ``training`` (the optional
    choice to let photos and corrections improve the detectors; ``version`` is then the privacy notice
    in force). The latest ``training`` row is the account's current choice.
    """

    __tablename__ = "account_consents"

    id = Column(Integer, primary_key=True, autoincrement=True)
    user_id = Column(String(100), nullable=False, index=True)
    kind = Column(String(20), nullable=False)
    version = Column(String(64), nullable=False)
    granted = Column(Boolean, nullable=False)
    source = Column(String(20), nullable=False)      # signup | settings
    recorded_at = Column(DateTime(timezone=True), nullable=False)

    __table_args__ = (
        CheckConstraint("kind IN ('terms', 'privacy', 'training')", name="account_consent_kind"),
    )


class AccountDeletion(Base):
    """What was removed when an account was deleted (alpha plan M1.5, migration 030).

    It names no one. ``storage_key`` is the one-way key the account's files were stored under, kept
    so the same prefix can be purged from backups and replicas.
    """

    __tablename__ = "account_deletions"

    id = Column(String(36), primary_key=True, default=generate_uuid)
    storage_key = Column(String(64), nullable=False)
    deleted_at = Column(DateTime(timezone=True), nullable=False)
    reason = Column(String(20), nullable=False)      # self | operator
    rows_deleted = Column(JSON, nullable=False)      # {table: count}
    objects_deleted = Column(Integer, nullable=False)


class User(Base):
    """Users table - Cognito-style authentication."""

    __tablename__ = "users"

    id = Column(UUID(as_uuid=False), primary_key=True, default=generate_uuid)
    sub = Column(String(100), unique=True, nullable=False, index=True)

    # Identity
    email = Column(String(255), unique=True, nullable=False, index=True)
    email_verified = Column(Boolean, default=False)
    username = Column(String(100), unique=True, index=True)
    phone_number = Column(String(20))
    phone_number_verified = Column(Boolean, default=False)

    # Profile
    given_name = Column(String(100))
    family_name = Column(String(100))
    picture_url = Column(Text)

    # Account status
    enabled = Column(Boolean, default=True)
    account_status = Column(String(20), default="CONFIRMED")
    # "Your comic is ready" emails (alpha plan M2.3, migration 035). On unless the account turns them off.
    result_email_enabled = Column(Boolean, nullable=False, default=True, server_default=sa_true())

    # Security
    password_hash = Column(Text)
    mfa_enabled = Column(Boolean, default=False)
    mfa_secret = Column(Text)
    token_version = Column(Integer, nullable=False, default=0)

    # Timestamps
    created_at = Column(
        DateTime(timezone=True), default=datetime.utcnow, nullable=False
    )
    updated_at = Column(
        DateTime(timezone=True), default=datetime.utcnow, onupdate=datetime.utcnow
    )
    last_login_at = Column(DateTime(timezone=True))

    __table_args__ = (
        CheckConstraint(
            "account_status IN ('UNCONFIRMED', 'CONFIRMED', 'ARCHIVED', 'COMPROMISED', 'RESET_REQUIRED')",
            name="valid_account_status",
        ),
    )

    # Relationships
    refresh_tokens = relationship(
        "RefreshToken", back_populates="user", cascade="all, delete-orphan"
    )
    verification_tokens = relationship(
        "VerificationToken", back_populates="user", cascade="all, delete-orphan"
    )


class RefreshToken(Base):
    """Refresh tokens for JWT refresh flow."""

    __tablename__ = "refresh_tokens"

    id = Column(UUID(as_uuid=False), primary_key=True, default=generate_uuid)
    user_id = Column(
        UUID(as_uuid=False),
        ForeignKey("users.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )

    token_hash = Column(String(64), unique=True, nullable=False)
    family_id = Column(String(36), nullable=False, index=True, default=generate_uuid)
    parent_token_id = Column(String(36), nullable=True, index=True)
    replaced_by_token_id = Column(String(36), nullable=True, index=True)
    device_id = Column(String(100))
    user_agent = Column(Text)
    ip_address = Column(String(45))  # INET type represented as string

    expires_at = Column(DateTime(timezone=True), nullable=False, index=True)
    revoked_at = Column(DateTime(timezone=True))
    used_at = Column(DateTime(timezone=True))
    revoked_reason = Column(String(40))

    created_at = Column(
        DateTime(timezone=True), default=datetime.utcnow, nullable=False
    )

    # Relationships
    user = relationship("User", back_populates="refresh_tokens")


class VerificationToken(Base):
    """Email verification and password reset tokens."""

    __tablename__ = "verification_tokens"

    id = Column(UUID(as_uuid=False), primary_key=True, default=generate_uuid)
    user_id = Column(
        UUID(as_uuid=False),
        ForeignKey("users.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )

    token_hash = Column(String(64), unique=True, nullable=False)
    token_type = Column(String(20), nullable=False)

    expires_at = Column(DateTime(timezone=True), nullable=False, index=True)
    used_at = Column(DateTime(timezone=True))

    created_at = Column(
        DateTime(timezone=True), default=datetime.utcnow, nullable=False
    )

    __table_args__ = (
        CheckConstraint(
            "token_type IN ('email_verify', 'password_reset', 'mfa_setup')",
            name="valid_token_type",
        ),
    )

    # Relationships
    user = relationship("User", back_populates="verification_tokens")


class OAuthIdentity(Base):
    """A Google or Apple identity linked to an account (M5b, migration 040).

    ``(provider, subject)`` is the provider's stable id for the person; the email is what the token
    said when the identity was linked. The rows go with their account (``ON DELETE CASCADE``, and
    account deletion removes every row carrying the account's id).
    """

    __tablename__ = "oauth_identities"

    id = Column(String(36), primary_key=True, default=generate_uuid)
    user_id = Column(UUID(as_uuid=False), ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    apple_grants = Column(Text)  # Encrypted refresh tokens by Apple client ID.
    provider = Column(String(20), nullable=False)
    subject = Column(String(255), nullable=False)
    email = Column(String(255))
    created_at = Column(DateTime(timezone=True), nullable=False)
    last_used_at = Column(DateTime(timezone=True))

    __table_args__ = (UniqueConstraint("provider", "subject", name="uq_oauth_identities_provider_subject"),)


class OAuthHandoff(Base):
    """A one-time code from the browser hand-off page (M5b, migration 040).

    Holds the verified claims of a provider token for five minutes, with the app's challenge. Only the
    code's hash is stored; the app redeems the code with the verifier behind the challenge.
    """

    __tablename__ = "oauth_handoffs"

    code_hash = Column(String(64), primary_key=True)
    apple_authorization = Column(Text)  # Encrypted single-use code and client ID until redemption.
    provider = Column(String(20), nullable=False)
    subject = Column(String(255), nullable=False)
    email = Column(String(255))
    email_verified = Column(Boolean, nullable=False, default=False)
    google_hosted_domain_present = Column(Boolean, nullable=False, server_default=sa_false())
    given_name = Column(String(100))
    family_name = Column(String(100))
    challenge = Column(String(128), nullable=False)
    expires_at = Column(DateTime(timezone=True), nullable=False, index=True)
    used_at = Column(DateTime(timezone=True))


class GradingSession(Base):
    """Grading sessions - multi-image grading workflows."""

    __tablename__ = "grading_sessions"

    id = Column(UUID(as_uuid=False), primary_key=True, default=generate_uuid)
    user_id = Column(String(100), nullable=False, index=True)

    # Session metadata
    session_name = Column(String(255))
    description = Column(Text)
    status = Column(String(20), default="in_progress", index=True)

    # Comic identity (optional)
    title = Column(Text)
    issue_number = Column(Text)
    publisher = Column(Text)
    year = Column(Integer)
    gcd_issue_id = Column(Integer)

    # Aggregate grading results
    final_grade = Column(Numeric(3, 1))
    grade_confidence = Column(Numeric(3, 2))
    defect_count = Column(Integer, default=0)

    # Session settings
    settings = Column(JSON)

    # Timestamps
    created_at = Column(
        DateTime(timezone=True), default=datetime.utcnow, nullable=False, index=True
    )
    updated_at = Column(
        DateTime(timezone=True), default=datetime.utcnow, onupdate=datetime.utcnow
    )
    completed_at = Column(DateTime(timezone=True))

    __table_args__ = (
        CheckConstraint(
            "status IN ('in_progress', 'completed', 'archived')",
            name="valid_session_status",
        ),
    )

    # Relationships
    images = relationship(
        "SessionImage", back_populates="session", cascade="all, delete-orphan"
    )


class SessionImage(Base):
    """Session images - images uploaded to grading sessions."""

    __tablename__ = "session_images"

    id = Column(UUID(as_uuid=False), primary_key=True, default=generate_uuid)
    session_id = Column(
        UUID(as_uuid=False),
        ForeignKey("grading_sessions.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    user_id = Column(String(100), nullable=False, index=True)

    # Image data
    image_url = Column(Text, nullable=False)
    image_type = Column(String(20), nullable=False)
    processing_status = Column(String(20), default="pending")

    # Grading results
    detected_defects = Column(JSON)
    grade_result = Column(JSON)
    model_version = Column(String(50))

    # Image metadata
    original_filename = Column(String(255))
    file_size_bytes = Column(Integer)
    width = Column(Integer)
    height = Column(Integer)

    # Timestamps
    uploaded_at = Column(
        DateTime(timezone=True), default=datetime.utcnow, nullable=False, index=True
    )
    processed_at = Column(DateTime(timezone=True))

    __table_args__ = (
        CheckConstraint(
            "image_type IN ('front_cover', 'back_cover', 'interior', 'spine', 'other')",
            name="valid_image_type",
        ),
        CheckConstraint(
            "processing_status IN ('pending', 'processing', 'completed', 'failed')",
            name="valid_processing_status",
        ),
    )

    # Relationships
    session = relationship("GradingSession", back_populates="images")


class Annotation(Base):
    """Annotations - VLM/YOLO training datasets."""

    __tablename__ = "annotations"

    id = Column(UUID(as_uuid=False), primary_key=True, default=generate_uuid)
    user_id = Column(String(100), nullable=False, index=True)

    # Annotation metadata
    annotation_name = Column(String(255))
    dataset_version = Column(String(50), index=True)
    annotation_type = Column(String(20), nullable=False)

    # COCO format data
    coco_data = Column(JSON, nullable=False)

    # Statistics
    image_count = Column(Integer)
    annotation_count = Column(Integer)
    defect_types_count = Column(Integer)

    # Timestamps
    created_at = Column(
        DateTime(timezone=True), default=datetime.utcnow, nullable=False, index=True
    )
    updated_at = Column(
        DateTime(timezone=True), default=datetime.utcnow, onupdate=datetime.utcnow
    )

    __table_args__ = (
        CheckConstraint(
            "annotation_type IN ('vlm', 'yolo', 'human_corrected', 'hybrid')",
            name="valid_annotation_type",
        ),
    )


class Export(Base):
    """Exports - PDF reports, CSV exports, backups."""

    __tablename__ = "exports"

    id = Column(UUID(as_uuid=False), primary_key=True, default=generate_uuid)
    user_id = Column(String(100), nullable=False, index=True)

    # Export metadata
    export_type = Column(String(20), nullable=False)
    export_format = Column(String(20))

    # Related entity
    entity_type = Column(String(50))
    entity_id = Column(UUID(as_uuid=False))

    # File information
    file_url = Column(Text)
    file_size_bytes = Column(Integer)

    # Export settings
    settings = Column(JSON)

    # Status
    status = Column(String(20), default="pending", index=True)
    error_message = Column(Text)

    # Timestamps
    created_at = Column(
        DateTime(timezone=True), default=datetime.utcnow, nullable=False, index=True
    )
    completed_at = Column(DateTime(timezone=True))
    expires_at = Column(DateTime(timezone=True), index=True)

    __table_args__ = (
        CheckConstraint(
            "export_type IN ('pdf_report', 'csv_collection', 'json_backup', 'coco_annotations')",
            name="valid_export_type",
        ),
        CheckConstraint(
            "status IN ('pending', 'processing', 'completed', 'failed')",
            name="valid_export_status",
        ),
    )


# ---------------------------------------------------------------------------
# Premium grade records (versioned, draft → confirm workflow)
# ---------------------------------------------------------------------------


class PremiumGradeRecord(Base):
    """Versioned premium grade results with draft→confirm workflow."""

    __tablename__ = "premium_grade_records"

    id = Column(UUID(as_uuid=False), primary_key=True, default=generate_uuid)
    user_id = Column(String(100), nullable=False, index=True)
    comic_id = Column(String(100), nullable=False, index=True)
    submission_id = Column(String(36), nullable=True, index=True)
    collection_item_id = Column(
        UUID(as_uuid=False),
        ForeignKey("collections.id", ondelete="SET NULL"),
        index=True,
        nullable=True,
    )

    # Status: draft → confirmed → superseded
    status = Column(String(20), nullable=False, default="draft", index=True)

    # Grade output (full PremiumGradeResult JSON)
    grade_result = Column(JSON, nullable=False)
    current_grade = Column(Numeric(3, 1))
    potential_grade = Column(Numeric(3, 1))
    grade_confidence = Column(Numeric(3, 2))

    # Model versioning
    model_versions = Column(JSON, nullable=False)
    # {"yolo_sha256": "833403D0...", "m2f_sha256": "26543564...",
    #  "vlm_model": "claude-haiku-4-5-20251001"}

    policy_version = Column(String(20), nullable=False)
    # "v4" — matches STABLE_BASELINE.md

    # Telemetry snapshot
    telemetry_snapshot = Column(JSON)
    # {"vlm_calls": 7, "vlm_ms": 18200, "budget_expanded": false,
    #  "capped": false, "cap_reason": null, "pipeline_ms": 22500}

    # Versioning
    version = Column(Integer, nullable=False, default=1)
    previous_version_id = Column(
        UUID(as_uuid=False),
        ForeignKey("premium_grade_records.id", ondelete="SET NULL"),
        nullable=True,
    )

    confirmed_at = Column(DateTime(timezone=True), nullable=True)
    created_at = Column(
        DateTime(timezone=True), default=datetime.utcnow, nullable=False
    )
    updated_at = Column(
        DateTime(timezone=True),
        default=datetime.utcnow,
        onupdate=datetime.utcnow,
        nullable=False,
    )

    __table_args__ = (
        CheckConstraint(
            "status IN ('draft', 'confirmed', 'superseded')",
            name="valid_grade_status",
        ),
    )

    # Relationships
    feedbacks = relationship(
        "GradeFeedback",
        back_populates="grade_record",
        cascade="all, delete-orphan",
    )


class GradeFeedback(Base):
    """User feedback on premium grades — gold data for future tuning."""

    __tablename__ = "grade_feedback"

    id = Column(UUID(as_uuid=False), primary_key=True, default=generate_uuid)
    grade_record_id = Column(
        UUID(as_uuid=False),
        ForeignKey("premium_grade_records.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    user_id = Column(String(100), nullable=False, index=True)

    # Feedback type: incorrect_grade, incorrect_defect, missing_defect, false_positive
    feedback_type = Column(String(30), nullable=False)
    defect_id = Column(String(100), nullable=True)  # specific defect if applicable
    notes = Column(Text, nullable=True)

    created_at = Column(
        DateTime(timezone=True), default=datetime.utcnow, nullable=False
    )

    __table_args__ = (
        CheckConstraint(
            "feedback_type IN ('incorrect_grade', 'incorrect_defect', "
            "'missing_defect', 'false_positive')",
            name="valid_feedback_type",
        ),
    )

    # Relationships
    grade_record = relationship("PremiumGradeRecord", back_populates="feedbacks")


class VlmUsageLog(Base):
    """Per-call VLM token usage for cost tracking and daily budget guardrail."""

    __tablename__ = "vlm_usage_log"

    id = Column(UUID(as_uuid=False), primary_key=True, default=generate_uuid)
    user_id = Column(String(100), nullable=True, index=True)

    model = Column(String(100), nullable=False)
    input_tokens = Column(Integer, nullable=False, default=0)
    output_tokens = Column(Integer, nullable=False, default=0)
    estimated_cost_usd = Column(Numeric(10, 6), nullable=False, default=0)
    # Haiku pricing: $0.80/MTok input, $4.00/MTok output

    context = Column(
        String(50), nullable=True
    )  # premium_defect, premium_holistic, etc.
    created_at = Column(
        DateTime(timezone=True), default=datetime.utcnow, nullable=False, index=True
    )


# ---------------------------------------------------------------------------
# Human audit sessions and append-only RL event capture
# ---------------------------------------------------------------------------


class AuditSession(Base):
    """Human QA audit session for cover-level model review."""

    __tablename__ = "audit_sessions"

    id = Column(UUID(as_uuid=False), primary_key=True, default=generate_uuid)
    audit_session_id = Column(String(512), nullable=False, unique=True)
    user_id = Column(String(100), nullable=False, index=True)
    submission_id = Column(String(36), nullable=True, index=True)

    collection_item_id = Column(String(100), nullable=True, index=True)
    gcd_issue_id = Column(Integer, nullable=True, index=True)
    rl_group_id = Column(String(100), nullable=True, index=True)
    rl_group_index = Column(Integer, nullable=True, index=True)
    rl_group_size = Column(Integer, nullable=True)
    title = Column(Text, nullable=True)
    issue = Column(Text, nullable=True)
    view = Column(String(30), nullable=False, index=True)

    # Comic identity/slab metadata surfaced for audit-side human review + edits
    # (WO-2026-07-17-A). Named `comic_metadata` rather than `metadata` because
    # SQLAlchemy's declarative Base reserves the `metadata` attribute name.
    comic_metadata = Column(JSON, nullable=True)
    metadata_edits = Column(JSON, nullable=True)

    image_url = Column(Text, nullable=True)
    reference_label = Column(Text, nullable=True)
    submitted_cover_image_uri = Column(Text, nullable=True)
    clean_reference_image_uri = Column(Text, nullable=True)

    pipeline_version = Column(String(100), nullable=True)
    source_models = Column(JSON, nullable=True)
    page_color = Column(String(40), nullable=False, default="unknown")
    reviewer_id = Column(String(100), nullable=True, index=True)

    sync_state = Column(String(20), nullable=False, default="synced", index=True)
    status = Column(String(20), nullable=False, default="active", index=True)

    created_at_client = Column(DateTime(timezone=True), nullable=True)
    updated_at_client = Column(DateTime(timezone=True), nullable=True)
    created_at = Column(
        DateTime(timezone=True), default=datetime.utcnow, nullable=False, index=True
    )
    updated_at = Column(
        DateTime(timezone=True),
        default=datetime.utcnow,
        onupdate=datetime.utcnow,
        nullable=False,
    )

    __table_args__ = (
        CheckConstraint(
            "view IN ('front_flat', 'back_flat', 'front_angled', "
            "'back_angled', 'centerfold')",
            name="valid_audit_session_view",
        ),
        CheckConstraint(
            "sync_state IN ('local', 'queued', 'synced', 'conflict')",
            name="valid_audit_session_sync_state",
        ),
        CheckConstraint(
            "status IN ('active', 'complete', 'archived')",
            name="valid_audit_session_status",
        ),
    )

    proposals = relationship(
        "AuditProposal",
        back_populates="session",
        cascade="all, delete-orphan",
    )
    events = relationship(
        "AuditEvent",
        back_populates="session",
        cascade="all, delete-orphan",
    )


class AuditProposal(Base):
    """Current proposal snapshot for an audit session."""

    __tablename__ = "audit_proposals"

    id = Column(UUID(as_uuid=False), primary_key=True, default=generate_uuid)
    audit_session_id = Column(
        String(512),
        ForeignKey("audit_sessions.audit_session_id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    proposal_id = Column(String(100), nullable=False)
    user_id = Column(String(100), nullable=False, index=True)

    proposal_order = Column(Integer, nullable=True)
    family = Column(String(100), nullable=True, index=True)
    original_family = Column(String(100), nullable=True)
    severity_band = Column(Integer, nullable=True)
    original_severity_band = Column(Integer, nullable=True)
    polygon = Column(JSON, nullable=True)
    original_polygon = Column(JSON, nullable=True)
    bbox = Column(JSON, nullable=True)
    original_bbox = Column(JSON, nullable=True)
    status = Column(String(30), nullable=False, default="pending", index=True)
    original_status = Column(String(30), nullable=True)
    source = Column(String(40), nullable=True)
    pressability = Column(String(40), nullable=True)
    color_break = Column(Boolean, nullable=True)
    defect_count = Column(Integer, nullable=True)
    attachment_state = Column(String(30), nullable=True)
    dino = Column(JSON, nullable=True)
    vlm = Column(JSON, nullable=True)
    vlm_notes = Column(Text, nullable=True)
    original_vlm_notes = Column(Text, nullable=True)
    vlm_review_reasons = Column(JSON, nullable=True)
    original_vlm_review_reasons = Column(JSON, nullable=True)
    reviewer_note = Column(Text, nullable=True)
    rejection_reason = Column(String(40), nullable=True)
    duplicate_resolution = Column(String(30), nullable=True)
    canonical_duplicate_audit_session_id = Column(String(512), nullable=True)
    canonical_duplicate_proposal_id = Column(String(100), nullable=True)

    updated_at_client = Column(DateTime(timezone=True), nullable=True)
    created_at = Column(
        DateTime(timezone=True), default=datetime.utcnow, nullable=False, index=True
    )
    updated_at = Column(
        DateTime(timezone=True),
        default=datetime.utcnow,
        onupdate=datetime.utcnow,
        nullable=False,
    )

    __table_args__ = (
        UniqueConstraint(
            "audit_session_id",
            "proposal_id",
            name="uq_audit_proposals_session_proposal",
        ),
        CheckConstraint(
            "status IN ('pending', 'accepted', 'rejected', 'needs_review')",
            name="valid_audit_proposal_status",
        ),
        CheckConstraint(
            "(severity_band IS NULL OR severity_band BETWEEN 1 AND 5) "
            "AND (original_severity_band IS NULL OR original_severity_band BETWEEN 1 AND 5)",
            name="valid_audit_proposal_severity_band",
        ),
        CheckConstraint(
            "rejection_reason IS NULL OR rejection_reason IN "
            "('nothing_there', 'artwork', 'wrong_type', 'wrong_extent', "
            "'photo_artifact', 'rejected_duplicate', 'other')",
            name="valid_audit_proposal_rejection_reason",
        ),
        CheckConstraint(
            "rejection_reason IS NULL OR status = 'rejected'",
            name="valid_audit_proposal_rejection_status",
        ),
        CheckConstraint(
            "(rejection_reason = 'rejected_duplicate' AND "
            "((duplicate_resolution = 'needs_canonical' AND "
            "canonical_duplicate_audit_session_id IS NULL AND "
            "canonical_duplicate_proposal_id IS NULL) OR "
            "(duplicate_resolution = 'linked' AND "
            "canonical_duplicate_audit_session_id IS NOT NULL AND "
            "canonical_duplicate_proposal_id IS NOT NULL))) OR "
            "((rejection_reason IS NULL OR rejection_reason <> 'rejected_duplicate') AND "
            "duplicate_resolution IS NULL AND "
            "canonical_duplicate_audit_session_id IS NULL AND "
            "canonical_duplicate_proposal_id IS NULL)",
            name="valid_audit_proposal_duplicate_link",
        ),
    )

    session = relationship("AuditSession", back_populates="proposals")


class AuditEvent(Base):
    """Append-only human QA event for RL/training data."""

    __tablename__ = "audit_events"

    id = Column(UUID(as_uuid=False), primary_key=True, default=generate_uuid)
    event_id = Column(String(100), nullable=False, unique=True)
    client_event_id = Column(String(100), nullable=False, unique=True)
    client_sequence = Column(Integer, nullable=True)
    audit_session_id = Column(
        String(512),
        ForeignKey("audit_sessions.audit_session_id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    user_id = Column(String(100), nullable=False, index=True)

    collection_item_id = Column(String(100), nullable=True, index=True)
    gcd_issue_id = Column(Integer, nullable=True, index=True)
    rl_group_id = Column(String(100), nullable=True, index=True)
    rl_group_index = Column(Integer, nullable=True, index=True)
    rl_group_size = Column(Integer, nullable=True)
    view = Column(String(30), nullable=False, index=True)
    proposal_id = Column(String(100), nullable=True, index=True)
    event_type = Column(String(60), nullable=False, index=True)

    created_at_client = Column(DateTime(timezone=True), nullable=False, index=True)
    created_at_server = Column(
        DateTime(timezone=True), default=datetime.utcnow, nullable=False, index=True
    )
    reviewer_id = Column(String(100), nullable=False, index=True)
    online_state = Column(String(20), nullable=False)
    source_models = Column(JSON, nullable=False)
    before_state = Column(JSON, nullable=True)
    after_state = Column(JSON, nullable=True)
    reason = Column(Text, nullable=True)
    page_color = Column(String(40), nullable=False, default="unknown")
    display = Column(JSON, nullable=False)
    sync_status = Column(String(20), nullable=False, default="synced", index=True)
    conflict_state = Column(String(60), nullable=False, default="none", index=True)
    request_payload = Column(JSON, nullable=False)

    __table_args__ = (
        CheckConstraint(
            "view IN ('front_flat', 'back_flat', 'front_angled', "
            "'back_angled', 'centerfold')",
            name="valid_audit_event_view",
        ),
        CheckConstraint(
            "online_state IN ('online', 'offline')",
            name="valid_audit_event_online_state",
        ),
        CheckConstraint(
            "sync_status IN ('queued', 'syncing', 'synced', 'failed', 'conflict')",
            name="valid_audit_event_sync_status",
        ),
        CheckConstraint(
            "client_sequence IS NULL OR client_sequence >= 0",
            name="valid_audit_event_client_sequence",
        ),
    )

    session = relationship("AuditSession", back_populates="events")


# ---------------------------------------------------------------------------
# Cross-view physical-defect identity (audit/training truth only)
# ---------------------------------------------------------------------------


class PhysicalDefectInstance(Base):
    """Current audit projection for one physical defect across captured views.

    This identity graph is deliberately disconnected from production grading.
    The append-only ``PhysicalDefectLinkEvent`` rows remain the source history;
    this table is only the current, reviewer-facing projection.
    """

    __tablename__ = "physical_defect_instances"

    id = Column(UUID(as_uuid=False), primary_key=True, default=generate_uuid)
    physical_defect_id = Column(String(100), nullable=False, unique=True)
    user_id = Column(String(100), nullable=False, index=True)
    physical_comic_id = Column(String(100), nullable=False, index=True)
    display_label = Column(String(160), nullable=False)
    canonical_family = Column(String(100), nullable=False, index=True)
    state = Column(String(30), nullable=False, default="active", index=True)
    link_status = Column(String(30), nullable=False, default="singleton", index=True)
    book_severity = Column(Integer, nullable=True)
    severity_basis_observation_id = Column(String(100), nullable=True)
    severity_evidence_view_slots = Column(JSON, nullable=False, default=list)
    created_at = Column(
        DateTime(timezone=True), default=datetime.utcnow, nullable=False
    )
    updated_at = Column(
        DateTime(timezone=True),
        default=datetime.utcnow,
        onupdate=datetime.utcnow,
        nullable=False,
    )

    __table_args__ = (
        UniqueConstraint(
            "user_id",
            "physical_comic_id",
            "display_label",
            name="uq_physical_defect_display_label",
        ),
        CheckConstraint(
            "state IN ('active', 'superseded')",
            name="valid_physical_defect_state",
        ),
        CheckConstraint(
            "link_status IN ('singleton', 'linked')",
            name="valid_physical_defect_link_status",
        ),
        CheckConstraint(
            "book_severity IS NULL OR book_severity BETWEEN 1 AND 5",
            name="valid_physical_defect_book_severity",
        ),
    )


class PhysicalDefectObservation(Base):
    """Stable view-local observation and its current physical-defect membership."""

    __tablename__ = "physical_defect_observations"

    id = Column(UUID(as_uuid=False), primary_key=True, default=generate_uuid)
    observation_id = Column(String(100), nullable=False, unique=True)
    user_id = Column(String(100), nullable=False, index=True)
    physical_comic_id = Column(String(100), nullable=False, index=True)
    audit_session_id = Column(
        String(512),
        ForeignKey("audit_sessions.audit_session_id", ondelete="RESTRICT"),
        nullable=False,
        index=True,
    )
    proposal_id = Column(String(100), nullable=False, index=True)
    view = Column(String(30), nullable=False, index=True)
    family = Column(String(100), nullable=False, index=True)
    view_severity = Column(Integer, nullable=True)
    source_kind = Column(String(30), nullable=False)
    membership_state = Column(
        String(30), nullable=False, default="needs_review", index=True
    )
    physical_defect_id = Column(
        String(100),
        ForeignKey("physical_defect_instances.physical_defect_id", ondelete="RESTRICT"),
        nullable=True,
        index=True,
    )
    created_at = Column(
        DateTime(timezone=True), default=datetime.utcnow, nullable=False
    )
    updated_at = Column(
        DateTime(timezone=True),
        default=datetime.utcnow,
        onupdate=datetime.utcnow,
        nullable=False,
    )

    __table_args__ = (
        UniqueConstraint(
            "audit_session_id",
            "proposal_id",
            name="uq_physical_defect_observation_proposal",
        ),
        CheckConstraint(
            "view IN ('front_flat', 'back_flat', 'front_angled', "
            "'back_angled', 'centerfold')",
            name="valid_physical_defect_observation_view",
        ),
        CheckConstraint(
            "source_kind IN ('automatic', 'human_added')",
            name="valid_physical_defect_observation_source",
        ),
        CheckConstraint(
            "membership_state IN ('assigned', 'needs_review')",
            name="valid_physical_defect_membership_state",
        ),
        CheckConstraint(
            "(membership_state = 'assigned' AND physical_defect_id IS NOT NULL) OR "
            "(membership_state = 'needs_review' AND physical_defect_id IS NULL)",
            name="valid_physical_defect_membership_target",
        ),
        CheckConstraint(
            "view_severity IS NULL OR view_severity BETWEEN 1 AND 5",
            name="valid_physical_defect_view_severity",
        ),
    )


class PhysicalDefectLinkEvent(Base):
    """Append-only, idempotent audit event for physical-defect graph changes."""

    __tablename__ = "physical_defect_link_events"

    id = Column(UUID(as_uuid=False), primary_key=True, default=generate_uuid)
    event_id = Column(String(100), nullable=False, unique=True)
    client_event_id = Column(String(100), nullable=False, unique=True)
    user_id = Column(String(100), nullable=False, index=True)
    physical_comic_id = Column(String(100), nullable=False, index=True)
    event_type = Column(String(60), nullable=False, index=True)
    actor_id = Column(String(100), nullable=False, index=True)
    source_observation_ids = Column(JSON, nullable=False)
    before_instance_ids = Column(JSON, nullable=False)
    after_instance_ids = Column(JSON, nullable=False)
    link_method = Column(String(40), nullable=False)
    policy_version = Column(String(100), nullable=True)
    model_version = Column(String(160), nullable=True)
    activation_threshold = Column(Float, nullable=True)
    link_confidence = Column(Float, nullable=True)
    reason = Column(Text, nullable=True)
    before_state = Column(JSON, nullable=False)
    after_state = Column(JSON, nullable=False)
    created_at_client = Column(DateTime(timezone=True), nullable=False, index=True)
    created_at_server = Column(
        DateTime(timezone=True), default=datetime.utcnow, nullable=False, index=True
    )
    request_payload = Column(JSON, nullable=False)

    __table_args__ = (
        CheckConstraint(
            "event_type IN ('physical_defect_created', 'observation_linked', "
            "'observation_unlinked', 'instances_merged', 'instance_split', "
            "'link_marked_review', 'book_severity_resolved')",
            name="valid_physical_defect_link_event_type",
        ),
        CheckConstraint(
            "link_method IN ('human', 'system_singleton', 'automatic_suggestion')",
            name="valid_physical_defect_link_method",
        ),
        CheckConstraint(
            "activation_threshold IS NULL OR "
            "(activation_threshold >= 0 AND activation_threshold <= 1)",
            name="valid_physical_defect_activation_threshold",
        ),
        CheckConstraint(
            "link_confidence IS NULL OR (link_confidence >= 0 AND link_confidence <= 1)",
            name="valid_physical_defect_link_confidence",
        ),
    )


# ---------------------------------------------------------------------------
# Durable mobile capture intake and replication
# ---------------------------------------------------------------------------


class CaptureSubmission(Base):
    """Owner-scoped five-slot mobile capture lifecycle."""

    __tablename__ = "capture_submissions"

    id = Column(String(36), primary_key=True, default=generate_uuid)
    user_id = Column(String(100), nullable=False, index=True)
    client_submission_id = Column(String(100), nullable=False)
    capture_plan = Column(String(60), nullable=False, default="raw_premium_v2")
    contract_version = Column(String(40), nullable=False, default="capture_v1")
    state = Column(String(30), nullable=False, default="draft", index=True)
    device_metadata = Column(JSON, nullable=False, default=dict)
    comic_id = Column(String(100), nullable=True, index=True)
    identity_snapshot = Column(JSON, nullable=True)
    # The owner's own correction of what comic this is, with a ledger of each change (alpha plan
    # M2.7, migration 036). It never replaces identity_snapshot, which is what the worker read.
    identity_correction = Column(JSON, nullable=True)
    dataset_use_allowed = Column(Boolean, nullable=False, default=False)
    retention_state = Column(String(30), nullable=False, default="unreviewed")
    created_at = Column(
        DateTime(timezone=True), default=datetime.utcnow, nullable=False
    )
    updated_at = Column(
        DateTime(timezone=True),
        default=datetime.utcnow,
        onupdate=datetime.utcnow,
        nullable=False,
    )
    completed_at = Column(DateTime(timezone=True), nullable=True)
    protected_at = Column(DateTime(timezone=True), nullable=True)

    __table_args__ = (
        UniqueConstraint(
            "user_id",
            "client_submission_id",
            name="uq_capture_submission_user_client",
        ),
        CheckConstraint(
            "state IN ('draft', 'archived', 'queued', 'processing', "
            "'audit_ready', 'failed', 'protected')",
            name="valid_capture_submission_state",
        ),
        CheckConstraint(
            "retention_state IN ('unreviewed', 'audited', 'gold_eligible', 'excluded')",
            name="valid_capture_retention_state",
        ),
    )

    assets = relationship(
        "CaptureAsset",
        back_populates="submission",
        cascade="all, delete-orphan",
    )
    artifacts = relationship(
        "CaptureArtifact",
        back_populates="submission",
        cascade="all, delete-orphan",
    )
    events = relationship(
        "CaptureEvent",
        back_populates="submission",
        cascade="all, delete-orphan",
    )
    jobs = relationship(
        "CaptureJob",
        back_populates="submission",
        cascade="all, delete-orphan",
    )
    replication_receipts = relationship(
        "CaptureReplicationReceipt",
        back_populates="submission",
        cascade="all, delete-orphan",
    )


class CaptureAuditReview(Base):
    """Versioned account-owned review workspace, separate from GPU job state."""

    __tablename__ = "capture_audit_reviews"

    submission_id = Column(
        String(36),
        ForeignKey("capture_submissions.id", ondelete="CASCADE"),
        primary_key=True,
    )
    user_id = Column(String(100), nullable=False, index=True)
    job_id = Column(String(36), nullable=False)
    version = Column(Integer, nullable=False)
    state = Column(String(20), nullable=False, default="in_review")
    title = Column(String(300), nullable=False, default="Unidentified comic")
    snapshot = Column(JSON, nullable=False)
    last_mutation_id = Column(String(36), nullable=False)
    last_mutation_hash = Column(String(64), nullable=False)
    updated_at = Column(
        DateTime(timezone=True), nullable=False, default=datetime.utcnow
    )
    completed_at = Column(DateTime(timezone=True), nullable=True)

    __table_args__ = (
        CheckConstraint(
            "state IN ('in_review', 'completed')",
            name="valid_capture_audit_review_state",
        ),
        CheckConstraint("version > 0", name="valid_capture_audit_review_version"),
    )


class CaptureAsset(Base):
    """Immutable original for one capture slot and revision."""

    __tablename__ = "capture_assets"

    id = Column(String(36), primary_key=True, default=generate_uuid)
    submission_id = Column(
        String(36),
        ForeignKey("capture_submissions.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    user_id = Column(String(100), nullable=False, index=True)
    slot = Column(String(30), nullable=False, index=True)
    revision = Column(Integer, nullable=False)
    client_asset_id = Column(String(100), nullable=False)
    predecessor_asset_id = Column(String(36), nullable=True)
    state = Column(String(20), nullable=False, default="current", index=True)
    object_key = Column(Text, nullable=False, unique=True)
    sha256 = Column(String(64), nullable=False, index=True)
    byte_size = Column(BigInteger, nullable=False)
    mime_type = Column(String(80), nullable=False)
    raw_width = Column(Integer, nullable=False)
    raw_height = Column(Integer, nullable=False)
    exif_orientation = Column(Integer, nullable=True)
    capture_metadata = Column(JSON, nullable=False, default=dict)
    captured_at = Column(DateTime(timezone=True), nullable=True)
    uploaded_at = Column(
        DateTime(timezone=True), default=datetime.utcnow, nullable=False
    )

    __table_args__ = (
        UniqueConstraint(
            "submission_id",
            "client_asset_id",
            name="uq_capture_asset_submission_client",
        ),
        UniqueConstraint(
            "submission_id",
            "slot",
            "revision",
            name="uq_capture_asset_slot_revision",
        ),
        CheckConstraint(
            "slot IN ('front_flat', 'back_flat', 'front_angled', "
            "'back_angled', 'centerfold')",
            name="valid_capture_asset_slot",
        ),
        CheckConstraint(
            "state IN ('current', 'superseded', 'quarantined')",
            name="valid_capture_asset_state",
        ),
    )

    submission = relationship("CaptureSubmission", back_populates="assets")


class CaptureJob(Base):
    """PostgreSQL authority for one capture processing job."""

    __tablename__ = "capture_jobs"

    id = Column(String(36), primary_key=True, default=generate_uuid)
    submission_id = Column(
        String(36),
        ForeignKey("capture_submissions.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    user_id = Column(String(100), nullable=False, index=True)
    job_type = Column(String(40), nullable=False, default="premium_grade")
    state = Column(String(30), nullable=False, default="queued", index=True)
    attempt_count = Column(Integer, nullable=False, default=0)
    max_attempts = Column(Integer, nullable=False, default=2)
    manifest_object_key = Column(Text, nullable=False)
    result_object_key = Column(Text, nullable=True)
    result_sha256 = Column(String(64), nullable=True)
    error_class = Column(String(100), nullable=True)
    error_message = Column(Text, nullable=True)
    # PostgreSQL is the recovery authority when Redis publication occurs after
    # the intake transaction.  These fields form the small durable dispatch
    # outbox; they never replace the immutable manifest or worker result.
    dispatch_state = Column(String(30), nullable=False, default="pending")
    dispatch_attempt_count = Column(Integer, nullable=False, default=0)
    dispatch_last_error = Column(String(100), nullable=True)
    dispatch_last_attempt_at = Column(DateTime(timezone=True), nullable=True)
    dispatched_at = Column(DateTime(timezone=True), nullable=True)
    # ``legacy_v0`` rows deliberately retain the pre-claim transport contract.
    # The v1 fields are an opt-in execution fence for new jobs only; they do not
    # make a historical dispatched row safe to replay.
    execution_protocol = Column(String(40), nullable=False, default="legacy_v0")
    execution_state = Column(String(30), nullable=False, default="legacy")
    execution_generation = Column(Integer, nullable=False, default=0)
    execution_claim_token = Column(String(36), nullable=True)
    execution_worker_id = Column(String(160), nullable=True)
    execution_claimed_at = Column(DateTime(timezone=True), nullable=True)
    execution_lease_expires_at = Column(DateTime(timezone=True), nullable=True)
    durable_result_state = Column(String(30), nullable=False, default="absent")
    durable_result_generation = Column(Integer, nullable=True)
    durable_result_object_key = Column(Text, nullable=True)
    durable_result_sha256 = Column(String(64), nullable=True)
    durable_result_byte_size = Column(Integer, nullable=True)
    durable_result_schema_version = Column(String(40), nullable=True)
    durable_result_recorded_at = Column(DateTime(timezone=True), nullable=True)
    terminal_failure_generation = Column(Integer, nullable=True)
    terminal_failure_at = Column(DateTime(timezone=True), nullable=True)
    # Who pays for this job's model calls, decided once when the job is admitted
    # (services/hosted_limits.py, migration 029): "hosted" is an ordinary account
    # on our key and counts against its allowance, "operator" is never counted.
    # NULL is a job from before the limits existed, or from development.
    # "own_key" (plan M2.10) is an ordinary account past its allowance, on its own provider key: never counted.
    billing_mode = Column(String(16), nullable=True)
    # What the model calls cost and which models and providers ran, kept when the result arrives
    # (services/model_usage.py, migration 037). A figure is in it only for an own_key job.
    model_usage = Column(JSON, nullable=True)
    created_at = Column(
        DateTime(timezone=True), default=datetime.utcnow, nullable=False
    )
    queued_at = Column(DateTime(timezone=True), nullable=True)
    started_at = Column(DateTime(timezone=True), nullable=True)
    completed_at = Column(DateTime(timezone=True), nullable=True)

    __table_args__ = (
        CheckConstraint(
            "state IN ('queued', 'running', 'complete', 'failed', 'dead_letter')",
            name="valid_capture_job_state",
        ),
        CheckConstraint(
            "attempt_count >= 0 AND max_attempts BETWEEN 1 AND 10",
            name="valid_capture_job_attempts",
        ),
        CheckConstraint(
            "execution_generation >= 0",
            name="valid_capture_execution_generation",
        ),
        Index("ix_capture_jobs_billing_created", "billing_mode", "created_at"),
    )

    submission = relationship("CaptureSubmission", back_populates="jobs")


class CaptureArtifact(Base):
    """Typed derived evidence linked to a submission lineage."""

    __tablename__ = "capture_artifacts"

    id = Column(String(36), primary_key=True, default=generate_uuid)
    submission_id = Column(
        String(36),
        ForeignKey("capture_submissions.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    asset_id = Column(String(36), nullable=True, index=True)
    job_id = Column(String(36), nullable=True, index=True)
    audit_session_id = Column(String(512), nullable=True, index=True)
    user_id = Column(String(100), nullable=False, index=True)
    kind = Column(String(60), nullable=False, index=True)
    schema_version = Column(String(40), nullable=False)
    producer = Column(String(100), nullable=False)
    producer_version = Column(String(100), nullable=False)
    object_key = Column(Text, nullable=True)
    inline_payload = Column(JSON, nullable=True)
    sha256 = Column(String(64), nullable=True)
    byte_size = Column(BigInteger, nullable=True)
    created_at = Column(
        DateTime(timezone=True), default=datetime.utcnow, nullable=False
    )

    submission = relationship("CaptureSubmission", back_populates="artifacts")


class CaptureEvent(Base):
    """Idempotent append-only client and service lifecycle event."""

    __tablename__ = "capture_events"

    id = Column(String(36), primary_key=True, default=generate_uuid)
    event_id = Column(String(100), nullable=False, unique=True)
    submission_id = Column(
        String(36),
        ForeignKey("capture_submissions.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    asset_id = Column(String(36), nullable=True, index=True)
    user_id = Column(String(100), nullable=False, index=True)
    sequence = Column(Integer, nullable=False)
    event_type = Column(String(80), nullable=False, index=True)
    payload = Column(JSON, nullable=False, default=dict)
    created_at_client = Column(DateTime(timezone=True), nullable=True)
    received_at = Column(
        DateTime(timezone=True), default=datetime.utcnow, nullable=False
    )

    __table_args__ = (
        UniqueConstraint(
            "submission_id",
            "sequence",
            name="uq_capture_event_submission_sequence",
        ),
        CheckConstraint("sequence >= 0", name="valid_capture_event_sequence"),
    )

    submission = relationship("CaptureSubmission", back_populates="events")


class CaptureReplicationReceipt(Base):
    """Hash-verified replica receipt, initially from the Mac sync client."""

    __tablename__ = "capture_replication_receipts"

    id = Column(String(36), primary_key=True, default=generate_uuid)
    submission_id = Column(
        String(36),
        ForeignKey("capture_submissions.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    user_id = Column(String(100), nullable=False, index=True)
    replica_id = Column(String(100), nullable=False)
    manifest_sha256 = Column(String(64), nullable=False)
    object_count = Column(Integer, nullable=False)
    total_bytes = Column(BigInteger, nullable=False)
    verified_at = Column(DateTime(timezone=True), nullable=False)
    created_at = Column(
        DateTime(timezone=True), default=datetime.utcnow, nullable=False
    )

    __table_args__ = (
        UniqueConstraint(
            "submission_id",
            "replica_id",
            name="uq_capture_replication_submission_replica",
        ),
    )

    submission = relationship(
        "CaptureSubmission", back_populates="replication_receipts"
    )


class CaptureReplicaDeletion(Base):
    """A captured book the node deleted, which the Mac replica must delete too (migration 043).

    Written in the same transaction as the delete (``capture_replica_deletions.record``), for every
    book the replica may hold. The sync API serves the ones not yet confirmed; the replica removes
    its folder for the submission and posts a receipt, recorded here (``replica_id``,
    ``files_removed``, ``confirmed_at``). It names no one: ``owner_key`` is the one-way storage key,
    and there is no ``user_id`` column and no foreign key, so neither account deletion nor the
    comic purge removes the tombstone they have just written.
    """

    __tablename__ = "capture_replica_deletions"

    id = Column(String(36), primary_key=True, default=generate_uuid)
    submission_id = Column(String(36), nullable=False)
    owner_key = Column(String(64), nullable=False, index=True)
    reason = Column(String(20), nullable=False)      # comic_deleted | account_deleted
    deleted_at = Column(DateTime(timezone=True), nullable=False)
    replica_id = Column(String(100), nullable=True)
    files_removed = Column(Integer, nullable=True)
    confirmed_at = Column(DateTime(timezone=True), nullable=True)

    __table_args__ = (
        UniqueConstraint("submission_id", name="uq_capture_replica_deletions_submission_id"),
        CheckConstraint(
            "reason IN ('comic_deleted', 'account_deleted')",
            name="ck_capture_replica_deletions_reason",
        ),
    )


class CaptureResultEmail(Base):
    """The one email a capture job may send its owner when it ends (alpha plan M2.3, migration 035).

    ``kind`` is ``ready`` (the comic was read and waits for the owner's audit) or ``failed`` (it could
    not be graded). ``state`` is ``sending`` (a mailer has taken it), ``sent``, ``failed`` (a send did
    not work; tried again until ``attempts`` reaches the limit) or ``skipped`` (``reason`` says why:
    the audit had started, the book was tried again, the account turned the emails off, and so on).
    The row holds no address: that is read from the account at the moment of sending. The unique
    ``job_id`` is what makes two mailers send one email.
    """

    __tablename__ = "capture_result_emails"

    id = Column(String(36), primary_key=True, default=generate_uuid)
    job_id = Column(String(36), ForeignKey("capture_jobs.id", ondelete="CASCADE"), nullable=False, unique=True)
    submission_id = Column(String(36), nullable=False, index=True)
    user_id = Column(String(100), nullable=False, index=True)
    kind = Column(String(10), nullable=False)
    state = Column(String(10), nullable=False)
    reason = Column(String(40))
    attempts = Column(Integer, nullable=False, default=0)
    created_at = Column(DateTime(timezone=True), nullable=False)
    updated_at = Column(DateTime(timezone=True), nullable=False)
    sent_at = Column(DateTime(timezone=True))

    __table_args__ = (
        CheckConstraint("kind IN ('ready', 'failed')", name="capture_result_email_kind"),
        CheckConstraint("state IN ('sending', 'sent', 'failed', 'skipped')", name="capture_result_email_state"),
    )


class ProblemReport(Base):
    """What an account wrote about one of its own comics (alpha plan M2.11, migration 038).

    Kept with the comic, its latest job and what had become of that job when the report was sent
    (``job_state``, ``failure_code``), which the server reads for itself; ``page_state`` is what the
    tester's page was showing. ``reference`` is the short code the tester sees. ``client_report_id``
    with ``user_id`` is unique, so a report sent twice is kept once. ``read_at``: an operator marked it
    read. ``emailed_at``: it was emailed to the support address. No foreign keys: the row is removed
    with its account, by ``user_id``, and by nothing else.
    """

    __tablename__ = "problem_reports"

    id = Column(String(36), primary_key=True, default=generate_uuid)
    reference = Column(String(12), nullable=False)
    user_id = Column(String(100), nullable=False, index=True)
    client_report_id = Column(String(64), nullable=False)
    submission_id = Column(String(36), nullable=False)
    job_id = Column(String(36))
    job_state = Column(String(20))
    failure_code = Column(String(60))
    page_state = Column(String(20))
    category = Column(String(20), nullable=False)
    message = Column(Text, nullable=False)
    created_at = Column(DateTime(timezone=True), nullable=False, index=True)
    read_at = Column(DateTime(timezone=True))
    emailed_at = Column(DateTime(timezone=True))

    __table_args__ = (
        UniqueConstraint("reference", name="uq_problem_reports_reference"),
        UniqueConstraint("user_id", "client_report_id", name="uq_problem_reports_user_client"),
    )


class MarketValueMatch(Base):
    """Which item of a licensed price source is one collection comic (2026-11-14, migration 039).

    One row per comic and source. ``state``: ``candidates`` (searched, the owner has not picked),
    ``matched`` (``product_id`` is the owner's pick, or the one sure match), ``no_match`` (the owner
    said none fits). ``candidates`` keeps the closest items of the last search, so the pick is checked
    against what was offered. Only the source's own data lives here and in
    ``market_value_readings``, never on the collection row; both tables are purged when the
    source's subscription ends (``scripts/purge_market_values.py``). Permanent comic deletion clears
    both tables by owner and comic ID. Account deletion clears them by user ID.
    """

    __tablename__ = "market_value_matches"

    id = Column(String(36), primary_key=True, default=generate_uuid)
    user_id = Column(String(100), nullable=False, index=True)
    collection_id = Column(String(36), nullable=False, index=True)
    source = Column(String(30), nullable=False)
    state = Column(String(20), nullable=False)
    query = Column(Text)
    candidates = Column(JSON)
    searched_at = Column(DateTime(timezone=True))
    product_id = Column(String(40))
    product_name = Column(Text)
    matched_by = Column(String(10))          # "owner" or "auto"
    matched_at = Column(DateTime(timezone=True))

    __table_args__ = (
        UniqueConstraint("user_id", "collection_id", "source", name="uq_market_value_matches_comic_source"),
    )


class MarketValueReading(Base):
    """One fetch of a matched item's prices (2026-11-14, migration 039). Append-only: the latest is
    the comic's value; the earlier ones are its history for a chart.

    ``prices`` is the source's grade ladder as fetched, ``{"2.0": cents, ...}``, so the value follows
    a later change of the locked grade. ``grade`` and the bracket columns are what the value was at
    fetch time, for the chart.
    """

    __tablename__ = "market_value_readings"

    id = Column(String(36), primary_key=True, default=generate_uuid)
    user_id = Column(String(100), nullable=False, index=True)
    collection_id = Column(String(36), nullable=False, index=True)
    source = Column(String(30), nullable=False)
    product_id = Column(String(40), nullable=False)
    prices = Column(JSON, nullable=False)
    ungraded_cents = Column(Integer)
    grade = Column(Numeric(3, 1))
    low_grade = Column(String(5))
    low_cents = Column(Integer)
    high_grade = Column(String(5))
    high_cents = Column(Integer)
    average_cents = Column(Integer)
    floored = Column(Boolean, nullable=False, default=False)
    fetched_at = Column(DateTime(timezone=True), nullable=False, index=True)

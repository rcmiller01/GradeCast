"""Every table says how it is deleted, for account deletion and for permanent comic deletion.

Account deletion (``accounts.delete_account``) sweeps every table with a ``user_id`` column, and
every table with a foreign key to one. Permanent comic deletion (``recently_deleted._delete_comics``)
deletes the ``collections`` row through the ORM, so only children with a delete cascade go with it.
Anything outside those rules has to be deleted by hand or kept on purpose. That gap leaked
``oauth_handoffs`` on account deletion (fixed in e429e0849) and the two market-value tables on comic
deletion (fixed in 3e7d59868), each time with nothing failing.

So a table outside the automatic rules fails here until it is listed below. A table listed as
deleted by hand must also be named in the function that deletes it, so a listing cannot stand in for
the code. Entries for tables that no longer exist fail too.
"""

import inspect

from sqlalchemy.orm import RelationshipProperty

from app.models import db_models
from app.services import accounts, recently_deleted

TABLES = db_models.Base.metadata.tables

# --- account deletion ----------------------------------------------------------------------------

# Tables delete_account() handles itself. Each must be named in its source.
ACCOUNT_DELETED_BY_HAND = {
    "users": "deleted last, by id",
    "oauth_handoffs": "keyed by (provider, subject); matched through the account's linked identities",
    "invite_codes": "used_by is cleared (the code stays spent); created_by is an operator, and operators cannot be deleted",
}

# Tables that hold nothing of any one account.
ACCOUNT_NOT_PERSONAL = {
    "account_deletions": "the record of a deletion: an opaque storage key, counts and the reason",
    "allowance_memory": "kept on purpose: the books used, under a one-way code of the email",
    "capture_replica_deletions": "kept on purpose: tombstones the Mac replica applies, then the proof it "
                                 "did; a capture id and the one-way storage key",
    "backup_runs": "nightly backup reports",
    "watch_alerts": "service health alerts",
    "service_switches": "operator switches; changed_by is an operator",
    "market_data_points": "market prices, not tied to an owner",
    "comic_identification_cache": "cover identification cache, not tied to an owner",
    "gcd_clean_cover_refs": "catalogue cover references",
}


def _swept_by_account_delete(table) -> bool:
    """The rule delete_account()'s loop applies: an account id, or a foreign key to a table that has one."""
    if "user_id" in table.c:
        return True
    return any("user_id" in key.column.table.c for key in table.foreign_keys)


def test_every_table_is_covered_by_account_deletion():
    unlisted = sorted(name for name, table in TABLES.items()
                      if not _swept_by_account_delete(table)
                      and name not in ACCOUNT_DELETED_BY_HAND and name not in ACCOUNT_NOT_PERSONAL)
    assert not unlisted, (
        f"{unlisted}: no user_id and no foreign key to a table with one, so delete_account() never "
        "touches it. Delete its rows in delete_account() and list it in ACCOUNT_DELETED_BY_HAND, or "
        "list it in ACCOUNT_NOT_PERSONAL if it holds nothing of an account.")


def test_account_listings_are_current_and_backed_by_code():
    listed = set(ACCOUNT_DELETED_BY_HAND) | set(ACCOUNT_NOT_PERSONAL)
    assert not set(ACCOUNT_DELETED_BY_HAND) & set(ACCOUNT_NOT_PERSONAL)
    assert sorted(listed - set(TABLES)) == [], "listed tables that no longer exist"
    source = inspect.getsource(accounts.delete_account)
    unnamed = sorted(name for name in ACCOUNT_DELETED_BY_HAND if f'"{name}"' not in source)
    assert not unnamed, f"{unnamed}: listed as deleted by hand, but delete_account() never names them"


def test_replica_tombstones_outlive_the_deletes_that_write_them():
    """Both deletes write a tombstone, then sweep. An account id or a foreign key on the tombstone
    table would let that sweep remove the tombstone before the Mac replica has seen it."""
    table = TABLES["capture_replica_deletions"]
    assert not _swept_by_account_delete(table) and not table.foreign_keys


# --- permanent comic deletion --------------------------------------------------------------------

# Columns that hold a collections row id.
COMIC_ID_COLUMNS = {"collection_id", "collection_item_id", "item_id"}

# Tables recently_deleted clears itself (today in _delete_comics). Each must be named in the module,
# by model or by quoted table name. Their foreign-key children go with them (_book_tables).
# Grades and the audit go with the comic: Robert, 2026-12-05 (DESIGN.md "deleted forever, along with
# their grades, defect photos and price history").
COMIC_DELETED_BY_HAND = {
    "market_value_matches": "no foreign key: cleared by (owner, comic id)",
    "market_value_readings": "no foreign key: cleared by (owner, comic id)",
    "premium_grade_records": "foreign key is SET NULL: cleared by (owner, comic id) and by its capture",
    "audit_sessions": "no foreign key: cleared by (owner, comic id) and by its capture",
    "audit_events": "no foreign key: cleared by (owner, comic id), and with their session",
}

# Tables whose rows stay after a comic is deleted forever. Account deletion still removes them.
COMIC_KEPT = {
    "collection_events": "append-only log: entries outlive a hard delete on purpose",
    "collection_ops": "sync op log: phones replay against it, and a purge is itself an op",
}


def _cascaded_from_collection() -> set:
    """Tables the ORM deletes along with a Collection (purge deletes through the ORM)."""
    return {prop.mapper.local_table.name
            for prop in db_models.Collection.__mapper__.relationships
            if isinstance(prop, RelationshipProperty) and "delete" in prop.cascade}


def _references_a_comic(table) -> bool:
    if table.name == "collections":
        return False
    return (any(column.name in COMIC_ID_COLUMNS for column in table.c)
            or any(key.column.table.name == "collections" for key in table.foreign_keys))


def _deleted_with_the_comic(table) -> bool:
    if table.name in _cascaded_from_collection():
        return True
    keys = [key for key in table.foreign_keys if key.column.table.name == "collections"]
    return bool(keys) and all(key.ondelete == "CASCADE" for key in keys)


def test_every_table_that_references_a_comic_says_what_happens_on_purge():
    unlisted = sorted(name for name, table in TABLES.items()
                      if _references_a_comic(table) and not _deleted_with_the_comic(table)
                      and name not in COMIC_DELETED_BY_HAND and name not in COMIC_KEPT)
    assert not unlisted, (
        f"{unlisted}: reference a comic but are not deleted with it. Clear them in "
        "recently_deleted._delete_comics() and list them in COMIC_DELETED_BY_HAND, or list them in "
        "COMIC_KEPT with the reason.")


def test_comic_listings_are_current_and_backed_by_code():
    listed = set(COMIC_DELETED_BY_HAND) | set(COMIC_KEPT)
    assert not set(COMIC_DELETED_BY_HAND) & set(COMIC_KEPT)
    assert sorted(listed - set(TABLES)) == [], "listed tables that no longer exist"
    assert not [name for name in listed if _deleted_with_the_comic(TABLES[name])], \
        "listed tables that are already deleted with the comic"
    models = {mapper.local_table.name: mapper.class_.__name__ for mapper in db_models.Base.registry.mappers}
    source = inspect.getsource(recently_deleted)       # the module: every purge path lives in it
    unnamed = sorted(name for name in COMIC_DELETED_BY_HAND if models[name] not in source and f'"{name}"' not in source)
    assert not unnamed, f"{unnamed}: listed as deleted by hand, but recently_deleted never names them"

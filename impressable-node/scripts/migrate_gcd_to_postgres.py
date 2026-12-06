"""
Migrate GCD SQLite database to PostgreSQL.

Default target: localhost:5433/gcd (postgres/postgres)
Default source: data/gcd/2026-01-17.db (5.9 GB, 75 tables)

Override the source path with --sqlite to migrate a newer GCD dump
(e.g. --sqlite impressable-node/data/gcd/2026-05-15.db). The script drops
and recreates each table per migration, so re-running with a newer file
is a clean full replace.
"""

import argparse
import sqlite3
import psycopg2
from psycopg2 import sql
from pathlib import Path
import sys
import time

# Configuration (defaults; CLI args override SQLITE_PATH below)
SQLITE_PATH = Path(__file__).parents[1] / "data" / "gcd" / "2026-01-17.db"
PG_CONFIG = {
    "host": "localhost",
    "port": 5433,
    "dbname": "gcd",
    "user": "postgres",
    "password": "postgres"
}

# SQLite to PostgreSQL type mapping
TYPE_MAP = {
    "INTEGER": "BIGINT",
    "TEXT": "TEXT",
    "REAL": "DOUBLE PRECISION",
    "BLOB": "BYTEA",
    "BOOLEAN": "BOOLEAN",
    "DATETIME": "TIMESTAMP",
    "DATE": "DATE",
    "VARCHAR": "VARCHAR",
    "CHAR": "CHAR",
    "NUMERIC": "NUMERIC",
    "DECIMAL": "DECIMAL",
}


def get_pg_type(sqlite_type: str) -> str:
    """Convert SQLite type to PostgreSQL type."""
    if not sqlite_type:
        return "TEXT"
    
    upper = sqlite_type.upper()
    
    # Handle VARCHAR(N)
    if "VARCHAR" in upper or "CHAR" in upper:
        return sqlite_type
    
    # Handle INTEGER variants
    if "INT" in upper:
        return "BIGINT"
    
    # Handle DECIMAL/NUMERIC
    if "DECIMAL" in upper or "NUMERIC" in upper:
        return sqlite_type
    
    # Direct mapping
    for sqlite_t, pg_t in TYPE_MAP.items():
        if sqlite_t in upper:
            return pg_t
    
    return "TEXT"


def create_database():
    """Create the gcd database if it doesn't exist."""
    try:
        # Connect to default postgres database
        conn = psycopg2.connect(
            host=PG_CONFIG["host"],
            port=PG_CONFIG["port"],
            dbname="postgres",
            user=PG_CONFIG["user"],
            password=PG_CONFIG["password"]
        )
        conn.autocommit = True
        cursor = conn.cursor()
        
        # Check if database exists
        cursor.execute("SELECT 1 FROM pg_database WHERE datname = %s", (PG_CONFIG["dbname"],))
        exists = cursor.fetchone()
        
        if not exists:
            cursor.execute(sql.SQL("CREATE DATABASE {}").format(
                sql.Identifier(PG_CONFIG["dbname"])
            ))
            print(f"Created database: {PG_CONFIG['dbname']}")
        else:
            print(f"Database exists: {PG_CONFIG['dbname']}")
        
        cursor.close()
        conn.close()
        return True
    except Exception as e:
        print(f"Error creating database: {e}")
        return False


def migrate_table(sqlite_conn, pg_conn, table_name: str, batch_size: int = 10000):
    """Migrate a single table from SQLite to PostgreSQL."""
    sqlite_cursor = sqlite_conn.cursor()
    pg_cursor = pg_conn.cursor()
    
    # Get table info from SQLite
    sqlite_cursor.execute(f"PRAGMA table_info([{table_name}])")
    columns = sqlite_cursor.fetchall()
    
    if not columns:
        print(f"  Skipping {table_name}: no columns")
        return 0
    
    # Build column definitions
    col_defs = []
    col_names = []
    for col in columns:
        col_name = col[1]
        col_type = get_pg_type(col[2])
        is_pk = col[5] == 1
        not_null = col[3] == 1
        
        col_names.append(col_name)
        
        definition = f'"{col_name}" {col_type}'
        if is_pk:
            definition += " PRIMARY KEY"
        elif not_null:
            definition += " NOT NULL"
        
        col_defs.append(definition)
    
    # Drop and create table in PostgreSQL
    pg_cursor.execute(f'DROP TABLE IF EXISTS "{table_name}" CASCADE')
    create_sql = f'CREATE TABLE "{table_name}" ({", ".join(col_defs)})'
    
    try:
        pg_cursor.execute(create_sql)
    except Exception as e:
        print(f"  Error creating {table_name}: {e}")
        pg_conn.rollback()
        return 0
    
    # Get row count
    sqlite_cursor.execute(f"SELECT COUNT(*) FROM [{table_name}]")
    total_rows = sqlite_cursor.fetchone()[0]
    
    if total_rows == 0:
        pg_conn.commit()
        return 0
    
    # Copy data in batches
    placeholders = ", ".join(["%s"] * len(col_names))
    quoted_cols = ", ".join(['"' + c + '"' for c in col_names])
    insert_sql = f'INSERT INTO "{table_name}" ({quoted_cols}) VALUES ({placeholders})'
    
    offset = 0
    copied = 0
    
    while offset < total_rows:
        sqlite_cursor.execute(f"SELECT * FROM [{table_name}] LIMIT {batch_size} OFFSET {offset}")
        rows = sqlite_cursor.fetchall()
        
        if not rows:
            break
        
        try:
            pg_cursor.executemany(insert_sql, rows)
            copied += len(rows)
        except Exception as e:
            print(f"  Error inserting into {table_name} at offset {offset}: {e}")
            pg_conn.rollback()
            # Try to continue with next batch
        
        offset += batch_size
        
        # Progress update
        if offset % 50000 == 0:
            print(f"    {table_name}: {offset:,} / {total_rows:,}")
    
    pg_conn.commit()
    return copied


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--sqlite", type=Path, default=SQLITE_PATH,
                    help=f"Path to the GCD SQLite file. Default: {SQLITE_PATH}")
    ap.add_argument("--pg-host", default=PG_CONFIG["host"])
    ap.add_argument("--pg-port", type=int, default=PG_CONFIG["port"])
    ap.add_argument("--pg-dbname", default=PG_CONFIG["dbname"])
    ap.add_argument("--pg-user", default=PG_CONFIG["user"])
    ap.add_argument("--pg-password", default=PG_CONFIG["password"])
    args = ap.parse_args()

    sqlite_path: Path = args.sqlite
    PG_CONFIG["host"]     = args.pg_host
    PG_CONFIG["port"]     = args.pg_port
    PG_CONFIG["dbname"]   = args.pg_dbname
    PG_CONFIG["user"]     = args.pg_user
    PG_CONFIG["password"] = args.pg_password

    print("=" * 60)
    print("GCD SQLite to PostgreSQL Migration")
    print("=" * 60)

    if not sqlite_path.exists():
        print(f"ERROR: SQLite file not found: {sqlite_path}")
        sys.exit(1)

    print(f"Source: {sqlite_path}")
    print(f"Target: {PG_CONFIG['host']}:{PG_CONFIG['port']}/{PG_CONFIG['dbname']}")
    print()
    
    # Create database
    if not create_database():
        sys.exit(1)
    
    # Connect to both databases
    print("\nConnecting to databases...")
    sqlite_conn = sqlite3.connect(str(sqlite_path))
    pg_conn = psycopg2.connect(**PG_CONFIG)
    
    # Get all tables from SQLite
    cursor = sqlite_conn.cursor()
    cursor.execute("SELECT name FROM sqlite_master WHERE type='table' ORDER BY name")
    tables = [row[0] for row in cursor.fetchall()]
    
    print(f"Found {len(tables)} tables to migrate\n")
    
    # Migrate each table
    start_time = time.time()
    total_rows = 0
    
    for i, table in enumerate(tables, 1):
        print(f"[{i}/{len(tables)}] Migrating {table}...")
        rows = migrate_table(sqlite_conn, pg_conn, table)
        total_rows += rows
        print(f"  → {rows:,} rows")
    
    elapsed = time.time() - start_time
    
    # Summary
    print("\n" + "=" * 60)
    print("Migration Complete!")
    print(f"Tables: {len(tables)}")
    print(f"Total rows: {total_rows:,}")
    print(f"Time: {elapsed/60:.1f} minutes")
    print("=" * 60)
    
    sqlite_conn.close()
    pg_conn.close()


if __name__ == "__main__":
    main()

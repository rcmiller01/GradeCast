#!/usr/bin/env python3
"""Initialize PostgreSQL database - create tables and run migrations."""
import os
import sys
from pathlib import Path

# Add project root to path
project_root = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(project_root / "impressable-node"))

from app.core.database import init_db, create_tables, get_engine
from sqlalchemy import text


def run_sql_file(filepath: Path, engine):
    """Run a SQL migration file."""
    print(f"Running migration: {filepath.name}")
    with open(filepath, 'r') as f:
        sql = f.read()

    # Split by semicolon and execute each statement
    statements = [s.strip() for s in sql.split(';') if s.strip()]

    with engine.connect() as conn:
        for statement in statements:
            if statement:
                try:
                    conn.execute(text(statement))
                    conn.commit()
                except Exception as e:
                    print(f"  Warning: {e}")
                    # Continue anyway - some statements might be duplicates

    print(f"  ✓ {filepath.name} completed")


def main():
    """Initialize database and run migrations."""
    print("Initializing Comic Grader Database...")

    # Initialize database engine
    database_url = os.getenv(
        "DATABASE_URL",
        "postgresql://dev:devpassword@localhost:5432/comic_grader"
    )
    print(f"Connecting to: {database_url.split('@')[1]}")  # Don't print password

    init_db(database_url)
    engine = get_engine()

    # Test connection
    try:
        with engine.connect() as conn:
            result = conn.execute(text("SELECT version();"))
            version = result.fetchone()[0]
            print(f"PostgreSQL version: {version.split(',')[0]}")
    except Exception as e:
        print(f"❌ Failed to connect to database: {e}")
        sys.exit(1)

    # Run SQL migrations
    migrations_dir = project_root / "impressable-node" / "scripts" / "migrations"
    migration_files = sorted(migrations_dir.glob("*.sql"))

    if migration_files:
        print(f"\nRunning {len(migration_files)} SQL migrations...")
        for migration_file in migration_files:
            run_sql_file(migration_file, engine)
    else:
        print("\nNo SQL migration files found")

    # Create ORM tables (in case any were missed by migrations)
    print("\nCreating ORM-defined tables...")
    create_tables()
    print("  ✓ ORM tables created")

    # Verify pgvector extension
    print("\nVerifying pgvector extension...")
    with engine.connect() as conn:
        result = conn.execute(text(
            "SELECT * FROM pg_extension WHERE extname = 'vector';"
        ))
        if result.fetchone():
            print("  ✓ pgvector extension is installed")
        else:
            print("  ⚠ pgvector extension not found - attempting to install...")
            try:
                conn.execute(text("CREATE EXTENSION IF NOT EXISTS vector;"))
                conn.commit()
                print("  ✓ pgvector extension installed")
            except Exception as e:
                print(f"  ❌ Failed to install pgvector: {e}")

    print("\n✅ Database initialization complete!")
    print("\nNext steps:")
    print("  1. Start the backend: make run-backend")
    print("  2. Test database connection via API: http://localhost:5031/health")
    print("  3. Migrate existing IndexedDB data (if needed)")


if __name__ == "__main__":
    main()

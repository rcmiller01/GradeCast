#!/usr/bin/env python3
"""Check existing PostgreSQL databases."""

from sqlalchemy import create_engine, text

DATABASE_URL = "postgresql://dev:devpassword@localhost:5433/postgres"

def main():
    engine = create_engine(DATABASE_URL)

    with engine.connect() as conn:
        result = conn.execute(text("SELECT datname FROM pg_database WHERE datistemplate = false;"))
        databases = [row[0] for row in result]

    print("Existing databases:")
    for db in databases:
        print(f"  - {db}")

if __name__ == "__main__":
    main()

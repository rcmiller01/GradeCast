"""Quick script to explore GCD SQLite schema."""
import sqlite3

DB_PATH = r"c:\Users\rober\Documents\comic_grader\impressable-node\data\gcd\2026-01-17.db"

conn = sqlite3.connect(DB_PATH)
cursor = conn.cursor()

# Get all tables
cursor.execute("SELECT name FROM sqlite_master WHERE type='table' ORDER BY name")
tables = cursor.fetchall()
print(f"GCD Database: {len(tables)} tables")
print("=" * 50)

# Key tables for comic grading
key_tables = [
    'gcd_issue', 'gcd_series', 'gcd_publisher', 
    'gcd_story', 'gcd_brand', 'gcd_indicia_publisher',
    'gcd_cover', 'gcd_reprint'
]

for table in tables:
    table_name = table[0]
    cursor.execute(f"SELECT COUNT(*) FROM [{table_name}]")
    count = cursor.fetchone()[0]
    marker = " <-- KEY" if table_name in key_tables else ""
    print(f"{table_name}: {count:,}{marker}")

print("\n" + "=" * 50)
print("Key table details:")

for key_table in key_tables:
    try:
        cursor.execute(f"PRAGMA table_info([{key_table}])")
        columns = cursor.fetchall()
        print(f"\n{key_table}:")
        for col in columns[:10]:
            print(f"  {col[1]} ({col[2]})")
        if len(columns) > 10:
            print(f"  ... and {len(columns) - 10} more columns")
    except:
        pass

conn.close()

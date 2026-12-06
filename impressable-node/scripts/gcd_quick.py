import sqlite3

DB = r"c:\Users\rober\Documents\comic_grader\impressable-node\data\gcd\2026-01-17.db"
conn = sqlite3.connect(DB)
cur = conn.cursor()

tables = ['gcd_issue', 'gcd_series', 'gcd_publisher', 'gcd_story', 'gcd_cover']
for t in tables:
    cur.execute(f"SELECT COUNT(*) FROM [{t}]")
    print(f"{t}: {cur.fetchone()[0]:,}")

# Sample issue
print("\nSample issue:")
cur.execute("SELECT * FROM gcd_issue LIMIT 1")
cols = [d[0] for d in cur.description]
row = cur.fetchone()
for c, v in zip(cols[:15], row[:15]):
    print(f"  {c}: {v}")

conn.close()

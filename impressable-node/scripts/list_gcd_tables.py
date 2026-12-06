import psycopg2
conn = psycopg2.connect(host='localhost', port=5433, dbname='gcd', user='postgres', password='postgres')
cur = conn.cursor()
cur.execute("SELECT table_name FROM information_schema.tables WHERE table_schema = 'public' ORDER BY table_name")
tables = [r[0] for r in cur.fetchall()]
print(f"Found {len(tables)} tables:")
for t in tables[:20]:
    print(f"  {t}")
if len(tables) > 20:
    print(f"  ... and {len(tables) - 20} more")

import psycopg2

conn = psycopg2.connect('postgresql://postgres:postgres@localhost:5433/gcd')
cur = conn.cursor()
cur.execute("SELECT column_name, data_type FROM information_schema.columns WHERE table_name = 'gcd_issue' AND column_name IN ('on_sale_date', 'publication_date', 'key_date')")
print("Date columns:", cur.fetchall())
cur.execute("SELECT on_sale_date, publication_date FROM gcd_issue WHERE on_sale_date IS NOT NULL LIMIT 5")
print("Sample dates:", cur.fetchall())
conn.close()

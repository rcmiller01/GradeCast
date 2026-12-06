"""Bounded web catalog search, separate from legacy fuzzy OCR matching."""
from contextlib import closing
import os

import psycopg2
from psycopg2.extensions import parse_dsn
from psycopg2.extras import RealDictCursor


def search_catalog(query: str, issue_number: str | None):
    from app.services.gcd_lookup import GCD_DB_CONFIG

    config = parse_dsn(os.environ['GCD_DATABASE_URL']) if os.getenv('GCD_DATABASE_URL') else dict(GCD_DB_CONFIG)
    config.update(connect_timeout=3, options='-c statement_timeout=5000 -c default_transaction_read_only=on')
    # Treat text as text, not SQL LIKE wildcard syntax.
    literal = query.replace('\\', '\\\\').replace('%', '\\%').replace('_', '\\_')
    sql = '''SELECT i.id, i.number, i.publication_date, i.variant_name,
                    s.name AS series_name, s.year_began, p.name AS publisher_name
             FROM gcd_issue i JOIN gcd_series s ON i.series_id=s.id
             LEFT JOIN gcd_publisher p ON s.publisher_id=p.id
             WHERE s.name ILIKE %s'''
    params = [f'%{literal}%']
    number = (issue_number or '').strip()
    if number:
        sql += ' AND LOWER(i.number) = LOWER(%s)'
        params.append(number)
    sql += ' ORDER BY s.name, i.sort_code, i.id LIMIT 20'
    with closing(psycopg2.connect(**config)) as connection:
        with connection.cursor(cursor_factory=RealDictCursor) as cursor:
            cursor.execute(sql, params)
            rows = cursor.fetchall()
    return [{'gcd_id': str(row['id']), 'title': row['series_name'],
             'issue_number': row['number'] or '', 'publisher': row['publisher_name'] or 'Unknown',
             'year': row['year_began'], 'publication_date': row['publication_date'],
             'variant': row['variant_name'], 'source': 'gcd'} for row in rows]

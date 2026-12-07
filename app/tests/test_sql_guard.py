'''
Unit tests for sql_guard. Run from the app folder with: python -m pytest -q tests
Without pytest, run: python tests/test_sql_guard.py
'''

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from sql_guard import clean_sql, validate_sql  # noqa: E402.

TABLE = 'handy-diorama-510901-t5.nyc_taxi.trips_analytical'
T = '`{}`'.format(TABLE)

SHOULD_PASS = [
    'SELECT pickup_borough, COUNT(*) AS n_trips FROM {} GROUP BY 1 ORDER BY 2 DESC'.format(T),
    '```sql\nSELECT pickup_hour, COUNT(*) AS n FROM {} GROUP BY 1 ORDER BY 1\n```'.format(T),
    'SELECT COUNT(*) FROM {};'.format(T),
    'WITH t AS (SELECT pickup_zone FROM {}) SELECT pickup_zone, COUNT(*) FROM t GROUP BY 1'.format(T),
    'SELECT COUNT(*) FROM nyc_taxi.trips_analytical',
    'SELECT * FROM {}'.format(T),  # Regression: query ending in a backtick-quoted table name.
    '`SELECT COUNT(*) FROM {}`'.format(T),  # Stray backticks around the whole query.
    "SELECT pickup_zone FROM {} WHERE pickup_zone = 'Drop Off Point' LIMIT 5".format(T),  # Keyword inside a string.
    "SELECT REPLACE(pickup_zone, ' ', '_') AS z FROM {} LIMIT 5".format(T),
    'SELECT pickup_zone, COUNT(*) FROM {0} GROUP BY 1 UNION ALL SELECT dropoff_zone, COUNT(*) FROM {0} GROUP BY 1'.format(T),
    '-- top zones\nSELECT pickup_zone, COUNT(*) FROM {} GROUP BY 1'.format(T),
]

SHOULD_FAIL = [
    'DELETE FROM {} WHERE TRUE'.format(T),
    'DROP TABLE {}'.format(T),
    'SELECT 1; DROP TABLE {}'.format(T),
    'SELECT * FROM {}; SELECT 1'.format(T),
    "INSERT INTO {} (trip_type) VALUES ('x')".format(T),
    'UPDATE {} SET fare_amount = 0 WHERE TRUE'.format(T),
    'CREATE OR REPLACE TABLE x AS SELECT * FROM {}'.format(T),
    'MERGE {} t USING x s ON FALSE WHEN NOT MATCHED THEN INSERT ROW'.format(T),
    'TRUNCATE TABLE {}'.format(T),
    "GRANT `roles/bigquery.dataOwner` ON SCHEMA nyc_taxi TO 'user:x@y.com'",
    'WITH x AS (SELECT 1) DELETE FROM {} WHERE TRUE'.format(T),
    "EXPORT DATA OPTIONS(uri='gs://x/*.csv', format='CSV') AS SELECT * FROM {}".format(T),
    'SELECT * FROM nyc_taxi.trips_unified',
    'SELECT * FROM `other-project.secret.users`',
    'SELECT table_name FROM nyc_taxi.INFORMATION_SCHEMA.TABLES',
    "EXECUTE IMMEDIATE 'DROP TABLE x'",
    '',
    'Sorry, I cannot answer that.',
]

def test_clean_sql_strips_fences_and_semicolon():

    assert clean_sql('```sql\nSELECT 1;\n```') == 'SELECT 1'
    assert clean_sql('```\nSELECT 1\n```') == 'SELECT 1'
    assert clean_sql('  SELECT 1;;  ') == 'SELECT 1'
    assert clean_sql('SELECT * FROM {}'.format(T)) == 'SELECT * FROM {}'.format(T)

def test_valid_queries_pass():

    for q in SHOULD_PASS:
        r = validate_sql(q, TABLE)
        assert r.ok, 'Expected PASS but got: {}\n{}'.format(r.reason, q)

def test_invalid_queries_fail():

    for q in SHOULD_FAIL:
        r = validate_sql(q, TABLE)
        assert not r.ok, 'Expected FAIL but passed:\n{}'.format(q)
        assert r.reason

if __name__ == '__main__':
    
    test_clean_sql_strips_fences_and_semicolon()
    test_valid_queries_pass()
    test_invalid_queries_fail()
    
    for q in SHOULD_FAIL:
        print('{!r:110}  <- {!r}'.format(validate_sql(q, TABLE).reason, q[:60]))
    
    print('All guard tests passed.')

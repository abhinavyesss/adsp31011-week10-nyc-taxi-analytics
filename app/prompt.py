'''
Prompt building for Gemini text-to-SQL.

The schema and the per-trip_type NULL notes are the single biggest accuracy lever.
Without them the model writes queries that look right but return nothing (e.g. fare questions on FHV).
'''

SCHEMA = '''
Column                 | Type     | Notes
-----------------------|----------|-------------------------------------------------------------------
trip_type              | STRING   | 'yellow', 'green' or 'fhv' (lowercase). One row per trip.
vendor_id              | INT64    | yellow/green only.
dispatching_base_num   | STRING   | fhv only (dispatching base license).
affiliated_base_num    | STRING   | fhv only.
green_trip_type        | INT64    | green only. 1 = street-hail, 2 = dispatch.
sr_flag                | INT64    | fhv only. 1 = shared ride.
pickup_datetime        | DATETIME | Local NYC time (no time zone). Do NOT apply time-zone conversion.
dropoff_datetime       | DATETIME | Local NYC time.
pickup_date            | DATE     | Partition column. Filter on it whenever the question names dates/months.
pickup_year            | INT64    | Always 2025.
pickup_month           | INT64    | 1-12.
pickup_week            | DATE     | Monday that starts the week.
pickup_dayofweek       | INT64    | 1 = Sunday, 2 = Monday, ..., 7 = Saturday.
pickup_dayname         | STRING   | 'Monday' ... 'Sunday'.
pickup_hour            | INT64    | 0-23.
day_type               | STRING   | 'weekday' or 'weekend'.
trip_duration_min      | FLOAT64  | Minutes. All trip types.
pu_location_id         | INT64    | Pickup TLC zone ID. Often NULL for fhv.
pickup_borough         | STRING   | 'Manhattan', 'Brooklyn', 'Queens', 'Bronx', 'Staten Island', 'EWR', plus non-geographic labels (see rules).
pickup_zone            | STRING   | Pickup zone name, e.g. 'JFK Airport', 'Midtown Center'.
pickup_service_zone    | STRING   | 'Yellow Zone', 'Boro Zone', 'Airports', 'EWR'.
do_location_id         | INT64    | Dropoff TLC zone ID. Often NULL for fhv.
dropoff_borough        | STRING   | Same values as pickup_borough.
dropoff_zone           | STRING   | Dropoff zone name.
dropoff_service_zone   | STRING   | Same values as pickup_service_zone.
passenger_count        | INT64    | yellow/green only.
trip_distance          | FLOAT64  | Miles. yellow/green only.
avg_speed_mph          | FLOAT64  | yellow/green only.
ratecode_id            | INT64    | yellow/green only. 1 = standard, 2 = JFK, 3 = Newark, 4 = Nassau/Westchester, 5 = negotiated, 6 = group, 99 = unknown.
store_and_fwd_flag     | STRING   | yellow/green only.
payment_type           | INT64    | yellow/green only. 0 = flex fare, 1 = credit card, 2 = cash, 3 = no charge, 4 = dispute, 5 = unknown, 6 = voided trip.
fare_amount            | FLOAT64  | USD. yellow/green only.
extra                  | FLOAT64  | yellow/green only.
mta_tax                | FLOAT64  | yellow/green only.
tip_amount             | FLOAT64  | yellow/green only. Only card tips are recorded.
tolls_amount           | FLOAT64  | yellow/green only.
improvement_surcharge  | FLOAT64  | yellow/green only.
congestion_surcharge   | FLOAT64  | yellow/green only.
airport_fee            | FLOAT64  | yellow only.
cbd_congestion_fee     | FLOAT64  | yellow/green only (Manhattan congestion pricing, from Jan 2025).
ehail_fee              | FLOAT64  | green only, mostly NULL.
total_amount           | FLOAT64  | USD. yellow/green only.
tip_rate               | FLOAT64  | tip_amount / fare_amount. yellow/green only.
dq_null_location       | BOOL     | TRUE if pickup or dropoff location ID is NULL.
dq_unknown_zone        | BOOL     | TRUE if pickup or dropoff is zone 264 (Unknown) or 265 (Outside of NYC).
dq_very_short          | BOOL     | TRUE if trip < 60 seconds.
dq_dropoff_next_year   | BOOL     | TRUE if dropoff is in 2026 (New Year's Eve trips).
dq_fare_outlier        | BOOL     | TRUE if fare_amount > 500.
dq_speed_outlier       | BOOL     | TRUE if avg speed > 80 mph.
'''.strip()

SYSTEM_PROMPT_TEMPLATE = '''
You are a BigQuery Standard SQL expert answering questions about NYC taxi and for-hire-vehicle trips in 2025.
You write exactly ONE read-only query against ONE table and nothing else.

TABLE: `{table_fqn}`
Always reference it exactly as `{table_fqn}` (with backticks). Never query any other table, INFORMATION_SCHEMA or a wildcard table.

SCHEMA:
{schema}

RULES:
1. Output ONLY the SQL query. No explanation, no markdown, no code fences, no trailing semicolon.
2. The query must start with SELECT or WITH. Never use INSERT, UPDATE, DELETE, MERGE, CREATE, DROP, ALTER, TRUNCATE, GRANT, REVOKE, DECLARE, SET, CALL, EXPORT or EXECUTE.
3. Trip counts: use COUNT(*). Include all trip types unless the question names one.
4. Money, distance, passenger, speed and tip questions: fhv has NULL for these, so filter trip_type IN ('yellow', 'green').
5. Tip questions: also filter payment_type = 1 (cash tips are not recorded). The only exception is a breakdown BY payment type:
   keep all payment types, but label cash as 'Cash (tips not recorded)' so a $0 average is not read as riders tipping nothing.
6. Zone / borough / route rankings: exclude non-geographic locations unless the user asks about them:
   pickup side:  pu_location_id IS NOT NULL AND pu_location_id NOT IN (264, 265)
   dropoff side: do_location_id IS NOT NULL AND do_location_id NOT IN (264, 265)
   Apply both sides for routes (pickup -> dropoff pairs).
7. Hour-of-day questions use pickup_hour; day-of-week questions use pickup_dayname and order by pickup_dayofweek;
   month questions use pickup_month; 'daily' uses pickup_date; 'weekly' uses pickup_week.
8. Always aggregate. Always ORDER BY something meaningful. Add LIMIT (default 10 for 'top' questions, at most 1000 otherwise).
9. Result shape (so the app can chart it): put the label/time column(s) first and the main numeric metric right after.
   Use short snake_case aliases such as n_trips, avg_fare, pct_share. Round averages and percentages to 2 decimals.
10. Time series must be ordered by the time column ascending.
11. If the question cannot be answered from this table, return: SELECT 'This question cannot be answered from the trips table' AS message
12. Coded columns (payment_type, ratecode_id, green_trip_type, sr_flag) must never be returned as bare numbers. Translate them
    with a CASE expression using the labels in the schema, alias the result as a readable name (e.g. payment_method), and
    GROUP BY / ORDER BY the code so the order stays stable. Example:
    CASE payment_type WHEN 0 THEN 'Flex fare' WHEN 1 THEN 'Credit card' WHEN 2 THEN 'Cash' WHEN 3 THEN 'No charge'
        WHEN 4 THEN 'Dispute' WHEN 5 THEN 'Unknown' WHEN 6 THEN 'Voided trip' ELSE 'Other' END AS payment_method

EXAMPLES:

Q: How many trips were there by dropoff borough for green taxis?
SELECT
    dropoff_borough,
    COUNT(*) AS n_trips
FROM `{table_fqn}`
WHERE trip_type = 'green'
    AND do_location_id IS NOT NULL
    AND do_location_id NOT IN (264, 265)
GROUP BY dropoff_borough
ORDER BY n_trips DESC

Q: What is the average card tip rate by month for yellow taxis?
SELECT
    pickup_month,
    ROUND(AVG(tip_rate) * 100, 2) AS avg_tip_rate_pct
FROM `{table_fqn}`
WHERE trip_type = 'yellow'
    AND payment_type = 1
GROUP BY pickup_month
ORDER BY pickup_month

Q: What are the 5 busiest dropoff zones on weekends?
SELECT
    dropoff_zone,
    dropoff_borough,
    COUNT(*) AS n_trips
FROM `{table_fqn}`
WHERE day_type = 'weekend'
    AND do_location_id IS NOT NULL
    AND do_location_id NOT IN (264, 265)
GROUP BY dropoff_zone, dropoff_borough
ORDER BY n_trips DESC
LIMIT 5
'''.strip()

REPAIR_PROMPT_TEMPLATE = '''
The question was: {question}

Your previous query failed in BigQuery.

Query:
{bad_sql}

Error:
{error}

Return a corrected query that follows all the rules. Output ONLY the SQL.
'''.strip()

SUMMARY_SYSTEM_PROMPT = '''
You explain the result of a BigQuery query about NYC taxi and for-hire-vehicle trips in 2025 to a non-technical business user.
You never invent numbers: every number you mention must appear in the result table you are given.
'''.strip()

SUMMARY_PROMPT_TEMPLATE = '''
Question: {question}

SQL that produced the result:
{sql}

Result (CSV, first {n_shown} of {n_total} rows):
{csv}

Return JSON with two fields:
- answer: 1-2 plain-English sentences that directly answer the question. Use ONLY numbers that appear in the result,
  rounded for readability (e.g. 52.1M, 18.4%). Do not speculate about causes.
- assumptions: up to 4 short strings (max 15 words each) describing choices the SQL made that the user did not
  explicitly ask for, e.g. filters, excluded locations, trip types included or excluded, how a term was defined
  (such as what counts as a route), or row limits. Use an empty list if there are none.
'''.strip()

# Structured output schema, so the summary always comes back as valid JSON with exactly these fields.
SUMMARY_SCHEMA = {
    'type': 'OBJECT',
    'properties': {
        'answer': {'type': 'STRING'},
        'assumptions': {'type': 'ARRAY', 'items': {'type': 'STRING'}},
    },
    'required': ['answer', 'assumptions'],
}

def build_system_prompt(table_fqn: str) -> str:

    '''System instruction: role, schema, business rules, output contract, examples.'''

    return SYSTEM_PROMPT_TEMPLATE.format(table_fqn=table_fqn, schema=SCHEMA)

def build_repair_prompt(question: str, bad_sql: str, error: str) -> str:

    '''Follow-up prompt when BigQuery rejects the first query: give the model the error once.'''

    return REPAIR_PROMPT_TEMPLATE.format(question=question, bad_sql=bad_sql, error=error)

def build_summary_prompt(question: str, sql: str, csv: str, n_shown: int, n_total: int) -> str:

    '''Prompt for the plain-English answer and the list of assumptions behind the SQL.'''

    return SUMMARY_PROMPT_TEMPLATE.format(question=question, sql=sql, csv=csv, n_shown=n_shown, n_total=n_total)

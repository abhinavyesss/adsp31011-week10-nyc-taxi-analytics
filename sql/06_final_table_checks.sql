-- =====================================================================
-- Row-count and NULL-count checks on nyc_taxi.trips_analytical.
-- Run each block separately and keep the outputs for the data-quality slide.
-- =====================================================================

-- ---------------------------------------------------------------------
-- A. Row reconciliation: raw -> unified -> final, by trip type.
--    unified_rows must equal the raw file counts from 02 (block A):
--    yellow = 48,722,602 | green = 591,375 | fhv = 25,047,544 | total = 74,361,521.
--    Check: final_rows = unified_rows - dropped_rows.
-- ---------------------------------------------------------------------
WITH unified AS (
    SELECT
        trip_type,
        COUNT(*) AS unified_rows,
        COUNTIF(dq_drop_reason IS NOT NULL) AS dropped_rows
    FROM nyc_taxi.trips_unified
    GROUP BY trip_type
),

final AS (
    SELECT
        trip_type,
        COUNT(*) AS final_rows
    FROM nyc_taxi.trips_analytical
    GROUP BY trip_type
)

SELECT
    u.trip_type,
    u.unified_rows,
    u.dropped_rows,
    f.final_rows,
    ROUND(100 * f.final_rows / u.unified_rows, 2) AS pct_retained,
    (u.unified_rows - u.dropped_rows = f.final_rows) AS reconciles
FROM unified AS u
JOIN final AS f USING (trip_type)
ORDER BY u.unified_rows DESC;

-- ---------------------------------------------------------------------
-- B. Trip-type share of the final table (also the first finding: volume by trip type).
-- ---------------------------------------------------------------------
SELECT
    trip_type,
    COUNT(*) AS n_trips,
    ROUND(100 * COUNT(*) / SUM(COUNT(*)) OVER (), 2) AS pct_share
FROM nyc_taxi.trips_analytical
GROUP BY trip_type
ORDER BY n_trips DESC;

-- ---------------------------------------------------------------------
-- C. NULL counts per column, by trip type.
--    Expected: money / distance / passenger columns are 100% NULL for fhv; airport_fee NULL for green;
--    ehail_fee NULL for yellow. Anything else non-zero is worth a sentence on the slide.
-- ---------------------------------------------------------------------
SELECT
    trip_type,
    COUNT(*) AS n_rows,
    COUNTIF(pickup_datetime IS NULL) AS null_pickup_datetime,
    COUNTIF(dropoff_datetime IS NULL) AS null_dropoff_datetime,
    COUNTIF(pickup_date IS NULL) AS null_pickup_date,
    COUNTIF(pickup_hour IS NULL) AS null_pickup_hour,
    COUNTIF(day_type IS NULL) AS null_day_type,
    COUNTIF(pu_location_id IS NULL) AS null_pu_location_id,
    COUNTIF(do_location_id IS NULL) AS null_do_location_id,
    COUNTIF(pickup_borough = 'Unknown') AS unknown_pickup_borough,
    COUNTIF(dropoff_borough = 'Unknown') AS unknown_dropoff_borough,
    COUNTIF(vendor_id IS NULL) AS null_vendor_id,
    COUNTIF(passenger_count IS NULL) AS null_passenger_count,
    COUNTIF(trip_distance IS NULL) AS null_trip_distance,
    COUNTIF(ratecode_id IS NULL) AS null_ratecode_id,
    COUNTIF(payment_type IS NULL) AS null_payment_type,
    COUNTIF(fare_amount IS NULL) AS null_fare_amount,
    COUNTIF(tip_amount IS NULL) AS null_tip_amount,
    COUNTIF(total_amount IS NULL) AS null_total_amount,
    COUNTIF(congestion_surcharge IS NULL) AS null_congestion_surcharge,
    COUNTIF(airport_fee IS NULL) AS null_airport_fee,
    COUNTIF(cbd_congestion_fee IS NULL) AS null_cbd_congestion_fee,
    COUNTIF(ehail_fee IS NULL) AS null_ehail_fee,
    COUNTIF(tip_rate IS NULL) AS null_tip_rate,
    COUNTIF(dispatching_base_num IS NULL) AS null_dispatching_base_num,
    COUNTIF(sr_flag IS NULL) AS null_sr_flag
FROM nyc_taxi.trips_analytical
GROUP BY trip_type
ORDER BY trip_type;

-- ---------------------------------------------------------------------
-- D. Derived-column sanity checks.
--    Expect: year = 2025 only, months 1-12, hours 0-23, dayofweek 1-7, two day_type values, no negative durations.
-- ---------------------------------------------------------------------
SELECT
    MIN(pickup_year) AS min_year,
    MAX(pickup_year) AS max_year,
    MIN(pickup_month) AS min_month,
    MAX(pickup_month) AS max_month,
    MIN(pickup_hour) AS min_hour,
    MAX(pickup_hour) AS max_hour,
    MIN(pickup_dayofweek) AS min_dow,
    MAX(pickup_dayofweek) AS max_dow,
    COUNT(DISTINCT day_type) AS n_day_types,
    MIN(trip_duration_min) AS min_duration_min,
    MAX(trip_duration_min) AS max_duration_min,
    MIN(tip_rate) AS min_tip_rate,
    MAX(tip_rate) AS max_tip_rate -- Very high values (e.g. > 1) are generous tips on tiny fares; check before quoting averages.
FROM nyc_taxi.trips_analytical;

-- ---------------------------------------------------------------------
-- E. Zone-join coverage: location IDs that did not match the lookup (should be none besides NULLs).
-- ---------------------------------------------------------------------
SELECT
    'pickup' AS side,
    pu_location_id AS location_id,
    COUNT(*) AS n_trips
FROM nyc_taxi.trips_analytical
WHERE pickup_zone = 'Unknown'
    AND pu_location_id IS NOT NULL
GROUP BY location_id
UNION ALL
SELECT
    'dropoff',
    do_location_id,
    COUNT(*)
FROM nyc_taxi.trips_analytical
WHERE dropoff_zone = 'Unknown'
    AND do_location_id IS NOT NULL
GROUP BY do_location_id
ORDER BY n_trips DESC;

-- ---------------------------------------------------------------------
-- F. Table size and partition count (for the methodology slide; also confirms it is a native table, not a view).
--    Uses dataset-level INFORMATION_SCHEMA views (TABLES + PARTITIONS), which only need dataset access.
--    The region-level TABLE_STORAGE view needs project-level bigquery.tables.list, which this account lacks.
-- ---------------------------------------------------------------------
WITH part AS (
    SELECT
        table_name,
        COUNT(*) AS total_partitions,
        SUM(total_rows) AS total_rows,
        SUM(total_logical_bytes) AS total_logical_bytes
    FROM nyc_taxi.INFORMATION_SCHEMA.PARTITIONS
    GROUP BY table_name
)

SELECT
    t.table_name,
    t.table_type, -- expect BASE TABLE (a view would show VIEW)
    p.total_rows,
    p.total_partitions, -- trips_unified is unpartitioned, so it shows 1
    ROUND(p.total_logical_bytes / POW(1024, 3), 2) AS logical_gb
FROM nyc_taxi.INFORMATION_SCHEMA.TABLES AS t
JOIN part AS p USING (table_name)
WHERE
    t.table_name IN ('trips_unified', 'trips_analytical');
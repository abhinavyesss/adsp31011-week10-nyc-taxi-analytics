-- =====================================================================
-- Data-quality profiling on nyc_taxi.trips_unified (native table, so these are cheap).
-- Run each block separately and keep the outputs - they feed the data-quality slide and justify the thresholds.
-- =====================================================================

-- ---------------------------------------------------------------------
-- A. Rows dropped by reason and trip type (the main data-quality table for the slide).
-- ---------------------------------------------------------------------
SELECT
    trip_type,
    IFNULL(dq_drop_reason, 'KEPT') AS outcome,
    COUNT(*) AS n_rows,
    ROUND(100 * COUNT(*) / SUM(COUNT(*)) OVER (PARTITION BY trip_type), 3) AS pct_of_trip_type
FROM nyc_taxi.trips_unified
GROUP BY trip_type, outcome
ORDER BY trip_type, n_rows DESC;

-- ---------------------------------------------------------------------
-- B. Keep-but-flag counts on the rows that survive the drop rules.
-- ---------------------------------------------------------------------
SELECT
    trip_type,
    COUNT(*) AS n_kept,
    COUNTIF(dq_null_location) AS n_null_location,
    COUNTIF(dq_unknown_zone) AS n_unknown_zone,
    COUNTIF(dq_very_short) AS n_very_short,
    COUNTIF(dq_dropoff_next_year) AS n_dropoff_next_year,
    COUNTIF(dq_fare_outlier) AS n_fare_outlier,
    COUNTIF(dq_speed_outlier) AS n_speed_outlier
FROM nyc_taxi.trips_unified
WHERE dq_drop_reason IS NULL
GROUP BY trip_type
ORDER BY trip_type;

-- ---------------------------------------------------------------------
-- C. Raw NULL counts per key column, before any filtering.
-- ---------------------------------------------------------------------
SELECT
    trip_type,
    COUNT(*) AS n_rows,
    COUNTIF(pickup_datetime IS NULL) AS null_pickup_dt,
    COUNTIF(dropoff_datetime IS NULL) AS null_dropoff_dt,
    COUNTIF(pu_location_id IS NULL) AS null_pu_location,
    COUNTIF(do_location_id IS NULL) AS null_do_location,
    COUNTIF(passenger_count IS NULL) AS null_passenger_count,
    COUNTIF(trip_distance IS NULL) AS null_trip_distance,
    COUNTIF(fare_amount IS NULL) AS null_fare_amount,
    COUNTIF(tip_amount IS NULL) AS null_tip_amount,
    COUNTIF(payment_type IS NULL) AS null_payment_type
FROM nyc_taxi.trips_unified
GROUP BY trip_type
ORDER BY trip_type;

-- ---------------------------------------------------------------------
-- D. Pickups outside 2025 by year-month (shows whether these are stray clock errors or a whole bad file).
-- ---------------------------------------------------------------------
SELECT
    trip_type,
    FORMAT_DATETIME('%Y-%m', pickup_datetime) AS pickup_year_month,
    COUNT(*) AS n_rows
FROM nyc_taxi.trips_unified
WHERE dq_drop_reason = 'pickup_outside_2025'
GROUP BY trip_type, pickup_year_month
ORDER BY trip_type, pickup_year_month;

-- ---------------------------------------------------------------------
-- E. Duration distribution (justifies the 4-hour cap).
--    Percentiles on positive durations only; look for the long tail just under 24h (meter never stopped).
-- ---------------------------------------------------------------------
SELECT
    trip_type,
    APPROX_QUANTILES(trip_duration_sec / 60, 1000)[OFFSET(500)] AS p50_min,
    APPROX_QUANTILES(trip_duration_sec / 60, 1000)[OFFSET(990)] AS p99_min,
    APPROX_QUANTILES(trip_duration_sec / 60, 1000)[OFFSET(999)] AS p999_min,
    MAX(trip_duration_sec / 60) AS max_min,
    COUNTIF(trip_duration_sec > 2 * 3600) AS n_over_2h,
    COUNTIF(trip_duration_sec > 4 * 3600) AS n_over_4h,
    COUNTIF(trip_duration_sec > 6 * 3600) AS n_over_6h,
    COUNTIF(trip_duration_sec BETWEEN 23 * 3600 AND 24 * 3600) AS n_23_to_24h
FROM nyc_taxi.trips_unified
WHERE trip_duration_sec > 0
GROUP BY trip_type
ORDER BY trip_type;

-- ---------------------------------------------------------------------
-- F. Distance and fare distribution, yellow/green only (justifies the 100-mile cap and the fare <= 0 rule).
-- ---------------------------------------------------------------------
SELECT
    trip_type,
    COUNTIF(trip_distance <= 0) AS n_distance_le_0,
    APPROX_QUANTILES(trip_distance, 1000)[OFFSET(500)] AS p50_miles,
    APPROX_QUANTILES(trip_distance, 1000)[OFFSET(999)] AS p999_miles,
    MAX(trip_distance) AS max_miles,
    COUNTIF(trip_distance > 100) AS n_over_100mi,
    COUNTIF(fare_amount < 0) AS n_fare_negative,
    COUNTIF(fare_amount = 0) AS n_fare_zero,
    APPROX_QUANTILES(fare_amount, 1000)[OFFSET(500)] AS p50_fare,
    APPROX_QUANTILES(fare_amount, 1000)[OFFSET(999)] AS p999_fare,
    MAX(fare_amount) AS max_fare
FROM nyc_taxi.trips_unified
WHERE trip_type IN ('yellow', 'green')
GROUP BY trip_type
ORDER BY trip_type;

-- ---------------------------------------------------------------------
-- G. Timestamp sanity check: hour-of-day curve on January kept rows.
--    Expect a trough around 04:00-05:00 and an evening peak around 17:00-19:00.
--    If the curve looks shifted by 4-5 hours, the DATETIME cast in 03 is wrong.
-- ---------------------------------------------------------------------
SELECT
    EXTRACT(HOUR FROM pickup_datetime) AS pickup_hour,
    COUNT(*) AS n_trips
FROM nyc_taxi.trips_unified
WHERE 
    dq_drop_reason IS NULL AND 
    pickup_datetime < DATETIME '2025-02-01'
GROUP BY pickup_hour
ORDER BY pickup_hour;
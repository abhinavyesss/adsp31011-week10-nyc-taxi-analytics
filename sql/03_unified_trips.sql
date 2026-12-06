-- =====================================================================
-- Builds nyc_taxi.trips_unified: Yellow + Green + FHV in one schema, with a trip_type column.
-- Keeps EVERY source row and tags it with a dq_drop_reason (NULL = keep) and dq_* flags,
-- so the data-quality slide can report exactly what was dropped/flagged and why.
-- This is the only step that scans the external tables in full (~74M rows, one pass).
-- =====================================================================

-- ---------------------------------------------------------------------
-- 0. Column-mapping decisions (these will be documented in the presentation, too):
--    - Timestamps: tpep_* (yellow), lpep_* (green), pickup/dropOff_datetime (fhv) -> pickup_datetime / dropoff_datetime.
--      Cast TIMESTAMP -> DATETIME: TLC stores NYC wall-clock time with no time zone, and BigQuery reads it as UTC.
--      DATETIME(ts) keeps the wall-clock value. Do NOT convert to 'America/New_York' (that would shift hours by 4-5).
--    - Location IDs: PULocationID / PUlocationID (fhv) -> pu_location_id; same for dropoff.
--    - Green's own trip_type (1 = street-hail, 2 = dispatch) is renamed green_trip_type to avoid clashing with our trip_type.
--    - Airport_fee exists only in yellow; ehail_fee only in green; SR_Flag and base numbers only in fhv.
--    - FHV has no fare, distance, passenger, payment or tip fields -> NULL.
-- ---------------------------------------------------------------------

-- ---------------------------------------------------------------------
-- 1. Unified trip table.
--    TODO (dev/cost): to test on one month first, uncomment the _FILE_NAME filters below.
--    BigQuery prunes files on _FILE_NAME, so only January is scanned.
-- ---------------------------------------------------------------------
CREATE OR REPLACE TABLE nyc_taxi.trips_unified
CLUSTER BY trip_type
AS
WITH
yellow AS (
    SELECT
        'yellow' AS trip_type,
        VendorID AS vendor_id,
        CAST(NULL AS STRING) AS dispatching_base_num,
        CAST(NULL AS STRING) AS affiliated_base_num,
        DATETIME(tpep_pickup_datetime) AS pickup_datetime,
        DATETIME(tpep_dropoff_datetime) AS dropoff_datetime,
        PULocationID AS pu_location_id,
        DOLocationID AS do_location_id,
        passenger_count,
        trip_distance,
        RatecodeID AS ratecode_id,
        store_and_fwd_flag,
        payment_type,
        fare_amount,
        extra,
        mta_tax,
        tip_amount,
        tolls_amount,
        improvement_surcharge,
        congestion_surcharge,
        Airport_fee AS airport_fee,
        cbd_congestion_fee,
        CAST(NULL AS FLOAT64) AS ehail_fee,
        total_amount,
        CAST(NULL AS INT64) AS green_trip_type,
        CAST(NULL AS INT64) AS sr_flag,
        _FILE_NAME AS source_file
    FROM nyc_taxi.ext_yellow
    -- WHERE _FILE_NAME LIKE '%2025-01%'
),

green AS (
    SELECT
        'green' AS trip_type,
        VendorID AS vendor_id,
        CAST(NULL AS STRING) AS dispatching_base_num,
        CAST(NULL AS STRING) AS affiliated_base_num,
        DATETIME(lpep_pickup_datetime) AS pickup_datetime,
        DATETIME(lpep_dropoff_datetime) AS dropoff_datetime,
        PULocationID AS pu_location_id,
        DOLocationID AS do_location_id,
        passenger_count,
        trip_distance,
        RatecodeID AS ratecode_id,
        store_and_fwd_flag,
        payment_type,
        fare_amount,
        extra,
        mta_tax,
        tip_amount,
        tolls_amount,
        improvement_surcharge,
        congestion_surcharge,
        CAST(NULL AS FLOAT64) AS airport_fee,
        cbd_congestion_fee,
        ehail_fee,
        total_amount,
        trip_type AS green_trip_type,
        CAST(NULL AS INT64) AS sr_flag,
        _FILE_NAME AS source_file
    FROM nyc_taxi.ext_green
    -- WHERE _FILE_NAME LIKE '%2025-01%'
),

fhv AS (
    SELECT
        'fhv' AS trip_type,
        CAST(NULL AS INT64) AS vendor_id,
        dispatching_base_num,
        Affiliated_base_number AS affiliated_base_num,
        DATETIME(pickup_datetime) AS pickup_datetime,
        DATETIME(dropOff_datetime) AS dropoff_datetime,
        PUlocationID AS pu_location_id,
        DOlocationID AS do_location_id,
        CAST(NULL AS INT64) AS passenger_count,
        CAST(NULL AS FLOAT64) AS trip_distance,
        CAST(NULL AS INT64) AS ratecode_id,
        CAST(NULL AS STRING) AS store_and_fwd_flag,
        CAST(NULL AS INT64) AS payment_type,
        CAST(NULL AS FLOAT64) AS fare_amount,
        CAST(NULL AS FLOAT64) AS extra,
        CAST(NULL AS FLOAT64) AS mta_tax,
        CAST(NULL AS FLOAT64) AS tip_amount,
        CAST(NULL AS FLOAT64) AS tolls_amount,
        CAST(NULL AS FLOAT64) AS improvement_surcharge,
        CAST(NULL AS FLOAT64) AS congestion_surcharge,
        CAST(NULL AS FLOAT64) AS airport_fee,
        CAST(NULL AS FLOAT64) AS cbd_congestion_fee,
        CAST(NULL AS FLOAT64) AS ehail_fee,
        CAST(NULL AS FLOAT64) AS total_amount,
        CAST(NULL AS INT64) AS green_trip_type,
        SR_Flag AS sr_flag,
        _FILE_NAME AS source_file
    FROM nyc_taxi.ext_fhv
    -- WHERE _FILE_NAME LIKE '%2025-01%'
),

all_trips AS (
    SELECT * FROM yellow
    UNION ALL
    SELECT * FROM green
    UNION ALL
    SELECT * FROM fhv
),

with_duration AS (
    SELECT
        *,
        DATETIME_DIFF(dropoff_datetime, pickup_datetime, SECOND) AS trip_duration_sec
    FROM all_trips
)

SELECT
    *,
    -- -----------------------------------------------------------------
    -- Drop rules, checked in priority order (first match wins).
    -- Distance/fare rules apply to yellow/green only (FHV has no such fields).
    -- -----------------------------------------------------------------
    CASE
        WHEN pickup_datetime IS NULL OR dropoff_datetime IS NULL THEN 'null_timestamp'
        WHEN pickup_datetime < DATETIME '2025-01-01' OR pickup_datetime >= DATETIME '2026-01-01' THEN 'pickup_outside_2025'
        WHEN trip_duration_sec <= 0 THEN 'nonpositive_duration'
        WHEN trip_duration_sec > 4 * 3600 THEN 'duration_over_4h' -- Meter left running; no in-city trip plausibly takes > 4h.
        WHEN trip_type != 'fhv' AND IFNULL(trip_distance, 0) <= 0 THEN 'nonpositive_distance'
        WHEN trip_type != 'fhv' AND trip_distance > 100 THEN 'distance_over_100mi' -- Odometer glitches (values in the 1000s+).
        WHEN trip_type != 'fhv' AND IFNULL(fare_amount, 0) <= 0 THEN 'nonpositive_fare' -- Voids, refunds, disputes.
        WHEN trip_type != 'fhv' AND total_amount < 0 THEN 'negative_total'
        ELSE NULL
    END AS dq_drop_reason,
    -- -----------------------------------------------------------------
    -- Keep-but-flag rules (rows stay in the final table).
    -- IFNULL(..., FALSE) so flags are always TRUE/FALSE, never NULL (NULL inputs, e.g. FHV fare, would otherwise give NULL).
    -- -----------------------------------------------------------------
    (pu_location_id IS NULL OR do_location_id IS NULL) AS dq_null_location, -- Common in FHV; kept for volume/temporal analysis.
    IFNULL(pu_location_id IN (264, 265) OR do_location_id IN (264, 265), FALSE) AS dq_unknown_zone, -- 264 = Unknown, 265 = Outside of NYC.
    IFNULL(trip_duration_sec BETWEEN 1 AND 59, FALSE) AS dq_very_short,
    IFNULL(dropoff_datetime >= DATETIME '2026-01-01', FALSE) AS dq_dropoff_next_year, -- New Year's Eve trips crossing midnight; legitimate.
    IFNULL(fare_amount > 500, FALSE) AS dq_fare_outlier,
    IFNULL(SAFE_DIVIDE(trip_distance, trip_duration_sec / 3600) > 80, FALSE) AS dq_speed_outlier -- > 80 mph average is implausible in NYC.
FROM with_duration;
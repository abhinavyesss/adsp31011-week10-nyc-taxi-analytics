-- =====================================================================
-- Builds nyc_taxi.trips_analytical: the final, materialized table the Streamlit app queries.
-- Applies the drop rules from 03, joins zones for pickup and dropoff, and adds derived columns.
-- =====================================================================

-- ---------------------------------------------------------------------
-- 1. Final analytical table.
--    Partitioned by pickup_date and clustered so app queries filtered by date / trip type / borough scan less.
--    Borough/zone for NULL or unmatched location IDs -> 'Unknown' so GROUP BY results have no blank label.
--    The lookup's own codes are kept as-is (264 = Unknown, 265 = Outside of NYC); dq_unknown_zone marks both.
-- ---------------------------------------------------------------------
CREATE OR REPLACE TABLE nyc_taxi.trips_analytical
PARTITION BY pickup_date
CLUSTER BY trip_type, pickup_borough, pu_location_id
OPTIONS (
    description = 'NYC 2025 Yellow/Green/FHV trips, cleaned, zone-enriched. One row per trip.'
)
AS
SELECT
    -- Trip identity.
    t.trip_type,
    t.vendor_id,
    t.dispatching_base_num,
    t.affiliated_base_num,
    t.green_trip_type,
    t.sr_flag,
    -- Time.
    t.pickup_datetime,
    t.dropoff_datetime,
    DATE(t.pickup_datetime) AS pickup_date,
    EXTRACT(YEAR FROM t.pickup_datetime) AS pickup_year,
    EXTRACT(MONTH FROM t.pickup_datetime) AS pickup_month,
    DATE_TRUNC(DATE(t.pickup_datetime), WEEK(MONDAY)) AS pickup_week,  -- week start (Monday), for weekly trends
    EXTRACT(DAYOFWEEK FROM t.pickup_datetime) AS pickup_dayofweek,  -- BigQuery convention: 1 = Sunday ... 7 = Saturday
    FORMAT_DATETIME('%A', t.pickup_datetime) AS pickup_dayname,
    EXTRACT(HOUR FROM t.pickup_datetime) AS pickup_hour,
    IF(EXTRACT(DAYOFWEEK FROM t.pickup_datetime) IN (1, 7), 'weekend', 'weekday') AS day_type,
    ROUND(t.trip_duration_sec / 60, 2) AS trip_duration_min,
    -- Geography.
    t.pu_location_id,
    IFNULL(pz.Borough, 'Unknown') AS pickup_borough,
    IFNULL(pz.Zone, 'Unknown') AS pickup_zone,
    IFNULL(pz.service_zone, 'Unknown') AS pickup_service_zone,
    t.do_location_id,
    IFNULL(dz.Borough, 'Unknown') AS dropoff_borough,
    IFNULL(dz.Zone, 'Unknown') AS dropoff_zone,
    IFNULL(dz.service_zone, 'Unknown') AS dropoff_service_zone,
    -- Trip details (NULL for fhv).
    t.passenger_count,
    t.trip_distance,
    ROUND(SAFE_DIVIDE(t.trip_distance, t.trip_duration_sec / 3600), 2) AS avg_speed_mph,
    t.ratecode_id,
    t.store_and_fwd_flag,
    t.payment_type, -- 1 = credit card, 2 = cash, 3 = no charge, 4 = dispute, 0 = flex fare / unknown.
    -- Money (NULL for fhv).
    t.fare_amount,
    t.extra,
    t.mta_tax,
    t.tip_amount,
    t.tolls_amount,
    t.improvement_surcharge,
    t.congestion_surcharge,
    t.airport_fee,
    t.cbd_congestion_fee,
    t.ehail_fee,
    t.total_amount,
    -- tip_rate = tip / fare. Cash tips are not recorded, so filter payment_type = 1 when analysing tipping behaviour.
    ROUND(SAFE_DIVIDE(t.tip_amount, t.fare_amount), 4) AS tip_rate,
    t.dq_null_location,
    t.dq_unknown_zone,
    t.dq_very_short,
    t.dq_dropoff_next_year,
    t.dq_fare_outlier,
    t.dq_speed_outlier

FROM nyc_taxi.trips_unified AS t
LEFT JOIN nyc_taxi.ext_zones AS pz ON t.pu_location_id = pz.LocationID
LEFT JOIN nyc_taxi.ext_zones AS dz ON t.do_location_id = dz.LocationID
WHERE t.dq_drop_reason IS NULL;
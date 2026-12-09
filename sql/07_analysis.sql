-- =====================================================================
-- Analysis queries behind every claim in the presentation.
-- All run on the materialized nyc_taxi.trips_analytical table (native, partitioned), so each is cheap.
-- Run each block separately and keep the outputs; block numbers match the slides.
-- =====================================================================

-- =====================================================================
-- VOLUME.
-- =====================================================================

-- ---------------------------------------------------------------------
-- 1. Volume and share by trip type.
-- ---------------------------------------------------------------------
SELECT
    trip_type,
    COUNT(*) AS n_trips,
    ROUND(100 * COUNT(*) / SUM(COUNT(*)) OVER (), 2) AS pct_share,
    ROUND(COUNT(*) / 365, 0) AS avg_trips_per_day
FROM nyc_taxi.trips_analytical
GROUP BY trip_type
ORDER BY n_trips DESC;

-- ---------------------------------------------------------------------
-- 2. Monthly trips by trip type (one row per month, one column per type).
-- ---------------------------------------------------------------------
SELECT
    pickup_month,
    COUNTIF(trip_type = 'yellow') AS yellow,
    COUNTIF(trip_type = 'green') AS green,
    COUNTIF(trip_type = 'fhv') AS fhv,
    COUNT(*) AS total,
    ROUND(100 * COUNTIF(trip_type = 'fhv') / COUNT(*), 2) AS pct_fhv
FROM nyc_taxi.trips_analytical
GROUP BY pickup_month
ORDER BY pickup_month;

-- =====================================================================
-- TEMPORAL.
-- =====================================================================

-- ---------------------------------------------------------------------
-- 3. Daily trips (365 rows, for the daily trend line chart).
-- ---------------------------------------------------------------------
SELECT
    pickup_date,
    pickup_dayname,
    COUNTIF(trip_type = 'yellow') AS yellow,
    COUNTIF(trip_type = 'green') AS green,
    COUNTIF(trip_type = 'fhv') AS fhv,
    COUNT(*) AS total
FROM nyc_taxi.trips_analytical
GROUP BY pickup_date, pickup_dayname
ORDER BY pickup_date;

-- ---------------------------------------------------------------------
-- 4. The 10 busiest and 10 quietest days (spikes and dips worth explaining: holidays, storms, events).
-- ---------------------------------------------------------------------
WITH daily AS (
    SELECT
        pickup_date,
        pickup_dayname,
        COUNT(*) AS n_trips
    FROM nyc_taxi.trips_analytical
    GROUP BY pickup_date, pickup_dayname
),

ranked AS (
    SELECT
        *,
        RANK() OVER (ORDER BY n_trips DESC) AS rank_busiest,
        RANK() OVER (ORDER BY n_trips ASC) AS rank_quietest,
        ROUND(100 * (n_trips / AVG(n_trips) OVER () - 1), 1) AS pct_vs_avg_day
    FROM daily
)

SELECT
    IF(rank_busiest <= 10, 'busiest', 'quietest') AS category,
    pickup_date,
    pickup_dayname,
    n_trips,
    pct_vs_avg_day
FROM ranked
WHERE
    rank_busiest <= 10 OR
    rank_quietest <= 10
ORDER BY category, n_trips DESC;

-- ---------------------------------------------------------------------
-- 5. Day of week: average trips per day, by trip type.
--    Dividing by the number of distinct dates avoids bias from 2025 having 53 Wednesdays and 52 of every other weekday.
-- ---------------------------------------------------------------------
SELECT
    pickup_dayofweek,
    pickup_dayname,
    COUNT(DISTINCT pickup_date) AS n_days,
    ROUND(COUNTIF(trip_type = 'yellow') / COUNT(DISTINCT pickup_date), 0) AS yellow_per_day,
    ROUND(COUNTIF(trip_type = 'green') / COUNT(DISTINCT pickup_date), 0) AS green_per_day,
    ROUND(COUNTIF(trip_type = 'fhv') / COUNT(DISTINCT pickup_date), 0) AS fhv_per_day,
    ROUND(COUNT(*) / COUNT(DISTINCT pickup_date), 0) AS total_per_day
FROM nyc_taxi.trips_analytical
GROUP BY pickup_dayofweek, pickup_dayname
ORDER BY pickup_dayofweek;

-- ---------------------------------------------------------------------
-- 6. Hour-of-day demand curve, as % of each trip type's own trips (so the shapes are comparable despite different scale).
-- ---------------------------------------------------------------------
SELECT
    pickup_hour,
    ROUND(100 * COUNTIF(trip_type = 'yellow') / SUM(COUNTIF(trip_type = 'yellow')) OVER (), 2) AS yellow_pct,
    ROUND(100 * COUNTIF(trip_type = 'green') / SUM(COUNTIF(trip_type = 'green')) OVER (), 2) AS green_pct,
    ROUND(100 * COUNTIF(trip_type = 'fhv') / SUM(COUNTIF(trip_type = 'fhv')) OVER (), 2) AS fhv_pct,
    COUNT(*) AS total_trips
FROM nyc_taxi.trips_analytical
GROUP BY pickup_hour
ORDER BY pickup_hour;

-- ---------------------------------------------------------------------
-- 7. Weekday vs weekend hour curve: average trips per hour per day (all trip types).
-- ---------------------------------------------------------------------
SELECT
    pickup_hour,
    ROUND(COUNTIF(day_type = 'weekday') / COUNT(DISTINCT IF(day_type = 'weekday', pickup_date, NULL)), 0) AS weekday_avg_trips,
    ROUND(COUNTIF(day_type = 'weekend') / COUNT(DISTINCT IF(day_type = 'weekend', pickup_date, NULL)), 0) AS weekend_avg_trips
FROM nyc_taxi.trips_analytical
GROUP BY pickup_hour
ORDER BY pickup_hour;

-- =====================================================================
-- GEOGRAPHIC.
-- Zones 264 (Unknown) and 265 (Outside of NYC) and NULL location IDs are excluded from rankings.
-- FHV only contributes trips where the zone is known (a minority of FHV trips; see the data-quality slide).
-- =====================================================================

-- ---------------------------------------------------------------------
-- 8. Top 10 pickup zones.
-- ---------------------------------------------------------------------
SELECT
    pickup_zone,
    pickup_borough,
    COUNT(*) AS n_trips,
    ROUND(100 * COUNT(*) / SUM(COUNT(*)) OVER (), 2) AS pct_of_known_pickups,
    ROUND(100 * COUNTIF(trip_type = 'yellow') / COUNT(*), 1) AS pct_yellow
FROM nyc_taxi.trips_analytical
WHERE
    pu_location_id IS NOT NULL AND
    pu_location_id NOT IN (264, 265)
GROUP BY pickup_zone, pickup_borough
ORDER BY n_trips DESC
LIMIT 10;

-- ---------------------------------------------------------------------
-- 9. Top 10 dropoff zones.
-- ---------------------------------------------------------------------
SELECT
    dropoff_zone,
    dropoff_borough,
    COUNT(*) AS n_trips,
    ROUND(100 * COUNT(*) / SUM(COUNT(*)) OVER (), 2) AS pct_of_known_dropoffs
FROM nyc_taxi.trips_analytical
WHERE
    do_location_id IS NOT NULL AND
    do_location_id NOT IN (264, 265)
GROUP BY dropoff_zone, dropoff_borough
ORDER BY n_trips DESC
LIMIT 10;

-- ---------------------------------------------------------------------
-- 10. Busiest borough pairs (pickup borough -> dropoff borough).
-- ---------------------------------------------------------------------
SELECT
    pickup_borough,
    dropoff_borough,
    COUNT(*) AS n_trips,
    ROUND(100 * COUNT(*) / SUM(COUNT(*)) OVER (), 2) AS pct_of_known_trips
FROM nyc_taxi.trips_analytical
WHERE
    pu_location_id IS NOT NULL AND
    do_location_id IS NOT NULL AND
    pu_location_id NOT IN (264, 265) AND
    do_location_id NOT IN (264, 265)
GROUP BY pickup_borough, dropoff_borough
ORDER BY n_trips DESC
LIMIT 15;

-- ---------------------------------------------------------------------
-- 11. Geographic imbalance: zones with the largest net outflow and net inflow.
--     Net flow = dropoffs - pickups, on trips with both ends known. Negative = more trips leave than arrive.
--     Only zones with at least 50,000 movements, so small zones with noisy ratios do not dominate.
-- ---------------------------------------------------------------------
WITH known AS (
    SELECT
        pu_location_id,
        pickup_zone,
        pickup_borough,
        do_location_id,
        dropoff_zone,
        dropoff_borough
    FROM nyc_taxi.trips_analytical
    WHERE
        pu_location_id IS NOT NULL AND
        do_location_id IS NOT NULL AND
        pu_location_id NOT IN (264, 265) AND
        do_location_id NOT IN (264, 265)
),

pickups AS (
    SELECT
        pickup_zone AS zone,
        pickup_borough AS borough,
        COUNT(*) AS n_pickups
    FROM known
    GROUP BY zone, borough
),

dropoffs AS (
    SELECT
        dropoff_zone AS zone,
        dropoff_borough AS borough,
        COUNT(*) AS n_dropoffs
    FROM known
    GROUP BY zone, borough
),

flows AS (
    SELECT
        zone,
        borough,
        IFNULL(p.n_pickups, 0) AS n_pickups,
        IFNULL(d.n_dropoffs, 0) AS n_dropoffs,
        IFNULL(d.n_dropoffs, 0) - IFNULL(p.n_pickups, 0) AS net_inflow,
        ROUND(SAFE_DIVIDE(IFNULL(d.n_dropoffs, 0), IFNULL(p.n_pickups, 0)), 2) AS dropoff_to_pickup_ratio
    FROM pickups AS p
    FULL OUTER JOIN dropoffs AS d USING (zone, borough)
    WHERE
        IFNULL(p.n_pickups, 0) + IFNULL(d.n_dropoffs, 0) >= 50000
),

ranked AS (
    SELECT
        *,
        ROW_NUMBER() OVER (ORDER BY net_inflow DESC) AS rank_inflow,
        ROW_NUMBER() OVER (ORDER BY net_inflow ASC) AS rank_outflow
    FROM flows
)

SELECT
    IF(net_inflow > 0, 'net_inflow (more arrivals)', 'net_outflow (more departures)') AS category,
    zone,
    borough,
    n_pickups,
    n_dropoffs,
    net_inflow,
    dropoff_to_pickup_ratio
FROM ranked
WHERE
    rank_inflow <= 10 OR
    rank_outflow <= 10
ORDER BY net_inflow DESC;

-- ---------------------------------------------------------------------
-- 12. Airport trips (JFK = 132, LaGuardia = 138, Newark = 1), by direction and trip type.
-- ---------------------------------------------------------------------
WITH airport_trips AS (
    SELECT
        trip_type,
        CASE
            WHEN pu_location_id IN (1, 132, 138) AND do_location_id IN (1, 132, 138) THEN 'airport_to_airport'
            WHEN pu_location_id IN (1, 132, 138) THEN 'from_airport'
            ELSE 'to_airport'
        END AS direction,
        CASE
            WHEN pu_location_id = 132 OR do_location_id = 132 THEN 'JFK'
            WHEN pu_location_id = 138 OR do_location_id = 138 THEN 'LaGuardia'
            ELSE 'Newark'
        END AS airport
    FROM nyc_taxi.trips_analytical
    WHERE
        pu_location_id IN (1, 132, 138) OR
        do_location_id IN (1, 132, 138)
)

SELECT
    airport,
    direction,
    COUNTIF(trip_type = 'yellow') AS yellow,
    COUNTIF(trip_type = 'green') AS green,
    COUNTIF(trip_type = 'fhv') AS fhv,
    COUNT(*) AS total
FROM airport_trips
GROUP BY airport, direction
ORDER BY airport, direction;

-- ---------------------------------------------------------------------
-- 13. Most common routes between different zones, plus the share of same-zone trips for context.
--     A route is defined as movement between two different zones (same-zone trips are short local hops).
-- ---------------------------------------------------------------------
SELECT
    pickup_zone,
    dropoff_zone,
    pickup_borough,
    COUNT(*) AS n_trips,
    ROUND(APPROX_QUANTILES(trip_duration_min, 100)[OFFSET(50)], 1) AS p50_duration_min,
    ROUND(100 * COUNTIF(trip_type = 'yellow') / COUNT(*), 1) AS pct_yellow
FROM nyc_taxi.trips_analytical
WHERE
    pu_location_id IS NOT NULL AND
    do_location_id IS NOT NULL AND
    pu_location_id NOT IN (264, 265) AND
    do_location_id NOT IN (264, 265) AND
    pu_location_id != do_location_id
GROUP BY pickup_zone, dropoff_zone, pickup_borough
ORDER BY n_trips DESC
LIMIT 10;

-- =====================================================================
-- TRIP BEHAVIOR (yellow and green only: FHV has no distance, fare or tip fields).
-- Fare and speed outliers are excluded so a handful of extreme rows do not move the averages.
-- =====================================================================

-- ---------------------------------------------------------------------
-- 14. Distance, duration, fare and speed profile by trip type (FHV duration included for comparison).
-- ---------------------------------------------------------------------
SELECT
    trip_type,
    COUNT(*) AS n_trips,
    ROUND(APPROX_QUANTILES(trip_duration_min, 100)[OFFSET(50)], 1) AS p50_duration_min,
    ROUND(AVG(trip_duration_min), 1) AS avg_duration_min,
    ROUND(APPROX_QUANTILES(trip_distance, 100)[OFFSET(50)], 2) AS p50_distance_mi,
    ROUND(AVG(trip_distance), 2) AS avg_distance_mi,
    ROUND(APPROX_QUANTILES(fare_amount, 100)[OFFSET(50)], 2) AS p50_fare,
    ROUND(AVG(fare_amount), 2) AS avg_fare,
    ROUND(AVG(total_amount), 2) AS avg_total,
    ROUND(SAFE_DIVIDE(SUM(fare_amount), SUM(trip_distance)), 2) AS fare_per_mile,
    ROUND(APPROX_QUANTILES(avg_speed_mph, 100)[OFFSET(50)], 1) AS p50_speed_mph
FROM nyc_taxi.trips_analytical
WHERE
    NOT dq_fare_outlier AND
    NOT dq_speed_outlier
GROUP BY trip_type
ORDER BY n_trips DESC;

-- ---------------------------------------------------------------------
-- 15. Distance bands: how fare, duration, speed and tipping change with trip length (yellow + green).
-- ---------------------------------------------------------------------
SELECT
    CASE
        WHEN trip_distance < 1 THEN '1. <1 mi'
        WHEN trip_distance < 2 THEN '2. 1-2 mi'
        WHEN trip_distance < 5 THEN '3. 2-5 mi'
        WHEN trip_distance < 10 THEN '4. 5-10 mi'
        WHEN trip_distance < 20 THEN '5. 10-20 mi'
        ELSE '6. 20+ mi'
    END AS distance_band,
    COUNT(*) AS n_trips,
    ROUND(AVG(fare_amount), 2) AS avg_fare,
    ROUND(SAFE_DIVIDE(SUM(fare_amount), SUM(trip_distance)), 2) AS fare_per_mile,
    ROUND(AVG(trip_duration_min), 1) AS avg_duration_min,
    ROUND(APPROX_QUANTILES(avg_speed_mph, 100)[OFFSET(50)], 1) AS p50_speed_mph,
    ROUND(100 * AVG(IF(payment_type = 1, tip_rate, NULL)), 2) AS avg_card_tip_rate_pct
FROM nyc_taxi.trips_analytical
WHERE
    trip_type IN ('yellow', 'green') AND
    NOT dq_fare_outlier AND
    NOT dq_speed_outlier
GROUP BY distance_band
ORDER BY distance_band;

-- ---------------------------------------------------------------------
-- 16. Payment mix and tipping by trip type.
--     Tips are only recorded for card payments, so the tip rate uses payment_type = 1 only.
--     The median is reported alongside the mean because a few large tips on tiny fares inflate the mean.
-- ---------------------------------------------------------------------
SELECT
    trip_type,
    COUNT(*) AS n_trips,
    ROUND(100 * COUNTIF(payment_type = 1) / COUNT(*), 2) AS pct_card,
    ROUND(100 * COUNTIF(payment_type = 2) / COUNT(*), 2) AS pct_cash,
    ROUND(100 * COUNTIF(payment_type = 0 OR payment_type IS NULL) / COUNT(*), 2) AS pct_flex_or_unknown,
    ROUND(100 * AVG(IF(payment_type = 1, tip_rate, NULL)), 2) AS avg_card_tip_rate_pct,
    ROUND(100 * APPROX_QUANTILES(IF(payment_type = 1, tip_rate, NULL), 100)[OFFSET(50)], 2) AS p50_card_tip_rate_pct,
    ROUND(100 * COUNTIF(payment_type = 1 AND tip_amount = 0) / NULLIF(COUNTIF(payment_type = 1), 0), 2) AS pct_card_no_tip
FROM nyc_taxi.trips_analytical
WHERE
    trip_type IN ('yellow', 'green') AND
    NOT dq_fare_outlier
GROUP BY trip_type
ORDER BY n_trips DESC;

-- ---------------------------------------------------------------------
-- 17. Card tip rate by hour of day (yellow), to show when riders tip most.
-- ---------------------------------------------------------------------
SELECT
    pickup_hour,
    COUNT(*) AS n_card_trips,
    ROUND(100 * AVG(tip_rate), 2) AS avg_card_tip_rate_pct,
    ROUND(100 * COUNTIF(tip_amount = 0) / COUNT(*), 2) AS pct_no_tip
FROM nyc_taxi.trips_analytical
WHERE
    trip_type = 'yellow' AND
    payment_type = 1 AND
    NOT dq_fare_outlier
GROUP BY pickup_hour
ORDER BY pickup_hour;

-- ---------------------------------------------------------------------
-- 18. Card tip rate by pickup borough (yellow + green).
-- ---------------------------------------------------------------------
SELECT
    pickup_borough,
    COUNT(*) AS n_card_trips,
    ROUND(100 * AVG(tip_rate), 2) AS avg_card_tip_rate_pct,
    ROUND(AVG(fare_amount), 2) AS avg_fare
FROM nyc_taxi.trips_analytical
WHERE
    trip_type IN ('yellow', 'green') AND
    payment_type = 1 AND
    NOT dq_fare_outlier AND
    pu_location_id IS NOT NULL AND
    pu_location_id NOT IN (264, 265)
GROUP BY pickup_borough
ORDER BY n_card_trips DESC;

-- ---------------------------------------------------------------------
-- 19. Congestion by hour: median yellow speed and median FHV duration (traffic shows up in both).
-- ---------------------------------------------------------------------
SELECT
    pickup_hour,
    ROUND(APPROX_QUANTILES(IF(trip_type = 'yellow', avg_speed_mph, NULL), 100)[OFFSET(50)], 1) AS yellow_p50_speed_mph,
    ROUND(APPROX_QUANTILES(IF(trip_type = 'yellow', trip_duration_min, NULL), 100)[OFFSET(50)], 1) AS yellow_p50_duration_min,
    ROUND(APPROX_QUANTILES(IF(trip_type = 'fhv', trip_duration_min, NULL), 100)[OFFSET(50)], 1) AS fhv_p50_duration_min
FROM nyc_taxi.trips_analytical
WHERE
    NOT dq_speed_outlier
GROUP BY pickup_hour
ORDER BY pickup_hour;

-- ---------------------------------------------------------------------
-- 20. Manhattan congestion pricing (CBD fee, from January 2025): share of yellow/green trips charged, by month.
-- ---------------------------------------------------------------------
SELECT
    pickup_month,
    trip_type,
    COUNT(*) AS n_trips,
    ROUND(100 * COUNTIF(cbd_congestion_fee > 0) / COUNT(*), 2) AS pct_charged_cbd_fee,
    ROUND(AVG(IF(cbd_congestion_fee > 0, cbd_congestion_fee, NULL)), 2) AS avg_cbd_fee_when_charged
FROM nyc_taxi.trips_analytical
WHERE
    trip_type IN ('yellow', 'green')
GROUP BY pickup_month, trip_type
ORDER BY trip_type, pickup_month;
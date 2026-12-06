-- =====================================================================
-- Registers the raw GCS files as BigQuery external tables (no data is copied or downloaded). 
-- Runs in whatever project is your default, so it works unchanged on a fresh project.
-- =====================================================================

-- ---------------------------------------------------------------------
-- 0. Dataset
--    US multi-region can read buckets in US multi-region or any single
--    US region, so this is the safest default.
-- ---------------------------------------------------------------------
CREATE SCHEMA IF NOT EXISTS nyc_taxi
OPTIONS (
    location = 'US',
    description = 'NYC TLC 2025 trips - ADSP 31011 final project'
);

-- ---------------------------------------------------------------------
-- 1. Yellow Taxi (monthly Parquet, schema auto-detected).
-- ---------------------------------------------------------------------
CREATE OR REPLACE EXTERNAL TABLE nyc_taxi.ext_yellow
OPTIONS (
    format = 'PARQUET',
    uris = ['gs://msca-bdp-data-open/final_project_taxi/yellow*']
);

-- ---------------------------------------------------------------------
-- 2. Green Taxi.
-- ---------------------------------------------------------------------
CREATE OR REPLACE EXTERNAL TABLE nyc_taxi.ext_green
OPTIONS (
    format = 'PARQUET',
    uris = ['gs://msca-bdp-data-open/final_project_taxi/green*']
);

-- ---------------------------------------------------------------------
-- 3. FHV.
-- ---------------------------------------------------------------------
CREATE OR REPLACE EXTERNAL TABLE nyc_taxi.ext_fhv
OPTIONS (
    format = 'PARQUET',
    uris = ['gs://msca-bdp-data-open/final_project_taxi/fhv*']
);

-- ---------------------------------------------------------------------
-- 4. Taxi zone lookup.
-- ---------------------------------------------------------------------
CREATE OR REPLACE EXTERNAL TABLE nyc_taxi.ext_zones (
    LocationID INT64,
    Borough STRING,
    Zone STRING,
    service_zone STRING
)
OPTIONS (
    format = 'CSV',
    uris = ['gs://msca-bdp-data-open/final_project_taxi/taxi_zone_lookup.csv'],
    skip_leading_rows = 1
);
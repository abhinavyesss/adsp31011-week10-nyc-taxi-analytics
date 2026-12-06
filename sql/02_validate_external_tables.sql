-- =====================================================================
-- Sanity checks after registering external tables. 
-- Run each block separately and keep the outputs - they feed the data-quality slide.
-- =====================================================================

-- ---------------------------------------------------------------------
-- A. Files picked up + rows per file.
--    Checks the wildcard matched exactly the 12 monthly files per source and nothing extra.
-- ---------------------------------------------------------------------
SELECT 
    'yellow' AS src, 
    _FILE_NAME AS file, 
    COUNT(*) AS n_rows 
FROM nyc_taxi.ext_yellow 
GROUP BY file
UNION ALL
SELECT 
    'green', 
    _FILE_NAME, 
    COUNT(*) 
FROM nyc_taxi.ext_green 
GROUP BY _FILE_NAME
UNION ALL
SELECT 
    'fhv', 
    _FILE_NAME, 
    COUNT(*) 
FROM nyc_taxi.ext_fhv
GROUP BY _FILE_NAME
ORDER BY src, file;

-- ---------------------------------------------------------------------
-- B. Total rows per source.
-- ---------------------------------------------------------------------
SELECT 
    'yellow' AS src, 
    COUNT(*) AS n_rows 
FROM nyc_taxi.ext_yellow
UNION ALL 
SELECT 
    'green', 
    COUNT(*) 
FROM nyc_taxi.ext_green
UNION ALL 
SELECT 
    'fhv',   
    COUNT(*) 
FROM nyc_taxi.ext_fhv
UNION ALL 
SELECT 
    'zones', 
    COUNT(*) 
FROM nyc_taxi.ext_zones;

-- ---------------------------------------------------------------------
-- C. Inferred schemas.
-- ---------------------------------------------------------------------
SELECT 
    table_name, 
    ordinal_position, 
    column_name, 
    data_type
FROM nyc_taxi.INFORMATION_SCHEMA.COLUMNS
WHERE table_name IN ('ext_yellow', 'ext_green', 'ext_fhv', 'ext_zones')
ORDER BY table_name, ordinal_position;

-- ---------------------------------------------------------------------
-- D. Zone lookup preview.
-- ---------------------------------------------------------------------
SELECT * FROM nyc_taxi.ext_zones ORDER BY LocationID LIMIT 10;

-- ---------------------------------------------------------------------
-- E. Small peek at each source.
-- ---------------------------------------------------------------------
SELECT * FROM nyc_taxi.ext_yellow LIMIT 5;
SELECT * FROM nyc_taxi.ext_green  LIMIT 5;
SELECT * FROM nyc_taxi.ext_fhv    LIMIT 5;
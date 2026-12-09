'''
Rule-based data caveats: plain-English warnings shown under a result when the query touches a known weakness
of this dataset. No AI involved, so the notes are deterministic and always correct for the data we profiled.

Each rule inspects the validated SQL (and, for one rule, the result values) and is based on findings from
sql/04_data_quality_profile.sql and the anomaly investigation.
'''

import re

import pandas as pd

LOCATION_COLS = r'\b(pickup_zone|dropoff_zone|pickup_borough|dropoff_borough|pu_location_id|do_location_id|pickup_service_zone|dropoff_service_zone)\b'
MONEY_COLS = r'\b(fare_amount|total_amount|tip_amount|tip_rate|trip_distance|passenger_count|avg_speed_mph|tolls_amount|congestion_surcharge|cbd_congestion_fee|airport_fee)\b'
TIP_COLS = r'\b(tip_amount|tip_rate)\b'
NON_GEO_LABELS = {'Unknown', 'N/A', 'NV', 'Outside of NYC'}

def _fhv_included(sql: str) -> bool:

    '''FHV is included unless the query filters trip_type in a way that leaves it out.'''

    filters_trip_type = re.search(r'\btrip_type\b\s*(=|!=|<>|\bin\b|\bnot\s+in\b)', sql)
    if not filters_trip_type:
        return True
    if re.search(r"trip_type\s*(!=|<>)\s*'fhv'", sql) or re.search(r"trip_type\s+not\s+in\s*\([^)]*'fhv'", sql):
        return False

    return "'fhv'" in sql

def _has_non_geo_labels(df: pd.DataFrame) -> bool:

    if df is None or df.empty:
        return False
    
    # Only location columns count: a payment label such as 'Unknown' is not a place.
    location_cols = [c for c in df.columns if any(k in c.lower() for k in ('zone', 'borough', 'location', 'route'))]
    
    for col in location_cols:
        if df[col].dtype == object and df[col].astype(str).isin(NON_GEO_LABELS).any():
            return True

    return False

def data_caveats(sql: str, df: pd.DataFrame | None = None) -> list[str]:

    '''Return the list of caveats that apply to this query and result (possibly empty).'''

    s = (sql or '').lower()
    notes = []
    fhv = _fhv_included(s)
    uses_location = re.search(LOCATION_COLS, s) is not None
    uses_money = re.search(MONEY_COLS, s) is not None
    uses_tips = re.search(TIP_COLS, s) is not None
    card_only = re.search(r'payment_type\s*=\s*1\b', s) is not None
    uses_duration = re.search(r'\b(trip_duration_min|dropoff_datetime)\b', s) is not None
    is_route = (('pickup_zone' in s and 'dropoff_zone' in s) or ('pu_location_id' in s and 'do_location_id' in s))
    same_zone_excluded = re.search(r'(pu_location_id|pickup_zone)\s*(!=|<>)\s*(do_location_id|dropoff_zone)', s) or \
        re.search(r'(do_location_id|dropoff_zone)\s*(!=|<>)\s*(pu_location_id|pickup_zone)', s)

    # Rule 1: FHV location coverage (only ~18% of FHV trips have both zones).
    if fhv and uses_location:
        notes.append('FHV trips: only about 18% record both a pickup and a dropoff zone, so FHV is under-represented in zone, borough and route results.')

    # Rule 2: FHV has no money/distance fields, so averages silently cover yellow and green only.
    if fhv and uses_money:
        notes.append('FHV trips have no fare, distance, passenger or tip data. Averages here cover yellow and green taxis only (BigQuery ignores the NULLs).')

    # Rule 3: tips are only recorded for card payments.
    if uses_tips and not card_only:
        notes.append('Tips are only recorded for card payments. This query includes cash trips (tip recorded as $0), which pulls tip figures down.')
    elif uses_tips:
        notes.append('Tip figures cover card payments only; cash tips are not recorded.')

    # Rule 4: FHV duration quality (minute-precision timestamps, placeholder durations at base B01013).
    if fhv and uses_duration:
        notes.append('Some FHV bases record times to the minute, and base B01013 logs a fixed 20-minute duration on about 44% of its trips. FHV durations include these.')

    # Rule 5: routes that still include same-zone trips.
    if is_route and not same_zone_excluded:
        notes.append('Routes include same-zone trips (pickup and dropoff in the same zone), which are mostly short local hops.')

    # Rule 6: non-geographic locations in the result.
    if _has_non_geo_labels(df):
        notes.append("The result includes non-geographic locations (e.g. 'Unknown' or 'Outside of NYC'), which are not real NYC zones.")

    return notes

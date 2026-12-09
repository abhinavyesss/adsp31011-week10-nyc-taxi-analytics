'''
Unit tests for caveats. Run from the app folder with: python -m pytest -q tests
Without pytest, run: python tests/test_caveats.py
'''

import os
import sys

import pandas as pd

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from caveats import data_caveats  # noqa: E402.

T = '`p.nyc_taxi.trips_analytical`'

def _has(notes: list, fragment: str) -> bool:

    return any(fragment in n for n in notes)

def test_borough_counts_warn_about_fhv_coverage():

    notes = data_caveats('SELECT pickup_borough, COUNT(*) AS n_trips FROM {} GROUP BY 1'.format(T))
    
    assert _has(notes, 'only about 18%')

def test_yellow_only_has_no_fhv_notes():

    notes = data_caveats("SELECT pickup_borough, AVG(fare_amount) FROM {} WHERE trip_type = 'yellow' GROUP BY 1".format(T))
    
    assert not _has(notes, 'FHV')

def test_excluding_fhv_with_not_equal():

    notes = data_caveats("SELECT pickup_zone, COUNT(*) FROM {} WHERE trip_type != 'fhv' GROUP BY 1".format(T))
    
    assert not _has(notes, 'FHV')

def test_fhv_only_location_query_warns():

    notes = data_caveats("SELECT pickup_zone, COUNT(*) FROM {} WHERE trip_type = 'fhv' GROUP BY 1".format(T))
    
    assert _has(notes, 'only about 18%')

def test_tips_without_card_filter():

    notes = data_caveats("SELECT AVG(tip_rate) FROM {} WHERE trip_type = 'yellow'".format(T))
    
    assert _has(notes, 'includes cash trips')

def test_tips_with_card_filter():

    notes = data_caveats("SELECT AVG(tip_rate) FROM {} WHERE trip_type = 'yellow' AND payment_type = 1".format(T))
    
    assert _has(notes, 'card payments only') and not _has(notes, 'includes cash trips')

def test_fare_average_across_all_types_warns():

    notes = data_caveats('SELECT AVG(fare_amount) FROM {}'.format(T))
    
    assert _has(notes, 'no fare, distance')

def test_routes_with_and_without_same_zone_filter():

    base = 'SELECT pickup_zone, dropoff_zone, COUNT(*) FROM {} {} GROUP BY 1, 2'
    
    assert _has(data_caveats(base.format(T, '')), 'same-zone')
    
    assert not _has(data_caveats(base.format(T, 'WHERE pu_location_id != do_location_id')), 'same-zone')

def test_fhv_duration_warns():

    notes = data_caveats('SELECT pickup_hour, AVG(trip_duration_min) FROM {} GROUP BY 1'.format(T))
    
    assert _has(notes, 'B01013')

def test_non_geographic_labels_in_result():

    df = pd.DataFrame({'pickup_borough': ['Manhattan', 'Unknown'], 'n_trips': [10, 2]})
    
    assert _has(data_caveats("SELECT pickup_borough FROM {} WHERE trip_type = 'yellow'".format(T), df), 'non-geographic')

def test_payment_label_unknown_is_not_a_location():

    df = pd.DataFrame({'payment_method': ['Credit card', 'Unknown'], 'avg_tip': [4.31, 0.0]})
    
    assert not _has(data_caveats("SELECT payment_type, AVG(tip_amount) FROM {} WHERE trip_type IN ('yellow', 'green')".format(T), df), 'non-geographic')

def test_hourly_counts_have_no_notes():

    assert data_caveats("SELECT pickup_hour, COUNT(*) FROM {} WHERE trip_type = 'yellow' GROUP BY 1".format(T)) == []

if __name__ == '__main__':

    for name, fn in list(globals().items()):
        if name.startswith('test_'):
            fn()

    print('All caveat tests passed.')

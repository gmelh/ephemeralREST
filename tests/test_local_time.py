"""Local birth times to UTC: historical daylight saving, local mean time before standard time,
and the hours the clocks change. Expected values are worked out by hand from the dates the
offsets changed (IANA tz database) and the places' longitudes."""
from datetime import datetime, timedelta

import pytest

from routes import _convert_to_utc


def utc(*args, tz, lon=None):
    dt_utc, dt_local, note = _convert_to_utc(datetime(*args), tz, lon)
    return dt_utc.replace(tzinfo=None), dt_local, note


@pytest.mark.parametrize('local,tz,expected_utc', [
    ((1942, 2, 15, 12, 0), 'Australia/Perth', (1942, 2, 15, 3, 0)),    # WWII daylight saving, +9
    ((1975, 1, 15, 12, 0), 'Australia/Perth', (1975, 1, 15, 3, 0)),    # 1974-75 trial
    ((1975, 6, 15, 12, 0), 'Australia/Perth', (1975, 6, 15, 4, 0)),    # winter, +8
    ((2007, 1, 15, 12, 0), 'Australia/Perth', (2007, 1, 15, 3, 0)),    # 2006-09 trial
    ((2010, 1, 15, 12, 0), 'Australia/Perth', (2010, 1, 15, 4, 0)),    # trial over
    ((1944, 6, 6, 12, 0), 'Europe/London', (1944, 6, 6, 10, 0)),       # double summer time, +2
    ((1970, 1, 15, 12, 0), 'Europe/London', (1970, 1, 15, 11, 0)),     # British Standard Time, +1
    ((1943, 1, 15, 12, 0), 'America/New_York', (1943, 1, 15, 16, 0)),  # war time, -4
    ((1942, 9, 15, 12, 0), 'Asia/Kolkata', (1942, 9, 15, 5, 30)),      # war time, +6:30
])
def test_historical_offsets(local, tz, expected_utc):
    got, _, note = utc(*local, tz=tz)
    assert got == datetime(*expected_utc) and note is None


@pytest.mark.parametrize('place,lon,tz,when,offset_seconds', [
    ('Perth', 115.8614, 'Australia/Perth', (1890, 6, 1), 27807),       # 7:43:27
    ('Broome', 122.2361, 'Australia/Perth', (1890, 6, 1), 29337),      # 8:08:57, not Perth's 7:43
    ('Boston', -71.0598, 'America/New_York', (1880, 6, 1), -17054),    # -4:44:14, not New York's -4:56
])
def test_local_mean_time_is_the_places_own(place, lon, tz, when, offset_seconds):
    got, local, note = utc(*when, 12, 0, tz=tz, lon=lon)
    assert note == 'local_mean_time'
    assert local.utcoffset() == timedelta(seconds=offset_seconds)
    assert got == datetime(*when, 12, 0) - timedelta(seconds=offset_seconds)


@pytest.mark.parametrize('local,tz,expected_utc', [
    ((1896, 6, 1, 12, 0), 'Australia/Perth', (1896, 6, 1, 4, 0)),      # AWST from 1 Dec 1895
    ((1880, 6, 1, 12, 0), 'Europe/London', (1880, 6, 1, 12, 0)),       # GMT from 1847
    ((1890, 6, 1, 12, 0), 'America/New_York', (1890, 6, 1, 17, 0)),    # EST from 18 Nov 1883
    ((1895, 6, 1, 12, 0), 'Europe/Berlin', (1895, 6, 1, 11, 0)),       # CET from 1 Apr 1893
    ((1880, 6, 1, 12, 0), 'Pacific/Auckland', (1880, 6, 1, 0, 30)),    # NZ mean time +11:30 from 1868
])
def test_standard_time_before_1902(local, tz, expected_utc):
    """pytz loses every change before 13 Dec 1901 and gave LMT for all of these."""
    got, _, note = utc(*local, tz=tz, lon=0.0)
    assert got == datetime(*expected_utc) and note is None


def test_clock_change_hours_are_flagged():
    got, _, note = utc(2024, 11, 3, 1, 30, tz='America/New_York')    # happened twice
    assert note == 'ambiguous_time' and got == datetime(2024, 11, 3, 6, 30)
    got, _, note = utc(2024, 3, 10, 2, 30, tz='America/New_York')    # never happened
    assert note == 'nonexistent_time' and got == datetime(2024, 3, 10, 7, 30)
    # Given with its offset, it's used as it is
    dt_utc, _, note = _convert_to_utc(datetime.fromisoformat('2024-11-03T01:30:00-04:00'), 'America/New_York')
    assert note is None and dt_utc.replace(tzinfo=None) == datetime(2024, 11, 3, 5, 30)

"""A chart cast for coordinates rather than a named place (a Davison chart's midpoint place),
with the offline (cities) geocoder, which knows no place there."""
import sys
exec(open('harness.py').read())
import swisseph as swe
when = '1984-04-01T07:17:30+00:00'
r = client.post('/calculate', json={'chart_name': 'Davison', 'datetime': when, 'location': '9.78, 57.865',
                                    'house_system': 'placidus', **OFF}, headers=H)
j = r.get_json()
assert r.status_code == 200, j
assert j['location']['latitude'] == 9.78 and j['location']['longitude'] == 57.865, j['location']
assert j['location']['formatted_address'] == '9.7800°N, 57.8650°E' and j['location']['timezone'] == 'UTC'
jd = swe.julday(1984, 4, 1, 7 + 17.5 / 60)
cusps, ascmc = swe.houses_ex(jd, 9.78, 57.865, b'P')
assert abs(j['house_cusps']['asc'] - ascmc[0]) < 1e-6 and abs(j['house_cusps']['mc'] - ascmc[1]) < 1e-6
print('coordinates ok:', j['location']['formatted_address'], 'ASC', round(j['house_cusps']['asc'], 3))
# Without an offset the time is UTC (coordinates have no time zone)
j2 = client.post('/calculate', json={'chart_name': 'D2', 'datetime': '1984-04-01 07:17:30',
                                     'location': '-33.5, -70.25', 'house_system': 'placidus', **OFF}, headers=H).get_json()
assert j2['datetime_utc'].startswith('1984-04-01T07:17:30'), j2['datetime_utc']
assert j2['location']['formatted_address'] == '33.5000°S, 70.2500°W'
# Out of range isn't coordinates (falls through to place lookup, which fails here)
assert client.post('/calculate', json={'chart_name': 'X', 'datetime': when, 'location': '95, 10', **OFF},
                   headers=H).status_code != 200
print('naive time taken as UTC; out-of-range coordinates refused')
# A local time before standard time: the place's own local mean time, said so in the response
j3 = client.post('/calculate', json={'chart_name': 'Old', 'datetime': '1890-06-01 12:00:00', 'location': 'Perth',
                                     **OFF}, headers=H).get_json()
assert j3['datetime_utc'].startswith('1890-06-01T04:16:33'), j3['datetime_utc']
assert j3['location']['time_note'] == 'local_mean_time' and j3['location']['daylight_saving'] is False
j4 = client.post('/calculate', json={'chart_name': 'New', 'datetime': '1975-01-15 12:00:00', 'location': 'Perth',
                                     **OFF}, headers=H).get_json()
assert j4['datetime_utc'].startswith('1975-01-15T03:00:00') and j4['location']['daylight_saving'] is True
assert j4['location']['time_note'] is None
print('local mean time before 1895 and the 1974-75 daylight saving trial ok')

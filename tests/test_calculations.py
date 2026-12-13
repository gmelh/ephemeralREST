"""
Every calculation checked against expected values that don't come from Swiss Ephemeris.

- Planets, nodes, houses, progressions, solar arcs, returns, lunations, apsides: against
  tests/reference.py (NASA JPL DE421 through Skyfield, and first-principles geometry).
- Eclipses: against NASA's published tables (Espenak), and Skyfield's lunar eclipses.
- Ayanamsas: against their published definitions.

Tolerances are about ten times the differences between DE421 and Swiss Ephemeris' own
ephemeris (under 2 arcseconds 1900-2050), so a failure is a real error, not noise.

Swiss Ephemeris files: set TEST_SWEPH_PATH to a folder with sepl_18.se1, semo_18.se1 and
seas_18.se1. Without them the built-in Moshier ephemeris is used (still within tolerance),
and the asteroid checks are skipped.
"""
import glob
import logging
import math
import os
import warnings
from datetime import datetime, timedelta

import pytest

warnings.filterwarnings('ignore', category=RuntimeWarning, module='skyfield_data')
pytest.importorskip('skyfield')
pytest.importorskip('skyfield_data')

import reference as R  # noqa: E402
from astronomy import AstronomyService  # noqa: E402
from output_config import OutputConfig  # noqa: E402

logging.getLogger('astronomy').setLevel(logging.WARNING)

SWEPH = os.environ.get('TEST_SWEPH_PATH') or os.environ.get('SWISS_EPHEMERIS_PATH', '')
HAVE_ASTEROID_FILES = bool(glob.glob(os.path.join(SWEPH, 'seas_*.se1')))

ARCSEC = 1 / 3600.0
POS_TOL   = 5 * ARCSEC          # planet positions
ANGLE_TOL = 10 * ARCSEC         # ASC, MC, cusps (sidereal time models differ by ~0.1 s)
SECOND    = 1 / 86400.0

PLANETS = ['sun', 'moon', 'mercury', 'venus', 'mars', 'jupiter', 'saturn', 'uranus', 'neptune', 'pluto']
HELIO   = ['mercury', 'venus', 'mars', 'jupiter', 'saturn', 'uranus', 'neptune', 'pluto', 'earth']
REFERENCE_SYSTEMS = ['placidus', 'regiomontanus', 'campanus', 'porphyrius', 'equal', 'vehlow_equal',
                     'whole_sign', 'meridian', 'alcabitus']
OTHER_SYSTEMS = ['koch', 'topocentric', 'krusinski', 'morinus', 'azimuthal']

# Births across eras and hemispheres, all in UTC. (name, datetime UTC, latitude, east longitude)
CHARTS = [
    ('ulm-1905',         datetime(1905, 3, 14, 10, 30),  48.40,   9.99),
    ('london-1960',      datetime(1960, 1, 1, 12, 0),    51.50,  -0.1167),
    ('perth-1975',       datetime(1975, 7, 22, 3, 15),  -31.95, 115.86),
    ('newyork-1990',     datetime(1990, 11, 5, 23, 50),  40.71, -74.00),
    ('buenosaires-2001', datetime(2001, 9, 9, 6, 0),    -34.60, -58.38),
    ('tromso-1983',      datetime(1983, 6, 21, 21, 0),   64.50,  18.95),   # high latitude
]
CHART_IDS = [c[0] for c in CHARTS]
TARGET = datetime(2026, 12, 13, 12, 28)


@pytest.fixture(scope='module')
def svc():
    return AstronomyService(SWEPH)


def cfg(**over):
    c = OutputConfig.as_dict()
    c['bodies'] = dict(c.get('bodies', {}), **{'south_node': True, 'part_of_fortune': True,
                                               'mean_lilith': True, 'true_node': True})
    c.update(over)
    return c


def jd(dt):
    """Julian day (UT) of a naive UTC datetime."""
    return 2451545.0 + (dt - datetime(2000, 1, 1, 12)).total_seconds() / 86400.0


def close(a, b, tol, what=''):
    assert R.angle_diff(a, b) <= tol, f"{what}: {a:.6f} vs expected {b:.6f} (off {R.angle_diff(a, b) * 3600:.2f}\")"


# ── Natal positions ──────────────────────────────────────────────────────────

@pytest.mark.parametrize('name,dt,lat,lon', CHARTS, ids=CHART_IDS)
def test_geocentric_positions(svc, name, dt, lat, lon):
    res, err = svc.calculate_planetary_positions(dt, lat, lon, 'placidus', cfg())
    assert err is None
    geo = res['planetary_positions']['geocentric']
    for body in PLANETS:
        ref = R.geocentric(body, jd(dt))
        close(geo[body]['longitude'], ref['longitude'], POS_TOL, f'{body} longitude')
        assert abs(geo[body]['latitude'] - ref['latitude']) <= POS_TOL, f'{body} latitude'
        close(geo[body]['right_ascension'], ref['right_ascension'], POS_TOL, f'{body} RA')
        assert abs(geo[body]['declination'] - ref['declination']) <= POS_TOL, f'{body} declination'
        assert geo[body]['distance_au'] == pytest.approx(ref['distance_au'], rel=2e-5), f'{body} distance'


@pytest.mark.parametrize('name,dt,lat,lon', CHARTS, ids=CHART_IDS)
def test_heliocentric_positions(svc, name, dt, lat, lon):
    res, _ = svc.calculate_planetary_positions(dt, lat, lon, None, cfg())
    helio = res['planetary_positions']['heliocentric']
    for body in HELIO:
        ref = R.heliocentric(body, jd(dt))
        close(helio[body]['longitude'], ref['longitude'], POS_TOL, f'helio {body} longitude')
        assert abs(helio[body]['latitude'] - ref['latitude']) <= POS_TOL, f'helio {body} latitude'
        assert helio[body]['distance_au'] == pytest.approx(ref['distance_au'], rel=2e-5)


@pytest.mark.parametrize('name,dt,lat,lon', CHARTS, ids=CHART_IDS)
def test_speeds_and_retrograde(svc, name, dt, lat, lon):
    res, _ = svc.calculate_planetary_positions(dt, lat, lon, None, cfg())
    geo = res['planetary_positions']['geocentric']
    for body in PLANETS:
        speed = R.longitude_speed(body, jd(dt))
        assert geo[body]['longitude_speed'] == pytest.approx(speed, abs=2e-3), f'{body} speed'
        if abs(speed) > 1e-3:
            assert geo[body]['retrograde'] == (speed < 0), f'{body} retrograde'


@pytest.mark.parametrize('name,dt,lat,lon', CHARTS, ids=CHART_IDS)
def test_nodes_lilith_and_derived_points(svc, name, dt, lat, lon):
    res, _ = svc.calculate_planetary_positions(dt, lat, lon, 'placidus', cfg())
    geo = res['planetary_positions']['geocentric']
    close(geo['mean_node']['longitude'], R.mean_node(jd(dt)), 0.003, 'mean node')
    close(geo['south_node']['longitude'], R.mean_node(jd(dt)) + 180, 0.003, 'south node')
    close(geo['mean_lilith']['longitude'], R.mean_lilith(jd(dt)), 0.01, 'mean Lilith')
    sun, moon = R.geocentric('sun', jd(dt))['longitude'], R.geocentric('moon', jd(dt))['longitude']
    asc = R.asc(R.armc(jd(dt), lon), lat, R.true_obliquity(jd(dt)))
    close(geo['part_of_fortune']['longitude'], asc + moon - sun, 2 * ANGLE_TOL, 'Part of Fortune')


@pytest.mark.skipif(not HAVE_ASTEROID_FILES, reason='no seas_*.se1 in TEST_SWEPH_PATH')
def test_asteroids_calculate(svc):
    res, _ = svc.calculate_planetary_positions(datetime(2000, 1, 1, 12), 0, 0, None, cfg())
    geo = res['planetary_positions']['geocentric']
    for body in ('ceres', 'pallas', 'juno', 'vesta', 'chiron'):
        assert geo[body] is not None and 0 <= geo[body]['longitude'] < 360, body
    # Chiron at J2000 (JPL Horizons): 251.6° geocentric
    close(geo['chiron']['longitude'], 251.6, 0.2, 'Chiron')


# ── Houses ───────────────────────────────────────────────────────────────────

@pytest.mark.parametrize('system', REFERENCE_SYSTEMS)
@pytest.mark.parametrize('name,dt,lat,lon', CHARTS, ids=CHART_IDS)
def test_house_cusps(svc, name, dt, lat, lon, system):
    if system in ('placidus', 'alcabitus') and abs(lat) > 60:
        pytest.skip('semi-arc systems are undefined near the polar circles')
    res, _ = svc.calculate_planetary_positions(dt, lat, lon, system, cfg(angles={'armc': True}))
    hc = res['house_cusps']
    armc, eps = R.armc(jd(dt), lon), R.true_obliquity(jd(dt))
    ref = R.houses(system, armc, lat, eps)
    for k in ref:
        close(hc['cusps'][k], ref[k], ANGLE_TOL, f'{system} cusp {k}')
    close(hc['asc'], R.asc(armc, lat, eps), ANGLE_TOL, 'ASC')
    close(hc['mc'], R.mc(armc, eps), ANGLE_TOL, 'MC')
    close(hc['armc'], armc, ANGLE_TOL, 'ARMC')
    close(hc['vertex'], R.vertex(armc, lat, eps), ANGLE_TOL, 'vertex')
    close(hc['east_point'], R.east_point(armc, eps), ANGLE_TOL, 'east point')
    geo = res['planetary_positions']['geocentric']
    assert geo['asc']['longitude'] == hc['asc'] and geo['mc']['longitude'] == hc['mc']


@pytest.mark.parametrize('system', OTHER_SYSTEMS)
def test_other_house_systems_are_ordered(svc, system):
    dt, lat, lon = CHARTS[1][1:]
    res, _ = svc.calculate_planetary_positions(dt, lat, lon, system, cfg())
    cusps = [res['house_cusps']['cusps'][str(i)] for i in range(1, 13)]
    steps = [(cusps[(i + 1) % 12] - cusps[i]) % 360 for i in range(12)]
    assert all(0 < s < 180 for s in steps) and sum(steps) == pytest.approx(360)


def test_gauquelin_has_36_sectors(svc):
    dt, lat, lon = CHARTS[1][1:]
    res, _ = svc.calculate_planetary_positions(dt, lat, lon, 'gauquelin', cfg())
    assert len(res['house_cusps']['cusps']) == 36


# ── Ayanamsas ────────────────────────────────────────────────────────────────

def test_ayanamsas_match_their_definitions(svc):
    # Lahiri is defined as 23°15'00.658" on 21 March 1956 (Indian Calendar Reform Committee)
    lahiri_1956 = svc.ayanamsas(R.t_of(2435553.5).ut1)['lahiri']
    assert lahiri_1956 == pytest.approx(23 + 15 / 60 + 0.658 / 3600, abs=0.01)
    j2000 = svc.ayanamsas(2451545.0)
    assert j2000['lahiri']        == pytest.approx(23.857, abs=0.01)
    assert j2000['fagan_bradley'] == pytest.approx(24.740, abs=0.01)
    assert j2000['raman']         == pytest.approx(22.411, abs=0.01)
    assert j2000['krishnamurti']  == pytest.approx(23.760, abs=0.02)
    # Precession: about 50.3" a year
    later = svc.ayanamsas(2451545.0 + 100 * 365.25)
    assert (later['lahiri'] - j2000['lahiri']) * 36 == pytest.approx(50.3, abs=0.5)


# ── Secondary progressions ───────────────────────────────────────────────────

@pytest.mark.parametrize('method', ['solar_arc_ra', 'naibod', 'solar_arc_longitude'])
@pytest.mark.parametrize('name,dt,lat,lon', CHARTS, ids=CHART_IDS)
def test_secondary_progressions(svc, name, dt, lat, lon, method):
    system = 'regiomontanus' if abs(lat) > 60 else 'placidus'
    res, err = svc.calculate_secondary_progressions(dt, TARGET, lat, lon, system, cfg(), angle_method=method)
    assert err is None
    njd, tjd = jd(dt), jd(TARGET)
    pjd = R.progressed_jd(njd, tjd)
    assert res['progressed_jd'] == pytest.approx(pjd, abs=1e-8)
    assert res['years_elapsed'] == pytest.approx((tjd - njd) / R.TROPICAL_YEAR_DAYS, abs=1e-9)

    geo = res['planetary_positions']['geocentric']
    for body in PLANETS:
        close(geo[body]['longitude'], R.geocentric(body, pjd)['longitude'], POS_TOL, f'progressed {body}')

    armc = R.progressed_armc(njd, tjd, lon, method)
    eps = R.true_obliquity(pjd)
    hc = res['house_cusps']
    close(hc['mc'], R.mc(armc, eps), ANGLE_TOL, f'progressed MC ({method})')
    close(hc['asc'], R.asc(armc, lat, eps), ANGLE_TOL, f'progressed ASC ({method})')
    ref = R.houses(system, armc, lat, eps)
    for k in ref:
        close(hc['cusps'][k], ref[k], ANGLE_TOL, f'progressed cusp {k}')
    assert geo['mc']['longitude'] == hc['mc'] and geo['asc']['longitude'] == hc['asc']
    assert res['angle_method'] == method


@pytest.mark.parametrize('name,dt,lat,lon', CHARTS, ids=CHART_IDS)
def test_progressed_mc_moves_about_a_degree_a_year(svc, name, dt, lat, lon):
    """The bug this guards: angles cast for the sidereal time at the progressed moment, which
    also turned the MC by the fraction of a day between the birth time and that moment."""
    natal, _ = svc.calculate_planetary_positions(dt, lat, lon, 'placidus', cfg())
    prog, _ = svc.calculate_secondary_progressions(dt, TARGET, lat, lon, 'placidus', cfg())
    moved = (prog['house_cusps']['mc'] - natal['house_cusps']['mc']) % 360
    years = prog['years_elapsed']
    assert 0.85 * years < moved < 1.2 * years, f'MC moved {moved:.2f}° in {years:.2f} years'


def test_progression_before_birth(svc):
    dt, lat, lon = CHARTS[2][1:]
    res, err = svc.calculate_secondary_progressions(dt, datetime(1965, 7, 22), lat, lon, 'placidus', cfg())
    assert err is None and res['years_elapsed'] < 0
    pjd = R.progressed_jd(jd(dt), jd(datetime(1965, 7, 22)))
    close(res['planetary_positions']['geocentric']['sun']['longitude'],
          R.geocentric('sun', pjd)['longitude'], POS_TOL, 'Sun')
    armc = R.progressed_armc(jd(dt), jd(datetime(1965, 7, 22)), lon, 'solar_arc_ra')
    close(res['house_cusps']['mc'], R.mc(armc, R.true_obliquity(pjd)), ANGLE_TOL, 'MC')


def test_invalid_angle_method(svc):
    res, err = svc.calculate_secondary_progressions(CHARTS[1][1], TARGET, 51.5, 0, 'placidus', cfg(),
                                                    angle_method='nonsense')
    assert res is None and 'angle_method' in err


# ── Solar arc directions ─────────────────────────────────────────────────────

@pytest.mark.parametrize('name,dt,lat,lon', CHARTS, ids=CHART_IDS)
def test_solar_arc_directions(svc, name, dt, lat, lon):
    system = 'regiomontanus' if abs(lat) > 60 else 'placidus'
    natal, _ = svc.calculate_planetary_positions(dt, lat, lon, system, cfg())
    res, err = svc.calculate_solar_arc_directions(natal['planetary_positions'], dt, TARGET, lat, lon,
                                                  system, cfg())
    assert err is None
    njd, tjd = jd(dt), jd(TARGET)
    arc = R.solar_arc(njd, tjd)
    assert res['solar_arc_geo'] == pytest.approx(arc, abs=POS_TOL)
    assert res['solar_arc_helio'] == pytest.approx(R.solar_arc(njd, tjd, helio=True), abs=POS_TOL)

    eps = R.true_obliquity(njd)
    geo = res['planetary_positions']['geocentric']
    for body in PLANETS:
        n = R.geocentric(body, njd)
        lon_d = n['longitude'] + arc
        close(geo[body]['longitude'], lon_d, POS_TOL, f'directed {body}')
        ra, dec = R.ecliptic_to_equatorial(lon_d, n['latitude'], eps)
        close(geo[body]['right_ascension'], ra, 2 * POS_TOL, f'directed {body} RA')
        assert geo[body]['declination'] == pytest.approx(dec, abs=2 * POS_TOL), f'directed {body} dec'

    armc = R.armc(njd, lon)
    natal_cusps = R.houses(system, armc, lat, eps)
    hc = res['house_cusps']
    for k in natal_cusps:
        close(hc['cusps'][k], natal_cusps[k] + arc, ANGLE_TOL, f'directed cusp {k}')
    close(hc['asc'], R.asc(armc, lat, eps) + arc, ANGLE_TOL, 'directed ASC')
    close(hc['mc'], R.mc(armc, eps) + arc, ANGLE_TOL, 'directed MC')
    close(geo['asc']['longitude'], hc['asc'], 1e-9, 'ASC position matches cusps')
    close(geo['mc']['longitude'], hc['mc'], 1e-9, 'MC position matches cusps')

    helio = res['planetary_positions']['heliocentric']
    harc = res['solar_arc_helio']
    for body in ('mars', 'jupiter'):
        close(helio[body]['longitude'], R.heliocentric(body, njd)['longitude'] + harc, POS_TOL, f'helio {body}')


def test_solar_arc_without_house_system(svc):
    dt, lat, lon = CHARTS[1][1:]
    natal, _ = svc.calculate_planetary_positions(dt, lat, lon, None, cfg())
    res, _ = svc.calculate_solar_arc_directions(natal['planetary_positions'], dt, TARGET, lat, lon, None, cfg())
    arc = R.solar_arc(jd(dt), jd(TARGET))
    armc, eps = R.armc(jd(dt), lon), R.true_obliquity(jd(dt))
    close(res['planetary_positions']['geocentric']['mc']['longitude'], R.mc(armc, eps) + arc, ANGLE_TOL, 'MC')
    close(res['planetary_positions']['geocentric']['asc']['longitude'], R.asc(armc, lat, eps) + arc,
          ANGLE_TOL, 'ASC')


# ── Returns ──────────────────────────────────────────────────────────────────

@pytest.mark.parametrize('name,dt,lat,lon', CHARTS, ids=CHART_IDS)
@pytest.mark.parametrize('year', [2026, 2027])
def test_solar_return(svc, name, dt, lat, lon, year):
    res, err = svc.calculate_solar_return(dt, year, lat, lon, 'placidus' if abs(lat) < 60 else 'equal', cfg())
    assert err is None
    natal_sun = R.geocentric('sun', jd(dt))['longitude']
    birthday = jd(datetime(year, dt.month, dt.day))
    expected = R.longitude_return('sun', natal_sun, birthday - 4, birthday + 5, 1.0)
    assert len(expected) == 1
    assert res['return_jd'] == pytest.approx(expected[0], abs=30 * SECOND)
    close(res['planetary_positions']['geocentric']['sun']['longitude'], natal_sun, POS_TOL, 'return Sun')


def test_solar_return_on_new_years_day_birthday(svc):
    """Born 1 Jan 12:00 UT: the 2026 return is on 31 Dec 2025, not 31 Dec 2026."""
    res, _ = svc.calculate_solar_return(datetime(1960, 1, 1, 12), 2026, 51.5, 0, None, cfg())
    assert res['return_datetime_utc'].startswith('2025-12-31')


@pytest.mark.parametrize('name,dt,lat,lon', CHARTS[:4], ids=CHART_IDS[:4])
@pytest.mark.parametrize('month', [2, 12])
def test_lunar_return(svc, name, dt, lat, lon, month):
    res, err = svc.calculate_lunar_return(dt, 2026, month, lat, lon, 'placidus', cfg())
    assert err is None
    natal_moon = R.geocentric('moon', jd(dt))['longitude']
    start = jd(datetime(2026, month, 1))
    expected = R.longitude_return('moon', natal_moon, start, start + 32, 0.5)
    assert res['return_jd'] == pytest.approx(expected[0], abs=15 * SECOND)
    assert res['return_datetime_utc'][:7] in (f'2026-{month:02d}', f'2026-{month + 1:02d}')


# ── Lunations ────────────────────────────────────────────────────────────────

@pytest.mark.parametrize('start', [datetime(1955, 3, 1), datetime(2026, 1, 1), datetime(2044, 6, 1)])
def test_lunations(svc, start):
    end = start + timedelta(days=120)
    got, err = svc.find_lunations(start, start_date=start, end_date=end)
    assert err is None
    expected = R.moon_phases(jd(start), jd(end) + 1)      # the range includes the whole end day
    assert [g['phase'] for g in got] == [p for p, _ in expected]
    for g, (_, t) in zip(got, expected):
        assert g['julian_day'] == pytest.approx(t, abs=60 * SECOND), g['phase']


def test_next_and_previous_lunation(svc):
    ref = datetime(2026, 12, 13, 12, 28)
    got, _ = svc.find_lunations(ref, direction='both', phases=['full_moon'])
    times = sorted(g['julian_day'] for g in got)
    expected = [t for p, t in R.moon_phases(jd(ref) - 31, jd(ref) + 31) if p == 'full_moon']
    before = max(t for t in expected if t < jd(ref))
    after = min(t for t in expected if t > jd(ref))
    assert times[0] == pytest.approx(before, abs=60 * SECOND)
    assert times[-1] == pytest.approx(after, abs=60 * SECOND)


# ── Eclipses ─────────────────────────────────────────────────────────────────

# NASA (Espenak), eclipse.gsfc.nasa.gov: date, greatest eclipse (TD), type, Saros, magnitude
NASA_SOLAR = [
    ('2024-04-08', '18:18:29', 'total', 139, 1.057), ('2024-10-02', '18:46:13', 'annular', 144, 0.933),
    ('2025-03-29', '10:48:36', 'partial', 149, 0.938), ('2025-09-21', '19:43:04', 'partial', 154, 0.855),
    ('2026-02-17', '12:13:05', 'annular', 121, 0.963), ('2026-08-12', '17:47:05', 'total', 126, 1.039),
    ('2027-02-06', '16:00:47', 'annular', 131, 0.928), ('2027-08-02', '10:07:49', 'total', 136, 1.079),
    ('2028-01-26', '15:08:58', 'annular', 141, 0.921), ('2028-07-22', '02:56:39', 'total', 146, 1.056),
    ('2029-01-14', '17:13:47', 'partial', 151, 0.871), ('2029-06-12', '04:06:13', 'partial', 118, 0.458),
    ('2029-07-11', '15:37:18', 'partial', 156, 0.230), ('2029-12-05', '15:03:57', 'partial', 123, 0.891),
    ('2030-06-01', '06:29:13', 'annular', 128, 0.944), ('2030-11-25', '06:51:37', 'total', 133, 1.047),
]
# date, greatest eclipse (TD), type, Saros, umbral magnitude
NASA_LUNAR = [
    ('2024-03-25', '07:13:59', 'penumbral', 113, -0.132), ('2024-09-18', '02:45:25', 'partial', 118, 0.085),
    ('2025-03-14', '06:59:56', 'total', 123, 1.178), ('2025-09-07', '18:12:58', 'total', 128, 1.362),
    ('2026-03-03', '11:34:52', 'total', 133, 1.151), ('2026-08-28', '04:14:04', 'partial', 138, 0.930),
    ('2027-02-20', '23:14:06', 'penumbral', 143, -0.057), ('2027-07-18', '16:04:09', 'penumbral', 110, -1.068),
    ('2027-08-17', '07:14:59', 'penumbral', 148, -0.525), ('2028-01-12', '04:14:13', 'partial', 115, 0.066),
    ('2028-07-06', '18:20:57', 'partial', 120, 0.389), ('2028-12-31', '16:53:15', 'total', 125, 1.246),
    ('2029-06-26', '03:23:22', 'total', 130, 1.844), ('2029-12-20', '22:43:12', 'total', 135, 1.117),
    ('2030-06-15', '18:34:34', 'partial', 140, 0.502), ('2030-12-09', '22:28:51', 'penumbral', 145, -0.163),
]


def _td_to_ut_jd(date, td):
    ts, _ = R._sky()
    y, m, d = map(int, date.split('-'))
    hh, mm, ss = map(int, td.split(':'))
    return ts.tt(y, m, d, hh, mm, ss).ut1


@pytest.fixture(scope='module')
def eclipses_2024_2030(svc):
    got, err = svc.calculate_eclipses(datetime(2024, 1, 1), years_ahead=7)
    assert err is None
    return got


def test_solar_eclipses_match_nasa(eclipses_2024_2030):
    solar = [e for e in eclipses_2024_2030 if e['type'] == 'solar']
    assert len(solar) == len(NASA_SOLAR)
    for e, (date, td, kind, saros, mag) in zip(solar, NASA_SOLAR):
        assert e['julian_day'] == pytest.approx(_td_to_ut_jd(date, td), abs=120 * SECOND), date
        assert e['eclipse_type'] == kind, date
        assert e['saros_series'] == saros, date
        assert e['magnitude'] == pytest.approx(mag, abs=0.003), date
        assert 0 < e['obscuration'] <= 1, date


def test_lunar_eclipses_match_nasa(eclipses_2024_2030):
    lunar = [e for e in eclipses_2024_2030 if e['type'] == 'lunar']
    assert len(lunar) == len(NASA_LUNAR)
    for e, (date, td, kind, saros, umbral) in zip(lunar, NASA_LUNAR):
        assert e['julian_day'] == pytest.approx(_td_to_ut_jd(date, td), abs=120 * SECOND), date
        assert e['eclipse_type'] == kind, date
        assert e['saros_series'] == saros, date
        if umbral > 0:
            assert e['umbral_magnitude'] == pytest.approx(umbral, abs=0.01), date
        else:
            assert e['umbral_magnitude'] is None, date


def test_lunar_eclipses_match_skyfield_1950s(svc):
    got, _ = svc.calculate_eclipses(datetime(1950, 1, 1), years_ahead=10)
    lunar = [e for e in got if e['type'] == 'lunar']
    expected = R.lunar_eclipses(jd(datetime(1950, 1, 1)), jd(datetime(1950, 1, 1)) + 10 * 365.25)
    assert len(lunar) == len(expected)
    for e, (kind, t) in zip(lunar, expected):
        assert e['eclipse_type'] == kind
        assert e['julian_day'] == pytest.approx(t, abs=5 * 60 * SECOND)


# ── Apsides ──────────────────────────────────────────────────────────────────

def test_next_lunar_perigees_and_apogees(svc):
    start = datetime(2026, 1, 1)
    got, err = svc.calculate_next_apsides(start, bodies=['moon'], end_date=datetime(2026, 7, 1))
    assert err is None
    expected = R.distance_extrema('moon', jd(start), jd(datetime(2026, 7, 1)), 1.0)
    assert [g['event'] for g in got] == ['perigee' if k == 'min' else 'apogee' for k, _ in expected]
    for g, (_, t) in zip(got, expected):
        assert g['julian_day'] == pytest.approx(t, abs=10 * 60 * SECOND), g['datetime_utc']
        assert g['distance_au'] == pytest.approx(R.geocentric('moon', t)['distance_au'], rel=1e-5)


# Venus' orbit is nearly circular (e = 0.007), so its distance is flat for days around each
# extreme and the moment shifts with sub-arcsecond differences between ephemerides.
@pytest.mark.parametrize('body,days,tol_days', [('mercury', 400, 0.05), ('venus', 700, 2.0), ('mars', 1400, 0.5)])
def test_next_perihelia_and_aphelia(svc, body, days, tol_days):
    start = datetime(2026, 1, 1)
    end = start + timedelta(days=days)
    got, _ = svc.calculate_next_apsides(start, bodies=[body], end_date=end)
    expected = R.distance_extrema(body, jd(start), jd(end), 2.0, helio=True)
    assert [g['event'] for g in got] == ['perihelion' if k == 'min' else 'aphelion' for k, _ in expected]
    for g, (_, t) in zip(got, expected):
        assert g['julian_day'] == pytest.approx(t, abs=tol_days), g['datetime_utc']


def test_apsides_positions(svc):
    res, err = svc.calculate_apsides(datetime(2026, 1, 1), bodies=['moon', 'mercury', 'mars', 'jupiter'])
    assert err is None
    perigee, apogee = res['lunar_apsides']['perigee'], res['lunar_apsides']['apogee']
    close(apogee['longitude'], perigee['longitude'] + 180, 1e-6, 'lunar apogee opposite perigee')
    assert 0.00238 < perigee['distance_au'] < 0.00250 and 0.00268 < apogee['distance_au'] < 0.00276
    # Perihelion longitudes (J2000 mean elements, plus precession to 2026): Mercury 77.5°,
    # Mars 336.4°, Jupiter 14.7°; perihelion distances 0.3075, 1.381, 4.95 AU.
    for body, lon, q in (('mercury', 77.8, 0.3075), ('mars', 336.8, 1.381), ('jupiter', 15.1, 4.95)):
        p = res['planetary_apsides'][body]
        close(p['perihelion']['longitude'], lon, 1.5, f'{body} perihelion')
        assert p['perihelion']['distance_au'] == pytest.approx(q, rel=0.02), body
        assert p['aphelion']['distance_au'] > p['perihelion']['distance_au']


# ── Monthly ephemeris ────────────────────────────────────────────────────────

def test_monthly_ephemeris(svc):
    res, err = svc.calculate_monthly_ephemeris(2026, 2, cfg())
    assert err is None
    assert len(res['days']) == 28
    day = res['days']['2026-02-14']['geocentric']
    noon = jd(datetime(2026, 2, 14, 12))
    for body in PLANETS:
        close(day[body]['longitude'], R.geocentric(body, noon)['longitude'], POS_TOL, body)


def test_lunation_hours_after_the_reference_is_found(svc):
    """First quarter 24 Feb 2026 12:28 UT, searched for from midnight that day."""
    expected = [t for p, t in R.moon_phases(jd(datetime(2026, 2, 20)), jd(datetime(2026, 2, 28)))
                if p == 'first_quarter'][0]
    got, _ = svc.find_lunations(datetime(2026, 2, 24), direction='next', phases=['first_quarter'])
    assert got[0]['julian_day'] == pytest.approx(expected, abs=60 * SECOND)
    got, _ = svc.find_lunations(datetime(2026, 2, 24, 20), direction='previous', phases=['first_quarter'])
    assert got[0]['julian_day'] == pytest.approx(expected, abs=60 * SECOND)


@pytest.mark.skipif(not glob.glob(os.path.join(SWEPH, 'sepl_*.se1')), reason='no Swiss Ephemeris files')
def test_1800s_against_moshier_theory():
    """DE421 starts in 1900. Before it, the Swiss Ephemeris files (from JPL) are checked against
    Moshier's analytic theory, built into Swiss Ephemeris but worked out independently."""
    import random
    import swisseph as swe
    swe.set_ephe_path(SWEPH)
    rng = random.Random(3)
    for _ in range(100):
        when = 2378496.5 + rng.uniform(0, 100 * 365.25)             # 1800-1900
        for body in range(10):
            a = swe.calc_ut(when, body, swe.FLG_SWIEPH)[0][0]
            b = swe.calc_ut(when, body, swe.FLG_MOSEPH)[0][0]
            assert R.angle_diff(a, b) <= 5 * ARCSEC, (body, when)

"""
Independent reference values for the calculation tests.

Nothing here calls Swiss Ephemeris. Positions come from NASA JPL's DE421 ephemeris through
Skyfield; house cusps, progressed angles and solar arcs are worked out from first principles
(the ARMC, the obliquity and spherical geometry); event times are found by searching the
DE421 positions. So when the service and these agree, two separate implementations agree.

DE421 covers 1900-2050. Needs: pip install skyfield skyfield-data
"""
import math
import os
from functools import lru_cache

from skyfield.api import load, load_file
from skyfield.framelib import ecliptic_frame
from skyfield import almanac, eclipselib
from skyfield.nutationlib import iau2000a_radians, mean_obliquity
from skyfield_data import get_skyfield_data_path

TROPICAL_YEAR_DAYS = 365.24219
NAIBOD_RATE        = 0.98564733

SKYFIELD_BODIES = {
    'sun': 'sun', 'moon': 'moon', 'mercury': 'mercury', 'venus': 'venus', 'mars': 'mars',
    'jupiter': 'jupiter barycenter', 'saturn': 'saturn barycenter',
    'uranus': 'uranus barycenter', 'neptune': 'neptune barycenter',
    'pluto': 'pluto barycenter', 'earth': 'earth',
}


@lru_cache(maxsize=1)
def _sky():
    ts  = load.timescale(builtin=True)
    eph = load_file(os.path.join(get_skyfield_data_path(), 'de421.bsp'))
    return ts, eph


def t_of(jd_ut: float):
    ts, _ = _sky()
    return ts.ut1_jd(jd_ut)


def norm(x: float) -> float:
    return x % 360.0


def signed(x: float) -> float:
    return (x + 180.0) % 360.0 - 180.0


def angle_diff(a: float, b: float) -> float:
    """Smallest difference between two angles, in degrees."""
    return abs(signed(a - b))


# ── Positions ────────────────────────────────────────────────────────────────

def geocentric(body: str, jd_ut: float) -> dict:
    """Apparent geocentric position, true equator and equinox of date (as Swiss Ephemeris)."""
    _, eph = _sky()
    t = t_of(jd_ut)
    app = eph['earth'].at(t).observe(eph[SKYFIELD_BODIES[body]]).apparent()
    lat, lon, dist = app.frame_latlon(ecliptic_frame)
    ra, dec, _ = app.radec(epoch='date')
    return {'longitude': lon.degrees, 'latitude': lat.degrees, 'distance_au': dist.au,
            'right_ascension': ra.hours * 15.0, 'declination': dec.degrees}


def heliocentric(body: str, jd_ut: float) -> dict:
    """Heliocentric position (light-time corrected), ecliptic and equinox of date."""
    _, eph = _sky()
    t = t_of(jd_ut)
    lat, lon, dist = eph['sun'].at(t).observe(eph[SKYFIELD_BODIES[body]]).frame_latlon(ecliptic_frame)
    return {'longitude': lon.degrees, 'latitude': lat.degrees, 'distance_au': dist.au}


def longitude_speed(body: str, jd_ut: float, helio: bool = False) -> float:
    """Degrees a day, by a central difference."""
    f = heliocentric if helio else geocentric
    h = 0.01
    return signed(f(body, jd_ut + h)['longitude'] - f(body, jd_ut - h)['longitude']) / (2 * h)


def true_obliquity(jd_ut: float) -> float:
    t = t_of(jd_ut)
    _, deps = iau2000a_radians(t)
    return (mean_obliquity(t.tdb) / 3600.0) + math.degrees(deps)


def armc(jd_ut: float, east_longitude: float) -> float:
    """Local apparent sidereal time, in degrees."""
    return norm(t_of(jd_ut).gast * 15.0 + east_longitude)


def mean_node(jd_ut: float) -> float:
    """Meeus' mean ascending node, on the true equinox of date."""
    t = t_of(jd_ut)
    T = (t.tt - 2451545.0) / 36525.0
    node = 125.0445479 - 1934.1362891 * T + 0.0020754 * T * T + T ** 3 / 467441 - T ** 4 / 60616000
    dpsi, _ = iau2000a_radians(t)
    return norm(node + math.degrees(dpsi))


def mean_lilith(jd_ut: float) -> float:
    """Meeus' mean lunar perigee plus 180°, on the true equinox of date."""
    t = t_of(jd_ut)
    T = (t.tt - 2451545.0) / 36525.0
    perigee = 83.3532465 + 4069.0137287 * T - 0.0103200 * T * T - T ** 3 / 80053 + T ** 4 / 18999000
    node = 125.0445479 - 1934.1362891 * T + 0.0020754 * T * T + T ** 3 / 467441 - T ** 4 / 60616000
    # The apogee lies on the Moon's orbit (inclined 5.145°): project it onto the ecliptic
    u = math.radians(perigee + 180.0 - node)
    i = math.radians(5.1453964)
    lon = node + math.degrees(math.atan2(math.sin(u) * math.cos(i), math.cos(u)))
    dpsi, _ = iau2000a_radians(t)
    return norm(lon + math.degrees(dpsi))


# ── Spherical geometry ───────────────────────────────────────────────────────

def ecliptic_to_equatorial(lon: float, lat: float, eps: float):
    """(right ascension, declination) of an ecliptic point, in degrees."""
    l, b, e = map(math.radians, (lon, lat, eps))
    ra  = math.atan2(math.sin(l) * math.cos(e) - math.tan(b) * math.sin(e), math.cos(l))
    dec = math.asin(math.sin(b) * math.cos(e) + math.cos(b) * math.sin(e) * math.sin(l))
    return norm(math.degrees(ra)), math.degrees(dec)


def ra_to_ecliptic(ra: float, eps: float) -> float:
    """Longitude of the ecliptic point with this right ascension."""
    a, e = math.radians(ra), math.radians(eps)
    return norm(math.degrees(math.atan2(math.sin(a), math.cos(a) * math.cos(e))))


def _vec(ra_deg, dec_deg):
    a, d = math.radians(ra_deg), math.radians(dec_deg)
    return (math.cos(d) * math.cos(a), math.cos(d) * math.sin(a), math.sin(d))


def _cross(u, v):
    return (u[1] * v[2] - u[2] * v[1], u[2] * v[0] - u[0] * v[2], u[0] * v[1] - u[1] * v[0])


def _dot(u, v):
    return sum(a * b for a, b in zip(u, v))


def _scale(u, k):
    return tuple(a * k for a in u)


def _add(u, v):
    return tuple(a + b for a, b in zip(u, v))


def _vec_to_lon(v, eps):
    """Ecliptic longitude of an equatorial direction."""
    e = math.radians(eps)
    x = v[0]
    y = v[1] * math.cos(e) + v[2] * math.sin(e)
    return norm(math.degrees(math.atan2(y, x)))


def _ecliptic_crossing(normal, toward, eps):
    """Where the ecliptic meets the great circle with this pole, on the side of `toward`."""
    e = math.radians(eps)
    ecl_pole = (0.0, -math.sin(e), math.cos(e))
    d = _cross(normal, ecl_pole)
    if _dot(d, toward) < 0:
        d = _scale(d, -1)
    return _vec_to_lon(d, eps)


def mc(armc_deg: float, eps: float) -> float:
    return ra_to_ecliptic(armc_deg, eps)


def asc(armc_deg: float, lat: float, eps: float) -> float:
    """Where the ecliptic meets the eastern horizon."""
    zenith = _vec(armc_deg, lat)
    east   = _vec(armc_deg + 90.0, 0.0)
    return _ecliptic_crossing(zenith, east, eps)


def east_point(armc_deg: float, eps: float) -> float:
    return ra_to_ecliptic(armc_deg + 90.0, eps)


def vertex(armc_deg: float, lat: float, eps: float) -> float:
    """Where the ecliptic meets the prime vertical in the west."""
    _, east, north = _horizon_points(armc_deg, lat)    # the north point is the prime vertical's pole
    return _ecliptic_crossing(north, _scale(east, -1), eps)


def _horizon_points(armc_deg, lat):
    zenith = _vec(armc_deg, lat)
    east   = _vec(armc_deg + 90.0, 0.0)
    north  = _cross(zenith, east)
    return zenith, east, north


def _cusps_from_great_circles(points, armc_deg, lat, eps):
    """Cusps 10, 11, 12, 1, 2, 3 where great circles through the N and S points of the horizon
    and each of `points` meet the ecliptic; the other six are opposite."""
    _, _, north = _horizon_points(armc_deg, lat)
    out = {}
    for house, p in zip((10, 11, 12, 1, 2, 3), points):
        normal = _cross(north, p)
        out[house] = _ecliptic_crossing(normal, p, eps)
    return _complete(out)


def _complete(six):
    cusps = dict(six)
    for h in (10, 11, 12, 1, 2, 3):
        cusps[(h + 5) % 12 + 1] = norm(cusps[h] + 180.0)
    return {str(k): cusps[k] for k in range(1, 13)}


def houses(system: str, armc_deg: float, lat: float, eps: float):
    """Reference cusps (1-12) for the systems worked out here, else None."""
    a, m = asc(armc_deg, lat, eps), mc(armc_deg, eps)
    if system == 'equal':
        return {str(i): norm(a + 30.0 * (i - 1)) for i in range(1, 13)}
    if system == 'vehlow_equal':
        return {str(i): norm(a - 15.0 + 30.0 * (i - 1)) for i in range(1, 13)}
    if system == 'whole_sign':
        start = math.floor(a / 30.0) * 30.0
        return {str(i): norm(start + 30.0 * (i - 1)) for i in range(1, 13)}
    if system == 'porphyrius':
        q = norm(a - m)                       # MC to ASC
        six = {10: m, 11: norm(m + q / 3), 12: norm(m + 2 * q / 3), 1: a}
        q2 = 180.0 - q                        # ASC to IC
        six[2] = norm(a + q2 / 3)
        six[3] = norm(a + 2 * q2 / 3)
        return _complete(six)
    if system == 'meridian':
        return _complete({h: ra_to_ecliptic(armc_deg + 30.0 * k, eps)
                          for h, k in zip((10, 11, 12, 1, 2, 3), range(6))})
    if system == 'regiomontanus':
        points = [_vec(armc_deg + 30.0 * k, 0.0) for k in range(6)]
        return _cusps_from_great_circles(points, armc_deg, lat, eps)
    if system == 'campanus':
        zenith, east, _ = _horizon_points(armc_deg, lat)
        points = [_add(_scale(zenith, math.cos(math.radians(30 * k))),
                       _scale(east,   math.sin(math.radians(30 * k)))) for k in range(6)]
        return _cusps_from_great_circles(points, armc_deg, lat, eps)
    if system == 'placidus':
        return _placidus(armc_deg, lat, eps)
    if system == 'alcabitus':
        return _alcabitus(armc_deg, lat, eps)
    return None


def _semi_arc(dec, lat):
    """Diurnal semi-arc in degrees."""
    x = -math.tan(math.radians(lat)) * math.tan(math.radians(dec))
    return math.degrees(math.acos(max(-1.0, min(1.0, x))))


def _placidus(armc_deg, lat, eps):
    six = {10: mc(armc_deg, eps), 1: asc(armc_deg, lat, eps)}
    # Houses 11, 12: a third and two thirds of the diurnal semi-arc east of the MC.
    # Houses 2, 3: two thirds and a third of the nocturnal semi-arc before the IC.
    for house, frac, below in ((11, 1 / 3, False), (12, 2 / 3, False), (2, 2 / 3, True), (3, 1 / 3, True)):
        lon = norm(six[10] + {11: 30, 12: 60, 2: 120, 3: 150}[house])
        for _ in range(100):
            _, dec = ecliptic_to_equatorial(lon, 0.0, eps)
            dsa = _semi_arc(dec, lat)
            ra = armc_deg + frac * dsa if not below else armc_deg + 180.0 - frac * (180.0 - dsa)
            new = ra_to_ecliptic(ra, eps)
            if angle_diff(new, lon) < 1e-10:
                break
            lon = new
        six[house] = lon
    return _complete(six)


def _alcabitus(armc_deg, lat, eps):
    a = asc(armc_deg, lat, eps)
    ra_asc, dec_asc = ecliptic_to_equatorial(a, 0.0, eps)
    dsa = _semi_arc(dec_asc, lat)
    nsa = 180.0 - dsa
    six = {10: mc(armc_deg, eps), 1: a,
           11: ra_to_ecliptic(armc_deg + dsa / 3, eps), 12: ra_to_ecliptic(armc_deg + 2 * dsa / 3, eps),
           2: ra_to_ecliptic(armc_deg + dsa + nsa / 3, eps), 3: ra_to_ecliptic(armc_deg + dsa + 2 * nsa / 3, eps)}
    return _complete(six)


# ── Progressions and solar arcs ──────────────────────────────────────────────

def progressed_jd(natal_jd: float, target_jd: float) -> float:
    return natal_jd + (target_jd - natal_jd) / TROPICAL_YEAR_DAYS


def progressed_armc(natal_jd: float, target_jd: float, east_longitude: float, method: str) -> float:
    pjd   = progressed_jd(natal_jd, target_jd)
    years = (target_jd - natal_jd) / TROPICAL_YEAR_DAYS
    a0 = armc(natal_jd, east_longitude)
    if method == 'naibod':
        return norm(a0 + years * NAIBOD_RATE)
    if method == 'solar_arc_longitude':
        arc = signed(geocentric('sun', pjd)['longitude'] - geocentric('sun', natal_jd)['longitude'])
        eps = true_obliquity(natal_jd)
        return ecliptic_to_equatorial(mc(a0, eps) + arc, 0.0, eps)[0]
    arc_ra = signed(geocentric('sun', pjd)['right_ascension'] - geocentric('sun', natal_jd)['right_ascension'])
    return norm(a0 + arc_ra)


def solar_arc(natal_jd: float, target_jd: float, helio: bool = False) -> float:
    pjd = progressed_jd(natal_jd, target_jd)
    if helio:
        return signed(heliocentric('earth', pjd)['longitude'] - heliocentric('earth', natal_jd)['longitude'])
    return signed(geocentric('sun', pjd)['longitude'] - geocentric('sun', natal_jd)['longitude'])


# ── Event searches ───────────────────────────────────────────────────────────

def _bisect(f, lo, hi, tol=1e-7):
    flo = f(lo)
    for _ in range(200):
        mid = (lo + hi) / 2
        fm = f(mid)
        if (fm < 0) == (flo < 0):
            lo, flo = mid, fm
        else:
            hi = mid
        if hi - lo < tol:
            break
    return (lo + hi) / 2


def longitude_return(body: str, target_lon: float, start_jd: float, end_jd: float, step: float) -> list:
    """Every moment in [start, end] that `body` reaches `target_lon`, moving forward."""
    f = lambda jd: signed(geocentric(body, jd)['longitude'] - target_lon)
    out, jd, prev = [], start_jd, f(start_jd)
    while jd < end_jd:
        nxt = jd + step
        cur = f(nxt)
        if prev < 0 <= cur and abs(cur - prev) < 90:
            out.append(_bisect(f, jd, nxt))
        jd, prev = nxt, cur
    return out


def moon_phases(start_jd: float, end_jd: float) -> list:
    """[(phase name, jd_ut)] from Skyfield's almanac."""
    ts, eph = _sky()
    t, y = almanac.find_discrete(ts.ut1_jd(start_jd), ts.ut1_jd(end_jd), almanac.moon_phases(eph))
    names = ['new_moon', 'first_quarter', 'full_moon', 'last_quarter']
    return [(names[int(p)], ti.ut1) for ti, p in zip(t, y)]


def lunar_eclipses(start_jd: float, end_jd: float) -> list:
    """[(type, jd_ut of greatest eclipse)] from Skyfield's eclipselib."""
    ts, eph = _sky()
    t, y, _ = eclipselib.lunar_eclipses(ts.ut1_jd(start_jd), ts.ut1_jd(end_jd), eph)
    return [(eclipselib.LUNAR_ECLIPSES[int(k)].lower(), ti.ut1) for ti, k in zip(t, y)]


def distance_extrema(body: str, start_jd: float, end_jd: float, step: float, helio: bool = False) -> list:
    """[('min'|'max', jd_ut)] of the body's distance (geocentric, or from the Sun)."""
    f = heliocentric if helio else geocentric
    d = lambda jd: f(body, jd)['distance_au']
    slope = lambda jd: d(jd + 0.001) - d(jd - 0.001)
    out, jd, prev = [], start_jd, slope(start_jd)
    while jd < end_jd:
        nxt = jd + step
        cur = slope(nxt)
        if prev < 0 <= cur:
            out.append(('min', _bisect(slope, jd, nxt, 1e-5)))
        elif prev > 0 >= cur:
            out.append(('max', _bisect(slope, jd, nxt, 1e-5)))
        jd, prev = nxt, cur
    return out

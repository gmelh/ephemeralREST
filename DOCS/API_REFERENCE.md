# ephemeralREST — API Reference

## Introduction

ephemeralREST is a REST API for astronomical chart calculations. It uses the **Swiss Ephemeris** — the same calculation engine used by professional astrological software — to compute precise planetary positions, house cusps, and angles for any date, time, and location between 1800 and 2200 CE.

This document explains how to connect to the API, what you can ask it to do, and what you will receive back. Every endpoint is shown with a working `curl` example you can run directly from a terminal.

If you are new to REST APIs, the short version is: you send a **request** containing data formatted as JSON, and the server sends back a **response** also formatted as JSON. JSON is just a way of structuring data that both humans and computers can read.

---

## Licence

ephemeralREST is open source software, released under the **GNU Affero General Public License v3 (AGPL v3)**.

The source code is available on GitHub. As a user of this API you are entitled to receive the source code of the running application — this is a requirement of the AGPL v3 network service clause, which applies because the software uses the Swiss Ephemeris library (itself AGPL v3).

---

## Before you start

### Getting an API key

All calculation endpoints require an API key. To get one, open the server's web app — the
server's address in a browser, e.g. `https://astro.yourdomain.com` — and:

1. Choose **Create an account** and enter your name and email address.
2. Check your email and click the verification link.
3. Click the set-password link in the follow-up email to choose a password.
4. Your API key is emailed to you when you set your password.

**Your key is shown once and only once — in the activation email.** Save it somewhere safe immediately. If you lose it, log in to the web app and make a new one under **My account**; it is shown on screen and emailed to you.

### Your account in the web app

Log in to the web app with your email and password to:

- See your key's details and rate limits
- Make a new key if the old one has been compromised
- Choose your output defaults (which bodies and fields are returned)
- Try any endpoint with the API tester

Login uses two-factor authentication by email. If you tick "Remember this device", the code step is skipped for 28 days (configurable by the operator) on that browser.

(Servers still running the separate ephemeralADMIN portal have the same pages at `/register-user.php` and `/login.php`.)

---

## Making requests

### Base URL

All endpoints are relative to the API base URL: the server's address followed by `/api/v1`.
This document uses:

```
https://api.yourdomain.com
```

Replace this with the actual base URL — for a standard install, `https://astro.yourdomain.com/api/v1`.

Every endpoint also answers without the `/api/v1` prefix (`https://astro.yourdomain.com/calculate`),
so clients written before version 1.0 keep working. New clients should use `/api/v1`.

### Authentication

Include your API key in a header called `X-API-Key` on every request that requires authentication:

```bash
curl https://api.yourdomain.com/health
# No key needed for /health

curl https://api.yourdomain.com/calculate \
  -H "X-API-Key: eph_your_key_here" \
  -H "Content-Type: application/json" \
  -d '{"chart_name":"Test","datetime":"2026-01-01 12:00:00","location":"London"}'
```

If you omit the key on a protected endpoint, or supply an invalid key, you will receive a `401` error:

```json
{ "error": "Invalid or missing API key", "status": 401 }
```

### Request format

For endpoints that accept a body (all `POST` requests), send JSON with the `Content-Type: application/json` header. Omitting this header is a common source of `400` errors.

```bash
# Correct
curl -X POST https://api.yourdomain.com/calculate \
  -H "Content-Type: application/json" \
  -H "X-API-Key: eph_your_key_here" \
  -d '{ ... }'

# Wrong — missing Content-Type
curl -X POST https://api.yourdomain.com/calculate \
  -H "X-API-Key: eph_your_key_here" \
  -d '{ ... }'
```

### Response format

All responses are JSON objects. Successful responses contain the requested data. Error responses always contain an `error` field and a `status` field:

```json
{
  "error": "chart_name is required",
  "status": 400
}
```

---

## Error reference

| HTTP status | Meaning | Common causes |
|---|---|---|
| `400` | Bad request | Missing required field, invalid date format, unknown house system |
| `401` | Unauthorized | Missing or invalid `X-API-Key` header |
| `403` | Forbidden | Endpoint requires admin access |
| `404` | Not found | Chart UUID does not exist, or endpoint path is wrong |
| `409` | Conflict | Attempting to create something that already exists |
| `412` | Precondition failed | Account store: the document changed since the revision you sent |
| `413` | Payload too large | Account store: document or meta over the size limit |
| `429` | Too many requests | Rate limit exceeded — wait before retrying |
| `507` | Insufficient storage | Account store: your account's storage or document limit is reached |
| `500` | Server error | Unexpected internal error — check server logs |

When you receive a `429`, the response will tell you which limit was hit. Wait for the window to reset (one minute, one hour, or one day depending on which limit) before retrying. Do not retry immediately in a tight loop.

---

## Understanding coordinates

The API returns positions in two coordinate systems.

**Geocentric** means positions as seen from the centre of the Earth. This is the standard for astrological chart work. All planets, nodes, angles, and special points are available geocentrically.

**Heliocentric** means positions as seen from the centre of the Sun. This is used in some research and cosmobiological traditions. The Moon and lunar nodes have no heliocentric position. Earth itself has a heliocentric position (it is not available geocentrically).

Both systems use the **ecliptic** as the reference plane — the apparent path of the Sun through the sky over the course of a year. Positions are given as **ecliptic longitude** (0–360°), which corresponds to zodiacal position, and **ecliptic latitude** (deviation north or south of the ecliptic plane).

The API also returns **equatorial coordinates** — right ascension and declination — which are useful for relating planetary positions to the observable sky.

### Reading a longitude

Longitude runs from 0° to 360°. The zodiac divides this into twelve 30° segments:

| Longitude range | Sign |
|---|---|
| 0°–30° | Aries |
| 30°–60° | Taurus |
| 60°–90° | Gemini |
| 90°–120° | Cancer |
| 120°–150° | Leo |
| 150°–180° | Virgo |
| 180°–210° | Libra |
| 210°–240° | Scorpio |
| 240°–270° | Sagittarius |
| 270°–300° | Capricorn |
| 300°–330° | Aquarius |
| 330°–360° | Pisces |

So a Sun at longitude `354.1` is at 24°06' Pisces (354.1 − 330 = 24.1°, and 0.1 × 60 = 6').

### Retrograde motion

A planet is **retrograde** when it appears to be moving backwards against the stars as seen from Earth. This is an optical effect caused by the relative speeds of Earth and the other planet in their orbits. The `retrograde` field is a boolean: `true` means the planet is retrograde at the given moment. A negative `longitude_speed` also indicates retrograde motion.

---

## Dates and times

### Formats accepted

The API accepts several date and time formats:

| Format | Example |
|---|---|
| ISO 8601 with time | `1985-06-12T14:30:00` |
| ISO 8601 with UTC offset | `1985-06-12T14:30:00+10:00` |
| Space-separated | `1985-06-12 14:30:00` |
| Date only | `1985-06-12` |

When you supply a time without a UTC offset, it is interpreted as **local time at the given location**. The API looks up the timezone and daylight saving status for the location and automatically converts to UTC for the calculation. This is almost always what you want.

If you supply a UTC offset explicitly (e.g. `+10:00`), that offset is used as-is and no timezone lookup is performed.

A date with no time component is treated as midnight local time at the given location.

### Historical dates

With every Swiss Ephemeris file installed (`ephemeral fetch-ephemeris`, which the installer runs), the planets and the Moon are calculated from Astrodienst's files for 13201 BC to 17191 AD, and the main asteroids for 5401 BC to 5399 AD. Without a file for a date, the Swiss Ephemeris falls back to its built-in Moshier ephemeris, which is less precise. Dates in a request are ordinary calendar dates (years 1 to 9999 AD). For dates before the Gregorian calendar reform (before 1582-10-15), the Julian calendar is used. Most astrological software handles this automatically, and so does this API.

---

## How locations work

The API accepts a location as a plain text string. Offline (the default), it's found in the GeoNames cities list, by name and by any region, district or country given after it (see `/autocomplete` below). With `USE_GOOGLE=true` it's looked up with Google Maps. Either way the API returns the canonical coordinates, timezone, and daylight saving status. Results are cached for 30 days so repeated requests for the same location do not consume Google API quota.

Examples of location strings that work:

```
"London"
"London, UK"
"Perth, Scotland"
"Springfield, Illinois, United States"
"Springfield IL, USA"
"Perth WA"
"Sydney, Australia"
```

The API always returns the resolved location details alongside the chart data so you can confirm that the correct place was found.

If you want to resolve a location before submitting a chart calculation, use the `/locations/resolve` endpoint described below.

---

## House systems

House systems divide the chart into twelve segments (houses) based on the relationship between the ecliptic and the local horizon. The choice of house system affects only the house cusps and which house a planet falls in — it does not affect planetary longitudes.

The API supports fifteen house systems:

| Value | System | Notes |
|---|---|---|
| `placidus` | Placidus | Most widely used in Western astrology |
| `koch` | Koch | Popular in Germany and Central Europe |
| `whole_sign` | Whole Sign | Each sign = one house; ASC determines which sign is the first house |
| `equal` | Equal | ASC at the start of the first house, all houses equal 30° |
| `regiomontanus` | Regiomontanus | Space-based system dividing the celestial equator |
| `campanus` | Campanus | Space-based system dividing the prime vertical |
| `porphyrius` | Porphyrius | Divides each quadrant into three equal parts |
| `vehlow_equal` | Vehlow Equal | Equal houses with ASC in the middle of the first house |
| `meridian` | Meridian / Axial Rotation | Divides the equator |
| `azimuthal` | Azimuthal / Horizontal | Based on the horizon |
| `topocentric` | Topocentric (Polich/Page) | Approximates Placidus using a simpler algorithm |
| `alcabitus` | Alcabitus | Medieval semi-arc system |
| `morinus` | Morinus | Space-based, does not use ASC or MC |
| `krusinski` | Krusinski-Pisa-Goelzer | Based on the ecliptic intersecting the prime vertical |
| `gauquelin` | Gauquelin Sectors | 36 equal sectors, used in statistical research |

To omit house cusps entirely from the response, pass `null` or omit the `house_system` field. The ASC and MC are still calculated and returned when a location is provided, regardless of whether house cusps are requested.

---

## Ayanamsas (sidereal positions)

Every position the API returns is tropical. To let a client show sidereal positions without a
second request, every calculation also returns four ayanamsas, in degrees, for the moment its
positions are for:

```json
"ayanamsa": {
  "lahiri": 23.3812555,
  "krishnamurti": 23.2844032,
  "fagan_bradley": 24.2644632,
  "raman": 21.9349542
}
```

| Key | Ayanamsa | Swiss Ephemeris mode |
|---|---|---|
| `lahiri` | Lahiri (Chitrapaksha) | `SIDM_LAHIRI` |
| `krishnamurti` | Krishnamurti (KP) | `SIDM_KRISHNAMURTI` |
| `fagan_bradley` | Fagan-Bradley | `SIDM_FAGAN_BRADLEY` |
| `raman` | B.V. Raman | `SIDM_RAMAN` |

**Sidereal longitude = (tropical longitude − ayanamsa) mod 360.** The values are true ayanamsas
(they include nutation), matching the API's apparent tropical positions, so the result equals
Swiss Ephemeris' own sidereal position for that body, geocentric or heliocentric. The same
subtraction works for the ASC, MC and house cusps, except **whole sign** cusps: in a sidereal
chart they start at the sign of the sidereal ASC, so work them out from that.

Where the ayanamsa is in each response, and which moment it's for:

| Endpoint | Where | Moment |
|---|---|---|
| `POST /calculate`, `GET /chart/{id}` | `ayanamsa` | the chart |
| `POST /chart/{id}/progressions` | `ayanamsa` | the progressed moment |
| `POST /chart/{id}/solar-arc` | `ayanamsa` | the natal moment (directed positions are natal positions plus the arc) |
| `POST /chart/{id}/solar-return`, `/lunar-return` | `ayanamsa` | the return moment |
| `GET /derived/{id}` | `ayanamsa` | as for the chart type above |
| `POST /apsides` | `ayanamsa` | the requested moment |
| `POST /ephemeris` | `ayanamsa`, keyed by date like `days` | noon UT of each day |
| `POST /lunations`, `POST /apsides/next` | `ayanamsa` in each event | the event |

Charts saved before ayanamsas were added get theirs worked out when they're read. Note that a
tropical return converted this way is not a sidereal return: a sidereal solar return happens
when the Sun comes back to its sidereal natal longitude, which is about 20 minutes later than
the tropical return for each year since birth (about 20 hours by age 60).

---

## Output configuration

Every API key has an output configuration stored against it that controls which bodies and fields appear in responses. The server has a set of defaults, and your key can override any of them.

You can manage your output configuration via the key portal at `/login.php`.

In addition, any individual request can include an `output` object to override settings for just that one request. This is useful for requests where you need a body or field that is off by default, or to reduce response size by excluding data you do not need.

```bash
curl -X POST https://api.yourdomain.com/calculate \
  -H "Content-Type: application/json" \
  -H "X-API-Key: eph_your_key_here" \
  -d '{
    "chart_name": "Test",
    "datetime": "1985-06-12 14:30:00",
    "location": "London",
    "output": {
      "heliocentric": false,
      "right_ascension": false,
      "declination": false,
      "bodies": {
        "asteroids": false,
        "mean_node": false,
        "true_node": true,
        "mean_lilith": true
      },
      "meta": {
        "api_usage": false
      }
    }
  }'
```

Per-request overrides are applied on top of your key's stored configuration, which is itself applied on top of the server defaults. The full resolution order is:

```
Server defaults → Key output config → Per-request output overrides
```

Only the fields you include in an override are changed. Everything else retains its value from the level above.

---

## Endpoints

---

### Infrastructure

#### `GET /ping`

Minimal availability check. No authentication required. Returns immediately with no database access.

```bash
curl https://api.yourdomain.com/ping
```

```json
{ "status": "ok" }
```

---

#### `GET /health`

No authentication required, and no rate limit. Says whether the server is online, and nothing else.

```bash
curl https://api.yourdomain.com/health
```

```json
{ "status": "healthy" }
```

#### `GET /features`

What this server supports, for connected apps. Needs an API key (any kind), and isn't rate limited. Before version 1.4.3, `/health` gave this without a key.

```bash
curl https://api.yourdomain.com/features -H "X-API-Key: eph_your_key_here"
```

```json
{
  "version": "1.4.3",
  "server_time": "2026-03-21T12:00:00",
  "celestial_bodies": ["sun", "moon", "..."],
  "supported_house_systems": ["placidus", "koch", "whole_sign", "..."],
  "ayanamsas": ["lahiri", "krishnamurti", "fagan_bradley", "raman"],
  "registration": { "open": true, "public": false, "app_links": true, "complete": true, "email_delivery": true }
}
```

`registration.open` says whether an app with a domain key can sign people up, and `registration.public` whether anyone can without one.

---

### Location endpoints

#### `GET /autocomplete?q=<query>`

Suggest location names matching a partial string. No authentication required. Useful for building a location search field in a frontend application.

```bash
curl "https://api.yourdomain.com/autocomplete?q=Perth"
```

Suggestions come from the GeoNames list of places with more than 5,000 people, most populous
first, whichever way places are looked up (`USE_GOOGLE`).

```json
{
  "predictions": [
    {
      "description": "Perth WA, AU",
      "name": "Perth", "district": null, "region": "Western Australia",
      "country": "Australia", "country_code": "AU", "geoname_id": 2063523,
      "latitude": -31.95224, "longitude": 115.8614, "timezone_id": "Australia/Perth"
    },
    {
      "description": "Perth, Scotland, UK",
      "name": "Perth", "district": "Perth and Kinross", "region": "Scotland",
      "country": "United Kingdom", "country_code": "GB", "geoname_id": 2640358,
      "latitude": 56.39522, "longitude": -3.43139, "timezone_id": "Europe/London"
    }
  ]
}
```

- `description` is short, and names the region and country so people can tell places apart:
  `Perth WA, AU`, `Trenton NJ, USA`, `Perth, Scotland, UK`, `Paris, Île-de-France, FR`.
  States are abbreviated after the city in Australia, Canada and the United States; elsewhere
  the region is written in full. The country is its ISO code, except `USA` and `UK`.
- Where two suggestions would still read the same, both name their district (county or
  similar) instead: `Newport, Isle of Wight, UK` and `Newport, Shropshire, UK`.
- `name`, `district`, `region` and `country` are the parts, for showing them separately. Any of
  them can be `null`.
- **Send the `description` back as a chart's `location`** and the chart is made for that same
  place.
- A typed location works the same way. `Springfield, Illinois`, `Springfield IL`,
  `Springfield, IL` and `Perth, Scotland` find those places. Each part after the first must match the place's region,
  district, country or country code. When nothing matches, the request fails with a message
  rather than using a place somewhere else. A name alone (`Perth`) gives the most populous
  place of that name.
- On a server that imported the cities list before 1.0.2, descriptions read `Perth, AU` (with no region) until
  the list is imported again (`ephemeral import-cities`; the installer does it when you run it
  again).

---

#### `POST /locations/resolve`

Resolve a location string to its canonical record including coordinates, timezone, and daylight saving offset. No authentication required. Results are cached — a second request for the same place returns immediately from cache without consuming Google API quota.

```bash
curl -X POST https://api.yourdomain.com/locations/resolve \
  -H "Content-Type: application/json" \
  -d '{"place_name": "Melbourne, Australia"}'
```

```json
{
  "success": true,
  "place": {
    "formatted_name": "Melbourne VIC, Australia",
    "latitude": -37.8136,
    "longitude": 144.9631,
    "timezone_id": "Australia/Melbourne",
    "utc_offset_seconds": 39600,
    "dst_offset_seconds": 3600,
    "daylight_saving": true,
    "source": "google"
  }
}
```

The `source` field is `"google"` on the first request and `"cache"` on subsequent requests for the same location. The `daylight_saving` field reflects whether DST was active at the time of the request, not at the time of any chart.

---

### Chart calculation

#### `POST /calculate`

Calculate a natal or event chart. This is the core endpoint of the API.

The response is automatically saved and a UUID (`chart_id`) returned. You can retrieve the chart later using `GET /chart/<chart_id>` without recalculating it, which saves both time and API quota.

**Request fields**

| Field | Type | Required | Description |
|---|---|---|---|
| `chart_name` | string | Yes | A label for this chart — for your reference only |
| `datetime` | string | Yes | The date and time of the event. With a UTC offset (`1985-06-12T14:30:00+08:00`) it is used as given; without one it is local time at `location`, converted with the IANA time-zone database (historical daylight saving included). Before the place had standard time, its own local mean time is used (from its longitude), and the response's `location.time_note` says `local_mean_time`. A local time in the hour the clocks went back is read as standard time (`ambiguous_time`); one in the hour they skipped, with the offset from before the change (`nonexistent_time`). Give the offset to choose |
| `location` | string | Yes | A place name, a Google place ID, or coordinates as `"lat, lon"` in decimal degrees, north and east positive (`"-31.95, 115.86"`). Coordinates are used as given, with or without Google — no lookup — and have no time zone, so give `datetime` with its UTC offset; one without is taken as UTC |
| `house_system` | string | No | House system to use — see list above. Omit for no cusps |
| `recalc` | boolean | No | If `true`, recalculates an existing chart in place |
| `chart_id` | string | No | Required when `recalc` is `true` |
| `output` | object | No | Per-request output overrides |

```bash
curl -X POST https://api.yourdomain.com/calculate \
  -H "Content-Type: application/json" \
  -H "X-API-Key: eph_your_key_here" \
  -d '{
    "chart_name": "Albert Einstein",
    "datetime": "1879-03-14 11:30:00",
    "location": "Ulm, Germany",
    "house_system": "placidus"
  }'
```

**Response (abridged)**

```json
{
  "chart_id": "a3f2c1d4-7e8b-4f2a-9c1d-3e4f5a6b7c8d",
  "chart_name": "Albert Einstein",
  "datetime_utc": "1879-03-14T10:30:00+00:00",
  "datetime_local": "1879-03-14T11:30:00+01:00",
  "julian_day": 2407335.9375,
  "location": {
    "formatted_address": "Ulm, Germany",
    "latitude": 48.3974,
    "longitude": 9.9936,
    "timezone": "Europe/Berlin",
    "utc_offset_seconds": 3600,
    "daylight_saving": false
  },
  "house_cusps": {
    "system": "placidus",
    "cusps": {
      "1": 11.24,
      "2": 44.71,
      "3": 77.80,
      "4": 101.58,
      "5": 116.89,
      "6": 122.44,
      "7": 191.24,
      "8": 224.71,
      "9": 257.80,
      "10": 281.58,
      "11": 296.89,
      "12": 302.44
    },
    "asc": 11.24,
    "mc": 281.58,
    "vertex": 194.38,
    "east_point": 14.81,
    "armc": 279.61
  },
  "planetary_positions": {
    "sun": {
      "longitude": 354.10,
      "latitude": 0.00,
      "distance_au": 0.9940,
      "longitude_speed": 1.013,
      "latitude_speed": 0.000,
      "declination_speed": 0.390,
      "right_ascension": 352.78,
      "declination": -2.15,
      "retrograde": false
    },
    "moon": {
      "longitude": 245.60,
      "latitude": -3.81,
      "distance_au": 0.00267,
      "longitude_speed": 12.214,
      "latitude_speed": -0.044,
      "declination_speed": -4.271,
      "right_ascension": 243.19,
      "declination": -24.33,
      "retrograde": false
    },
    "mercury": { "...": "..." },
    "asc": { "longitude": 11.24, "latitude": 0, "...": "..." },
    "mc":  { "longitude": 281.58, "latitude": 0, "...": "..." }
  },
  "heliocentric": {
    "earth": { "longitude": 174.10, "...": "..." },
    "mercury": { "...": "..." }
  },
  "meta": {
    "from_cache": false,
    "api_usage": { "requests_used": 42, "requests_remaining": 4958 }
  }
}
```

**Position fields explained**

| Field | Description |
|---|---|
| `longitude` | Ecliptic longitude 0°–360° |
| `latitude` | Ecliptic latitude — deviation from ecliptic plane |
| `distance_au` | Distance from reference point in astronomical units |
| `longitude_speed` | Degrees per day in longitude. Negative = retrograde |
| `latitude_speed` | Degrees per day in latitude |
| `declination_speed` | Degrees per day in declination |
| `right_ascension` | Equatorial right ascension in degrees (0–360°) |
| `declination` | Equatorial declination in degrees. Negative = south |
| `retrograde` | `true` if the body is retrograde at this moment |

---

#### `GET /chart/<chart_id>`

Retrieve a previously calculated chart by its UUID. No recalculation is performed.

```bash
curl https://api.yourdomain.com/chart/a3f2c1d4-7e8b-4f2a-9c1d-3e4f5a6b7c8d \
  -H "X-API-Key: eph_your_key_here"
```

Returns `404` if the chart does not exist. The response structure is identical to the `/calculate` response.

**Expired charts are restored automatically.** A chart that has not been accessed for `CACHE_EXPIRY_DAYS` (3 years by default) is removed from the cache, but its inputs stay in the permanent archive. Requesting an expired chart's id rebuilds it from the archive under the **same** `chart_id`, so share links and saved references keep working. The response then includes `"restored_from_archive": true` and `"from_cache": false`.

What a restore does and does not reproduce:

- The chart is recalculated from its archived name, moment and place. If it has ever been recalculated (for example a birth time that later became known), its **most recent** recalculation is used, not the original.
- The archive did not record the house system or output configuration of the original request, so a restored chart uses the server defaults for both. Bodies or a house system the original calculation used beyond those defaults are not reproduced.
- The location is re-geocoded from the archived address text.
- **Derived charts are not restored.** They are removed together with their main chart and are not archived, so the main chart comes back but its derived charts must be recalculated (they receive new ids).
- **`404` is definitive; `503` is temporary.** A chart that was never archived returns `404 Not Found` — it does not exist and will not come back. A chart that *is* archived but could not be rebuilt at that moment (for example the geocoder is unavailable) returns `503 Service Unavailable`; retry shortly. Clients may safely treat a `404` as final — MindForce's Sync uses it to remove an account's reference to a chart the server no longer has — and must not do so for a `503`.

The same fallback applies wherever a chart id is accepted: `POST /calculate` with `recalc`, the progression, solar arc, solar return and lunar return endpoints, and `GET /chart/<chart_id>/derived`.

---

### Derived charts

Derived charts are charts calculated by modifying or relating to an existing natal chart. They are linked to the original (called the **radix**) by its `chart_id` and automatically saved. Each derived chart receives its own `derived_chart_id`.

#### `POST /chart/<chart_id>/progressions`

Secondary progressions use the **day-for-a-year** method: each day after birth corresponds to one year of life. The progressed moment is `natal JD + (target JD − natal JD) / 365.24219`, so a chart progressed 60.69 years is calculated for 60.69 days after birth.

The planets are cast for that moment. The **angles and house cusps** are not cast for the sidereal time at that moment — it's a fraction of a day away from the birth time, and the Earth's turn in that fraction would swing the MC by up to a whole circle. Instead the natal ARMC (at the chart's location) is advanced by about a degree a year, by `angle_method`:

| `angle_method` | The progressed MC's ARMC is the natal ARMC plus |
|---|---|
| `solar_arc_ra` (default) | the progressed Sun's arc in right ascension |
| `naibod` | Naibod's rate, 0.98564733° a year |
| `solar_arc_longitude` | the ARMC of the natal MC moved on by the Sun's arc in longitude |

The ASC and cusps are cast for that ARMC at the chart's latitude.

A target given as a date alone (`2026-03-21`) is 00:00 UT that day; give a time (`2026-03-21T12:00:00Z`) to progress to another moment.

> Earlier versions got progressions wrong: first they were calculated for the target date itself, then (`"progression_method": "day_for_a_year"`) the progressed angles and cusps were cast for the sidereal time at the progressed moment, and solar arc house cusps were progressed cusps rather than natal cusps plus the arc. Derived charts saved those ways are recalculated the first time they're read through `GET /derived/{id}`, from their natal chart and target date, and saved in place. Results made the current way carry `"progression_method": "day_for_a_year_2"`.

| Field | Type | Required | Description |
|---|---|---|---|
| `progression_date` | string | Yes | The date to progress to |
| `location` | string | No | Current location — affects progressed ASC/MC. Defaults to natal location |
| `house_system` | string | No | House system for progressed angles |
| `angle_method` | string | No | How the angles progress: `solar_arc_ra` (default), `naibod` or `solar_arc_longitude` |
| `output` | object | No | Per-request output overrides |

```bash
curl -X POST https://api.yourdomain.com/chart/a3f2c1d4-.../progressions \
  -H "Content-Type: application/json" \
  -H "X-API-Key: eph_your_key_here" \
  -d '{
    "progression_date": "2026-03-21",
    "location": "Sydney, Australia",
    "house_system": "placidus"
  }'
```

```json
{
  "derived_chart_id": "b8c1d2e3-...",
  "chart_type": "secondary_progression",
  "progression_date": "2026-03-21",
  "days_elapsed": 53279,
  "years_elapsed": 145.8731,
  "progressed_jd": 2407623.3731,
  "natal_chart_id": "a3f2c1d4-...",
  "planetary_positions": {
    "sun":  { "longitude": 66.31, "retrograde": false, "...": "..." },
    "moon": { "longitude": 102.47, "...": "..." }
  }
}
```

---

#### `POST /chart/<chart_id>/solar-arc`

Solar arc directions apply a uniform arc to all natal positions. The arc is the difference between the progressed Sun's longitude and the natal Sun's longitude, calculated using the secondary progression method.

Every natal point moves by the arc in longitude: planets, nodes, the ASC and MC, and every house cusp, the vertex and the east point (the natal ones, cast at `location`, plus the arc). Each directed planet keeps its natal ecliptic latitude, and its right ascension and declination are worked out for its directed longitude, at the natal obliquity. For a date before birth the arc is negative.

| Field | Type | Required | Description |
|---|---|---|---|
| `progression_date` | string | Yes | The date to direct to |
| `location` | string | No | Current location for directed angles |
| `house_system` | string | No | House system for directed angles |
| `output` | object | No | Per-request output overrides |

```bash
curl -X POST https://api.yourdomain.com/chart/a3f2c1d4-.../solar-arc \
  -H "Content-Type: application/json" \
  -H "X-API-Key: eph_your_key_here" \
  -d '{
    "progression_date": "2026-03-21"
  }'
```

```json
{
  "derived_chart_id": "c9d2e3f4-...",
  "chart_type": "solar_arc",
  "progression_date": "2026-03-21",
  "solar_arc_geo": 55.412,
  "solar_arc_helio": 55.391,
  "natal_chart_id": "a3f2c1d4-...",
  "planetary_positions": {
    "sun":  { "longitude": 49.51, "...": "..." },
    "moon": { "longitude": 301.01, "...": "..." }
  }
}
```

The `solar_arc_geo` and `solar_arc_helio` values are the arcs applied — approximately one degree per year of life. The response also gives `years_elapsed` and `progressed_jd`, the progressed moment the arc was measured at.

---

#### `POST /chart/<chart_id>/solar-return`

Finds the exact moment the Sun returns to its natal longitude in a given year, using Newton's method for precision to within a few seconds. Calculates a full chart for that moment. The return for a year is the one at that year's birthday, which can fall the day before it — in the previous calendar year for a 1 January birthday.

| Field | Type | Required | Description |
|---|---|---|---|
| `return_year` | integer | Yes | Year of the solar return (1800–2200) |
| `location` | string | No | Current residence — affects angles and houses. Defaults to natal location |
| `house_system` | string | No | House system override |
| `output` | object | No | Per-request output overrides |

```bash
curl -X POST https://api.yourdomain.com/chart/a3f2c1d4-.../solar-return \
  -H "Content-Type: application/json" \
  -H "X-API-Key: eph_your_key_here" \
  -d '{
    "return_year": 2026,
    "location": "London, UK",
    "house_system": "placidus"
  }'
```

```json
{
  "derived_chart_id": "d1e2f3a4-...",
  "chart_type": "solar_return",
  "return_year": 2026,
  "return_datetime_utc": "2026-03-14T09:47:32",
  "return_datetime_local": "2026-03-14T09:47:32+00:00",
  "natal_sun_longitude": 354.098,
  "return_sun_longitude": 354.098,
  "natal_chart_id": "a3f2c1d4-...",
  "location": {
    "formatted_address": "London, UK",
    "latitude": 51.5074,
    "longitude": -0.1278
  },
  "planetary_positions": { "...": "..." },
  "house_cusps": { "...": "..." }
}
```

---

#### `POST /chart/<chart_id>/lunar-return`

Finds the exact moment the Moon returns to its natal longitude in a given month. There are approximately 13 lunar returns per year.

| Field | Type | Required | Description |
|---|---|---|---|
| `return_year` | integer | Yes | Year |
| `return_month` | integer | Yes | Month (1–12) |
| `location` | string | No | Current residence |
| `house_system` | string | No | House system override |
| `output` | object | No | Per-request output overrides |

```bash
curl -X POST https://api.yourdomain.com/chart/a3f2c1d4-.../lunar-return \
  -H "Content-Type: application/json" \
  -H "X-API-Key: eph_your_key_here" \
  -d '{
    "return_year": 2026,
    "return_month": 3,
    "location": "London, UK",
    "house_system": "whole_sign"
  }'
```

```json
{
  "derived_chart_id": "e2f3a4b5-...",
  "chart_type": "lunar_return",
  "return_year": 2026,
  "return_month": 3,
  "return_datetime_utc": "2026-03-13T22:18:44",
  "natal_moon_longitude": 245.603,
  "return_moon_longitude": 245.603,
  "natal_chart_id": "a3f2c1d4-...",
  "planetary_positions": { "...": "..." },
  "house_cusps": { "...": "..." }
}
```

---

#### `GET /chart/<chart_id>/derived`

List all derived charts saved for a given radix. Optionally filter by type.

**Query parameters**

| Parameter | Values | Description |
|---|---|---|
| `type` | `solar_return`, `lunar_return`, `secondary_progression`, `solar_arc` | Filter by chart type |

```bash
# All derived charts
curl https://api.yourdomain.com/chart/a3f2c1d4-.../derived \
  -H "X-API-Key: eph_your_key_here"

# Only solar returns
curl "https://api.yourdomain.com/chart/a3f2c1d4-.../derived?type=solar_return" \
  -H "X-API-Key: eph_your_key_here"
```

```json
{
  "count": 4,
  "radix_chart_id": "a3f2c1d4-...",
  "derived_charts": [
    {
      "id": "d1e2f3a4-...",
      "chart_type": "solar_return",
      "chart_name": "Albert Einstein — Solar Return 2026",
      "reference_date": "2026-03-14",
      "created_at": "2026-03-21T10:00:00",
      "last_accessed": "2026-03-21T10:00:00",
      "access_count": 1
    },
    {
      "id": "e2f3a4b5-...",
      "chart_type": "lunar_return",
      "reference_date": "2026-03-13",
      "created_at": "2026-03-21T10:05:00"
    }
  ]
}
```

---

#### `GET /derived/<derived_chart_id>`

Retrieve a specific derived chart including full position data.

```bash
curl https://api.yourdomain.com/derived/d1e2f3a4-... \
  -H "X-API-Key: eph_your_key_here"
```

Returns the same structure as the endpoint that created it.

---

#### `DELETE /derived/<derived_chart_id>`

Permanently delete a derived chart. This cannot be undone.

```bash
curl -X DELETE https://api.yourdomain.com/derived/d1e2f3a4-... \
  -H "X-API-Key: eph_your_key_here"
```

```json
{ "message": "Derived chart deleted" }
```

---

### Monthly ephemeris

#### `POST /ephemeris`

Returns planetary positions at **noon UT** for every day of a given month. Because no location is involved, house cusps, ASC, MC, and Part of Fortune are not included.

This endpoint is useful for generating tabular ephemeris data, plotting planetary motion over a month, or identifying when planets change sign or direction.

| Field | Type | Required | Description |
|---|---|---|---|
| `year` | integer | Yes | Year (1800–2200) |
| `month` | integer | Yes | Month (1–12) |
| `output` | object | No | Per-request output overrides |

```bash
curl -X POST https://api.yourdomain.com/ephemeris \
  -H "Content-Type: application/json" \
  -H "X-API-Key: eph_your_key_here" \
  -d '{"year": 2026, "month": 3}'
```

```json
{
  "year": 2026,
  "month": 3,
  "month_name": "March",
  "days": {
    "2026-03-01": {
      "julian_day": 2461104.0,
      "geocentric": {
        "sun":     { "longitude": 340.91, "latitude": 0.0, "retrograde": false, "longitude_speed": 0.993 },
        "moon":    { "longitude": 136.02, "latitude": 4.21, "longitude_speed": 13.47 },
        "mercury": { "longitude": 322.41, "latitude": -2.10, "retrograde": false },
        "venus":   { "...": "..." }
      },
      "heliocentric": {
        "earth":   { "longitude": 160.91, "latitude": -0.0003, "distance_au": 0.9915 },
        "mercury": { "...": "..." }
      }
    },
    "2026-03-02": { "...": "..." }
  }
}
```

The response includes all 28–31 days of the month. For March, that means 31 day entries each containing all active bodies.

---

### Apsides

Apsides are the closest and furthest points in an orbit. For the Moon these are called **perigee** (closest to Earth) and **apogee** (furthest from Earth). For planets they are **perihelion** (closest to the Sun) and **aphelion** (furthest from the Sun).

Apside positions and events are used in mundane astrology, cosmobiology, and astronomical research. The Moon's apogee is also called the **Black Moon** or **Lilith**.

#### `POST /apsides`

Returns the current positions of lunar and planetary apsides for a given datetime.

| Field | Type | Required | Description |
|---|---|---|---|
| `datetime` | string | Yes | The datetime to calculate for |
| `bodies` | array of strings | No | Only these bodies, whatever the output settings say. Without it, the output settings decide |
| `output` | object | No | Output overrides — controls which bodies are included when `bodies` isn't given |

**Supported bodies:** `moon`, `mercury`, `venus`, `mars`, `jupiter`, `saturn`, `uranus`, `neptune`, `pluto`, `ceres`, `pallas`, `juno`, `vesta`, `chiron`, `mean_lilith`, `true_lilith`

```bash
curl -X POST https://api.yourdomain.com/apsides \
  -H "Content-Type: application/json" \
  -H "X-API-Key: eph_your_key_here" \
  -d '{"datetime": "2026-03-21 12:00:00"}'
```

```json
{
  "datetime_utc": "2026-03-21T12:00:00",
  "julian_day": 2461124.0,
  "lunar_apsides": {
    "perigee": {
      "longitude": 142.33,
      "distance_au": 0.002475
    },
    "apogee": {
      "longitude": 322.33,
      "distance_au": 0.002718
    }
  },
  "planetary_apsides": {
    "mercury": {
      "perihelion": { "longitude": 77.46,  "distance_au": 0.3075 },
      "aphelion":   { "longitude": 257.46, "distance_au": 0.4667 }
    },
    "venus": {
      "perihelion": { "longitude": 131.53, "distance_au": 0.7184 },
      "aphelion":   { "longitude": 311.53, "distance_au": 0.7282 }
    },
    "mars": { "...": "..." }
  }
}
```

Mean Lilith (mean apogee) and True Lilith (oscillating apogee) are available but off by default. Name them in `bodies`, or enable them alongside the others with a per-request output override:

```bash
curl -X POST https://api.yourdomain.com/apsides \
  -H "Content-Type: application/json" \
  -H "X-API-Key: eph_your_key_here" \
  -d '{
    "datetime": "2026-03-21 12:00:00",
    "output": {
      "bodies": {
        "mean_lilith": true,
        "true_lilith": true
      }
    }
  }'
```

---

#### `POST /apsides/next`

Finds all upcoming (or past) apside events for specified bodies within a search window. Returns every event found within the window, sorted by datetime — not just the first one.

This is useful for building a list of upcoming Moon apogees, or finding when Mercury reaches perihelion over a given period.

| Field | Type | Required | Description |
|---|---|---|---|
| `reference_date` | string | Yes | Start the search from this date |
| `bodies` | array of strings | No | Which bodies to search. Default: all supported |
| `events` | array of strings | No | Which events to find. Default: all four |
| `end_date` | string | No | The exact end of the range, up to 100 years after `reference_date`. A date without a time means the start of that day |
| `max_search_years` | integer | No | How many years to search. Range 1–100. Default: 20. Not used with `end_date` |

**Event types:** `perigee`, `apogee`, `perihelion`, `aphelion`

**Supported bodies:** `moon`, `mercury`, `venus`, `mars`, `jupiter`, `saturn`, `uranus`, `neptune`, `pluto`, `ceres`, `pallas`, `juno`, `vesta`, `chiron`

```bash
# Next 6 Moon apogees (apogee = Black Moon / Lilith position)
curl -X POST https://api.yourdomain.com/apsides/next \
  -H "Content-Type: application/json" \
  -H "X-API-Key: eph_your_key_here" \
  -d '{
    "reference_date": "2026-03-21",
    "bodies": ["moon"],
    "events": ["apogee"],
    "max_search_years": 1
  }'
```

```json
{
  "reference_date": "2026-03-21",
  "end_date": null,
  "max_search_years": 1,
  "count": 14,
  "events": [
    {
      "body": "moon",
      "event": "apogee",
      "datetime_utc": "2026-04-02T08:14:22",
      "julian_day": 2461136.843,
      "longitude": 22.61,
      "distance_au": 0.002718
    },
    {
      "body": "moon",
      "event": "apogee",
      "datetime_utc": "2026-04-29T14:52:07",
      "julian_day": 2461163.120,
      "longitude": 50.84,
      "distance_au": 0.002721
    }
  ]
}
```

**Expected event frequencies**

| Body | Events per year |
|---|---|
| Moon perigees | ~13 |
| Moon apogees | ~13 |
| Mercury perihelions | ~4 |
| Mercury aphelions | ~4 |
| Venus perihelions | ~1.6 |
| Mars perihelions | ~0.5 |

---

### Lunations

A **lunation** is any of the four principal Moon phases: New Moon, First Quarter, Full Moon, and Last Quarter. These are the moments when the angular separation between the Sun and Moon reaches 0°, 90°, 180°, and 270° respectively.

#### `POST /lunations`

Find lunation events near a reference date. Operates in two modes:

**Direction mode** (default) — finds the next, previous, or both occurrences of each requested phase relative to the reference date.

**Range mode** — finds all events within a date range. Activated by providing both `start_date` and `end_date`.

| Field | Type | Required | Description |
|---|---|---|---|
| `reference_date` | string | Yes | The date to search from |
| `direction` | string | No | `next` (default), `previous`, or `both` |
| `phases` | array | No | Phases to find. Default: all four |
| `start_date` | string | No | Range start — activates range mode |
| `end_date` | string | No | Range end — required with `start_date`. Max 2 years |

**Phase values:** `new_moon`, `first_quarter`, `full_moon`, `last_quarter`

```bash
# Next and previous New Moon from today
curl -X POST https://api.yourdomain.com/lunations \
  -H "Content-Type: application/json" \
  -H "X-API-Key: eph_your_key_here" \
  -d '{
    "reference_date": "2026-03-21",
    "direction": "both",
    "phases": ["new_moon"]
  }'
```

```json
{
  "mode": "both",
  "reference_date": "2026-03-21",
  "count": 2,
  "lunations": [
    {
      "phase": "new_moon",
      "direction": "previous",
      "datetime_utc": "2026-03-01T07:36:11",
      "julian_day": 2461104.817,
      "sun_longitude": 341.21,
      "moon_longitude": 341.21,
      "sun_moon_angle": 0.0000009
    },
    {
      "phase": "new_moon",
      "direction": "next",
      "datetime_utc": "2026-03-30T10:58:22",
      "julian_day": 2461133.957,
      "sun_longitude": 9.96,
      "moon_longitude": 9.96,
      "sun_moon_angle": 0.0000012
    }
  ]
}
```

```bash
# All lunations in the first half of 2026
curl -X POST https://api.yourdomain.com/lunations \
  -H "Content-Type: application/json" \
  -H "X-API-Key: eph_your_key_here" \
  -d '{
    "reference_date": "2026-01-01",
    "start_date": "2026-01-01",
    "end_date": "2026-06-30"
  }'
```

A six-month range will return approximately 24–26 lunations (all four phases across roughly six lunar cycles).

---

### Cache and administration

#### `GET /cache/stats`

Returns statistics about the server's chart and location caches.

```bash
curl https://api.yourdomain.com/cache/stats \
  -H "X-API-Key: eph_your_key_here"
```

```json
{
  "charts_cached": 1247,
  "derived_charts": 382,
  "canonical_places": 94,
  "place_aliases": 218,
  "place_cache_active": 86,
  "place_cache_expired": 8
}
```

---

### Self-service key management

These endpoints allow you to manage your own key without admin access.

#### `GET /me`

Returns the identity and settings of the currently authenticated key.

```bash
curl https://api.yourdomain.com/me \
  -H "X-API-Key: eph_your_key_here"
```

```json
{
  "id": "42",
  "name": "Jane Smith",
  "identifier": "jane@example.com",
  "admin": false,
  "active": true,
  "must_change_password": false,
  "rate_limits": {
    "per_minute": 20,
    "per_hour": 200,
    "per_day": 1000
  }
}
```

---

#### `GET /me/output`

Returns the full output configuration for your key — both the stored overrides and the effective resolved configuration.

```bash
curl https://api.yourdomain.com/me/output \
  -H "X-API-Key: eph_your_key_here"
```

```json
{
  "key_id": 42,
  "identifier": "myapp.com",
  "stored": {
    "heliocentric": true,
    "bodies": { "mean_lilith": true }
  },
  "effective": {
    "geocentric": true,
    "heliocentric": true,
    "right_ascension": true,
    "bodies": {
      "sun": true,
      "moon": true,
      "mean_lilith": true
    }
  },
  "defaults": { "...": "server defaults..." }
}
```

The `stored` object contains only the overrides saved for your key. The `effective` object is the full merged configuration that will actually be applied to your requests.

---

#### `POST /me/output`

Update your key's output configuration. Send a partial object — only the fields you include are changed.

```bash
# Enable mean Lilith and disable heliocentric for all your requests
curl -X POST https://api.yourdomain.com/me/output \
  -H "Content-Type: application/json" \
  -H "X-API-Key: eph_your_key_here" \
  -d '{
    "output_config": {
      "heliocentric": false,
      "bodies": {
        "mean_lilith": true,
        "true_node": true
      }
    }
  }'
```

```json
{ "message": "Output configuration updated" }
```

To reset to server defaults (remove all overrides), send `null`:

```bash
curl -X POST https://api.yourdomain.com/me/output \
  -H "Content-Type: application/json" \
  -H "X-API-Key: eph_your_key_here" \
  -d '{"output_config": null}'
```

---

#### `POST /me/rotate`

Generate a new API key. Your current key stops working immediately and cannot be recovered. The new key is returned in the response — save it immediately.

```bash
curl -X POST https://api.yourdomain.com/me/rotate \
  -H "X-API-Key: eph_your_key_here"
```

```json
{
  "message": "Key rotated successfully",
  "key_id": 42,
  "identifier": "myapp.com",
  "key_prefix": "eph_a1b2",
  "api_key": "eph_a1b2c3d4e5f6...",
  "warning": "Save this key — it will not be shown again"
}
```

---

### Account store

A private, general-purpose JSON document store for each API key. Use it to keep your application's own data on the server and sync it between devices: saved settings, layouts, drawings, notes, anything that serialises to JSON. ephemeralREST never interprets what you store; it only handles ownership, revisions, a change feed and size limits.

Documents are addressed as **namespace / key**:

| Part | Chosen by | Rules | Example |
|---|---|---|---|
| Namespace | Your application | 1–64 characters of lowercase `a-z 0-9 . _ -`, starting with a letter or digit. Use a reverse-domain style name so different applications can't collide. | `example.notes`, `myapp.layouts` |
| Key | Your application | 1–255 characters. `/`-separated segments of `A-Z a-z 0-9 . _ ~ : @ ! $ & ' ( ) * + , ; = ^ -`; no empty, `.` or `..` segments. Case-sensitive. | `ASX/BHP`, `2026/11/07`, `^GSPC` |
| Content | Your application | Any JSON value, up to the server's document size limit (1 MB by default). | `{"tabs": {...}}` |
| Meta | Your application, optional | A small JSON object (2 KB by default) returned in listings, so you can show a list without downloading every document. | `{"name": "BHP", "tags": ["ASX"]}` |

Documents are visible only to the key that wrote them. Deleting a key deletes its documents. Depending on how the server is configured, your key may need the `store` service granted before it can use these endpoints (`403` otherwise).

**Revisions and safe updates.** Every write increases the document's `revision`, which is also returned as the `ETag` header. To avoid overwriting a change made on another device, send the revision you last read:

| Header | Query alternative | Effect |
|---|---|---|
| `If-Match: 3` | `?if_match=3` | Write or delete only if the document is still at revision 3. Otherwise `412`, with the current document in `current`. |
| `If-None-Match: *` | `?if_none_match=*` | Create only. `412` if the document already exists. |
| *(none)* | | Unconditional write. |

The query alternatives exist for browser clients whose server CORS settings don't allow those headers.

**Change feed.** Each account has a counter, `seq`, that goes up by one on every write or delete in any namespace. Each document records the `seq` of its last change. To sync, remember the highest `seq` you've processed (`next_since` in a listing) and later ask only for what changed after it. A counter is used rather than timestamps because device clocks drift.

**Deletion.** Deleting leaves a small marker (`"deleted": true`, no content) so other devices learn about the delete through the change feed. Markers are kept for a period set by the server (180 days by default), so a device that hasn't synced for longer than that won't see older deletions. Writing to a deleted key creates it again; its revision number keeps counting up, so an `If-Match` from before the delete can never match.

#### `GET /account/store`

Your namespaces, document counts, usage and the server's limits.

```bash
curl https://api.yourdomain.com/account/store \
  -H "X-API-Key: eph_your_key_here"
```

```json
{
  "namespaces": [
    { "namespace": "example.notes", "documents": 12, "bytes": 48213, "last_seq": 57 }
  ],
  "account_seq": 57,
  "usage":  { "documents": 12, "bytes": 48213 },
  "limits": { "max_doc_bytes": 1048576, "max_meta_bytes": 2048,
              "max_account_bytes": 52428800, "max_documents": 10000 }
}
```

#### `GET /account/store/<namespace>`

The change feed for one namespace, oldest change first. Documents and deletion markers are both listed; content is left out unless asked for.

| Parameter | Default | Description |
|---|---|---|
| `since` | `0` | Only changes after this `seq`. `0` lists everything. |
| `limit` | `100` | Page size, 1–500. |
| `include` | | `content` to include each document's content (for a full pull or export). |

```bash
curl "https://api.yourdomain.com/account/store/example.notes?since=40" \
  -H "X-API-Key: eph_your_key_here"
```

```json
{
  "namespace": "example.notes",
  "items": [
    { "namespace": "example.notes", "key": "2026/11/07", "revision": 3, "seq": 41,
      "size": 812, "deleted": false, "meta": { "title": "Saturday" },
      "created_at": "2026-11-07T08:12:03.512000Z", "updated_at": "2026-11-07T08:40:19.004000Z" },
    { "namespace": "example.notes", "key": "drafts/old", "revision": 2, "seq": 42,
      "size": 0, "deleted": true, "meta": null,
      "created_at": "2026-10-01T02:00:00Z", "updated_at": "2026-11-07T08:41:00Z",
      "deleted_at": "2026-11-07T08:41:00Z" }
  ],
  "has_more": false,
  "next_since": 42,
  "account_seq": 57
}
```

While `has_more` is `true`, call again with `since=<next_since>`.

#### `GET /account/store/<namespace>/<key>`

One document, with its content. The revision is returned in the `ETag` header as well as the body. `404` if it doesn't exist or has been deleted.

```bash
curl https://api.yourdomain.com/account/store/example.notes/2026/11/07 \
  -H "X-API-Key: eph_your_key_here"
```

#### `PUT /account/store/<namespace>/<key>`

Create or replace a document. Returns `201` when created, `200` when replaced; the response is the document's details without its content.

| Body field | Required | Description |
|---|---|---|
| `content` | Yes | Any JSON value. |
| `meta` | No | JSON object, or `null` to clear it. If omitted on an update, the existing meta is kept. |

```bash
curl -X PUT https://api.yourdomain.com/account/store/example.notes/2026/11/07 \
  -H "X-API-Key: eph_your_key_here" \
  -H "Content-Type: application/json" \
  -H "If-Match: 3" \
  -d '{"content": {"text": "Revised note"}, "meta": {"title": "Saturday"}}'
```

#### `DELETE /account/store/<namespace>/<key>`

Delete a document, leaving a deletion marker. Accepts `If-Match`. Returns the marker; `404` if there was no live document.

**Store-specific responses**

| Status | Meaning |
|---|---|
| `412` | Precondition failed: the document changed since the revision you sent (or already exists, for `If-None-Match: *`). The body's `current` holds the current document, or `null` if it no longer exists. |
| `413` | The document's content or meta is larger than the server allows. |
| `507` | Your account's storage or document limit is reached. |

---

## Output configuration reference

### Top-level fields

| Field | Type | Default | Description |
|---|---|---|---|
| `geocentric` | boolean | `true` | Geocentric ecliptic positions |
| `heliocentric` | boolean | `true` | Heliocentric ecliptic positions |
| `right_ascension` | boolean | `true` | Equatorial right ascension |
| `declination` | boolean | `true` | Equatorial declination |
| `longitude_speed` | boolean | `true` | Daily motion in longitude |
| `latitude_speed` | boolean | `true` | Daily motion in latitude |
| `declination_speed` | boolean | `true` | Daily motion in declination |
| `retrograde` | boolean | `true` | Retrograde flag |
| `default_house_system` | string | `null` | Default house system when not specified in request |

### `output.angles`

| Field | Default | Description |
|---|---|---|
| `asc` | `true` | Ascendant |
| `mc` | `true` | Midheaven |
| `vertex` | `true` | Vertex |
| `east_point` | `true` | East Point / Equatorial Ascendant |
| `armc` | `false` | ARMC — Sidereal time angle |

### `output.bodies`

| Field | Default | Notes |
|---|---|---|
| `sun` | `true` | |
| `moon` | `true` | Geocentric only |
| `mercury` | `true` | |
| `venus` | `true` | |
| `mars` | `true` | |
| `jupiter` | `true` | |
| `saturn` | `true` | |
| `uranus` | `true` | |
| `neptune` | `true` | |
| `pluto` | `true` | |
| `earth` | `true` | Heliocentric only |
| `asteroids` | `true` | Master switch — if `false`, overrides all asteroid settings below |
| `ceres` | `true` | |
| `pallas` | `true` | |
| `juno` | `true` | |
| `vesta` | `true` | |
| `chiron` | `true` | |
| `mean_node` | `true` | Mean North Node |
| `true_node` | `false` | True/Osculating North Node |
| `south_node` | `false` | Derived: North Node + 180° |
| `mean_lilith` | `false` | Mean Black Moon Lilith |
| `true_lilith` | `false` | True/Osculating Black Moon Lilith |
| `part_of_fortune` | `false` | ASC + Moon − Sun. Requires location |

### `output.meta`

| Field | Default | Description |
|---|---|---|
| `api_usage` | `true` | Include Google API usage statistics |
| `from_cache` | `true` | Include cache status flag |

---

## Rate limits

Rate limits are applied per API key and reset on a rolling basis.

| Class | Per minute | Per hour | Per day |
|---|---|---|---|
| Domain key | 20 | 200 | 1,000 |
| Wildcard key (`*`) | 5 | 30 | 100 |

When a limit is exceeded the API returns `429 Too Many Requests`:

```json
{
  "error": "Rate limit exceeded",
  "status": 429
}
```

Do not retry immediately. Wait for the relevant window to reset. If you need higher limits for a production application, contact the administrator.

---

## Account registration and authentication

#### `POST /register`

Register for an account. Who can use it depends on the server's `ALLOW_REGISTRATION` setting:

| `ALLOW_REGISTRATION` | Who can register |
|---|---|
| `true` (default) | Anyone. No authentication required |
| `apps` | Only connected apps: the request needs the `X-API-Key` of a site's domain key. The web app's **Create an account** link goes away |
| `false` | Nobody. Administrators can still invite people, with **New key** on the Keys page |

Otherwise the answer is `403`. Existing accounts aren't affected, and a sign-up that has already had its email can still be finished.

| Field | Type | Required | Description |
|---|---|---|---|
| `name` | string | Yes | Your name |
| `email` | string | Yes | Email address — verification link sent here |

```bash
curl -X POST https://api.yourdomain.com/register \
  -H "Content-Type: application/json" \
  -d '{"name": "Jane Smith", "email": "jane@example.com"}'
```

```json
{
  "message": "Verification email sent. Click the link in the email to verify your address.",
  "email": "jane@example.com"
}
```

The registration flow:

1. A verification email is sent to the supplied address.
2. Clicking the link renders a portal page confirming success.
3. A second email is sent with a link to set a password.
4. Once the password is set, the account is active and the API key is emailed once.

An app with its own sign-up pages can send `links` and finish with `POST /register/complete` instead: see **Sign-up from your own app** below.

---

#### `GET /register/verify?t=<token>`

Verify an email address. Intended to be called by the portal's `verify.php` page, which renders the result.

---

### Sign-up from your own app

An app such as AstrologyStudio can keep people on its own pages for sign-up, password resets
and (if the admin allows it) the emails themselves. Everything below is optional: without it,
the portal flow above works exactly as before.

**1. Link origins (domain keys only).** A domain key lists the web addresses (origins) of its
own site, which sign-up emails may link to:

```bash
curl -X PUT https://api.yourdomain.com/keys/self/link-origins \
  -H "X-API-Key: eph_domain_key" -H "Content-Type: application/json" \
  -d '{"origins": ["https://astro.example.com"]}'
```

Each origin must be the key's own domain or a subdomain of it, over `https` (plain `http` only
for `localhost`), with no path: at most 10. `GET /keys/self/link-origins` shows them, with the
key's `email_delivery` setting. A user key gets `403`. Admins can use
`GET`/`PUT /admin/keys/{id}/link-origins` or `key_manager.py link-origins`.

**2. Links on `/register` and `/password/forgot`.** Send the domain key as `X-API-Key` and
`links`, URL templates with one `{token}` in the path or query:

```json
{
  "name": "Jane Smith",
  "email": "jane@example.com",
  "links": {
    "verify": "https://astro.example.com/auth/verify?t={token}",
    "set_password": "https://astro.example.com/auth/set-password?t={token}"
  }
}
```

| Problem | Response |
|---|---|
| `links` with no key | `401` `{"error": "link-needs-domain-key"}` |
| `links` with a user key | `403` `{"error": "link-needs-domain-key"}` |
| A link to an origin the key hasn't registered | `422` `{"error": "link-not-allowed", "origin": "…"}`, and no email is sent |
| No `{token}`, or `{token}` elsewhere | `400` |

The check exists because `/register` and `/password/forgot` need no key: without it, anyone
could send someone else's reset link to a site of their own. An account registered with a
domain key **belongs** to that key (its home), which matters for step 4.

#### `POST /register/complete`

Finish a registration in one step, from the `verify` link's token: verify the address, activate
the account and set its password. No authentication required.

| Field | Type | Required | Description |
|---|---|---|---|
| `token` | string | Yes | The token from the verification link |
| `password` | string | Yes | 8–200 characters |

Answers like a completed login (identity fields and `api_key`), so the app can keep the key. The
activation email with the key is still sent, unless the app delivers this account's emails.
A used or expired token gets `400`, and an account that's already set up gets `409`.

**3. Replacing a key without emailing it.** `POST /me/rotate` takes an optional body
`{"email_key": false}`: the new key is returned as before, but the email is a notice without
it (template `key-rotated-notice`).

**4. The app sending the emails (admin's permission).** An admin allows a domain key with
`PUT /admin/keys/{id}/email-delivery {"allowed": true}` (or
`key_manager.py email-delivery --identifier example.com --allow`). The key then switches it on
with `PUT /keys/self/email-delivery {"mode": "self"}` (`"ephemeral"` switches it off). From then
on, for **accounts that belong to that key only**, and only when the request carries that key,
ephemeralREST sends nothing and adds a `deliver` object for the app to send instead:

| Endpoint | `deliver` |
|---|---|
| `POST /register` | `{"kind": "verify", "token": "…", "expires_at": "…"}` |
| `GET /register/verify` | `{"kind": "set_password", "token": "…", "expires_at": "…"}` |
| `POST /register/complete` | `{"kind": "welcome"}` |
| `POST /login` (code needed) | `{"kind": "login_code", "code": "123456", "expires_at": "…"}` |
| `POST /password/forgot` | `{"kind": "password_reset", "token": "…", "expires_at": "…"}` |
| `POST /me/rotate` with `X-Site-Key: <domain key>` | `{"kind": "key_replaced"}` |

Any other account (made on the portal, through another site, or with no site) keeps getting
ephemeralREST's own emails, and no site ever sees its codes or tokens: anyone holding those
could take the account over. Removing the admin's permission puts ephemeralREST back in charge
at once. An admin can move an account to a site with `PUT /admin/keys/{id}/home
{"home_key_id": 12}` or `key_manager.py set-home`.

`GET /features`, with the domain key, tells apps what's supported (`registration`).

---

#### `GET /setup/status`

Check whether first-run setup is required. No authentication.

```bash
curl https://api.yourdomain.com/setup/status
```

```json
{ "setup_required": true }
```

---

#### `POST /setup`

Create the initial administrator account. Only works when the database is empty. Returns `403` once any key exists.

| Field | Type | Required | Description |
|---|---|---|---|
| `name` | string | Yes | Administrator name |
| `email` | string | Yes | Login email address |
| `password` | string | Yes | Password (minimum 8 characters) |

```json
{
  "message": "Setup complete. Administrator account created.",
  "id": 1,
  "name": "Admin",
  "identifier": "admin@example.com",
  "admin": true,
  "api_key": "eph_..."
}
```

The `api_key` is shown once only. Save it.

---

#### `POST /login`

Authenticate with email and password. No authentication required.

| Field | Type | Required | Description |
|---|---|---|---|
| `email` | string | Yes | Registered email address |
| `password` | string | Yes | Account password |
| `device_token` | string | No | Trusted-device token (skips 2FA if valid) |

Three possible response shapes:

```json
{ "must_change_password": true, "email": "..." }
```

```json
{ "2fa_required": true, "email": "..." }
```

```json
{ "id": 1, "name": "...", "identifier": "...", "admin": false, "api_key": "eph_..." }
```

---

#### `POST /login/2fa`

Complete login by verifying a 2FA code.

| Field | Type | Required | Description |
|---|---|---|---|
| `email` | string | Yes | Email address |
| `code` | string | Yes | 6-digit code from email |
| `remember_device` | boolean | No | Issue a trusted-device token |

On success returns identity + `api_key`, and optionally `device_token` + `device_token_expires_days`.

---

#### `POST /password/forgot`

Request a password reset email. No authentication required. Always returns the same message to prevent account enumeration.

| Field | Type | Required |
|---|---|---|
| `email` | string | Yes |

---

#### `POST /password/set`

Set or change a password. Supply either `token` (from email) or `email` + `current_password`.

| Field | Type | Required | Description |
|---|---|---|---|
| `token` | string | One of | Token from set-password email |
| `email` | string | One of | Email address (with current_password) |
| `current_password` | string | One of | Current password (with email) |
| `new_password` | string | Yes | New password (min 8 chars) |

---

## Web app endpoints

These are used by the built-in web app. They are listed for completeness; API clients use
`X-API-Key` instead.

| Method | Endpoint | What it does |
|--------|----------|--------------|
| GET | `/auth/status` | Whether the server needs setting up, who is signed in, public settings |
| POST | `/auth/setup` | First run: create the administrator, sign in, and return their API key once |
| POST | `/auth/login` | `{email, password}` → signed in, or `{"2fa_required": true}`, or `{"must_change_password": true}` |
| POST | `/auth/login/2fa` | `{email, code, remember_device}` → signed in |
| POST | `/auth/logout` | `{forget_device: true}` also forgets this browser's trusted device |

Signing in sets an httpOnly session cookie. A signed-in browser can call any endpoint that
takes `X-API-Key`; requests that change something must also send the session's
`X-CSRF-Token` (returned in `session.csrf_token`). The cookie is ignored on requests from
another origin, and the browser never receives the API key.
| GET, PUT, PATCH, DELETE | `/me/look` | How you like the web app to look: `mode`, `light`, `dark`, `accent` and `buttons`. `null` is the standard look |

Administrator-only tools used by the web app:

| Method | Endpoint | What it does |
|--------|----------|--------------|
| GET | `/admin/settings` | The server's configuration, read-only |
| GET | `/admin/federation-test/services` | Federated services that can be tested (registered services with an address, and JSON test files in `FEDERATION_CONFIG_DIR`) |
| POST | `/admin/federation-test/send` | `{service, method, path, query, body}` — sends the request from the server with your own key |

---

## Sites (administrators)

A **site** is an app that uses ephemeralREST through a domain key — a hosted AstrologyStudio
site, say. Everything here is for administrators, through the web app (Sites) or with an
administrator's key.

| Method | Endpoint | What it does |
|--------|----------|--------------|
| GET | `/admin/sites` | Every site: domain, name, status, accounts made through it, email delivery, rate limits; and `defaults` |
| POST | `/admin/sites` | `{domain, name?, origins?}` — a new site: its domain key (in `api_key`, **shown once**), its sign-up addresses (`https://<domain>` unless given), and the defaults below. 409 if the domain has a key already |
| GET | `/admin/sites/<id>` | One site, with `account_list` (accounts made through it) and `activity` (its last 20 admin changes) |
| PUT | `/admin/sites/<id>` | Any of `name`, `origins`, `email_delivery_allowed`, `rate_per_minute`, `rate_per_hour`, `rate_per_day` (null: the class default), `active` (false suspends it: its key stops working) |
| POST | `/admin/sites/<id>/rotate` | A new key for the site, shown once; the old one stops working at once |
| DELETE | `/admin/sites/<id>` | Remove the site. Its accounts belong to no site (they keep their keys, and get ephemeralREST's own emails) |
| GET / PUT | `/admin/site-defaults` | What a new site starts with: `email_delivery_allowed` and the three rate limits |
| GET | `/admin/audit?before=` | What administrators changed, newest first, 50 at a time (`next` is the `before` for the next page) |

To move an account from one site to another, use `PUT /admin/keys/<id>/home`.

**The audit log** records every change made under `/admin` — not reads — with who made it, their
address, what it was about and the request (with passwords, keys, tokens and codes taken out).

**The admin address.** With `ADMIN_URL` set (the installer's `--admin-domain` sets it), every
endpoint under `/admin` answers only at that address. At any other address it's a 404, as if it
weren't there, and the web app shows administrators their own account there, with a link to the
admin address. Without `ADMIN_URL`, administration answers at any address, as before.

---

## Endpoint quick reference

### Public endpoints (no `X-API-Key` required)

| Method | Endpoint | Description |
|---|---|---|
| `GET` | `/ping` | Availability check |
| `GET` | `/setup/status` | Whether first-run setup is needed |
| `POST` | `/setup` | Create first admin account (empty DB only) |
| `POST` | `/register` | Register for an account |
| `GET` | `/register/verify?t=` | Verify email address |
| `POST` | `/login` | Authenticate with email + password |
| `POST` | `/login/2fa` | Complete login with 2FA code |
| `POST` | `/password/forgot` | Request a password reset email |
| `POST` | `/password/set` | Set or change a password |
| `POST` | `/register/complete` | Verify and set the password in one step (apps with their own sign-up) |
| `GET` | `/autocomplete?q=` | Location autocomplete |
| `GET` | `/chart/<id>` | Retrieve a chart (public sharing) |
| `GET` | `/views?v=<uuid>` | Retrieve a saved view |

### Authenticated endpoints (`X-API-Key` required)

| Method | Endpoint | Description |
|---|---|---|
| `GET` | `/health` | Whether the server is online |
| `GET` | `/features` | What the server supports (needs a key) |
| `GET` | `/cache/stats` | Cache statistics |
| `POST` | `/cache/cleanup` | Evict stale cache entries |
| `POST` | `/locations/resolve` | Resolve place to coordinates |
| `POST` | `/calculate` | Calculate a chart |
| `POST` | `/chart/<id>/progressions` | Secondary progressions |
| `POST` | `/chart/<id>/solar-arc` | Solar arc directions |
| `POST` | `/chart/<id>/solar-return` | Solar return |
| `POST` | `/chart/<id>/lunar-return` | Lunar return |
| `GET` | `/chart/<id>/derived` | List derived charts |
| `GET` | `/derived/<id>` | Retrieve derived chart |
| `DELETE` | `/derived/<id>` | Delete derived chart |
| `POST` | `/ephemeris` | Monthly ephemeris |
| `POST` | `/apsides` | Apside positions in a date range |
| `POST` | `/apsides/next` | Next apside events from a date |
| `POST` | `/lunations` | Lunation events |
| `POST` | `/eclipses` | Solar and lunar eclipses |
| `POST` | `/views` | Save a new view |
| `PUT` | `/views/<id>` | Update an existing view |
| `GET` | `/archive` | Search the chart archive |
| `GET` | `/archive/<chart_id>` | Retrieve an archive entry |
| `GET` | `/me` | Your account identity and settings |
| `GET` | `/me/output` | Your output configuration |
| `POST` | `/me/output` | Update your output configuration |
| `POST` | `/me/rotate` | Rotate your API key |
| `POST` | `/me/forget-device` | Revoke a trusted-device token |
| `GET` | `/keys/self/link-origins` | A domain key's link origins and email delivery |
| `PUT` | `/keys/self/link-origins` | Replace a domain key's link origins |
| `GET` | `/keys/self/email-delivery` | Whether the key's app sends its accounts' emails |
| `PUT` | `/keys/self/email-delivery` | Switch that on (`self`) or off (`ephemeral`) |
| `GET` | `/account/store` | Your account store namespaces, usage and limits |
| `GET` | `/account/store/<ns>` | Change feed / listing for a namespace |
| `GET` | `/account/store/<ns>/<key>` | Read a stored document |
| `PUT` | `/account/store/<ns>/<key>` | Create or replace a stored document |
| `DELETE` | `/account/store/<ns>/<key>` | Delete a stored document |

### Admin endpoints (admin key required)

| Method | Endpoint | Description |
|---|---|---|
| `GET` | `/admin/keys` | List all keys |
| `POST` | `/admin/keys` | Invite someone: `{"name": "...", "email": "..."}`. They're emailed a link, then confirm their address, choose a password and get their key. Works whatever `ALLOW_REGISTRATION` says |
| `POST` | `/admin/keys/<id>/invite` | Send the invitation again. The earlier link stops working |
| `GET` | `/admin/keys/<id>` | Key detail |
| `DELETE` | `/admin/keys/<id>` | Delete a key |
| `POST` | `/admin/keys/<id>/disable` | Disable a key |
| `POST` | `/admin/keys/<id>/enable` | Enable a key |
| `POST` | `/admin/keys/<id>/rotate` | Rotate a key |
| `POST` | `/admin/keys/<id>/limits` | Set per-key rate limits |
| `GET` | `/admin/keys/<id>/link-origins` | A domain key's link origins |
| `PUT` | `/admin/keys/<id>/link-origins` | Replace a domain key's link origins |
| `PUT` | `/admin/keys/<id>/email-delivery` | Allow a domain key's app to send its accounts' emails |
| `PUT` | `/admin/keys/<id>/home` | Set which domain key an account belongs to |
| `GET` | `/admin/keys/<id>/output` | Key output config |
| `POST` | `/admin/keys/<id>/output` | Update key output config |
| `POST` | `/admin/keys/<id>/set-admin` | Grant or revoke admin flag |
| `POST` | `/admin/keys/<id>/force-password-reset` | Force password reset + email user |
| `GET` | `/admin/class-limits` | Default rate limits |
| `POST` | `/admin/class-limits` | Update default rate limits |
| `GET` | `/admin/smtp` | SMTP configuration |
| `POST` | `/admin/smtp` | Update SMTP configuration |
| `DELETE` | `/admin/smtp` | Clear SMTP configuration |
| `POST` | `/admin/smtp/test` | Send test email |
| `GET` | `/admin/portal-settings` | Portal settings |
| `POST` | `/admin/portal-settings` | Update portal settings |
| `DELETE` | `/admin/portal-settings/<key>` | Reset a setting to default |
| `GET` | `/admin/email-look` | The header image, look and footer most emails have; `same` is false if some emails have their own |
| `POST` | `/admin/email-look` | Set any of these for every email at once: `bg_color`, `panel_color`, `text_color` (`#rrggbb`), `content_width`, `header_align`, `footer_text`, and `header` (`{"image": base64 PNG, JPEG or GIF up to 1 MB, "width": pixels}`, or `null` to remove it) |
| `GET` | `/admin/email-templates/<name>` | Get an email template |
| `POST` | `/admin/email-templates/<name>` | Update an email template |
| `POST` | `/admin/email-templates/<name>/reset` | Reset template to default |
| `GET` | `/admin/sites` | Every site (domain key) |
| `POST` | `/admin/sites` | A new site and its key (shown once) |
| `GET` | `/admin/sites/<id>` | One site, its accounts and recent changes |
| `PUT` | `/admin/sites/<id>` | Change a site (addresses, email delivery, limits, suspend) |
| `POST` | `/admin/sites/<id>/rotate` | A new key for a site |
| `DELETE` | `/admin/sites/<id>` | Remove a site |
| `GET` / `PUT` | `/admin/site-defaults` | What new sites start with |
| `GET` | `/admin/audit` | What administrators changed |
| `GET` | `/views?v=` | No | Retrieve a view by UUID |
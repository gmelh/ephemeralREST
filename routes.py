################################################################################
#                                                                              #
#  ephemeralREST — Swiss Ephemeris REST API                                   #
#  Copyright (C) 2026  ephemeralREST contributors                             #
#                                                                              #
#  This program is free software: you can redistribute it and/or modify       #
#  it under the terms of the GNU Affero General Public License as published   #
#  by the Free Software Foundation, either version 3 of the License, or       #
#  (at your option) any later version.                                         #
#                                                                              #
#  This program is distributed in the hope that it will be useful,            #
#  but WITHOUT ANY WARRANTY; without even the implied warranty of             #
#  MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the              #
#  GNU Affero General Public License for more details.                         #
#                                                                              #
#  You should have received a copy of the GNU Affero General Public License   #
#  along with this program.  If not, see <https://www.gnu.org/licenses/>.    #
#                                                                              #
#  ADDITIONAL NOTICE — Swiss Ephemeris dependency:                             #
#  This software uses the Swiss Ephemeris library developed by                #
#  Astrodienst AG, Zurich, Switzerland. The Swiss Ephemeris is licensed       #
#  under the GNU Affero General Public License (AGPL) v3. Use of this        #
#  software therefore requires compliance with the AGPL v3, which includes    #
#  the obligation to make source code available to users who interact with    #
#  this software over a network.                                              #
#  See https://www.astro.com/swisseph/ for full details.                      #
#                                                                              #
################################################################################
################################################################################
# routes.py                                                                   #
################################################################################

"""
API routes for ephemeralREST
Defines all endpoints and their handlers
"""
import base64
import logging
import re
import pytz
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo
from flask import Blueprint, request, jsonify, g
from validators import validate_request, CalculateSchema, AutocompleteSchema, ProgressionSchema, SolarReturnSchema, LunarReturnSchema, ApsideSchema, LunationSchema, NextApsideSchema, EphemerisSchema, EclipseSchema, RegisterSchema, InviteSchema, AdminReviewSchema, SaveViewSchema, LoginSchema, Login2FASchema, SetPasswordSchema, SetupSchema, AccountChartSchema, RegisterCompleteSchema, LinkOriginsSchema, EmailDeliverySchema, AdminEmailDeliverySchema, AccountHomeSchema
from output_config import OutputConfig
from config import Config
from email_service import EmailService
import secrets as _secrets
from version import __version__

logger = logging.getLogger(__name__)


def _error(message: str, status: int):
    """Return a consistent error response including the HTTP status code."""
    return jsonify({'error': message, 'status': status}), status

def _current_key_id():
    """The authenticated caller's api_keys.id as an int, or None when there
    isn't a real key behind the request. g.user['id'] is always a string
    (users.py's _build_user_dict does str(key_record['id'])), and is the
    literal 'guest' for a debug-mode session with no API key."""
    try:
        return int(g.user['id'])
    except (TypeError, ValueError, KeyError, AttributeError):
        return None


# Create blueprint
api = Blueprint('api', __name__)

# These will be injected by the app factory
db_manager        = None
geocoding_service = None
astronomy_service = None
usage_tracker     = None
auth_manager      = None


def init_routes(db, geo_service, astro_service, usage_track, auth_mgr):
    """Initialize route dependencies"""
    global db_manager, geocoding_service, astronomy_service, usage_tracker, auth_manager
    db_manager        = db
    geocoding_service = geo_service
    astronomy_service = astro_service
    usage_tracker     = usage_track
    auth_manager      = auth_mgr


def _restore_chart_from_archive(chart_id: str) -> bool:
    """
    Rebuild a chart that expired from the cache, under its ORIGINAL id, from
    chart_archive. Returns True if the chart exists again afterwards.

    The archive holds a chart's inputs (name, moment, place), not its
    results, so this recalculates. It uses the chart's most recent
    recalculation if it has one, so a correction made after the first
    calculation (e.g. a birth time that later became known) isn't undone.
    Two things the archive never recorded are filled with server defaults:
    the house system and the output configuration (which bodies are
    included) — they belong to whoever calculated the chart, and aren't
    something the person asking for it now should silently decide.

    Never raises. Two different kinds of False:
      - the chart was never archived: it genuinely doesn't exist, and the
        caller's 404 is final;
      - it IS archived but rebuilding it failed just now (geocoder down,
        calculation error, storage error): that's temporary. g.chart_restore_
        failed is set so _chart_missing() answers 503 rather than 404 —
        clients such as MindForce's Sync remove an account's reference to a
        chart on a definitive 404, and must never mistake a hiccup for that.
    """
    try:
        inputs = db_manager.get_archive_inputs(chart_id)
        if not inputs:
            return False

        location_info, error = geocoding_service.geocode_location(inputs['location'])
        if error:
            logger.warning(f"Restore of {chart_id} failed — could not geocode '{inputs['location']}': {error}")
            g.chart_restore_failed = True
            return False

        dt_utc = _parse_datetime(inputs['datetime_utc'])
        if dt_utc is None:
            logger.warning(f"Restore of {chart_id} failed — unreadable archived datetime '{inputs['datetime_utc']}'")
            g.chart_restore_failed = True
            return False

        output_cfg   = OutputConfig.merge({})
        house_system = output_cfg.get('default_house_system')
        result, error = astronomy_service.calculate_planetary_positions(
            dt_utc,
            location_info['latitude'],
            location_info['longitude'],
            house_system=house_system,
            output_config=output_cfg,
        )
        if error:
            logger.warning(f"Restore of {chart_id} failed — calculation error: {error}")
            g.chart_restore_failed = True
            return False

        restored = db_manager.restore_chart(
            chart_id       = chart_id,
            chart_name     = inputs['chart_name'],
            datetime_utc   = inputs['datetime_utc'],
            datetime_local = inputs['datetime_local'],
            location_id    = location_info['id'],
            chart_data     = result,
            house_system   = house_system,
            created_at     = inputs['first_calculated_at'],
        )
        if restored:
            g.chart_restored = True
            logger.info(f"Restored expired chart {chart_id} from archive (inputs from {inputs['source']})")
        else:
            g.chart_restore_failed = True
        return restored

    except Exception as e:
        logger.error(f"Restore of {chart_id} from archive failed: {e}", exc_info=True)
        g.chart_restore_failed = True
        return False


def _refresh_old_progressed(derived: dict, chart_data: dict) -> dict:
    """
    Progressions and solar arcs saved before the current PROGRESSION_METHOD were calculated
    wrongly: first for the target date itself (natal JD plus calendar days), then with progressed
    angles and cusps cast for the sidereal time at the progressed moment (and solar arc cusps
    that were those same progressed cusps). Recalculate one of those when it's read, from its
    natal chart and target date, and save it in place. The location it recorded is used for its
    ASC and MC; the oldest didn't record one, so for those it's the natal location.
    """
    chart_type = derived.get('chart_type')
    if chart_type not in ('secondary_progression', 'solar_arc'):
        return chart_data
    if chart_data.get('progression_method') == astronomy_service.PROGRESSION_METHOD:
        return chart_data
    try:
        natal_chart = _get_chart_or_restore(derived['chart_id'])
        if not natal_chart:
            return chart_data
        natal_dt_utc = datetime.fromisoformat(natal_chart['datetime_utc']).replace(tzinfo=None)
        target       = datetime.fromisoformat(str(derived['reference_date'])[:10])
        house_system = (chart_data.get('house_cusps') or {}).get('system')
        # The location it was cast for, where it was recorded; else the natal one
        location     = chart_data.get('observer') or natal_chart.get('location') or {}
        obs_lat      = location.get('latitude')
        obs_lon      = location.get('longitude')
        output_cfg   = OutputConfig.merge(getattr(g, 'user', {}).get('output', {}))
        natal_positions = natal_chart['chart_data'].get('planetary_positions', {})
        if chart_type == 'secondary_progression':
            result, error = astronomy_service.calculate_secondary_progressions(
                natal_dt_utc, target, obs_lat, obs_lon, house_system=house_system, output_config=output_cfg,
                angle_method=chart_data.get('angle_method'))
        else:
            result, error = astronomy_service.calculate_solar_arc_directions(
                natal_positions, natal_dt_utc, target, obs_lat, obs_lon,
                house_system=house_system, output_config=output_cfg)
        if error or not result:
            logger.warning(f"Couldn't recalculate derived chart {derived.get('id')}: {error}")
            return chart_data
        positions = result.get('planetary_positions', {})
        for frame in ('geocentric', 'heliocentric'):
            if positions.get(frame):
                positions[frame] = _filter_to_natal_bodies(positions[frame], natal_positions.get(frame, {}))
        db_manager.save_derived_chart(
            chart_id=derived['chart_id'],
            chart_type=chart_type,
            reference_date=str(derived['reference_date'])[:10],
            chart_data=result,
            chart_name=derived.get('chart_name') or 'Untitled',
            secondary_chart_id=derived.get('secondary_chart_id'),
        )
        logger.info(f"Recalculated derived chart {derived.get('id')} ({chart_type}) day for a year")
        return result
    except Exception as e:
        logger.warning(f"Couldn't recalculate derived chart {derived.get('id')}: {e}")
        return chart_data


def _stored_ayanamsa(stored: dict, datetime_utc=None):
    """
    The ayanamsas for a stored chart or derived chart. Charts calculated since they were
    added carry them; for older ones they're worked out from the chart's own moment: the
    progressed moment for progressions, the natal moment for solar arc directions (natal
    positions plus the arc), the return moment for returns, else the chart's datetime.
    """
    if stored.get('ayanamsa'):
        return stored['ayanamsa']
    try:
        method = stored.get('method')
        if method == 'solar_arc_directions' and stored.get('natal_jd'):
            return astronomy_service.ayanamsas(stored['natal_jd'])
        for key in ('progressed_jd', 'return_jd'):
            if stored.get(key):
                return astronomy_service.ayanamsas(stored[key])
        if datetime_utc:
            dt = _parse_datetime(str(datetime_utc))
            if dt is not None:
                if dt.tzinfo is not None:
                    dt = dt.astimezone(pytz.UTC).replace(tzinfo=None)
                return astronomy_service.ayanamsas_at(dt)
    except Exception as e:
        logger.warning(f"Couldn't work out the ayanamsas for a stored chart: {e}")
    return None


def _get_chart_or_restore(chart_id: str):
    """
    db_manager.get_chart_by_id, falling back to the archive on a miss. Every
    route that looks a chart up by an id someone else holds (a share link, an
    account's manifest) goes through this, so an id keeps working after its
    chart expires from the cache instead of the chart quietly becoming a 404.
    """
    chart = db_manager.get_chart_by_id(chart_id)
    if chart:
        return chart
    if _restore_chart_from_archive(chart_id):
        return db_manager.get_chart_by_id(chart_id)
    return None


def _chart_missing(chart_id: str):
    """
    The response for a chart lookup that came back empty: 404 when the chart
    doesn't exist (never archived), 503 when it's archived but couldn't be
    rebuilt right now. The distinction matters — see _restore_chart_from_
    archive. Use it wherever _get_chart_or_restore returns None.
    """
    if getattr(g, 'chart_restore_failed', False):
        return _error(
            f'Chart {chart_id} is archived but could not be restored right now — try again shortly',
            503,
        )
    return _error(f'Chart {chart_id} not found', 404)


@api.route('/autocomplete', methods=['GET'])
@validate_request(AutocompleteSchema)
def autocomplete(validated_data):
    """Autocomplete endpoint for location search"""
    query = validated_data['q']

    if len(query) < 2:
        return jsonify({'predictions': []})

    # Usage tracking only applies when Google is the geocoding backend.
    # In cities5000 mode autocomplete is fully offline — no counter needed.
    if geocoding_service.use_google:
        if not usage_tracker.check_and_increment():
            stats = usage_tracker.get_usage_stats()
            return jsonify({
                'error': 'Google API usage limit exceeded for this month',
                'usage_stats': stats
            }), 429

    result = geocoding_service.autocomplete(query)
    return jsonify(result)


@api.route('/calculate', methods=['POST'])
@validate_request(CalculateSchema)
def calculate(validated_data):
    """
    Main calculation endpoint.

    Output priority (lowest → highest):
        1. OutputConfig server defaults  (output_config.py)
        2. User output config            (users.py per-user output block)
        3. Per-request output overrides  (request body 'output' field)
    """
    try:
        chart_name       = validated_data['chart_name']
        datetime_str     = validated_data['datetime']
        location         = validated_data['location']
        house_system      = validated_data.get('house_system')
        request_overrides = validated_data.get('output') or {}
        recalc            = validated_data.get('recalc', False)
        recalc_chart_id   = validated_data.get('chart_id')

        # Validate recalc request
        if recalc and not recalc_chart_id:
            return _error('chart_id is required when recalc is true', 400)

        if recalc and recalc_chart_id:
            existing = _get_chart_or_restore(recalc_chart_id)
            if not existing:
                return _chart_missing(recalc_chart_id)

        # Get the authenticated user's output config
        user = getattr(g, 'user', {})
        user_output = user.get('output', {})

        # Build merged config: server defaults → user config → request overrides
        output_cfg = OutputConfig.merge(user_output)       # server + user
        output_cfg = OutputConfig.merge_onto(output_cfg, request_overrides)  # + request

        # House system: request param → user default → server default
        if house_system is None:
            house_system = output_cfg.get('default_house_system')

        # Parse datetime
        dt = _parse_datetime(datetime_str)
        if dt is None:
            return jsonify({
                'error': 'Invalid datetime format. Use ISO format or YYYY-MM-DD HH:MM:SS'
            }), 400

        # Geocode location
        location_info, error = geocoding_service.geocode_location(location)
        if error:
            return _error(error, 400)

        # Convert to UTC
        dt_utc, dt_local, time_note = _convert_to_utc(
            dt, location_info['timezone'], location_info.get('longitude'))
        location_info['time_note'] = time_note

        # Compute DST for the chart's actual datetime using pytz.
        # This is always correct regardless of when the location was cached —
        # Google's cached DST value reflects now, not the chart's datetime.
        import pytz as _pytz
        _tz        = _pytz.timezone(location_info['timezone'])
        _dst_delta = dt_local.dst()
        _utc_delta = dt_local.utcoffset()
        dst_seconds = int(_dst_delta.total_seconds()) if _dst_delta else 0
        utc_seconds = int(_utc_delta.total_seconds()) if _utc_delta else 0
        location_info['dst_offset_seconds'] = dst_seconds
        location_info['utc_offset_seconds'] = utc_seconds
        location_info['daylight_saving']    = dst_seconds != 0

        logger.info(
            f"[{user.get('name', 'unknown')}] Calculating for {dt_utc} "
            f"at {location_info['id']} (house_system={house_system or 'none'})"
        )

        # Calculate positions
        result, error = astronomy_service.calculate_planetary_positions(
            dt_utc,
            location_info['latitude'],
            location_info['longitude'],
            house_system=house_system,
            output_config=output_cfg
        )

        if error:
            return _error(error, 500)

        # Save chart — recalc updates the existing record in place by UUID,
        # normal save uses hash-based upsert (may create a new record)
        if recalc and recalc_chart_id:
            db_manager.update_chart_data_by_id(
                recalc_chart_id, result, dt_utc, dt_local
            )
            chart_id    = recalc_chart_id
            recalc_note = validated_data.get('recalc_note')
            db_manager.record_recalculation(
                chart_id       = chart_id,
                chart_name     = chart_name,
                datetime_utc   = dt_utc.isoformat(),
                datetime_local = dt_local.isoformat(),
                location       = location_info['formatted_address'],
                note           = recalc_note,
            )
            logger.info(
                f"[{user.get('name', 'unknown')}] Recalculated chart {chart_id}"
                + (f" — note: {recalc_note}" if recalc_note else "")
            )
        else:
            chart_id = db_manager.save_chart_to_cache(
                dt_utc, dt_local, location_info['id'], result, chart_name,
                house_system=house_system
            )
            # Archive every new chart permanently — survives cache cleanup
            db_manager.archive_chart(
                chart_id       = chart_id,
                chart_name     = chart_name,
                datetime_utc   = dt_utc.isoformat(),
                datetime_local = dt_local.isoformat(),
                location       = location_info['formatted_address'],
                key_id         = _current_key_id(),
            )

        # Build response
        response = {
            'chart_id':       chart_id,
            'chart_name':     chart_name,
            'recalculated':   recalc,
            'datetime_utc':   dt_utc.isoformat(),
            'datetime_local': dt_local.isoformat(),
            'location':       {k: v for k, v in location_info.items() if k != 'id'},
            'house_cusps':    result.get('house_cusps'),
        }

        response['planetary_positions'] = result.get('planetary_positions')
        response['ayanamsa']            = result.get('ayanamsa')

        meta = output_cfg.get('meta', {})
        if meta.get('from_cache', True):
            response['from_cache'] = False
        if meta.get('api_usage', True):
            response['api_usage'] = usage_tracker.get_usage_stats()

        return jsonify(response)

    except Exception as e:
        logger.error(f"Calculation error: {str(e)}", exc_info=True)
        return _error(f'Calculation failed: {str(e)}', 500)


@api.route('/chart/<chart_id>', methods=['GET'])
def get_chart(chart_id):
    """Get a chart by its ID. A chart that has expired from the cache is
    rebuilt from the permanent archive under the same id (see
    _restore_chart_from_archive)."""
    try:
        chart_data = _get_chart_or_restore(chart_id)
        if not chart_data:
            return _chart_missing(chart_id)

        stored   = chart_data['chart_data']
        restored = getattr(g, 'chart_restored', False)

        response = {
            'chart_id':            chart_data['id'],
            'chart_name':          chart_data.get('chart_name', 'Untitled Chart'),
            'datetime_utc':        chart_data['datetime_utc'],
            'datetime_local':      chart_data['datetime_local'],
            'location':            chart_data['location'],
            'planetary_positions': stored.get('planetary_positions'),
            'house_cusps':         stored.get('house_cusps'),
            'ayanamsa':            _stored_ayanamsa(stored, chart_data['datetime_utc']),
            'access_count':        chart_data['access_count'],
            'from_cache':          not restored,
        }
        if restored:
            response['restored_from_archive'] = True
        return jsonify(response)

    except Exception as e:
        logger.error(f"Chart retrieval error: {str(e)}", exc_info=True)
        return _error(f'Chart retrieval failed: {str(e)}', 500)


@api.route('/cache/stats', methods=['GET'])
def cache_stats():
    """Get cache statistics"""
    try:
        stats = db_manager.get_cache_stats()
        return jsonify({
            'cache_statistics': stats,
            'api_usage': usage_tracker.get_usage_stats()
        })
    except Exception as e:
        logger.error(f"Cache stats error: {str(e)}", exc_info=True)
        return _error(f'Cache stats failed: {str(e)}', 500)


@api.route('/cache/cleanup', methods=['POST'])
def cache_cleanup():
    """Cleanup old cache entries (admin endpoint).

    The threshold defaults to CACHE_EXPIRY_DAYS (3 years unless overridden)
    and can be raised through the request body but not lowered below it —
    this route is reachable with any valid API key, so without a floor a
    single request with days=0 would purge every account's cached charts.
    Shorter retention, if ever wanted, is an operator decision: set
    CACHE_EXPIRY_DAYS, or run cleanup.py --days N directly on the server."""
    try:
        body = request.get_json(silent=True) or {}
        try:
            requested = int(body.get('days', Config.CACHE_EXPIRY_DAYS))
        except (TypeError, ValueError):
            return _error('days must be an integer', 400)
        days = max(requested, Config.CACHE_EXPIRY_DAYS)
        deleted_count = db_manager.cleanup_old_cache(days)
        return jsonify({
            'message':         'Cache cleanup completed',
            'entries_deleted': deleted_count,
            'days_threshold':  days
        })
    except Exception as e:
        logger.error(f"Cache cleanup error: {str(e)}", exc_info=True)
        return _error(f'Cache cleanup failed: {str(e)}', 500)


@api.route('/setup/status', methods=['GET'])
def setup_status():
    """
    Return whether the system needs initial setup.

    Public endpoint — safe to call before any keys exist.
    Response: { "setup_required": true|false }
    """
    return jsonify({'setup_required': db_manager.is_database_empty()})


@api.route('/setup', methods=['POST'])
@validate_request(SetupSchema)
def setup(validated_data):
    """
    First-run setup — create the initial administrator account.

    Only works when the database contains no API keys at all. Once any
    key exists this endpoint returns 403, permanently.

    Body: { "name": "...", "email": "...", "password": "..." }

    On success, the account is immediately active (no email verification
    required) with admin=True and must_change_password=False. The
    decrypted API key is returned once in the response so the portal
    can store it in the session — the user does not need to see or
    record it.
    """
    payload, status = _do_setup(
        validated_data['name'], validated_data['email'], validated_data['password'])
    return jsonify(payload), status


def _do_setup(name: str, email: str, password: str):
    """Create the first administrator. Returns (payload, status); the payload
    includes the plaintext API key on success."""
    from werkzeug.security import generate_password_hash
    from key_crypto import KeyCrypto
    from config import Config

    if not db_manager.is_database_empty():
        return {'error': 'Setup has already been completed', 'status': 403}, 403

    name     = name.strip()
    email    = email.strip().lower()

    crypto    = KeyCrypto(Config.SECRET_KEY)
    plaintext = KeyCrypto.generate_key()
    key_enc   = crypto.encrypt(plaintext)
    prefix    = crypto.prefix(plaintext)

    key_id = db_manager.create_api_key(
        name=name,
        identifier=email,
        key_enc=key_enc,
        key_prefix=prefix,
        admin=True,
        active=True,
    )

    db_manager.update_api_key(
        key_id,
        password_hash=generate_password_hash(password),
        must_change_password=0,
    )

    logger.info(f"Setup: initial admin account created for '{email}' (key_id={key_id})")

    return {
        'message':    'Setup complete. Administrator account created.',
        'id':         key_id,
        'name':       name,
        'identifier': email,
        'admin':      True,
        'api_key':    plaintext,
    }, 201


@api.route('/ping', methods=['GET'])
def ping():
    """Public availability check — no auth required."""
    return jsonify({'status': 'ok', 'version': __version__})


@api.route('/health', methods=['GET'])
def health():
    """Whether the server is online. Public, so it says nothing else: see /features."""
    return jsonify({'status': 'healthy'})


@api.route('/features', methods=['GET'])
def features():
    """
    What this server supports, for connected apps. Needs an API key.

    registration.open says whether an app with a domain key may sign people up;
    registration.public whether anyone may, without one.
    """
    from config import Config
    return jsonify({
        'version':                 __version__,
        'server_time':             datetime.now().isoformat(),
        'celestial_bodies':        list(astronomy_service.PLANETS.keys()),
        'supported_house_systems': list(astronomy_service.HOUSE_SYSTEMS.keys()),
        'ayanamsas':               list(astronomy_service.AYANAMSAS.keys()),
        # What apps with their own sign-up pages can rely on (see "App links").
        'registration': {
            'open':           Config.REGISTRATION != 'closed',
            'public':         Config.REGISTRATION == 'open',
            'app_links':      True,
            'complete':       True,
            'email_delivery': True,
        },
    })


@api.route('/public-config', methods=['GET'])
def public_config():
    """
    Public, unauthenticated — the small set of portal config values needed
    before a visitor has ever logged in (site branding on pre-login pages,
    the trusted-device cookie duration set partway through the login flow
    itself), plus a couple of values the portal's read-only Settings page
    displays for transparency (portal_url, allow_admin_promotion — the
    latter so an admin can see the portal-side and API-side locks actually
    agree, since they're deliberately two separate config values, not one
    fetched value, given one's a UI affordance and the other's the real
    enforcement). None of this is sensitive — all of it either has no
    security implication (site name, portal URL) or is already visible in
    the portal's own rendered pages once loaded. Extend deliberately if a
    future page needs one more specific field, don't widen this into a
    general config dump.
    """
    import os
    from config import Config
    return jsonify({
        'site_name':             Config.SITE_NAME,
        'trusted_device_days':   Config.TRUSTED_DEVICE_DAYS,
        'portal_url':            Config.PUBLIC_URL or os.environ.get('PORTAL_URL', ''),
        'public_url':            Config.PUBLIC_URL,
        'version':               __version__,
        'allow_admin_promotion': Config.ALLOW_ADMIN_PROMOTION,
    })





@api.route('/chart/<chart_id>/progressions', methods=['POST'])
@validate_request(ProgressionSchema)
def secondary_progressions(validated_data, chart_id):
    """
    Calculate secondary progressions for an existing natal chart.

    Day-for-a-year method: progressed JD = natal JD + (target JD - natal JD) / 365.24219.

    URL param:  chart_id         — UUID of the natal chart
    Body param: progression_date — date to progress to (YYYY-MM-DD or ISO)
    Body param: location         — optional location for progressed ASC/MC
    Body param: house_system     — optional, overrides user cfg default
    Body param: angle_method     — optional: how the MC, ASC and cusps progress —
                                   solar_arc_ra (default), naibod or solar_arc_longitude
    Body param: output           — optional per-request output overrides
    """
    try:
        # Load natal chart
        natal_chart = _get_chart_or_restore(chart_id)
        if not natal_chart:
            return _chart_missing(chart_id)

        progression_date_str = validated_data['progression_date']
        location             = validated_data.get('location')
        house_system         = validated_data.get('house_system')
        request_overrides    = validated_data.get('output') or {}

        # Merge output config
        user = getattr(g, 'user', {})
        output_cfg = OutputConfig.merge(user.get('output', {}))
        output_cfg = OutputConfig.merge_onto(output_cfg, request_overrides)

        if house_system is None:
            house_system = output_cfg.get('default_house_system')

        # Parse progression date
        prog_date = _parse_datetime(progression_date_str)
        if prog_date is None:
            return _error('Invalid progression_date format', 400)

        # Parse natal datetime
        # Strip timezone info — astronomy.py works with naive UTC datetimes
        natal_dt_utc = datetime.fromisoformat(natal_chart['datetime_utc']).replace(tzinfo=None)

        # Geocode location for progressed ASC/MC if provided
        obs_lat = obs_lon = prog_location_info = None
        if location:
            prog_location_info, error = geocoding_service.geocode_location(location)
            if error:
                return _error(error, 400)
            obs_lat = prog_location_info['latitude']
            obs_lon = prog_location_info['longitude']
        elif natal_chart.get('location'):
            # Fall back to natal location
            obs_lat = natal_chart['location']['latitude']
            obs_lon = natal_chart['location']['longitude']

        logger.info(
            f"Secondary progressions: chart={chart_id}, "
            f"natal={natal_dt_utc.date()}, target={prog_date.date()}"
        )

        result, error = astronomy_service.calculate_secondary_progressions(
            natal_dt_utc,
            prog_date,
            obs_lat,
            obs_lon,
            house_system=house_system,
            output_config=output_cfg,
            angle_method=validated_data.get('angle_method')
        )

        if error:
            return _error(error, 500)

        # Filter positions to natal bodies only
        natal_data      = natal_chart['chart_data']
        positions       = result.get('planetary_positions', {})
        natal_positions = natal_data.get('planetary_positions', {})
        if positions.get('geocentric'):
            positions['geocentric'] = _filter_to_natal_bodies(
                positions['geocentric'], natal_positions.get('geocentric', {})
            )
        if positions.get('heliocentric'):
            positions['heliocentric'] = _filter_to_natal_bodies(
                positions['heliocentric'], natal_positions.get('heliocentric', {})
            )

        # Auto-name and save as derived chart
        chart_name = (
            f"{natal_chart.get('chart_name', 'Chart')} — "
            f"Progressions {prog_date.date().isoformat()}"
        )
        derived_id = db_manager.save_derived_chart(
            chart_id=chart_id,
            chart_type='secondary_progression',
            reference_date=prog_date.date().isoformat(),
            chart_data=result,
            chart_name=chart_name,
        )

        response = {
            'derived_chart_id':   derived_id,
            'chart_id':           chart_id,
            'chart_name':         chart_name,
            'chart_type':         'secondary_progression',
            'natal_datetime_utc': natal_chart['datetime_utc'],
            'progression_date':   prog_date.date().isoformat(),
            'days_elapsed':       result['days_elapsed'],
            'years_elapsed':      result['years_elapsed'],
            'progressed_jd':      result['progressed_jd'],
            'method':             'secondary_progressions',
            'angle_method':       result.get('angle_method'),
            'house_cusps':        result.get('house_cusps'),
        }

        response['planetary_positions'] = result.get('planetary_positions')
        response['ayanamsa']            = result.get('ayanamsa')
        if prog_location_info:
            response['location'] = {k: v for k, v in prog_location_info.items() if k != 'id'}

        return jsonify(response)

    except Exception as e:
        logger.error(f"Secondary progressions error: {str(e)}", exc_info=True)
        return _error(f'Secondary progressions failed: {str(e)}', 500)


@api.route('/chart/<chart_id>/solar-arc', methods=['POST'])
@validate_request(ProgressionSchema)
def solar_arc_directions(validated_data, chart_id):
    """
    Calculate solar arc directions for an existing natal chart.

    Solar arc = progressed Sun longitude - natal Sun longitude.
    All natal planets are advanced by this arc.
    Heliocentric arc uses Earth's progressed position instead of Sun.

    URL param:  chart_id         — UUID of the natal chart
    Body param: progression_date — date to direct to (YYYY-MM-DD or ISO)
    Body param: location         — optional location for directed ASC/MC
    Body param: house_system     — optional, overrides user cfg default
    Body param: output           — optional per-request output overrides
    """
    try:
        # Load natal chart
        natal_chart = _get_chart_or_restore(chart_id)
        if not natal_chart:
            return _chart_missing(chart_id)

        progression_date_str = validated_data['progression_date']
        location             = validated_data.get('location')
        house_system         = validated_data.get('house_system')
        request_overrides    = validated_data.get('output') or {}

        # Merge output config
        user = getattr(g, 'user', {})
        output_cfg = OutputConfig.merge(user.get('output', {}))
        output_cfg = OutputConfig.merge_onto(output_cfg, request_overrides)

        if house_system is None:
            house_system = output_cfg.get('default_house_system')

        # Parse direction date
        direction_date = _parse_datetime(progression_date_str)
        if direction_date is None:
            return _error('Invalid progression_date format', 400)

        # Parse natal datetime
        # Strip timezone info — astronomy.py works with naive UTC datetimes
        natal_dt_utc = datetime.fromisoformat(natal_chart['datetime_utc']).replace(tzinfo=None)

        # Natal positions from stored chart data — pass the inner planetary_positions
        # dict so astronomy.py can access .get('geocentric') / .get('heliocentric') directly
        natal_positions = natal_chart['chart_data'].get('planetary_positions', {})

        # Geocode location for directed ASC/MC if provided
        obs_lat = obs_lon = dir_location_info = None
        if location:
            dir_location_info, error = geocoding_service.geocode_location(location)
            if error:
                return _error(error, 400)
            obs_lat = dir_location_info['latitude']
            obs_lon = dir_location_info['longitude']
        elif natal_chart.get('location'):
            obs_lat = natal_chart['location']['latitude']
            obs_lon = natal_chart['location']['longitude']

        logger.info(
            f"Solar arc directions: chart={chart_id}, "
            f"natal={natal_dt_utc.date()}, target={direction_date.date()}"
        )

        result, error = astronomy_service.calculate_solar_arc_directions(
            natal_positions,
            natal_dt_utc,
            direction_date,
            obs_lat,
            obs_lon,
            house_system=house_system,
            output_config=output_cfg
        )

        if error:
            return _error(error, 500)

        # Filter positions to natal bodies only
        natal_data      = natal_chart['chart_data']
        positions       = result.get('planetary_positions', {})
        natal_positions = natal_data.get('planetary_positions', {})
        if positions.get('geocentric'):
            positions['geocentric'] = _filter_to_natal_bodies(
                positions['geocentric'], natal_positions.get('geocentric', {})
            )
        if positions.get('heliocentric'):
            positions['heliocentric'] = _filter_to_natal_bodies(
                positions['heliocentric'], natal_positions.get('heliocentric', {})
            )

        # Auto-name and save as derived chart
        chart_name = (
            f"{natal_chart.get('chart_name', 'Chart')} — "
            f"Solar Arc {direction_date.date().isoformat()}"
        )
        derived_id = db_manager.save_derived_chart(
            chart_id=chart_id,
            chart_type='solar_arc',
            reference_date=direction_date.date().isoformat(),
            chart_data=result,
            chart_name=chart_name,
        )

        response = {
            'derived_chart_id':   derived_id,
            'chart_id':           chart_id,
            'chart_name':         chart_name,
            'chart_type':         'solar_arc',
            'natal_datetime_utc': natal_chart['datetime_utc'],
            'direction_date':     direction_date.date().isoformat(),
            'days_elapsed':       result['days_elapsed'],
            'years_elapsed':      result['years_elapsed'],
            'progressed_jd':      result['progressed_jd'],
            'solar_arc_geo':      result.get('solar_arc_geo'),
            'solar_arc_helio':    result.get('solar_arc_helio'),
            'method':             'solar_arc_directions',
            'house_cusps':        result.get('house_cusps'),
        }

        response['planetary_positions'] = result.get('planetary_positions')
        response['ayanamsa']            = result.get('ayanamsa')
        if dir_location_info:
            response['location'] = {k: v for k, v in dir_location_info.items() if k != 'id'}

        return jsonify(response)

    except Exception as e:
        logger.error(f"Solar arc directions error: {str(e)}", exc_info=True)
        return _error(f'Solar arc directions failed: {str(e)}', 500)


@api.route('/chart/<chart_id>/solar-return', methods=['POST'])
@validate_request(SolarReturnSchema)
def solar_return(validated_data, chart_id):
    """
    Calculate and save a solar return chart for an existing natal chart.

    Finds the exact moment the Sun returns to its natal longitude in
    the given year. The return chart is cast for that moment at the
    supplied location (defaults to natal location if not provided).

    URL param:  chart_id     — UUID of the natal radix chart
    Body param: return_year  — year of the solar return
    Body param: location     — optional current residence location
    Body param: house_system — optional house system override
    Body param: output       — optional per-request output overrides
    """
    try:
        natal_chart = _get_chart_or_restore(chart_id)
        if not natal_chart:
            return _chart_missing(chart_id)

        return_year      = validated_data['return_year']
        location         = validated_data.get('location')
        house_system     = validated_data.get('house_system')
        request_overrides = validated_data.get('output') or {}

        user = getattr(g, 'user', {})
        output_cfg = OutputConfig.merge(user.get('output', {}))
        output_cfg = OutputConfig.merge_onto(output_cfg, request_overrides)

        if house_system is None:
            house_system = output_cfg.get('default_house_system')

        natal_dt_utc = datetime.fromisoformat(natal_chart['datetime_utc']).replace(tzinfo=None)

        # Resolve location
        obs_lat = obs_lon = location_info = None
        if location:
            location_info, error = geocoding_service.geocode_location(location)
            if error:
                return _error(error, 400)
            obs_lat = location_info['latitude']
            obs_lon = location_info['longitude']
        elif natal_chart.get('location'):
            obs_lat = natal_chart['location']['latitude']
            obs_lon = natal_chart['location']['longitude']

        logger.info(f"Solar return: chart={chart_id}, year={return_year}")

        result, error = astronomy_service.calculate_solar_return(
            natal_dt_utc,
            return_year,
            obs_lat,
            obs_lon,
            house_system=house_system,
            output_config=output_cfg
        )
        if error:
            return _error(error, 500)

        # Auto-name
        chart_name = f"{natal_chart.get('chart_name', 'Chart')} — Solar Return {return_year}"

        # Save as derived chart
        derived_id = db_manager.save_derived_chart(
            chart_id=chart_id,
            chart_type='solar_return',
            reference_date=result['return_datetime_utc'][:10],
            chart_data=result,
            chart_name=chart_name,
        )

        response = {
            'derived_chart_id':   derived_id,
            'chart_id':           chart_id,
            'chart_name':         chart_name,
            'chart_type':         'solar_return',
            'natal_datetime_utc': natal_chart['datetime_utc'],
            'return_year':        return_year,
            'return_datetime_utc': result['return_datetime_utc'],
            'natal_sun_longitude': result['natal_sun_longitude'],
            'house_cusps':        result.get('house_cusps'),
        }

        response['planetary_positions'] = result.get('planetary_positions')
        response['ayanamsa']            = result.get('ayanamsa')
        if location_info:
            response['location'] = {k: v for k, v in location_info.items() if k != 'id'}

        return jsonify(response)

    except Exception as e:
        logger.error(f"Solar return error: {str(e)}", exc_info=True)
        return _error(f'Solar return failed: {str(e)}', 500)


@api.route('/chart/<chart_id>/lunar-return', methods=['POST'])
@validate_request(LunarReturnSchema)
def lunar_return(validated_data, chart_id):
    """
    Calculate and save a lunar return chart for an existing natal chart.

    Finds the exact moment the Moon returns to its natal longitude in
    the given month. The return chart is cast for that moment at the
    supplied location.

    URL param:  chart_id      — UUID of the natal radix chart
    Body param: return_year   — year of the lunar return
    Body param: return_month  — month of the lunar return (1-12)
    Body param: location      — optional current residence location
    Body param: house_system  — optional house system override
    Body param: output        — optional per-request output overrides
    """
    try:
        natal_chart = _get_chart_or_restore(chart_id)
        if not natal_chart:
            return _chart_missing(chart_id)

        return_year      = validated_data['return_year']
        return_month     = validated_data['return_month']
        location         = validated_data.get('location')
        house_system     = validated_data.get('house_system')
        request_overrides = validated_data.get('output') or {}

        user = getattr(g, 'user', {})
        output_cfg = OutputConfig.merge(user.get('output', {}))
        output_cfg = OutputConfig.merge_onto(output_cfg, request_overrides)

        if house_system is None:
            house_system = output_cfg.get('default_house_system')

        natal_dt_utc = datetime.fromisoformat(natal_chart['datetime_utc']).replace(tzinfo=None)

        # Resolve location
        obs_lat = obs_lon = location_info = None
        if location:
            location_info, error = geocoding_service.geocode_location(location)
            if error:
                return _error(error, 400)
            obs_lat = location_info['latitude']
            obs_lon = location_info['longitude']
        elif natal_chart.get('location'):
            obs_lat = natal_chart['location']['latitude']
            obs_lon = natal_chart['location']['longitude']

        logger.info(
            f"Lunar return: chart={chart_id}, "
            f"year={return_year}, month={return_month}"
        )

        result, error = astronomy_service.calculate_lunar_return(
            natal_dt_utc,
            return_year,
            return_month,
            obs_lat,
            obs_lon,
            house_system=house_system,
            output_config=output_cfg
        )
        if error:
            return _error(error, 500)

        import calendar
        month_name = calendar.month_abbr[return_month]
        chart_name = (
            f"{natal_chart.get('chart_name', 'Chart')} — "
            f"Lunar Return {month_name} {return_year}"
        )

        # Save as derived chart
        derived_id = db_manager.save_derived_chart(
            chart_id=chart_id,
            chart_type='lunar_return',
            reference_date=result['return_datetime_utc'][:10],
            chart_data=result,
            chart_name=chart_name,
        )

        response = {
            'derived_chart_id':    derived_id,
            'chart_id':            chart_id,
            'chart_name':          chart_name,
            'chart_type':          'lunar_return',
            'natal_datetime_utc':  natal_chart['datetime_utc'],
            'return_year':         return_year,
            'return_month':        return_month,
            'return_datetime_utc': result['return_datetime_utc'],
            'natal_moon_longitude': result['natal_moon_longitude'],
            'house_cusps':         result.get('house_cusps'),
        }

        response['planetary_positions'] = result.get('planetary_positions')
        response['ayanamsa']            = result.get('ayanamsa')
        if location_info:
            response['location'] = {k: v for k, v in location_info.items() if k != 'id'}

        return jsonify(response)

    except Exception as e:
        logger.error(f"Lunar return error: {str(e)}", exc_info=True)
        return _error(f'Lunar return failed: {str(e)}', 500)


@api.route('/chart/<chart_id>/derived', methods=['GET'])
def get_derived_charts(chart_id):
    """
    List all derived charts for a given radix chart.
    Optional query param: type — filter by chart_type
    e.g. GET /chart/<id>/derived?type=solar_return
    """
    try:
        natal_chart = _get_chart_or_restore(chart_id)
        if not natal_chart:
            return _chart_missing(chart_id)

        chart_type = request.args.get('type')
        derived    = db_manager.get_derived_charts_for_radix(chart_id, chart_type)

        return jsonify({
            'chart_id':       chart_id,
            'chart_name':     natal_chart.get('chart_name'),
            'derived_charts': derived,
            'count':          len(derived),
        })

    except Exception as e:
        logger.error(f"Get derived charts error: {str(e)}", exc_info=True)
        return _error(f'Failed to retrieve derived charts: {str(e)}', 500)


@api.route('/derived/<derived_id>', methods=['GET'])
def get_derived_chart(derived_id):
    """Retrieve a specific derived chart by its UUID."""
    try:
        derived = db_manager.get_derived_chart_by_id(derived_id)
        if not derived:
            return _error(f'Derived chart {derived_id} not found', 404)

        chart_data = _refresh_old_progressed(derived, derived.pop('chart_data'))
        derived['planetary_positions'] = chart_data.get('planetary_positions')
        derived['house_cusps']         = chart_data.get('house_cusps')
        derived['ayanamsa']            = _stored_ayanamsa(chart_data)

        # Include return-specific metadata if present
        for key in ['return_datetime_utc', 'natal_sun_longitude', 'natal_moon_longitude',
                    'solar_arc_geo', 'solar_arc_helio', 'days_elapsed', 'years_elapsed',
                    'progressed_jd', 'progression_method', 'angle_method', 'method',
                    'return_year', 'return_month']:
            if key in chart_data:
                derived[key] = chart_data[key]

        return jsonify(derived)

    except Exception as e:
        logger.error(f"Get derived chart error: {str(e)}", exc_info=True)
        return _error(f'Failed to retrieve derived chart: {str(e)}', 500)


@api.route('/derived/<derived_id>', methods=['DELETE'])
def delete_derived_chart(derived_id):
    """Delete a derived chart by its UUID."""
    try:
        deleted = db_manager.delete_derived_chart(derived_id)
        if not deleted:
            return _error(f'Derived chart {derived_id} not found', 404)
        return jsonify({'message': f'Derived chart {derived_id} deleted'})
    except Exception as e:
        logger.error(f"Delete derived chart error: {str(e)}", exc_info=True)
        return _error(f'Failed to delete derived chart: {str(e)}', 500)


# ==============================================================================
# Account chart manifest — lets a client sync "which charts are mine" across
# machines, without charts/derived_charts themselves needing an owner.
# ==============================================================================

def _account_key_id():
    """Resolves g.user['id'] (always a string, see users.py's
    _build_user_dict) to the integer api_keys.id account_charts.key_id
    references. Returns (key_id, None) on success or (None, error_response)
    on failure, so callers can `key_id, err = _account_key_id(); if err:
    return err`. A guest/debug-mode session (g.user['id'] == 'guest') has
    no persistent identity across requests, so it can't sensibly
    participate in an account manifest at all — hence the explicit 403
    rather than trying to store something under a fake id."""
    key_id = _current_key_id()
    if key_id is None:
        return None, _error('Account sync is not available for guest/debug sessions', 403)
    return key_id, None


@api.route('/account/charts/<chart_uuid>', methods=['PUT'])
@validate_request(AccountChartSchema)
def upsert_account_chart(validated_data, chart_uuid):
    """Upsert one manifest entry for the authenticated account."""
    try:
        key_id, err = _account_key_id()
        if err:
            return err

        db_manager.upsert_account_chart(
            key_id=key_id,
            chart_uuid=chart_uuid,
            chart_type=validated_data['type'],
            parent_uuid=validated_data.get('parent_uuid'),
            name=validated_data.get('name'),
            date=validated_data.get('date'),
            time=validated_data.get('time'),
            location=validated_data.get('location'),
        )
        return jsonify({'ok': True})

    except Exception as e:
        logger.error(f"Upsert account chart error: {str(e)}", exc_info=True)
        return _error(f'Failed to save account chart: {str(e)}', 500)


@api.route('/account/charts', methods=['GET'])
def list_account_charts():
    """List every manifest entry belonging to the authenticated account."""
    try:
        key_id, err = _account_key_id()
        if err:
            return err

        charts = db_manager.list_account_charts(key_id=key_id)
        return jsonify({'charts': charts})

    except Exception as e:
        logger.error(f"List account charts error: {str(e)}", exc_info=True)
        return _error(f'Failed to list account charts: {str(e)}', 500)


@api.route('/account/charts/<chart_uuid>', methods=['DELETE'])
def delete_account_chart(chart_uuid):
    """Remove one manifest entry for the authenticated account."""
    try:
        key_id, err = _account_key_id()
        if err:
            return err

        db_manager.delete_account_chart(key_id=key_id, chart_uuid=chart_uuid)
        return jsonify({'ok': True})

    except Exception as e:
        logger.error(f"Delete account chart error: {str(e)}", exc_info=True)
        return _error(f'Failed to delete account chart: {str(e)}', 500)


@api.route('/apsides', methods=['POST'])
@validate_request(ApsideSchema)
def apsides(validated_data):
    """
    Calculate lunar and planetary apsides for a given datetime.

    Lunar apsides:
        perigee      — Moon closest approach to Earth
        apogee       — Moon furthest point from Earth
        mean_lilith  — Mean Black Moon Lilith (if enabled in output config)
        true_lilith  — True Black Moon Lilith (if enabled in output config)

    Planetary apsides (heliocentric):
        perihelion / aphelion for each active planet

    Body param: datetime — the datetime to calculate apsides for
    Body param: bodies   — optional list of bodies; without it, the output settings decide
    Body param: output   — optional per-request output overrides
    """
    try:
        datetime_str     = validated_data['datetime']
        request_overrides = validated_data.get('output') or {}

        user = getattr(g, 'user', {})
        output_cfg = OutputConfig.merge(user.get('output', {}))
        output_cfg = OutputConfig.merge_onto(output_cfg, request_overrides)

        dt = _parse_datetime(datetime_str)
        if dt is None:
            return _error('Invalid datetime format', 400)

        # Convert to UTC if timezone-aware
        if dt.tzinfo is not None:
            import pytz
            dt = dt.astimezone(pytz.UTC).replace(tzinfo=None)

        logger.info(f"Apsides calculation for {dt}")

        result, error = astronomy_service.calculate_apsides(
            dt, output_cfg, bodies=validated_data.get('bodies') or None
        )
        if error:
            return _error(error, 500)

        return jsonify({
            'datetime_utc':      result['datetime_utc'],
            'julian_day':        result['julian_day'],
            'lunar_apsides':     result['lunar_apsides'],
            'planetary_apsides': result['planetary_apsides'],
            'ayanamsa':          result['ayanamsa'],
        })

    except Exception as e:
        logger.error(f"Apsides error: {str(e)}", exc_info=True)
        return _error(f'Apsides calculation failed: {str(e)}', 500)


@api.route('/lunations', methods=['POST'])
@validate_request(LunationSchema)
def lunations(validated_data):
    """
    Find lunation events — New Moon, Full Moon, First and Last Quarter.

    Two modes:

    Next/Previous mode (default):
        Provide reference_date and direction ('next', 'previous', or 'both').
        Returns the next or previous occurrence of each requested phase.

    Range mode:
        Provide start_date and end_date.
        Returns all lunation events within the date range.

    Body param: reference_date — starting point for next/previous search
    Body param: direction      — 'next' (default), 'previous', or 'both'
    Body param: start_date     — range start (activates range mode with end_date)
    Body param: end_date       — range end
    Body param: phases         — list of phases to include, default all four
    """
    try:
        reference_date_str = validated_data['reference_date']
        direction          = validated_data.get('direction', 'next')
        start_date_str     = validated_data.get('start_date')
        end_date_str       = validated_data.get('end_date')
        phases             = validated_data.get('phases') or None

        # Parse dates
        reference_date = _parse_datetime(reference_date_str)
        if reference_date is None:
            return _error('Invalid reference_date format', 400)

        start_date = end_date = None
        if start_date_str and end_date_str:
            start_date = _parse_datetime(start_date_str)
            end_date   = _parse_datetime(end_date_str)
            if start_date is None or end_date is None:
                return _error('Invalid start_date or end_date format', 400)
            if start_date > end_date:
                return _error('start_date must be before end_date', 400)
            # Cap range at 2 years to prevent runaway calculations
            from datetime import timedelta
            if (end_date - start_date).days > 730:
                return _error('Date range cannot exceed 2 years', 400)

        # Strip timezone info
        reference_date = reference_date.replace(tzinfo=None)
        if start_date:
            start_date = start_date.replace(tzinfo=None)
            end_date   = end_date.replace(tzinfo=None)

        mode = 'range' if (start_date and end_date) else direction
        logger.info(
            f"Lunations: reference={reference_date.date()}, "
            f"mode={mode}, phases={phases or 'all'}"
        )

        result, error = astronomy_service.find_lunations(
            reference_date=reference_date,
            direction=direction,
            start_date=start_date,
            end_date=end_date,
            phases=phases,
        )
        if error:
            return _error(error, 500)

        return jsonify({
            'mode':            mode,
            'reference_date':  reference_date.date().isoformat(),
            'phases_requested': phases or ['new_moon', 'first_quarter', 'full_moon', 'last_quarter'],
            'count':           len(result),
            'lunations':       result,
        })

    except Exception as e:
        logger.error(f"Lunations error: {str(e)}", exc_info=True)
        return _error(f'Lunations search failed: {str(e)}', 500)



@api.route('/apsides/next', methods=['POST'])
@validate_request(NextApsideSchema)
def next_apsides(validated_data):
    """
    Find the next perigee/perihelion and apogee/aphelion events for
    each requested body after a reference date.

    Moon perigee/apogee:     found directly via Swiss Ephemeris (~27 day cycle)
    Planetary perihelion/aphelion: found by scanning forward for distance
                                   speed sign change then Newton refinement.

    Body param: reference_date   — search from this date forward
    Body param: bodies           — list of body names (default: all supported)
    Body param: events           — list of 'perigee'/'perihelion'/'apogee'/'aphelion'
                                   (default: both)
    Body param: end_date         — the exact end of the range (up to 100 years)
    Body param: max_search_years — cap on search window, 1–100 (default: 20); not used with end_date
    """
    try:
        reference_date_str = validated_data['reference_date']
        bodies             = validated_data.get('bodies') or None
        events             = validated_data.get('events') or None
        max_search_years   = validated_data.get('max_search_years', 20)

        reference_date = _parse_datetime(reference_date_str)
        if reference_date is None:
            return _error('Invalid reference_date format', 400)

        reference_date = reference_date.replace(tzinfo=None)

        end_date = None
        if validated_data.get('end_date'):
            end_date = _parse_datetime(validated_data['end_date'])
            if end_date is None:
                return _error('Invalid end_date format', 400)
            end_date = end_date.replace(tzinfo=None)
            if end_date <= reference_date:
                return _error('end_date must be after reference_date', 400)
            if (end_date - reference_date).days > astronomy_service.MAX_APSIDE_SEARCH_DAYS:
                return _error('Date range cannot exceed 100 years', 400)

        logger.info(
            f"Next apsides: reference={reference_date.date()}, "
            f"bodies={bodies or 'all'}, events={events or 'both'}, "
            + (f"end={end_date.date()}" if end_date else f"max_years={max_search_years}")
        )

        result, error = astronomy_service.calculate_next_apsides(
            reference_date=reference_date,
            bodies=bodies,
            events=events,
            max_search_years=max_search_years,
            end_date=end_date,
        )
        if error:
            return _error(error, 500)

        return jsonify({
            'reference_date':  reference_date.date().isoformat(),
            'bodies_searched': bodies or list(astronomy_service.APSIDE_EVENT_BODIES.keys()),
            'events_searched': events or ['perigee', 'apogee'],
            'end_date':        end_date.isoformat() if end_date else None,
            'max_search_years': None if end_date else max_search_years,
            'count':           len(result),
            'events':          result,
        })

    except Exception as e:
        logger.error(f"Next apsides error: {str(e)}", exc_info=True)
        return _error(f'Next apsides search failed: {str(e)}', 500)



@api.route('/ephemeris', methods=['POST'])
@validate_request(EphemerisSchema)
def ephemeris(validated_data):
    """
    Calculate planetary positions at noon UT for every day of a given month.

    Returns geocentric and heliocentric positions for all active bodies
    as configured for the requesting user. No location is required —
    house cusps and ASC/MC are not included.

    Body param: year   — the year (1800–2200)
    Body param: month  — the month (1–12)
    Body param: output — optional per-request output overrides
    """
    try:
        year             = validated_data['year']
        month            = validated_data['month']
        request_overrides = validated_data.get('output') or {}

        user = getattr(g, 'user', {})
        output_cfg = OutputConfig.merge(user.get('output', {}))
        output_cfg = OutputConfig.merge_onto(output_cfg, request_overrides)

        import calendar
        month_name = calendar.month_name[month]

        logger.info(
            f"[{user.get('name', 'unknown')}] "
            f"Ephemeris: {month_name} {year}"
        )

        result, error = astronomy_service.calculate_monthly_ephemeris(
            year, month, output_config=output_cfg
        )
        if error:
            return _error(error, 500)

        return jsonify({
            'year':       result['year'],
            'month':      result['month'],
            'month_name': month_name,
            'days':       result['days'],
            'ayanamsa':   result['ayanamsa'],
        })

    except Exception as e:
        logger.error(f"Ephemeris error: {str(e)}", exc_info=True)
        return _error(f'Ephemeris calculation failed: {str(e)}', 500)



@api.route('/eclipses', methods=['POST'])
@validate_request(EclipseSchema)
def eclipses(validated_data):
    """
    Find all solar and lunar eclipses within a given time window.

    Body param: reference_date — start of the search window (YYYY-MM-DD or ISO)
    Body param: years_ahead    — how many years forward to search (1–100, default 5)

    Returns a chronological list of eclipses, each with:
      type, eclipse_type, datetime_utc, julian_day,
      magnitude, obscuration, saros_series, saros_member

    Solar eclipse types:  total, annular, hybrid, partial
    Lunar eclipse types:  total, partial, penumbral

    obscuration is the fraction of the disc covered at maximum (0.0–1.0).
    """
    reference_date_str = validated_data['reference_date']
    years_ahead        = validated_data.get('years_ahead', 5)

    reference_date = _parse_datetime(str(reference_date_str))
    if reference_date is None:
        return _error('Invalid reference_date format', 400)
    reference_date = reference_date.replace(tzinfo=None)

    result, error = astronomy_service.calculate_eclipses(
        reference_date=reference_date,
        years_ahead=years_ahead,
    )
    if error:
        return _error(error, 500)

    return jsonify({
        'reference_date': reference_date.date().isoformat(),
        'years_ahead':    years_ahead,
        'count':          len(result),
        'eclipses':       result,
    })


# ---------------------------------------------------------------------------
# Views — opaque JSON blob storage, retrieved by UUID
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# Views — opaque JSON blob storage, retrieved by UUID
# ---------------------------------------------------------------------------

@api.route('/views', methods=['POST'])
@validate_request(SaveViewSchema)
def save_view(validated_data):
    """
    Save a new opaque JSON blob. Always generates a fresh UUID.
    Returns: { "view_id": "<uuid>" }

    Body: { "data": { ...any JSON... } }
    """
    import uuid as _uuid
    import json

    user   = getattr(g, 'user', {})
    key_id = int(user.get('id', 0))

    view_id  = str(_uuid.uuid4())
    data_str = json.dumps(validated_data['data'], separators=(',', ':'))

    try:
        db_manager.save_view(view_id, key_id, data_str)
    except Exception as e:
        logger.error(f"save_view error: {e}")
        return _error('Failed to save view', 500)

    logger.info(f"View created: {view_id} (key_id={key_id})")
    return jsonify({'view_id': view_id}), 201


@api.route('/views/<view_id>', methods=['PUT'])
@validate_request(SaveViewSchema)
def update_view(validated_data, view_id):
    """
    Update an existing view blob in place.
    Returns 404 if the view_id does not exist.

    Body: { "data": { ...any JSON... } }
    """
    import json

    user   = getattr(g, 'user', {})
    key_id = int(user.get('id', 0))

    existing = db_manager.get_view(view_id)
    if existing is None:
        return _error(f"View '{view_id}' not found", 404)

    data_str = json.dumps(validated_data['data'], separators=(',', ':'))

    try:
        db_manager.save_view(view_id, key_id, data_str)
    except Exception as e:
        logger.error(f"update_view error: {e}")
        return _error('Failed to update view', 500)

    logger.info(f"View updated: {view_id} (key_id={key_id})")
    return jsonify({'view_id': view_id})


@api.route('/views', methods=['GET'])
def get_view():
    """
    Retrieve a saved view by UUID. No authentication required.
    Query string: ?v=<uuid>
    """
    import json

    view_id = request.args.get('v', '').strip()
    if not view_id:
        return _error('Query parameter v (view UUID) is required', 400)

    record = db_manager.get_view(view_id)
    if record is None:
        return _error(f"View '{view_id}' not found", 404)

    try:
        data = json.loads(record['data'])
    except Exception:
        return _error('Stored view data is malformed', 500)

    return jsonify({
        'view_id':    record['view_id'],
        'data':       data,
        'created_at': record['created_at'],
        'updated_at': record['updated_at'],
    })



# ---------------------------------------------------------------------------
# Chart archive and recalculation history
# ---------------------------------------------------------------------------

@api.route('/archive', methods=['GET'])
def search_archive():
    # Search the permanent chart archive.
    # Query parameters (all optional):
    #   chart_name — partial name match (case-insensitive)
    #   location   — partial location match (case-insensitive)
    #   limit      — max results (default 50, max 200)
    # Returns records ordered by first_calculated_at DESC.
    # Use chart_id from any result to fetch its full recalculation
    # history via GET /archive/<chart_id>.
    chart_name = request.args.get('chart_name', '').strip() or None
    location   = request.args.get('location',   '').strip() or None
    try:
        limit = min(int(request.args.get('limit', 50)), 200)
    except (ValueError, TypeError):
        limit = 50

    results = db_manager.search_archive(
        chart_name=chart_name,
        location=location,
        limit=limit,
    )
    # key_id records which account first calculated each chart. Any valid
    # key can search the whole archive, so it's shown to admins only — it's
    # for the operator's records, not something one account should be able
    # to learn about another's charts.
    if not g.user.get('admin'):
        for r in results:
            r.pop('key_id', None)
    return jsonify({
        'count':   len(results),
        'results': results,
    })


@api.route('/archive/<chart_id>', methods=['GET'])
def get_archive_entry(chart_id):
    # Retrieve a single archive entry and its full recalculation history.
    # Returns the original chart record plus every recalculation ever
    # performed, ordered oldest to newest.
    with db_manager.get_connection() as conn:
        row = conn.execute(
            'SELECT chart_id, chart_name, datetime_utc, datetime_local, '
            'location, first_calculated_at, key_id '
            'FROM chart_archive WHERE chart_id = ?',
            (chart_id,)
        ).fetchone()

    if not row:
        return _error(f"Archive entry '{chart_id}' not found", 404)

    recalculations = db_manager.get_recalculations(chart_id)

    entry = {
        'chart_id':            row['chart_id'],
        'chart_name':          row['chart_name'],
        'datetime_utc':        row['datetime_utc'],
        'datetime_local':      row['datetime_local'],
        'location':            row['location'],
        'first_calculated_at': row['first_calculated_at'],
        'recalculation_count': len(recalculations),
        'recalculations':      recalculations,
    }
    if g.user.get('admin'):   # see search_archive for why key_id is admin-only
        entry['key_id'] = row['key_id']
    return jsonify(entry)



# ---------------------------------------------------------------------------
# App links and email delivery
#
# An app (such as AstrologyStudio) can handle sign-up on its own pages:
#   - its domain key registers the origins it owns (/keys/self/link-origins);
#   - /register and /password/forgot then take `links`, URL templates with a {token}
#     placeholder, so the emails link to the app instead of the portal. Only a domain key
#     can send links, and only to its own registered origins: otherwise anyone could send
#     someone else's reset link to a site of their own and take over the account;
#   - an account registered through a domain key has that key as its home. If the admin
#     has allowed it and the key has asked for it (/keys/self/email-delivery), its home
#     app sends that account's emails itself: the response carries a `deliver` object
#     instead of ephemeralREST emailing. Never for any other account.
# ---------------------------------------------------------------------------

from urllib.parse import urlsplit, quote
from app_links import normalise_origin as _normalise_origin, check_origin_for_key as _check_origin_for_key

_LINK_KINDS       = ('verify', 'set_password')
_MAX_LINK_ORIGINS = 10


def _optional_caller_key():
    """
    The key record for an X-API-Key sent to a public route, or None without one.
    Returns (record, error_response): an unknown key is refused rather than ignored.
    """
    api_key = request.headers.get('X-API-Key')
    if not api_key:
        return None, None
    from users import get_user_by_key
    user = get_user_by_key(api_key)
    if not user:
        return None, _error('Invalid API key.', 401)
    return db_manager.get_api_key_by_id(int(user['id'])), None


def _check_links(links, caller):
    """Validate app links against the caller's domain key. Returns (links or None, error_response)."""
    if not links:
        return None, None
    if caller is None:
        return None, (jsonify({'error': 'link-needs-domain-key', 'status': 401,
                               'message': 'Links need the X-API-Key of the domain key whose site they point at.'}), 401)
    if caller.get('key_type') != 'domain':
        return None, (jsonify({'error': 'link-needs-domain-key', 'status': 403,
                               'message': 'Only a domain key can send app links.'}), 403)
    allowed = set(db_manager.get_link_origins(caller['id']))
    checked = {}
    for kind, template in links.items():
        if kind not in _LINK_KINDS:
            return None, _error(f"Unknown link '{kind}'; expected {', '.join(_LINK_KINDS)}", 400)
        if not isinstance(template, str) or len(template) > 500 or template.count('{token}') != 1:
            return None, _error(f"links.{kind} must contain {{token}} exactly once", 400)
        sample = urlsplit(template.replace('{token}', 'TOKENTOKEN'))
        if 'TOKENTOKEN' not in sample.path and 'TOKENTOKEN' not in sample.query:
            return None, _error(f"links.{kind}: {{token}} must be in the path or the query", 400)
        origin = _normalise_origin(template)
        if origin not in allowed:
            return None, (jsonify({'error': 'link-not-allowed', 'status': 422, 'origin': origin,
                                   'message': f"{origin} isn't one of this key's link origins."}), 422)
        checked[kind] = template
    return checked, None


def _link_url(links: dict, kind: str, token: str):
    template = (links or {}).get(kind)
    return template.replace('{token}', quote(token, safe='')) if template else None


def _delivers_for(account_key_id: int, caller) -> bool:
    """True if `caller` is the account's home domain key, allowed to and asking to send its emails."""
    if not caller or caller.get('key_type') != 'domain':
        return False
    if db_manager.get_account_home(account_key_id) != caller['id']:
        return False
    delivery = db_manager.get_email_delivery(caller['id'])
    return delivery['allowed'] and delivery['mode'] == 'self'


def _expires_in(hours: float = 0, minutes: float = 0) -> str:
    from datetime import timedelta
    return (datetime.utcnow() + timedelta(hours=hours, minutes=minutes)).replace(microsecond=0).isoformat() + 'Z'


def _domain_key_or_403():
    """The authenticated caller's key record if it's a domain key, else (None, 403)."""
    record = db_manager.get_api_key_by_id(int(g.user['id'])) if str(g.user.get('id', '')).isdigit() else None
    if not record or record.get('key_type') != 'domain':
        return None, _error('Only a domain key can use this.', 403)
    return record, None


def _save_link_origins(record, origins):
    normalised = []
    for origin in origins:
        normal, reason = _check_origin_for_key(origin, record['identifier'])
        if not normal:
            return None, _error(f"{origin}: {reason}", 400)
        if normal not in normalised:
            normalised.append(normal)
    if len(normalised) > _MAX_LINK_ORIGINS:
        return None, _error(f'At most {_MAX_LINK_ORIGINS} origins per key', 400)
    db_manager.set_link_origins(record['id'], normalised)
    return normalised, None


def _key_app_settings(record) -> dict:
    return {
        'domain':         record['identifier'],
        'origins':        db_manager.get_link_origins(record['id']),
        'email_delivery': db_manager.get_email_delivery(record['id']),
    }


@api.route('/keys/self/link-origins', methods=['GET'])
def get_own_link_origins():
    """A domain key's link origins and email delivery setting."""
    record, error = _domain_key_or_403()
    if error:
        return error
    return jsonify(_key_app_settings(record))


@api.route('/keys/self/link-origins', methods=['PUT'])
@validate_request(LinkOriginsSchema)
def set_own_link_origins(validated_data):
    """
    Replace a domain key's link origins. Each must be the key's own domain or a subdomain of
    it, over https (http only for localhost), with no path: at most 10.
    Body: { "origins": ["https://astro.example.com"] }
    """
    record, error = _domain_key_or_403()
    if error:
        return error
    origins, error = _save_link_origins(record, validated_data['origins'])
    if error:
        return error
    logger.info(f"Link origins for key {record['id']} ({record['identifier']}): {origins}")
    return jsonify(_key_app_settings(record))


@api.route('/keys/self/email-delivery', methods=['GET'])
def get_own_email_delivery():
    record, error = _domain_key_or_403()
    if error:
        return error
    return jsonify(db_manager.get_email_delivery(record['id']))


@api.route('/keys/self/email-delivery', methods=['PUT'])
@validate_request(EmailDeliverySchema)
def set_own_email_delivery(validated_data):
    """
    Ask to send this key's accounts' emails yourself ("self") or have ephemeralREST send them
    ("ephemeral"). "self" needs the admin's permission first.
    """
    record, error = _domain_key_or_403()
    if error:
        return error
    delivery = db_manager.get_email_delivery(record['id'])
    if validated_data['mode'] == 'self' and not delivery['allowed']:
        return jsonify({'error': 'email-delivery-not-allowed', 'status': 403,
                        'message': "The ephemeralREST admin hasn't allowed this key to send its accounts' emails."}), 403
    delivery = db_manager.set_email_delivery(record['id'], mode=validated_data['mode'])
    logger.info(f"Email delivery for key {record['id']} ({record['identifier']}): {delivery['mode']}")
    return jsonify(delivery)


@api.route('/admin/keys/<int:key_id>/link-origins', methods=['GET'])
def admin_get_link_origins(key_id):
    if not g.user.get('admin'):
        return _error('Admin access required', 403)
    record = db_manager.get_api_key_by_id(key_id)
    if not record:
        return _error('Key not found', 404)
    return jsonify(_key_app_settings(record))


@api.route('/admin/keys/<int:key_id>/link-origins', methods=['PUT'])
@validate_request(LinkOriginsSchema)
def admin_set_link_origins(validated_data, key_id):
    if not g.user.get('admin'):
        return _error('Admin access required', 403)
    record = db_manager.get_api_key_by_id(key_id)
    if not record:
        return _error('Key not found', 404)
    if record.get('key_type') != 'domain':
        return _error('Only domain keys have link origins', 400)
    origins, error = _save_link_origins(record, validated_data['origins'])
    if error:
        return error
    return jsonify(_key_app_settings(record))


@api.route('/admin/keys/<int:key_id>/email-delivery', methods=['PUT'])
@validate_request(AdminEmailDeliverySchema)
def admin_set_email_delivery(validated_data, key_id):
    """Allow (or stop) a domain key sending its accounts' emails itself. Body: { "allowed": true }"""
    if not g.user.get('admin'):
        return _error('Admin access required', 403)
    record = db_manager.get_api_key_by_id(key_id)
    if not record:
        return _error('Key not found', 404)
    if record.get('key_type') != 'domain':
        return _error('Only domain keys can send emails for their accounts', 400)
    delivery = db_manager.set_email_delivery(key_id, allowed=validated_data.get('allowed'), mode=validated_data.get('mode'))
    logger.info(f"Admin: email delivery for key {key_id} ({record['identifier']}) now {delivery}")
    return jsonify(delivery)


@api.route('/admin/keys/<int:key_id>/home', methods=['PUT'])
@validate_request(AccountHomeSchema)
def admin_set_account_home(validated_data, key_id):
    """Set or clear the domain key an account belongs to (whose app may deliver its emails)."""
    if not g.user.get('admin'):
        return _error('Admin access required', 403)
    if not db_manager.get_api_key_by_id(key_id):
        return _error('Key not found', 404)
    home = validated_data.get('home_key_id')
    if home is not None:
        home_record = db_manager.get_api_key_by_id(home)
        if not home_record or home_record.get('key_type') != 'domain':
            return _error('home_key_id must be a domain key', 400)
    db_manager.set_account_home(key_id, home)
    return jsonify({'key_id': key_id, 'home_key_id': home})


# ---------------------------------------------------------------------------
# Registration — self-serve, email verification
# ---------------------------------------------------------------------------

@api.route('/register', methods=['POST'])
@validate_request(RegisterSchema)
def register(validated_data):
    """
    Register for an account.

    Accepts a name and email address. Sends a verification email containing
    a link the user must click to confirm their address. Once verified, the
    user is emailed a link to set a password — the account becomes usable
    once that's done. The underlying API key is generated immediately but
    is never shown to the user; it is decrypted transparently on login.

    Body: { "name": "...", "email": "...", "links": { "verify": "https://app/…?t={token}" } }

    With ALLOW_REGISTRATION=apps, only a request with a domain key may register anyone.

    links is optional, and needs the X-API-Key of a domain key whose origins include it (see
    "App links and email delivery"). An account registered with a domain key belongs to it.
    """
    import secrets as _secrets

    from config import Config
    if Config.REGISTRATION == 'closed':
        return _error('Registration is closed on this server', 403)

    email = validated_data['email'].strip().lower()
    name  = validated_data['name'].strip()

    caller, error = _optional_caller_key()
    if error:
        return error
    if Config.REGISTRATION == 'apps' and (caller is None or caller.get('key_type') != 'domain'):
        return _error('Accounts can only be created through a connected app', 403)
    links, error = _check_links(validated_data.get('links'), caller)
    if error:
        return error

    # Don't reveal whether the email is already registered
    all_keys = db_manager.get_all_api_keys(include_inactive=True)
    if any(k['identifier'] == email for k in all_keys):
        return jsonify({
            'message': 'If this email is not already registered, a verification email has been sent.'
        })

    token = _secrets.token_urlsafe(32)

    from key_crypto import KeyCrypto
    from config import Config
    crypto    = KeyCrypto(Config.SECRET_KEY)
    plaintext = KeyCrypto.generate_key()
    key_enc   = crypto.encrypt(plaintext)
    prefix    = crypto.prefix(plaintext)

    key_id = db_manager.create_api_key(
        name=name,
        identifier=email,
        key_enc=key_enc,
        key_prefix=prefix,
        admin=False,
        active=False,
    )

    db_manager.create_email_verification(
        api_key_id=key_id,
        email=email,
        token=token,
    )
    via_key_id = caller['id'] if caller and caller.get('key_type') == 'domain' else None
    db_manager.save_token_links(token, links, via_key_id)
    if via_key_id:
        db_manager.set_account_home(key_id, via_key_id)

    response = {
        'message': 'Verification email sent. Click the link in the email to verify your address.',
        'email':   email,
    }
    if _delivers_for(key_id, caller):
        # The app sends it, with its own branding: ephemeralREST sends nothing.
        response['deliver'] = {'kind': 'verify', 'token': token, 'expires_at': _expires_in(hours=24)}
        logger.info(f"Registration: '{email}' (key_id={key_id}) — verification handed to key {caller['id']}")
    else:
        email_svc = EmailService()
        email_svc.send_registration_verification(
            email, name, token,
            template=_resolve_template('registration-verification'),
            url=_link_url(links, 'verify', token),
        )
        logger.info(f"Registration: '{email}' (key_id={key_id}) — verification sent"
                    + (f" (links via key {via_key_id})" if links else ''))

    return jsonify(response), 201


@api.route('/register/verify', methods=['GET'])
def verify_email():
    """
    Verify an email address from the link in the registration email.

    Query param: t — the verification token

    Activates the account and sends a follow-up email containing a link
    to the "set your password" page. The API key itself is never emailed —
    it remains encrypted server-side until the user authenticates via the
    portal (email + password + 2FA).
    """
    import secrets as _secrets

    token = request.args.get('t', '').strip()
    if not token:
        return _error('Verification token is required', 400)

    record = db_manager.get_email_verification(token)
    if not record:
        return _error('Invalid, expired, or already used verification link', 400)

    key_id = record['api_key_id']
    email  = record['email']

    key_record = db_manager.get_api_key_by_id(key_id)
    if not key_record:
        return _error('Account not found', 500)

    # Activate the account. The plaintext key stays encrypted in key_enc —
    # it never needs to be shown to the user, since login decrypts it
    # transparently once a password has been set.
    db_manager.update_api_key(key_id, active=1)
    db_manager.mark_email_verification_used(token)

    logger.info(f"Email verified: '{email}' (key_id={key_id}) — account activated")

    # Issue a set-password token (reuses the email_verifications table). It carries on with
    # the same app's links, if the registration had them.
    extras = db_manager.get_token_links(token)
    set_password_token = _secrets.token_urlsafe(32)
    db_manager.create_email_verification(
        api_key_id=key_id,
        email=email,
        token=set_password_token,
    )
    db_manager.save_token_links(set_password_token, extras['links'], extras['via_key_id'])

    response = {
        'message':    'Email verified. Check your email for a link to set your password.',
        'email':      email,
        'key_active': True,
    }
    caller, _ = _optional_caller_key()
    if _delivers_for(key_id, caller):
        response['deliver'] = {'kind': 'set_password', 'token': set_password_token, 'expires_at': _expires_in(hours=24)}
    else:
        email_svc = EmailService()
        email_svc.send_set_password(
            email, key_record.get('name', ''), set_password_token,
            template=_resolve_template('set-password'),
            url=_link_url(extras['links'], 'set_password', set_password_token),
        )
        logger.info(f"Set-password link emailed to '{email}' (key_id={key_id})")

    return jsonify(response)


@api.route('/register/complete', methods=['POST'])
@validate_request(RegisterCompleteSchema)
def register_complete(validated_data):
    """
    Finish a registration in one step, for apps with their own sign-up pages: check the
    verification token from the registration email, activate the account and set its
    password. Answers like a completed login (identity plus api_key), so the app can keep
    the key. Only for a registration that hasn't been finished yet.

    Body: { "token": "...", "password": "..." }
    """
    from werkzeug.security import generate_password_hash

    token  = validated_data['token'].strip()
    record = db_manager.get_email_verification(token)
    if not record:
        return _error('Invalid, expired, or already used verification link', 400)

    key_id     = record['api_key_id']
    key_record = db_manager.get_api_key_by_id(key_id)
    if not key_record:
        return _error('Account not found', 500)
    if key_record.get('password_hash'):
        # Already finished (or a password-reset token): that's /password/set's job.
        return _error('This account is already set up. Log in, or use Forgot password.', 409)

    db_manager.update_api_key(key_id, active=1, password_hash=generate_password_hash(validated_data['password']),
                              must_change_password=0)
    db_manager.mark_email_verification_used(token)
    db_manager.delete_trusted_devices_for_key(key_id)
    key_record = db_manager.get_api_key_by_id(key_id)
    logger.info(f"Registration completed: '{key_record['identifier']}' (key_id={key_id})")

    from key_crypto import KeyCrypto
    from config import Config
    plaintext = KeyCrypto(Config.SECRET_KEY).decrypt(key_record['key_enc'])
    response  = _user_identity_response(key_record, plaintext)

    caller, _ = _optional_caller_key()
    if _delivers_for(key_id, caller):
        response['deliver'] = {'kind': 'welcome'}
    else:
        try:
            EmailService().send_user_key_activated(
                key_record['identifier'], key_record.get('name', ''), plaintext,
                template=_resolve_template('user-activated'),
            )
        except Exception as e:
            logger.error(f"Failed to send the activation email to '{key_record['identifier']}': {e}")
    return jsonify(response)


# ---------------------------------------------------------------------------
# Login — email + password, 2FA, trusted devices
# ---------------------------------------------------------------------------

def _user_identity_response(key_record, plaintext_key):
    """Build the identity + decrypted API key payload returned on full login."""
    class_limits = db_manager.get_key_class_limits('user')
    rate_limits = {
        'per_minute': key_record.get('rate_per_minute') or class_limits['rate_per_minute'],
        'per_hour':   key_record.get('rate_per_hour')   or class_limits['rate_per_hour'],
        'per_day':    key_record.get('rate_per_day')    or class_limits['rate_per_day'],
    }
    if key_record.get('admin'):
        rate_limits = {'per_minute': None, 'per_hour': None, 'per_day': None}

    return {
        'id':          key_record['id'],
        'name':        key_record['name'],
        'identifier':  key_record['identifier'],
        'admin':       bool(key_record.get('admin')),
        'active':      bool(key_record.get('active')),
        'rate_limits': rate_limits,
        'output':      key_record.get('output_config') or {},
        'api_key':     plaintext_key,
    }


@api.route('/login', methods=['POST'])
@validate_request(LoginSchema)
def login(validated_data):
    """
    Log in with email and password.

    Body: { "email": "...", "password": "...", "device_token": "..." (optional) }

    Responses:
      - { "must_change_password": true, "email": "..." }
        — the account has no password set yet, or an admin has required a
          reset. The client should direct the user to /password/set.

      - { "2fa_required": true, "email": "..." }
        — credentials are correct but no valid trusted-device token was
          supplied. A verification code has been emailed; call /login/2fa
          to complete the login.

      - { identity fields..., "api_key": "..." }
        — login complete (credentials correct AND a valid device_token was
          supplied). The decrypted API key is included for the portal
          session; it is not stored anywhere new.
    """
    payload, status = _do_login(
        validated_data['email'], validated_data['password'], validated_data.get('device_token'))
    return jsonify(payload), status


def _do_login(email: str, password: str, device_token):
    """Check a password (and trusted device). Returns (payload, status): identity
    plus plaintext api_key when complete, or a must_change_password / 2fa_required step."""
    email    = email.strip().lower()

    # Generic error to avoid revealing whether an email is registered
    invalid = lambda: ({'error': 'Invalid email or password', 'status': 401}, 401)

    key_record = db_manager.get_api_key_by_identifier(email)
    if not key_record or not key_record.get('active'):
        return invalid()

    if not key_record.get('password_hash'):
        # No password set yet — this account is awaiting /password/set
        # (either fresh registration, or admin-forced reset already
        # cleared the old hash).
        return invalid()

    from werkzeug.security import check_password_hash
    if not check_password_hash(key_record['password_hash'], password):
        return invalid()

    key_id = key_record['id']

    if key_record.get('must_change_password'):
        return {
            'must_change_password': True,
            'email': email,
        }, 200

    from key_crypto import KeyCrypto
    from config import Config
    crypto = KeyCrypto(Config.SECRET_KEY)
    plaintext_key = crypto.decrypt(key_record['key_enc'])

    # Check trusted-device token
    if device_token:
        device = db_manager.get_trusted_device(device_token)
        if device and device['api_key_id'] == key_id:
            logger.info(f"Login: '{email}' (key_id={key_id}) — trusted device, 2FA skipped")
            return _user_identity_response(key_record, plaintext_key), 200

    # Skip 2FA for admins when SMTP is not configured — avoids a catch-22
    # where the admin cannot log in to set up SMTP because 2FA needs SMTP.
    if key_record.get('admin'):
        smtp_cfg = db_manager.get_smtp_config()
        if not smtp_cfg.get('host'):
            logger.info(
                f"Login: '{email}' (key_id={key_id}) — admin, SMTP not configured, 2FA skipped"
            )
            return _user_identity_response(key_record, plaintext_key), 200

    # No valid trusted device — send 2FA code
    import secrets as _secrets
    code = f"{_secrets.randbelow(1000000):06d}"

    db_manager.invalidate_2fa_codes(key_id)
    db_manager.create_2fa_code(key_id, code, expiry_minutes=Config.TWO_FACTOR_CODE_EXPIRY_MINUTES)

    response = {
        '2fa_required': True,
        'email': email,
    }
    caller, _ = _optional_caller_key()
    if _delivers_for(key_id, caller):
        response['deliver'] = {'kind': 'login_code', 'code': code,
                               'expires_at': _expires_in(minutes=Config.TWO_FACTOR_CODE_EXPIRY_MINUTES)}
        logger.info(f"Login: '{email}' (key_id={key_id}) — 2FA code handed to key {caller['id']}")
    else:
        email_svc = EmailService()
        email_svc.send_2fa_code(
            email, key_record.get('name', ''), code,
            expiry_minutes=Config.TWO_FACTOR_CODE_EXPIRY_MINUTES,
            template=_resolve_template('2fa-code')
        )
        logger.info(f"Login: '{email}' (key_id={key_id}) — 2FA code sent")

    return response, 200


@api.route('/login/2fa', methods=['POST'])
@validate_request(Login2FASchema)
def login_2fa(validated_data):
    """
    Complete login by verifying a 2FA code.

    Body: { "email": "...", "code": "...", "remember_device": true|false }

    On success, returns identity fields plus the decrypted API key. If
    remember_device is true, also returns a device_token to be stored as a
    long-lived cookie (TRUSTED_DEVICE_DAYS, default 28) — supplying this
    token on a future /login call will skip the 2FA step.
    """
    payload, status = _do_login_2fa(
        validated_data['email'], validated_data['code'], validated_data.get('remember_device', False))
    return jsonify(payload), status


def _do_login_2fa(email: str, code: str, remember_device: bool):
    """Check an emailed 2FA code. Returns (payload, status)."""
    email = email.strip().lower()
    code  = code.strip()

    key_record = db_manager.get_api_key_by_identifier(email)
    if not key_record or not key_record.get('active'):
        return {'error': 'Invalid email or code', 'status': 401}, 401

    key_id = key_record['id']

    code_record = db_manager.get_valid_2fa_code(key_id, code)
    if not code_record:
        return {'error': 'Invalid or expired verification code', 'status': 401}, 401

    db_manager.mark_2fa_code_used(code_record['id'])

    from key_crypto import KeyCrypto
    from config import Config
    crypto = KeyCrypto(Config.SECRET_KEY)
    plaintext_key = crypto.decrypt(key_record['key_enc'])

    response = _user_identity_response(key_record, plaintext_key)

    if remember_device:
        import secrets as _secrets
        device_token = _secrets.token_urlsafe(32)
        db_manager.create_trusted_device(key_id, device_token, expiry_days=Config.TRUSTED_DEVICE_DAYS)
        response['device_token'] = device_token
        response['device_token_expires_days'] = Config.TRUSTED_DEVICE_DAYS

    logger.info(f"Login: '{email}' (key_id={key_id}) — 2FA verified")
    return response, 200


@api.route('/password/forgot', methods=['POST'])
def password_forgot():
    """
    Request a password reset email.

    Body: { "email": "..." }

    Always returns the same success response regardless of whether the
    email is registered — prevents account enumeration.

    If the email is found and active, a reset token is generated and the
    password-reset-required email is sent containing a link to
    /set-password.php?t=TOKEN on the portal.
    """
    import secrets as _secrets

    data  = request.get_json(silent=True) or {}
    email = (data.get('email') or '').strip().lower()

    # Validate email format minimally
    if not email or '@' not in email:
        return _error('A valid email address is required', 400)

    caller, error = _optional_caller_key()
    if error:
        return error
    raw_links = data.get('links')
    if raw_links is not None and not isinstance(raw_links, dict):
        return _error('links must be an object', 400)
    links, error = _check_links(raw_links, caller)
    if error:
        return error

    _generic = {'message': 'If that email address is registered, a password reset link has been sent.'}

    key_record = db_manager.get_api_key_by_identifier(email)
    if not key_record or not key_record.get('active'):
        return jsonify(_generic)

    key_id = key_record['id']

    token = _secrets.token_urlsafe(32)
    db_manager.create_email_verification(
        api_key_id=key_id,
        email=email,
        token=token,
    )
    via_key_id = caller['id'] if caller and caller.get('key_type') == 'domain' else None
    db_manager.save_token_links(token, links, via_key_id)

    if _delivers_for(key_id, caller):
        logger.info(f"Password reset for '{email}' (key_id={key_id}) handed to key {caller['id']}")
        return jsonify({**_generic, 'deliver': {'kind': 'password_reset', 'token': token,
                                                'expires_at': _expires_in(hours=24)}})
    try:
        email_svc = EmailService()
        email_svc.send_password_reset_required(
            email,
            key_record.get('name', ''),
            token,
            template=_resolve_template('password-reset-required'),
            url=_link_url(links, 'set_password', token),
        )
        logger.info(f"Password reset requested for '{email}' (key_id={key_id})")
    except Exception as e:
        logger.error(f"Failed to send password reset email to '{email}': {e}")

    return jsonify(_generic)


@api.route('/password/set', methods=['POST'])
@validate_request(SetPasswordSchema)
def set_password(validated_data):
    """
    Set or change a password.

    Either:
      - token        — from a set-password / password-reset email
                       (used for first-time setup or admin-forced resets)
      - email + current_password — normal in-portal password change

    Body always includes new_password (min 8 characters).

    On success, clears must_change_password and invalidates any trusted
    devices for the account (a password change should require fresh 2FA).
    """
    from werkzeug.security import generate_password_hash, check_password_hash

    token            = validated_data.get('token')
    email            = validated_data.get('email')
    current_password = validated_data.get('current_password')
    new_password     = validated_data['new_password']

    key_record = None

    if token:
        record = db_manager.get_email_verification(token)
        if not record:
            return _error('Invalid or expired token', 400)
        key_record = db_manager.get_api_key_by_id(record['api_key_id'])
        if not key_record:
            return _error('Key record not found', 500)
        db_manager.mark_email_verification_used(token)

    elif email and current_password:
        email = email.strip().lower()
        key_record = db_manager.get_api_key_by_identifier(email)
        if not key_record or not key_record.get('active'):
            return _error('Invalid email or password', 401)
        if not key_record.get('password_hash') or not check_password_hash(key_record['password_hash'], current_password):
            return _error('Invalid email or password', 401)

    else:
        return _error('Either token, or email and current_password, are required', 400)

    key_id          = key_record['id']
    is_new_account  = token is not None  # token path = first-time setup
    # An account whose own site sends its emails gets them from the site, not from here.
    if is_new_account:
        caller, _ = _optional_caller_key()
        if _delivers_for(key_id, caller):
            is_new_account = False

    new_hash = generate_password_hash(new_password)
    db_manager.update_api_key(key_id, password_hash=new_hash, must_change_password=0)
    db_manager.delete_trusted_devices_for_key(key_id)

    logger.info(f"Password set for key_id={key_id} ('{key_record.get('identifier')}')")

    # For first-time account setup (token path), send the Account Activated email
    # containing the decrypted API key. This is the one and only time the key is
    # delivered to the user — after this it lives encrypted in the database and is
    # decrypted transparently on login.
    if is_new_account:
        try:
            from key_crypto import KeyCrypto
            from config import Config
            crypto    = KeyCrypto(Config.SECRET_KEY)
            plaintext = crypto.decrypt(key_record['key_enc'])

            email_svc = EmailService()
            email_svc.send_user_key_activated(
                key_record['identifier'],
                key_record.get('name', ''),
                plaintext,
                template=_resolve_template('user-activated'),
            )
            logger.info(f"Account activated email sent to '{key_record['identifier']}' (key_id={key_id})")
        except Exception as e:
            logger.error(f"Failed to send account activated email (key_id={key_id}): {e}")

    return jsonify({
        'message': 'Password set successfully. Please log in.',
    })


# ---------------------------------------------------------------------------
# Admin — Email templates
# ---------------------------------------------------------------------------

_TEMPLATE_CONTENT_DEFAULTS = {
    'test': {
        'subject':     'Test email from ephemeralREST',
        'header_text': 'Test Email',
        'body_text':   'This is a test email from ephemeralREST.\n\nYour SMTP configuration is working correctly.',
        'footer_text': 'ephemeralREST',
    },
    'registration-verification': {
        'subject':     'Verify your email address',
        'header_text': 'Verify Your Email',
        'body_text':   'Hi {name},\n\nThank you for registering. Click the link below to verify your email address:\n\n{verify_url}\n\nThis link expires in 24 hours.\n\nIf you did not request this, you can safely ignore this email.',
        'footer_text': 'ephemeralREST',
    },
    'invitation': {
        'subject':     "You're invited to set up your account",
        'header_text': "You're Invited",
        'body_text':   "Hi {name},\n\nAn administrator has invited you to set up an account, which gives you your own API key.\n\nClick the link below to accept and confirm your email address:\n\n{invite_url}\n\nThis link expires in 7 days. After that you'll be emailed a link to choose a password, and then your API key.\n\nIf you weren't expecting this, you can safely ignore this email.",
        'footer_text': 'ephemeralREST',
    },
    'key-rotated': {
        'subject':     'Your API key has been rotated',
        'header_text': 'API Key Rotated',
        'body_text':   'Hi {name},\n\nYour API key for {identifier} has been rotated.\n\nNew key:\n\n{api_key}\n\nSave this key — it will not be shown again.',
        'footer_text': 'ephemeralREST',
    },
    'key-rotated-notice': {
        'subject':     'Your API key was replaced',
        'header_text': 'API Key Replaced',
        'body_text':   "Hi {name},\n\nThe API key for {identifier} was replaced on {date}. The old key no longer works.\n\nIf you replaced it, there's nothing more to do. If you didn't, log in and replace it again straight away, then change your password.",
        'footer_text': 'ephemeralREST',
    },
    'user-activated': {
        'subject':     'Your API key is ready',
        'header_text': 'API Key Activated',
        'body_text':   'Hi {name},\n\nYour email has been verified and your API key is now active.\n\nYour API key:\n\n{api_key}\n\nSave this key — it will not be shown again.',
        'footer_text': 'ephemeralREST',
    },
    'set-password': {
        'subject':     'Set your password — ephemeralREST',
        'header_text': 'Set Your Password',
        'body_text':   'Hi {name},\n\nYour email has been verified. Click the link below to set a password for your account:\n\n{set_password_url}\n\nThis link expires in 24 hours.',
        'footer_text': 'ephemeralREST',
    },
    'password-reset-required': {
        'subject':     'Please reset your password — ephemeralREST',
        'header_text': 'Password Reset Required',
        'body_text':   'Hi {name},\n\nAn administrator has requested that you set a new password for your account.\n\nClick the link below to set a new password:\n\n{set_password_url}\n\nThis link expires in 24 hours.',
        'footer_text': 'ephemeralREST',
    },
    '2fa-code': {
        'subject':     'Your login verification code',
        'header_text': 'Verification Code',
        'body_text':   'Hi {name},\n\nYour verification code is:\n\n{code}\n\nThis code expires in {expiry_minutes} minutes. If you did not attempt to log in, you can ignore this email.',
        'footer_text': 'ephemeralREST',
    },
}

_TEMPLATE_APPEARANCE_DEFAULTS = {
    'bg_color':      '#f4f4f4',
    'panel_color':   '#ffffff',
    'text_color':    '#1a1a1a',
    'content_width': 600,
    'header_align':  'left',
}


def _resolve_template(name: str) -> dict:
    """Merge DB overrides onto hardcoded defaults for a named template."""
    defaults = {**_TEMPLATE_APPEARANCE_DEFAULTS, **_TEMPLATE_CONTENT_DEFAULTS.get(name, {})}
    stored   = db_manager.get_email_template(name)
    if stored:
        for k, v in stored.items():
            if k not in ('id', 'name', 'updated_at') and v is not None:
                defaults[k] = v
    elif name == 'invitation':
        # Until it's been changed itself, it looks like the email it stands in for, so it
        # matches on a server whose emails were styled before there were invitations.
        like = _resolve_template('registration-verification')
        defaults.update({k: like[k] for k in _EMAIL_LOOK})
    return defaults


_EMAIL_COLORS = ('bg_color', 'panel_color', 'text_color')
_EMAIL_LOOK = (*_EMAIL_COLORS, 'content_width', 'header_align', 'footer_text')


def _email_look() -> dict:
    """The look and footer most emails have, whether every email has them, and the header."""
    from collections import Counter
    used = Counter(
        tuple(str(t[k]).lower() if k in _EMAIL_COLORS else t[k] for k in _EMAIL_LOOK)
        for t in map(_resolve_template, _TEMPLATE_CONTENT_DEFAULTS)
    )
    look, _ = used.most_common(1)[0]
    header = db_manager.get_email_header()
    return {
        **dict(zip(_EMAIL_LOOK, look)),
        'same': len(used) == 1,
        'header': header and {
            'image': f"data:{header['content_type']};base64,{header['image']}",
            'image_width': header['image_width'], 'image_height': header['image_height'],
            'width': header['width'],
        },
    }


@api.route('/admin/email-look', methods=['GET'])
def admin_get_email_look():
    """The header image, colours and footer that emails use."""
    user = getattr(g, 'user', None) or {}
    if not user.get('admin'):
        return _error('Admin access required', 403)
    return jsonify(_email_look())


@api.route('/admin/email-look', methods=['POST'])
def admin_set_email_look():
    """
    Set the look of every email at once: any of bg_color, panel_color, text_color, content_width,
    header_align, footer_text and header. Everything is checked before anything is saved. The rest of the wording isn't touched.

    header: {"image": base64 PNG, JPEG or GIF, "width": pixels} for a new image, {"width": pixels}
    to resize the one there, or null to take it away.
    """
    import email_header
    user = getattr(g, 'user', None) or {}
    if not user.get('admin'):
        return _error('Admin access required', 403)
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        data = {}
    look = {k: data[k] for k in _EMAIL_LOOK if k in data}
    if not look and 'header' not in data:
        return _error(f"Give at least one of {', '.join(_EMAIL_LOOK)} and header", 400)
    for key in _EMAIL_COLORS:
        if key in look and not (isinstance(look[key], str) and re.fullmatch(r'#[0-9a-fA-F]{6}', look[key])):
            return _error(f'{key} must be a colour like #1a2b3c', 400)
    if 'content_width' in look and (type(look['content_width']) is not int or not 320 <= look['content_width'] <= 1200):
        return _error('The email width must be a whole number from 320 to 1200', 400)
    if 'header_align' in look and look['header_align'] not in ('left', 'center'):
        return _error('header_align must be left or center', 400)
    if 'footer_text' in look and not (isinstance(look['footer_text'], str) and len(look['footer_text']) <= 2000):
        return _error('The footer must be text, up to 2000 characters', 400)

    header = data.get('header')
    if header is not None:
        if not isinstance(header, dict):
            return _error('header must be an object with an image, or null to take it away', 400)
        try:
            if header.get('image') is None:
                stored = db_manager.get_email_header()
                if not stored:
                    return _error('There is no header image to resize. Send one as image.', 400)
                header = {**stored, 'width': email_header.display_width(header.get('width'), stored['image_width'])}
            else:
                raw = email_header.decode(header['image'])
                kind, width, height = email_header.inspect(raw)
                header = {'content_type': kind, 'image': base64.b64encode(raw).decode('ascii'),
                          'image_width': width, 'image_height': height,
                          'width': email_header.display_width(header.get('width'), width)}
        except email_header.BadImage as e:
            return _error(str(e), 400)

    if look:
        for name in _TEMPLATE_CONTENT_DEFAULTS:
            db_manager.set_email_template(name, look)
    if 'header' in data:
        db_manager.set_email_header(header)
    return jsonify({'message': 'Every email now has this look', **_email_look()})


@api.route('/admin/email-templates/<name>', methods=['GET'])
def admin_get_email_template(name):
    """Return the resolved template (DB overrides merged onto defaults)."""
    user = getattr(g, 'user', None) or {}
    if not user.get('admin'):
        return _error('Admin access required', 403)
    if name not in _TEMPLATE_CONTENT_DEFAULTS:
        return _error(f"Unknown template '{name}'", 404)
    return jsonify(_resolve_template(name))


@api.route('/admin/email-templates/<name>', methods=['POST'])
def admin_set_email_template(name):
    """Save appearance and content overrides for a named template."""
    user = getattr(g, 'user', None) or {}
    if not user.get('admin'):
        return _error('Admin access required', 403)
    if name not in _TEMPLATE_CONTENT_DEFAULTS:
        return _error(f"Unknown template '{name}'", 404)
    data = request.get_json(silent=True) or {}
    ok   = db_manager.set_email_template(name, data)
    if not ok:
        return _error('No valid fields provided', 400)
    return jsonify({'message': f"Template '{name}' saved", 'template': _resolve_template(name)})


@api.route('/admin/email-templates/<name>/reset', methods=['POST'])
def admin_reset_email_template(name):
    """Delete DB overrides for a named template, reverting to code defaults."""
    user = getattr(g, 'user', None) or {}
    if not user.get('admin'):
        return _error('Admin access required', 403)
    if name not in _TEMPLATE_CONTENT_DEFAULTS:
        return _error(f"Unknown template '{name}'", 404)
    db_manager.reset_email_template(name)
    return jsonify({'message': f"Template '{name}' reset to defaults", 'template': _resolve_template(name)})


# ---------------------------------------------------------------------------
# Admin — Key admin promotion
# ---------------------------------------------------------------------------

@api.route('/admin/keys/<int:key_id>/set-admin', methods=['POST'])
def admin_set_key_admin(key_id):
    """Grant or revoke admin status on a key."""
    user = getattr(g, 'user', None)
    if not user or not user.get('admin'):
        return _error('Admin access required', 403)

    data  = request.get_json(silent=True) or {}
    admin = bool(data.get('admin', False))

    # Only gates granting admin status, not revoking it — a lockdown on
    # promotion shouldn't also block someone demoting a compromised or
    # over-privileged key. Enforced here, not just hidden in the portal
    # UI, since the portal-only check was bypassable by calling this
    # endpoint directly with any valid admin key.
    from config import Config
    if admin and not Config.ALLOW_ADMIN_PROMOTION:
        return _error('Admin promotion is disabled on this deployment (ALLOW_ADMIN_PROMOTION=false)', 403)

    if key_id == int(user.get('id', 0)):
        return _error('You cannot modify your own admin status', 400)

    if not admin and db_manager.count_admin_keys() <= 1:
        return _error('Cannot remove the last admin key', 400)

    key_record = db_manager.get_api_key_by_id(key_id)
    if not key_record:
        return _error('Key not found', 404)

    db_manager.set_key_admin(key_id, admin)
    logger.info(
        f"Admin [{user.get('identifier')}] {'granted' if admin else 'revoked'} "
        f"admin on key_id={key_id}"
    )
    return jsonify({'message': f"Admin {'granted' if admin else 'revoked'}", 'key_id': key_id, 'admin': admin})



@api.route('/me', methods=['GET'])
def me():
    """
    Return the identity and role of the authenticated key.
    Used by the admin portal to determine which role portal to show.

    Returns: id, name, identifier, key_type, admin, active, rate_limits
    """
    user = getattr(g, 'user', None)
    if not user:
        return _error('Unauthorized', 401)

    return jsonify({
        'id':          user.get('id'),
        'name':        user.get('name'),
        'identifier':  user.get('identifier'),
        'admin':       user.get('admin'),
        'active':      user.get('active'),
        'rate_limits': user.get('rate_limits'),
    })



# ---------------------------------------------------------------------------
# Admin — Key management endpoints
# ---------------------------------------------------------------------------

@api.route('/admin/keys', methods=['GET'])
def admin_list_keys():
    """
    List all API keys. Admin only.
    Optional query param: inactive — include disabled keys if set to '1'
    """
    user = getattr(g, 'user', {})
    if not user.get('admin'):
        return _error('Admin access required', 403)

    include_inactive = request.args.get('inactive', '0') == '1'
    keys = db_manager.get_all_api_keys(include_inactive=include_inactive)

    # Strip key_enc from response — never expose ciphertext
    for k in keys:
        k.pop('key_enc', None)

    return jsonify({
        'count': len(keys),
        'keys':  keys,
    })


@api.route('/admin/keys/<int:key_id>', methods=['GET'])
def admin_get_key(key_id):
    """Get a single key record by ID. Admin only."""
    user = getattr(g, 'user', {})
    if not user.get('admin'):
        return _error('Admin access required', 403)

    all_keys = db_manager.get_all_api_keys(include_inactive=True)
    record   = next((k for k in all_keys if k['id'] == key_id), None)

    if not record:
        return _error(f'Key {key_id} not found', 404)

    record.pop('key_enc', None)
    record['services'] = db_manager.get_key_services(key_id)
    return jsonify(record)


INVITATION_DAYS = 7


def _send_invitation(key_record: dict, links=None, via_key_id=None) -> bool:
    """Email someone the link that starts their account. Their earlier links stop working."""
    import secrets as _secrets
    token = _secrets.token_urlsafe(32)
    key_id, email = key_record['id'], key_record['identifier']
    db_manager.create_email_verification(api_key_id=key_id, email=email, token=token,
                                         expiry_hours=INVITATION_DAYS * 24)
    db_manager.save_token_links(token, links, via_key_id)
    sent = EmailService().send_invitation(email, key_record.get('name', ''), token,
                                          template=_resolve_template('invitation'),
                                          url=_link_url(links, 'verify', token))
    if sent:
        db_manager.retire_other_email_verifications(key_id, token)
    else:
        db_manager.mark_email_verification_used(token)
    return sent


_NO_EMAIL = "Email isn't set up, so an invitation can't be sent. Set it up on the Email page first."


@api.route('/admin/keys', methods=['POST'])
@validate_request(InviteSchema)
def admin_invite(validated_data):
    """
    Invite someone to have an account. Admin only, and works whatever ALLOW_REGISTRATION says.

    Body: { "name": "...", "email": "..." }

    They're emailed a link, and then do what anyone who registers does: confirm the address, choose
    a password, and get their key. Until then the account can't be used.
    """
    user = getattr(g, 'user', {})
    if not user.get('admin'):
        return _error('Admin access required', 403)

    email = validated_data['email'].strip().lower()
    name  = validated_data['name'].strip()
    if not name:
        return _error('Give their name', 400)

    existing = db_manager.get_api_key_by_identifier(email)
    if existing:
        if not existing.get('active') and not existing.get('password_hash'):
            return _error(f"{email} already has an account waiting to be set up. Open it to send the invitation again.", 409)
        return _error(f'{email} already has an account', 409)
    if not EmailService().enabled:
        return _error(_NO_EMAIL, 409)

    from key_crypto import KeyCrypto
    from config import Config
    crypto    = KeyCrypto(Config.SECRET_KEY)
    plaintext = KeyCrypto.generate_key()
    key_id = db_manager.create_api_key(
        name=name, identifier=email, key_enc=crypto.encrypt(plaintext), key_prefix=crypto.prefix(plaintext),
        admin=False, active=False,
    )
    if not _send_invitation(db_manager.get_api_key_by_id(key_id)):
        db_manager.delete_api_key(key_id)
        return _error("The invitation couldn't be sent, so no account was made. "
                      "Check the settings on the Email page: a test email from there shows what's wrong.", 502)

    import sites
    sites.record('invite', 'key', key_id, email)
    g.audit_done = True
    logger.info(f"Admin [{user.get('identifier')}] invited '{email}' (key_id={key_id})")
    return jsonify({'id': key_id, 'email': email, 'message': f'Invitation sent to {email}',
                    'expires_at': _expires_in(hours=INVITATION_DAYS * 24)}), 201


@api.route('/admin/keys/<int:key_id>/invite', methods=['POST'])
def admin_invite_again(key_id):
    """Send the invitation again to someone who hasn't set up their account. The earlier link stops
    working. Also for someone who registered but never confirmed their address. Admin only."""
    user = getattr(g, 'user', {})
    if not user.get('admin'):
        return _error('Admin access required', 403)
    key_record = db_manager.get_api_key_by_id(key_id)
    if not key_record or key_record.get('key_type') == 'domain':
        return _error(f'Key {key_id} not found', 404)
    if key_record.get('active') or key_record.get('password_hash'):
        return _error('This account is already set up', 409)
    if not EmailService().enabled:
        return _error(_NO_EMAIL, 409)
    # Someone who signed up in a connected app carries on there.
    before = db_manager.latest_email_verification_token(key_id)
    extras = db_manager.get_token_links(before) if before else {'links': None, 'via_key_id': None}
    if not _send_invitation(key_record, extras['links'], extras['via_key_id']):
        return _error("The invitation couldn't be sent. Check the settings on the Email page: "
                      "a test email from there shows what's wrong.", 502)
    logger.info(f"Admin [{user.get('identifier')}] invited '{key_record['identifier']}' again (key_id={key_id})")
    return jsonify({'message': f"Invitation sent to {key_record['identifier']}",
                    'expires_at': _expires_in(hours=INVITATION_DAYS * 24)})


def _protect_own_key(user, key_id: int, action: str):
    """Refuse to let an administrator lock themselves (or everyone) out."""
    if str(key_id) == str(user.get('id')):
        return _error(f'You cannot {action} your own key', 400)
    record = db_manager.get_api_key_by_id(key_id)
    if record and record.get('admin') and record.get('active') and db_manager.count_admin_keys() <= 1:
        return _error(f'Cannot {action} the last admin key', 400)
    return None


@api.route('/admin/keys/<int:key_id>/disable', methods=['POST'])
def admin_disable_key(key_id):
    """Deactivate an API key. Admin only."""
    user = getattr(g, 'user', {})
    if not user.get('admin'):
        return _error('Admin access required', 403)

    refused = _protect_own_key(user, key_id, 'disable')
    if refused:
        return refused

    updated = db_manager.update_api_key(key_id, active=0)
    if not updated:
        return _error(f'Key {key_id} not found', 404)

    logger.info(f"Admin disabled key {key_id}")
    return jsonify({'message': f'Key {key_id} disabled'})


@api.route('/admin/keys/<int:key_id>/enable', methods=['POST'])
def admin_enable_key(key_id):
    """Reactivate a disabled API key. Admin only."""
    user = getattr(g, 'user', {})
    if not user.get('admin'):
        return _error('Admin access required', 403)

    updated = db_manager.update_api_key(key_id, active=1)
    if not updated:
        return _error(f'Key {key_id} not found', 404)

    logger.info(f"Admin enabled key {key_id}")
    return jsonify({'message': f'Key {key_id} enabled'})


@api.route('/admin/keys/<int:key_id>/force-password-reset', methods=['POST'])
def admin_force_password_reset(key_id):
    """
    Require a user to set a new password before they can log in again.

    Sets must_change_password=1, clears any trusted-device tokens, and
    emails the user a link to /password/set. Admin only.
    """
    import secrets as _secrets

    user = getattr(g, 'user', {})
    if not user.get('admin'):
        return _error('Admin access required', 403)

    key_record = db_manager.get_api_key_by_id(key_id)
    if not key_record:
        return _error(f'Key {key_id} not found', 404)

    db_manager.update_api_key(key_id, must_change_password=1)
    db_manager.delete_trusted_devices_for_key(key_id)

    token = _secrets.token_urlsafe(32)
    db_manager.create_email_verification(
        api_key_id=key_id,
        email=key_record['identifier'],
        token=token,
    )

    email_svc = EmailService()
    sent = email_svc.send_password_reset_required(
        key_record['identifier'], key_record.get('name', ''), token,
        template=_resolve_template('password-reset-required')
    )

    logger.info(f"Admin [{user.get('identifier')}] forced password reset for key_id={key_id}")

    return jsonify({
        'message':    f'Password reset required for key {key_id}',
        'key_id':     key_id,
        'email_sent': bool(sent),
    })


@api.route('/admin/keys/<int:key_id>/rotate', methods=['POST'])
def admin_rotate_key(key_id):
    """
    Generate a new plaintext key for an existing record. Admin only.
    Returns the new plaintext key once — it cannot be retrieved again.
    """
    user = getattr(g, 'user', {})
    if not user.get('admin'):
        return _error('Admin access required', 403)

    record = db_manager.get_api_key_by_id(key_id)
    if not record:
        return _error(f'Key {key_id} not found', 404)

    from key_crypto import KeyCrypto
    from config import Config

    crypto    = KeyCrypto(Config.SECRET_KEY)
    plaintext = KeyCrypto.generate_key()
    key_enc   = crypto.encrypt(plaintext)
    prefix    = crypto.prefix(plaintext)

    updated = db_manager.update_api_key(key_id, key_enc=key_enc, key_prefix=prefix)
    if not updated:
        return _error(f'Failed to update key {key_id}', 500)

    logger.info(f"Admin rotated key {key_id} (identifier={record['identifier']})")

    # Determine the contact email for this key
    # Domain keys: use registration contact_email; user keys: identifier is the email
    to_email = None
    to_email = record.get('identifier')  # identifier is always the email address

    if to_email:
        email_svc = EmailService()
        email_svc.send_key_rotated(to_email, record.get('name', ''), record['identifier'], plaintext, template=_resolve_template('key-rotated'))
        logger.info(f"Key rotation email sent to '{to_email}' (key_id={key_id})")

    return jsonify({
        'message':    f'Key rotated for {record["identifier"]}',
        'key_id':     key_id,
        'identifier': record['identifier'],
        'key_prefix': prefix,
        'api_key':    plaintext,
        'warning':    'Save this key — it will not be shown again',
    })


@api.route('/admin/keys/<int:key_id>/limits', methods=['POST'])
def admin_set_key_limits(key_id):
    """
    Set rate limits for a specific key. Admin only.
    Pass null for any field to revert to class default.

    Body: rate_per_minute, rate_per_hour, rate_per_day
    """
    user = getattr(g, 'user', {})
    if not user.get('admin'):
        return _error('Admin access required', 403)

    data = request.get_json(silent=True) or {}
    updates = {}
    for field in ('rate_per_minute', 'rate_per_hour', 'rate_per_day'):
        if field in data:
            val = data[field]
            updates[field] = int(val) if val is not None else None

    if not updates:
        return _error('No limit fields provided', 400)

    updated = db_manager.update_api_key(key_id, **updates)
    if not updated:
        return _error(f'Key {key_id} not found', 404)

    return jsonify({'message': 'Rate limits updated', 'updates': updates})


@api.route('/admin/keys/<int:key_id>/output', methods=['POST'])
def admin_set_key_output(key_id):
    """
    Set or clear the output configuration for a key. Admin only.
    Pass null for output_config to revert to server defaults.

    Body: { "output_config": { ... } | null }
    """
    user = getattr(g, 'user', {})
    if not user.get('admin'):
        return _error('Admin access required', 403)

    data       = request.get_json(silent=True) or {}
    output_cfg = data.get('output_config')

    updated = db_manager.update_api_key(key_id, output_config=output_cfg)
    if not updated:
        return _error(f'Key {key_id} not found', 404)

    return jsonify({'message': 'Output config updated'})


@api.route('/admin/keys/<int:key_id>', methods=['DELETE'])
def admin_delete_key(key_id):
    """Permanently delete a key record. Admin only."""
    user = getattr(g, 'user', {})
    if not user.get('admin'):
        return _error('Admin access required', 403)

    refused = _protect_own_key(user, key_id, 'delete')
    if refused:
        return refused

    deleted = db_manager.delete_api_key(key_id)
    if not deleted:
        return _error(f'Key {key_id} not found', 404)

    logger.info(f"Admin deleted key {key_id}")
    return jsonify({'message': f'Key {key_id} permanently deleted'})



# ---------------------------------------------------------------------------
# Admin — Federated service access endpoints
#
# Lets a key be granted access to companion services that check this
# database directly (see ARCHITECTURE.md, "Federated service access").
# Service names are free text chosen by whoever operates the companion
# service — nothing here is specific to any particular deployment.
# ---------------------------------------------------------------------------

@api.route('/admin/keys/<int:key_id>/services', methods=['GET'])
def admin_get_key_services(key_id):
    """List the federated services a key is granted access to. Admin only."""
    user = getattr(g, 'user', {})
    if not user.get('admin'):
        return _error('Admin access required', 403)

    if not db_manager.get_api_key_by_id(key_id):
        return _error(f'Key {key_id} not found', 404)

    return jsonify({'key_id': key_id, 'services': db_manager.get_key_services(key_id)})


@api.route('/admin/keys/<int:key_id>/services', methods=['POST'])
def admin_grant_key_services(key_id):
    """
    Grant a key access to one or more federated services. Admin only.
    Idempotent — services the key already has are left as-is.

    Body: { "services": ["service-a", "service-b", ...] }
    """
    user = getattr(g, 'user', {})
    if not user.get('admin'):
        return _error('Admin access required', 403)

    if not db_manager.get_api_key_by_id(key_id):
        return _error(f'Key {key_id} not found', 404)

    data     = request.get_json(silent=True) or {}
    services = data.get('services')
    if not isinstance(services, list) or not all(isinstance(s, str) and s.strip() for s in services):
        return _error('Body must include "services": a non-empty list of service name strings', 400)

    current = db_manager.grant_key_services(key_id, services)
    logger.info(f"Admin [{user.get('identifier')}] granted key_id={key_id} access to: {services}")
    return jsonify({'message': 'Service access granted', 'key_id': key_id, 'services': current})


@api.route('/admin/keys/<int:key_id>/services', methods=['PUT'])
def admin_set_key_services(key_id):
    """
    Replace a key's entire set of federated service grants. Admin only.
    Services not in the list are revoked; missing ones are added. Pass an
    empty list to revoke all of a key's service access.

    Body: { "services": ["service-a", "service-b", ...] }
    """
    user = getattr(g, 'user', {})
    if not user.get('admin'):
        return _error('Admin access required', 403)

    if not db_manager.get_api_key_by_id(key_id):
        return _error(f'Key {key_id} not found', 404)

    data     = request.get_json(silent=True) or {}
    services = data.get('services')
    if not isinstance(services, list) or not all(isinstance(s, str) and s.strip() for s in services):
        return _error('Body must include "services": a list of service name strings (may be empty)', 400)

    current = db_manager.set_key_services(key_id, services)
    logger.info(f"Admin [{user.get('identifier')}] set key_id={key_id} services to: {services}")
    return jsonify({'message': 'Service access updated', 'key_id': key_id, 'services': current})


@api.route('/admin/keys/<int:key_id>/services/revoke', methods=['POST'])
def admin_revoke_key_services(key_id):
    """
    Revoke a key's access to one or more federated services. Admin only.

    Body: { "services": ["service-a", "service-b", ...] }
    """
    user = getattr(g, 'user', {})
    if not user.get('admin'):
        return _error('Admin access required', 403)

    if not db_manager.get_api_key_by_id(key_id):
        return _error(f'Key {key_id} not found', 404)

    data     = request.get_json(silent=True) or {}
    services = data.get('services')
    if not isinstance(services, list) or not all(isinstance(s, str) and s.strip() for s in services):
        return _error('Body must include "services": a non-empty list of service name strings', 400)

    current = db_manager.revoke_key_services(key_id, services)
    logger.info(f"Admin [{user.get('identifier')}] revoked key_id={key_id} access to: {services}")
    return jsonify({'message': 'Service access revoked', 'key_id': key_id, 'services': current})


@api.route('/admin/services/<service>/keys', methods=['GET'])
def admin_list_service_keys(service):
    """List active keys currently granted access to a given service. Admin only."""
    user = getattr(g, 'user', {})
    if not user.get('admin'):
        return _error('Admin access required', 403)

    keys = db_manager.get_keys_for_service(service)
    return jsonify({'service': service, 'count': len(keys), 'keys': keys})



# ---------------------------------------------------------------------------
# Admin — Federated service registry
#
# Admin-curated list of known federated services, so the portal (and
# key_manager.py) can present a real list instead of free text. Grants
# themselves are unaffected by this — see the endpoints above.
# ---------------------------------------------------------------------------

@api.route('/admin/federated-services', methods=['GET'])
def admin_list_federated_services():
    """List registered federated services. Admin only. ?active=1 to filter."""
    user = getattr(g, 'user', {})
    if not user.get('admin'):
        return _error('Admin access required', 403)

    active_only = request.args.get('active') == '1'
    services = db_manager.get_federated_services(active_only=active_only)
    return jsonify({'count': len(services), 'services': services})


@api.route('/admin/federated-services', methods=['POST'])
def admin_create_federated_service():
    """
    Register a new federated service. Admin only.

    Body: { "slug": "...", "display_name": "...", "description": "...",
            "base_url": "..." }
    slug and display_name are required; description and base_url optional.
    """
    user = getattr(g, 'user', {})
    if not user.get('admin'):
        return _error('Admin access required', 403)

    data         = request.get_json(silent=True) or {}
    slug         = (data.get('slug') or '').strip()
    display_name = (data.get('display_name') or '').strip()
    description  = data.get('description')
    base_url     = data.get('base_url')

    if not slug or not display_name:
        return _error('Body must include non-empty "slug" and "display_name"', 400)
    if len(slug) > 32:
        return _error('"slug" must be 32 characters or fewer', 400)

    if db_manager.get_federated_service_by_slug(slug):
        return _error(f"A service with slug '{slug}' already exists", 409)

    service_id = db_manager.create_federated_service(slug, display_name, description, base_url)
    logger.info(f"Admin [{user.get('identifier')}] registered federated service: {slug}")
    return jsonify(db_manager.get_federated_service(service_id)), 201


@api.route('/admin/federated-services/<int:service_id>', methods=['GET'])
def admin_get_federated_service(service_id):
    """Fetch one registered federated service. Admin only."""
    user = getattr(g, 'user', {})
    if not user.get('admin'):
        return _error('Admin access required', 403)

    service = db_manager.get_federated_service(service_id)
    if not service:
        return _error(f'Federated service {service_id} not found', 404)
    return jsonify(service)


@api.route('/admin/federated-services/<int:service_id>', methods=['PUT'])
def admin_update_federated_service(service_id):
    """
    Update a registered federated service's editable fields. Admin only.
    Only fields present in the body are changed; slug itself is immutable
    (delete and re-register under a new slug if it truly needs to change,
    since api_key_services grants reference it by that string).

    Body: any of { "display_name", "description", "base_url", "active" }
    """
    user = getattr(g, 'user', {})
    if not user.get('admin'):
        return _error('Admin access required', 403)

    if not db_manager.get_federated_service(service_id):
        return _error(f'Federated service {service_id} not found', 404)

    data = request.get_json(silent=True) or {}
    if not data:
        return _error('Body must include at least one field to update', 400)

    updated = db_manager.update_federated_service(
        service_id,
        display_name=data.get('display_name'),
        description=data.get('description'),
        base_url=data.get('base_url'),
        active=data.get('active'),
    )
    if not updated:
        return _error('No recognised fields to update', 400)

    logger.info(f"Admin [{user.get('identifier')}] updated federated service id={service_id}")
    return jsonify(db_manager.get_federated_service(service_id))


@api.route('/admin/federated-services/<int:service_id>', methods=['DELETE'])
def admin_delete_federated_service(service_id):
    """
    Permanently remove a service from the registry. Admin only.
    Existing grants for it are left alone by default — pass
    ?remove_grants=1 to also revoke every key's access to it. Prefer
    PUT .../active=false over this for most cases (see database.py's
    delete_federated_service docstring).
    """
    user = getattr(g, 'user', {})
    if not user.get('admin'):
        return _error('Admin access required', 403)

    remove_grants = request.args.get('remove_grants') == '1'
    deleted = db_manager.delete_federated_service(service_id, remove_grants=remove_grants)
    if not deleted:
        return _error(f'Federated service {service_id} not found', 404)

    logger.info(
        f"Admin [{user.get('identifier')}] deleted federated service id={service_id} "
        f"(remove_grants={remove_grants})"
    )
    return jsonify({'message': f'Federated service {service_id} deleted'})



@api.route('/admin/class-limits', methods=['GET'])
def admin_get_class_limits():
    """Get the default rate limits applied to all keys. Admin only."""
    user = getattr(g, 'user', {})
    if not user.get('admin'):
        return _error('Admin access required', 403)

    limits = db_manager.get_key_class_limits('user')
    return jsonify(limits)


@api.route('/admin/class-limits', methods=['POST'])
def admin_set_class_limits():
    """
    Set rate limits for a key class. Admin only.
    Body: key_type, rate_per_minute, rate_per_hour, rate_per_day
    """
    user = getattr(g, 'user', {})
    if not user.get('admin'):
        return _error('Admin access required', 403)

    data = request.get_json(silent=True) or {}

    try:
        rpm = int(data['rate_per_minute'])
        rph = int(data['rate_per_hour'])
        rpd = int(data['rate_per_day'])
    except (KeyError, TypeError, ValueError):
        return _error('rate_per_minute, rate_per_hour, and rate_per_day are required integers', 400)

    db_manager.set_key_class_limits('user', rpm, rph, rpd)
    logger.info(f"Admin updated class limits: {rpm}/min {rph}/hr {rpd}/day")

    return jsonify({
        'message':         'Class limits updated',
        'rate_per_minute': rpm,
        'rate_per_hour':   rph,
        'rate_per_day':    rpd,
    })




# How someone likes the web app to look: the same choices as the Studio Apps. The colours they lead
# to are worked out in the browser (web/src/look.js).
_LOOK_CHOICES = {
    'mode':    ('light', 'dark', 'system'),
    'light':   ('own', 'linen', 'white', 'mist'),
    'dark':    ('own', 'navy', 'charcoal', 'black'),
    'buttons': ('left', 'right'),
}


@api.route('/me/look', methods=['GET', 'PUT', 'PATCH', 'DELETE'])
def me_look():
    """
    Your look for the web app; null is the standard one.
    PUT the whole look, PATCH {"mode"} to switch between light and dark, DELETE to go back.
    """
    user = getattr(g, 'user', None)
    if not user:
        return _error('Unauthorized', 401)
    key_id = int(user['id'])
    data   = request.get_json(silent=True)
    if request.method == 'DELETE':
        db_manager.set_account_look(key_id, None)
    elif request.method == 'PATCH':
        mode, look = data.get('mode') if isinstance(data, dict) else None, db_manager.get_account_look(key_id)
        if mode not in ('light', 'dark'):
            return _error('mode must be light or dark', 400)
        if look:
            db_manager.set_account_look(key_id, {**look, 'mode': mode})
    elif request.method == 'PUT':
        if not isinstance(data, dict) or set(data) != {*_LOOK_CHOICES, 'accent'}:
            return _error('A look has mode, light, dark, accent and buttons', 400)
        for name, choices in _LOOK_CHOICES.items():
            if data[name] not in choices:
                return _error(f"{name} must be one of: {', '.join(choices)}", 400)
        if not (isinstance(data['accent'], str) and re.fullmatch(r'app|[0-9a-f]{6}', data['accent'])):
            return _error('accent must be app, or six lower-case hex digits', 400)
        db_manager.set_account_look(key_id, data)
    return jsonify({'look': db_manager.get_account_look(key_id)})


@api.route('/me/output', methods=['GET'])
def me_get_output():
    """
    Return the current output configuration for the authenticated key.
    Returns the stored per-key config merged onto server defaults so the
    caller sees the full effective config, not just the overrides.
    """
    user = getattr(g, 'user', None)
    if not user:
        return _error('Unauthorized', 401)

    key_id = int(user.get('id', 0))
    record = db_manager.get_api_key_by_id(key_id)
    if not record:
        return _error('Key record not found', 404)

    stored   = record.get('output_config') or {}
    effective = OutputConfig.merge(stored)

    return jsonify({
        'key_id':     key_id,
        'identifier': user.get('identifier'),
        'stored':     stored,       # only the overrides saved against this key
        'effective':  effective,    # full resolved config (defaults + overrides)
        'defaults':   OutputConfig.as_dict(),
    })


@api.route('/admin/keys/<int:key_id>/output', methods=['GET'])
def admin_get_key_output(key_id):
    """
    Return the output configuration for a specific key. Admin only.
    Returns stored overrides, effective merged config, and server defaults.
    """
    user = getattr(g, 'user', {})
    if not user.get('admin'):
        return _error('Admin access required', 403)

    record = db_manager.get_api_key_by_id(key_id)
    if not record:
        return _error(f'Key {key_id} not found', 404)

    stored    = record.get('output_config') or {}
    effective = OutputConfig.merge(stored)

    return jsonify({
        'key_id':     key_id,
        'identifier': record.get('identifier'),
        'stored':     stored,
        'effective':  effective,
        'defaults':   OutputConfig.as_dict(),
    })


@api.route('/me/forget-device', methods=['POST'])
def me_forget_device():
    """
    Forget a trusted-device token for the currently authenticated user.

    Body: { "device_token": "..." }

    Used by the portal on logout to revoke the "remember this device"
    cookie. Always returns 200 even if the token was already invalid —
    forgetting an already-forgotten device is not an error.
    """
    user = getattr(g, 'user', None)
    if not user:
        return _error('Unauthorized', 401)

    data         = request.get_json(silent=True) or {}
    device_token = data.get('device_token', '').strip()

    if device_token:
        db_manager.delete_trusted_device(device_token)

    return jsonify({'message': 'Device forgotten'})


@api.route('/me/rotate', methods=['POST'])
def me_rotate():
    """
    Rotate the API key for the currently authenticated user.
    Generates a new key, updates the record, and returns the plaintext once.
    """
    user = getattr(g, 'user', None)
    if not user:
        return _error('Unauthorized', 401)

    key_id = int(user.get('id', 0))
    if not key_id:
        return _error('Could not determine key ID from session', 500)

    record = db_manager.get_api_key_by_id(key_id)
    if not record:
        return _error('Key record not found', 404)

    from key_crypto import KeyCrypto
    from config import Config

    crypto    = KeyCrypto(Config.SECRET_KEY)
    plaintext = KeyCrypto.generate_key()
    key_enc   = crypto.encrypt(plaintext)
    prefix    = crypto.prefix(plaintext)

    # Optional body: {"email_key": false} emails a notice without the new key (the app
    # showing it to the person instead). An X-Site-Key that's the account's home domain key,
    # delivering itself, sends nothing: the response says what to deliver.
    body      = request.get_json(silent=True) or {}
    email_key = body.get('email_key', True) is not False
    site_key  = request.headers.get('X-Site-Key')
    site      = None
    if site_key:
        from users import get_user_by_key
        site_user = get_user_by_key(site_key)
        site = db_manager.get_api_key_by_id(int(site_user['id'])) if site_user else None

    updated = db_manager.update_api_key(key_id, key_enc=key_enc, key_prefix=prefix)
    if not updated:
        return _error('Failed to rotate key', 500)

    logger.info(f"Self-rotated key {key_id} (identifier={record['identifier']})")

    response = {
        'message':    'Key rotated successfully',
        'key_id':     key_id,
        'identifier': record['identifier'],
        'key_prefix': prefix,
        'api_key':    plaintext,
        'warning':    'Save this key — it will not be shown again',
    }

    to_email = record.get('identifier')  # identifier is the email address for user keys
    if _delivers_for(key_id, site):
        response['deliver'] = {'kind': 'key_replaced'}
    elif to_email and '@' in to_email:
        email_svc = EmailService()
        if email_key:
            email_svc.send_key_rotated(to_email, record.get('name', ''), record['identifier'], plaintext, template=_resolve_template('key-rotated'))
        else:
            email_svc.send_key_rotated_notice(to_email, record.get('name', ''), record['identifier'],
                                              template=_resolve_template('key-rotated-notice'))
        logger.info(f"Key rotation email sent to '{to_email}' (key_id={key_id}, with key: {email_key})")

    return jsonify(response)


@api.route('/me/output', methods=['POST'])
def me_output():
    """
    Update the output configuration for the currently authenticated key.
    Body: { "output_config": { ... } | null }
    """
    user = getattr(g, 'user', None)
    if not user:
        return _error('Unauthorized', 401)

    key_id = int(user.get('id', 0))
    if not key_id:
        return _error('Could not determine key ID from session', 500)

    data       = request.get_json(silent=True) or {}
    output_cfg = data.get('output_config')

    updated = db_manager.update_api_key(key_id, output_config=output_cfg)
    if not updated:
        return _error('Failed to update output config', 500)

    return jsonify({'message': 'Output configuration updated'})



# ---------------------------------------------------------------------------
# Admin — SMTP configuration
# ---------------------------------------------------------------------------

@api.route('/admin/smtp', methods=['GET'])
def admin_get_smtp():
    """Return current SMTP configuration. Password is masked. Admin only."""
    user = getattr(g, 'user', {})
    if not user.get('admin'):
        return _error('Admin access required', 403)

    cfg = db_manager.get_smtp_config()

    # Mask password — return True/False to indicate whether it is set
    cfg['password_set'] = bool(cfg.get('password', '').strip())
    cfg.pop('password', None)

    return jsonify({'config': cfg, 'configured': bool(cfg.get('host') and cfg.get('user'))})


@api.route('/admin/smtp', methods=['POST'])
def admin_set_smtp():
    """
    Save SMTP configuration. Admin only.

    Body fields (all optional — only supplied fields are updated):
        host, port, user, password, from_addr,
        use_tls, use_ssl, admin_email, base_url
    """
    user = getattr(g, 'user', {})
    if not user.get('admin'):
        return _error('Admin access required', 403)

    data = request.get_json(silent=True) or {}

    allowed = {
        'host', 'port', 'user', 'password', 'from_addr',
        'use_tls', 'use_ssl', 'admin_email', 'base_url', 'portal_url',
    }
    config = {k: str(v) for k, v in data.items() if k in allowed}

    if not config:
        return _error('No valid SMTP fields provided', 400)

    db_manager.set_smtp_config(config)
    logger.info(f"SMTP config updated by admin (host={config.get('host', '—')})")

    return jsonify({'message': 'SMTP configuration saved'})


@api.route('/admin/smtp/test', methods=['POST'])
def admin_test_smtp():
    """
    Send a test email using the current SMTP configuration. Admin only.
    Body: { "to": "email@example.com" }
    """
    user = getattr(g, 'user', {})
    if not user.get('admin'):
        return _error('Admin access required', 403)

    data     = request.get_json(silent=True) or {}
    to_email = data.get('to', '').strip()

    if not to_email:
        return _error('to email address is required', 400)

    from email_service import EmailService
    svc = EmailService()

    if not svc.enabled:
        return _error(
            'SMTP is not configured. Set host, user, and password first.', 400
        )

    sent = svc.send_test_email(to_email, template=_resolve_template('test'))

    if sent:
        return jsonify({'message': f'Test email sent to {to_email}'})
    else:
        return _error('Failed to send test email — check server logs for details', 500)


@api.route('/admin/smtp', methods=['DELETE'])
def admin_clear_smtp():
    """Clear all SMTP configuration from the database. Admin only."""
    user = getattr(g, 'user', {})
    if not user.get('admin'):
        return _error('Admin access required', 403)

    db_manager.clear_smtp_config()
    logger.info("SMTP config cleared by admin")
    return jsonify({'message': 'SMTP configuration cleared'})


# ---------------------------------------------------------------------------
# Note: portal settings (site_name, session_timeout, trusted_device_days,
# allow_admin_promotion, portal_url, logout_redirect_url, site_version) used
# to be admin-editable here, backed by the portal_settings table. They're
# now config-only (see config.py's .env template) — deliberately not
# editable via the portal at all, since several of them are either
# deployment-time constants that don't need runtime editing, or security
# locks that shouldn't be changeable by anyone with mere portal access.
# database.py's get_portal_settings()/set_portal_settings()/
# reset_portal_setting() and the portal_settings table itself are left in
# place (unused by any route now) in case a genuinely different setting
# benefits from DB-backed editability in the future.
# ---------------------------------------------------------------------------


@api.route('/locations/resolve', methods=['POST'])
def locations_resolve():
    """Resolve a place name to its canonical place record with lat/lon and timezone."""
    try:
        data = request.get_json(silent=True)
        if not data or not data.get('place_name'):
            return _error('place_name is required', 400)

        place_name = str(data['place_name']).strip()
        if len(place_name) < 2:
            return _error('place_name must be at least 2 characters', 400)

        place, error = geocoding_service.resolve_place(place_name)
        if error:
            return jsonify({'success': False, 'error': error}), 400

        return jsonify({'success': True, 'place': place})

    except Exception as e:
        logger.error(f"Location resolve error: {str(e)}", exc_info=True)
        return jsonify({'success': False, 'error': f'Resolution failed: {str(e)}'}), 500




# ---------------------------------------------------------------------------
# Progression / solar arc output helpers
# ---------------------------------------------------------------------------

def _filter_to_natal_bodies(result_positions: dict, natal_positions: dict) -> dict:
    """
    Filter result_positions to only include bodies that are present
    (non-null) in the natal chart. Ensures progressions and directions
    never return bodies that weren't in the original calculation.
    """
    if not natal_positions or not result_positions:
        return result_positions
    natal_bodies = {k for k, v in natal_positions.items() if v is not None}
    return {k: v for k, v in result_positions.items() if k in natal_bodies}


# Helper functions

def _parse_datetime(datetime_str: str):
    """Parse datetime string in various formats"""
    try:
        return datetime.fromisoformat(datetime_str.replace('Z', '+00:00'))
    except ValueError:
        try:
            return datetime.strptime(datetime_str, '%Y-%m-%d %H:%M:%S')
        except ValueError:
            try:
                return datetime.strptime(datetime_str, '%Y-%m-%d')
            except ValueError:
                return None


def _convert_to_utc(dt: datetime, timezone_str: str, longitude: float = None):
    """
    Convert a datetime to UTC; return (UTC, local, note).

    A datetime with an offset is used as it is. A local (naive) one is read in the place's
    time zone with zoneinfo (the IANA database, historical daylight saving included). Not
    pytz: pytz drops every change before 13 Dec 1901, so before then it gave local mean time
    everywhere (London 1880 at -0:01 instead of GMT, Perth 1897 17 minutes out). Also:

    - before the zone had standard time (LMT, local mean time), the offset is worked out from
      the place's own longitude (4 minutes a degree, to the second): the database's LMT is
      its principal city's (Perth's, New York's), so a birth elsewhere in the zone came out up
      to half an hour wrong. note 'local_mean_time'.
    - a clock time that happened twice, when the clocks went back, is taken as standard time
      (note 'ambiguous_time'); one that never happened, when they went forward, is read with
      the offset from before the change, as if the clocks hadn't changed yet (note
      'nonexistent_time'). Give the datetime with its UTC offset to choose.
    """
    zone = ZoneInfo(timezone_str)
    note = None
    if dt.tzinfo is not None:
        dt_utc = dt.astimezone(timezone.utc)
        return dt_utc, dt_utc.astimezone(zone), note
    first, second = dt.replace(tzinfo=zone, fold=0), dt.replace(tzinfo=zone, fold=1)
    dt_local = first
    if first.utcoffset() != second.utcoffset():
        round_trip = first.astimezone(timezone.utc).astimezone(zone).replace(tzinfo=None)
        if round_trip == dt:
            note = 'ambiguous_time'
            dt_local = second if not second.dst() else first   # the standard time reading
        else:
            note = 'nonexistent_time'                           # fold=0: the offset before
    if dt_local.tzname() == 'LMT' and longitude is not None:
        dt_local = dt.replace(tzinfo=timezone(timedelta(seconds=round(longitude * 240.0))))
        note     = 'local_mean_time'
    return dt_local.astimezone(timezone.utc), dt_local, note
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
# app.py                                                                      #
################################################################################

"""
Main application module for ephemeralREST
Application factory pattern with dependency injection
"""
import logging
from flask import Flask, g, request
from flask_cors import CORS
from flask_limiter import Limiter
from flask_limiter.util import get_remote_address

from config import Config
from database import create_database_manager
from api_usage import APIUsageTracker
from auth import AuthManager, get_client_ip
from geocoding import GeocodingService
from astronomy import AstronomyService
from routes import api, init_routes
from account_store import init_account_store, store_api
from middleware import setup_middleware, setup_request_logging
from users import init_users, get_all_user_ids
from web import init_web
from cities_import import import_cities_if_pending as _import_cities_if_pending
from admin_tools import init_admin_tools


def _get_rate_limit_key():
    """
    Rate limit key — uses user ID when authenticated, falls back to IP.
    Admin users are exempt and always bypass rate limiting.
    """
    user = getattr(g, 'user', None) or g.get('rate_user')
    if user:
        return f"user:{user['id']}"
    return f"ip:{get_remote_address()}"



def _per_user_limit(limit_type: str, global_limit: int):
    """
    Dynamic rate limit function for Flask-Limiter.
    Returns the user's specific limit if set, otherwise the global limit.
    Admin users receive an effectively unlimited cap (999999) in the
    correct unit so the limit string is always syntactically valid.
    """
    UNIT = {'per_minute': 'minute', 'per_hour': 'hour', 'per_day': 'day'}

    def limit_value():
        user = getattr(g, 'user', None) or g.get('rate_user')
        if user:
            if user.get('admin', False):
                return f"999999 per {UNIT[limit_type]}"
            user_limit = user.get('rate_limits', {}).get(limit_type)
            if user_limit is not None:
                return f"{user_limit} per {UNIT[limit_type]}"
        return f"{global_limit} per {UNIT.get(limit_type, limit_type.replace('per_', ''))}"
    return limit_value


def _identify_for_rate_limits():
    """Find the caller's key (X-API-Key header or web app session) for the rate limiter."""
    import users
    from web import _read_session
    api_key = request.headers.get('X-API-Key')
    user = users.get_user_by_key(api_key) if api_key else None
    if not user and not api_key:
        found = _read_session()
        if found:
            user = users._build_user_dict(found[0], users._db_manager)
    if user:
        g.rate_user = user


def _proxied(wsgi_app, trusted):
    """Believe one hop of X-Forwarded-For/-Proto/-Host, only from the `trusted` addresses (or
    from anyone if none are given). A request from anywhere else keeps its own address."""
    from werkzeug.middleware.proxy_fix import ProxyFix
    fixed = ProxyFix(wsgi_app, x_for=1, x_proto=1, x_host=1)
    if not trusted:
        return fixed
    allowed = set(trusted)

    def choose(environ, start_response):
        if environ.get('REMOTE_ADDR') in allowed:
            return fixed(environ, start_response)
        return wsgi_app(environ, start_response)
    return choose


def create_app(config_class=Config):
    """Application factory"""

    # Validate configuration
    config_class.validate()

    # Create Flask app
    app = Flask(__name__)
    app.config.from_object(config_class)

    # Setup logging
    setup_logging(config_class)
    logger = logging.getLogger(__name__)
    logger.info("Starting ephemeralREST application")
    logger.info(f"Configuration: {config_class.get_summary()}")
    logger.info(f"User key resolution: database-backed")

    # Setup CORS
    CORS(app,
         origins=config_class.CORS_ORIGINS,
         methods=config_class.CORS_METHODS,
         allow_headers=config_class.CORS_HEADERS,
         # Account store returns each document's revision as an ETag —
         # browsers only let page scripts read headers listed here.
         expose_headers=['ETag'],
         supports_credentials=True)

    # Initialize components
    db_manager = create_database_manager(config_class)
    usage_tracker = APIUsageTracker(
        config_class.USAGE_COUNT_FILE,
        config_class.MAX_MONTHLY_REQUESTS
    )
    auth_manager = AuthManager(debug_mode=config_class.FLASK_DEBUG)

    # Cities5000 auto-import: if any .txt file is present in CITIES_FOLDER,
    # wipe the existing cities table, import the file, then delete it.
    _import_cities_if_pending(db_manager, config_class.CITIES_FOLDER, logger)

    geocoding_service = GeocodingService(
        config_class.GOOGLE_MAPS_API_KEY,
        db_manager,
        usage_tracker,
        use_google=config_class.USE_GOOGLE
    )
    astronomy_service = AstronomyService(config_class.SWISS_EPHEMERIS_PATH)

    # Initialise database-backed user/key resolution
    init_users(db_manager)

    # The web app, /api/v1 and browser sessions (web.py). Registered before
    # the other request hooks so page loads skip rate limiting.
    init_web(app, db_manager)
    if config_class.TRUST_PROXY:
        app.wsgi_app = _proxied(app.wsgi_app, config_class.TRUSTED_PROXIES)

    # Rate limits are checked before a route's own authentication runs, so
    # work out who's calling first — otherwise per-key limits and the admin
    # exemption never apply and everyone shares their IP address's limit.
    app.before_request(_identify_for_rate_limits)

    # Initialize routes with dependencies
    init_routes(
        db_manager,
        geocoding_service,
        astronomy_service,
        usage_tracker,
        auth_manager
    )

    # Register blueprints
    app.register_blueprint(api)

    # Setup middleware
    setup_middleware(app)

    # Apply authentication to protected endpoints
    _protected = [
        'api.calculate',
        'api.cache_cleanup',
        'api.secondary_progressions',
        'api.solar_arc_directions',
        'api.solar_return',
        'api.lunar_return',
        'api.get_derived_charts',
        'api.get_derived_chart',
        'api.delete_derived_chart',
        'api.upsert_account_chart',
        'api.list_account_charts',
        'api.delete_account_chart',
        'api.me',
        'api.me_rotate',
        'api.me_forget_device',
        'api.me_get_output',
        'api.me_look',
        'api.admin_get_key_output',
        'api.me_output',
        'api.admin_list_keys',
        'api.admin_invite',
        'api.admin_invite_again',
        'api.admin_get_key',
        'api.admin_disable_key',
        'api.admin_enable_key',
        'api.admin_rotate_key',
        'api.admin_set_key_limits',
        'api.admin_set_key_output',
        'api.admin_delete_key',
        'api.admin_get_key_services',
        'api.admin_grant_key_services',
        'api.admin_set_key_services',
        'api.admin_revoke_key_services',
        'api.admin_list_service_keys',
        'api.admin_list_federated_services',
        'api.admin_create_federated_service',
        'api.admin_get_federated_service',
        'api.admin_update_federated_service',
        'api.admin_delete_federated_service',
        'api.admin_get_smtp',
        'api.admin_set_smtp',
        'api.admin_test_smtp',
        'api.admin_clear_smtp',
        'api.admin_get_class_limits',
        'api.admin_set_class_limits',
        'api.features',
        'api.apsides',
        'api.next_apsides',
        'api.lunations',
        'api.ephemeris',
        'api.eclipses',
        'api.save_view',
        'api.search_archive',
        'api.get_archive_entry',
        'api.update_view',
        'api.admin_get_email_look',
        'api.admin_set_email_look',
        'api.admin_get_email_template',
        'api.admin_set_email_template',
        'api.admin_reset_email_template',
        'api.admin_set_key_admin',
        'api.admin_force_password_reset',
        'api.get_chart',
        'api.locations_resolve',
        # Apps with their own sign-up pages (domain keys) and their admin controls
        'api.get_own_link_origins',
        'api.set_own_link_origins',
        'api.get_own_email_delivery',
        'api.set_own_email_delivery',
        'api.admin_get_link_origins',
        'api.admin_set_link_origins',
        'api.admin_set_email_delivery',
        'api.admin_set_account_home',
    ]
    for _endpoint in _protected:
        app.view_functions[_endpoint] = auth_manager.require_api_key(
            app.view_functions[_endpoint]
        )
    logger.info(f"API authentication enabled for: {_protected}")

    # Administrator tools for the web app (settings, federation test).
    init_admin_tools(app, db_manager, auth_manager)

    # Sites (domain keys), the admin address, and the admin audit log.
    from sites import init_sites
    init_sites(app, db_manager, auth_manager)

    # Account store — general-purpose per-account JSON documents
    # (/account/store). Registers its own blueprint and wraps its routes
    # with the same API-key authentication as above.
    account_store = init_account_store(app, db_manager, auth_manager, config_class)

    # Setup rate limiting with per-user dynamic limits
    if config_class.RATE_LIMIT_ENABLED:
        limiter = Limiter(
            app=app,
            key_func=_get_rate_limit_key,
            default_limits=[
                _per_user_limit('per_day',  config_class.RATE_LIMIT_PER_DAY),
                _per_user_limit('per_hour', config_class.RATE_LIMIT_PER_HOUR),
            ],
            storage_uri="memory://"
        )

        limiter.limit(
            _per_user_limit('per_minute', config_class.RATE_LIMIT_PER_MINUTE)
        )(app.view_functions['api.calculate'])

        # Uptime monitors and connected apps ask for these all day, and neither costs anything
        for _endpoint in ('api.ping', 'api.health', 'api.features'):
            limiter.exempt(app.view_functions[_endpoint])

        if account_store is not None and config_class.STORE_RATE_LIMIT_EXEMPT:
            limiter.exempt(store_api)
            logger.info("Account store exempt from per-user rate limits")

        logger.info("Per-user rate limiting enabled")

    logger.info("Application initialisation complete")

    return app


def setup_logging(config):
    """Setup application logging"""
    console_handler = logging.StreamHandler()
    console_handler.setLevel(logging.INFO)
    console_formatter = logging.Formatter(
        '[%(asctime)s] %(levelname)s in %(module)s: %(message)s'
    )
    console_handler.setFormatter(console_formatter)

    import os
    log_dir = os.path.dirname(config.LOG_FILE)
    if log_dir:
        os.makedirs(log_dir, exist_ok=True)
    file_handler = logging.FileHandler(config.LOG_FILE)
    file_handler.setLevel(logging.INFO)
    file_formatter = setup_request_logging()
    file_handler.setFormatter(file_formatter)

    root_logger = logging.getLogger()
    root_logger.setLevel(getattr(logging, config.LOG_LEVEL))
    root_logger.addHandler(console_handler)
    root_logger.addHandler(file_handler)

    logging.getLogger('werkzeug').setLevel(logging.WARNING)
    logging.getLogger('urllib3').setLevel(logging.WARNING)


def print_startup_info(config):
    """Print startup information"""
    print("\n" + "=" * 60)
    print("🌟 ephemeralREST Server Starting")
    print("=" * 60)
    print(f"📍 Host:                {config.FLASK_HOST}")
    print(f"🔌 Port:                {config.FLASK_PORT}")
    print(f"🐛 Debug:               {config.FLASK_DEBUG}")
    print(f"📊 Swiss Ephemeris:     {config.SWISS_EPHEMERIS_PATH}")
    print(f"📈 Max Monthly Req:     {config.MAX_MONTHLY_REQUESTS}")
    print(f"📝 Log File:            {config.LOG_FILE}")
    print(f"🗄️  Database:            {config.get_summary()['database']} ({config.DB_TYPE})")
    print(f"🌐 CORS Origins:        {', '.join(config.CORS_ORIGINS)}")
    print(f"👥 Key store:           database")
    print(f"⚡ Rate Limiting:       {'Enabled (per-user)' if config.RATE_LIMIT_ENABLED else 'Disabled'}")
    print("=" * 60 + "\n")


if __name__ == '__main__':
    app = create_app()
    print_startup_info(Config)
    app.run(
        debug=Config.FLASK_DEBUG,
        host=Config.FLASK_HOST,
        port=Config.FLASK_PORT
    )

app = create_app()
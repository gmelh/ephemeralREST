################################################################################
#                                                                              #
#  Ephemeral.REST — Swiss Ephemeris REST API                                   #
#  Copyright (C) 2026  Ephemeral.REST contributors                             #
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
# database.py                                                                 #
################################################################################

"""
Database management module for Astro API.
Handles SQLite (default) or MySQL operations, selected via DB_TYPE, with
connection pooling and caching.

Tables:
    Existing (unchanged):
        locations       — simple location cache keyed by query string (FK target for charts)
        charts          — calculated chart storage

    New (canonical place system):
        canonical_places    — one row per real-world place
        place_aliases       — user-entered variants mapped to canonical places
        place_cache         — Google-derived lat/lon/timezone, expires after 30 days
        place_lookup_log    — audit log of every resolution attempt

MySQL support:
    Set DB_TYPE=mysql (plus MYSQL_HOST/MYSQL_PORT/MYSQL_USER/MYSQL_PASSWORD/
    MYSQL_DATABASE) to run against MySQL instead of SQLite. This is a
    MySQL-only mode, not a dual-dialect abstraction: when MySQL is selected,
    a separate schema (_init_schema_mysql) is created and a thin
    connection/cursor wrapper (_MySQLConnectionWrapper/_MySQLCursorWrapper)
    translates the handful of SQLite-specific idioms used throughout this
    module (the '?' placeholder style, INSERT OR IGNORE/REPLACE, the
    ON CONFLICT...DO UPDATE upsert syntax, and datetime('now', ...) helpers)
    into their MySQL equivalents. Everything else — every method below
    get_connection() — is written once and shared by both backends.
"""
import os
import re
import sqlite3
import json
import hashlib
import uuid
import logging
import decimal
from contextlib import contextmanager
from datetime import datetime, timedelta, date
from typing import Optional, Dict, Any, List

logger = logging.getLogger(__name__)

PLACE_CACHE_EXPIRY_DAYS = 30


# ==============================================================================
# MySQL compatibility layer
#
# Only imported/used when DB_TYPE=mysql. Translates the SQLite idioms this
# module was originally written against into MySQL-compatible SQL, and wraps
# rows/cursors so the calling code (row['col'], row[0], dict(row), lastrowid,
# rowcount, etc.) behaves the same regardless of backend.
# ==============================================================================

# MySQL expression standing in for SQLite's datetime('now'). A native
# UTC_TIMESTAMP() value (not a formatted string) so it compares directly
# against the datetime objects _fmt_dt() passes through for MySQL, and so
# it contains no '%' characters — mysql-connector's own placeholder
# scanner treats a literal '%s' anywhere in the SQL text (including inside
# a format-string literal) as a bind parameter, so DATE_FORMAT(...,'%s')
# is not safe to use here.
_MYSQL_NOW_EXPR = "UTC_TIMESTAMP(6)"


_COUNTRY_ALIASES = {'uk': 'gb', 'usa': 'us', 'u.s.': 'us', 'u.s.a.': 'us', 'u.k.': 'gb'}

# How countries are written in a place's short name: the ISO code, except where people write
# something else ("Trenton NJ, USA", "Perth, Scotland, UK").
COUNTRY_SHORT = {'US': 'USA', 'GB': 'UK'}

# States and territories that are written as abbreviations ("Perth WA", "Toronto ON"). GeoNames'
# region codes are these already for the United States; elsewhere they're numbers, so the
# abbreviations are looked up by the region's name.
REGION_ABBREVIATIONS = {
    'AU': {'Australian Capital Territory': 'ACT', 'New South Wales': 'NSW', 'Northern Territory': 'NT',
           'Queensland': 'QLD', 'South Australia': 'SA', 'Tasmania': 'TAS', 'Victoria': 'VIC',
           'Western Australia': 'WA'},
    'CA': {'Alberta': 'AB', 'British Columbia': 'BC', 'Manitoba': 'MB', 'New Brunswick': 'NB',
           'Newfoundland and Labrador': 'NL', 'Nova Scotia': 'NS', 'Ontario': 'ON',
           'Prince Edward Island': 'PE', 'Quebec': 'QC', 'Saskatchewan': 'SK', 'Yukon': 'YT',
           'Northwest Territories': 'NT', 'Nunavut': 'NU'},
}


def region_abbreviation(city: Dict[str, Any]):
    """'WA' for Western Australia, 'NJ' for New Jersey; None where regions aren't abbreviated."""
    cc = city.get('country_code') or ''
    if cc == 'US':
        code = city.get('admin1_code') or ''
        return code if len(code) == 2 and code.isalpha() else None
    return REGION_ABBREVIATIONS.get(cc, {}).get(city.get('admin1_name') or '')


def country_short(city: Dict[str, Any]) -> str:
    cc = city.get('country_code') or ''
    return COUNTRY_SHORT.get(cc, cc)


def fold_place_text(text: str) -> str:
    """Lower case, accents removed and spaces tidied: how place names are compared."""
    import unicodedata
    text = unicodedata.normalize('NFKD', text or '')
    text = ''.join(ch for ch in text if not unicodedata.combining(ch))
    return ' '.join(text.lower().split())


def _place_matches(city: Dict[str, Any], qualifier: str) -> bool:
    """Does one part of "City, Region, Country" (folded) describe this city?"""
    if not qualifier:
        return True
    code = _COUNTRY_ALIASES.get(qualifier, qualifier)
    if code == (city.get('country_code') or '').lower():
        return True
    if city.get('admin1_code') and qualifier == city['admin1_code'].lower() and not qualifier.isdigit():
        return True  # "Springfield, IL": GeoNames uses postal codes for US states
    if qualifier == (region_abbreviation(city) or '').lower():
        return True  # "Perth, WA"
    for field in ('admin1_name', 'admin2_name', 'country_name'):
        value = fold_place_text(city.get(field) or '')
        if value and (value == qualifier or (len(qualifier) >= 3 and value.startswith(qualifier))):
            return True
    # "Sangamon County IL": a district and a state abbreviation in one part
    if ' ' in qualifier:
        head, last = qualifier.rsplit(' ', 1)
        return _place_matches(city, head) and _place_matches(city, last)
    return False


def _chart_hash(datetime_utc_iso: str, location_id: int, chart_name: str,
                house_system: str = None) -> str:
    """
    The dedup key for a main chart: same moment + place + name + house system
    resolves to the same cached chart. Shared by save_chart_to_cache and
    restore_chart so a chart rebuilt from the archive is found by later
    calculations exactly as the original was — if the two ever diverged, a
    restored chart would silently stop matching its own inputs.
    """
    key = f"{datetime_utc_iso}_{location_id}_{chart_name}_{house_system or 'none'}"
    return hashlib.md5(key.encode()).hexdigest()


def _translate_sql_mysql(sql: str) -> str:
    """
    Translate a SQLite-flavoured SQL statement into MySQL-compatible SQL.
    This is a small, targeted translation covering exactly the idioms used
    in this file — not a general SQL dialect converter.
    """
    out = sql

    # SQLite relative-date arithmetic used by cleanup_old_cache()
    out = out.replace(
        "datetime('now', '-' || ? || ' days')",
        "DATE_SUB(UTC_TIMESTAMP(), INTERVAL ? DAY)"
    )
    # SQLite "now" comparisons against expires_at / last_accessed columns
    out = out.replace("datetime('now')", _MYSQL_NOW_EXPR)

    # MySQL's default utf8mb4 collations are already case-insensitive, so
    # this SQLite-specific clause can simply be dropped.
    out = out.replace('COLLATE NOCASE', '')

    # Upsert syntax
    out = re.sub(r'INSERT\s+OR\s+IGNORE\s+INTO', 'INSERT IGNORE INTO', out, flags=re.IGNORECASE)
    out = re.sub(r'INSERT\s+OR\s+REPLACE\s+INTO', 'REPLACE INTO', out, flags=re.IGNORECASE)
    out = re.sub(
        r'ON CONFLICT\s*\([^)]*\)\s*DO UPDATE SET\s*(.*)',
        lambda m: 'ON DUPLICATE KEY UPDATE ' + m.group(1),
        out,
        flags=re.IGNORECASE | re.DOTALL
    )
    out = re.sub(r'excluded\.(\w+)', r'VALUES(\1)', out, flags=re.IGNORECASE)

    # Placeholder style — done last since none of the substitutions above
    # introduce a literal '?' that shouldn't be converted.
    out = out.replace('?', '%s')

    return out


def _normalise_mysql_value(value):
    """
    Normalise a single MySQL connector value so downstream code (much of
    which assumes SQLite's plain str/int/float/None row values) doesn't
    need to know it's talking to MySQL.
    """
    if isinstance(value, decimal.Decimal):
        # SUM()/AVG() over integer columns come back as Decimal in MySQL
        # but as plain int/float from SQLite.
        as_int = int(value)
        return as_int if as_int == value else float(value)
    if isinstance(value, datetime):
        return value.isoformat(sep=' ')
    if isinstance(value, date):
        return value.isoformat()
    return value


class _MySQLRow(dict):
    """
    dict subclass that also supports positional index access, mirroring
    sqlite3.Row (which supports both row['col'] and row[0]).
    """
    def __getitem__(self, key):
        if isinstance(key, int):
            return list(self.values())[key]
        return super().__getitem__(key)


class _MySQLCursorWrapper:
    """Wraps a mysql-connector cursor to translate SQL and normalise rows."""

    def __init__(self, raw_cursor):
        self._cursor = raw_cursor

    def execute(self, sql, params=()):
        self._cursor.execute(_translate_sql_mysql(sql), params or ())
        return self

    def executemany(self, sql, seq_of_params):
        self._cursor.executemany(_translate_sql_mysql(sql), list(seq_of_params))
        return self

    def fetchone(self):
        row = self._cursor.fetchone()
        if row is None:
            return None
        return _MySQLRow((k, _normalise_mysql_value(v)) for k, v in row.items())

    def fetchall(self):
        return [
            _MySQLRow((k, _normalise_mysql_value(v)) for k, v in row.items())
            for row in self._cursor.fetchall()
        ]

    def __iter__(self):
        return iter(self.fetchall())

    @property
    def lastrowid(self):
        return self._cursor.lastrowid

    @property
    def rowcount(self):
        return self._cursor.rowcount


# ---------------------------------------------------------------------------
# MySQL TLS
#
# MYSQL_SSL_MODE, named as in the mysql client:
#   DISABLED         no TLS
#   PREFERRED        TLS when the server offers it, certificate not checked
#                    (the default when no CA is given, as before 1.0.2)
#   REQUIRED         TLS or refuse to start, certificate not checked
#   VERIFY_CA        TLS, and the server certificate must be signed by
#                    MYSQL_SSL_CA (the default when a CA is given)
#   VERIFY_IDENTITY  as VERIFY_CA, and the certificate must name MYSQL_HOST
# ---------------------------------------------------------------------------

MYSQL_SSL_MODES = ('DISABLED', 'PREFERRED', 'REQUIRED', 'VERIFY_CA', 'VERIFY_IDENTITY')


class MySQLConnectError(RuntimeError):
    """Couldn't connect to MySQL; the message says why in plain words."""


def mysql_ssl_mode(cfg: Dict[str, Any]) -> str:
    mode = (cfg.get('ssl_mode') or '').strip().upper().replace('-', '_')
    if not mode:
        mode = 'VERIFY_CA' if cfg.get('ssl_ca') else 'PREFERRED'
    if mode not in MYSQL_SSL_MODES:
        raise MySQLConnectError(
            f"MYSQL_SSL_MODE={mode} isn't known. Use one of: {', '.join(MYSQL_SSL_MODES)}.")
    if mode.startswith('VERIFY') and not cfg.get('ssl_ca'):
        raise MySQLConnectError(
            f"MYSQL_SSL_MODE={mode} needs MYSQL_SSL_CA, the CA certificate file "
            "(on Vultr: Download Signed Certificate on the database's page).")
    if cfg.get('ssl_ca') and not os.path.isfile(cfg['ssl_ca']):
        raise MySQLConnectError(f"MYSQL_SSL_CA={cfg['ssl_ca']} — there's no file there.")
    return mode


def mysql_ssl_args(cfg: Dict[str, Any]) -> Dict[str, Any]:
    """mysql.connector.connect() options for the configured TLS mode."""
    mode = mysql_ssl_mode(cfg)
    if mode == 'DISABLED':
        return {'ssl_disabled': True}
    args: Dict[str, Any] = {}
    if cfg.get('ssl_ca') and mode.startswith('VERIFY'):
        args['ssl_ca'] = cfg['ssl_ca']
        args['ssl_verify_cert'] = True
        args['ssl_verify_identity'] = mode == 'VERIFY_IDENTITY'
    return args


def _explain_mysql_error(e, cfg: Dict[str, Any], mode: str) -> str:
    where = f"{cfg.get('user')}@{cfg.get('host')}:{cfg.get('port', 3306)}/{cfg.get('database')}"
    text = str(e)
    errno = getattr(e, 'errno', None)
    hint = ''
    if errno == 1045:
        hint = 'The user name or password is wrong.'
    elif errno == 1049:
        hint = f"The database {cfg.get('database')} doesn't exist. Create it first."
    elif errno == 1044:
        hint = f"{cfg.get('user')} isn't allowed to use the database {cfg.get('database')}."
    elif errno in (2003, 2005, 2013) or 'timed out' in text.lower():
        hint = ("The server didn't answer. Check the host and port, and that this "
                "server's IP address is in the database's trusted sources.")
    elif errno == 3159 or 'secure transport' in text.lower():
        hint = 'The server only accepts TLS connections. Set MYSQL_SSL_MODE=REQUIRED or VERIFY_CA.'
    elif 'certificate' in text.lower() or 'ssl' in text.lower():
        hint = ("The server's certificate couldn't be checked against MYSQL_SSL_CA. "
                "Check it's the CA for this database"
                + (", or use VERIFY_CA if the certificate doesn't name this host."
                   if mode == 'VERIFY_IDENTITY' else '.'))
    return f"Couldn't connect to MySQL at {where} (TLS {mode}): {text}" + (f"\n{hint}" if hint else '')


class _MySQLConnectionWrapper:
    """
    Wraps a mysql-connector connection so it can be used as a drop-in
    replacement for a sqlite3.Connection in this module — including the
    conn.execute(...) convenience method sqlite3 provides directly on the
    connection object (not just on a cursor).
    """

    def __init__(self, mysql_config: Dict[str, Any]):
        import mysql.connector  # imported lazily — only required for DB_TYPE=mysql
        mode = mysql_ssl_mode(mysql_config)
        try:
            self._conn = mysql.connector.connect(
                host=mysql_config['host'],
                port=int(mysql_config.get('port', 3306)),
                user=mysql_config['user'],
                password=mysql_config.get('password', ''),
                database=mysql_config['database'],
                autocommit=False,
                connection_timeout=int(mysql_config.get('connect_timeout') or 10),
                **mysql_ssl_args(mysql_config),
            )
        except mysql.connector.Error as e:
            raise MySQLConnectError(_explain_mysql_error(e, mysql_config, mode)) from e
        if mode in ('REQUIRED', 'VERIFY_CA', 'VERIFY_IDENTITY') and not self.tls_cipher():
            self._conn.close()
            raise MySQLConnectError(
                f"MYSQL_SSL_MODE={mode}, but the connection to {mysql_config['host']} "
                "is not encrypted. The server may not support TLS.")

    def tls_cipher(self) -> str:
        """The TLS cipher in use, or '' when the connection isn't encrypted."""
        cur = self._conn.cursor()
        cur.execute("SHOW SESSION STATUS LIKE 'Ssl_cipher'")
        row = cur.fetchone()
        cur.close()
        return (row[1] if row else '') or ''

    def cursor(self):
        return _MySQLCursorWrapper(self._conn.cursor(dictionary=True))

    def execute(self, sql, params=()):
        """Mimics sqlite3.Connection.execute() — execute directly on the connection."""
        cur = self.cursor()
        cur.execute(sql, params)
        return cur

    def executemany(self, sql, seq_of_params):
        cur = self.cursor()
        cur.executemany(sql, seq_of_params)
        return cur

    def commit(self):
        self._conn.commit()

    def rollback(self):
        self._conn.rollback()

    def close(self):
        self._conn.close()


class DatabaseManager:
    """Manages database operations with connection pooling. Backs onto
    either SQLite (default) or MySQL, selected via db_type."""

    def __init__(
            self,
            db_path: str = None,
            db_type: str = None,
            mysql_config: Optional[Dict[str, Any]] = None,
    ):
        self.db_type = (db_type or os.environ.get('DB_TYPE', 'sqlite')).strip().lower()
        if self.db_type not in ('sqlite', 'mysql'):
            logger.warning(f"Unknown DB_TYPE '{self.db_type}' — falling back to sqlite")
            self.db_type = 'sqlite'

        if self.db_type == 'mysql':
            self.mysql_config = mysql_config or {
                'host':     os.environ.get('MYSQL_HOST', 'localhost'),
                'port':     int(os.environ.get('MYSQL_PORT', '3306')),
                'user':     os.environ.get('MYSQL_USER', ''),
                'password': os.environ.get('MYSQL_PASSWORD', ''),
                'database': os.environ.get('MYSQL_DATABASE', ''),
                'ssl_ca':   os.environ.get('MYSQL_SSL_CA', ''),
                'ssl_mode': os.environ.get('MYSQL_SSL_MODE', ''),
            }
            if not self.mysql_config.get('user') or not self.mysql_config.get('database'):
                raise ValueError(
                    "DB_TYPE=mysql requires at least MYSQL_USER and MYSQL_DATABASE "
                    "to be set (see .env)."
                )
            self.db_path = None
        else:
            self.mysql_config = None
            self.db_path = db_path or os.environ.get('DATABASE_PATH') or (
                os.path.join(os.environ['EPHEMERAL_DATA_DIR'], 'ephemeral.db')
                if os.environ.get('EPHEMERAL_DATA_DIR') else 'ephemeral.db')

        self.init_database()

    def _fmt_dt(self, dt: datetime):
        """
        Format a datetime for storage in an expires_at-style column.
        SQLite gets Python's normal ISO8601 string, matching its opaque
        TEXT/TIMESTAMP columns. MySQL gets the raw datetime object back —
        the connector serialises it natively into its DATETIME/TIMESTAMP
        wire format, which is what UTC_TIMESTAMP(6) comparisons expect.
        """
        if self.db_type == 'mysql':
            return dt
        return dt.isoformat()

    @contextmanager
    def get_connection(self):
        """Context manager for database connections"""
        if self.db_type == 'mysql':
            conn = _MySQLConnectionWrapper(self.mysql_config)
        else:
            conn = sqlite3.connect(self.db_path, check_same_thread=False)
            conn.row_factory = sqlite3.Row
        try:
            yield conn
            conn.commit()
        except Exception as e:
            conn.rollback()
            logger.error(f"Database error: {str(e)}")
            raise
        finally:
            conn.close()

    def init_database(self):
        """Initialize the database schema for whichever backend is configured."""
        with self.get_connection() as conn:
            cursor = conn.cursor()
            if self.db_type == 'mysql':
                self._init_schema_mysql(cursor)
            else:
                self._init_schema_sqlite(cursor)
            self._init_app_links_schema(cursor)
            logger.info(f"Database initialized successfully ({self.db_type})")

    def _init_app_links_schema(self, cursor):
        """
        Tables for apps that handle sign-up themselves (both backends). Kept apart from
        api_keys and email_verifications so nothing that reads those changes:

          key_link_origins    — origins a domain key may point sign-up email links at
          key_email_delivery  — whether a domain key may deliver its accounts' emails
                                itself (an admin decision), and whether it does
          account_home        — the domain key an account was registered through
          token_links         — the app links and sending key stored with a token
          account_look        — how each person likes the web app to look
          email_header        — the image at the top of every email
          admin_settings      — install-wide choices for sites (the defaults for new ones)
          admin_audit         — what administrators changed, and when
        """
        mysql   = self.db_type == 'mysql'
        charset = 'ENGINE=InnoDB DEFAULT CHARSET=utf8mb4' if mysql else ''
        int_pk  = 'INT' if mysql else 'INTEGER'
        str255  = 'VARCHAR(255)' if mysql else 'TEXT'
        cursor.execute(f'''
            CREATE TABLE IF NOT EXISTS key_link_origins
            (
                api_key_id {int_pk} NOT NULL,
                origin     {str255} NOT NULL,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                PRIMARY KEY (api_key_id, origin)
            ) {charset}
        ''')
        cursor.execute(f'''
            CREATE TABLE IF NOT EXISTS key_email_delivery
            (
                api_key_id {int_pk} PRIMARY KEY,
                allowed    {int_pk} NOT NULL DEFAULT 0,
                mode       {str255} NOT NULL DEFAULT 'ephemeral',
                updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            ) {charset}
        ''')
        cursor.execute(f'''
            CREATE TABLE IF NOT EXISTS account_home
            (
                api_key_id  {int_pk} PRIMARY KEY,
                home_key_id {int_pk} NOT NULL,
                created_at  TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            ) {charset}
        ''')
        cursor.execute(f'''
            CREATE TABLE IF NOT EXISTS token_links
            (
                token      {str255} PRIMARY KEY,
                links      TEXT,
                via_key_id {int_pk},
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            ) {charset}
        ''')
        # Administration: settings for sites (domain keys), and what administrators changed.
        auto_pk = 'INT AUTO_INCREMENT PRIMARY KEY' if mysql else 'INTEGER PRIMARY KEY AUTOINCREMENT'
        cursor.execute(f'''
            CREATE TABLE IF NOT EXISTS admin_settings
            (
                name       {str255} PRIMARY KEY,
                value      TEXT NOT NULL,
                updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            ) {charset}
        ''')
        # How each person likes the web app to look (the palette button): JSON, checked by the API.
        cursor.execute(f'''
            CREATE TABLE IF NOT EXISTS account_look
            (
                api_key_id {int_pk} PRIMARY KEY,
                look       TEXT NOT NULL,
                updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            ) {charset}
        ''')
        # The image at the top of every email (email_header.py): one row, or none. Base64.
        cursor.execute(f'''
            CREATE TABLE IF NOT EXISTS email_header
            (
                id           {int_pk} PRIMARY KEY,
                content_type {str255} NOT NULL,
                image        {'LONGTEXT' if mysql else 'TEXT'} NOT NULL,
                image_width  {int_pk} NOT NULL,
                image_height {int_pk} NOT NULL,
                width        {int_pk} NOT NULL,
                updated_at   TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            ) {charset}
        ''')
        cursor.execute(f'''
            CREATE TABLE IF NOT EXISTS admin_audit
            (
                id          {auto_pk},
                at          TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                admin_id    {int_pk},
                admin_email {str255} NOT NULL DEFAULT '',
                ip          {str255} NOT NULL DEFAULT '',
                action      {str255} NOT NULL,
                target_type {str255} NOT NULL DEFAULT '',
                target_id   {int_pk},
                detail      TEXT
            ) {charset}
        ''')

    # ==========================================================================
    # App links and email delivery (see _init_app_links_schema)
    # ==========================================================================

    def get_link_origins(self, key_id: int) -> list:
        with self.get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute('SELECT origin FROM key_link_origins WHERE api_key_id = ? ORDER BY origin', (key_id,))
            return [dict(row)['origin'] for row in cursor.fetchall()]

    def set_link_origins(self, key_id: int, origins: list) -> None:
        with self.get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute('DELETE FROM key_link_origins WHERE api_key_id = ?', (key_id,))
            for origin in origins:
                cursor.execute('INSERT INTO key_link_origins (api_key_id, origin) VALUES (?, ?)', (key_id, origin))

    def get_email_delivery(self, key_id: int) -> Dict[str, Any]:
        with self.get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute('SELECT allowed, mode FROM key_email_delivery WHERE api_key_id = ?', (key_id,))
            row = cursor.fetchone()
        if not row:
            return {'allowed': False, 'mode': 'ephemeral'}
        row = dict(row)
        allowed = bool(row['allowed'])
        return {'allowed': allowed, 'mode': row['mode'] if allowed else 'ephemeral'}

    def set_email_delivery(self, key_id: int, allowed: bool = None, mode: str = None) -> Dict[str, Any]:
        current = self.get_email_delivery(key_id)
        if allowed is None:
            allowed = current['allowed']
        if mode is None:
            mode = current['mode']
        if not allowed:
            mode = 'ephemeral'   # taking the permission away puts ephemeralREST back in charge
        with self.get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute('DELETE FROM key_email_delivery WHERE api_key_id = ?', (key_id,))
            cursor.execute('INSERT INTO key_email_delivery (api_key_id, allowed, mode) VALUES (?, ?, ?)',
                           (key_id, 1 if allowed else 0, mode))
        return {'allowed': bool(allowed), 'mode': mode}

    def get_account_home(self, key_id: int) -> Optional[int]:
        with self.get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute('SELECT home_key_id FROM account_home WHERE api_key_id = ?', (key_id,))
            row = cursor.fetchone()
        return int(dict(row)['home_key_id']) if row else None

    def set_account_home(self, key_id: int, home_key_id: Optional[int]) -> None:
        with self.get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute('DELETE FROM account_home WHERE api_key_id = ?', (key_id,))
            if home_key_id is not None:
                cursor.execute('INSERT INTO account_home (api_key_id, home_key_id) VALUES (?, ?)', (key_id, home_key_id))

    # -- Administration of sites ----------------------------------------------------

    def get_admin_setting(self, name: str, default: Any = None) -> Any:
        with self.get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute('SELECT value FROM admin_settings WHERE name = ?', (name,))
            row = cursor.fetchone()
        if not row:
            return default
        try:
            return json.loads(dict(row)['value'])
        except (TypeError, ValueError):
            return default

    def set_admin_setting(self, name: str, value: Any) -> None:
        with self.get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute('DELETE FROM admin_settings WHERE name = ?', (name,))
            cursor.execute('INSERT INTO admin_settings (name, value) VALUES (?, ?)', (name, json.dumps(value)))

    def get_account_look(self, key_id: int) -> Optional[Dict[str, Any]]:
        """How this person likes the web app to look, or None for the standard look."""
        with self.get_connection() as conn:
            row = conn.execute('SELECT look FROM account_look WHERE api_key_id = ?', (key_id,)).fetchone()
        return json.loads(dict(row)['look']) if row else None

    def set_account_look(self, key_id: int, look: Optional[Dict[str, Any]]) -> None:
        with self.get_connection() as conn:
            conn.execute('DELETE FROM account_look WHERE api_key_id = ?', (key_id,))
            if look:
                conn.execute('INSERT INTO account_look (api_key_id, look) VALUES (?, ?)', (key_id, json.dumps(look)))

    def record_admin_action(self, admin_id, admin_email: str, ip: str, action: str,
                            target_type: str = '', target_id: Optional[int] = None, detail: str = '') -> None:
        with self.get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute(
                'INSERT INTO admin_audit (admin_id, admin_email, ip, action, target_type, target_id, detail)'
                ' VALUES (?, ?, ?, ?, ?, ?, ?)',
                (admin_id, admin_email or '', ip or '', action, target_type or '', target_id, (detail or '')[:500]))

    def list_admin_actions(self, before: Optional[int] = None, limit: int = 50,
                           target_type: Optional[str] = None, target_id: Optional[int] = None) -> list:
        where, args = [], []
        if before:
            where.append('id < ?')
            args.append(int(before))
        if target_type:
            where.append('target_type = ?')
            args.append(target_type)
        if target_id is not None:
            where.append('target_id = ?')
            args.append(int(target_id))
        sql = 'SELECT * FROM admin_audit' + (' WHERE ' + ' AND '.join(where) if where else '')
        sql += ' ORDER BY id DESC LIMIT ?'
        args.append(int(limit))
        with self.get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute(sql, tuple(args))
            rows = [dict(r) for r in cursor.fetchall()]
        for row in rows:
            if row.get('at') is not None and not isinstance(row['at'], str):
                row['at'] = row['at'].isoformat()
        return rows

    def count_accounts_by_home(self) -> Dict[int, int]:
        with self.get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute('SELECT home_key_id, COUNT(*) AS n FROM account_home GROUP BY home_key_id')
            return {int(dict(r)['home_key_id']): int(dict(r)['n']) for r in cursor.fetchall()}

    def list_home_accounts(self, home_key_id: int) -> list:
        with self.get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute(
                'SELECT k.id, k.name, k.identifier, k.active, k.created_at, k.password_hash IS NOT NULL AS has_password'
                ' FROM account_home h JOIN api_keys k ON k.id = h.api_key_id'
                ' WHERE h.home_key_id = ? ORDER BY k.identifier', (home_key_id,))
            rows = [dict(r) for r in cursor.fetchall()]
        for row in rows:
            row['has_password'] = bool(row['has_password'])
            if row.get('created_at') is not None and not isinstance(row['created_at'], str):
                row['created_at'] = row['created_at'].isoformat()
        return rows

    def clear_home(self, home_key_id: int) -> int:
        """Accounts of a site that's deleted belong to no site (they keep ephemeralREST's emails)."""
        with self.get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute('DELETE FROM account_home WHERE home_key_id = ?', (home_key_id,))
            return cursor.rowcount

    def forget_site(self, key_id: int) -> None:
        with self.get_connection() as conn:
            cursor = conn.cursor()
            for table in ('key_link_origins', 'key_email_delivery'):
                cursor.execute(f'DELETE FROM {table} WHERE api_key_id = ?', (key_id,))

    def save_token_links(self, token: str, links: Optional[dict], via_key_id: Optional[int]) -> None:
        if not links and via_key_id is None:
            return
        with self.get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute('INSERT INTO token_links (token, links, via_key_id) VALUES (?, ?, ?)',
                           (token, json.dumps(links or {}), via_key_id))

    def get_token_links(self, token: str) -> Dict[str, Any]:
        with self.get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute('SELECT links, via_key_id FROM token_links WHERE token = ?', (token,))
            row = cursor.fetchone()
        if not row:
            return {'links': {}, 'via_key_id': None}
        row = dict(row)
        try:
            links = json.loads(row['links'] or '{}')
        except Exception:
            links = {}
        return {'links': links, 'via_key_id': row['via_key_id']}

    def _init_schema_sqlite(self, cursor):
        """Initialize the SQLite database with all required tables"""

        # ------------------------------------------------------------------
        # Existing tables (unchanged)
        # ------------------------------------------------------------------

        cursor.execute('''
            CREATE TABLE IF NOT EXISTS locations
            (
                id                INTEGER PRIMARY KEY AUTOINCREMENT,
                query_text        TEXT UNIQUE NOT NULL,
                query_hash        TEXT UNIQUE NOT NULL,
                latitude          REAL NOT NULL,
                longitude         REAL NOT NULL,
                formatted_address TEXT NOT NULL,
                timezone          TEXT NOT NULL,
                created_at        TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                last_used         TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
        ''')

        cursor.execute('''
            CREATE TABLE IF NOT EXISTS charts
            (
                id             TEXT PRIMARY KEY,
                chart_name     TEXT DEFAULT 'Untitled Chart',
                datetime_utc   TEXT NOT NULL,
                datetime_local TEXT NOT NULL,
                location_id    INTEGER NOT NULL,
                chart_data     TEXT NOT NULL,
                chart_hash     TEXT UNIQUE NOT NULL,
                created_at     TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                last_accessed  TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                access_count   INTEGER DEFAULT 1,
                FOREIGN KEY (location_id) REFERENCES locations (id)
            )
        ''')

        # Migrations: add columns to charts if missing from older databases
        cursor.execute("PRAGMA table_info(charts)")
        columns = [column[1] for column in cursor.fetchall()]
        if 'chart_name' not in columns:
            cursor.execute("ALTER TABLE charts ADD COLUMN chart_name TEXT DEFAULT 'Untitled Chart'")
            logger.info("Migration: added chart_name column to charts table")
        if 'chart_type' not in columns:
            cursor.execute("ALTER TABLE charts ADD COLUMN chart_type TEXT NOT NULL DEFAULT 'natal'")
            logger.info("Migration: added chart_type column to charts table")

        # Derived charts — all charts calculated from a primary radix
        cursor.execute('''
            CREATE TABLE IF NOT EXISTS derived_charts
            (
                id                  TEXT PRIMARY KEY,
                chart_id            TEXT NOT NULL,
                secondary_chart_id  TEXT,
                chart_type          TEXT NOT NULL,
                chart_name          TEXT DEFAULT 'Untitled',
                reference_date      TEXT NOT NULL,
                chart_data          TEXT NOT NULL,
                chart_hash          TEXT UNIQUE NOT NULL,
                created_at          TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                last_accessed       TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                access_count        INTEGER DEFAULT 1,
                FOREIGN KEY (chart_id)           REFERENCES charts(id),
                FOREIGN KEY (secondary_chart_id) REFERENCES charts(id)
            )
        ''')


        # ------------------------------------------------------------------
        # API key management tables
        # ------------------------------------------------------------------

        cursor.execute("""
            CREATE TABLE IF NOT EXISTS api_keys
            (
                id              INTEGER PRIMARY KEY AUTOINCREMENT,
                key_type        TEXT NOT NULL DEFAULT 'user',
                name            TEXT NOT NULL,
                identifier      TEXT NOT NULL UNIQUE,
                key_enc         TEXT NOT NULL,
                key_prefix      TEXT NOT NULL,
                admin           INTEGER NOT NULL DEFAULT 0,
                active          INTEGER NOT NULL DEFAULT 1,
                rate_per_minute INTEGER,
                rate_per_hour   INTEGER,
                rate_per_day    INTEGER,
                output_config   TEXT,
                password_hash         TEXT,
                must_change_password  INTEGER NOT NULL DEFAULT 1,
                created_at      TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                updated_at      TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
        """)

        # Migrations for api_keys table
        cursor.execute("PRAGMA table_info(api_keys)")
        _api_key_cols = {column[1]: column for column in cursor.fetchall()}

        # Fix: if key_type column has a NOT NULL constraint with no default,
        # SQLite cannot ALTER COLUMN — we must recreate the table.
        # Detect this by checking whether the column has a dflt_value.
        # PRAGMA table_info returns: (cid, name, type, notnull, dflt_value, pk)
        _needs_recreate = False
        if 'key_type' in _api_key_cols:
            _col = _api_key_cols['key_type']
            # dflt_value is index 4; if NOT NULL (index 3 == 1) and no default
            if _col[3] == 1 and _col[4] is None:
                _needs_recreate = True

        if _needs_recreate:
            logger.info("Migration: recreating api_keys table to fix key_type constraint")
            cursor.execute("""
                CREATE TABLE IF NOT EXISTS api_keys_new
                (
                    id              INTEGER PRIMARY KEY AUTOINCREMENT,
                    key_type        TEXT NOT NULL DEFAULT 'user',
                    name            TEXT NOT NULL,
                    identifier      TEXT NOT NULL UNIQUE,
                    key_enc         TEXT NOT NULL,
                    key_prefix      TEXT NOT NULL,
                    admin           INTEGER NOT NULL DEFAULT 0,
                    active          INTEGER NOT NULL DEFAULT 1,
                    rate_per_minute INTEGER,
                    rate_per_hour   INTEGER,
                    rate_per_day    INTEGER,
                    output_config   TEXT,
                    password_hash         TEXT,
                    must_change_password  INTEGER NOT NULL DEFAULT 1,
                    created_at      TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                    updated_at      TIMESTAMP DEFAULT CURRENT_TIMESTAMP
                )
            """)
            cursor.execute("""
                INSERT INTO api_keys_new
                    (id, key_type, name, identifier, key_enc, key_prefix,
                     admin, active, rate_per_minute, rate_per_hour, rate_per_day,
                     output_config, created_at, updated_at)
                SELECT
                    id,
                    COALESCE(key_type, 'user'),
                    name, identifier, key_enc, key_prefix,
                    admin, active, rate_per_minute, rate_per_hour, rate_per_day,
                    output_config, created_at, updated_at
                FROM api_keys
            """)
            cursor.execute("DROP TABLE api_keys")
            cursor.execute("ALTER TABLE api_keys_new RENAME TO api_keys")
            cursor.execute("CREATE UNIQUE INDEX IF NOT EXISTS idx_api_keys_identifier ON api_keys(identifier)")
            cursor.execute("CREATE INDEX IF NOT EXISTS idx_api_keys_prefix ON api_keys(key_prefix)")
            logger.info("Migration: api_keys table recreated successfully")
            # Refresh column info after recreation
            cursor.execute("PRAGMA table_info(api_keys)")
            _api_key_cols = {column[1]: column for column in cursor.fetchall()}

        # Add password columns if missing
        if 'password_hash' not in _api_key_cols:
            cursor.execute("ALTER TABLE api_keys ADD COLUMN password_hash TEXT")
            logger.info("Migration: added password_hash column to api_keys")
        if 'must_change_password' not in _api_key_cols:
            cursor.execute("ALTER TABLE api_keys ADD COLUMN must_change_password INTEGER NOT NULL DEFAULT 1")
            logger.info("Migration: added must_change_password column to api_keys")

        cursor.execute("""
            CREATE TABLE IF NOT EXISTS key_class_limits
            (
                key_type        TEXT PRIMARY KEY,
                rate_per_minute INTEGER NOT NULL DEFAULT 10,
                rate_per_hour   INTEGER NOT NULL DEFAULT 50,
                rate_per_day    INTEGER NOT NULL DEFAULT 200,
                updated_at      TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
        """)

        cursor.execute("INSERT OR IGNORE INTO key_class_limits (key_type, rate_per_minute, rate_per_hour, rate_per_day) VALUES ('user', 10, 100, 500)")

        cursor.execute("CREATE INDEX IF NOT EXISTS idx_api_keys_prefix ON api_keys(key_prefix)")
        cursor.execute("CREATE INDEX IF NOT EXISTS idx_api_keys_type   ON api_keys(key_type)")
        cursor.execute("CREATE INDEX IF NOT EXISTS idx_api_keys_active ON api_keys(active)")

        # ------------------------------------------------------------------
        # Federated service registry — admin-curated list of known external
        # services a key can be granted access to. `slug` is what
        # api_key_services.service actually stores; this table exists so
        # the portal can present a real list (with names/descriptions)
        # instead of admins typing free-text service names from memory.
        # ------------------------------------------------------------------
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS federated_services
            (
                id           INTEGER PRIMARY KEY AUTOINCREMENT,
                slug         TEXT UNIQUE NOT NULL,
                display_name TEXT NOT NULL,
                description  TEXT,
                base_url     TEXT,
                active       INTEGER NOT NULL DEFAULT 1,
                created_at   TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                updated_at   TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
        """)
        cursor.execute("CREATE INDEX IF NOT EXISTS idx_federated_services_active ON federated_services(active)")

        # ------------------------------------------------------------------
        # Federated service access grants.
        #
        # ephemeral.rest can act as the shared identity provider for a
        # cluster of companion services that read this same database:
        # holding a key is enough to authenticate against ephemeral.rest
        # itself, and a key can additionally be granted access to any
        # number of arbitrarily-named external services, each of which
        # checks its own grants directly against this table rather than
        # calling back to ephemeral.rest per request. Service names are
        # free text chosen by whoever operates the companion service —
        # nothing here is specific to any particular deployment.
        # ------------------------------------------------------------------
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS api_key_services
            (
                id         INTEGER PRIMARY KEY AUTOINCREMENT,
                key_id     INTEGER NOT NULL REFERENCES api_keys(id),
                service    TEXT NOT NULL,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                UNIQUE(key_id, service)
            )
        """)
        cursor.execute("CREATE INDEX IF NOT EXISTS idx_key_services_key     ON api_key_services(key_id)")
        cursor.execute("CREATE INDEX IF NOT EXISTS idx_key_services_service ON api_key_services(service)")


        # ------------------------------------------------------------------
        # Registration and verification tables
        # ------------------------------------------------------------------

        # registration_requests table removed — flat self-serve registration,
        # no admin approval workflow.

        # Email verification tokens for user key activation
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS email_verifications
            (
                id          INTEGER PRIMARY KEY AUTOINCREMENT,
                api_key_id  INTEGER NOT NULL,
                token       TEXT NOT NULL UNIQUE,
                email       TEXT NOT NULL,
                used        INTEGER NOT NULL DEFAULT 0,
                created_at  TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                expires_at  TIMESTAMP NOT NULL,
                FOREIGN KEY (api_key_id) REFERENCES api_keys(id)
            )
        """)

        cursor.execute("CREATE INDEX IF NOT EXISTS idx_email_verif_token   ON email_verifications(token)")
        cursor.execute("CREATE INDEX IF NOT EXISTS idx_email_verif_key     ON email_verifications(api_key_id)")


        # ------------------------------------------------------------------
        # Login — 2FA codes and trusted devices
        # ------------------------------------------------------------------

        # Short-lived numeric codes emailed during the 2FA login step
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS login_2fa_codes
            (
                id          INTEGER PRIMARY KEY AUTOINCREMENT,
                api_key_id  INTEGER NOT NULL,
                code        TEXT NOT NULL,
                used        INTEGER NOT NULL DEFAULT 0,
                created_at  TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                expires_at  TIMESTAMP NOT NULL,
                FOREIGN KEY (api_key_id) REFERENCES api_keys(id)
            )
        """)

        cursor.execute("CREATE INDEX IF NOT EXISTS idx_login_2fa_key ON login_2fa_codes(api_key_id)")

        # Trusted-device tokens — allow skipping 2FA on recognised machines.
        # Token is stored as a portal cookie; lifetime is configurable via
        # TRUSTED_DEVICE_DAYS (default 28).
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS trusted_devices
            (
                id          INTEGER PRIMARY KEY AUTOINCREMENT,
                api_key_id  INTEGER NOT NULL,
                token       TEXT NOT NULL UNIQUE,
                created_at  TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                expires_at  TIMESTAMP NOT NULL,
                FOREIGN KEY (api_key_id) REFERENCES api_keys(id)
            )
        """)

        cursor.execute("CREATE INDEX IF NOT EXISTS idx_trusted_device_token ON trusted_devices(token)")
        cursor.execute("CREATE INDEX IF NOT EXISTS idx_trusted_device_key   ON trusted_devices(api_key_id)")


        # ------------------------------------------------------------------
        # SMTP configuration (single row, upserted by key)
        # ------------------------------------------------------------------
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS smtp_config
            (
                `key`      TEXT PRIMARY KEY,
                `value`    TEXT NOT NULL,
                updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
        """)

        # ------------------------------------------------------------------
        # Portal settings — configurable admin portal behaviour
        # ------------------------------------------------------------------
        # Simple key/value store. Defaults are baked into the application;
        # only values that differ from defaults are stored here.

        cursor.execute("""
            CREATE TABLE IF NOT EXISTS portal_settings
            (
                `key`      TEXT PRIMARY KEY,
                `value`    TEXT NOT NULL,
                updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
        """)

        # ------------------------------------------------------------------
        # New canonical place tables
        # ------------------------------------------------------------------

        # One row per real-world place
        cursor.execute('''
            CREATE TABLE IF NOT EXISTS canonical_places
            (
                id              INTEGER PRIMARY KEY AUTOINCREMENT,
                normalized_key  TEXT UNIQUE NOT NULL,
                google_place_id TEXT,
                formatted_name  TEXT NOT NULL,
                locality        TEXT,
                admin_area_1    TEXT,
                admin_area_2    TEXT,
                country         TEXT,
                country_code    TEXT,
                created_at      TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                updated_at      TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
        ''')

        # Many user-entered strings mapping to one canonical place
        cursor.execute('''
            CREATE TABLE IF NOT EXISTS place_aliases
            (
                id                  INTEGER PRIMARY KEY AUTOINCREMENT,
                alias_text          TEXT NOT NULL,
                normalized_alias    TEXT UNIQUE NOT NULL,
                canonical_place_id  INTEGER NOT NULL,
                created_at          TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                FOREIGN KEY (canonical_place_id) REFERENCES canonical_places (id)
            )
        ''')

        # Temporary Google-derived geocode/timezone cache, expires after 30 days
        cursor.execute('''
            CREATE TABLE IF NOT EXISTS place_cache
            (
                id                  INTEGER PRIMARY KEY AUTOINCREMENT,
                canonical_place_id  INTEGER UNIQUE NOT NULL,
                latitude            REAL NOT NULL,
                longitude           REAL NOT NULL,
                timezone_id         TEXT NOT NULL,
                utc_offset_seconds  INTEGER NOT NULL DEFAULT 0,
                dst_offset_seconds  INTEGER NOT NULL DEFAULT 0,
                geocode_source      TEXT NOT NULL DEFAULT 'google',
                fetched_at          TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                expires_at          TIMESTAMP NOT NULL,
                FOREIGN KEY (canonical_place_id) REFERENCES canonical_places (id)
            )
        ''')

        # Audit log of every resolution attempt
        cursor.execute('''
            CREATE TABLE IF NOT EXISTS place_lookup_log
            (
                id                  INTEGER PRIMARY KEY AUTOINCREMENT,
                input_text          TEXT NOT NULL,
                normalized_input    TEXT NOT NULL,
                matched_alias_id    INTEGER,
                matched_place_id    INTEGER,
                cache_hit           INTEGER NOT NULL DEFAULT 0,
                google_called       INTEGER NOT NULL DEFAULT 0,
                success             INTEGER NOT NULL DEFAULT 0,
                error_message       TEXT,
                created_at          TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
        ''')

        # ------------------------------------------------------------------
        # Indexes
        # ------------------------------------------------------------------

        # Existing
        cursor.execute('CREATE INDEX IF NOT EXISTS idx_locations_query_hash    ON locations(query_hash)')
        cursor.execute('CREATE INDEX IF NOT EXISTS idx_charts_hash             ON charts(chart_hash)')
        cursor.execute('CREATE INDEX IF NOT EXISTS idx_charts_location         ON charts(location_id)')
        cursor.execute('CREATE INDEX IF NOT EXISTS idx_charts_last_accessed    ON charts(last_accessed)')
        cursor.execute('CREATE INDEX IF NOT EXISTS idx_locations_last_used     ON locations(last_used)')

        # New
        cursor.execute('CREATE INDEX IF NOT EXISTS idx_canonical_places_key    ON canonical_places(normalized_key)')
        cursor.execute('CREATE INDEX IF NOT EXISTS idx_canonical_places_gid    ON canonical_places(google_place_id)')
        cursor.execute('CREATE INDEX IF NOT EXISTS idx_place_aliases_norm      ON place_aliases(normalized_alias)')
        cursor.execute('CREATE INDEX IF NOT EXISTS idx_place_aliases_place     ON place_aliases(canonical_place_id)')
        cursor.execute('CREATE INDEX IF NOT EXISTS idx_place_cache_place       ON place_cache(canonical_place_id)')
        cursor.execute('CREATE INDEX IF NOT EXISTS idx_place_cache_expires     ON place_cache(expires_at)')
        cursor.execute('CREATE INDEX IF NOT EXISTS idx_place_log_created       ON place_lookup_log(created_at)')

        # Derived charts indexes
        cursor.execute('CREATE INDEX IF NOT EXISTS idx_derived_chart_id        ON derived_charts(chart_id)')
        cursor.execute('CREATE INDEX IF NOT EXISTS idx_derived_secondary_id    ON derived_charts(secondary_chart_id)')
        cursor.execute('CREATE INDEX IF NOT EXISTS idx_derived_type            ON derived_charts(chart_type)')
        cursor.execute('CREATE INDEX IF NOT EXISTS idx_derived_hash            ON derived_charts(chart_hash)')
        cursor.execute('CREATE INDEX IF NOT EXISTS idx_derived_last_accessed   ON derived_charts(last_accessed)')

        # Email templates
        cursor.execute('''
            CREATE TABLE IF NOT EXISTS email_templates
            (
                id              INTEGER PRIMARY KEY AUTOINCREMENT,
                name            VARCHAR(64) UNIQUE NOT NULL,
                bg_color        VARCHAR(16)  NOT NULL DEFAULT '#f4f4f4',
                panel_color     VARCHAR(16)  NOT NULL DEFAULT '#ffffff',
                text_color      VARCHAR(16)  NOT NULL DEFAULT '#1a1a1a',
                content_width   INTEGER      NOT NULL DEFAULT 600,
                header_align    VARCHAR(8)   NOT NULL DEFAULT 'left',
                subject         TEXT,
                header_text     TEXT,
                body_text       TEXT,
                footer_text     TEXT,
                updated_at      TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
        ''')

        # ------------------------------------------------------------------
        # Permanent chart archive — never cleaned up, append-only
        # Records every chart ever calculated for potential recalculation.
        # INSERT OR IGNORE on chart_id means the first calculation wins;
        # recalcs update the live charts table but never touch this record.
        # ------------------------------------------------------------------
        cursor.execute('''
            CREATE TABLE IF NOT EXISTS chart_archive
            (
                chart_id            TEXT PRIMARY KEY,
                chart_name          TEXT NOT NULL,
                datetime_utc        TEXT NOT NULL,
                datetime_local      TEXT NOT NULL,
                location            TEXT NOT NULL,
                first_calculated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                key_id              INTEGER
            )
        ''')

        cursor.execute(
            'CREATE INDEX IF NOT EXISTS idx_archive_name ON chart_archive(chart_name)'
        )
        cursor.execute(
            'CREATE INDEX IF NOT EXISTS idx_archive_datetime ON chart_archive(datetime_utc)'
        )

        # Migration: record which API key first calculated each archived
        # chart. Deliberately NOT a foreign key to api_keys — the archive is
        # permanent, and deleting a key must neither be blocked by it nor
        # erase who calculated its charts. Ids are never reused, so a
        # dangling key_id still identifies the (deleted) account. Entries
        # archived before this column existed stay NULL: owner unknown.
        cursor.execute("PRAGMA table_info(chart_archive)")
        archive_columns = [column[1] for column in cursor.fetchall()]
        if 'key_id' not in archive_columns:
            cursor.execute("ALTER TABLE chart_archive ADD COLUMN key_id INTEGER")
            logger.info("Migration: added key_id column to chart_archive table")
        cursor.execute(
            'CREATE INDEX IF NOT EXISTS idx_archive_key ON chart_archive(key_id)'
        )

        # ------------------------------------------------------------------
        # Chart recalculation history — linked to chart_archive
        # Records every recalculation of a chart, preserving what changed.
        # A note field allows the reason to be recorded (e.g. "Birth time
        # confirmed from birth certificate").
        # ------------------------------------------------------------------
        cursor.execute('''
            CREATE TABLE IF NOT EXISTS chart_recalculations
            (
                id              INTEGER PRIMARY KEY AUTOINCREMENT,
                chart_id        TEXT NOT NULL
                                    REFERENCES chart_archive(chart_id),
                chart_name      TEXT NOT NULL,
                datetime_utc    TEXT NOT NULL,
                datetime_local  TEXT NOT NULL,
                location        TEXT NOT NULL,
                note            TEXT,
                recalculated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
        ''')

        cursor.execute(
            'CREATE INDEX IF NOT EXISTS idx_recalc_chart_id '
            'ON chart_recalculations(chart_id)'
        )
        cursor.execute(
            'CREATE INDEX IF NOT EXISTS idx_recalc_at '
            'ON chart_recalculations(recalculated_at)'
        )

        cursor.execute('''
            CREATE TABLE IF NOT EXISTS views
            (
                id            INTEGER PRIMARY KEY AUTOINCREMENT,
                view_id       TEXT UNIQUE NOT NULL,
                key_id        INTEGER NOT NULL REFERENCES api_keys(id),
                data          TEXT NOT NULL,
                created_at    TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                updated_at    TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                last_accessed TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
        ''')

        # Account store — general-purpose per-account JSON documents
        # (account_store.py). Content is opaque to the server; namespace and
        # doc_key are chosen by the client application. account_store_seq is
        # each account's change counter, used by the store's change feed.
        cursor.execute('''
            CREATE TABLE IF NOT EXISTS account_documents
            (
                key_id      INTEGER NOT NULL,
                namespace   TEXT    NOT NULL,
                doc_key     TEXT    NOT NULL,
                content     TEXT,
                meta        TEXT,
                revision    INTEGER NOT NULL,
                seq         INTEGER NOT NULL,
                size        INTEGER NOT NULL DEFAULT 0,
                created_at  TEXT    NOT NULL,
                updated_at  TEXT    NOT NULL,
                deleted_at  TEXT,
                PRIMARY KEY (key_id, namespace, doc_key)
            )
        ''')
        cursor.execute('''
            CREATE TABLE IF NOT EXISTS account_store_seq
            (
                key_id INTEGER PRIMARY KEY,
                seq    INTEGER NOT NULL DEFAULT 0
            )
        ''')
        cursor.execute('CREATE INDEX IF NOT EXISTS idx_account_documents_feed '
                       'ON account_documents (key_id, namespace, seq)')
        cursor.execute('CREATE INDEX IF NOT EXISTS idx_account_documents_deleted '
                       'ON account_documents (deleted_at)')

        # Account chart manifest — per-account list of "which charts are
        # mine", so a client can sync its local chart list across
        # machines. Never stores planetary_positions — that stays in the
        # existing charts/derived_charts tables (which have no owner
        # column by design); this table only tracks which uuids belong
        # to which account.
        cursor.execute('''
            CREATE TABLE IF NOT EXISTS account_charts
            (
                key_id      INTEGER NOT NULL REFERENCES api_keys(id),
                chart_uuid  TEXT NOT NULL,
                type        TEXT NOT NULL,
                parent_uuid TEXT,
                name        TEXT,
                date        TEXT,
                time        TEXT,
                location    TEXT,
                updated_at  TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                PRIMARY KEY (key_id, chart_uuid)
            )
        ''')

        # Migration: add last_accessed to views if missing from older databases
        cursor.execute("PRAGMA table_info(views)")
        view_columns = [column[1] for column in cursor.fetchall()]
        if 'last_accessed' not in view_columns:
            cursor.execute(
                "ALTER TABLE views ADD COLUMN last_accessed TIMESTAMP DEFAULT CURRENT_TIMESTAMP"
            )
            # Back-fill from updated_at so existing rows get a sensible value
            cursor.execute(
                "UPDATE views SET last_accessed = updated_at WHERE last_accessed IS NULL"
            )
            logger.info("Migration: added last_accessed column to views table")

        # ------------------------------------------------------------------
        # GeoNames cities5000 — offline geocoding / autocomplete source
        # ------------------------------------------------------------------

        cursor.execute('''
            CREATE TABLE IF NOT EXISTS cities
            (
                geoname_id   INTEGER PRIMARY KEY,
                name         TEXT NOT NULL,
                ascii_name   TEXT NOT NULL,
                country_code TEXT NOT NULL,
                admin1_code  TEXT,
                latitude     REAL NOT NULL,
                longitude    REAL NOT NULL,
                timezone_id  TEXT NOT NULL,
                population   INTEGER,
                admin2_code  TEXT,
                admin1_name  TEXT,
                admin2_name  TEXT,
                country_name TEXT
            )
        ''')
        # Migration: region and country names (1.0.2), filled by the next cities import
        cursor.execute("PRAGMA table_info(cities)")
        city_columns = [column[1] for column in cursor.fetchall()]
        for column in ('admin2_code', 'admin1_name', 'admin2_name', 'country_name'):
            if column not in city_columns:
                cursor.execute(f"ALTER TABLE cities ADD COLUMN {column} TEXT")
                logger.info(f"Migration: added {column} column to cities table")

        cursor.execute('''
            CREATE TABLE IF NOT EXISTS cities_import_meta
            (
                id          INTEGER PRIMARY KEY CHECK (id = 1),
                filename    TEXT NOT NULL,
                row_count   INTEGER NOT NULL,
                imported_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
        ''')

        cursor.execute('CREATE INDEX IF NOT EXISTS idx_cities_ascii  ON cities(ascii_name)')
        cursor.execute('CREATE INDEX IF NOT EXISTS idx_cities_name   ON cities(name)')
        cursor.execute('CREATE INDEX IF NOT EXISTS idx_cities_cc     ON cities(country_code)')

    def _mysql_create_index(self, cursor, sql: str):
        """
        MySQL's CREATE INDEX has no IF NOT EXISTS clause. Swallow the
        resulting "duplicate key name" error on repeat runs so schema
        init stays idempotent, matching the CREATE TABLE IF NOT EXISTS
        semantics used everywhere else in this file.
        """
        try:
            cursor.execute(sql)
        except Exception as e:
            msg = str(e).lower()
            if 'duplicate key name' in msg or 'already exists' in msg:
                return
            raise

    def _mysql_add_column_if_missing(self, cursor, table: str, column: str, definition: str):
        """
        MySQL has no ADD COLUMN IF NOT EXISTS (that's MariaDB-only), and this
        file's MySQL schema had no column migrations until now — every table
        was created complete. Check information_schema first so schema init
        stays idempotent and upgrades an existing database in place.
        """
        cursor.execute(
            "SELECT COUNT(*) AS n FROM information_schema.COLUMNS "
            "WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = ? AND COLUMN_NAME = ?",
            (table, column)
        )
        row = cursor.fetchone()
        if row is not None and int(row['n']) == 0:
            cursor.execute(f"ALTER TABLE {table} ADD COLUMN {column} {definition}")
            logger.info(f"Migration: added {column} column to {table} table")

    def _init_schema_mysql(self, cursor):
        """
        Initialize the MySQL database with all required tables.

        This is a fresh-schema creation (final column set already applied)
        rather than a port of the SQLite migration history above — MySQL
        support is new, so there is no legacy MySQL data to migrate from.
        TEXT/BLOB columns that need a PRIMARY KEY, UNIQUE, or plain index
        are sized as VARCHAR instead, since MySQL requires an explicit key
        length for any indexed TEXT/BLOB column.
        """
        charset = "ENGINE=InnoDB DEFAULT CHARSET=utf8mb4"

        cursor.execute(f'''
            CREATE TABLE IF NOT EXISTS locations
            (
                id                INT AUTO_INCREMENT PRIMARY KEY,
                query_text        VARCHAR(255) UNIQUE NOT NULL,
                query_hash        VARCHAR(32) UNIQUE NOT NULL,
                latitude          DOUBLE NOT NULL,
                longitude         DOUBLE NOT NULL,
                formatted_address TEXT NOT NULL,
                timezone          VARCHAR(64) NOT NULL,
                created_at        TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                last_used         TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            ) {charset}
        ''')

        cursor.execute(f'''
            CREATE TABLE IF NOT EXISTS charts
            (
                id             VARCHAR(36) PRIMARY KEY,
                chart_name     VARCHAR(255) DEFAULT 'Untitled Chart',
                chart_type     VARCHAR(32) NOT NULL DEFAULT 'natal',
                datetime_utc   VARCHAR(64) NOT NULL,
                datetime_local VARCHAR(64) NOT NULL,
                location_id    INT NOT NULL,
                chart_data     LONGTEXT NOT NULL,
                chart_hash     VARCHAR(32) UNIQUE NOT NULL,
                created_at     TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                last_accessed  TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                access_count   INT DEFAULT 1,
                FOREIGN KEY (location_id) REFERENCES locations (id)
            ) {charset}
        ''')

        cursor.execute(f'''
            CREATE TABLE IF NOT EXISTS derived_charts
            (
                id                  VARCHAR(36) PRIMARY KEY,
                chart_id            VARCHAR(36) NOT NULL,
                secondary_chart_id  VARCHAR(36),
                chart_type          VARCHAR(32) NOT NULL,
                chart_name          VARCHAR(255) DEFAULT 'Untitled',
                reference_date      TEXT NOT NULL,
                chart_data          LONGTEXT NOT NULL,
                chart_hash          VARCHAR(32) UNIQUE NOT NULL,
                created_at          TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                last_accessed       TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                access_count        INT DEFAULT 1,
                FOREIGN KEY (chart_id)           REFERENCES charts(id),
                FOREIGN KEY (secondary_chart_id) REFERENCES charts(id)
            ) {charset}
        ''')

        # ------------------------------------------------------------------
        # API key management tables
        # ------------------------------------------------------------------
        cursor.execute(f"""
            CREATE TABLE IF NOT EXISTS api_keys
            (
                id              INT AUTO_INCREMENT PRIMARY KEY,
                key_type        VARCHAR(32) NOT NULL DEFAULT 'user',
                name            TEXT NOT NULL,
                identifier      VARCHAR(255) NOT NULL UNIQUE,
                key_enc         TEXT NOT NULL,
                key_prefix      VARCHAR(32) NOT NULL,
                admin           INT NOT NULL DEFAULT 0,
                active          INT NOT NULL DEFAULT 1,
                rate_per_minute INT,
                rate_per_hour   INT,
                rate_per_day    INT,
                output_config   LONGTEXT,
                password_hash         TEXT,
                must_change_password  INT NOT NULL DEFAULT 1,
                created_at      TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                updated_at      TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            ) {charset}
        """)

        cursor.execute(f"""
            CREATE TABLE IF NOT EXISTS key_class_limits
            (
                key_type        VARCHAR(32) PRIMARY KEY,
                rate_per_minute INT NOT NULL DEFAULT 10,
                rate_per_hour   INT NOT NULL DEFAULT 50,
                rate_per_day    INT NOT NULL DEFAULT 200,
                updated_at      TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            ) {charset}
        """)

        cursor.execute(
            "INSERT IGNORE INTO key_class_limits (key_type, rate_per_minute, rate_per_hour, rate_per_day) "
            "VALUES ('user', 10, 100, 500)"
        )

        self._mysql_create_index(cursor, "CREATE INDEX idx_api_keys_prefix ON api_keys(key_prefix)")
        self._mysql_create_index(cursor, "CREATE INDEX idx_api_keys_type   ON api_keys(key_type)")
        self._mysql_create_index(cursor, "CREATE INDEX idx_api_keys_active ON api_keys(active)")

        # ------------------------------------------------------------------
        # Federated service registry — admin-curated list of known external
        # services a key can be granted access to. `slug` is what
        # api_key_services.service actually stores; VARCHAR(32) to match
        # that column's size.
        # ------------------------------------------------------------------
        cursor.execute(f"""
            CREATE TABLE IF NOT EXISTS federated_services
            (
                id           INT AUTO_INCREMENT PRIMARY KEY,
                slug         VARCHAR(32) UNIQUE NOT NULL,
                display_name VARCHAR(255) NOT NULL,
                description  TEXT,
                base_url     TEXT,
                active       INT NOT NULL DEFAULT 1,
                created_at   TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                updated_at   TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            ) {charset}
        """)
        self._mysql_create_index(cursor, "CREATE INDEX idx_federated_services_active ON federated_services(active)")

        # ------------------------------------------------------------------
        # Federated service access grants.
        #
        # ephemeral.rest can act as the shared identity provider for a
        # cluster of companion services that read this same database:
        # holding a key is enough to authenticate against ephemeral.rest
        # itself, and a key can additionally be granted access to any
        # number of arbitrarily-named external services, each of which
        # checks its own grants directly against this table rather than
        # calling back to ephemeral.rest per request. Service names are
        # free text chosen by whoever operates the companion service —
        # nothing here is specific to any particular deployment.
        # ------------------------------------------------------------------
        cursor.execute(f"""
            CREATE TABLE IF NOT EXISTS api_key_services
            (
                id         INT AUTO_INCREMENT PRIMARY KEY,
                key_id     INT NOT NULL REFERENCES api_keys(id),
                service    VARCHAR(32) NOT NULL,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                UNIQUE(key_id, service)
            ) {charset}
        """)
        self._mysql_create_index(cursor, "CREATE INDEX idx_key_services_key     ON api_key_services(key_id)")
        self._mysql_create_index(cursor, "CREATE INDEX idx_key_services_service ON api_key_services(service)")

        # ------------------------------------------------------------------
        # Registration and verification tables
        # ------------------------------------------------------------------
        cursor.execute(f"""
            CREATE TABLE IF NOT EXISTS email_verifications
            (
                id          INT AUTO_INCREMENT PRIMARY KEY,
                api_key_id  INT NOT NULL,
                token       VARCHAR(255) NOT NULL UNIQUE,
                email       TEXT NOT NULL,
                used        INT NOT NULL DEFAULT 0,
                created_at  TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                expires_at  TIMESTAMP NOT NULL,
                FOREIGN KEY (api_key_id) REFERENCES api_keys(id)
            ) {charset}
        """)
        self._mysql_create_index(cursor, "CREATE INDEX idx_email_verif_key ON email_verifications(api_key_id)")

        # ------------------------------------------------------------------
        # Login — 2FA codes and trusted devices
        # ------------------------------------------------------------------
        cursor.execute(f"""
            CREATE TABLE IF NOT EXISTS login_2fa_codes
            (
                id          INT AUTO_INCREMENT PRIMARY KEY,
                api_key_id  INT NOT NULL,
                code        TEXT NOT NULL,
                used        INT NOT NULL DEFAULT 0,
                created_at  TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                expires_at  TIMESTAMP NOT NULL,
                FOREIGN KEY (api_key_id) REFERENCES api_keys(id)
            ) {charset}
        """)
        self._mysql_create_index(cursor, "CREATE INDEX idx_login_2fa_key ON login_2fa_codes(api_key_id)")

        cursor.execute(f"""
            CREATE TABLE IF NOT EXISTS trusted_devices
            (
                id          INT AUTO_INCREMENT PRIMARY KEY,
                api_key_id  INT NOT NULL,
                token       VARCHAR(255) NOT NULL UNIQUE,
                created_at  TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                expires_at  TIMESTAMP NOT NULL,
                FOREIGN KEY (api_key_id) REFERENCES api_keys(id)
            ) {charset}
        """)
        self._mysql_create_index(cursor, "CREATE INDEX idx_trusted_device_key ON trusted_devices(api_key_id)")

        # ------------------------------------------------------------------
        # SMTP configuration and portal settings (single-row-per-key stores)
        # `key` is a reserved word in MySQL — backtick-quoted throughout,
        # which also works fine on SQLite.
        # ------------------------------------------------------------------
        cursor.execute(f"""
            CREATE TABLE IF NOT EXISTS smtp_config
            (
                `key`      VARCHAR(64) PRIMARY KEY,
                `value`    TEXT NOT NULL,
                updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            ) {charset}
        """)

        cursor.execute(f"""
            CREATE TABLE IF NOT EXISTS portal_settings
            (
                `key`      VARCHAR(64) PRIMARY KEY,
                `value`    TEXT NOT NULL,
                updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            ) {charset}
        """)

        # ------------------------------------------------------------------
        # Canonical place tables
        # ------------------------------------------------------------------
        cursor.execute(f'''
            CREATE TABLE IF NOT EXISTS canonical_places
            (
                id              INT AUTO_INCREMENT PRIMARY KEY,
                normalized_key  VARCHAR(255) UNIQUE NOT NULL,
                google_place_id VARCHAR(255),
                formatted_name  TEXT NOT NULL,
                locality        TEXT,
                admin_area_1    TEXT,
                admin_area_2    TEXT,
                country         TEXT,
                country_code    VARCHAR(8),
                created_at      TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                updated_at      TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            ) {charset}
        ''')

        cursor.execute(f'''
            CREATE TABLE IF NOT EXISTS place_aliases
            (
                id                  INT AUTO_INCREMENT PRIMARY KEY,
                alias_text          TEXT NOT NULL,
                normalized_alias    VARCHAR(255) UNIQUE NOT NULL,
                canonical_place_id  INT NOT NULL,
                created_at          TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                FOREIGN KEY (canonical_place_id) REFERENCES canonical_places (id)
            ) {charset}
        ''')

        cursor.execute(f'''
            CREATE TABLE IF NOT EXISTS place_cache
            (
                id                  INT AUTO_INCREMENT PRIMARY KEY,
                canonical_place_id  INT UNIQUE NOT NULL,
                latitude            DOUBLE NOT NULL,
                longitude           DOUBLE NOT NULL,
                timezone_id         VARCHAR(64) NOT NULL,
                utc_offset_seconds  INT NOT NULL DEFAULT 0,
                dst_offset_seconds  INT NOT NULL DEFAULT 0,
                geocode_source      VARCHAR(32) NOT NULL DEFAULT 'google',
                fetched_at          TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                expires_at          TIMESTAMP NOT NULL,
                FOREIGN KEY (canonical_place_id) REFERENCES canonical_places (id)
            ) {charset}
        ''')

        cursor.execute(f'''
            CREATE TABLE IF NOT EXISTS place_lookup_log
            (
                id                  INT AUTO_INCREMENT PRIMARY KEY,
                input_text          TEXT NOT NULL,
                normalized_input    TEXT NOT NULL,
                matched_alias_id    INT,
                matched_place_id    INT,
                cache_hit           INT NOT NULL DEFAULT 0,
                google_called       INT NOT NULL DEFAULT 0,
                success             INT NOT NULL DEFAULT 0,
                error_message       TEXT,
                created_at          TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            ) {charset}
        ''')

        # ------------------------------------------------------------------
        # Indexes
        # ------------------------------------------------------------------
        self._mysql_create_index(cursor, 'CREATE INDEX idx_charts_location         ON charts(location_id)')
        self._mysql_create_index(cursor, 'CREATE INDEX idx_charts_last_accessed    ON charts(last_accessed)')
        self._mysql_create_index(cursor, 'CREATE INDEX idx_locations_last_used     ON locations(last_used)')

        self._mysql_create_index(cursor, 'CREATE INDEX idx_canonical_places_gid    ON canonical_places(google_place_id)')
        self._mysql_create_index(cursor, 'CREATE INDEX idx_place_aliases_place     ON place_aliases(canonical_place_id)')
        self._mysql_create_index(cursor, 'CREATE INDEX idx_place_cache_place       ON place_cache(canonical_place_id)')
        self._mysql_create_index(cursor, 'CREATE INDEX idx_place_cache_expires     ON place_cache(expires_at)')
        self._mysql_create_index(cursor, 'CREATE INDEX idx_place_log_created       ON place_lookup_log(created_at)')

        self._mysql_create_index(cursor, 'CREATE INDEX idx_derived_chart_id        ON derived_charts(chart_id)')
        self._mysql_create_index(cursor, 'CREATE INDEX idx_derived_secondary_id    ON derived_charts(secondary_chart_id)')
        self._mysql_create_index(cursor, 'CREATE INDEX idx_derived_type            ON derived_charts(chart_type)')
        self._mysql_create_index(cursor, 'CREATE INDEX idx_derived_last_accessed   ON derived_charts(last_accessed)')

        # Email templates
        cursor.execute(f'''
            CREATE TABLE IF NOT EXISTS email_templates
            (
                id              INT AUTO_INCREMENT PRIMARY KEY,
                name            VARCHAR(64) UNIQUE NOT NULL,
                bg_color        VARCHAR(16)  NOT NULL DEFAULT '#f4f4f4',
                panel_color     VARCHAR(16)  NOT NULL DEFAULT '#ffffff',
                text_color      VARCHAR(16)  NOT NULL DEFAULT '#1a1a1a',
                content_width   INT          NOT NULL DEFAULT 600,
                header_align    VARCHAR(8)   NOT NULL DEFAULT 'left',
                subject         TEXT,
                header_text     TEXT,
                body_text       TEXT,
                footer_text     TEXT,
                updated_at      TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            ) {charset}
        ''')

        # Permanent chart archive
        cursor.execute(f'''
            CREATE TABLE IF NOT EXISTS chart_archive
            (
                chart_id            VARCHAR(36) PRIMARY KEY,
                chart_name          VARCHAR(255) NOT NULL,
                datetime_utc        VARCHAR(64) NOT NULL,
                datetime_local      TEXT NOT NULL,
                location            TEXT NOT NULL,
                first_calculated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                key_id              INT NULL
            ) {charset}
        ''')
        self._mysql_create_index(cursor, 'CREATE INDEX idx_archive_name     ON chart_archive(chart_name)')
        self._mysql_create_index(cursor, 'CREATE INDEX idx_archive_datetime ON chart_archive(datetime_utc)')
        # Existing databases predate key_id — see the SQLite migration above
        # for why this is intentionally not a foreign key.
        self._mysql_add_column_if_missing(cursor, 'chart_archive', 'key_id', 'INT NULL')
        self._mysql_create_index(cursor, 'CREATE INDEX idx_archive_key      ON chart_archive(key_id)')

        cursor.execute(f'''
            CREATE TABLE IF NOT EXISTS chart_recalculations
            (
                id              INT AUTO_INCREMENT PRIMARY KEY,
                chart_id        VARCHAR(36) NOT NULL REFERENCES chart_archive(chart_id),
                chart_name      TEXT NOT NULL,
                datetime_utc    TEXT NOT NULL,
                datetime_local  TEXT NOT NULL,
                location        TEXT NOT NULL,
                note            TEXT,
                recalculated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            ) {charset}
        ''')
        self._mysql_create_index(cursor, 'CREATE INDEX idx_recalc_chart_id ON chart_recalculations(chart_id)')
        self._mysql_create_index(cursor, 'CREATE INDEX idx_recalc_at       ON chart_recalculations(recalculated_at)')

        cursor.execute(f'''
            CREATE TABLE IF NOT EXISTS views
            (
                id            INT AUTO_INCREMENT PRIMARY KEY,
                view_id       VARCHAR(36) UNIQUE NOT NULL,
                key_id        INT NOT NULL REFERENCES api_keys(id),
                data          LONGTEXT NOT NULL,
                created_at    TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                updated_at    TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                last_accessed TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            ) {charset}
        ''')

        # Account store — general-purpose per-account JSON documents
        # (account_store.py). namespace/doc_key use a binary collation so
        # keys are case-sensitive, matching SQLite. DATETIME(6) rather than
        # TIMESTAMP: values are written as naive UTC from Python, and
        # DATETIME applies no session time-zone conversion.
        cursor.execute(f'''
            CREATE TABLE IF NOT EXISTS account_documents
            (
                key_id      INT          NOT NULL,
                namespace   VARCHAR(64)  CHARACTER SET utf8mb4 COLLATE utf8mb4_bin NOT NULL,
                doc_key     VARCHAR(255) CHARACTER SET utf8mb4 COLLATE utf8mb4_bin NOT NULL,
                content     LONGTEXT,
                meta        TEXT,
                revision    BIGINT       NOT NULL,
                seq         BIGINT       NOT NULL,
                size        INT          NOT NULL DEFAULT 0,
                created_at  DATETIME(6)  NOT NULL,
                updated_at  DATETIME(6)  NOT NULL,
                deleted_at  DATETIME(6)  NULL,
                PRIMARY KEY (key_id, namespace, doc_key)
            ) {charset}
        ''')
        cursor.execute(f'''
            CREATE TABLE IF NOT EXISTS account_store_seq
            (
                key_id INT    NOT NULL PRIMARY KEY,
                seq    BIGINT NOT NULL DEFAULT 0
            ) {charset}
        ''')
        self._mysql_create_index(cursor, 'CREATE INDEX idx_account_documents_feed '
                                         'ON account_documents (key_id, namespace, seq)')
        self._mysql_create_index(cursor, 'CREATE INDEX idx_account_documents_deleted '
                                         'ON account_documents (deleted_at)')

        # Account chart manifest — per-account list of "which charts are
        # mine", so a client can sync its local chart list across
        # machines. Never stores planetary_positions — that stays in the
        # existing charts/derived_charts tables (which have no owner
        # column by design); this table only tracks which uuids belong
        # to which account.
        cursor.execute(f'''
            CREATE TABLE IF NOT EXISTS account_charts
            (
                key_id      INT NOT NULL REFERENCES api_keys(id),
                chart_uuid  VARCHAR(64) NOT NULL,
                type        VARCHAR(16) NOT NULL,
                parent_uuid VARCHAR(64),
                name        TEXT,
                date        VARCHAR(32),
                time        VARCHAR(16),
                location    TEXT,
                updated_at  TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                PRIMARY KEY (key_id, chart_uuid)
            ) {charset}
        ''')

        # ------------------------------------------------------------------
        # GeoNames cities5000 — offline geocoding / autocomplete source
        # ------------------------------------------------------------------
        cursor.execute(f'''
            CREATE TABLE IF NOT EXISTS cities
            (
                geoname_id   INT PRIMARY KEY,
                name         VARCHAR(255) NOT NULL,
                ascii_name   VARCHAR(255) NOT NULL,
                country_code VARCHAR(8) NOT NULL,
                admin1_code  TEXT,
                latitude     DOUBLE NOT NULL,
                longitude    DOUBLE NOT NULL,
                timezone_id  VARCHAR(64) NOT NULL,
                population   INT,
                admin2_code  VARCHAR(80),
                admin1_name  VARCHAR(255),
                admin2_name  VARCHAR(255),
                country_name VARCHAR(255)
            ) {charset}
        ''')
        self._mysql_add_column_if_missing(cursor, 'cities', 'admin2_code', 'VARCHAR(80) NULL')
        self._mysql_add_column_if_missing(cursor, 'cities', 'admin1_name', 'VARCHAR(255) NULL')
        self._mysql_add_column_if_missing(cursor, 'cities', 'admin2_name', 'VARCHAR(255) NULL')
        self._mysql_add_column_if_missing(cursor, 'cities', 'country_name', 'VARCHAR(255) NULL')

        cursor.execute(f'''
            CREATE TABLE IF NOT EXISTS cities_import_meta
            (
                id          INT PRIMARY KEY CHECK (id = 1),
                filename    TEXT NOT NULL,
                row_count   INT NOT NULL,
                imported_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            ) {charset}
        ''')

        self._mysql_create_index(cursor, 'CREATE INDEX idx_cities_ascii  ON cities(ascii_name)')
        self._mysql_create_index(cursor, 'CREATE INDEX idx_cities_name   ON cities(name)')
        self._mysql_create_index(cursor, 'CREATE INDEX idx_cities_cc     ON cities(country_code)')

    # ==========================================================================
    # View methods
    # ==========================================================================

    def save_view(self, view_id: str, key_id: int, data: str) -> bool:
        """
        Insert or replace a view blob. data is a raw JSON string.
        Returns True on success.
        """
        with self.get_connection() as conn:
            conn.execute('''
                INSERT INTO views (view_id, key_id, data, created_at, updated_at)
                VALUES (?, ?, ?, CURRENT_TIMESTAMP, CURRENT_TIMESTAMP)
                ON CONFLICT(view_id) DO UPDATE SET
                    data       = excluded.data,
                    updated_at = CURRENT_TIMESTAMP
            ''', (view_id, key_id, data))
        return True

    def get_view(self, view_id: str) -> Optional[Dict[str, Any]]:
        """Return a view record by UUID, or None if not found.
        Stamps last_accessed on every successful read for expiry tracking.
        """
        with self.get_connection() as conn:
            row = conn.execute(
                'SELECT view_id, key_id, data, created_at, updated_at, last_accessed '
                'FROM views WHERE view_id = ?',
                (view_id,)
            ).fetchone()
            if not row:
                return None
            conn.execute(
                'UPDATE views SET last_accessed = CURRENT_TIMESTAMP WHERE view_id = ?',
                (view_id,)
            )
        return {
            'view_id':       row['view_id'],
            'key_id':        row['key_id'],
            'data':          row['data'],
            'created_at':    row['created_at'],
            'updated_at':    row['updated_at'],
            'last_accessed': row['last_accessed'],
        }

    # ==========================================================================
    # Email template methods
    # ==========================================================================

    def get_email_template(self, name: str) -> Optional[Dict[str, Any]]:
        """Return stored overrides for a named template, or None if not customised."""
        with self.get_connection() as conn:
            row = conn.execute(
                'SELECT * FROM email_templates WHERE name = ?', (name,)
            ).fetchone()
            return dict(row) if row else None

    def set_email_template(self, name: str, fields: Dict[str, Any]) -> bool:
        """Insert or update a named email template."""
        allowed = {
            'bg_color', 'panel_color', 'text_color', 'content_width',
            'header_align', 'subject', 'header_text', 'body_text', 'footer_text',
        }
        safe = {k: v for k, v in fields.items() if k in allowed}
        if not safe:
            return False
        with self.get_connection() as conn:
            existing = conn.execute(
                'SELECT id FROM email_templates WHERE name = ?', (name,)
            ).fetchone()
            if existing:
                sets = ', '.join(f'{k} = ?' for k in safe)
                conn.execute(
                    f'UPDATE email_templates SET {sets}, updated_at = CURRENT_TIMESTAMP WHERE name = ?',
                    [*safe.values(), name]
                )
            else:
                cols = 'name, ' + ', '.join(safe)
                vals = ', '.join('?' * (len(safe) + 1))
                conn.execute(
                    f'INSERT INTO email_templates ({cols}) VALUES ({vals})',
                    [name, *safe.values()]
                )
            return True

    def get_email_header(self) -> Optional[Dict[str, Any]]:
        """The image at the top of every email, or None. See email_header.py."""
        with self.get_connection() as conn:
            row = conn.execute('SELECT * FROM email_header WHERE id = 1').fetchone()
            return dict(row) if row else None

    def set_email_header(self, header: Optional[Dict[str, Any]]) -> None:
        """Replace the header image, or take it away with None."""
        with self.get_connection() as conn:
            conn.execute('DELETE FROM email_header WHERE id = 1')
            if header:
                conn.execute(
                    'INSERT INTO email_header (id, content_type, image, image_width, image_height, width)'
                    ' VALUES (1, ?, ?, ?, ?, ?)',
                    (header['content_type'], header['image'], header['image_width'], header['image_height'],
                     header['width']))

    def reset_email_template(self, name: str) -> bool:
        """Delete stored overrides for a named template, reverting to code defaults."""
        with self.get_connection() as conn:
            conn.execute('DELETE FROM email_templates WHERE name = ?', (name,))
            return True

    # ==========================================================================
    # Key admin methods
    # ==========================================================================

    def set_key_admin(self, key_id: int, admin: bool) -> bool:
        """Grant or revoke admin status on a key."""
        with self.get_connection() as conn:
            conn.execute(
                'UPDATE api_keys SET admin = ? WHERE id = ?',
                (1 if admin else 0, key_id)
            )
            return True

    def count_admin_keys(self) -> int:
        """Return the number of currently active admin keys."""
        with self.get_connection() as conn:
            row = conn.execute(
                "SELECT COUNT(*) FROM api_keys WHERE admin = 1 AND active = 1"
            ).fetchone()
            return row[0] if row else 0

    def is_database_empty(self) -> bool:
        """Return True if no API keys exist at all — used to gate the /setup endpoint."""
        with self.get_connection() as conn:
            row = conn.execute("SELECT COUNT(*) FROM api_keys").fetchone()
            return (row[0] if row else 0) == 0

    # ==========================================================================
    # Existing location cache methods (unchanged — used by charts FK)
    # ==========================================================================

    def get_location_from_cache(self, query_text: str) -> Optional[Dict[str, Any]]:
        """Get location from the simple locations cache by query string."""
        query_hash = hashlib.md5(query_text.lower().strip().encode()).hexdigest()

        with self.get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute('''
                SELECT id, latitude, longitude, formatted_address, timezone
                FROM locations
                WHERE query_hash = ?
            ''', (query_hash,))

            result = cursor.fetchone()
            if result:
                cursor.execute('''
                    UPDATE locations SET last_used = CURRENT_TIMESTAMP
                    WHERE query_hash = ?
                ''', (query_hash,))
                return {
                    'id':               result['id'],
                    'latitude':         result['latitude'],
                    'longitude':        result['longitude'],
                    'formatted_address': result['formatted_address'],
                    'timezone':         result['timezone'],
                    'from_cache':       True
                }
        return None

    def save_location_to_cache(self, query_text: str, location_data: Dict[str, Any]) -> int:
        """Save location data to the simple locations cache."""
        query_hash = hashlib.md5(query_text.lower().strip().encode()).hexdigest()

        with self.get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute('''
                INSERT OR REPLACE INTO locations
                (query_text, query_hash, latitude, longitude, formatted_address, timezone)
                VALUES (?, ?, ?, ?, ?, ?)
            ''', (
                query_text,
                query_hash,
                location_data['latitude'],
                location_data['longitude'],
                location_data['formatted_address'],
                location_data['timezone']
            ))
            return cursor.lastrowid

    # ==========================================================================
    # Canonical place methods
    # ==========================================================================

    def get_canonical_place(self, place_id: int) -> Optional[Dict[str, Any]]:
        """Fetch a canonical place row by ID."""
        with self.get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute('''
                SELECT id, normalized_key, google_place_id, formatted_name,
                       locality, admin_area_1, admin_area_2, country, country_code,
                       created_at, updated_at
                FROM canonical_places WHERE id = ?
            ''', (place_id,))
            row = cursor.fetchone()
            return dict(row) if row else None

    def get_canonical_place_id_by_google_id(self, google_place_id: str) -> Optional[int]:
        """Find a canonical place by Google place_id."""
        with self.get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute(
                'SELECT id FROM canonical_places WHERE google_place_id = ?',
                (google_place_id,)
            )
            row = cursor.fetchone()
            return row['id'] if row else None

    def get_canonical_place_id_by_key(self, normalized_key: str) -> Optional[int]:
        """Find a canonical place by its normalized key."""
        with self.get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute(
                'SELECT id FROM canonical_places WHERE normalized_key = ?',
                (normalized_key,)
            )
            row = cursor.fetchone()
            return row['id'] if row else None

    def create_canonical_place(self, normalized_key: str, geo: Dict) -> int:
        """Insert a new canonical place and return its ID."""
        with self.get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute('''
                INSERT INTO canonical_places
                (normalized_key, google_place_id, formatted_name, locality,
                 admin_area_1, admin_area_2, country, country_code)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            ''', (
                normalized_key,
                geo.get('google_place_id'),
                geo.get('formatted_name', ''),
                geo.get('locality'),
                geo.get('admin_area_1'),
                geo.get('admin_area_2'),
                geo.get('country'),
                geo.get('country_code'),
            ))
            return cursor.lastrowid

    def update_canonical_place(self, place_id: int, geo: Dict) -> None:
        """Update an existing canonical place with fresh Google data."""
        with self.get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute('''
                UPDATE canonical_places
                SET google_place_id = ?,
                    formatted_name  = ?,
                    locality        = ?,
                    admin_area_1    = ?,
                    admin_area_2    = ?,
                    country         = ?,
                    country_code    = ?,
                    updated_at      = CURRENT_TIMESTAMP
                WHERE id = ?
            ''', (
                geo.get('google_place_id'),
                geo.get('formatted_name', ''),
                geo.get('locality'),
                geo.get('admin_area_1'),
                geo.get('admin_area_2'),
                geo.get('country'),
                geo.get('country_code'),
                place_id,
            ))

    # ==========================================================================
    # Place alias methods
    # ==========================================================================

    def get_place_alias(self, normalized_alias: str) -> Optional[Dict[str, Any]]:
        """Look up a place alias by its normalized form."""
        with self.get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute('''
                SELECT id, alias_text, normalized_alias, canonical_place_id
                FROM place_aliases WHERE normalized_alias = ?
            ''', (normalized_alias,))
            row = cursor.fetchone()
            return dict(row) if row else None

    def upsert_place_alias(
            self,
            normalized_alias: str,
            alias_text: str,
            canonical_place_id: int
    ) -> int:
        """
        Create a new alias or return the existing one's ID.
        If the alias already points to a different canonical place,
        it is left unchanged (first-write wins).
        """
        with self.get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute(
                'SELECT id FROM place_aliases WHERE normalized_alias = ?',
                (normalized_alias,)
            )
            existing = cursor.fetchone()
            if existing:
                return existing['id']

            cursor.execute('''
                INSERT INTO place_aliases (alias_text, normalized_alias, canonical_place_id)
                VALUES (?, ?, ?)
            ''', (alias_text, normalized_alias, canonical_place_id))
            return cursor.lastrowid

    # ==========================================================================
    # Place cache methods
    # ==========================================================================

    def get_place_cache(self, canonical_place_id: int) -> Optional[Dict[str, Any]]:
        """
        Return the place cache row if it exists and has not expired.
        Returns None if missing or expired.
        """
        with self.get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute('''
                SELECT id, canonical_place_id, latitude, longitude,
                       timezone_id, utc_offset_seconds, dst_offset_seconds,
                       geocode_source, fetched_at, expires_at
                FROM place_cache
                WHERE canonical_place_id = ?
                AND expires_at > datetime('now')
            ''', (canonical_place_id,))
            row = cursor.fetchone()
            return dict(row) if row else None

    def upsert_place_cache(
            self,
            canonical_place_id: int,
            geo: Dict,
            tz: Dict
    ) -> None:
        """
        Insert or replace the place cache row with a fresh 30-day expiry.
        """
        expires_at = datetime.utcnow() + timedelta(days=PLACE_CACHE_EXPIRY_DAYS)

        with self.get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute('''
                INSERT INTO place_cache
                (canonical_place_id, latitude, longitude, timezone_id,
                 utc_offset_seconds, dst_offset_seconds, geocode_source,
                 fetched_at, expires_at)
                VALUES (?, ?, ?, ?, ?, ?, 'google', CURRENT_TIMESTAMP, ?)
                ON CONFLICT(canonical_place_id) DO UPDATE SET
                    latitude           = excluded.latitude,
                    longitude          = excluded.longitude,
                    timezone_id        = excluded.timezone_id,
                    utc_offset_seconds = excluded.utc_offset_seconds,
                    dst_offset_seconds = excluded.dst_offset_seconds,
                    geocode_source     = 'google',
                    fetched_at         = CURRENT_TIMESTAMP,
                    expires_at         = excluded.expires_at
            ''', (
                canonical_place_id,
                geo['latitude'],
                geo['longitude'],
                tz.get('timeZoneId', 'UTC'),
                tz.get('rawOffset', 0),
                tz.get('dstOffset', 0),
                self._fmt_dt(expires_at),
            ))

    def cleanup_expired_place_cache(self) -> int:
        """
        Delete expired place_cache rows.
        canonical_places and place_aliases are left intact.
        Returns the number of rows deleted.
        """
        with self.get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute('''
                DELETE FROM place_cache WHERE expires_at <= datetime('now')
            ''')
            deleted = cursor.rowcount
            logger.info(f"Cleaned up {deleted} expired place cache rows")
            return deleted

    # ==========================================================================
    # Lookup log
    # ==========================================================================

    def log_place_lookup(self, entry: Dict) -> None:
        """Insert a row into the place_lookup_log table."""
        try:
            with self.get_connection() as conn:
                cursor = conn.cursor()
                cursor.execute('''
                    INSERT INTO place_lookup_log
                    (input_text, normalized_input, matched_alias_id, matched_place_id,
                     cache_hit, google_called, success, error_message)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                ''', (
                    entry.get('input_text', ''),
                    entry.get('normalized_input', ''),
                    entry.get('matched_alias_id'),
                    entry.get('matched_place_id'),
                    1 if entry.get('cache_hit') else 0,
                    1 if entry.get('google_called') else 0,
                    1 if entry.get('success') else 0,
                    entry.get('error_message'),
                ))
        except Exception as e:
            # Logging failure should never surface to the user
            logger.warning(f"Failed to write place_lookup_log: {e}")

    def get_place_lookup_stats(self) -> Dict[str, Any]:
        """Summary statistics from the lookup log."""
        with self.get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute('''
                SELECT
                    COUNT(*)                                AS total_lookups,
                    SUM(cache_hit)                          AS cache_hits,
                    SUM(google_called)                      AS google_calls,
                    SUM(success)                            AS successful,
                    COUNT(*) - SUM(success)                 AS failed
                FROM place_lookup_log
            ''')
            row = cursor.fetchone()
            return dict(row) if row else {}

    # ==========================================================================
    # Chart methods (unchanged)
    # ==========================================================================

    def get_chart_from_cache(self, datetime_utc: datetime, location_id: int) -> Optional[Dict[str, Any]]:
        """Get chart from cache if it exists"""
        chart_key  = f"{datetime_utc.isoformat()}_{location_id}"
        chart_hash = hashlib.md5(chart_key.encode()).hexdigest()

        with self.get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute('''
                SELECT id, chart_name, chart_data FROM charts WHERE chart_hash = ?
            ''', (chart_hash,))

            result = cursor.fetchone()
            if result:
                cursor.execute('''
                    UPDATE charts
                    SET last_accessed = CURRENT_TIMESTAMP,
                        access_count  = access_count + 1
                    WHERE id = ?
                ''', (result['id'],))
                return {
                    'id':         result['id'],
                    'chart_name': result['chart_name'],
                    'chart_data': json.loads(result['chart_data']),
                    'from_cache': True
                }
        return None

    def save_chart_to_cache(
            self,
            datetime_utc: datetime,
            datetime_local: datetime,
            location_id: int,
            chart_data: Dict[str, Any],
            chart_name: str = 'Untitled Chart',
            house_system: str = None
    ) -> str:
        """
        Save chart data to cache and return chart ID.
        Hash includes datetime + location + chart_name + house_system.
        Different house systems for the same chart produce separate records.
        """
        chart_hash = _chart_hash(datetime_utc.isoformat(), location_id, chart_name, house_system)

        with self.get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute('SELECT id FROM charts WHERE chart_hash = ?', (chart_hash,))
            existing = cursor.fetchone()

            if existing:
                chart_id = existing['id']
                cursor.execute('''
                    UPDATE charts
                    SET chart_data     = ?,
                        datetime_utc   = ?,
                        datetime_local = ?,
                        last_accessed  = CURRENT_TIMESTAMP
                    WHERE chart_hash = ?
                ''', (
                    json.dumps(chart_data),
                    datetime_utc.isoformat(),
                    datetime_local.isoformat(),
                    chart_hash
                ))
                logger.info(f"Updated existing chart {chart_id}")
            else:
                chart_id = str(uuid.uuid4())
                cursor.execute('''
                    INSERT INTO charts
                    (id, chart_name, datetime_utc, datetime_local, location_id, chart_data, chart_hash)
                    VALUES (?, ?, ?, ?, ?, ?, ?)
                ''', (
                    chart_id,
                    chart_name,
                    datetime_utc.isoformat(),
                    datetime_local.isoformat(),
                    location_id,
                    json.dumps(chart_data),
                    chart_hash
                ))
                logger.info(f"Created new chart {chart_id}")

            return chart_id


    def update_chart_data_by_id(
            self,
            chart_id: str,
            chart_data: Dict[str, Any],
            datetime_utc: datetime,
            datetime_local: datetime,
    ) -> bool:
        """
        Force-update chart_data for a known chart UUID.
        Used by the recalc flow — preserves chart_id, chart_name,
        location_id, chart_hash, and access_count.

        Returns True if the chart was found and updated, False if not found.
        """
        with self.get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute(
                """
                UPDATE charts
                SET chart_data     = ?,
                    datetime_utc   = ?,
                    datetime_local = ?,
                    last_accessed  = CURRENT_TIMESTAMP
                WHERE id = ?
                """,
                (
                    json.dumps(chart_data),
                    datetime_utc.isoformat(),
                    datetime_local.isoformat(),
                    chart_id,
                )
            )
            updated = cursor.rowcount > 0
            if updated:
                logger.info(f"Recalculated chart {chart_id} — data updated in place")
            else:
                logger.warning(f"Recalc attempted on unknown chart_id {chart_id}")
            return updated

    def get_chart_by_id(self, chart_id: str) -> Optional[Dict[str, Any]]:
        """Retrieve a chart by its ID"""
        with self.get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute('''
                SELECT c.id,
                       c.chart_name,
                       c.datetime_utc,
                       c.datetime_local,
                       c.chart_data,
                       c.access_count,
                       l.latitude,
                       l.longitude,
                       l.formatted_address,
                       l.timezone
                FROM charts c
                JOIN locations l ON c.location_id = l.id
                WHERE c.id = ?
            ''', (chart_id,))

            result = cursor.fetchone()
            if result:
                cursor.execute('''
                    UPDATE charts
                    SET last_accessed = CURRENT_TIMESTAMP,
                        access_count  = access_count + 1
                    WHERE id = ?
                ''', (chart_id,))
                return {
                    'id':            result['id'],
                    'chart_name':    result['chart_name'],
                    'datetime_utc':  result['datetime_utc'],
                    'datetime_local': result['datetime_local'],
                    'chart_data':    json.loads(result['chart_data']),
                    'access_count':  result['access_count'],
                    'location': {
                        'latitude':          result['latitude'],
                        'longitude':         result['longitude'],
                        'formatted_address': result['formatted_address'],
                        'timezone':          result['timezone']
                    }
                }
        return None


    # ==========================================================================
    # Derived charts methods
    # ==========================================================================

    def save_derived_chart(
            self,
            chart_id: str,
            chart_type: str,
            reference_date: str,
            chart_data: Dict[str, Any],
            chart_name: str = 'Untitled',
            secondary_chart_id: str = None,
    ) -> str:
        """
        Save a derived chart and return its UUID.
        Hash includes chart_id + chart_type + reference_date + secondary_chart_id
        so the same derivation always resolves to the same record.
        Re-running the same calculation updates data in place, preserving the UUID.
        """
        hash_key   = f"{chart_id}_{chart_type}_{reference_date}_{secondary_chart_id or ''}"
        chart_hash = hashlib.md5(hash_key.encode()).hexdigest()

        with self.get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute(
                'SELECT id FROM derived_charts WHERE chart_hash = ?',
                (chart_hash,)
            )
            existing = cursor.fetchone()

            if existing:
                derived_id = existing['id']
                cursor.execute('''
                    UPDATE derived_charts
                    SET chart_data    = ?,
                        chart_name    = ?,
                        last_accessed = CURRENT_TIMESTAMP
                    WHERE chart_hash = ?
                ''', (json.dumps(chart_data), chart_name, chart_hash))
                logger.info(f"Updated derived chart {derived_id} ({chart_type})")
            else:
                derived_id = str(uuid.uuid4())
                cursor.execute('''
                    INSERT INTO derived_charts
                    (id, chart_id, secondary_chart_id, chart_type, chart_name,
                     reference_date, chart_data, chart_hash)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                ''', (
                    derived_id,
                    chart_id,
                    secondary_chart_id,
                    chart_type,
                    chart_name,
                    reference_date,
                    json.dumps(chart_data),
                    chart_hash,
                ))
                logger.info(f"Created derived chart {derived_id} ({chart_type})")

            return derived_id

    def get_derived_chart_by_id(self, derived_id: str) -> Optional[Dict[str, Any]]:
        """Retrieve a derived chart by its UUID."""
        with self.get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute('''
                SELECT d.id, d.chart_id, d.secondary_chart_id, d.chart_type,
                       d.chart_name, d.reference_date, d.chart_data,
                       d.created_at, d.last_accessed, d.access_count
                FROM derived_charts d
                WHERE d.id = ?
            ''', (derived_id,))

            row = cursor.fetchone()
            if row:
                cursor.execute('''
                    UPDATE derived_charts
                    SET last_accessed = CURRENT_TIMESTAMP,
                        access_count  = access_count + 1
                    WHERE id = ?
                ''', (derived_id,))
                # Retention is decided by the main chart's last_accessed
                # (see cleanup_old_cache), so using a derived chart has to
                # count as using the chart it belongs to — otherwise a main
                # chart only ever reached through its derived charts could
                # expire and take them with it.
                cursor.execute('''
                    UPDATE charts
                    SET last_accessed = CURRENT_TIMESTAMP
                    WHERE id = ?
                ''', (row['chart_id'],))
                return {
                    'id':                 row['id'],
                    'chart_id':           row['chart_id'],
                    'secondary_chart_id': row['secondary_chart_id'],
                    'chart_type':         row['chart_type'],
                    'chart_name':         row['chart_name'],
                    'reference_date':     row['reference_date'],
                    'chart_data':         json.loads(row['chart_data']),
                    'created_at':         row['created_at'],
                    'last_accessed':      row['last_accessed'],
                    'access_count':       row['access_count'],
                }
        return None

    def get_derived_charts_for_radix(
            self,
            chart_id: str,
            chart_type: str = None
    ) -> list:
        """
        List all derived charts for a given radix chart.
        Optionally filter by chart_type.
        """
        with self.get_connection() as conn:
            cursor = conn.cursor()
            if chart_type:
                cursor.execute('''
                    SELECT id, chart_type, chart_name, reference_date,
                           created_at, last_accessed, access_count
                    FROM derived_charts
                    WHERE chart_id = ? AND chart_type = ?
                    ORDER BY reference_date DESC
                ''', (chart_id, chart_type))
            else:
                cursor.execute('''
                    SELECT id, chart_type, chart_name, reference_date,
                           created_at, last_accessed, access_count
                    FROM derived_charts
                    WHERE chart_id = ?
                    ORDER BY chart_type, reference_date DESC
                ''', (chart_id,))

            return [dict(row) for row in cursor.fetchall()]

    # ==========================================================================
    # Account chart manifest — per-account list of "which charts are mine"
    # ==========================================================================

    def upsert_account_chart(
            self,
            key_id: int,
            chart_uuid: str,
            chart_type: str,
            parent_uuid: str = None,
            name: str = None,
            date: str = None,
            time: str = None,
            location: str = None,
    ) -> None:
        """
        Upsert one manifest entry for an account. Called on every local
        save from the client — never stores planetary_positions, only
        identity fields; the chart's actual data already lives under its
        own uuid via the existing charts / derived_charts tables.
        """
        with self.get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute('''
                INSERT INTO account_charts
                    (key_id, chart_uuid, type, parent_uuid, name, date, time, location, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, CURRENT_TIMESTAMP)
                ON CONFLICT(key_id, chart_uuid) DO UPDATE SET
                    type        = excluded.type,
                    parent_uuid = excluded.parent_uuid,
                    name        = excluded.name,
                    date        = excluded.date,
                    time        = excluded.time,
                    location    = excluded.location,
                    updated_at  = CURRENT_TIMESTAMP
            ''', (key_id, chart_uuid, chart_type, parent_uuid, name, date, time, location))

    def list_account_charts(self, key_id: int) -> list:
        """Every manifest entry belonging to this account — the listing
        that doesn't exist anywhere else in the API, since charts /
        derived_charts have no owner column by design."""
        with self.get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute('''
                SELECT chart_uuid, type, parent_uuid, name, date, time, location, updated_at
                FROM account_charts
                WHERE key_id = ?
                ORDER BY updated_at DESC
            ''', (key_id,))
            return [
                {
                    'uuid':        row['chart_uuid'],
                    'type':        row['type'],
                    'parent_uuid': row['parent_uuid'],
                    'name':        row['name'],
                    'date':        row['date'],
                    'time':        row['time'],
                    'location':    row['location'],
                    'updated_at':  row['updated_at'],
                }
                for row in cursor.fetchall()
            ]

    def delete_account_chart(self, key_id: int, chart_uuid: str) -> None:
        """Remove one manifest entry. Does not touch the chart's actual
        data (charts / derived_charts tables) — those stay shared,
        owner-less resources by design; this only removes it from this
        account's own list."""
        with self.get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute(
                'DELETE FROM account_charts WHERE key_id = ? AND chart_uuid = ?',
                (key_id, chart_uuid)
            )

    def delete_derived_chart(self, derived_id: str) -> bool:
        """Delete a derived chart by UUID. Returns True if deleted."""
        with self.get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute('DELETE FROM derived_charts WHERE id = ?', (derived_id,))
            deleted = cursor.rowcount > 0
            if deleted:
                logger.info(f"Deleted derived chart {derived_id}")
            return deleted

    def delete_chart(self, chart_id: str) -> bool:
        """
        Delete a natal chart and all its derived charts in a single transaction.
        Derived charts are removed first to satisfy the FK constraint.
        Returns True if the natal chart was found and deleted.
        """
        with self.get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute('DELETE FROM derived_charts WHERE chart_id = ?', (chart_id,))
            derived_count = cursor.rowcount
            cursor.execute('DELETE FROM charts WHERE id = ?', (chart_id,))
            deleted = cursor.rowcount > 0
            if deleted:
                logger.info(
                    f"Deleted chart {chart_id} and {derived_count} derived chart(s)"
                )
        return deleted




    def archive_chart(
        self,
        chart_id:       str,
        chart_name:     str,
        datetime_utc:   str,
        datetime_local: str,
        location:       str,
        key_id:         int = None,
    ) -> bool:
        """
        Permanently record a chart in the archive.

        Uses INSERT OR IGNORE so that recalculations (which reuse the same
        chart_id) never overwrite the original entry. The archive reflects
        the first time a chart was calculated, not the most recent.

        Call this from the route layer where the resolved location string
        (formatted_address) is already available.

        key_id is the api_keys.id of the account that calculated the chart,
        so it's known who it came from. Because the first calculation wins,
        it records whoever calculated it first — later identical
        calculations by other accounts (which reuse the same chart_id) don't
        replace it. None means unknown: entries archived before this was
        tracked, or a calculation with no real key behind it (debug guest).

        Returns True if a new archive record was created, False if one
        already existed for this chart_id (i.e. a recalculation).
        """
        with self.get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute(
                """
                INSERT OR IGNORE INTO chart_archive
                (chart_id, chart_name, datetime_utc, datetime_local, location, key_id)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (chart_id, chart_name, datetime_utc, datetime_local, location, key_id)
            )
            created = cursor.rowcount > 0
        if created:
            logger.info(f"Chart archived: {chart_id} ('{chart_name}', {location}, key_id={key_id})")
        return created

    def record_recalculation(
        self,
        chart_id:       str,
        chart_name:     str,
        datetime_utc:   str,
        datetime_local: str,
        location:       str,
        note:           str = None,
    ) -> int:
        """
        Record a recalculation against an existing chart_archive entry.

        Every call appends a new row — the full history of recalculations
        is preserved in insertion order. The note field should describe why
        the recalculation was performed (e.g. "Birth time confirmed from
        birth certificate", "Location corrected to suburb level").

        Returns the new recalculation row id.
        """
        with self.get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute(
                """
                INSERT INTO chart_recalculations
                (chart_id, chart_name, datetime_utc, datetime_local, location, note)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (chart_id, chart_name, datetime_utc, datetime_local, location, note)
            )
            row_id = cursor.lastrowid
        logger.info(
            f"Recalculation recorded: chart={chart_id} "
            f"(name='{chart_name}', location={location})"
        )
        return row_id

    def get_recalculations(self, chart_id: str) -> list:
        """
        Return all recalculation records for a given chart_id,
        ordered chronologically (oldest first).
        """
        with self.get_connection() as conn:
            rows = conn.execute(
                """
                SELECT id, chart_id, chart_name, datetime_utc, datetime_local,
                       location, note, recalculated_at
                FROM chart_recalculations
                WHERE chart_id = ?
                ORDER BY recalculated_at ASC
                """,
                (chart_id,)
            ).fetchall()
        return [dict(r) for r in rows]

    def search_archive(
        self,
        chart_name: str = None,
        location:   str = None,
        limit:      int = 50,
    ) -> list:
        """
        Search the chart archive by name and/or location (both optional,
        case-insensitive LIKE match). Returns records ordered by
        first_calculated_at DESC.
        """
        clauses = []
        params  = []
        if chart_name:
            clauses.append("chart_name LIKE ?")
            params.append(f"%{chart_name}%")
        if location:
            clauses.append("location LIKE ?")
            params.append(f"%{location}%")

        where = ("WHERE " + " AND ".join(clauses)) if clauses else ""
        params.append(limit)

        with self.get_connection() as conn:
            rows = conn.execute(
                f"""
                SELECT chart_id, chart_name, datetime_utc, datetime_local,
                       location, first_calculated_at, key_id
                FROM chart_archive
                {where}
                ORDER BY first_calculated_at DESC
                LIMIT ?
                """,
                params
            ).fetchall()

        return [dict(r) for r in rows]

    def get_archive_inputs(self, chart_id: str):
        """
        The inputs needed to rebuild an expired chart from the archive, or
        None if it was never archived.

        chart_archive is first-calculation-wins and is never updated, so on
        its own it would silently undo a correction — e.g. a birth time that
        became known after the chart was first calculated. Every recalculation
        is appended to chart_recalculations, so the chart's last known state
        is its most recent recalculation if there is one, and the original
        archive entry otherwise. 'source' says which one was used.
        """
        with self.get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute('''
                SELECT chart_id, chart_name, datetime_utc, datetime_local,
                       location, first_calculated_at
                FROM chart_archive
                WHERE chart_id = ?
            ''', (chart_id,))
            archived = cursor.fetchone()
            if not archived:
                return None

            cursor.execute('''
                SELECT chart_name, datetime_utc, datetime_local, location
                FROM chart_recalculations
                WHERE chart_id = ?
                ORDER BY recalculated_at DESC, id DESC
                LIMIT 1
            ''', (chart_id,))
            latest = cursor.fetchone()
            src = latest if latest else archived
            return {
                'chart_id':            archived['chart_id'],
                'chart_name':          src['chart_name'],
                'datetime_utc':        src['datetime_utc'],
                'datetime_local':      src['datetime_local'],
                'location':            src['location'],
                'first_calculated_at': archived['first_calculated_at'],
                'source':              'recalculation' if latest else 'archive',
            }

    def restore_chart(
            self,
            chart_id:       str,
            chart_name:     str,
            datetime_utc:   str,
            datetime_local: str,
            location_id:    int,
            chart_data:     Dict[str, Any],
            house_system:   str = None,
            created_at:     str = None,
    ) -> bool:
        """
        Re-insert a chart that expired from the cache, under its ORIGINAL id,
        so every reference to that id (share links, an account's manifest)
        resolves again. Returns True if a chart with that id exists afterwards.

        The dedup hash normally matches the chart's inputs, so a later
        identical calculation finds the restored chart just as it would have
        found the original. If a different chart already holds that hash —
        someone recalculated the same inputs after the expiry and got a new
        id — the restored chart gets a hash derived from its own id instead.
        Both ids then resolve; nothing already in the cache is displaced.

        Safe to call for an id that already exists (a concurrent request may
        have restored it first): INSERT OR IGNORE, and the existence check at
        the end is what's reported.
        """
        natural_hash = _chart_hash(datetime_utc, location_id, chart_name, house_system)
        with self.get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute('SELECT id FROM charts WHERE id = ?', (chart_id,))
            if cursor.fetchone():
                return True

            cursor.execute('SELECT id FROM charts WHERE chart_hash = ?', (natural_hash,))
            clash = cursor.fetchone()
            chart_hash = natural_hash if not clash else hashlib.md5(
                f"{natural_hash}_restored_{chart_id}".encode()
            ).hexdigest()

            cursor.execute('''
                INSERT OR IGNORE INTO charts
                (id, chart_name, datetime_utc, datetime_local, location_id,
                 chart_data, chart_hash, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, COALESCE(?, CURRENT_TIMESTAMP))
            ''', (
                chart_id, chart_name, datetime_utc, datetime_local, location_id,
                json.dumps(chart_data), chart_hash, created_at,
            ))

            cursor.execute('SELECT id FROM charts WHERE id = ?', (chart_id,))
            exists = cursor.fetchone() is not None
        if exists:
            logger.info(
                f"Chart {chart_id} restored from archive "
                f"({'hash clash — used id-derived hash' if clash else 'original hash'})"
            )
        return exists

    # ==========================================================================
    # SMTP configuration methods
    # ==========================================================================

    SMTP_KEYS = [
        'host', 'port', 'user', 'password', 'from_addr',
        'use_tls', 'use_ssl', 'admin_email', 'base_url', 'portal_url',
    ]

    def get_smtp_config(self) -> Dict[str, str]:
        """Return all SMTP config key/value pairs as a dict."""
        with self.get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute('SELECT `key`, `value` FROM smtp_config')
            return {row['key']: row['value'] for row in cursor.fetchall()}

    def set_smtp_config(self, config: Dict[str, str]) -> None:
        """Upsert SMTP config key/value pairs."""
        with self.get_connection() as conn:
            cursor = conn.cursor()
            for key, value in config.items():
                if key not in self.SMTP_KEYS:
                    continue
                cursor.execute("""
                    INSERT INTO smtp_config (`key`, `value`)
                    VALUES (?, ?)
                    ON CONFLICT(`key`) DO UPDATE SET
                        `value`    = excluded.value,
                        updated_at = CURRENT_TIMESTAMP
                """, (key, str(value) if value is not None else ''))

    def clear_smtp_config(self) -> None:
        """Delete all SMTP config rows."""
        with self.get_connection() as conn:
            conn.execute('DELETE FROM smtp_config')

    # ==========================================================================
    # Portal settings methods
    # ==========================================================================

    # Default values — used when a key is absent from the database.
    PORTAL_SETTINGS_DEFAULTS: Dict[str, Any] = {
        'site_name':             'ephemeralREST',
        'site_version':          '1.0',
        'session_timeout':       1800,
        'logout_redirect_url':   '/login.php',
        'allow_admin_promotion': True,
        'trusted_device_days':   28,
        'portal_url':            '',
    }

    def get_portal_settings(self) -> Dict[str, Any]:
        """
        Return all portal settings, merging database values over defaults.
        Numeric and boolean values are cast to their correct types.
        """
        with self.get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute('SELECT `key`, `value` FROM portal_settings')
            stored = {row['key']: row['value'] for row in cursor.fetchall()}

        result = dict(self.PORTAL_SETTINGS_DEFAULTS)
        for key, value in stored.items():
            default = self.PORTAL_SETTINGS_DEFAULTS.get(key)
            if isinstance(default, bool):
                result[key] = value.lower() in ('true', '1', 'yes')
            elif isinstance(default, int):
                try:
                    result[key] = int(value)
                except (ValueError, TypeError):
                    pass
            else:
                result[key] = value
        return result

    def set_portal_settings(self, settings: Dict[str, Any]) -> None:
        """Upsert portal settings key/value pairs."""
        allowed = set(self.PORTAL_SETTINGS_DEFAULTS.keys())
        with self.get_connection() as conn:
            cursor = conn.cursor()
            for key, value in settings.items():
                if key not in allowed:
                    continue
                str_value = str(value).lower() if isinstance(value, bool) else str(value)
                cursor.execute("""
                    INSERT INTO portal_settings (`key`, `value`)
                    VALUES (?, ?)
                    ON CONFLICT(`key`) DO UPDATE SET `value` = excluded.value,
                                                      updated_at = CURRENT_TIMESTAMP
                """, (key, str_value))

    def reset_portal_setting(self, key: str) -> bool:
        """Delete a portal setting row, reverting it to its built-in default."""
        if key not in self.PORTAL_SETTINGS_DEFAULTS:
            return False
        with self.get_connection() as conn:
            conn.execute('DELETE FROM portal_settings WHERE `key` = ?', (key,))
        return True

    # ==========================================================================
    # Email verification methods
    # ==========================================================================

    def create_email_verification(
            self,
            api_key_id: int,
            email: str,
            token: str,
            expiry_hours: int = 24
    ) -> int:
        """Insert a new email verification token."""
        from datetime import timedelta
        expires_at = datetime.utcnow() + timedelta(hours=expiry_hours)
        with self.get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute("""
                INSERT INTO email_verifications
                (api_key_id, token, email, expires_at)
                VALUES (?, ?, ?, ?)
            """, (api_key_id, token, email, self._fmt_dt(expires_at)))
            return cursor.lastrowid

    def get_email_verification(self, token: str) -> Optional[Dict[str, Any]]:
        """
        Fetch a valid (unused, unexpired) email verification record by token.
        Returns None if not found, used, or expired.
        """
        with self.get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute("""
                SELECT id, api_key_id, token, email, used, created_at, expires_at
                FROM email_verifications
                WHERE token = ?
                AND used = 0
                AND expires_at > datetime('now')
            """, (token,))
            row = cursor.fetchone()
            return dict(row) if row else None

    def latest_email_verification_token(self, api_key_id: int) -> Optional[str]:
        """The last link token an account was given, whether or not it still works."""
        with self.get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute('SELECT token FROM email_verifications WHERE api_key_id = ? ORDER BY id DESC LIMIT 1',
                           (api_key_id,))
            row = cursor.fetchone()
            return dict(row)['token'] if row else None

    def retire_other_email_verifications(self, api_key_id: int, keep_token: str) -> None:
        """Stop an account's earlier links working, now that it has a newer one."""
        with self.get_connection() as conn:
            conn.cursor().execute(
                'UPDATE email_verifications SET used = 1 WHERE api_key_id = ? AND token <> ? AND used = 0',
                (api_key_id, keep_token))

    def mark_email_verification_used(self, token: str) -> bool:
        """Mark a verification token as used."""
        with self.get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute(
                "UPDATE email_verifications SET used = 1 WHERE token = ?",
                (token,)
            )
            return cursor.rowcount > 0

    # ==========================================================================
    # Login — 2FA codes
    # ==========================================================================

    def create_2fa_code(self, api_key_id: int, code: str, expiry_minutes: int = 10) -> int:
        """Insert a new 2FA login code. Returns the new row id."""
        from datetime import timedelta
        expires_at = datetime.utcnow() + timedelta(minutes=expiry_minutes)
        with self.get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute("""
                INSERT INTO login_2fa_codes (api_key_id, code, expires_at)
                VALUES (?, ?, ?)
            """, (api_key_id, code, self._fmt_dt(expires_at)))
            return cursor.lastrowid

    def get_valid_2fa_code(self, api_key_id: int, code: str) -> Optional[Dict[str, Any]]:
        """Fetch a valid (unused, unexpired) 2FA code for the given key."""
        with self.get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute("""
                SELECT id, api_key_id, code, used, created_at, expires_at
                FROM login_2fa_codes
                WHERE api_key_id = ?
                AND code = ?
                AND used = 0
                AND expires_at > datetime('now')
            """, (api_key_id, code))
            row = cursor.fetchone()
            return dict(row) if row else None

    def mark_2fa_code_used(self, code_id: int) -> bool:
        """Mark a 2FA code as used."""
        with self.get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute(
                "UPDATE login_2fa_codes SET used = 1 WHERE id = ?",
                (code_id,)
            )
            return cursor.rowcount > 0

    def invalidate_2fa_codes(self, api_key_id: int) -> None:
        """Mark all outstanding 2FA codes for a key as used (e.g. before issuing a new one)."""
        with self.get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute(
                "UPDATE login_2fa_codes SET used = 1 WHERE api_key_id = ? AND used = 0",
                (api_key_id,)
            )

    # ==========================================================================
    # Login — trusted devices
    # ==========================================================================

    def create_trusted_device(self, api_key_id: int, token: str, expiry_days: int = 28) -> int:
        """Insert a new trusted-device token. Returns the new row id."""
        from datetime import timedelta
        expires_at = datetime.utcnow() + timedelta(days=expiry_days)
        with self.get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute("""
                INSERT INTO trusted_devices (api_key_id, token, expires_at)
                VALUES (?, ?, ?)
            """, (api_key_id, token, self._fmt_dt(expires_at)))
            return cursor.lastrowid

    def get_trusted_device(self, token: str) -> Optional[Dict[str, Any]]:
        """Fetch a valid (unexpired) trusted-device record by token."""
        with self.get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute("""
                SELECT id, api_key_id, token, created_at, expires_at
                FROM trusted_devices
                WHERE token = ?
                AND expires_at > datetime('now')
            """, (token,))
            row = cursor.fetchone()
            return dict(row) if row else None

    def delete_trusted_device(self, token: str) -> bool:
        """Remove a trusted-device token (e.g. on logout / forget-this-device)."""
        with self.get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute("DELETE FROM trusted_devices WHERE token = ?", (token,))
            return cursor.rowcount > 0

    def delete_trusted_devices_for_key(self, api_key_id: int) -> None:
        """Remove all trusted-device tokens for a key (e.g. on password reset)."""
        with self.get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute("DELETE FROM trusted_devices WHERE api_key_id = ?", (api_key_id,))

    # ==========================================================================
    # API key management methods
    # ==========================================================================

    def create_api_key(
            self,
            name: str,
            identifier: str,
            key_enc: str,
            key_prefix: str,
            key_type: str = 'user',
            admin: bool = False,
            active: bool = True,
            rate_per_minute: int = None,
            rate_per_hour: int = None,
            rate_per_day: int = None,
            output_config: dict = None,
    ) -> int:
        """Insert a new API key record. Returns the new row id."""
        with self.get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute("""
                INSERT INTO api_keys
                (name, identifier, key_enc, key_prefix, key_type, admin, active,
                 rate_per_minute, rate_per_hour, rate_per_day, output_config)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """, (
                name, identifier, key_enc, key_prefix, key_type,
                1 if admin else 0,
                1 if active else 0,
                rate_per_minute, rate_per_hour, rate_per_day,
                json.dumps(output_config) if output_config else None,
            ))
            return cursor.lastrowid

    def get_api_keys_by_prefix(self, prefix: str) -> list:
        """Find active key records matching a key prefix."""
        with self.get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute("""
                SELECT id, key_type, name, identifier, key_enc, key_prefix,
                       admin, active, rate_per_minute, rate_per_hour, rate_per_day,
                       output_config, must_change_password
                FROM api_keys
                WHERE key_prefix = ? AND active = 1
            """, (prefix,))
            rows = cursor.fetchall()
            return [self._api_key_row_to_dict(r) for r in rows]

    def get_api_key_by_identifier(self, identifier: str) -> Optional[Dict[str, Any]]:
        """Fetch a single API key record by identifier (email), case-insensitive."""
        with self.get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute("""
                SELECT id, key_type, name, identifier, key_enc, key_prefix,
                       admin, active, rate_per_minute, rate_per_hour, rate_per_day,
                       output_config, password_hash, must_change_password,
                       created_at, updated_at
                FROM api_keys WHERE identifier = ? COLLATE NOCASE
            """, (identifier,))
            row = cursor.fetchone()
            if not row:
                return None
            d = dict(row)
            if d.get('output_config'):
                try:
                    d['output_config'] = json.loads(d['output_config'])
                except Exception:
                    d['output_config'] = {}
            return d

    def get_api_key_by_id(self, key_id: int) -> Optional[Dict[str, Any]]:
        """Fetch a single API key record by integer ID (includes key_enc and password_hash)."""
        with self.get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute("""
                SELECT id, key_type, name, identifier, key_enc, key_prefix,
                       admin, active, rate_per_minute, rate_per_hour, rate_per_day,
                       output_config, password_hash, must_change_password,
                       created_at, updated_at
                FROM api_keys WHERE id = ?
            """, (key_id,))
            row = cursor.fetchone()
            if not row:
                return None
            d = dict(row)
            if d.get('output_config'):
                try:
                    d['output_config'] = json.loads(d['output_config'])
                except Exception:
                    d['output_config'] = {}
            return d

    def get_all_api_keys(self, include_inactive: bool = False) -> list:
        """Return all API key records (without key_enc)."""
        with self.get_connection() as conn:
            cursor = conn.cursor()
            query = """
                SELECT id, key_type, name, identifier, key_prefix,
                       admin, active, rate_per_minute, rate_per_hour, rate_per_day,
                       output_config, must_change_password, created_at, updated_at,
                       password_hash IS NOT NULL AS has_password
                FROM api_keys
            """
            if not include_inactive:
                query += " WHERE active = 1"
            query += " ORDER BY key_type, name"
            cursor.execute(query)
            rows = cursor.fetchall()
            result = []
            for r in rows:
                d = dict(r)
                d['has_password'] = bool(d['has_password'])
                if d['output_config']:
                    d['output_config'] = json.loads(d['output_config'])
                result.append(d)
            return result

    def update_api_key(self, key_id: int, **fields) -> bool:
        """Update one or more fields on an API key record."""
        allowed = {
            'name', 'key_enc', 'key_prefix', 'admin', 'active', 'key_type',
            'rate_per_minute', 'rate_per_hour', 'rate_per_day', 'output_config',
            'password_hash', 'must_change_password'
        }
        updates = {k: v for k, v in fields.items() if k in allowed}
        if not updates:
            return False

        if 'output_config' in updates and isinstance(updates['output_config'], dict):
            updates['output_config'] = json.dumps(updates['output_config'])

        set_clause = ', '.join(f"{k} = ?" for k in updates)
        values     = list(updates.values()) + [key_id]

        with self.get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute(
                f"UPDATE api_keys SET {set_clause}, updated_at = CURRENT_TIMESTAMP WHERE id = ?",
                values
            )
            return cursor.rowcount > 0

    def delete_api_key(self, key_id: int) -> bool:
        """
        Permanently delete an API key record and any service grants it holds.
        Service grants are removed first — MySQL's FK constraint on
        api_key_services.key_id would otherwise reject the delete.

        The key's account_charts manifest and account store documents go
        with it (it's that account's
        private list and means nothing without the key). chart_archive rows
        are deliberately left alone — the archive is permanent, and its
        key_id is how it stays known who calculated a chart.
        """
        with self.get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute('DELETE FROM api_key_services WHERE key_id = ?', (key_id,))
            cursor.execute('DELETE FROM account_charts WHERE key_id = ?', (key_id,))
            # Account store documents are equally private to the key.
            cursor.execute('DELETE FROM account_documents WHERE key_id = ?', (key_id,))
            cursor.execute('DELETE FROM account_store_seq WHERE key_id = ?', (key_id,))
            # Links it was emailed, login codes and remembered devices: MySQL refuses the delete
            # while they're there.
            for table in ('email_verifications', 'login_2fa_codes', 'trusted_devices'):
                cursor.execute(f'DELETE FROM {table} WHERE api_key_id = ?', (key_id,))
            cursor.execute('DELETE FROM api_keys WHERE id = ?', (key_id,))
            return cursor.rowcount > 0

    def get_key_class_limits(self, key_type: str) -> Dict[str, int]:
        """Return the class-level default rate limits for a key type."""
        with self.get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute(
                'SELECT rate_per_minute, rate_per_hour, rate_per_day FROM key_class_limits WHERE key_type = ?',
                (key_type,)
            )
            row = cursor.fetchone()
            if row:
                return dict(row)
            return {'rate_per_minute': 10, 'rate_per_hour': 50, 'rate_per_day': 200}

    def set_key_class_limits(
            self,
            key_type: str,
            rate_per_minute: int,
            rate_per_hour: int,
            rate_per_day: int
    ) -> None:
        """Update class-level default rate limits."""
        with self.get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute("""
                INSERT INTO key_class_limits (key_type, rate_per_minute, rate_per_hour, rate_per_day)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(key_type) DO UPDATE SET
                    rate_per_minute = excluded.rate_per_minute,
                    rate_per_hour   = excluded.rate_per_hour,
                    rate_per_day    = excluded.rate_per_day,
                    updated_at      = CURRENT_TIMESTAMP
            """, (key_type, rate_per_minute, rate_per_hour, rate_per_day))

    # ==========================================================================
    # Federated service access grants
    #
    # ephemeral.rest can act as the shared identity provider for a cluster
    # of companion services built by anyone self-hosting this software.
    # Holding a key is enough to authenticate against ephemeral.rest
    # itself — this table only governs additional, arbitrarily-named
    # external services, each of which is expected to check its own
    # grants directly against this shared database (see the "Federated
    # services" section of the architecture doc for the intended pattern).
    # ==========================================================================

    def grant_key_service(self, key_id: int, service: str) -> bool:
        """Grant a key access to a named external service. Idempotent — granting twice is a no-op."""
        with self.get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute(
                "INSERT OR IGNORE INTO api_key_services (key_id, service) VALUES (?, ?)",
                (key_id, service)
            )
            return True

    def grant_key_services(self, key_id: int, services: List[str]) -> List[str]:
        """
        Grant a key access to multiple named external services in one call.
        Idempotent per service — already-granted services are left as-is.
        Returns the key's full list of granted services after the operation.
        """
        if services:
            with self.get_connection() as conn:
                cursor = conn.cursor()
                cursor.executemany(
                    "INSERT OR IGNORE INTO api_key_services (key_id, service) VALUES (?, ?)",
                    [(key_id, s) for s in services]
                )
        return self.get_key_services(key_id)

    def revoke_key_service(self, key_id: int, service: str) -> bool:
        """Revoke a key's access to a service. Returns True if a grant was removed."""
        with self.get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute(
                "DELETE FROM api_key_services WHERE key_id = ? AND service = ?",
                (key_id, service)
            )
            return cursor.rowcount > 0

    def revoke_key_services(self, key_id: int, services: List[str]) -> List[str]:
        """
        Revoke a key's access to multiple named services in one call.
        Returns the key's full list of remaining granted services.
        """
        if services:
            with self.get_connection() as conn:
                cursor = conn.cursor()
                placeholders = ', '.join('?' * len(services))
                cursor.execute(
                    f"DELETE FROM api_key_services WHERE key_id = ? AND service IN ({placeholders})",
                    [key_id, *services]
                )
        return self.get_key_services(key_id)

    def set_key_services(self, key_id: int, services: List[str]) -> List[str]:
        """
        Replace a key's entire set of granted services with exactly
        `services` — grants not in the list are revoked, missing ones are
        added. Suited to a checkbox-list admin UI ("save the services this
        key should have access to") where the caller sends the full
        desired state rather than an incremental grant/revoke. Pass an
        empty list to revoke all of a key's service access.
        Returns the key's full list of granted services after the operation.
        """
        with self.get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute("DELETE FROM api_key_services WHERE key_id = ?", (key_id,))
            if services:
                cursor.executemany(
                    "INSERT INTO api_key_services (key_id, service) VALUES (?, ?)",
                    [(key_id, s) for s in services]
                )
        return self.get_key_services(key_id)

    def key_has_service(self, key_id: int, service: str) -> bool:
        """Check whether a key is granted access to a specific service."""
        with self.get_connection() as conn:
            row = conn.execute(
                "SELECT 1 FROM api_key_services WHERE key_id = ? AND service = ?",
                (key_id, service)
            ).fetchone()
            return row is not None

    def get_key_services(self, key_id: int) -> list:
        """Return the list of service names a key is granted access to."""
        with self.get_connection() as conn:
            rows = conn.execute(
                "SELECT service FROM api_key_services WHERE key_id = ? ORDER BY service",
                (key_id,)
            ).fetchall()
            return [r['service'] for r in rows]

    def get_keys_for_service(self, service: str) -> list:
        """
        Return active API key records (without key_enc) granted access to a
        given service — used by admin views to see who can call what.
        """
        with self.get_connection() as conn:
            rows = conn.execute("""
                SELECT k.id, k.key_type, k.name, k.identifier, k.key_prefix,
                       k.admin, k.active, k.rate_per_minute, k.rate_per_hour,
                       k.rate_per_day, k.created_at
                FROM api_keys k
                JOIN api_key_services s ON s.key_id = k.id
                WHERE s.service = ? AND k.active = 1
                ORDER BY k.name
            """, (service,)).fetchall()
            return [dict(r) for r in rows]

    # ==========================================================================
    # Federated service registry
    #
    # Admin-curated list of known external services, so the portal can show
    # a real list instead of free text. api_key_services.service continues
    # to store the plain slug string — this registry is a layer on top,
    # not a replacement; grant/revoke/check methods above are unaffected.
    # ==========================================================================

    def create_federated_service(
            self,
            slug: str,
            display_name: str,
            description: str = None,
            base_url: str = None,
    ) -> int:
        """Register a new federated service. Raises on duplicate slug (UNIQUE)."""
        with self.get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute("""
                INSERT INTO federated_services (slug, display_name, description, base_url)
                VALUES (?, ?, ?, ?)
            """, (slug, display_name, description, base_url))
            return cursor.lastrowid

    def get_federated_services(self, active_only: bool = False) -> list:
        """List registered federated services, newest first by name."""
        with self.get_connection() as conn:
            sql = "SELECT * FROM federated_services"
            if active_only:
                sql += " WHERE active = 1"
            sql += " ORDER BY display_name"
            rows = conn.execute(sql).fetchall()
            return [dict(r) for r in rows]

    def get_federated_service(self, service_id: int) -> Optional[Dict[str, Any]]:
        """Fetch one registered service by id."""
        with self.get_connection() as conn:
            row = conn.execute(
                "SELECT * FROM federated_services WHERE id = ?", (service_id,)
            ).fetchone()
            return dict(row) if row else None

    def get_federated_service_by_slug(self, slug: str) -> Optional[Dict[str, Any]]:
        """Fetch one registered service by slug."""
        with self.get_connection() as conn:
            row = conn.execute(
                "SELECT * FROM federated_services WHERE slug = ?", (slug,)
            ).fetchone()
            return dict(row) if row else None

    def update_federated_service(
            self,
            service_id: int,
            display_name: str = None,
            description: str = None,
            base_url: str = None,
            active: bool = None,
    ) -> bool:
        """Update a registered service's editable fields. Only supplied fields change."""
        fields, params = [], []
        if display_name is not None:
            fields.append("display_name = ?"); params.append(display_name)
        if description is not None:
            fields.append("description = ?"); params.append(description)
        if base_url is not None:
            fields.append("base_url = ?"); params.append(base_url)
        if active is not None:
            fields.append("active = ?"); params.append(1 if active else 0)

        if not fields:
            return False

        fields.append("updated_at = CURRENT_TIMESTAMP")
        params.append(service_id)

        with self.get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute(
                f"UPDATE federated_services SET {', '.join(fields)} WHERE id = ?",
                params
            )
            return cursor.rowcount > 0

    def delete_federated_service(self, service_id: int, remove_grants: bool = False) -> bool:
        """
        Permanently remove a service from the registry. Existing grants in
        api_key_services referencing its slug are left as-is by default
        (they just stop appearing as a checkbox option in the portal) —
        pass remove_grants=True to also revoke every key's access to it.
        Prefer update_federated_service(active=False) over this for most
        cases; that keeps the service visible (read-only) on keys that
        already have it, which is usually less surprising than deletion.
        """
        service = self.get_federated_service(service_id)
        if not service:
            return False
        with self.get_connection() as conn:
            cursor = conn.cursor()
            if remove_grants:
                cursor.execute(
                    "DELETE FROM api_key_services WHERE service = ?", (service['slug'],)
                )
            cursor.execute("DELETE FROM federated_services WHERE id = ?", (service_id,))
            return cursor.rowcount > 0

    def _api_key_row_to_dict(self, row) -> Dict[str, Any]:
        """Convert a raw api_keys row to a dict, parsing output_config JSON."""
        d = dict(row)
        if d.get('output_config'):
            try:
                d['output_config'] = json.loads(d['output_config'])
            except (json.JSONDecodeError, TypeError):
                d['output_config'] = {}
        else:
            d['output_config'] = {}
        return d

    # ==========================================================================
    # Cities (GeoNames cities5000) methods
    # ==========================================================================

    def clear_cities(self) -> None:
        """Delete all rows from cities and cities_import_meta (pre-import wipe)."""
        with self.get_connection() as conn:
            conn.execute('DELETE FROM cities')
            conn.execute('DELETE FROM cities_import_meta')
        logger.info("Cities table cleared")

    def bulk_insert_cities(self, rows: list) -> int:
        """
        Bulk-insert a list of city tuples into the cities table.
        Each tuple: (geoname_id, name, ascii_name, country_code,
                     admin1_code, latitude, longitude, timezone_id, population,
                     admin2_code, admin1_name, admin2_name, country_name)
        Returns the number of rows inserted.
        """
        with self.get_connection() as conn:
            conn.executemany('''
                INSERT OR REPLACE INTO cities
                (geoname_id, name, ascii_name, country_code,
                 admin1_code, latitude, longitude, timezone_id, population,
                 admin2_code, admin1_name, admin2_name, country_name)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ''', rows)
        return len(rows)

    def save_cities_import_meta(self, filename: str, row_count: int) -> None:
        """Record metadata about the most recent cities import (single row, id=1)."""
        with self.get_connection() as conn:
            conn.execute('''
                INSERT INTO cities_import_meta (id, filename, row_count, imported_at)
                VALUES (1, ?, ?, CURRENT_TIMESTAMP)
                ON CONFLICT(id) DO UPDATE SET
                    filename    = excluded.filename,
                    row_count   = excluded.row_count,
                    imported_at = CURRENT_TIMESTAMP
            ''', (filename, row_count))

    def get_cities_import_meta(self) -> Optional[Dict[str, Any]]:
        """Return the most recent cities import metadata, or None if not yet imported."""
        with self.get_connection() as conn:
            row = conn.execute(
                'SELECT filename, row_count, imported_at FROM cities_import_meta WHERE id = 1'
            ).fetchone()
        if not row:
            return None
        return {
            'filename':    row['filename'],
            'row_count':   row['row_count'],
            'imported_at': row['imported_at'],
        }

    _CITY_COLUMNS = ('geoname_id, name, ascii_name, country_code, admin1_code, admin2_code, '
                     'admin1_name, admin2_name, country_name, latitude, longitude, timezone_id, population')

    def search_cities(self, query: str, limit: int = 10) -> list:
        """
        Prefix-match on ascii_name for autocomplete suggestions.
        Orders by population DESC so major cities surface first.
        Returns a list of dicts.
        """
        pattern = fold_place_text(query) + '%'
        with self.get_connection() as conn:
            rows = conn.execute(f'''
                SELECT {self._CITY_COLUMNS}
                FROM cities
                WHERE ascii_name LIKE ?
                ORDER BY population DESC
                LIMIT ?
            ''', (pattern, limit)).fetchall()
        return [dict(r) for r in rows]

    def find_cities(self, name: str, limit: int = 200, prefix: bool = True) -> list:
        """
        Cities called `name` (exactly, ignoring case and accents), most populous first;
        if there are none (and `prefix`), cities whose name starts with it.
        """
        folded = fold_place_text(name)
        if not folded:
            return []
        with self.get_connection() as conn:
            rows = conn.execute(f'''
                SELECT {self._CITY_COLUMNS} FROM cities
                WHERE ascii_name = ? ORDER BY population DESC LIMIT ?
            ''', (folded, limit)).fetchall()
            if not rows and prefix:
                rows = conn.execute(f'''
                    SELECT {self._CITY_COLUMNS} FROM cities
                    WHERE ascii_name LIKE ? ORDER BY population DESC LIMIT ?
                ''', (folded + '%', limit)).fetchall()
        return [dict(r) for r in rows]

    def resolve_city(self, query: str) -> Optional[Dict[str, Any]]:
        """
        Best-match city for a query string — used for offline geocoding.

        "Springfield, Illinois, United States", "Springfield IL, USA": the first part is the
        city (with a state's abbreviation after it, if there is one); every other part must
        match its region (state, province, or its abbreviation), district (county), country
        name or country code. The most populous city that matches them all wins. With no other parts, it's
        simply the most populous city of that name.

        When there are other parts and none of the cities match them, None is returned
        rather than a city somewhere else, unless the cities were imported without region
        names (before 1.0.2): then only a country code can be checked, and otherwise the
        most populous city of that name is returned, as before.
        """
        parts = [p.strip() for p in (query or '').split(',') if p.strip()]
        if not parts:
            return None
        qualifiers = [fold_place_text(p) for p in parts[1:]]
        candidates = self.find_cities(parts[0], prefix=False)
        if not candidates and ' ' in parts[0].strip():
            # "Perth WA": the state's abbreviation written after the city, as in short names
            head, last = parts[0].strip().rsplit(' ', 1)
            candidates = self.find_cities(head, prefix=False)
            if candidates:
                qualifiers.insert(0, fold_place_text(last))
        if not candidates:
            candidates = self.find_cities(parts[0])
        if not candidates or not qualifiers:
            return candidates[0] if candidates else None
        matching = [c for c in candidates if all(_place_matches(c, q) for q in qualifiers)]
        if matching:
            return matching[0]
        if any(c.get('admin1_name') or c.get('country_name') for c in candidates):
            return None
        return candidates[0]

    def count_cities_named(self, ascii_name: str, country_code: str, admin1_code) -> int:
        """How many cities share this name, country and region (to tell them apart by district)."""
        with self.get_connection() as conn:
            if admin1_code is None:
                row = conn.execute(
                    'SELECT COUNT(*) AS n FROM cities WHERE ascii_name = ? AND country_code = ? AND admin1_code IS NULL',
                    (ascii_name, country_code)).fetchone()
            else:
                row = conn.execute(
                    'SELECT COUNT(*) AS n FROM cities WHERE ascii_name = ? AND country_code = ? AND admin1_code = ?',
                    (ascii_name, country_code, admin1_code)).fetchone()
        return int(row['n'])

    def cities_have_regions(self) -> bool:
        """Were the cities imported with region names (1.0.2 and later)?"""
        with self.get_connection() as conn:
            row = conn.execute(
                'SELECT geoname_id FROM cities WHERE admin1_name IS NOT NULL LIMIT 1').fetchone()
        return row is not None

    def retire_location_cache(self) -> int:
        """
        After a cities import, make cached place look-ups be found again: those no chart uses
        are deleted; those a chart uses are kept for that chart, but no longer match a query.
        """
        with self.get_connection() as conn:
            rows = conn.execute(
                "SELECT id, (SELECT COUNT(*) FROM charts c WHERE c.location_id = l.id) AS used "
                "FROM locations l WHERE query_hash NOT LIKE 'retired-%'").fetchall()
            unused = [(r['id'],) for r in rows if not r['used']]
            used = [(f"retired-{r['id']}", r['id']) for r in rows if r['used']]
            if unused:
                conn.executemany('DELETE FROM locations WHERE id = ?', unused)
            if used:
                conn.executemany('UPDATE locations SET query_hash = ? WHERE id = ?', used)
        return len(rows)

    # ==========================================================================
    # Stats and cleanup
    # ==========================================================================

    def get_cache_stats(self) -> Dict[str, Any]:
        """Get cache statistics across all tables"""
        with self.get_connection() as conn:
            cursor = conn.cursor()

            cursor.execute('SELECT COUNT(*) FROM locations')
            location_count = cursor.fetchone()[0]

            cursor.execute('SELECT COUNT(*), SUM(access_count) FROM charts')
            chart_stats    = cursor.fetchone()
            chart_count    = chart_stats[0]
            total_accesses = chart_stats[1] or 0

            cursor.execute('SELECT COUNT(*) FROM canonical_places')
            canonical_count = cursor.fetchone()[0]

            cursor.execute('SELECT COUNT(*) FROM place_aliases')
            alias_count = cursor.fetchone()[0]

            cursor.execute("SELECT COUNT(*) FROM place_cache WHERE expires_at > datetime('now')")
            active_cache_count = cursor.fetchone()[0]

            cursor.execute("SELECT COUNT(*) FROM place_cache WHERE expires_at <= datetime('now')")
            expired_cache_count = cursor.fetchone()[0]

            cursor.execute('SELECT COUNT(*) FROM derived_charts')
            derived_count = cursor.fetchone()[0]

            cursor.execute('SELECT COUNT(*) FROM cities')
            cities_count = cursor.fetchone()[0]

            cities_meta = self.get_cities_import_meta()

            return {
                'locations_cached':     location_count,
                'charts_cached':        chart_count,
                'derived_charts':       derived_count,
                'total_chart_accesses': total_accesses,
                'canonical_places':     canonical_count,
                'place_aliases':        alias_count,
                'place_cache_active':   active_cache_count,
                'place_cache_expired':  expired_cache_count,
                'cities_loaded':        cities_count,
                'cities_regions':       self.cities_have_regions() if cities_count else False,
                'cities_import':        cities_meta,
            }

    def cleanup_old_cache(self, days: int = 1095) -> int:
        """
        Remove stale entries across charts, derived charts, views, and locations.
        All deletions run in a single transaction — if any step fails the whole
        cleanup rolls back, leaving the database in its previous state.

        Retention is decided by the MAIN chart's last_accessed alone. A
        derived chart has no expiry of its own: it lives exactly as long as
        the chart it was calculated from and goes with it. (Reading a derived
        chart refreshes its parent's last_accessed — see
        get_derived_chart_by_id — so using any part of a family keeps the
        whole family.) The default is 1095 days (3 years).

        chart_archive and chart_recalculations are never touched here. The
        archive keeps the inputs of every chart ever calculated, so a chart
        whose cached data has expired can still be identified and
        recalculated from it.

        Order of operations (FK constraints require this sequence):
            1. Derived charts whose main chart is expiring (cascade)
            2. Main charts that are stale
            3. Views not accessed within the expiry window
            4. Locations no longer referenced by any remaining chart
        """
        with self.get_connection() as conn:
            cursor = conn.cursor()

            # 1. Cascade-delete derived charts belonging to expiring main charts
            cursor.execute('''
                DELETE FROM derived_charts
                WHERE chart_id IN (
                    SELECT id FROM charts
                    WHERE last_accessed < datetime('now', '-' || ? || ' days')
                )
            ''', (days,))
            deleted_derived = cursor.rowcount

            # 2. Main charts
            cursor.execute('''
                DELETE FROM charts
                WHERE last_accessed < datetime('now', '-' || ? || ' days')
            ''', (days,))
            deleted_charts = cursor.rowcount

            # 3. Views not accessed within the expiry window
            cursor.execute('''
                DELETE FROM views
                WHERE last_accessed < datetime('now', '-' || ? || ' days')
            ''', (days,))
            deleted_views = cursor.rowcount

            # 4. Orphaned locations (no remaining chart references them)
            cursor.execute('''
                DELETE FROM locations
                WHERE last_used < datetime('now', '-' || ? || ' days')
                AND id NOT IN (SELECT DISTINCT location_id FROM charts)
            ''', (days,))
            deleted_locations = cursor.rowcount

            total = deleted_derived + deleted_charts + deleted_views + deleted_locations
            logger.info(
                f"Cache cleanup complete ({days} day threshold): "
                f"{deleted_charts} charts, {deleted_derived} derived charts (with their main charts), "
                f"{deleted_views} views, {deleted_locations} locations — {total} total"
            )
            return total


# ==============================================================================
# Factory
# ==============================================================================

def create_database_manager(config=None) -> 'DatabaseManager':
    """
    Build a DatabaseManager from configuration.

    Pass the app's Config class (config_class) when available so DB_TYPE
    and the MySQL/SQLite settings it already resolved from the environment
    are reused consistently. Standalone scripts (cleanup.py, key_manager.py,
    email_service.py) that don't import config.py can call this with no
    arguments — DatabaseManager falls back to reading DB_TYPE and friends
    directly from the environment in that case.

    This is the preferred way to construct a DatabaseManager; use it
    instead of calling DatabaseManager(...) directly so every entry point
    picks up MySQL settings the same way.
    """
    if config is not None:
        db_type = getattr(config, 'DB_TYPE', 'sqlite')
        if db_type == 'mysql':
            return DatabaseManager(
                db_type='mysql',
                mysql_config={
                    'host':     config.MYSQL_HOST,
                    'port':     config.MYSQL_PORT,
                    'user':     config.MYSQL_USER,
                    'password': config.MYSQL_PASSWORD,
                    'database': config.MYSQL_DATABASE,
                    'ssl_ca':   getattr(config, 'MYSQL_SSL_CA', ''),
                    'ssl_mode': getattr(config, 'MYSQL_SSL_MODE', ''),
                },
            )
        return DatabaseManager(db_type='sqlite', db_path=config.DATABASE_PATH)

    return DatabaseManager()
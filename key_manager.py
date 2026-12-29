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
# key_manager.py                                                              #
################################################################################

#!/usr/bin/env python3

"""
CLI tool for managing encrypted API keys in the Ephemeral.REST database.

All keys are encrypted with Fernet (AES-128) using a key derived from
the SECRET_KEY in your .env file. The encrypted ciphertext is stored in
the database — the plaintext key is only shown once at creation.

Commands:
    create      Create a new API key (domain or user)
    list        List all keys
    show        Show details for a specific key by identifier
    rotate      Generate and store a new key for an existing record
    disable     Deactivate a key (keeps the record)
    enable      Reactivate a disabled key
    delete      Permanently remove a key record
    set-limits  Set rate limits for a specific key or a key class
    set-output  Set output configuration for a key (JSON file or inline JSON)
    class-limits Show or update class-level default rate limits
    grant-service   Grant a key access to one or more federated services
    revoke-service  Revoke a key's access to one or more federated services
    set-services    Replace a key's entire set of federated service grants
    list-grants     List keys granted access to a given federated service
    register-service    Register a new federated service in the registry
    update-service      Update a registered service's editable fields
    unregister-service  Remove a service from the registry
    list-services       List registered federated services
    migrate     Import keys from existing ./users/*.cfg files
    verify      Test whether a plaintext key is valid

Usage examples:
    python key_manager.py create
    python key_manager.py list
    python key_manager.py list --all
    python key_manager.py rotate --identifier cosmobiology.online
    python key_manager.py disable --identifier gavin@example.com
    python key_manager.py set-limits --identifier cosmobiology.online --per-minute 30 --per-hour 300 --per-day 2000
    python key_manager.py class-limits --type domain --per-minute 20 --per-hour 200 --per-day 1000
    python key_manager.py set-output --identifier cosmobiology.online --file config.json
    python key_manager.py register-service --slug my-companion-app --name "My Companion App"
    python key_manager.py list-services
    python key_manager.py update-service --slug my-companion-app --deactivate
    python key_manager.py unregister-service --slug my-companion-app
    python key_manager.py grant-service --identifier cosmobiology.online --service my-companion-app
    python key_manager.py revoke-service --identifier cosmobiology.online --service my-companion-app
    python key_manager.py set-services --identifier cosmobiology.online --service app-a --service app-b
    python key_manager.py list-grants --service my-companion-app
    python key_manager.py migrate
    python key_manager.py verify
"""

import argparse
import json
import os
import sys

from dotenv import load_dotenv

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
if not os.environ.get('EPHEMERAL_NO_ENV_FILE'):
    load_dotenv(os.path.join(os.getcwd(), '.env'))


def get_db():
    from database import create_database_manager
    return create_database_manager()


def get_crypto():
    from key_crypto import KeyCrypto
    secret = os.environ.get('SECRET_KEY', '')
    if not secret:
        print("ERROR: SECRET_KEY is not set in .env")
        sys.exit(1)
    return KeyCrypto(secret)


# ---------------------------------------------------------------------------
# Commands
# ---------------------------------------------------------------------------

def cmd_create(args):
    """Create a new API key."""
    db     = get_db()
    crypto = get_crypto()

    print("\n--- Create API Key ---")

    # Key type
    key_type = args.type if hasattr(args, 'type') and args.type else None
    while key_type not in ('domain', 'user'):
        key_type = input("Key type [domain/user]: ").strip().lower()

    # Identifier
    identifier = args.identifier if hasattr(args, 'identifier') and args.identifier else None
    if not identifier:
        if key_type == 'domain':
            identifier = input("Domain (e.g. cosmobiology.online): ").strip()
        else:
            identifier = input("Email address: ").strip()

    if not identifier:
        print("ERROR: identifier is required")
        sys.exit(1)

    # Check for duplicates
    existing = db.get_all_api_keys(include_inactive=True)
    if any(k['identifier'] == identifier for k in existing):
        print(f"ERROR: A key already exists for '{identifier}'")
        print("Use 'rotate' to generate a new key for an existing record.")
        sys.exit(1)

    # Display name
    name = args.name if hasattr(args, 'name') and args.name else None
    if not name:
        name = input(f"Display name [{identifier}]: ").strip() or identifier

    # Admin flag
    admin = False
    if hasattr(args, 'admin') and args.admin:
        admin = True
    else:
        resp = input("Admin key? [y/N]: ").strip().lower()
        admin = resp == 'y'

    # Rate limits (blank = use class default)
    class_limits = db.get_key_class_limits(key_type)
    print(f"\nClass defaults for '{key_type}': "
          f"{class_limits['rate_per_minute']}/min, "
          f"{class_limits['rate_per_hour']}/hr, "
          f"{class_limits['rate_per_day']}/day")
    print("Leave blank to use class defaults.")

    rpm  = _read_int("Rate limit per minute", None)
    rph  = _read_int("Rate limit per hour",   None)
    rpd  = _read_int("Rate limit per day",    None)

    # Generate and encrypt key
    from key_crypto import KeyCrypto
    plaintext = KeyCrypto.generate_key()
    key_enc   = crypto.encrypt(plaintext)
    prefix    = crypto.prefix(plaintext)

    # Password — set now so the account can log in to the portal immediately.
    # Leave blank to require the user to set one via the portal (forced
    # password reset can be triggered later by an admin).
    import getpass
    from werkzeug.security import generate_password_hash

    password_hash = None
    must_change_password = 1

    pw = getpass.getpass("Set a password now (blank = require set on first login): ").strip()
    if pw:
        if len(pw) < 8:
            print("ERROR: password must be at least 8 characters")
            sys.exit(1)
        confirm = getpass.getpass("Confirm password: ").strip()
        if pw != confirm:
            print("ERROR: passwords do not match")
            sys.exit(1)
        password_hash = generate_password_hash(pw)
        must_change_password = 0

    key_id = db.create_api_key(
        key_type=key_type,
        name=name,
        identifier=identifier,
        key_enc=key_enc,
        key_prefix=prefix,
        admin=admin,
        rate_per_minute=rpm,
        rate_per_hour=rph,
        rate_per_day=rpd,
    )

    if password_hash:
        db.update_api_key(key_id, password_hash=password_hash, must_change_password=0)

    print(f"\n{'='*60}")
    print(f"  Key created successfully (id={key_id})")
    print(f"  Type:       {key_type}")
    print(f"  Name:       {name}")
    print(f"  Identifier: {identifier}")
    print(f"  Admin:      {admin}")
    print(f"  Prefix:     {prefix}")
    print(f"  Password:   {'set' if password_hash else 'not set (must be set on first login)'}")
    print(f"\n  API KEY (copy this — it will not be shown again):")
    print(f"\n    {plaintext}\n")
    print(f"{'='*60}")
    print(f"\n  Add to X-API-Key header: X-API-Key: {plaintext}")
    print()


def cmd_list(args):
    """List all API keys."""
    db           = get_db()
    include_all  = hasattr(args, 'all') and args.all
    keys         = db.get_all_api_keys(include_inactive=include_all)

    if not keys:
        print("No API keys found. Use 'create' to add one.")
        return

    # Group by type
    domains = [k for k in keys if k['key_type'] == 'domain']
    users   = [k for k in keys if k['key_type'] == 'user']

    def print_group(title, group):
        if not group:
            return
        print(f"\n  {title}")
        print(f"  {'─'*70}")
        for k in group:
            status = "active" if k['active'] else "DISABLED"
            admin  = " [ADMIN]" if k.get('admin') else ""
            rpm    = k.get('rate_per_minute') or 'class default'
            print(f"  {k['identifier']:<35} {status:<10}{admin}")
            print(f"    Name: {k['name']}  |  Prefix: {k['key_prefix']}  |  "
                  f"rpm: {rpm}  |  id: {k['id']}")

    print(f"\n{'='*72}")
    print(f"  API Keys {'(including disabled)' if include_all else '(active only)'}")
    print(f"{'='*72}")
    print_group("DOMAIN KEYS", domains)
    print_group("USER KEYS", users)
    print()

    # Class limits
    for kt in ('domain', 'user'):
        lim = db.get_key_class_limits(kt)
        print(f"  {kt.capitalize()} class defaults: "
              f"{lim['rate_per_minute']}/min, "
              f"{lim['rate_per_hour']}/hr, "
              f"{lim['rate_per_day']}/day")
    print()


def cmd_show(args):
    """Show full details for a key by identifier."""
    db     = get_db()
    keys   = db.get_all_api_keys(include_inactive=True)
    record = next((k for k in keys if k['identifier'] == args.identifier), None)

    if not record:
        print(f"ERROR: No key found for '{args.identifier}'")
        sys.exit(1)

    class_lim = db.get_key_class_limits(record['key_type'])

    print(f"\n{'='*60}")
    print(f"  Key: {record['identifier']}")
    print(f"{'='*60}")
    print(f"  ID:           {record['id']}")
    print(f"  Type:         {record['key_type']}")
    print(f"  Name:         {record['name']}")
    print(f"  Prefix:       {record['key_prefix']}")
    print(f"  Admin:        {bool(record.get('admin'))}")
    print(f"  Active:       {bool(record.get('active'))}")
    print(f"  Created:      {record.get('created_at', 'unknown')}")
    print(f"  Updated:      {record.get('updated_at', 'unknown')}")
    rpm_val = record.get('rate_per_minute') or ('class default (' + str(class_lim['rate_per_minute']) + ')')
    rph_val = record.get('rate_per_hour')   or ('class default (' + str(class_lim['rate_per_hour'])   + ')')
    rpd_val = record.get('rate_per_day')    or ('class default (' + str(class_lim['rate_per_day'])    + ')')
    print("  Rate limits (key-level):")
    print(f"    per_minute: {rpm_val}")
    print(f"    per_hour:   {rph_val}")
    print(f"    per_day:    {rpd_val}")

    cfg = record.get('output_config')
    if cfg:
        print(f"\n  Output config:")
        print(f"    {json.dumps(cfg, indent=4)}")
    else:
        print(f"\n  Output config: (inherits server defaults)")

    services = db.get_key_services(record['id'])
    print(f"\n  Federated service access: {', '.join(services) if services else '(none)'}")
    print()


def cmd_rotate(args):
    """Generate a new key for an existing record."""
    db     = get_db()
    crypto = get_crypto()
    keys   = db.get_all_api_keys(include_inactive=True)
    record = next((k for k in keys if k['identifier'] == args.identifier), None)

    if not record:
        print(f"ERROR: No key found for '{args.identifier}'")
        sys.exit(1)

    from key_crypto import KeyCrypto
    new_plaintext = KeyCrypto.generate_key()
    new_enc       = crypto.encrypt(new_plaintext)
    new_prefix    = crypto.prefix(new_plaintext)

    db.update_api_key(record['id'], key_enc=new_enc, key_prefix=new_prefix)

    print(f"\n{'='*60}")
    print(f"  Key rotated for: {args.identifier}")
    print(f"  New prefix:      {new_prefix}")
    print(f"\n  NEW API KEY (copy this — it will not be shown again):")
    print(f"\n    {new_plaintext}\n")
    print(f"{'='*60}\n")


def cmd_disable(args):
    """Deactivate a key."""
    db     = get_db()
    keys   = db.get_all_api_keys(include_inactive=True)
    record = next((k for k in keys if k['identifier'] == args.identifier), None)

    if not record:
        print(f"ERROR: No key found for '{args.identifier}'")
        sys.exit(1)

    db.update_api_key(record['id'], active=0)
    print(f"Key for '{args.identifier}' disabled.")


def cmd_enable(args):
    """Reactivate a disabled key."""
    db     = get_db()
    keys   = db.get_all_api_keys(include_inactive=True)
    record = next((k for k in keys if k['identifier'] == args.identifier), None)

    if not record:
        print(f"ERROR: No key found for '{args.identifier}'")
        sys.exit(1)

    db.update_api_key(record['id'], active=1)
    print(f"Key for '{args.identifier}' enabled.")


def cmd_delete(args):
    """Permanently delete a key record."""
    db     = get_db()
    keys   = db.get_all_api_keys(include_inactive=True)
    record = next((k for k in keys if k['identifier'] == args.identifier), None)

    if not record:
        print(f"ERROR: No key found for '{args.identifier}'")
        sys.exit(1)

    confirm = input(f"Permanently delete key for '{args.identifier}'? [yes/N]: ").strip()
    if confirm.lower() != 'yes':
        print("Cancelled.")
        return

    db.delete_api_key(record['id'])
    print(f"Key for '{args.identifier}' permanently deleted.")


def cmd_set_limits(args):
    """Set rate limits for a specific key."""
    db     = get_db()
    keys   = db.get_all_api_keys(include_inactive=True)
    record = next((k for k in keys if k['identifier'] == args.identifier), None)

    if not record:
        print(f"ERROR: No key found for '{args.identifier}'")
        sys.exit(1)

    updates = {}
    if args.per_minute is not None:
        updates['rate_per_minute'] = args.per_minute
    if args.per_hour is not None:
        updates['rate_per_hour'] = args.per_hour
    if args.per_day is not None:
        updates['rate_per_day'] = args.per_day

    if not updates:
        print("No limits specified. Use --per-minute, --per-hour, --per-day.")
        return

    db.update_api_key(record['id'], **updates)
    print(f"Rate limits updated for '{args.identifier}': {updates}")


def cmd_class_limits(args):
    """Show or update class-level default rate limits."""
    db = get_db()

    if not any([args.per_minute, args.per_hour, args.per_day]):
        # Show current limits
        for kt in ('domain', 'user'):
            lim = db.get_key_class_limits(kt)
            print(f"\n  {kt.capitalize()} class defaults:")
            print(f"    per_minute: {lim['rate_per_minute']}")
            print(f"    per_hour:   {lim['rate_per_hour']}")
            print(f"    per_day:    {lim['rate_per_day']}")
        print()
        return

    if not args.type:
        print("ERROR: --type [domain|user] is required when setting limits")
        sys.exit(1)

    current = db.get_key_class_limits(args.type)
    rpm = args.per_minute if args.per_minute is not None else current['rate_per_minute']
    rph = args.per_hour   if args.per_hour   is not None else current['rate_per_hour']
    rpd = args.per_day    if args.per_day    is not None else current['rate_per_day']

    db.set_key_class_limits(args.type, rpm, rph, rpd)
    print(f"Class limits updated for '{args.type}': {rpm}/min, {rph}/hr, {rpd}/day")


def cmd_set_output(args):
    """Set output configuration for a key."""
    db     = get_db()
    keys   = db.get_all_api_keys(include_inactive=True)
    record = next((k for k in keys if k['identifier'] == args.identifier), None)

    if not record:
        print(f"ERROR: No key found for '{args.identifier}'")
        sys.exit(1)

    cfg = None
    if args.file:
        with open(args.file) as f:
            cfg = json.load(f)
    elif args.json:
        cfg = json.loads(args.json)
    else:
        print("Provide --file <path.json> or --json <json-string>")
        sys.exit(1)

    db.update_api_key(record['id'], output_config=cfg)
    print(f"Output config updated for '{args.identifier}'")


def _find_key_or_exit(db, identifier: str) -> dict:
    """Shared lookup used by the service-grant commands below."""
    keys   = db.get_all_api_keys(include_inactive=True)
    record = next((k for k in keys if k['identifier'] == identifier), None)
    if not record:
        print(f"ERROR: No key found for '{identifier}'")
        sys.exit(1)
    return record


def cmd_grant_service(args):
    """
    Grant a key access to one or more federated services.
    Service names are free text — this app never hardcodes any; they're
    whatever name the companion service checking against the shared
    database expects (see ARCHITECTURE.md, "Federated service access").
    """
    db      = get_db()
    record  = _find_key_or_exit(db, args.identifier)
    current = db.grant_key_services(record['id'], args.service)
    print(f"'{args.identifier}' now has access to: {', '.join(current) if current else '(none)'}")


def cmd_revoke_service(args):
    """Revoke a key's access to one or more federated services."""
    db      = get_db()
    record  = _find_key_or_exit(db, args.identifier)
    current = db.revoke_key_services(record['id'], args.service)
    print(f"'{args.identifier}' now has access to: {', '.join(current) if current else '(none)'}")


def cmd_set_services(args):
    """
    Replace a key's entire set of federated service grants with exactly
    what's passed. Omit --service entirely to revoke all service access.
    """
    db       = get_db()
    record   = _find_key_or_exit(db, args.identifier)
    services = args.service or []

    if not services:
        confirm = input(
            f"No --service given — this revokes ALL service access for "
            f"'{args.identifier}'. Continue? [yes/N]: "
        ).strip()
        if confirm.lower() != 'yes':
            print("Cancelled.")
            return

    current = db.set_key_services(record['id'], services)
    print(f"'{args.identifier}' now has access to: {', '.join(current) if current else '(none)'}")


def cmd_list_grants(args):
    """List active keys currently granted access to a given service."""
    db   = get_db()
    keys = db.get_keys_for_service(args.service)

    if not keys:
        print(f"No active keys are granted access to '{args.service}'.")
        return

    print(f"\nKeys granted access to '{args.service}':\n")
    for k in keys:
        admin_flag = ' [admin]' if k.get('admin') else ''
        print(f"  {k['identifier']:<40} {k['name']}{admin_flag}")
    print()


def cmd_register_service(args):
    """Register a new federated service in the registry."""
    db = get_db()
    if db.get_federated_service_by_slug(args.slug):
        print(f"ERROR: A service with slug '{args.slug}' already exists")
        sys.exit(1)
    if len(args.slug) > 32:
        print("ERROR: --slug must be 32 characters or fewer")
        sys.exit(1)

    service_id = db.create_federated_service(
        slug=args.slug,
        display_name=args.name,
        description=args.description,
        base_url=args.base_url,
    )
    print(f"Registered '{args.slug}' (id={service_id})")


def cmd_update_service(args):
    """Update a registered federated service's editable fields."""
    db      = get_db()
    service = db.get_federated_service_by_slug(args.slug)
    if not service:
        print(f"ERROR: No registered service found for slug '{args.slug}'")
        sys.exit(1)

    updated = db.update_federated_service(
        service['id'],
        display_name=args.name,
        description=args.description,
        base_url=args.base_url,
        active=(not args.deactivate) if (args.deactivate or args.reactivate) else None,
    )
    if not updated:
        print("Nothing to update — pass at least one of --name/--description/--base-url/--deactivate/--reactivate")
        return
    print(f"Updated '{args.slug}'")


def cmd_unregister_service(args):
    """Remove a service from the registry."""
    db      = get_db()
    service = db.get_federated_service_by_slug(args.slug)
    if not service:
        print(f"ERROR: No registered service found for slug '{args.slug}'")
        sys.exit(1)

    if args.remove_grants:
        confirm = input(
            f"This also revokes ALL keys' access to '{args.slug}'. Continue? [yes/N]: "
        ).strip()
        if confirm.lower() != 'yes':
            print("Cancelled.")
            return

    db.delete_federated_service(service['id'], remove_grants=args.remove_grants)
    print(f"Removed '{args.slug}' from the registry" + (" and revoked all grants for it" if args.remove_grants else " (existing grants left as-is)"))


def cmd_list_services(args):
    """List registered federated services."""
    db       = get_db()
    services = db.get_federated_services(active_only=args.active_only)

    if not services:
        print("No federated services registered.")
        return

    print(f"\n{'Slug':<20} {'Name':<25} {'Status':<10} Description")
    print("-" * 90)
    for s in services:
        status = 'active' if s.get('active') else 'inactive'
        print(f"{s['slug']:<20} {s['display_name']:<25} {status:<10} {s.get('description') or ''}")
    print()


def cmd_migrate(args):
    """
    Import keys from existing ./users/*.cfg files into the database.
    Each cfg file maps to a new domain key (identifier = cfg filename stem).
    """
    from pathlib import Path
    import configparser

    db     = get_db()
    crypto = get_crypto()

    users_dir = Path('./users')
    if not users_dir.exists():
        print("ERROR: ./users/ directory not found")
        sys.exit(1)

    cfg_files = sorted(users_dir.glob('*.cfg'))
    if not cfg_files:
        print("No .cfg files found in ./users/")
        return

    existing = {k['identifier'] for k in db.get_all_api_keys(include_inactive=True)}
    created  = 0
    skipped  = 0

    for cfg_path in cfg_files:
        parser = configparser.ConfigParser(allow_no_value=True)
        parser.read(cfg_path)

        if not parser.has_section('user'):
            print(f"  SKIP {cfg_path.name}: missing [user] section")
            skipped += 1
            continue

        name        = parser.get('user', 'name', fallback=cfg_path.stem).strip()
        api_key_env = parser.get('user', 'api_key_env', fallback='').strip()
        admin       = parser.get('user', 'admin', fallback='false').strip().lower() == 'true'

        # Use the stem as the identifier (e.g. 'cosmobiology_online' or 'mindforge')
        identifier = cfg_path.stem

        if identifier in existing:
            print(f"  SKIP {cfg_path.name}: '{identifier}' already in database")
            skipped += 1
            continue

        # Try to read the existing key from the environment
        plaintext = os.environ.get(api_key_env, '').strip() if api_key_env else ''
        if not plaintext:
            from key_crypto import KeyCrypto
            plaintext = KeyCrypto.generate_key()
            print(f"  NOTE {cfg_path.name}: {api_key_env} not in .env — generated new key")

        key_enc = crypto.encrypt(plaintext)
        prefix  = crypto.prefix(plaintext)

        # Parse rate limits
        rpm = rpd = rph = None
        if parser.has_section('rate_limits'):
            def pint(val):
                try: return int(val.strip()) if val and val.strip() else None
                except: return None
            rpm = pint(parser.get('rate_limits', 'per_minute', fallback=''))
            rph = pint(parser.get('rate_limits', 'per_hour',   fallback=''))
            rpd = pint(parser.get('rate_limits', 'per_day',    fallback=''))

        # Parse output config sections
        output = {}
        for section, keys_list in [
            ('output',         ['geocentric','heliocentric','right_ascension','declination',
                               'longitude_speed','latitude_speed','declination_speed',
                               'retrograde','default_house_system']),
            ('output.angles',  ['asc','mc','vertex','east_point','armc']),
            ('output.bodies',  ['sun','moon','mercury','venus','mars','jupiter','saturn',
                               'uranus','neptune','pluto','earth','asteroids','ceres',
                               'pallas','juno','vesta','chiron','mean_node','true_node',
                               'south_node','part_of_fortune','mean_lilith','true_lilith']),
            ('output.meta',    ['api_usage','from_cache']),
        ]:
            if parser.has_section(section):
                sub = {}
                for k in keys_list:
                    v = parser.get(section, k, fallback='').strip()
                    if v:
                        if k == 'default_house_system':
                            sub[k] = v
                        else:
                            sub[k] = v.lower() in ('true','1','yes','on')
                if sub:
                    label = section.replace('output.', '') if '.' in section else None
                    if label:
                        output.setdefault(label, {}).update(sub)
                    else:
                        output.update(sub)

        key_id = db.create_api_key(
            key_type='domain',
            name=name,
            identifier=identifier,
            key_enc=key_enc,
            key_prefix=prefix,
            admin=admin,
            rate_per_minute=rpm,
            rate_per_hour=rph,
            rate_per_day=rpd,
            output_config=output if output else None,
        )

        print(f"  CREATED {cfg_path.name}: '{identifier}' (id={key_id}, prefix={prefix})")
        if plaintext:
            print(f"           Key: {plaintext}")
        created += 1

    print(f"\nMigration complete: {created} created, {skipped} skipped")
    print("The ./users/*.cfg files can now be removed.")


def cmd_verify(args):
    """Test whether a plaintext key resolves correctly."""
    from users import init_users, get_user_by_key

    db = get_db()
    init_users(db)

    key = args.key if hasattr(args, 'key') and args.key else input("API Key to test: ").strip()

    user = get_user_by_key(key)
    if user:
        print(f"\n  VALID key")
        print(f"  Resolves to: {user['name']} ({user['identifier']})")
        print(f"  Type:        {(db.get_api_key_by_id(int(user['id'])) or {}).get('key_type', 'user')}")
        print(f"  Admin:       {user['admin']}")
        print(f"  Rate limits: {user['rate_limits']}")
    else:
        print(f"\n  INVALID or unrecognised key")


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _read_int(prompt: str, default) -> int | None:
    val = input(f"{prompt} [{default if default is not None else 'class default'}]: ").strip()
    if not val:
        return default
    try:
        return int(val)
    except ValueError:
        print(f"  Invalid integer — using default")
        return default


# ---------------------------------------------------------------------------
# Argument parser
# ---------------------------------------------------------------------------

def _find_key(db, identifier):
    record = next((k for k in db.get_all_api_keys(include_inactive=True) if k['identifier'] == identifier), None)
    if not record:
        print(f"ERROR: No key found for '{identifier}'")
        sys.exit(1)
    return record


def cmd_link_origins(args):
    """Show, add or remove the origins a domain key may point sign-up email links at."""
    from app_links import check_origin_for_key
    db     = get_db()
    record = _find_key(db, args.identifier)
    if record.get('key_type') != 'domain':
        print(f"ERROR: '{args.identifier}' is a {record.get('key_type')} key; only domain keys have link origins")
        sys.exit(1)
    origins = db.get_link_origins(record['id'])
    for origin in args.add or []:
        normal, reason = check_origin_for_key(origin, record['identifier'])
        if not normal:
            print(f"ERROR: {origin}: {reason}")
            sys.exit(1)
        if normal not in origins:
            origins.append(normal)
    for origin in args.remove or []:
        origins = [o for o in origins if o != origin.rstrip('/')]
    if len(origins) > 10:
        print("ERROR: at most 10 origins per key")
        sys.exit(1)
    if args.add or args.remove:
        db.set_link_origins(record['id'], origins)
    print(f"Link origins for '{args.identifier}':")
    for origin in origins or ['(none)']:
        print(f"  {origin}")


def cmd_email_delivery(args):
    """Allow (or stop) a domain key's app sending its own accounts' emails."""
    db     = get_db()
    record = _find_key(db, args.identifier)
    if record.get('key_type') != 'domain':
        print(f"ERROR: '{args.identifier}' is a {record.get('key_type')} key; only domain keys can send emails")
        sys.exit(1)
    if args.allow or args.deny:
        delivery = db.set_email_delivery(record['id'], allowed=bool(args.allow))
    else:
        delivery = db.get_email_delivery(record['id'])
    print(f"Email delivery for '{args.identifier}': allowed={delivery['allowed']}, mode={delivery['mode']}")


def cmd_set_home(args):
    """Set (or clear) the domain key an account belongs to."""
    db     = get_db()
    record = _find_key(db, args.identifier)
    home   = None
    if not args.clear:
        if not args.home:
            print("ERROR: give --home DOMAIN or --clear")
            sys.exit(1)
        home_record = _find_key(db, args.home)
        if home_record.get('key_type') != 'domain':
            print(f"ERROR: '{args.home}' isn't a domain key")
            sys.exit(1)
        home = home_record['id']
    db.set_account_home(record['id'], home)
    print(f"'{args.identifier}' now belongs to: {args.home if home else '(no site)'}")


def main():
    parser = argparse.ArgumentParser(
        description='Ephemeral.REST — Key Management CLI',
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    sub = parser.add_subparsers(dest='command', required=True)

    # create
    p = sub.add_parser('create', help='Create a new API key')
    p.add_argument('--type',       choices=['domain', 'user'])
    p.add_argument('--identifier', help='Domain or email address')
    p.add_argument('--name',       help='Display name')
    p.add_argument('--admin',      action='store_true')

    # list
    p = sub.add_parser('list', help='List all API keys')
    p.add_argument('--all', action='store_true', help='Include disabled keys')

    # show
    p = sub.add_parser('show', help='Show details for a key')
    p.add_argument('--identifier', required=True)

    # rotate
    p = sub.add_parser('rotate', help='Rotate key for an existing record')
    p.add_argument('--identifier', required=True)

    # disable
    p = sub.add_parser('disable', help='Disable a key')
    p.add_argument('--identifier', required=True)

    # enable
    p = sub.add_parser('enable', help='Enable a disabled key')
    p.add_argument('--identifier', required=True)

    # delete
    p = sub.add_parser('delete', help='Permanently delete a key')
    p.add_argument('--identifier', required=True)

    # set-limits
    p = sub.add_parser('set-limits', help='Set rate limits for a key')
    p.add_argument('--identifier',  required=True)
    p.add_argument('--per-minute',  type=int, default=None)
    p.add_argument('--per-hour',    type=int, default=None)
    p.add_argument('--per-day',     type=int, default=None)

    # class-limits
    p = sub.add_parser('class-limits', help='Show or update class-level limits')
    p.add_argument('--type',       choices=['domain', 'user'])
    p.add_argument('--per-minute', type=int, default=None)
    p.add_argument('--per-hour',   type=int, default=None)
    p.add_argument('--per-day',    type=int, default=None)

    # set-output
    p = sub.add_parser('set-output', help='Set output config for a key')
    p.add_argument('--identifier', required=True)
    p.add_argument('--file',       help='Path to JSON config file')
    p.add_argument('--json',       help='Inline JSON string')

    # grant-service
    p = sub.add_parser('grant-service', help='Grant a key access to one or more federated services')
    p.add_argument('--identifier', required=True)
    p.add_argument('--service', action='append', required=True,
                    help='Service name to grant (repeatable, e.g. --service foo --service bar)')

    # revoke-service
    p = sub.add_parser('revoke-service', help='Revoke a key\'s access to one or more federated services')
    p.add_argument('--identifier', required=True)
    p.add_argument('--service', action='append', required=True,
                    help='Service name to revoke (repeatable)')

    # set-services
    p = sub.add_parser('set-services', help='Replace a key\'s entire set of federated service grants')
    p.add_argument('--identifier', required=True)
    p.add_argument('--service', action='append', default=None,
                    help='Service name to grant (repeatable). Omit entirely to revoke all.')

    # list-grants
    p = sub.add_parser('list-grants', help='List keys granted access to a given federated service')
    p.add_argument('--service', required=True)

    # register-service
    p = sub.add_parser('register-service', help='Register a new federated service in the registry')
    p.add_argument('--slug', required=True, help='Stable identifier, e.g. my-companion-app (max 32 chars)')
    p.add_argument('--name', required=True, help='Display name shown in the portal')
    p.add_argument('--description', default=None)
    p.add_argument('--base-url', dest='base_url', default=None)

    # update-service
    p = sub.add_parser('update-service', help="Update a registered service's editable fields")
    p.add_argument('--slug', required=True, help='Existing slug to update (immutable — cannot itself be changed)')
    p.add_argument('--name', default=None, help='New display name')
    p.add_argument('--description', default=None)
    p.add_argument('--base-url', dest='base_url', default=None)
    p.add_argument('--deactivate', action='store_true', help='Mark inactive (hidden from grant checkboxes, existing grants untouched)')
    p.add_argument('--reactivate', action='store_true')

    # unregister-service
    p = sub.add_parser('unregister-service', help='Remove a service from the registry')
    p.add_argument('--slug', required=True)
    p.add_argument('--remove-grants', dest='remove_grants', action='store_true',
                    help="Also revoke every key's access to this service (default: leave existing grants as-is)")

    # list-services
    p = sub.add_parser('list-services', help='List registered federated services')
    p.add_argument('--active-only', dest='active_only', action='store_true')

    # migrate
    sub.add_parser('migrate', help='Import from ./users/*.cfg files')

    # link-origins
    p = sub.add_parser('link-origins', help="Show, add or remove a domain key's sign-up link origins")
    p.add_argument('--identifier', required=True, help='The domain key, e.g. getstudioapps.com')
    p.add_argument('--add', action='append', help='An origin to add, e.g. https://astro.getstudioapps.com')
    p.add_argument('--remove', action='append', help='An origin to remove')

    # email-delivery
    p = sub.add_parser('email-delivery', help="Allow or stop a domain key's app sending its accounts' emails")
    p.add_argument('--identifier', required=True, help='The domain key')
    g_ = p.add_mutually_exclusive_group()
    g_.add_argument('--allow', action='store_true')
    g_.add_argument('--deny', action='store_true')

    # set-home
    p = sub.add_parser('set-home', help='Set which domain key an account belongs to')
    p.add_argument('--identifier', required=True, help="The account's email")
    p.add_argument('--home', help='The domain key it belongs to')
    p.add_argument('--clear', action='store_true', help="It doesn't belong to any site")

    # verify
    p = sub.add_parser('verify', help='Test a plaintext key')
    p.add_argument('--key', help='The plaintext API key to test')

    args = parser.parse_args()

    commands = {
        'create':       cmd_create,
        'list':         cmd_list,
        'show':         cmd_show,
        'rotate':       cmd_rotate,
        'disable':      cmd_disable,
        'enable':       cmd_enable,
        'delete':       cmd_delete,
        'set-limits':   cmd_set_limits,
        'class-limits': cmd_class_limits,
        'set-output':   cmd_set_output,
        'grant-service':  cmd_grant_service,
        'revoke-service': cmd_revoke_service,
        'set-services':   cmd_set_services,
        'list-grants':    cmd_list_grants,
        'register-service':   cmd_register_service,
        'update-service':     cmd_update_service,
        'unregister-service': cmd_unregister_service,
        'list-services':      cmd_list_services,
        'link-origins':   cmd_link_origins,
        'email-delivery': cmd_email_delivery,
        'set-home':       cmd_set_home,
        'migrate':      cmd_migrate,
        'verify':       cmd_verify,
    }

    commands[args.command](args)


if __name__ == '__main__':
    main()
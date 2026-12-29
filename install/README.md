# Installing ephemeralREST

On a fresh Ubuntu or Debian server (1 GB of memory and 3 GB of disk are plenty):

```sh
curl -fsSL https://raw.githubusercontent.com/gmelh/ephemeralREST/main/install/install.sh | sudo bash
```

Before you run it, point an address at the server: in your domain's DNS settings add an
**A record** for, say, `api.example.com` with the server's IP address, and another for the
admin address if you want one (`admin.example.com`). The installer checks them, installs
Docker if needed, sets up the server's **shared Caddy** and starts ephemeralREST behind it,
downloads the Swiss Ephemeris files (all of them, about 120 MB) and the GeoNames cities list
(with the names of states, regions and countries), and tells you where to create
the administrator account.

Then open the address (the admin address, if you gave one). The first person to do so creates
the administrator account.

- The web app (accounts, keys) is at `https://api.example.com`.
- The API is at `https://api.example.com/api/v1` — and, for clients written before 1.0,
  at the root too (`https://api.example.com/calculate`).
- With an admin address, administration (keys, sites, email, settings) works **only** at
  `https://admin.example.com`; the main address answers everything else. Without one, it's on
  the main address, as before.

## Sharing the server with Studio apps

ephemeralREST doesn't hold ports 80 and 443 itself. The **shared Caddy**
([studio-edge](https://github.com/studioappsorg/studio-edge), the `studioapps` command) does,
for every app on the server: AstrologyStudio, MailStudio and the rest install beside
ephemeralREST, in any order, and each gets its own address and certificate. `studioapps sites`
lists them.

A Studio app on the same server can reach ephemeralREST without going out to the internet, at
`http://ephemeral-app:8080` (both are on the `studioapps` network).

An install that ran its own Caddy (before 1.0.0) is moved onto the
shared Caddy when you run the installer again: same folder, data and secret key, and its
certificate is carried over so Let's Encrypt isn't asked again. The old setup is kept in
`backups/before-shared-caddy-…`, and if anything fails part-way it's put back as it was.

## Day to day

| Command | What it does |
| --- | --- |
| `ephemeral status` | Is it running? |
| `ephemeral update` | Back up, get the latest version, restart. The database is updated automatically. |
| `ephemeral backup` | Back up the database to `backups/` (also runs daily; two weeks are kept) |
| `ephemeral restore FILE` | Put a backup back (asks first, and backs up the current data before replacing it) |
| `ephemeral logs` | Follow ephemeralREST's log |
| `ephemeral logs caddy` | Follow the shared Caddy's log (certificates, errors) |
| `ephemeral reset-password EMAIL` | Prints a link to set a new password — works even before email is set up |
| `ephemeral keys ...` | Manage keys from the command line (`ephemeral keys --help`) |
| `ephemeral fetch-ephemeris` | Download any Swiss Ephemeris files that are missing: all of them, about 120 MB, for 13201 BC – 17191 AD (`--minimal`: 1800–2399 only) |
| `ephemeral import-cities` | Download and import the cities list again, with the names of states, regions, counties and countries |
| `ephemeral restart` | Restart, picking up changes to `.env` |
| `ephemeral check-db` | Check the connection to the database (for MySQL, also its TLS) |

Copy the `backups` folder off the server now and then (or turn on your hosting
provider's snapshots): a backup on the same server doesn't help if the server is lost.
The ephemeris files and cities list aren't in backups — they can be downloaded again.

## What's where

```
/opt/ephemeral/   (/opt/studioapps/ephemeral for one first installed with 1.0.0 to 1.0.4)
  .env                  settings: the addresses, the secret key, and anything you add
  compose.yml           the ephemeralREST container (rewritten by the installer)
  compose.override.yml  your own additions, if any (never touched by the installer)
  ephemeral.caddy       its sites in the shared Caddy (rewritten by the installer)
  site-extra.caddy      extra lines for those sites, from --caddy-extra (kept)
  data/                 ephemeral.db, sweph/, cities/, logs/, federation/
  backups/              daily backups
/opt/studioapps/edge/        the shared Caddy (certificates, every app's site file)
```

An install in `/opt/studioapps/ephemeral` keeps working there. To move it to `/opt/ephemeral`, which
must not exist yet (its sites are down for a minute or so):

```sh
sudo docker compose --project-directory /opt/studioapps/ephemeral down
sudo mv /opt/studioapps/ephemeral /opt/ephemeral
curl -fsSL https://raw.githubusercontent.com/gmelh/ephemeralREST/main/install/install.sh | sudo bash
```

The last line updates the `ephemeral` command and the daily backup, and keeps your settings and data.

**Keep `SECRET_KEY` in `.env` safe and never change it.** Every stored API key is
encrypted with it; a backup is useless without it. The installer keeps it when re-run.

Any setting ephemeralREST understands can go in `.env` (see the examples at the end of the
file), followed by `ephemeral restart`. Email (SMTP) is set up in the web app, under Email.

## Using MySQL on this server

marketREST, searchREST and other services that check their API keys in ephemeralREST's database need it
to be MySQL. The installer can set MySQL up for you:

```sh
curl -fsSL https://raw.githubusercontent.com/gmelh/ephemeralREST/main/install/install.sh | sudo bash -s -- \
  --domain api.example.com --install-mysql
```

Or run it without options, and answer `local` when it asks about MySQL. It:

- installs Ubuntu's MySQL (Debian's MariaDB), or uses the one that's already here
- makes the database and a user with a random password, which it keeps in `.env`
- makes MySQL listen on 172.31.250.1, an address that only this server and its containers can reach. MySQL
  isn't open to the internet, whatever the firewall does
- includes the database in the daily backup, and in `ephemeral backup` and `ephemeral restore`.

Other services use the `MYSQL_` settings in `.env`. Give each its own MySQL user (marketREST's installer
makes one). To look around, run `sudo mysql`.

**Moving to a new server.** Copy a backup and the `SECRET_KEY=` line of the old `.env`. On the new server, put
that line in `/opt/ephemeral/.env`, run the installer with `--install-mysql`, then restore the backup:

```sh
sudo ephemeral restore /root/ephemeral-DATE.sql.gz
```

An install that uses SQLite isn't moved to MySQL unless you add `--switch-to-mysql`, and its data isn't copied.

## Using MySQL (Vultr Managed MySQL)

For a managed database, such as Vultr Managed MySQL:

1. **Create the database.** On the database's page in the Vultr console, under
   *Users & Databases*, add a database (`ephemeral`, say) and, if you like, a user of its own.
   ephemeralREST makes its tables the first time it starts; it doesn't create the database.
2. **Let the server in.** Under *Trusted Sources*, add the ephemeralREST server's IP address (or
   put both on the same VPC and use the database's private host). Until then the connection
   times out.
3. **Download the certificate.** *Download Signed Certificate* on the database's page gives you
   the CA certificate (`ca-certificate.crt`). Copy it to the server, for example with
   `scp ca-certificate.crt root@your-server:`. With it, ephemeralREST checks it's really talking
   to your database.
4. **Put the password in a file**, so it isn't on the command line where other users of the
   server could see it (or leave out `--mysql-password-file` to be asked for it):

   ```sh
   install -m 600 /dev/null /root/mysql-password && nano /root/mysql-password
   ```
5. **Install**, with the host, port and user from the database's *Connection Details*:

   ```sh
   curl -fsSL https://raw.githubusercontent.com/gmelh/ephemeralREST/main/install/install.sh | sudo bash -s -- \
     --domain api.example.com --admin-domain admin.example.com \
     --mysql-host vultr-prod-xxxx.vultrdb.com --mysql-port 16751 --mysql-user vultradmin \
     --mysql-password-file /root/mysql-password --mysql-database ephemeral \
     --mysql-ca /root/ca-certificate.crt
   ```

   Before ephemeralREST starts, the installer connects once and checks the account can make
   tables. If anything's wrong (the password, the trusted sources, the certificate), it stops,
   says which, and starts nothing:

   ```
   ✓ Connected to MySQL 8.0.x at vultradmin@vultr-prod-xxxx.vultrdb.com:16751/ephemeral
   ✓ TLS TLS_AES_256_GCM_SHA384 (certificate checked against MYSQL_SSL_CA)
   ✓ This account can create tables
   ```

   You can delete `/root/mysql-password` afterwards: the password is kept in `.env`.

The settings go in `.env` (`DB_TYPE=mysql`, `MYSQL_HOST`, …, `MYSQL_SSL_CA=/data/mysql-ca.pem`,
`MYSQL_SSL_MODE=VERIFY_CA`), and running the installer again keeps them. To change one, run it
again with the new `--mysql-...` option, so it's checked before it's used.

- **TLS.** With `--mysql-ca`, the connection is encrypted and the server's certificate must be
  signed by that CA (`VERIFY_CA`). `--mysql-ssl-mode VERIFY_IDENTITY` also checks the certificate
  names the host. Without a CA, it's `REQUIRED`: encrypted, but not checked. ephemeralREST
  refuses to start, rather than run unencrypted, if the server doesn't offer TLS.
- **Backups.** Vultr backs managed databases up automatically (with point-in-time recovery on
  every plan but Hobbyist), so `ephemeral backup` has nothing to do for a managed database, and says so. For a copy of your own, use `mysqldump` (see
  [MIGRATING.md](../DOCS/MIGRATING.md)).
- **An existing SQLite install** isn't moved to MySQL just because you give `--mysql-host`:
  the data (accounts, keys, settings) isn't copied, so the installer stops and explains. Add
  `--switch-to-mysql` to start afresh on MySQL anyway; the SQLite file is kept in `data/`.
- Every ephemeralREST table has a primary key and uses InnoDB, as Vultr requires.

## Options

```sh
curl -fsSL .../install.sh | sudo bash -s -- --domain astro.example.com --email you@example.com --yes
```

`--domain`, `--admin-domain` (administration only at this address), `--email` (for
certificate notices), `--google-key` (look places up with Google Maps instead of offline),
`--dir`, `--image`, `--caddy-extra FILE` (extra lines for its sites, such as a `tls` block),
`--edge-script FILE` (a local copy of the shared Caddy's script; it's still checked against its
SHA-256), `--install-mysql`, `--mysql-host`, `--mysql-port`, `--mysql-user`, `--mysql-password-file`,
`--mysql-database`, `--mysql-ca`, `--mysql-ssl-mode` and `--switch-to-mysql` (see above),
`--no-data` (don't download the ephemeris files or cities list), `--yes` (no
questions), `--skip-dns-check`, `--dry-run` (write the files only). Running the installer again
keeps your data and settings. To add or change the admin address later, run it again with
`--admin-domain`.

Old addresses can keep working: put them in `.env` as `EXTRA_DOMAINS=old.example.com …` and run
the installer again.

## Joining other services (federation)

Other containers on the same server — marketREST, say — can reach ephemeralREST at
`http://app:8080` once they share its network. Put that in `compose.override.yml`, which the
installer never replaces, for example (create the network once with
`docker network create ephemeral-network` if nothing else has):

```yaml
services:
  app:
    networks: [default, federation]
networks:
  federation:
    name: ephemeral-network
    external: true
```

To use MySQL instead of SQLite, see [Using MySQL on this server](#using-mysql-on-this-server). See
[`../deploy/two-service/`](../deploy/two-service/) for the older two-container setup.

## For maintainers

### Releasing

```sh
# 1. Set the version in version.py and web/package.json
git commit -am "Version 1.0.2" && git push
# 2. Tag it; pushing the tag starts .github/workflows/release.yml
git tag -a v1.0.2 -m "ephemeralREST 1.0.2"
git push origin v1.0.2
```

The release workflow runs the checks (`ci.yml`), builds the image for amd64 and arm64,
pushes it to `ghcr.io/gmelh/ephemeralrest` (tags `1.0.0`, `1.0`, `1`, `latest`), then creates a
GitHub release with `install.sh` and its SHA-256 checksum attached. The first time, make the
package public: GitHub → Packages → ephemeralrest → Package settings → Change visibility.

The installer runs `:1`, so a future 2.0 never arrives through `ephemeral update` by surprise.
Existing installs keep the image named in their `/opt/ephemeral/.env`.

A shorter install address (like MailStudio's `get.mailstudio.email`) can serve
`install/install.sh` the same way — see MailStudio's `install/hosting/` for the `.htaccess`
files.

### Testing the installer on a real server

`install/server-test.sh` runs the real installer against a real Docker and the shared Caddy: a
fresh install with an admin address, running it again, another app on the same Caddy in either
order, moving an install that ran its own Caddy (with the same certificate, and putting it back
when that fails), and something else on port 80. It takes over ports 80 and 443, `/opt/studioapps`,
`/opt/ephemeral` and `/etc/hosts` entries, so run it only on a throwaway VM:

```sh
sudo install/server-test.sh --edge-script ../studio-edge/edge.sh --i-understand
```

Certificates come from Caddy's local authority, so no real domain is needed.

### The shared Caddy's version

The installer pins `EDGE_VERSION` and `EDGE_SHA256` (the shared Caddy's script it was tested
with, from `https://getstudioapps.com/edge/`). Change both when moving to a newer studio-edge.

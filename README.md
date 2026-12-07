# ILRI Event Voucher (Odoo 18)

Replaces the Events **Full Page Ticket** PDF (`event.action_report_event_registration_full_page_ticket`)
with the ILRI Staff Party ticket: admission QR stub plus tear-off MEAL and DRINKS vouchers.
The report action is kept, so **Print > Full Page Ticket** and the registration confirmation
email attachment use the new design automatically.

- [Deployment](#deployment) · [Required settings](#required-settings) · [Checklist](#post-deployment-checklist)
  · [Troubleshooting](#troubleshooting) · [Cheatsheet](#cheatsheet)
- Features: [Redemption](#redemption) · [Voucher settings](#voucher-settings-event-form--vouchers-tab)
  · [Complimentary vouchers](#complimentary-vouchers)

## Deployment

### Production at a glance

| What | Value |
|---|---|
| Public URL | `https://staff-party.ilri.org` |
| OS | Ubuntu 22.04 |
| Reverse proxy | Caddy (TLS) → Odoo on `127.0.0.1:8069` |
| Odoo | 18.0 Community, `/home/odoo/odoo-18-community` |
| Python venv | `/home/odoo/venv/odoo18` (Python 3.10) |
| Config file | `/home/odoo/conf/18.enterprise.conf` (check: `systemctl cat odoo \| grep ExecStart`) |
| Custom addons | `/home/odoo/custom-addons` |
| Database | `party` |
| Service | `systemd` unit `odoo`, `workers = 0` |
| Repository | `git@github.com:gideonkosgei/party-vouchers.git` |

> **The folder must be named `ilri_event_voucher`.** Odoo uses the folder name as the module
> name, and the code imports `odoo.addons.ilri_event_voucher`. Cloning the repository with its
> default name (`party-vouchers`) fails with
> `ModuleNotFoundError: No module named 'odoo.addons.ilri_event_voucher'`.

### Requirements

- Odoo 18 with `event`, `mail` and `website_event` (the Website app is installed with it).
- Python packages in the Odoo venv: `openpyxl` (attendee import), `libsass` (the ticket stylesheet),
  `rl-renderPM` (QR images). Odoo's own requirements cover the rest.
- wkhtmltopdf **0.12.6.1 (with patched qt)**, the official build, not Ubuntu's `wkhtmltopdf` package:
  ```bash
  wget https://github.com/wkhtmltopdf/packaging/releases/download/0.12.6.1-2/wkhtmltox_0.12.6.1-2.jammy_amd64.deb
  sudo apt install -y ./wkhtmltox_0.12.6.1-2.jammy_amd64.deb
  wkhtmltopdf --version        # must say "(with patched qt)"
  ```
- **Do not install `odoo-event-custom-extensions` in the same database.** It replaces the same
  Full Page Ticket and creates a second, unrelated voucher for every registration.

### First installation

```bash
# 1. Back up
sudo -u postgres pg_dump -Fc party > ~/party_$(date +%F_%H%M).dump

# 2. Get the code, under the right folder name
cd /home/odoo/custom-addons
sudo -u odoo git clone git@github.com:gideonkosgei/party-vouchers.git ilri_event_voucher

# 3. Python packages
sudo -u odoo /home/odoo/venv/odoo18/bin/pip install openpyxl libsass rl-renderPM

# 4. Install
sudo systemctl stop odoo
sudo -u odoo /home/odoo/venv/odoo18/bin/python /home/odoo/odoo-18-community/odoo-bin \
     -c /home/odoo/conf/18.enterprise.conf -d party -i ilri_event_voucher --stop-after-init
sudo systemctl start odoo
```

Then apply the [required settings](#required-settings) and run the [checklist](#post-deployment-checklist).

### Updating to a new version

```bash
sudo -u postgres pg_dump -Fc party > ~/party_$(date +%F_%H%M).dump
cd /home/odoo/custom-addons/ilri_event_voucher && sudo -u odoo git pull
sudo systemctl stop odoo
sudo -u odoo /home/odoo/venv/odoo18/bin/python /home/odoo/odoo-18-community/odoo-bin \
     -c /home/odoo/conf/18.enterprise.conf -d party -u ilri_event_voucher --stop-after-init
sudo systemctl start odoo
```

Read the output of the `-u` run: errors there mean the upgrade did not apply. Version migrations
in `migrations/` run automatically when the manifest version goes up. Reload the browser with
**Ctrl+Shift+R** afterwards.

## Required settings

Each of these caused a production incident when missing.

### Odoo config file (`[options]`)

```ini
dbfilter = ^party$     ; phones and scanners are not logged in: without it /v/... and /voucher/scan/... return 404
db_name = party
proxy_mode = True      ; behind Caddy: trust X-Forwarded-* so links and redirects use https
list_db = False        ; hide the database manager from the public (take backups with pg_dump)
```

Restart Odoo after changing the file.

### System parameters (Settings → Technical → System Parameters)

| Key | Value | Why |
|---|---|---|
| `web.base.url` | `https://staff-party.ilri.org` | QR codes, scanner links and emails are built from it. Must be the public **HTTPS** address. |
| `web.base.url.freeze` | `True` | Stops Odoo rewriting `web.base.url` when an admin logs in from another address. |
| `report.url` | `http://127.0.0.1:8069` | wkhtmltopdf downloads the ticket stylesheet and logo from here, straight from Odoo instead of through Caddy. |

From the shell:

```bash
sudo -u postgres psql party -c "UPDATE ir_config_parameter SET value='https://staff-party.ilri.org' WHERE key='web.base.url';"
for kv in "web.base.url.freeze|True" "report.url|http://127.0.0.1:8069"; do
  sudo -u postgres psql party -c "INSERT INTO ir_config_parameter (key, value, create_date, write_date)
    VALUES ('${kv%%|*}', '${kv#*|}', now(), now()) ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value;"
done
sudo systemctl restart odoo
```

The event's Vouchers configuration page also warns when `web.base.url` is internal or not HTTPS.

### Caddy (`/etc/caddy/Caddyfile`)

Send **every** path to Odoo. A path filter such as `reverse_proxy /web/* ...` makes the QR and
scanner pages return 404.

```caddyfile
staff-party.ilri.org {
    encode gzip
    reverse_proxy 127.0.0.1:8069
}
```

If Odoo ever runs with `workers > 0`, also send `/websocket*` to the gevent port (`8072`).
Apply with `sudo caddy validate --config /etc/caddy/Caddyfile && sudo systemctl reload caddy`.

## Post-deployment checklist

Do these after every installation or update, in a **private browser window** where you are not
logged in, unless the step says otherwise.

- [ ] `systemctl status odoo postgresql caddy` shows all three running.
- [ ] Apps → *ILRI Event Voucher* shows **Installed** (logged in).
- [ ] The backend has the ILRI theme (logged in, after Ctrl+Shift+R).
- [ ] `https://staff-party.ilri.org/v/K7f3Qx9a` opens a page saying the code is not a ticket or
      voucher. A **404** means `dbfilter` or Caddy is wrong.
- [ ] The event's scanner link (copy it from the event in production, e.g.
      `/voucher/scan/staff-party-<id>`) opens the PIN screen. The link is the event's name plus its
      database ID, so it changes when the event is renamed and differs between databases.
- [ ] Print one ticket and one complimentary voucher (logged in). Both have the colours, fonts
      and logo. A plain black-and-white page means wkhtmltopdf did not get the stylesheet: check
      `web.base.url` and `report.url`.
- [ ] Scan a printed QR with a phone that is not logged in: it opens the voucher status page.
- [ ] A test registration email arrives with the ticket attached.

## Troubleshooting

| Symptom | Cause | Fix |
|---|---|---|
| Install fails: `No module named 'odoo.addons.ilri_event_voucher'` | Folder is not named `ilri_event_voucher` | Rename the folder; reset the stuck install (see [Cheatsheet](#cheatsheet)); install again |
| `/v/...` or `/voucher/scan/...` is 404 on phones but works when logged in | Odoo does not know which database to use | `dbfilter = ^party$` in the config file, restart |
| `/v/...` is 404 even when logged in | Module not installed, or Caddy does not forward the path | Check the module state; remove path filters from the Caddyfile |
| `/voucher/scan/<slug>` is 404, `/v/...` works | Wrong scanner link | Copy the link from the event in production |
| Tickets print without styles or logo; the log shows no `GET /web/assets/...report_assets_common` while printing | wkhtmltopdf is sent to an `http://` address and does not follow Caddy's redirect to HTTPS | `web.base.url` = `https://...`, `report.url` = `http://127.0.0.1:8069` |
| `PdfReadError: Cannot read an empty file` | wkhtmltopdf produced no PDF | Same fix as the row above; check `wkhtmltopdf --version`; look for `wkhtml` lines in the log |
| Every request fails with `connection to server on socket "/var/run/postgresql/.s.PGSQL.5432" failed` | PostgreSQL is down (an `apt upgrade` restarts it) | `sudo systemctl start postgresql`, then `sudo systemctl restart odoo` |
| Old look after an update | Cached CSS/JS bundles | Clear the asset cache (see [Cheatsheet](#cheatsheet)) and hard-reload |
| `Missing license key in manifest for 'odoo-event-custom-extensions'` in the log | The old extension's folder is still in the addons path | Move it out of `/home/odoo/custom-addons` (uninstall it first if it is installed) |
| Requests for `/.git/config`, `/.env` in the log | Internet bots scanning | Harmless while they return 404 |

## Cheatsheet

```bash
# Service and logs
sudo systemctl restart odoo
sudo journalctl -u odoo -f                                    # follow the log
sudo journalctl -u odoo --since "5 minutes ago" --no-pager | grep -iE "error|warning|wkhtml|report"

# Module state
sudo -u postgres psql party -c "SELECT name, state FROM ir_module_module WHERE name LIKE '%voucher%' OR name LIKE '%event-custom%';"

# Reset an install that crashed half-way (module stuck in 'to install')
sudo -u postgres psql party -c "UPDATE ir_module_module SET state='uninstalled' WHERE name='<module>' AND state IN ('to install','to upgrade');"

# Current URLs
sudo -u postgres psql party -c "SELECT key, value FROM ir_config_parameter WHERE key IN ('web.base.url','web.base.url.freeze','report.url');"

# Clear cached CSS/JS bundles (Odoo rebuilds them on the next page load)
sudo -u postgres psql party -c "DELETE FROM ir_attachment WHERE url LIKE '/web/assets/%';"
sudo systemctl restart odoo

# Is Odoo serving the module's pages? 200 expected, even for an unknown code
curl -s -o /dev/null -w "%{http_code}\n" http://127.0.0.1:8069/v/K7f3Qx9a
curl -s -o /dev/null -w "%{http_code}\n" https://staff-party.ilri.org/v/K7f3Qx9a

# wkhtmltopdf
which -a wkhtmltopdf && wkhtmltopdf --version
wkhtmltopdf http://127.0.0.1:8069/web/login /tmp/test.pdf

# Odoo shell on production
sudo -u odoo /home/odoo/venv/odoo18/bin/python /home/odoo/odoo-18-community/odoo-bin shell \
     -c /home/odoo/conf/18.enterprise.conf -d party --no-http

# Run the module's tests (on a throwaway database, never on party)
odoo-bin -c <conf> -d test_ilri -i ilri_event_voucher --test-tags /ilri_event_voucher --stop-after-init
```

### Backups

```bash
sudo -u postgres pg_dump -Fc party > ~/party_$(date +%F_%H%M).dump      # back up
sudo -u postgres pg_restore -d <new_db> --no-owner ~/party_<stamp>.dump  # restore into an empty database
```

`list_db = False` hides Odoo's database manager, so backups are taken with `pg_dump`. Also copy
the filestore (`~odoo/.local/share/Odoo/filestore/party`): it holds attachments such as event logos.

### Server maintenance

- `sudo apt update && sudo apt upgrade` restarts PostgreSQL: do it outside event hours and
  restart Odoo afterwards.
- Do not upgrade Ubuntu in place (22.04 → 24.04/26.04) on the live server. It removes Python 3.10,
  which the Odoo venv runs on, and moves PostgreSQL to a new major version. Build a new server,
  restore a backup there, test, then switch DNS.

## Redemption
- Voucher QR codes encode `<registration barcode>-MEAL` / `-DRINKS`.
- **Events > Redeem Vouchers** (`/ilri_voucher/redeem`, registration desk group) accepts a
  scanned code (USB/Bluetooth scanner, or phone camera where the browser supports `BarcodeDetector`;
  camera needs HTTPS).
- Flags `meal_redeemed` / `drinks_redeemed` + timestamps on the attendee; filters "Meal Redeemed" /
  "Drinks Redeemed"; columns in list, badges in kanban.

## PDF notes
- Needs wkhtmltopdf 0.12.6 (patched qt). Layout uses tables + absolute positioning only.
- QR codes are generated by Odoo's barcode engine (reportlab) and embedded in the page, so
  printing hundreds of tickets does not make wkhtmltopdf fetch images over HTTP. Needs a reportlab
  PNG backend (`pip install rl-renderPM` in a pip venv).
- Fonts: Anton and DM Sans (SIL Open Font License, see `static/src/fonts/OFL-*.txt`).

## Uninstall
The module sets the report action's paper format; after uninstalling, reset it to
"Custom Paperformat for the Event Full Page Ticket report".

## Voucher settings (event form → Vouchers tab)

- **Vouchers**: separate meal and drinks vouchers, or one combined voucher (`<barcode>-ALL`).
  A combined voucher is redeemed per scanner *station* (Food table / Bar) chosen on the redeem page;
  with no station set, the page asks "Redeem meal / Redeem drink".
- **Drinks vouchers** (separate only): one voucher scanned once per drink (`-DRINKS`), or one voucher
  per drink (`-D1`, `-D2`, …, each works once; at most 8 so the page fits on A4).
- **Allowances**: meals per attendee, a default drinks allowance, and a *drinks per beverage* table matched
  against each attendee's beverage preference (case-insensitive, "Juice" matches "Juice/Soda").
- Every scan attempt is logged, valid or rejected with its reason (Events → Vouchers → Voucher Scans,
  with list, pivot and graph views). Scans are read-only; only a system administrator can delete one,
  which gives the voucher back. Per-person status is under Events → Vouchers → Redemptions by Attendee.

## Scanning (18.0.2)

- `ilri.voucher.redemption.redeem(code, voucher_type=None, station_id=None)` is the single entry point,
  called over JSON-RPC by the scanner page (`/ilri_voucher/redeem`). It returns
  `{state, attendee, voucher_type, used, allowance, remaining, message, reason, ...}`.
- Reasons: already_redeemed, invalid_code, wrong_event, allowance_exhausted, not_checked_in
  (when the event's *Check-in Required* is set), cancelled, wrong_station.
- Stations (Events → Configuration → Scanning Stations): Gate, Bar, Food, Roaming; an optional staff list.
  The station a user picks is remembered on the user. Scans on Odoo's own check-in desk are logged too.
- Desk staff see their own scans; event managers see all.

## Complimentary vouchers

Dashboard → *Comp vouchers* (event managers only): named guests, an unnamed batch ("Band #1..N") or extra
meals/drinks for an existing attendee. *Generate & print* returns the ticket PDF (with a COMP badge);
*Generate & email* sends the PDFs to one address or to each guest. Batches are listed under
Events → Vouchers → Comp Batches; comps count in every total and have a *Complimentary* filter.

## Field names

The scan log keeps its earlier field names: `kind` (voucher type), `user_id` (scanned by),
`redeemed_at` (scan time). Meals/drinks used are `meal_count` / `drinks_count`; meal and drink
preferences are the free-text `dietary_preference` / `beverage_preference` filled by the import.

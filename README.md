# ILRI Event Voucher (Odoo 18)

Replaces the Events **Full Page Ticket** PDF (`event.action_report_event_registration_full_page_ticket`)
with the ILRI Staff Party ticket: admission QR stub plus tear-off MEAL and DRINKS vouchers.
The report action is kept, so **Print > Full Page Ticket** and the registration confirmation
email attachment use the new design automatically.

- [Deployment](#deployment) · [Required settings](#required-settings) · [Checklist](#post-deployment-checklist)
  · [Troubleshooting](#troubleshooting) · [Cheatsheet](#cheatsheet)
- Features: [Redemption](#redemption) · [Scanning](#scanning) · [Voucher settings](#voucher-settings-event-form--vouchers-tab)
  · [Complimentary vouchers](#complimentary-vouchers) · [Website home page](#website-home-page-)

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
- Optional: `pillow-heif`, so iPhone HEIC photos can be uploaded (nominee and honoree photos,
  attendee photos). Without it, HEIC uploads are refused with a message; JPG, PNG and WEBP work.
- For the tests only: `websocket-client` (the browser tests of the big screen are skipped without it).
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
- [ ] `https://staff-party.ilri.org/v/K7f3Qx9a` opens a page saying the ticket link isn't
      valid. A **404** means `dbfilter` or Caddy is wrong.
- [ ] The event's scanner link (copy it from the event in production, e.g.
      `/voucher/scan/staff-party-<id>`) opens the PIN screen. The link is the event's name plus its
      database ID, so it changes when the event is renamed and differs between databases.
- [ ] Print one ticket and one complimentary voucher (logged in). Both have the colours, fonts
      and logo. A plain black-and-white page means wkhtmltopdf did not get the stylesheet: check
      `web.base.url` and `report.url`.
- [ ] Scan a printed QR with a phone that is not logged in: it opens the guest's ticket page (never the PIN keypad).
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
# (the big screen browser tests need websocket-client in the venv and Chrome)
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

### QR codes

- Every QR encodes a link: `https://<web.base.url>/v/<token>`. The token is 10 random letters and
  digits (`ilri.voucher.token`) and says nothing about the ticket: no barcode, no ticket number.
- Each token has a kind: `admit`, `meal`, `drinks`, `all` (meal + drinks). With the *One QR*
  layout, the admission QR serves entry, meal and drinks, and the scanner's station decides which.
- A **5-digit manual code** is printed under each QR. Staff type it when a QR will not scan.
  On the one-QR ticket it is also printed as a **Code 128 barcode** between the QR and the code, so a
  USB or Bluetooth scanner gun (keyboard wedge) reads it and types the same 5 digits: the scanner
  screens treat it exactly like the typed code.
- **Regenerate QR codes** on an attendee archives their tokens and creates new ones. The old codes
  stop working at once, for example after a ticket was forwarded.
- Old plain codes (`<registration barcode>`, `-MEAL`, `-DRINKS`, `-ALL`, `-D1`…) are still
  accepted by the in-app reader until the event's **Accept Old Codes Until** date (empty: always).
  Phone camera apps only understand the link QR codes.

### What a `/v/<token>` link opens

- **A phone with an active scanner session:** the scanner opens and redeems the code (or shows it
  and waits for **Redeem** when *Confirm Before Redeeming* is on).
- **A staff device whose session is locked or expired:** the PIN keypad, then the redeem. A correct
  PIN sets a device marker cookie `ilri_scanner_device` (httpOnly, secure, SameSite=Lax, a random id
  stored hashed in `ilri.scanner.device` with the event; no PIN or name). It expires the day after
  the event, and is removed by **Sign out of this device** (station picker and lock screen), when the
  scanner is disabled, and when the event ends.
- **Anyone else (an attendee's own phone):** their ticket page: *Hi <first name>*, the event, date and
  venue, a **Vote now** card while categories are open (✓ Voted per category; *Check in at the gate to
  vote* when needed), and Entry / Meal / Drinks status. Never the PIN keypad. `?staff=1` is ignored.
  Views are counted on the token.
- **Unknown or revoked codes:** "This ticket link isn't valid. Use the link in your latest ticket
  email." (HTTP 200, not 404).
- Opening a link (GET) never redeems or votes: redeeming is a JSON POST from the scanner page.
- Requests are rate-limited per IP address (HTTP 429 when exceeded).

What redeeming records on the attendee: meals and drinks used (`meal_count`, `drinks_count`),
check-in, and the scan history. Filters and columns in the attendee views show them.

## PDF notes
- Needs wkhtmltopdf 0.12.6 (patched qt). Layout uses tables + absolute positioning only.
- QR codes are generated by Odoo's barcode engine (reportlab) and embedded in the page, so
  printing hundreds of tickets does not make wkhtmltopdf fetch images over HTTP. Needs a reportlab
  PNG backend (`pip install rl-renderPM` in a pip venv).
- Fonts: Anton, DM Sans, Cormorant Garamond, Inter and Fira Mono, bundled as TTF (SIL Open Font
  License, see `static/src/fonts/OFL-*.txt`). The Cormorant files use lining numerals.

### The one-QR ticket (A4, maroon design)

- One A4 page, ivory (`#F6F1E8`), 12 mm margins: a 186 × 194 mm ticket, the *Your ticket includes*
  strip under it, and the footer (institute name, ticket code).
- **Left panel** (108 mm, maroon `#5C1712`, thin gold inner frame): the white ILRI | CGIAR logo (or the
  event's *Ticket Logo*), *ILRI END-OF-YEAR CELEBRATION*, *Staff / Party* with the year of the event
  date in gold italics, the tagline, then DATE (`Fri, 11 Dec`), TIME (`12:00 PM`), VENUE and DRESS
  CODE. At the bottom: *ONE ILRI, MANY CULTURES!* and the registration number.
- **Venue** from the event address: name and city (street and city when it is the company's own
  address; the company name never prints). No address: no venue block.
- **Stub:** ADMIT ONE, the name (Cormorant Bold 23pt, 18pt above 22 characters, two lines at most),
  the 70 mm QR (`/v/<token>`, error correction M, `#211B18`) in a box with gold corners, a Code 128 of
  the 5-digit manual code (Odoo's barcode generator, no text, 55 × 13 mm), the code, *MANUAL CODE*.
  No STAFF / COMP pill. Scanner guns and the *Type code* field accept the manual code like a QR scan.
- **Includes strip:** 1 ENTRY, meals with the meal preference, drinks with the drink preference (or
  the locked choice); a missing preference prints *Ask at the counter*.
- **Printing:** *Print Tickets* opens at **6 per page** for one-QR events (1 per page for events with
  tear-off vouchers); 8 and 10 per page are there too. Complimentary tickets (*Generate & print* and
  a comp batch's *Print*) also print 6 per page on one-QR events. Emailed tickets stay one A4 page.
- At 10 per page the Code 128 bars are about
  0.25 mm wide: print at 600 dpi if scanner guns will read them.

## Uninstall
The module sets the report action's paper format; after uninstalling, reset it to
"Custom Paperformat for the Event Full Page Ticket report".

## Voucher settings (event form → Vouchers tab)

- **Vouchers**: separate meal and drinks vouchers, one combined meal + drinks voucher, or
  **one QR for entry, meal and drinks** (the "one QR" tickets; the default for new events). With a combined voucher or one QR,
  the scanner's *station* (Food / Bar) decides what is redeemed; with no station set, the scanner
  asks "Redeem meal / Redeem drink".
- **Drinks vouchers** (separate only): one voucher scanned once per drink (`-DRINKS`), or one voucher
  per drink (`-D1`, `-D2`, …, each works once; at most 8 so the page fits on A4).
- **Allowances**: meals per attendee, a default drinks allowance, and a *drinks per beverage* table matched
  against each attendee's beverage preference (case-insensitive, "Juice" matches "Juice/Soda").
- **Dessert** (Configuration › Vouchers & allowances, three option cards). The meal voucher keeps one QR;
  the mode says what it covers. Changing the mode is blocked once a meal has been served.
  - *No dessert*: the meal voucher covers the plate only.
  - *With the plate*: one scan serves plate and dessert together (one scan row, part `plate_and_dessert`).
  - *Scanned separately* (default): plate and dessert are each scanned once, never both in one scan. A
    food station's **Serves** (Plate / Dessert / Plate + dessert) decides which; a counter serving both
    asks **SERVE WHICH?** (Plate preselected) while both parts are left, and serves what is left
    otherwise. A scan with no station serves the plate. *Dessert opens at* (optional) holds desserts
    back until then (DESSERT NOT OPEN YET). A **Dessert table** station is added when this mode is on.
  - Registrations carry `plate_used(_at)` and `dessert_used(_at)`; scans carry `part`. The catering
    export plans desserts with a *Dessert buffer %* (default 10). The 18.0.5.5.0 upgrade sets every event
    to *Scanned separately*; already printed tickets keep working.
- Every scan attempt is logged, valid or rejected with its reason (Events → Vouchers → Voucher Scans,
  with list, pivot and graph views). Scans are read-only; only a system administrator can delete one,
  which gives the voucher back. Per-person status is under Events → Vouchers → Redemptions by Attendee.

## Scanning

### Two ways to scan

| | PIN scanner (venue staff) | Back-office scanner (Odoo users) |
|---|---|---|
| Where | `/voucher/scan/<event-slug>-<event id>`, public page, no Odoo login | Events → **Check-in desk** (`/odoo/ilri-checkin`) and **Redeem vouchers** (`/odoo/ilri-redeem`) |
| Who | Scanners set up on the event, each with a 4-digit PIN | Users in the *Registration Desk* group or above |
| Input | Phone camera, or a typed 5-digit manual code | Camera, USB/Bluetooth barcode scanner, or typed code |

Copy the PIN scanner link from **Events → Configuration → Scanner PINs → Scanner page** (*Copy link*). It is built from the event's
name and database ID, so it changes when the event is renamed and differs between databases. The
older `/ilri_voucher/redeem` page still works for desk users.

Phone cameras only work over HTTPS. Phones that are not logged in to Odoo need `dbfilter` set, or the
page returns 404 (see [Required settings](#required-settings)).

### PIN scanners

- Set up per event in **Events → Configuration → Scanner PINs**: **+ Add scanner**, optional stations, then
  **Set PIN / Reset PIN**. The new PIN is shown once. Only a hash of each PIN is stored. Weak PINs (`0000`, `1234`, years
  `1950`–`2039`, …) are refused, and PINs are unique within an event.
- Lockout: after **Wrong PIN Tries** (default 5) the scanner is locked for **PIN Lock** minutes
  (default 5). The screen locks after **Idle Lock** minutes (default 2) without a scan.
- Sessions last at most 12 hours. PINs expire the day after the event ends.
- The page opens 24 hours plus **Doors Open** minutes (default 60) before the event starts, and
  closes when PINs expire or the event is archived.

### Stations

**Events → Configuration → Stations & Staff** (**+ Add station**). Types: **Gate** checks guests in, **Bar** serves drinks,
**Food** serves the plate, the dessert or both (its *Serves* setting; both: it asks SERVE WHICH?), **Roaming** does
everything (a combined voucher there asks MEAL OR DRINK?). A station can belong to one event or to all of
them, and can have service hours (*Service From* / *Service Until*). A scanner assigned to
stations may only use those; a scanner without stations may use any station.

### Event settings that change scanning

Set in **Events → Configuration → Scanning rules** (and the event form).

| Setting | Default | Effect |
|---|---|---|
| Meals and Drinks Before Check-in | Allowed | *Check in at the bar or food counter* adds a "Check in & serve" button; *Refused* sends the guest to the gate |
| Only Serve During the Event | On | Refuses scans before doors open and after the event ends |
| Ignore Repeat Scans Within | 5 s | A second scan of the same code in this window shows "Just scanned" instead of serving again |
| Allow Undo For | 10 s | How long staff can undo a scan |
| Max Drinks per Scan | 0 | 0: staff are asked "Serve how many?" up to the whole allowance; 1: one drink per scan |
| Confirm Before Redeeming | Off | A staff phone opening a QR link waits for a tap on **Redeem** |
| Confirm the Last Meal or Drink | On | A scan that would use a guest's last meal or drink shows **CONFIRM LAST MEAL / DRINK** and records nothing until staff tap **Confirm & serve** (Cancel leaves it unused). Not asked again after a deliberate tap: a picked quantity, *Check in & serve*, *Redeem anyway* |
| Managers Can Redeem at the Wrong Station | On | Event managers can override a wrong-station or outside-hours refusal |
| Accept Tickets from Other Events | Off | Accept codes from a different event |
| Auto-return After a Success | 3 s | How long a success stays on screen |
| Sound and Vibration Cues | On | Beep and vibrate on each result |

At a guest's first drink, the scanner asks **Which drink?** (juice/soda, beer, wine). The answer
fixes the drinks allowance from the *Drinks per Beverage* table.

### Scan results and reasons

Every attempt is logged in **Events → Vouchers → Voucher Scans**, valid or not, with the station,
the scanner (PIN or Odoo user), the source (in-app camera, phone link, keyboard scanner, typed
code, back office) and the device clock. Scans are read-only; only a system administrator can
delete one, which gives the voucher back. Desk staff see their own scans; event managers see all.

Refusal reasons: `invalid_code`, `wrong_event`, `cancelled`, `already_redeemed`,
`allowance_exhausted`, `already_checked_in`, `not_eligible`, `not_checked_in`, `checkin_required`,
`wrong_station`, `duplicate_scan`, `outside_hours`.

### For developers

`ilri.voucher.redemption.redeem(code, voucher_type=None, station_id=None, event_id=None,
check_in=False, override_reason=None, device_time=None, source=None, beverage=None, quantity=None,
serve_more=False, confirm=False)` is the single entry point used by every scanner. It returns a dict with
`status`, `severity`, `title`, `message`, `attendee`, `allowance`, `history`, `last_redemption`,
`actions` and `redemption_id`, plus the older keys (`state`, `reason`, `used`, …). Questions
(`choose_drink`, `choose_quantity`, `confirm_last`) record nothing; answer `confirm_last` with
`confirm=True`. The PIN
scanner calls it through the JSON routes under `/voucher/scan/<slug>/` (`state`, `login`,
`station`, `redeem`, `peek`, `undo`, `lock`).

## Complimentary vouchers

Dashboard → *Comp vouchers* (event managers only): named guests, an unnamed batch ("Band #1..N") or extra
meals/drinks for an existing attendee. *Generate & print* returns the ticket PDF (with a COMP badge);
*Generate & email* sends the PDFs to one address or to each guest. Batches are listed under
Events → Vouchers → Comp Batches; comps count in every total and have a *Complimentary* filter.

## Website home page (`/`)

A single-screen landing page for the published event (`views/website_home.xml`, styles in
`static/src/website/home.scss`, scoped under `.o_ilri_home`). Screenshots: `docs/home-page/`.

- **Which event:** the next published event that has not ended, else the latest published one.
- **Headline:** the event's **Theme** (Events → Configuration → Event details), e.g.
  `One ILRI, | Many Cultures!`. The part after `|` is shown in maroon italics. Empty: the event name.
- **Date, time, venue:** from the event, in its time zone (`12:00 noon – 7:00 pm`); the venue is the
  event address's name and city.
- **Header and footer:** Odoo's own header, footer and "Powered by Odoo" are hidden on this page
  only (page properties). Other website pages are unchanged.
- **Page title and description:** set on the page record (`website.page`, Promote → Optimize SEO
  in the website editor). The record is `noupdate`, so edits made there survive upgrades.
- **Installing it** makes it the default website's page at `/`. An older home page of that website,
  e.g. one edited in the website builder, is kept at `/home-previous`. If **Website → Settings →
  Homepage URL** is set, Odoo serves that URL instead: clear it.
- **Other website pages** (Events, Contact us...) keep Odoo's header but get one ILRI footer line and
  the sand band instead of Odoo's sample footer, with no copyright bar or "Powered by Odoo".

## Roles and access

Three roles (Settings → Users → **Staff Party**, or Events → Configuration → **Roles & access**).
Each role includes the one above it. Screenshots: `docs/roles/`.

| Role | Who | Can do |
|---|---|---|
| **Service provider** | Caterers, bar, security | See the event dashboard only: figures, charts, latest scans. No buttons, no attendee lists, no settings |
| **Committee** | Organising committee | Run the event: attendees, generate and print vouchers (comps too), add scanners and PINs, stations, settings |
| **ICT** | ICT support | Everything the committee does, plus creating users and giving roles |

- **Everyone lands on the event dashboard** after signing in. Other home pages are replaced, on every
  upgrade, for new users and whenever a role changes.
- **Only the Events app** is in the menu (a service provider only sees *Dashboard*). ICT also keeps
  *Settings* (users). System administrators keep every app.
- **Creating users (ICT):** Configuration → Roles & access → name, work email, role → *Invite new
  user*. Odoo emails them a link to set their password (needs outgoing mail). Settings → Users
  works too.
- **Changing roles (ICT):** *Give a role to…*, or ✕ to take it away. Nobody changes their own role.
  Committee members see the list but cannot change it.
- **Scanners do not need a user**: committee members give them a 4-digit PIN (Stations & staff).
- **On upgrade**, users without a role get one: system administrators ICT, event managers Committee.
  Users with only an older event role (viewer, registration desk, event user) are listed under
  *Older roles* until ICT gives them one of the three.

## Raffles and voting

Events → **Raffles & voting** (`/odoo/raffles-voting`). Committee and ICT run everything; other
event users see the page read-only; scanners have no access. Screenshots: `docs/raffles-voting/`.

### Raffles

- **A raffle** has a name, one or more prizes (drawn in order) and a **pool**: *All checked-in
  attendees*, *Selected attendees* (picker) or *By filter* (a domain on attendees). Options: *Must be
  checked in*, *Exclude earlier winners* (of any raffle of the event), *Include comps*. The editor
  shows the pool size as you change it.
- **States:** Draft → Ready (*Mark ready*) → Live (first draw) → Done (every prize drawn).
- **Draw next winner** picks the winner of the next prize **on the server** (`secrets.SystemRandom`), from
  the pool as it is at that moment. A prize can never get two winners, even when two people click at
  once (row lock and a unique index).
- **Redraw (absent)** (winner not present): the winner is marked *absent* and stays in the log, and a new
  winner is drawn for the same prize. Absent winners are not drawn again for that raffle.
- **Reset**: type the raffle's name. Every draw becomes *void* (kept in the log) and everyone is back
  in the pool. Draws are never deleted, except by *Delete event data*.
- The card's chip shows `prize · winner · present ✓` when the winner is checked in.

### Voting

- **A category** (e.g. *Best dressed*) has a name, a description, and who sees the results: *Big
  screen only* or *Attendees too, once presented*. Saving a new category opens **Add nominees**.
- **Add nominees** (the dashed *+ Add nominees* chip on the card):
  - *Pick attendees*: search by name, email or ticket number (`0318` or the printed code); a solid
    avatar means checked in, an outline one not yet.
  - **+ Photo** next to each picked nominee (and on each nominee chip later): upload or take a
    photo (JPG, PNG, WEBP or HEIC, up to 10 MB), then drag to place the face and zoom; the circle
    and the portrait previews show what the screen will show. *Use photo* / *Remove photo*. The
    photo is shrunk to 1200 px and its metadata (EXIF, GPS) removed. Managers only.
  - *Open to everyone*: voters search any attendee; optionally the top N (default 5) by votes are
    presented as finalists.
  - *Import list*: paste ticket numbers or emails, one per line; *Check the list* shows what matched
    and what did not before anything is added.
  - Options: *Nominees must be checked in* (default on), *Allow voting for yourself* (off), *Show
    nominee photos*. An uploaded photo always shows. Without one, and with this option on, the
    screen uses the attendee's photo marked *Profile photo* in the approval queue, then the contact
    picture; otherwise initials on sand.
  - **Nominees** (Big screen content → Nominees) lists every nominee: the display order, a blurb
    (up to 200 characters, shown in the spotlight) and the photo with its crop.
  - Nominees show as chips (✕ removes one). After the first vote the nominees and the mode are
    **locked** (*Nominees locked*); the display options can still change.
- **Lifecycle** (the bar on each card): Set up → Open → Closed → Presented.
  - *Set up*: **Open voting** (needs 2 nominees, else *Add at least 2 nominees*), **Schedule**
    (opens at / closes at, event time zone), **Edit**.
  - *Open*: **Close voting now**, **Show live results on screen**, **+5 min** (when it has a closing
    time); the card shows *Votes n of eligible* and *Closes 20:30 (auto)*.
  - *Closed*: **Present winner** (opens the presenter at this category), **See results (private)**
    (managers only), **Reopen** (asks first; the votes cast stay).
  - *Presented*: **Present again**, **Export results**.
  - A cron runs every minute and opens/closes categories on schedule (the schedule also applies at
    once on every page, before the cron stores it). Phones check every 5 seconds and switch to
    *Voting closed* by themselves.
  - Cards never show the leader or percentages before the winner is presented.
- **How guests vote:** the QR on their ticket opens `/v/<token>`, which shows a **Vote now** card while
  a category is open (any of the guest's vouchers leads to their admission ticket's vote). It opens `/vote/<token>`:
  one screen per category, pick a nominee, *Vote for …*. One vote per category per ticket, final
  once sent. A scheduled category shows *Voting opens …*.
- **Event settings** (top of the Voting tab): *Must be checked in to vote* (default on) and *Comps
  can vote* (default on).
- **Checked on every vote, on the server:** valid admission token, confirmed attendee, checked in
  (if required), category open and inside its times, nominee allowed, no self vote, not voted yet.
  Every attempt, accepted or not, is logged (`event.vote.log`). Limits: 10 attempts a minute per
  ticket, 120 per IP address.
- Results: ties share a rank.

### Show menu (Events › Show)

- **Presenter**, **Big screen**, **Approvals (n)** (the photos, notes and cultures waiting for
  approval; the count refreshes every 30 s) and **Big screen content** (programme, greetings,
  milestones, spotlights, long service awards and tiers, honoree import, prizes, polls, nominees,
  big screen settings).
- They open the **current event**: the one the dashboard (or Raffles & voting) last showed you.
  If you have none yet and there are several upcoming or ongoing events, *Which event?* asks first.
- Who sees what: event managers everything; event users only *Big screen* (open and copy the
  link); desk staff, service providers and PIN scanners nothing.
- The same entry points elsewhere: the dashboard's *On the day* group (**Presenter**, **Big
  screen**), the event form's action row, the Raffles & voting header (**Open presenter**, **Open
  big screen**), **Present** on every raffle and vote card (the presenter opens at that item), and
  **Present awards** on the long service awards list.
- **The big screen launcher** (a dialog): the display link with **Copy link**, **Open on this
  computer** (a new tab that asks for full screen; click once or press F11 if it doesn't), a QR of
  the link for the venue PC or a smart TV browser, **Connected displays: n** with each display's last
  seen time, and for managers **Open presenter**, **Open on my phone** (a QR of the presenter: sign
  in as an event manager on the phone) and **Regenerate link** (the old link stops at once).

### Presenter (`/event/<slug>/present`)

- Opens from Show › Presenter or any *Present* button, on a laptop or a phone. Event managers only.
  `?kind=vote|raffle&id=…` (or `?kind=service&id=0`) opens it with that item's segment previewed.
- The page answers two questions: **what is on the big screen now** (a live preview with a *● LIVE*
  badge) and **what happens when I press Next** (a dashed thumbnail of the next step and one big
  button that names it: *Next: Meet the nominees ▶*, with what else it does underneath: *voting
  stays open*, *this closes voting*, *draws the winner now*, *ends this segment*).
- **The rundown** (left; Show › Rundown in the back office): the evening as segments, each with a
  time, a title, a one-line summary (*Step 1 of 8 · Voting begins*, *4 prizes*, *4 tiers · 31
  honourees*) and its presenter's initials. Done segments are struck through, the live one is black
  with a dot per step. Types: scene loop (scenes and seconds), title card / announcement / custom
  (a title and a line), voting (a category), raffle, long service awards, winners (every presented
  category's results).
  - Made the first time the presenter opens, from the programme, the vote categories, the raffles
    and the long service awards in time order, with a *Welcome loop* between them. Change it at will:
    **+ Add segment**, **Edit**, drag to reorder, notes; Show › Rundown has the same in a list.
  - Click a segment to preview its steps; the big screen changes only after **Go to this segment**
    (tap twice).
- **Next** does exactly one step: voting — *Voting begins* (opens voting) → *Close voting* → Meet the
  nominees → Nominee spotlight → 3rd → 2nd → Reveal winner → Full results (the reveal steps that
  apply); raffle — per prize: title → draw → winner; long service — see [below](#long-service-awards).
  Next during an animation or the nominee spotlight first finishes it or moves to the next nominee.
  At the end of a segment Next starts the next one. Tap a step of the live segment to jump there
  (like Back, never a side effect).
  - **Steps with a side effect confirm in the button**: *Tap again to draw* for 3 seconds (opening or
    closing voting, drawing, revealing the winner, going to a segment).
  - **◀ Back** and **Restart step** never repeat a side effect (no second draw, voting stays closed).
    **Skip segment** marks it skipped; Next starts the following one.
  - **Undo last step** for 10 seconds after a step without a side effect.
  - Keys (and presentation clickers): → PageDown Space = Next, ← PageUp = Back, **B** = Blank,
    **F** = Freeze.
- **Notes for the MC** under the buttons: the segment's notes, editable by every manager.
- Right: **Quick actions** — *Blank* (logo only), *Announce* (a title and a line), *Photo loop*
  (photos, collage, thanks), *Freeze* (the rotation holds; Next waits until *Unfreeze*). After any of
  them **Back to where we were** puts the screen back exactly as it was. The **context card** of the
  live segment: *Voting closes in* with **+5 min** and **Close now**; *Prize n of N* with **Redraw
  (absent)**; the honouree on screen with **Mark absent**. *n items waiting · Review* opens the
  approvals in a side drawer. **In the presenter**: everyone with the page open, their device, and
  *Driving* / *Following*. *More controls* keeps the scene tiles, the rotation, Calm mode and polls.
- **Several presenters, one driver.** Every open page (each tab, each device) is a session; exactly
  one drives, stored on the server. The others follow: the same preview and *Coming up*, a dashed
  notice (*<Name> is presenting. You'll see every change live. Your segment: <title · time>.*) and
  every control disabled. The server refuses any command that doesn't come from the driving
  session, even from the same person on another device. Control changes hands by:
  - **Hand over ▾** (driver): pick a follower; they get *<Name> wants to hand over to you · Accept*.
  - **Ask to present** (follower): the driver gets *Allow* / *Not now*.
  - **Hand over to <owner> for <segment>** (driver): when the coming segment has a presenter who
    has the page open.
  - **Take over now** (follower, emergency, after a confirmation): at once; the previous driver is
    told who took over.
  - When the driver's page stops responding for 20 seconds the others see *Presenter disconnected ·
    Take over*. Nobody takes over silently (after ten minutes the next page to open drives).
  - Every handover and takeover is in Show › Presenter log.
- On a phone (up to 767px wide): the preview, the big Next button, Back + Blank, notes folded, and
  the rundown in a bottom sheet (*Rundown ▴*). No sideways scrolling; buttons are at least 48px.
- The server stores what the screen shows (segment, item and step); the preview and the big screen
  render that same state and follow within 1–2 seconds.
- **The screen never receives unrevealed results:** each step sends only what it shows (no winner,
  votes or percentages before *Reveal winner*; live standings only while voting is open).

### Big screen

- **Show › Big screen** (the launcher) opens `/event/<slug>/screen?key=…` (`token=` works too) in a
  new tab: put that tab full screen on the projector. It needs no sign-in; the key is the access.
  **Regenerate link** (or *New link* on Raffles & voting) makes a new key, and a screen on the old
  link stops updating.
- Until a presenter opens for the first time it shows *Waiting for the presenter…* with the date
  and venue.
- **What it shows** is set by the presenter (or *Show on big screen* / *Show event details* on the
  page): a scene, blank, a raffle step, live results, a vote step or a long service step. Between
  items it rotates its scenes (Big screen settings: which ones, 10–60 seconds each, pause):
  Home screen, Programme, Photo slideshow, Photo collage, The day in numbers, Thank-you wall,
  Greetings, Cultures in the room, Live poll, Our year together, Up for grabs, Colleague spotlight.
- Every time on the screen is East African Time (Africa/Nairobi) unless the event has another time
  zone. Before a scheduled category opens, the home screen counts the minutes to voting.
- **Attendees contribute** from their ticket page (`/v/<token>`): photos, thank-you notes, their
  culture, poll answers. Nothing shows before a manager approves it (Big screen content → Approval
  queue). The content itself (programme, greetings, milestones, spotlights, polls, prizes,
  nominees) is under Big screen content.
- **Vote animations:** *Meet the nominees* brings in the cards one by one (photo, gold number),
  then drifts slowly; the spotlight drops each print in, counts up the number and types the blurb;
  the podium raises each place, with a gold ring and confetti for the winner.
- It checks for changes every 1.5 seconds, scales any 16:9 screen, and hides the mouse pointer
  after 3 seconds. If the venue network drops, it keeps showing the last state.

### Sample content (rehearsals)

- **Big screen settings → Sample content → Load sample content** fills one event with a made-up
  evening, so every scene and the presenter can be tried before real content exists: 24 sample
  attendees (checked in, `@sample.invalid` emails, so no email goes out), programme, greetings,
  milestones, colleague spotlights, approved photos, thank-yous and cultures, a live poll with
  answers, a raffle ready to draw, a closed *Best dressed* vote with nominee photos and votes (ready
  to present), and long service tiers and honorees.
- Every record it creates is flagged *Sample*. **Erase sample content** deletes those records only,
  with their votes, answers and raffle draws; the event's own content is never touched. **Reload**
  erases and loads a fresh set. A banner on the settings form shows while sample content is loaded.
- Sample attendees can only win the sample raffle, and real attendees never win it. While sample
  content is loaded it shows like real content (real phones see the sample poll, the numbers
  include sample attendees): **erase it before the event.**
- An event that already has its own top honoree keeps it; the sample adds none.

### Long service awards

- **Setup** (Events → Raffles & voting → Long service awards, managers only):
  - *Tiers* (e.g. *25 years*): name, years, headline, a line, order.
  - *Honorees*: an attendee or a free name, position, department, start year, years of service
    (from the start year and the event's year; can be changed), tier, a tribute of up to 160
    characters, an optional photo with its crop (same editor as nominees), *Top honoree* (one per
    event) and **Consent to display**. Without consent an honoree is shown nowhere: not on the
    screen, not in the totals or the closing names.
  - *Import from spreadsheet*: an `.xlsx` with the columns name, email or ticket, position, department, start
    year, tier, tribute, consent. Unknown tiers are created; longer tributes are cut to 160.
- **Presenting:** the *Long service awards* segment of the rundown. Steps: Title → for each tier:
  the tier intro, each honoree's spotlight, all of the tier together → the top honoree (if set) →
  Closing (total years, every name). *◀ Back* / *Next ▶*; tap any step of the live segment to jump there.
  *Spotlights move on by themselves* (off by default) moves through a tier's spotlights by itself.
- **Mark absent** (the presenter's context card, or the honoree's form): the screen adds *Receiving on their behalf: <name>* if a name is given.
- Tier leads (the first honoree of each tier) and the top honoree are in bold in the closing names.

### Exports and data

- **Export** links download an `.xlsx`: the raffle log (every draw, absent and void ones too, who
  drew it and when), or the vote results (a turnout sheet, then one sheet per category).
- **Delete event data** (Configuration → Data) also deletes raffle draws, votes and the vote log,
  and puts drawn raffles back to Ready.

### Test runs (training scanning staff)

**Configuration › Test runs** (event managers). A run puts the scanners at its stations (all, or the ticked
ones) in **TRAINING MODE** until it ends (default 2 hours, then it ends itself). Only one runs per event,
and not from 30 minutes before the event until it ends, unless *Override: start during the event* is
ticked and a reason given (logged in the event's chatter).

- **Test tickets**: *Test Guest 01…N*, codes `TEST-0001…`, a diagonal TEST on the PDF (*Print test
  tickets*). They are hidden from every normal list, count, export, email, raffle pool, vote list and the
  big screen, and refused outside their run.
- **Real tickets** (if allowed) scan on a *test overlay*: the scan runs inside a database savepoint that
  replays the run's earlier practice scans and is rolled back, so the result is real but no real field
  changes. Only a test scan row is kept (`test_registration_id`). Existing tickets are never changed,
  reissued or emailed: tokens, short codes, barcodes and PDFs stay identical, and a guard refuses any
  test-run operation on a real attendee or QR code.
- Scanners show a striped TRAINING MODE band top and bottom; results keep their titles, with
  subtitles starting *Practice only ·*. A phone joins or leaves the run on its next scan ("Test run ended.
  You're now scanning for real."). The dashboard and presenter show *TEST RUN ACTIVE · ends <time>*.
- **Reset scans** deletes the practice scans and keeps the test tickets. **End test run & clear data**
  (type CLEAR) deletes everything with this run's `test_run_id` AND `is_test`, attachments included, in
  one transaction; a one-line summary stays in History. A cron (every minute) ends runs at their end time
  and notifies the manager who started them.

## Staff sign-in (`/web/login`)

Only event staff (internal users) sign in. Guests use their QR voucher, scanners use the PIN
screen (`/voucher/scan`), linked under the sign-in card. Templates: `views/login_templates.xml`,
styles: `static/src/website/login.scss`, Show/Hide toggle: `static/src/website/login.js`.
Screenshots: `docs/login-page/`.

- **Look:** the home page frame (logo, "← Back to home", footer line, band) without Odoo's header
  and footer. The reset-password and set-password pages use the same frame. No database selector,
  no "Log in as superuser", no sign-up link.
- **Errors:** a wrong email or password shows "Email or password is incorrect."
- **No customer accounts:** a portal user with the right password gets "This sign-in is for event
  staff only." and no session (`models/res_users.py`, applies to every way of signing in). Password
  reset is refused for portal-only logins.
- **No sign-up:** `/web/signup` goes to `/web/login`, except invitation links of internal users
  (so new staff can set their password).
- **No portal pages:** `/my` and `/my/home` send signed-in staff to the back office (`/odoo`).
- **Settings applied on every install and upgrade** (`website._ilri_staff_only_setup`):
  Website → Settings → Customer Account = **On invitation**; system parameters
  `auth_signup.invitation_scope = b2b` and `auth_signup.allow_uninvited = False`; the ILRI logo
  replaces Odoo's "YourLogo" placeholder (a logo uploaded in Website settings is kept); the sample
  phone and email in the website header are switched off.
- **Not changed:** the body of the Contact us page still has Odoo's sample address
  ("My Company", +1 555-555-5556). Edit it in the website editor, or unpublish the page.

## Field names

The scan log keeps its earlier field names: `kind` (voucher type), `user_id` (scanned by),
`redeemed_at` (scan time). Meals/drinks used are `meal_count` / `drinks_count`; meal and drink
preferences are the free-text `dietary_preference` / `beverage_preference` filled by the import.

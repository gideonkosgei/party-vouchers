"""Dessert is now the dessert part of the meal voucher (kind meal, part dessert) and food stations say what
they serve. Databases that ran a development build with a separate 'dessert' voucher kind and 'Dessert'
station type are converted before the module drops those values.

A pre-migrate runs before new tables are created: tables that do not exist yet are skipped."""


def _exists(cr, table):
    cr.execute("SELECT to_regclass(%s)", [table])
    return bool(cr.fetchone()[0])


def migrate(cr, version):
    if _exists(cr, 'ilri_voucher_redemption'):
        cr.execute("ALTER TABLE ilri_voucher_redemption ADD COLUMN IF NOT EXISTS part varchar")
        cr.execute("UPDATE ilri_voucher_redemption SET kind = 'meal', part = 'dessert' WHERE kind = 'dessert'")
    if _exists(cr, 'ilri_voucher_station'):
        cr.execute("ALTER TABLE ilri_voucher_station ADD COLUMN IF NOT EXISTS serves varchar")
        cr.execute("UPDATE ilri_voucher_station SET station_type = 'food', serves = 'dessert' "
                   "WHERE station_type = 'dessert'")

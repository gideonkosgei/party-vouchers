"""Drink choice and several drinks per scan: fill the new columns for scans and attendees made before."""


def migrate(cr, version):
    # every earlier drink scan served one drink
    cr.execute("""
        UPDATE ilri_voucher_redemption
           SET quantity = COALESCE(NULLIF(quantity, 0), 1),
               drink_from = COALESCE(drink_from, NULLIF(sequence, 0)),
               drink_to = COALESCE(drink_to, NULLIF(sequence, 0))
         WHERE kind = 'drinks'
    """)
    cr.execute("UPDATE ilri_voucher_redemption SET quantity = 1 WHERE quantity IS NULL OR quantity = 0")
    # guests already served a drink keep the drink they registered for, locked
    cr.execute("""
        UPDATE event_registration reg
           SET drink_choice = reg.drink_preference,
               drink_choice_locked = TRUE,
               drink_choice_changed = FALSE
         WHERE reg.drink_preference IN ('juice_soda', 'beer', 'wine')
           AND COALESCE(reg.drink_choice_locked, FALSE) = FALSE
           AND EXISTS (SELECT 1 FROM ilri_voucher_redemption r
                        WHERE r.registration_id = reg.id AND r.kind = 'drinks' AND r.state = 'valid')
    """)
    cr.execute("""
        UPDATE ilri_voucher_redemption r
           SET beverage = reg.drink_choice
          FROM event_registration reg
         WHERE r.registration_id = reg.id AND r.kind = 'drinks' AND r.beverage IS NULL
           AND reg.drink_choice IS NOT NULL
    """)

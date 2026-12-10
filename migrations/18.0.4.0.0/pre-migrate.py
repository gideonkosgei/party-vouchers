"""Vote categories: the state 'published' is now 'presented' (the presenter reveals the winner).

A pre-migrate runs before new tables are created: a database upgraded from before voting existed has no
vote categories yet, so there is nothing to rename."""


def migrate(cr, version):
    cr.execute("SELECT to_regclass('event_vote_category')")
    if cr.fetchone()[0]:
        cr.execute("UPDATE event_vote_category SET state = 'presented' WHERE state = 'published'")

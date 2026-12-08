"""Vote categories: the state 'published' is now 'presented' (the presenter reveals the winner)."""


def migrate(cr, version):
    cr.execute("UPDATE event_vote_category SET state = 'presented' WHERE state = 'published'")

import logging

from odoo import models

_logger = logging.getLogger(__name__)


class WebsitePage(models.Model):
    _inherit = 'website.page'

    def _ilri_claim_home(self):
        """Make this page the one served at /: Odoo serves the website's own page there, and two pages of
        the same website at / would be picked at random. Other ones are kept, at /home-previous."""
        for page in self.exists():
            others = self.sudo().search([('url', '=', page.url), ('website_id', '=', page.website_id.id),
                                         ('id', '!=', page.id)]) if page.website_id else self.browse()
            for other in others:
                _logger.info("ilri_event_voucher: home page %s (%s) moved from %s to /home-previous",
                             other.id, other.name, other.url)
                other.url = '/home-previous'

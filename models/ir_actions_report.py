from odoo import models
from odoo.tools.pdf import merge_pdf

TICKET_REPORT = 'event.event_registration_report_template_full_page_ticket'
# wkhtmltopdf runs out of memory/threads on a few hundred full-page tickets in one run
# (measured: 100 ok in ~50 s, 363 crashes), so large print runs are rendered in chunks.
CHUNK_SIZE = 50


class IrActionsReport(models.Model):
    _inherit = 'ir.actions.report'

    def _render_qweb_pdf(self, report_ref, res_ids=None, data=None):
        if isinstance(res_ids, int):
            res_ids = [res_ids]
        if (res_ids and len(res_ids) > CHUNK_SIZE and not self.env.context.get('ilri_ticket_chunk')
                and self._get_report(report_ref).report_name == TICKET_REPORT):
            chunked = self.with_context(ilri_ticket_chunk=True)
            parts = [
                chunked._render_qweb_pdf(report_ref, res_ids[start:start + CHUNK_SIZE], dict(data or {}))[0]
                for start in range(0, len(res_ids), CHUNK_SIZE)
            ]
            return merge_pdf(parts), 'pdf'
        return super()._render_qweb_pdf(report_ref, res_ids=res_ids, data=data)

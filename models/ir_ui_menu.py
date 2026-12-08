from odoo import api, models, tools

# Apps (top menus) event staff see: Events for everyone, Settings for those who manage users (ICT)
STAFF_APPS = [
    ('event.event_main_menu', None),
    ('base.menu_administration', 'base.group_erp_manager'),
]


class IrUiMenu(models.Model):
    _inherit = 'ir.ui.menu'

    @api.model
    @tools.ormcache('frozenset(self.env.user.groups_id.ids)', 'debug')
    def _visible_menu_ids(self, debug=False):
        """Event staff stay in the Events app: every other app (Discuss, Website, Calendar...) is hidden
        from internal users who are not system administrators. ICT also keeps Settings (users)."""
        visible = super()._visible_menu_ids(debug)
        if self.env.su or self.env.user._is_system():
            return visible
        roots = [
            menu.id for menu in (self.env.ref(xmlid, raise_if_not_found=False) for xmlid, group in STAFF_APPS
                                 if not group or self.env.user.has_group(group))
            if menu
        ]
        prefixes = tuple('%d/' % root for root in roots)
        menus = self.sudo().browse(visible)
        return frozenset(menu.id for menu in menus if (menu.parent_path or '').startswith(prefixes))

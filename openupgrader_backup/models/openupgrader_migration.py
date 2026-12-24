from odoo import _, models
from odoo.exceptions import UserError


class OpenupgraderMigration(models.Model):
    _inherit = "openupgrader.migration"

    def button_backup_migration(self):
        if not self.current_config_id:
            raise UserError(_("Current version is required!"))
        if not self.current_config_id.db_backup_id:
            self.current_config_id._create_db_backup(folder=self.folder)
        self.current_config_id.db_backup_id.action_backup_migration()

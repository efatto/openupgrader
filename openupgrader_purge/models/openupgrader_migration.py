import logging
import os

from odoo import models

from odoo.addons.openupgrader_purge import purge

logger = logging.getLogger(__name__)


class OpenupgraderMigration(models.Model):
    _inherit = "openupgrader.migration"

    def _purge_mail_data(self, module_names):
        """Delete the mail and attachment data of the removed models early.

        The base implementation is a no-op hook and is kept for the other
        modules extending it.

        Odoo 18 ``IrModel.unlink`` deletes every ``mail_message``,
        ``mail_followers``, ``mail_activity`` and ``ir_attachment`` row of the
        removed models in one unbounded statement inside the uninstall
        transaction (hours on a production database). The batched deletion
        lives in ``openupgrader.purge``, which can also be run on its own (see
        ``python purge.py --help``); here only the models are resolved and the
        module operation still running on the migrated database is awaited.

        :return: the number of mail rows deleted.
        """
        res = super()._purge_mail_data(module_names) or 0
        migrated_db = self._get_migrated_db_name()
        conn_vars = self._get_db_connection_variables()
        model_names = purge.get_module_model_names(migrated_db, module_names, conn_vars)
        if not model_names:
            return 0
        # an operation left running by a previous attempt (typically the very
        # delete being purged) must finish first: wait for it while it is active
        self._wait_active_module_operation(migrated_db)
        return res + purge.purge_data(
            migrated_db,
            model_names,
            conn_vars,
            os.path.join(
                self.folder, "data_dir", "filestore", migrated_db, "checklist"
            ),
            label=module_names,
        )

    def _before_dump_migrated_database(self):
        """Never ship the temporary purge indexes in the dump."""
        res = super()._before_dump_migrated_database()
        purge.purge_fk_indexes(
            self._get_migrated_db_name(),
            self._get_db_connection_variables(),
            drop=True,
        )
        return res

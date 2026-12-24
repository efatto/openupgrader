# Copyright 2024 Sergio Corato <https://github.com/sergiocorato>
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).

from odoo.addons.openupgrader.hooks import consume_snapshot


def post_init_hook(cr, registry):
    """Restore the backup links saved before the openupgrader split."""
    cr.execute("SELECT to_regclass('openupgrader_pre_split_backup')")
    if not cr.fetchone()[0]:
        return
    cr.execute(
        """
        UPDATE db_backup d
        SET is_migration_backup = (b.data->>'is_migration_backup')::boolean,
            openupgrader_config_id = (b.data->>'openupgrader_config_id')::integer
        FROM openupgrader_pre_split_backup b
        WHERE b.table_name = 'db_backup'
          AND b.row_id = d.id
          AND (b.data ? 'is_migration_backup'
               OR b.data ? 'openupgrader_config_id')
          AND (b.data->>'openupgrader_config_id' IS NULL
               OR EXISTS (SELECT 1 FROM openupgrader_config c
                          WHERE c.id = (b.data->>'openupgrader_config_id')::integer))
        """
    )
    cr.execute(
        """
        UPDATE openupgrader_config c
        SET db_backup_id = (b.data->>'db_backup_id')::integer
        FROM openupgrader_pre_split_backup b
        WHERE b.table_name = 'openupgrader_config'
          AND b.row_id = c.id
          AND b.data ? 'db_backup_id'
          AND b.data->>'db_backup_id' IS NOT NULL
          AND EXISTS (SELECT 1 FROM db_backup d
                      WHERE d.id = (b.data->>'db_backup_id')::integer)
        """
    )
    consume_snapshot(
        cr,
        "db_backup",
        ("is_migration_backup", "openupgrader_config_id"),
    )
    consume_snapshot(cr, "openupgrader_config", ("db_backup_id",))

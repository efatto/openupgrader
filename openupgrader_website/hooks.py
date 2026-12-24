# Copyright 2024 Sergio Corato <https://github.com/sergiocorato>
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).

from odoo.addons.openupgrader.hooks import consume_snapshot


def post_init_hook(cr, registry):
    """Restore the website names saved before the openupgrader split."""
    cr.execute("SELECT to_regclass('openupgrader_pre_split_backup')")
    if not cr.fetchone()[0]:
        return
    cr.execute(
        """
        UPDATE openupgrader_migration m
        SET old_website_name = b.data->>'old_website_name',
            new_website_name = b.data->>'new_website_name'
        FROM openupgrader_pre_split_backup b
        WHERE b.table_name = 'openupgrader_migration'
          AND b.row_id = m.id
          AND (b.data ? 'old_website_name' OR b.data ? 'new_website_name')
        """
    )
    consume_snapshot(
        cr,
        "openupgrader_migration",
        ("old_website_name", "new_website_name"),
    )

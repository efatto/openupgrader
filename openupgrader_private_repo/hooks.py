# Copyright 2024 Sergio Corato <https://github.com/sergiocorato>
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).

from odoo.addons.openupgrader.hooks import consume_snapshot


def post_init_hook(cr, registry):
    """Restore the private repository user saved before the split.

    The token is not saved in the snapshot: it must be entered again.
    """
    cr.execute("SELECT to_regclass('openupgrader_pre_split_backup')")
    if not cr.fetchone()[0]:
        return
    cr.execute(
        """
        UPDATE remote_repo r
        SET github_user = b.data->>'github_user'
        FROM openupgrader_pre_split_backup b
        WHERE b.table_name = 'remote_repo'
          AND b.row_id = r.id
          AND b.data ? 'github_user'
        """
    )
    consume_snapshot(cr, "remote_repo", ("github_user",))

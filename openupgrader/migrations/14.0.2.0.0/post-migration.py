# Copyright 2024 Sergio Corato <https://github.com/sergiocorato>
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).

from psycopg2 import sql

FEATURE_MODULES = (
    "openupgrader_backup",
    "openupgrader_mail_template",
    "openupgrader_private_repo",
    "openupgrader_website",
)
SNAPSHOT_TABLE = "openupgrader_pre_split_backup"


def migrate(cr, version):
    """Drop the snapshot when no feature module is installed in this run."""
    if not version:
        return
    cr.execute("SELECT to_regclass(%s)", (SNAPSHOT_TABLE,))
    if not cr.fetchone()[0]:
        return
    cr.execute(
        """
        SELECT 1 FROM ir_module_module
        WHERE name = ANY(%s) AND state IN ('to install', 'to upgrade')
        LIMIT 1
        """,
        (list(FEATURE_MODULES),),
    )
    if cr.fetchone():
        # the post_init_hook of each feature module consumes its own keys
        return
    cr.execute(sql.SQL("DROP TABLE {}").format(sql.Identifier(SNAPSHOT_TABLE)))

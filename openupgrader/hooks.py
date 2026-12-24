# Copyright 2024 Sergio Corato <https://github.com/sergiocorato>
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).

from psycopg2 import sql

SNAPSHOT_TABLE = "openupgrader_pre_split_backup"


def consume_snapshot(cr, table_name, columns):
    """Remove the restored keys and drop the snapshot table when it is empty."""
    cr.execute("SELECT to_regclass(%s)", (SNAPSHOT_TABLE,))
    if not cr.fetchone()[0]:
        return
    cr.execute(
        sql.SQL("UPDATE {} SET data = data - %s::text[] WHERE table_name = %s").format(
            sql.Identifier(SNAPSHOT_TABLE)
        ),
        (list(columns), table_name),
    )
    cr.execute(
        sql.SQL("DELETE FROM {} WHERE data = %s::jsonb").format(
            sql.Identifier(SNAPSHOT_TABLE)
        ),
        ("{}",),
    )
    cr.execute(
        sql.SQL("SELECT 1 FROM {} LIMIT 1").format(sql.Identifier(SNAPSHOT_TABLE))
    )
    if not cr.fetchone():
        cr.execute(sql.SQL("DROP TABLE {}").format(sql.Identifier(SNAPSHOT_TABLE)))

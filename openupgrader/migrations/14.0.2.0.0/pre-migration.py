# Copyright 2024 Sergio Corato <https://github.com/sergiocorato>
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).
"""Move the features of the pre-split openupgrader to its new modules.

The features that used to live in ``openupgrader`` are now separate modules:
install them in the same upgrade run (the old module already provided them) and
release the view they moved, otherwise Odoo validates the stale copy against a
module that no longer defines it.

Odoo drops the columns of the fields a module no longer defines. Before the
split, these fields lived in ``openupgrader``; they now belong to the specific
modules. Take a JSON snapshot of the affected columns so that the
``post_init_hook`` of each specific module can restore its own columns when it
is installed, then remove the snapshot.

The private repository token is not saved: the snapshot table must not contain
secrets. It has to be entered again after the upgrade.
"""

import logging

from psycopg2 import sql

logger = logging.getLogger(__name__)


FEATURE_MODULES = (
    "openupgrader_backup",
    "openupgrader_mail_template",
    "openupgrader_private_pip",
    "openupgrader_private_repo",
    "openupgrader_purge",
    "openupgrader_website",
)
MOVED_VIEW = ("openupgrader", "view_backup_conf_form")
SNAPSHOT_TABLE = "openupgrader_pre_split_backup"
SNAPSHOT_COLUMNS = {
    "openupgrader_migration": (
        "old_website_name",
        "new_website_name",
        "mail_template_fix_log",
    ),
    "openupgrader_config": ("db_backup_id",),
    "remote_repo": ("github_user",),
    "db_backup": ("is_migration_backup", "openupgrader_config_id"),
}


def _install_feature_modules(cr):
    """Schedule the install of the modules the old openupgrader shipped by itself."""
    cr.execute(
        """
        UPDATE ir_module_module
        SET state = 'to install'
        WHERE name = ANY(%s) AND state = 'uninstalled'
        RETURNING name
        """,
        (list(FEATURE_MODULES),),
    )
    modules = sorted(row[0] for row in cr.fetchall())
    if modules:
        logger.info(
            "OpenUpgrader: scheduling the installation of the split modules %s",
            ", ".join(modules),
        )


def _release_moved_view(cr):
    """Drop the stale copy of the view moved to ``openupgrader_backup``.

    ``openupgrader`` no longer ships ``views/db_backup_view.xml``, but the
    inherited ``db.backup`` form is still in the database with the button of
    the ``action_backup_migration`` method that moved as well. ``auto_backup``
    is updated after this module and rewrites its own form, and Odoo validates
    the combined architecture then: the stale view has to be gone before that,
    not at the end of the load where Odoo drops the records an updated module
    no longer declares. ``openupgrader_backup`` recreates it when installed.
    """
    module, name = MOVED_VIEW
    cr.execute(
        """
        DELETE FROM ir_model_data
         WHERE module = %s AND name = %s AND model = 'ir.ui.view'
        RETURNING res_id
        """,
        (module, name),
    )
    view_ids = [row[0] for row in cr.fetchall()]
    if view_ids:
        cr.execute("DELETE FROM ir_ui_view WHERE id = ANY(%s)", (view_ids,))
        logger.info("OpenUpgrader: released the moved view %s.%s", module, name)


def migrate(cr, version):
    if not version:
        # fresh install: there is nothing to move or to preserve
        return
    _install_feature_modules(cr)
    _release_moved_view(cr)
    cr.execute(
        """
        CREATE TABLE IF NOT EXISTS openupgrader_pre_split_backup (
            table_name varchar NOT NULL,
            row_id integer NOT NULL,
            data jsonb NOT NULL,
            PRIMARY KEY (table_name, row_id)
        )
        """
    )
    for table_name, columns in SNAPSHOT_COLUMNS.items():
        cr.execute("SELECT to_regclass(%s)", (table_name,))
        if not cr.fetchone()[0]:
            continue
        cr.execute(
            """
            SELECT column_name
            FROM information_schema.columns
            WHERE table_schema = 'public'
              AND table_name = %s
              AND column_name = ANY(%s)
            """,
            (table_name, list(columns)),
        )
        existing_columns = [row[0] for row in cr.fetchall()]
        if not existing_columns:
            continue
        data = sql.SQL(", ").join(
            sql.SQL("{}, {}").format(sql.Literal(column), sql.Identifier(column))
            for column in existing_columns
        )
        select = sql.SQL("SELECT %s, t.id, jsonb_build_object({}) FROM {} t").format(
            data, sql.Identifier(table_name)
        )
        cr.execute(
            sql.SQL(
                "INSERT INTO {} (table_name, row_id, data) {} "
                "ON CONFLICT (table_name, row_id) DO UPDATE "
                "SET data = EXCLUDED.data"
            ).format(sql.Identifier(SNAPSHOT_TABLE), select),
            (table_name,),
        )
        logger.info("OpenUpgrader: saved the pre-split data of %s", table_name)

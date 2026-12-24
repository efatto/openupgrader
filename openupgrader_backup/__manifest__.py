# Copyright 2024 Sergio Corato <https://github.com/sergiocorato>
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).
{
    "name": "OpenUpgrader Backup",
    "version": "14.0.1.0.0",
    "category": "Odoo Management",
    "author": "Sergio Corato",
    "license": "AGPL-3",
    "summary": "Migration backups through the auto_backup module.",
    "website": "https://github.com/efatto/openupgrader",
    "depends": [
        "openupgrader",
        "auto_backup",
    ],
    "data": [
        "views/db_backup_view.xml",
        "views/openupgrader_migration_view.xml",
        "views/openupgrader_config_view.xml",
    ],
    "external_dependencies": {
        "python": [
            "pysftp",
        ],
    },
    "post_init_hook": "post_init_hook",
    "installable": True,
}

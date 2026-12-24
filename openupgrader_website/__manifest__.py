# Copyright 2024 Sergio Corato <https://github.com/sergiocorato>
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).
{
    "name": "OpenUpgrader Website",
    "version": "14.0.1.0.0",
    "category": "Odoo Management",
    "author": "Sergio Corato",
    "license": "AGPL-3",
    "summary": "Replace the website hostname links during an OpenUpgrader migration.",
    "website": "https://github.com/efatto/openupgrader",
    "depends": [
        "openupgrader",
    ],
    "data": [
        "views/openupgrader_migration_view.xml",
    ],
    "post_init_hook": "post_init_hook",
    "installable": True,
}

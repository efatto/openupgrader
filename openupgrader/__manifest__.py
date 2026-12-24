# Copyright 2024 Sergio Corato <https://github.com/sergiocorato>
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).
{
    "name": "OpenUpgrader",
    "version": "14.0.2.0.0",
    "category": "Odoo Management",
    "author": "Sergio Corato",
    "license": "AGPL-3",
    "summary": "Migrate Odoo automating OpenUpgrade.",
    "website": "https://github.com/efatto/openupgrader",
    "depends": [
        "web_environment_ribbon",
    ],
    "data": [
        "security/ir.model.access.csv",
        "data/cron.xml",
        "views/openupgrader_migration_view.xml",
        "views/openupgrader_config_view.xml",
    ],
    "installable": True,
    "external_dependencies": {
        "python": [
            "odoorpc",
            "psutil",
            "PyYAML",
        ],
        "deb": [
            "libbz2-dev",
            "libcairo2-dev",
            "libgirepository1.0-dev",
            "liblzma-dev",
            "libncurses5-dev",
            "libreadline-dev",
            "libsqlite3-dev",
            "libzip-dev",
            "libzstd-dev",
            "lzma",
            "zstd",
        ],
    },
}

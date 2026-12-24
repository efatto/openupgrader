This module automates OpenUpgrade to do the migration process from Odoo itself in an easy way.

It creates one virtualenv per Odoo version, runs the OpenUpgrade steps, and
applies the YML recipe of every version (SQL and python fixes, modules to
install, rename, uninstall or delete). The migrated database and the final
dump are written with the standard PostgreSQL tools.

Features that are not required for a basic migration are provided by separate
modules: ``openupgrader_purge``, ``openupgrader_website``,
``openupgrader_mail_template``, ``openupgrader_backup``,
``openupgrader_private_repo`` and ``openupgrader_private_pip``.

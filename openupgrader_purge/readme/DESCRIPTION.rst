This module extends OpenUpgrader with a batched purge of the data belonging to
the modules uninstalled by the migration.

Odoo deletes the mail messages, followers, activities and attachments of a
removed module in one unbounded statement inside the uninstall transaction,
which can take hours on a production database. The module deletes those rows
in committed batches before the uninstall and creates the missing foreign key
indexes temporarily, so the migration does not stall. The purge can also be
run on its own with ``python purge.py --help``.

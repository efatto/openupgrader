This module extends OpenUpgrader with the database backup integration.

The migration backup is created through the ``auto_backup`` module, so it can
be stored locally or sent to an SFTP server, and the final backup of the
migrated database can be generated from the migration form.

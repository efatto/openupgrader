import json

from odoo.tests.common import SavepointCase, tagged

from odoo.addons.openupgrader_backup.hooks import post_init_hook


@tagged("post_install", "-at_install")
class TestBackupHook(SavepointCase):
    def test_restore_backup_links(self):
        cr = self.env.cr
        migration = self.env["openupgrader.migration"].create(
            {"folder": "/tmp/openupgrader_test_backup_hook"}
        )
        config = self.env["openupgrader.config"].create(
            {
                "name": "13.0",
                "python_version": "3.8.18",
                "openupgrader_migration_id": migration.id,
            }
        )
        backup = self.env["db.backup"].create(
            {
                "folder": "/tmp/openupgrader_test_backup",
                "method": "local",
                "backup_format": "zip",
            }
        )
        cr.execute(
            """
            CREATE TABLE openupgrader_pre_split_backup (
                table_name varchar NOT NULL,
                row_id integer NOT NULL,
                data jsonb NOT NULL,
                PRIMARY KEY (table_name, row_id)
            )
            """
        )
        cr.execute(
            "INSERT INTO openupgrader_pre_split_backup VALUES (%s, %s, %s)",
            (
                "db_backup",
                backup.id,
                json.dumps(
                    {
                        "is_migration_backup": True,
                        "openupgrader_config_id": config.id,
                    }
                ),
            ),
        )
        cr.execute(
            "INSERT INTO openupgrader_pre_split_backup VALUES (%s, %s, %s)",
            (
                "openupgrader_config",
                config.id,
                json.dumps({"db_backup_id": backup.id}),
            ),
        )
        cr.execute(
            "UPDATE db_backup SET is_migration_backup = NULL, "
            "openupgrader_config_id = NULL WHERE id = %s",
            (backup.id,),
        )
        cr.execute(
            "UPDATE openupgrader_config SET db_backup_id = NULL WHERE id = %s",
            (config.id,),
        )
        post_init_hook(cr, self.env.registry)
        backup.invalidate_cache()
        config.invalidate_cache()
        self.assertTrue(backup.is_migration_backup)
        self.assertEqual(backup.openupgrader_config_id, config)
        self.assertEqual(config.db_backup_id, backup)
        cr.execute("SELECT to_regclass('openupgrader_pre_split_backup')")
        self.assertFalse(cr.fetchone()[0])

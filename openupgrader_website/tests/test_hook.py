import json

from odoo.tests.common import SavepointCase, tagged

from odoo.addons.openupgrader_website.hooks import post_init_hook


@tagged("post_install", "-at_install")
class TestWebsiteHook(SavepointCase):
    def test_restore_website_names(self):
        cr = self.env.cr
        migration = self.env["openupgrader.migration"].create(
            {"folder": "/tmp/openupgrader_test_website_hook"}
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
                "openupgrader_migration",
                migration.id,
                json.dumps(
                    {
                        "old_website_name": "old.example.com",
                        "new_website_name": "new.example.com",
                    }
                ),
            ),
        )
        cr.execute(
            "UPDATE openupgrader_migration "
            "SET old_website_name = NULL, new_website_name = NULL WHERE id = %s",
            (migration.id,),
        )
        post_init_hook(cr, self.env.registry)
        cr.execute(
            "SELECT old_website_name, new_website_name "
            "FROM openupgrader_migration WHERE id = %s",
            (migration.id,),
        )
        self.assertEqual(cr.fetchone(), ("old.example.com", "new.example.com"))
        cr.execute("SELECT to_regclass('openupgrader_pre_split_backup')")
        self.assertFalse(cr.fetchone()[0])

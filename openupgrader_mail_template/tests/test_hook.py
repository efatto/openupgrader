import json

from odoo.tests.common import SavepointCase, tagged

from odoo.addons.openupgrader_mail_template.hooks import post_init_hook


@tagged("post_install", "-at_install")
class TestMailTemplateHook(SavepointCase):
    def test_restore_mail_template_log(self):
        cr = self.env.cr
        migration = self.env["openupgrader.migration"].create(
            {"folder": "/tmp/openupgrader_test_mail_hook"}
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
                json.dumps({"mail_template_fix_log": "log value"}),
            ),
        )
        cr.execute(
            "UPDATE openupgrader_migration SET mail_template_fix_log = NULL "
            "WHERE id = %s",
            (migration.id,),
        )
        post_init_hook(cr, self.env.registry)
        migration.invalidate_cache()
        self.assertEqual(migration.mail_template_fix_log, "log value")
        cr.execute("SELECT to_regclass('openupgrader_pre_split_backup')")
        self.assertFalse(cr.fetchone()[0])

import importlib.util
import os

from odoo.tests.common import SavepointCase, tagged

PRE_MIGRATION = os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
    "migrations",
    "14.0.2.0.0",
    "pre-migration.py",
)


def load_pre_migration():
    spec = importlib.util.spec_from_file_location("pre_migration", PRE_MIGRATION)
    pre_migration = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(pre_migration)
    return pre_migration


@tagged("post_install", "-at_install")
class TestMigrationData(SavepointCase):
    def test_pre_migration_snapshot(self):
        cr = self.env.cr
        migration = self.env["openupgrader.migration"].create(
            {"folder": "/tmp/openupgrader_test_migration_data"}
        )
        repo = self.env["remote.repo"].create(
            {
                "name": "private",
                "remote_url": "git@github.com:example/repo.git",
                "remote_branch": "14.0",
            }
        )
        # the columns of the fields moved to the specific modules, as they
        # exist before the split
        cr.execute(
            "ALTER TABLE openupgrader_migration "
            "ADD COLUMN IF NOT EXISTS old_website_name varchar, "
            "ADD COLUMN IF NOT EXISTS new_website_name varchar, "
            "ADD COLUMN IF NOT EXISTS mail_template_fix_log text"
        )
        cr.execute(
            "ALTER TABLE remote_repo ADD COLUMN IF NOT EXISTS github_user varchar"
        )
        cr.execute(
            "UPDATE openupgrader_migration SET old_website_name = %s, "
            "new_website_name = %s WHERE id = %s",
            ("old.example.com", "new.example.com", migration.id),
        )
        cr.execute(
            "UPDATE remote_repo SET github_user = %s WHERE id = %s",
            ("user", repo.id),
        )
        load_pre_migration().migrate(cr, "14.0.1.12.0")

        cr.execute(
            "SELECT data FROM openupgrader_pre_split_backup "
            "WHERE table_name = 'openupgrader_migration' AND row_id = %s",
            (migration.id,),
        )
        data = cr.fetchone()[0]
        self.assertEqual(data["old_website_name"], "old.example.com")
        self.assertEqual(data["new_website_name"], "new.example.com")
        cr.execute(
            "SELECT data FROM openupgrader_pre_split_backup "
            "WHERE table_name = 'remote_repo' AND row_id = %s",
            (repo.id,),
        )
        data = cr.fetchone()[0]
        self.assertEqual(data["github_user"], "user")
        self.assertNotIn("github_token", data)

    def test_pre_migration_split(self):
        """The upgrade installs the new modules and releases the moved view."""
        cr = self.env.cr
        pre_migration = load_pre_migration()
        # the db.backup form moved to openupgrader_backup: the stale copy of
        # the view must not survive the update of openupgrader
        view = self.env["ir.ui.view"].create(
            {
                "name": "db.backup form",
                "model": "res.partner",
                "type": "form",
                "arch": "<form><field name='name' /></form>",
            }
        )
        xmlid = self.env["ir.model.data"].create(
            {
                "module": "openupgrader",
                "name": "view_backup_conf_form",
                "model": "ir.ui.view",
                "res_id": view.id,
            }
        )
        cr.execute(
            "SELECT name, state FROM ir_module_module WHERE name = ANY(%s)",
            (list(pre_migration.FEATURE_MODULES),),
        )
        initial_states = dict(cr.fetchall())

        pre_migration.migrate(cr, "14.0.1.12.0")

        self.assertFalse(view.exists())
        self.assertFalse(xmlid.exists())
        cr.execute(
            "SELECT name, state FROM ir_module_module WHERE name = ANY(%s)",
            (list(pre_migration.FEATURE_MODULES),),
        )
        states = dict(cr.fetchall())
        for name, state in initial_states.items():
            if state == "uninstalled":
                self.assertEqual(
                    states[name],
                    "to install",
                    "the upgrade must install the module of the moved feature",
                )

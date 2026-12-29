import json

from odoo.tests.common import SavepointCase, tagged

from odoo.addons.openupgrader_private_repo.hooks import post_init_hook


@tagged("post_install", "-at_install")
class TestPrivateRepoHook(SavepointCase):
    def test_restore_user_without_token(self):
        cr = self.env.cr
        repo = self.env["remote.repo"].create(
            {
                "name": "private",
                "remote_url": "git@github.com:example/repo.git",
                "remote_branch": "14.0",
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
                "remote_repo",
                repo.id,
                json.dumps({"github_user": "user"}),
            ),
        )
        cr.execute(
            "UPDATE remote_repo SET github_user = NULL, github_token = NULL "
            "WHERE id = %s",
            (repo.id,),
        )
        post_init_hook(cr, self.env.registry)
        repo.invalidate_cache()
        self.assertEqual(repo.github_user, "user")
        self.assertFalse(repo.github_token)

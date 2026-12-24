from odoo.tests.common import SavepointCase, tagged


@tagged("post_install", "-at_install")
class TestPrivateRepo(SavepointCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.migration = cls.env["openupgrader.migration"].create(
            {"folder": "/tmp/openupgrader_test_private_repo"}
        )

    def _repo(self, url):
        return self.env["remote.repo"].create(
            {
                "name": "odoo",
                "remote_url": url,
                "remote_branch": "14.0",
            }
        )

    def test_private_github_url_gets_credentials(self):
        repo = self._repo("git@github.com:example/odoo.git")
        repo.write({"github_user": "user", "github_token": "token"})
        self.assertEqual(
            self.migration._get_repo_clone_url(repo),
            "https://user:token@github.com/example/odoo.git",
        )

    def test_public_url_is_unchanged(self):
        repo = self._repo("https://github.com/OCA/OpenUpgrade.git")
        self.assertEqual(
            self.migration._get_repo_clone_url(repo),
            "https://github.com/OCA/OpenUpgrade.git",
        )

    def test_erp_manager_can_read_the_token_through_sudo(self):
        repo = self._repo("git@github.com:example/odoo.git")
        repo.write({"github_user": "user", "github_token": "token"})
        user = self.env["res.users"].create(
            {
                "name": "ERP Manager",
                "login": "openupgrader_erp_manager",
                "email": "erp@example.com",
                "groups_id": [
                    (
                        6,
                        0,
                        [
                            self.env.ref("base.group_user").id,
                            self.env.ref("base.group_erp_manager").id,
                        ],
                    )
                ],
            }
        )
        self.assertNotIn(self.env.ref("base.group_system"), user.groups_id)
        self.assertEqual(
            self.migration.with_user(user)._get_repo_clone_url(repo.with_user(user)),
            "https://user:token@github.com/example/odoo.git",
        )

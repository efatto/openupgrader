from odoo import models


class OpenupgraderMigration(models.Model):
    _inherit = "openupgrader.migration"

    def _get_repo_clone_url(self, remote_repo):
        """Add the credentials of private GitHub repositories to the URL."""
        repo_url = super()._get_repo_clone_url(remote_repo)
        # the token is restricted to the system group; a migration manager
        # must still be able to clone the repository
        token = remote_repo.sudo().github_token
        if repo_url.startswith("git@github.com:") and remote_repo.github_user and token:
            # from git@github.com:username/repo.git
            # to https://username:token@github.com/username/repo.git
            repo_url = "https://{user}:{token}@github.com/{path}".format(
                user=remote_repo.github_user,
                token=token,
                path=repo_url.split(":", 1)[1],
            )
        return repo_url

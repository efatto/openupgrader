from odoo import fields, models


class RemoteRepo(models.Model):
    _inherit = "remote.repo"

    github_user = fields.Char(string="Git User")
    github_token = fields.Char(string="Git Token", groups="base.group_system")

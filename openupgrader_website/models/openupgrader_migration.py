import logging
import re
from subprocess import PIPE, run
from urllib.parse import urlsplit

from odoo import _, api, fields, models
from odoo.exceptions import UserError

from odoo.addons.openupgrader_website.tools import _get_replace_text_sql, _sql_quote

logger = logging.getLogger(__name__)


class OpenupgraderMigration(models.Model):
    _inherit = "openupgrader.migration"

    old_website_name = fields.Char(
        string="Old website name",
        default=lambda self: self._get_old_website_name(),
        help="Website hostname detected from the current Odoo instance "
        "(web.base.url, then website.domain). It can be edited if needed. "
        "If the current name contains 'test' string, the occurrences without this "
        "string will be replaced too.",
    )
    new_website_name = fields.Char(
        string="New website name",
        compute="_compute_new_website_name",
        store=True,
        readonly=False,
        help="Website hostname to use after migration. It is pre-filled from "
        "the old website name by adding 'migr' to its first dot-separated "
        "part, e.g. odoo.mysite.it -> odoomigr.mysite.it. It can be edited.",
    )

    @staticmethod
    def _extract_website_hostname(value):
        """Return the hostname of a URL or domain, without scheme and port."""
        value = (value or "").strip()
        if not value:
            return ""
        if "://" not in value and not value.startswith("//"):
            value = "//" + value
        try:
            hostname = urlsplit(value).hostname or ""
        except ValueError:
            hostname = ""
        return hostname.lower().strip(".")

    def _get_old_website_name(self):
        """Detect the old website hostname from the current Odoo instance."""
        candidates = [
            self.env["ir.config_parameter"].sudo().get_param("web.base.url"),
        ]
        if "website" in self.env:
            website = self.env["website"].sudo().search([], limit=1)
            if website:
                candidates.append(website.domain)
        candidates.append(self.address)
        for candidate in candidates:
            hostname = self._extract_website_hostname(candidate)
            if hostname and hostname not in (
                "http",
                "https",
                "localhost",
                "127.0.0.1",
                "::1",
            ):
                return hostname
        for candidate in candidates:
            hostname = self._extract_website_hostname(candidate)
            if hostname and hostname not in ("http", "https"):
                return hostname
        return ""

    @staticmethod
    def _build_new_website_name(old_name):
        """Add ``migr`` to the first dot-separated part of the old name."""
        old_name = (old_name or "").strip().strip(".")
        if not old_name:
            return ""
        parts = old_name.split(".", 1)
        if len(parts) == 1:
            return f"{parts[0]}migr"
        return f"{parts[0]}migr.{parts[1]}"

    @api.depends("old_website_name")
    def _compute_new_website_name(self):
        for record in self:
            record.new_website_name = record._build_new_website_name(
                record.old_website_name
            )

    @staticmethod
    def _get_old_website_name_variants(old_name):
        """Return the old hostname and, for test hosts, its non-test variant.

        When the current website host contains ``test`` (for example
        ``odootest.mysite.it``), the database may still contain links to the
        production host (``odoo.mysite.it``).  Both have to be rewritten to
        the new website name.
        """
        old_name = (old_name or "").strip()
        if not old_name:
            return []
        variants = [old_name]
        if "test" not in old_name.lower():
            return variants
        without_test = ".".join(
            label
            for label in (
                re.sub("test", "", part, flags=re.IGNORECASE).strip("-.")
                for part in old_name.split(".")
            )
            if label
        )
        if without_test and without_test not in variants:
            variants.append(without_test)
        return variants

    @classmethod
    def _get_website_link_replacements(cls, old_name, new_name):
        """Return the URL variants to replace for a hostname change."""
        return [
            (f"{prefix}{old}", f"{prefix}{new_name}")
            for old in cls._get_old_website_name_variants(old_name)
            for prefix in ("https://", "http://", "//")
        ]

    def replace_website_links(self):
        """Replace website URL occurrences in the migrated database."""
        self.ensure_one()
        self._lock_migrated_db()
        old_name = (
            self._extract_website_hostname(self.old_website_name)
            or self._get_old_website_name()
        )
        if old_name in ("http", "https"):
            old_name = self._get_old_website_name()
        new_name = self._extract_website_hostname(self.new_website_name)
        if new_name in ("http", "https"):
            new_name = ""
        if not old_name:
            logger.warning(
                "No old website name found: website link replacement skipped."
            )
            return
        if not new_name:
            new_name = self._build_new_website_name(old_name)
            self.new_website_name = new_name
        if old_name == new_name:
            logger.info(
                "Old and new website names are the same (%s): replacement " "skipped.",
                old_name,
            )
            return
        old_variants = self._get_old_website_name_variants(old_name)
        hostname_re = re.compile(r"^[A-Za-z0-9]([A-Za-z0-9.-]*[A-Za-z0-9])?$")
        for label, hostname in [("old", variant) for variant in old_variants] + [
            ("new", new_name)
        ]:
            if not hostname_re.match(hostname):
                raise UserError(
                    _("Invalid %(label)s website name: %(hostname)s")
                    % {"label": label, "hostname": hostname}
                )
        if self.old_website_name != old_name:
            self.old_website_name = old_name
        if self.new_website_name != new_name:
            self.new_website_name = new_name
        sql = _get_replace_text_sql(
            self._get_website_link_replacements(old_name, new_name)
        )
        new_sql = _sql_quote(new_name)
        for old_variant in old_variants:
            old_sql = _sql_quote(old_variant)
            sql += f"""
UPDATE ir_config_parameter
SET value = replace(value, {old_sql}, {new_sql})
WHERE key = 'web.base.url'
  AND strpos(value, {old_sql}) > 0;
DO \\$\\$
BEGIN
    IF to_regclass('public.website') IS NOT NULL THEN
        BEGIN
            UPDATE website
            SET domain = replace(domain, {old_sql}, {new_sql})
            WHERE strpos(domain, {old_sql}) > 0;
        EXCEPTION WHEN unique_violation THEN
            RAISE WARNING 'website domain replacement skipped: %', SQLERRM;
        END;
    END IF;
END
\\$\\$;
"""
        conn_vars = self._get_db_connection_variables()
        migrated_db = self._get_migrated_db_name()
        self._wait_migrated_db_idle(migrated_db)
        logger.info(
            "Replacing website links %s -> %s in %s",
            old_variants,
            new_name,
            migrated_db,
        )
        result = run(
            [f"{conn_vars} && psql -d {migrated_db} " f'-c "{sql}"'],
            shell=True,
            stdout=PIPE,
            stderr=PIPE,
            universal_newlines=True,
        )
        if result.returncode:
            raise UserError(
                _("Website link replacement failed:\n%s")
                % (result.stderr or result.stdout)
            )
        if result.stderr:
            logger.info("Website link replacement: %s", result.stderr.strip())
        logger.info("Website link replacement completed.")

    def _prepare_website_links(self):
        """Run the website replacement, then the other modules' hooks."""
        res = super()._prepare_website_links()
        self.replace_website_links()
        return res

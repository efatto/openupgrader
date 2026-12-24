from unittest.mock import Mock, patch

from odoo.tests.common import SavepointCase, tagged

from odoo.addons.openupgrader.models.openupgrader_config import (
    OpenupgraderConfig as BaseOpenupgraderConfig,
)


@tagged("post_install", "-at_install")
class TestPipInstall(SavepointCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.migration = cls.env["openupgrader.migration"].create(
            {"folder": "/tmp/openupgrader_test_pip_install"}
        )
        cls.config = cls.env["openupgrader.config"].create(
            {
                "name": "13.0",
                "python_version": "3.8.18",
                "openupgrader_migration_id": cls.migration.id,
            }
        )

    def test_base_pip_install_uses_default_index_and_constraints(self):
        process = Mock(returncode=0)
        process.communicate.return_value = (b"", b"")
        config_class = type(self.config)
        with patch.object(
            config_class,
            "_get_odoo_requirements_file",
            return_value="/tmp/odoo-requirements.txt",
        ), patch.object(config_class, "_record_addon_requirements"), patch.object(
            config_class, "_get_installed_addon_requirements", return_value=[]
        ), patch.object(config_class, "_write_uv_pyproject"), patch.object(
            config_class, "_get_pip_extra_index_url", return_value=""
        ), patch(
            "odoo.addons.openupgrader.models.openupgrader_config.Popen",
            return_value=process,
        ) as popen_mock:
            result = BaseOpenupgraderConfig.install_pip_modules(self.config, ["sale"])
        self.assertEqual(result, {"sale": "installed"})
        command = popen_mock.call_args[0][0]
        self.assertIn("--constraints /tmp/odoo-requirements.txt", command)
        self.assertIn("--overrides", command)
        self.assertIn("--upgrade-package odoo13-addon-sale", command)
        self.assertNotIn(" --upgrade ", command)
        self.assertIn("odoo13-addon-sale", command)
        self.assertNotIn("--default-index", command)
        self.assertNotIn("--index ", command)

    def test_base_has_no_private_index(self):
        self.assertFalse(BaseOpenupgraderConfig._get_pip_extra_index_url(self.config))
        self.assertFalse(BaseOpenupgraderConfig._get_pip_index_strategy(self.config))

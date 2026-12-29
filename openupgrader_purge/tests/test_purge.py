import os
import subprocess
import tempfile
from unittest.mock import patch

from odoo.tests.common import SavepointCase, tagged

from odoo.addons.openupgrader_purge import purge as purge_module
from odoo.addons.openupgrader_purge.models import (
    openupgrader_migration as migration_module,
)


@tagged("post_install", "-at_install")
class PurgeTest(SavepointCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.migration = cls.env["openupgrader.migration"].create(
            {
                "folder": "/tmp/openupgrader_test_migration",
            }
        )

    def test_mail_purge_also_purges_attachments(self):
        """The whole purge is delegated to the standalone purge module."""
        migration_class = type(self.migration)
        with patch.object(
            migration_module.purge,
            "get_module_model_names",
            return_value=["old.model"],
        ), patch.object(
            migration_class, "_get_migrated_db_name", return_value="x_migrate"
        ), patch.object(
            migration_class, "_wait_active_module_operation"
        ) as wait_mock, patch.object(
            migration_module.purge, "purge_data"
        ) as purge_mock:
            self.migration._purge_mail_data(["old_module"])
        wait_mock.assert_called_once_with("x_migrate")
        self.assertEqual(purge_mock.call_args[0][:2], ("x_migrate", ["old.model"]))
        self.assertEqual(purge_mock.call_args[1]["label"], ["old_module"])

    def test_attachment_purge_is_batched_and_marks_the_filestore(self):
        """Deleted attachment files go to the filestore GC checklist."""
        batches = [
            subprocess.CompletedProcess([], 0, "2\n", ""),
            subprocess.CompletedProcess([], 0, "2|ab/aaa,cd/bbb\n", ""),
            subprocess.CompletedProcess([], 0, "0|\n", ""),
        ]
        with tempfile.TemporaryDirectory() as checklist, patch.object(
            purge_module.subprocess, "run", side_effect=batches
        ) as run_mock:
            deleted = purge_module.purge_attachments(
                "x_migrate", ["fatturapa.attachment"], "", checklist
            )
            self.assertTrue(os.path.isfile(os.path.join(checklist, "ab", "aaa")))
            self.assertTrue(os.path.isfile(os.path.join(checklist, "cd", "bbb")))
        self.assertEqual(deleted, 2)
        command = run_mock.call_args_list[1][0][0][0]
        self.assertIn("DELETE FROM ir_attachment", command)
        self.assertIn("res_model IN ('fatturapa.attachment')", command)
        self.assertIn("LIMIT %s" % purge_module.ATTACHMENT_PURGE_BATCH_SIZE, command)

import base64
import glob
import importlib.util
import json
import logging
import os
import platform
import re
import shutil
import time
from subprocess import PIPE, STDOUT, CalledProcessError, Popen, run

import yaml

from odoo import _, api, fields, models, release
from odoo.exceptions import ValidationError
from odoo.tools.safe_eval import safe_eval

from .tools import (
    _get_install_failed_modules_from_migration_state_file,
    _get_migration_retry_number_from_migration_state_file,
    _get_retry_number_from_migration_state_file,
    _set_odoorc,
    _update_migration_state_file,
)

logger = logging.getLogger(__name__)


def _get_env_for_subprocess(folder, py_version, extra_index_url=None):
    env_for_subprocess = os.environ.copy()
    env_folder = os.path.join(folder, ".venv")
    env_for_subprocess["VIRTUAL_ENV"] = env_folder
    env_for_subprocess["UV_PROJECT_ENVIRONMENT"] = env_folder
    # uv 0.13.0 switched to a stricter tar backend that rejects old, but
    # valid, source distributions such as PyPDF2 1.26.0 (a pinned Odoo 14
    # requirement). Keep the legacy backend so those sdists can still be
    # extracted; users can opt out by setting the variable explicitly.
    env_for_subprocess.setdefault("UV_LEGACY_TAR_BACKEND", "1")
    env_for_subprocess["PYTHONPATH"] = os.path.join(env_folder, "bin", "python")
    if extra_index_url:
        env_for_subprocess["UV_INDEX"] = extra_index_url
        env_for_subprocess["PIP_EXTRA_INDEX_URL"] = extra_index_url
    env_for_subprocess["PATH"] = ":".join(
        [
            env_folder,
            os.path.join(env_folder, "bin"),
            "/bin",
            "/usr/bin",
            "/usr/local/bin",
            os.path.join(os.path.expanduser("~"), ".local", "bin"),
        ]
    )
    env_for_subprocess["PWD"] = env_folder
    python_root = os.path.join(
        env_folder, "lib", f"python{'.'.join(py_version.split('.')[:2])}"
    )
    if os.path.isdir(python_root):
        env_for_subprocess["LIBRARY_ROOTS"] = python_root
    return env_for_subprocess


def _create_python_venv(venv_path, py_version, extra_index_url=None):
    subprocess_env = _get_env_for_subprocess(venv_path, py_version, extra_index_url)
    # Copy some pip configuration files that could exist in local to the python venv
    if not os.path.isdir(venv_path):
        run([f"mkdir -p {venv_path}"], shell=True)
    uv_path = shutil.which("uv") or os.path.join(
        os.path.expanduser("~"), ".local", "bin", "uv"
    )
    if not os.path.isfile(uv_path):
        logger.info("uv not found, installing it for the Odoo user")
        try:
            # uv 0.14 removed UV_LEGACY_TAR_BACKEND; 0.13.9 still extracts
            # old sdists such as PyPDF2 1.26.0 required by Odoo 14.
            run(
                "curl -LsSf https://astral.sh/uv/0.13.9/install.sh | sh",
                shell=True,
                check=True,
            )
        except CalledProcessError as exc:
            logger.warning("Unable to install uv: %s", exc)
        uv_path = os.path.join(os.path.expanduser("~"), ".local", "bin", "uv")
    if not os.path.isfile(uv_path):
        raise ValidationError(
            _("uv is not installed, please install it first: %s") % uv_path
        )
    subprocess_env["PATH"] = os.path.dirname(uv_path) + ":" + subprocess_env["PATH"]
    commands = []
    pyprojecttoml_path = os.path.join(venv_path, "pyproject.toml")
    if not os.path.isfile(pyprojecttoml_path):
        commands.append(
            f"uv init --directory {venv_path} --python 'python=={py_version}'"
        )
    if not os.path.isfile(os.path.join(venv_path, ".venv", "bin")):
        commands.append(f"uv venv --clear --python {py_version}")
    if commands:
        for command in commands:
            run(
                command,
                shell=True,
                cwd=venv_path,
                env=subprocess_env,
            )
    return subprocess_env


class AutoInstallModule(models.Model):
    _name = "auto.install.module"
    _description = "AutoInstall Module"
    _order = "name"

    name = fields.Text(string="Technical Name of Installed Module", required=True)
    sequence = fields.Integer(string="SQL Sequence")
    auto_openupgrade_config_id = fields.Many2one(
        comodel_name="openupgrader.config",
    )
    rename_openupgrade_config_id = fields.Many2one(
        comodel_name="openupgrader.config",
    )
    module_to_install_name = fields.Text(
        string="Technical Name of Module To Install",
        required=True,
    )


class ModuleName(models.Model):
    _name = "module.name"
    _description = "Module name"
    _order = "name"

    name = fields.Text(string="Module Technical Name", required=True)

    _sql_constraints = [
        (
            "name_unique",
            "unique(name)",
            "This module already exists!",
        ),
    ]


class PipRequirement(models.Model):
    _name = "pip.requirement"
    _description = "Pip requirement"
    _order = "name"

    name = fields.Text(string="Pip requirement", required=True)

    _sql_constraints = [
        (
            "name_unique",
            "unique(name)",
            "This module already exists!",
        ),
    ]


class SqlUpdateCommand(models.Model):
    _name = "sql.update.command"
    _description = "SQL Update Command"
    _order = "sequence, id"

    name = fields.Text(string="SQL Command", required=True)
    sequence = fields.Integer(string="SQL Sequence")
    openupgrade_after_config_id = fields.Many2one(
        comodel_name="openupgrader.config",
    )
    openupgrade_before_config_id = fields.Many2one(
        comodel_name="openupgrader.config",
    )


class PythonUpdateCommand(models.Model):
    _name = "python.update.command"
    _description = "Python Update Command"
    _order = "sequence, id"

    name = fields.Text(
        string="Python code",
        required=True,
        help="Python code executed with 'odoo shell' on the migrated database, "
        "using the Odoo/Python environment of this configuration. The code "
        "has 'env' available and is committed when it succeeds, without "
        "needing 'env.cr.commit()'.",
    )
    sequence = fields.Integer(string="Python Sequence")
    before_migration = fields.Boolean(
        string="Before migration",
        help="Run before the migration to the next version instead of after "
        "the migration to this version.",
    )
    openupgrade_config_id = fields.Many2one(
        comodel_name="openupgrader.config",
        ondelete="cascade",
    )


class OpenupgraderConfig(models.Model):
    _name = "openupgrader.config"
    _description = "OpenUpgrader config"

    def _get_pip_extra_index_url(self):
        """Return the extra pip index URL to pass to uv, if configured.

        The base module always installs from the default PyPI index; the
        private index is provided by ``openupgrader_private_pip``.
        """
        return ""

    def _get_pip_index_strategy(self):
        """Return the uv index strategy for multiple indexes, if needed."""
        return ""

    name = fields.Selection(
        string="Odoo Version name",
        selection=[
            ("7.0", "7.0"),
            ("8.0", "8.0"),
            ("9.0", "9.0"),
            ("10.0", "10.0"),
            ("11.0", "11.0"),
            ("12.0", "12.0"),
            ("13.0", "13.0"),
            ("14.0", "14.0"),
            ("15.0", "15.0"),
            ("16.0", "16.0"),
            ("17.0", "17.0"),
            ("18.0", "18.0"),
            ("19.0", "19.0"),
        ],
        required=True,
        translate=False,
    )
    openupgrader_migration_id = fields.Many2one(
        comodel_name="openupgrader.migration",
        string="Odoo Migration",
        required=True,
        ondelete="cascade",
        default=lambda self: self.env["openupgrader.migration"].search([], limit=1),
    )
    python_version = fields.Char(required=True, default="3.7.16")
    odoo_is_openupgrade = fields.Boolean(
        string="Odoo is Openupgrade",
        compute="_compute_odoo_is_openupgrade",
        store=True,
    )
    module_installed_ids = fields.Many2many(
        comodel_name="module.name",
        relation="installed_module_rel",
        column1="config_id",
        column2="installed_module_id",
        string="Modules to be installed",
        compute="_compute_module_installed_ids",
        copy=False,
        store=True,
        readonly=False,
    )
    odoo_repo_id = fields.Many2one(
        comodel_name="remote.repo",
        string="Odoo Repository",
        domain=[("is_odoo", "=", True)],
    )
    pip_requirement_ids = fields.Many2many(
        comodel_name="pip.requirement",
        relation="pip_requirement_rel",
        column1="config_id",
        column2="pip_requirement_id",
        string="Pip Requirements",
    )
    odoo_pip_requirement_ids = fields.Many2many(
        comodel_name="pip.requirement",
        relation="odoo_pip_requirement_rel",
        column1="config_id",
        column2="odoo_pip_requirement_id",
        string="Odoo Pip Requirements",
        help="Extra Odoo modules to be installed via pip",
        ondelete="cascade",
        copy=False,
    )
    sql_after_migration_command_ids = fields.One2many(
        comodel_name="sql.update.command",
        inverse_name="openupgrade_after_config_id",
        string="SQL after commands",
        copy=False,
    )
    sql_before_migration_command_ids = fields.One2many(
        comodel_name="sql.update.command",
        inverse_name="openupgrade_before_config_id",
        string="SQL before commands",
        copy=False,
    )
    python_command_ids = fields.One2many(
        comodel_name="python.update.command",
        inverse_name="openupgrade_config_id",
        string="Python commands",
        help="Python code executed on the migrated database before/after the "
        "migration (see the 'Before migration' flag on every command).",
        copy=False,
    )
    module_auto_install_ids = fields.One2many(
        comodel_name="auto.install.module",
        inverse_name="auto_openupgrade_config_id",
        string="Auto installed modules after migration",
        help="List of modules to install if there is another module installed.\n"
        "This list is auto filled with modules from openupgrade apriori.py and "
        "custom list in openupgrader yml configuration file if uploaded.",
        copy=False,
    )
    renamed_module_ids = fields.One2many(
        comodel_name="auto.install.module",
        inverse_name="rename_openupgrade_config_id",
        string="Renamed modules",
        help="List of modules to rename if there is another module installed.\n"
        "This list is auto filled with modules from openupgrade apriori.py and "
        "custom list in openupgrader yml configuration file if uploaded.",
        copy=False,
    )
    module_to_delete_after_migration_ids = fields.Many2many(
        comodel_name="module.name",
        relation="delete_module_rel",
        column1="delete_current_module_id",
        column2="delete_module_id",
        string="Modules to delete after migration",
        help="List of modules to delete",
        ondelete="cascade",
        copy=False,
    )
    module_to_uninstall_after_migration_ids = fields.Many2many(
        comodel_name="module.name",
        relation="uninstall_after_module_rel",
        column1="uninstall_after_current_module_id",
        column2="uninstall_after_module_id",
        string="Module to uninstall after migration",
        ondelete="cascade",
        copy=False,
    )
    module_to_uninstall_before_migration_ids = fields.Many2many(
        comodel_name="module.name",
        relation="uninstall_before_module_rel",
        column1="uninstall_before_current_module_id",
        column2="uninstall_before_module_id",
        string="Module to uninstall before migration",
        ondelete="cascade",
        copy=False,
    )
    core_modules = fields.Text()
    not_autoinstallable_modules = fields.Text()
    env_state = fields.Selection(
        selection=[
            ("draft", "Draft"),
            ("updating", "Updating"),
            ("updated", "Updated"),
        ],
        default="draft",
    )
    env_update_date = fields.Datetime()

    @staticmethod
    def _extract_package_name(requirement):
        return (
            requirement.split("==")[0]
            .split(">")[0]
            .split("<")[0]
            .split("~")[0]
            .split("!")[0]
            .split(";")[0]
            .split("[")[0]
            .split("@")[0]
            .strip()
            .lower()
        )

    @staticmethod
    def _toml_string(value):
        """Encode a value as a TOML basic string (JSON escaping is valid)."""
        return json.dumps(value)

    @staticmethod
    def _read_requirements_file(requirements_path):
        """Return the package requirement lines of a requirements file."""
        requirements = []
        if not requirements_path or not os.path.isfile(requirements_path):
            return requirements
        with open(requirements_path, "r") as req_file:
            for line in req_file:
                line = line.split("#")[0].strip()
                # keep package requirements only, skip pip options (--index-url,
                # -r, ...)
                if not line or line.startswith("-"):
                    continue
                requirements.append(line)
        return requirements

    def _get_addon_requirements_path(self, venv_path):
        return os.path.join(venv_path, ".openupgrader_addons.txt")

    def _get_addon_requirements(self, venv_path):
        """Return the pip requirements of the addons installed in the env."""
        path = self._get_addon_requirements_path(venv_path)
        if not os.path.isfile(path):
            return []
        with open(path, "r") as addon_file:
            return [line.strip() for line in addon_file if line.strip()]

    def _record_addon_requirements(self, venv_path, requirements):
        """Persist addon requirements so they survive a plain ``uv sync``."""
        existing = set(self._get_addon_requirements(venv_path))
        new_requirements = [
            requirement
            for requirement in requirements
            if requirement and requirement not in existing
        ]
        if not new_requirements:
            return
        with open(self._get_addon_requirements_path(venv_path), "a") as addon_file:
            addon_file.write("\n".join(new_requirements) + "\n")

    def _write_uv_pyproject(self, venv_path, odoo_path):
        """Write a complete ``pyproject.toml`` so ``uv sync`` can manage the env.

        ``uv init`` only creates a stub project without dependencies, so a
        plain ``uv sync`` would remove every installed package. The project is
        made self contained by declaring the OpenUpgrade/Odoo requirements, the
        configured pip requirements, the addons installed in the environment
        and Odoo itself (from its local checkout) as dependencies.
        """
        openupgrade_path = os.path.join(venv_path, "odoo")
        openupgrade_requirements = self._read_requirements_file(
            os.path.join(openupgrade_path, "requirements.txt")
        )
        odoo_requirements = self._read_requirements_file(
            os.path.join(odoo_path, "requirements.txt")
        )
        pip_requirements = self.pip_requirement_ids.mapped("name") or []
        # keep the first occurrence of a requirement and let the explicitly
        # configured pip requirements win over the requirements files
        seen_requirements = set()
        dependencies = []
        for requirement in (
            pip_requirements
            + openupgrade_requirements
            + odoo_requirements
            + self._get_installed_addon_requirements(venv_path)
            + self._get_addon_requirements(venv_path)
        ):
            package_name = self._extract_package_name(requirement)
            if package_name and package_name not in seen_requirements:
                seen_requirements.add(package_name)
                dependencies.append(requirement)
        # Odoo is installed in editable mode from its local checkout: it is not
        # published on PyPI, so its version can not be resolved from an index
        dependencies.append("odoo")
        # Override the versions coming from the requirements files to avoid
        # libraries mismatch, the same way the old uv pip install did.
        pip_requirements_names = {
            self._extract_package_name(requirement) for requirement in pip_requirements
        }
        override_dependencies = [
            requirement
            for requirement in odoo_requirements
            if self._extract_package_name(requirement) not in pip_requirements_names
        ]
        override_dependencies.extend(pip_requirements)
        lines = [
            "[project]",
            "name = %s" % self._toml_string("openupgrade%s" % self.name),
            'version = "0.1.0"',
            "requires-python = %s" % self._toml_string(">=%s" % self.python_version),
            "dependencies = [",
        ]
        for dependency in dependencies:
            lines.append("    %s," % self._toml_string(dependency))
        lines.append("]")
        lines.append("")
        lines.append("[tool.uv]")
        # the project itself is not a package, only its dependencies matter
        lines.append("package = false")
        index_strategy = self._get_pip_index_strategy()
        if index_strategy:
            lines.append(f"index-strategy = {self._toml_string(index_strategy)}")
        if override_dependencies:
            lines.append("override-dependencies = [")
            for dependency in override_dependencies:
                lines.append("    %s," % self._toml_string(dependency))
            lines.append("]")
        lines.append("")
        lines.append("[tool.uv.sources]")
        lines.append(
            "odoo = { path = %s, editable = true }"
            % self._toml_string(os.path.relpath(odoo_path, venv_path))
        )
        with open(os.path.join(venv_path, "pyproject.toml"), "w") as pyproject_file:
            pyproject_file.write("\n".join(lines) + "\n")
        return dependencies

    @staticmethod
    def _get_uv_sync_log_path(venv_path):
        return os.path.join(venv_path, "uv-sync.log")

    def _get_uv_sync_log_tail(self, venv_path, max_chars=4000):
        """Return the last lines of the ``uv sync`` log for diagnostics."""
        try:
            with open(self._get_uv_sync_log_path(venv_path), "r") as log_file:
                return log_file.read()[-max_chars:].strip()
        except (OSError, UnicodeDecodeError):
            return ""

    def _is_uv_env_installed(self, venv_path):
        """Return True when Odoo itself is installed in the uv environment."""
        site_packages = self._get_venv_site_packages(venv_path, self.python_version)
        if not site_packages:
            return False
        return "odoo" in self._get_installed_versions(site_packages)

    def _sync_uv_env(self, venv_path, subprocess_env=None):
        """Create/update the virtualenv from the project ``pyproject.toml``.

        ``uv`` aborts with ``SIGABRT`` (exit code 134) when it can not write
        to its stderr, for example when Odoo stderr is a closed/non-blocking
        pipe, or when the disk/quota is exhausted (astral-sh/uv#22170,
        astral-sh/uv#22278). Redirecting the output to a regular log file
        makes those writes blocking and persistent, and also gives a useful
        error message instead of a bare return code. Aborts are retried since
        a transient network/entropy failure can also produce ``SIGABRT``
        (astral-sh/uv#21743).
        """
        if subprocess_env is None:
            subprocess_env = _get_env_for_subprocess(
                venv_path, self.python_version, self._get_pip_extra_index_url()
            )
        uv_env = subprocess_env.copy()
        if platform.machine().lower() in ("aarch64", "arm64"):
            # AWS-LC uses the aarch64 RNDR instruction without retrying a
            # transient failure, which aborts uv during TLS handshakes.
            uv_env.setdefault("OPENSSL_armcap", "~0x20000")
        log_path = self._get_uv_sync_log_path(venv_path)
        process = None
        for attempt in range(1, 4):
            try:
                log_file = open(log_path, "w")
            except OSError:
                # never let an unwritable log turn into an inherited,
                # possibly broken, stderr: discard the output instead
                log_file = open(os.devnull, "w")
            try:
                process = run(
                    "uv sync",
                    cwd=venv_path,
                    shell=True,
                    env=uv_env,
                    stdout=log_file,
                    stderr=STDOUT,
                )
            finally:
                log_file.close()
            if process.returncode == 0:
                return process
            output = self._get_uv_sync_log_tail(venv_path)
            logger.warning(
                "uv sync failed in %s (attempt %s/3, code %s)%s",
                venv_path,
                attempt,
                process.returncode,
                "\n%s" % output if output else "",
            )
            if process.returncode not in (134, -6) or attempt == 3:
                break
            time.sleep(attempt * 2)
        return process

    def get_migration_state_from_file(self):
        return self.openupgrader_migration_id.get_migration_state_from_file([self.name])

    def update_migration_state_file(
        self,
        state=None,
        env_state=None,
        env_update_date=None,
        date_started=None,
        uninstall_modules_retry_number=None,
        migration_retry_number=None,
        install_failed_modules=None,
    ):
        file_path = self.openupgrader_migration_id._default_migration_state_path()
        _update_migration_state_file(
            file_path,
            self.name,
            state=state,
            date_started=date_started,
            env_state=env_state,
            env_update_date=env_update_date,
            uninstall_modules_retry_number=uninstall_modules_retry_number,
            migration_retry_number=migration_retry_number,
            install_failed_modules=install_failed_modules,
        )

    def get_uninstall_modules_retry_number(self):
        """Get the number of retries done to uninstall pending modules."""
        file_path = self.openupgrader_migration_id._default_migration_state_path()
        return _get_retry_number_from_migration_state_file(file_path, self.name)

    def increment_uninstall_modules_retry_number(self):
        """Increment and persist the retry number for pending modules removal."""
        uninstall_modules_retry_number = self.get_uninstall_modules_retry_number() + 1
        self.update_migration_state_file(
            uninstall_modules_retry_number=uninstall_modules_retry_number
        )
        return uninstall_modules_retry_number

    def reset_uninstall_modules_retry_number(self):
        """Reset the retry number for pending modules removal."""
        self.update_migration_state_file(uninstall_modules_retry_number=0)

    def get_migration_retry_number(self):
        """Get the number of retries done for a failed migration step."""
        file_path = self.openupgrader_migration_id._default_migration_state_path()
        return _get_migration_retry_number_from_migration_state_file(
            file_path, self.name
        )

    def increment_migration_retry_number(self):
        """Increment and persist the retry number of a failed migration step.

        The counter is bounded by the auto-migration cron so that a
        deterministic failure does not loop forever.
        """
        migration_retry_number = self.get_migration_retry_number() + 1
        self.update_migration_state_file(migration_retry_number=migration_retry_number)
        return migration_retry_number

    def reset_migration_retry_number(self):
        """Reset the retry number of a failed migration step."""
        self.update_migration_state_file(migration_retry_number=0)

    def get_install_failed_modules(self):
        """Get the modules of this version whose installation failed.

        :return: dict ``{module_name: number of failed attempts}``
        """
        self.ensure_one()
        file_path = self.openupgrader_migration_id._default_migration_state_path()
        return _get_install_failed_modules_from_migration_state_file(
            file_path, self.name
        )

    def set_install_failed_modules(self, install_failed_modules):
        """Persist the modules of this version whose installation failed.

        The mapping is kept in the migration state file so that a module that
        hangs (or raises) during the after-migration installation is retried a
        bounded number of times instead of blocking the whole migration.
        """
        self.ensure_one()
        self.update_migration_state_file(install_failed_modules=install_failed_modules)

    _sql_constraints = [
        (
            "version_unique",
            "unique(name)",
            "This Odoo version already exists!",
        ),
    ]

    @api.depends("name")
    def _compute_odoo_is_openupgrade(self):
        for record in self:
            if float(record.name) < 14:
                record.odoo_is_openupgrade = True
            else:
                record.odoo_is_openupgrade = False

    def _search_create_module(self, module_name):
        module_id = self.env["module.name"].search(
            [
                ("name", "=", module_name),
            ]
        )
        if not module_id:
            module_id = self.env["module.name"].create({"name": module_name})
            # ensure data is committed to db to avoid duplication
            module_id.flush()
        return module_id

    def _get_core_modules(self, odoo_path=None):
        """Return the modules shipped with the target Odoo version.

        When ``odoo_path`` is not provided, resolve the path of the target
        Odoo checkout. If it is not available, fall back to the stored
        ``core_modules`` field, which is filled when the environment is
        created.
        """
        self.ensure_one()
        if odoo_path is None:
            venv_path = os.path.join(
                self.openupgrader_migration_id.folder, f"openupgrade{self.name}"
            )
            odoo_path = (
                os.path.join(venv_path, "odoo")
                if self.odoo_is_openupgrade
                else os.path.join(venv_path, "repos", "odoo")
            )
            if not os.path.isdir(os.path.join(odoo_path, "addons")):
                if self.core_modules:
                    return set(safe_eval(self.core_modules))
                return set()
        odoo_addons_path = os.path.join(odoo_path, "addons")
        res = {"base"}
        if os.path.isdir(odoo_addons_path):
            for module in os.listdir(odoo_addons_path):
                if os.path.isfile(
                    os.path.join(odoo_addons_path, module, "__manifest__.py")
                ):
                    res.add(module)
        return res

    @api.depends(
        "name",
        "module_auto_install_ids",
        "renamed_module_ids",
        "module_to_uninstall_before_migration_ids",
        "module_to_uninstall_after_migration_ids",
        "module_to_delete_after_migration_ids",
    )
    def _compute_module_installed_ids(self):  # noqa: C901
        for config in self:
            if config.name:
                if config.name == release.version:
                    # get current installed modules as this is the initial version
                    # n.b. we can go through all the dependencies of the installed
                    # modules as it is the working instance
                    installed_modules = self.env["ir.module.module"].search(
                        [
                            ("state", "in", ["installed", "to upgrade"]),
                        ]
                    )
                    new_module_installed_ids = self.env["module.name"]
                    for module in installed_modules:
                        module_names = module.mapped("name")
                        if module.dependencies_id:
                            module_names += module.dependencies_id.mapped(
                                "depend_id.name"
                            )
                        for module_name in module_names:
                            module_id = self._search_create_module(module_name)
                            new_module_installed_ids |= module_id
                else:
                    new_module_installed = []
                    previous_config = self.search(
                        [("name", "=", str(float(config.name) - 1))]
                    )
                    new_module_installed_ids = previous_config.module_installed_ids
                    # Add modules renamed or auto-installed in previous version
                    for renamed_module in previous_config.renamed_module_ids:
                        if renamed_module.name in new_module_installed_ids.mapped(
                            "name"
                        ):
                            new_module_installed_ids |= self._search_create_module(
                                renamed_module.module_to_install_name
                            )
                    for auto_install_module in previous_config.module_auto_install_ids:
                        if auto_install_module.name in new_module_installed_ids.mapped(
                            "name"
                        ):
                            new_module_installed_ids |= self._search_create_module(
                                auto_install_module.module_to_install_name
                            )
                    new_module_installed_ids -= (
                        previous_config.module_to_uninstall_after_migration_ids
                    )
                    new_module_installed_ids -= (
                        previous_config.module_to_delete_after_migration_ids
                    )
                    new_module_installed_ids -= (
                        previous_config.module_to_uninstall_before_migration_ids
                    )
                    # add new modules to install
                    for module_auto_install in config.module_auto_install_ids:
                        if module_auto_install.name in new_module_installed_ids.mapped(
                            "name"
                        ):
                            new_module_installed.append(
                                module_auto_install.module_to_install_name
                            )
                    # add new modules to install
                    for renamed_module in config.renamed_module_ids:
                        if renamed_module.name in new_module_installed_ids.mapped(
                            "name"
                        ):
                            new_module_installed.append(
                                renamed_module.module_to_install_name
                            )
                    # add current modules except modules to uninstall before migration
                    for module in new_module_installed_ids.mapped("name"):
                        if (
                            module
                            not in config.module_to_uninstall_before_migration_ids.mapped(  # noqa
                                "name"
                            )
                        ):
                            new_module_installed.append(module)
                    for module_name in new_module_installed:
                        module_id = self._search_create_module(module_name)
                        new_module_installed_ids |= module_id
                new_module_installed_ids -= (
                    config.module_to_uninstall_after_migration_ids
                )
                new_module_installed_ids -= config.module_to_delete_after_migration_ids
                new_module_installed_ids -= (
                    config.module_to_uninstall_before_migration_ids
                )
                config.module_installed_ids = new_module_installed_ids
            else:
                config.module_installed_ids = False

    def button_update_env(self):
        self.ensure_one()
        self.env_state = "updating"
        self.update_migration_state_file(
            env_state="updating",
        )
        self.button_create_env()

    def button_recreate_env(self):
        self.ensure_one()
        self.button_delete_env()
        self.button_create_env()

    def button_delete_env(self):
        # Remove the folder and re-create a clean virtual environment
        self.ensure_one()
        venv_folder = os.path.join(
            self.openupgrader_migration_id.folder, f"openupgrade{self.name}"
        )
        if os.path.isdir(venv_folder):
            shutil.rmtree(venv_folder, ignore_errors=True)
            self.env_state = "draft"
            self.update_migration_state_file(
                env_state="draft",
            )

    def _get_odoo_executable(self, venv_path):
        """Return the path of the Odoo server executable for this version.

        It mirrors the path used when starting the environment, so that an
        environment can be validated before it is marked as ``updated``.
        """
        version_float = float(self.name)
        if version_float < 10:
            return os.path.join(venv_path, "odoo", "openerp-server")
        if version_float < 14:
            return os.path.join(venv_path, "odoo", "odoo-bin")
        return os.path.join(venv_path, "repos", "odoo", "odoo-bin")

    def button_create_env(self):
        self.ensure_one()
        _migration_state, env_state, _version = self.get_migration_state_from_file()
        if env_state == "updated" or self.env_state == "updated":
            return
        openupgrader_migration = self.openupgrader_migration_id
        odoo_is_openupgrade = self.odoo_is_openupgrade
        # Odoo is OpenUpgrade until v. 13.0, from v. 14.0 Odoo is in ./<version/odoo
        # install odoo Openupgrade repo, from v. 14.0 it contains only migration script
        if openupgrader_migration:
            venv_path = os.path.join(
                openupgrader_migration.folder, f"openupgrade{self.name}"
            )
            subprocess_env = _create_python_venv(
                venv_path, self.python_version, self._get_pip_extra_index_url()
            )
            _set_odoorc(venv_path, self)
            openupgrade_path = os.path.join(venv_path, "odoo")
            odoo_path = (
                openupgrade_path
                if odoo_is_openupgrade
                else (os.path.join(venv_path, "repos", "odoo"))
            )
            if not os.path.isdir(openupgrade_path):
                run(
                    [
                        f"git clone --single-branch --depth 1 -b {self.name} "
                        f"{openupgrader_migration.openupgrade_repo} odoo"
                    ],
                    cwd=venv_path,
                    shell=True,
                )
            else:
                run(
                    [f"git pull origin {self.name} --rebase"],
                    cwd=openupgrade_path,
                    shell=True,
                )

            if not odoo_is_openupgrade:
                # install odoo repo separately
                openupgrader_migration.install_repo(
                    self.odoo_repo_id,
                    self.odoo_repo_id.remote_branch or self.name,
                    odoo_path,
                )
            # Turn the environment into a proper uv project (dependencies,
            # local Odoo source and version overrides) and install it with
            # ``uv sync`` so that running ``uv sync`` again keeps it coherent.
            self._write_uv_pyproject(venv_path, odoo_path)
            initial_sync_process = self._sync_uv_env(venv_path, subprocess_env)

            core_modules = self._get_core_modules(odoo_path)
            self.core_modules = str(set(core_modules))
            odoo_modules_to_install_via_pip = [
                name
                for name in self.module_installed_ids.mapped("name")
                if name not in core_modules
            ]
            if self.odoo_pip_requirement_ids:
                odoo_modules_to_install_via_pip.extend(
                    self.odoo_pip_requirement_ids.mapped("name")
                )
            if self.module_auto_install_ids:
                odoo_modules_to_install_via_pip += [
                    auto_install.module_to_install_name
                    for auto_install in self.module_auto_install_ids
                    if auto_install.name in self.module_installed_ids.mapped("name")
                ]
            if self.renamed_module_ids:
                odoo_modules_to_install_via_pip += [
                    renamed_module.module_to_install_name
                    for renamed_module in self.renamed_module_ids
                    if renamed_module.name in self.module_installed_ids.mapped("name")
                ]
            self.install_pip_modules(odoo_modules_to_install_via_pip)
            # Include the addons installed with uv pip in the project and
            # refresh the environment so a plain ``uv sync`` keeps them.
            sync_process = self._sync_uv_env(venv_path, subprocess_env)
            # Never mark a broken environment as updated: a missing Odoo
            # executable or a failed ``uv sync`` must surface immediately
            # instead of failing later when the migration is started.
            odoo_executable = self._get_odoo_executable(venv_path)
            uv_sync_failed = bool(sync_process and sync_process.returncode != 0)
            if (
                sync_process
                and sync_process.returncode in (134, -6)
                and (
                    (initial_sync_process and initial_sync_process.returncode == 0)
                    or self._is_uv_env_installed(venv_path)
                )
                and os.path.isfile(os.path.join(venv_path, ".venv", "bin", "python"))
                and os.path.isfile(odoo_executable)
            ):
                # The first sync created a complete environment; only the
                # final refresh of the addon requirements was aborted by uv.
                # The packages are already installed, so the environment is
                # usable and the migration can proceed.
                logger.warning(
                    "uv sync aborted while refreshing the addons in %s, but "
                    "the environment is usable; see %s",
                    venv_path,
                    self._get_uv_sync_log_path(venv_path),
                )
                uv_sync_failed = False
            if uv_sync_failed or not os.path.isfile(odoo_executable):
                if sync_process:
                    error_message = _(
                        "Environment for version %(version)s is not usable: "
                        "'uv sync' exited with code %(returncode)s and the Odoo "
                        "executable '%(executable)s' %(state)s."
                    ) % {
                        "version": self.name,
                        "returncode": sync_process.returncode,
                        "executable": odoo_executable,
                        "state": _("is missing")
                        if not os.path.isfile(odoo_executable)
                        else _("exists"),
                    }
                else:
                    error_message = _(
                        "Environment for version %(version)s is not usable: "
                        "the Odoo executable '%(executable)s' is missing."
                    ) % {
                        "version": self.name,
                        "executable": odoo_executable,
                    }
                uv_sync_output = (
                    self._get_uv_sync_log_tail(venv_path) if sync_process else ""
                )
                if uv_sync_output:
                    error_message += "\n\n%s" % uv_sync_output
                raise ValidationError(error_message)
            env_update_date = fields.Datetime.now()
            self.write(
                {
                    "env_state": "updated",
                    "env_update_date": env_update_date,
                }
            )
            self.update_migration_state_file(
                env_state="updated",
                env_update_date=env_update_date.strftime("%Y-%m-%d %H:%M:%S"),
            )

    def button_sync_env(self):
        """Synchronize the virtualenv with the project dependencies.

        Runs ``uv sync`` against the environment created by
        :meth:`button_create_env`, so that the installed packages match the
        project ``pyproject.toml``.
        """
        self.ensure_one()
        venv_path = os.path.join(
            self.openupgrader_migration_id.folder, f"openupgrade{self.name}"
        )
        if not os.path.isdir(os.path.join(venv_path, ".venv", "bin")):
            # no environment yet, create it from scratch
            self.button_create_env()
            return
        subprocess_env = _get_env_for_subprocess(
            venv_path, self.python_version, self._get_pip_extra_index_url()
        )
        openupgrade_path = os.path.join(venv_path, "odoo")
        odoo_path = (
            openupgrade_path
            if self.odoo_is_openupgrade
            else os.path.join(venv_path, "repos", "odoo")
        )
        self._write_uv_pyproject(venv_path, odoo_path)
        self._sync_uv_env(venv_path, subprocess_env)

    @api.model_create_multi
    def create(self, vals_list):
        res = super().create(vals_list)
        res.action_load_config()
        return res

    @staticmethod
    def _parse_python_command(command):
        """Normalise one item of the ``python_commands`` YML key.

        Accepted forms::

            - code: |
                env["res.company"].search([])   # executed after
              before: false
            - before: |
                env["..."].search([])           # shorthand
            - after: |
                env["..."].search([])           # shorthand
            - |
              env["..."].search([])               # plain string, after

        :return: ``(code, before_migration)`` or ``None`` when invalid
        """
        if isinstance(command, str):
            return (command, False) if command.strip() else None
        if not isinstance(command, dict):
            return None
        code = command.get("code") or command.get("python") or command.get("command")
        before = command.get("before_migration", command.get("before"))
        after = command.get("after")
        if isinstance(before, str):
            return before, True
        if isinstance(after, str):
            return after, False
        if code:
            when = command.get("when")
            before_migration = bool(before)
            if when in ("before", "after"):
                before_migration = when == "before"
            return code, before_migration
        return None

    def _get_python_commands(self, before_migration):
        """Return the python commands to run before/after the migration."""
        return self.python_command_ids.filtered(
            lambda command: command.before_migration == before_migration
        )

    def action_load_config(self):  # noqa: C901
        version_name = self.name
        recipes = self.load_config_file()
        recipe_data = None
        if recipes:
            recipe_data = recipes.get(version_name)
            if recipe_data is None:
                # The yml does not describe this version: leave the existing
                # configuration untouched instead of failing on the lookup.
                logger.info(
                    "No recipe for version %s in the yml configuration",
                    version_name,
                )
            else:
                # reset all existing configurations
                self.pip_requirement_ids = False
                self.odoo_pip_requirement_ids = False
                self.sql_after_migration_command_ids = False
                self.sql_before_migration_command_ids = False
                self.python_command_ids = False
                self.module_auto_install_ids = False
                self.renamed_module_ids = False
                self.module_to_delete_after_migration_ids = False
                self.module_to_uninstall_after_migration_ids = False
                self.module_to_uninstall_before_migration_ids = False
        if recipe_data is None:
            # add only apriori_py data to existing records
            recipe_data = [
                {
                    "auto_install": [],
                    "renamed_modules": [],
                }
            ]
        apriori_py_path = os.path.join(
            self.openupgrader_migration_id.folder,
            f"openupgrade{self.name}",
            "odoo",
            "openupgrade_scripts",
            "apriori.py",
        )
        if os.path.isfile(apriori_py_path):
            # append auto_install modules from OpenUpgrade apriori.py
            spec = importlib.util.spec_from_file_location("apriori", apriori_py_path)
            if spec and spec.loader:
                apriori_mod = importlib.util.module_from_spec(spec)
                try:
                    spec.loader.exec_module(apriori_mod)
                except Exception as e:
                    logger.error(
                        "Error importing apriori.py from %s: %s", apriori_py_path, e
                    )
                    apriori_mod = None

                if apriori_mod:
                    renamed_modules = getattr(apriori_mod, "renamed_modules", {})
                    if renamed_modules:
                        for renamed_module, target_module in renamed_modules.items():
                            if isinstance(recipe_data, list):
                                renamed_modules_found = False
                                for recipe in recipe_data:
                                    if "renamed_modules" in recipe.keys():
                                        if not isinstance(
                                            recipe["renamed_modules"], list
                                        ):
                                            recipe["renamed_modules"] = []
                                        recipe["renamed_modules"].append(
                                            f"{renamed_module} {target_module}"
                                        )
                                        renamed_modules_found = True
                                if not renamed_modules_found:
                                    recipe_data.append(
                                        {
                                            "renamed_modules": [
                                                f"{renamed_module} {target_module}"
                                            ],
                                        }
                                    )
                            else:
                                recipe_data.append(
                                    {
                                        "renamed_modules": [
                                            f"{renamed_module} {target_module}"
                                        ],
                                    }
                                )
                    merged_modules = getattr(apriori_mod, "merged_modules", {})
                    if merged_modules:
                        for merged_module, target_module in merged_modules.items():
                            if isinstance(recipe_data, list):
                                auto_install_found = False
                                for recipe in recipe_data:
                                    if "auto_install" in recipe.keys():
                                        if not isinstance(recipe["auto_install"], list):
                                            recipe["auto_install"] = []
                                        recipe["auto_install"].append(
                                            f"{merged_module} {target_module}"
                                        )
                                        auto_install_found = True
                                if not auto_install_found:
                                    recipe_data.append(
                                        {
                                            "auto_install": [
                                                f"{merged_module} {target_module}"
                                            ]
                                        }
                                    )
                            else:
                                recipe_data.append(
                                    {
                                        "auto_install": [
                                            f"{merged_module} {target_module}"
                                        ],
                                    }
                                )
        if isinstance(recipe_data, dict):
            recipe_data = [recipe_data]
        for recipe in recipe_data:
            if recipe.get("python_version"):
                self.python_version = recipe.get("python_version")
            if recipe.get("pip_requirements"):
                pip_requirements = recipe.get("pip_requirements")
                for pip_name in pip_requirements:
                    pip_id = self.env["pip.requirement"].search(
                        [("name", "=", pip_name)]
                    )
                    if not pip_id:
                        pip_id = self.env["pip.requirement"].create({"name": pip_name})
                        pip_id.flush()
                    self.pip_requirement_ids |= pip_id
            if recipe.get("odoo_pip_requirements"):
                odoo_pip_requirements = recipe.get("odoo_pip_requirements")
                for pip_name in odoo_pip_requirements:
                    pip_id = self.env["pip.requirement"].search(
                        [("name", "=", pip_name)]
                    )
                    if not pip_id:
                        pip_id = self.env["pip.requirement"].create({"name": pip_name})
                        pip_id.flush()
                    self.odoo_pip_requirement_ids |= pip_id
            if recipe.get("odoo"):
                odoo_id = self.env["remote.repo"].search(
                    [
                        ("name", "=", "odoo"),
                        (
                            "remote_branch",
                            "=",
                            recipe.get("odoo").split(" ")[1] or version_name,
                        ),
                    ]
                )
                if not odoo_id:
                    odoo_id = self.env["remote.repo"].create(
                        {
                            "name": "odoo",
                            "remote_url": recipe.get("odoo").split(" ")[0],
                            "remote_branch": recipe.get("odoo").split(" ")[1]
                            or version_name,
                            "is_odoo": True,
                        }
                    )
                    odoo_id.flush()
                self.odoo_repo_id = odoo_id
            if recipe.get("after_migration_to_this_version_sql_command"):
                after_migration_to_this_version_sql_command = recipe.get(
                    "after_migration_to_this_version_sql_command"
                )
                self.sql_after_migration_command_ids = [
                    (
                        0,
                        0,
                        {
                            "name": command,
                            "sequence": i,
                        },
                    )
                    for i, command in enumerate(
                        after_migration_to_this_version_sql_command
                    )
                    if command
                    not in self.sql_after_migration_command_ids.mapped("name")
                ]
            if recipe.get("before_migration_to_next_version_sql_command"):
                before_migration_to_next_version_sql_command = recipe.get(
                    "before_migration_to_next_version_sql_command"
                )
                self.sql_before_migration_command_ids = [
                    (
                        0,
                        0,
                        {
                            "name": command,
                            "sequence": i,
                        },
                    )
                    for i, command in enumerate(
                        before_migration_to_next_version_sql_command
                    )
                    if command
                    not in self.sql_before_migration_command_ids.mapped("name")
                ]
            if recipe.get("python_commands"):
                for i, python_command in enumerate(recipe.get("python_commands")):
                    parsed_command = self._parse_python_command(python_command)
                    if not parsed_command:
                        logger.warning(
                            "Skipping invalid python_commands entry: %r",
                            python_command,
                        )
                        continue
                    command_code, before_migration = parsed_command
                    if any(
                        command.name == command_code
                        and command.before_migration == before_migration
                        for command in self.python_command_ids
                    ):
                        continue
                    self.python_command_ids = [
                        (
                            0,
                            0,
                            {
                                "name": command_code,
                                "sequence": i,
                                "before_migration": before_migration,
                            },
                        )
                    ]
            if recipe.get("renamed_modules"):
                renamed_modules = recipe.get("renamed_modules")
                for i, module in enumerate(renamed_modules):
                    module_name = module.split()[0]
                    module_to_install_name = module.split()[1]
                    if not module_name or not module_to_install_name:
                        continue
                    if all(
                        m.name != module_name
                        or m.module_to_install_name != module_to_install_name
                        for m in self.renamed_module_ids
                    ):
                        self.renamed_module_ids = [
                            (
                                0,
                                0,
                                {
                                    "name": module_name,
                                    "sequence": i,
                                    "module_to_install_name": module_to_install_name,
                                },
                            )
                        ]
            if recipe.get("auto_install"):
                auto_install = recipe.get("auto_install")
                for i, module in enumerate(auto_install):
                    module_name = module.split()[0]
                    module_to_install_name = module.split()[1]
                    if not module_name or not module_to_install_name:
                        continue
                    if all(
                        m.name != module_name
                        or m.module_to_install_name != module_to_install_name
                        for m in self.module_auto_install_ids
                    ):
                        self.module_auto_install_ids = [
                            (
                                0,
                                0,
                                {
                                    "name": module_name,
                                    "sequence": i,
                                    "module_to_install_name": module_to_install_name,
                                },
                            )
                        ]
            if recipe.get("delete"):
                modules_to_delete = recipe.get("delete")
                for module in modules_to_delete:
                    module_id = self.env["module.name"].search(
                        [
                            ("name", "=", module),
                        ]
                    )
                    if not module_id:
                        module_id = self.env["module.name"].create({"name": module})
                        module_id.flush()
                    self.module_to_delete_after_migration_ids |= module_id
            if recipe.get("not_autoinstallable_modules"):
                not_autoinstallable_modules = recipe.get("not_autoinstallable_modules")
                self.not_autoinstallable_modules = str(set(not_autoinstallable_modules))
            if recipe.get("uninstall_after_migration_to_this_version"):
                uninstall_after = recipe.get(
                    "uninstall_after_migration_to_this_version"
                )
                for module in uninstall_after:
                    module_id = self.env["module.name"].search(
                        [
                            ("name", "=", module),
                        ]
                    )
                    if not module_id:
                        module_id = self.env["module.name"].create({"name": module})
                        module_id.flush()
                    self.module_to_uninstall_after_migration_ids |= module_id
            if recipe.get("uninstall_before_migration_to_next_version"):
                uninstall_before = recipe.get(
                    "uninstall_before_migration_to_next_version"
                )
                for module in uninstall_before:
                    module_id = self.env["module.name"].search(
                        [
                            ("name", "=", module),
                        ]
                    )
                    if not module_id:
                        module_id = self.env["module.name"].create({"name": module})
                        module_id.flush()
                    self.module_to_uninstall_before_migration_ids |= module_id
        self._compute_module_installed_ids()

    def load_config_file(self):
        migration = self.openupgrader_migration_id
        file_content = False
        # A path takes precedence over the stored binary: it allows the yml to
        # be edited on disk and reloaded without uploading it again.
        if migration.config_file_path and os.path.isfile(migration.config_file_path):
            with open(migration.config_file_path, "rb") as config_file:
                file_content = config_file.read()
        elif migration.config_file:
            file_content = base64.decodebytes(migration.config_file)
        if file_content:
            repos = {}
            try:
                repos = yaml.safe_load(file_content) or {}
            except yaml.YAMLError as exc:
                logger.info(exc)
            return repos
        return None

    @staticmethod
    def _get_venv_site_packages(venv_path, py_version):
        env_folder = os.path.join(venv_path, ".venv")
        short_version = ".".join(py_version.split(".")[:2])
        candidates = [
            os.path.join(env_folder, "lib", f"python{short_version}", "site-packages"),
            os.path.join(
                env_folder, "lib64", f"python{short_version}", "site-packages"
            ),
        ]
        for candidate in candidates:
            if os.path.isdir(candidate):
                return candidate
        matches = glob.glob(
            os.path.join(env_folder, "lib*", "python*", "site-packages")
        )
        return matches[0] if matches else None

    @staticmethod
    def _canonicalize_package_name(name):
        return re.sub(r"[-_.]+", "-", name).lower()

    @staticmethod
    def _iter_distribution_metadata(site_packages):
        try:
            # py3.8
            from importlib import metadata as importlib_metadata
        except ImportError:  # pragma: no cover
            try:
                # py3.6 with backport
                import importlib_metadata
            except ImportError:
                # py3.6 without backport
                importlib_metadata = None

        if importlib_metadata:
            for dist in importlib_metadata.distributions(path=[site_packages]):
                try:
                    name = dist.metadata["Name"]
                    version = dist.metadata["Version"]
                except Exception:  # noqa: BLE001
                    continue
                yield name, version, getattr(dist, "requires", None) or []
            return

        import email.parser

        metadata_paths = glob.glob(
            os.path.join(site_packages, "*.dist-info", "METADATA")
        )
        metadata_paths += glob.glob(
            os.path.join(site_packages, "*.egg-info", "PKG-INFO")
        )
        for metadata_path in metadata_paths:
            try:
                with open(metadata_path, "r", errors="replace") as metadata_file:
                    metadata = email.parser.Parser().parse(metadata_file)
            except OSError:
                continue
            yield (
                metadata.get("Name"),
                metadata.get("Version"),
                metadata.get_all("Requires-Dist") or [],
            )

    def _get_installed_versions(self, site_packages):
        versions = {}
        for name, version, _requires in self._iter_distribution_metadata(site_packages):
            if name and version:
                versions[self._canonicalize_package_name(name)] = version
        return versions

    @staticmethod
    def _get_addon_module_from_package_name(package_name):
        """Return the module name of an ``odoo*-addon-*`` package."""
        match = re.match(r"^odoo(?:[0-9]+)?-addon-(.+)$", package_name)
        return match.group(1) if match else None

    def _get_installed_addons(self, venv_path):
        """Return the Odoo addon distributions installed in the environment."""
        site_packages = self._get_venv_site_packages(venv_path, self.python_version)
        if not site_packages:
            return {}
        addons = {}
        for name, version, requires in self._iter_distribution_metadata(site_packages):
            if not name or not version:
                continue
            normalized_name = self._canonicalize_package_name(name)
            module_name = self._get_addon_module_from_package_name(normalized_name)
            if not module_name:
                continue
            addons[normalized_name] = {
                "name": name,
                "version": version,
                "module": module_name,
                "requires": requires,
            }
        return addons

    def _get_installed_addon_requirements(self, venv_path):
        """Return pinned requirements for every Odoo addon installed with pip."""
        return [
            f"{addon['name']}=={addon['version']}"
            for addon in self._get_installed_addons(venv_path).values()
        ]

    def _get_odoo_stub_override(self, venv_path):
        """Create a local stub ``odoo`` package used as a compile override.

        Odoo is installed from source in editable mode and is not published on
        PyPI, so uv can not resolve the ``odoo`` requirement of the addons. A
        minimal local package named ``odoo`` is referenced as an override and
        excluded from the resolved output, so the real Odoo is never installed
        nor replaced.
        """
        stub_path = os.path.join(venv_path, ".openupgrader_odoo_stub")
        os.makedirs(stub_path, exist_ok=True)
        with open(os.path.join(stub_path, "pyproject.toml"), "w") as stub_file:
            stub_file.write('[project]\nname = "odoo"\nversion = "0.0.0"\n')
        overrides_path = os.path.join(venv_path, ".openupgrader_overrides.txt")
        with open(overrides_path, "w") as overrides_file:
            overrides_file.write(f"odoo @ file://{stub_path}\n")
        return overrides_path

    def _get_odoo_requirements_file(self, venv_path):
        """Return the Odoo requirements used as pip constraints, if any."""
        odoo_path = (
            os.path.join(venv_path, "odoo")
            if self.odoo_is_openupgrade
            else os.path.join(venv_path, "repos", "odoo")
        )
        requirements_path = os.path.join(odoo_path, "requirements.txt")
        return requirements_path if os.path.isfile(requirements_path) else None

    def install_pip_modules(self, module_names, **kwargs):
        """Install the Odoo addons of ``module_names`` from the default index.

        Every non-core module is installed as an ``odoo*-addon-*`` package. The
        packages are installed in one batch first, then one by one so that a
        missing or not installable addon does not block the others.

        :return: dict ``{module_name: "installed"|"not_installed"}``
        """
        self.ensure_one()
        if not isinstance(module_names, list):
            module_names = [module_names]
        logger.info("Installing Odoo modules with pip: %s", module_names)
        odoo_version_int = int(self.name.split(".")[0])
        venv_path = os.path.join(
            self.openupgrader_migration_id.folder, f"openupgrade{self.name}"
        )
        subprocess_env = _get_env_for_subprocess(
            venv_path, self.python_version, self._get_pip_extra_index_url()
        )
        core_modules = safe_eval(self.core_modules) if self.core_modules else set()
        uninstall_names = set(
            self.module_to_uninstall_before_migration_ids.mapped("name")
        ) | set(self.module_to_uninstall_after_migration_ids.mapped("name"))
        modules_to_install = {
            name
            for name in module_names
            if name not in core_modules and name not in uninstall_names
        }
        if not modules_to_install:
            return {}
        release = odoo_version_int if odoo_version_int < 15 else ""
        version = f"=={self.name}.*" if odoo_version_int >= 15 else ""
        requirements = {
            name: f"odoo{release}-addon-{name}{version}" for name in modules_to_install
        }
        constraints = self._get_odoo_requirements_file(venv_path)
        constraint_option = f"--constraints {constraints} " if constraints else ""
        overrides = self._get_odoo_stub_override(venv_path)
        upgrade_option = " ".join(
            f"--upgrade-package {self._extract_package_name(requirement)}"
            for requirement in sorted(requirements.values())
        )
        command = (
            "uv pip install --prerelease=allow "
            f"--overrides {overrides} {constraint_option}{upgrade_option} "
            + " ".join(sorted(requirements.values()))
        )
        process = Popen(
            command,
            cwd=venv_path,
            shell=True,
            stderr=PIPE,
            env=subprocess_env,
        )
        stderr = process.communicate()[1] or b""
        if process.returncode == 0:
            result = {name: "installed" for name in modules_to_install}
        else:
            logger.info(
                "Unable to install the %s addon(s) in one batch, retrying "
                "them one by one. uv output: %s",
                len(requirements),
                stderr.decode(errors="replace").strip()[:2000],
            )
            result = {}
            for name, requirement in sorted(requirements.items()):
                package_name = self._extract_package_name(requirement)
                process = Popen(
                    "uv pip install --prerelease=allow "
                    f"--overrides {overrides} {constraint_option}"
                    f"--upgrade-package {package_name} {requirement}",
                    cwd=venv_path,
                    shell=True,
                    stderr=PIPE,
                    env=subprocess_env,
                )
                stderr = process.communicate()[1] or b""
                if process.returncode == 0:
                    result[name] = "installed"
                else:
                    result[name] = "not_installed"
                    logger.info(
                        "Module %s not installable for %s: %s",
                        name,
                        self.name,
                        stderr.decode(errors="replace").strip()[:2000],
                    )
        self._record_addon_requirements(
            venv_path,
            self._get_installed_addon_requirements(venv_path),
        )
        openupgrade_path = os.path.join(venv_path, "odoo")
        odoo_path = (
            openupgrade_path
            if self.odoo_is_openupgrade
            else os.path.join(venv_path, "repos", "odoo")
        )
        self._write_uv_pyproject(venv_path, odoo_path)
        return result

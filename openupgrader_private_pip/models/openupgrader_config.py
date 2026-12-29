import configparser
import logging
import os
import re
from subprocess import PIPE, Popen

from odoo import models
from odoo.tools.safe_eval import safe_eval

from odoo.addons.openupgrader.models.openupgrader_config import (
    _get_env_for_subprocess,
)
from odoo.addons.openupgrader_private_pip.tools import _check_oca_authorship

logger = logging.getLogger(__name__)


def _get_pip_extra_index_url():
    """Return the private pip index URL from the env or from pip.conf."""
    pip_extra_index_url = os.environ.get("PIP_EXTRA_INDEX_URL")
    if not pip_extra_index_url:
        pip_conf_path = os.path.join(os.path.expanduser("~"), ".pip", "pip.conf")
        if os.path.isfile(pip_conf_path):
            config = configparser.ConfigParser()
            config.read(pip_conf_path)
            if config.has_option("global", "extra-index-url"):
                pip_extra_index_url = config.get("global", "extra-index-url")
    return pip_extra_index_url


class OpenupgraderConfig(models.Model):
    _inherit = "openupgrader.config"

    def _get_pip_extra_index_url(self):
        """Return the private pip index URL from the env or from pip.conf."""
        return _get_pip_extra_index_url()

    def _get_pip_index_strategy(self):
        if self._get_pip_extra_index_url():
            return "unsafe-best-match"
        return super()._get_pip_index_strategy()

    @staticmethod
    def _extract_requirement_package_name(requirement):
        """Extract the package name from a ``Requires-Dist`` entry."""
        requirement = requirement.split(";", 1)[0].strip()
        match = re.match(r"^([A-Za-z0-9_.-]+)", requirement)
        return match.group(1) if match else ""

    def _get_missing_addon_dependencies(self, venv_path):
        """Return same-repository addon dependencies still missing in the env.

        Odoo addon wheels declare their module dependencies as
        ``odoo*-addon-*`` ``Requires-Dist`` entries. They are normally pulled
        in by the pip/uv resolver, but this check makes the migration install
        them explicitly when a dependency was skipped or was not installed by
        the first resolution.
        """
        addons = self._get_installed_addons(venv_path)
        missing_modules = set()
        for addon in addons.values():
            for requirement in addon["requires"]:
                if "extra" in requirement.replace(" ", "").lower():
                    # optional/test dependencies are not module dependencies
                    continue
                package_name = self._extract_requirement_package_name(requirement)
                normalized_name = self._canonicalize_package_name(package_name)
                module_name = self._get_addon_module_from_package_name(normalized_name)
                if module_name and normalized_name not in addons:
                    missing_modules.add(module_name)
        return sorted(missing_modules)

    @staticmethod
    def _get_pip_index_options(extra_index_url):
        """Return the index options used to resolve and install packages.

        The private index is passed as ``--index`` and PyPI as the default
        index, so with ``unsafe-best-match`` the newest version available on
        either server is selected. If the same version exists on both, the
        private index wins because it is the first index.
        PyPI only is kept as a fallback for when the private index is not
        reachable.
        """
        if extra_index_url:
            return [
                f"--index {extra_index_url} "
                "--default-index https://pypi.org/simple "
                "--index-strategy unsafe-best-match",
                "--default-index https://pypi.org/simple",
            ]
        return ["--default-index https://pypi.org/simple"]

    @classmethod
    def _get_module_index_options(cls, extra_index_url, oca_package_found):
        """Return index options for installing one Odoo addon package.

        The private index is always tried first. PyPI is added only for
        packages verified as OCA-authored, because PyPI may contain a
        non-OCA package with the same name and a higher version. With both
        indexes, ``unsafe-best-match`` selects the newest version while the
        private index wins when the same version exists on both servers.
        """
        if not extra_index_url:
            if oca_package_found:
                return ["--default-index https://pypi.org/simple"]
            return []
        if oca_package_found:
            return cls._get_pip_index_options(extra_index_url)
        return [f"--default-index {extra_index_url}"]

    def _get_odoo_stub_override(self, venv_path):
        """Create a local stub ``odoo`` package used as a compile override.

        Odoo is installed from source in editable mode and is not published on
        PyPI, so ``uv pip compile`` can not resolve the ``odoo`` requirement of
        the OCA addons. A minimal local package named ``odoo`` is referenced as
        an override and excluded from the compiled output, so the real Odoo is
        never installed nor replaced.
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
        """Return the Odoo requirements used as compile constraints if any."""
        if self.odoo_is_openupgrade:
            odoo_path = os.path.join(venv_path, "odoo")
        else:
            odoo_path = os.path.join(venv_path, "repos", "odoo")
        requirements_path = os.path.join(odoo_path, "requirements.txt")
        return requirements_path if os.path.isfile(requirements_path) else None

    def _compile_requirements(self, seed_lines, venv_path, extra_index_url, pip_env):
        """Resolve ``seed_lines`` into a pinned requirements file.

        The resolution is first attempted with the Odoo requirements as
        constraints, in order to keep the dependency set consistent with the
        installed environment, and without constraints as a fallback.
        """
        in_path = os.path.join(venv_path, ".openupgrader_dependencies.in")
        pins_path = os.path.join(venv_path, ".openupgrader_dependencies.txt")
        with open(in_path, "w") as seed_file:
            seed_file.write("\n".join(seed_lines) + "\n")
        overrides_path = self._get_odoo_stub_override(venv_path)
        constraints = self._get_odoo_requirements_file(venv_path)
        if constraints:
            constraint_options = [f"--constraints {constraints}", ""]
        else:
            constraint_options = [""]
        short_version = ".".join(self.python_version.split(".")[:2])
        for index_options in self._get_pip_index_options(extra_index_url):
            for constraint_option in constraint_options:
                parts = [
                    "uv pip compile --quiet",
                    f"--python-version {short_version}",
                    f"--overrides {overrides_path}",
                    "--no-emit-package odoo",
                ]
                if constraint_option:
                    parts.append(constraint_option)
                parts.append(index_options)
                parts.append(f"-o {pins_path} {in_path}")
                command = " ".join(parts)
                if os.path.isfile(pins_path):
                    os.remove(pins_path)
                process = Popen(
                    command,
                    cwd=venv_path,
                    shell=True,
                    stdout=PIPE,
                    stderr=PIPE,
                    env=pip_env,
                )
                _stdout, stderr = process.communicate()
                if process.returncode == 0:
                    return pins_path, index_options
                logger.info(
                    "Unable to resolve dependencies with '%s': %s",
                    command,
                    stderr.decode().strip() if stderr else "",
                )
        logger.warning("Unable to resolve dependencies for %s", seed_lines)
        return None, None

    def _install_missing_dependencies(
        self, root_names, venv_path, extra_index_url, pip_env
    ):
        """Resolve and install the Python dependencies of ``root_names``.

        The dependency closure of the installed addons is resolved with
        ``uv pip compile`` and the resulting pinned set is installed with
        ``uv pip install --no-deps``. Resolving first yields a consistent set
        of versions, while installing with ``--no-deps`` ensures the private
        index can not shadow a dependency such as ``pymssql<=2.2.5``.
        """
        site_packages = self._get_venv_site_packages(venv_path, self.python_version)
        if not site_packages:
            logger.warning(
                "Unable to find site-packages in %s, skipping dependencies",
                venv_path,
            )
            return False
        installed_versions = self._get_installed_versions(site_packages)
        seed_lines = []
        for name in root_names:
            version = installed_versions.get(self._canonicalize_package_name(name))
            seed_lines.append(f"{name}=={version}" if version else name)
        pins_path, index_options = self._compile_requirements(
            seed_lines, venv_path, extra_index_url, pip_env
        )
        if not pins_path:
            return False
        command = f"uv pip install --no-deps {index_options} -r {pins_path}"
        process = Popen(command, cwd=venv_path, shell=True, env=pip_env)
        process.wait()
        return process.returncode == 0

    @staticmethod
    def _normalize_package_name(name):
        """Normalize a distribution name the same way uv/PyPI do."""
        return name.lower().replace("_", "-")

    def _install_modules_batch(
        self,
        modules_to_install,
        requirement_by_module,
        venv_path,
        extra_index_url,
        pip_env,
        oca_package_found_by_module,
    ):
        """Install as many modules as possible in one resolution.

        Modules are grouped by authorship: PyPI is used only for OCA-authored
        packages, while non-OCA modules are installed from the private index
        only. In both groups the private index comes first, so it wins on
        equal versions, while OCA modules can still get a newer version from
        PyPI.

        ``modules_to_install`` is updated in place: the modules installed by
        the batch are marked ``installed_from_extra``, while the modules that
        are not available on the allowed indexes are left as ``not_installed``
        so that the per-module fallback can handle them. A single batch avoids
        one install (and one dependency compile) per module, which dominates
        the migration time on large module sets.
        """
        if not extra_index_url or not modules_to_install:
            return set()
        module_by_normalized_pkg = {
            self._normalize_package_name(
                requirement_by_module[module].split("==")[0]
            ): module
            for module in modules_to_install
        }
        pending_by_oca = {True: {}, False: {}}
        for module in modules_to_install:
            pending_by_oca[bool(oca_package_found_by_module.get(module))][
                module
            ] = requirement_by_module[module]
        installed_modules = set()
        for oca_package_found in (True, False):
            pending = pending_by_oca[oca_package_found]
            if not pending:
                continue
            index_options = self._get_module_index_options(
                extra_index_url, oca_package_found
            )[0]
            while pending:
                requirements = list(pending.values())
                reinstall_options = " ".join(
                    f"--reinstall-package {requirement.split('==')[0]}"
                    for requirement in requirements
                )
                command = (
                    f"uv pip install {index_options} "
                    "--no-deps --upgrade --prerelease=allow "
                    f"{reinstall_options} " + " ".join(requirements)
                )
                logger.info(
                    "Installing %s %s modules in one batch",
                    len(pending),
                    "OCA" if oca_package_found else "private-index",
                )
                process = Popen(
                    command,
                    cwd=venv_path,
                    shell=True,
                    stderr=PIPE,
                    env=pip_env,
                )
                stderr = process.communicate()[1] or b""
                if process.returncode == 0:
                    for module in pending:
                        modules_to_install[module] = "installed_from_extra"
                    installed_modules.update(pending)
                    pending = {}
                    break
                error_text = stderr.decode(errors="replace").lower()
                missing_normalized = set(
                    re.findall(r"odoo(?:1[0-9])?-addon-[a-z0-9][a-z0-9-]*", error_text)
                )
                removed = False
                for normalized in missing_normalized:
                    module = module_by_normalized_pkg.get(normalized)
                    if module and module in pending:
                        logger.info(
                            "Module %s is not available on the allowed indexes, "
                            "leaving it to the per-module fallback",
                            module,
                        )
                        pending.pop(module)
                        removed = True
                if not removed:
                    logger.info(
                        "Unable to install the index batch (%s modules), "
                        "falling back to per-module installation. uv output: %s",
                        len(pending),
                        error_text.strip()[:2000],
                    )
                    break
        return installed_modules

    def install_pip_modules(  # noqa: C901
        self, module_names, _install_dependencies=True, **kwargs
    ):
        if not self._get_pip_extra_index_url():
            # Without a private index only the OCA-authored addons are
            # installed from PyPI, the same protection as before the split.
            names = module_names if isinstance(module_names, list) else [module_names]
            release = int(self.name.split(".")[0])
            release = release if release < 15 else ""
            oca_names = [
                name
                for name in names
                if _check_oca_authorship(f"odoo{release}-addon-{name}", self.name)
            ]
            result = super().install_pip_modules(oca_names, **kwargs)
            for name in names:
                result.setdefault(name, "not_installed")
            return result
        self.ensure_one()
        if not isinstance(module_names, list):
            module_names = [module_names]
        logger.info("Installing Odoo modules with pip: %s" % str(module_names))
        odoo_version_int = int(self.name.split(".")[0])
        venv_path = os.path.join(
            self.openupgrader_migration_id.folder, f"openupgrade{self.name}"
        )
        subprocess_env = _get_env_for_subprocess(
            venv_path, self.python_version, self._get_pip_extra_index_url()
        )
        # try to install with pip and log error if it fails
        not_installable_modules = []
        if not self.core_modules:
            core_modules = []
        else:
            core_modules = safe_eval(self.core_modules)
        uninstall_before = self.module_to_uninstall_before_migration_ids
        uninstall_before_names = uninstall_before.mapped("name")
        uninstall_after_names = self.module_to_uninstall_after_migration_ids.mapped(
            "name"
        )
        extra_index_url = subprocess_env.get("UV_INDEX")
        pip_env = subprocess_env.copy()
        # Avoid conflicts between UV_INDEX and --default-index.
        pip_env.pop("UV_INDEX", None)
        release_val = odoo_version_int if odoo_version_int < 15 else ""
        version_val = f"=={self.name}.*" if odoo_version_int >= 15 else ""
        # exclude core modules and modules to be uninstalled
        # before/after migration
        modules_to_install = {
            name: "not_installed"
            for name in module_names
            if name not in core_modules
            and name not in uninstall_before_names
            and name not in uninstall_after_names
        }
        requirement_by_module = {
            name: f"odoo{release_val}-addon-{name}{version_val}"
            for name in modules_to_install
        }
        # PyPI may contain a non-OCA package with the same addon name, so it
        # is allowed only for packages whose PyPI metadata identifies OCA as
        # the author.
        oca_package_found_by_module = {
            name: _check_oca_authorship(f"odoo{release_val}-addon-{name}", self.name)
            for name in modules_to_install
        }
        # Install the modules in batches, then resolve their dependencies in
        # one pass. This is much faster than one install + one compile per
        # module on large module sets.
        batch_installed = self._install_modules_batch(
            modules_to_install,
            requirement_by_module,
            venv_path,
            extra_index_url,
            pip_env,
            oca_package_found_by_module,
        )
        if batch_installed and not self._install_missing_dependencies(
            [f"odoo{release_val}-addon-{name}" for name in batch_installed],
            venv_path,
            extra_index_url,
            pip_env,
        ):
            logger.warning(
                "Batch dependency resolution failed for %s modules, "
                "retrying them one by one",
                len(batch_installed),
            )
            for name in batch_installed:
                modules_to_install[name] = "not_installed"
            batch_installed = set()
        for name in modules_to_install:
            if modules_to_install[name] != "not_installed":
                continue
            base_pkg_name = f"odoo{release_val}-addon-{name}"
            pkg_name = requirement_by_module[name]
            installed = False
            index_options_list = self._get_module_index_options(
                extra_index_url, oca_package_found_by_module[name]
            )
            for attempt, index_options in enumerate(index_options_list):
                command = (
                    f"uv pip install {index_options} "
                    "--no-deps --upgrade "
                    f"--reinstall-package {base_pkg_name} "
                    f"--prerelease=allow {pkg_name}"
                )
                logger.info(
                    "Installing module %s with index options %s (attempt %s/%s): " "%s",
                    name,
                    index_options,
                    attempt + 1,
                    len(index_options_list),
                    command,
                )
                process = Popen(
                    command,
                    cwd=venv_path,
                    shell=True,
                    stderr=PIPE,
                    env=pip_env,
                )
                stderr = process.communicate()[1] or b""
                if process.returncode == 0:
                    installed = True
                    modules_to_install[name] = (
                        "installed_from_extra" if attempt == 0 else "installed_oca"
                    )
                    logger.info(
                        "Odoo module %s installed successfully with index "
                        "options %s",
                        name,
                        index_options,
                    )
                    break
                log_texts = [
                    log_line.decode(errors="replace").lower()
                    for log_line in stderr.splitlines()
                ]
                if any("no solution found" in log_text for log_text in log_texts):
                    logger.info(
                        "Module %s not found with uv pip installer: %s",
                        name,
                        "\n".join(log_texts),
                    )
                elif any("pkg_resources" in log_text for log_text in log_texts):
                    logger.info(
                        "Module %s not installable for setuptools error: %s",
                        name,
                        "\n".join(log_texts),
                    )
                else:
                    logger.warning(
                        "Failed to install module %s with index options %s: %s",
                        name,
                        index_options,
                        "\n".join(log_texts)[:2000],
                    )

            # Resolve the dependencies of the just installed distribution with
            # uv pip compile and install the pinned result with --no-deps. This
            # avoids the private index shadowing a dependency (e.g.
            # pymssql<=2.2.5) and gives a consistent set of versions.
            if installed:
                if self._install_missing_dependencies(
                    [base_pkg_name], venv_path, extra_index_url, pip_env
                ):
                    logger.info(
                        "Odoo module %s installed with its dependencies",
                        name,
                    )
                else:
                    modules_to_install[name] = "not_installed"
                    logger.warning(
                        "Failed to install dependencies for module %s",
                        name,
                    )

            if modules_to_install[name] == "not_installed":
                logger.info(
                    "Module %s not installable for %s",
                    name,
                    self.name,
                )
                not_installable_modules.append(name)
        # Install addon dependencies from the same repository explicitly: a
        # module wheel declares them as ``odoo*-addon-*`` requirements, but
        # they can be skipped by a partial resolution or by an older wheel.
        if _install_dependencies:
            missing_addons = self._get_missing_addon_dependencies(venv_path)
            if missing_addons:
                logger.info(
                    "Installing addon dependencies from the same repositories: %s",
                    missing_addons,
                )
                modules_to_install.update(
                    self.install_pip_modules(
                        missing_addons, _install_dependencies=False
                    )
                )
        # Persist every installed addon (including same-repository
        # dependencies) so they become part of the project and are not
        # removed by a plain ``uv sync``.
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
        return modules_to_install

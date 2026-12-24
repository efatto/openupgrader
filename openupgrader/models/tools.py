import json
import logging
import os
import shutil
import ssl
import sys
from datetime import datetime
from pathlib import Path
from subprocess import Popen
from urllib.request import HTTPSHandler

import psutil
from odoorpc.rpc import CookieJar, HTTPCookieProcessor, build_opener

from odoo.modules import get_module_resource
from odoo.tools.safe_eval import safe_eval

logger = logging.getLogger(__name__)


def _sql_quote(value):
    """Quote a value for a single quoted SQL literal."""
    return "'%s'" % str(value).replace("'", "''")


def _get_opener(verify_ssl=True, sessions=True):
    handlers = []
    if not verify_ssl:
        if (sys.version_info[0] == 2 and sys.version_info >= (2, 7, 9)) or (
            sys.version_info[0] == 3 and sys.version_info >= (3, 2, 0)
        ):
            context = ssl.create_default_context()
            context.check_hostname = False
            context.verify_mode = ssl.CERT_NONE
            handlers.append(HTTPSHandler(context=context))
        else:
            logger.info(
                "verify_ssl could not be established for this "
                "python version: %s" % sys.version
            )
    if sessions:
        handlers.append(HTTPCookieProcessor(CookieJar()))
    opener = build_opener(*handlers)
    return opener


def _get_odoo_process_state(dbname):
    """Check if any Odoo process is currently running."""
    odoo_pids = _get_odoo_pids(dbname)
    for odoo_pid in odoo_pids:
        if psutil.pid_exists(odoo_pid):
            return "running"
    return "stopped"


def _set_odoorc(folder, config_id):
    odoorc_path = os.path.join(folder, ".odoorc")
    odoorc_basic_path = get_module_resource("openupgrader", "data", ".odoorc")
    shutil.copyfile(odoorc_basic_path, odoorc_path)
    if float(config_id.name) > 15:
        sed_cmd = f"sed -i 's/longpolling/gevent/g' {odoorc_path}"
        Popen(sed_cmd, shell=True)
    not_auto_install_list = safe_eval(config_id.not_autoinstallable_modules or "[]")
    if not isinstance(not_auto_install_list, (list, tuple, set)):
        not_auto_install_list = [not_auto_install_list]
    mod_not_install = (
        f"modules_auto_install_disabled = {','.join(not_auto_install_list)}"
    )
    Popen(
        [f"echo {mod_not_install} >> {odoorc_path}"],
        shell=True,
    ).wait()


def _get_migration_logs(log_file):
    critical_log = " "
    error_log = " "
    warning_log = " "
    if os.path.isfile(log_file):
        with open(log_file, "r") as f:
            for r in f:
                if r and r != "":
                    if "CRITICAL" in r:
                        c_text = r.split("CRITICAL")[1]
                        if c_text and c_text not in critical_log:
                            critical_log += c_text
                    if "ERROR" in r:
                        e_text = r.split("ERROR")[1]
                        if e_text and e_text not in error_log:
                            error_log += e_text
                    if "WARNING" in r:
                        w_text = r.split("WARNING")[1]
                        if w_text and w_text not in warning_log:
                            warning_log += w_text
    return critical_log, error_log, warning_log


def _get_log_path(folder, version_name, migrate=False):
    log_name = "migrate" if migrate else "update"
    return Path(folder) / f"openupgrade{version_name}" / f"{log_name}.log"


def _get_process_cmdline(pid):
    """Return the command line of ``pid`` as a list of arguments."""
    try:
        with open(f"/proc/{pid}/cmdline", "rb") as cmdline_file:
            raw_cmdline = cmdline_file.read()
    except OSError:
        raw_cmdline = b""
    if raw_cmdline:
        return [arg.decode(errors="replace") for arg in raw_cmdline.split(b"\0") if arg]
    try:
        return psutil.Process(pid).cmdline()
    except psutil.Error:
        return []


def _process_uses_database(pid, db_name):
    """Tell whether the process ``pid`` serves exactly ``db_name``.

    Only the ``-d``/``--database`` argument is inspected: a process whose
    addons, data or log path happens to contain the database name (for
    instance the working Odoo instance with a ``<db>_migrate`` path) must
    never be mistaken for the migration instance.
    """
    args = _get_process_cmdline(pid)
    for index, arg in enumerate(args):
        if arg in ("-d", "--database"):
            if index + 1 < len(args) and args[index + 1] == db_name:
                return True
        elif arg.startswith("--database="):
            if arg.split("=", 1)[1] == db_name:
                return True
        elif arg.startswith("-d"):
            # argparse also accepts the attached form ``-d<db_name>``
            if arg[2:] == db_name:
                return True
    return False


def _process_is_odoo_instance(pid):
    """Tell whether ``pid`` looks like an Odoo server process.

    ``_get_odoo_pids`` used to match any process carrying ``-d <db>_migrate``
    in its arguments: ``psql`` commands, ``pg_restore`` and another driver's
    probe were then treated as the migration instance and could be stopped by
    ``button_stop_odoo``. Require an Odoo entry point in the first arguments.
    """
    odoo_entrypoints = (
        "odoo-bin",
        "odoo-bin.py",
        "openerp-server",
        "openerp-server.py",
        "odoo",
    )
    args = _get_process_cmdline(pid)
    for index, arg in enumerate(args[:4]):
        if os.path.basename(arg) in odoo_entrypoints:
            return True
        # ``python -m odoo`` form
        if index and arg == "odoo" and args[index - 1] == "-m":
            return True
    return False


def _get_odoo_pids(dbname):
    """Return the PIDs of the Odoo process serving ``<dbname>_migrate``.

    ``psutil`` is used instead of an unanchored ``pgrep | grep`` on the whole
    command line: the working (not migrated) Odoo instance must never be
    selected - and stopped - because one of its arguments contains
    ``<dbname>_migrate``. Only real Odoo processes are returned, so that
    ``psql``/``pg_restore`` commands on the same database are not stopped.
    """
    migrated_dbname = f"{dbname}_migrate"
    pids = []
    for process in psutil.process_iter(["pid"]):
        try:
            if _process_is_odoo_instance(process.pid) and _process_uses_database(
                process.pid, migrated_dbname
            ):
                pids.append(process.pid)
        except (psutil.Error, OSError):
            continue
    return pids


def _process_is_batch_update(pid):
    """Tell whether the Odoo process ``pid`` is running a batch operation.

    ``start_odoo(update=True)`` runs ``-u all --stop``: that process is
    updating the migrated database and must never be stopped or have a
    concurrent module operation started against the same database (the
    registry update unlinks ``ir.model`` records and deletes their
    ``mail_message``/``ir_attachment`` data, which would race with a module
    install/uninstall).
    """
    update_flags = (
        "-i",
        "--init",
        "-u",
        "--update",
        "--stop-after-init",
        "--stop",
    )
    for arg in _get_process_cmdline(pid):
        if arg in update_flags:
            return True
        if arg.startswith(("--init=", "--update=")):
            return True
        # argparse also accepts the attached form ``-uall`` / ``-imodule``
        if arg.startswith(("-u", "-i")) and len(arg) > 2:
            return True
    return False


def _get_odoo_batch_pids(dbname):
    """Return the PIDs updating the ``<dbname>_migrate`` database."""
    return [pid for pid in _get_odoo_pids(dbname) if _process_is_batch_update(pid)]


def _get_pid_listening_on_port(port):
    """Return the PID listening on TCP ``port``, or None if unknown."""
    try:
        port = int(port)
    except (TypeError, ValueError):
        return None
    try:
        connections = psutil.net_connections(kind="inet")
    except (psutil.Error, OSError):
        return None
    for connection in connections:
        if (
            connection.status == psutil.CONN_LISTEN
            and connection.laddr
            and connection.laddr.port == port
            and connection.pid
        ):
            return connection.pid
    return None


def _stop_pid(pid=False):
    if pid:
        try:
            process = psutil.Process(pid)
        except psutil.NoSuchProcess:
            process = None
        if process:
            try:
                process.terminate()
                try:
                    process.wait(timeout=30)
                except psutil.TimeoutExpired:
                    logger.warning(
                        "Odoo process %s did not stop after 30s, killing it.", pid
                    )
                    process.kill()
                    process.wait(timeout=10)
            except psutil.NoSuchProcess:
                pass
            except psutil.Error as e:
                logger.info("Error %s in killing pid: %s " % (e, pid))
    logger.info("Odoo migration instance stopped.")


def _get_migration_state_entry_from_file(migration_state_path, config_name):
    """Return the stored state entry for ``config_name`` (or an empty dict).

    The entry contains ``state``, ``date_started`` and the other values written
    by :func:`_update_migration_state_file`.
    """
    try:
        with open(migration_state_path, "r") as f:
            migration_state_dict = json.load(f)
    except (OSError, ValueError):
        return {}
    return migration_state_dict.get(config_name) or {}


def _init_migration_state_file(migration_state_path, config_names, reset_env=False):
    if os.path.isfile(migration_state_path):
        with open(migration_state_path, "r") as f:
            try:
                migration_state_dict = json.load(f)
            except json.JSONDecodeError as _e:
                migration_state_dict = {}
            except Exception as _e:
                migration_state_dict = {}
        for config_name in config_names:
            if config_name not in migration_state_dict:
                migration_state_dict[config_name] = {
                    "state": None,
                    "date_started": None,
                    "date_updated": None,
                    "uninstall_modules_retry_number": 0,
                    "migration_retry_number": 0,
                    "install_failed_modules": {},
                }
                if reset_env:
                    migration_state_dict[config_name].update(
                        {
                            "env_state": None,
                            "env_update_date": None,
                        }
                    )
            else:
                migration_state_dict[config_name].update(
                    {
                        "state": None,
                        "date_started": None,
                        "date_updated": None,
                        "uninstall_modules_retry_number": 0,
                        "migration_retry_number": 0,
                        "install_failed_modules": {},
                    }
                )
                if reset_env:
                    migration_state_dict[config_name].update(
                        {
                            "env_state": None,
                            "env_update_date": None,
                        }
                    )
    else:
        migration_state_dict = {
            config_name: {
                "state": None,
                "date_started": None,
                "date_updated": None,
                "env_state": None,
                "env_update_date": None,
                "uninstall_modules_retry_number": 0,
                "migration_retry_number": 0,
                "install_failed_modules": {},
            }
            for config_name in config_names
        }
    with open(migration_state_path, "w") as f:
        json.dump(migration_state_dict, f, sort_keys=True, indent=2)


def _update_migration_state_file(
    migration_state_path,
    config_name,
    state=None,
    date_started=None,
    env_state=None,
    env_update_date=None,
    uninstall_modules_retry_number=None,
    migration_retry_number=None,
    install_failed_modules=None,
):
    """
    Update the migration state file with the given parameters.

    :param migration_state_path: Path to the migration state file.
    :param config_name: Name of the configuration.
    :param state: New state for the configuration. Possible values are:
        - "draft"
        - "restored"
        - "starting"
        - "started"
        - "ready_for_migration"
        - "ready_to_prepare"
        - "failed"
        - "done"
    :param date_started: New date_started for the configuration.
    :param env_state: New env_state for the configuration.
    :param env_update_date: New env_update_date for the configuration.
    :param uninstall_modules_retry_number: New number of retries done for the
        uninstallation of pending modules of the configuration.
    :param migration_retry_number: New number of retries done for a failed
        migration step of the configuration.
    :param install_failed_modules: New ``{module_name: attempts}`` mapping of
        the modules of the configuration whose installation failed.
    :return: None
    """
    with open(migration_state_path, "r") as f:
        try:
            migration_state_dict = json.load(f)
        except json.JSONDecodeError as _e:
            migration_state_dict = {}
        except Exception as _e:
            migration_state_dict = {}
    # Ensure the config entry always exists, so that a configuration added after the
    # file was first created can still record its state (e.g. env_state="updated").
    migration_state_dict.setdefault(
        config_name,
        {
            "state": None,
            "date_started": None,
            "date_updated": None,
            "env_state": None,
            "env_update_date": None,
            "uninstall_modules_retry_number": 0,
            "migration_retry_number": 0,
            "install_failed_modules": {},
        },
    )
    if state is not None:
        migration_state_dict[config_name]["state"] = None if not state else state
    if date_started is not None:
        migration_state_dict[config_name]["date_started"] = date_started
    if env_state is not None:
        migration_state_dict[config_name]["env_state"] = env_state
    if env_update_date is not None:
        migration_state_dict[config_name]["env_update_date"] = env_update_date
    if uninstall_modules_retry_number is not None:
        migration_state_dict[config_name][
            "uninstall_modules_retry_number"
        ] = uninstall_modules_retry_number
    if migration_retry_number is not None:
        migration_state_dict[config_name][
            "migration_retry_number"
        ] = migration_retry_number
    if install_failed_modules is not None:
        migration_state_dict[config_name]["install_failed_modules"] = dict(
            install_failed_modules
        )
    migration_state_dict[config_name]["date_updated"] = datetime.now().strftime(
        "%Y-%m-%d %H:%M:%S"
    )
    with open(migration_state_path, "w") as f:
        json.dump(migration_state_dict, f, sort_keys=True, indent=2)


def _get_install_failed_modules_from_migration_state_file(
    migration_state_path, config_name
):
    """Return the ``{module_name: attempts}`` of the failed installations.

    :param migration_state_path: Path to the migration state file.
    :param config_name: Name of the configuration.
    :return: The stored mapping, empty when nothing failed yet.
    """
    entry = _get_migration_state_entry_from_file(migration_state_path, config_name)
    return dict(entry.get("install_failed_modules") or {})


def _get_migration_retry_number_from_migration_state_file(
    migration_state_path, config_name
):
    """Return the number of retries done for a failed migration step."""
    return (
        _get_migration_state_entry_from_file(migration_state_path, config_name).get(
            "migration_retry_number", 0
        )
        or 0
    )


def _get_retry_number_from_migration_state_file(migration_state_path, config_name):
    """Get the number of retries stored in the migration state file.

    :param migration_state_path: Path to the migration state file.
    :param config_name: Name of the configuration.
    :return: The stored retry number, defaulting to 0 when not found.
    """
    with open(migration_state_path, "r") as f:
        try:
            migration_state_dict = json.load(f)
        except Exception as _e:
            migration_state_dict = {}
        if migration_state_dict and migration_state_dict.get(config_name):
            return (
                migration_state_dict[config_name].get(
                    "uninstall_modules_retry_number", 0
                )
                or 0
            )
    return 0


def _get_migration_state_from_file(migration_state_path, config_names):
    """Get the migration state from the migration state file.

    :param migration_state_path: Path to the migration state file.
    :param config_names: List of config names or a single config name. When called with
    a list, it returns the latest config state, env_state, and name.
    :return: Tuple of state, env_state, and config name.
    """
    if isinstance(config_names, str):
        config_names = [config_names]
    state = None
    env_state = None
    config = None
    with open(migration_state_path, "r") as f:
        try:
            migration_state_dict = json.load(f)
        except json.JSONDecodeError as _e:
            migration_state_dict = {}
        except Exception as _e:
            migration_state_dict = {}
        for config_name in sorted(config_names, reverse=True):
            if migration_state_dict.get(config_name):
                state = migration_state_dict[config_name].get("state", None)
                env_state = migration_state_dict[config_name].get("env_state", None)
                config = config_name
                if state is not None:
                    break
    return state, env_state, config

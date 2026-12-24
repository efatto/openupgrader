import json
import logging
from urllib.request import Request, urlopen

logger = logging.getLogger(__name__)


def _check_oca_authorship(pkg_name, release):
    """
    Verify that the package on PyPI is an OCA package exposing ``release``.

    The public PyPI JSON API does not consistently expose the legacy
    ``ownership`` data anymore, so the author/maintainer fields and the project
    URLs pointing to the OCA GitHub organisation are used as a fallback. This
    prevents genuine OCA packages (and therefore their Odoo modules) from being
    silently skipped during a migration.
    """
    url = f"https://pypi.org/pypi/{pkg_name}/json"
    try:
        req = Request(url)
        # Use a short timeout to avoid blocking migration for too long
        with urlopen(req, timeout=10) as response:
            if response.status == 200:
                data = json.loads(response.read().decode())
                releases = data.get("releases", {})
                if release[:4] not in [r[:4] for r in releases]:
                    logger.warning(
                        "Package %s found on PyPI but without a %s release.",
                        pkg_name,
                        release[:4],
                    )
                    return False
                # legacy ownership metadata
                ownership = data.get("ownership", {})
                for role_info in ownership.get("roles", []):
                    if (
                        role_info.get("user") == "OCA"
                        and role_info.get("role") == "Owner"
                    ):
                        return True
                # author / maintainer / project url metadata
                info = data.get("info", {})
                author_values = " ".join(
                    str(info.get(key) or "")
                    for key in (
                        "author",
                        "author_email",
                        "maintainer",
                        "maintainer_email",
                        "home_page",
                        "project_url",
                        "download_url",
                    )
                )
                project_urls = info.get("project_urls") or {}
                author_values += " " + " ".join(
                    str(value) for value in project_urls.values()
                )
                normalized = author_values.lower()
                tokens = (
                    normalized.replace("/", " ")
                    .replace("(", " ")
                    .replace(")", " ")
                    .replace(",", " ")
                    .split()
                )
                if (
                    "odoo community association" in normalized
                    or "github.com/oca/" in normalized
                    or "oca" in tokens
                ):
                    return True
        logger.warning(
            "Package %s found on PyPI but not owned by OCA or not with release %s. "
            "Authorship check failed.",
            pkg_name,
            release,
        )
    except Exception as e:
        logger.info(
            "Unable to verify the OCA authorship of %s release %s: %s",
            pkg_name,
            release,
            e,
        )
    return False

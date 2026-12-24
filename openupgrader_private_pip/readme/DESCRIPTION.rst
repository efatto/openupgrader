This module extends OpenUpgrader with the pip installation behaviour used when
the Odoo addons are published on a private index.

The private index from ``PIP_EXTRA_INDEX_URL`` (or ``~/.pip/pip.conf``) is
tried before PyPI, PyPI is used only for packages whose metadata declares the
OCA as the author, and the dependencies of the installed addons are resolved
with a single compile step so that the private index cannot shadow a library
required by the target Odoo version.

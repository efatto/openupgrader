

# A tool to automate OpenUpgrade to upgrade Odoo in an easy way
<!-- /!\ Non OCA Context : Set here the badge of your runbot / runboat instance. -->
[![Pre-commit Status](https://github.com/efatto/openupgrader/actions/workflows/pre-commit.yml/badge.svg?branch=14.0)](https://github.com/efatto/openupgrader/actions/workflows/pre-commit.yml?query=branch%3A14.0)
[![Build Status](https://github.com/efatto/openupgrader/actions/workflows/test.yml/badge.svg?branch=14.0)](https://github.com/efatto/openupgrader/actions/workflows/test.yml?query=branch%3A14.0)
[![codecov](https://codecov.io/gh/efatto/openupgrader/branch/14.0/graph/badge.svg)](https://codecov.io/gh/efatto/openupgrader)
<!-- /!\ Non OCA Context : Set here the badge of your translation instance. -->

<!-- /!\ do not modify above this line -->

Modules to upgrade Odoo in-place

<!-- /!\ do not modify below this line -->

<!-- prettier-ignore-start -->

[//]: # (addons)

Available addons
----------------
addon | version | maintainers | summary
--- | --- | --- | ---
[openupgrader](openupgrader/) | 14.0.2.0.0 |  | Migrate Odoo automating OpenUpgrade.
[openupgrader_backup](openupgrader_backup/) | 14.0.1.0.0 |  | Migration backups through the auto_backup module.
[openupgrader_mail_template](openupgrader_mail_template/) | 14.0.1.0.0 |  | Convert the Jinja mail templates of a migrated database to QWeb.
[openupgrader_private_pip](openupgrader_private_pip/) | 14.0.1.0.0 |  | Install Odoo addons from a private pip index.
[openupgrader_private_repo](openupgrader_private_repo/) | 14.0.1.0.0 |  | Clone private git repositories with the configured credentials.
[openupgrader_purge](openupgrader_purge/) | 14.0.1.0.0 |  | Purge mail and attachment data before uninstalling modules.
[openupgrader_website](openupgrader_website/) | 14.0.1.0.0 |  | Replace the website hostname links during an OpenUpgrader migration.

[//]: # (end addons)

<!-- prettier-ignore-end -->

## Licenses

This repository is licensed under [AGPL-3.0](LICENSE).

However, each module can have a totally different license, as long as they adhere to Sergio Corato
policy. Consult each module's `__manifest__.py` file, which contains a `license` key
that explains its license.

----
<!-- /!\ Non OCA Context : Set here the full description of your organization. -->

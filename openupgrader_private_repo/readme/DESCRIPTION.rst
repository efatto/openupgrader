This module extends OpenUpgrader with private git repository support.

When the Odoo repository of a version is a private GitHub repository, the
clone URL is completed with the user and token stored on the remote repository
configuration.

The token is not written in the database snapshot used by the split of the
``openupgrader`` module: enter it again after upgrading from a pre-split
version.

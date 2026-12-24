This module extends OpenUpgrader with the mail template conversion step.

From Odoo 16.0 the mail bodies are rendered by QWeb only. A body migrated
from 15.0 or less keeps the Jinja filters and tests of the old engine, so the
template fails at render time. The module rewrites those expressions into QWeb
on the migrated database, saving the original bodies in the migration folder.

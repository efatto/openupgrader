This module extends OpenUpgrader with the website hostname replacement step.

Before the migration of every version, the URLs stored in the database that
point to the old website hostname are replaced with the new one, so that the
migrated database does not keep links to the production website.

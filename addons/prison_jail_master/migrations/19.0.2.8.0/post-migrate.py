# Part of TNPD Prison Management System.
# License: LGPL-3
#
# Re-runs the vacancy top-up of 19.0.2.7.0 with its improved matching: institutions that only had
# the single "Total Strength" line now get their rank-wise rows, and spelling variants such as
# "Manapparai" / "Manaparai" are recognised. Same logic, same safety: real per-role rows are never
# touched, so running it again changes nothing.

import importlib.util
import os


def migrate(cr, version: str) -> None:
    """Load the 2.7.0 top-up module and run it."""
    path = os.path.join(os.path.dirname(__file__), '..', '19.0.2.7.0', 'post-migrate.py')
    spec = importlib.util.spec_from_file_location('prison_vacancy_topup', path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    module.migrate(cr, version)

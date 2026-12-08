# Part of TNPD Prison Management System.
# License: LGPL-3
#
# Finishes the 19.0.2.9.2 sheet corrections. On dev the prison the statement calls "S.J. Paramathy"
# is named "Paramathay Vellore", so 19.0.2.9.2 could not find it and its Grade II Warder figure stayed
# at 5 instead of 4 (filled 3830 / vacancy 329 instead of 3829 / 330). 19.0.2.9.2 now also knows that
# spelling; this step runs it again. Only rows still at the old figure change, so nothing done is redone.

import importlib.util
import os

_SHEET = os.path.join(os.path.dirname(__file__), '..', '19.0.2.9.2', 'post-migrate.py')


def migrate(cr, version: str) -> None:
    """Re-run the 21.08.2026 sheet corrections; skipped on a fresh install (no version)."""
    if not version:
        return
    spec = importlib.util.spec_from_file_location('prison_vacancy_sheet', _SHEET)
    sheet = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(sheet)
    sheet.migrate(cr, version)

# Part of TNPD Prison Management System.
# License: LGPL-3
#
# Brings back the statement institutions that were archived by mistake.
#
# The department statement (4159 sanctioned / 3856 filled / 141 institutions) lists a few prisons
# whose jail record is archived on some servers, for example "Female Jail, Perurani". They still
# carry their rank-wise vacancy rows, but the Vacancy page now counts active prisons only, so
# without this step their figures drop out of the totals.
#
# A statement institution is un-archived only when no active jail already stands for it, exactly one
# archived jail has its exact name, and that jail holds real rank-wise rows. Anything else is left
# alone, so running it again changes nothing.

import importlib.util
import logging
import os

_logger = logging.getLogger(__name__)

_TOPUP = os.path.join(os.path.dirname(__file__), '..', '19.0.2.7.0', 'post-migrate.py')


def _load_topup():
    """The 19.0.2.7.0 module: it knows the statement, the placeholder and the active-jail lookup."""
    spec = importlib.util.spec_from_file_location('prison_vacancy_topup', _TOPUP)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def reactivate(cr, topup, statement: dict) -> list:
    """Un-archive the statement institutions that have no active jail. Returns their names."""
    restored = []
    for (name, jail_type), _rows in statement.items():
        clash = (topup.normalise(name), jail_type) in topup.fold_clashes(statement)
        if topup._resolve_jail(cr, name, jail_type, exact_only=clash):
            continue
        cr.execute("SELECT id FROM prison_jail WHERE name = %s AND NOT active", [name])
        archived = [r[0] for r in cr.fetchall()]
        if len(archived) == 1 and topup._has_rows(cr, archived[0]):
            cr.execute("UPDATE prison_jail SET active = true WHERE id = %s", [archived[0]])
            cr.execute("UPDATE prison_vacancy SET active = true WHERE prison_id = %s", [archived[0]])
            restored.append(name)
    return restored


def migrate(cr, version: str) -> None:
    """Un-archive the statement institutions; skipped on a fresh install (no version)."""
    if not version:
        return
    topup = _load_topup()
    restored = reactivate(cr, topup, topup.load_statement())
    _logger.info('[prison_jail_master] vacancy statement: %d archived institution(s) restored: %s',
                 len(restored), ', '.join(restored) or '-')

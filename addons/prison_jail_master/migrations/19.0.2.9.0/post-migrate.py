# Part of TNPD Prison Management System.
# License: LGPL-3
#
# Marks the statement institutions that are archived, so the Vacancy totals still count them.
#
# The department statement (4159 sanctioned / 3856 filled / 141 institutions) lists a few prisons
# whose jail record is archived on some servers, for example "Female Jail, Perurani". They still
# carry their rank-wise vacancy rows, but the Vacancy page counts active prisons only, so their
# figures would drop out of the totals. They stay archived (out of the prison lists); this step only
# sets their in_vacancy_statement flag, which the Vacancy totals also accept.
#
# A statement institution is flagged only when no active jail already stands for it, exactly one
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


def flag_archived(cr, topup, statement: dict) -> list:
    """Flag the archived statement institutions that have no active jail. Returns their names."""
    flagged = []
    for (name, jail_type), _rows in statement.items():
        clash = (topup.normalise(name), jail_type) in topup.fold_clashes(statement)
        if topup._resolve_jail(cr, name, jail_type, exact_only=clash):
            continue
        cr.execute("SELECT id FROM prison_jail WHERE name = %s AND NOT active", [name])
        archived = [r[0] for r in cr.fetchall()]
        if len(archived) == 1 and topup._has_rows(cr, archived[0]):
            cr.execute("UPDATE prison_jail SET in_vacancy_statement = true WHERE id = %s", [archived[0]])
            flagged.append(name)
    return flagged


def migrate(cr, version: str) -> None:
    """Flag the archived statement institutions; skipped on a fresh install (no version)."""
    if not version:
        return
    topup = _load_topup()
    flagged = flag_archived(cr, topup, topup.load_statement())
    _logger.info('[prison_jail_master] vacancy statement: %d archived institution(s) flagged for the totals: %s',
                 len(flagged), ', '.join(flagged) or '-')

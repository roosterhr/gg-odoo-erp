# Part of TNPD Prison Management System.
# License: LGPL-3
#
# Corrects the 19.0.2.9.0 flagging. That version flagged every archived jail that shared a statement
# name, which on dev also caught "S.J. Portonova" and "S.J. Women Dharmapuri": their prisons are
# already counted under the active names "Parangipet" and "Dharamapuri", so the Vacancy totals ran
# 22 sanctioned / 18 filled / 2 prisons too high. This clears every flag and sets only the three
# institutions that really have no active twin. Running it again changes nothing.

import importlib.util
import logging
import os

_logger = logging.getLogger(__name__)

_FLAGGING = os.path.join(os.path.dirname(__file__), '..', '19.0.2.9.0', 'post-migrate.py')


def _load_flagging():
    """The 19.0.2.9.0 module, which holds the list of institutions that may be flagged."""
    spec = importlib.util.spec_from_file_location('prison_vacancy_flagging', _FLAGGING)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def migrate(cr, version: str) -> None:
    """Clear all statement flags, then flag only the known three; skipped on a fresh install."""
    if not version:
        return
    flagging = _load_flagging()
    cr.execute("UPDATE prison_jail SET in_vacancy_statement = false WHERE in_vacancy_statement")
    topup = flagging._load_topup()
    flagged = flagging.flag_archived(cr, topup, flagging.known_archived(topup.load_statement()))
    _logger.info('[prison_jail_master] vacancy statement: %d archived institution(s) flagged for the totals: %s',
                 len(flagged), ', '.join(flagged) or '-')

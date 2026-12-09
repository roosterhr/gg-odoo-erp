# Part of TNPD Prison Management System.
# License: LGPL-3
#
# Shows the two women annexes in Prison Info and the women's prison list.
#
# The sheet "Vacancy list on 21.08.2026" lists three women annexes: Chengalpattu, Perurani and
# Tiruppur. Only "Tiruppur Annex" was an active Women Sub-Jail; the other two were archived general
# sub jails, so they were missing from the women's list (their posts were still counted in the Vacancy
# totals through the in_vacancy_statement flag). This step makes them active Women Sub-Jails, the same
# as Tiruppur Annex. The Vacancy totals do not change (4159 / 3829 / 330 / 141): they count a prison
# once, whether it is active or flagged.
#
# Each annex is touched only when exactly one jail has its exact name and it is not already an
# active women sub jail, so running this again, or on a server that was fixed by hand, changes nothing.

import logging

_logger = logging.getLogger(__name__)

# Statement name -> the jail record that carries it.
WOMEN_ANNEXES = ('D.J. Chengalpattu Women Annex', 'Female Jail, Perurani')


def activate_women_annexes(cr, names=WOMEN_ANNEXES) -> list:
    """Make each named annex an active Women Sub-Jail. Returns the names that were changed."""
    changed = []
    for name in names:
        cr.execute("SELECT id, active, jail_type, hierarchy_type FROM prison_jail WHERE name = %s", [name])
        found = cr.fetchall()
        if len(found) != 1:
            _logger.warning('[prison_jail_master] women annex %r: %d jail(s) with that name, left as is',
                            name, len(found))
            continue
        jail_id, active, jail_type, hierarchy = found[0]
        if active and jail_type == 'women_sub_jail' and hierarchy == 'women':
            continue
        cr.execute("UPDATE prison_jail SET active = true, jail_type = 'women_sub_jail', "
                   "hierarchy_type = 'women', write_date = now() WHERE id = %s", [jail_id])
        changed.append(name)
    return changed


def migrate(cr, version: str) -> None:
    """Activate the Chengalpattu and Perurani women annexes; skipped on a fresh install (no version)."""
    if not version:
        return
    changed = activate_women_annexes(cr)
    _logger.info('[prison_jail_master] women annexes made active: %s', ', '.join(changed) or 'none needed')

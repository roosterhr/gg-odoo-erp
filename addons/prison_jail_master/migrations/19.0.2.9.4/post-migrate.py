# Part of TNPD Prison Management System.
# License: LGPL-3
#
# Shows the three women annexes in Prison Info and the women's prison list, tagged "D.J.".
#
# The sheet "Vacancy list on 21.08.2026" lists three women annexes: Chengalpattu, Perurani and
# Tiruppur. Only "Tiruppur Annex" was an active Women Sub-Jail; the other two were archived general
# sub jails, so they were missing from the women's list (their posts were still counted in the Vacancy
# totals through the in_vacancy_statement flag). This step makes them active Women Sub-Jails and gives
# all three the same name pattern, "D.J. <place> (Women Annex)". A District Jail must have Hierarchy =
# General, so the type stays Women Sub-Jail; only the name carries the D.J. tag. The Vacancy totals do
# not change (4159 / 3829 / 330 / 141): they count a prison once, whether it is active or flagged.
#
# Each annex is touched only when exactly one jail has its old or new name and it is not already
# right, so running this again, or on a server that was fixed by hand, changes nothing.
#
# Two prisons also had the wrong type compared with the sheet: Cuddalore (15 posts) is a Special Sub
# Jail there, and Nanguneri (17 posts) is a Sub Jail. Only the type changes, so the figures stay the same.
# They are found by name + old type + General hierarchy and changed only when exactly one jail matches
# (Cuddalore also names the Central Prison and the Women Sub-Jail, which this never touches).

import logging

_logger = logging.getLogger(__name__)

# (name before, name after)
WOMEN_ANNEXES = (
    ('D.J. Chengalpattu Women Annex', 'D.J. Chengalpattu (Women Annex)'),
    ('Female Jail, Perurani', 'D.J. Thoothukudi @ Perurani (Women Annex)'),
    ('Tiruppur Annex', 'D.J. Tiruppur (Women Annex)'),
)

# (name, type before, type after); General hierarchy only
JAIL_TYPE_FIXES = (
    ('Cuddalore', 'sub_jail', 'special_sub_jail'),
    ('Nanguneri (Men)', 'special_sub_jail', 'sub_jail'),
)


def activate_women_annexes(cr, annexes=WOMEN_ANNEXES) -> list:
    """Rename each annex and make it an active Women Sub-Jail. Returns the new names that were changed."""
    changed = []
    for old, new in annexes:
        cr.execute("SELECT id, active, jail_type, hierarchy_type, name FROM prison_jail "
                   "WHERE name IN (%s, %s)", [old, new])
        found = cr.fetchall()
        if len(found) != 1:
            _logger.warning('[prison_jail_master] women annex %r: %d jail(s) with that name, left as is',
                            old, len(found))
            continue
        jail_id, active, jail_type, hierarchy, name = found[0]
        if name == new and active and jail_type == 'women_sub_jail' and hierarchy == 'women':
            continue
        cr.execute("UPDATE prison_jail SET name = %s, active = true, jail_type = 'women_sub_jail', "
                   "hierarchy_type = 'women', write_date = now() WHERE id = %s", [new, jail_id])
        changed.append(new)
    return changed


def fix_jail_types(cr, fixes=JAIL_TYPE_FIXES) -> list:
    """Set the sheet's jail type on each listed prison. Returns the names that were changed."""
    changed = []
    for name, old_type, new_type in fixes:
        cr.execute("SELECT id FROM prison_jail WHERE name = %s AND jail_type = %s "
                   "AND hierarchy_type = 'general'", [name, old_type])
        found = cr.fetchall()
        if len(found) != 1:
            _logger.info('[prison_jail_master] jail type %r: %d jail(s) still %s, left as is',
                         name, len(found), old_type)
            continue
        cr.execute("UPDATE prison_jail SET jail_type = %s, write_date = now() WHERE id = %s",
                   [new_type, found[0][0]])
        changed.append(name)
    return changed


def migrate(cr, version: str) -> None:
    """Tag the women annexes and fix two jail types; skipped on a fresh install (no version)."""
    if not version:
        return
    changed = activate_women_annexes(cr)
    _logger.info('[prison_jail_master] women annexes updated: %s', ', '.join(changed) or 'none needed')
    typed = fix_jail_types(cr)
    _logger.info('[prison_jail_master] jail types fixed: %s', ', '.join(typed) or 'none needed')

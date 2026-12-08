# Part of TNPD Prison Management System.
# License: LGPL-3
#
# TOP-UP of prison.designation.vacancy from the department's "Jailer to Grade II Warder"
# statement (designation_rebuild.csv shipped with the 19.0.2.5.0 migration, whose rows sum to
# 4159 sanctioned / 3829 filled / 330 vacancy, as on the 21.08.2026 sheet; see 19.0.2.9.2).
#
# Why: the 19.0.2.5.0 rebuild resolves each institution by exact name + jail_type and skips the
# ones it cannot find. On environments where a few institutions are named differently (for example
# "S.J. Keeranur (Closed)", or a women's sub jail created after the rebuild ran) those institutions
# ended up with NO per-role rows, so the Vacancy page fell short of the statement.
#
# What it does: for every CSV institution that currently has no per-role rows, find its jail by
# exact name, then by a normalised name (prefix "S.J."/"D.J." and suffix "(Closed)" ignored, doubled
# letters and Tamil spelling variants such as th/t folded), and insert its rows. An institution that
# only carries the single "Total Strength" placeholder line counts as having no per-role rows: that
# placeholder is replaced by the real rank-wise rows. Real per-role rows are never deleted or edited,
# so it is safe to run again. Institutions it still cannot resolve are logged by name.

import csv
import logging
import os
import re

_logger = logging.getLogger(__name__)

_CSV = os.path.join(os.path.dirname(__file__), '..', '19.0.2.5.0', 'designation_rebuild.csv')
_PLACEHOLDER = 'Total Strength'
_NOISE = re.compile(r'^(?:s\.?j\.?|d\.?j\.?)\s+|\s*\(\s*(?:temporary\s+)?closed\s*\)\s*$', re.IGNORECASE)


def normalise(name: str) -> str:
    """Comparison key: no "S.J."/"D.J." prefix or "(Closed)" suffix, lower-cased, doubled letters
    folded and th/dh read as t/d, so "Manaparai" = "Manapparai" and "Madurantagam" = "Maduranthagam"."""
    key = _NOISE.sub('', _NOISE.sub('', (name or '').strip())).strip().lower()
    return re.sub(r'(.)\1+', r'\1', key).replace('th', 't').replace('dh', 'd')


def fold_clashes(statement: dict) -> set:
    """{(key, jail_type)} that two different statement institutions share after folding.

    Folding is too coarse for these ("Chennai - I" / "Chennai - II", "Tirupathur" / "Tiruppathur"
    are different prisons), so they are only ever matched by their exact name.
    """
    seen = {}
    for name, jail_type in statement:
        seen.setdefault((normalise(name), jail_type), set()).add(name)
    return {key for key, names in seen.items() if len(names) > 1}


def load_statement(path: str = _CSV) -> dict:
    """{(canonical name, jail_type): [(role, sanctioned, filled), ...]} from the statement CSV."""
    grouped = {}
    with open(path, encoding='utf-8-sig') as fh:
        for row in csv.DictReader(fh):
            key = (row['canonical'], row['jail_type'])
            grouped.setdefault(key, []).append(
                (row['role'], int(row['sanctioned']), int(row['filled'])))
    return grouped


def _resolve_jail(cr, name: str, jail_type: str, exact_only: bool = False):
    """Id of the one ACTIVE jail that is `name` (exactly, then normalised) of `jail_type`, else None.

    Archived jails are ignored: an archived duplicate must not make a name ambiguous.
    `exact_only` skips the normalised match, for names that fold onto another institution's.

    When no jail of that type has the name, a single jail of another type is accepted, but only if
    it has no per-role rows yet, so an institution typed differently on this server is still found.
    """
    cr.execute("SELECT id FROM prison_jail WHERE name = %s AND jail_type = %s AND active", [name, jail_type])
    found = [r[0] for r in cr.fetchall()]
    if len(found) == 1:
        return found[0]
    if exact_only:
        return None
    cr.execute("SELECT id, name, jail_type FROM prison_jail WHERE active")
    wanted = normalise(name)
    same_name = [(jid, jtype) for jid, jname, jtype in cr.fetchall() if normalise(jname) == wanted]
    typed = [jid for jid, jtype in same_name if jtype == jail_type]
    if len(typed) == 1:
        return typed[0]
    other = [jid for jid, jtype in same_name if jtype != jail_type and not _has_rows(cr, jid)]
    return other[0] if not typed and len(other) == 1 else None


def _has_rows(cr, jail_id: int) -> bool:
    """True when the jail has real per-role rows (the "Total Strength" placeholder does not count)."""
    cr.execute("""SELECT 1 FROM prison_designation_vacancy
                   WHERE prison_id = %s AND COALESCE(role_name, '') <> %s LIMIT 1""",
               [jail_id, _PLACEHOLDER])
    return bool(cr.fetchone())


def _clear_placeholder(cr, jail_id: int) -> None:
    """Remove the single "Total Strength" line, which the real rank-wise rows replace."""
    cr.execute("DELETE FROM prison_designation_vacancy WHERE prison_id = %s AND role_name = %s",
               [jail_id, _PLACEHOLDER])


def _insert_rows(cr, jail_id: int, rows: list, role_ids: dict) -> None:
    """Insert one vacancy row per (role, sanctioned, filled) for the jail."""
    for role, sanctioned, filled in rows:
        cr.execute("""
            INSERT INTO prison_designation_vacancy
                (prison_id, role_id, sanctioned_strength, filled_strength,
                 prison_name, hierarchy_type, role_name, display_name,
                 vacancy_count, last_updated, create_uid, write_uid, create_date, write_date)
            SELECT pj.id, %(rid)s, %(s)s, %(f)s, pj.name, pj.hierarchy_type, %(role)s,
                   pj.name || ' — ' || %(role)s, GREATEST(0, %(s)s - %(f)s),
                   now(), 1, 1, now(), now()
              FROM prison_jail pj WHERE pj.id = %(pid)s
        """, {'rid': role_ids[role], 's': sanctioned, 'f': filled, 'role': role, 'pid': jail_id})


def topup(cr, statement: dict) -> tuple:
    """Insert the statement's rows for institutions that have none. Returns (filled, unresolved).

    An institution whose roles are not all defined on this server is skipped and logged by name.
    """
    cr.execute("SELECT name, id FROM prison_role")
    role_ids = dict(cr.fetchall())
    clashes = fold_clashes(statement)
    filled, unresolved = [], []
    for (name, jail_type), rows in statement.items():
        jail_id = _resolve_jail(cr, name, jail_type, exact_only=(normalise(name), jail_type) in clashes)
        if not jail_id:
            unresolved.append('%s <%s>' % (name, jail_type))
        elif _has_rows(cr, jail_id):
            continue
        elif not all(r[0] in role_ids for r in rows):
            _logger.warning('[prison_jail_master] vacancy top-up: %s skipped, unknown role(s): %s', name,
                            ', '.join(sorted({r[0] for r in rows if r[0] not in role_ids})))
        else:
            _clear_placeholder(cr, jail_id)
            _insert_rows(cr, jail_id, rows, role_ids)
            filled.append(name)
    return filled, unresolved


def migrate(cr, version: str) -> None:
    """Top up the vacancy rows from the statement; skipped on a fresh install (no version)."""
    if not version:
        return
    filled, unresolved = topup(cr, load_statement())
    _logger.info('[prison_jail_master] vacancy top-up: %d institution(s) filled: %s',
                 len(filled), ', '.join(filled) or '-')
    if unresolved:
        _logger.warning('[prison_jail_master] vacancy top-up: %d institution(s) not found: %s',
                        len(unresolved), '; '.join(unresolved))

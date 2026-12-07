# Part of TNPD Prison Management System.
# License: LGPL-3
#
# TOP-UP of prison.designation.vacancy from the department's "Jailer to Grade II Warder"
# statement (designation_rebuild.csv shipped with the 19.0.2.5.0 migration, whose rows sum to
# 4159 sanctioned / 3856 filled / 303 vacancy).
#
# Why: the 19.0.2.5.0 rebuild resolves each institution by exact name + jail_type and skips the
# ones it cannot find. On environments where a few institutions are named differently (for example
# "S.J. Keeranur (Closed)", or a women's sub jail created after the rebuild ran) those institutions
# ended up with NO per-role rows, so the Vacancy page fell short of the statement.
#
# What it does: for every CSV institution that currently has no per-role rows, find its jail by
# exact name, then by a normalised name (prefix "S.J."/"D.J." and suffix "(Closed)" ignored), and
# insert its rows. It never deletes or edits existing rows, so it is safe to run again.
# Institutions it still cannot resolve are logged by name.

import csv
import logging
import os
import re

_logger = logging.getLogger(__name__)

_CSV = os.path.join(os.path.dirname(__file__), '..', '19.0.2.5.0', 'designation_rebuild.csv')
_NOISE = re.compile(r'^(?:s\.?j\.?|d\.?j\.?)\s+|\s*\(\s*(?:temporary\s+)?closed\s*\)\s*$', re.IGNORECASE)


def normalise(name):
    """Institution name without its "S.J."/"D.J." prefix or "(Closed)" suffix, lower-cased."""
    return _NOISE.sub('', _NOISE.sub('', (name or '').strip())).strip().lower()


def load_statement(path=_CSV):
    """{(canonical name, jail_type): [(role, sanctioned, filled), ...]} from the statement CSV."""
    grouped = {}
    with open(path, encoding='utf-8-sig') as fh:
        for row in csv.DictReader(fh):
            key = (row['canonical'], row['jail_type'])
            grouped.setdefault(key, []).append(
                (row['role'], int(row['sanctioned']), int(row['filled'])))
    return grouped


def _resolve_jail(cr, name, jail_type):
    """Id of the one jail that is `name` (exactly, then normalised) of `jail_type`, else None."""
    cr.execute("SELECT id FROM prison_jail WHERE name = %s AND jail_type = %s", [name, jail_type])
    found = [r[0] for r in cr.fetchall()]
    if len(found) != 1:
        cr.execute("SELECT id, name FROM prison_jail WHERE jail_type = %s", [jail_type])
        wanted = normalise(name)
        found = [jid for jid, jname in cr.fetchall() if normalise(jname) == wanted]
    return found[0] if len(found) == 1 else None


def _has_rows(cr, jail_id):
    cr.execute("SELECT 1 FROM prison_designation_vacancy WHERE prison_id = %s LIMIT 1", [jail_id])
    return bool(cr.fetchone())


def _insert_rows(cr, jail_id, rows, role_ids):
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


def topup(cr, statement):
    """Insert the statement's rows for institutions that have none. Returns (filled, unresolved)."""
    cr.execute("SELECT name, id FROM prison_role")
    role_ids = dict(cr.fetchall())
    filled, unresolved = [], []
    for (name, jail_type), rows in statement.items():
        jail_id = _resolve_jail(cr, name, jail_type)
        if not jail_id:
            unresolved.append('%s <%s>' % (name, jail_type))
        elif not _has_rows(cr, jail_id) and all(r[0] in role_ids for r in rows):
            _insert_rows(cr, jail_id, rows, role_ids)
            filled.append(name)
    return filled, unresolved


def migrate(cr, version):
    if not version:
        return
    filled, unresolved = topup(cr, load_statement())
    _logger.info('[prison_jail_master] vacancy top-up: %d institution(s) filled: %s',
                 len(filled), ', '.join(filled) or '-')
    if unresolved:
        _logger.warning('[prison_jail_master] vacancy top-up: %d institution(s) not found: %s',
                        len(unresolved), '; '.join(unresolved))

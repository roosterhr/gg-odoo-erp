# Part of TNPD Prison Management System.
# License: LGPL-3
#
# Brings the filled strength in line with the department sheet "Vacancy list on 21.08.2026".
#
# The sheet agrees with the earlier statement on every sanctioned figure (4159), but 20 rank-wise
# filled figures in 16 institutions are lower or higher by a few posts. Net effect: filled 3856 -> 3829
# and vacancy 303 -> 330. The statement CSV shipped with 19.0.2.5.0 carries the new figures already,
# so environments that rebuild from it are right; this step corrects the rows that were created from
# the older figures.
#
# A row is changed only while it still holds the old figure. A row someone has since edited by hand
# is left alone, so running this again, or after manual edits, never overwrites real work.

import importlib.util
import logging
import os

_logger = logging.getLogger(__name__)

# (institution, jail_type, role, filled before, filled on the 21.08.2026 sheet)
CORRECTIONS = (
    ('Arani', 'sub_jail', 'Grade II Warder', 2, 1),
    ('Chennai - I', 'central_jail', 'Grade II Warder', 79, 76),
    ('Chennai - II', 'central_jail', 'Grade II Warder', 116, 115),
    ('Coimbatore', 'central_jail', 'Grade II Warder', 148, 146),
    ('Cuddalore', 'central_jail', 'Chief Head Warder', 23, 22),
    ('D.J. Dharmapuri', 'district_jail', 'Grade II Warder', 18, 17),
    ('Karur', 'sub_jail', 'Chief Head Warder', 2, 1),
    ('Madurai', 'spw', 'Grade II Warder', 15, 16),
    ('Nilakottai', 'women_sub_jail', 'Grade II Warder', 6, 4),
    ('Palayamkottai', 'central_jail', 'Grade I Warder', 79, 76),
    ('Poonamallee (Men)', 'special_sub_jail', 'Assistant Jailer', 1, 0),
    ('S.J. Paramathy', 'sub_jail', 'Grade II Warder', 5, 4),
    ('Saidapet', 'sub_jail', 'Grade II Warder', 5, 4),
    ('Salem (Women)', 'special_sub_jail', 'Grade II Warder', 17, 14),
    ('Thuckalay', 'women_sub_jail', 'Grade II Warder', 6, 5),
    ('Vellore', 'central_jail', 'Jailer', 2, 1),
    ('Vellore', 'central_jail', 'Chief Head Warder', 27, 26),
    ('Vellore', 'central_jail', 'Grade II Warder', 106, 105),
    ('Vellore', 'spw', 'Grade I Warder', 15, 13),
    ('Villupuram', 'women_sub_jail', 'Grade I Warder', 2, 1),
)

# Statement name -> the name the same prison carries on a server where it was renamed.
_RENAMED = {'S.J. Paramathy': 'Paramathay Vellore'}

_TOPUP = os.path.join(os.path.dirname(__file__), '..', '19.0.2.7.0', 'post-migrate.py')


def _load_topup():
    """The 19.0.2.7.0 module: it knows the statement and how to find a jail by name."""
    spec = importlib.util.spec_from_file_location('prison_vacancy_topup', _TOPUP)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _find_jail(cr, topup, name: str, jail_type: str, exact_only: bool):
    """The active jail for a statement name; falls back to the renamed spelling in _RENAMED."""
    jail_id = topup._resolve_jail(cr, name, jail_type, exact_only=exact_only)
    if jail_id or name not in _RENAMED:
        return jail_id
    cr.execute("SELECT id FROM prison_jail WHERE name = %s AND active", [_RENAMED[name]])
    found = [r[0] for r in cr.fetchall()]
    return found[0] if len(found) == 1 else None


def apply_corrections(cr, topup, statement: dict) -> tuple:
    """Set the new filled figure on every row still at the old one. Returns (changed, not_found).

    `changed` counts rows updated; `not_found` lists the institutions with no matching active jail.
    """
    clashes = topup.fold_clashes(statement)
    changed, not_found = 0, []
    for name, jail_type, role, old, new in CORRECTIONS:
        jail_id = _find_jail(cr, topup, name, jail_type, (topup.normalise(name), jail_type) in clashes)
        if not jail_id:
            not_found.append('%s <%s>' % (name, jail_type))
            continue
        cr.execute("""UPDATE prison_designation_vacancy
                         SET filled_strength = %(new)s,
                             vacancy_count = GREATEST(0, sanctioned_strength - %(new)s),
                             write_date = now()
                       WHERE prison_id = %(pid)s AND role_name = %(role)s AND filled_strength = %(old)s""",
                   {'new': new, 'old': old, 'pid': jail_id, 'role': role})
        changed += cr.rowcount
    return changed, not_found


def migrate(cr, version: str) -> None:
    """Apply the 21.08.2026 sheet's filled figures; skipped on a fresh install (no version)."""
    if not version:
        return
    topup = _load_topup()
    changed, not_found = apply_corrections(cr, topup, topup.load_statement())
    _logger.info('[prison_jail_master] vacancy sheet 21.08.2026: %d of %d filled figure(s) updated',
                 changed, len(CORRECTIONS))
    if not_found:
        _logger.warning('[prison_jail_master] vacancy sheet 21.08.2026: institution(s) not found: %s',
                        '; '.join(not_found))

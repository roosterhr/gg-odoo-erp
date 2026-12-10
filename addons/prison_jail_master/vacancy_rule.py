# Part of TNPD Prison HR. License: LGPL-3
"""
One definition of an institution's sanctioned / filled strength.

An institution's figures are the sum of its per-role rows (the six canonical roles, general and
women hierarchy only), which is what the Vacancy page shows. The prison-level header row can drift
from those rows, so it is used only for an institution that has no per-role rows at all.

Every screen that shows or exports vacancy figures reads them through this module, so the rule is
changed in one place.
"""

from typing import Any, Dict, List, Tuple

CANONICAL_ROLE_IDS: Tuple[int, ...] = (1, 2, 3, 4, 5, 6)
COUNTED_HIERARCHY_TYPES: Tuple[str, ...] = ('general', 'women')

# SQL parameters for EFFECTIVE_VACANCY_SQL, in order.
EFFECTIVE_VACANCY_PARAMS: Tuple[Tuple, ...] = (CANONICAL_ROLE_IDS, COUNTED_HIERARCHY_TYPES)

# One row per active prison_vacancy header: the institution, and its sanctioned strength and
# vacancy taken from the role rows, falling back to the header when it has none.
EFFECTIVE_VACANCY_SQL = """
    SELECT pv.prison_name, pv.prison_type,
           COALESCE(d.s, pv.sanctioned_strength) AS sanctioned,
           COALESCE(d.s, pv.sanctioned_strength) - COALESCE(d.f, pv.occupied_count) AS vacancy
      FROM prison_vacancy pv
      LEFT JOIN (SELECT dv.prison_id, SUM(dv.sanctioned_strength) AS s,
                        SUM(dv.filled_strength) AS f
                   FROM prison_designation_vacancy dv
                   JOIN prison_role r ON r.id = dv.role_id AND r.active
                  WHERE dv.role_id IN %s
                    AND dv.hierarchy_type IN %s
                  GROUP BY dv.prison_id) d ON d.prison_id = pv.prison_id
     WHERE pv.active = true
"""


def role_row_domain() -> List[Tuple[str, str, Any]]:
    """Search domain for the per-role rows that count towards an institution's figures."""
    return [
        ('role_id', 'in', list(CANONICAL_ROLE_IDS)),
        ('role_id.active', '=', True),
        ('hierarchy_type', 'in', list(COUNTED_HIERARCHY_TYPES)),
    ]


COUNTED_INSTITUTIONS_SQL = """
    SELECT COUNT(DISTINCT dv.prison_id)
      FROM prison_designation_vacancy dv
     WHERE dv.role_id IN %s
       AND dv.hierarchy_type IN %s
"""


def counted_institutions(cr: Any) -> int:
    """How many institutions the Vacancy page counts (the ones with per-role rows)."""
    cr.execute(COUNTED_INSTITUTIONS_SQL, [CANONICAL_ROLE_IDS, COUNTED_HIERARCHY_TYPES])
    return int(cr.fetchone()[0] or 0)


def role_row_totals(designation_vacancy: Any) -> Dict[int, Tuple[int, int]]:
    """
    {prison id: (sanctioned, filled)} summed over the counted per-role rows.

    `designation_vacancy` is the prison.designation.vacancy model (any environment). A prison
    with no counted rows is absent from the result, so callers can fall back to its header row.
    """
    totals: Dict[int, list] = {}
    for row in designation_vacancy.search(role_row_domain()):
        sums = totals.setdefault(row.prison_id.id, [0, 0])
        sums[0] += row.sanctioned_strength
        sums[1] += row.filled_strength
    return {pid: (s, f) for pid, (s, f) in totals.items()}

# Part of TNPD Prison Management System.
# License: LGPL-3

"""
Unit tests for the vacancy statement and the 19.0.2.7.0 top-up. No database needed.

    python addons/prison_jail_master/tests/test_vacancy_statement.py
"""

import importlib.util
import pathlib
import unittest

_DIR = pathlib.Path(__file__).resolve().parents[1] / 'migrations' / '19.0.2.7.0'
_spec = importlib.util.spec_from_file_location('topup_migration', _DIR / 'post-migrate.py')
topup = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(topup)


class TestVacancyStatement(unittest.TestCase):

    def test_statement_adds_up_to_the_official_figures(self):
        rows = [r for group in topup.load_statement().values() for r in group]
        self.assertEqual(sum(r[1] for r in rows), 4159)
        self.assertEqual(sum(r[2] for r in rows), 3829)

    def test_names_ignore_prefix_and_closed_suffix(self):
        self.assertEqual(topup.normalise('S.J. Keeranur (Closed)'), 'keranur')
        self.assertEqual(topup.normalise('D.J. Attur'), 'atur')
        self.assertEqual(topup.normalise('Kodaikanal (Temporary Closed)'), 'kodaikanal')
        self.assertEqual(topup.normalise('Nilakottai'), 'nilakotai')

    def test_spelling_variants_meet(self):
        self.assertEqual(topup.normalise('Manaparai'), topup.normalise('Manapparai (Closed)'))
        self.assertEqual(topup.normalise('Madurantagam'), topup.normalise('Maduranthagam'))
        self.assertNotEqual(topup.normalise('Dharapuram'), topup.normalise('Dharmapuri'))

    def test_distinct_prisons_that_fold_together_are_flagged(self):
        clashes = topup.fold_clashes(topup.load_statement())
        self.assertEqual({k[0] for k in clashes}, {topup.normalise('Chennai - I'), topup.normalise('Tirupathur')})
        self.assertTrue({'sub_jail', 'central_jail'} >= {k[1] for k in clashes})


class FakeCursor:
    """Just enough of a cursor for the top-up queries, backed by lists."""

    def __init__(self, jails, rows, roles):
        self.jails, self.rows, self.roles, self._out = jails, rows, roles, []

    def execute(self, sql, params=None):
        sql = ' '.join(sql.split())
        if sql == 'SELECT id FROM prison_jail WHERE name = %s AND active':
            self._out = [(j['id'],) for j in self.jails if j['name'] == params[0] and j['active']]
        elif sql.startswith('SELECT id FROM prison_jail WHERE name'):
            self._out = [(j['id'],) for j in self.jails
                         if j['name'] == params[0] and j['type'] == params[1] and j['active']]
        elif sql.startswith('SELECT id, name, jail_type FROM prison_jail'):
            self._out = [(j['id'], j['name'], j['type']) for j in self.jails if j['active']]
        elif sql.startswith('SELECT 1 FROM prison_designation_vacancy'):
            self._out = [(1,)] if any(p == params[0] and r != params[1] for p, r in self.rows) else []
        elif sql.startswith('DELETE FROM prison_designation_vacancy'):
            self.rows[:] = [(p, r) for p, r in self.rows if not (p == params[0] and r == params[1])]
        elif sql.startswith('INSERT INTO prison_designation_vacancy'):
            self.rows.append((params['pid'], params['role']))
        elif sql.startswith('SELECT name, id FROM prison_role'):
            self._out = list(self.roles.items())

    def fetchall(self):
        return self._out

    def fetchone(self):
        return self._out[0] if self._out else None


class TestTopup(unittest.TestCase):

    def _run(self, jails, rows, statement):
        cr = FakeCursor(jails, rows, {'Jailer': 1, 'Warder': 2})
        return topup.topup(cr, statement), rows

    def test_placeholder_is_replaced_by_rank_rows(self):
        jails = [{'id': 1, 'name': 'Thuckalay', 'type': 'sub_jail', 'active': True}]
        statement = {('Thuckalay', 'sub_jail'): [('Jailer', 1, 1), ('Warder', 5, 4)]}
        (filled, unresolved), rows = self._run(jails, [(1, 'Total Strength')], statement)
        self.assertEqual((filled, unresolved), (['Thuckalay'], []))
        self.assertEqual(sorted(rows), [(1, 'Jailer'), (1, 'Warder')])

    def test_real_rows_are_left_alone(self):
        jails = [{'id': 1, 'name': 'Thuckalay', 'type': 'sub_jail', 'active': True}]
        statement = {('Thuckalay', 'sub_jail'): [('Jailer', 1, 1)]}
        (filled, _), rows = self._run(jails, [(1, 'Warder')], statement)
        self.assertEqual((filled, rows), ([], [(1, 'Warder')]))

    def test_archived_duplicate_does_not_block_the_match(self):
        jails = [{'id': 1, 'name': 'Manapparai', 'type': 'sub_jail', 'active': True},
                 {'id': 2, 'name': 'Manaparai', 'type': 'sub_jail', 'active': False}]
        statement = {('Manapparai', 'sub_jail'): [('Jailer', 1, 1)]}
        (filled, _), rows = self._run(jails, [], statement)
        self.assertEqual((filled, rows), (['Manapparai'], [(1, 'Jailer')]))

    def test_clashing_names_match_exactly_only(self):
        jails = [{'id': 1, 'name': 'Tirupathur', 'type': 'sub_jail', 'active': True}]
        statement = {('Tirupathur', 'sub_jail'): [('Jailer', 1, 1)],
                     ('Tiruppathur', 'sub_jail'): [('Jailer', 2, 2)]}
        (filled, unresolved), rows = self._run(jails, [], statement)
        self.assertEqual(filled, ['Tirupathur'])
        self.assertEqual(unresolved, ['Tiruppathur <sub_jail>'])
        self.assertEqual(rows, [(1, 'Jailer')])

    def test_unknown_role_is_skipped(self):
        jails = [{'id': 1, 'name': 'Thuckalay', 'type': 'sub_jail', 'active': True}]
        statement = {('Thuckalay', 'sub_jail'): [('Superintendent', 1, 1)]}
        (filled, _), rows = self._run(jails, [], statement)
        self.assertEqual((filled, rows), ([], []))


_RESTORE_PATH = pathlib.Path(__file__).resolve().parents[1] / 'migrations' / '19.0.2.9.0' / 'post-migrate.py'
_restore_spec = importlib.util.spec_from_file_location('restore_migration', _RESTORE_PATH)
restore = importlib.util.module_from_spec(_restore_spec)
_restore_spec.loader.exec_module(restore)


class ArchiveCursor(FakeCursor):
    """FakeCursor that also answers the archived-jail lookup and the flag update."""

    def execute(self, sql, params=None):
        sql = ' '.join(sql.split())
        if sql.startswith('SELECT id FROM prison_jail WHERE name = %s AND NOT active'):
            self._out = [(j['id'],) for j in self.jails if j['name'] == params[0] and not j['active']]
        elif sql.startswith('UPDATE prison_jail SET in_vacancy_statement = false'):
            for jail in self.jails:
                jail['flagged'] = False
        elif sql.startswith('UPDATE prison_jail SET in_vacancy_statement'):
            next(j for j in self.jails if j['id'] == params[0])['flagged'] = True
        else:
            super().execute(sql, params)


class TestFlagArchived(unittest.TestCase):

    def _run(self, jails, rows, statement):
        cr = ArchiveCursor(jails, rows, {'Jailer': 1})
        return restore.flag_archived(cr, topup, statement), jails

    def test_archived_statement_institution_is_flagged_and_stays_archived(self):
        jails = [{'id': 7, 'name': 'Female Jail, Perurani', 'type': 'sub_jail', 'active': False}]
        statement = {('Female Jail, Perurani', 'sub_jail'): [('Jailer', 1, 1)]}
        restored, jails = self._run(jails, [(7, 'Jailer')], statement)
        self.assertEqual((restored, jails[0]['active'], jails[0].get('flagged')),
                         (['Female Jail, Perurani'], False, True))

    def test_archived_duplicate_of_an_active_prison_is_not_flagged(self):
        jails = [{'id': 1, 'name': 'Manapparai', 'type': 'sub_jail', 'active': True},
                 {'id': 2, 'name': 'Manapparai', 'type': 'sub_jail', 'active': False}]
        statement = {('Manapparai', 'sub_jail'): [('Jailer', 1, 1)]}
        restored, jails = self._run(jails, [(2, 'Jailer')], statement)
        self.assertEqual((restored, jails[1].get('flagged')), ([], None))

    def test_archived_jail_without_rows_is_not_flagged(self):
        jails = [{'id': 7, 'name': 'SICA, Tiruchirappalli', 'type': 'special_sub_jail', 'active': False}]
        statement = {('SICA, Tiruchirappalli', 'special_sub_jail'): [('Jailer', 1, 1)]}
        restored, jails = self._run(jails, [], statement)
        self.assertEqual((restored, jails[0].get('flagged')), ([], None))


_FIX_PATH = pathlib.Path(__file__).resolve().parents[1] / 'migrations' / '19.0.2.9.1' / 'post-migrate.py'
_fix_spec = importlib.util.spec_from_file_location('flag_fix_migration', _FIX_PATH)
flag_fix = importlib.util.module_from_spec(_fix_spec)
_fix_spec.loader.exec_module(flag_fix)


class TestOnlyTheKnownThree(unittest.TestCase):

    def test_only_the_three_known_institutions_can_be_flagged(self):
        statement = topup.load_statement()
        names = {key[0] for key in restore.known_archived(statement)}
        self.assertEqual(names, set(restore.ARCHIVED_IN_STATEMENT))
        self.assertNotIn('S.J. Portonova', names)
        self.assertNotIn('S.J. Women Dharmapuri', names)

    def test_the_three_add_up_to_the_gap_the_statement_leaves(self):
        rows = [r for key, group in topup.load_statement().items()
                if key[0] in restore.ARCHIVED_IN_STATEMENT for r in group]
        self.assertEqual((sum(r[1] for r in rows), sum(r[2] for r in rows)), (18, 17))

    def test_fix_clears_a_wrong_flag_and_keeps_the_right_one(self):
        jails = [{'id': 7, 'name': 'Female Jail, Perurani', 'type': 'sub_jail', 'active': False, 'flagged': True},
                 {'id': 8, 'name': 'S.J. Portonova', 'type': 'sub_jail', 'active': False, 'flagged': True}]
        cr = ArchiveCursor(jails, [(7, 'Jailer'), (8, 'Jailer')], {'Jailer': 1})
        flag_fix.migrate(cr, '19.0.2.9.0')
        self.assertEqual([j['flagged'] for j in jails], [True, False])


_SHEET_PATH = pathlib.Path(__file__).resolve().parents[1] / 'migrations' / '19.0.2.9.2' / 'post-migrate.py'
_sheet_spec = importlib.util.spec_from_file_location('sheet_migration', _SHEET_PATH)
sheet = importlib.util.module_from_spec(_sheet_spec)
_sheet_spec.loader.exec_module(sheet)


class SheetCursor(FakeCursor):
    """FakeCursor that also applies the filled-figure UPDATE to a dict of {(jail id, role): [sanctioned, filled]}."""

    def __init__(self, jails, figures):
        super().__init__(jails, [], {})
        self.figures, self.rowcount = figures, 0

    def execute(self, sql, params=None):
        sql = ' '.join(sql.split())
        if sql.startswith('UPDATE prison_designation_vacancy'):
            key = (params['pid'], params['role'])
            self.rowcount = 0
            if key in self.figures and self.figures[key][1] == params['old']:
                self.figures[key][1] = params['new']
                self.rowcount = 1
        else:
            super().execute(sql, params)


class TestSheetCorrections(unittest.TestCase):

    def test_the_statement_already_carries_the_sheet_figures(self):
        filled = {(k[0], k[1], r[0]): r[2] for k, rows in topup.load_statement().items() for r in rows}
        for name, jail_type, role, _old, new in sheet.CORRECTIONS:
            self.assertEqual(filled[(name, jail_type, role)], new, (name, role))

    def test_corrections_lower_filled_by_27_and_nothing_else_moves(self):
        self.assertEqual(sum(new - old for *_k, old, new in sheet.CORRECTIONS), -27)
        self.assertEqual(len(sheet.CORRECTIONS), 20)
        self.assertEqual(len({c[:3] for c in sheet.CORRECTIONS}), 20)

    def _run(self, figures):
        jails = [{'id': 1, 'name': 'Arani', 'type': 'sub_jail', 'active': True}]
        cr = SheetCursor(jails, figures)
        return sheet.apply_corrections(cr, topup, topup.load_statement()), figures

    def test_a_row_at_the_old_figure_is_updated(self):
        (changed, _), figures = self._run({(1, 'Grade II Warder'): [6, 2]})
        self.assertEqual((changed, figures[(1, 'Grade II Warder')]), (1, [6, 1]))

    def test_a_row_edited_by_hand_is_left_alone(self):
        (changed, _), figures = self._run({(1, 'Grade II Warder'): [6, 4]})
        self.assertEqual((changed, figures[(1, 'Grade II Warder')]), (0, [6, 4]))

    def test_running_it_twice_changes_nothing_more(self):
        figures = {(1, 'Grade II Warder'): [6, 2]}
        self._run(figures)
        (changed, _), figures = self._run(figures)
        self.assertEqual((changed, figures[(1, 'Grade II Warder')]), (0, [6, 1]))

    def test_a_renamed_institution_is_found_by_its_other_spelling(self):
        jails = [{'id': 9, 'name': 'Paramathay Vellore', 'type': 'special_sub_jail', 'active': True}]
        figures = {(9, 'Grade II Warder'): [6, 5]}
        (changed, _), _ = sheet.apply_corrections(SheetCursor(jails, figures), topup, topup.load_statement()), figures
        self.assertEqual((changed, figures[(9, 'Grade II Warder')]), (1, [6, 4]))

    def test_institutions_missing_on_a_server_are_reported_not_fatal(self):
        (_, not_found), _ = self._run({})
        self.assertIn('Vellore <central_jail>', not_found)
        self.assertNotIn('Arani <sub_jail>', not_found)


_ANNEX_PATH = pathlib.Path(__file__).resolve().parents[1] / 'migrations' / '19.0.2.9.4' / 'post-migrate.py'
_annex_spec = importlib.util.spec_from_file_location('annex_migration', _ANNEX_PATH)
annex = importlib.util.module_from_spec(_annex_spec)
_annex_spec.loader.exec_module(annex)


class AnnexCursor:
    """Cursor over a list of jail dicts for the annex step."""

    def __init__(self, jails):
        self.jails, self._out = jails, []

    def execute(self, sql, params=None):
        sql = ' '.join(sql.split())
        if sql.startswith('SELECT id, active'):
            self._out = [(j['id'], j['active'], j['type'], j['hier'], j['name'])
                         for j in self.jails if j['name'] in params]
        elif sql.startswith('UPDATE prison_jail SET name'):
            for j in self.jails:
                if j['id'] == params[1]:
                    j.update(name=params[0], active=True, type='women_sub_jail', hier='women')

    def fetchall(self):
        return self._out


NEW_NAMES = ['D.J. Chengalpattu (Women Annex)', 'D.J. Thoothukudi @ Perurani (Women Annex)',
             'D.J. Tiruppur (Women Annex)']


class TestWomenAnnexes(unittest.TestCase):

    def _jails(self):
        return [
            {'id': 291, 'name': 'D.J. Chengalpattu Women Annex', 'active': False, 'type': 'sub_jail', 'hier': 'general'},
            {'id': 305, 'name': 'Female Jail, Perurani', 'active': False, 'type': 'sub_jail', 'hier': 'general'},
            {'id': 353, 'name': 'Tiruppur Annex', 'active': True, 'type': 'women_sub_jail', 'hier': 'women'},
        ]

    def test_annexes_become_active_women_sub_jails_with_the_dj_name(self):
        jails = self._jails()
        changed = annex.activate_women_annexes(AnnexCursor(jails))
        self.assertEqual(changed, NEW_NAMES)
        self.assertEqual([j['name'] for j in jails], NEW_NAMES)
        self.assertTrue(all(j['active'] and j['type'] == 'women_sub_jail' and j['hier'] == 'women' for j in jails))

    def test_running_it_twice_changes_nothing_more(self):
        jails = self._jails()
        annex.activate_women_annexes(AnnexCursor(jails))
        self.assertEqual(annex.activate_women_annexes(AnnexCursor(jails)), [])

    def test_a_server_already_renamed_by_hand_is_left_alone(self):
        jails = self._jails()
        for j, n in zip(jails, NEW_NAMES):
            j.update(name=n, active=True, type='women_sub_jail', hier='women')
        self.assertEqual(annex.activate_women_annexes(AnnexCursor(jails)), [])

    def test_an_annex_with_two_jails_of_that_name_is_left_alone(self):
        jails = self._jails() + [dict(self._jails()[0], id=999)]
        changed = annex.activate_women_annexes(AnnexCursor(jails))
        self.assertEqual(changed, NEW_NAMES[1:])
        self.assertFalse(jails[0]['active'])

    def test_a_server_without_the_annexes_is_not_an_error(self):
        self.assertEqual(annex.activate_women_annexes(AnnexCursor([])), [])


class TypeCursor:
    """Cursor over a list of jail dicts for the jail-type step."""

    def __init__(self, jails):
        self.jails, self._out = jails, []

    def execute(self, sql, params=None):
        sql = ' '.join(sql.split())
        if sql.startswith('SELECT id FROM prison_jail WHERE name'):
            self._out = [(j['id'],) for j in self.jails
                         if j['name'] == params[0] and j['type'] == params[1] and j['hier'] == 'general']
        elif sql.startswith('UPDATE prison_jail SET jail_type'):
            for j in self.jails:
                if j['id'] == params[1]:
                    j['type'] = params[0]

    def fetchall(self):
        return self._out


class TestJailTypeFixes(unittest.TestCase):

    def _jails(self):
        return [
            {'id': 3, 'name': 'Cuddalore', 'type': 'central_jail', 'hier': 'general'},
            {'id': 309, 'name': 'Cuddalore', 'type': 'sub_jail', 'hier': 'general'},
            {'id': 293, 'name': 'Cuddalore', 'type': 'women_sub_jail', 'hier': 'women'},
            {'id': 302, 'name': 'Nanguneri (Men)', 'type': 'special_sub_jail', 'hier': 'general'},
        ]

    def test_the_two_prisons_get_the_sheet_type_and_the_others_are_untouched(self):
        jails = self._jails()
        self.assertEqual(annex.fix_jail_types(TypeCursor(jails)), ['Cuddalore', 'Nanguneri (Men)'])
        self.assertEqual([j['type'] for j in jails],
                         ['central_jail', 'special_sub_jail', 'women_sub_jail', 'sub_jail'])

    def test_running_it_twice_changes_nothing_more(self):
        jails = self._jails()
        annex.fix_jail_types(TypeCursor(jails))
        self.assertEqual(annex.fix_jail_types(TypeCursor(jails)), [])

    def test_two_matching_jails_are_left_alone(self):
        jails = self._jails() + [{'id': 999, 'name': 'Cuddalore', 'type': 'sub_jail', 'hier': 'general'}]
        self.assertEqual(annex.fix_jail_types(TypeCursor(jails)), ['Nanguneri (Men)'])
        self.assertEqual(jails[1]['type'], 'sub_jail')

    def test_a_server_without_them_is_not_an_error(self):
        self.assertEqual(annex.fix_jail_types(TypeCursor([])), [])


if __name__ == '__main__':
    unittest.main()

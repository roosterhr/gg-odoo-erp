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
        self.assertEqual(sum(r[2] for r in rows), 3856)

    def test_names_ignore_prefix_and_closed_suffix(self):
        self.assertEqual(topup.normalise('S.J. Keeranur (Closed)'), 'keranur')
        self.assertEqual(topup.normalise('D.J. Attur'), 'atur')
        self.assertEqual(topup.normalise('Kodaikanal (Temporary Closed)'), 'kodaikanal')
        self.assertEqual(topup.normalise('Nilakottai'), 'nilakotai')

    def test_spelling_variants_meet(self):
        self.assertEqual(topup.normalise('Manaparai'), topup.normalise('Manapparai (Closed)'))
        self.assertEqual(topup.normalise('Madurantagam'), topup.normalise('Maduranthagam'))
        self.assertNotEqual(topup.normalise('Dharapuram'), topup.normalise('Dharmapuri'))


if __name__ == '__main__':
    unittest.main()

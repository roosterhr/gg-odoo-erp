# Part of TNPD Prison HR Employee Extension.
# License: LGPL-3

"""
Women annex staff: each annex lists the women posted to it, not the district jail's.

A women's annex is a place of its own (its own sanctioned / filled / vacant figures), but its
officers are often still posted to the district jail it belongs to. ``_post_annex_staff()``
posts them to the annex. Only the officers' postings change: the sanctioned / filled / vacant
figures live in their own table and are not touched, so the totals stay exactly as they are.
"""

import logging
import re

from odoo import api, models
from odoo.addons.prison_jail_master.raven_shim import raven_log

_logger = logging.getLogger(__name__)


# 'D.J. Chengalpattu Women Annex', 'D.J, Thoothukudi @ Perurani (Women Anex)', 'Female Jail, Perurani'
_ANNEX = re.compile(r'\bann?ex(e|ure)?\b|^\s*female\s+jail', re.I)
# words that say it is an annex, not which place it is
_ANNEX_WORDS = re.compile(r'\b(annexure|annexe|annex|anex|female|women|woman|jail)\b')


class PrisonJail(models.Model):
    _inherit = 'prison.jail'

    @api.model
    def _annex_tokens(self, name: str) -> frozenset:
        """The words that name the place: 'D.J. Tiruppur Women Annexure' is {'tiruppur'}."""
        tokens = frozenset(self._master_key(_ANNEX_WORDS.sub(' ', (name or '').lower())).split())
        raven_log(level='DEBUG', criticality='P4', message='annex name tokens built',
                  context={'final_status': 200, 'result': 'ok', 'reason_code': 'ANNEX_TOKENS_OK', 'duration_ms': 0,
                           'dependency_name': 'regex', 'operation': 'annex_tokens', 'attempt': 1,
                           'trace_id': '', 'error_class': '', 'token_count': len(tokens)})
        return tokens

    @api.model
    def _annex_district(self, annex, districts, dist_tokens=None):
        """The one district jail the annex belongs to (by name), else empty."""
        tokens = self._annex_tokens(annex.name)
        if not tokens:
            return self.browse()
        dist_tokens = dist_tokens or {d.id: self._annex_tokens(d.name) for d in districts}
        hits = districts.filtered(lambda d: tokens <= dist_tokens[d.id])
        hits = hits.filtered(lambda d: dist_tokens[d.id] == tokens) or hits
        district = hits if len(hits) == 1 else self.browse()
        raven_log(level='DEBUG', criticality='P4', message='annex district resolved',
                  context={'final_status': 200, 'result': 'ok', 'reason_code': 'ANNEX_DISTRICT_RESOLVED', 'duration_ms': 0,
                           'dependency_name': 'postgres', 'operation': 'annex_district', 'attempt': 1,
                           'trace_id': '', 'error_class': '', 'candidates': len(hits)})
        return district

    def _personnel_scope_ids(self) -> list:
        """
        The prisons whose officers the Personnel "prison" filter shows for this one: itself, plus
        its women annexes (a district jail) or the jails under it (a women's central prison, whose
        officers are posted to its sub jails).
        """
        self.ensure_one()
        Jail = self.with_context(active_test=False)
        ids = [self.id]
        if self.jail_type == 'district_jail':
            annexes = Jail.search([('jail_type', 'in', ('sub_jail', 'women_sub_jail')), ('active', '=', True)]
                                  ).filtered(lambda j: _ANNEX.search(j.name or ''))
            districts = Jail.search([('jail_type', '=', 'district_jail'), ('active', '=', True)])
            dist_tokens = {d.id: self._annex_tokens(d.name) for d in districts}
            ids += [a.id for a in annexes if self._annex_district(a, districts, dist_tokens) == self]
        elif self.jail_type == 'spw':
            ids += Jail.search([('parent_id', '=', self.id)]).ids
        return ids

    @api.model
    def _post_annex_staff(self) -> list:
        """
        Post the women of a district jail to its annex, when it is clear who they are: the annex
        needs exactly as many officers as its filled figure says, and exactly that many women are
        posted at the district jail. Anything less clear is left for HR to decide (and logged).
        Safe to run again; returns what it moved. The strength figures are never written.
        """
        Jail, Employee = self.with_context(active_test=False), self.env['hr.employee']
        Vacancy = self.env['prison.designation.vacancy']
        districts = Jail.search([('jail_type', '=', 'district_jail'), ('active', '=', True)])
        annexes = Jail.search([('jail_type', 'in', ('sub_jail', 'women_sub_jail')), ('active', '=', True)]
                              ).filtered(lambda j: _ANNEX.search(j.name or ''))
        dist_tokens = {d.id: self._annex_tokens(d.name) for d in districts}
        moved = []
        for annex in annexes:
            district = self._annex_district(annex, districts, dist_tokens)
            if not district:
                continue
            need = sum(Vacancy.search([('prison_id', '=', annex.id)]).mapped('filled_strength')) \
                - Employee.search_count([('x_sub_jail_id', '=', annex.id)])
            women = Employee.search([('x_district_jail_id', '=', district.id), ('x_sub_jail_id', '=', False),
                                     ('x_gender', '=', 'female')])
            if need <= 0 or not women:
                continue
            if len(women) != need:
                _logger.warning('annex staff: %s needs %s more officers, %s women are posted at %s: left for HR to choose',
                                annex.name, need, len(women), district.name)
                continue
            women.write({'x_district_jail_id': False, 'x_sub_jail_id': annex.id})
            moved.append('%s: %s women posted from %s' % (annex.name, len(women), district.name))
        for line in moved:
            _logger.info('annex staff: %s', line)
        raven_log(level='INFO', criticality='P4', message='annex staff posting finished',
                  context={'final_status': 200, 'result': 'ok', 'reason_code': 'ANNEX_STAFF_POSTED', 'duration_ms': 0,
                           'dependency_name': 'postgres', 'operation': 'post_annex_staff', 'attempt': 1,
                           'trace_id': '', 'error_class': '', 'annexes_updated': len(moved),
                           'task_id': 'post_annex_staff', 'stage': 'complete', 'impact_scope': 'hr.employee postings'})
        return moved

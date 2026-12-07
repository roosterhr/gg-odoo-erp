# Part of TNPD Prison HR Employee Extension.
# License: LGPL-3

"""
Institution master: one institution with everything linked to it
================================================================

GET /api/jails/<id>/overview
    One institution with its staff, vacancy, requests and transfers, and the list of jails under
    it. Staff, requests and transfers are those posted AT this institution only: a central
    prison does not include the officers of the jails under it (open that jail for them).
    Optional: ?staff_limit=50&q=<name or code>. Officers, requests and transfers follow the
    caller's area, as everywhere else. Closed institutions are included and say so.
"""

import json
import logging
from typing import Any, Dict, List, Optional, Tuple

from odoo import SUPERUSER_ID, http
from odoo.api import Environment
from odoo.http import request

from odoo.addons.prison_jail_master.raven_shim import raven_log
from odoo.addons.prison_jail_master.vacancy_rule import role_row_domain
from ..scope import scoped
from .employee_api import EmployeeAPI

_logger = logging.getLogger(__name__)


def _vacancy_of(jail: Any) -> Optional[Dict[str, int]]:
    """
    One institution's sanctioned / filled / vacancy, counted the way the Vacancy page counts it
    (see prison_jail_master.vacancy_rule): the sum of its per-role rows, with the prison-level
    header row used only when the institution has no per-role rows at all.
    """
    root = Environment(request.cr, SUPERUSER_ID, {})
    rows = root['prison.designation.vacancy'].search(
        [('prison_id', '=', jail.id)] + role_row_domain())
    if rows:
        s = sum(rows.mapped('sanctioned_strength'))
        f = sum(rows.mapped('filled_strength'))
        raven_log(level='DEBUG', criticality='P4', message='institution vacancy from role rows',
                  context={'dependency_name': 'postgres', 'operation': 'vacancy_role_rows', 'duration_ms': 0,
                           'result': 'ok', 'error_class': '', 'attempt': 1, 'trace_id': '',
                           'final_status': 'role_rows', 'reason_code': 'ROLE_ROWS_PRESENT'})
        return {'sanctioned': s, 'occupied': f, 'vacancy': s - f}
    header = root['prison.vacancy'].with_context(active_test=False).search(
        [('prison_id', '=', jail.id)], limit=1)
    raven_log(level='WARN', criticality='P3', message='institution has no role rows, vacancy falls back to header',
              error_code='VACANCY_HEADER_FALLBACK',
              context={'dependency_name': 'postgres', 'operation': 'vacancy_header_fallback', 'duration_ms': 0,
                       'result': 'header_missing' if not header else 'header_used', 'error_class': '',
                       'attempt': 1, 'trace_id': '', 'final_status': 'fallback',
                       'reason_code': 'NO_ROLE_ROWS', 'prison_id': jail.id})
    if not header:
        return None
    return {'sanctioned': header.sanctioned_strength, 'occupied': header.occupied_count,
            'vacancy': header.vacancy_count}


class JailMasterApiController(http.Controller):

    def _json(self, data: Dict[str, Any], status: int = 200) -> Any:
        """JSON HTTP response for `data`."""
        raven_log(level='DEBUG', criticality='P4', message='institution api response',
                  context={'dependency_name': 'werkzeug_response', 'operation': 'make_response',
                           'duration_ms': 0, 'result': 'ok' if status < 400 else 'error',
                           'error_class': '', 'attempt': 1, 'trace_id': '',
                           'final_status': status, 'reason_code': 'RESPONSE'})
        return request.make_response(
            json.dumps(data, default=str),
            headers=[('Content-Type', 'application/json')], status=status,
        )

    def _err(self, message: str, status: int = 400) -> Any:
        """JSON error response with success=False."""
        return self._json({'success': False, 'message': message}, status)

    def _admin(self) -> Tuple[Optional[int], Optional[Any]]:
        """(user id, None) for an admin caller, else (None, the error response to return)."""
        uid = request.session.uid
        if not uid:
            return None, self._err('Authentication required', 401)
        user = request.env['res.users'].sudo().browse(uid)
        if user.share or not (user.has_group('base.group_system') or user.has_group('base.group_erp_manager')):
            raven_log(level='WARN', criticality='P3', message='institution api: admin privileges required',
                      error_code='JAIL_MASTER_FORBIDDEN',
                      context={'actor': uid, 'requested_action': 'institution_overview',
                               'resource': 'prison.jail', 'required_permission': 'admin',
                               'decision': 'deny', 'reason_code': 'NOT_ADMIN', 'policy_version': '1',
                               'dependency_name': 'res.users', 'operation': 'has_group', 'duration_ms': 0,
                               'result': 'denied', 'error_class': '', 'attempt': 1, 'trace_id': '',
                               'final_status': 403})
            return None, self._err('Admin privileges required', 403)
        return uid, None

    # ── one institution, with everything linked to it ─────────────────────────

    @staticmethod
    def _posted_at(sub: str, district: str, central: str, jail_id: int) -> List[Any]:
        """
        Domain for "this record is at exactly this institution" (used for requests and transfers).

        A record carries the whole chain (a sub-jail officer also has the district and central
        prison links), so the place it is at is the most specific link that is set: sub-jail,
        else district, else central prison. Matching any link would count the jails under a
        prison as the prison's own.
        """
        return ['|', '|',
                (sub, '=', jail_id),
                '&', (sub, '=', False), (district, '=', jail_id),
                '&', '&', (sub, '=', False), (district, '=', False), (central, '=', jail_id)]

    def _vacancy_of(self, jail: Any) -> Optional[Dict[str, int]]:
        """The Vacancy page's figures for one institution (sum of its per-role rows)."""
        return _vacancy_of(jail)

    @staticmethod
    def _staff_limit(kw: Dict[str, Any]) -> int:
        """Requested ?staff_limit, clamped to 1..200 (default 50 when missing or not a number)."""
        try:
            return max(1, min(200, int(kw.get('staff_limit', 50))))
        except (TypeError, ValueError):
            raven_log(level='WARN', criticality='P4', message='institution overview: bad staff_limit, default used',
                      error_code='JAIL_BAD_STAFF_LIMIT',
                      context={'triggering_error': 'ValueError', 'attempt': 1, 'max_attempts': 1, 'backoff_ms': 0,
                               'recovery_selected': 'default_limit', 'fallback_target': 50,
                               'exit_condition': 'default_applied', 'result': 'recovered',
                               'dependency_name': 'request_params', 'operation': 'parse_staff_limit',
                               'error_class': 'ValueError', 'trace_id': ''})
            return 50

    @staticmethod
    def _staff_of(Employee: Any, jail: Any, kw: Dict[str, Any], limit: int) -> Tuple[List[Any], Any, Dict[str, int]]:
        """(posted-here domain, the listed officers, headcount by designation) for one institution."""
        # The very same "posted at this institution" rule the Employees list uses for its jail
        # filter (most specific link wins, and the original text posting stands in for an officer
        # with no link yet), so this drawer and that list always show the same people.
        posted = EmployeeAPI()._build_filter_domain({'jail_id': str(jail.id)})
        staff_domain = list(posted)
        if kw.get('q'):
            staff_domain += ['|', ('name', 'ilike', kw['q']), ('x_employee_code', 'ilike', kw['q'])]
        staff = Employee.search(staff_domain, limit=limit, order='name')
        by_designation = {}
        for emp in Employee.search(posted):
            key = emp.x_designation or 'Unassigned'
            by_designation[key] = by_designation.get(key, 0) + 1
        return posted, staff, by_designation

    @staticmethod
    def _fmt_request(r: Any) -> Dict[str, Any]:
        """One transfer request as the drawer lists it."""
        return {
            'id': r.id, 'state': r.state, 'transfer_type': r.transfer_type,
            'score': r.reason_score,
            'employee': {'id': r.employee_id.id, 'employee_id': r.employee_id.x_employee_code or '',
                         'name': r.employee_id.name or '', 'designation': r.employee_id.x_designation or ''},
            'from': (r.current_sub_jail or r.current_district_jail or r.current_central_prison).name or '',
            'to': (r.requested_sub_jail or r.requested_district_jail or r.requested_central_prison).name or '',
        }

    @staticmethod
    def _institution_of(jail: Any) -> Dict[str, Any]:
        """The institution itself: identity, closure state, parent and the jails under it."""
        return {
            'id': jail.id, 'name': jail.name, 'jail_type': jail.jail_type,
            'hierarchy_type': jail.hierarchy_type, 'active': jail.active,
            'is_closed': bool(jail.is_closed), 'closed_remarks': jail.closed_remarks or '',
            'parent': {'id': jail.parent_id.id, 'name': jail.parent_id.name} if jail.parent_id else None,
            'children': [{'id': c.id, 'name': c.name, 'jail_type': c.jail_type, 'is_closed': bool(c.is_closed)}
                         for c in jail.child_ids.with_context(active_test=False).filtered('active')],
        }

    @staticmethod
    def _staff_block(Employee: Any, posted: List[Any], staff: Any, by_designation: Dict[str, int]) -> Dict[str, Any]:
        """Headcount, headcount by designation and the listed officers posted at the institution."""
        return {
            'total': Employee.search_count(posted),
            'by_designation': sorted(({'designation': k, 'count': v} for k, v in by_designation.items()),
                                     key=lambda x: -x['count']),
            'employees': [{
                'id': e.id, 'employee_id': e.x_employee_code or '', 'name': e.name or '',
                'designation': e.x_designation or '',
                'posting': (e.x_sub_jail_id or e.x_district_jail_id or e.x_central_jail_id).name or '',
            } for e in staff],
        }

    @http.route('/api/jails/<int:jail_id>/overview', auth='none', type='http', methods=['GET'], csrf=False)
    def overview(self, jail_id: int, **kw: Any) -> Any:
        """GET /api/jails/<id>/overview: one institution with staff, vacancy, requests and transfers."""
        uid, err = self._admin()
        if err:
            return err
        jail = request.env['prison.jail'].sudo().with_context(active_test=False).browse(jail_id).exists()
        if not jail:
            raven_log(level='WARN', criticality='P3', message='institution overview: institution not found',
                      error_code='JAIL_NOT_FOUND',
                      context={'final_status': 404, 'result': 'not_found', 'reason_code': 'JAIL_NOT_FOUND',
                               'duration_ms': 0, 'jail_id': jail_id,
                               'dependency_name': 'postgres', 'operation': 'jail_lookup',
                               'error_class': '', 'attempt': 1, 'trace_id': ''})
            return self._err('Institution not found', 404)
        limit = self._staff_limit(kw)

        Employee = scoped(request.env, 'hr.employee')
        posted, staff, by_designation = self._staff_of(Employee, jail, kw, limit)

        vacancy = self._vacancy_of(jail)

        Request = scoped(request.env, 'transfer.approval.request')
        places = lambda prefix: self._posted_at(
            prefix + 'sub_jail', prefix + 'district_jail', prefix + 'central_prison', jail.id)
        incoming = Request.search(places('requested_') + [('state', 'in', ('pending', 'approved'))], order='id desc', limit=30)
        outgoing = Request.search(places('current_') + [('state', 'in', ('pending', 'approved'))], order='id desc', limit=30)

        raven_log(level='INFO', criticality='P4', message='institution overview served',
                  context={'final_status': 200, 'result': 'ok', 'reason_code': 'OVERVIEW_OK', 'duration_ms': 0,
                           'jail_id': jail.id, 'staff_total': len(staff),
                           'dependency_name': 'postgres', 'operation': 'overview_queries',
                           'error_class': '', 'attempt': 1, 'trace_id': ''})
        return self._json({
            'success': True,
            'institution': self._institution_of(jail),
            'staff': self._staff_block(Employee, posted, staff, by_designation),
            'vacancy': vacancy,
            'requests': {
                'incoming': [self._fmt_request(r) for r in incoming if r.state == 'pending'],
                'outgoing': [self._fmt_request(r) for r in outgoing if r.state == 'pending'],
            },
            'transfers': {
                'incoming': [self._fmt_request(r) for r in incoming if r.state == 'approved'],
                'outgoing': [self._fmt_request(r) for r in outgoing if r.state == 'approved'],
            },
        })

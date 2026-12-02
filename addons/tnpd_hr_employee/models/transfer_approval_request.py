# Part of TNPD Prison HR Employee Extension.
# License: LGPL-3

import logging
import re
from datetime import date

from odoo import api, fields, models
from odoo.exceptions import UserError, ValidationError

from odoo.addons.prison_jail_master import geo

from ..transfer_documents import reasons_need_documents, validate_files

_logger = logging.getLogger(__name__)

# Tenure threshold (days): every posting is 3 years.
_TENURE_DAYS_STANDARD = 1095  # 36 months

# Jail types that act as a "central prison" for suggestions: the Special Prison
# for Women is the women's counterpart of a central prison.
_CENTRAL_TIER_TYPES = ('central_jail', 'spw')
# How many other central prisons to offer when the officer's own has no open post.
_NEARBY_CENTRAL_LIMIT = 3


class TransferApprovalRequest(models.Model):
    """
    Transfer Approval Request workflow model.

    Jail selection follows a strict three-tier cascade:
        Central Jail  →  District Jail  →  Sub Jail

    Onchange methods reset dependent fields when a parent changes; the
    ``_check_requested_jail_hierarchy`` constraint enforces the same rules
    at save time (covers API / batch writes that bypass onchange).

    State machine:
        draft     →  pending   (action_submit)
        pending   →  approved  (action_approve — updates employee jail posting)
        pending   →  rejected  (action_reject)
        pending   →  returned  (action_return — returned for correction)
        draft     →  cancelled (action_cancel)
        pending   →  cancelled (action_cancel)
    """

    _name = 'transfer.approval.request'
    _inherit = ['tnpd.scope.mixin']
    _description = 'Transfer Approval Request'
    _rec_name = 'employee_id'
    _order = 'create_date desc'

    # ── Transfer classification ───────────────────────────────────────────────

    transfer_type = fields.Selection(
        selection=[
            ('request', 'Transfer Request'),
            ('tenure', 'Tenure Transfer'),
            ('admin_grounds', 'Administrative Grounds'),
        ],
        string='Transfer Type',
        required=True,
        default='request',
        index=True,
    )

    # Reason for a transfer request, with the priority score (out of 10) used to
    # sort pending requests. Highest score first. Scores are for sorting only;
    # nothing is approved or rejected because of them.
    REASON_SCORES = {
        'illness_self':               8,
        'retirement_one_year':        7,
        'spouse_working':             6,
        'single_parent':              5,
        'ex_serviceman':              4,
        'illness_family':             3,
        'long_service_outside_range': 2,
        'mutual_request':             1,
        # Older requests only. Shown as before; it was never split into
        # "self" or "family" illness, so it keeps the higher score.
        'medical_reasons':            8,
        'others':                     0,
    }

    # Kept so older requests still display, but no longer allowed on new ones.
    LEGACY_REASONS = ('medical_reasons',)

    reason_category = fields.Selection(
        selection=[
            ('illness_self',               'Serious illness to self'),
            ('retirement_one_year',        'Retirement within one year'),
            ('spouse_working',             'Spouse employed'),
            ('single_parent',              'Single parent'),
            ('ex_serviceman',              'Ex-serviceman'),
            ('illness_family',             'Illness to spouse / children'),
            ('long_service_outside_range', 'Long service in outside range'),
            ('mutual_request',             'Mutual request'),
            ('medical_reasons',            'Medical reasons (older requests)'),
            ('others',                     'Others'),
        ],
        string='Reason Category',
        index=True,
    )

    reason_ids = fields.Many2many(
        comodel_name='tnpd.transfer.reason',
        relation='transfer_request_reason_rel',
        column1='request_id',
        column2='reason_id',
        string='Reasons',
        help='All the reasons the officer gave. ``reason_category`` keeps the main one '
             '(the heaviest) so older screens and filters keep working.',
    )

    reason_score = fields.Integer(
        string='Priority Score',
        compute='_compute_reason_score',
        store=True,
        index=True,
        help='Sum of the weights of all the reasons chosen. Used to rank requests '
             'and suggest applicants; it never approves or rejects anything.',
    )

    ta_da_eligible = fields.Boolean(
        string='Eligible for TA/DA',
        compute='_compute_ta_da_eligible', store=True, readonly=False,
        help='Printed on the transfer order. A transfer made on the own request of the '
             'officer is not eligible; others are, unless changed on the order.',
    )
    order_ids = fields.Many2many(
        'transfer.order', 'transfer_order_request_rel', 'request_id', 'order_id',
        string='Transfer Orders', copy=False,
    )

    @api.depends('transfer_type')
    def _compute_ta_da_eligible(self):
        for rec in self:
            rec.ta_da_eligible = rec.transfer_type != 'request'

    def _live_order(self):
        """The order (draft or issued) this transfer is in, if any."""
        self.ensure_one()
        return self.order_ids.filtered(lambda o: o.state != 'cancelled')[:1]

    def _create_draft_order(self):
        """Give an approved transfer its draft order. Never blocks the approval."""
        try:
            with self.env.cr.savepoint():
                self.env['transfer.order'].sudo()._draft_for_transfers(self)
        except Exception:
            _logger.exception('Could not create the transfer order for TRF/%s', self.ids)

    def action_print_transfer_order(self):
        """Print button on an approved transfer: open its order as a PDF."""
        self.ensure_one()
        if self.state != 'approved':
            raise UserError('The transfer order can only be printed for approved transfers.')
        order = self.env['transfer.order'].sudo()._draft_for_transfers(self)
        return order.action_print()

    MIN_SERVICE_PARAM = 'tnpd.transfer.min_service_years'
    MIN_CURRENT_JAIL_PARAM = 'tnpd.transfer.min_current_jail_years'

    @api.model
    def _combine_scores(self, scores):
        """
        One score from the weights of every reason chosen: their sum.

        A single reason scores exactly its weight, as before.
        """
        return int(sum(s or 0 for s in scores))

    def _reason_weights(self):
        """The weights behind this request: its reasons, else its old single reason."""
        self.ensure_one()
        if self.reason_ids:
            return self.reason_ids.mapped('score')
        if self.reason_category:
            known = self.env['tnpd.transfer.reason'].sudo().search(
                [('code', '=', self.reason_category)], limit=1)
            return [known.score if known else self.REASON_SCORES.get(self.reason_category, 0)]
        return []

    @api.depends('reason_category', 'reason_ids', 'reason_ids.score')
    def _compute_reason_score(self):
        for rec in self:
            rec.reason_score = self._combine_scores(rec._reason_weights())

    def _sync_main_reason(self):
        """Keep ``reason_category`` the heaviest of ``reason_ids`` (for older screens and filters)."""
        allowed = {key for key, _label in self._fields['reason_category'].selection}
        for rec in self.filtered('reason_ids'):
            main = rec.reason_ids.sorted(lambda r: (-r.score, r.sequence))[:1]
            code = main.code if main.code in allowed else 'others'
            if rec.reason_category != code:
                rec.with_context(skip_reason_sync=True).write({'reason_category': code})

    @api.model
    def _reasons_from_payload(self, data, required=False):
        """
        (reasons, error) from a request body.

        Accepts ``reason_categories`` (a list, or a comma separated string) and, as before,
        a single ``reason_category``. Each must be a reason officers can still choose; a
        retired or unknown one is refused. ``required`` asks for at least one.
        """
        raw = data.get('reason_categories')
        if raw is None:
            raw = data.get('reason_category')
        if isinstance(raw, str):
            raw = [part for part in raw.split(',')]
        codes = []
        for code in raw or []:
            code = str(code or '').strip()
            if code and code not in codes:
                codes.append(code)
        Reason = self.env['tnpd.transfer.reason'].sudo()
        found = Reason.search([('code', 'in', codes), ('selectable', '=', True)])
        if len(found) != len(codes):
            return Reason, 'Invalid reason_category'
        if required and not found:
            return Reason, 'Please select at least one reason'
        return found, None

    def _reasons_payload(self):
        """The reasons of this request as the screens show them, heaviest first."""
        self.ensure_one()
        reasons = self.reason_ids
        if not reasons and self.reason_category:
            reasons = self.env['tnpd.transfer.reason'].sudo().search([('code', '=', self.reason_category)])
        return [{'code': r.code, 'name': r.name, 'score': r.score}
                for r in reasons.sorted(lambda r: (-r.score, r.sequence))]

    # ── Service years (shown on the request and used by the eligibility check) ──

    service_years_total = fields.Float(
        string='Total Service (Years)', compute='_compute_service_years', digits=(6, 1),
        help='Years since the officer\'s date of appointment.',
    )
    service_years_current = fields.Float(
        string='Years at Current Jail', compute='_compute_service_years', digits=(6, 1),
        help='Years since the officer was posted to the present station.',
    )

    @api.depends('employee_id.x_date_of_appointment', 'employee_id.x_date_present_station')
    def _compute_service_years(self):
        today = date.today()
        for rec in self:
            joined = rec.employee_id.x_date_of_appointment
            posted = rec.employee_id.x_date_present_station
            rec.service_years_total = round((today - joined).days / 365.25, 1) if joined else 0.0
            rec.service_years_current = round((today - posted).days / 365.25, 1) if posted else 0.0

    def _eligibility(self):
        """
        {'eligible': bool, 'checks': [{'name', 'required', 'actual', 'passed'}]} for this request.

        Thresholds are system parameters (0 = not checked) until the client confirms them:
        ``tnpd.transfer.min_service_years`` and ``tnpd.transfer.min_current_jail_years``.
        This only recommends; approval stays with the admin.
        """
        self.ensure_one()
        params = self.env['ir.config_parameter'].sudo()
        checks = []
        for name, param, actual in (
            ('Total service (years)', self.MIN_SERVICE_PARAM, self.service_years_total),
            ('Years at current jail', self.MIN_CURRENT_JAIL_PARAM, self.service_years_current),
        ):
            required = float(params.get_param(param, '0') or 0)
            if required > 0:
                checks.append({'name': name, 'required': required, 'actual': actual,
                               'passed': actual >= required})
        return {'eligible': all(c['passed'] for c in checks), 'checks': checks}

    # ── Supporting documents ──────────────────────────────────────────────────
    # Stored as ordinary Odoo attachments on the request, so no table or column
    # is added. Which reasons need a document is decided in transfer_documents.py.

    def _needs_documents(self):
        """
        True when this request needs at least one supporting document: unless every
        reason chosen is exempt (see transfer_documents.py). Older requests that only
        have the single ``reason_category`` are judged by that.
        """
        self.ensure_one()
        codes = self.reason_ids.mapped('code') or ([self.reason_category] if self.reason_category else [])
        return reasons_need_documents(codes)

    def _documents(self):
        """The attachments of this request, oldest first."""
        self.ensure_one()
        return self.env['ir.attachment'].sudo().search([
            ('res_model', '=', self._name), ('res_id', '=', self.id),
        ], order='id')

    def _documents_by_request(self):
        """{request id: its attachments} for these requests, in one query."""
        found = {rid: self.env['ir.attachment'] for rid in self.ids}
        if self.ids:
            for att in self.env['ir.attachment'].sudo().search([
                ('res_model', '=', self._name), ('res_id', 'in', self.ids),
            ], order='id'):
                found[att.res_id] |= att
        return found

    def _add_documents(self, files):
        """
        Attach ``files`` to this request.

        ``files`` are (filename, bytes) pairs. They are checked first, and the
        total may not go over the limit. Raises ``UploadError`` for a bad file;
        nothing is saved then.
        """
        self.ensure_one()
        return self._attach_documents(validate_files(files, already=len(self._documents())))

    def _attach_documents(self, clean):
        """Save files that ``validate_files`` has already accepted: (name, mimetype, bytes)."""
        self.ensure_one()
        if not clean:
            return self.env['ir.attachment']
        return self.env['ir.attachment'].sudo().create([{
            'name': name, 'raw': data, 'mimetype': mimetype,
            'res_model': self._name, 'res_id': self.id, 'public': False,
        } for name, mimetype, data in clean])

    transfer_reason = fields.Text(
        string='Transfer Reason',
        help='Reason provided by the employee for requesting the transfer.',
    )

    priority = fields.Selection(
        selection=[
            ('low', 'Low'),
            ('medium', 'Medium'),
            ('high', 'High'),
        ],
        string='Priority',
        default='medium',
        required=False,
    )

    # ── Employee ──────────────────────────────────────────────────────────────

    employee_id = fields.Many2one(
        comodel_name='hr.employee',
        string='Employee',
        required=True,
        ondelete='restrict',
        index=True,
    )

    # ── Computed: tenure at current station ───────────────────────────────────

    tenure_years = fields.Float(
        string='Tenure at Current Station (Years)',
        compute='_compute_tenure_years',
        store=True,
        digits=(6, 2),
        help='Years since employee was posted to the current station.',
    )

    @api.depends('employee_id', 'employee_id.x_date_present_station')
    def _compute_tenure_years(self):
        today = date.today()
        for rec in self:
            posting_date = rec.employee_id.x_date_present_station if rec.employee_id else False
            if posting_date:
                rec.tenure_years = (today - posting_date).days / 365.25
            else:
                rec.tenure_years = 0.0

    # ── Current posting (read-only snapshot at request time) ──────────────────

    current_central_prison = fields.Many2one(
        comodel_name='prison.jail',
        string='Current Central Jail',
        domain=[('jail_type', '=', 'central_jail')],
        readonly=True,
    )
    current_district_jail = fields.Many2one(
        comodel_name='prison.jail',
        string='Current District Jail',
        domain=[('jail_type', '=', 'district_jail')],
        readonly=True,
    )
    current_sub_jail = fields.Many2one(
        comodel_name='prison.jail',
        string='Current Sub Jail',
        domain=[('jail_type', '=', 'sub_jail')],
        readonly=True,
    )

    # ── Requested transfer destination (cascading selection) ──────────────────

    requested_central_prison = fields.Many2one(
        comodel_name='prison.jail',
        string='Requested Central Jail',
        domain=[('jail_type', '=', 'central_jail'), ('active', '=', True)],
        required=True,
        index=True,
        ondelete='restrict',
    )
    requested_district_jail = fields.Many2one(
        comodel_name='prison.jail',
        string='Requested District Jail',
        # Optional: Central Prisons without District Jails (e.g. Vellore,
        # Tiruchirappalli) administer Sub Jails directly.
        domain=[('jail_type', '=', 'district_jail'), ('active', '=', True)],
        index=True,
        ondelete='restrict',
    )
    requested_sub_jail = fields.Many2one(
        comodel_name='prison.jail',
        string='Requested Sub Jail',
        domain=[('jail_type', '=', 'sub_jail'), ('active', '=', True)],
        index=True,
        ondelete='restrict',
    )

    # ── Preference 2 ─────────────────────────────────────────────────────────

    preference_2_central_prison = fields.Many2one(
        comodel_name='prison.jail',
        string='Preference 2 — Central Prison',
        domain=[('jail_type', '=', 'central_jail'), ('active', '=', True)],
        ondelete='restrict',
    )
    preference_2_district_jail = fields.Many2one(
        comodel_name='prison.jail',
        string='Preference 2 — District Jail',
        domain=[('jail_type', '=', 'district_jail'), ('active', '=', True)],
        ondelete='restrict',
    )
    preference_2_sub_jail = fields.Many2one(
        comodel_name='prison.jail',
        string='Preference 2 — Sub Jail',
        domain=[('jail_type', '=', 'sub_jail'), ('active', '=', True)],
        ondelete='restrict',
    )

    # ── Preference 3 ─────────────────────────────────────────────────────────

    preference_3_central_prison = fields.Many2one(
        comodel_name='prison.jail',
        string='Preference 3 — Central Prison',
        domain=[('jail_type', '=', 'central_jail'), ('active', '=', True)],
        ondelete='restrict',
    )
    preference_3_district_jail = fields.Many2one(
        comodel_name='prison.jail',
        string='Preference 3 — District Jail',
        domain=[('jail_type', '=', 'district_jail'), ('active', '=', True)],
        ondelete='restrict',
    )
    preference_3_sub_jail = fields.Many2one(
        comodel_name='prison.jail',
        string='Preference 3 — Sub Jail',
        domain=[('jail_type', '=', 'sub_jail'), ('active', '=', True)],
        ondelete='restrict',
    )

    # ── Swap transfer ─────────────────────────────────────────────────────────

    swap_partner_id = fields.Many2one(
        comodel_name='transfer.approval.request',
        string='Swap Partner Request',
        ondelete='set null',
        index=True,
    )

    is_swap = fields.Boolean(
        string='Is Swap Transfer',
        default=False,
        index=True,
    )

    # ── Workflow ──────────────────────────────────────────────────────────────

    approval_user_id = fields.Many2one(
        comodel_name='res.users',
        string='Approval User',
        required=True,
        index=True,
    )
    state = fields.Selection(
        selection=[
            ('draft', 'Draft'),
            ('pending', 'Pending'),
            ('approved', 'Approved'),
            ('rejected', 'Rejected'),
            ('cancelled', 'Cancelled'),
            ('returned', 'Returned'),
        ],
        string='State',
        default='draft',
        required=True,
        index=True,
    )
    requested_by = fields.Many2one(
        comodel_name='res.users',
        string='Requested By',
        default=lambda self: self.env.user,
        readonly=True,
    )
    approved_by = fields.Many2one(
        comodel_name='res.users',
        string='Actioned By',
        readonly=True,
    )
    approved_date = fields.Datetime(string='Action Date', readonly=True)
    remarks = fields.Text(string='Remarks')
    active = fields.Boolean(default=True)

    # Set when an admin's direct transfer frees the post this request asks for:
    # the admin is shown the request for immediate approval. Never auto-approves.
    backfill_ready = fields.Boolean(
        string='Post Just Freed',
        default=False,
        copy=False,
        index=True,
        help='A direct transfer has just freed a post this request is waiting for.',
    )
    backfill_note = fields.Char(string='Freed-Post Note', copy=False)

    # ── Onchange: cascading reset ─────────────────────────────────────────────

    @api.onchange('requested_central_prison')
    def _onchange_requested_central_prison(self):
        """Reset district and sub when central changes; update both domains."""
        self.requested_district_jail = False
        self.requested_sub_jail = False
        if self.requested_central_prison:
            return {
                'domain': {
                    'requested_district_jail': [
                        ('jail_type', '=', 'district_jail'),
                        ('parent_id', '=', self.requested_central_prison.id),
                        ('active', '=', True),
                    ],
                    # Pre-filter sub jails by central; narrows further when DJ is chosen
                    'requested_sub_jail': [
                        ('jail_type', '=', 'sub_jail'),
                        ('parent_id', '=', self.requested_central_prison.id),
                        ('active', '=', True),
                    ],
                }
            }

    @api.onchange('requested_district_jail')
    def _onchange_requested_district_jail(self):
        """Reset sub when district changes; filter sub by DJ, or by Central if no DJ."""
        self.requested_sub_jail = False
        if self.requested_district_jail:
            return {
                'domain': {
                    'requested_sub_jail': [
                        ('jail_type', '=', 'sub_jail'),
                        ('parent_id', '=', self.requested_district_jail.id),
                        ('active', '=', True),
                    ]
                }
            }
        elif self.requested_central_prison:
            # DJ cleared or not applicable — show Sub Jails directly under Central
            return {
                'domain': {
                    'requested_sub_jail': [
                        ('jail_type', '=', 'sub_jail'),
                        ('parent_id', '=', self.requested_central_prison.id),
                        ('active', '=', True),
                    ]
                }
            }

    # ── Constraints: hierarchy integrity ─────────────────────────────────────

    @api.constrains(
        'requested_central_prison',
        'requested_district_jail',
        'requested_sub_jail',
    )
    def _check_requested_jail_hierarchy(self):
        """Ensure hierarchy is consistent: DJ belongs to Central; Sub belongs to DJ or Central."""
        for rec in self:
            if rec.requested_district_jail and rec.requested_central_prison:
                if rec.requested_district_jail.parent_id != rec.requested_central_prison:
                    raise ValidationError(
                        f'District Jail "{rec.requested_district_jail.name}" does not '
                        f'belong to Central Jail "{rec.requested_central_prison.name}".\n'
                        'Select a District Jail that falls under the chosen Central Jail.'
                    )
            if rec.requested_sub_jail:
                if rec.requested_district_jail:
                    # Sub Jail must be under the selected District Jail
                    if rec.requested_sub_jail.parent_id != rec.requested_district_jail:
                        raise ValidationError(
                            f'Sub Jail "{rec.requested_sub_jail.name}" does not belong to '
                            f'District Jail "{rec.requested_district_jail.name}".\n'
                            'Select a Sub Jail that falls under the chosen District Jail.'
                        )
                elif rec.requested_central_prison:
                    # No DJ: Sub Jail must be directly under the Central Prison
                    if rec.requested_sub_jail.parent_id != rec.requested_central_prison:
                        raise ValidationError(
                            f'Sub Jail "{rec.requested_sub_jail.name}" is not directly '
                            f'under Central Jail "{rec.requested_central_prison.name}".\n'
                            'Select a Sub Jail that belongs to the chosen Central Jail.'
                        )

    # ── Internal helpers ─────────────────────────────────────────────────────

    @api.model
    def _current_prison_vals_from_employee(self, employee):
        """
        Build current_* field values from the employee's jail Many2one fields.
        Falls back to the legacy Char-field lookup if the Many2one fields are
        not yet populated (migration period).
        """
        # Prefer the new Many2one jail fields
        if employee.x_central_jail_id or employee.x_district_jail_id or employee.x_sub_jail_id:
            return {
                'current_central_prison': employee.x_central_jail_id.id or False,
                'current_district_jail':  employee.x_district_jail_id.id or False,
                'current_sub_jail':       employee.x_sub_jail_id.id or False,
            }

        # Legacy fallback: resolve the old Char fields against prison.jail
        return {
            'current_central_prison': self._lookup_jail('central_jail', employee.x_central_prison),
            'current_district_jail':  self._lookup_jail('district_jail', employee.x_district_jail),
            'current_sub_jail':       self._lookup_jail('sub_jail', employee.x_sub_jail),
        }

    # ── Swap detection ────────────────────────────────────────────────────────

    def _find_swap_partner(self):
        """
        Look for a reciprocal transfer request that forms a valid swap pair.

        A swap partner exists when:
          - Partner is currently posted at the prison THIS officer wants to go to
          - Partner wants to come to THIS officer's current prison
          - Both officers share the same designation (grade)
          - Partner request is pending and not already in a swap
        """
        self.ensure_one()
        my_grade    = self.employee_id.x_designation
        my_current  = (self.current_sub_jail or self.current_district_jail or self.current_central_prison)
        my_target   = (self.requested_sub_jail or self.requested_district_jail or self.requested_central_prison)

        if not my_grade or not my_current or not my_target:
            return self.env['transfer.approval.request']

        # Find pending requests where the employee is at my target prison
        # and they want to come to my current prison, same grade, no swap yet
        candidates = self.search([
            ('id',              '!=', self.id),
            ('state',           '=',  'pending'),
            ('is_swap',         '=',  False),
            ('swap_partner_id', '=',  False),
            ('active',          '=',  True),
        ])

        for c in candidates:
            c_grade   = c.employee_id.x_designation
            c_current = (c.current_sub_jail or c.current_district_jail or c.current_central_prison)
            c_target  = (c.requested_sub_jail or c.requested_district_jail or c.requested_central_prison)

            if (c_grade == my_grade
                    and c_current == my_target
                    and c_target == my_current):
                return c

        return self.env['transfer.approval.request']

    # ── ORM hooks ─────────────────────────────────────────────────────────────
    #
    # Senior officers are no longer notified when a request meets a full prison.
    # The admin sees them on the Tenure tab and transfers them directly.

    def _check_reason_not_legacy(self, vals, records=None):
        """Refuse to give a request a retired reason. Existing requests keep theirs."""
        reason = vals.get('reason_category')
        if reason not in self.LEGACY_REASONS:
            return
        if records is None or any(r.reason_category != reason for r in records):
            raise ValidationError(
                'Please choose one of the current reasons; "Medical reasons" is no '
                'longer available for new requests.'
            )

    @api.model_create_multi
    def create(self, vals_list):
        for vals in vals_list:
            self._check_reason_not_legacy(vals)
        records = super().create(vals_list)
        records._sync_main_reason()
        return records

    def write(self, vals):
        if 'ta_da_eligible' in vals:
            frozen = self.filtered(lambda r: any(o.state == 'issued' for o in r.order_ids))
            if frozen:
                raise UserError(
                    'TA/DA cannot be changed: TRF/%s is in an issued transfer order. '
                    'Cancel that order first.' % ', '.join(str(i) for i in frozen.ids)
                )
        self._check_reason_not_legacy(vals, self)
        res = super().write(vals)
        if 'reason_ids' in vals and not self.env.context.get('skip_reason_sync'):
            self._sync_main_reason()
        return res

    # ── Actions: Submit / Cancel / Return ────────────────────────────────────

    def action_submit(self):
        """Move draft → pending, then attempt swap detection."""
        self.ensure_one()
        if self.state != 'draft':
            raise UserError('Only draft requests can be submitted.')
        self.write({'state': 'pending'})

        # Auto-detect swap partner
        partner = self._find_swap_partner()
        if partner:
            self.write({'swap_partner_id': partner.id, 'is_swap': True})
            partner.write({'swap_partner_id': self.id, 'is_swap': True})
            _logger.info(
                'Swap pair detected: request %d ↔ request %d',
                self.id, partner.id,
            )

    # ── Role resolution ───────────────────────────────────────────────────────

    def _resolve_role(self):
        """Requester's prison.role — via x_role_id, else designation name."""
        self.ensure_one()
        return self._employee_role(self.employee_id)

    def action_cancel(self):
        """Move draft/pending → cancelled."""
        self.ensure_one()
        if self.state not in ('draft', 'pending'):
            raise UserError('Only draft or pending requests can be cancelled.')
        self.write({'state': 'cancelled'})

    def action_return(self):
        """Move pending → returned (for correction). Approver only."""
        self.ensure_one()
        if self.approval_user_id != self.env.user:
            raise UserError(
                'Only the designated approver (%s) can return this request.'
                % self.approval_user_id.name
            )
        if self.state != 'pending':
            raise UserError('Only pending requests can be returned for correction.')
        self.write({'state': 'returned'})

    # ── Actions: Approve / Reject ─────────────────────────────────────────

    def _send_transfer_notification(self, notification_type, message):
        """Create a tnpd.notification record for the linked employee."""
        try:
            self.env['tnpd.notification'].sudo().create({
                'employee_id':         self.employee_id.id,
                'transfer_request_id': self.id,
                'notification_type':   notification_type,
                'action_type':         notification_type,
                'message':             message,
                'sent_by':             self.env.user.id,
            })
        except Exception:
            pass  # Never let notification failure block the approval flow

    def _get_destination_prison(self):
        """Return the most-specific non-null destination prison record."""
        return (
            self.requested_sub_jail
            or self.requested_district_jail
            or self.requested_central_prison
            or False
        )

    def _validate_vacancy_and_gender(self):
        """
        Pre-approval guard:
        1. Destination prison must not be closed.
        2. If employee has a role (x_role_id), destination must have vacancy
           for that role.
        3. Women roles must go to Women hierarchy prisons; Men roles to General.
        """
        dest = self._get_destination_prison()
        if not dest:
            raise UserError('No destination prison selected.')

        if not dest.active:
            raise UserError(
                f'"{dest.name}" is no longer an active institution and cannot be a transfer destination.'
            )

        if dest.is_closed:
            raise UserError(
                f'"{dest.name}" is marked as Closed and cannot be a transfer destination.'
            )

        role = self.employee_id.x_role_id
        if not role:
            return  # No role set — skip vacancy and gender checks

        # ── Gender / hierarchy check ──────────────────────────────────────────
        if role.gender_type == 'women' and dest.hierarchy_type != 'women':
            raise UserError(
                f'Role "{role.name}" is a Women role and can only be transferred to '
                f'a Women institution (SPW). "{dest.name}" is a General institution.'
            )
        if role.gender_type == 'men' and dest.hierarchy_type != 'general':
            raise UserError(
                f'Role "{role.name}" is a Men role and can only be transferred to '
                f'a General institution. "{dest.name}" is a Women institution.'
            )

        # ── Designation vacancy check ─────────────────────────────────────────
        desig = self.env['prison.designation.vacancy'].sudo().search([
            ('prison_id', '=', dest.id),
            ('role_id', '=', role.id),
        ], limit=1)

        if desig and not desig.is_vacancy_available():
            raise UserError(
                f'No vacancy available for "{role.name}" in "{dest.name}".\n'
                f'Sanctioned: {desig.sanctioned_strength}  '
                f'Filled: {desig.filled_strength}  '
                f'Vacancy: {desig.vacancy_count}.\n'
                'Transfer cannot be approved.'
            )

    def _adjust_vacancy_on_approve(self):
        """
        Update designation vacancy when transfer is approved:
            Source prison:      filled_strength -= 1
            Destination prison: filled_strength += 1
        """
        role = self._employee_role(self.employee_id)
        if not role:
            return

        dest = self._get_destination_prison()
        Desig = self.env['prison.designation.vacancy'].sudo()

        # Destination: +1 filled
        dest_desig = Desig.search([
            ('prison_id', '=', dest.id),
            ('role_id', '=', role.id),
        ], limit=1)
        if dest_desig:
            dest_desig.filled_strength = min(
                dest_desig.filled_strength + 1,
                dest_desig.sanctioned_strength,
            )

        # Source prison (most specific current posting)
        source = (
            self.employee_id.x_sub_jail_id
            or self.employee_id.x_district_jail_id
            or self.employee_id.x_central_jail_id
            or False
        )
        if source:
            src_desig = Desig.search([
                ('prison_id', '=', source.id),
                ('role_id', '=', role.id),
            ], limit=1)
            if src_desig and src_desig.filled_strength > 0:
                src_desig.filled_strength -= 1

        # Recompute prison-level aggregates
        Vacancy = self.env['prison.vacancy'].sudo()
        for pid in {dest.id, source.id if source else None} - {None}:
            pv = Vacancy.search([('prison_id', '=', pid)], limit=1)
            if pv:
                pv.recompute_from_designations()

    # ── Admin-driven direct tenure transfer ───────────────────────────────────
    #
    # Officers past the tenure threshold are listed for the admin with the open
    # posts for their designation (see nearby_vacancies_for). The admin moves them
    # directly; nobody is notified before that. Moving an officer frees their
    # old post, and one waiting request for that post is flagged for the admin.

    @api.model
    def _base_designation(self, designation):
        """Designation with the (Women)/(Men) suffix removed."""
        return re.sub(
            r'\s*\((?:women|men)\)\s*$', '', (designation or '').strip(), flags=re.I,
        ).strip()

    @api.model
    def _employee_role(self, employee):
        """The employee's prison.role: x_role_id, else matched on designation name."""
        if employee.x_role_id:
            return employee.x_role_id
        base = self._base_designation(employee.x_designation)
        if not base:
            return self.env['prison.role']
        return self.env['prison.role'].sudo().search([('name', '=ilike', base)], limit=1)

    @api.model
    def _employee_source_prison(self, employee):
        """The employee's most specific current posting."""
        return (
            employee.x_sub_jail_id
            or employee.x_district_jail_id
            or employee.x_central_jail_id
            or self.env['prison.jail']
        )

    @api.model
    def _jail_jurisdiction(self, jail):
        """Jurisdiction key: the central prison a jail falls under (itself, if central)."""
        return (jail.central_jail_id or jail).id

    @api.model
    def _role_fits_jail(self, role, jail, source=None):
        """
        Women roles go to Women institutions, Men roles to General ones. A role
        open to both stays in the officer's own hierarchy (``source`` is where
        they are posted now), so a men's warder is not offered a prison for women.
        """
        if role.gender_type == 'women':
            return jail.hierarchy_type == 'women'
        if role.gender_type == 'men':
            return jail.hierarchy_type == 'general'
        if source:
            return jail.hierarchy_type == source.hierarchy_type
        return True

    @api.model
    def _is_central_tier(self, jail):
        """Central prisons, and the Special Prisons for Women that stand in for them."""
        return jail.jail_type in _CENTRAL_TIER_TYPES

    @api.model
    def _distance_km_between(self, jail_a, jail_b):
        """Straight-line km between two jails' map points, or None if either has none."""
        if not (jail_a.geo_latitude and jail_a.geo_longitude
                and jail_b.geo_latitude and jail_b.geo_longitude):
            return None
        return geo.whole_km(geo.haversine_km(
            jail_a.geo_latitude, jail_a.geo_longitude,
            jail_b.geo_latitude, jail_b.geo_longitude))

    @api.model
    def nearby_vacancies_for(self, employee):
        """
        Open posts the admin may move an over-tenure officer to, for their designation.

        An officer in a central prison is offered the jails under it (district, sub,
        special sub, ...). An officer in any other jail is offered only their own
        central prison, never another sub, district or special sub jail. When nothing
        in the officer's own central prison is open, the nearest other central
        prisons with an open post are offered instead (at most
        ``_NEARBY_CENTRAL_LIMIT``, nearest first).

        The officer's own jail, closed or inactive jails, display-only mirror rows
        and jails the role cannot be posted to are always left out.
        """
        employee = employee.sudo()
        role = self._employee_role(employee)
        source = self._employee_source_prison(employee)
        if not role or not source:
            return []
        home = source.central_jail_id or source

        rows = self.env['prison.designation.vacancy'].sudo().search([
            ('role_id', '=', role.id),
            ('hierarchy_type', '!=', 'general_mirror'),
            ('prison_id', '!=', source.id),
        ])
        own_group, other_centrals = [], []
        for row in rows:
            jail = row.prison_id
            if not jail.active or jail.is_closed or row.vacancy_count <= 0:
                continue
            if not self._role_fits_jail(role, jail, source):
                continue
            item = {
                'prison_id':           jail.id,
                'prison_name':         jail.name or '',
                'prison_type':         jail.jail_type or '',
                'district':            jail.district or jail.central_jail_id.district or '',
                'role_id':             role.id,
                'vacancy_count':       row.vacancy_count,
                'sanctioned_strength': row.sanctioned_strength,
                'filled_strength':     row.filled_strength,
                'scope':               'own_central',
                'distance_km':         None,
            }
            under_home = self._jail_jurisdiction(jail) == home.id
            if self._is_central_tier(source):
                # Central prison officer: the jails under their own central prison.
                if under_home and not self._is_central_tier(jail):
                    own_group.append(item)
            elif jail.id == home.id:
                # Any other officer: only their own central prison.
                own_group.append(item)
            # Both: other central prisons are the fallback.
            if not under_home and self._is_central_tier(jail):
                item['scope'] = 'nearby_central'
                item['distance_km'] = self._distance_km_between(home, jail)
                other_centrals.append(item)

        if own_group:
            return sorted(own_group, key=lambda v: (v['prison_name'] or '').lower())
        # Nearest first; a central prison with no map point goes last.
        other_centrals.sort(key=lambda v: (
            v['distance_km'] is None, v['distance_km'] or 0, (v['prison_name'] or '').lower()))
        return other_centrals[:_NEARBY_CENTRAL_LIMIT]

    @api.model
    def _destination_vals(self, dest):
        """requested_* values for a destination at any level of the hierarchy."""
        central = dest.central_jail_id or dest
        vals = {'requested_central_prison': central.id}
        if dest.jail_type not in ('central_jail', 'district_jail'):
            # Every other type (sub jail, special sub jail, women's sub jail, ...) is
            # recorded as the sub jail so the order names it, not its central prison.
            vals['requested_sub_jail'] = dest.id
            if dest.parent_id and dest.parent_id.jail_type == 'district_jail':
                vals['requested_district_jail'] = dest.parent_id.id
        elif dest.jail_type == 'district_jail':
            vals['requested_district_jail'] = dest.id
        return vals

    @api.model
    def direct_tenure_transfer(self, employee, dest, admin_user, remarks=''):
        """
        Move an over-tenure officer straight to a vacant post offered by
        nearby_vacancies_for (own central prison first, else nearby central prisons).

        Checks the officer and the post again here, whatever the list showed:
        the vacancy may have gone, or the officer may have applied since.
        Frees the old post, tells the officer, and flags one waiting request
        for the freed post. Returns (new approved request, flagged request or empty).
        """
        employee = employee.sudo()
        Request = self.sudo()

        if not employee.x_date_present_station or (
                date.today() - employee.x_date_present_station).days < _TENURE_DAYS_STANDARD:
            raise UserError(
                f'{employee.name} has not completed 3 years at the current posting.')

        if Request.search_count([
            ('employee_id', '=', employee.id),
            ('state', 'in', ['draft', 'pending']),
            ('active', '=', True),
        ]):
            raise UserError(
                f'{employee.name} has an open transfer request. Settle it first.')

        role = self._employee_role(employee)
        source = self._employee_source_prison(employee)
        if not role or not source:
            raise UserError(
                f'{employee.name} has no designation or current posting on record.')

        open_posts = {v['prison_id']: v for v in self.nearby_vacancies_for(employee)}
        if dest.id not in open_posts:
            _logger.info(
                'Direct tenure transfer refused: employee=%d dest=%d has no open post '
                'for role=%d that the officer at %d can be moved to',
                employee.id, dest.id, role.id, source.id)
            raise UserError(
                f'"{dest.name}" has no vacancy for {role.name} that {employee.name} '
                f'can be moved to from "{source.name}".')

        tar = Request.with_context(mail_notrack=True).create({
            'employee_id':      employee.id,
            'approval_user_id': admin_user.id,
            'requested_by':     admin_user.id,
            'approved_by':      admin_user.id,
            'approved_date':    fields.Datetime.now(),
            'state':            'approved',
            'transfer_type':    'admin_grounds',
            'priority':         'high',
            'remarks':          remarks or f'Tenure transfer: over 3 years at {source.name}.',
            **self._current_prison_vals_from_employee(employee),
            **self._destination_vals(dest),
        })

        # Vacancy first: it reads the employee's posting before it is overwritten.
        tar._adjust_vacancy_on_approve()
        tar._apply_posting_to_employee(
            employee, admin_user, tar.approved_date, note_prefix='Tenure Transfer (Admin)')
        tar.with_user(admin_user)._send_transfer_notification(
            'transfer_approved',
            f'You have been transferred from {source.name} to {dest.name} '
            f'(Ref: TRF/{tar.id}) on completion of your tenure. '
            f'Ordered by: {admin_user.name}.',
        )
        tar._create_draft_order()
        flagged = tar._flag_backfill_candidate(source, role)
        _logger.info(
            'Direct tenure transfer: TRF/%d employee=%d %s -> %s by user=%d',
            tar.id, employee.id, source.name, dest.name, admin_user.id)
        return tar, flagged

    def _flag_backfill_candidate(self, freed_prison, role):
        """
        Flag the oldest pending request waiting for the post just freed.

        One post is freed, so one request is flagged; the admin approves it.
        Requests already flagged by an earlier transfer are skipped.
        Returns the flagged request, or an empty recordset.
        """
        self.ensure_one()
        waiting = self.sudo().search([
            ('state', '=', 'pending'),
            ('active', '=', True),
            ('backfill_ready', '=', False),
            ('employee_id', '!=', self.employee_id.id),
            '|', '|',
            ('requested_sub_jail', '=', freed_prison.id),
            ('requested_district_jail', '=', freed_prison.id),
            ('requested_central_prison', '=', freed_prison.id),
        ], order='create_date asc, id asc')

        role_base = (role.name or '').strip().lower()
        for req in waiting:
            if self._base_designation(req.employee_id.x_designation).lower() != role_base:
                continue
            if req._get_destination_prison() != freed_prison:
                continue
            req.write({
                'backfill_ready': True,
                'backfill_note': (
                    f'A post for {role.name} at {freed_prison.name} was just freed '
                    f'(TRF/{self.id}). Ready for approval.'
                ),
            })
            _logger.info(
                'Backfill: request %d flagged for freed post at prison=%d role=%d',
                req.id, freed_prison.id, role.id)
            return req
        return self.browse()

    def _apply_posting_to_employee(self, emp, approved_by_user, approved_date_now, note_prefix='Transfer Approved'):
        """Write this request's destination to the employee and log it in their service history."""
        self.ensure_one()
        old_central  = emp.x_central_jail_id.name  or emp.x_central_prison  or '-'
        old_district = emp.x_district_jail_id.name or emp.x_district_jail   or '-'
        old_sub      = emp.x_sub_jail_id.name      or emp.x_sub_jail         or '-'

        new_central  = self.requested_central_prison.name
        new_district = self.requested_district_jail.name
        new_sub      = self.requested_sub_jail.name

        history_line = (
            f"[{approved_date_now.strftime('%d-%b-%Y')}] {note_prefix} | "
            f"From: {old_central} / {old_district} / {old_sub} "
            f"→ To: {new_central} / {new_district} / {new_sub} | "
            f"By: {approved_by_user.name} | "
            f"Ref: TRF/{self.id}"
        )
        existing_history = emp.x_service_history or ''
        emp.write({
            'x_central_jail_id':      self.requested_central_prison.id,
            'x_district_jail_id':     self.requested_district_jail.id,
            'x_sub_jail_id':          self.requested_sub_jail.id,
            'x_central_prison':       new_central,
            'x_district_jail':        new_district,
            'x_sub_jail':             new_sub,
            'x_date_present_station': approved_date_now.date(),
            'x_service_history': (
                history_line + '\n' + existing_history
                if existing_history.strip() else history_line
            ),
        })

    def _execute_approval(self, approved_by_user, now):
        """Apply the approval — update employee posting, set state, notify."""
        self.ensure_one()
        self.employee_id.write({
            'x_central_jail_id':  self.requested_central_prison.id or False,
            'x_district_jail_id': self.requested_district_jail.id or False,
            'x_sub_jail_id':      self.requested_sub_jail.id or False,
        })
        self._adjust_vacancy_on_approve()
        self.write({
            'state':         'approved',
            'approved_by':   approved_by_user.id,
            'approved_date': now,
        })
        to_jail = (
            self.requested_sub_jail.name
            or self.requested_district_jail.name
            or self.requested_central_prison.name
            or 'the requested posting'
        )
        self._send_transfer_notification(
            'transfer_approved',
            f'Your transfer request (Ref: TRF/{self.id}) has been approved. '
            f'You have been transferred to {to_jail}. '
            f'Approved by: {approved_by_user.name}.',
        )
        self._create_draft_order()

    def action_approve(self):
        self.ensure_one()
        if self.approval_user_id != self.env.user:
            raise UserError(
                'Only the designated approver (%s) can approve this request.'
                % self.approval_user_id.name
            )
        if self.state != 'pending':
            raise UserError('Only pending requests can be approved.')

        self._validate_vacancy_and_gender()
        now = fields.Datetime.now()
        self._execute_approval(self.env.user, now)

        # Atomic swap: auto-approve the partner in the same transaction
        partner = self.swap_partner_id
        if partner and partner.state == 'pending':
            partner._execute_approval(self.env.user, now)
            _logger.info(
                'Swap auto-approval: request %d approved alongside request %d',
                partner.id, self.id,
            )

    def action_reject(self):
        self.ensure_one()
        if self.approval_user_id != self.env.user:
            raise UserError(
                'Only the designated approver (%s) can reject this request.'
                % self.approval_user_id.name
            )
        if self.state != 'pending':
            raise UserError('Only pending requests can be rejected.')
        self.write({
            'state': 'rejected',
            'approved_by': self.env.user.id,
            'approved_date': fields.Datetime.now(),
        })
        self._send_transfer_notification(
            'transfer_rejected',
            f'Your transfer request (Ref: TRF/{self.id}) has been rejected. '
            f'Please contact your administrator for more information.',
        )

    @api.model
    def _lookup_jail(self, jail_type, name):
        """
        Return the prison.jail id matching *name* and *jail_type*, or False.
        Used as a legacy bridge during the Char → Many2one migration period.
        """
        if not name:
            return False
        record = self.env['prison.jail'].search(
            [('name', '=', name), ('jail_type', '=', jail_type)],
            limit=1,
        )
        return record.id if record else False

    def _tnpd_scope_domain(self, jail_ids):
        """Officers in the area, or posted there when the transfer was raised."""
        employees = self.env['hr.employee']._tnpd_scope_domain(jail_ids)
        return ['|', '|', '|',
                ('current_central_prison', 'in', jail_ids),
                ('current_district_jail', 'in', jail_ids),
                ('current_sub_jail', 'in', jail_ids),
                ('employee_id', 'any', employees)]

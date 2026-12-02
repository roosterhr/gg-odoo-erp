# Part of TNPD Prison HR Employee Extension.
# License: LGPL-3

"""
Admin-driven direct tenure transfer.

Officers past 3 years are listed for the admin with open posts for their
designation. The admin moves them directly; they are not notified beforehand.
The post they leave is freed and one waiting request for it is flagged for approval.

Who is offered what:
  * an officer in a sub, district or special sub jail: only their own central
    prison, never another sub, district or special sub jail;
  * an officer in a central prison: the jails under their own central prison;
  * either way, when nothing under their own central prison is open, the nearest
    other central prisons with an open post.
"""

from datetime import date, timedelta

from odoo.exceptions import UserError
from odoo.tests import TransactionCase, tagged


@tagged('post_install', '-at_install')
class TestDirectTenureTransfer(TransactionCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        env = cls.env
        Jail = env['prison.jail']
        Desig = env['prison.designation.vacancy']

        cls.role = env['prison.role'].create({'name': 'DT Warder', 'gender_type': 'men'})

        def central(name, lat=None, lng=None):
            vals = {'name': name, 'jail_type': 'central_jail', 'district': name}
            if lat is not None:
                vals.update(latitude=lat, longitude=lng)
            return Jail.create(vals)

        # The officer's own central prison (Chennai) and the jails under it.
        cls.src_central = central('DT Src Central', 13.0827, 80.2707)
        cls.src_sub = Jail.create({
            'name': 'DT Saidapet Sub-Jail', 'jail_type': 'sub_jail',
            'parent_id': cls.src_central.id, 'district': 'Chennai'})
        cls.src_district = Jail.create({
            'name': 'DT Chennai District Jail', 'jail_type': 'district_jail',
            'parent_id': cls.src_central.id, 'district': 'Chennai'})
        cls.near = cls.src_central
        cls.near_sub = Jail.create({
            'name': 'DT Salem Sub-Jail', 'jail_type': 'sub_jail',
            'parent_id': cls.src_central.id, 'district': 'Salem'})
        cls.near_special = Jail.create({
            'name': 'DT Special Sub-Jail', 'jail_type': 'special_sub_jail',
            'parent_id': cls.src_central.id, 'district': 'Salem'})
        cls.near_full = Jail.create({
            'name': 'DT Full Sub-Jail', 'jail_type': 'sub_jail',
            'parent_id': cls.src_central.id, 'district': 'Salem'})

        # Other central prisons, from nearest to farthest from Chennai.
        cls.vellore = central('DT Vellore Central', 12.9165, 79.1325)     # ~ 110 km
        cls.trichy = central('DT Trichy Central', 10.7905, 78.7047)       # ~ 300 km
        cls.madurai = central('DT Madurai Central', 9.9252, 78.1198)      # ~ 390 km
        cls.nellai = central('DT Nellai Central', 8.7139, 77.7567)        # ~ 580 km
        cls.far = cls.madurai
        # A sub jail under another central prison must never be offered.
        cls.other_sub = Jail.create({
            'name': 'DT Vellore Sub-Jail', 'jail_type': 'sub_jail',
            'parent_id': cls.vellore.id, 'district': 'Vellore'})

        def posts(jail, sanctioned, filled):
            return Desig.create({
                'prison_id': jail.id, 'role_id': cls.role.id,
                'sanctioned_strength': sanctioned, 'filled_strength': filled})

        cls.src_posts = posts(cls.src_sub, 1, 1)
        cls.src_district_posts = posts(cls.src_district, 1, 0)   # open, but a district jail
        cls.near_posts = posts(cls.near, 2, 1)                   # own central: one open
        cls.near_sub_posts = posts(cls.near_sub, 3, 1)           # two open
        cls.near_special_posts = posts(cls.near_special, 1, 0)   # one open
        cls.full_posts = posts(cls.near_full, 1, 1)              # none open
        cls.vellore_posts = posts(cls.vellore, 2, 0)
        cls.trichy_posts = posts(cls.trichy, 2, 0)
        cls.madurai_posts = posts(cls.madurai, 2, 0)
        cls.nellai_posts = posts(cls.nellai, 2, 0)
        cls.other_sub_posts = posts(cls.other_sub, 2, 0)

        cls.admin = env.user
        cls.officer = cls._employee('DT-0001', years=4)

    @classmethod
    def _employee(cls, code, years, designation='DT Warder (Men)', **posting):
        vals = {
            'name': 'DT Officer %s' % code,
            'x_employee_code': code,
            'x_designation': designation,
            'x_role_id': cls.role.id,
            'x_central_jail_id': cls.src_central.id,
            'x_sub_jail_id': cls.src_sub.id,
            'x_date_present_station': date.today() - timedelta(days=int(years * 365.25)),
        }
        vals.update(posting)
        return cls.env['hr.employee'].create(vals)

    def _central_officer(self, code='DT-0200'):
        """An officer posted in the central prison itself."""
        return self._employee(code, years=4, x_sub_jail_id=False)

    def _offered(self, employee=None):
        return self.env['transfer.approval.request'].nearby_vacancies_for(
            employee or self.officer)

    def _request(self, employee, dest_sub, state='pending'):
        """A request for the post at ``dest_sub`` (a sub-jail) from an officer elsewhere."""
        return self.env['transfer.approval.request'].create({
            'employee_id': employee.id,
            'requested_central_prison': dest_sub.central_jail_id.id,
            'requested_sub_jail': dest_sub.id,
            'approval_user_id': self.admin.id,
            'requested_by': self.admin.id,
            'state': state,
        })

    def _waiting_officer(self, code):
        """An officer posted in another district who asks for Saidapet."""
        officer = self._employee(code, years=1)
        officer.write({'x_central_jail_id': self.far.id, 'x_sub_jail_id': False})
        return officer

    # ── 1. no nudge ───────────────────────────────────────────────────────────

    def test_a_request_for_a_full_prison_notifies_nobody(self):
        self._request(self._waiting_officer('DT-0100'), self.src_sub)
        nudges = self.env['tnpd.notification'].search([
            ('action_type', '=', 'tenure_transfer_prompt'),
            ('employee_id', '=', self.officer.id),
        ])
        self.assertFalse(nudges)

    def test_the_old_nudge_methods_are_gone(self):
        Request = self.env['transfer.approval.request']
        self.assertFalse(hasattr(Request, 'prompt_tenure_candidates_if_no_vacancy'))
        self.assertFalse(hasattr(Request, '_prompt_tenure_candidates'))

    # ── 2. an officer in a sub, district or special sub jail ─────────────────

    def test_a_sub_jail_officer_is_offered_only_their_own_central_prison(self):
        offered = self._offered()
        # The central prison, with its one open post, and nothing else: not the sub
        # jails under it, not the district jail, not another central prison.
        self.assertEqual([v['prison_id'] for v in offered], [self.src_central.id])
        self.assertEqual(offered[0]['vacancy_count'], 1)
        self.assertEqual(offered[0]['scope'], 'own_central')

    def test_a_district_jail_officer_is_offered_only_their_own_central_prison(self):
        officer = self._employee(
            'DT-0201', years=4, x_sub_jail_id=False, x_district_jail_id=self.src_district.id)
        self.assertEqual(
            [v['prison_id'] for v in self._offered(officer)], [self.src_central.id])

    def test_a_special_sub_jail_officer_is_offered_only_their_own_central_prison(self):
        officer = self._employee('DT-0202', years=4, x_sub_jail_id=self.near_special.id)
        self.assertEqual(
            [v['prison_id'] for v in self._offered(officer)], [self.src_central.id])

    def test_a_sub_jail_officer_gets_nearby_central_prisons_when_their_own_is_full(self):
        self.near_posts.filled_strength = 2   # own central prison has no open post
        offered = self._offered()
        # Only central prisons, nearest first, at most three: never a sub jail
        # (the open ones under Chennai and under Vellore are both left out).
        self.assertEqual(
            [v['prison_id'] for v in offered],
            [self.vellore.id, self.trichy.id, self.madurai.id])
        self.assertTrue(all(v['scope'] == 'nearby_central' for v in offered))
        self.assertEqual([v['prison_type'] for v in offered], ['central_jail'] * 3)

    def test_nearby_central_prisons_carry_their_distance(self):
        self.near_posts.filled_strength = 2
        km = [v['distance_km'] for v in self._offered()]
        self.assertTrue(all(isinstance(d, int) for d in km))
        self.assertEqual(km, sorted(km))
        self.assertTrue(100 <= km[0] <= 130, km)   # Chennai to Vellore

    def test_a_nearby_central_prison_with_no_open_post_is_skipped(self):
        self.near_posts.filled_strength = 2
        self.vellore_posts.filled_strength = 2
        self.assertEqual(
            [v['prison_id'] for v in self._offered()],
            [self.trichy.id, self.madurai.id, self.nellai.id])

    def test_a_central_prison_without_a_map_point_is_listed_last(self):
        self.near_posts.filled_strength = 2
        self.nellai_posts.filled_strength = 2   # leaves three candidates, under the cap
        self.vellore.write({'latitude': 0.0, 'longitude': 0.0})
        offered = self._offered()
        self.assertEqual(offered[-1]['prison_id'], self.vellore.id)
        self.assertIsNone(offered[-1]['distance_km'])
        self.assertEqual([v['prison_id'] for v in offered[:2]], [self.trichy.id, self.madurai.id])

    # ── 3. an officer in a central prison ────────────────────────────────────

    def test_a_central_prison_officer_is_offered_the_jails_under_it(self):
        offered = self._offered(self._central_officer())
        by_id = {v['prison_id']: v for v in offered}
        # Sub, district and special sub jails of their own central prison, with
        # open posts. Not the central prison itself, not another central prison.
        self.assertEqual(
            set(by_id),
            {self.near_sub.id, self.near_special.id, self.src_district.id})
        self.assertEqual(by_id[self.near_sub.id]['vacancy_count'], 2)
        self.assertEqual(by_id[self.near_special.id]['vacancy_count'], 1)
        self.assertTrue(all(v['scope'] == 'own_central' for v in offered))

    def test_a_central_prison_officer_gets_nearby_centrals_when_the_jails_under_it_are_full(self):
        self.src_district_posts.filled_strength = 1
        self.near_sub_posts.filled_strength = 3
        self.near_special_posts.filled_strength = 1
        offered = self._offered(self._central_officer())
        self.assertEqual(
            [v['prison_id'] for v in offered],
            [self.vellore.id, self.trichy.id, self.madurai.id])

    def test_the_own_central_prison_is_not_offered_to_its_own_officer(self):
        ids = [v['prison_id'] for v in self._offered(self._central_officer())]
        self.assertNotIn(self.src_central.id, ids)

    # ── always ───────────────────────────────────────────────────────────────

    def test_a_closed_prison_is_not_offered(self):
        self.src_central.is_closed = True
        self.assertNotIn(self.src_central.id, [v['prison_id'] for v in self._offered()])
        self.vellore.is_closed = True
        self.assertNotIn(self.vellore.id, [v['prison_id'] for v in self._offered()])

    def test_a_women_role_is_not_offered_a_general_prison(self):
        self.role.gender_type = 'women'
        self.assertEqual(self._offered(), [])

    def test_a_role_open_to_both_stays_in_the_officers_own_hierarchy(self):
        self.role.gender_type = 'both'
        women_prison = self.env['prison.jail'].create({
            'name': 'DT Women Prison', 'jail_type': 'spw', 'hierarchy_type': 'women',
            'district': 'Vellore', 'latitude': 12.95, 'longitude': 79.15})
        self.env['prison.designation.vacancy'].create({
            'prison_id': women_prison.id, 'role_id': self.role.id,
            'sanctioned_strength': 5, 'filled_strength': 0})
        self.near_posts.filled_strength = 2   # own central full: centrals are offered
        offered = [v['prison_id'] for v in self._offered()]
        self.assertNotIn(women_prison.id, offered)
        self.assertIn(self.vellore.id, offered)

    # ── 4 + 5. the direct transfer ────────────────────────────────────────────

    def test_direct_transfer_moves_the_officer_and_frees_the_old_post(self):
        Request = self.env['transfer.approval.request']
        tar, flagged = Request.direct_tenure_transfer(self.officer, self.near, self.admin)

        self.assertEqual(tar.state, 'approved')
        self.assertEqual(tar.transfer_type, 'admin_grounds')
        self.assertEqual(self.officer.x_central_jail_id, self.near)
        self.assertFalse(self.officer.x_sub_jail_id)
        self.assertEqual(self.officer.x_date_present_station, date.today())
        self.assertIn('Tenure Transfer', self.officer.x_service_history)

        self.assertEqual(self.src_posts.filled_strength, 0)   # old post is vacant
        self.assertEqual(self.src_posts.vacancy_count, 1)
        self.assertEqual(self.near_posts.filled_strength, 2)  # new post taken
        self.assertFalse(flagged)                              # nobody was waiting

    def test_direct_transfer_to_a_nearby_central_prison_when_the_own_one_is_full(self):
        self.near_posts.filled_strength = 2
        Request = self.env['transfer.approval.request']
        Request.direct_tenure_transfer(self.officer, self.vellore, self.admin)
        self.assertEqual(self.officer.x_central_jail_id, self.vellore)
        self.assertEqual(self.vellore_posts.filled_strength, 1)

    def test_the_officer_is_notified_after_the_move_not_before(self):
        Notification = self.env['tnpd.notification']
        domain = [('employee_id', '=', self.officer.id)]
        self.assertFalse(Notification.search(domain))

        tar, _flagged = self.env['transfer.approval.request'].direct_tenure_transfer(
            self.officer, self.near, self.admin)

        note = Notification.search(domain)
        self.assertEqual(len(note), 1)
        self.assertEqual(note.notification_type, 'transfer_approved')
        self.assertEqual(note.transfer_request_id, tar)

    # ── 6. backfill ───────────────────────────────────────────────────────────

    def test_the_oldest_waiting_request_for_the_freed_post_is_flagged(self):
        first = self._request(self._waiting_officer('DT-0101'), self.src_sub)
        second = self._request(self._waiting_officer('DT-0102'), self.src_sub)

        _tar, flagged = self.env['transfer.approval.request'].direct_tenure_transfer(
            self.officer, self.near, self.admin)

        self.assertEqual(flagged, first)
        self.assertTrue(first.backfill_ready)
        self.assertIn('DT Saidapet Sub-Jail', first.backfill_note)
        self.assertFalse(second.backfill_ready)
        self.assertEqual(first.state, 'pending')   # flagged for the admin, never auto-approved

    def test_a_request_for_another_designation_is_not_flagged(self):
        other_role = self.env['prison.role'].create({'name': 'DT Cook', 'gender_type': 'men'})
        cook = self._waiting_officer('DT-0103')
        cook.write({'x_designation': 'DT Cook (Men)', 'x_role_id': other_role.id})
        waiting = self._request(cook, self.src_sub)

        _tar, flagged = self.env['transfer.approval.request'].direct_tenure_transfer(
            self.officer, self.near, self.admin)

        self.assertFalse(flagged)
        self.assertFalse(waiting.backfill_ready)

    def test_two_transfers_flag_two_different_requests(self):
        first = self._request(self._waiting_officer('DT-0104'), self.src_sub)
        second = self._request(self._waiting_officer('DT-0105'), self.src_sub)
        self.near_posts.sanctioned_strength = 3   # room for both moves
        other = self._employee('DT-0002', years=5)

        Request = self.env['transfer.approval.request']
        Request.direct_tenure_transfer(self.officer, self.near, self.admin)
        Request.direct_tenure_transfer(other, self.near, self.admin)

        self.assertTrue(first.backfill_ready)
        self.assertTrue(second.backfill_ready)

    # ── refusals ──────────────────────────────────────────────────────────────

    def test_refuses_another_central_prison_while_their_own_has_room(self):
        with self.assertRaisesRegex(UserError, 'no vacancy'):
            self.env['transfer.approval.request'].direct_tenure_transfer(
                self.officer, self.far, self.admin)
        self.assertEqual(self.officer.x_sub_jail_id, self.src_sub)

    def test_refuses_a_sub_jail_for_a_sub_jail_officer(self):
        with self.assertRaisesRegex(UserError, 'no vacancy'):
            self.env['transfer.approval.request'].direct_tenure_transfer(
                self.officer, self.near_sub, self.admin)
        self.assertEqual(self.officer.x_sub_jail_id, self.src_sub)

    def test_refuses_a_central_prison_further_than_the_nearest_three(self):
        self.near_posts.filled_strength = 2
        with self.assertRaisesRegex(UserError, 'no vacancy'):
            self.env['transfer.approval.request'].direct_tenure_transfer(
                self.officer, self.nellai, self.admin)

    def test_refuses_a_prison_with_no_open_post(self):
        with self.assertRaisesRegex(UserError, 'no vacancy'):
            self.env['transfer.approval.request'].direct_tenure_transfer(
                self._central_officer(), self.near_full, self.admin)

    def test_refuses_an_officer_under_three_years(self):
        junior = self._employee('DT-0003', years=2.5)
        with self.assertRaisesRegex(UserError, '3 years'):
            self.env['transfer.approval.request'].direct_tenure_transfer(
                junior, self.near, self.admin)

    def test_refuses_an_officer_with_an_open_request(self):
        full_sub = self.env['prison.jail'].create({
            'name': 'DT Chennai-II Sub', 'jail_type': 'sub_jail',
            'parent_id': self.src_district.id, 'district': 'Chennai'})
        self._request(self.officer, full_sub)
        with self.assertRaisesRegex(UserError, 'open transfer request'):
            self.env['transfer.approval.request'].direct_tenure_transfer(
                self.officer, self.near, self.admin)

    def test_a_second_transfer_cannot_take_the_same_last_post(self):
        Request = self.env['transfer.approval.request']
        Request.direct_tenure_transfer(self.officer, self.near, self.admin)
        other = self._employee('DT-0004', years=5)
        with self.assertRaisesRegex(UserError, 'no vacancy'):
            Request.direct_tenure_transfer(other, self.near, self.admin)

# Part of TNPD Prison HR Employee Extension.
# License: LGPL-3

import logging

from odoo import SUPERUSER_ID, api
from odoo.addons.prison_jail_master.raven_shim import raven_log

_logger = logging.getLogger(__name__)


def migrate(cr, version):
    """Post each women's annex's officers to the annex (postings only: the strength figures are not touched)."""
    if not version:
        return
    env = api.Environment(cr, SUPERUSER_ID, {})
    moved = env['prison.jail']._post_annex_staff()
    _logger.info('annex staff: %s annex(es) updated', len(moved))
    raven_log(level='INFO', criticality='P4', message='annex staff migration done',
              context={'final_status': 200, 'result': 'ok', 'reason_code': 'ANNEX_MIGRATION_OK', 'dependency_name': 'postgres',
                       'operation': 'annex_staff_migration', 'attempt': 1, 'duration_ms': 0,
                       'trace_id': '', 'error_class': '', 'annexes_updated': len(moved)})

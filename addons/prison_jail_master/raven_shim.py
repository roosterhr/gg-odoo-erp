# Part of TNPD Prison HR. License: LGPL-3
"""
Fail-open bridge to the Raven logger for the Odoo addons.

Uses the repo-root config.log wrapper when it is importable; otherwise (raven_logger not installed
in this Odoo setup) raven_log becomes a no-op, so logging can never break a request.
Defaults for service / env / principal / project are filled in so call sites pass evidence only.
"""

import logging
from os import getenv
from typing import Any, Optional

_logger = logging.getLogger(__name__)

try:
    from config import log as _emit
except Exception:  # raven_logger / config.py not available here
    _emit = None

SERVICE = 'tnpd-prison-be'
PROJECT = 'gg-odoo-erp'


def raven_log(**kwargs: Any) -> Optional[Any]:
    """Emit a Raven record (keyword arguments only); never raises."""
    if _emit is None:
        return None
    try:
        kwargs.setdefault('service', SERVICE)
        kwargs.setdefault('project', PROJECT)
        kwargs.setdefault('principal', 'tnpd-prison-be@giggso.com')
        kwargs.setdefault('env', getenv('RAVEN_ENV_NAME', 'dev'))
        return _emit(**kwargs)
    except Exception:
        _logger.debug('raven_log dropped', exc_info=True)
        return None

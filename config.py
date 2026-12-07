# Raven logging emitter (repo root). Application code reaches raven_log through the wrapper below.
import logging
from os import getenv
from typing import Any, Optional

from raven_logger import S3Emitter, raven_log

logger = logging.getLogger(__name__)
_emitter: Optional[S3Emitter] = None


def _get_emitter() -> S3Emitter:
    """The S3 emitter, built on first use from the environment."""
    # Lazy: constructing the emitter at import time would crash wherever the variables are unset.
    global _emitter
    if _emitter is None:
        _emitter = S3Emitter(
            s3_path=getenv("AWS_S3_PATH", ""),
            access_id=getenv("ACCESS_ID", ""),
            access_token=getenv("ACCESS_TOKEN", ""),
            region_name=getenv("REGION", getenv("AWS_REGION", "")),
        )
    return _emitter


def log(*args: Any, **kwargs: Any) -> Optional[Any]:
    """Emit one record; logging never fails a request."""
    try:
        target = kwargs.pop("_emit", None) or _get_emitter()
        kwargs["_emit"] = target
        return raven_log(*args, **kwargs)
    except Exception:
        logger.warning("raven_log record dropped", exc_info=True)
        return None

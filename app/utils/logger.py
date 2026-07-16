"""
Structured logger for SmartRFP.

- Development  : colored, human-readable lines
- Production   : plain text (no ANSI), clean for Digital Ocean / k8s log streams

Usage anywhere:
    from app.utils.logger import logger
    logger.info("RFP parsed | rfp_id={} questions={}", rfp_id, 15)
    logger.error("NVIDIA timeout | model={} elapsed={:.1f}s", model, 9.8)
"""

import logging
import sys
from types import FrameType
from typing import Union

from loguru import logger

from app.config import settings

# ── Remove loguru's default sink ─────────────────────────────────────────────
logger.remove()

_IS_PROD = settings.ENV == "production"

# ── Formats ──────────────────────────────────────────────────────────────────
#
# Dev  : colored, millisecond precision, module:line
# Prod : no ANSI, second precision (DO log timestamps already have ms)
#        shorter module path to keep lines under ~120 chars

_DEV_FORMAT = (
    "<green>{time:HH:mm:ss.SSS}</green> "
    "<level>[{level: <5}]</level> "
    "<cyan>{name}</cyan>:<cyan>{line}</cyan> — "
    "<level>{message}</level>"
)

_PROD_FORMAT = "{time:YYYY-MM-DD HH:mm:ss} [{level: <5}] {name}:{line} — {message}"


# ── Health-check filter (skip /health spam in logs) ──────────────────────────
def _skip_health(record):
    msg = record["message"]
    return "/health" not in msg and "GET / " not in msg


logger.add(
    sys.stdout,
    format=_PROD_FORMAT if _IS_PROD else _DEV_FORMAT,
    level=settings.LOG_LEVEL.upper(),
    colorize=not _IS_PROD,  # ← key: no ANSI in production / Digital Ocean
    backtrace=True,
    diagnose=not _IS_PROD,  # variable values in tracebacks: dev only
    filter=_skip_health,
    enqueue=False,
)


# ── Bridge stdlib `logging` → loguru ─────────────────────────────────────────
class _InterceptHandler(logging.Handler):
    def emit(self, record: logging.LogRecord):
        try:
            log_level = logger.level(record.levelname).name
        except ValueError:
            log_level = str(record.levelno)
        frame: Union[FrameType, None] = logging.currentframe()
        depth = 2
        while frame and frame.f_code.co_filename == logging.__file__:
            frame = frame.f_back
            depth += 1
        logger.opt(depth=depth, exception=record.exc_info).log(log_level, record.getMessage())


logging.basicConfig(handlers=[_InterceptHandler()], level=0, force=True)

# ── Silence truly noisy third-party loggers ───────────────────────────────────
_SILENT = {
    "httpcore": logging.WARNING,
    "httpx": logging.WARNING,
    "openai": logging.WARNING,
    "appwrite": logging.WARNING,
    "uvicorn.access": logging.WARNING,  # replaced by our middleware
    "asyncio": logging.WARNING,
    "multipart": logging.WARNING,
    "charset_normalizer": logging.WARNING,
}
for name, level in _SILENT.items():
    logging.getLogger(name).setLevel(level)

# uvicorn + fastapi at INFO so startup messages still appear
logging.getLogger("uvicorn").setLevel(logging.INFO)
logging.getLogger("uvicorn.error").setLevel(logging.INFO)
logging.getLogger("fastapi").setLevel(logging.INFO)

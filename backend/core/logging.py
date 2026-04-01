"""
core/logging.py — Structured logging configuration for Pipeline.

We use loguru as the primary logger because it provides:
  - Structured JSON output (machine-parseable in production log aggregators)
  - Zero-configuration async safety
  - Rich context via bind() for per-request correlation IDs

Trade-off: loguru vs. the stdlib logging module
  - Stdlib logging is more widely supported by third-party libraries (which
    is why we intercept it below), but its configuration is verbose and
    non-structured by default.
  - Loguru gives us structured output with a single call. We bridge the two
    by installing an InterceptHandler so that uvicorn, httpx, and other
    stdlib-logging libraries route their records through loguru automatically.

Call `configure_logging()` once at application startup (from main.py).
"""

import logging
import sys

from loguru import logger


class _StdlibLoggingInterceptHandler(logging.Handler):
    """
    Redirect all stdlib logging records into loguru.

    Installed on the root stdlib logger so that third-party libraries
    (uvicorn, httpx, SQLAlchemy) emit structured records alongside our own.
    """

    def emit(self, record: logging.LogRecord) -> None:
        # Map stdlib level names to loguru level names.
        try:
            loguru_level = logger.level(record.levelname).name
        except ValueError:
            loguru_level = str(record.levelno)

        # Find the caller that triggered this log record so loguru reports
        # the correct file/line instead of this handler's location.
        frame, depth = logging.currentframe(), 2
        while frame and frame.f_code.co_filename == logging.__file__:
            frame = frame.f_back  # type: ignore[assignment]
            depth += 1

        logger.opt(depth=depth, exception=record.exc_info).log(
            loguru_level, record.getMessage()
        )


def configure_logging(log_level: str = "INFO") -> None:
    """
    Initialise loguru and intercept all stdlib logging output.

    Args:
        log_level: Minimum severity to emit. Defaults to INFO. Set to DEBUG
                   via the LOG_LEVEL environment variable for verbose output.
    """
    # Remove loguru's default stderr sink so we can install our own.
    logger.remove()

    # Install a structured sink to stdout. In production pipe this to a log
    # aggregator (Datadog, CloudWatch, Loki) via the container's stdout.
    logger.add(
        sys.stdout,
        level=log_level,
        format=(
            "<green>{time:YYYY-MM-DD HH:mm:ss.SSS}</green> | "
            "<level>{level: <8}</level> | "
            "<cyan>{name}</cyan>:<cyan>{function}</cyan>:<cyan>{line}</cyan> | "
            "{message}"
        ),
        colorize=True,
        backtrace=True,   # Show full tracebacks including variable values.
        diagnose=False,   # Disable variable inspection in production (security).
    )

    # Intercept every stdlib logging call and route it through loguru.
    intercept_handler = _StdlibLoggingInterceptHandler()
    logging.basicConfig(handlers=[intercept_handler], level=0, force=True)

    # Silence noisy libraries that would otherwise flood logs.
    for noisy_library in ("httpx", "httpcore"):
        logging.getLogger(noisy_library).setLevel(logging.WARNING)

    logger.info("Logging configured at level={}", log_level)

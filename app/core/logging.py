"""Storm AI Structured Logging Configuration."""

import logging
import re
import sys
from typing import Any, Dict, Optional


class SensitiveDataFilter(logging.Filter):
    """Filter that sanitizes sensitive authentication keys and connection strings from logs."""

    _PATTERN = re.compile(
        r"(?i)\b(password|token|access_token|refresh_token|authorization|secret|api_key|client_secret)\s*[:=]\s*['\"]?([^\s,;'\"]+)['\"]?"
    )
    _URL_PATTERN = re.compile(
        r"(://[^:@\s]+):([^@\s]+)@"
    )

    def _sanitize_string(self, text: str) -> str:
        text = self._URL_PATTERN.sub(r"\1:***@", text)
        text = self._PATTERN.sub(r"\1=[REDACTED]", text)
        return text

    def filter(self, record: logging.LogRecord) -> bool:
        if isinstance(record.msg, str):
            record.msg = self._sanitize_string(record.msg)
        if record.args:
            if isinstance(record.args, dict):
                record.args = {
                    k: self._sanitize_string(v) if isinstance(v, str) else v
                    for k, v in record.args.items()
                }
            elif isinstance(record.args, (list, tuple)):
                sanitized_args = []
                for item in record.args:
                    if isinstance(item, str):
                        sanitized_args.append(self._sanitize_string(item))
                    elif isinstance(item, dict):
                        sanitized_args.append({
                            k: self._sanitize_string(v) if isinstance(v, str) else v
                            for k, v in item.items()
                        })
                    else:
                        sanitized_args.append(item)
                record.args = tuple(sanitized_args)
        return True


def setup_logging(debug: bool = False, log_level: Optional[str] = None) -> None:
    """Configure centralized application logging."""
    if log_level is not None:
        level = getattr(logging, log_level.upper(), logging.INFO)
    else:
        level = logging.DEBUG if debug else logging.INFO
    log_format = "%(asctime)s [%(levelname)s] [%(name)s]: %(message)s"

    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(logging.Formatter(log_format))
    handler.addFilter(SensitiveDataFilter())

    root_logger = logging.getLogger()
    root_logger.setLevel(level)
    root_logger.handlers = [handler]

    # Suppress verbose third-party loggers
    logging.getLogger("uvicorn.access").setLevel(logging.WARNING)
    logging.getLogger("asyncio").setLevel(logging.WARNING)

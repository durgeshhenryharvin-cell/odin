"""Odin v2 — logging setup.

Replaces scattered print() calls with a configured logger. Level is controlled
by ODIN_LOG_LEVEL (default INFO). Use:

    from logs import get_logger
    log = get_logger(__name__)
    log.info("MongoDB connected → %s", uri)
"""
import logging
import os

_CONFIGURED = False


def _configure():
    global _CONFIGURED
    if _CONFIGURED:
        return
    level = os.environ.get("ODIN_LOG_LEVEL", "INFO").upper()
    logging.basicConfig(
        level=getattr(logging, level, logging.INFO),
        format="%(asctime)s  %(levelname)-7s %(name)s  %(message)s",
        datefmt="%H:%M:%S",
    )
    _CONFIGURED = True


def get_logger(name: str) -> logging.Logger:
    _configure()
    return logging.getLogger(name)

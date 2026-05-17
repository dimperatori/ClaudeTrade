"""
utils/logger.py — Logging Setup

Configures Python's logging module for the entire trading app.
Log level comes from cfg.log_level. Outputs to both console
(with rich formatting) and file (in cfg.log_dir).

Usage:
    from utils.logger import setup_logger
    setup_logger()
    # Then in any module:
    import logging
    logger = logging.getLogger(__name__)
    logger.info("Something happened")
"""

import logging
import sys
from pathlib import Path
from datetime import datetime

from rich.logging import RichHandler  # pip install rich

from config import cfg


def setup_logger() -> None:
    """
    Configure the root logger with console (rich) and file handlers.

    - Console: Uses RichHandler for beautiful colored output.
    - File: Plain text log in cfg.log_dir/trading_YYYY-MM-DD.log
    - Level: From cfg.log_level (default: INFO)
    """
    # TODO: Implement full logging setup
    # 1. Create log directory if it doesn't exist
    # 2. Set up RichHandler for console output
    # 3. Set up FileHandler for daily log files
    # 4. Configure root logger with both handlers
    # 5. Set log level from cfg.log_level

    log_dir = Path(cfg.log_dir)
    log_dir.mkdir(parents=True, exist_ok=True)

    log_file = log_dir / f"trading_{datetime.now().strftime('%Y-%m-%d')}.log"

    # Root logger configuration
    root_logger = logging.getLogger()
    root_logger.setLevel(getattr(logging, cfg.log_level, logging.INFO))

    # Console handler (rich)
    console_handler = RichHandler(
        rich_tracebacks=True,
        show_time=True,
        show_path=False,
    )
    console_handler.setLevel(getattr(logging, cfg.log_level, logging.INFO))

    # File handler
    file_handler = logging.FileHandler(log_file)
    file_handler.setLevel(logging.DEBUG)  # Always log everything to file
    file_format = logging.Formatter(
        "%(asctime)s | %(name)-25s | %(levelname)-8s | %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )
    file_handler.setFormatter(file_format)

    # Attach handlers (avoid duplicates on re-init)
    if not root_logger.handlers:
        root_logger.addHandler(console_handler)
        root_logger.addHandler(file_handler)

    logging.getLogger(__name__).info(
        f"Logging initialized (level={cfg.log_level}, file={log_file})"
    )

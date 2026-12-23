import logging
import sys


class QueueLogHandler(logging.Handler):
    """Push formatted log messages to a thread-safe queue for the Qt UI."""

    def __init__(self, log_queue):
        super().__init__()
        self.log_queue = log_queue

    def emit(self, record):
        try:
            msg = self.format(record)
            self.log_queue.put(msg + "\n")
        except Exception:
            self.handleError(record)


class StreamToLogger:
    encoding = "utf-8"

    def __init__(self, logger_obj, level):
        self.logger = logger_obj
        self.level = level

    def write(self, buf):
        for line in buf.rstrip().splitlines():
            self.logger.log(self.level, line.rstrip("\n"))

    def flush(self):
        pass

    def isatty(self) -> bool:
        return False


def setup_logger(log_queue, log_file: str = "app.log"):
    """Configures root logger with a FileHandler (DEBUG) and QueueHandler (INFO)."""
    logger = logging.getLogger()
    logger.setLevel(logging.DEBUG)

    logging.getLogger("httpx").setLevel(logging.WARNING)
    logging.getLogger("httpcore").setLevel(logging.WARNING)
    logging.getLogger("urllib3").setLevel(logging.WARNING)
    logging.getLogger("sqlalchemy.engine").setLevel(logging.WARNING)

    if logger.hasHandlers():
        logger.handlers.clear()

    sys.stdout = StreamToLogger(logger, logging.INFO)
    sys.stderr = StreamToLogger(logger, logging.ERROR)

    file_formatter = logging.Formatter("%(asctime)s - %(name)s - %(levelname)s - %(message)s")
    gui_formatter = logging.Formatter("%(message)s")

    try:
        file_handler = logging.FileHandler(log_file, encoding="utf-8")
        file_handler.setLevel(logging.DEBUG)
        file_handler.setFormatter(file_formatter)
        logger.addHandler(file_handler)
    except Exception:
        pass

    queue_handler = QueueLogHandler(log_queue)
    queue_handler.setLevel(logging.INFO)
    queue_handler.setFormatter(gui_formatter)
    logger.addHandler(queue_handler)

    return logger

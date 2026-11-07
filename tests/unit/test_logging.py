import logging

import pytest

from pqp.core.logging import configure_logging


def test_configure_logging_is_idempotent(capsys: pytest.CaptureFixture[str]) -> None:
    configure_logging("DEBUG")
    configure_logging("DEBUG")
    logger = logging.getLogger("pqp.test")
    logger.debug("hello")
    root = logging.getLogger("pqp")
    assert len(root.handlers) == 1
    assert root.level == logging.DEBUG
    assert "pqp.test | hello" in capsys.readouterr().err

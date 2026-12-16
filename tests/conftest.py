"""Shared fixtures.

The autouse fixture here exists because of a measured accident: the pipeline now
ends by putting the finished note in front of the user, and the test suite writes
real notes into tmp_path. The first green run after that change launched a dozen
editor processes on the developer's desktop. A test may never open a window.
"""

import pytest

from zabit import controller as controller_module


@pytest.fixture(autouse=True)
def opened_documents(monkeypatch):
    """Replace the only function in the package that opens a desktop window."""
    opened = []

    def _fake_open(path):
        opened.append(path)
        return True

    monkeypatch.setattr(controller_module, "open_document", _fake_open)
    return opened

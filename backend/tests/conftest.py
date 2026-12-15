import os

import pytest

from app.core.config import Settings


@pytest.fixture(autouse=True)
def isolated_environment(monkeypatch):
    """Never load developer credentials or depend on host configuration in tests."""
    names = {name.upper() for name in Settings.model_fields}
    for name in list(os.environ):
        if name.upper() in names:
            monkeypatch.delenv(name)


@pytest.fixture
def settings(tmp_path):
    return Settings(_env_file=None, jwt_secret="test-only-" + "x" * 40, log_dir=tmp_path)

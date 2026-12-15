import pytest

from app.core.config import PROJECT_ROOT, ConfigurationError, load_settings


def test_environment_overrides_dotenv_without_cwd_dependency(tmp_path, monkeypatch):
    env_file = tmp_path / ".env"
    env_file.write_text("JWT_SECRET=" + "x" * 40 + "\nPOSTGRES_PORT=5433\n", encoding="utf-8")
    monkeypatch.setenv("POSTGRES_PORT", "5544")
    monkeypatch.chdir(tmp_path)
    settings = load_settings(env_file)
    assert settings.postgres_port == 5544
    assert settings.log_dir == PROJECT_ROOT / "logs"
    assert "x" * 40 not in repr(settings)


def test_validation_error_contains_field_name_without_value(tmp_path):
    path = tmp_path / ".env"
    path.write_text("JWT_SECRET=super-private\nPOSTGRES_PORT=not-a-port-secret\n")
    with pytest.raises(ConfigurationError) as caught:
        load_settings(path)
    assert "JWT_SECRET" in str(caught.value)
    assert "POSTGRES_PORT" in str(caught.value)
    assert "super-private" not in str(caught.value)
    assert "not-a-port-secret" not in str(caught.value)


def test_conflicting_duplicate_rejected_without_value(tmp_path):
    path = tmp_path / ".env"
    path.write_text("DASHSCOPE_WORKSPACE_ID=private-one\ndashscope_workspace_id=private-two\n")
    with pytest.raises(ConfigurationError, match="DASHSCOPE_WORKSPACE_ID") as caught:
        load_settings(path)
    assert "private" not in str(caught.value)


def test_identical_duplicate_supported(tmp_path):
    path = tmp_path / ".env"
    path.write_text("JWT_SECRET=" + "x" * 40 + "\nAPP_ENV=test\nAPP_ENV=test\n")
    assert load_settings(path).app_env == "test"


def test_invalid_dotenv_syntax_is_safe(tmp_path):
    path = tmp_path / ".env"
    path.write_text('JWT_SECRET="unclosed-secret\n')
    with pytest.raises(ConfigurationError, match="line 1") as caught:
        load_settings(path)
    assert "unclosed-secret" not in str(caught.value)


def test_missing_secret_has_no_insecure_default():
    with pytest.raises(ConfigurationError, match="JWT_SECRET"):
        load_settings(None)

"""The configuration file holds literal values that the environment overrides."""

lazy import os
lazy from pathlib import Path
lazy from types import SimpleNamespace

lazy import pytest
lazy from pydantic import ValidationError

lazy from overture import config
lazy from overture.config import (
    RuntimeSettings,
    Settings,
    load_configuration,
    read_configuration,
    write_configuration,
)
lazy from overture.utils.passwords import hash_password


@pytest.fixture(autouse=True)
def isolated_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in Settings.model_fields:
        monkeypatch.delenv(name, raising=False)
    # Each media server's variables are named after it.
    for name in list(os.environ):
        if name.startswith("MEDIA_SERVER"):
            monkeypatch.delenv(name)
    monkeypatch.delenv("OVERTURE_CONFIG_FILE", raising=False)


def test_configuration_precedence_and_literal_secrets(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "overture.env"
    write_configuration(
        path, {"OVERTURE_PORT": "6000", "MEDIA_SERVER_PLEX_API_KEY": "a'\\${HOME}$b"}
    )
    assert read_configuration(path)["MEDIA_SERVER_PLEX_API_KEY"] == "a'\\${HOME}$b"
    monkeypatch.chdir(tmp_path.parent)
    assert load_configuration(RuntimeSettings, path).OVERTURE_PORT == 6000
    monkeypatch.setenv("OVERTURE_PORT", "6001")
    assert load_configuration(RuntimeSettings, path).OVERTURE_PORT == 6001


def test_failed_write_preserves_original(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "overture.env"
    path.write_text("original")

    def fail_replace(_self: Path, _target: Path) -> Path:
        raise OSError("replacement failed")

    monkeypatch.setattr(Path, "replace", fail_replace)
    with pytest.raises(OSError, match="replacement failed"):
        write_configuration(path, {"KEY": "replacement"})
    assert path.read_text() == "original"
    assert list(tmp_path.iterdir()) == [path]


@pytest.mark.skipif(os.name != "posix", reason="POSIX ownership and permissions")
def test_write_preserves_private_permissions_and_owner(tmp_path: Path) -> None:
    path = tmp_path / ".env"
    path.touch(mode=0o600)
    previous = path.stat()
    write_configuration(path, {"KEY": "updated"})
    current = path.stat()
    assert current.st_mode & 0o777 == 0o600
    assert (current.st_uid, current.st_gid) == (previous.st_uid, previous.st_gid)


def test_compose_secrets_fill_settings_the_environment_leaves_empty(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    encoded = hash_password("a long simple password")
    (tmp_path / "app_password_hash").write_text(f"{encoded}\n")
    (tmp_path / "tmdb_read_access_token").write_text("from-secret")
    monkeypatch.setattr(config, "SECRETS_DIR", tmp_path)
    monkeypatch.setenv("MEDIA_SERVERS", "Plex")
    monkeypatch.setenv("MEDIA_SERVER_PLEX_TYPE", "plex")
    monkeypatch.setenv("MEDIA_SERVER_PLEX_URL", "http://127.0.0.1:32400")
    monkeypatch.setenv("MEDIA_SERVER_PLEX_API_KEY", "test-key")
    # Compose passes an unset optional variable as an empty string.
    monkeypatch.setenv("APP_PASSWORD_HASH", "")
    monkeypatch.setenv("TMDB_READ_ACCESS_TOKEN", "from-environment")
    settings = load_configuration(Settings, tmp_path / "absent.env")
    assert settings.APP_PASSWORD_HASH.get_secret_value() == encoded
    assert settings.TMDB_READ_ACCESS_TOKEN.get_secret_value() == "from-environment"


def test_a_media_server_secret_linked_from_outside_the_folder_is_left_out(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    secrets = tmp_path / "secrets"
    # Kubernetes links each secret to a file in a folder beside it.
    (secrets / "..data").mkdir(parents=True)
    (secrets / "..data" / "key").write_text("inside\n")
    (tmp_path / "outside").write_text("outside")
    (secrets / "media_server_plex_api_key").symlink_to("..data/key")
    (secrets / "media_server_emby_api_key").symlink_to(tmp_path / "outside")
    monkeypatch.setattr(config, "SECRETS_DIR", secrets)
    monkeypatch.setenv("MEDIA_SERVERS", "Plex, Emby")
    for name in ("plex", "emby"):
        monkeypatch.setenv(f"MEDIA_SERVER_{name.upper()}_TYPE", name)
        monkeypatch.setenv(f"MEDIA_SERVER_{name.upper()}_URL", "http://127.0.0.1:1")
    monkeypatch.setenv("AUTH_MODE", "none")

    with (
        pytest.warns(UserWarning, match="media_server_emby_api_key.*links outside"),
        pytest.raises(ValidationError, match="MEDIA_SERVER_EMBY_API_KEY") as refused,
    ):
        load_configuration(Settings, tmp_path / "absent.env")
    assert "MEDIA_SERVER_PLEX_API_KEY" not in str(refused.value)


def test_a_secret_folder_entry_that_is_no_file_holds_no_secret(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "media_server_plex_api_key").mkdir()
    monkeypatch.setattr(config, "SECRETS_DIR", tmp_path)
    monkeypatch.setenv("MEDIA_SERVERS", "Plex")
    monkeypatch.setenv("MEDIA_SERVER_PLEX_TYPE", "plex")
    monkeypatch.setenv("MEDIA_SERVER_PLEX_URL", "http://127.0.0.1:1")
    monkeypatch.setenv("AUTH_MODE", "none")

    with pytest.raises(ValidationError, match="MEDIA_SERVER_PLEX_API_KEY"):
        load_configuration(Settings, tmp_path / "absent.env")


def test_a_file_is_written_where_files_have_no_owner(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(config, "os", SimpleNamespace(name="nt"))

    write_configuration(tmp_path / "overture.env", {"KEY": "value"})

    assert (tmp_path / "overture.env").read_text() == "KEY='value'\n"

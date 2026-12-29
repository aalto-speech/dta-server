import logging
import os
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path
from typing import TypedDict

from dotenv import load_dotenv

load_dotenv()

logger = logging.getLogger(__name__)


class AppEnv(StrEnum):
    """Supported application environments.

    Attributes:
        development: Local development environment with default settings.
        test: Isolated environment for running tests, using a separate database.
        staging: Pre-production environment for final testing, can mirror production settings.
        production: Live environment with strict requirements, such as a mandatory admin API key.
    """

    DEVELOPMENT = "development"
    TEST = "test"
    STAGING = "staging"
    PRODUCTION = "production"


@dataclass(frozen=True)
class Settings:  # pylint: disable=too-many-instance-attributes
    """Application settings loaded from environment variables.

    Attributes:
        env: Current application environment (e.g., development, production).
        database: Absolute path to the SQLite database file.
        audio_save_dir: Directory where uploaded audio files will be stored.
        logs_save_dir: Directory where log files will be stored.
        log_level: Logging level used by the application logger.
        server_delete_key: Key shipped in older apps. Authorises DELETE /users only for users
            without a confirmed token.
        maintainer_delete_key: Key that authorises DELETE /users for any user. Never shipped.
        min_cohort_size: Minimum number of users required in a cohort for analytics to be returned.
        min_user_assessments: Minimum number of assessments a user must have for comparison analytics.
        asa_url: Base URL of the inference service.
        asa_timeout: Seconds to wait for one scoring call.
        server_version: The release this build belongs to.
        rate_limit_enabled: Whether rate limits are enforced. Off by default in tests.
    """

    env: AppEnv
    database: str
    audio_save_dir: str
    logs_save_dir: str
    log_level: str
    server_delete_key: str
    maintainer_delete_key: str
    min_cohort_size: int
    min_user_assessments: int
    asa_url: str
    asa_timeout: float
    server_version: str
    rate_limit_enabled: bool


def _parse_bool_env(name: str, default: bool) -> bool:
    raw_value = os.getenv(name)
    if raw_value is None or raw_value.strip() == "":
        return default

    normalized = raw_value.strip().lower()
    if normalized in {"1", "true", "yes", "on"}:
        return True
    if normalized in {"0", "false", "no", "off"}:
        return False

    logger.warning(
        "Environment variable %s has invalid value %r (not a boolean). Using default %s.",
        name, raw_value, default,
    )
    return default


def _parse_app_env() -> AppEnv:
    raw_env = os.getenv("APP_ENV", AppEnv.DEVELOPMENT.value).strip().lower()
    try:
        return AppEnv(raw_env)
    except ValueError as err:
        # A typo must not silently run a development configuration.
        valid = ", ".join(member.value for member in AppEnv)
        raise RuntimeError(
            f"Unknown APP_ENV {raw_env!r}; expected one of: {valid}") from err


def _database_for_env(env: AppEnv) -> str:
    if env in {AppEnv.DEVELOPMENT, AppEnv.TEST}:
        return f"./{env}.db"

    return os.getenv("DATABASE", f"/data/{env}.db")


def _audio_save_dir_for_env(env: AppEnv) -> str:
    if env in {AppEnv.DEVELOPMENT, AppEnv.TEST}:
        return f"./audio/{env}"

    return os.getenv("AUDIO_SAVE_DIR", "/data/audio")


def _log_save_dir_for_env(env: AppEnv) -> str:
    if env in {AppEnv.DEVELOPMENT, AppEnv.TEST}:
        return f"./logs/{env}"

    return os.getenv("LOGS_SAVE_DIR", "/data/logs")


def _create_directory(path: str, mode: int = 0o700) -> None:
    Path(path).mkdir(parents=True, exist_ok=True)
    os.chmod(path, mode)


def _parse_float_env(name: str, default: float, minimum: float) -> float:
    raw_value = os.getenv(name)
    if raw_value is None or raw_value.strip() == "":
        return default

    try:
        value = float(raw_value)
    except ValueError:
        logger.warning(
            "Environment variable %s has invalid value %r (not a number). Using default %s.",
            name, raw_value, default,
        )
        return default

    if value < minimum:
        logger.warning(
            "Value for %s (%s) is below minimum (%s). Using default %s.",
            name, value, minimum, default,
        )
        return default

    return value


def _parse_int_env(name: str, default: int, minimum: int) -> int:
    raw_value = os.getenv(name)
    if raw_value is None:
        return default

    try:
        value = int(raw_value)
    except ValueError:
        logger.warning(
            "Environment variable %s has invalid value %r (not an integer). Using default %d.",
            name, raw_value, default,
        )
        return default

    if value < minimum:
        logger.warning(
            "Value for %s (%d) is below minimum (%d). Using default %d.",
            name, value, minimum, default,
        )
        return default

    return value


def _build_settings() -> Settings:
    """Build settings once so the rest of the app can import stable values."""

    env = _parse_app_env()
    database = _database_for_env(env)
    if not database.startswith(":memory:"):
        _create_directory(os.path.dirname(database))

    audio_save_dir = _audio_save_dir_for_env(env)
    _create_directory(audio_save_dir)

    logs_save_dir = _log_save_dir_for_env(env)
    _create_directory(logs_save_dir)
    log_level = os.getenv("LOG_LEVEL", "WARNING").strip().upper()

    # ADMIN_API_KEY is the pre-v1.2.0 name, still read so a stale env file cannot block a
    # GDPR deletion. Drop it once both servers use the new name.
    server_delete_key = os.getenv("SERVER_DELETE_KEY", "")
    legacy_delete_key = os.getenv("ADMIN_API_KEY", "")
    if not server_delete_key and legacy_delete_key:
        server_delete_key = legacy_delete_key
        logging.getLogger(__name__).warning(
            "ADMIN_API_KEY is deprecated; rename it to SERVER_DELETE_KEY in the env file")
    maintainer_delete_key = os.getenv("MAINTAINER_DELETE_KEY", "")
    if maintainer_delete_key and maintainer_delete_key == server_delete_key:
        # Otherwise the key inside older apps would delete anyone.
        raise RuntimeError(
            "MAINTAINER_DELETE_KEY must differ from SERVER_DELETE_KEY")
    min_cohort_size = _parse_int_env(
        "MIN_COHORT_SIZE", default=100, minimum=2)
    min_user_assessments = _parse_int_env(
        "MIN_USER_ASSESSMENTS", default=3, minimum=1)

    asa_url = os.getenv("ASA_URL", "http://inference:8000")
    # GPU scoring takes ~2-8 s; CPU staging takes 30-60 s and sets ASA_TIMEOUT=300.
    asa_timeout = _parse_float_env("ASA_TIMEOUT", default=60.0, minimum=1.0)

    if env == AppEnv.PRODUCTION and not maintainer_delete_key:
        if not server_delete_key:
            raise RuntimeError(
                "MAINTAINER_DELETE_KEY or SERVER_DELETE_KEY must be set in production")
        logger.warning(
            "MAINTAINER_DELETE_KEY is not set: users with a confirmed token can only be "
            "deleted from their own app")

    # Baked into the image by CI; the default marks a build outside it.
    server_version = os.getenv("DTA_SERVER_VERSION", "0.0.0-dev").strip() or "0.0.0-dev"

    rate_limit_enabled = _parse_bool_env(
        "RATE_LIMIT_ENABLED", default=env != AppEnv.TEST)

    return Settings(
        env=env,
        database=database,
        audio_save_dir=audio_save_dir,
        logs_save_dir=logs_save_dir,
        log_level=log_level,
        server_delete_key=server_delete_key,
        maintainer_delete_key=maintainer_delete_key,
        min_cohort_size=min_cohort_size,
        min_user_assessments=min_user_assessments,
        asa_url=asa_url,
        asa_timeout=asa_timeout,
        server_version=server_version,
        rate_limit_enabled=rate_limit_enabled,
    )


SETTINGS = _build_settings()


class ApiDocsUrls(TypedDict):
    """FastAPI's docs and schema URL arguments."""

    docs_url: str | None
    redoc_url: str | None
    openapi_url: str | None


def api_docs_urls(env: AppEnv) -> ApiDocsUrls:
    """Docs and schema URLs; None in production so the API map is not public."""

    public = env != AppEnv.PRODUCTION
    return {
        "docs_url": "/docs" if public else None,
        "redoc_url": "/redoc" if public else None,
        "openapi_url": "/openapi.json" if public else None,
    }

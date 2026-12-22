"""Write the secret files the app reads and open its log folder, for compose.dev.yaml."""

import os
import secrets
from pathlib import Path

APP_UID = 10001
FROM_ENV = (
    "openai_api_key",
    "anthropic_api_key",
    "gemini_api_key",
    "langfuse_public_key",
    "langfuse_secret_key",
    "db_app_url",
    "db_migrate_url",
)
GENERATED = ("jwt_signing_key", "token_pepper", "selftest_key")


def write(path: Path, value: str) -> None:
    path.write_text(value, encoding="utf-8")
    path.chmod(0o400)
    os.chown(path, APP_UID, APP_UID)


def main() -> None:
    folder = Path("/secrets")
    os.chown(folder, APP_UID, APP_UID)
    # Docker creates a missing folder as root, and the app does not run as root.
    os.chown("/logs", APP_UID, APP_UID)
    for name in FROM_ENV:
        write(folder / name, os.environ.get(name.upper(), ""))
    for name in GENERATED:
        # Kept between starts, so sign-ins stay valid.
        if not (folder / name).exists():
            write(folder / name, secrets.token_urlsafe(48))


main()

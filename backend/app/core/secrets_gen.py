"""First-run secret generation for local / self-hosted runs.

If ``SECRET_KEY`` or ``ENCRYPTION_KEY`` are still the shipped placeholder
defaults, generate strong random values and persist them so the next start
reuses them. Rules:

- Never overwrite a real (non-default) value, in the file or in the
  environment.
- Never touch a value the operator set via a real environment variable.
- On a durable filesystem (local dev), generated values are appended to
  the backend ``.env`` file, which the next start reads back.
- On an ephemeral host (Heroku, Render, Fly, Railway, Vercel, or
  ``AGENTOS_EPHEMERAL_FS=1``), generating values is refused outright:
  the filesystem is wiped on restart, so generated keys would rotate and
  every stored provider key would become undecryptable. Startup fails
  with a clear error telling the operator to set both keys as
  environment variables. Never generate throwaway in-memory values.
- A failed persist on a durable host also fails startup loudly instead
  of silently running on values that vanish on restart.
- ``.env`` is gitignored (see repo ``.gitignore``) - generated secrets are
  never committed.

``/mcp`` auth is intentionally untouched here: it keeps using
``MCP_ACCESS_TOKEN`` / ``agos_`` API keys even in local mode, so an open
local server does not silently expose the MCP endpoint to the LAN. Local
mode opens the web API (synthetic local user), not MCP.
"""

import os
import secrets
from pathlib import Path

DEFAULT_SECRET_KEY = "change-me-in-production-use-a-real-secret"
DEFAULT_ENCRYPTION_KEY = "change-me-in-production-32bytes-long-key!"

GENERATED_SECRET_KEYS = ("SECRET_KEY", "ENCRYPTION_KEY")

DEFAULT_VALUES = {
    "SECRET_KEY": DEFAULT_SECRET_KEY,
    "ENCRYPTION_KEY": DEFAULT_ENCRYPTION_KEY,
}


def _generate_value(key: str) -> str:
    """A strong random value for ``key`` (URL-safe, no newlines)."""
    return secrets.token_urlsafe(48)


def _read_env_file(env_path: Path) -> dict[str, str]:
    """Parse ``KEY=value`` lines from an .env file (ignores comments/blanks)."""
    values: dict[str, str] = {}
    try:
        text = env_path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return values
    except OSError:
        return values
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        key = key.strip()
        if key.startswith("export "):
            key = key[len("export ") :].strip()
        values[key] = value.strip().strip("\"'")
    return values


# Environment markers for hosts whose filesystem is wiped on restart.
# Heroku sets DYNO, Render sets RENDER, Fly sets FLY_APP_NAME, Railway
# sets RAILWAY_ENVIRONMENT, Vercel sets VERCEL. AGENTOS_EPHEMERAL_FS=1 is
# the explicit escape hatch for any other ephemeral host.
EPHEMERAL_HOST_MARKERS = (
    "DYNO",
    "RENDER",
    "FLY_APP_NAME",
    "RAILWAY_ENVIRONMENT",
    "VERCEL",
)


def _ephemeral_marker() -> str | None:
    """Name of the env marker proving this host is ephemeral, else None."""
    for marker in EPHEMERAL_HOST_MARKERS:
        if os.environ.get(marker):
            return marker
    if os.environ.get("AGENTOS_EPHEMERAL_FS") == "1":
        return "AGENTOS_EPHEMERAL_FS"
    return None


def ensure_generated_secrets(env_path: str | Path | None = None) -> dict[str, str]:
    """Generate + persist replacements for placeholder secrets.

    Returns ``{key: value}`` for every value generated on this call (empty
    when nothing needed doing). Generated values are written to ``env_path``
    (default ``backend/.env``) and exported into ``os.environ`` for the
    current process so ``Settings`` picks them up on this same run.

    Raises ``RuntimeError`` instead of generating when the keys are still
    placeholders and the host is ephemeral, or when the generated values
    cannot be persisted: a key that does not survive a restart silently
    makes every stored provider key undecryptable, so startup must fail
    loudly with the fix (set SECRET_KEY and ENCRYPTION_KEY as environment
    variables) instead of running on throwaway values.
    """
    if env_path is None:
        env_path = Path(__file__).resolve().parents[2] / ".env"
    env_path = Path(env_path)

    file_values = _read_env_file(env_path)
    generated: dict[str, str] = {}
    lines_to_append: list[str] = []

    needs_generation = False
    for key in GENERATED_SECRET_KEYS:
        # A real value anywhere (env var wins over the file) means hands off.
        env_value = os.environ.get(key)
        if env_value and env_value not in DEFAULT_VALUES.values():
            continue
        file_value = file_values.get(key)
        if file_value and file_value not in DEFAULT_VALUES.values():
            # Real value in the file but not in the env: export it so this
            # process uses the persisted value.
            if not env_value:
                os.environ[key] = file_value
            continue
        needs_generation = True

    if needs_generation:
        marker = _ephemeral_marker()
        if marker is not None:
            raise RuntimeError(
                "SECRET_KEY and ENCRYPTION_KEY are still the shipped "
                "placeholders and this host has an ephemeral filesystem "
                f"(marker {marker} is set), so generated keys would not "
                "survive a restart and every stored provider key would "
                "become undecryptable. Set SECRET_KEY and ENCRYPTION_KEY "
                "as environment variables and restart."
            )

    for key in GENERATED_SECRET_KEYS:
        # A real value anywhere (env var wins over the file) means hands off.
        env_value = os.environ.get(key)
        if env_value and env_value not in DEFAULT_VALUES.values():
            continue
        file_value = file_values.get(key)
        if file_value and file_value not in DEFAULT_VALUES.values():
            # Real value in the file but not in the env: export it so this
            # process uses the persisted value.
            if not env_value:
                os.environ[key] = file_value
            continue
        # Missing, or still the shipped default -> generate a fresh value.
        value = _generate_value(key)
        generated[key] = value
        lines_to_append.append(f"{key}={value}\n")
        os.environ[key] = value

    if lines_to_append:
        try:
            env_path.parent.mkdir(parents=True, exist_ok=True)
            with open(env_path, "a", encoding="utf-8") as f:
                if env_path.stat().st_size > 0:
                    f.write("\n")
                f.writelines(lines_to_append)
        except OSError as exc:
            # Fail loudly: generated values that were never persisted would
            # vanish on restart and make stored provider keys undecryptable.
            # Roll the in-process values back so nothing runs on them.
            for key in generated:
                os.environ.pop(key, None)
            raise RuntimeError(
                "Generated SECRET_KEY and ENCRYPTION_KEY but could not "
                f"persist them to {env_path} ({exc}). Set SECRET_KEY and "
                "ENCRYPTION_KEY as environment variables and restart."
            ) from exc
    return generated

"""First-run secret generation for local / self-hosted runs.

If ``SECRET_KEY`` or ``ENCRYPTION_KEY`` are still the shipped placeholder
defaults, generate strong random values and persist them to the backend
``.env`` file so the next start reuses them. Rules:

- Never overwrite a real (non-default) value, in the file or in the
  environment.
- Never touch a value the operator set via a real environment variable.
- Best-effort only: a read-only filesystem must never break startup.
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


def ensure_generated_secrets(env_path: str | Path | None = None) -> dict[str, str]:
    """Generate + persist replacements for placeholder secrets.

    Returns ``{key: value}`` for every value generated on this call (empty
    when nothing needed doing). Generated values are written to ``env_path``
    (default ``backend/.env``) and exported into ``os.environ`` for the
    current process so ``Settings`` picks them up on this same run.
    """
    if env_path is None:
        env_path = Path(__file__).resolve().parents[2] / ".env"
    env_path = Path(env_path)

    file_values = _read_env_file(env_path)
    generated: dict[str, str] = {}
    lines_to_append: list[str] = []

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
        except OSError:
            # Best-effort: the in-process os.environ values above still
            # apply for this run; persistence just did not happen.
            pass
    return generated

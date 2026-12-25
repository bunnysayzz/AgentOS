"""Pluggable key provider seam (Dify KEY_PROVIDER_TYPE pattern).

Local now: Fernet keys derived from ENCRYPTION_KEY via PBKDF2, one salt
per scope so provider keys and workspace secrets stay in separate
domains. The derived keys are byte-identical to what provider_service
and secret_service derived before this seam existed: existing stored
keys keep decrypting, nothing is re-encrypted.

A vault backend slots in later without touching call sites: implement
``KeyProvider`` (encrypt/decrypt per scope), register it in
``_PROVIDERS``, and set AGENTOS_KEY_PROVIDER_TYPE to its name. An
unknown type fails fast at import, never silently falls back to local:
switching providers mid-way would leave stored credentials
undecryptable, so a bad value must stop the process, not guess.
"""

from cryptography.fernet import Fernet, MultiFernet
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.kdf.pbkdf2 import PBKDF2HMAC

import base64

from app.core.config import settings

# Scope -> PBKDF2 salt. These salts are load-bearing: changing one makes
# every stored key in that scope undecryptable. Never change them.
_SCOPE_SALTS: dict[str, bytes] = {
    "provider-config": b"agentos-provider-config",
    "secret": b"agentos_studio_salt",
    "totp": b"agentos-totp",
}


class KeyProvider:
    """Encrypt/decrypt secrets for one named scope."""

    def encrypt(self, scope: str, plaintext: str) -> str:
        raise NotImplementedError

    def decrypt(self, scope: str, ciphertext: str) -> str:
        raise NotImplementedError


class LocalKeyProvider(KeyProvider):
    """Fernet over PBKDF2(ENCRYPTION_KEY, scope salt). Local only."""

    def _derive(self, scope: str, master: str) -> Fernet:
        salt = _SCOPE_SALTS.get(scope)
        if salt is None:
            raise ValueError(f"Unknown key scope '{scope}'")
        kdf = PBKDF2HMAC(
            algorithm=hashes.SHA256(),
            length=32,
            salt=salt,
            iterations=100_000,
        )
        key = base64.urlsafe_b64encode(kdf.derive(master.encode()))
        return Fernet(key)

    def _fernet(self, scope: str):
        """Current key first, previous key decrypt-only (rotation
        overlap, batch 12). MultiFernet encrypts with the first key
        and decrypts with any, so setting ENCRYPTION_KEY to the new
        key and ENCRYPTION_KEY_PREVIOUS to the old one keeps every
        stored secret readable while re-encryption runs. Remove the
        previous key when rotation is done."""
        current = self._derive(scope, settings.ENCRYPTION_KEY)
        previous = (settings.ENCRYPTION_KEY_PREVIOUS or "").strip()
        if previous and previous != settings.ENCRYPTION_KEY:
            return MultiFernet([current, self._derive(scope, previous)])
        return current

    def encrypt(self, scope: str, plaintext: str) -> str:
        return self._fernet(scope).encrypt(plaintext.encode()).decode()

    def decrypt(self, scope: str, ciphertext: str) -> str:
        return self._fernet(scope).decrypt(ciphertext.encode()).decode()


_PROVIDERS: dict[str, KeyProvider] = {
    "local": LocalKeyProvider(),
    # Vault backends register here: e.g. "azure-keyvault": AzureKeyVaultProvider().
}


def get_key_provider() -> KeyProvider:
    """The configured key provider. Unknown type fails fast."""
    name = (settings.AGENTOS_KEY_PROVIDER_TYPE or "local").strip().lower()
    provider = _PROVIDERS.get(name)
    if provider is None:
        raise RuntimeError(
            f"Unknown AGENTOS_KEY_PROVIDER_TYPE '{name}': use one of "
            f"{sorted(_PROVIDERS)}. Refusing to start rather than "
            "decrypting stored keys with the wrong provider."
        )
    return provider


def get_fernet(scope: str) -> Fernet:
    """Fernet for a scope, via the configured provider (local today)."""
    provider = get_key_provider()
    if isinstance(provider, LocalKeyProvider):
        return provider._fernet(scope)
    # Non-local providers expose encrypt/decrypt only; there is no local
    # Fernet to hand out. Callers needing raw Fernet must use the
    # provider interface instead.
    raise RuntimeError(
        f"Key provider '{settings.AGENTOS_KEY_PROVIDER_TYPE}' has no local "
        "Fernet handle. Use encrypt_value/decrypt_value instead."
    )


# Fail fast at import: a typo in AGENTOS_KEY_PROVIDER_TYPE must stop the
# process before it serves traffic with undecryptable credentials.
get_key_provider()

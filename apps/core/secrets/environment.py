"""Process-environment provider for development-time SecretRef resolution."""

from __future__ import annotations

import os
import re

from .base import SecretProviderUnavailable, SecretProviderValueMissing


_ENVIRONMENT_LOCATOR_RE = re.compile(r'^[A-Z][A-Z0-9_]{0,127}$', re.ASCII)


class EnvironmentSecretProvider:
    """Read a single environment entry at the exact moment it is requested."""

    def get_secret(self, *, locator: str, version: str) -> str:
        if (
            not isinstance(locator, str)
            or _ENVIRONMENT_LOCATOR_RE.fullmatch(locator) is None
            or version != ''
        ):
            raise SecretProviderUnavailable()

        try:
            return os.environ[locator]
        except KeyError:
            raise SecretProviderValueMissing() from None
        except Exception:
            raise SecretProviderUnavailable() from None


__all__ = ['EnvironmentSecretProvider']

"""Dedicated stop signal for production mouth-set rendering."""

from __future__ import annotations

from typing import Any


class ProductionStopError(Exception):
    """A production render must stop: no retry and no fallback to another backend.

    kind is "version" or "registry". details explains the rejection and
    capabilities is the capability report observed when it occurred.
    """

    def __init__(self, kind: str, details: str, capabilities: Any = None):
        super().__init__(details)
        self.kind = kind
        self.details = details
        self.capabilities = capabilities

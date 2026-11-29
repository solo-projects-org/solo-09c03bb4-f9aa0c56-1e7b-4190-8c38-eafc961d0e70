"""Application error types mapped to HTTP responses."""

from __future__ import annotations


class DomainError(ValueError):
    """Input violates a domain rule (HTTP 400)."""


class ConflictError(DomainError):
    """Request conflicts with current state (HTTP 409)."""


class NotFoundError(Exception):
    """Requested entity does not exist (HTTP 404)."""

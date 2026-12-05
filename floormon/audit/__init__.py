"""Device Audit (T-32, AF 5.19): what is on the network inside a scope the owner wrote down, compared with what is
registered.  Read only: it looks, it never changes a device and never tries a password."""
from .run import Audit, AuditError
from .scope import AuditScope, ScopeError, load_scope, parse_scope

__all__ = ["Audit", "AuditError", "AuditScope", "ScopeError", "load_scope", "parse_scope"]

"""Explicit additive revision compatibility; no migrations or I/O on import."""
RBAC_SELF_GRANT_REVISION = 'b12e01a7230'
SECURITY_REVISIONS = frozenset({'b12c01a7230', 'b12d01a7230', RBAC_SELF_GRANT_REVISION})

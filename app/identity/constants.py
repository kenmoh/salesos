"""Role ranks, defined once.

Ranks gate privileged routes: ``TokenData.min_role`` compares a user's highest
role rank against this map, so a role seeded with a number outside it silently
fails every rank check. That has already bitten us — owner was seeded with rank
1 while the gate expected 80, which made owner-only paths refuse the owner and
sent them through the supervisor-PIN flow instead.

Two rules follow from keeping the numbers here:

- The owner role ranks at or above every other role, because anything that
  outranks it can satisfy an owner-only gate without being the owner.
- New roles are rejected rather than clamped when they would outrank owner, so
  a caller finds out about the ceiling instead of silently getting something
  other than what they asked for.
"""

OWNER_ROLE_NAME = "owner"

# Roles the onboarding seeds for every tenant. They describe the shape of the
# business (sell, stock, watch), so they are read-only: a tenant composes a
# custom role out of the permission set instead of editing these.
BUILTIN_ROLE_NAMES = frozenset({"owner", "manager", "cashier", "inventory", "viewer"})

ROLE_RANKS: dict[str, int] = {
    "super_admin": 100,
    "developer": 90,
    "admin": 85,
    "owner": 80,
    "moderator": 75,
    "auditor": 70,
    "manager": 60,
    "inventory": 50,
    "cashier": 40,
    "viewer": 20,
}

OWNER_RANK: int = ROLE_RANKS[OWNER_ROLE_NAME]

# An unknown role name is treated as unsatisfiable rather than as rank 0, so a
# typo in a gate cannot quietly pass.
UNKNOWN_ROLE_RANK: int = 999

# A soft deleted account keeps its row and everything that points at it, but
# loses every live surface: it cannot sign in, it is hidden from the employee
# list, and it no longer counts against the tenant user quota.
DELETED_USER_STATUS = "deleted"

# Redis key that holds the account status for the per request guard. The key
# is busted whenever the status changes, so a deleted account stops working
# straight away instead of when the cache entry expires.
USER_STATUS_CACHE_PREFIX = "sf:user:status:"
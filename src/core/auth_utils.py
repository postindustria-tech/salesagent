"""The principal lookups: the resolver's database primitives.

Three readers, one per way a principal is identified, and one for the publisher MCP server's
caller, an admin-UI user identified by a personal token (``get_publisher_caller``). A request
identifies its principal by the token it presents (``get_principal_from_token``) or,
presenting no token, by the request-signing keyid its onboarding record maps
(``get_principal_by_signing_keyid``); server-initiated work identifies the owner of a stored
row by id (``get_principal_by_id``). All three are scoped to a tenant, because a principal is
a row in exactly one tenant, and all three hand back the model built inside the session so
the resolver keeps what was loaded.

The keyid lookup's answer is UNVERIFIED: the keyid is read off a header before any
signature is checked. The resolver hands the lookup to the verifier, which verifies the
signature against that principal's keys and returns the principal only when it verified.
"""

import logging
from datetime import UTC, datetime
from typing import NamedTuple

from src.core.credentials import hash_token
from src.core.database.database_session import execute_with_retry
from src.core.database.models import PublisherToken
from src.core.database.repositories.principal import PrincipalRepository
from src.core.database.repositories.uow import TenantConfigUoW
from src.core.schemas import Principal

logger = logging.getLogger(__name__)


def get_principal_from_token(token: str, tenant_id: str) -> Principal | None:
    """The principal *token* authenticates inside *tenant_id*, or ``None``.

    A buyer credential is a ``Principal`` row and nothing else, and the lookup is always
    scoped to the tenant the request addressed, so a token minted for one tenant never
    acts on another. The row stores ``sha256(token)``, so the presented value is hashed
    here and compared by equality on the hash; the plaintext is never written anywhere.
    """

    token_hash = hash_token(token)

    def _lookup_principal(session):
        row = PrincipalRepository(session, tenant_id).find_by_token_hash(token_hash)
        return Principal.from_row(row) if row else None

    return execute_with_retry(_lookup_principal)


def get_principal_by_signing_keyid(keyid: str, tenant_id: str) -> Principal | None:
    """The counterparty *tenant_id* onboarded *keyid* for, or ``None``.

    security.mdx L1323-1325, checklist step 1: the verifier resolves a keyid to the
    signing agent's brand.json ``agents[]`` entry, and "Discovery MAY come from prior
    onboarding". The answer is a CANDIDATE: only the verifier, by verifying the signature
    against this principal's keys, establishes it as the caller.
    """

    def _lookup_principal(session):
        row = PrincipalRepository(session, tenant_id).find_by_signing_keyid(keyid)
        return Principal.from_row(row) if row else None

    return execute_with_retry(_lookup_principal)


def get_principal_by_id(tenant_id: str, principal_id: str) -> Principal | None:
    """The principal *principal_id* names inside *tenant_id*, or ``None``.

    For resolution from stored ids (``resolved_identity.identity_of``): the owner of a
    media buy or creative a server-initiated job acts on.
    """

    def _lookup_principal(session):
        row = PrincipalRepository(session, tenant_id).get(principal_id)
        return Principal.from_row(row) if row else None

    return execute_with_retry(_lookup_principal)


class PublisherCaller(NamedTuple):
    """The admin-UI user a publisher MCP token authenticates."""

    user_id: str
    email: str
    role: str


def get_publisher_caller(token: str, tenant_id: str) -> PublisherCaller | None:
    """The user whose publisher MCP token *token* is inside *tenant_id*, or ``None``.

    ``None`` as well for a token that is expired, of an inactive user, or of a user whose role
    may no longer hold one: each is a token that does not authenticate. A token that does has its
    ``last_used_at`` written, at most once a minute. Matched by hash, as a buyer token is.
    """
    now = datetime.now(UTC)
    with TenantConfigUoW(tenant_id) as uow:
        assert uow.tenant_config is not None
        found = uow.tenant_config.find_publisher_token(hash_token(token))
        if found is None:
            return None
        row, user = found
        if not (row.usable_at(now) and user.is_active and PublisherToken.may_be_held_by(user.role)):
            return None
        uow.tenant_config.touch_publisher_token(row, now)
        return PublisherCaller(user.user_id, user.email, user.role)

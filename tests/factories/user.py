"""Factory_boy factories for user and tenant auth config models.

Factories: UserFactory, PublisherTokenFactory, TenantAuthConfigFactory, TenantManagementConfigFactory
"""

from __future__ import annotations

from datetime import UTC, datetime

import factory
from factory import LazyAttribute, LazyFunction, Sequence, SubFactory

from src.core.credentials import hash_token, mint_publisher_token
from src.core.credentials import token_prefix as display_prefix
from src.core.database.models import PublisherToken, TenantAuthConfig, TenantManagementConfig, User
from tests.factories.core import TenantFactory


class UserFactory(factory.alchemy.SQLAlchemyModelFactory):
    class Meta:
        model = User
        sqlalchemy_session = None  # Bound dynamically by IntegrationEnv / factory fixture
        sqlalchemy_session_persistence = "commit"

    tenant = SubFactory(TenantFactory)
    tenant_id = LazyAttribute(lambda o: o.tenant.tenant_id)
    user_id = Sequence(lambda n: f"user_{n:04d}")
    email = Sequence(lambda n: f"user_{n:04d}@example.com")
    name = LazyAttribute(lambda o: f"User {o.user_id}")
    role = "viewer"
    is_active = True


class PublisherTokenFactory(factory.alchemy.SQLAlchemyModelFactory):
    """A user's publisher MCP token, stored as the admin page stores one: its hash and prefix.

    Pass the plaintext as ``token=`` to present it afterwards; the row never holds it. The user
    defaults to a manager, the least role that may hold a token.
    """

    class Meta:
        model = PublisherToken
        sqlalchemy_session = None
        sqlalchemy_session_persistence = "commit"
        exclude = ("user",)

    class Params:
        token = LazyFunction(mint_publisher_token)

    user = SubFactory(UserFactory, role="manager")
    tenant_id = LazyAttribute(lambda o: o.user.tenant_id)
    user_id = LazyAttribute(lambda o: o.user.user_id)
    token_hash = LazyAttribute(lambda o: hash_token(o.token))
    token_prefix = LazyAttribute(lambda o: display_prefix(o.token))
    created_at = LazyFunction(lambda: datetime.now(UTC))
    expires_at = LazyAttribute(lambda o: o.created_at + PublisherToken.LIFETIME)
    last_used_at = None


class TenantAuthConfigFactory(factory.alchemy.SQLAlchemyModelFactory):
    class Meta:
        model = TenantAuthConfig
        sqlalchemy_session = None
        sqlalchemy_session_persistence = "commit"

    tenant = SubFactory(TenantFactory)
    tenant_id = LazyAttribute(lambda o: o.tenant.tenant_id)
    oidc_enabled = False
    oidc_provider = "google"
    oidc_discovery_url = "https://accounts.google.com/.well-known/openid-configuration"
    oidc_client_id = Sequence(lambda n: f"client-id-{n:04d}.apps.googleusercontent.com")
    oidc_scopes = "openid email profile"


class TenantManagementConfigFactory(factory.alchemy.SQLAlchemyModelFactory):
    """A deployment-wide ``superadmin_config`` row, such as ``super_admin_domains``."""

    class Meta:
        model = TenantManagementConfig
        sqlalchemy_session = None
        sqlalchemy_session_persistence = "commit"

    config_key = Sequence(lambda n: f"config_key_{n:04d}")
    config_value = ""
    updated_by = "test"

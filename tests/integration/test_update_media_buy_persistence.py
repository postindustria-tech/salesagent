"""Integration tests for update_media_buy with database persistence.

Tests the fix for the issue where update_media_buy failed with "Media buy not found"
when the media buy existed in the database but not in the in-memory media_buys dictionary.

This verifies that _verify_principal() queries the database instead of checking
the in-memory dictionary.
"""

import logging
from datetime import date, timedelta

import pytest

from src.core.database.database_session import get_db_session
from src.core.database.models import (
    Account as ModelAccount,
)
from src.core.database.models import (
    CurrencyLimit,
    MediaBuy,
    Tenant,
)
from src.core.database.models import (
    Principal as ModelPrincipal,
)
from src.core.exceptions import AdCPMediaBuyNotFoundError
from src.core.resolved_identity import AccountIdentity
from src.core.schemas import UpdateMediaBuyRequest, UpdateMediaBuyResponse, UpdateMediaBuyResult
from src.core.schemas.account import Account
from src.core.tools.media_buy_update import _update_media_buy_impl
from tests.factories.account import seed_default_account
from tests.factories.principal import PrincipalFactory, plaintext_token_for
from tests.utils.database_helpers import bind_factories_to_session, vhost_for

# Note: _verify_principal is now internal to _update_media_buy_impl
# Tests that used _verify_principal directly will need to test through the public API

_ACCOUNT_ID = "acct_test"


def _make_identity(tenant_id: str, principal_id: str) -> AccountIdentity:
    """The caller ``_update_media_buy_impl`` takes: an identity with the account inside.

    ``update-media-buy-request.json`` requires ``account``, so the implementation is
    annotated ``AccountIdentity`` and reads ``identity.account``; the boundary resolved the
    reference before the tool ran.
    """
    return PrincipalFactory.make_account_identity(
        PrincipalFactory.make_identity(principal_id=principal_id, tenant_id=tenant_id, tenant={"tenant_id": tenant_id}),
        Account(account_id=_ACCOUNT_ID, name="Test Account", status="active"),
    )


@pytest.fixture
def test_tenant_setup(integration_db):
    """Create test tenant with principal and currency limit."""
    tenant_id = "test_update_persist"
    principal_id = "test_adv_persist"
    token = "test_token_persist_123"

    with get_db_session() as session:
        # Create tenant
        tenant = Tenant(
            tenant_id=tenant_id,
            name="Test Update Persist Tenant",
            subdomain="test-update-persist",
            virtual_host=vhost_for(tenant_id),
            ad_server="mock",
            is_active=True,
            human_review_required=False,
            auto_approve_format_ids=[],
            policy_settings={},
        )
        session.add(tenant)

        # Create principal
        principal = ModelPrincipal.with_token(
            plaintext_token_for(principal_id),
            tenant_id=tenant_id,
            principal_id=principal_id,
            name="Test Advertiser Persist",
            platform_mappings={"mock": {"id": "adv_persist"}},
        )
        session.add(principal)

        # Create currency limit (required for budget validation)
        currency_limit = CurrencyLimit(
            tenant_id=tenant_id,
            currency_code="USD",
            max_daily_package_spend=10000.0,
        )
        session.add(currency_limit)

        # The account the update names, and the one the persisted buy is booked on: an update
        # of a buy of another account is answered MEDIA_BUY_NOT_FOUND.
        session.flush()
        with bind_factories_to_session(session):
            seed_default_account(tenant_id, account_id=_ACCOUNT_ID)

        session.commit()

    yield {
        "tenant_id": tenant_id,
        "principal_id": principal_id,
        "token": token,
    }

    # Cleanup
    with get_db_session() as session:
        session.query(MediaBuy).filter_by(tenant_id=tenant_id).delete()
        session.query(ModelAccount).filter_by(tenant_id=tenant_id).delete()
        session.query(CurrencyLimit).filter_by(tenant_id=tenant_id).delete()
        session.query(ModelPrincipal).filter_by(tenant_id=tenant_id).delete()
        session.query(Tenant).filter_by(tenant_id=tenant_id).delete()
        session.commit()


@pytest.mark.requires_db
def test_update_media_buy_with_database_persisted_buy(test_tenant_setup):
    """Test update_media_buy works with database-persisted media buy.

    This is the main integration test that verifies the fix for the original issue.
    """
    tenant_id = test_tenant_setup["tenant_id"]
    principal_id = test_tenant_setup["principal_id"]
    token = test_tenant_setup["token"]

    # Create media buy directly in database (bypassing in-memory dict)
    media_buy_id = "buy_integration_test_001"
    today = date.today()

    with get_db_session() as session:
        media_buy = MediaBuy(
            tenant_id=tenant_id,
            principal_id=principal_id,
            media_buy_id=media_buy_id,
            order_name="Test Order",
            advertiser_name="Test Advertiser",
            status="active",
            start_date=today,
            end_date=today + timedelta(days=30),
            start_time=today,
            end_time=today + timedelta(days=30),
            budget=1000.0,
            currency="USD",
            raw_request={},
            account_id=_ACCOUNT_ID,
        )
        session.add(media_buy)
        session.commit()

    # No ambient tenant to set: the tenant travels on the identity.
    identity = _make_identity(tenant_id, principal_id)

    # Test: Call update_media_buy (should not raise "Media buy not found")
    req = UpdateMediaBuyRequest(
        account={"account_id": "acct_test"},
        idempotency_key="test-idem-key-0001",
        media_buy_id=media_buy_id,
    )
    result = _update_media_buy_impl(req=req, identity=identity)

    # Verify response
    assert isinstance(result, UpdateMediaBuyResult)
    response = result  # _impl returns UpdateMediaBuyResult; domain response is on .response
    assert isinstance(response, UpdateMediaBuyResponse)
    assert response.media_buy_id == media_buy_id


# (Retired) test_update_media_buy_requires_context called the implementation with no
# identity at all and expected it to mint AdCPAuthenticationError. Nothing can call it that
# way now: the parameter is required and typed ``AccountIdentity``, so an anonymous caller
# is refused by the resolver before the tool runs -- the refusal has ONE minting site and is
# graded on the wire (BR-UC-003 auth scenarios), not by a tool re-checking it.


@pytest.mark.requires_db
def test_update_media_buy_requires_media_buy_id(test_tenant_setup):
    """Test update_media_buy raises error when media_buy_id is missing."""
    # Use valid authentication from fixture (required after auth ordering fix)
    identity = _make_identity(
        tenant_id=test_tenant_setup["tenant_id"],
        principal_id=test_tenant_setup["principal_id"],
    )

    # media_buy_id that doesn't exist should raise AdCPMediaBuyNotFoundError
    with pytest.raises(AdCPMediaBuyNotFoundError):
        req = UpdateMediaBuyRequest(
            account={"account_id": "acct_test"}, idempotency_key="test-idem-key-0001", media_buy_id="nonexistent_ref"
        )
        _update_media_buy_impl(req=req, identity=identity)


@pytest.mark.requires_db
def test_update_of_a_buy_of_another_account_is_logged(integration_db, caplog):
    """The account-mismatch refusal leaves a log line an operator can tell from a real miss.

    The buyer gets MEDIA_BUY_NOT_FOUND either way (the wire must not tell them apart), so
    the log is the only place the seller records that the buy exists on another account
    of the same buyer: the buy id, the buy's account and the account the request named.
    """
    from tests.factories import MediaBuyFactory
    from tests.harness._base import IntegrationEnv
    from tests.helpers.account_seeding import seed_account_with_access

    tenant_id, principal_id, other_account_id = "t_account_scope_log", "p_account_scope_log", "acct_other"
    with IntegrationEnv(tenant_id=tenant_id, principal_id=principal_id) as env:
        tenant, principal = env.setup_default_data()
        buy = MediaBuyFactory(tenant=tenant, principal=principal)  # booked on acct_test
        seed_account_with_access(tenant, principal, account_id=other_account_id)
        env._commit_factory_data()
        media_buy_id = buy.media_buy_id

        identity = PrincipalFactory.make_account_identity(
            PrincipalFactory.make_identity(
                principal_id=principal_id, tenant_id=tenant_id, tenant={"tenant_id": tenant_id}
            ),
            Account(account_id=other_account_id, name="Other Account", status="active"),
        )
        req = UpdateMediaBuyRequest(
            account={"account_id": other_account_id},
            idempotency_key="test-idem-key-account-scope-log",
            media_buy_id=media_buy_id,
            paused=True,
        )
        with (
            caplog.at_level(logging.INFO, logger="src.core.tools.media_buy_update"),
            pytest.raises(AdCPMediaBuyNotFoundError),
        ):
            _update_media_buy_impl(req=req, identity=identity)

    logged = [
        record.getMessage()
        for record in caplog.records
        if record.name == "src.core.tools.media_buy_update" and media_buy_id in record.getMessage()
    ]
    assert len(logged) == 1, f"expected one log line naming {media_buy_id!r}, got {logged!r}"
    assert _ACCOUNT_ID in logged[0] and other_account_id in logged[0], logged[0]

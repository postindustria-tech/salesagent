"""GAM refuses an order approval when the account's role may not approve orders.

Waiting cannot change that answer, so ``approve_order`` reports it as its own error and
does not answer False, which its callers read as "forecast not ready, try again".
The stand-in network answers what GAM answered on 2026-12-09.
"""

from typing import Any

import pytest

from src.adapters.gam.managers.orders import GAMOrdersManager, OrderApprovalNotPermittedError
from tests.helpers.gam_client import stub_gam_client_manager


def _manager_and_order(order_approval_fault: str | None) -> tuple[Any, GAMOrdersManager, str]:
    client_manager = stub_gam_client_manager(order_approval_fault=order_approval_fault)
    client = client_manager.get_client()
    (order,) = client.GetService("OrderService").createOrders([{"name": "order"}])
    return client, GAMOrdersManager(client_manager=client_manager), str(order["id"])


def test_a_permission_refusal_is_raised_and_not_retried() -> None:
    client, manager, order_id = _manager_and_order("OrderActionError.PERMISSION_DENIED")

    with pytest.raises(OrderApprovalNotPermittedError) as raised:
        manager.approve_order(order_id, max_retries=3, poll_interval=0)

    assert raised.value.order_id == order_id

    assert client.GetService("OrderService").performOrderAction.call_count == 1


@pytest.mark.parametrize("reason", ["OrderActionError.NOT_APPLICABLE", "PermissionError.PERMISSION_DENIED"])
def test_another_refusal_still_answers_false(reason: str) -> None:
    _client, manager, order_id = _manager_and_order(reason)

    assert manager.approve_order(order_id, max_retries=1) is False


def test_an_order_gam_approves_answers_true() -> None:
    _client, manager, order_id = _manager_and_order(None)

    assert manager.approve_order(order_id, max_retries=1) is True

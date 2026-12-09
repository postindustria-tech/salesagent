"""A checkbox in a form row stands before its label.

The shared form style gave every input in a form row the full row width. A checkbox was
then drawn alone in the centre of a line, with its label on the next one (seen 2026-12-09
on 'Include child ad units in targeting' of the GAM product form).
"""

import re

import pytest

from tests.factories import TenantFactory
from tests.helpers.admin_session import admin_auth_session, admin_test_app

pytestmark = [pytest.mark.admin, pytest.mark.requires_db]


def test_a_checkbox_in_a_form_row_is_not_stretched_to_the_row_width(factory_session):
    tenant = TenantFactory(ad_server="google_ad_manager")
    factory_session.commit()
    with admin_test_app().test_client() as client:
        admin_auth_session(client, tenant.tenant_id)
        page = client.get(f"/tenant/{tenant.tenant_id}/products/add").get_data(as_text=True)

    assert '<input type="checkbox" name="include_descendants"' in page
    full_width = page.find(".form-group input, .form-group select, .form-group textarea {")
    assert full_width != -1, "the shared full-width rule is gone; this test needs a new anchor"
    own_size = re.search(
        r'\.form-group input\[type="checkbox"\], \.form-group input\[type="radio"\] \{\s*width: auto;', page
    )
    assert own_size is not None, "no rule gives a checkbox in a form row its own width"
    assert own_size.start() > full_width, "the full-width rule comes last and wins"

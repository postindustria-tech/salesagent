"""BDD binding for the locally-added UC-003 account-scope feature.

Grades that update_media_buy answers a buy of another account of the same buyer as
MEDIA_BUY_NOT_FOUND, before anything is written or sent to the ad server, and applies an
update that names the buy's own account by id or by natural key. Retire this file together
with the local feature once the generated BR-UC-003 flow grades the account mismatch.
"""

from __future__ import annotations

from pytest_bdd import scenarios

scenarios("features/local-uc003-update-account-scope.feature")

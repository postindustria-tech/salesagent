"""BDD binding for the locally-added current-status delivery feature.

Grades that get_media_buy_delivery reports a buy's status as it is now, whatever reporting
period the buyer asks for. Graded on a2a, mcp, rest and e2e_rest.
"""

from __future__ import annotations

from pytest_bdd import scenarios

scenarios("features/local-uc004-current-status.feature")

# Hand-authored feature — not compiled from adcp-req.
#
# LOCALLY-ADDED (survives BR-*.feature regeneration).
#
# Upstream gap: BR-UC-003 grades a buy of another PRINCIPAL (@T-UC-003-ext-c) but not a buy
# of another ACCOUNT of the same principal. One credential may reach many accounts
# (core/account-ref.json), and the account a request names decides sandbox mode for the
# whole request (sandbox.mdx: "Sandbox is account-level, not per-request. Once a request
# references a sandbox account, the entire request is treated as sandbox"). An update that
# names a sandbox account for a live buy would then change the seller's record and never
# reach the ad server; a live account named for a sandbox buy would send the ad server ids
# it never booked. The buy of another account is answered as one the requesting agent
# cannot access, which is MEDIA_BUY_NOT_FOUND, before anything is written or sent.
#
# Reconcile upstream in adcp-req (an account-mismatch row beside @T-UC-003-ext-c), then
# retire this file. A request that names no account is refused INVALID_REQUEST by the
# schema (@T-UC-003-account-absent), so it has no row here.
#
# @source repo=adcp ref=v3.2.7 path=static/schemas/source/enums/error-code.json pointer=/enumDescriptions/MEDIA_BUY_NOT_FOUND
# @source repo=adcp ref=v3.2.7 path=docs/building/by-layer/L1/security.mdx section="Agent and Account Isolation"
# @source repo=adcp ref=v3.2.7 path=docs/media-buy/advanced-topics/sandbox.mdx
# @source repo=adcp ref=v3.2.7 path=static/schemas/source/core/account-ref.json
Feature: UC-003 update_media_buy — the request's account scopes the buy (local)

  # BR-UC-003's Background, unchanged: its last Given maps the label "mb_existing" to the
  # seeded buy.
  Background:
    Given a Seller Agent is operational and accepting requests
    And a tenant exists with completed setup checklist
    And the Buyer is authenticated
    And the Buyer owns an existing media buy with media_buy_id "mb_existing"
    And the media buy is in "active" status

  @T-UC-003-local-account-scope-mismatch @error @post-f1 @post-f2
  Scenario Outline: an update naming another account of the buyer is answered as an unknown buy - <case>
    Given the tenant is configured for auto-approval
    And the media buy is booked on a <buy_account> account of the buyer
    And a valid update_media_buy request with:
    | field        | value       |
    | media_buy_id | mb_existing |
    | paused       | true        |
    And the request names another <named_account> account of the buyer by <reference_form>
    When the Buyer Agent sends the update_media_buy request
    Then the operation should fail
    And the error code should be "MEDIA_BUY_NOT_FOUND"
    And the ad server received no update call
    And the seller records media buy "mb_existing" as not paused

    Examples:
      | case                                       | buy_account | named_account | reference_form |
      | sandbox account named for a live buy, id   | production  | sandbox       | account_id     |
      | sandbox account named for a live buy, key  | production  | sandbox       | natural key    |
      | live account named for a sandbox buy, id   | sandbox     | production    | account_id     |
      | live account named for a sandbox buy, key  | sandbox     | production    | natural key    |

  @T-UC-003-local-account-scope-own @post-s1 @post-s4
  Scenario Outline: an update naming the buy's own account is applied - <case>
    Given the tenant is configured for auto-approval
    And the media buy is booked on a <buy_account> account of the buyer
    And a valid update_media_buy request with:
    | field        | value       |
    | media_buy_id | mb_existing |
    | paused       | true        |
    And the request names the media buy's own account by <reference_form>
    When the Buyer Agent sends the update_media_buy request
    Then the response status should be "completed"
    And the seller records media buy "mb_existing" as paused
    And the sandbox response-field outcome should be <outcome>
    # The outcome column shows which account the request resolved to: the sandbox account's
    # answer carries sandbox: true (sandbox.mdx), the live account's does not.

    Examples:
      | case                  | buy_account | reference_form | outcome                       |
      | live buy, id          | production  | account_id     | sandbox flag not true         |
      | live buy, key         | production  | natural key    | sandbox flag not true         |
      | sandbox buy, id       | sandbox     | account_id     | sandbox flag present and true |
      | sandbox buy, key      | sandbox     | natural key    | sandbox flag present and true |

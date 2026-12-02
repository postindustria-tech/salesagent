# Hand-authored feature — not compiled from adcp-req.
#
# LOCALLY-ADDED (survives BR-*.feature regeneration).
#
# What it grades: the status get_media_buy_delivery reports for a buy is the buy's status
# now, whatever reporting period the buyer asks for.
# AdCP 3.2.7 media-buy/get-media-buy-delivery-response.json:
# `media_buy_deliveries[].status` is the "Current media buy status". The task page
# (get_media_buy_delivery.mdx, Response) says the same: "`status` | Current status". The
# requested dates select the reporting period only: `end_date` is the "Exclusive end date
# for the reporting period", so a buyer who asks for a whole flight sends the day after its
# last day. A seller that reads the status as of that day reports a running buy, or one
# that has not started, as `completed`.
#
# `notification_type` "final" means "campaign completed" (same schema), and
# L3/webhooks.mdx: "`final` delivery report fires after the buy reaches `completed`,
# `canceled`, or `rejected`". A buy that is running or has not started has not reached any
# of them, so its report is not final. The schema marks `notification_type` "only present
# in webhook deliveries"; these scenarios grade only that a polled report for such a buy
# does not say "final", and take no position on the field's presence in a polled response.
#
# Ungraded by storyboard: delivery_reporting's get_delivery step checks the response schema,
# `media_buy_deliveries`, `totals.spend` and the package ids in `by_package`; no storyboard
# reads `media_buy_deliveries[].status` for a date-bounded request.
#
# Transports: a2a, mcp, rest and e2e_rest.
#
# @source repo=adcp ref=v3.2.7 path=dist/schemas/3.2.7/media-buy/get-media-buy-delivery-response.json pointer=/properties/media_buy_deliveries/items/properties/status
# @source repo=adcp ref=v3.2.7 path=dist/schemas/3.2.7/media-buy/get-media-buy-delivery-response.json pointer=/properties/notification_type
# @source repo=adcp ref=v3.2.7 path=dist/schemas/3.2.7/media-buy/get-media-buy-delivery-request.json pointer=/properties/end_date
# @source repo=adcp ref=v3.2.7 path=docs/media-buy/task-reference/get_media_buy_delivery.mdx
# @source repo=adcp ref=v3.2.7 path=docs/building/by-layer/L3/webhooks.mdx
# @source repo=adcp ref=v3.2.7 path=dist/compliance/3.2.7/protocols/media-buy/scenarios/delivery_reporting.yaml pointer=/phases/simulate_and_verify
Feature: get_media_buy_delivery reports a buy's current status for any reporting period (local)

  @T-UC-004-local-current-status-running @extension
  Scenario: A running buy asked for its whole flight is active and its report is not final
    Given a serving media buy "mb-001" of "buyer-001" whose flight runs from 10 days ago to 10 days from now
    And the ad server adapter has delivery data for "mb-001"
    When the Buyer Agent requests the delivery of "mb-001" for its whole flight
    Then the response is compliant with the get_media_buy_delivery spec
    And the response should include the media buy status "active"
    And the response notification_type should not be "final"

  @T-UC-004-local-current-status-not-started @extension
  Scenario: A buy that has not started, asked for its whole flight, is pending_start and its report is not final
    Given a serving media buy "mb-001" of "buyer-001" whose flight runs from 10 days from now to 20 days from now
    And the ad server adapter has delivery data for "mb-001"
    When the Buyer Agent requests the delivery of "mb-001" for its whole flight
    Then the response is compliant with the get_media_buy_delivery spec
    And the response should include the media buy status "pending_start"
    And the response notification_type should not be "final"

  @T-UC-004-local-current-status-running-filter @extension
  Scenario: A running buy is selected by status_filter "active" for a period that ends after its flight
    Given a serving media buy "mb-001" of "buyer-001" whose flight runs from 10 days ago to 10 days from now
    And the ad server adapter has delivery data for "mb-001"
    When the Buyer Agent requests the delivery of buys with status "active" for the whole flight of "mb-001"
    Then the response is compliant with the get_media_buy_delivery spec
    And the response should include the media buy status "active"

  @T-UC-004-local-current-status-completed @extension
  Scenario: A buy whose flight has ended is completed for a period inside its flight
    Given a serving media buy "mb-001" of "buyer-001" whose flight runs from 20 days ago to 10 days ago
    And the ad server adapter has delivery data for "mb-001"
    When the Buyer Agent requests the delivery of "mb-001" for the first day of its flight
    Then the response is compliant with the get_media_buy_delivery spec
    And the response should include the media buy status "completed"

  @T-UC-004-local-current-status-completed-whole-flight @extension
  Scenario: A buy whose flight has ended, asked for its whole flight, is completed
    Given a serving media buy "mb-001" of "buyer-001" whose flight runs from 20 days ago to 10 days ago
    And the ad server adapter has delivery data for "mb-001"
    When the Buyer Agent requests the delivery of "mb-001" for its whole flight
    Then the response is compliant with the get_media_buy_delivery spec
    And the response should include the media buy status "completed"

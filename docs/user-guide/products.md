# Product management

Products define the inventory you sell through the Prebid Sales Agent. A buyer's AI agent
finds products with `get_products` and names one product in each package of a media buy.

## Create a product

To create a product, follow these steps:

1. Open **Settings > Products**.
2. Click **Add New**. When the tenant has no product, click **Create Product** instead.
3. Fill in the product form.
4. Click **Create Product**.

The **Manage** button in the same section opens the products page. That page lists every
product and also has an **Add Product** button.

The tenant's ad server decides which form opens. A Google Ad Manager tenant gets a form
with Google Ad Manager inventory settings. A tenant on any other ad server gets the
general form. On a Mock or Broadstreet tenant, the general form adds that ad server's
product settings. A tenant with no ad server gets the Mock settings, and a Kevel or Triton
Digital tenant gets none.

## Create a first product on Google Ad Manager

This section walks through the Google Ad Manager form from top to bottom, for a simple
display product: one site, one ad unit, one banner size and one fixed price. The
[Product form](#product-form) section describes every field in more detail.

### Before you start

You need the manager or admin role on the tenant, or a super admin sign-in. A viewer can
open the form, but the save is refused: the browser shows a plain **Forbidden** page in place
of the form, and what you entered is lost. See [Tenant users](../security.md#tenant-users) for
the roles.

Have these values ready. The form keeps no draft, so what you enter is lost when you leave
the page.

| Value | Example |
|-------|---------|
| Product name | Example Site - Display 300x250 |
| A one-sentence description | Medium rectangle on example.com, run of site |
| The website | example.com |
| The ad unit in Google Ad Manager | Example_300x250_ROS |
| The banner size | 300x250 |
| The pricing model and the price | CPM - Fixed Rate, USD 2.00 per 1,000 impressions |

Two things must exist before you open the form:

- **The ad unit is in the synced inventory.** The form offers only the ad units and
  placements of the last inventory sync. To sync, open **Settings > Inventory** and click
  **Incremental Sync**. That button stays inactive until the first sync: for the first one,
  click **Full Reset** in the same place, or **Sync All** in the inventory browser.
- **The website is in the publisher properties.** The form offers only the properties that
  your publishers authorize in their `adagents.json` files. If the website is missing, add the
  publisher under **Settings > Publishers**, and see
  [Publisher adagents.json](../deployment/vm.md#step-11-publisher-adagentsjson).

### Step 1: Open the form

Open **Settings > Products** and click **Add New**, or click **Add Product** on the products
page. The form is titled **Create Product (Google Ad Manager)**.

If the form shows **Inventory Not Synced**, the tenant has no synced inventory yet, and
**Browse Ad Units** and **Browse Placements** are inactive. Sync the inventory first.

### Step 2: Product Information

1. Enter the **Product Name**.
2. Enter the **Description**. Buyers' agents read it to decide whether the product fits a
   campaign, so name the site, the format and the position.

Leave the next section, **Dynamic Products (Signals-Based)**, as it is. It is off by default.

### Step 3: Channel & Geographic Targeting

1. Under **Advertising Channels**, select **Display** for a banner product. Hold Ctrl (Cmd on
   a Mac) to select more than one channel.
2. Leave **Countries** on **All Countries (No Restriction)**, unless the product is for
   certain countries only.

### Step 4: Publisher Properties

1. Choose **Select by Property IDs**.
2. Tick the website that the product runs on.

**Select by Tags**, the default, sells every property that carries one of the tags you tick.
A product needs at least one property or tag; without one, the save is refused.

### Step 5: Principal Access Control

Leave **Allowed Principals (Advertisers)** empty, and every advertiser sees the product as soon
as you save it.

To check a product before buyers see it, select only a test advertiser here. When the
product is right, edit it and clear the selection.

### Step 6: Inventory Configuration

1. Leave the first list on **-- Or Configure Manually Below --**.
2. Next to **Ad Units**, click **Browse Ad Units**.
3. Tick the ad unit, and click **Apply Selection**.
4. Check that the ad unit now shows under **Ad Units**.

Leave **Include child ad units in targeting** ticked, unless the product must not run on
the ad units under the one you selected. **Browse Placements** works the same way, to sell a
Google Ad Manager placement instead.

The first list also offers inventory profiles. A profile supplies the ad units, the
placements and the creative formats, so selecting one hides the manual inventory and the
**Creative Formats** section. See
[GAM settings on the product form](../adapters/gam/product-configuration.md#gam-settings-on-the-product-form).

Do not leave both **Ad Units** and **Placements** empty. The form saves such a product, but
every media buy on it is refused, because a Google Ad Manager line item must target ad units
or placements. Only a buy on a sandbox account goes through, because it creates nothing in
Google Ad Manager.

### Step 7: Creative Formats

The **Canonical format declarations** field sets the creative sizes that the product accepts.
It takes a JSON array. Copy the block for your size and paste it into the empty field.

300x250:

```json
[
  {
    "format_kind": "image",
    "params": {"width": 300, "height": 250},
    "v1_format_ref": [
      {"agent_url": "https://creative.adcontextprotocol.org", "id": "display_300x250_image"}
    ]
  }
]
```

728x90:

```json
[
  {
    "format_kind": "image",
    "params": {"width": 728, "height": 90},
    "v1_format_ref": [
      {"agent_url": "https://creative.adcontextprotocol.org", "id": "display_728x90_image"}
    ]
  }
]
```

For another banner size, change the `width` and the `height`, and the size in the `id`.

`v1_format_ref` is optional. It names the same format for buyers that still read the
deprecated `format_ids`; without it, those buyers see no format for the product. The
`agent_url` above is the public AdCP creative agent, which the sales agent uses unless the
deployment names another one. If your deployment sets `CREATIVE_AGENT_ORIGIN`, use that
origin instead. See [Environment variables](../deployment/environment-variables.md).

Use a size that the ad unit accepts in Google Ad Manager. The form does not check this.

To sell two sizes in one product, put both declarations in one array:
`[{...300x250...}, {...728x90...}]`.

### Step 8: Pricing Options

The form opens with one pricing option. Fill it in:

| Field | What to enter |
|-------|---------------|
| **Pricing Model** | **CPM - Fixed Rate (Cost per 1,000 impressions)** |
| **Currency** | The currency of the price |
| **Rate** | The price per 1,000 impressions, for example 2.00 |
| **Min Spend Per Package** | Leave it empty, or enter the smallest budget you accept |

An auction model shows **Floor Price** in place of **Rate**. The pricing model also decides
the Google Ad Manager line item, as
[Pricing and the Google Ad Manager line item](#pricing-and-the-google-ad-manager-line-item)
describes.

### Step 9: The rest of the form

- **GAM Line Item Configuration** has nothing to fill in.
- **Custom Targeting (Optional)**: leave it empty for a simple product.
- **Delivery Measurement Provider** is required. The field starts with the tenant's default
  provider, when the tenant sets one. Otherwise, enter the provider, for example
  `Google Ad Manager`.
- **Measurement Notes** and **Product Image URL (Optional)** are optional.

### Step 10: Save and check

Click **Create Product**. The products page opens with the message
"Product '<name>' created successfully!". Check the new row:

- **Type** is **Standard** for a product whose first pricing option is CPM - Fixed Rate.
- **Pricing** shows the pricing model, the currency and the price.
- The row has no red **Not offered to buyers** badge. See
  [Products that buyers do not see](#products-that-buyers-do-not-see).

The message "Ad unit IDs not found in synced inventory" is a warning: the product is saved.
Run the inventory sync and check the ad unit.

### If the save is refused

A refused save shows the reason at the top of the form, and nothing is saved. The form
opens again, but it keeps only part of what you entered. It keeps the name, the description,
the creative formats, the inventory profile, the measurement fields and the pricing options.
Before you click **Create Product** again:

1. Correct the field that the message names.
2. Fill in these sections again: **Advertising Channels**, **Publisher Properties**,
   **Principal Access Control**, **Ad Units** and **Placements**, and **Product Image URL**.
3. Check **Countries**. The form selects **All Countries (No Restriction)** again, beside at
   most the first country you selected. While **All Countries** stays selected, the product
   has no country restriction.
4. Check **Include child ad units in targeting**. The form ticks it again.
5. Check the pricing options. The form shows each pricing option twice: first as you entered
   it, then a second copy. Click **Remove** on each copy. A copy of a CPM option has no pricing
   model, and the browser does not send the form until you remove it. A copy of a Flat Rate,
   VCPM or CPC option keeps the pricing model but not the minimum spend, and a VCPM or CPC copy
   also loses the floor price. If you keep a Flat Rate copy, the product gets that option twice.
6. Check the other sections from top to bottom.

Steps 2 and 5 matter most. Without ad units or placements, the product is saved but buys on it
fail. With an empty **Principal Access Control**, every advertiser sees the product.

The following table lists the most common refusals.

| Message | What to do |
|---------|------------|
| Product must have at least one pricing option | Click **+ Add Pricing Option** and fill it in |
| Rate is required for fixed pricing | Enter the **Rate** of the fixed-price option |
| Floor price is required for auction pricing | Enter the **Floor Price** of the auction option, or remove a copy that step 5 describes |
| A product must declare at least one creative format | Paste a format block into **Creative Formats**, or select an inventory profile |
| format_options is not valid JSON at line ..., column ... | A bracket, quote or comma is missing. Clear the field and paste the block again |
| format_options is not a valid canonical format declaration | A field name or value in the block is wrong. Paste the block again and change only the sizes |
| At least one property must be selected | Tick a website under **Publisher Properties** |
| At least one valid property tag is required | Tick a tag, or choose **Select by Property IDs** |

A viewer's save does not come back to the form: the browser shows a plain **Forbidden** page.
Ask a tenant admin for the manager role, as [Before you start](#before-you-start) says.

## Product form

The sections that follow describe what you set on the product form.

### Name and description

**Product Name** is required. Buyers see the name and the description. On the general
form, **Product ID** is optional: leave it blank and the sales agent generates an ID.

### Creative formats

The **Creative Formats** section holds a JSON array of format declarations. Each
declaration names a `format_kind` and its `params`, as in this example:

```json
[{"format_kind": "image", "params": {"width": 300, "height": 250}}]
```

A declaration can add a `v1_format_ref`, which names the same format for buyers that still
read the deprecated `format_ids`. [Step 7: Creative Formats](#step-7-creative-formats) has
ready-to-paste blocks.

When a publisher declares format options in its `adagents.json` file, the section lists
them. To use one, reference it by `publisher_domain` and `format_option_id`.

### Pricing options

A product needs at least one pricing option. The form opens with one empty pricing option.
Click **+ Add Pricing Option** for each additional way a buyer can pay. The buyer chooses
one option when it creates a media buy.

The following table lists the pricing models in the form.

| Pricing model | Group in the form | What the buyer pays for |
|---------------|-------------------|-------------------------|
| CPM - Fixed Rate | Guaranteed (Fixed Price) | 1,000 impressions, at a fixed rate |
| Flat Rate | Guaranteed (Fixed Price) | The whole campaign, at a fixed cost |
| CPM - Auction | Non-Guaranteed (Auction/Bidding) | 1,000 impressions, at or over a floor price |
| VCPM - Auction | Non-Guaranteed (Auction/Bidding) | 1,000 viewable impressions, at or over a floor price |
| CPC - Auction | Non-Guaranteed (Auction/Bidding) | A click, at or over a floor price |

Each pricing option also has these fields:

- **Currency**: one of the currencies set under
  **Settings > Policies & Workflows > Budget Controls**. When the tenant sets none, the form
  offers USD.
- **Rate**: the price of a fixed-price model.
- **Floor Price**: the minimum price of an auction model.
- **Min Spend Per Package**: an optional minimum spend.

### Pricing and the Google Ad Manager line item

On a Google Ad Manager tenant, the pricing model decides the type and the priority of the line
item that a buy creates. For a product with one pricing option:

| Pricing model | Line item type | Priority | Delivery |
|---------------|----------------|----------|----------|
| CPM - Fixed Rate | Standard | 8 | Guaranteed |
| Flat Rate | Sponsorship | 4 | Guaranteed |
| CPM - Auction | Price Priority | 12 | Not guaranteed |
| VCPM - Auction | Standard | 8 | Google Ad Manager takes viewable CPM only on Standard |
| CPC - Auction | Price Priority | 12 | Not guaranteed |

The **GAM Line Item Configuration** box on the form groups VCPM with the auction models, but a
VCPM buy books a Standard line item.

The first pricing option sets the line item type that the product stores, and the **Type**
column of the products page shows it: Standard for a fixed price, Price Priority for an
auction. A buy uses the stored type when Google Ad Manager supports the buy's pricing model on
it. So when one product mixes fixed and auction options, an auction buy on a product whose
first option is fixed books a Standard line item, and a CPM - Fixed Rate buy on a product whose
first option is an auction books a Price Priority line item. To sell guaranteed and auction
inventory, create one product for each. For the full rules, see
[Line item type selection](../adapters/gam/product-configuration.md#line-item-type-selection).

### Publisher properties

Every product names the publisher properties it covers. You select them by tag or by
property ID.

The form offers only the properties that your publishers authorize in their
`adagents.json` files. When the list is empty, add the publisher first.

### Inventory on Google Ad Manager

On the Google Ad Manager form, **Inventory Configuration** sets the product's inventory, as
[GAM settings on the product form](../adapters/gam/product-configuration.md#gam-settings-on-the-product-form)
describes.

### Targeting

**Channel & Geographic Targeting** sets the advertising channels and the countries of the
product. **Custom Targeting (Optional)** adds key-value pairs that define the audience.

### Access control

**Principal Access Control** limits the product to the advertisers you select. When you
select none, every advertiser sees the product.

### Dynamic products

On the Google Ad Manager form, **Dynamic Products (Signals-Based)** turns the product into
a template. Signals agents then generate variants of it from a buyer's brief. The checkbox
needs at least one signals agent, which you add under **Settings > Integrations**.

### Product details

**Delivery Measurement Provider** is required. Measurement notes and a product image URL
are optional.

## Change or delete a product

The products page has an **Edit** and a **Delete** button on each row. On the edit form, a
refused save opens the form again with the stored values, so enter your changes again.

On a Google Ad Manager tenant, create a new product instead of editing one when you change
either of these:

- **The pricing model**, for example from fixed to auction. An edit does not change the line
  item type that the product stored when it was created.
- **The size.** An edit does not change the creative sizes stored in the product's line item
  settings.

The form lets you make both changes, but the stored settings keep the old values.

On the Google Ad Manager edit form, removing an ad unit or a placement removes it from the
product when you save. When you remove the last one and the product has no inventory profile,
the save goes through with the warning "This product now targets no ad units and no
placements. Buys on it fail until it has inventory again." Select new inventory before buyers
book the product.

Do not delete a product that a media buy uses, also when the buy is paused, waits for
approval, or has not started yet. The products page does not reliably stop you. To hide a
product from buyers without deleting it, edit it and select only a test advertiser under
**Principal Access Control**.

## Products that buyers do not see

The products page marks a product with a red **Not offered to buyers** badge when buyers
cannot buy it. Hold the pointer over the badge to read the reason.

The sales agent offers a product only when both of these conditions hold:

- Its property selection names at least one property that a publisher's `adagents.json`
  authorizes for this sales agent.
- Every publisher format option it references still resolves.

A product that fails a condition is absent from `get_products`, and `create_media_buy`
refuses it.

A publisher whose `adagents.json` the sales agent cannot fetch stops authorizing the product
once its last fetched file expires. For how long a fetched file counts and how often the
sales agent fetches it again, see
[Publisher adagents.json](../deployment/vm.md#step-11-publisher-adagentsjson). To fetch every
publisher's file at once, click **Sync All Publishers** on the **Publishers & Properties** tab.

## Sample products

A tenant starts without products. When the deployment sets `CREATE_SAMPLE_DATA` and the
`default` tenant has no products, the sales agent adds two sample products to that tenant.
The products are Premium Display - News and Run of Site Display. See
[environment variables](../deployment/environment-variables.md).

## Adapter-specific configuration

### Google Ad Manager

The sales agent stores Google Ad Manager settings with each product and builds line items
from them. See [GAM product configuration](../adapters/gam/product-configuration.md).

### Mock adapter

On a Mock tenant, the product form adds simulation settings such as daily impressions and
fill rate. See [Mock adapter](../adapters/mock/) for the simulation options.

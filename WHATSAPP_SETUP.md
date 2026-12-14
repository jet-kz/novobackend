# WhatsApp order alerts — setup

Merchants can connect a WhatsApp number (Merchant → Settings → WhatsApp alerts). Every new order
they need to act on (card orders once paid, cash/transfer orders when placed) is then also sent to
that number on WhatsApp, with an **Open order** button.

The feature is **off** until all three are set on Render: `WHATSAPP_ENABLED=true`,
`WHATSAPP_TOKEN`, `WHATSAPP_PHONE_NUMBER_ID`. While it is off, merchants see "coming soon" and
nothing is sent.

## 1. Meta side (one time)

1. **Meta Business account** — business.facebook.com. Start **Business verification**
   (Settings → Security centre). You'll need CAC documents. You can test before it finishes, but
   sending to many vendors needs it.
2. **App** — developers.facebook.com → Create app → type *Business* → add the **WhatsApp** product.
3. **Phone number** — WhatsApp → API setup → *Add phone number*. Use a number that is **not**
   registered on the WhatsApp or WhatsApp Business app (or delete it from the app first).
   Display name: `Novo`. Copy the **Phone number ID** (not the phone number itself).
4. **Permanent token** — Business settings → Users → *System users* → add one (Admin) →
   *Assign assets*: the app and the WhatsApp account → *Generate token* with
   `whatsapp_business_messaging` and `whatsapp_business_management`. (The token on the API setup
   page expires after 24 h; don't use that one in production.)
5. **Payment method** — WhatsApp Manager → add a card, otherwise template messages fail after
   the free allowance.

## 2. Message templates

WhatsApp Manager → Message templates → Create. Names and variable order must match exactly.

### `novo_verify_code`
- Category: **Authentication**, language **English** (`en`)
- Code delivery: **Copy code**
- Meta writes the text itself ("*{{1}} is your verification code.*"). Tick *Add security
  recommendation*; set expiry to 10 minutes.

### `novo_new_order`
- Category: **Utility**, language **English** (`en`)
- Body:

  ```
  🛒 New order {{1}} for {{2}}
  Total: {{3}} ({{4}})
  Items: {{5}}
  Customer note: {{6}}

  Open Novo to accept it.
  ```

- Sample values (Meta asks for them): `ORD-1234`, `Mama Put Kitchen`, `₦8,500`, `Paid online`,
  `2× Jollof rice (Beef), 1× Coke`, `Call at the gate`
- Button: **Visit website** → text `Open order` → **Static** URL
  `https://www.novong.com/merchant/orders`

If you use different names or a different language code, set `WHATSAPP_ORDER_TEMPLATE`,
`WHATSAPP_CODE_TEMPLATE` or `WHATSAPP_TEMPLATE_LANG` to match.

## 3. Turn it on

1. Run the migration (two heads exist because 006 is held back, so name the revision):
   `alembic upgrade 015_merchant_whatsapp`
2. On Render set `WHATSAPP_TOKEN`, `WHATSAPP_PHONE_NUMBER_ID`, then `WHATSAPP_ENABLED=true`.
3. As a merchant: Settings → WhatsApp alerts → enter number → enter the code → place a test order.

Failed sends are logged as `novo.whatsapp` warnings (only the last 4 digits of the number).
Email, push and in-app alerts still go out either way.

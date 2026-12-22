# WhatsApp for vendors — setup

Merchants connect a WhatsApp number (Merchant → Settings → WhatsApp alerts). Every new order they
need to act on (card orders once paid, cash/transfer orders when placed) is then sent to that number
on WhatsApp, and they can run it from the chat:

```
🛒 New order ORD-1234 …            [Accept] [Reject] [Open order]
  Accept          → order accepted        → [Start preparing]
  Start preparing → order being prepared  → [Ready for pickup]
  Ready           → riders alerted, the vendor gets the rider pickup code
  Reject          → "Sure?" [Yes, reject] [No, keep it] → order cancelled, customer told (and refunded if paid)
  Typing anything → the open orders, each with its buttons
```

Only the verified number of the store's owner can act on its orders. Every tap goes through the
same rules as the website (e.g. an unpaid card order can't be accepted).

The feature is **off** until `WHATSAPP_ENABLED=true`, `WHATSAPP_TOKEN` and
`WHATSAPP_PHONE_NUMBER_ID` are set on Render. While it is off, merchants see "coming soon" and
nothing is sent. The buttons also need `WHATSAPP_APP_SECRET` and `WHATSAPP_VERIFY_TOKEN` (step 3).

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
5. **App secret** — developers.facebook.com → your app → App settings → Basic → **App secret**
   (Show). This is `WHATSAPP_APP_SECRET`.
6. **Payment method** — WhatsApp Manager → add a card, otherwise template messages fail after
   the free allowance.

## 2. Message templates

WhatsApp Manager → Message templates → Create. Names, variable order and **button order** must
match exactly.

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

  Accept it below, or open Novo.
  ```

- Sample values (Meta asks for them): `ORD-1234`, `Mama Put Kitchen`, `₦8,500`, `Paid online`,
  `2× Jollof rice (Beef), 1× Coke`, `Call at the gate`
- Buttons, **in this order**:
  1. **Quick reply** → `Accept`
  2. **Quick reply** → `Reject`
  3. **Visit website** → text `Open order` → **Static** URL `https://www.novong.com/merchant/orders`

If you use different names or a different language code, set `WHATSAPP_ORDER_TEMPLATE`,
`WHATSAPP_CODE_TEMPLATE` or `WHATSAPP_TEMPLATE_LANG` to match.

## 3. Webhook (so button taps reach Novo)

1. Make up a long random phrase for `WHATSAPP_VERIFY_TOKEN` (e.g. from a password generator).
2. On Render set `WHATSAPP_VERIFY_TOKEN` and `WHATSAPP_APP_SECRET` and let it redeploy.
3. developers.facebook.com → your app → WhatsApp → **Configuration** → Webhook → *Edit*:
   - Callback URL: `https://novobackend.onrender.com/api/v1/whatsapp/webhook`
   - Verify token: the same phrase as `WHATSAPP_VERIFY_TOKEN`
   - *Verify and save*, then under Webhook fields **Subscribe** to `messages`.

## 4. Turn it on

1. Migration `015_merchant_whatsapp` (already applied on the live database on 2026-12-14).
2. On Render set `WHATSAPP_TOKEN`, `WHATSAPP_PHONE_NUMBER_ID`, then `WHATSAPP_ENABLED=true`.
3. As a merchant: Settings → WhatsApp alerts → enter number → enter the code → place a test order
   → tap **Accept** in WhatsApp → the order shows as accepted on the website.

Failed sends are logged as `novo.whatsapp` warnings (only the last 4 digits of the number).
Email, push and in-app alerts still go out either way.

Note: replies after a tap (the "Start preparing" button, the pickup code…) are free-form messages,
which WhatsApp allows for 24 hours after the vendor's last tap or message. New-order alerts are
templates, so they always arrive.

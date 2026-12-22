import os
from dotenv import load_dotenv

load_dotenv()

# App general settings
PROJECT_NAME: str = "Novo Modular Monolith"
DEBUG: bool = os.getenv("DEBUG", "False").lower() in ("true", "1", "t")
# Never enable in production. When true, missing/invalid JWTs impersonate a guest customer.
ALLOW_INSECURE_DEV_AUTH: bool = os.getenv("ALLOW_INSECURE_DEV_AUTH", "False").lower() in ("true", "1", "t")

# Database / Supabase configurations
DATABASE_URL: str = os.getenv("DATABASE_URL", "").strip()
if DATABASE_URL.startswith("postgresql://"):
    DATABASE_URL = DATABASE_URL.replace("postgresql://", "postgresql+asyncpg://", 1)

SUPABASE_URL: str = os.getenv("SUPABASE_URL", "")
SUPABASE_KEY: str = (
    os.getenv("SUPABASE_KEY")
    or os.getenv("NEXT_PUBLIC_SUPABASE_ANON_KEY")
    or os.getenv("SUPABASE_SERVICE_ROLE_KEY")
    or ""
)
SUPABASE_SERVICE_ROLE_KEY: str = os.getenv("SUPABASE_SERVICE_ROLE_KEY", "")
SUPABASE_JWT_SECRET: str = os.getenv("SUPABASE_JWT_SECRET", "")

# Payments. No default: card verification and webhooks are refused until this is set.
PAYSTACK_SECRET_KEY: str = os.getenv("PAYSTACK_SECRET_KEY", "").strip()

if not DATABASE_URL:
    raise EnvironmentError("DATABASE_URL was not set or empty in the environment.")

# Frontend (used for links inside emails and CORS)
FRONTEND_URL: str = os.getenv("FRONTEND_URL", "https://www.novong.com").strip().rstrip("/")

# Outbound email. Resend (HTTPS API) is used when RESEND_API_KEY is set, otherwise SMTP.
# Render's free tier blocks outbound SMTP ports, so prefer Resend there.
MAIL_FROM: str = os.getenv("MAIL_FROM", "info@novong.com").strip()
MAIL_FROM_NAME: str = os.getenv("MAIL_FROM_NAME", "Novo").strip()
MAIL_REPLY_TO: str = os.getenv("MAIL_REPLY_TO", "info@novong.com").strip()
RESEND_API_KEY: str = os.getenv("RESEND_API_KEY", "").strip()
SMTP_HOST: str = os.getenv("SMTP_HOST", "").strip()
SMTP_PORT: int = int(os.getenv("SMTP_PORT", "587") or 587)
SMTP_USERNAME: str = os.getenv("SMTP_USERNAME", "").strip()
SMTP_PASSWORD: str = os.getenv("SMTP_PASSWORD", "").strip()
# "starttls" (port 587), "ssl" (port 465) or "none"
SMTP_SECURITY: str = os.getenv("SMTP_SECURITY", "starttls").strip().lower()

# Bachs (bachs.io) hosted checkout. Keys look like sk_live_... / sk_sandbox_...; the API base URL
# follows the key type unless BACHS_API_URL is set. Online payment stays off until a key is set.
BACHS_SECRET_KEY: str = os.getenv("BACHS_SECRET_KEY", "").strip()
BACHS_WEBHOOK_SECRET: str = os.getenv("BACHS_WEBHOOK_SECRET", "").strip()
BACHS_API_URL: str = os.getenv("BACHS_API_URL", "").strip()

# Monnify (Moniepoint) — collections, refunds and payouts. Keys from the Monnify dashboard
# (Developer > API keys). Sandbox keys start MK_TEST_, live keys MK_PROD_; the base URL follows the key.
MONNIFY_API_KEY: str = os.getenv("MONNIFY_API_KEY", "").strip()
MONNIFY_SECRET_KEY: str = os.getenv("MONNIFY_SECRET_KEY", "").strip()
MONNIFY_CONTRACT_CODE: str = os.getenv("MONNIFY_CONTRACT_CODE", "").strip()
# The Monnify wallet account number payouts are sent from (dashboard > Wallet / Disbursement).
MONNIFY_WALLET_ACCOUNT: str = os.getenv("MONNIFY_WALLET_ACCOUNT", "").strip()
MONNIFY_API_URL: str = os.getenv("MONNIFY_API_URL", "").strip()

# WittyPay (wittypay.co) — hosted checkout and payouts to bank accounts (no refund API). Keys from
# the WittyPay dashboard (API keys): sk_test_... / sk_live_.... Webhooks are signed with the secret key.
WITTYPAY_SECRET_KEY: str = os.getenv("WITTYPAY_SECRET_KEY", "").strip()
WITTYPAY_API_URL: str = os.getenv("WITTYPAY_API_URL", "").strip()
# This backend's public address, for webhook URLs sent to providers.
BACKEND_URL: str = os.getenv("BACKEND_URL", "https://novobackend.onrender.com").strip().rstrip("/")

# Which provider takes new payments and sends payouts: "wittypay", "monnify" or "bachs". When unset:
# WittyPay if its key is set, then Monnify, then Bachs. Payments already taken are refunded through
# whichever provider took them (WittyPay has no refund API: those are refunded by bank transfer).
PAYMENT_PROVIDER: str = os.getenv("PAYMENT_PROVIDER", "").strip().lower()

# Web push (browser/phone notifications). Generate once; the public key is given to browsers.
VAPID_PUBLIC_KEY: str = os.getenv("VAPID_PUBLIC_KEY", "").strip()
VAPID_PRIVATE_KEY: str = os.getenv("VAPID_PRIVATE_KEY", "").strip()
VAPID_SUBJECT: str = os.getenv("VAPID_SUBJECT", "mailto:info@novong.com").strip()

# WhatsApp order alerts for merchants (Meta WhatsApp Cloud API). Off unless WHATSAPP_ENABLED is
# true AND the token and phone-number id are set. Template names must match the templates approved
# in Meta's WhatsApp Manager (see WHATSAPP_SETUP.md).
WHATSAPP_ENABLED: bool = os.getenv("WHATSAPP_ENABLED", "False").lower() in ("true", "1", "t")
WHATSAPP_TOKEN: str = os.getenv("WHATSAPP_TOKEN", "").strip()
WHATSAPP_PHONE_NUMBER_ID: str = os.getenv("WHATSAPP_PHONE_NUMBER_ID", "").strip()
WHATSAPP_API_VERSION: str = os.getenv("WHATSAPP_API_VERSION", "v23.0").strip()
WHATSAPP_TEMPLATE_LANG: str = os.getenv("WHATSAPP_TEMPLATE_LANG", "en").strip()
WHATSAPP_ORDER_TEMPLATE: str = os.getenv("WHATSAPP_ORDER_TEMPLATE", "novo_new_order").strip()
WHATSAPP_CODE_TEMPLATE: str = os.getenv("WHATSAPP_CODE_TEMPLATE", "novo_verify_code").strip()
# Two-way: vendors tap Accept / Reject / Start preparing / Ready in WhatsApp. Meta calls
# /api/v1/whatsapp/webhook; WHATSAPP_VERIFY_TOKEN is any secret phrase you also type into Meta's
# webhook settings, WHATSAPP_APP_SECRET is the app's secret (App settings > Basic) used to check
# Meta's signature. Replies are refused until the app secret is set.
WHATSAPP_VERIFY_TOKEN: str = os.getenv("WHATSAPP_VERIFY_TOKEN", "").strip()
WHATSAPP_APP_SECRET: str = os.getenv("WHATSAPP_APP_SECRET", "").strip()

"""
10 diverse mock emails covering all categories and edge cases.

Categories:
  ecomm     — online shopping, orders, shipping
  financial — banking, payments, statements
  personal  — personal messages, newsletters, social

Edge cases included:
  - Dual ecomm+financial (PayPal purchase)
  - Critical/human-review emails (DSR, regulatory notice, complaint)
  - Automated notifications that need no reply
"""
from datetime import datetime, timedelta

_NOW = datetime.utcnow()
_d = lambda n: (_NOW - timedelta(hours=n)).isoformat()


MOCK_EMAILS = [
    # ---- 1. Pure ecomm: Amazon order confirmation ----
    {
        "id": "mock-outlook-001",
        "message_id": "<mock-outlook-001@amazon.com>",
        "subject": "Your Amazon order #112-3456789-0123456 has been confirmed",
        "sender": "order-update@amazon.com",
        "recipient": "user@company.com",
        "received_at": _d(2),
        "body": (
            "Hello,\n\n"
            "Thank you for your purchase! Your order has been placed successfully.\n\n"
            "Order #: 112-3456789-0123456\n"
            "Items: Sony WH-1000XM5 Headphones (1x) - $349.99\n"
            "Estimated delivery: 2-3 business days\n"
            "Shipping address: 123 Main St, San Francisco, CA\n\n"
            "Track your order at amazon.com/orders.\n\n"
            "Thank you for shopping with Amazon!\n"
            "Amazon Customer Service"
        ),
    },

    # ---- 2. Pure financial: Credit card statement ----
    {
        "id": "mock-outlook-002",
        "message_id": "<mock-outlook-002@hdfc.com>",
        "subject": "Your HDFC Credit Card Statement for January 2026 is ready",
        "sender": "statements@hdfcbank.com",
        "recipient": "user@company.com",
        "received_at": _d(5),
        "body": (
            "Dear Customer,\n\n"
            "Your credit card statement for January 2026 is now available.\n\n"
            "Card Number: XXXX-XXXX-XXXX-4521\n"
            "Statement Period: 01 Jan 2026 - 31 Jan 2026\n"
            "Total Due: $2,847.33\n"
            "Minimum Payment: $85.00\n"
            "Due Date: 20 February 2026\n\n"
            "To view your detailed statement, please login to your HDFC NetBanking account.\n\n"
            "HDFC Bank Limited"
        ),
    },

    # ---- 3. Pure personal: Friend catching up ----
    {
        "id": "mock-outlook-003",
        "message_id": "<mock-outlook-003@gmail.com>",
        "subject": "Hey! Long time no see – catching up this weekend?",
        "sender": "sarah.miller@gmail.com",
        "recipient": "user@company.com",
        "received_at": _d(8),
        "body": (
            "Hey!\n\n"
            "It's been ages since we last caught up. How are you doing?\n\n"
            "A few of us are planning a small get-together at Jake's place this Saturday evening. "
            "Would love to have you join us! It's just a casual dinner, nothing fancy.\n\n"
            "Let me know if you're free. Hope to see you there!\n\n"
            "Cheers,\nSarah"
        ),
    },

    # ---- 4. Dual ecomm + financial: PayPal payment for online purchase ----
    {
        "id": "mock-outlook-004",
        "message_id": "<mock-outlook-004@paypal.com>",
        "subject": "You sent a payment of $129.99 to Nike Official Store",
        "sender": "service@paypal.com",
        "recipient": "user@company.com",
        "received_at": _d(10),
        "body": (
            "Hi,\n\n"
            "You successfully sent a payment.\n\n"
            "Amount: $129.99 USD\n"
            "To: Nike Official Store\n"
            "Transaction ID: 7TH84KQWZ8B\n"
            "Date: February 21, 2026\n\n"
            "Item purchased: Nike Air Max 270 – Running Shoes (Size 10)\n"
            "Order reference: NIKE-ORD-20260221\n\n"
            "The payment will be deducted from your linked bank account ending in 4872.\n\n"
            "If you didn't authorise this payment, please contact PayPal support immediately.\n\n"
            "PayPal, Inc."
        ),
    },

    # ---- 5. CRITICAL – DSAR (Data Subject Access Request) ----
    {
        "id": "mock-outlook-005",
        "message_id": "<mock-outlook-005@external.com>",
        "subject": "Data Subject Access Request under GDPR Article 15",
        "sender": "john.doe@personalemail.com",
        "recipient": "privacy@company.com",
        "received_at": _d(12),
        "body": (
            "Dear Data Protection Officer,\n\n"
            "I am writing to exercise my right of access under Article 15 of the General Data "
            "Protection Regulation (GDPR).\n\n"
            "I request a copy of all personal data you hold about me, including:\n"
            "1. Categories of data processed\n"
            "2. Purposes of processing\n"
            "3. Third parties with whom data has been shared\n"
            "4. Retention periods\n\n"
            "My full name is John Doe, and I can be contacted at this email address "
            "or at +1-555-0192.\n\n"
            "Under GDPR, you are required to respond within 30 days of receiving this request.\n\n"
            "Kind regards,\nJohn Doe"
        ),
    },

    # ---- 6. Ecomm: Shopify order from small store ----
    {
        "id": "mock-outlook-006",
        "message_id": "<mock-outlook-006@shopify.com>",
        "subject": "Order confirmed – TechGadgets Store #SG-8821",
        "sender": "noreply@techgadgets-store.myshopify.com",
        "recipient": "user@company.com",
        "received_at": _d(15),
        "body": (
            "Hi there,\n\n"
            "We've received your order and it's being processed.\n\n"
            "Order #SG-8821\n"
            "- Mechanical Keyboard (RGB, TKL) x1 – $89.00\n"
            "- USB-C Hub 7-in-1 x2 – $34.00 each\n"
            "Subtotal: $157.00\n"
            "Shipping: $5.99 (Standard, 5-7 days)\n"
            "Total: $162.99\n\n"
            "We'll send you a shipping notification once your order is on its way.\n\n"
            "TechGadgets Store | support@techgadgets.com"
        ),
    },

    # ---- 7. Financial: Wire transfer alert ----
    {
        "id": "mock-outlook-007",
        "message_id": "<mock-outlook-007@wellsfargo.com>",
        "subject": "Wire transfer of $5,000.00 processed from your account",
        "sender": "alerts@wellsfargo.com",
        "recipient": "user@company.com",
        "received_at": _d(18),
        "body": (
            "Account Alert – Wire Transfer Processed\n\n"
            "Account: Checking ****7723\n"
            "Amount: $5,000.00\n"
            "To: Acme Corp LLC\n"
            "Reference: INV-2026-00892\n"
            "Date: February 21, 2026 at 09:14 AM PST\n\n"
            "If you did not authorise this transaction, please call us immediately at "
            "1-800-WELLS-GO or visit your nearest branch.\n\n"
            "Wells Fargo Bank, N.A."
        ),
    },

    # ---- 8. CRITICAL – Regulatory notice from DPA ----
    {
        "id": "mock-outlook-008",
        "message_id": "<mock-outlook-008@dpa.gov>",
        "subject": "Formal Notice – Data Protection Authority Investigation Ref. DPA-2026-0441",
        "sender": "enforcement@dataprotection.gov",
        "recipient": "legal@company.com",
        "received_at": _d(20),
        "body": (
            "Dear Data Controller,\n\n"
            "The Data Protection Authority (DPA) is writing to inform you that it has opened a "
            "formal investigation into your organisation's data processing practices following a "
            "complaint received on 14 January 2026.\n\n"
            "Reference Number: DPA-2026-0441\n"
            "Complainant: Anonymised under GDPR Article 57(1)(f)\n\n"
            "You are required to provide the following documents within 14 calendar days of this notice:\n"
            "1. Records of processing activities (Article 30 GDPR)\n"
            "2. Data retention and deletion policies\n"
            "3. Details of any third-party processors engaged\n\n"
            "Failure to respond within the specified timeframe may result in enforcement action, "
            "including administrative fines under GDPR Article 83.\n\n"
            "Yours sincerely,\n"
            "Office of the Data Protection Commissioner"
        ),
    },

    # ---- 9. Ecomm: Promotional newsletter (no reply needed) ----
    {
        "id": "mock-outlook-009",
        "message_id": "<mock-outlook-009@zara.com>",
        "subject": "20% off your next purchase – This weekend only!",
        "sender": "newsletter@zara.com",
        "recipient": "user@company.com",
        "received_at": _d(24),
        "body": (
            "Hi Shopper,\n\n"
            "Your exclusive weekend offer is here!\n\n"
            "Get 20% off your next purchase across all categories – women, men, kids, and home.\n\n"
            "Use code: WEEKEND20 at checkout.\n"
            "Valid: February 22-23, 2026 only.\n"
            "Minimum order: $50.\n\n"
            "Shop now at zara.com\n\n"
            "To unsubscribe from promotional emails, click here.\n\n"
            "ZARA – Fashion and Style"
        ),
    },

    # ---- 10. CRITICAL – Customer complaint ----
    {
        "id": "mock-outlook-010",
        "message_id": "<mock-outlook-010@customer.com>",
        "subject": "Formal Complaint – Unresolved order #98765, demanding full refund",
        "sender": "angry.customer@hotmail.com",
        "recipient": "support@company.com",
        "received_at": _d(26),
        "body": (
            "To Whom It May Concern,\n\n"
            "I am writing to formally lodge a complaint regarding order #98765 placed on "
            "January 10, 2026. It is now 6 weeks since I placed the order and I have "
            "received nothing – not the product, not a tracking number, and your customer "
            "service team has been completely unresponsive.\n\n"
            "I am demanding:\n"
            "1. A full refund of $215.00 within 5 business days.\n"
            "2. A written explanation for the delay.\n\n"
            "If I do not hear back within 5 business days, I will have no choice but to escalate "
            "this matter to my credit card provider and file a complaint with the relevant "
            "consumer protection authority.\n\n"
            "This is completely unacceptable and I expect immediate action.\n\n"
            "Michael Thompson"
        ),
    },
]

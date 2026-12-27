-- Apply to the finance and operator fixtures for UTC boundaries and nil fields.
UPDATE transactions SET paid_at='2026-01-02 00:00:00' WHERE merchant_order_id='order-2';
UPDATE transactions SET paid_at='2026-01-03 00:00:00' WHERE merchant_order_id='order-506';
UPDATE transactions SET status='cancelled',payment_intent_id=NULL,checkout_session_url=NULL,
    invoice_expires_at=NULL WHERE merchant_order_id='order-504';
UPDATE wallets SET available_balance=900000 WHERE tenant_id='00000000-0000-4000-8000-000000000001';

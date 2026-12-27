-- Apply to the finance and operator fixtures, once per clean arm.
UPDATE subscriptions SET status='active',next_billing_date=current_date, class_name='Renew & Learn' WHERE id= '00000000-0000-4000-8000-000000000090';
UPDATE transactions SET enrollment_id=id, status='refunded' WHERE merchant_order_id IN ('order-2','order-3','order-4');
INSERT INTO transaction_refunds(transaction_id,tenant_id,actor_id,reason,transfer_reference,status)
SELECT id,tenant_id,parent_id,'fixture',merchant_order_id,'pending' FROM transactions WHERE status='refunded';
DELETE FROM transactions WHERE merchant_order_id='order-5';
INSERT INTO transactions(id,merchant_order_id,tenant_id,parent_id,student_id,enrollment_id,
    subtotal_amount,gross_amount,platform_fee,net_amount,currency,status,billing_email,invoice_expires_at,voucher_id)
SELECT id,'order-5',tenant_id,parent_id,student_id,id,10000,10000,100,9900,'IDR','pending',billing_email,
    now()-interval '1 hour','00000000-0000-4000-8000-000000000060'
FROM (SELECT '00000000-0000-4000-8000-000000000005'::uuid AS id,tenant_id,parent_id,student_id,billing_email
    FROM transactions WHERE merchant_order_id='order-6') AS source;
UPDATE vouchers SET current_uses=1 WHERE code='SAVE';
UPDATE transactions SET status='pending',invoice_expires_at=now()-interval '1 hour',
    subscription_id='00000000-0000-4000-8000-000000000090',billing_period_start=current_date-30
    WHERE merchant_order_id='order-6';
UPDATE transactions SET private_payment_email_sent_at=NULL, private_payment_email_claimed_at=now()-interval '11 minutes'
    WHERE merchant_order_id='order-503';
UPDATE payment_reconciliations SET status='processing',last_attempt_at=now()-interval '6 minutes';
UPDATE subscription_lifecycle_reconciliations SET status='processing',last_attempt_at=now()-interval '6 minutes';
UPDATE transactions SET enrollment_id=id WHERE merchant_order_id='order-504';
INSERT INTO payment_reconciliations(transaction_id,enrollment_id,kind,status,attempt_count)
SELECT id,enrollment_id,'release','terminal_failed',2 FROM transactions WHERE merchant_order_id='order-7';

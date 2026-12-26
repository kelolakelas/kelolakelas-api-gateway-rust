INSERT INTO transactions(id,merchant_order_id,tenant_id,parent_id,student_id,enrollment_id,
 subtotal_amount,gross_amount,platform_fee,net_amount,currency,status,billing_email,
 payment_intent_id,checkout_session_url,created_at,updated_at,paid_at,invoice_expires_at,deleted_at)
SELECT ('00000000-0000-4000-8000-'||lpad(n::text,12,'0'))::uuid,
 CASE WHEN n=1 THEN '=a,"b"' ELSE 'order-'||n END,
 CASE WHEN n=506 THEN '00000000-0000-4000-8000-000000000002'::uuid ELSE '00000000-0000-4000-8000-000000000001'::uuid END,
 CASE WHEN n=1 THEN '00000000-0000-4000-8000-000000000011'::uuid ELSE '00000000-0000-4000-8000-000000000012'::uuid END,
 '00000000-0000-4000-8000-000000000021','00000000-0000-4000-8000-000000000022',
 10000,10000,100,9900,CASE WHEN n=1 THEN 'USD' ELSE 'IDR' END,
 CASE WHEN n IN (503,504) THEN 'pending' ELSE 'paid' END,'fixture@example.test',
 'intent-'||n,'https://fixture.invalid/'||n,
 timestamp '2026-01-01' + n*interval '1 second', timestamp '2026-01-01',
 CASE WHEN n NOT IN (503,504) THEN timestamp '2026-01-02 23:59:59.999999' END,
 CASE WHEN n=503 THEN timestamp '2099-01-01' WHEN n=504 THEN timestamp '2025-01-01' END,
 CASE WHEN n=505 THEN timestamp '2026-01-03' END
FROM generate_series(1,506) n;
INSERT INTO payment_reconciliations(transaction_id,enrollment_id,status,attempt_count)
VALUES ('00000000-0000-4000-8000-000000000001','00000000-0000-4000-8000-000000000022','pending',1);
INSERT INTO wallets(id,tenant_id,available_balance,pending_balance)
VALUES ('00000000-0000-4000-8000-000000000050','00000000-0000-4000-8000-000000000001',9007199254740993,12);
INSERT INTO ledger_entries(id,wallet_id,reference_id,reference_type,amount,entry_type,created_at)
SELECT ('00000000-0000-4000-8000-00000000005'||n)::uuid,'00000000-0000-4000-8000-000000000050',
('00000000-0000-4000-8000-00000000000'||n)::uuid,'transaction',n*100,'credit','2026-01-02'
FROM generate_series(1,2)n;

-- Load after finance/billing.sql.
INSERT INTO vouchers(id,tenant_id,code,discount_type,discount_value,created_at,updated_at,valid_until,max_uses)
VALUES ('00000000-0000-4000-8000-000000000060','00000000-0000-4000-8000-000000000001','SAVE','percentage',10,'2026-01-03','2026-01-03','2099-01-01',10),
 ('00000000-0000-4000-8000-000000000061','00000000-0000-4000-8000-000000000002','OTHER','fixed_amount',100,'2026-01-03','2026-01-03',NULL,NULL);
INSERT INTO bank_accounts(id,tenant_id,bank_code,account_number,account_name,is_primary,created_at)
VALUES ('00000000-0000-4000-8000-000000000070','00000000-0000-4000-8000-000000000001','TEST','1234567890','A',true,'2026-01-03'),
 ('00000000-0000-4000-8000-000000000071','00000000-0000-4000-8000-000000000001','TEST','1234','B',false,'2026-01-02');
INSERT INTO withdrawals(id,tenant_id,bank_account_id,amount,admin_fee,net_amount,status,requested_at,
 bank_code_snapshot,account_number_snapshot,account_name_snapshot,decided_at,decided_by,transfer_reference)
VALUES ('00000000-0000-4000-8000-000000000080','00000000-0000-4000-8000-000000000001',
 '00000000-0000-4000-8000-000000000070',10000,200,9800,'requested','2026-01-03','TEST','9876543210','A',NULL,NULL,NULL),
 ('00000000-0000-4000-8000-000000000081','00000000-0000-4000-8000-000000000001',
 '00000000-0000-4000-8000-000000000070',10000,200,9800,'paid','2026-01-01','TEST','1234567890','A',
 '2026-01-02','00000000-0000-4000-8000-000000000010','fixture-payment');
INSERT INTO subscriptions(id,enrollment_id,tenant_id,parent_id,student_id,billing_cycle,next_billing_date,billing_email,parent_name,class_name)
VALUES ('00000000-0000-4000-8000-000000000090','00000000-0000-4000-8000-000000000022',
 '00000000-0000-4000-8000-000000000001','00000000-0000-4000-8000-000000000011','00000000-0000-4000-8000-000000000021',
 'monthly','2099-01-01','fixture@example.test','Parent','Test');
INSERT INTO subscription_lifecycle_reconciliations(subscription_id,enrollment_id,desired_action,status,updated_at)
VALUES ('00000000-0000-4000-8000-000000000090','00000000-0000-4000-8000-000000000022','resume','pending','2026-01-04');
UPDATE transactions SET private_schedule_request=true,private_payment_email_sent_at='2026-01-03',enrollment_id=id WHERE id='00000000-0000-4000-8000-000000000503';

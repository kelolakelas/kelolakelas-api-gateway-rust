-- Load after finance/billing.sql in a fresh fixture.
INSERT INTO vouchers(id,tenant_id,code,discount_type,discount_value,max_uses,valid_until)
VALUES ('00000000-0000-4000-8000-000000000060','00000000-0000-4000-8000-000000000001','SAVE','percentage',12.50,1,'2099-01-01');

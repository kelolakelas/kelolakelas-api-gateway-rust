-- Load after finance/identity.sql.
INSERT INTO permissions(name) VALUES ('voucher:read'),('billing:withdraw');
INSERT INTO role_permissions(role_id,permission_id)
SELECT '00000000-0000-4000-8000-000000000020',id FROM permissions WHERE name IN ('voucher:read','billing:withdraw');
INSERT INTO platform_admin_assignments(user_id,factor_secret,factor_version)
VALUES ('00000000-0000-4000-8000-000000000010',decode('abcd','hex'),2);
UPDATE tenants SET latitude=0,longitude=0,address_formatted='Fixture A' WHERE name='A';
UPDATE tenants SET status='inactive' WHERE name='B';
INSERT INTO tenants(id,name,deleted_at) VALUES ('00000000-0000-4000-8000-000000000003','Deleted',now());
INSERT INTO roles(id,tenant_id,name) VALUES ('00000000-0000-4000-8000-000000000023','00000000-0000-4000-8000-000000000001','local');
INSERT INTO role_permissions(role_id,permission_id)
VALUES ('00000000-0000-4000-8000-000000000023','00000000-0000-4000-8000-000000000030');
INSERT INTO configuration_versions(application,environment,config_key,version,value,created_by)
SELECT application,environment,config_key,n,
 CASE WHEN application='academic' THEN 'false'::jsonb ELSE '"percent_bps=125,fixed_fee=300"'::jsonb END,
 '00000000-0000-4000-8000-000000000010'
FROM configuration_heads CROSS JOIN generate_series(1,2) n
WHERE config_key IN ('PLATFORM_FEE_POLICY','PUBLIC_CATALOG_OPEN');

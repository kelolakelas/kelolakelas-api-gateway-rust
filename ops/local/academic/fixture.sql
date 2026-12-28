-- Identity only. Load on top of the default role and permission seed.
INSERT INTO users(id,email,password_hash,first_name,last_name,is_parent) VALUES
('00000000-0000-4000-8000-000000000010','creator@example.test','unused','Fixture','Owner',false),
('00000000-0000-4000-8000-000000000011','parent@example.test','unused','Fixture','Parent',true),
('00000000-0000-4000-8000-000000000012','teacher@example.test','unused','Fixture','Teacher',false);
INSERT INTO tenants(id,name) VALUES ('00000000-0000-4000-8000-000000000001','Fixture');
INSERT INTO tenant_members(id,tenant_id,user_id,role_id)
SELECT '00000000-0000-4000-8000-000000000041','00000000-0000-4000-8000-000000000001','00000000-0000-4000-8000-000000000010',id FROM roles WHERE name='Creator' AND tenant_id IS NULL;
INSERT INTO tenant_members(id,tenant_id,user_id,role_id)
SELECT '00000000-0000-4000-8000-000000000042','00000000-0000-4000-8000-000000000001','00000000-0000-4000-8000-000000000012',id FROM roles WHERE name='Teacher' AND tenant_id IS NULL;

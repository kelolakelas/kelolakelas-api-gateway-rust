INSERT INTO users(id,email,password_hash,first_name,last_name) VALUES
('00000000-0000-4000-8000-000000000010','fixture@example.test','unused','Fixture','Member'),
('00000000-0000-4000-8000-000000000011','target@example.test','unused','Target','User'),
('00000000-0000-4000-8000-000000000012','stale@example.test','unused','Stale','User');
INSERT INTO tenants(id,name) VALUES
('00000000-0000-4000-8000-000000000001','Fixture A'),
('00000000-0000-4000-8000-000000000002','Fixture B');
INSERT INTO roles(id,name) VALUES ('00000000-0000-4000-8000-000000000020','fixture');
INSERT INTO role_permissions(role_id,permission_id)
SELECT '00000000-0000-4000-8000-000000000020',id FROM permissions
WHERE name IN ('billing:read','billing:withdraw','billing:refund','voucher:create','voucher:read','voucher:update','voucher:delete');
INSERT INTO tenant_members(id,tenant_id,user_id,role_id)
SELECT ('00000000-0000-4000-8000-00000000004'||n)::uuid, ('00000000-0000-4000-8000-00000000000'||n)::uuid,
'00000000-0000-4000-8000-000000000010','00000000-0000-4000-8000-000000000020' FROM generate_series(1,2)n;
INSERT INTO tenant_members(tenant_id,user_id,role_id,deleted_at)
SELECT '00000000-0000-4000-8000-000000000001','00000000-0000-4000-8000-000000000012',id,now() FROM roles WHERE name='Teacher';
INSERT INTO creator_requests(id,tenant_id,requester_user_id,target_email,target_user_id,reason)
SELECT ('00000000-0000-4000-8000-00000000007'||n)::uuid,'00000000-0000-4000-8000-000000000001',
'00000000-0000-4000-8000-000000000010',requests.email,users.id,'fixture'
FROM (VALUES (1,'target@example.test',11),(2,'stale@example.test',12),(3,'new@example.test',NULL),(4,'reject@example.test',NULL)) AS requests(n,email,target)
LEFT JOIN users ON users.id::text='00000000-0000-4000-8000-0000000000'||target;

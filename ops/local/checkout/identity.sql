-- Load after finance/identity.sql in a fresh fixture.
UPDATE users SET email='Fixture@example.test' WHERE id='00000000-0000-4000-8000-000000000010';
UPDATE roles SET name='Teacher' WHERE id='00000000-0000-4000-8000-000000000020';
INSERT INTO tenants(id,name) VALUES ('00000000-0000-4000-8000-000000000003','C');
INSERT INTO tenant_invitations(tenant_id,role_id,email,token,expires_at)
VALUES ('00000000-0000-4000-8000-000000000003','00000000-0000-4000-8000-000000000020',
'fixture@example.test','invitation-fixture','2099-01-01');
INSERT INTO platform_admin_assignments(user_id,enrollment_allowed)
VALUES ('00000000-0000-4000-8000-000000000010',true);

-- Apply after finance/identity.sql.
INSERT INTO users(id,email,password_hash,first_name,last_name,is_parent)
VALUES ('00000000-0000-4000-8000-000000000011','parent@example.test','unused','Fixture','Parent',true);

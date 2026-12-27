INSERT INTO categories(id,tenant_id,name)
VALUES ('00000000-0000-4000-8000-000000000050','00000000-0000-4000-8000-000000000001','Fixture');
INSERT INTO classes(id,tenant_id,category_id,name,type,price)
VALUES ('00000000-0000-4000-8000-000000000051','00000000-0000-4000-8000-000000000001',
        '00000000-0000-4000-8000-000000000050','Math','private',10000);
INSERT INTO students(id,parent_id,first_name,last_name)
VALUES ('00000000-0000-4000-8000-000000000052','00000000-0000-4000-8000-000000000011','Test','Student');
INSERT INTO private_schedule_requests(id,tenant_id,class_id,student_id,parent_id,parent_email,billing_cycle,slots,chat_version)
VALUES ('00000000-0000-4000-8000-000000000053','00000000-0000-4000-8000-000000000001',
        '00000000-0000-4000-8000-000000000051','00000000-0000-4000-8000-000000000052',
        '00000000-0000-4000-8000-000000000011','parent@example.test','monthly',
        '[{"day_of_week":1,"start_time":"08:00","end_time":"09:00"}]',1);
INSERT INTO private_request_chat_events(id,request_id,version,kind,tenant_id,parent_id,student_id,class_id,
        actor_user_id,actor_kind,transition_user_id,class_name,student_first_name,slots)
SELECT '00000000-0000-4000-8000-000000000054',id,chat_version,'created',tenant_id,parent_id,student_id,class_id,
       parent_id,'parent',parent_id,'Math','Test',slots FROM private_schedule_requests
WHERE id='00000000-0000-4000-8000-000000000053';

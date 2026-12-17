-- Run once as the Aurora master user after the first deploy (psql via a bastion or Session Manager).
-- Gives the application its own login with INSERT and SELECT only on the audit table, so the audit log
-- is append only in the database, not just in the code. Then point SAI_DB_USER / SAI_DB_PASSWORD at
-- this role (store its password in Secrets Manager and update local.db_secrets in main.tf).

CREATE ROLE specialty_app LOGIN PASSWORD :'app_password';
GRANT CONNECT ON DATABASE specialty_ai TO specialty_app;
GRANT USAGE, CREATE ON SCHEMA public TO specialty_app;        -- LangGraph creates and migrates its tables

-- LangGraph checkpoint tables: full read and write.
GRANT SELECT, INSERT, UPDATE, DELETE ON checkpoints, checkpoint_blobs, checkpoint_writes, checkpoint_migrations
    TO specialty_app;

-- Audit: append only. No UPDATE, no DELETE, no TRUNCATE.
GRANT SELECT, INSERT ON audit TO specialty_app;
GRANT USAGE ON SEQUENCE audit_id_seq TO specialty_app;
REVOKE UPDATE, DELETE, TRUNCATE ON audit FROM specialty_app;

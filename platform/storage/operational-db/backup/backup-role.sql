-- Read-only role for the backup job. The password arrives as the psql variable pw (scripts/lab/ops_db_backup_access.sh); it is never in this file.
SELECT 'CREATE ROLE backup_reader LOGIN CONNECTION LIMIT 3' WHERE NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'backup_reader') \gexec
ALTER ROLE backup_reader PASSWORD :'pw' NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS;
GRANT pg_read_all_data TO backup_reader;

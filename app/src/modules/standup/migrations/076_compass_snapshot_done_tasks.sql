ALTER TABLE compass_task_snapshots ADD COLUMN done_tasks JSONB NOT NULL DEFAULT '[]';
ALTER TABLE compass_comment_jobs ADD COLUMN allow_done BOOLEAN NOT NULL DEFAULT FALSE;
ALTER TABLE standups ADD COLUMN closure JSONB;

-- An edited closure can enqueue a new note after the previous one was delivered.
-- Keep historical jobs for auditing and preserve uniqueness for progress jobs.
ALTER TABLE compass_comment_jobs DROP CONSTRAINT compass_comment_jobs_standup_id_ticket_key_key;
CREATE UNIQUE INDEX compass_comment_jobs_progress_key
    ON compass_comment_jobs (standup_id, ticket_key) WHERE NOT allow_done;

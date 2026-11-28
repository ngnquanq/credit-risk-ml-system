-- Migration 007 added the unique index on automated_decision but left existing rows NULL, so applications
-- decided before it were not protected: a late re-score or timeout could add a second automated decision.
-- Flag the first decision-recorder row of every application that has no flagged row yet. Only the flag
-- changes; no row is inserted or deleted. Idempotent: a second run finds a flagged row and does nothing.
-- Recorder rows are identified as the recorder writes them (see 007): created_by = 'decision-recorder' with a
-- decision status. Human review rows (created_by is a user, event_id 'review:...') are never touched.
ALTER TABLE application_status_log ADD COLUMN IF NOT EXISTS automated_decision BOOLEAN;

UPDATE application_status_log AS l
   SET automated_decision = TRUE
 WHERE l.id IN (
         SELECT DISTINCT ON (r.sk_id_curr) r.id
           FROM application_status_log AS r
          WHERE r.created_by = 'decision-recorder'
            AND r.status IN ('approved', 'rejected', 'manual_review')
            AND r.automated_decision IS NOT TRUE
            AND NOT EXISTS (SELECT 1 FROM application_status_log AS f
                             WHERE f.sk_id_curr = r.sk_id_curr AND f.automated_decision)
          ORDER BY r.sk_id_curr, r.created_at, r.id
       );

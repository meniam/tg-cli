CREATE INDEX messages_sender_unmarked_idx ON messages(sender_id) WHERE sender_deleted=0;
DROP INDEX messages_chat_date_idx;
CREATE INDEX messages_chat_date_id_idx ON messages(chat_id, date, id);
CREATE INDEX messages_voice_candidates_idx ON messages(chat_id, id, media_type)
    WHERE deleted_at IS NULL AND out=0 AND media_type IN ('voice','video_note','video');

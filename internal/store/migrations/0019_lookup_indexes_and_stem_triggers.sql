DROP INDEX chats_username_idx;
CREATE INDEX chats_username_lower_idx ON chats(lower(username), id);
DROP INDEX people_username_idx;
CREATE INDEX people_username_lower_idx ON people(lower(username), id);
CREATE INDEX voice_queue_enqueued_idx ON voice_queue(enqueued_at);
DROP TRIGGER messages_stem_ai;
DROP TRIGGER messages_stem_au;
CREATE TRIGGER messages_stem_ai AFTER INSERT ON messages BEGIN
    UPDATE messages SET stem_text = tg_stem(new.search_text) WHERE rowid = new.rowid;
    INSERT INTO messages_stem_fts(rowid, stem_text) VALUES (new.rowid, (SELECT stem_text FROM messages WHERE rowid = new.rowid));
END;
CREATE TRIGGER messages_stem_au AFTER UPDATE OF search_text ON messages BEGIN
    INSERT INTO messages_stem_fts(messages_stem_fts, rowid, stem_text) VALUES ('delete', old.rowid, old.stem_text);
    UPDATE messages SET stem_text = tg_stem(new.search_text) WHERE rowid = new.rowid;
    INSERT INTO messages_stem_fts(rowid, stem_text) VALUES (new.rowid, (SELECT stem_text FROM messages WHERE rowid = new.rowid));
END;

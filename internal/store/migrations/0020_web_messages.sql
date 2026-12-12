CREATE INDEX messages_pinned_idx ON messages(chat_id, id)
    WHERE deleted_at IS NULL AND pinned=1;

CREATE INDEX messages_topic_idx ON messages(chat_id, topic_id, id)
    WHERE deleted_at IS NULL AND topic_id IS NOT NULL;

-- Only topic creation and rename actions contribute a title.
CREATE INDEX messages_topic_titles_idx ON messages(chat_id, topic_id, id, json_extract(raw,'$.action.title'))
    WHERE deleted_at IS NULL
      AND json_extract(raw,'$.action._') IN ('messageActionTopicEdit','messageActionTopicCreate')
      AND json_type(raw,'$.action.title')='text';

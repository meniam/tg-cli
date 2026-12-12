package store

import (
	"context"
	"fmt"
	"unicode/utf8"
)

// FragmentMessage is a message as the semantic indexer reads it: the fields the
// chunker needs plus the text that is embedded.
type FragmentMessage struct {
	ChatID int64
	ID     int64
	// Date is Unix seconds.
	Date int64
	// TopicID is the forum topic of the message, 0 when there is none.
	TopicID int64
	Text    string
	// ReplyTo is the id of the message answered in the same chat, 0 when none.
	ReplyTo int64
	// Chars is the length of Text in characters (runes), not bytes: the chunker
	// thresholds count characters, and Cyrillic takes two bytes each.
	Chars int
}

// FragmentCursor identifies the last message of a page within one chat.
// The zero value starts at the beginning.
type FragmentCursor struct {
	Date int64
	ID   int64
}

// FragmentChats returns visible chats containing messages eligible for indexing.
func (db *DB) FragmentChats(ctx context.Context, filter ChatFilter) ([]int64, error) {
	cond, args := filter.condition("m.chat_id", false)
	rows, err := db.read.QueryContext(ctx, `SELECT DISTINCT m.chat_id FROM messages m`+transcriptJoin+`
WHERE m.deleted_at IS NULL AND m.service IS NULL AND (m.text <> '' OR t.text IS NOT NULL)`+cond+` ORDER BY m.chat_id`, args...)
	if err != nil {
		return nil, fmt.Errorf("read fragment chats: %w", err)
	}
	defer rows.Close()
	var chats []int64
	for rows.Next() {
		var chatID int64
		if err := rows.Scan(&chatID); err != nil {
			return nil, fmt.Errorf("read fragment chats: %w", err)
		}
		chats = append(chats, chatID)
	}
	if err := rows.Err(); err != nil {
		return nil, fmt.Errorf("read fragment chats: %w", err)
	}
	return chats, nil
}

// MessagesForFragmentsChat reads one chronological page for a visible chat.
func (db *DB) MessagesForFragmentsChat(ctx context.Context, filter ChatFilter, chatID int64, after FragmentCursor, limit int) ([]FragmentMessage, FragmentCursor, error) {
	if limit <= 0 {
		return nil, FragmentCursor{}, fmt.Errorf("fragment page limit must be positive")
	}
	cond, filterArgs := filter.condition("m.chat_id", false)
	query := `SELECT m.chat_id, m.id, m.date, m.topic_id, m.text, COALESCE(t.text, ''), m.reply_to FROM messages m` + transcriptJoin + `
WHERE m.chat_id=? AND m.deleted_at IS NULL AND m.service IS NULL AND (m.text <> '' OR t.text IS NOT NULL)` + cond
	args := append([]any{chatID}, filterArgs...)
	if after.ID != 0 {
		query += ` AND (m.date,m.id)>(?,?)`
		args = append(args, after.Date, after.ID)
	}
	query += ` ORDER BY m.date,m.id LIMIT ?`
	args = append(args, limit)
	rows, err := db.read.QueryContext(ctx, query, args...)
	if err != nil {
		return nil, FragmentCursor{}, fmt.Errorf("read fragment page: %w", err)
	}
	defer rows.Close()
	var messages []FragmentMessage
	var next FragmentCursor
	for rows.Next() {
		m, err := scanFragmentMessage(rows)
		if err != nil {
			return nil, FragmentCursor{}, fmt.Errorf("read fragment page: %w", err)
		}
		messages = append(messages, m)
		next = FragmentCursor{Date: m.Date, ID: m.ID}
	}
	if err := rows.Err(); err != nil {
		return nil, FragmentCursor{}, fmt.Errorf("read fragment page: %w", err)
	}
	return messages, next, nil
}

func scanFragmentMessage(row interface{ Scan(...any) error }) (FragmentMessage, error) {
	var m FragmentMessage
	var topic, reply *int64
	var transcript string
	if err := row.Scan(&m.ChatID, &m.ID, &m.Date, &topic, &m.Text, &transcript, &reply); err != nil {
		return FragmentMessage{}, err
	}
	m.Text = composeMessageText(m.Text, transcript)
	if topic != nil {
		m.TopicID = *topic
	}
	if reply != nil {
		m.ReplyTo = *reply
	}
	m.Chars = utf8.RuneCountInString(m.Text)
	return m, nil
}

// MessagesForFragments returns the messages that go into the semantic index:
// not deleted, not service, with text. The text of a voice message or a round
// video is its caption plus its finished transcription (see transcriptJoin); a
// voice message without one has no text and is not returned. The access filter applies inside the
// query, so a closed chat never reaches the indexer. The order is (chat_id,
// date, id), the order the chunker needs. The scan walks
// messages_chat_date_id_idx in that order.
func (db *DB) MessagesForFragments(ctx context.Context, filter ChatFilter) ([]FragmentMessage, error) {
	cond, args := filter.condition("m.chat_id", false)
	rows, err := db.read.QueryContext(ctx, `SELECT m.chat_id, m.id, m.date, m.topic_id, m.text, COALESCE(t.text, ''), m.reply_to
FROM messages m`+transcriptJoin+`
WHERE m.deleted_at IS NULL AND m.service IS NULL AND (m.text <> '' OR t.text IS NOT NULL)`+cond+`
ORDER BY m.chat_id, m.date, m.id`, args...)
	if err != nil {
		return nil, fmt.Errorf("read messages for fragments: %w", err)
	}
	defer rows.Close()
	var out []FragmentMessage
	for rows.Next() {
		m, err := scanFragmentMessage(rows)
		if err != nil {
			return nil, fmt.Errorf("read messages for fragments: %w", err)
		}
		out = append(out, m)
	}
	if err := rows.Err(); err != nil {
		return nil, fmt.Errorf("read messages for fragments: %w", err)
	}
	return out, nil
}

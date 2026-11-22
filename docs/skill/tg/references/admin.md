# Account, dialogs, folders and stickers

Choose by task. Use `tg schema <group>` and the named `docs/cli/` page for arguments, flags and results.

- **Contacts.** Use `contact list` or `contact search` to find a person. Use `contact add` or `contact delete` to change the contact list. Changes need a visible target in `access.write`. See `docs/cli/users-and-contacts.md`.
- **Account.** Use `account sessions` for logged-in devices, `account blocked` for the block list, `account notify` for notification defaults and `account privacy get` for a privacy rule. `account set` and `account privacy set` need `access.profile`. `account privacy set` replaces the entire rule and requires `--yes` or `--dry-run`. Replacing hidden exceptions requires `--replace-hidden`. `account terminate` needs `access.sessions` and `--yes` or `--dry-run`. See `docs/cli/folders-and-account.md`.
- **Dialogs.** Use `chat archive` or `chat unarchive` to move a dialog, `chat pin` or `chat unpin` for its position, and `chat mute`, `chat unmute` or `chat notify` for notifications. These writes need `access.dialogs`. See `docs/cli/chats.md`.
- **Folders.** Use `folder list` to inspect folders, `folder invite-info` to inspect a shared-folder link, and `folder create`, `folder edit`, `folder order` or `folder delete` to manage folders. Folder writes need `access.dialogs`. Deletion requires `--yes` or `--dry-run`. See `docs/cli/folders-and-account.md`.
- **Invites and moderation.** Use `chat invite-info` to inspect a link without joining, `chat join` for an allowed target in `access.write`, and `chat create` for a new supergroup or channel with `access.create`. Use `chat requests` to read join requests. `chat set`, `chat approve` and `chat decline` need the chat in `access.admin`. See `docs/cli/chats.md`.
- **Stickers.** Use `sticker search` to find packs, `sticker installed` to list installed packs and `sticker set` to inspect a pack. Use `message send-sticker` to send a selected sticker to a visible chat in `access.write`. See `docs/cli/buttons-stickers-auto-delete.md`.

To browse Saved Messages by source or tag, use the [Saved Messages recipe](../recipes/saved-messages-search.md). See `docs/cli/saved.md` for details. `saved tag-rename` selects a tag by emoji and requires the owner's own chat ID in `access.write`.

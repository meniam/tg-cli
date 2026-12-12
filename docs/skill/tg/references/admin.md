# Account, dialogs, folders and stickers

Choose by task. Use `tg schema <group>` and the named `docs/cli/` page for arguments, flags and results.

- **Contacts.** Use `contact list` or `contact search` to find a person. Use `contact add` or `contact delete` to change the contact list. Changes need a visible target in `access.write`. See `docs/cli/users-and-contacts.md`.
- **Account.** Use `account sessions` for logged-in devices, `account blocked` for the block list, `account notify` for notification defaults and `account privacy get` for a privacy rule. `account set` and `account privacy set` need `access.profile`. `account privacy set` replaces the entire rule and requires `--yes` or `--dry-run`. Replacing hidden exceptions requires `--replace-hidden`. `account terminate` needs `access.sessions` and `--yes` or `--dry-run`. See `docs/cli/folders-and-account.md`.
- **Dialogs.** Use `chat archive` or `chat unarchive` to move a dialog, `chat pin` or `chat unpin` for its position, and `chat mute`, `chat unmute` or `chat notify` for notifications. These writes need `access.dialogs`. See `docs/cli/chats.md`.
- **Folders.** Use `folder list` to inspect folders, `folder invite-info` to inspect a shared-folder link, and `folder create`, `folder edit`, `folder order` or `folder delete` to manage folders. Folder writes need `access.dialogs`. Deletion requires `--yes` or `--dry-run`. See `docs/cli/folders-and-account.md`.
- **Invites and moderation.** Use `chat invite-info` to inspect a link without joining, `chat join` for an allowed target in `access.write`, and `chat create` for a new supergroup or channel with `access.create`. Use `chat requests` to read join requests. `chat set`, `chat approve` and `chat decline` need the chat in `access.admin`. See `docs/cli/chats.md`.
- **Stickers.** Use `sticker search` to find packs, `sticker installed` to list installed packs and `sticker set` to inspect a pack. Use `message send-sticker` to send a selected sticker to a visible chat in `access.write`. See `docs/cli/buttons-stickers-auto-delete.md`.

`chat archive|unarchive|pin|unpin|mute|unmute|notify` and the `folder` commands that create or change folders require `access.dialogs: true`. A mute can hide an important notification. `folder delete` and `account terminate` require `--yes` or `--dry-run`; terminating a session also requires `access.sessions: true`. `saved tag-rename <emoji> --title T` (or `--clear`) renames a Saved Messages tag; it requires the owner's own Telegram user id in `access.write`, and the tag is selected by its emoji. Only the owner changes access settings.

## Moderation, invites and blocking

- `chat kick|ban|unban|restrict|permissions|slow-mode` change a group, supergroup or channel. They need the chat in `access.admin`, have `--dry-run` (run it first), and are visible on the Telegram side. `unban` and `slow-mode` work in supergroups and channels; `slow-mode` takes 0, 10, 30, 60, 300, 900 or 3600 seconds.
- `user block` and `user unblock` change the account's block list (class `account_write`); run them only on an explicit request.
- `chat invite-info <link>` and `folder invite-info <link>` only read what an invite link leads to, without joining (class `read`).

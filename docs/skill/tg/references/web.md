# Local web viewer

Use `tg web` at the owner's request. It needs a running Daemon and a signed-in profile. The viewer displays saved chats, folders, messages and local search results. Chat details and the **Access** panel show the current settings and policy for inspection. Use the CLI for changes.

- With no address configured, the viewer tries ports 1313–1412 on `127.0.0.1`. Use `--listen IP:PORT` for a specific free port. A non-loopback address requires an explicit `--listen` flag and exposes the viewer over unencrypted HTTP. Keep it on loopback for local browsing.
- The command returns `url`, `listen` and `profile`. The URL contains an access token valid for the life of that viewer process. Treat the full URL as a credential and keep it out of chat, logs and shared artifacts. Stop the viewer with Ctrl+C when the session is over.
- `--open` opens the URL in the default browser. The viewer reads `web.listen` and `web.open` on launch. Its flags override its environment and stored settings.
- Thumbnails require the `downloads` directory next to `config.toml` to exist and be allowed by `access.downloads`. The viewer can show the conversation without thumbnails.

See `tg schema web` for flags and output fields and `docs/cli/web.md` for details.

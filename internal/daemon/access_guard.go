package daemon

import (
	"tg-cli/internal/access"
	"tg-cli/internal/fileroot"
	"tg-cli/internal/rpc"
)

func (d *daemon) lockAccess(check func(access.Policy) error) (release func(), err error) {
	policy := d.policy()
	d.accessMu.RLock()
	if d.accessSnapshot != nil {
		policy = *d.accessSnapshot
	}
	if d.legacyAccessPresent() || d.legacyConfigPresent() {
		policy = access.Denied()
	}
	if err := check(policy); err != nil {
		d.accessMu.RUnlock()
		return nil, err
	}
	return d.accessMu.RUnlock, nil
}

func readCheck(ids ...int64) func(access.Policy) error {
	return func(policy access.Policy) error {
		for _, id := range ids {
			if !policy.Allowed(id) {
				return rpc.ErrChatNotFound()
			}
		}
		return nil
	}
}

func writeCheck(id int64, readIDs ...int64) func(access.Policy) error {
	return func(policy access.Policy) error {
		if err := readCheck(id)(policy); err != nil {
			return err
		}
		if err := readCheck(readIDs...)(policy); err != nil {
			return err
		}
		if !policy.WriteAllowed(id) {
			return rpc.ErrWriteDisabled()
		}
		return nil
	}
}

func dialogsCheck() func(access.Policy) error {
	return func(policy access.Policy) error {
		if !policy.DialogsAllowed() {
			return rpc.NewError(rpc.CodeWriteDisabled, "dialog management requires access.dialogs")
		}
		return nil
	}
}

func sessionsCheck() func(access.Policy) error {
	return func(policy access.Policy) error {
		if !policy.SessionsAllowed() {
			return rpc.NewError(rpc.CodeWriteDisabled, "session termination requires access.sessions")
		}
		return nil
	}
}

func downloadCheck(chatID int64, dir string) func(access.Policy) error {
	return func(policy access.Policy) error {
		if err := readCheck(chatID)(policy); err != nil {
			return err
		}
		download, err := fileroot.OpenDownloadDir(policy.DownloadRoots(), dir)
		if err != nil {
			return rpc.NewError(rpc.CodeWriteDisabled, "downloads are disabled: ask the owner to set access.downloads")
		}
		_ = download.Close()
		return nil
	}
}

func profileCheck(ids ...int64) func(access.Policy) error {
	return func(policy access.Policy) error {
		if !policy.ProfileAllowed() {
			return &rpc.Error{Code: rpc.CodeWriteDisabled, Message: "profile changes require access.profile", Data: map[string]any{"list": "profile"}}
		}
		return readCheck(ids...)(policy)
	}
}
func createCheck(policy access.Policy) error {
	if !policy.CreateAllowed() {
		return &rpc.Error{Code: rpc.CodeWriteDisabled, Message: "creating chats requires access.create", Data: map[string]any{"list": "create"}}
	}
	return nil
}
func dialogReadCheck(ids ...int64) func(access.Policy) error {
	return func(policy access.Policy) error {
		if err := readCheck(ids...)(policy); err != nil {
			return err
		}
		return dialogsCheck()(policy)
	}
}

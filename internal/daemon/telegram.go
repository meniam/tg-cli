package daemon

import (
	"context"
	"log/slog"
	"time"

	"tg-cli/internal/chatref"
	"tg-cli/internal/netconf"
	"tg-cli/internal/rpc"
	"tg-cli/internal/throttle"
)

// Telegram is what the daemon needs from a Telegram client. It is declared
// here, by the consumer, so tests can replace the real client.
//
// Methods return *rpc.Error for failures the caller should see with a
// specific code (not authorized, flood wait, Telegram errors).
type Telegram interface {
	messageExtrasTelegram
	usersTelegram
	CacheJoinRequestUsers(context.Context, []rpc.JoinRequest) error
	AccountPrivacyGet(context.Context, string) (rpc.PrivacyRules, error)
	AccountPrivacySet(context.Context, rpc.PrivacySetParams, []chatref.Ref, []chatref.Ref, []chatref.Ref, []chatref.Ref) (rpc.PrivacyRules, error)
	ChatRequests(context.Context, chatref.Ref, rpc.JoinRequestsParams) (rpc.JoinRequestsResult, error)
	SetAccountField(context.Context, string, string, string, *chatref.Ref) (bool, error)
	SetChannelSetting(context.Context, chatref.Ref, string, string, *string, *string) (bool, error)
	HandleJoinRequest(context.Context, chatref.Ref, chatref.Ref, bool) error
	AccountEmojiStatuses(context.Context, bool) (rpc.EmojiStatusesResult, error)
	AccountProfile(context.Context) (rpc.AccountProfile, error)
	MessageReaders(context.Context, chatref.Ref, int) (rpc.MessageReadersResult, error)
	downloadTelegram
	ChatAdmin
	// Run connects and keeps the connection until ctx ends. It returns
	// ctx.Err() on a clean stop.
	Run(ctx context.Context) error
	SetEventSink(func(rpc.Event))
	// Ready is closed once the client is connected.
	Ready() <-chan struct{}
	// Self returns the logged-in account, or nil when there is none.
	Self(ctx context.Context) (*rpc.User, error)
	// Login runs the phone login. code and password are asked when Telegram
	// requires them and block until the user provides a value. code receives
	// where Telegram delivered the code and returns either the code or a
	// request to resend it another way; Login calls it again after a resend.
	Login(ctx context.Context, phone string, code func(ctx context.Context, prompt rpc.CodePrompt) (code string, resend bool, err error), password func(context.Context) (string, error)) error
	// LoginQR runs the QR login. show is called with every new token the user
	// has to scan (the token refreshes while it waits); password is called when
	// the account has two-factor authentication.
	LoginQR(ctx context.Context, show func(ctx context.Context, token rpc.QRToken) error, password func(context.Context) (string, error)) error
	// Chats returns up to limit dialogs, newest first. A chat type (user, bot,
	// group, supergroup, channel) keeps only the dialogs of that type.
	Chats(ctx context.Context, limit int, chatType string, after rpc.DialogOffset, allowed func(int64) bool) ([]rpc.Chat, *rpc.DialogOffset, error)
	Members(ctx context.Context, ref chatref.Ref, p rpc.MembersParams) (rpc.MembersResult, error)
	Topics(ctx context.Context, ref chatref.Ref, p rpc.TopicsParams) (rpc.TopicsResult, error)
	CommonChats(ctx context.Context, ref chatref.Ref, p rpc.CommonChatsParams) (rpc.CommonChatsResult, error)

	// The methods below only read. They return *rpc.Error with CodeNotFound
	// when the chat or message does not exist or is not visible.

	// Resolve finds a chat by a reference.
	Resolve(ctx context.Context, ref chatref.Ref) (rpc.Chat, error)
	// ChatInfo returns a chat with its description and size.
	ChatInfo(ctx context.Context, ref chatref.Ref) (rpc.ChatInfo, error)
	// InviteInfo shows an invite link without joining the chat.
	InviteInfo(ctx context.Context, ref chatref.Ref) (rpc.InviteInfo, error)
	// History reads a chat from the newest message to the oldest.
	History(ctx context.Context, ref chatref.Ref, q rpc.HistoryQuery) (rpc.MessagesResult, error)
	// HistoryPage fetches one raw page for background history sync.
	HistoryPage(ctx context.Context, ref chatref.Ref, offsetID int) (rpc.HistoryPage, error)
	FloodWaitRemaining() time.Duration
	// Message returns one message of a chat.
	Message(ctx context.Context, ref chatref.Ref, id int) (rpc.Message, error)
	// Pinned returns up to limit pinned messages of a chat.
	Pinned(ctx context.Context, ref chatref.Ref, limit int) (rpc.MessagesResult, error)
	// Writes are called only after the Daemon has checked the access policy.
	CheckTextLocal(p rpc.SendParams) error
	CheckText(ctx context.Context, p rpc.SendParams) (rpc.TextCheck, error)
	DraftGet(context.Context, chatref.Ref) (rpc.Draft, error)
	DraftList(context.Context) (rpc.DraftList, error)
	DraftSet(context.Context, chatref.Ref, rpc.DraftParams) (rpc.DraftWriteResult, error)
	ScheduledList(context.Context, chatref.Ref) (rpc.ScheduledResult, error)
	ScheduledDelete(context.Context, chatref.Ref, []int) (rpc.ScheduledResult, error)
	ScheduledSendNow(context.Context, chatref.Ref, []int) (rpc.ScheduledResult, error)
	Send(ctx context.Context, ref chatref.Ref, p rpc.SendParams) (rpc.SendResult, error)
	SendMedia(ctx context.Context, ref chatref.Ref, p rpc.SendMediaParams, files []rpc.MediaFile) (rpc.SendMediaResult, error)
	Edit(ctx context.Context, ref chatref.Ref, p rpc.EditParams) (rpc.SendResult, error)
	Delete(ctx context.Context, ref chatref.Ref, p rpc.DeleteParams) (rpc.DeleteResult, error)
	Forward(ctx context.Context, from, to chatref.Ref, p rpc.ForwardParams) (rpc.ForwardResult, error)
	React(ctx context.Context, ref chatref.Ref, p rpc.ReactParams) (rpc.ReactResult, error)
	Pin(ctx context.Context, ref chatref.Ref, p rpc.PinParams) (rpc.PinResult, error)
	Unpin(ctx context.Context, ref chatref.Ref, p rpc.UnpinParams) (rpc.PinResult, error)
	SendPoll(ctx context.Context, ref chatref.Ref, p rpc.PollParams) (rpc.SendResult, error)
	// Discovery methods read Telegram without changing account state.
	SearchMessages(ctx context.Context, ref chatref.Ref, p rpc.SearchMessagesParams) (rpc.MessagesResult, error)
	SearchPublic(ctx context.Context, p rpc.PublicSearchParams) (rpc.PublicSearchResult, error)
	MessageContext(ctx context.Context, ref chatref.Ref, p rpc.ContextParams) (rpc.MessagesResult, error)
	Comments(ctx context.Context, ref chatref.Ref, p rpc.CommentsParams) (rpc.MessagesResult, error)
	MessageLink(ctx context.Context, ref chatref.Ref, p rpc.LinkParams) (rpc.LinkResult, error)
	// MarkRead changes the read state and requires write access in the Daemon.
	Typing(ctx context.Context, ref chatref.Ref, p rpc.TypingParams) (rpc.TypingResult, error)
	MarkRead(ctx context.Context, ref chatref.Ref) (rpc.MarkReadResult, error)
	ownerStateTelegram
	SavedList(context.Context, rpc.SavedListParams) (rpc.SavedListResult, error)
	SavedMessages(context.Context, int64, *chatref.Ref, rpc.SavedMessagesParams, bool) (rpc.MessagesResult, error)
	SavedTags(context.Context, *chatref.Ref) (rpc.SavedTagsResult, error)
	RenameSavedTag(context.Context, rpc.SavedTagRenameParams) error
	WriteFolder(context.Context, rpc.FolderWriteParams, string) (rpc.FolderWriteResult, error)
	OrderFolders(context.Context, []int, bool) error
	FolderInviteInfo(context.Context, string) (rpc.FolderInviteResult, error)
	ChangeNotify(context.Context, chatref.Ref, rpc.NotifyParams) (rpc.NotifyResult, error)
	RefreshDialogStates(context.Context, []chatref.Ref) (rpc.ChatStatesResult, error)
	ArchiveDialogs(context.Context, []chatref.Ref, bool) error
	PinDialog(context.Context, chatref.Ref, bool) error
	TerminateSession(context.Context, int64) error
	unreadTelegram
}

// TelegramConfig is what a Telegram client needs to be created.
type TelegramConfig struct {
	Log *slog.Logger
	// ClientPreset is the selected official preset, empty for an own application.
	ClientPreset string
	Network      netconf.Settings
	AppID        int
	AppHash      string
	SessionPath  string
	// StatePath is the profile database used for update checkpoints.
	StatePath string
	// DeviceModel is the device name Telegram shows for this session.
	DeviceModel string
	// Throttle limits this account's Telegram requests when set.
	Throttle *throttle.Limiter
}

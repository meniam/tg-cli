package tgclient

import (
	"context"
	"errors"
	"strconv"

	"github.com/gotd/td/bin"
	"github.com/gotd/td/telegram"
	"github.com/gotd/td/tg"
	"github.com/gotd/td/tgerr"

	"tg-cli/internal/throttle"
)

type transferContextKey struct{}

func withTransfer(ctx context.Context) context.Context {
	return context.WithValue(ctx, transferContextKey{}, true)
}

func authorizationTransfer(limiter *throttle.Limiter) telegram.AuthTransferHandler {
	return func(ctx context.Context, _ *telegram.Client, fn func(context.Context) error) error {
		// gotd's import uses a pool without middleware. Reserve its account
		// token here; the nested export still takes its own general token.
		if err := limiter.WaitGate(ctx); err != nil {
			return throttleAdmissionError(err)
		}
		err := fn(withTransfer(ctx))
		if delay, ok := tgerr.AsFloodWait(err); ok {
			limiter.Pause(delay)
		}
		return err
	}
}

func throttleAdmissionError(err error) error {
	var flood *throttle.FloodWaitError
	if errors.As(err, &flood) {
		return tgerr.New(420, "FLOOD_WAIT_"+strconv.FormatInt(flood.RetryAfterSeconds, 10))
	}
	return err
}

// classifyRequest selects the destination bucket without retaining request data.
func classifyRequest(input bin.Encoder) (throttle.Class, string, int) {
	var peer tg.InputPeerClass
	weight := 1
	switch request := input.(type) {
	case *tg.UploadGetFileRequest, *tg.UploadGetCDNFileRequest, *tg.UploadSaveFilePartRequest, *tg.UploadSaveBigFilePartRequest, *tg.UploadGetFileHashesRequest:
		return throttle.File, "", 1
	case *tg.MessagesSendScheduledMessagesRequest:
		if request != nil {
			peer, weight = request.Peer, len(request.ID)
		}
	case *tg.MessagesSendMessageRequest:
		if request != nil {
			peer = request.Peer
		}
	case *tg.MessagesSendMediaRequest:
		if request != nil {
			peer = request.Peer
		}
	case *tg.MessagesSendInlineBotResultRequest:
		if request != nil {
			peer = request.Peer
		}
	case *tg.MessagesSendMultiMediaRequest:
		if request != nil {
			peer, weight = request.Peer, len(request.MultiMedia)
		}
	case *tg.MessagesForwardMessagesRequest:
		if request != nil {
			peer, weight = request.ToPeer, len(request.ID)
		}
	default:
		return throttle.General, "", 1
	}
	class, key := classifyPeer(peer)
	return class, key, max(1, weight)
}

func classifyPeer(peer tg.InputPeerClass) (throttle.Class, string) {
	switch p := peer.(type) {
	case *tg.InputPeerUser:
		if p != nil {
			return throttle.PrivateSend, "user:" + strconv.FormatInt(p.UserID, 10)
		}
	case *tg.InputPeerSelf:
		if p != nil {
			return throttle.PrivateSend, "self"
		}
	case *tg.InputPeerUserFromMessage:
		if p != nil {
			return throttle.PrivateSend, "user:" + strconv.FormatInt(p.UserID, 10)
		}
	case *tg.InputPeerChat:
		if p != nil {
			return throttle.GroupSend, "chat:" + strconv.FormatInt(p.ChatID, 10)
		}
	case *tg.InputPeerChannel:
		if p != nil {
			return throttle.GroupSend, "channel:" + strconv.FormatInt(p.ChannelID, 10)
		}
	case *tg.InputPeerChannelFromMessage:
		if p != nil {
			return throttle.GroupSend, "channel:" + strconv.FormatInt(p.ChannelID, 10)
		}
	}
	// Unknown and empty peers share the stricter group bucket.
	return throttle.GroupSend, "unknown"
}

func writeRequest(input bin.Encoder) bool {
	switch input.(type) {
	case *tg.FoldersEditPeerFoldersRequest, *tg.MessagesToggleDialogPinRequest, *tg.AccountUpdateNotifySettingsRequest, *tg.MessagesUpdateDialogFilterRequest, *tg.MessagesUpdateDialogFiltersOrderRequest, *tg.MessagesUpdateSavedReactionTagRequest, *tg.AccountResetAuthorizationRequest:
		return true
	case *tg.ChannelsJoinChannelRequest, *tg.MessagesImportChatInviteRequest,
		*tg.ChannelsLeaveChannelRequest, *tg.MessagesDeleteChatUserRequest,
		*tg.ChannelsCreateChannelRequest, *tg.ChannelsEditTitleRequest,
		*tg.MessagesEditChatTitleRequest, *tg.MessagesEditChatAboutRequest,
		*tg.ChannelsEditBannedRequest, *tg.MessagesEditChatDefaultBannedRightsRequest,
		*tg.ChannelsToggleSlowModeRequest,
		*tg.ChannelsToggleSignaturesRequest, *tg.ChannelsToggleAntiSpamRequest,
		*tg.ChannelsToggleForumRequest, *tg.ChannelsTogglePreHistoryHiddenRequest,
		*tg.ChannelsToggleJoinRequestRequest, *tg.ChannelsToggleJoinToSendRequest,
		*tg.MessagesHideChatJoinRequestRequest, *tg.AccountUpdateBirthdayRequest,
		*tg.AccountUpdatePersonalChannelRequest, *tg.AccountUpdateEmojiStatusRequest,
		*tg.AccountSetPrivacyRequest,
		*tg.ContactsAddContactRequest, *tg.ContactsDeleteContactsRequest,
		*tg.ContactsBlockRequest, *tg.ContactsUnblockRequest:
		return true
	case *tg.MessagesSaveDraftRequest, *tg.MessagesDeleteScheduledMessagesRequest, *tg.MessagesSendScheduledMessagesRequest, *tg.MessagesSetTypingRequest, *tg.MessagesSendMessageRequest, *tg.MessagesSendMediaRequest, *tg.MessagesSendMultiMediaRequest,
		*tg.MessagesForwardMessagesRequest,
		*tg.MessagesGetBotCallbackAnswerRequest, *tg.MessagesSendInlineBotResultRequest, *tg.MessagesSetHistoryTTLRequest,
		*tg.MessagesEditMessageRequest, *tg.MessagesDeleteMessagesRequest, *tg.ChannelsDeleteMessagesRequest,
		*tg.MessagesReadHistoryRequest, *tg.ChannelsReadHistoryRequest,
		*tg.MessagesSendReactionRequest,
		*tg.MessagesUpdatePinnedMessageRequest:
		return true
	}
	return false
}

func throttleMiddleware(limiter *throttle.Limiter) telegram.Middleware {
	return telegram.MiddlewareFunc(func(next tg.Invoker) telegram.InvokeFunc {
		return func(ctx context.Context, input bin.Encoder, output bin.Decoder) error {
			class, peer, weight := classifyRequest(input)
			_, isHistory := input.(*tg.MessagesGetHistoryRequest)
			_, resolvePhone := input.(*tg.ContactsResolvePhoneRequest)
			history := isHistory && historyPageFromContext(ctx)
			_, smallPart := input.(*tg.UploadSaveFilePartRequest)
			_, bigPart := input.(*tg.UploadSaveBigFilePartRequest)
			_, getFile := input.(*tg.UploadGetFileRequest)
			_, getCDN := input.(*tg.UploadGetCDNFileRequest)
			uploadPart := smallPart || bigPart || getFile || getCDN
			admissionCtx := ctx
			if history {
				admissionCtx = throttle.WithBackground(ctx)
			}
			invoke := func() error {
				var permit *throttle.Permit
				var err error
				if transfer, _ := ctx.Value(transferContextKey{}).(bool); transfer {
					err = limiter.WaitGate(admissionCtx)
				} else {
					permit, err = limiter.Acquire(admissionCtx, class, peer, weight, throttle.WaitFromContext(ctx))
				}
				if err != nil {
					return throttleAdmissionError(err)
				}
				defer permit.Release()
				err = next.Invoke(ctx, input, output)
				if delay, ok := tgerr.AsFloodWait(err); ok {
					if history {
						limiter.PauseBackground(delay)
					} else {
						limiter.Pause(delay)
					}
				}
				return err
			}
			if history {
				for {
					err := invoke()
					if _, flood := tgerr.AsFloodWait(err); !flood {
						return err
					}
					if err := ctx.Err(); err != nil {
						return err
					}
				}
			}
			err := invoke()
			delay, flood := tgerr.AsFloodWait(err)
			if !flood || class != throttle.General || uploadPart || resolvePhone || writeRequest(input) || limiter.FloodAutoWait() == 0 || delay > limiter.FloodAutoWait() {
				return err
			}
			return invoke()
		}
	})
}

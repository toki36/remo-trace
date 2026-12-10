package store

import "github.com/NxTEND-THE-HACK/2026-Team-05/backend/internal/domain"

// irSupersededMessage は、新しい send に置き換えられて送らなかった未送信の命令に
// 付ける理由。ActionLog は実行時の記録なので変えず、キューの命令だけに残す。
const irSupersededMessage = "superseded by newer command"

// hasNewerSend は、同じ controller に新しい send（状態を問わない）があるかを返す。
// 新しい指示に置き換えられた古い send は、もう配信しない。
// 呼び出し側は m.mu を保持していること。
func (m *Memory) hasNewerSend(item domain.IRCommand) bool {
	for _, other := range m.irCommands {
		if other.ID == item.ID || other.ControllerID != item.ControllerID {
			continue
		}
		if other.Type != domain.IRCommandSend {
			continue
		}
		// 置き換え済みの命令は「新しい指示」として数えない。数えると、置き換えた
		// 側まで連鎖して閉じてしまい、送る命令が無くなる。
		if other.Error == irSupersededMessage {
			continue
		}
		if other.CreatedAt.After(item.CreatedAt) ||
			(other.CreatedAt.Equal(item.CreatedAt) && other.ID > item.ID) {
			return true
		}
	}
	return false
}

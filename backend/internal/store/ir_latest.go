package store

import "github.com/NxTEND-THE-HACK/2026-Team-05/backend/internal/domain"

// irSupersededMessage は、新しい send に置き換えられて送らなかった未送信の命令に
// 付ける理由。ActionLog は実行時の記録なので変えず、キューの命令だけに残す。
const irSupersededMessage = "superseded by newer command"

// hasNewerPendingSend は、同じ controller に新しい未送信の send があるかを返す。
// 呼び出し側は m.mu を保持していること。
func (m *Memory) hasNewerPendingSend(item domain.IRCommand, controllerID string) bool {
	for _, other := range m.irCommands {
		if other.ID == item.ID || other.ControllerID != controllerID {
			continue
		}
		if other.Type != domain.IRCommandSend || other.Status != domain.IRCommandPending {
			continue
		}
		if other.CreatedAt.After(item.CreatedAt) ||
			(other.CreatedAt.Equal(item.CreatedAt) && other.ID > item.ID) {
			return true
		}
	}
	return false
}

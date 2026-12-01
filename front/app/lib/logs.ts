import type { ActionLog } from "~/types/backendApi";

/**
 * Older pages are appended after the current list. Logs that arrived through
 * SSE in the meantime can reappear in an older page, so IDs are deduplicated
 * with the already displayed list taking precedence.
 */
export function appendOlderLogs(
  currentLogs: ActionLog[],
  olderLogs: ActionLog[],
): ActionLog[] {
  const seen = new Set(currentLogs.map((log) => log.id));
  return [
    ...currentLogs,
    ...olderLogs.filter((log) => !seen.has(log.id)),
  ];
}

/** A full page means another older page may exist. */
export function hasMoreLogs(received: number, requested: number): boolean {
  return received >= requested;
}

export function mergeLogList(
  currentLogs: ActionLog[] | undefined,
  log: ActionLog,
  limit: number,
): ActionLog[] | undefined {
  if (!currentLogs) return undefined;

  return [
    log,
    ...currentLogs.filter((currentLog) => currentLog.id !== log.id),
  ].slice(0, limit);
}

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

/**
 * Reconciles a freshly fetched newest page with the currently displayed list.
 * When older pages are loaded, logs that fell out of the newest page (because
 * new logs arrived) stay between it and the older pages, so the displayed
 * range remains contiguous instead of losing its boundary entry.
 */
export function mergeLogSnapshot(
  currentLogs: ActionLog[],
  snapshotLogs: ActionLog[],
): ActionLog[] {
  if (snapshotLogs.length === 0) return currentLogs;
  if (currentLogs.length === 0) return snapshotLogs;
  const snapshotIds = new Set(snapshotLogs.map((log) => log.id));
  const boundaryIndex = currentLogs.findIndex(
    (log) => log.id === snapshotLogs[snapshotLogs.length - 1].id,
  );
  const tail =
    boundaryIndex >= 0 ? currentLogs.slice(boundaryIndex + 1) : currentLogs;
  return [...snapshotLogs, ...tail.filter((log) => !snapshotIds.has(log.id))];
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

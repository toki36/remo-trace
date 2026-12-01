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

export interface LogWindow {
  logs: ActionLog[];
  /** Set when the newest page no longer overlaps the displayed list. */
  resetOlder?: boolean;
}

/**
 * Decides how to combine the newest page with the displayed list.
 *
 * Before the user loads older pages the newest page alone is shown, so the
 * list keeps its original 200-entry window. Once older pages are loaded the
 * displayed range must stay contiguous: an overlapping newest page is merged
 * at its boundary. When the newest page has no ID in common with the displayed
 * list (for example after a long disconnect), the older pages are dropped and
 * the caller can load them again from the fresh newest page instead of leaving
 * a hole in the middle.
 */
export function mergeLogWindow(
  currentLogs: ActionLog[],
  snapshotLogs: ActionLog[],
  olderLoaded: boolean,
): LogWindow {
  if (snapshotLogs.length === 0) return { logs: currentLogs };
  if (!olderLoaded || currentLogs.length === 0) {
    return { logs: snapshotLogs };
  }
  const boundaryIndex = currentLogs.findIndex(
    (log) => log.id === snapshotLogs[snapshotLogs.length - 1].id,
  );
  if (boundaryIndex < 0) {
    return { logs: snapshotLogs, resetOlder: true };
  }
  return { logs: mergeLogSnapshot(currentLogs, snapshotLogs) };
}

/**
 * Applies an older page only when the displayed list still ends at the cursor
 * the request used. A response that raced with an SSE update or a reset is
 * returned as undefined so the caller can retry from the current tail instead
 * of leaving a hole.
 */
export function appendOlderPageIfCurrent(
  currentLogs: ActionLog[],
  requestedFrom: string,
  page: ActionLog[],
): ActionLog[] | undefined {
  if (currentLogs[currentLogs.length - 1]?.id !== requestedFrom) {
    return undefined;
  }
  return appendOlderLogs(currentLogs, page);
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

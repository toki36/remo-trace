/**
 * バックエンドAPIクライアント。
 */

import type {
  Action,
  ActionLog,
  Appliance,
  BackendSnapshot,
  Camera,
  ConfirmIRLearnRequest,
  CreateActionRequest,
  CreateApplianceRequest,
  CreateBindingRequest,
  ExecuteActionResponse,
  IRControllerHealth,
  IRLearningSession,
  Motion,
  MotionBinding,
  PreviewToken,
} from "~/types/backendApi";

import { getApiBaseUrl } from "~/lib/runtimeConfig";
import { redirectToLogin, UnauthorizedError } from "~/lib/auth";

interface ApiErrorBody {
  error?: string;
}

export interface SessionState {
  authenticated: boolean;
  authEnabled?: boolean;
}

export interface ApiHttpError extends Error {
  /** HTTP ステータス。文言に依存せず判定するために付ける。 */
  status: number;
}

export async function request<T>(path: string, init?: RequestInit): Promise<T> {
  const response = await fetch(`${getApiBaseUrl()}${path}`, {
    ...init,
    // セッション Cookie を backend へ送る。
    credentials: "include",
    headers: {
      Accept: "application/json",
      ...(init?.body ? { "Content-Type": "application/json" } : {}),
      ...init?.headers,
    },
  });

  if (!response.ok) {
    let message = `${response.status} ${response.statusText}`;
    try {
      const body = (await response.json()) as ApiErrorBody;
      if (body.error) message = body.error;
    } catch {
      // Keep the HTTP status when the response is not JSON.
    }
    if (response.status === 401) {
      if (path !== "/api/auth/login") redirectToLogin();
      throw new UnauthorizedError(message);
    }
    const error = new Error(message) as ApiHttpError;
    error.status = response.status;
    throw error;
  }

  if (response.status === 204) {
    return undefined as T;
  }

  return (await response.json()) as T;
}

export { getApiBaseUrl };

export async function getSnapshot(): Promise<BackendSnapshot> {
  const [cameras, motions, appliances, actions, bindings, logs] =
    await Promise.all([
      request<{ cameras: Camera[] }>("/api/cameras"),
      request<{ motions: Motion[] }>("/api/motions"),
      request<{ appliances: Appliance[] }>("/api/appliances"),
      request<{ actions: Action[] }>("/api/actions"),
      request<{ bindings: MotionBinding[] }>("/api/bindings"),
      request<{ logs: ActionLog[] }>("/api/logs?limit=20"),
    ]);

  return {
    cameras: cameras.cameras,
    motions: motions.motions,
    appliances: appliances.appliances,
    actions: actions.actions,
    bindings: bindings.bindings,
    logs: logs.logs,
  };
}

export function createAppliance(
  input: CreateApplianceRequest,
): Promise<Appliance> {
  return request<Appliance>("/api/appliances", {
    method: "POST",
    body: JSON.stringify(input),
  });
}

export function createAction(input: CreateActionRequest): Promise<Action> {
  return request<Action>("/api/actions", {
    method: "POST",
    body: JSON.stringify(input),
  });
}

export function deleteAction(actionId: string): Promise<void> {
  return request<void>(`/api/actions/${encodeURIComponent(actionId)}`, {
    method: "DELETE",
  });
}

export function updateMotionEnabled(
  motionId: string,
  isEnabled: boolean,
): Promise<Motion> {
  return request<Motion>(`/api/motions/${encodeURIComponent(motionId)}`, {
    method: "PATCH",
    body: JSON.stringify({ isEnabled }),
  });
}

export function saveBinding(
  input: CreateBindingRequest,
): Promise<MotionBinding> {
  return request<MotionBinding>("/api/bindings", {
    method: "POST",
    body: JSON.stringify(input),
  });
}

export function updateBinding(
  bindingId: string,
  isEnabled: boolean,
): Promise<MotionBinding> {
  return request<MotionBinding>(
    `/api/bindings/${encodeURIComponent(bindingId)}`,
    {
      method: "PATCH",
      body: JSON.stringify({ isEnabled }),
    },
  );
}

export function deleteBinding(bindingId: string): Promise<void> {
  return request<void>(`/api/bindings/${encodeURIComponent(bindingId)}`, {
    method: "DELETE",
  });
}

export interface GetLogsOptions {
  limit?: number;
  /** Return logs older than this log ID. */
  before?: string;
}

export async function getLogs(
  { limit, before }: GetLogsOptions = {},
  signal?: AbortSignal,
): Promise<ActionLog[]> {
  const params = new URLSearchParams();
  if (limit !== undefined) params.set("limit", String(limit));
  if (before) params.set("before", before);
  const query = params.toString();
  const data = await request<{ logs: ActionLog[] }>(
    `/api/logs${query ? `?${query}` : ""}`,
    { signal },
  );
  return data.logs;
}

export function executeAction(
  actionId: string,
): Promise<ExecuteActionResponse> {
  return request<ExecuteActionResponse>(`/api/actions/${actionId}/execute`, {
    method: "POST",
  });
}

export function getIRHealth(
  applianceId: string,
): Promise<IRControllerHealth> {
  return request<IRControllerHealth>(
    `/api/appliances/${encodeURIComponent(applianceId)}/ir/health`,
  );
}

export function startIRLearning(
  applianceId: string,
  timeoutSeconds?: number,
): Promise<IRLearningSession> {
  return request<IRLearningSession>(
    `/api/appliances/${encodeURIComponent(applianceId)}/ir/learn/start`,
    {
      method: "POST",
      body: JSON.stringify({ timeoutSeconds }),
    },
  );
}

export function getIRLearningStatus(
  applianceId: string,
): Promise<IRLearningSession> {
  return request<IRLearningSession>(
    `/api/appliances/${encodeURIComponent(applianceId)}/ir/learn/status`,
  );
}

export function confirmIRLearning(
  applianceId: string,
  input: ConfirmIRLearnRequest,
): Promise<Action> {
  return request<Action>(
    `/api/appliances/${encodeURIComponent(applianceId)}/ir/learn/confirm`,
    {
      method: "POST",
      body: JSON.stringify(input),
    },
  );
}

export function stopIRLearning(
  applianceId: string,
  sessionId: string,
): Promise<{ ok: boolean; state: string }> {
  return request<{ ok: boolean; state: string }>(
    `/api/appliances/${encodeURIComponent(applianceId)}/ir/learn/stop`,
    {
      method: "POST",
      body: JSON.stringify({ sessionId }),
    },
  );
}

export function testIR(applianceId: string): Promise<{ ok: boolean }> {
  return request<{ ok: boolean }>(
    `/api/appliances/${encodeURIComponent(applianceId)}/ir/test`,
    {
      method: "POST",
      body: JSON.stringify({}),
    },
  );
}

export function login(password: string): Promise<SessionState> {
  return request<SessionState>("/api/auth/login", {
    method: "POST",
    body: JSON.stringify({ password }),
  });
}

export function logout(): Promise<{ authenticated: boolean }> {
  return request<{ authenticated: boolean }>("/api/auth/logout", {
    method: "POST",
  });
}

export function getSession(): Promise<SessionState> {
  return request<SessionState>("/api/auth/me");
}

/**
 * ライブプレビューの短寿命トークンを取る。
 * トークンと認識サービスの URL はセッションがあるときだけ返る（無効時は 503）。
 */
export function createPreviewToken(): Promise<PreviewToken> {
  return request<PreviewToken>("/api/preview/token", { method: "POST" });
}

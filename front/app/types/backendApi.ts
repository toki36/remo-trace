/**
 * バックエンドAPI型定義。
 */

export interface Camera {
  id: string;
  name: string;
  streamUrl: string;
  location: string;
  isEnabled: boolean;
  createdAt: string;
}

export interface Motion {
  id: string;
  code: string;
  name: string;
  description: string;
  isEnabled: boolean;
}

export type ControlProvider = "TUYA" | "ESP32_IR";

export interface Appliance {
  id: string;
  name: string;
  category: string;
  controlProvider: ControlProvider;
  controllerId?: string;
  createdAt: string;
}

export interface IRSignal {
  protocol: string;
  bits?: number;
  code?: string;
  address?: string;
  command?: string;
  raw?: number[];
  carrierHz: number;
}

export interface TuyaActionParams {
  deviceId?: string;
  deviceIdEnv?: string;
  switchCode?: string;
  value?: boolean;
}

export interface IRActionParams {
  controllerId: string;
  signal: IRSignal;
  repeat: number;
}

export interface TuyaAction {
  id: string;
  applianceId: string;
  name: string;
  providerType: "TUYA";
  params: TuyaActionParams;
}

export interface IRAction {
  id: string;
  applianceId: string;
  name: string;
  providerType: "ESP32_IR";
  params: IRActionParams;
}

export type Action = TuyaAction | IRAction;

export function isTuyaAction(action: Action): action is TuyaAction {
  return action.providerType === "TUYA";
}

export function isIRAction(action: Action): action is IRAction {
  return action.providerType === "ESP32_IR";
}

export interface IRLearnCapture {
  captureId: string;
  isRepeat: boolean;
  signal: IRSignal;
}

export interface IRLearningSession {
  sessionId: string;
  applianceId: string;
  controllerId: string;
  state: "learning" | "captured" | string;
  expiresAt: string;
  capture?: IRLearnCapture;
}

export interface IRControllerHealth {
  ok: boolean;
  controllerId?: string;
  state: "idle" | "learning" | "sending" | "error" | "relay" | string;
  wifiConnected: boolean;
  rssi?: number;
  ip?: string;
  firmwareVersion?: string;
  message?: string;
  relayMode?: boolean;
}

export interface MotionBinding {
  id: string;
  cameraId?: string;
  motionId: string;
  actionId: string;
  isEnabled: boolean;
  createdAt: string;
}

export type ActionLogStatus = "SUCCESS" | "FAILED" | "COOLING_DOWN";

export interface ActionLog {
  id: string;
  eventId: string;
  cameraId: string;
  cameraName?: string;
  motionCode: string;
  motionName?: string;
  actionId?: string;
  actionName?: string;
  status: ActionLogStatus;
  errorMessage?: string;
  detectedAt: string;
}

export interface CreateApplianceRequest {
  name: string;
  category: string;
  controlProvider?: ControlProvider;
  controllerId?: string;
}

export interface CreateActionRequest {
  applianceId: string;
  name: string;
  providerType: "TUYA";
  params: TuyaActionParams;
}

export interface ConfirmIRLearnRequest {
  sessionId: string;
  captureId: string;
  name: string;
  repeat?: number;
}

export interface CreateBindingRequest {
  cameraId?: string;
  motionId: string;
  actionId: string;
}

export interface ExecuteActionResponse {
  success: boolean;
  queued?: boolean;
  message?: string;
}

export interface BackendSnapshot {
  cameras: Camera[];
  motions: Motion[];
  appliances: Appliance[];
  actions: Action[];
  bindings: MotionBinding[];
  logs: ActionLog[];
}

/** ライブプレビュー（/live）の視聴トークン。 */
export interface PreviewToken {
  token: string;
  /** 認識サービスの /preview WebSocket URL（ws:// または wss://）。 */
  url: string;
  expiresAt: string;
  ttlSeconds: number;
}

export interface PreviewLandmark {
  /** 画像の幅・高さに対する 0〜1 の正規化座標。 */
  x: number;
  y: number;
}

export interface PreviewHand {
  handedness: string;
  landmarks: PreviewLandmark[];
}

export interface PreviewMotion {
  code: string;
  confidence: number;
  detectedAt: string;
  /** 判定の元になったフレーム番号（古い骨格を重ねないための目印）。 */
  seq?: number;
}

/** 1 フレーム分の骨格と判定（画像の直前に届く）。 */
export interface PreviewMetaMessage {
  type: "meta";
  seq: number;
  capturedAt: string;
  width: number;
  height: number;
  motion: PreviewMotion | null;
  hands: PreviewHand[];
}

/** カメラ未接続など、映像以外の状態通知。 */
export interface PreviewStatusMessage {
  type: "status";
  state: "waiting" | "live" | string;
}

export type PreviewMessage = PreviewMetaMessage | PreviewStatusMessage;

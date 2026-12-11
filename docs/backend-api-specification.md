# バックエンドAPI仕様書

| 項目 | 内容 |
|---|---|
| 対象 | フロントエンド・Python認識サービス開発者 |
| APIバージョン | v0.2.0 |
| 最終更新日 | 2026-08-21 |
| 実装ブランチ | `codex/feature/esp32-ir-learning-backend` |
| OpenAPI | `backend/openapi.yaml` |

## 1. 概要

このバックエンドは、以下の3種類のAPIを提供する。

- `/api/*`: フロントエンドが家電、アクション、モーションとの紐付け、操作ログを管理するREST API（認証を有効にした場合はセッション Cookie）
- `/internal/*`: Python認識サービスからモーション認識結果を受け取り、有効なモーションを返す内部API（`X-API-Key`）
- `/api/relay/*`: 家の中継役が赤外線コマンドを取得・報告するAPI（`X-Relay-Token`）

ESP32赤外線連携の詳細は、利用者別の次の文書を正とする。

- フロント担当者: `docs/frontend-ir-api-specification.md`
- マイコン担当者: `docs/esp32-ir-http-contract.md`

現在の紐付けモデルは次のとおり。

```text
Motion（認識された動作）
  ↓ 1モーションにつき1アクション
Action（例: プラグAをオン）
  ↓
Appliance（例: スマートプラグA）
```

`camera_id` は認識元の確認と操作ログに使用する。紐付けには将来利用するための任意メタデータとして `cameraId` を保存できるが、現時点では家電アクションの選択条件には使用しない。同じモーションが異なる登録済みカメラから届いた場合も、同じアクションが実行される。

## 2. フロントエンド側で必要な型変更

`front/app/types/backendApi.ts` へ次の型変更が必要になる。

```ts
export type ActionProviderType = "TUYA" | "ESP32_IR";

export interface Appliance {
  id: string;
  name: string;
  category: string;
  controlProvider: ActionProviderType;
  controllerId?: string;
  createdAt: string;
}

export interface Motion {
  id: string;
  code: string;
  name: string;
  description: string;
  isEnabled: boolean;
}

export interface MotionBinding {
  id: string;
  cameraId?: string;
  motionId: string;
  actionId: string;
  isEnabled: boolean;
  createdAt: string;
}

export interface CreateBindingRequest {
  cameraId?: string;
  motionId: string;
  actionId: string;
}
```

変更点:

- `ActionProviderType` は `TUYA` と `ESP32_IR` に対応
- Manual Controlは `Appliance.controlProvider` でTuya UIと赤外線UIを分岐する
- `MotionBinding.cameraId` は将来利用のためoptionalで保持
- `CreateBindingRequest.cameraId` もoptional
- 現在のアクション検索では `cameraId` を使用しない
- モーションとアクションを直接紐付ける

## 3. 共通仕様

### 3.1 ベースURL

ローカル開発時:

```text
http://localhost:8080
```

ポートはバックエンドの `PORT` 環境変数で変更できる。

### 3.2 データ形式

- リクエスト・レスポンスはJSON
- POSTリクエストは `Content-Type: application/json` が必須
- POSTリクエストの最大サイズは1 MB
- 日時はRFC 3339形式
- IDはすべて文字列
- POSTリクエストに未定義フィールドがある場合は `400 Bad Request`

### 3.3 CORS

デフォルトでは次のOriginを許可する。

```text
http://localhost:5173
```

許可Originはバックエンドの `ALLOWED_ORIGINS` 環境変数でカンマ区切り指定できる。

### 3.4 認証

認証は環境変数で有効になる。ローカル開発では既定で無効（`ADMIN_PASSWORD` 未設定）。

| 対象 | 方式 | 送るもの | 認証が有効なときの失敗 |
|---|---|---|---|
| `/api/*`（`/api/auth/*`、`/api/healthz`、`/api/relay/*` を除く） | セッション Cookie | `remo_session`（`HttpOnly`、`SameSite=Lax`、HTTPS では `Secure`） | `401 login required` |
| `/internal/detections`、`/internal/motions` | 共有鍵。設定時だけ必須 | `X-API-Key: <INTERNAL_API_KEY>` | 欠落・不一致は `401 invalid API key` |
| `/api/relay/ir/commands/*` | 中継トークン | `X-Relay-Token: <RELAY_TOKEN>` | 未設定は `503`、不一致は `401 invalid relay token` |

- `ADMIN_PASSWORD` を設定すると画面ログインが必要になる。`POST /api/auth/login` にパスワードを送り、成功時に `Set-Cookie` でセッションを発行する。有効期間は `SESSION_TTL_HOURS`（既定12時間、1〜168）。
- ログインの失敗が同じクライアントで5分間に5回、または全体で50回に達すると、`429 Too Many Requests` と `Retry-After`（秒）を返す。
- `POST /api/auth/logout` は Cookie を消す。`GET /api/auth/me` は `authenticated` と `authEnabled` を返す。
- 画面セッションの対象（`/api/*` のうち `/api/auth/*`、`/api/healthz`、`/api/relay/*` を除く）は、`ADMIN_PASSWORD` が空ならログイン不要で誰でも呼べる。`/api/auth/login` と `/api/auth/me` は `authenticated: true`、`authEnabled: false` を返す。内部 API と中継 API は別の設定で制御し、画面セッションの有効・無効には左右されない。
- 内部 API（`/internal/detections`、`/internal/motions`）は、`INTERNAL_API_KEY` を設定したときだけ `X-API-Key` が必須になる。未設定なら鍵なしで受け付ける。
- `RELAY_TOKEN` が空の場合、中継 API は誤公開を避けるため常に `503` で無効になる。
- セッション Cookie はブラウザだけが使い、`X-API-Key` / `X-Relay-Token` は家側の認識・中継役だけが使う。秘密の値は文書・リポジトリに書かない。

### 3.5 エラーレスポンス

```json
{
  "error": "エラー内容"
}
```

主なHTTPステータス:

| Status | 意味 |
|---|---|
| `400` | JSON形式、必須項目、値が不正 |
| `404` | 指定された家電・アクションなどが存在しない |
| `409` | 一意制約に違反した |
| `413` | リクエストボディが1 MBを超えた |
| `415` | `Content-Type` が `application/json` ではない |
| `500` | バックエンド内部エラー |
| `502` | ESP32から不正応答または上流エラー |
| `503` | DBまたはESP32設定が利用できない |
| `504` | ESP32通信タイムアウト |

## 4. API一覧

| Method | Path | 用途 | 主な利用者 |
|---|---|---|---|
| `GET` | `/healthz` | ヘルスチェック | 全コンポーネント |
| `GET` | `/api/healthz` | 画面用ヘルスチェック（認証不要） | フロント |
| `POST` | `/api/auth/login` | 画面ログイン | フロント |
| `POST` | `/api/auth/logout` | ログアウト | フロント |
| `GET` | `/api/auth/me` | ログイン状態 | フロント |
| `POST` | `/internal/detections` | モーション認識結果の受信 | Python |
| `POST` | `/api/relay/ir/commands/claim` | 赤外線コマンドの取得（中継役） | home-relay |
| `POST` | `/api/relay/ir/commands/:id/start` | 送信開始の通知（中継役） | home-relay |
| `POST` | `/api/relay/ir/commands/:id/result` | 実行結果の報告（中継役） | home-relay |
| `GET` | `/api/cameras` | カメラ一覧 | フロント |
| `GET` | `/internal/motions` | 認識用のモーション有効設定 | Python |
| `GET` | `/api/motions` | モーション一覧 | フロント |
| `PATCH` | `/api/motions/:id` | モーションの判定オン・オフ | フロント |
| `GET` | `/api/appliances` | 家電一覧 | フロント |
| `POST` | `/api/appliances` | 家電作成 | フロント |
| `GET` | `/api/appliances/:id/state` | 家電状態取得 | フロント |
| `GET` | `/api/actions` | 家電アクション一覧 | フロント |
| `POST` | `/api/actions` | 家電アクション作成 | フロント |
| `DELETE` | `/api/actions/:id` | 登録済み家電アクション削除 | フロント |
| `POST` | `/api/actions/:id/execute` | 家電アクション手動実行 | フロント |
| `GET` | `/api/appliances/:id/ir/health` | 赤外線コントローラー状態 | フロント |
| `POST` | `/api/appliances/:id/ir/learn/start` | 赤外線one-shot学習開始 | フロント |
| `GET` | `/api/appliances/:id/ir/learn/status` | 学習状態・受信結果 | フロント |
| `POST` | `/api/appliances/:id/ir/learn/confirm` | 受信結果をActionとして保存 | フロント |
| `POST` | `/api/appliances/:id/ir/learn/stop` | 学習中止 | フロント |
| `POST` | `/api/appliances/:id/ir/test` | 赤外線LEDテスト | フロント |
| `GET` | `/api/bindings` | モーション紐付け一覧 | フロント |
| `POST` | `/api/bindings` | モーション紐付け作成・更新 | フロント |
| `PATCH` | `/api/bindings/:id` | モーション紐付けの有効・無効切り替え | フロント |
| `DELETE` | `/api/bindings/:id` | モーション紐付け削除 | フロント |
| `GET` | `/api/logs` | 操作ログ一覧 | フロント |
| `GET` | `/api/logs/stream` | 操作ログのSSE通知 | フロント |
| `POST` | `/api/preview/token` | ライブ表示の視聴トークン発行（60秒） | フロント |

## 5. フロントエンド向けAPI

### 5.1 カメラ一覧取得

```http
GET /api/cameras
```

レスポンス `200 OK`:

```json
{
  "cameras": [
    {
      "id": "demo-camera-1",
      "name": "カメラ1",
      "streamUrl": "",
      "location": "デモエリア1",
      "isEnabled": true,
      "createdAt": "2026-08-05T03:00:00Z"
    }
  ]
}
```

現在、カメラの作成・編集・削除APIはない。

### 5.2 モーション一覧取得

```http
GET /api/motions
```

レスポンス `200 OK`（`isEnabled` は認識がそのモーションを判定するかどうか）:

```json
{
  "motions": [
    {
      "id": "motion-pose-right-hand-up",
      "code": "POSE_RIGHT_HAND_UP",
      "name": "右手上げ",
      "description": "右手首を右肩より上で0.45秒保持",
      "isEnabled": true
    },
    {
      "id": "motion-swipe-right",
      "code": "MOTION_SWIPE_RIGHT",
      "name": "右スワイプ",
      "description": "右手を右方向へスワイプ",
      "isEnabled": true
    },
    {
      "id": "motion-pose-left-hand-up",
      "code": "POSE_LEFT_HAND_UP",
      "name": "左手上げ",
      "description": "左手首を左肩より上で0.45秒保持",
      "isEnabled": true
    },
    {
      "id": "motion-swipe-left",
      "code": "MOTION_SWIPE_LEFT",
      "name": "左スワイプ",
      "description": "左手を左方向へスワイプ",
      "isEnabled": true
    },
    {
      "id": "motion-finger-snap",
      "code": "MOTION_FINGER_SNAP",
      "name": "指パッチン",
      "description": "右手を曲げた準備姿勢から人差し指を伸ばす",
      "isEnabled": true
    },
    {
      "id": "motion-thumbs-up-move-up",
      "code": "MOTION_THUMBS_UP_MOVE_UP",
      "name": "Goodから上",
      "description": "右手を親指上の状態にして上へ動かす",
      "isEnabled": true
    },
    {
      "id": "motion-thumbs-down-move-down",
      "code": "MOTION_THUMBS_DOWN_MOVE_DOWN",
      "name": "Badから下",
      "description": "右手を親指下の状態にして下へ動かす",
      "isEnabled": true
    },
    {
      "id": "motion-clap",
      "code": "MOTION_CLAP",
      "name": "拍手",
      "description": "左右の手を離した状態から近づけて叩く",
      "isEnabled": false
    },
    {
      "id": "motion-open-to-fist-down",
      "code": "MOTION_OPEN_TO_FIST_DOWN",
      "name": "パーからグーで下げる",
      "description": "右手をパーからグーにしながら下へ動かす",
      "isEnabled": false
    },
    {
      "id": "motion-hand-rotate-right",
      "code": "MOTION_HAND_ROTATE_RIGHT",
      "name": "右回し",
      "description": "右手の手のひらを基準から時計回りに30度以上回す",
      "isEnabled": false
    },
    {
      "id": "motion-hand-rotate-left",
      "code": "MOTION_HAND_ROTATE_LEFT",
      "name": "左回し",
      "description": "左手の手のひらを基準から反時計回りに30度以上回す",
      "isEnabled": false
    }
  ]
}
```

既定値は現在の本番挙動に合わせ、右手上げ・左手上げ・右スワイプ・左スワイプ・指パッチン・Goodから上・Badから下の7件が `true`、拍手・パーからグー・右回し・左回しの4件が `false`。

### 5.2.1 モーションの判定オン・オフ

```http
PATCH /api/motions/:id
```

ログインが必要。リクエスト本文:

```json
{
  "isEnabled": true
}
```

- `200`: 更新後のモーション（`isEnabled` を含む）
- `400`: 本文が不正、または `isEnabled` が無い
- `404`: 指定した id が無い

`isEnabled=false` にすると、認識（PC-A）はそのモーションを判定・送信せず、操作ログにも残らない。認識は起動時と30秒ごとに設定を取得するため、反映まで最大30秒ほどかかる。

### 5.2.2 認識用のモーション設定取得

```http
GET /internal/motions
```

`INTERNAL_API_KEY` を設定した場合は `X-API-Key` が必須。

レスポンス `200 OK`:

```json
{
  "motions": [
    { "code": "POSE_RIGHT_HAND_UP", "isEnabled": true },
    { "code": "MOTION_CLAP", "isEnabled": false }
  ]
}
```

recognition は `GO_API_KEY` を `X-API-Key` に設定して取得する。取得に失敗したときの扱いは、起動時と起動後の定期更新で異なる。

- **起動時の最初の取得に失敗**: 固定 allowlist（カタログ先頭7件。`recognition/src/gesture_recognition/gestures/catalog.py` の `NORMAL_STARTUP_MOTION_CODES`）で動き続ける。警告ログを出す。
- **起動後の定期更新に失敗**: 最後に取得できた設定を保持し、固定 allowlist には戻さない。警告ログを出す（`recognition/src/gesture_recognition/motion_settings.py` の `refresh_once`、`keeping the current motions`）。backend が一時的に落ちても、画面で無効にしたモーションは無効のまま。

### 5.3 家電一覧取得

```http
GET /api/appliances
```

レスポンス `200 OK`:

```json
{
  "appliances": [
    {
      "id": "appliance-plug-a",
      "name": "スマートプラグA",
      "category": "スマートプラグ",
      "controlProvider": "TUYA",
      "createdAt": "2026-08-05T03:00:00Z"
    }
  ]
}
```

### 5.4 家電作成

```http
POST /api/appliances
Content-Type: application/json
```

リクエスト:

```json
{
  "name": "リビング照明",
  "category": "照明",
  "controlProvider": "ESP32_IR"
}
```

レスポンス `201 Created`:

```json
{
  "id": "appliance-xxxxxxxx-xxxx-4xxx-xxxx-xxxxxxxxxxxx",
  "name": "リビング照明",
  "category": "照明",
  "controlProvider": "ESP32_IR",
  "controllerId": "main-ir",
  "createdAt": "2026-08-05T03:00:00Z"
}
```

`name` と `category` は必須。`controlProvider` は `TUYA | ESP32_IR` で、省略時は後方互換のため `TUYA`。`ESP32_IR` で `controllerId` を省略した場合はバックエンド既定値を使用する。

### 5.4.1 家電状態取得

現在の家電の状態を取得する。家電に紐づくアクションから制御先（Tuya のデバイスIDと電源DPコード）を解決して問い合わせる。

```http
GET /api/appliances/:id/state
```

`id` は家電ID（文字列）。OpenAPI では `/api/appliances/{id}/state`。IDが空または空白のみの場合は `400 Bad Request`（`{"error":"id is required"}`）、存在しないIDの場合は `404 Not Found`（`{"error":"resource not found"}`）。

レスポンス `200 OK`（Tuya で制御先が1件の例）:

```json
{
  "applianceId": "appliance-plug-a",
  "online": true,
  "value": true,
  "switchCode": "switch",
  "source": "tuya",
  "fetchedAt": "2026-12-01T06:00:00Z",
  "states": [
    { "switchCode": "switch", "online": true, "value": true, "source": "tuya" }
  ]
}
```

| フィールド | 型 | 内容 |
|---|---|---|
| `applianceId` | string | 家電ID |
| `online` | boolean | 制御先のオンライン状態。制御先が1件ならその値、0件または2件以上なら `false`（`ESP32_IR` はコントローラーの状態） |
| `value` | boolean \| null | 電源状態。不明・取得失敗時、制御先が2件以上のときは `null` |
| `switchCode` | string | 状態を取得した電源DPコード。制御先が0件または2件以上のときは空文字 |
| `source` | string | 状態の取得元。`tuya` / `dry-run` / `no-action` / `esp32-ir` / `error`。制御先が複数で取得元が異なるときは `mixed` |
| `error` | string | 取得に失敗した理由（任意）。失敗しても `200` で返る |
| `fetchedAt` | string | 取得時刻（RFC 3339） |
| `states` | array | 解決した制御先ごとの状態。空のときは省略 |

`states` の各要素:

| フィールド | 型 | 内容 |
|---|---|---|
| `switchCode` | string | 電源DPコード |
| `online` | boolean | オンライン状態 |
| `value` | boolean \| null | 電源状態。不明なときは `null` |
| `source` | string | `tuya` / `dry-run` / `error` |
| `error` | string | その制御先の取得に失敗した理由（任意） |

動作:

- 制御先が1件でも `states` は付く（省略しない）。その値をトップレベルの `online` / `value` / `switchCode` / `source` / `error` にも複製する（上の例）。
- 制御先の取得に失敗したときは、その要素の `source` が `error` になる。トップレベルへの複製は制御先が1件のときだけで、2件以上では複製しない（複数件は下の共通値または `mixed` の規則に従う）。
- 制御先が2件以上のときは、トップレベルの `online` は `false`、`value` は `null`、`switchCode` は空文字になり、個々の値は `states` を見る。`source` は全件同じならその値、異なれば `mixed`。
- `TUYA_DRY_RUN=true` のときは実機へ問い合わせず、`states` の `source` が `dry-run`、`value` は `null` になる。
- Tuya 側で失敗しても `200` を返し、`value` を `null`、`error` に理由を入れる（UI を止めないため）。
- 家電に紐づくアクションが無いときは `source` が `no-action`、`value` は `null`。
- `ESP32_IR` の家電はアクションから解決せず、赤外線コントローラーの状態を使う。`source` は `esp32-ir`、`online` はコントローラーが正常かつ Wi-Fi 接続中のとき `true`、`value` は `null` で `states` は付かない。

制御先が2件（`switch_1` と `switch_2`）の例:

```json
{
  "applianceId": "appliance-light",
  "online": false,
  "value": null,
  "switchCode": "",
  "source": "tuya",
  "fetchedAt": "2026-12-01T06:00:00Z",
  "states": [
    { "switchCode": "switch_1", "online": true, "value": true, "source": "tuya" },
    { "switchCode": "switch_2", "online": true, "value": false, "source": "tuya" }
  ]
}
```

`ESP32_IR` の家電の例:

```json
{
  "applianceId": "appliance-ir-light",
  "online": true,
  "value": null,
  "switchCode": "",
  "source": "esp32-ir",
  "fetchedAt": "2026-12-01T06:00:00Z"
}
```

### 5.5 家電アクション一覧取得

すべて取得:

```http
GET /api/actions
```

家電IDで絞り込み:

```http
GET /api/actions?applianceId=appliance-plug-a
```

レスポンス `200 OK`:

```json
{
  "actions": [
    {
      "id": "action-plug-a-on",
      "applianceId": "appliance-plug-a",
      "name": "プラグA オン",
      "providerType": "TUYA",
      "params": {
        "deviceIdEnv": "PLUG_A_ID",
        "switchCode": "switch",
        "value": true
      }
    }
  ]
}
```

### 5.6 家電アクション作成

```http
POST /api/actions
Content-Type: application/json
```

環境変数に登録されたDevice IDを使用する例:

```json
{
  "applianceId": "appliance-plug-a",
  "name": "プラグA オン",
  "providerType": "TUYA",
  "params": {
    "deviceIdEnv": "PLUG_A_ID",
    "switchCode": "switch",
    "value": true
  }
}
```

Device IDを直接指定する例:

```json
{
  "applianceId": "appliance-plug-a",
  "name": "プラグA オフ",
  "providerType": "TUYA",
  "params": {
    "deviceId": "tuya-device-id",
    "switchCode": "switch",
    "value": false
  }
}
```

Tuyaパラメータ:

| Field | Type | 必須 | 内容 |
|---|---|---|---|
| `deviceIdEnv` | string | 条件付き | `PLUG_A_ID`, `PLUG_B_ID`, `PLUG_C_ID` のいずれか |
| `deviceId` | string | 条件付き | Tuya Device IDを直接指定 |
| `switchCode` | string | 任意 | Tuyaの電源DPコード。省略時は `switch` |
| `value` | boolean | 必須 | `true`: オン、`false`: オフ |

`deviceIdEnv` と `deviceId` はどちらか一方だけ指定する。

レスポンス `201 Created` は作成された `Action` オブジェクトを直接返す。

### 5.7 家電アクション手動実行

```http
POST /api/actions/{actionId}/execute
```

リクエストボディは不要。

成功レスポンス `200 OK`:

```json
{
  "success": true
}
```

Tuya操作失敗時もHTTPレスポンスは `200 OK` で、次の形式になる。

```json
{
  "success": false,
  "message": "Tuya rejected command: code=xxxx message=..."
}
```

実行結果は操作ログへ保存される。

### 5.8 家電アクション削除

```http
DELETE /api/actions/{actionId}
```

指定した登録済みアクションを削除する。赤外線学習で登録したボタンも通常のActionなので、このAPIを使用する。

レスポンス `204 No Content`:

- 対象が存在する場合はボディなしで返す
- 対象を使用していたモーション紐付けも同時に削除する
- 操作ログは履歴として保持する
- 対象が存在しない場合は `404 Not Found` を返す

### 5.9 モーション紐付け一覧取得

```http
GET /api/bindings
```

レスポンス `200 OK`:

```json
{
  "bindings": [
    {
      "id": "binding-xxxxxxxx-xxxx-4xxx-xxxx-xxxxxxxxxxxx",
      "cameraId": "demo-camera-1",
      "motionId": "motion-pose-right-hand-up",
      "actionId": "action-plug-a-on",
      "isEnabled": true,
      "createdAt": "2026-08-05T03:00:00Z"
    }
  ]
}
```

### 5.10 モーション紐付け作成・更新

```http
POST /api/bindings
Content-Type: application/json
```

リクエスト:

```json
{
  "cameraId": "demo-camera-1",
  "motionId": "motion-pose-right-hand-up",
  "actionId": "action-plug-a-on"
}
```

レスポンス `201 Created`:

```json
{
  "id": "binding-xxxxxxxx-xxxx-4xxx-xxxx-xxxxxxxxxxxx",
  "cameraId": "demo-camera-1",
  "motionId": "motion-pose-right-hand-up",
  "actionId": "action-plug-a-on",
  "isEnabled": true,
  "createdAt": "2026-08-05T03:00:00Z"
}
```

動作:

- 1つのモーションには1つのアクションを紐付ける
- `cameraId` は任意。指定時は登録済みカメラか検証して保存する
- 保存した `cameraId` は将来利用予約で、現在のアクション検索には使用しない
- そのモーションの紐付けが未登録の場合は新規作成
- すでに紐付けがある場合は `actionId` を更新
- 更新の場合もHTTPステータスは `201 Created`
- 更新時はクールダウン状態をリセット

### 5.10.1 モーション紐付けの有効・無効切り替え

```http
PATCH /api/bindings/:id
Content-Type: application/json
```

`id` は紐付けID。紐付けの有効・無効だけを変更する。

リクエスト:

```json
{
  "isEnabled": false
}
```

レスポンス `200 OK`:

```json
{
  "id": "binding-xxxxxxxx-xxxx-4xxx-xxxx-xxxxxxxxxxxx",
  "cameraId": "demo-camera-1",
  "motionId": "motion-pose-right-hand-up",
  "actionId": "action-plug-a-on",
  "isEnabled": false,
  "createdAt": "2026-08-05T03:00:00Z"
}
```

動作:

- `isEnabled` は必須（boolean）。省略・型違い・未定義フィールドがある場合は `400 Bad Request`
- `Content-Type` が `application/json` でない場合は `415 Unsupported Media Type`、本文がJSONとして不正な場合も `400 Bad Request`
- 指定したIDの紐付けが無い場合は `404 Not Found`
- `isEnabled: false` の紐付けは、そのモーションの認識結果が届いても操作を実行しない（検出結果の `status` は `rejected`）
- `motionId` と `actionId` は変更しない（付け替えは `POST /api/bindings`）

### 5.11 モーション紐付け削除

```http
DELETE /api/bindings/{id}
```

指定したバインディングIDの紐付けを削除する。

レスポンス `204 No Content`:

- 対象が存在する場合はボディなしで返す
- 対象が存在しない場合は `404 Not Found` を返す

### 5.12 操作ログ一覧取得

```http
GET /api/logs
```

件数指定:

```http
GET /api/logs?limit=100
```

- デフォルト: 100件
- 最小: 1件
- 最大: 500件
- 新しいログから順に返す

過去方向へのページング:

```http
GET /api/logs?limit=100&before=log-xxxxxxxx-xxxx-4xxx-xxxx-xxxxxxxxxxxx
```

- `before` に指定したログより古いログを、新しい順に `limit` 件返す（指定したログ自体は含まない）。
- 続きを取得するときは、直前のレスポンスの最後（最も古い）ログの `id` を `before` に指定する。
- `limit` の既定値100・範囲1〜500は `before` を指定しても同じ。
- `before` を省略すると最新から返す。
- `before` が128文字を超える場合と、存在しないログIDの場合（このAPIが返した `id` 以外）は `400 Bad Request` を返す。エラー本文は `{"error":"before must be a log id returned by this endpoint"}`。

レスポンス `200 OK`:

```json
{
  "logs": [
    {
      "id": "log-xxxxxxxx-xxxx-4xxx-xxxx-xxxxxxxxxxxx",
      "eventId": "f6e30b95-7f98-4f68-aef2-a1d4b0f27af5",
      "cameraId": "demo-camera-1",
      "cameraName": "カメラ1",
      "motionCode": "POSE_RIGHT_HAND_UP",
      "motionName": "右手上げ",
      "actionId": "action-plug-a-on",
      "actionName": "プラグA オン",
      "status": "SUCCESS",
      "detectedAt": "2026-08-05T03:00:00Z"
    }
  ]
}
```

ログステータス:

| Status | 意味 |
|---|---|
| `SUCCESS` | Tuya操作成功 |
| `FAILED` | カメラ、モーション、紐付け、Tuya操作などで失敗 |
| `COOLING_DOWN` | 同じモーションのクールダウン中 |

紐付け解決前に失敗したログでは `actionId` と `actionName` が存在しない。

### 5.13 操作ログのリアルタイム通知

```http
GET /api/logs/stream
Accept: text/event-stream
```

Server-Sent Events（SSE）で、新しく保存された操作ログを通知する。接続直後に
`connected`、ログ保存時に `log` イベントを送信する。

```text
event: log
data: {"id":"log-...","status":"SUCCESS", ...}
```

接続はプロセス内の購読であり、通知失敗が認識処理やログ保存を待たせることはない。
切断時はクライアントが再接続し、`GET /api/logs` で状態を再同期する。バックエンドを
複数プロセスで運用する場合は、プロセス間ブローカーまたは PostgreSQL の通知機構が必要。

### 5.14 認証API

#### ログイン

```http
POST /api/auth/login
Content-Type: application/json
```

```json
{
  "password": "画面のパスワード"
}
```

成功時は `200 OK` と `Set-Cookie: remo_session=...`（`HttpOnly`、`SameSite=Lax`）を返す。

```json
{
  "authenticated": true,
  "authEnabled": true
}
```

| Status | 意味 |
|---|---|
| `200` | ログイン成功。認証が無効な環境では Cookie を発行せず `authenticated: true`、`authEnabled: false` |
| `400` | 本文が不正 |
| `401` | パスワードが違う |
| `415` | 認証が有効で、`Content-Type` が `application/json` ではない（認証が無効なら本文を読まずに `200`） |
| `429` | 失敗が多すぎる。`Retry-After` 秒だけ待つ |

#### ログアウト

```http
POST /api/auth/logout
```

Cookie を削除し、`200 OK` で `{"authenticated": false}` を返す。本文は不要。

#### ログイン状態

```http
GET /api/auth/me
```

```json
{
  "authenticated": true,
  "authEnabled": true
}
```

セッションが無い、または期限切れなら `authenticated: false` を返す（`401` にはしない）。

### 5.15 ライブ表示の視聴トークン

```http
POST /api/preview/token
```

`/live` が認識サービスの `/preview` WebSocket へ接続するための視聴トークンを発行する。画面セッション（`remo_session` Cookie）が必要。トークンは URL やログに載せず、WebSocket の `Sec-WebSocket-Protocol` で渡す。

成功時は `200 OK`:

```json
{
  "token": "v1.1796878800.5f0c…（64桁の16進）",
  "url": "wss://recognition.example/preview",
  "expiresAt": "2026-12-10T05:00:00Z",
  "ttlSeconds": 60
}
```

- `token`: `v1.<有効期限のUnix秒>.<hex HMAC-SHA256>`。署名の鍵は backend の `INTERNAL_API_KEY` で、認識サービスは同じ値（`GO_API_KEY`）で検証する。有効期限は発行から 60 秒。
- `url`: 認識サービスの `/preview` の絶対 URL（`ws://` または `wss://`）。backend の `PREVIEW_WS_URL` の値。
- `expiresAt`: 有効期限（RFC3339、UTC）。`ttlSeconds`: 有効期間の秒数（60）。
- ブラウザは `new WebSocket(url, ["remo-preview.v1", token])` のように、1番目にサブプロトコル名、2番目にトークンを渡す。

| Status | 意味 |
|---|---|
| `200` | 発行成功 |
| `401` | 画面セッションが無い（未ログイン） |
| `503` | `PREVIEW_WS_URL` または `INTERNAL_API_KEY` が未設定、または認証が無効（`ADMIN_PASSWORD` が空） |

配信条件・同時視聴者・帯域の詳細は [cloud-recognition.md §10.1](./cloud-recognition.md#101-仕組みと制限) を参照。

## 6. Python認識サービス向けAPI

フロントエンドから通常使用する必要はない。

### 6.1 モーション認識結果送信

```http
POST /internal/detections
Content-Type: application/json
```

リクエスト:

```json
{
  "event_id": "f6e30b95-7f98-4f68-aef2-a1d4b0f27af5",
  "camera_id": "demo-camera-1",
  "motion_code": "POSE_RIGHT_HAND_UP",
  "confidence": 0.93,
  "detected_at": "2026-08-05T12:00:00+09:00"
}
```

バリデーション:

| Field | 条件 |
|---|---|
| `event_id` | 必須、128文字以内 |
| `camera_id` | 必須、登録済みかつ有効なカメラ |
| `motion_code` | 必須、登録済みモーションコード |
| `confidence` | 0〜1。現在は閾値判定には未使用 |
| `detected_at` | 必須、RFC 3339形式 |

レスポンス例:

```json
{
  "status": "executed",
  "log": {
    "id": "log-xxxxxxxx-xxxx-4xxx-xxxx-xxxxxxxxxxxx",
    "eventId": "f6e30b95-7f98-4f68-aef2-a1d4b0f27af5",
    "cameraId": "demo-camera-1",
    "motionCode": "POSE_RIGHT_HAND_UP",
    "actionId": "action-plug-a-on",
    "status": "SUCCESS",
    "detectedAt": "2026-08-05T12:00:00+09:00"
  }
}
```

認識処理結果:

| `status` | 意味 | Tuya呼び出し |
|---|---|---|
| `executed` | アクション実行成功 | あり |
| `failed` | Tuyaアクション実行失敗 | あり |
| `duplicate` | 同じ `event_id` を処理済み | なし |
| `cooling_down` | モーションのクールダウン中 | なし |
| `rejected` | カメラ、モーション、紐付けが存在しない | なし |

これらの業務上の結果はすべて `200 OK` で返す。不正なJSONやバリデーション違反だけが `400` になる。

### 6.2 重複排除

一度処理した `event_id` は再実行しない。PythonがHTTP再送した場合も、同じ家電操作が二重に行われることを防ぐ。

```json
{
  "status": "duplicate"
}
```

### 6.3 クールダウン

同じモーションに紐付いたアクションの連続実行を防ぐ。デフォルトは5秒。

```dotenv
ACTION_COOLDOWN_SECONDS=5
```

クールダウンはモーション紐付け単位で管理される。

### 6.4 家の中継役向けAPI

`/api/relay/ir/commands/*` は家の中継役（home-relay）だけが使う。backend と中継役で同じ `RELAY_TOKEN` を設定し、各リクエストに `X-Relay-Token` を付ける。`RELAY_TOKEN` が未設定なら `503`、値が違えば `401` になる。本文は JSON で、`Content-Type: application/json` が必要。無い、または JSON 以外なら `400` ではなく `415` を返す。

#### コマンド取得

```http
POST /api/relay/ir/commands/claim
X-Relay-Token: <RELAY_TOKEN>
Content-Type: application/json
```

```json
{
  "controllerId": "main-ir",
  "limit": 5,
  "waitSeconds": 20
}
```

| Field | 条件 |
|---|---|
| `controllerId` | 必須。赤外線コントローラーの ID |
| `limit` | 0〜20。`0` または省略時は 5（`0` は「既定件数」の意味で、エラーにはならない） |
| `waitSeconds` | 0〜25。省略時は 0（即返す）。1以上なら命令が来るまで、または期限まで保留する |

レスポンス `200 OK`。取得した命令には 60 秒のリースが付き、`attempts` が世代になる。期限までに命令が無ければ `{"commands": []}` を返す。

```json
{
  "commands": [
    {
      "id": "ir-command-...",
      "type": "send",
      "controllerId": "main-ir",
      "actionId": "action-light-on",
      "actionName": "ライト オン",
      "params": {
        "controllerId": "main-ir",
        "signal": {
          "protocol": "NEC",
          "bits": 32,
          "code": "0x20DF10EF",
          "carrierHz": 38000
        },
        "repeat": 1
      },
      "status": "IN_PROGRESS",
      "attempts": 1,
      "leaseExpiresAt": "2026-08-05T12:01:00Z",
      "createdAt": "2026-08-05T12:00:00Z",
      "updatedAt": "2026-08-05T12:00:00Z"
    }
  ]
}
```

`type` は `send`（赤外線送信）、`learn_start` / `learn_status` / `learn_stop`（赤外線学習）。既存の命令は `send` として扱う。

`params` は命令の種類ごとに形が違う。中継役は `send` のときだけ `params.signal` と `params.repeat` を使い、学習では `params.controllerId` と（`learn_start` のみ）`params.timeoutSeconds` を使う。

| `type` | `params` の形 |
|---|---|
| `send` | `{"controllerId": "...", "signal": {"protocol": "NEC", "bits": 32, "code": "0x...", "carrierHz": 38000}, "repeat": 1}` |
| `learn_start` | `{"controllerId": "...", "timeoutSeconds": 30}` |
| `learn_status` / `learn_stop` | `{"controllerId": "..."}` |

#### 送信開始の通知

```http
POST /api/relay/ir/commands/{id}/start
X-Relay-Token: <RELAY_TOKEN>
Content-Type: application/json
```

```json
{ "attempt": 1 }
```

送信直前に呼ぶ。`200 OK` で `{"ok": true}`。`attempt` が古い、または状態が進んでいる場合は `409`、命令が無ければ `404`。

#### 実行結果の報告

```http
POST /api/relay/ir/commands/{id}/result
X-Relay-Token: <RELAY_TOKEN>
Content-Type: application/json
```

```json
{
  "attempt": 1,
  "success": true,
  "error": "",
  "result": { "ok": true, "state": "captured" }
}
```

`200 OK` で `{"ok": true}`。`success` は必須、`result` は JSON なら任意（学習コマンドの結果など）。古い世代の結果や再送は `409`、命令が無ければ `404`。

結果を返せないままリースが切れた命令は、送信前（`start` 未通知）なら再取得でき、送信後なら結果不明として閉じて再送しない。中継役は同じ命令を二重に送らない。

## 7. ヘルスチェック

```http
GET /healthz
```

正常時 `200 OK`:

```json
{
  "status": "ok"
}
```

保存先へ接続できない場合は `503 Service Unavailable`。

## 8. フロント画面からの推奨利用順

設定画面:

1. `GET /api/motions` でモーション候補を取得
2. `GET /api/appliances` で家電候補を取得
3. `GET /api/actions?applianceId=...` で家電のオン・オフ操作を取得
4. `POST /api/bindings` でモーションとアクションを紐付け
5. `POST /api/actions/:id/execute` で実機を手動テスト

ダッシュボード・ログ画面:

1. `GET /api/bindings` で現在の設定を取得
2. `GET /api/logs?limit=100` で操作履歴を取得
3. 必要に応じてカメラ、モーション、アクション一覧とIDを突合

## 9. 現在未実装のAPI

- カメラの作成・編集・削除
- モーションの作成・編集・削除
- 家電の編集・削除
- アクションの編集・削除
- ログの期間・ステータス絞り込み
- 複数バックエンドプロセス間のリアルタイム通知連携

フロント側では、これらの操作ボタンを現時点で表示しないか、未実装として扱う。API の認証（画面セッション、`X-API-Key`、`X-Relay-Token`）は実装済みで、§3.4 を参照する。

## 10. 実装上の注意

- `DATABASE_URL` が未設定の場合、データはインメモリ保存となり、バックエンド再起動時に作成データ・紐付け・ログが消える
- PostgreSQL利用時はデータが永続化される
- `TUYA_DRY_RUN=true` の場合、APIは成功するが実機操作は行わない
- 赤外線学習セッションはバックエンドメモリに保持されるため、学習中に再起動した場合は再度学習開始が必要
- 赤外線信号そのものはAction JSONとしてDBへ保存され、PostgreSQL利用時は再起動後も残る
- 実機操作ではTuya Device IDと電源DPコードが正しい必要がある
- 現在の初期データにはプラグA〜Cのオン・オフアクションがあるが、モーションとの初期紐付けはない

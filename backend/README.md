# Backend

ジェスチャー認識イベントを受け取り、モーションに紐付けられた家電アクションを実行するGo APIです。Tuyaスマートプラグに加えて、ESP32赤外線コントローラーによる任意信号の学習・保存・送信に対応します。フロントエンド向けの管理・ログAPIも同じサーバーから提供します。

## 処理フロー

```text
Python recognition worker
  -> POST /internal/detections
  -> event_id重複排除
  -> motion_codeで明示的に設定されたアクションを解決
  -> 紐付け単位のクールダウン
  -> providerTypeに応じてTuya Cloud APIまたはESP32赤外線API
  -> action_logsへ結果を記録
```

同じ `event_id` が再送された場合は `status: duplicate` を返し、家電操作を再実行しません。映像データは受け取らず、保存もしません。

## ローカル起動

Go 1.25以降を使用します。

```bash
cd backend
cp .env.example .env
set -a
source .env
set +a
go run ./cmd/server
```

`.env.example` は `TUYA_DRY_RUN=true` なので、Tuyaの認証情報や実機なしで既存フローを確認できます。赤外線実機APIは `IR_CONTROLLER_URL` 設定後に利用できます。`.env` はアプリが自動では読み込まないため、上記のようにシェルへ読み込むか、コンテナの `--env-file` を使用してください。

`DATABASE_URL` が空の場合はインメモリ保存になります。PostgreSQL URLを設定すると、起動時に `internal/store/migrations` のスキーマと初期データを適用します。

## Tuya実機設定

```dotenv
TUYA_ACCESS_ID=TuyaプロジェクトのAccess ID
TUYA_SECRET_KEY=TuyaプロジェクトのAccess Secret
TUYA_REGION=us
TUYA_DRY_RUN=false

PLUG_A_ID=プラグAのDevice ID
PLUG_B_ID=プラグBのDevice ID
PLUG_C_ID=プラグCのDevice ID
```

`TUYA_REGION` は `jp`, `us`, `eu`, `cn`, `in` に対応します。Tuya Cloudプロジェクトでは対象デバイスをリンクし、デバイス制御APIを利用できるようにしてください。

初期アクションのTuyaパラメータは次の形式です。

```json
{
  "deviceIdEnv": "PLUG_A_ID",
  "switchCode": "switch",
  "value": true
}
```

- `deviceIdEnv`: `PLUG_A_ID` / `PLUG_B_ID` / `PLUG_C_ID` のいずれか
- `deviceId`: 環境変数の代わりにDevice IDを直接指定する場合に使用
- `switchCode`: Tuyaデバイスの電源DPコード。既定値は `switch`
- `value`: `true` でオン、`false` でオフ

製品によって電源DPコードが `switch_1` などの場合があります。その場合はアクション作成時の `switchCode` をTuya API Explorerに表示されるコードへ変更してください。

## ESP32赤外線コントローラー設定

```dotenv
IR_CONTROLLER_ID=main-ir
IR_CONTROLLER_URL=http://192.168.1.50
IR_CONTROLLER_API_KEY=変更済みAPIキー
IR_REQUEST_TIMEOUT_MS=3000
IR_LEARNING_TIMEOUT_SECONDS=30
```

`IR_CONTROLLER_URL` が空の場合もバックエンドは起動し、Tuya機能は利用できる。赤外線APIを呼び出すと `503 Service Unavailable` になる。URLを設定する場合はAPIキーが必須。

任意赤外線の信号本体は `appliance_actions.params` に保存される。PostgreSQLを使用すればバックエンド再起動後も保持される。バックエンドの one-shot 学習 API（`/api/appliances/:id/ir/learn/*`）は実装済みで、学習した信号は Action として保存される。ESP32 側には動的信号送信用の `POST /api/send/signal` と one-shot 学習 API が必要。詳細は次を参照する。

- フロント担当向け: `docs/frontend-ir-api-specification.md`
- ESP32担当向け: `docs/esp32-ir-http-contract.md`

LINE Botは今回の認識経路では使用しないため、`LINE_SECRET` と `LINE_TOKEN` は不要です。

## 操作ログの保持期間

```dotenv
# 0（既定）: 自動削除しない。1 以上: 毎日、指定日数より古い操作ログを削除する。
ACTION_LOG_RETENTION_DAYS=0
```

`ACTION_LOG_RETENTION_DAYS` が 0（既定）のとき、操作ログ（`action_logs`）は自動では削除されません。1 以上のときは、起動時に1回と、その後 24 時間ごとに、指定日数より古い操作ログを 1000 件ずつ削除します（`backend/cmd/server/retention.go`）。負の値は起動エラーになります。

既定の 0 のままでも動きます。展示期間の履歴を残す場合は 0 にして、ストレージが問題になったときだけ設定してください。配備先での設定方法と費用への影響は `docs/DEPLOY.md` §7 を参照してください。

## カメラとアクションの扱い

`camera_id` はPythonが認識に使用したカメラ（部屋・入力元）の検証と操作ログに使用します。紐付けにも将来利用できる任意メタデータとして `cameraId` を保存できますが、現時点では家電アクションの検索条件には使用しません。

初期データにはカメラ、認識サービス側に実装済みのモーション、プラグA〜Cのオン・オフアクションだけを登録します。モーションとアクションの紐付けは初期登録しません。紐付けがない認識JSONを受け取った場合はTuyaを呼ばず、`FAILED` ログを残します。

紐付けはフロントまたは `POST /api/bindings` から明示的に設定します。同じモーションに紐付けられるアクションは1つで、再設定すると指定したアクションへ更新します。有効・無効は `PATCH /api/bindings/:id` の `isEnabled` で切り替え、無効な紐付けのモーションは操作を実行しません。不要になった紐付けは `DELETE /api/bindings/:id` で削除できます。

## 疎通確認

```bash
curl http://localhost:8080/healthz

curl -X POST http://localhost:8080/api/bindings \
  -H 'Content-Type: application/json' \
  -d '{
    "cameraId":"demo-camera-1",
    "motionId":"motion-pose-right-hand-up",
    "actionId":"action-plug-a-on"
  }'

curl -X POST http://localhost:8080/internal/detections \
  -H 'Content-Type: application/json' \
  -d '{
    "event_id":"00000000-0000-4000-8000-000000000001",
    "camera_id":"demo-camera-1",
    "motion_code":"POSE_RIGHT_HAND_UP",
    "confidence":0.93,
    "detected_at":"2026-08-05T12:00:00+09:00"
  }'

curl http://localhost:8080/api/logs
```

認識ワーカーは次を指定します。

```dotenv
GO_API_URL=http://127.0.0.1:8080/internal/detections
```

## API

| Method | Path | 用途 |
|---|---|---|
| `GET` | `/healthz` | ヘルスチェック |
| `GET` | `/api/healthz` | 画面用のヘルスチェック（認証不要、front のプロキシ経由） |
| `POST` | `/internal/detections` | Pythonから認識イベントを受信 |
| `GET` | `/internal/motions` | 認識用のモーション有効設定（`X-API-Key`） |
| `GET` | `/api/cameras` | カメラ一覧 |
| `GET` | `/api/motions` | モーション一覧 |
| `GET` / `POST` | `/api/appliances` | 家電一覧・追加 |
| `GET` | `/api/appliances/:id/state` | 家電の現在状態（Tuya / ESP32_IR） |
| `GET` / `POST` | `/api/actions` | アクション一覧・追加 |
| `DELETE` | `/api/actions/:id` | 登録済みアクション削除（関連する紐付けも削除） |
| `POST` | `/api/actions/:id/execute` | 手動実行 |
| `GET` | `/api/appliances/:id/ir/health` | 赤外線コントローラー状態 |
| `POST` | `/api/appliances/:id/ir/learn/start` | one-shot学習開始 |
| `GET` | `/api/appliances/:id/ir/learn/status` | 学習状態・受信結果 |
| `POST` | `/api/appliances/:id/ir/learn/confirm` | 受信信号をActionとして保存 |
| `POST` | `/api/appliances/:id/ir/learn/stop` | 学習中止 |
| `POST` | `/api/appliances/:id/ir/test` | 赤外線LEDテスト |
| `GET` / `POST` | `/api/bindings` | 紐付け一覧・作成または更新 |
| `PATCH` | `/api/bindings/:id` | 紐付けの有効・無効切り替え（`isEnabled`） |
| `DELETE` | `/api/bindings/:id` | 紐付け削除 |
| `GET` | `/api/logs?limit=100&before=<logId>` | 操作ログ。最大500件。`before` で指定ログより古い分を取得 |
| `GET` | `/api/logs/stream` | 操作ログのSSE通知 |
| `POST` | `/api/preview/token` | ライブ表示（`/live`）の視聴トークンを発行（60秒、画面セッション必須） |
| `POST` | `/api/auth/login` | 画面ログイン（パスワード） |
| `POST` | `/api/auth/logout` | ログアウト |
| `GET` | `/api/auth/me` | ログイン状態 |
| `POST` | `/api/relay/ir/commands/claim` | 中継役が赤外線コマンドを取得（`X-Relay-Token`） |
| `POST` | `/api/relay/ir/commands/:id/start` | 中継役が送信開始を通知 |
| `POST` | `/api/relay/ir/commands/:id/result` | 中継役が実行結果を報告 |

`backend/openapi.yaml` が API 仕様の正で、認証・中継 API も含みます。

リストAPIのレスポンスはフロントの既存型に合わせて `{ "cameras": [...] }` のような包み形式です。作成APIは作成したオブジェクトを直接返します。`Appliance.controlProvider` と `Action.providerType` は `"TUYA" | "ESP32_IR"`。既存のprovider未指定デバイス作成は後方互換のためTuyaとして扱います。

## 認証

`ADMIN_PASSWORD` が空なら認証は無効で、ローカル開発ではこれまでどおり誰でも API を叩けます。値を設定すると次の動作になります。

| 対象 | 動作 |
|---|---|
| `/healthz`・`/api/healthz` | 認証なし（監視・起動プローブ用） |
| `/internal/detections`・`/internal/motions` | `INTERNAL_API_KEY` を設定した場合だけ `X-API-Key` ヘッダーを要求 |
| `/api/*`（`/api/auth/*`・`/api/relay/*` を除く） | ログイン済みのセッション Cookie を要求。無ければ 401 |
| `/api/relay/ir/commands/*` | `RELAY_TOKEN` を `X-Relay-Token` で要求。未設定なら 503、不一致は 401 |
| `POST /api/auth/login` | `{"password": "..."}` を受け付け、HMAC 署名付き Cookie を発行 |
| `POST /api/auth/logout` | Cookie を削除 |
| `GET /api/auth/me` | `{"authenticated": bool, "authEnabled": bool}` |

- `SESSION_SECRET` は Cookie の署名鍵で、`ADMIN_PASSWORD` を設定するときは 16 文字以上必要です。
- セッションの有効時間は `SESSION_TTL_HOURS`（既定 12 時間、1〜168）。
- 本番では `AUTH_REQUIRED=true` にすると、`ADMIN_PASSWORD` と `INTERNAL_API_KEY` が無い場合に起動を拒否します（既定の false はローカル開発用）。
- Cookie は `HttpOnly`、`SameSite=Lax`。HTTPS（`X-Forwarded-Proto: https` を含む）では `Secure` を付けます。
- 認証を有効にすると、家の recognition も同じ `INTERNAL_API_KEY` を `GO_API_KEY` として送る必要があります（`recognition/.env.example`）。

## テスト

```bash
go test ./...
```

テストでは外部機器へ通信せず、イベント重複排除、クールダウン、JSON検証、未設定カメラから家電を推測しないこと、赤外線HTTP契約、学習排他、学習結果のAction保存、フロント向けレスポンス形式を確認します。

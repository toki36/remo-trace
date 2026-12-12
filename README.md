# remo-trace

カメラに映した手の動き（ポーズ・ジェスチャー）で家電を操作するスマートホームの試作です。
Python の認識ワーカーがカメラ映像から動きを判定し、Go の API が登録した家電アクションを実行して、
結果を管理画面と操作ログに残します。

## できること

- カメラ映像から手の動きを認識する（カタログは 11 種類、通常の起動で使うのは 7 種類）
- 認識した動きに家電の操作を割り当てる（モーションとアクションの紐付け）
- 家電を操作する: Tuya スマートプラグ、ESP32 赤外線コントローラー（信号の学習・保存・送信）
- 管理画面で確認する: ログイン、ダッシュボード、Live（カメラ映像と骨格）、モーション、家電とアクション、紐付け、操作ログ（SSE で更新）
- モーションごとに判定のオン・オフを画面から切り替える（PC-A の認識へは最大 30 秒ほどで反映）
- 実機がなくても `docker compose` で画面・API・DB・偽の赤外線端末を起動して確認できる

## 構成

| サービス | ディレクトリ | 役割 | ホストのポート |
| --- | --- | --- | --- |
| front | `front/` | React Router の管理画面 | 5173 |
| backend | `backend/` | Go の API。認識イベントの受付、アクション実行、ログ、画面向け API | 8080 |
| db | `docker-compose.yml` | PostgreSQL 16。家電・モーション・紐付け・操作ログを保存 | 公開しない |
| mock-ir | `dev/mock-ir/` | 開発用の偽の赤外線端末。ESP32 の代わりに応答する | 8081 |
| recognition | `recognition/` | Python の認識ワーカー。カメラごとに 1 プロセス | — |
| micon | `micon/` | ESP32 カメラ（XIAO ESP32S3 Sense）のファームウェア | — |

```mermaid
flowchart LR
    camera["カメラ<br/>ESP32 / Web カメラ"] --> recognition["recognition<br/>Python"]
    recognition -->|"POST /internal/detections"| backend["backend<br/>Go"]
    front["front<br/>React Router"] -->|"/api/*"| backend
    backend --> db[("db<br/>PostgreSQL")]
    backend -->|"Tuya Cloud API"| plug["スマートプラグ"]
    backend -->|"IR_CONTROLLER_URL"| ir["ESP32 赤外線コントローラー<br/>または mock-ir"]
```

backend は同じ `event_id` の再送を重複として扱い、家電を二重に操作しません。映像は受け取らず、保存もしません。
赤外線の HTTP API は [docs/esp32-ir-http-contract.md](docs/esp32-ir-http-contract.md) に定義しています。

## 起動（実機なし）

必要なものは Docker と Docker Compose v2 です（下の統合テストを実行する場合は python3 も使います）。
Tuya の認証情報・実機・カメラは要りません。

```bash
docker compose up --build
```

初回はイメージの作成（Go と Node.js のビルド）に数分かかります。起動したら次を開きます。

| 用途 | URL |
| --- | --- |
| 管理画面 | http://localhost:5173 |
| API のヘルスチェック | http://localhost:8080/healthz |
| 偽の赤外線端末 | http://localhost:8081/api/health（`X-API-Key: dev-mock-ir-key`） |

停止と後片付け:

```bash
docker compose down      # コンテナとネットワークを削除
docker compose down -v   # DB のデータも削除
```

compose では次のように動きます。

- `TUYA_DRY_RUN=true` なので、Tuya の認証情報がなくても操作は成功として記録されます。
- 赤外線は `mock-ir` につながります。学習を開始すると約 1 秒後に見本の NEC 信号を 1 件返します。
- 初期データとしてカメラ 3 件（`demo-camera-1`・`demo-camera-2` と、クラウド認識用の `cloud-camera`）・モーション 11 件・家電 3 件が入ります。モーションとアクションの紐付けは空です。
- ポートはホストの 127.0.0.1 にだけ公開します。
- 認識ワーカー（`recognition`）はカメラが必要なため compose に含めません。

### プロジェクト名とポートを変える

同じ PC で別の clone を同時に動かすときは、プロジェクト名と公開ポートを環境変数で変えます。
指定しなければ既定値（`remo-trace`、front 5173、backend 8080、mock-ir 8081）で、これまでと同じ動きです。

```bash
COMPOSE_PROJECT_NAME=remo-trace-b FRONT_PORT=5273 BACKEND_PORT=8180 MOCK_IR_PORT=8181 \
  docker compose up --build
```

`COMPOSE_PROJECT_NAME` はコンテナ名・ネットワーク名・ボリューム名の接頭辞になります。画面の API 接続先と
CORS は `BACKEND_PORT` / `FRONT_PORT` に追従します。停止も同じ環境変数を付けて `docker compose down` を
実行してください。DB のデータも消す場合は `docker compose down -v` です。

### 認識結果の見本を送る

紐付けが無い状態で検出を送ると、操作は実行されません。API の応答は `status: rejected` で、操作ログには Status `FAILED`（理由: 紐付けが見つからない）が残ります。
実行まで試すには、先にモーションとアクションを紐付けます。

```bash
# 右手上げ（POSE_RIGHT_HAND_UP）に「プラグA オン」を割り当てる
curl -X POST http://localhost:8080/api/bindings \
  -H 'Content-Type: application/json' \
  -d '{"motionId":"motion-pose-right-hand-up","actionId":"action-plug-a-on"}'

# 認識結果の見本を送る
curl -X POST http://localhost:8080/internal/detections \
  -H 'Content-Type: application/json' \
  -d '{"event_id":"sample-1","camera_id":"demo-camera-1","motion_code":"POSE_RIGHT_HAND_UP","confidence":0.9,"detected_at":"2026-12-01T00:00:00Z"}'
```

同じ `event_id` をもう一度送ると `status: duplicate` になります。この流れは統合テストでも確認できます。

```bash
python3 scripts/integration/detection_flow.py --wait 120
```

## 実機を使う場合

compose はそのままに、`docker-compose.yml` の `backend` の環境変数（または compose の override ファイル）を
実機向けに変えます。

### Tuya スマートプラグ

```dotenv
TUYA_DRY_RUN=false
TUYA_ACCESS_ID=...
TUYA_SECRET_KEY=...
TUYA_REGION=us
PLUG_A_ID=...
PLUG_B_ID=...
PLUG_C_ID=...
```

`TUYA_REGION` は `jp` / `us` / `eu` / `cn` / `in` に対応します。アクションのパラメータ形式は
[backend/README.md](backend/README.md) を参照してください。

### ESP32 赤外線コントローラー

`mock-ir` を使わず、実機の URL と API キーを設定します。

```dotenv
IR_CONTROLLER_ID=main-ir
IR_CONTROLLER_URL=http://192.168.1.50
IR_CONTROLLER_API_KEY=...
```

API の仕様は [docs/esp32-ir-http-contract.md](docs/esp32-ir-http-contract.md) です。

### カメラと認識ワーカー

`recognition` は compose の外で起動します。`recognition/.env` にカメラと送信先を設定し、
MediaPipe のモデルを取得してから起動します。`.env` は自動では読み込まれないため、シェルに読み込みます。

```bash
cd recognition
[ -f .env ] || cp .env.example .env   # 無い場合だけ作成し、CAMERA_ID / CAMERA_SOURCE / GO_API_URL を設定
python -m venv .venv
.venv/bin/python -m pip install -e '.[dev]'
.venv/bin/python scripts/download_models.py --output-dir models

# .env の値を環境変数として読み込んでから起動する
set -a
. ./.env
set +a
.venv/bin/python -m gesture_recognition.main
```

通常の起動で使う動きは 7 種類です（右手上げ、左手上げ、右スワイプ、左スワイプ、Good から上、
Bad から下、指パッチン）。カタログにはこのほかに拍手、パーからグーで下げる、右回し、左回しがありますが、
初期状態では無効です。管理画面の Motions でモーションごとの判定をオン・オフでき、変更は PC-A の認識へ
最大 30 秒ほどで反映されます。オフにしたモーションは判定・操作・操作ログの対象外です。
管理画面の Motions にはカタログの 11 件が出ます。

compose の backend に送る場合は `GO_API_URL=http://127.0.0.1:8080/internal/detections` にします。
`CAMERA_SOURCE` には micon の `/stream`（例: `http://192.168.10.106/stream`）を指定します。
カメラのファームウェアと設定は [micon/README.md](micon/README.md)、認識ワーカーの設定は
[recognition/README.md](recognition/README.md) を参照してください。

## 開発（Docker を使わずに起動する）

Go 1.25 以降・Node.js 24 以上・Python 3.11 以降と `lsof` を用意し、初回だけセットアップします。

```bash
./setup.sh
```

`setup.sh` は `backend/.env` と `recognition/.env` を `.env.example` から作成し（既存ファイルは上書きしない）、
Go モジュール、front の npm 依存、recognition の仮想環境、MediaPipe モデルを準備します。

```bash
./dev.sh                    # backend / front / recognition をまとめて起動
./dev.sh --no-recognition   # カメラなしで backend と front だけ起動
./dev.sh --no-front
./dev.sh --no-backend
./dev.sh --no-open          # ブラウザを自動で開かない
```

front は http://localhost:5173、backend は `backend/.env` の `PORT`（既定 8080）です。停止は `Ctrl+C` です。
`dev.sh` は Docker コンテナを起動せず、他プロジェクトのコンテナも停止しません。ポートが使用中のときは
使用中のコンテナ名（コンテナ以外ならプロセス）を表示して終了します。

## テストと CI

テストは実機・Tuya の実認証情報・外部サービスに依存しません（依存パッケージの取得を除く）。

```bash
# backend
(cd backend && go vet ./... && go test ./...)

# front
(cd front && npm ci && npm run typecheck && npm test && npm run build)

# recognition（setup.sh が作る .venv を使う。CI ではランナーの Python にインストールする）
(cd recognition && .venv/bin/python -m pip install -e '.[dev]' && .venv/bin/python -m pytest)

# 偽の赤外線端末
(cd dev/mock-ir && go vet ./... && go test ./...)
```

compose を使う統合テスト（認識結果の見本 → 操作ログの記録 → 同じ `event_id` の再送が duplicate）:

```bash
docker compose up -d --build
python3 scripts/integration/detection_flow.py --wait 120
docker compose down -v
```

GitHub Actions（[.github/workflows/ci.yml](.github/workflows/ci.yml)）は pull request と `main` への push で
次の 13 ジョブを実行します。配備は行いません。

| ジョブ | 内容 |
| --- | --- |
| backend | `go vet` / `go test -race`（Postgres を使う）、`dev/mock-ir` の `go vet` / `go test -race` |
| front | `npm ci` → `npm run typecheck` → `npm test` → `npm run build` |
| recognition | `pip install -e '.[dev]'` → `ruff` → `pytest` |
| recognition-image | 認識用 Docker イメージのビルド、import・起動引数・MediaPipe 推論の確認 |
| compose | `docker compose build` → `up -d` → 画面と偽の赤外線端末の応答確認 → 統合テスト → `down -v` |
| prod-like | 認証を有効にした prod-like 構成の起動とログイン・API の確認（`scripts/prod-like/run.sh`） |
| recognition-e2e | 模擬カメラ → 認識 → backend の通し試験（`scripts/recognition-e2e/run.py`） |
| micon | PlatformIO でファームウェアをビルド（書き込みなし） |
| terraform | `terraform fmt -check` / `init -backend=false` / `validate` |
| actionlint | GitHub Actions の workflow を lint |
| home-relay | `pytest` |
| home-camera | `ruff` / `pytest` |
| scripts | `scripts/venue` と `scripts/smoke` の `unittest` |

## ディレクトリ

```text
backend/                 Go の API（cmd/server、internal/、migrations）
front/                   React Router の管理画面
recognition/             Python のジェスチャー認識ワーカー
micon/                   ESP32 カメラのファームウェア
dev/mock-ir/             開発用の偽の赤外線端末
scripts/integration/     統合テストと認識結果の見本
docs/                    仕様書（MVP、backend API、frontend、赤外線 API）
docker-compose.yml       実機なしで起動する構成
dev.sh / setup.sh         Docker を使わない開発用の起動と初期セットアップ
```

## ドキュメント

- [docs/mvp-specification.md](docs/mvp-specification.md): 全体の仕様
- [docs/backend-api-specification.md](docs/backend-api-specification.md): backend の API
- [docs/frontend-specification.md](docs/frontend-specification.md): 画面の仕様
- [docs/frontend-ir-api-specification.md](docs/frontend-ir-api-specification.md): 赤外線の画面向け API
- [docs/esp32-ir-http-contract.md](docs/esp32-ir-http-contract.md): ESP32 赤外線コントローラーの HTTP API
- [backend/README.md](backend/README.md) / [recognition/README.md](recognition/README.md) / [micon/README.md](micon/README.md): 各サービスの詳細

# フロントエンド仕様書

| 項目 | 内容 |
|---|---|
| 対象 | フロントエンド開発者・バックエンド連携担当 |
| プロダクト名 | Remo-Trace |
| 実装ディレクトリ | `front/` |
| 最終更新日 | 2026-12-11 |
| 実装ブランチ | `main` |
| 関連仕様 | `docs/backend-api-specification.md`, `docs/frontend-ir-api-specification.md`, `docs/mvp-specification.md` |

---

## 1. 概要

Remo-Trace フロントエンドは、ジェスチャー操作型スマートホームの **管理 UI** を提供する。

主な責務:

- モーション・家電（Appliance）・アクション・バインディング・実行ログの閲覧
- モーションとアクションのバインディング作成
- 家電の簡易登録
- デバイス詳細からの **手動アクション実行**（ON/OFF 等。モーション経由ではない）
- バックエンド死活の可視化（`GET /healthz`）

認識パイプライン（カメラ / Python）自体は扱わない。操作対象はバックエンド REST API（`/api/*`, `/healthz`）のみ。

---

## 2. 技術スタック

| カテゴリ | 技術 | 備考 |
|---|---|---|
| フレームワーク | React Router v8（`@react-router/*`） | ファイルベースルート、SSR ビルド可 |
| UI | Ant Design v6（`antd@^6`） | CSS Variables 既定 |
| アイコン | `@ant-design/icons@^6` | antd v6 必須 |
| データ取得 | TanStack Query v5 | キャッシュ・再取得・ミューテーション |
| 言語 | TypeScript 5.9（strict） | |
| ビルド | Vite 8 | `@react-router/dev` |
| 補助 CSS | Tailwind CSS v4 | 補助用途。主要 UI は antd |
| ランタイム | React 19 | |

### 2.1 開発・ビルドコマンド

```bash
cd front
npm run dev        # 開発サーバ（既定 http://localhost:5173）
npm run typecheck  # typegen + tsc
npm run build      # 本番ビルド
npm run start      # ビルド成果物の serve
```

---

## 3. 環境変数

| 変数 | 必須 | 既定値 | 説明 |
|---|---|---|---|
| `BACKEND_INTERNAL_URL` | 否 | — | front サーバーが backend を呼ぶ実行時の URL。最優先（`docker-compose.yml` が `http://backend:8080` を設定。現行の Cloud Run 配備では渡していない） |
| `BACKEND_PUBLIC_URL` | 否 | — | backend の公開 URL。`BACKEND_INTERNAL_URL` が未設定のときに使う（`.github/workflows/deploy-app.yml` が Cloud Run 配備時に渡す） |
| `VITE_API_BASE_URL` | 否 | `http://localhost:8080` | 実行時・ビルド時のフォールバック。末尾 `/` はクライアント側で除去 |

- サーバー側の選び方（`front/app/lib/runtimeConfig.ts` の `apiBaseUrlFromEnv()`）: 実行時の候補は `??` で **最初に定義された1つ** を選ぶ（`BACKEND_INTERNAL_URL` → `BACKEND_PUBLIC_URL` → `VITE_API_BASE_URL`）。空文字も「定義済み」として選ばれ、下位の実行時の変数へは進まない。
- 選んだ値が空・空白なら、ビルド時に埋め込んだ `VITE_API_BASE_URL` を使い、それも無ければ既定 `http://localhost:8080` を使う。使う値の末尾 `/` は除く。
- ブラウザは常に front と同一オリジンの `/api` を使う（`getApiBaseUrl()` はブラウザで空文字を返し、`backendApiClient.ts` は相対パスで `fetch` する）。`/api/*` は `front/app/routes/api-proxy.ts` が backend へ中継するため、backend が別ホスト（Cloud Run の別サービス）でもセッション Cookie が同一サイトになる。
- 参照: `front/app/services/backendApiClient.ts` は `~/lib/runtimeConfig` の `getApiBaseUrl()` を使う。`import.meta.env.VITE_API_BASE_URL` の直接参照はビルド時のフォールバックだけ（`runtimeConfig.ts`）。
- サーバー側が解決した値は `GET /config.json`（`front/app/routes/config-json.ts`）で確認できる（キャッシュなし）。
- `VITE_API_BASE_URL` の定義場所の例: `front/.env`（**git 管理外**。`.env` / `.env.*` は ignore、`.env.example` のみ許可）。`BACKEND_INTERNAL_URL` / `BACKEND_PUBLIC_URL` は backend の URL を front サーバーへ渡す実行時の環境変数で、`.env` ではなく配備設定と compose（`docker-compose.yml`・`docker-compose.prod-like.yml`）が設定する。ローカル開発では `dev.sh` が backend のポートに合わせて `VITE_API_BASE_URL` を設定する。

---

## 4. デザイン・テーマ

Proxmox VE 系管理画面を参考にした **ヘッダー全幅 + 左サイドバー + コンテンツ** レイアウト。

### 4.1 テーマトークン（`root.tsx`）

| 項目 | 値 |
|---|---|
| algorithm | `theme.darkAlgorithm`（ダークモード固定） |
| `colorPrimary` | `#1677ff` |
| `borderRadius` | `0`（角丸なし） |

### 4.2 レイアウト構造

```text
+----------------------------------------------------------+
| Header（全幅）                                             |
|   左: Remo-Trace    右: ApiStatusBadge（/healthz）         |
+------------+---------------------------------------------+
| Sider      | Content（padding: 48px）                     |
| 折りたたみ可 | 各ページ本体                                |
|            |                                              |
| · Dashboard|                                              |
| · Live     |                                              |
| · Devices  |                                              |
|   └ <name> |  → /devices/:deviceId                        |
+------------+---------------------------------------------+
```

実装上の注意:

- `AppLayout` は React Router の `layout()` 用に **default export** 必須
- コンテンツ背景は antd token（`colorBgLayout` 等）を使用し、ライト固定色は使わない
- 詳細系ページには `BackToDashboard`（`/` へ戻る）を配置

### 4.3 サイドバーメニュー

| 項目 | 遷移先 | データ源 |
|---|---|---|
| Dashboard | `/` | 固定 |
| Live | `/live` | 固定（映像は `POST /api/preview/token` と認識サービスの WebSocket） |
| Devices グループ配下の各家電名 | `/devices/:deviceId` | `GET /api/appliances` |

---

## 5. ルーティング

定義: `front/app/routes.ts`

| パス | ルートファイル | ページコンポーネント | 用途 |
|---|---|---|---|
| `/login` | `routes/login.tsx` | `LoginPage` | ログイン（`AppLayout` の外） |
| `/` | `routes/dashboard.tsx` | `DashboardPage` | サマリー + 直近ログ |
| `/live` | `routes/live.tsx` | `LivePage` | カメラ映像・骨格・判定のライブ表示 |
| `/motions` | `routes/motions.tsx` | `MotionsPage` | モーション一覧・判定のオン/オフ |
| `/devices` | `routes/devices.tsx` | `DevicesPage` | 家電一覧・登録 |
| `/devices/:deviceId` | `routes/device-detail.tsx` | `DeviceDetailPage` | 家電詳細・手動制御 |
| `/bindings` | `routes/bindings.tsx` | `BindingsPage` | バインディング管理 |
| `/logs` | `routes/logs.tsx` | `LogsPage` | 実行ログ一覧 |

`/login` 以外の画面ルートは `components/layout/AppLayout.tsx` 配下。`AppLayout` は `GET /api/auth/me` を見て、未ログインなら `/login?next=<元のパス>` へ移動する。管理 API が 401 を返したときも同じログイン画面へ移動する（`front/app/lib/auth.ts`）。

---

## 6. 画面仕様

### 6.1 Dashboard（`/`）

| 要素 | 仕様 |
|---|---|
| サマリーカード ×4 | Motions / Devices / Bindings / Recent Logs の件数（`Statistic`） |
| カードクリック | それぞれ `/motions`, `/devices`, `/bindings`, `/logs` へ遷移 |
| カードのキーボード操作 | Tab でフォーカスし、Enter / Space でも遷移（`SummaryCard` が `role="button"` / `tabIndex=0`） |
| Recent Logs | `LogsTable`。`useLogs(100)` |
| 件数算出 | 各一覧 API の配列長（集計専用 API なし） |
| 取得エラー | 失敗した項目名（モーション・家電・紐付け・操作ログ）を `ApiErrorAlert` に表示し、再試行で失敗分を再取得 |

レスポンシブ: サマリーは `Row` + `Col`（`xs=24 sm=12 md=6` 相当）。

### 6.2 Motions（`/motions`）

- `GET /api/motions` の一覧テーブル
- 列: Preview（3D プレビューの再生）、Name、Code、Description、判定（`Switch`）
- 取得エラー時は `ApiErrorAlert`（再試行付き）を表示し、空の表にしない
- `BackToDashboard`

判定のオン・オフ:

| 項目 | 仕様 |
|---|---|
| 操作 | 行ごとの `Switch`。押すと `PATCH /api/motions/:id` に `{ "isEnabled": true/false }` を送る（`updateMotionEnabled`） |
| 表示 | 送信前にその行だけ楽観的に切り替える。失敗したらその行だけ元へ戻し、`message.error` で理由を表示する |
| 同時操作 | 行ごとに処理中フラグを持ち、その行の `Switch` は loading / disabled にする。別の行は同時に切り替えられる |
| 反映 | PC-A の認識は起動時と約 30 秒ごとに `GET /internal/motions` を取得する。変更は最大 30 秒ほどで反映される |
| オフの扱い | オフのモーションは認識・操作・操作ログの対象外。画面上部にもその旨を表示する |

3D プレビューは行の再生ボタンで `Modal` を開いて表示する（`getMotionClip` にあるモーションだけ）。

### 6.3 Devices（`/devices`）

- `GET /api/appliances` 一覧（取得エラー時は `ApiErrorAlert` と再試行）
- 家電名は React Router の `Link` で `/devices/:id` へ遷移
- 簡易登録フォーム（名称・カテゴリ・操作方式）→ `POST /api/appliances`（実装に準拠）
- `BackToDashboard`

### 6.4 Device Detail（`/devices/:deviceId`）

| セクション | 仕様 |
|---|---|
| 基本情報 | 一覧から `deviceId` で検索した Appliance（単体 GET 未使用） |
| 関連バインディング | 当該 appliance の action に紐づく bindings をテーブル表示 |
| **Manual Control** | `controlProvider` に応じてTuya Switchまたは赤外線ボタンを表示 |

#### Tuya Manual Control 詳細

- データ: `useActions(deviceId)` および appliance 絞り込み
- 並び: `params.value === true`（ON 系）を優先、その後 OFF、名称ソート
- 実行: `POST /api/actions/:id/execute`（`useExecuteAction`）
- UX:
  - 実行中は対象ボタンを loading
  - 成功/失敗は `message.success` / `message.error`
  - 成功時は logs クエリを invalidate
- ボタンラベル目安: `params.value === true` → ON 系、`false` → OFF 系、それ以外 → 実行

未存在 ID: 一覧に該当なしのとき空状態 / Result 表示。

#### ESP32赤外線 Manual Control

- `controlProvider === "ESP32_IR"` の場合だけ表示
- 登録済みActionをボタングリッドで表示し、既存execute APIで送信
- `＋ ボタンを登録` からone-shot学習Modalを開く
- 登録済みボタンの削除は `Popconfirm`。そのボタンを使っている紐付けがあれば、件数とモーション名を示して「紐付けも削除される」旨を警告する（`IRActionButtonGrid`）
- 学習中は当該コントローラーの送信ボタンをdisabledにする
- 詳細なAPI、型、状態遷移は `docs/frontend-ir-api-specification.md` を正とする

### 6.5 Bindings（`/bindings`）

| 機能 | 仕様 |
|---|---|
| 一覧 | Device 名 / Motion / Action / Status 等（関連マスタを join 表示） |
| New Motion（バインディング作成） | `Modal` + Form。Motion 選択、Action 選択（appliance グループ可）→ `POST /api/bindings` |
| 有効・無効（Status） | `Switch` と `Popconfirm`。`PATCH /api/bindings/:id` で切り替え、成功後に一覧を再取得。成功/失敗は `message` で表示 |
| 削除（Del） | `Popconfirm` → `DELETE /api/bindings/:id` → 成功後に一覧を再取得。成功/失敗は `message` で表示 |

`DeviceBindingPanel` / `NewMotionModal` をダッシュボード由来コンポーネントとして再利用可能。

### 6.6 Logs（`/logs`）

- `useLogs(200)` で最新 200 件を取得し、表（ページサイズ 50、クライアント側のページ送り）で表示する
- 列: Status / Motion / Action / Camera / Date 等
- Status 表示（日本語ラベル）:
  - `SUCCESS` → 「成功」
  - `FAILED` → 「失敗」
  - `COOLING_DOWN` → 「クールダウン」
  - それ以外 → 値そのまま
- 日時: `YYYY/MM/DD HH:mm:ss`
- 行の操作: Tab でフォーカスし、Enter / Space で詳細 Drawer（Log Detail）を開く。行は `tabIndex=0` と `aria-label` を持つ
- 追加読み込み: 表示中の末尾 id を `before` にして `GET /api/logs?limit=200&before=<id>` を呼び、古いログを末尾へ追加する。フッターの「さらに読み込む」で実行し、これ以上なければ「これより古い操作ログはありません」を表示する
- 追加読み込みの失敗は `message.error` で表示する

### 6.7 共通: API ステータス

- コンポーネント: `ApiStatusBadge`
- `GET /healthz` を約 10 秒間隔でポーリング（`useApiHealth`）
- 表示: 「オンライン」/「オフライン」の Badge と API ベース URL

### 6.8 Live（`/live`）

カメラ映像に手の骨格と判定中のモーションを重ねて表示する。映像は保存しない。

| 要素 | 仕様 |
|---|---|
| 接続 | 画面を開くと `POST /api/preview/token` で 60 秒の視聴トークンと認識サービスの WebSocket URL を取る。トークンは URL ではなく `Sec-WebSocket-Protocol`（`remo-preview.v1`）で渡す |
| 状態 | 接続中 / ライブ / 映像待ち / 再接続中 / 接続できません / 利用できません（`Tag` で色分け） |
| 映像 | 受け取った JPEG を canvas に描き、同じフレームの骨格を重ねる。骨格は左手が水色、右手がオレンジ |
| 判定 | 判定中のモーション名と信頼度（%）を表示する。名前は `GET /api/motions` の一覧とコードで突き合わせる |
| 計測 | fps（直近 2 秒のフレーム数）と最終更新時刻を表示する |
| 映像待ち | 接続直後、または 3 秒以上新しいフレームが来ないときに「映像待ち」へ切り替える |
| 再接続（自動） | WebSocket が切れたら指数バックオフ（1 秒から最大 30 秒）で再接続する。フレームを1枚でも受け取った接続の切断はこの対象で、最初のフレームが来たら待ち時間を戻す |
| 接続できません | フレームを1枚も受け取れないまま接続が3回続けて失敗したとき。自動再接続を止め、「接続できません」と表示する |
| 視聴枠（既定4人） | 認識サービスの視聴枠は既定 4 人で、Deploy app のリポジトリ変数 `PREVIEW_MAX_VIEWERS` で変更できる（未設定なら既定4、設定方法と範囲は `docs/DEPLOY.md` §6.13）。超えた接続はハンドシェイクで 429 になる（`docs/cloud-recognition.md` §10.1）。ブラウザの WebSocket からは理由を読めず close（1006）だけが来るため、画面では視聴枠が埋まっている可能性と「他のタブ・端末のライブ表示を閉じてから再接続する」案内を出す。画面には設定した人数を表示しない |
| 再接続（手動） | 「接続できません」のときに表示する「再接続」ボタン。押すと待ちタイマーを止め、連続失敗の回数を戻してすぐつなぎ直す |
| 自動再接続の停止（503） | `POST /api/preview/token` が 503（ライブ表示が未設定、または画面ログインが無効な構成）を返したとき。「利用できません」を表示し、自動再接続はしない |
| 自動再接続の停止（401） | `POST /api/preview/token` が 401 を返したとき。共通の `request` が `/login?next=<元のパス>` へ移動し、`useLivePreview` は 401 を判別して自動再接続せず「利用できません」を表示する（ログイン画面へ移るまでの短い間） |
| 取得エラー | 503 は「ライブ表示を開始できません」と、API の `error` 文言を表示する |

バックエンド側の設定（`PREVIEW_WS_URL`、`INTERNAL_API_KEY`、認識サービスの公開）と配備手順は
`docs/DEPLOY.md` §6.13 を参照する。

### 6.9 共通: キーボード操作とエラー表示

- クリックで遷移する要素は、キーボードでも同じ操作ができる。
  - サマリーカード（`SummaryCard`）: `role="button"`、Tab でフォーカス、Enter / Space で遷移。フォーカス時は outline を表示する。読み込み中も `aria-label="<タイトル> を開く"` を付ける。
  - 操作ログの行: `tabIndex=0`、Enter / Space で詳細 Drawer。`aria-label` にモーション名を含める。
- 一覧の取得エラーは空表示にせず、`ApiErrorAlert`（`Alert` + 「再試行」）で示す。対象は Dashboard（失敗した項目名を表示）、Motions、Devices。再試行は失敗したクエリを `refetch` する。
- 更新・削除など操作の失敗は `message.error` で表示する。

---

## 7. ディレクトリ構成

```text
front/app/
├── root.tsx                 # ConfigProvider(dark) + QueryProvider
├── app.css                  # Tailwind import + body 背景等
├── routes.ts                # ルート定義
├── components/
│   ├── layout/
│   │   ├── AppLayout.tsx    # default export（layout 必須）
│   │   ├── Sidebar.tsx
│   │   └── Header.tsx
│   ├── common/
│   │   ├── ApiErrorAlert.tsx
│   │   ├── QueryProvider.tsx
│   │   └── BackToDashboard.tsx
│   └── dashboard/
│       ├── SummaryCard.tsx
│       ├── ApiStatusBadge.tsx
│       ├── LogsTable.tsx
│       ├── DeviceBindingPanel.tsx
│       └── NewMotionModal.tsx
├── pages/
│   ├── LoginPage.tsx
│   ├── DashboardPage.tsx
│   ├── LivePage.tsx
│   ├── MotionsPage.tsx
│   ├── DevicesPage.tsx
│   ├── DeviceDetailPage.tsx
│   ├── BindingsPage.tsx
│   └── LogsPage.tsx
├── routes/                  # RR ルートエントリ（meta 等）
│   ├── login.tsx
│   ├── dashboard.tsx
│   ├── live.tsx
│   ├── motions.tsx
│   ├── devices.tsx
│   ├── device-detail.tsx
│   ├── bindings.tsx
│   └── logs.tsx
├── hooks/
│   ├── queryKeys.ts
│   ├── useApiHealth.ts
│   ├── useApplianceState.ts
│   ├── useIRController.ts
│   ├── useLivePreview.ts
│   ├── useMotions.ts
│   ├── useAppliances.ts
│   ├── useActions.ts
│   ├── useBindings.ts
│   ├── useLogs.ts
│   └── useExecuteAction.ts
├── lib/
│   ├── auth.ts              # ログイン画面への誘導・戻り先
│   ├── apiError.ts          # API エラーの文言整形
│   ├── livePreview.ts       # 視聴トークン・再接続・骨格の描画
│   └── logs.ts              # ログのマージ・追加読み込み判定
├── services/
│   └── backendApiClient.ts
└── types/
    └── backendApi.ts
```

---

## 8. データ取得・状態管理

### 8.1 QueryClient 既定

`QueryProvider` にて概ね次の方針:

- `staleTime`: 数十秒オーダー（実装値に従う）
- `refetchOnWindowFocus`: オフまたは控えめ

### 8.2 クエリキー（`hooks/queryKeys.ts`）

| キー | 用途 |
|---|---|
| `["health"]` | `/healthz` |
| `["session"]` | ログイン状態（`GET /api/auth/me`） |
| `["cameras"]` | カメラ一覧（クライアントに用意） |
| `["motions"]` | モーション |
| `["appliances"]` | 家電 |
| `["actions", applianceId \| "*"]` | アクション |
| `["bindings"]` | バインディング |
| `["logs", limit]` | ログ（最新 `limit` 件） |

`["session"]` だけは `queryKeys.ts` になく、`AppLayout.tsx` と `Header.tsx` が同じ文字列を直接指定している。

### 8.3 ミューテーション後の invalidate

| 操作 | invalidate 対象（目安） |
|---|---|
| バインディング作成 | `bindings`（必要なら関連一覧） |
| アクション手動実行 | `logs` |
| 家電作成 | `appliances` |
| モーションの判定オン・オフ | `motions` |
| バインディングの有効・無効 | `bindings` |
| バインディング削除 | `bindings` |

### 8.4 API クライアント（`backendApiClient.ts`）

| 関数 | 説明 |
|---|---|
| `request<T>(path, init?)` | 共通 `fetch`。`credentials: "include"` でセッション Cookie を送り、401 はログイン画面へ誘導する |
| `getApiBaseUrl()` | API のベース URL。ブラウザは空文字（同一オリジンの `/api`）、SSR は `runtimeConfig.ts` が優先順位で解決した URL |
| `getSnapshot()` | cameras/motions/appliances/actions/bindings/logs を並列取得 |
| `updateMotionEnabled(motionId, isEnabled)` | `PATCH /api/motions/:id`（判定のオン・オフ） |
| `login(password)` / `logout()` / `getSession()` | `/api/auth/login` / `logout` / `me` |
| `createPreviewToken()` | `POST /api/preview/token`（Live の視聴トークン） |
| `saveBinding(input)` | `POST /api/bindings` |
| `updateBinding(bindingId, isEnabled)` | `PATCH /api/bindings/:id`（有効・無効） |
| `deleteBinding(bindingId)` | `DELETE /api/bindings/:id` |
| `getLogs({ limit, before })` | `GET /api/logs`（`before` で古いログを追加取得） |
| `executeAction(actionId)` | `POST /api/actions/:id/execute` |

各フックは `request` または上記関数を `queryFn` / `mutationFn` から呼ぶ。

---

## 9. 型定義（`types/backendApi.ts`）

バックエンド API に追従。主要型:

| 型 | 要点 |
|---|---|
| `Camera` | id, name, streamUrl, location, isEnabled, createdAt |
| `Motion` | id, code, name, description, isEnabled（判定するか） |
| `Appliance` | id, name, category, controlProvider, controllerId?, createdAt |
| `Action` | `providerType` を判別キーにした `TuyaAction | IRAction` |
| `Action.params` | TuyaパラメータまたはESP32_IRのcontrollerId/signal/repeat |
| `MotionBinding` | id, cameraId?, motionId, actionId, isEnabled, createdAt |
| `ActionLog` | status: `SUCCESS` \| `FAILED` \| `COOLING_DOWN` 他 |
| `CreateBindingRequest` | cameraId?, motionId, actionId |
| `ExecuteActionResponse` | success, message? |
| `BackendSnapshot` | 上記コレクションの一括 |
| `SessionState` | authenticated, authEnabled?（`services/backendApiClient.ts` で定義） |
| `PreviewToken` | token, url, expiresAt, ttlSeconds |

`SessionState` は `types/backendApi.ts` ではなく `services/backendApiClient.ts` で定義している。

詳細なリクエスト/レスポンス契約は `docs/backend-api-specification.md` および `backend/openapi.yaml` を正とする。

---

## 10. バックエンド連携一覧

フロントが利用するエンドポイント:

| Method | Path | 画面・機能 |
|---|---|---|
| GET | `/healthz` | ApiStatusBadge |
| POST | `/api/auth/login` | ログイン |
| POST | `/api/auth/logout` | ヘッダーのログアウト |
| GET | `/api/auth/me` | 起動時のログイン確認・ヘッダー |
| GET | `/api/cameras` | snapshot 等 |
| GET | `/api/motions` | Motions, Live の判定名, フォーム, 表示 join |
| PATCH | `/api/motions/:id` | Motions の判定オン・オフ |
| POST | `/api/preview/token` | Live の視聴トークン |
| GET | `/api/appliances` | Devices, Sidebar, Detail |
| POST | `/api/appliances` | Devices 登録 |
| GET | `/api/actions` | フォーム, Manual Control, join |
| DELETE | `/api/actions/:id` | 登録済み赤外線ボタン削除 |
| POST | `/api/actions/:id/execute` | Manual Control |
| GET | `/api/appliances/:id/ir/health` | 赤外線コントローラー状態 |
| POST | `/api/appliances/:id/ir/learn/start` | 赤外線学習開始 |
| GET | `/api/appliances/:id/ir/learn/status` | 赤外線受信ポーリング |
| POST | `/api/appliances/:id/ir/learn/confirm` | 受信信号をActionとして保存 |
| POST | `/api/appliances/:id/ir/learn/stop` | 赤外線学習中止 |
| POST | `/api/appliances/:id/ir/test` | 赤外線LEDテスト |
| GET | `/api/bindings` | Bindings, Detail |
| POST | `/api/bindings` | New Motion / バインディング作成 |
| PATCH | `/api/bindings/:id` | Bindings / Detail の有効・無効切り替え |
| DELETE | `/api/bindings/:id` | Bindings / バインディング削除 |
| GET | `/api/logs?limit=&before=` | Dashboard, Logs（`before` で追加読み込み） |

認証: 共通の `request` は `credentials: "include"` を付け、ブラウザのセッション Cookie（`remo_session`）を backend へ送る。
`ADMIN_PASSWORD` を設定した環境ではログインが必要で、`POST /api/auth/login` 以外で 401 が返ったら `/login?next=<元のパス>` へ移動する。
`ADMIN_PASSWORD` が空のローカル開発ではログイン不要。フロントは `X-API-Key` / `X-Relay-Token` を扱わない（家側の認識・中継役だけが使う）。

---

## 11. 既知の制限・ギャップ

| 項目 | フロントの扱い | 依存 |
|---|---|---|
| `DELETE /api/bindings/:id` | Del の確認後に削除APIを呼び出し、成功後に一覧を再取得 | — |
| `GET /api/appliances/:id` | 一覧フィルタで代替 | BE 任意 |
| ログ confidence / 詳細エラー | フィールドがあれば表示拡張可。現状は API 応答範囲 | BE |
| カメラ死活の高精度表示 | 専用 API なし。既存フィールド頼み | BE / micon |
| リアルタイム更新 | `/api/logs/stream` のSSEをログ表示中だけ購読。切断時は30秒間隔のQuery再取得で補完 | BE |
| モーションマスタ新規作成 | 新規作成・編集・削除は未対応。判定のオン・オフだけ画面から変更できる | 仕様 |
| 判定オン・オフの反映 | PC-A の認識は約30秒ごとに設定を取得するため、変更が届くまで最大30秒ほどかかる | recognition |
| ライブ表示（`/live`） | 認識サービスの `/preview` が公開され、backend に `PREVIEW_WS_URL` が設定されている場合だけ使える。未設定は「利用できません」 | BE / DEPLOY §6.13 |
| 画面ログイン | `ADMIN_PASSWORD` が空のローカル開発ではログイン不要。本番相当ではログイン必須 | 運用 |
| camera 単位のアクション選択 | BE は motion→action 中心。cameraId は optional メタ | `backend-api-specification.md` §1 |
| 仮デモ UI | 専用ルート・welcome・旧 mock は削除済み（`5a89fb4`） | — |

---

## 12. antd v6 実装上の注意

本プロジェクトで特に意識する点:

| コンポーネント | 方針 |
|---|---|
| `Menu` | `items` プロパティ（`Menu.Item` 子要素は使わない） |
| `Statistic` | v6 の styles API に合わせる |
| `Table` | `pagination.placement` 等 v6 API |
| `Modal` | `destroyOnHidden` 等 |
| React 19 | `@ant-design/v5-patch-for-react-19` は不要 |

公式: [Migration to v6](https://ant.design/docs/react/migration-v6)

---

## 13. 非機能要件

| 項目 | 方針 |
|---|---|
| 型安全 | `npm run typecheck` 通過を変更時の最低条件とする |
| ビルド | `npm run build` 通過 |
| シークレット | `.env` をコミットしない（リポジトリ `.gitignore` で `.env` / `.env.*` を除外） |
| アクセシビリティ | antd 既定に依存。カスタム操作はボタンラベルを明確に |
| i18n | UI 文言は日本語混在（現状固定。i18n ライブラリ未導入） |
| ブラウザ | モダン evergreen（ES modules / fetch） |

---

## 14. ローカル結合手順

```bash
# 1. バックエンド（.env は source が必要。Go は自動読込しない）
cd backend
cp -n .env.example .env
set -a && source .env && set +a
go run ./cmd/server
# → http://localhost:8080/healthz が {"status":"ok"} 等

# 2. フロント
cd front
# 任意: echo 'VITE_API_BASE_URL=http://localhost:8080' > .env
#   接続先を変えるときだけ。ブラウザは常に front と同じオリジンの /api（api-proxy）を使う
npm run dev
# → http://localhost:5173
```

確認観点:

1. ヘッダー API バッジが online
2. Dashboard 件数が API 件数と一致
3. Bindings で作成 → 一覧更新
4. Device Detail の Manual Control で execute → Logs に反映（dry-run 設定時は Tuya 実制御なし）

---

## 15. 変更履歴（ドキュメント）

| 日付 | 内容 |
|---|---|
| 2026-08-06 | 初版。実装済み UI（多ページ・ダーク・手動制御）を仕様として固定 |
| 2026-12-10 | ログイン（セッション Cookie）、Live（`/live`）、モーションの判定オン・オフを実装に合わせて追記。API 一覧と認証の記述を更新 |
| 2026-12-11 | §3 の API 接続先を実行時設定（`BACKEND_INTERNAL_URL` → `BACKEND_PUBLIC_URL` → `VITE_API_BASE_URL`）と同一オリジン `/api` 中継に合わせて更新。`getApiBaseUrl()` の説明も修正 |

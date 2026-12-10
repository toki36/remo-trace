# 配備後のスモークテスト

配備直後に主要経路を1コマンドで確認します。結果は OK / NG / 未確認 の表で表示し、NG が1つでもあれば終了コード 1 を返します。

## 確認する項目

| 項目 | 内容 |
|---|---|
| front /api/healthz | front 経由で backend の healthz が 200 を返す（DB 接続込み） |
| backend /api/healthz | backend 直で 200 を返す（DB 接続込み。接続できる場合のみ） |
| 認証設定 | front 経由の `/api/auth/me` で authEnabled を確認。無効・取得失敗は NG（ローカルだけ `--allow-auth-disabled` で未確認を許可） |
| ログイン | front の `/api/auth/login` でログインできる |
| 未ログインの管理 API 401 | front 経由でセッションなしの `/api/cameras` が 401 |
| 検出イベントの送信（操作なし） | 未登録のカメラ・モーション（`smoke-test-camera` / `SMOKE_TEST_UNBOUND`）で送り、`rejected` を確認。実在する紐付けを動かさない |
| 操作ログへの記録（front 経由） | 送った event_id が front 経由の `/api/logs` に FAILED で残り、actionId が無い |
| ライブ表示の視聴トークン | `--require-preview` を付けたときだけ。ログイン済みで `POST /api/preview/token` が 200、`url` が `wss://` で始まり、`ttlSeconds` が正の値。503（未設定・設定漏れ）は NG。未ログインでは 401（既存の管理 API 401 と同じ扱い） |
| 停止→起動後の復帰 | `--stop-start` を付けたときだけ。Cloud SQL を停止・起動して healthz が戻る |

ログイン・管理 API・操作ログは**ブラウザと同じ front 経由**で確認します。front の proxy が壊れていると NG になります。認証が有効なのに `SMOKE_ADMIN_PASSWORD` が無い場合も NG です（確認を省いて成功に見せないため）。

## ローカルの compose に対して実行

```bash
COMPOSE_PROJECT_NAME=remo-trace-smoke docker compose up -d --build db backend front
python3 scripts/smoke/smoke_test.py --allow-auth-disabled \
  --front-url http://127.0.0.1:5173 \
  --backend-url http://127.0.0.1:8080
docker compose -p remo-trace-smoke down -v
```

ローカルの既定 compose は認証が無効です。意図したローカル検証として `--allow-auth-disabled` を付けた場合だけ、認証まわりを「未確認」にします。付けない場合は NG です。

認証が無効な構成では視聴トークンが発行されないため、`--require-preview` を付けても「未確認」になります。視聴トークンの確認は、認証ありで配備した環境（Cloud Run）で行います。

## Cloud Run に対して実行

Cloud Run を一般公開していない場合は `gcloud run services proxy` を使います。**2本は別の端末で起動し、「Listening on ...」が出たことを確認してから**次の端末で実行してください。

```bash
# 端末1
gcloud run services proxy remo-trace-front --region asia-northeast1 --port 8081

# 端末2
gcloud run services proxy remo-trace-backend --region asia-northeast1 --port 8082

# 端末3: 値は SMOKE_* 環境変数から読ませる（コマンドラインに実値を書かない）
export SMOKE_ADMIN_PASSWORD   # 値を代入する。履歴に残さない
export SMOKE_INTERNAL_API_KEY
python3 scripts/smoke/smoke_test.py \
  --front-url http://127.0.0.1:8081 \
  --backend-url http://127.0.0.1:8082 \
  --require-preview
```

`--require-preview` は、ライブ表示の入口である `POST /api/preview/token` を確認します。backend の `PREVIEW_WS_URL` や認識の公開（`RECOGNITION_ALLOW_UNAUTHENTICATED`）が漏れていると 503 になり、NG になります（配備手順は `docs/DEPLOY.md` §6.13）。トークンを発行するだけで、認識サービスへの接続・映像の取得・操作は行いません。トークンの値は表示しません。付けない場合は「未確認（任意）」になり、既存の合格条件は変わりません。

- 外部の URL を使う場合は HTTPS のみ受け付けます（localhost / 127.0.0.1 だけ HTTP 可）。
- `--id-token` / `SMOKE_ID_TOKEN` を渡す場合、ID トークンは front にだけ付け、backend には転送しません。backend も IAM で保護されている場合は proxy 経由にしてください。
- リダイレクトは追いません（認証ヘッダーや Cookie を別の宛先へ送らないため）。
- 値は保存しません。ダミー値で試す場合も実値は使わないでください。

## 停止→起動の確認（任意・課金に注意）

`--stop-start` は Cloud SQL を停止して起動し直すため、**実行すると DB が一時停止し、課金と利用に影響します**。軍曹が明示した場合だけ実行してください。担当（実装・レビュー）は実行しません。

```bash
python3 scripts/smoke/smoke_test.py \
  --front-url http://127.0.0.1:8081 --backend-url http://127.0.0.1:8082 \
  --stop-start \
  --project "$GCP_PROJECT_ID" --region asia-northeast1 \
  --sql-instance remo-trace-db
```

- 停止は Cloud SQL の `activation-policy=NEVER`、起動は `ALWAYS` で行います。停止中に backend の /api/healthz が 503 で本文が `storage is unavailable` になることも確認します（通信断・401・汎用の 503 は停止の証拠にせず、DB が止まっていないのに「復帰 OK」としないため）。
- Cloud SQL は停止しても `RUNNABLE` を返すため、`settings.activationPolicy` で判定します。
- 失敗時は元の設定へ戻し、戻せない場合は手動で `gcloud sql instances patch ... --activation-policy=...` を実行するよう表示します。
- すでに停止中（`NEVER`）の場合は、意図しない起動を避けるため「未確認」で終了します。

## 環境変数

| 変数 | 対応する引数 |
|---|---|
| `SMOKE_FRONT_URL` / `SMOKE_BACKEND_URL` | `--front-url` / `--backend-url` |
| `SMOKE_ADMIN_PASSWORD` | `--admin-password` |
| `SMOKE_INTERNAL_API_KEY` | `--internal-api-key` |
| `SMOKE_ID_TOKEN` | `--id-token` |
| `SMOKE_GCP_PROJECT` / `SMOKE_GCP_REGION` / `SMOKE_SQL_INSTANCE` | `--project` / `--region` / `--sql-instance` |

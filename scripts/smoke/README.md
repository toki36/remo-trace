# 配備後のスモークテスト

配備直後に主要経路を1コマンドで確認します。結果は OK / NG / 未確認 の表で表示し、NG が1つでもあれば終了コード 1 を返します。

## 確認する項目

| 項目 | 内容 |
|---|---|
| front /healthz | front が 200 を返す |
| backend /healthz | backend が 200 を返す（DB 接続込み） |
| ログイン | 管理画面のパスワードでログインできる（認証が有効な場合） |
| 未ログインの管理 API 401 | セッションなしで `/api/cameras` が 401 |
| 検出イベントの送信 | `/internal/detections` が 200 で executed / failed / rejected のいずれかを返す |
| 操作ログへの記録 | 送った event_id が `/api/logs` に残る |
| 停止→起動後の復帰 | `--stop-start` を付けたときだけ。Cloud SQL を停止・起動して healthz が戻る |

認証が無効なローカル環境では、ログインと 401 は「未確認」になります（NG ではありません）。

## ローカルの compose に対して実行

```bash
COMPOSE_PROJECT_NAME=remo-trace-smoke docker compose up -d --build db backend front
python3 scripts/smoke/smoke_test.py \
  --front-url http://127.0.0.1:5173 \
  --backend-url http://127.0.0.1:8080
docker compose -p remo-trace-smoke down -v
```

## Cloud Run に対して実行

Cloud Run を一般公開していない場合、`gcloud run services proxy` か ID トークンで認証します。値（パスワード・鍵・トークン）は環境変数で渡し、コマンド履歴やリポジトリに残さないでください。

```bash
# 端末1: front と backend の proxy（別ポート）
gcloud run services proxy remo-trace-front --region asia-northeast1 --port 8081
gcloud run services proxy remo-trace-backend --region asia-northeast1 --port 8082

# 端末2
python3 scripts/smoke/smoke_test.py \
  --front-url http://127.0.0.1:8081 \
  --backend-url http://127.0.0.1:8082 \
  --admin-password "$ADMIN_PASSWORD" \
  --internal-api-key "$INTERNAL_API_KEY"
```

ID トークンを使う場合は `--id-token "$(gcloud auth print-identity-token)"` を付けます（Cloud Run の呼び出し権限があるアカウントで実行）。

## 停止→起動の確認（任意・課金に注意）

`--stop-start` は Cloud SQL を停止して起動し直すため、**実行すると DB が一時停止し、課金と利用に影響します**。軍曹が明示した場合だけ実行してください。担当（実装・レビュー）は実行しません。

```bash
python3 scripts/smoke/smoke_test.py \
  --front-url ... --backend-url ... \
  --stop-start \
  --project "$GCP_PROJECT_ID" --region asia-northeast1 \
  --sql-instance remo-trace-db
```

停止は Cloud SQL の `activation-policy=NEVER`、起動は `ALWAYS` で行い、`STOPPED` / `RUNNABLE` と backend の healthz 復帰を待ちます（既定600秒）。

## 環境変数

| 変数 | 対応する引数 |
|---|---|
| `SMOKE_FRONT_URL` / `SMOKE_BACKEND_URL` | `--front-url` / `--backend-url` |
| `SMOKE_ADMIN_PASSWORD` | `--admin-password` |
| `SMOKE_INTERNAL_API_KEY` | `--internal-api-key` |
| `SMOKE_ID_TOKEN` | `--id-token` |
| `SMOKE_GCP_PROJECT` / `SMOKE_GCP_REGION` / `SMOKE_SQL_INSTANCE` | `--project` / `--region` / `--sql-instance` |

値は保存しません。ダミー値で試す場合も実値は使わないでください。

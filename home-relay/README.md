# home-relay

クラウドに溜まった赤外線コマンドを、家の中から定期的に取りに行って赤外線コントローラー（ESP32 または `dev/mock-ir`）へ送る中継役です。家からクラウドへの outbound 通信だけで動き、クラウドから家への inbound 接続は不要です。

## 動作

1. `POST /api/relay/ir/commands/claim` で未処理コマンドを取得（backend が 60 秒のリースを付け、処理中の二重実行を防ぐ）
2. `POST {IR_CONTROLLER_URL}/api/send/signal` に `signal` と `repeat` を送る
3. `POST /api/relay/ir/commands/{id}/result` に成功/失敗を返す
4. 結果を返せなかったときは有限キュー（`MAX_PENDING_RESULTS`）に残し、次回の取得前に再送する

クラウドに届かないときは指数バックオフ（`POLL_INTERVAL_SECONDS` → `MAX_BACKOFF_SECONDS`）で再接続します。直近に処理したコマンド ID は `SEEN_HISTORY` 件だけ覚えておき、同じ ID を再取得しても二重実行しません。

## 二重送信を避ける考え方（at-most-once）

- backend は取得したコマンドに 60 秒のリースと世代（attempts）を付けます。リース切れは「送信したか分からない」とみなし、`DONE`＋`send result unknown` として閉じます。中継役が途中で落ちても、同じ命令が別の中継役へ再配布されて二重送信されることはありません。
- 結果は世代（attempts）付きで返します。backend は最初の結果を保持し、古い世代・再送の結果は 409 で拒否します。
- 結果を返せないままキューが `MAX_PENDING_RESULTS` に達した場合、中継役は新しいコマンドを取得しません。古い結果を捨てて次を取りに行くことはしません。
- IR コントローラーへの送信後、応答を確認できなかった場合は「結果不明」として扱い、backend はそのコマンドを再送しません。

## 設定

`.env.example` を参考に環境変数を設定します。`RELAY_TOKEN` は backend の `RELAY_TOKEN` と同じ値にしてください（backend 側で未設定なら中継 API は 503 で無効です）。

```bash
cd home-relay
python3 -m venv .venv
. .venv/bin/activate
pip install -e '.[dev]'

export CLOUD_API_URL=http://127.0.0.1:8080
export RELAY_TOKEN=local-relay-token
export IR_CONTROLLER_URL=http://127.0.0.1:8081
export IR_CONTROLLER_API_KEY=dev-mock-ir-key
home-relay --once     # 1回だけ取得して実行
home-relay            # 常駐（Ctrl-C で終了）
```

## テスト

```bash
cd home-relay
pytest
```

テストはローカルの HTTP サーバー（クラウド役と IR 役）を使い、実機やクラウドを必要としません。取得→送信→結果返却、IR 失敗の報告、結果返却の再試行、二重取得の抑止を確認します。

## 注意

- `docker-compose.yml` には含めていません。backend と `dev/mock-ir` を別途起動して単体で試験します。
- `RELAY_TOKEN` などの秘密はコミットしないでください。

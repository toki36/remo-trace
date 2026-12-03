# home-relay

クラウドに溜まった赤外線コマンドを、家の中から定期的に取りに行って赤外線コントローラー（ESP32 または `dev/mock-ir`）へ送る中継役です。家からクラウドへの outbound 通信だけで動き、クラウドから家への inbound 接続は不要です。

家側で常駐させる手順（systemd / Docker、秘密の置き場、再起動テスト）は
[docs/HOME-RUNTIME.md](../docs/HOME-RUNTIME.md) を参照してください。

## 動作

1. `POST /api/relay/ir/commands/claim` で未処理コマンドを取得（backend が 60 秒のリースを付け、処理中の二重実行を防ぐ）
2. `POST {IR_CONTROLLER_URL}/api/send/signal` に `signal` と `repeat` を送る
3. `POST /api/relay/ir/commands/{id}/result` に成功/失敗を返す
4. 結果を返せなかったときは有限キュー（`MAX_PENDING_RESULTS`）に残し、次回の取得前に再送する

クラウドに届かないときは指数バックオフ（`POLL_INTERVAL_SECONDS` → `MAX_BACKOFF_SECONDS`）で再接続します。直近に処理したコマンド ID は `SEEN_HISTORY` 件だけ覚えておき、同じ ID を再取得しても二重実行しません。

## 二重送信を避ける考え方（at-most-once）

- backend は取得したコマンドに 60 秒のリースと世代（attempts）を付けます。中継役は送信直前に `start` を通知します。
  - `start` 前にリースが切れた命令は未送信なので、再び取得できます（取得応答が届かなかった場合も安全）。
  - `start` 後にリースが切れた命令は送信済みか分からないため、`DONE`＋`send result unknown` として閉じ、再配布しません。中継役が途中で落ちても二重送信されません。
- 結果がすでに保存済み（HTTP 409）や対象なし（404）の場合は、再送しても変わらないため結果キューから外します。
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

## 通し試験（backend + mock-ir + 中継役）

compose で backend・模擬赤外線端末・中継役を起動し、命令キュー → 取得 → 送信 → 結果返却までを1コマンドで確認する。

```bash
python3 scripts/relay-e2e/run.py
```

- 成功経路、同じコマンドを再度流したときに二重送信しないこと、IR が 5xx のときの failed、結果返却が 500 のときの再試行を確認する。
- 終了コードで合否を返し、最後に自分の compose（`remo-trace-relaytest`）を `down -v` する。
- ポートは coder2 の帯（backend 28080 / mock-ir 28081 / proxy 28990 / failing-ir 28991）。`BACKEND_PORT` などで変更できる。プロジェクト名は実行ごとに必ず一意に作る（固定名は使わない。同時実行で互いの資源を消さないため）。
- 実クラウド・実機は使わない。

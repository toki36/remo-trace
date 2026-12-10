# home-relay

クラウドに溜まった赤外線コマンドを、家の中から定期的に取りに行って赤外線コントローラー（ESP32 または `dev/mock-ir`）へ送る中継役です。家からクラウドへの outbound 通信だけで動き、クラウドから家への inbound 接続は不要です。

家側で常駐させる手順（systemd / Docker、秘密の置き場、再起動テスト）は
[docs/HOME-RUNTIME.md](../docs/HOME-RUNTIME.md) を参照してください。

## 動作

1. `POST /api/relay/ir/commands/claim` で未処理コマンドを取得（backend が 60 秒のリースを付け、処理中の二重実行を防ぐ）。命令が無いときは `CLAIM_WAIT_SECONDS`（既定 20 秒）だけ backend が保留し、命令が入り次第すぐ返す（長いポーリング）
   - backend は `send` を**最新優先**で配信する。同じ `controllerId` に新しい `send` が入ると、まだ送っていない古い `send` は `DONE`（`error=superseded by newer command`）になり、claim で返るのは各コントローラーの最新1件だけ。送信中（`IN_PROGRESS`）の1件と学習命令は取り消さない。中継役は設定どおりまとめて要求し（`CLAIM_LIMIT`、学習命令も同じ応答で受け取る）、返ってきた命令を順に実行する
2. コマンドの `type` で分岐する（未設定は従来の `send`）
   - `send`: `POST {IR_CONTROLLER_URL}/api/send/signal` に `signal` と `repeat` を送る
   - `learn_start` / `learn_status` / `learn_stop`: ESP32 の学習 API を呼ぶ（下記）
3. `POST /api/relay/ir/commands/{id}/result` に成功/失敗を返す。学習コマンドは `result` も返す
4. 結果を返せなかったときは有限キュー（`MAX_PENDING_RESULTS`）に残し、次回の取得前に再送する

実行した命令ごとに、遅延の内訳を INFO で出します。`sendMs` は ESP32 の API 呼び出し時間、`reportMs` は結果報告の**初回の試行**時間です。報告の失敗後に再送した待ちは `reportMs` に入らず、再送込みの区間は backend の `reportDelayMs` で見ます。`claimToStartMs` は claim の応答を受けてから送信開始までで、ロングポーリングの保留時間は含みません。

```
command timing <commandId> attempt=<n> claimToStartMs=<n> sendMs=<n> reportMs=<n>
```

区間の定義と実機での確認方法は [docs/DEPLOY.md](../docs/DEPLOY.md) §6.12 を参照してください。

クラウドに届かないときは指数バックオフ（`POLL_INTERVAL_SECONDS` → `MAX_BACKOFF_SECONDS`）で再接続します。直近に処理したコマンド ID は `SEEN_HISTORY` 件だけ覚えておき、同じ ID を再取得しても二重実行しません。

## 学習コマンド（learn_start / learn_status / learn_stop）

クラウドが積む学習コマンドは `type` で分岐します。

| `type` | ESP32 へ | 備考 |
|---|---|---|
| `learn_start` | `POST /api/learn/start` | `params.timeoutSeconds`（5〜120、未設定は 30）を `{"mode":"single","timeoutSeconds":...}` で送る |
| `learn_status` | `GET /api/learn/status` | `state` / `capture` をそのまま `result` に詰める |
| `learn_stop` | `POST /api/learn/stop` | 本文は `{}`。冪等 |

- 結果は `{"ok":bool,"state":"learning|captured|timeout|idle|error","capture":{...},"message":"..."}` を `result` に入れて返します。`capture` は `captureId` / `signal` / `isRepeat` を落とさずそのまま返します。captured でも `capture` / `captureId` / `signal` が欠ける場合は失敗（`state=error`, `message=invalid infrared capture`）にし、capture は返しません。
- `learn_status` が `idle` を返した場合は失敗とし、`state=idle` を保持して「learning 中に capture なしで抜けた」ことを返します。`timeout` / `error` も state を保持します。
- `ok=false` の `captured` / `learning` など、上記以外の失敗は `state=error` にし、capture を返しません。
- `timeout` / `error` は `success=false` とし、`result.state` と固定の安全な `result.message` で理由を返します。
- 学習中（`state=learning`）はクラウドの取得間隔を `LEARNING_POLL_INTERVAL_SECONDS`（既定 1 秒）に短縮し、`captured` / `timeout` / `idle` / `error` で通常の間隔に戻します。通常時も `POLL_INTERVAL_SECONDS`（既定 0.2 秒）で、待機中は claim 自体を最大 `CLAIM_WAIT_SECONDS`（既定 20 秒）保留します。
- at-most-once は `send` と同じです。実行前に `start` を通知し、結果を返せないときはキューで再送します。`IR_CONTROLLER_API_KEY` などの秘密はログに出しません。

## 二重送信を避ける考え方（at-most-once）

- backend は取得したコマンドに 60 秒のリースと世代（attempts）を付けます。中継役は送信直前に `start` を通知します。
  - `start` 前にリースが切れた命令は未送信なので、再び取得できます（取得応答が届かなかった場合も安全）。
  - `start` 後にリースが切れた命令は送信済みか分からないため、`DONE`＋`send result unknown` として閉じ、再配布しません。中継役が途中で落ちても二重送信されません。
- 結果がすでに保存済み（HTTP 409）や対象なし（404）の場合は、再送しても変わらないため結果キューから外します。
- 結果は世代（attempts）付きで返します。backend は最初の結果を保持し、古い世代・再送の結果は 409 で拒否します。
- 結果を返せないままキューが `MAX_PENDING_RESULTS` に達した場合、中継役は新しいコマンドを取得しません。古い結果を捨てて次を取りに行くことはしません。
- IR コントローラーへの送信後、応答を確認できなかった場合は「結果不明」として扱い、backend はそのコマンドを再送しません。

## 設定

`.env.example` を参考に環境変数を設定します。`RELAY_TOKEN` は backend の `RELAY_TOKEN` と同じ値にしてください（backend 側で未設定なら中継 API は 503 で無効です）。学習中の取得間隔は `LEARNING_POLL_INTERVAL_SECONDS`（既定 1 秒）、通常時は `POLL_INTERVAL_SECONDS`（既定 0.2 秒）です。命令が無い間は `CLAIM_WAIT_SECONDS`（既定 20 秒）だけ claim を保留するため、待機中のクラウドへの問い合わせは約20秒に1回になります。`CLAIM_WAIT_SECONDS=0` で従来の即時応答に戻せます（backend の上限は 25 秒）。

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

テストはローカルの HTTP サーバー（クラウド役と IR 役）を使い、実機やクラウドを必要としません。取得→送信→結果返却、IR 失敗の報告、結果返却の再試行、二重取得の抑止に加え、学習の start / status（captured・timeout）/ stop、capture の保持、学習失敗、send 互換、学習中のポーリング間隔を確認します。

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

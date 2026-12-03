# home-camera

家の ESP32 カメラの **MJPEG** ストリームを取り込み、fps・解像度・JPEG 品質を制限したフレームを、認証付き **WebSocket** でクラウドの認識サービスへ送る中継役です。家からクラウドへの outbound 通信だけで動き、映像はディスクにもクラウドにも保存しません。

```
ESP32 (MJPEG) → home-camera → wss://<recognition>/ws/frames → 認識 → backend
```

## 動作

1. `CAMERA_URL` の `multipart/x-mixed-replace` を読み、JPEG フレームを取り出す（Content-Length 方式と、次の boundary までを1フレームとする方式の両方）。
2. `TARGET_FPS` を超えるフレームは**捨てる**（キューに溜めない）。
3. `MAX_WIDTH` × `MAX_HEIGHT` に収まるよう縮小し、`JPEG_QUALITY` で再エンコードする。小さい映像は拡大しない。
4. エンコードしたフレームを**上限付きの送信キュー**（既定 1 枚）に入れる。送信が追いつかずキューが満杯なら**古いフレームを捨てて最新だけ**を残す（遅延を増やさない）。
5. 送信は別スレッド。送信に時間がかかる、またはキューが溢れたら **fps を自動で下げる**（`MIN_FPS` まで半減し、速くなると 1 fps ずつ戻す）。
6. カメラ断・クラウド断・ストリーム終了のときは指数バックオフ（`BACKOFF_INITIAL_SECONDS` → `BACKOFF_MAX_SECONDS`）で再接続する。カメラは読み続け、切断中のフレームは捨てる。プロセスは落とさない。
7. 30 秒ごと（`LOG_INTERVAL_SECONDS`）に送信数・破棄数・キュー破棄数・エラー数・現在の fps をログに出す。

- 接続時は、`CLOUD_TOKEN_KID` と `CLOUD_TOKEN_SECRET` があれば `Authorization: Bearer v1.<kid>.<exp>.<sig>`（5分期限）を送り、期限の1分前を切った再接続では作り直します。未設定なら旧方式の `X-API-Key` を送ります。
- 映像の保存・録画はしません。受信フレームはメモリ上で JPEG に変換して送るだけです。
- WebSocket の受信メッセージは使いません（認識結果は認識サービスから backend へ送られます）。
- 1 プロセス 1 接続です。同じカメラを複数プロセスで読まないでください。
- 既定の `TARGET_FPS=15` は認識側の窓（30 フレームで約 2 秒）に合わせています。認識側の設定を変えたら同じ値にしてください。

## 設定

`.env.example` を参考に環境変数を設定します。認証は HMAC トークン（`CLOUD_TOKEN_KID` / `CLOUD_TOKEN_SECRET`）か、旧方式の `CLOUD_API_KEY` のどちらかが必要です。**どちらも未設定なら起動しません**（終了コード 2）。

| 変数 | 既定 | 説明 |
|---|---|---|
| `CAMERA_URL` | （必須） | ESP32 の MJPEG URL。`http` / `https` |
| `CLOUD_WS_URL` | （必須） | 認識サービスの WebSocket URL。`wss`（`ws` は localhost / 127.0.0.1 / ::1 のみ） |
| `CLOUD_ALLOW_INSECURE_WS` | なし | ローカル compose の通し試験だけで使う上書き。`true` のとき非 localhost の `ws://` も許可する。本番では設定しない |
| `CLOUD_API_KEY` | トークン未設定時は必須 | 旧方式（段階1）の認証ヘッダー `X-API-Key` の値。トークン設定時は不要 |
| `CLOUD_TOKEN_KID` | なし | HMAC トークンの kid（`[a-z0-9]{1,16}`）。`CLOUD_TOKEN_SECRET` と両方設定する |
| `CLOUD_TOKEN_SECRET` | なし | HMAC トークンの署名秘密。値はコミットしない |
| `TARGET_FPS` | `15` | 1 秒あたりに送る最大フレーム数（0.1〜30）。認識側と揃える（窓 30 フレームで約 2 秒） |
| `MIN_FPS` | `1` | 回線が遅いときに自動で下げる下限（0.1〜`TARGET_FPS`） |
| `SEND_QUEUE_SIZE` | `1` | 送信待ちに保持するフレーム数（1〜10）。超えたら古い順に捨てる |
| `MAX_WIDTH` / `MAX_HEIGHT` | `640` / `480` | 縮小後の上限（16 以上） |
| `JPEG_QUALITY` | `70` | 再エンコードの品質（1〜95） |
| `CAMERA_TIMEOUT_SECONDS` | `5` | カメラの接続・読み取りタイムアウト |
| `BACKOFF_INITIAL_SECONDS` | `1` | 最初の再接続待ち |
| `BACKOFF_MAX_SECONDS` | `30` | 再接続待ちの上限 |
| `LOG_INTERVAL_SECONDS` | `30` | 統計ログの間隔 |
| `CAMERA_USERNAME` / `CAMERA_PASSWORD` | なし | カメラが Basic 認証を使う場合だけ両方設定 |
| `CAMERA_API_KEY` | なし | カメラが `X-API-Key` 認証を使う場合に設定（`micon` の `CAMERA_API_KEY` と同じ値）。Basic 認証とはどちらか一方だけ |

カメラが `X-API-Key` を要求する場合は `CAMERA_API_KEY` を設定する（ESP32 の `CAMERA_API_KEY` と同じ値）。値はコミットしない。Basic 認証とはどちらか一方だけ設定できる（両方設定すると起動エラー）。

## 起動・停止

```bash
cd home-camera
python3 -m venv .venv
. .venv/bin/activate
pip install -e '.[dev]'

export CAMERA_URL=http://192.168.1.50:81/stream
export CLOUD_WS_URL=ws://127.0.0.1:8090/ws/frames
export CLOUD_API_KEY=local-recognition-key
home-camera
```

- `Ctrl-C`（SIGINT）または SIGTERM で終了します。終了時は WebSocket を閉じ、フレームは保存しません。
- 起動時にカメラ URL・クラウド URL・fps・解像度・品質をログに出します（鍵は出しません）。
- `LOG_LEVEL=DEBUG` でも、`websockets` ライブラリのログは INFO 以上に固定し、フレームのバイト列・`X-API-Key` / `Authorization` を出しません。
- 接続断は `WARNING`、再接続は `INFO`、統計は `INFO` で出ます。例:

```text
2026-12-03 12:00:00,000 INFO starting: camera=http://... cloud=ws://... fps=2.0 max=640x480 quality=70
2026-12-03 12:00:00,100 INFO cloud connected: ws://127.0.0.1:8090/ws/frames
2026-12-03 12:00:00,300 INFO first frame sent (12345 bytes, 640x480 limit)
2026-12-03 12:00:05,100 WARNING cloud error: no close frame received or sent
2026-12-03 12:00:05,100 INFO cloud reconnecting in 1.0s
2026-12-03 12:00:06,200 INFO stats sent=2 dropped=18 queue_dropped=0 camera_errors=0 cloud_errors=1 frame_errors=0 fps=15.0
2026-12-03 12:00:10,200 WARNING send queue full; dropped oldest frame (total=1)
2026-12-03 12:00:10,200 INFO adaptive fps changed to 7.5 (queue is full)
```

## 回線測定（`--self-test`）

展示前日・当日に、クラウド（または指定の WebSocket）への上り帯域と往復遅延を測り、推奨プロファイルを表示します。カメラは不要です（`CAMERA_URL` を要求しません）。

認証は HMAC トークン（`CLOUD_TOKEN_KID` / `CLOUD_TOKEN_SECRET`）を使います。旧方式だけの環境では `CLOUD_API_KEY` でも動きます。

```bash
export CLOUD_WS_URL="wss://recognition.example.com/ws/frames"
export CLOUD_TOKEN_KID=...
export CLOUD_TOKEN_SECRET=...
home-camera --self-test --duration 20
```

旧方式（`X-API-Key`）の環境:

```bash
export CLOUD_WS_URL="wss://recognition.example.com/ws/frames"
export CLOUD_API_KEY=...
home-camera --self-test --duration 20
```

例:

```text
計測: wss://... に 30000 バイトを 20 秒送ります
結果: 上り 5.20 Mbps / RTT 42 ms（18 回） / 送信 13000000 バイト
推奨: TARGET_FPS=15 MAX_WIDTH=640 MAX_HEIGHT=480 JPEG_QUALITY=70
この値は目安。展示前日と当日に再実行し、回線が変わったら見直す。
```

- **実行前に `home-camera` を止める**。認識サービスは同時 1 接続のため、動かしたままだと 429 になる。
- `--duration` は 5〜120 秒（既定 20）。`--frame-bytes` で 1 回に送るサイズを変えられる（既定 30000）。
- RTT（ping）が 1 回も測れないとき、または計測中に ping 応答が途切れたときは、推奨を出さずに終了コード 1 を返す（回線か同時接続を確認する）。送信量は最後に pong が返った時点までの累計で計算する。
- 送信専用の合成 JPEG サイズのデータです。映像は保存しません。
- 帯域に応じて 15 / 10 / 8 / 5 / 2 fps と解像度・品質を提案します。**15 fps 未満の提案は、認識側の窓（30 フレーム）が 2 秒でなくなる**ため、PC-B のローカル認識も検討してください。
- 実測は回線・時間帯で変わるので、展示前日と当日に実行します。従量制の回線では、測定で duration × 帯域分のデータを使う点に注意してください。

## Windows（Docker なし）

Python 3.11 以上を入れて、PowerShell で venv を作ります。Docker は不要です。

```powershell
cd home-camera
py -3 -m venv .venv
.venv\Scripts\Activate.ps1
pip install -e .
$env:CAMERA_URL = "http://192.168.1.50:81/stream"
$env:CLOUD_WS_URL = "wss://<recognition>/ws/frames"
$env:CLOUD_API_KEY = "..."
home-camera
```

- **ネットワーク**: 会場は有線 LAN が無い。PC-A は会場 Wi-Fi につなぎ、ESP32 のネットワークへは次のどちらかで届かせる（WAN 側への共有だけでは NAT で届かない）。
  - 案1: ルーターを **AP モード・DHCP 無効**にし、ICS で `192.168.137.x` を配る。
  - 案2: **USB アダプター2枚**。WAN 側は ICS、LAN 側は**固定 IP（例 `192.168.10.250/24`）・ゲートウェイ/DNS 空欄**。
- **インターネットの出口**は会場 Wi-Fi の1本だけ（`route print 0.0.0.0` で確認）。カメラの IP は `ipconfig` とブラウザの MJPEG で確認する。
- **Windows ファイアウォール**は、カメラがいる LAN 側（プライベート）で Python の受信を許可する。会場 Wi-Fi は「パブリック」のままでよい。
- 図・Windows の設定・住所の衝突の対処は [docs/HOME-RUNTIME.md](../docs/HOME-RUNTIME.md) §1.1。起動順・常駐化・会場チェックリストも同文書。

## テスト

```bash
cd home-camera
pip install -e '.[dev]'
pytest
```

模擬 MJPEG サーバー（`http.server`）と模擬 WebSocket サーバー（`websockets`）を使い、実カメラ・実クラウドなしで確認します。

- MJPEG: Content-Length 方式・boundary 方式・細切れ読み取り・Basic 認証・HTTP 経由の取り込み
- 間引き: 目標 fps を超えたフレームを捨てる
- 縮小: 上限内に収まり、小さい画像は拡大しない
- 認証: WebSocket 接続に `X-API-Key` が付く
- 再接続: 初回接続失敗・カメラ断の後に指数バックオフで再試行し、送信を続ける
- キュー: 満杯で古いフレームを捨て、最新だけを送る。遅い送信で fps が下がる
- 回線測定: 推奨プロファイルの境界、合成データ、帯域・RTT の計算
- 起動: 鍵が無ければ `Settings.from_env()` が失敗する

## 認識側との契約

認識サービスの入力 issue（#189）と合わせる想定の最小契約です。

- URL: `CLOUD_WS_URL`（例: `wss://<recognition>/ws/frames`）
- 認証: 接続時の `Authorization: Bearer v1.<kid>.<exp>.<sig>`（5分期限、HMAC-SHA256）。旧方式として `X-API-Key` も受理（段階1）。不一致・期限切れは 401 で接続を閉じる
- 本文: バイナリメッセージ 1 つ = JPEG 1 枚。テキスト・複数フレームの同梱はしない
- サーバーからのメッセージは無視してよい（ack は不要）
- 1 接続のみ。サーバーが閉じたらクライアントがバックオフして再接続する

## 注意

- 秘密（`CLOUD_API_KEY`・`CLOUD_TOKEN_SECRET`・カメラのパスワード）はコミットしないでください。`.env` は `.gitignore` 済みです。
- トークンは URL・ログ・例外メッセージに出しません。`CLOUD_TOKEN_KID` は鍵の識別子で、秘密ではありません。
- 実機 ESP32 の URL・認証方式は機種によって異なります。`CAMERA_URL` はブラウザで MJPEG が開ける URL を指定してください。
- `CLOUD_WS_URL` は `wss://` が必須。`ws://` は localhost / 127.0.0.1 / ::1 だけで許可され、それ以外は起動時に `ConfigurationError` になります（鍵が平文になるため）。
- 実カメラ・実クラウド・会場の実測は未確認です。ESP32 の同時接続数と、クラウドの 1 接続制限に注意してください。

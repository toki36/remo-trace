# dev/mock-ir

実機（ESP32 赤外線コントローラー）が無い環境で backend の赤外線機能を確認するための偽サーバー。
`docs/esp32-ir-http-contract.md` の v1 API のうち、backend が使う範囲を実装する。

## 動かす

`docker-compose.yml` の `mock-ir` サービスとして起動する。単体で動かす場合:

```bash
cd dev/mock-ir
go run .        # :8080 で待ち受ける
```

## 環境変数

| 変数 | 既定 | 内容 |
| --- | --- | --- |
| `MOCK_IR_API_KEY` | `dev-mock-ir-key` | `X-API-Key` または `Authorization: Bearer` で要求するキー |
| `MOCK_IR_CAPTURE_DELAY_MS` | `1000` | 学習開始から見本の信号を返すまでの時間 |
| `PORT` | `8080` | 待ち受けポート |

## 実装している API

| API | 内容 |
| --- | --- |
| `GET /api/health` | `ok` と状態、Wi-Fi 情報（固定値）を返す |
| `POST /api/send/signal` | 信号と `repeat` を検証して `sent: true` を返す。送信内容を記録する |
| `POST /api/learn/start` | `single` モードで学習を開始する |
| `GET /api/learn/status` | 学習中・受信済み・タイムアウトを返す |
| `POST /api/learn/stop` | 冪等に待機状態へ戻す |
| `POST /api/test/ir` | 学習中でなければ成功を返す |
| `GET /api/mock/sends` | 契約外。記録した送信の一覧（動作確認用） |

実機の代わりに、学習を開始してから `MOCK_IR_CAPTURE_DELAY_MS` 経過すると見本の NEC 信号
（`0x00FF18E7`）を 1 件受信したことにして `captured` を返す。赤外線の送受信は行わない。
受信の成立時刻は学習開始時に決まるため、状態確認が遅れて学習の期限を過ぎても、期限内に
成立した受信は `captured` として返す。受信結果は次の `learn/start` か `learn/stop` まで保持し、
信号を送信しても消えない。

学習状態は時刻に基づいて決まり、`health`・`send/signal`・`test/ir` など状態を見るすべての
経路で確定する。`GET /api/learn/status` を呼ばなくても、期限を過ぎれば送信できる。
受信が成立しないまま期限を過ぎた場合、送信が先に起きても、タイムアウトの通知は次の
`GET /api/learn/status` で 1 回だけ返る。

## テスト

```bash
go test ./...
```

状態確認なしの期限切れ、期限前に成立した受信の保持、送信後の `captureId` 維持、
学習中の 409、タイムアウト応答などを固定時刻で確認する。

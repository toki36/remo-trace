# マイコン側: XIAO ESP32S3 Sense MJPEGカメラ

仕様書のカメラ端末部分を担当するファームウェアです。カメラ画像を保存・解析せず、同一LAN上へHTTP MJPEGとして配信します。マイク機能は搭載せず、カメラ配信に専念します。

## エンドポイント

| パス | 用途 |
| --- | --- |
| `/stream` | Pythonワーカー向けのMJPEGストリーム |
| `/snapshot` | 1枚のJPEG。設置確認用 |
| `/health` | `camera_id`、Wi-Fi状態、IP、稼働時間、最大FPS、カメラフレーム準備状態を返す |
| `/` | エンドポイントの案内 |

カメラはバックグラウンドで最新JPEGを1本だけ取得し、80番ポートの専用HTTP/TCPサーバーがクライアントごとのタスクへコピーして配信します。そのため、`CAMERA_MAX_HTTP_CLIENTS` の範囲で複数の `/stream`、`/snapshot`、`/health` を同時利用できます。最後に取得したフレームが `CAMERA_FRAME_STALE_TIMEOUT_MS` を超えて古くなった場合は正常扱いせず、フレーム取得が `CAMERA_CAPTURE_WATCHDOG_TIMEOUT_MS` 継続して停止した場合は端末を自動再起動します。フレームを取得できないリクエストには一定時間後に `503 Service Unavailable` を返します。

## API キー（任意）

`config.h` の `CAMERA_API_KEY` を設定すると、`/stream`・`/snapshot`・`/health` に
`X-API-Key` ヘッダーが必須になります。値が一致しない・ヘッダーが無い場合は
`401 Unauthorized` を返し、映像は返しません。`CAMERA_API_KEY` が空（既定）の
ときは従来どおり認証なしで動作するため、既存のデモや `docker compose` は
そのまま使えます。

```c
#define CAMERA_API_KEY "change-me"
```

認識ワーカー側は `recognition/.env` の `CAMERA_API_KEY` に同じ値を設定します。
両方に設定した場合だけ認証が有効になります（片方だけ空にすると接続できません）。

## 開発環境

- PlatformIO
- Seeed Studio XIAO ESP32S3 Sense
- Arduino framework / `seeed_xiao_esp32s3`
- 115200 baud

公式のカメラ配線に合わせたGPIO定義は `include/camera_pins.h` にまとめています。PSRAMが利用できる場合はJPEGフレームバッファを2枚使い、遅延したフレームではなく最新フレームを優先します。高画質設定は800×600（SVGA）、JPEG品質8、最大15 FPSです。負荷や遅延が大きい場合は `config.h` で640×480または320×240へ下げられます。

## セットアップ

```powershell
cd micon
Copy-Item include/config.h.example include/config.h
```

`include/config.h` を編集し、Wi-Fi情報とカメラごとの `CAMERA_ID` を設定します。2台目は `demo-camera-2` など別のIDにしてください。
IP アドレスは既定で DHCP から取得します（`CAMERA_USE_STATIC_IP 0`）。

固定IPをデバイス側で使う場合は、`include/config.h` で `CAMERA_USE_STATIC_IP` を `1` にし、
`CAMERA_STATIC_IP`、`CAMERA_GATEWAY`、`CAMERA_SUBNET`、DNS のコメントを外して自分の LAN に合わせて設定します。
2台の固定IPは重複させず、ルーターのDHCP割り当て範囲外から選んでください。
例では `192.168.10.106` を使っています。追加のカメラには別の未使用IPを割り当ててください。
固定IPで接続できない場合、シリアルログにエラーを出してWi-Fi接続を再試行します（DHCP には切り替わりません）。

```powershell
pio run
pio run -t upload
pio device monitor
```

シリアルモニターに表示されたIPを使い、`http://<IP>/health`、`http://<IP>/stream` を確認します。Python側のURLは次の形式です。`/stream` の長時間接続はカメラ専用TCPサーバーで処理するため、映像クライアントを複数起動しても `/health` と `/snapshot` が同じ同期HTTPハンドラに待たされません。

```text
http://<camera-ip>/stream
```

詳しい確認項目は `test/test.md` を参照してください。

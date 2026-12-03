# scripts/venue

展示会場のネットワークを、変更せずに確認するスクリプト。カメラ・赤外線の到達、インターネット（HTTPS）、既定ゲートウェイ、住所の衝突、クラウド認識の WebSocket を表で表示し、終了コードで合否を返す。

```bash
python scripts/venue/check_network.py \
  --camera-url http://192.168.10.106 \
  --ir-url http://192.168.10.60 \
  --ws-url wss://<recognition>/ws/frames
```

## クラウド認識の認証（HMAC トークン）

認識は `Authorization: Bearer v1.<kid>.<exp>.<sig>` を使う。次のどちらかで渡す。値は URL・ログ・表に出さない。

```bash
# 発行済みトークン
export VENUE_WS_TOKEN="v1.<kid>.<exp>.<sig>"

# kid と秘密から生成（5分期限）
export VENUE_WS_KID="k1"
export VENUE_WS_SECRET="<secret>"
```

- `--ws-token` / `--ws-kid` / `--ws-secret` でも指定できる。**`--ws-token` がある場合は kid/secret を使わず、検証もしない**（kid だけ残っていても起動する）。
- 旧 `--ws-api-key`（`VENUE_WS_API_KEY` / `CLOUD_API_KEY`）は互換のため残るが**非推奨**。トークンが無いときだけ `X-API-Key` を送り、警告を表示する。
- 秘密はコミットしない。テストは模擬 WSS サーバーを使い、実クラウド不要。

```bash
cd scripts/venue && python -m unittest -v test_check_network.py
```

# scripts/cloud

Cloud Shell で使う補助スクリプト。

## register-recognition-keys.sh

認識サービスの HMAC 鍵一覧（Secret Manager `recognition-ingest-keys`）を登録する。
秘密の値は画面に出さず、権限 600 のファイルに書く。

```bash
bash scripts/cloud/register-recognition-keys.sh            # 初回（kid=k1）
bash scripts/cloud/register-recognition-keys.sh --kid k2 --add   # ローテーション（追記）
```

- 前提: `infra` の `terraform apply` で、秘密の入れ物 `recognition-ingest-keys` を作成済み。
- kid は小文字英数字 1〜16 文字（認識側の検証と同じ）。
- 既に鍵一覧があるとき、`--add` なしでは何も変更しない。既存の kid の再登録は拒否する。
- 出力される `recognition-token-secret-<kid>.txt` の中身を、家の `CLOUD_TOKEN_SECRET` に設定する（改行なし）。設定後は削除する。
- 手順の全体は `docs/DEPLOY.md` §3.3・§6.7。

# scripts/cloud

Cloud Shell で使う補助スクリプト。

## register-recognition-keys.sh

認識サービスの HMAC 鍵一覧（Secret Manager `recognition-ingest-keys`）を登録する。
秘密の値は画面に出さず、権限 600 のファイルに書く。

### 実行の前に（並行実行の条件）

- Secret Manager には、読んだ版から変わっていないことを条件に版を追加する機能がない。スクリプトのロックは、**同じ端末・同じ HOME** の同時実行だけを防ぐ。
- 同じプロジェクトで、**別の端末・別の Cloud Shell・別の HOME・手動の版の追加や更新**と、並行して実行しない。
- 登録直後の確認は、その時点の最新の版に今の鍵があるかを見るだけで、**後から別の登録が古い一覧で上書きした場合は検出できない**。複数の kid を続けて登録した後は、最後に、期待する kid がすべて残っているかを、1回確認する。

```bash
bash scripts/cloud/register-recognition-keys.sh            # 初回（kid=k1）
bash scripts/cloud/register-recognition-keys.sh --kid k2 --add   # ローテーション（追記）
```

確認(kid の一覧):

```bash
gcloud secrets versions access latest --secret=recognition-ingest-keys \
  | python3 -c 'import json,sys; print(list(json.load(sys.stdin)))'
```

### 動作

- 前提: `infra` の `terraform apply` で、秘密の入れ物 `recognition-ingest-keys` を作成済み。
- kid は小文字英数字 1〜16 文字（認識側の検証と同じ）。
- 既に鍵一覧があるとき、`--add` なしでは何も変更しない。既存の kid の再登録は拒否する。
- 版の一覧・最新の版の読み取りに失敗したとき、または既存の内容が JSON のオブジェクトでないときは、何も変更しない。
- 鍵ファイルは、版を追加する前に新規・権限 600 で作る。既にあるファイルは上書きしない。版の追加に失敗したときは、自分が作ったファイルだけを削除する。
- 登録後の読み取りだけが失敗したときは、鍵ファイルを保持し、案内のコマンドで一覧を確認する（登録は成功している可能性がある）。鍵が一覧に無いとき（競合）は、ファイルの鍵を使わず、別の kid でやり直す。
- 出力される `recognition-token-secret-<kid>.txt` の中身を、家の `CLOUD_TOKEN_SECRET` に設定する（改行なし）。設定後は削除する。
- 手順の全体は `docs/DEPLOY.md` §3.3・§6.7。

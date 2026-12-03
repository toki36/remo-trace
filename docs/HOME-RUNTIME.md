# 家側（recognition / home-relay）の常駐化

クラウド配備後、家側で動かす 2 つを PC の再起動後も自動で動かし、異常終了時は再起動させる手順。systemd を基本にし、Docker の例も示す。

- 対象: `recognition`（カメラ映像からジェスチャーを検出してクラウドへ送る）と `home-relay`（クラウドの赤外線コマンドを取りに行く）。
- 前提: クラウド側の URL と鍵が分かっていること（`docs/DEPLOY.md`）。**秘密の値はこの文書・リポジトリ・チャットに書かない。**
- 実機・実クラウドでの起動はこの文書の対象外。手順はローカルで確認できる範囲で書いている。

## 1. 置き場所と前提

例として `/opt/remo-trace` にリポジトリを置き、専用ユーザー `remo` で動かす。

```bash
sudo useradd --system --create-home --shell /usr/sbin/nologin remo
sudo mkdir -p /opt/remo-trace /etc/remo-trace
sudo chown -R remo:remo /opt/remo-trace
# リポジトリを /opt/remo-trace に clone またはコピーする
```

- Python 3.11 以上と venv を使う（`recognition/pyproject.toml`・`home-relay/pyproject.toml`）。
- カメラは LAN の MJPEG（`CAMERA_SOURCE`）または USB カメラ（`CAMERA_WEBCAM_INDEX`）。
- 赤外線コントローラー（ESP32 または `dev/mock-ir`）へ LAN から届くこと。

### 依存のインストール

```bash
cd /opt/remo-trace/recognition
sudo -u remo python3 -m venv .venv
sudo -u remo .venv/bin/pip install -e .

cd /opt/remo-trace/home-relay
sudo -u remo python3 -m venv .venv
sudo -u remo .venv/bin/pip install -e .
```

recognition は MediaPipe のモデル（`*.task`）が無いと起動時に止まる。`*.task` は Git 管理外なので、初回に取得する。

```bash
cd /opt/remo-trace/recognition
sudo -u remo .venv/bin/python scripts/download_models.py --output-dir models
ls -l /opt/remo-trace/recognition/models/*.task   # pose / hand の 2 ファイル
```

USB カメラを `remo` ユーザーで使う場合は、`video` グループに入れて再ログイン（またはサービス再起動）する。

```bash
sudo usermod -aG video remo
```

## 2. 秘密の置き場

以降のコマンドは `/opt/remo-trace` で実行する（`deploy/home/...` の相対パスのため）。

```bash
cd /opt/remo-trace
```

環境変数は **リポジトリの外** に置く。値は `deploy/home/*.env.example` をコピーして埋める。実値はコミットしない。

```bash
sudo install -m 640 -o root -g remo deploy/home/recognition.env.example /etc/remo-trace/recognition.env
sudo install -m 640 -o root -g remo deploy/home/home-relay.env.example /etc/remo-trace/home-relay.env
sudo nano /etc/remo-trace/recognition.env   # エディタで値を入れる（nano は例）
sudo nano /etc/remo-trace/home-relay.env
```

- 所有者 `root:remo`、パーミッション `640`（サービスは `remo` で動くため読める）。
- 秘密（`GO_API_KEY`・`RELAY_TOKEN`・`IR_CONTROLLER_API_KEY`）はここだけに置き、シェルの履歴やリポジトリに残さない。
- 誤ってコミットしないよう、リポジトリ側の `.env` は `.gitignore` 対象のままにする。

## 3. systemd で常駐化する

ユニット例は `deploy/home/` にある。

```bash
sudo install -m 644 deploy/home/remo-recognition.service /etc/systemd/system/
sudo install -m 644 deploy/home/remo-home-relay.service /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now remo-recognition.service remo-home-relay.service
```

- `WorkingDirectory` は `/opt/remo-trace/recognition`・`/opt/remo-trace/home-relay`。別の場所に置いた場合はユニットを書き換える。
- `Restart=on-failure` と `RestartSec=5` で、異常終了から 5 秒後に再起動する。`StartLimitIntervalSec`／`StartLimitBurst` で再起動の暴走を抑える。
- ログは journald に出る。

### 起動・停止・状態・ログ

```bash
sudo systemctl status remo-recognition.service
sudo systemctl stop remo-recognition.service
sudo systemctl restart remo-home-relay.service
journalctl -u remo-recognition.service -f          # リアルタイム
journalctl -u remo-home-relay.service --since "1 hour ago"
```

### 再起動テスト

1. 自動再起動: 動いているプロセスを止めて、5 秒ほどで戻ることを確認する。

   ```bash
   sudo systemctl kill --signal=SIGKILL remo-recognition.service
   sleep 10
   sudo systemctl status remo-recognition.service      # active (running) に戻る
   journalctl -u remo-recognition.service -n 20         # 再起動のログ
   ```

2. ホスト再起動: `sudo reboot` の後、ログインして次を確認する。

   ```bash
   systemctl is-enabled remo-recognition.service remo-home-relay.service   # enabled
   systemctl is-active remo-recognition.service remo-home-relay.service    # active
   ```

3. 起動しない場合は `journalctl -u <unit> -n 100` で、環境ファイルのパス・権限・カメラ URL を確認する。

### 更新

```bash
cd /opt/remo-trace && sudo -u remo git pull
sudo -u remo /opt/remo-trace/recognition/.venv/bin/pip install -e ./recognition
sudo -u remo /opt/remo-trace/home-relay/.venv/bin/pip install -e ./home-relay
sudo systemctl restart remo-recognition.service remo-home-relay.service
```

## 4. Docker で常駐させる場合（任意）

`deploy/home/docker-compose.home.yml` が例。`network_mode: host` で LAN のカメラ・赤外線へ届かせ、USB カメラは `devices` で `/dev/video0` を渡す（コメントを参照）。

```bash
cd /opt/remo-trace
sudo docker compose -f deploy/home/docker-compose.home.yml up -d
sudo docker compose -f deploy/home/docker-compose.home.yml logs -f --tail 100
sudo docker compose -f deploy/home/docker-compose.home.yml restart
sudo docker compose -f deploy/home/docker-compose.home.yml down
```

- `restart: unless-stopped` で、PC 再起動後もコンテナが戻る。
- 秘密は compose の `env_file`（`/etc/remo-trace/*.env`）から読む。イメージや compose ファイルに値を書かない。
- home-relay は Dockerfile を持たないため、例では Python イメージにソースを mount して起動している。常用するなら専用 Dockerfile を作る。

## 5. 止めるとき

```bash
sudo systemctl disable --now remo-recognition.service remo-home-relay.service
# Docker の場合
sudo docker compose -f deploy/home/docker-compose.home.yml down
```

止めると、ジェスチャー検出と赤外線操作も止まる。クラウド側の DB を止める場合は `docs/DEPLOY.md` の stop を使う。

## 6. 注意・未確認

- systemd のユニットは、`systemd-analyze verify` で構文として解釈されることまで確認済み（配置先の実行ファイルが無いため「not executable」の警告のみ）。実機での起動・再起動テストは未確認（実機を操作しないため）。
- カメラのデバイス名（`/dev/video0`）・赤外線コントローラーの IP・クラウド URL は環境ごとに変わる。
- 秘密の値はこの文書にもリポジトリにも書かない。値の登録は軍曹が行う。

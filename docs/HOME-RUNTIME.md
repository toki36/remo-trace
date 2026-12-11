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
- 会場では有線 LAN が無いため、PC-A の接続を §1.1 の案1または案2にする。

### 1.1 会場ネットワークの接続（案1・案2）

設計は [exhibition-network.md](./exhibition-network.md) §3〜§4。会場は**有線 LAN が無く、会場 Wi-Fi のみ**。PC-A が会場 Wi-Fi に接続し、ESP32 の独自ネットワーク（カメラ・赤外線）へ届く必要がある。

**ルーターの WAN ポートにだけつなぐと、ルーターの NAT の内側にあるカメラ・赤外線へ PC-A から届かない。** 次のどちらかにする。

#### 共通の決まり

- インターネットへの**デフォルトルートは会場 Wi-Fi の1本だけ**にする。
- LAN 側の接続（ルーター LAN・ICS）は**デフォルトゲートウェイを持たせない**（空欄）。メトリックの調整だけでは、会場側が切れたときに LAN 側へ切り替わる余地が残る。
- 住所の衝突を避ける（下の「住所の衝突」）。

#### 案1: ルーターを AP モードにする（対応機種ならこちら）

```mermaid
flowchart LR
  V["会場 Wi-Fi"] -->|Wi-Fi| P["PC-A"]
  P -->|LAN ケーブル| R["ルーター（AP モード・DHCP 無効）"]
  R --- E["ESP32 カメラ・赤外線"]
```

- ルーターを **AP モード**にし、**DHCP を切る**。
- Windows の「インターネット接続の共有（ICS）」を、会場 Wi-Fi から LAN 側へ向ける。ICS は `192.168.137.1/24` を配り、PC-A も同じネットワークの一員になる。
- カメラ・赤外線は ICS の DHCP で `192.168.137.x` になる（ESP32 を固定 IP にしている場合は DHCP に戻す。`micon` の既定は DHCP）。
- 条件: ルーターが AP モードに対応していること（**未確認**）。ICS の範囲が会場 Wi-Fi と重ならないこと。

#### 案2: USB の LAN アダプターを追加する（AP モード非対応のとき）

```mermaid
flowchart LR
  V["会場 Wi-Fi<br/>唯一のデフォルトルート"] -->|Wi-Fi| P["PC-A"]
  P -->|"アダプター1 → WAN<br/>ICS（192.168.137.1/24）"| W["ルーター WAN"]
  P -->|"アダプター2 → LAN<br/>固定 IP・GW なし"| L["ルーター LAN"]
  W --- R["ルーター（NAT）"]
  L --- R
  R --- E["ESP32 カメラ・赤外線（192.168.10.x）"]
```

| 接続 | 役目 | 住所 | 設定 |
|---|---|---|---|
| 会場 Wi-Fi | クラウドへの**唯一の出口** | 会場の DHCP | 共有元（ICS）。ネットワークの種類は「パブリック」 |
| アダプター1（または内蔵 LAN）→ ルーター **WAN** | ルーターと家電にインターネットを渡す | `192.168.137.1/24`（ICS の固定） | 共有先 |
| アダプター2 → ルーター **LAN** | PC-A からカメラ・赤外線へ届く | **固定**（例 `192.168.10.250/24`） | **ゲートウェイ空欄・DNS 空欄** |

- PC に LAN ポートが1つしかない場合は、**USB アダプターが2つ**必要（WAN 用・LAN 用）。
- メトリックの調整ではなく、LAN 側の**ゲートウェイを空欄**にしてデフォルトルートを作らない。

#### Windows の設定手順（案2の例）

1. 会場 Wi-Fi に接続し、ネットワークの種類を「パブリック」にする。
2. 会場 Wi-Fi のアダプター → プロパティ →「共有」→「インターネット接続の共有」を有効にし、共有先を **WAN 側のアダプター**にする。
3. **LAN 側のアダプター**の IPv4 を手動にする: IP `192.168.10.250`、マスク `255.255.255.0`、**デフォルトゲートウェイは空欄**、DNS も空欄（ルーターの LAN が別の範囲なら読み替える）。
4. `ipconfig` で、会場 Wi-Fi・WAN 側（`192.168.137.1`）・LAN 側（`192.168.10.250`）を確認する。
5. `route print 0.0.0.0` で、デフォルトルートが**1本だけ**で、出口が**会場 Wi-Fi**であることを確認する。
6. `Test-NetConnection <カメラの IP> -Port 80` が `TcpTestSucceeded : True` になり、ブラウザーで MJPEG が開けることを確認する。

#### 住所の衝突

| 重なる相手 | 起きること | 対処 |
|---|---|---|
| ルーター LAN と会場 Wi-Fi | PC-A が経路を区別できない | ルーターの LAN の範囲を変える（例 `192.168.50.0/24`）。カメラの固定 IP と PC-A の LAN 側も合わせる |
| ICS の範囲（`192.168.137.0/24`）と会場 Wi-Fi | ICS と会場の衝突はルーター LAN を変えても残る | ICS の範囲を変える（**要試験**）、または会場と衝突しないテザリングへ切り替える |
| ルーター LAN と ICS | ルーターの WAN/LAN が同じ範囲になる | ルーター LAN を ICS と重ならない範囲にする |

- 案1（AP モード）でも、ICS の範囲と会場の範囲が重ならない条件は同じ。
- 詳細と根拠は [exhibition-network.md](./exhibition-network.md) §4.1〜§4.2。

### 1.2 依存のインストール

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

## 6. Windows（Docker なし）で動かす

PC-A の OS が Windows でも、Python の venv だけで `home-camera` と `home-relay` を動かせる。Docker は不要。以下は PowerShell の例。

### 6.1 準備

1. [python.org](https://www.python.org/downloads/windows/) から Python 3.11 以上を入れ、「Add python.exe to PATH」を有効にする。
2. リポジトリを `C:\remo-trace` などに clone またはコピーする。
3. 実行ポリシーで venv の有効化が止められる場合は、その PowerShell だけ許可する。

```powershell
Set-ExecutionPolicy -Scope Process -ExecutionPolicy RemoteSigned
```

### 6.2 home-camera

```powershell
cd C:\remo-trace\home-camera
py -3 -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install --upgrade pip
pip install -e .

$env:CAMERA_URL = "http://192.168.1.50/stream"
$env:CLOUD_WS_URL = "wss://<recognition>/ws/frames"
$env:CLOUD_TOKEN_KID = "<kid>"
$env:CLOUD_TOKEN_SECRET = "<HMAC の秘密>"
home-camera
```

- `CAMERA_URL` はファームウェアの既定ポート 80 を省略している。`micon/include/config.h` で `CAMERA_HTTP_PORT` を変えた場合は、`CAMERA_URL` と `Test-NetConnection` の `-Port` を設定値に合わせる。
- 認識は HMAC トークン（`v1.<kid>.<exp>.<sig>`、5分期限）を接続時の認証に使う。期限は既存の接続を切らない。再接続時に残りが60秒以下なら、トークンを作り直す。
- 旧 `CLOUD_API_KEY`（`X-API-Key`）は移行中だけ使う。初回配備の HMAC 専用構成では不要（`RECOGNITION_ALLOW_LEGACY_KEY=false`）。

### 6.3 home-relay

別の PowerShell ウィンドウで:

```powershell
cd C:\remo-trace\home-relay
py -3 -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install --upgrade pip
pip install -e .

$env:CLOUD_API_URL = "https://<backend>"
$env:RELAY_TOKEN = "<relay-token と同じ値>"
$env:IR_CONTROLLER_URL = "http://192.168.1.60"
$env:IR_CONTROLLER_API_KEY = "<IR の鍵>"
home-relay
```

### 6.4 Windows の注意

- **ファイアウォール**: 初回起動で Python の通信許可を聞かれたら、カメラがいる **LAN 側（プライベート ネットワーク）** を許可する（この手順書の運用）。会場 Wi-Fi は「パブリック」のままでよい（設計は [security-cloud-recognition.md](./security-cloud-recognition.md) §3 T8）。
- **カメラ到達確認**: `Test-NetConnection 192.168.1.50 -Port 80` が `TcpTestSucceeded : True` になり、ブラウザで `CAMERA_URL` の MJPEG が開けること。
- **PC-A の接続**: 案1（ルーター AP モード）または案2（USB アダプター2枚、LAN 側は固定 IP・ゲートウェイ空欄）のどちらか（§1.1）。**WAN 側への共有だけでは、NAT の内側のカメラに PC-A から届かない。**
- **インターネットの出口**: `route print 0.0.0.0` でデフォルトルートが1本だけ、出口が会場 Wi-Fi であることを確認する。
- **常駐化**: 当日は PowerShell 2 枚で起動したままにする。再起動後も自動で動かすならタスク スケジューラで「ログオン時」に `home-camera` / `home-relay` を起動する（`Start in` に各ディレクトリ、環境変数はユーザー環境変数に設定）。
- **時刻**: ログやセッションの時刻ずれを避けるため、Windows の時刻同期（`w32tm /resync`）を有効にする。
- **停止**: 各ウィンドウで `Ctrl-C`。閉じるだけでプロセスが残っていないか、タスク マネージャーで `python.exe` を確認する。

## 7. PC-B のローカル認識へ切り替える（会場の保険）

会場 Wi-Fi が細い・不安定なときは、クラウド認識を止め、PC-B の `recognition` でカメラを直接読む。手順と `GO_API_URL` の向き先は [cloud-recognition.md の「会場での切り替え」](./cloud-recognition.md) を参照する。切り替え時は **PC-A の home-camera を止める**（同じカメラを二重に読まない）。

## 8. 展示当日のチェックリスト

設計は [exhibition-network.md](./exhibition-network.md) §6。PC-A で上から順に実行する。秘密の値はコマンドに直接書かず、環境変数かプロンプトで渡す（この文書・リポジトリ・チャットに書かない）。

### 8.1 前日

- [ ] PC-A / PC-B の充電・電源、Windows Update の再起動を済ませる
- [ ] Python と依存（`home-camera` / `home-relay`）を入れ、`pytest` が通る
- [ ] クラウドの deploy / smoke が成功している（`docs/DEPLOY.md`）
- [ ] `home-camera` を止めてから `home-camera --self-test --duration 20` を会場と同じ回線で実行し、推奨値を環境変数に反映する（同時1接続のため）
- [ ] `python scripts/venue/check_network.py --camera-url ... --ir-url ... --ws-url ...` が NG なし（§8.2 の例）
- [ ] 画面ログイン、赤外線のテスト（Tuya 経由）を確認する
- [ ] **モーションのオン/オフ（#310）**: Motions 画面で1件オフにし、PC-A の認識が最大30秒（`MOTION_SETTINGS_REFRESH_SECONDS` の既定は30秒）でそのモーションを判定しなくなることを確認する。オフの間は操作ログにも出ないこと。確認後に元へ戻し、判定とログが戻ることも見る
- [ ] **Live 表示（#311 / #316）**: Live を開き、状態が「ライブ」で、映像・骨格・判定名・信頼度・fps が出ることを確認する。`home-camera` を止めると「映像待ち」になり、再開すると戻ること
  - **同時に開けるのは既定で4人まで**（`PREVIEW_MAX_VIEWERS` で 1〜5 に変更可）。既定 4 では 5 人目、5 に設定した場合は 6 人目が接続できない。確認は1台に絞るか、終わったら閉じる
  - 上限は認識サービスの環境変数 `PREVIEW_MAX_VIEWERS`（既定4）。Deploy app のリポジトリ変数で設定でき、未設定なら既定の4になる。設定方法と許容範囲は `docs/DEPLOY.md` §6.13 を見る。カメラ取り込みと視聴で Cloud Run の同時リクエスト6枠を共有するため、設定した人数まで必ず視聴できるとは限らない
  - 「利用できません」のときは `docs/DEPLOY.md` §6.13 を見る。backend の `PREVIEW_WS_URL` が設定されているか、GitHub vars の `RECOGNITION_ENABLED` と `RECOGNITION_ALLOW_UNAUTHENTICATED` が `true` か（認識が有効かつ公開）を確認する
- [ ] PC-B のローカル認識（モデル・カメラ）も起動できることを確認する
- [ ] 掲示文と、映像を保存しないことの確認状況を確認する（[security-cloud-recognition.md](./security-cloud-recognition.md) §8。未確認の項目は掲示に反映する）
- [ ] モーションのオン/オフと Live の確認（#310 / #311 / #316）は、この追記を書いた時点では**文書だけ**。実機・実クラウドでは**未確認**で、前日と当日の確認で実際に確かめる

### 8.2 当日（会場 Wi-Fi・到達確認）

- [ ] **PC-A の接続（設計 §3〜§4）**: 次のどちらかで、**PC-A からカメラ・赤外線へ直接届く**こと。WAN 側への共有だけでは NAT で届かない。
  - 案1（ルーター AP モード・DHCP 無効）: PC-A が ICS の `192.168.137.x` でカメラと同じネットワークにいる。
  - 案2（USB アダプター2）: LAN 側を**固定 IP**（例 `192.168.10.250/24`）にし、**ゲートウェイと DNS は空欄**。WAN 側は ICS（`192.168.137.1/24`）。`ipconfig` で両方を確認する。
- [ ] **起動順の前に**: ルーター・ESP32・PC-A の電源と、上記の接続を確認する。

1. **会場 Wi-Fi**: 接続し、ブラウザーで `https://www.google.com` が開く。`ipconfig` で PC-A の住所を確認し、設計 §4.2 の衝突（会場の範囲、ICS の `192.168.137.x`、ルーター LAN の `192.168.10.x` など）が無いことを確認する。
2. **カメラの IP**: ルーターを起動し、機器一覧またはシリアルモニターで ESP32 カメラの IP を確認する。
3. **カメラ到達**: `http://<カメラの IP>/health` を開く。鍵が設定されている場合はヘッダーで渡す（PowerShell の例: `curl.exe -H "X-API-Key: $env:CAMERA_API_KEY" http://<IP>/health`）。**401 は「到達したが鍵が違う」、タイムアウト・拒否は「到達できない」**として区別する。
4. **デフォルトルート**: `route print 0.0.0.0` が1本だけで、会場 Wi-Fi が出口になっている。LAN 側の接続にゲートウェイが無いこと。
5. **クラウドへの経路**: 認識のホスト名を解決し、`Find-NetRoute -RemoteIPAddress <IP>` が会場 Wi-Fi を通ること（インターネットが開くだけでは足りない）。
6. **回線測定**: `home-camera` を止めて `home-camera --self-test --duration 20`。上り帯域・RTT と推奨 fps / 解像度を確認し、前日と大きく変わったら設定を下げる。測定後に `home-camera` を再起動する。
7. **赤外線コントローラー**: `GET /api/health` を鍵付きで確認する（[esp32-ir-http-contract.md](./esp32-ir-http-contract.md)。読み取りのみ。`X-API-Key` または `Authorization: Bearer`）。401 と到達不能を区別する。
8. **WSS（443）**: 下のまとめ実行（`--camera-url` を含む）に `--ws-url wss://<recognition>/ws/frames` を付けて OK。または `home-camera` のログで `cloud connected` を確認する。
9. **Tuya**: 画面またはアプリからプラグを操作できる（実機モードのとき）。
10. **PC-A の設定**: 時刻同期（`w32tm /resync`）、画面ロック、クラッシュダンプの設定（[security-cloud-recognition.md](./security-cloud-recognition.md) §5.1）。スリープ・休止は無効にする。
11. **掲示**: 来場者向けの掲示を出す（[security-cloud-recognition.md](./security-cloud-recognition.md) §8。保存に関する確認が済んでから）。

確認スクリプト（`scripts/venue/check_network.py`、#215）を使うと、3〜5・7・8 をまとめて確認できる。表で OK / NG / 未確認 を表示し、終了コード 0（NG なし）/ 1（NG あり）を返す。鍵は環境変数で渡し、表示・ログに出さない。

WSS の HMAC トークンは、次のどちらか一方で渡す（両方は設定しない）。

方法1: 発行済みのトークン（`v1.<kid>.<exp>.<sig>`）を使う。

```powershell
$env:VENUE_WS_TOKEN = "..."
```

方法2: kid と秘密から、スクリプトが実行時に5分トークンを作る。

```powershell
$env:VENUE_WS_KID = "..."
$env:VENUE_WS_SECRET = "..."
```

カメラ・赤外線の鍵と合わせて実行する。

```powershell
$env:VENUE_CAMERA_API_KEY = "..."
$env:VENUE_IR_API_KEY = "..."
python scripts/venue/check_network.py `
  --camera-url http://192.168.10.106 `
  --ir-url http://192.168.10.60 `
  --ws-url wss://<recognition>/ws/frames
```

- `VENUE_WS_TOKEN` と `VENUE_WS_KID`/`VENUE_WS_SECRET` を両方設定した場合は、`VENUE_WS_TOKEN` が優先され、kid/secret からは生成しない。
- 旧 `VENUE_WS_API_KEY` / `CLOUD_API_KEY`（`X-API-Key`）は移行中だけ使う。
- URL を指定しない項目は「未確認」になり、合否には含まれない。鍵が不要なカメラ・赤外線は鍵の環境変数を空にする。
- スクリプトはネットワークを変更しない（確認だけ）。

### 8.3 当日（起動）

- [ ] 起動順: クラウド（DB → backend → front → 認識）→ PC-A の `home-relay` → `home-camera`
- [ ] `home-camera` のログで `cloud connected`、`first frame sent`、`stats ... queue_dropped=0` を確認
- [ ] `home-relay` のログで取得・送信のエラーが無いことを確認
- [ ] ジェスチャーを試し、画面に検出と操作ログが出る
- [ ] Live を開き、「ライブ」と映像・骨格・判定名・信頼度・fps が出る（前日の確認からの再確認）。**同時に開けるのは既定で4人まで**（既定 4 では 5 人目、5 に設定した場合は 6 人目が接続できない）。確認は1台に絞り、終わったら閉じる
- [ ] 管理画面のログインと、赤外線の操作を確認する

### 8.4 当日（ローカル認識への切り替え）

- [ ] 会場 Wi-Fi が不安定・帯域不足なら、**先に `home-camera` を止め**、PC-B のローカル認識へ切り替える（§7、[cloud-recognition.md](./cloud-recognition.md)）
- [ ] 切り替え後、画面に検出が出ることを確認する
- [ ] クラウドに戻すときは、PC-B の認識を止めてから `home-camera` を再起動する

### 8.5 当日（停止・停止忘れの確認）

- [ ] `home-camera` を `Ctrl-C`（クラウド認識の接続を閉じる）
- [ ] `home-relay` を `Ctrl-C`
- [ ] 認識サービスを min 0 / 停止する（`deploy-stop` または `gcloud run services update remo-trace-recognition --region asia-northeast1 --min-instances=0`）
- [ ] Cloud SQL を停止する（`deploy-stop` の `stop`）。**停止忘れが一番高い**
- [ ] 認識が 0 台であることを確認する。`gcloud run services list` だけでは min が分からないため、describe で `minScale` を見る:

  ```bash
  gcloud run services describe remo-trace-recognition --region asia-northeast1 \
    --format='yaml(spec.template.metadata.annotations)'
  # autoscaling.knative.dev/minScale: '0' を確認（空欄なら 0 の既定。不明なら --min-instances=0 を実行）
  ```

- [ ] `gcloud sql instances describe remo-trace-db --format='value(settings.activationPolicy)'` が `NEVER` を確認
- [ ] 画面・Actions の実行履歴に、残っている実行が無いことを確認
- [ ] PC-A の `.env` / 環境変数から鍵を消す（[security-cloud-recognition.md](./security-cloud-recognition.md) §5.1。展示後）

## 9. 注意・未確認

- systemd のユニットは、`systemd-analyze verify` で構文として解釈されることまで確認済み（配置先の実行ファイルが無いため「not executable」の警告のみ）。実機での起動・再起動テストは未確認（実機を操作しないため）。
- カメラのデバイス名（`/dev/video0`）・赤外線コントローラーの IP・クラウド URL は環境ごとに変わる。
- 秘密の値はこの文書にもリポジトリにも書かない。値の登録は軍曹が行う。

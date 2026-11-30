# PAIRゲートウェイの設定・運用ガイド

PAIRゲートウェイは、学内などのプライベート環境で稼働するPAIRの推論機能を、認証付きHTTPSの「PAIRゲートウェイ推論API」として提供します。このガイドはPAIRプライベートクラウドを構成・運用する管理者向けです。利用者には[接続ガイド](pair-gateway-client-guide.md)を案内してください。

PAIRに参加していない利用端末のVS CodeやOpenCodeから、共通DNS名を使ってOpenAI互換APIへ接続できます。PAIRに参加するのはGPUノードです。同じ時点では候補の1台が仮想IPv4アドレス（VIP）を担当し、そのノードのCaddyからローカルのPAIRへ中継します。モデルに応じたGPUノードの選択はPAIRが行います。通常版と貸出版は同じrootを使います。

## 1. 管理者がネットワークを準備する

- DHCP配布範囲の外でVIPを確保し、運用ネットワークのDNSにある共通名のAレコードをVIPへ向けます。候補の有線インターフェースが同じIPv4サブネットとプレフィックス長を使うようにします。
- 候補間でVRRPv3のIPv4マルチキャスト（`224.0.0.18`、IPプロトコル112）、VIPの移動、ARP通知が通ることを確認します。同じVLANで使用中のVRIDを避けます。利用端末側からはVIP宛てTCP 443を許可し、候補のVRRP用VLANへのアクセスを管理します。候補側でTCP 443を入口専用とします。
- VRRPの通知が分断されると複数候補がVIPを持つ場合があります。マルチキャストやVIPの移動を保証できないVLANでは設定を有効化せず、ネットワーク管理者と既存のロードバランサーの利用を検討します。
- 利用端末が信頼するCAから共通DNS名をSANに含む証明書を発行し、秘密鍵は候補ごとに用意します。起動署名用のMOKとは別に管理します。保守コンソールへの物理アクセスを管理できるPCに限り、入口を有効化します。

## 2. 管理者が候補ノードを設定する

Windowsから、登録済み保存先フォルダの直下（既定では `GPU-Linux`）にUTF-8の `pair-gateway.json` を配置します。次は架空の値です。各候補で同じ設定を使い、変更時は `generation` を更新して配布の照合に使います。

```json
{
  "schema": 1,
  "generation": 1,
  "enabled": true,
  "virtual_ipv4": "192.0.2.240/24",
  "dns_name": "pair-lab.example",
  "virtual_router_id": 42,
  "client_ipv4_networks": ["198.51.100.0/24"],
  "readiness_model_ids": ["PAIR-Code", "PAIR-Vision"]
}
```

- `client_ipv4_networks` は候補から見える利用端末側のIPv4送信元をCIDRで列挙します。
- `readiness_model_ids` は候補自身のPAIRの `/v1/models` に表示される公開予定のモデルIDです。うち1つ以上を確認できると候補に入ります。利用者に返される一覧はPAIRが提供する全モデルです。利用者に公開できるモデルだけをクラスタに登録してください。
- 有線インターフェースが複数条件を満たす場合は、同じフォルダに `pair-gateway-node.json` を配置して `{"interface":"enp1s0"}` のように指定します。候補は物理デバイスを持つ有線インターフェースに限定されます。
- 入口を有効にするノードだけに設定と認証情報を配置します。設定ファイルがない場合、無効化した場合、または検証に失敗した場合も、従来のPAIR起動を利用できます。

GPUノードをNormalまたはUnlockで起動した後、管理者が保守コンソールから `/run/pair-gateway-credentials/` に以下の4ファイルを配置します。ディレクトリはroot所有でモード0700、各ファイルはroot所有の通常ファイルで0600とします。管理下の保管先からRAM上へ投入します。

| ファイル | 内容 |
| --- | --- |
| `fullchain.pem` | サーバー証明書と必要な中間証明書。サーバー証明書が先頭 |
| `key.pem` | ノードのサーバー秘密鍵。自動起動用のパスフレーズなしPEM |
| `ca.pem` | サーバー証明書を検証するための信頼するCAのPEM |
| `token.json` | `sha256` と `expires_at` の2項目だけを持つJSON |

### 1.1.6通常版の開発用TTYから別USBを使う

1.1.6通常版の開発用イメージでは `Ctrl`+`Alt`+`F4` でrootシェルを開けます。認証情報を保存したUSBを読み取り専用でマウントし、該当ノード用の4ファイルだけをRAMへコピーできます。`/dev/sdXN` は `lsblk` で確認した実際のパーティションに置き換えます。デバイス名を推測して指定しないでください。

```sh
lsblk -o NAME,FSTYPE,LABEL,SIZE,MOUNTPOINTS
mkdir -p /run/pair-credentials-usb
mount -o ro,nosuid,nodev,noexec /dev/sdXN /run/pair-credentials-usb
install -d -o root -g root -m 0700 /run/pair-gateway-credentials
NODE_DIR=/run/pair-credentials-usb/nodes/gpu-a
for file in fullchain.pem key.pem ca.pem token.json; do
  install -o root -g root -m 0600 -- "$NODE_DIR/$file" /run/pair-gateway-credentials/
done
umount /run/pair-credentials-usb
```

`gpu-a` は生成時に指定したノード名に置き換えます。4ファイルの内容を画面やログへ表示しないでください。アンマウント後に認証情報USBを取り外し、PAIRを起動します。`pair-gateway.json` と任意の `pair-gateway-node.json` は認証情報USBではなく、GPU-Linux USBの登録済み保存先フォルダに置きます。PAIRの終了または再起動で `/run` の認証情報は消去されるため、次回起動時には再コピーします。貸出版にはこのrootシェルを含めません。

利用者トークンには暗号学的乱数32バイトをパディングなしBase64urlで符号化した43文字を使います。 `sha256` はその43文字のASCIIバイト列を改行なしでSHA-256にかけた、小文字の16進64文字です。 `expires_at` はUTC Unix epoch秒の整数です。候補ノードの時計を合わせ、同じハッシュと期限を配ります。トークン原文は別経路で利用者へ渡し、公開文書、USB、登録済みNTFS保存先、モデルフォルダ、台帳、ログ、更新束へ記録しません。

### 起動前に認証情報を照合する

対応版の管理者用シェルで、4ファイルを `/run/pair-gateway-credentials/` に配置した後に実行します。

```sh
python3 /usr/lib/gpu-root/pair-gateway.py credential-preflight
```

登録済みの共通DNS名に対し、ファイルの所有者と権限、トークン一覧の形式と期限、サーバー証明書と鍵の組み合わせ、CAによる証明書の検証を確認します。ゲートウェイの起動やVIPの取得を行わずに照合できます。照合用の一時コピーはRAM上に作り、終了時に除去します。

### 試験用の証明書とトークンを生成する

管理者のLinux環境で、Bash、OpenSSL、Python 3を用意し、リポジトリのルートから実行します。出力先にはアクセスを制限した既存の親ディレクトリの下に新しいディレクトリを指定します。以下は架空の設定例です。

```sh
scripts/make-pair-test-credentials.sh \
  --tokens 30 \
  --token-expiry 2027-03-31 \
  --certificate-days 180 \
  "$HOME/pair-test-credentials" pair-lab.example gpu-a gpu-b
```

`--token-expiry` には、トークンを使える最終日（日本時間）を `YYYY-MM-DD` で指定するか、`+40` のように今日からの日数を指定します。`+40` は今日から40日後の日付の終日まで有効です。省略時は `+7` です。日付指定は今日以降、日数指定は1〜3650日です。出力される `token.json` の `expires_at` は既存形式との互換性を保つためUnix epoch秒で、指定最終日の翌日午前0時（日本時間）を期限として保存します。

`--certificate-days` はノード証明書の有効日数で、省略時は30日、指定範囲は1〜364日です。CA証明書は365日有効として生成するため、ノード証明書がCAより後まで有効にならない範囲に制限しています。トークンとノード証明書の期限は独立して指定できます。

出力先の `nodes/<ノード名>/` に各ノードへ配置する4ファイルが生成されます。公開CA証明書は出力先直下の `ca.pem`、利用者ごとのトークン原文は `students/student-001.txt` 以降です。利用者には各自のファイルの値と公開CA証明書を配ります。暗号化されたCA署名鍵 `ca-signing.key.pem` は管理者の手元に置き、OpenSSLのプロンプトでパスフレーズを入力します。

相対日数を使う例です。

```sh
scripts/make-pair-test-credentials.sh \
  --tokens 30 --token-expiry +40 --certificate-days 180 \
  "$HOME/pair-test-credentials" pair-lab.example gpu-a gpu-b
```

この生成コマンドは、作成する全トークンに同じ期限を設定します。個別の更新には次の管理ツールを使います。既存のCAとノード鍵を使った証明書の再発行は、下記の証明書発行手順で行えます。

### トークンを個別に延長・失効する

管理者の保護領域にある `token.json` と、対象トークンに対応するSHA-256を用意します。通常版の次回構築から、Fedora Liveではスクリプトのパスを `/run/initramfs/live/tools/manage-pair-gateway-tokens.py` に置き換えられます。

```sh
python3 scripts/manage-pair-gateway-tokens.py extend \
  --input /path/to/token.json --output /path/to/token-next.json \
  --sha256 "$TOKEN_SHA256" --until +40
```

`--until` は日本時間の最終日を `YYYY-MM-DD` または `+40` のような日数で指定します。失効には `extend` を `revoke` に替え、`--until` を省きます。最後の1件を失効させる場合は、入口を無効化するか、別の有効なトークンを含む設定へ切り替えます。

出力は新規ファイルです。内容を確認し、各入口候補で使う `token.json` を更新します。1.1.6では、次の起動時に更新済みのファイルを他の3ファイルとともに `/run/pair-gateway-credentials/` へコピーします。稼働中に反映する場合はRAM上のファイルを差し替えて入口サービスを再起動します。延長時は利用者が同じトークンを使えます。

1.1.0用には `--tokens 30` を省略します。その場合は従来の単一トークン形式が生成され、原文は出力先直下の `student-token.txt` に保存されます。複数トークン形式は1.1.1以降で使えます。

### 1.1.1の複数トークン設定

1.1.1では従来の1件形式に加えて、次のように `tokens` 配列に利用者ごとのハッシュと期限を登録できます。以下の値は書式例です。

```json
{
  "tokens": [
    {"sha256": "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa", "expires_at": 1893456000},
    {"sha256": "bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb", "expires_at": 1893542400}
  ]
}
```

各利用者には自分のトークン原文を渡し、すべての入口候補には同じ `token.json` を配置します。個別に失効させるときは該当する項目を配列から取り除き、すべての入口候補の設定を差し替えて入口サービスに反映します。有効期限はトークンごとに判定します。すべて期限切れになると入口候補から外れます。1.1.0のノードを含む構成では、全候補の更新が完了してから配列形式に切り替えます。

### GPUノードを入口候補に追加する

1. 通常の手順でGPU端末を登録します。登録済み保存先に、既存候補と同じ `pair-gateway.json` を置きます。VIP、共通DNS名、VRID、許可する送信元範囲をそろえます。有線インターフェースの指定が必要なら、追加端末用の `pair-gateway-node.json` を作ります。
2. 下記の「証明書発行と照合」の手順で、追加端末専用の鍵とCSRを作成します。既存の演習用CAで、既存候補と同じ共通DNS名の証明書を発行し、CSRと照合します。
3. 追加端末専用の `key.pem` と `fullchain.pem` に、既存候補と同じ `ca.pem` と最新の `token.json` をそろえます。起動後に4ファイルを `/run/pair-gateway-credentials/` に配置し、PAIRを開始します。
4. 追加端末で入口サービスの状態を確認します。稼働中の担当がVIPを持っている場合は、追加端末は待機します。切り替え試験はサービスへの影響が少ない時間帯に行い、既存担当を正常停止して、利用端末から同じURL・CA・トークンでモデル一覧を取得できることを確認します。

### 新しいトークンを追加する

1. 管理者の保護されたLinux環境で、新しいトークン原文を生成します。書き込み先は未使用のファイル名にします。

   ```sh
   (umask 077; set -C; python3 -c 'import secrets; print(secrets.token_urlsafe(32))' > student-new.txt)
   ```

2. 原文を表示せず、改行を除いた値のSHA-256を求めます。期限は日本時間の最終日の翌日午前0時をUnix秒に変換します。日付は実際の期限に置き換えます。

   ```sh
   python3 -c 'import hashlib; from pathlib import Path; print(hashlib.sha256(Path("student-new.txt").read_bytes().rstrip(b"\n")).hexdigest())'
   TZ=Asia/Tokyo date -d '2027-04-01 00:00:00' +%s
   ```

3. 管理者の保管先で既存の `token.json` の作業コピーを作り、`tokens` 配列に新しい `sha256` と整数の `expires_at` の組を追記します。単一形式から切り替える場合は、既存の1件と新規の1件を `{"tokens": [...]}` に入れます。配列形式は1.1.1以降で使えます。既存トークンのハッシュと期限は保持します。
4. 更新した同じ `token.json` を全候補に配布し、次回起動時に使うコピーも更新します。稼働中に反映するときは、待機ノードから順にRAM上のファイルを置き換えて入口サービスを再起動し、待機ノードが復帰してから担当ノードに反映します。全候補への反映後、原文を対象者にだけ渡し、既存トークンと新規トークンの両方で `GET /v1/models` が成功することを確認します。

## 3. PAIRを開始し、利用端末を接続する

1. 管理者は起動メニューからPAIRを開始し、GPUノード同士をペアリングします。入口サービスはCaddy経由の未認証拒否と、ローカルのPAIR APIに公開予定のモデルが見えることを確認します。連続2回の成功でVRRPの選出に参加し、連続2回の失敗で離脱します。復旧した候補は稼働中の担当からVIPを奪いません。
2. 入口だけが起動しない場合は、管理者が `systemctl status gpu-pair-gateway.service` と `journalctl -u gpu-pair-gateway.service` で状態を確認します。設定値、証明書、時計、有線接続、PAIRのモデル一覧を確認します。PAIR稼働中に設定を適用し直すには `systemctl restart gpu-pair-gateway.service` を実行します。認証情報の更新時は待機側と利用端末を同じ世代へ揃えてから担当を交代します。
3. 利用者への案内とクライアントの設定は[PAIRゲートウェイ推論APIへの接続ガイド](pair-gateway-client-guide.md)を参照してください。

公開するのは `GET /v1/models` と `POST /v1/chat/completions` です。接続中の推論ストリームが切れたら、切替後に同じURLで再送します。

## 4. 停止と試験

入口だけを停止する場合は、管理者が `systemctl stop gpu-pair-gateway.service` を実行します。PAIRの終了時にも入口が停止し、VIPを解放して生成済み設定と認証情報の一時コピーを破棄します。投入元の `/run/pair-gateway-credentials/` は管理者が停止後に回収し、再起動でも消去されます。電源操作とUSBの取り外しは従来のメニューと画面案内に従います。

導入時は、通常版と貸出版の起動・root更新、GPUノードの参加と再参加、利用端末側からの一覧・テキスト・画像付き推論とストリーミングを確認します。許可外送信元、期限切れトークン、異なるホスト・経路が拒否されることも確認します。担当の正常停止・電源断・リンク断・PAIR停止ごとに切替時間を記録し、復旧後も同じURLで使えることを確認します。利用者20人相当ではテキストと画像を別々に計測し、入口のCPU・通信量・同時接続数、最初のトークンまでの時間、失敗率を記録します。

参照 [PAIRのルーティング](https://github.com/NVIDIA/Personal-AI-Router/blob/v1.0.0/docs/architecture.mdx#inference-data-flow) · [Caddyの認証連携](https://caddyserver.com/docs/caddyfile/directives/forward_auth) · [Keepalivedの設定](https://www.keepalived.org/documentation/keepalived-conf/) · [VRRP仕様](https://www.rfc-editor.org/rfc/rfc9568.html)

## 1.1.1向けの証明書発行と照合

管理者が管理するLinux環境で、端末用の鍵とCSRを生成できます。新規構築した1.1.1通常版USBでは、Fedora管理環境を起動し、以下のコマンドのスクリプトパスを `/run/initramfs/live/tools/issue-pair-gateway-certificate.py` に置き換えて実行できます。出力先は管理者だけがアクセスできる別の保護領域を指定します。Fedoraの一時領域は再起動で消えるため、再起動をまたぐ作業には管理者が用意した永続領域を使います。

```sh
python3 scripts/issue-pair-gateway-certificate.py request \
  --dns-name pair-lab.example \
  --output /path/to/controlled-storage/node01
```

Fedoraの管理GUIでは「学生向けAPIの端末登録」から「端末鍵と公開CSRを生成」を選びます。管理GUIの実行ユーザーだけがアクセスできる保存先を選ぶと、その下の新しい `pair-gateway-registration` フォルダに出力します。署名担当者へ渡すのは `node.csr.pem` だけです。`key.pem` は生成元の保護領域で管理します。

管理者が演習用の自己署名CAを管理し、各GPU端末から受け取ったCSRに署名します。署名する前に、スタッフが登録した端末とCSRの対応を確認してください。このコマンドはスタッフの管理PCで実行します。CA秘密鍵は同PCのリポジトリ外で管理し、GPU端末、通常版・貸出版USB、rootやstateへコピーしません。証明書のCNと唯一のDNS SANには、管理者が指定した共通DNS名を設定します。

```sh
python3 scripts/issue-pair-gateway-certificate.py issue \
  --dns-name pair-lab.example \
  --csr /path/to/verified-requests/node01.csr.pem \
  --ca-cert /path/to/controlled-ca/ca.pem \
  --ca-key /path/to/controlled-ca/ca-signing.key.pem \
  --output /path/to/issued/node01 \
  --days 30
```

出力先には新規ディレクトリを指定します。生成されるのは `fullchain.pem` と `ca.pem` です。ここでは演習用CAが直接署名するため `fullchain.pem` にはサーバー証明書1枚が入ります。利用者が信頼設定に使うのは選定済みの公開CA証明書です。

返却されたサーバー証明書は、同じメニューの「返却されたサーバー証明書を照合」から確認できます。生成済みの `pair-gateway-registration` フォルダ、事前に信頼したCA証明書、返却されたサーバー証明書の順に選びます。CLIでも照合できます。秘密鍵を保持しない署名担当者は `--node-key` を省略して公開情報だけを照合できます。

```sh
python3 scripts/issue-pair-gateway-certificate.py verify \
  --dns-name pair-lab.example \
  --csr /path/to/controlled-storage/node01/node.csr.pem \
  --ca-cert /path/to/controlled-ca/ca.pem \
  --certificate /path/to/issued/node01/fullchain.pem \
  --node-key /path/to/controlled-storage/node01/key.pem
```

端末で初回登録や証明書更新の結果を保管する場合は、上の `verify` に `--output /path/to/controlled-storage/verified-certificate` を追加します。新規ディレクトリに、照合済みの `fullchain.pem` と `ca.pem` が保存されます。出力指定時は `--node-key` が必須です。更新時は新しい出力先を使い、運用へ反映するまでは現在の証明書を保管します。

手動投入で確認する場合は、照合済みの公開証明書2点、CSRに対応する既存の端末鍵、共通の `token.json` を、上記の手順で起動時のRAM領域に配置します。

### 無人起動の開発試験

無人起動試験版を、Secure Bootを有効にしたまま署名済みNormal UKIで起動します。対象ノードに有効なゲートウェイ設定を置き、初回に管理者が認証情報4ファイルをRAMへ投入します。F4で次を実行すると、認証情報を照合してから、このTPMと現在のPCR 7・11に結び付けた暗号化ファイルを作ります。

```sh
python3 /usr/lib/gpu-root/pair-tpm-credentials.py enroll 2>&1
cp -n /run/gpu-root/pair-gateway-v1.cred /run/gpu-root/ntfs/GPU-Linux/
```

`Created` が表示されてからコピーします。登録先名を変更している場合は `GPU-Linux` を置き換えます。次の起動で、暗号化ファイルをTPMで復号し、rootの指紋、ゲートウェイ設定、証明書とトークン期限を照合してから、認証情報をRAMへ配置します。PAIRが自動開始し、入口の準備が整えばVIPの選出に参加します。

```sh
journalctl -b -u gpu-pair-tpm-credentials.service -u gpu-pair-gateway.service --no-pager 2>&1
```

`Gateway TPM restore passed` が復号・照合の成功です。TPMが利用できない場合や照合に失敗した場合もPAIR本体は起動します。試験版の固定PCRでは起動要素が変わった後に再登録が必要です。承認済み更新をまたぐ署名付きPCRポリシーは今後の工程です。

### Fedoraで登録前に4ファイルを照合する

対応する通常版のFedora管理GUIで「持参した認証情報4ファイルを照合」を選び、共通DNS名、管理USB上の対象ノード用フォルダ、管理者が別経路で確認した公開CA証明書を指定します。証明書と端末鍵の組、共通DNS名、CA、トークンの形式と期限を確認します。照合用のファイルはRAM上の専用フォルダに一時配置し、終了時に削除します。

この操作は登録前の照合です。Fedoraから暗号化して登録するには、承認したPAIR UKIの測定値を使うTPMポリシーが必要です。その方式が使えるまでは、上記の開発試験の手順でPAIRを起動して登録します。

#### FedoraでのTPM暗号化の開発用CLI

PAIR BOOTのイメージを作成する側から、PCR承認用の公開鍵と、その公開鍵ファイルの確認済みSHA-256を受け取ります。対象GPU端末のFedoraで、TPMへアクセスできる管理者が実行します。

```sh
python3 /run/initramfs/live/tools/check-pair-gateway-bundle.py \
  --directory /path/to/node-files --dns-name pair-lab.example \
  --trusted-ca /path/to/approved-ca.pem \
  --policy-public-key /path/to/pcr-policy-public.pem \
  --policy-key-sha256 "$APPROVED_POLICY_KEY_SHA256" \
  --output /path/to/new-output/pair-gateway-v2.cred
```

Fedora側で対象TPMと署名付きPCR 11ポリシーに結び付けた暗号化ファイルを生成します。出力先は新規ファイルです。1.1.10で使う固定PCR形式とは別の開発形式です。実際に使うには、承認済みPAIR UKI向けのPCR署名と、PAIR側の復号処理を組み込んだ試験イメージが必要です。

### Fedora GUIでの認証情報の作成と暗号化

1. 管理用PCでFedora管理GUIの端末登録を開き、「新しいCAとノード別の認証情報を生成」を選びます。共通DNS名、GPUノード名、トークン件数・期限、ノード証明書の有効日数を入力します。管理者だけがアクセスできる保存先を選び、CA鍵のパスフレーズを設定します。
2. 生成した `pair-gateway-credentials/nodes/<ノード名>/` の4ファイルを管理用USBで対象GPU端末へ運びます。CAの秘密鍵と利用者へ配布するトークン原文は管理用PCで管理します。すでにCAを運用している場合は、発行方法で「既存CAとtoken.jsonを使って発行」を選びます。
3. 対象GPU端末でFedora管理GUIの「認証情報をこの端末のTPMで暗号化」を選びます。4ファイルのフォルダ、共通DNS名、承認済みCA証明書、PCRポリシー公開鍵、その公開鍵の確認済みSHA-256を指定します。
4. 管理用USB、または現在のユーザーが安全に書き込める登録済み `GPU-Linux` を保存先として選びます。GUIに表示されたパスを確認して確定すると `pair-gateway-v2.cred` が作られます。同名ファイルがある場合は新しい保存先を選びます。GPU-Linuxが読み取り専用の場合は、Fedoraを正常終了した後にWindowsから暗号化済みファイルを配置します。

### WindowsのPAIR BOOT Managerで複数ノードを準備

1. 対象の各GPU端末でWindowsの候補情報を収集します。管理用Windows PCに収集JSONを集めます。認証情報の準備はFedoraでの台帳登録より先に実行できます。
2. 管理用PCにOpenSSL 3をインストールし、`openssl.exe` をPATHに追加します。PAIR BOOT Managerの「PC情報・認証情報」タブで「PAIR Gateway / 認証情報」を選び、「確認して実行」を押します。対象ノードの収集JSONをまとめて選びます。表示されたWindowsコンピューター名を確認します。同じ名前または同じハードウェアUUIDの候補は、選択を見直してください。
3. 初回は共通DNS名、トークンの件数と期限、証明書の有効日数、CA鍵のパスフレーズを指定します。既存環境にノードを追加するときは「既存CAとtoken.jsonを使用」を選び、管理者が保管しているCA証明書、暗号化されたCA秘密鍵、有効な `token.json` を指定します。
4. 管理用PCのローカルNTFS上の保護されたフォルダを保存先に選びます。新しい `pair-gateway-credentials/nodes/<Windowsコンピューター名>/` にノードごとの4ファイルができます。必要なノードの4ファイルと承認済みPCR公開鍵を管理用USBに入れます。新規発行で生成したCA秘密鍵と利用者配布用のトークン原文は管理用PCに保管します。
5. 対象端末では同じFedora起動中に、端末登録と「認証情報をこの端末のTPMで暗号化」を順に実施します。GPU-Linuxが書き込み可能ならその場で配置でき、読み取り専用なら管理用USBに暗号化済みファイルを保存し、後でWindowsから配置します。

HTTPSの準備確認で `Missing Authority Key Identifier` が出た場合は、更新済みの発行ツールでノード証明書を再発行します。CAが引き続き有効なら「既存CAとtoken.jsonを使用」を選び、発行したノード用の4ファイルを対象端末のTPMで再暗号化します。同じCAとトークンを使う場合、利用者端末側の設定変更は不要です。

Windows同梱GUIは「PC情報・認証情報」タブから開きます。単体Windows版は台帳タブから開きます。Fedora GUIで新しいCAと認証情報を作る場合も、Windowsの候補情報JSONを複数選べます。TPM暗号化とMOK操作は対象端末のFedoraで行い、Windows候補情報の収集はWindowsで行います。台帳管理と新規CAでの認証情報生成は両方のGUIで利用できます。

Windowsの「デバッグ機能を表示」をオンにすると診断タブと診断情報のコピー操作が表示されます。Fedoraでは「デバッグ表示の設定」を開き、「デバッグ機能を表示」をオンにすると環境確認とGPUなし試験登録が表示されます。

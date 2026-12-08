# PAIRゲートウェイの設定・運用ガイド

PAIR Boot USB（ゲートウェイ対応）のPAIRゲートウェイは、学内などのプライベート環境で稼働するPAIRの推論機能を、認証付きHTTPSの「PAIRゲートウェイ推論API」として提供します。このガイドはPAIRプライベートクラウドを構成・運用する管理者向けです。利用者には[接続ガイド](pair-gateway-client-guide.md)を案内してください。

PAIRに参加していない利用端末のVS CodeやOpenCodeから、共通DNS名を使ってOpenAI互換APIへ接続できます。PAIRに参加するのはGPUノードです。同じ時点では候補の1台が仮想IPv4アドレス（VIP）を担当し、そのノードのCaddyからローカルのPAIRへ中継します。モデルに応じたGPUノードの選択はPAIRが行います。通常版と貸出版は同じrootを使います。

## 1. 管理者がネットワークを準備する

- DHCP配布範囲の外でVIPを確保し、運用ネットワークのDNSにある共通名のAレコードをVIPへ向けます。候補の有線インターフェースが同じIPv4サブネットとプレフィックス長を使うようにします。
- 候補間でVRRPv3のIPv4マルチキャスト（`224.0.0.18`、IPプロトコル112）、VIPの移動、ARP通知が通ることを確認します。同じVLANで使用中のVRIDを避けます。利用端末側からはVIP宛てTCP 443を許可し、候補のVRRP用VLANへのアクセスを管理します。候補側でTCP 443をエントリーポイント専用とします。
- VRRPの通知が分断されると複数候補がVIPを持つ場合があります。マルチキャストやVIPの移動を保証できないVLANでは設定を有効化せず、ネットワーク管理者と既存のロードバランサーの利用を検討します。
- 利用端末が信頼するCAから共通DNS名をSANに含む証明書を発行し、秘密鍵は候補ごとに用意します。起動署名用のMOKとは別に管理します。物理アクセスを管理できるPCに限り、エントリーポイントを有効化します。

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
- エントリーポイントを有効にするノードだけに設定と認証情報を配置します。設定ファイルがない場合、無効化した場合、または検証に失敗した場合も、従来のPAIR起動を利用できます。

従来のローカル方式の認証情報は以下の4ファイルで構成します。登録には[対象GPUノードのFedora管理ツールで暗号化する手順](#fedora-guiでの認証情報の作成と暗号化)を使います。新規運用では[設定・トークン一覧のサーバー配布](#設定トークン一覧のサーバー配布)を使用します。

| ファイル | 内容 |
| --- | --- |
| `fullchain.pem` | サーバー証明書と必要な中間証明書。サーバー証明書が先頭 |
| `key.pem` | ノードのサーバー秘密鍵。自動起動用のパスフレーズなしPEM |
| `ca.pem` | サーバー証明書を検証するための信頼するCAのPEM |
| `token.json` | `sha256` と `expires_at` の2項目だけを持つJSON |

利用者トークンには暗号学的乱数32バイトをパディングなしBase64urlで符号化した43文字を使います。 `sha256` はその43文字のASCIIバイト列を改行なしでSHA-256にかけた、小文字の16進64文字です。 `expires_at` はUTC Unix epoch秒の整数です。候補ノードの時計を合わせ、同じハッシュと期限を配ります。トークン原文は別経路で利用者へ渡し、公開文書、USB、登録済みNTFS保存先、モデルフォルダ、台帳、ログへ記録しません。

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

`--until` は日本時間の最終日を `YYYY-MM-DD` または `+40` のような日数で指定します。失効には `extend` を `revoke` に替え、`--until` を省きます。最後の1件を失効させる場合は、エントリーポイントを無効化するか、別の有効なトークンを含む設定へ切り替えます。

出力は新規ファイルです。内容を確認し、各エントリーポイント候補で使う `token.json` を更新します。ローカル方式では、他の認証情報とあわせてFedora管理ツールで再暗号化し、再起動して反映します。サーバー配布方式では署名して公開し、配布情報の取得に成功した次回起動時またはVIP取得時に反映します。延長時は利用者が同じトークンを使えます。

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

各利用者には自分のトークン原文を渡し、すべてのエントリーポイント候補には同じ `token.json` を配置します。個別に失効させるときは該当する項目を配列から取り除き、すべてのエントリーポイント候補の設定を差し替えてエントリーポイントサービスに反映します。有効期限はトークンごとに判定します。すべて期限切れになるとエントリーポイント候補から外れます。1.1.0のノードを含む構成では、全候補の更新が完了してから配列形式に切り替えます。

### GPUノードをエントリーポイント候補に追加する

1. 通常の手順でGPU端末を登録します。登録済み保存先に、既存候補と同じ `pair-gateway.json` を置きます。VIP、共通DNS名、VRID、許可する送信元範囲をそろえます。有線インターフェースの指定が必要なら、追加端末用の `pair-gateway-node.json` を作ります。
2. 下記の「証明書発行と照合」の手順で、追加端末専用の鍵とCSRを作成します。既存の演習用CAで、既存候補と同じ共通DNS名の証明書を発行し、CSRと照合します。
3. 追加端末専用の `key.pem` と `fullchain.pem` に、既存候補と同じ `ca.pem` と最新の `token.json` をそろえます。対象GPUノードのFedora管理ツールで認証情報を暗号化して登録し、PAIRを起動します。
4. 追加端末でエントリーポイントサービスの状態を確認します。稼働中の担当がVIPを持っている場合は、追加端末は待機します。切り替え試験はサービスへの影響が少ない時間帯に行い、既存担当を正常停止して、利用端末から同じURL・CA・トークンでモデル一覧を取得できることを確認します。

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
4. 更新した同じ `token.json` を全候補に配布し、次回起動時に使うコピーも更新します。稼働中に反映するときは、待機ノードから順にRAM上のファイルを置き換えてエントリーポイントサービスを再起動し、待機ノードが復帰してから担当ノードに反映します。全候補への反映後、原文を対象者にだけ渡し、既存トークンと新規トークンの両方で `GET /v1/models` が成功することを確認します。

## 3. PAIRを開始し、利用端末を接続する

1. 管理者は起動メニューからPAIRを開始し、GPUノード同士をペアリングします。エントリーポイントサービスはCaddy経由の未認証拒否と、ローカルのPAIR APIに公開予定のモデルが見えることを確認します。連続2回の成功でVRRPの選出に参加し、連続2回の失敗で離脱します。復旧した候補は稼働中の担当からVIPを奪いません。
2. エントリーポイントが起動しない場合は、設定値、証明書、時計、有線接続、PAIRのモデル一覧を確認します。設定を適用し直すには、PAIRを終了して起動メニューから再開します。認証情報の更新時は待機側と利用端末を同じ世代へ揃えてから担当を交代します。
3. 利用者への案内とクライアントの設定は[PAIRゲートウェイ推論APIへの接続ガイド](pair-gateway-client-guide.md)を参照してください。

公開するのは `GET /v1/models` と `POST /v1/chat/completions` です。接続中の推論ストリームが切れたら、切替後に同じURLで再送します。

## 4. 停止と試験

PAIRを終了するとエントリーポイントも停止し、VIPを解放して生成済み設定と認証情報の一時コピーを破棄します。電源操作とUSBの取り外しは従来のメニューと画面案内に従います。

### VIPの引き継ぎ

ゲートウェイが配布情報を取得・検証できず起動に失敗した場合や、Caddyなどが予期せず終了した場合は、ゲートウェイサービスだけを再起動します。再試行でも起動時に配布情報を取得します。正常稼働中は定期取得しません。PAIRを `Q` で終了すると自動再試行も止まります。

最初の再試行は5〜10秒後です。連続して失敗するごとに待ち時間の範囲を広げ、最長120秒とします。範囲内でランダムに待つため、複数のノードによる再試行が同時に集中しにくくなります。正常に待機するかVIPを取得すると、連続失敗回数をリセットします。待機中は再起動せず、準備確認の失敗や担当時のVIP未取得が約90秒続いた場合に再起動します。管理者がゲートウェイを無効化した場合や、配布情報が全トークンを失効させている場合は停止します。

F3の右下には、再試行までの残り秒数と直前の失敗理由を表示します。配布サーバーへの接続失敗、TLS証明書の検証失敗、HTTPエラー、配布データの期限切れを区別できます。

配布方式では、VIPを取得したノードが `token.json` だけを一度再取得します。署名、対象DNS名、有効期限、世代番号を確認し、検証に通った一覧で認証を更新します。取得または検証に失敗した場合は、取得済みで有効期限内の一覧を使い続けます。直近の失効が反映されるのは次の取得に成功したときです。取得に成功して有効なトークンがなくなった場合は、受付を停止します。VIPやVRIDを含む動作設定はゲートウェイ起動時に取得したものを使います。

VIPを担当するノードは、KeepalivedのVRRPv3で1秒ごとに有線LANへ通知を送ります。待機ノードはこの通知を監視して担当の有無を判断します。選出に参加するには、各候補のローカルHTTPSと公開予定モデルの準備確認が連続2回成功する必要があります。準備確認は5秒間隔で、連続2回失敗すると候補から外れます。

- **正常停止**。PAIRを `Q` で終了するとゲートウェイも停止します。待機ノードが優先度 `0` の終了通知を受け取ると、通常のタイムアウトより早く引き継ぎに進みます。
- **電源断やLAN断**。通知が途絶えると、待機ノードは最後の通知から約3.6秒で担当がいなくなったと判定します。これは通知間隔1秒・優先度100での目安です。利用端末からの接続が回復するまでには、VIPの付与とARP通知の反映も関わります。

全候補の優先度は100なので、複数の待機ノードが同時にVIPを取得することがあります。候補同士に通知が届けば、同じ優先度では通知元の実IPv4アドレスが数値として大きい側が担当に残ります。以前の担当が復帰しても、`nopreempt` により稼働中の担当からVIPを奪い返しません。候補同士のVRRP通知が遮断されると、VIPの重複が続くことがあります。候補間で同じVIP・VRIDを設定し、双方向にVRRP通知が通ることを確認してください。[VRRP仕様の状態遷移](https://www.rfc-editor.org/rfc/rfc9568.html#section-6.4)

導入時は、通常版と貸出版の起動・root更新、GPUノードの参加と再参加、利用端末側からの一覧・テキスト・画像付き推論とストリーミングを確認します。許可外送信元、期限切れトークン、異なるホスト・経路が拒否されることも確認します。担当の正常停止・電源断・リンク断・PAIR停止ごとに切替時間を記録し、復旧後も同じURLで使えることを確認します。利用者20人相当ではテキストと画像を別々に計測し、エントリーポイントのCPU・通信量・同時接続数、最初のトークンまでの時間、失敗率を記録します。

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

### Fedoraで登録前に4ファイルを照合する

対応する通常版のFedora管理GUIで「持参した認証情報4ファイルを照合」を選び、共通DNS名、管理USB上の対象ノード用フォルダ、管理者が別経路で確認した公開CA証明書を指定します。証明書と端末鍵の組、共通DNS名、CA、トークンの形式と期限を確認します。照合用のファイルはRAM上の専用フォルダに一時配置し、終了時に削除します。

この操作は登録前の照合です。Fedoraから暗号化して登録するには、承認したPAIR UKIの測定値を使うTPMポリシーが必要です。続けて、以下のCLIまたはFedoraの管理GUIで暗号化して登録できます。

#### FedoraでのTPM暗号化CLI

PAIR BOOTのイメージを作成する側から、PCR承認用の公開鍵と、その公開鍵ファイルの確認済みSHA-256を受け取ります。対象GPU端末のFedoraで、TPMへアクセスできる管理者が実行します。

```sh
python3 /run/initramfs/live/tools/check-pair-gateway-bundle.py \
  --directory /path/to/node-files --dns-name pair-lab.example \
  --trusted-ca /path/to/approved-ca.pem \
  --policy-public-key /path/to/pcr-policy-public.pem \
  --policy-key-sha256 "$APPROVED_POLICY_KEY_SHA256" \
  --output /path/to/new-output/pair-gateway-v2.cred
```

Fedora側で対象TPMと署名付きPCR 11ポリシーに結び付けた暗号化ファイルを生成します。出力先には新規ファイルを指定します。

1.2.2通常版 r2では、共通鍵フォルダを使う場合はノード名で入力先を指定できます。承認済みSHA-256は、管理側で事前に用意した1行の `sha256sum` 出力ファイルでも指定できます。

```bash
sudo python3 /run/initramfs/live/tools/check-pair-gateway-bundle.py \
  --keys-root "$PAIR_KEYS_ROOT" --cluster "$PAIR_CLUSTER_ID" \
  --dns-name "$GATEWAY_DNS_NAME" --node "$NODE_NAME" \
  --policy-key-sha256-file "$APPROVED_SHA256_FILE" \
  --output-root "$OUTPUT_ROOT"
```

入力先は `PAIR_KEYS_ROOT/clusters/<クラスタID>/gateways/<共通DNS名>/nodes/<ノード名>/` です。事前に作成した出力ルートの下に `<ノード名>/pair-gateway-v2.cred` を生成します。新規ノードディレクトリは `0700`、認証情報ファイルは `0600` を指定して作成します。FATなどではマウント設定が表示上の権限を決めます。出力が管理用USBの場合は、生成したファイルを対象端末の登録済み `GPU-Linux` に配置します。

### Fedora GUIでの認証情報の作成と暗号化

通常版 r2の照合・暗号化画面で「PAIR-keys 共通フォルダ」を使う場合は、ノードをプルダウンから選ぶか、ノード名を直接入力します。暗号化では承認済みSHA-256の入力とファイル選択ができ、共通の出力ルートを選ぶと、CLIと同じノード別パスに生成します。CAとノードファイルを個別に用意する場合は、従来のフォルダ指定も使えます。

1. 管理用PCでFedora管理GUIの端末登録を開き、「新しいCAとノード別の認証情報を生成」を選びます。共通DNS名、GPUノード名、トークン件数・期限、ノード証明書の有効日数を入力します。管理者だけがアクセスできる保存先を選び、CA鍵のパスフレーズを設定します。
2. 生成した `pair-gateway-credentials/nodes/<ノード名>/` の4ファイルを管理用USBで対象GPU端末へ運びます。CAの秘密鍵と利用者へ配布するトークン原文は管理用PCで管理します。すでにCAを運用している場合は、発行方法で「既存CAとtoken.jsonを使って発行」を選びます。
3. 対象GPU端末でFedora管理GUIの「認証情報をこの端末のTPMで暗号化」を選びます。4ファイルのフォルダ、共通DNS名、承認済みCA証明書、PCRポリシー公開鍵、その公開鍵の確認済みSHA-256を指定します。
4. 管理用USB、または現在のユーザーが安全に書き込める登録済み `GPU-Linux` を保存先として選びます。GUIに表示されたパスを確認して確定すると `pair-gateway-v2.cred` が作られます。同名ファイルがある場合は新しい保存先を選びます。GPU-Linuxが読み取り専用の場合は、Fedoraを正常終了した後にWindowsから暗号化済みファイルを配置します。

### WindowsのPAIR BOOT Managerで複数ノードを準備

1. 管理用Windows PCに各GPU端末の候補情報JSONを集め、OpenSSL 3をPATHに追加します。「PC情報・認証情報」タブで「PAIR Gateway / 認証情報」を選び、候補JSONをまとめて選択します。表示されたPC名を確認します。
2. 共通DNS名、配布サーバーのHTTPS URL、ノード証明書の有効日数、パスフレーズ、保存先の親フォルダを入力します。配布URLを `pair-config.example.com:8443` のように入力すると `https://pair-config.example.com:8443/pair` として扱います。配布用HTTPSに独自CAを使う場合は、そのCA証明書も選択します。
3. 初回はCA署名鍵と配布署名鍵の両方を、入力した同じパスフレーズで暗号化します。ノードを追加するときは「既存CAと配布公開鍵を使用」を選び、`ca.pem`、`ca-signing.key.pem`、`distribution-signing-public.pem` がある管理用フォルダを選択します。
4. 「確認して実行」で内容を確認すると、新しい `pair-gateway-credentials/nodes/<Windowsコンピューター名>/` にノード別のファイルができます。対象ノードのフォルダと承認済みPCR公開鍵をFedoraへ持って行き、対象ノードでTPM暗号化します。CA署名用と配布署名用の秘密鍵は管理用PCで保管します。

従来のローカル設定で運用するノードには、`ca.pem`、`fullchain.pem`、`key.pem` と、次の手順で作った `token.json` の4ファイルを用意して登録します。従来の `token.json` を継続利用する場合は、そのファイルを使います。

### WindowsのPAIR BOOT Managerでトークンを発行

1. 同じタブのプルダウンから「トークン管理」を選びます。UTF-8 CSVを選択します。列名は `name` と `email` です。各行には氏名かメールアドレスの少なくとも一方が必要です。予備をCSVに含める場合は、`name` に `dummy-001` などの管理名を入力します。

   ```csv
   name,email
   山田 太郎,taro@example.com
   佐藤 花子,
   ,student@example.com
   dummy-course,
   ```

2. 追加の予備件数と期限を入力し、ローカルNTFS上の保存先の親フォルダを選びます。予備だけを作るときは、CSVを省略して件数を入力します。期限は日本時間で `YYYY-MM-DD` または `+7` の形式で指定します。
3. 「確認して実行」で新しい `pair-gateway-tokens/` が作られます。`recipients/` に個別の配布ファイル、`token-assignments.json` に割り当て台帳、`token.json` にゲートウェイで使うハッシュと有効期限が出力されます。個別ファイルの名前は `氏名 - token.txt` です。氏名が空ならメールアドレスを使い、同名の場合は番号を付けます。ファイル内の `Token:` 行の値が認証に使うトークンです。
4. Classroomで個別配布する場合は、各利用者に対応するファイルだけを配布します。台帳には氏名・メールアドレス・ファイル名・トークンのハッシュが記録されます。配布サーバーへ公開する署名元には `token.json` を使います。

## 設定・トークン一覧のサーバー配布

1.1.16以降の新規登録では、設定とトークン一覧を配布サーバーから取得する方式を使います。1.2.0でこの方式を正式採用します。ゲートウェイを起動するたびに、署名済みの `pair-gateway.json` と `token.json` をHTTPSで取得します。

新規登録時は、`pair-gateway-v2.cred` に配布先と検証に必要な情報を含め、`token.json` は含めません。`GPU-Linux` に `pair-gateway.json` は配置しません。取得済みの設定とトークン一覧は同じOS起動中だけRAMに保持します。旧方式の認証束や既存の `GPU-Linux` に残っているファイルは、配布方式への移行時に確認してください。旧方式に対応しているため、既存の認証束にはトークン一覧が残り得ます。

1. Windowsの管理ツールで鍵を生成する場合は、上記の手順を使います。別途生成する場合は、管理環境で共通DNS名ごとに配布署名用の鍵ペアを用意します。同じDNS名を担当するノードには同じ公開鍵を登録します。管理環境の端末から、新しい保存先を指定して実行します。パスフレーズはOpenSSLのプロンプトで入力します。

   ```bash
   bash scripts/generate-gateway-distribution-key.sh /path/to/new-signing-directory
   ```

   出力の `distribution-signing-public.pem` をノード登録に使います。暗号化された `distribution-signing-private.pem` は配布ファイルの署名用です。

2. ノード登録用のフォルダに `distribution-signing-public.pem` をコピーし、同じフォルダに次の形式で `gateway-distribution.json` を作ります。

   ```json
   {
     "schema": 1,
     "kind": "pair-gateway-distribution",
     "dns_name": "pair-lab.example.com",
     "distribution_base_url": "https://pair-config.example.com/pair"
   }
   ```

   配布サーバーが独自CAのHTTPS証明書を使用する場合は、その公開CA証明書を `distribution-ca.pem` として用意します。省略時はノードのOS標準CAを使います。証明書は配布URLのホスト名で検証します。

3. Windows版管理ツールで発行した各ノードのフォルダには、ノード用HTTPSの `fullchain.pem`、`key.pem`、`ca.pem` と配布設定、配布署名公開鍵、指定時の配布CAが入ります。トークンは「トークン管理」で独立して発行します。すでにノードフォルダに `token.json` が入っていても暗号化できます。配布モードで使うトークン一覧はサーバーから取得します。

4. Fedora側で、上記のノードフォルダを選んで署名付きPCR用の `pair-gateway-v2.cred` を生成し、対象ノードの `GPU-Linux` に配置します。配布署名用の秘密鍵は管理環境に保管します。

5. 管理環境で動作設定の元JSONと、ハッシュ・有効期限を記載したトークン一覧の元JSONを署名します。Unix秒の配布期限を `EXPIRES_AT` に設定します。ゲートウェイ設定の `generation` は署名時の `--generation` と合わせます。変更するファイルの世代番号を増やします。

   ```bash
   python3 scripts/sign-gateway-distribution.py \
     --input source/pair-gateway.json --output publish/pair-gateway.json \
     --dns-name pair-lab.example.com --generation 1 --expires-at "$EXPIRES_AT" \
     --signing-key distribution-signing-private.pem
   python3 scripts/sign-gateway-distribution.py \
     --input source/token.json --output publish/token.json \
     --dns-name pair-lab.example.com --generation 1 --expires-at "$EXPIRES_AT" \
     --signing-key distribution-signing-private.pem
   ```

   `publish/` は事前に作成します。生成された2ファイルを、配布URLの下の `pair-lab.example.com/` に公開します。全トークンを無効化する場合は、世代番号を上げて `{"tokens":[]}` を署名します。

#### WindowsのPAIR Boot Managerで配布用JSONに署名する

「PC情報・認証情報」タブの「配布用JSONの署名」を選びます。共通DNS名、元の `pair-gateway.json` と `token.json`、`distribution-signing-private.pem`、パスフレーズを指定します。動作設定とトークン一覧の世代番号は個別に指定します。動作設定の世代番号は元のJSONと一致させます。配布期限は日本時間の最終日を `YYYY-MM-DD` または `+30` の形式で指定します。

「確認して実行」で、新しい `pair-gateway-signed/<共通DNS名>/` に署名済みの2ファイルが生成されます。出力先には新しい親フォルダを選べます。このDNS名のフォルダを配布サーバーの公開ツールに渡し、公開鍵で照合してから公開します。

期限や署名するデータを変更したファイルは世代番号を上げます。コマンドラインの署名ツールからGUIへ切り替えると、同じ元設定でも署名されるJSONの表現が変わることがあるため、公開済みのファイルを置き換える際は世代番号を上げます。

署名、DNS名、有効期限、世代を検証してからゲートウェイを起動します。同じOS起動中に限り、検証済みの2ファイルをRAMに保持し、取得に失敗した際は期限内の組を使います。OS再起動後は改めて2ファイルを取得します。再起動をまたいだ世代の巻き戻り防止は今後の検証項目です。有効なデータがなければゲートウェイの受付を開始せず、PAIR本体とローカル推論は利用できます。

### HTTPS配布サーバーを起動する

Linuxの配布サーバーでCaddyを使います。公開ルートには管理者が検証した署名済み文書を配置し、Caddyの実行ユーザーには読み取り権限を与えます。TLS証明書と対応するサーバー鍵は公開ルートの外に置きます。配布署名の秘密鍵は署名用の管理環境に保管します。

```bash
export PAIR_DISTRIBUTION_HOST=pair-config.example.com
export PAIR_DISTRIBUTION_ROOT=/srv/pair-gateway/public
export PAIR_DISTRIBUTION_TLS_CERT=/etc/pair-distribution/fullchain.pem
export PAIR_DISTRIBUTION_TLS_KEY=/etc/pair-distribution/key.pem

caddy validate --config config/gateway-distribution/Caddyfile --adapter caddyfile
caddy run --config config/gateway-distribution/Caddyfile --adapter caddyfile
```

公開ルートは事前に作成し、管理者だけに書き込みを許可します。サーバー用TLS証明書には `PAIR_DISTRIBUTION_HOST` のDNS名が必要です。この構成でノードに登録する `distribution_base_url` は `https://pair-config.example.com/pair` です。

配布サーバーに署名済みの2ファイルを搬入し、管理者が信頼した配布署名公開鍵を指定して公開します。

```bash
python3 scripts/publish-gateway-distribution.py \
  --source /path/to/signed-documents --root "$PAIR_DISTRIBUTION_ROOT" \
  --dns-name pair-lab.example.com \
  --public-key /path/to/distribution-signing-public.pem
```

公開ツールは両方の署名とDNS名、有効期限を照合し、公開済みの世代より古いファイルや、同じ世代で内容が変わったファイルを拒否します。Caddyは `/pair/<共通DNS名>/pair-gateway.json` と `/pair/<共通DNS名>/token.json` の取得だけを受け付けます。公開URLにはノードの接続認証を設けていないため、配布先を学内に限る場合は配布サーバーのネットワークで到達範囲を制限します。

#### Docker Composeで起動する

配布サーバーが提示するTLS証明書は事前に用意します。公的CAを使う場合はクライアントのOS標準CAで検証できます。学内CAで発行する場合は、そのCAの公開証明書をノード登録時に `distribution-ca.pem` として指定します。ComposeにはHTTPSサーバーの `fullchain.pem` と `key.pem` を置いたディレクトリを指定します。

```bash
export PAIR_DISTRIBUTION_HOST=pair-config.example.com
export PAIR_DISTRIBUTION_ROOT=/srv/pair-gateway/public
export PAIR_DISTRIBUTION_TLS_DIR=/etc/pair-distribution
export PAIR_DISTRIBUTION_PORT=8443
# PAIR_DISTRIBUTION_CADDY_IMAGE に運用環境で検証済みのCaddyイメージ参照を設定する
docker compose -f config/gateway-distribution/compose.yaml config --quiet
docker compose -f config/gateway-distribution/compose.yaml up -d
```

`PAIR_DISTRIBUTION_CADDY_IMAGE` には使用するイメージのダイジェスト付き参照を設定します。ホスト側ポートの既定は443です。上の例では `https://pair-config.example.com:8443/pair` をノードに登録します。必要に応じて `PAIR_DISTRIBUTION_BIND` に配布ネットワーク側のIPv4アドレスを設定します。

署名済みJSONの公開は、引き続きホスト側で公開ツールを実行します。コンテナは公開ディレクトリとTLSファイルを読み取り専用で参照します。配布署名用の秘密鍵は署名する管理環境に保管します。

#### 専用CAと配布サーバーのHTTPS証明書を作る

手元に配布サーバー用の証明書がない場合は、管理用Linuxの端末で、新しい出力先と配布サーバーのDNS名を指定します。ポート番号はDNS名に含めません。CA秘密鍵のパスフレーズはOpenSSLのプロンプトで入力します。

```bash
bash scripts/generate-gateway-distribution-tls.sh /path/to/new-tls pair-config.example.com
```

- Docker Composeの `PAIR_DISTRIBUTION_TLS_DIR` は、生成した `server/` の絶対パスに設定します。ここにはHTTPS用の `fullchain.pem` と `key.pem` が入ります。Caddyが起動時に読み取れるようにします。
- PAIR Boot Managerの「配布サーバのCA（任意）」には `public/distribution-ca.pem` を指定します。
- `ca/ca.key.pem` は暗号化したCA秘密鍵です。管理環境で保管し、サーバーやGPUノードに配布するのは上記の対応するファイルだけです。サーバー証明書の有効期間は365日です。

## PAIR-keys のフォルダ構成

管理ツールでは、管理PCにある既存の `PAIR-keys` フォルダを指定できます。複数のクラスタや配布サーバーを管理する場合は、識別子ごとに次のように保管します。

```text
PAIR-keys/
  clusters/<クラスタID>/gateways/<共通DNS名>/
    ca.pem
    ca-signing.key.pem
    distribution-signing-public.pem
    distribution-signing-private.pem
    nodes/<ノード名>/
      fullchain.pem
      key.pem
  distribution-servers/<配布サーバーID>/
    ca/ca.key.pem
    server/
      fullchain.pem
      key.pem
    public/distribution-ca.pem
  tpm-policy/<ポリシーID>/
    pcr-policy-public.pem
    pcr-policy-private.pem
  boot-signing/
    secure-boot.cert.pem
    gpu-module-signing.key.pem
```

`nodes/<ノード名>/` には、上の2ファイルに加えて、ノード登録に使う公開証明書・配布署名公開鍵・配布設定が入ります。同じ起動イメージを承認するクラスタではPCR署名鍵を共用できます。各版の `tpm2-pcr-signature.json` は、その版の構築フォルダに置きます。

Windowsでは「PAIR-keys 共通フォルダ」と「クラスタID」を入力します。対象の共通DNS名のフォルダがあれば、既存CAと配布公開鍵を読み込みます。ノード追加時は、新しいノードの認証情報を出力する別の保存先を指定し、既存の鍵を保持します。初回発行で鍵とノード別ファイルを共通フォルダ内に作る場合は、保存先の欄を空欄にします。独自CAを使う配布サーバーは、配布サーバーIDを指定すると対応する公開証明書を読み込みます。配布用JSONの署名画面では、秘密鍵の欄を空欄にすると対象ゲートウェイの配布署名鍵を選びます。

Fedoraでは、証明書の照合、認証情報の確認・暗号化で「PAIR-keys 共通フォルダ」を選ぶと、ゲートウェイのCAとPCRポリシー公開鍵の場所が決まります。暗号化時は、承認済み公開鍵のSHA-256も入力します。実機へ持ち込む際は、ノード認証情報と必要な公開証明書・公開鍵を管理用媒体に用意します。CA秘密鍵、配布署名秘密鍵、PCR署名秘密鍵は管理PCに保管します。個別ファイルを指定する従来手順も使えます。

CLIでは `PAIR_KEYS_ROOT` に共通フォルダの絶対パス、`PAIR_CLUSTER_ID` にクラスタIDを指定できます。ゲートウェイはコマンドの共通DNS名で選びます。`PAIR_TPM_POLICY_ID` を省略すると `pair-boot` が選ばれます。配布TLS生成スクリプトをホスト名だけで呼ぶ場合は `PAIR_DISTRIBUTION_SERVER_ID` を指定します。配布署名鍵生成スクリプトを引数なしで呼ぶ場合は `PAIR_GATEWAY_DNS` も指定します。CLIの生成スクリプトを使う場合は出力先の親フォルダを先に作成します。

WindowsのローカルNTFSに共通フォルダを置くと、Windowsからはドライブ文字で、同じPCのWSLからは `/mnt/c/Users/<ユーザー名>/PAIR-keys` などで指定できます。WSL側のフォルダを参照する場合のWindowsパスは `\\wsl.localhost\<ディストリビューション名>\home\<ユーザー名>\PAIR-keys` です。Windows管理ツールでの新規鍵の書き出し先にはローカルNTFSを使用します。

# 署名鍵とSecure Boot

MOK登録に使う公開鍵（証明書）およびモジュール署名に使う秘密鍵のペアは、**利用するPCの管理者（あるいは管理者の許諾の元で利用者）が作成**してください。秘密鍵はPCのセキュリティ上極めて重要です。USB媒体やリポジトリ、共有ストレージ等には絶対に配置せず、適切なアクセス制限を設けた安全な場所で**適切に管理**してください。構築ツールはMOK登録を自動実行しません。

構築時と同じPython 3.11以上を使います。以下は `python3` の例です。Conda環境ではactivateして `python` に読み替えてください。

## 署名鍵を用意する

OpenSSLのあるLinuxで、repoとUSBの外にある管理された保管先を選びます。次の絶対パスは自分の保管先に変更してください。親ディレクトリは事前に用意し、まだ存在しない鍵専用ディレクトリを指定します。**このコマンドは利用者本人が端末で実行します。**

```sh
python3 scripts/create-signing-key.py \
  --directory /path/to/controlled-storage/pair-boot-signing
```

OpenSSLが秘密鍵のパスフレーズを尋ねます。秘密鍵・パスフレーズをGit、チャット、USB、root.imgに置かないでください。証明書の有効期間と更新・失効・バックアップは運用に合わせて決めます。

スクリプトはRSA 3072bit、有効期間3650日、SHA-256の証明書を作ります。秘密鍵はOpenSSLの既定の暗号化を使い、保存ディレクトリを0700、作成時umaskを077とします。既存ディレクトリやリンクを拒否します。失敗時は途中の出力を保持するので、再試行前に利用者が保管先を確認してください。USB上かどうかの自動判定は行わないため、保管先の選択は利用者が確認します。

公開証明書を表示する例：

```sh
openssl x509 -inform DER -in /path/to/controlled-storage/pair-boot-signing/module-signing.cert.der \
  -noout -subject -dates -fingerprint -sha256
```

秘密鍵は所有者だけが読める通常ファイルとします。`scripts/sign-gpu-modules.py` はrepo外の秘密鍵とDER証明書を指定して、構築済みmoduleのコピーに署名します。暗号化鍵のパスフレーズは所有者が安全な入力方法で `KBUILD_SIGN_PIN` に渡します。コマンドラインやログへ直接書きません。署名前のモジュールの準備は [build.ja.md](build.ja.md) に従います。

## 構築したmoduleへ署名する

6つの未署名moduleとDebianのsign-fileが揃った後、利用者がリポジトリのルートで実行します。対話端末でパスフレーズを入力します。コマンドの引数やログへパスフレーズを書かないでください。

```sh
python3 scripts/sign-gpu-modules.py \
  --key /path/to/controlled-storage/pair-boot-signing/module-signing.key.pem \
  --cert /path/to/controlled-storage/pair-boot-signing/module-signing.cert.der \
  --purpose production --prompt --output build/signed-modules
python3 scripts/verify-signed-module-bundle.py build/signed-modules
```

`--prompt` は対話端末を要求し、パスフレーズを署名ツールの `KBUILD_SIGN_PIN` として一時的に渡します。署名スクリプト終了時に環境変数を消去または元の状態へ戻します。パスフレーズはファイルへ保存しません。安全に設定した既存の `KBUILD_SIGN_PIN` を使う場合は `--prompt` を省略できます。

署名処理は元moduleを保持し、コピーへ署名します。名前・kernel/driver版、元payloadの不変、選択した証明書によるCMS署名を検証します。確認済みの公開証明書と署名manifestは出力束に含め、秘密鍵はコピーしません。利用者による署名から最終イメージ生成・検査までの実行を確認済みです。署名束だけではUSB生成に必要な他のファイルは揃いません。

## 対象PCへ登録する

通常版USBでは、MOK登録用の公開証明書を `GPU-LOGS/signing-cert.der` に置きます。貸出版を使うPCのMOK登録も通常版で行います。秘密鍵はUSBへコピーしません。

Fedoraの管理GUIで証明書と登録状態を確認し、未登録なら登録申請します。利用者が決める一時パスワードは次のMokManagerでの承認用で、Linuxのログインパスワードではありません。再起動後にMokManagerで承認し、その後Fedoraで登録済みか確認します。

moduleに署名しただけでは対象kernelが信頼する状態にはなりません。PCごとに公開証明書の登録が必要です。証明書を変更すると再登録が必要になる場合があります。共有鍵を使う場合はその鍵を信頼する全PCへ影響するため、管理者が更新・失効を管理します。

参照：https://docs.kernel.org/admin-guide/module-signing.html 、https://wiki.debian.org/SecureBoot

## 1.1.1向けの起動成果物の署名・照合

次の手順は、組み立て前の通常版・貸出版それぞれの `usb-tree` を管理者が検証するためのものです。EFI起動ファイル、GRUB設定、kernel、initramfs、MASTERのメタデータと `root.img` を署名対象にします。媒体ごとに起動メニューやMASTERのUUIDが異なるため、両版は個別に署名します。

```sh
python3 scripts/boot-integrity-manifest.py prepare \
  --tree build/workspace-1.1.1/appliance-standard/usb-tree \
  --version 1.1.1 --profile standard \
  --output build/workspace-1.1.1/boot-integrity-standard.json
```

管理者が、repoや媒体の外で管理する承認用鍵を使って署名します。以下のパスは例です。署名先には未使用のファイル名を指定してください。OpenSSLのパスフレーズ入力は管理者の端末で行います。

```sh
openssl cms -sign -binary -md sha256 -nocerts -outform DER \
  -signer /path/to/controlled-storage/release-signer.pem \
  -inkey /path/to/controlled-storage/release-signer.key.pem \
  -in build/workspace-1.1.1/boot-integrity-standard.json \
  -out build/workspace-1.1.1/boot-integrity-standard.sig
```

信頼する署名者の公開証明書は、検査対象ツリーとは別の経路で管理します。検査時には、承認する版と媒体種別も指定します。署名または成果物が一致しなければ停止します。[OpenSSL CMSの署名と検証](https://docs.openssl.org/3.5/man1/openssl-cms/)

```sh
python3 scripts/boot-integrity-manifest.py verify \
  --tree build/workspace-1.1.1/appliance-standard/usb-tree \
  --version 1.1.1 --profile standard \
  --manifest build/workspace-1.1.1/boot-integrity-standard.json \
  --signature build/workspace-1.1.1/boot-integrity-standard.sig \
  --trusted-signer /path/to/controlled-storage/release-signer.pem
```

この検査の対象は構築時の成果物です。起動時の認証、稼働中の書き換え防止、端末内の `state.img`・設定・TPMポリシーの保護は別工程です。TPMを使う無人運用を有効化する前に、これらを起動・更新経路に組み込んで確認します。

### 構築用の試験構成でMASTERの承認を必須にする

署名済みの本番用モジュール束を使って `scripts/build-root-appliance.py` で共通rootを構築する際に、`--boot-integrity-signer /path/to/controlled-storage/release-signer.pem` を追加します。この公開証明書がinitramfsに組み込まれます。承認に使う秘密鍵は引き続き管理者の保管先に置きます。

構築後に、下記の手順でdm-verityデータを配置してから、上記の `prepare`、管理者によるCMS署名、`verify` を実行します。照合に成功したmanifestと署名だけを、組み立て前の `usb-tree/gpu-linux/` にそれぞれ `boot-integrity.json`、`boot-integrity.sig` として配置してから、`scripts/validate-appliance.py` で検証します。貸出版にrootを再利用しても、貸出版の起動メニューとMASTERメタデータに対して個別の承認が必要です。

この試験構成では、initramfsがMASTER上の署名と承認されたメタデータを確認し、rootとstateの初期イメージを照合してからNTFSの書き込み準備へ進みます。端末側で選択した `root.img` も、マウント前に署名済みメタデータのサイズとSHA-256で照合します。署名済みMASTERにdm-verityデータがない場合は起動を停止します。継続運用には、起動中のinitramfs自体を先に認証する経路、rootの読み取り専用化と稼働中の整合性検査、設定保護、TPMの復号条件が必要です。

### dm-verityの構築時検証

`veritysetup` を使える構築環境では、次のコマンドでMASTERの `root.img` に対応する検証用ハッシュイメージとルートハッシュを生成できます。出力先には新しいディレクトリを指定します。

```sh
python3 scripts/boot-integrity-manifest.py prepare-verity \
  --tree build/workspace-1.1.1/appliance-standard/usb-tree \
  --output build/workspace-1.1.1/verity-standard
```

署名済みMASTERを使用する媒体では、生成した `root.verity` と `root.verity.json` を公開署名者を組み込んだ試験用 `usb-tree/gpu-linux/` に置き、上記の `prepare`、署名、照合を実行します。manifest生成時にrootとハッシュイメージをユーザー空間で照合し、両ファイルを署名対象に含めます。

起動時にinitramfsは署名済みのルートハッシュとハッシュイメージを照合し、ハッシュイメージを一時領域に保持します。端末側の `root.img` を読み取り専用のdm-verityデバイス経由でマウントします。PAIRの一時ファイルはtmpfsに置き、ホームと推論キャッシュは従来のstateを使います。一連の起動・推論・停止は実機での検証が必要です。initramfs自体を先に認証する経路とTPMによる自動復号は引き続き開発中です。

### 無人起動に向けた起動状態の確認

対応版では、`/run/gpu-root/state.json` の `boot_observation` に、UEFIのSecure BootとSetup Mode、dm-verityでのrootマウント、TPMリソースマネージャーデバイスの検出結果を記録します。UEFI変数が読めない場合は `null` です。管理者用シェルから、この項目だけを確認できます。

```sh
python3 -c 'import json; print(json.load(open("/run/gpu-root/state.json"))["boot_observation"])'
```

この記録は実機での診断に使います。認証情報の自動復号には、起動要素を測定し、承認した状態でのみ鍵を解放するTPM側のポリシーが必要です。マザーボード交換やTPM初期化は別端末として扱い、1.2.0では以前の暗号化データの復旧を対象外とします。

### 無人起動で認証する範囲

署名済みMASTERの照合は、initramfs内の検証コードが実行された後に始まります。無人起動には、その検証コードを含むinitramfsと、起動モードを選ぶカーネル引数まで事前に認証できる起動経路が必要です。

候補は、カーネル、initramfs、固定コマンドラインをまとめた署名済みEFI実行ファイル（UKI）です。通常起動とUnlockで必要な引数を洗い出し、モードごとに承認できる形にします。登録先の選択は署名済みの起動コード側で台帳を照合する設計とし、USBの更新で起動要素が変わる場合は、新しい測定値を承認してから切り替えます。

認証情報登録から起動処理へ渡すファイルは `key.pem`、`fullchain.pem`、`ca.pem`、`token.json` です。手動試験では管理者がRAMに投入し、無人起動では承認済み起動状態でのみTPM保護領域からRAMに展開する構成を目指します。UKIの構築・起動試験とTPMの鍵解放は今後の工程です。

#### NormalモードのUKI試作

`scripts/prepare-pair-uki-inputs.py` は、信頼する公開証明書で署名済みMASTERとdm-verityデータを照合し、Normal用の固定カーネル引数を版別workspaceへ出力します。UKI試作用のツール、EFIスタブ、Python依存の版・URL・SHA-256は `inputs/pair-uki-tools.json` に固定しています。取得したパッケージはsha256を照合してから作業領域へ展開します。

`ukify build` には照合済みの `boot/vmlinuz`、`boot/initramfs.img` と、出力した `normal.cmdline` を渡します。`--config=/dev/null` を使い、ホストの署名設定を読み込みません。UKIのPE署名は管理者が実施します。この署名には、実機のSecure Boot経路でEFI実行ファイルの署名を検証できる鍵を使います。

1.1.8の成果物から作った試作品は約198 MiBです。現行の64 MiB ESPに収まらないため、配布への組み込みでは格納場所とshim／GRUB経由での読み込みを検証します。Unlock用の端末別GPU指定、署名済みPCRポリシーと認証情報の解放も、通常版・貸出版で個別に確認します。

#### TPMの自動復号を試す

TPM試験機能を含む開発イメージでは、署名済みNormal UKIで起動し、F4から次を実行します。登録するのは固定の試験データです。

```sh
python3 /usr/lib/gpu-root/pair-tpm-probe.py enroll 2>&1
cp -n /run/gpu-root/pair-tpm-probe.cred /run/gpu-root/ntfs/GPU-Linux/
```

保存先名が異なる端末では `GPU-Linux` を登録済みのフォルダ名に置き換えます。正常終了後、同じ署名済みNormal UKIで起動すると、起動時のサービスが試験データの復号を試みます。F4で次を確認します。

```sh
journalctl -b -u gpu-pair-tpm-probe.service --no-pager 2>&1
```

`TPM probe passed: test value decrypted` を期待します。試験は端末のTPMと現在のPCR 7・11を固定条件として使うため、測定値が変わる更新をまたいだ承認には、別途署名済みPCRポリシーが必要です。開発ビルドへの組み込みには `--debug-console --tpm-probe-packages <取得先>` を指定します。使用するパッケージは `inputs/tpm-probe-inputs.json` に固定しています。

#### 署名付きPCRポリシーの開発経路

`prepare-pair-uki-inputs.py` はUKIに埋め込むカーネル引数に、署名済みMASTERが承認するrootのSHA-256を加えます。この引数がある起動では、initramfsはMASTER署名とdm-verityデータを確認し、rootの指紋が指定値と一致する場合にだけ進みます。

Fedoraで作成した `pair-gateway-v2.cred` が登録先にある場合、無人起動試験用の復号サービスは、rootを指定したUKIと `/run/systemd/tpm2-pcr-signature.json` を要求します。署名付きPCR形式であることを確認してから、TPMに復号を要求します。復号・照合に失敗した場合は認証情報を配置せず、PAIR本体を通常どおり起動します。v2が見つからない場合は従来の固定PCR試験形式を読み込みます。

次の構築工程では、復号サービスが動く起動段階のPCR 11測定値を承認し、署名をUKIに組み込んで、上記のファイルへ展開されることを確認します。

#### 共通スクリプトで実行する試験ビルドの署名

1.1.11 SBAT＋tmux版の構築では、PCRポリシー、UKI、起動整合性マニフェストをそれぞれ `scripts/signing/` の `sign-pcr-policy.sh`、`sign-uki.sh`、`sign-boot-integrity.sh` で署名できます。署名の順序はPCRポリシー、UKI、起動整合性マニフェストです。各署名に必要な入力が構築工程で用意された時点で実行します。

`BUILD_DIR` に対象ビルドのフォルダを設定します。ビルドごとの入出力名は、その中の `signing-paths.conf` が指定します。鍵を保管するフォルダは、PCRポリシーの場合は `PCR_POLICY_DIR`、UKIとマニフェストの場合はそれぞれの署名に対応する `SIGNING_DIR` に設定します。使用する変数を `export` してから、リポジトリのルートで該当するスクリプトを Bash で実行します。PCR署名を別のPCで行う場合は、構築時の署名用アーカイブに同梱されたスクリプトを使います。

共通処理はリポジトリの `scripts/signing/` で管理します。次版用の作業領域には入出力の設定 `signing-paths.conf` と、その版のPCR測定ファイル・署名出力を用意し、共通スクリプトを再利用します。

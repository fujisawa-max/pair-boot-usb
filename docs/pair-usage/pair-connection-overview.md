# PAIR・PAIR Boot USB・PAIRゲートウェイの関係

研究室や授業でGPUノードの推論を使うには、学生のノートPCを **PAIRクラスタに参加させる方法**と、**PAIRゲートウェイ推論APIに接続する方法**があります。どちらでもGPUノードのモデルを使えます。

[全体の接続図](../../README.ja.md#pairクラスタとゲートウェイの接続)では、PAIR Boot USB（ゲートウェイ対応）で起動したGPUノードと、方式A・Bの学生PCの関係を示しています。

ゲートウェイ候補を複数台に設定した場合、学生は同じ共通DNS名を使い、共有IP（VIP）を持つノードが要求を受け付けます。

- **PAIR（NVIDIA PAIR）**は、クラスタで利用できるモデルを探し、推論要求を処理できるノードへ振り分けます。各GPUノードでは実際の推論を推論エンジンとGPUが行います。
- **PAIR Boot USB**は、対応するGPU搭載PCを起動し、PAIRが動くLinux環境を立ち上げるための媒体です。ゲートウェイとして設定したノードでは、PAIRとあわせてゲートウェイも起動します。
- **PAIRゲートウェイ**は、共通DNS名で **PAIRゲートウェイ推論API** を提供します。HTTPSで受け付けた要求のトークンを確認し、そのノード上のPAIRに渡します。PAIRは必要に応じて別のGPUノードへ推論を中継します。

## 学生が接続するときの違い

|  | 方式A　ノートPC上でPAIRを使う | 方式B　PAIRゲートウェイ推論APIを使う |
| --- | --- | --- |
| ノートPCで用意するもの | PAIRと、VS Codeなどの推論対応アプリ | VS CodeなどのOpenAI互換API対応アプリ |
| 最初の設定 | 管理者が案内するノードとペアリングしてクラスタに参加する | 管理者が案内するAPIのURL、トークン、モデルIDを設定する。案内があれば公開CA証明書も登録する |
| アプリの接続先 | 自分のノートPC上で動くPAIR。例は `http://127.0.0.1:8080/v1` | 共通DNS名のゲートウェイ。例は `https://pair-lab.example.com/v1` |
| ノートPCの扱い | PAIRクラスタのメンバーとして表示される | クラスタ外のAPI利用端末として接続する |

**管理者からAPIのURLとトークンが案内されている場合は方式B**です。学生のアプリは、管理者が案内するネットワークからゲートウェイに接続します。PAIR Boot USBは、GPUノードの起動に使います。


## 学生PCが増えたときのクラスタ構成

方式Aでは、同じクラスタに参加した学生ノートPCから、周囲のGPUノードが提供するモデルを利用できます。利用するモデルや要求に応じて、PAIRが処理できるノードへ推論を振り分けます。

### 方式A　学生PCもPAIRクラスタに参加

```mermaid
flowchart TB
    subgraph Direct["PAIRクラスタ・同じネットワークセグメント"]
        AG01["GPU 01"]
        AS01["学生PC 01"]
        AG02["GPU 02"]
        AG03["GPU 03"]

        AS02["学生PC 02"]
        AG04["GPU 04"]
        AS03["学生PC 03"]
        AG05["GPU 05"]

        AG06["GPU 06"]
        AG07["GPU 07"]
        AS04["学生PC 04"]
        AS05["学生PC 05"]

        AS06["学生PC 06"]
        AG08["GPU 08"]
        AG09["GPU 09"]
        AG10["GPU 10"]

        AG01 <--> AS02
        AG01 <--> AG04
        AS01 <--> AG04
        AS01 <--> AS03
        AG02 <--> AS03
        AG02 <--> AG05
        AG03 <--> AG05
        AG03 <--> AS02

        AS02 <--> AG06
        AG04 <--> AG07
        AS03 <--> AS04
        AG05 <--> AS05

        AG06 <--> AS06
        AG06 <--> AG08
        AG07 <--> AG08
        AG07 <--> AG09
        AS04 <--> AG09
        AS04 <--> AG10
        AS05 <--> AG10
        AS05 <--> AS06
    end

    classDef gpu fill:#e0edff,stroke:#385f93,color:#142e4d
    classDef student fill:#fff0d6,stroke:#98682e,color:#513413
    class AG01,AG02,AG03,AG04,AG05,AG06,AG07,AG08,AG09,AG10 gpu
    class AS01,AS02,AS03,AS04,AS05,AS06 student
```

双方向の線はPAIRのノード間通信の例です。

### 方式B　学生PCはクラスタ外から接続

```mermaid
flowchart LR
    subgraph GPUOnly["PAIRクラスタ・同じネットワークセグメント"]
        BG01["GPU 01"]
        BG02["GPU 02"]
        BG03["GPU 03"]
        BG04["GPU 04"]
        BG05["GPU 05"]
        BG06["GPU 06"]
        BG07["GPU 07"]
        BG08["GPU 08"]
        BG09["GPU 09"]
        BG10["GPU 10<br/>PAIRゲートウェイ"]

        BG01 <--> BG04
        BG01 <--> BG05
        BG02 <--> BG04
        BG02 <--> BG06
        BG03 <--> BG05
        BG03 <--> BG06
        BG04 <--> BG07
        BG05 <--> BG07
        BG05 <--> BG08
        BG06 <--> BG08
        BG06 <--> BG09
        BG07 <--> BG10
        BG08 <--> BG10
        BG09 <--> BG10
    end

    BS01["学生ノートPC 01"]
    BS02["学生ノートPC 02"]
    BS03["学生ノートPC 03"]
    BS04["学生ノートPC 04"]
    BS05["学生ノートPC 05"]
    BS06["学生ノートPC 06"]
    ConfigServer["ゲートウェイ情報配布サーバ"]

    BG10 <-.- BS01
    BG10 <-.- BS02
    BG10 <-.- BS03
    BG10 <-.- BS04
    BG10 <-.- BS05
    BG10 <-.- BS06
    BG10 -. HTTPSで設定・トークン一覧を取得 .-> ConfigServer

    classDef gpu fill:#e0edff,stroke:#385f93,color:#142e4d
    classDef student fill:#fff0d6,stroke:#98682e,color:#513413
    classDef gateway fill:#ddf4ed,stroke:#287464,color:#123f37
    class BG01,BG02,BG03,BG04,BG05,BG06,BG07,BG08,BG09 gpu
    class BS01,BS02,BS03,BS04,BS05,BS06 student
    class BG10 gateway
```

実線はクラスタ内のPAIR通信を示します。点線の矢印はHTTPSの要求先を示します。学生ノートPCはGPU 10のゲートウェイに推論を要求し、ゲートウェイは起動時に配布サーバから設定とトークン一覧を取得します。

この例で方式Aを使うと、PAIRのノード一覧にはGPUノード10台と、推論を提供せず利用だけする学生PC6台が表示されます。学生PCが増えるほど、推論を提供するGPUノードを一覧から見分けにくくなります。この運用上の課題を解消するために、方式Bでは学生PCをクラスタの外に置きます。学生はゲートウェイ経由で同じGPUノードのモデルを使え、クラスタのノード一覧はGPUノード10台で構成されます。

## Wi-Fiなどから接続するとき

学生のノートPCがWi-Fiなどで接続し、PAIRのGPUノードと同じネットワークセグメントに参加できない場合、この構成ではPAIR経由でクラスタを利用できません。管理者から案内されたネットワークから、**PAIRゲートウェイ推論APIへHTTPSで接続**してください。そのネットワークからゲートウェイの共通DNS名に到達できることが条件です。

GPUノードや学生のノートPCを増やしたとき、一部のノートPCがクラスタにうまく参加できない事例がありました。原因は未特定で、PAIR本体の問題か、その場所のWi-Fiまたはネットワーク環境の問題かは分かっていません。

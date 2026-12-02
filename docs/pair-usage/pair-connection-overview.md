# PAIR・PAIR Boot USB・PAIRゲートウェイの関係

研究室や授業でGPUノードの推論を使うには、学生のノートPCを **PAIRクラスタに参加させる方法**と、**PAIRゲートウェイ推論APIに接続する方法**があります。どちらでもGPUノードのモデルを使えます。

```mermaid
flowchart LR
    subgraph Students["学生のノートPC"]
        direction TB
        A["方法A<br/>VS Codeなどのアプリ → ノートPC上のPAIR"]
        B["方法B<br/>VS Codeなどのアプリ"]
    end

    subgraph Cluster["管理者が運用するPAIRクラスタ"]
        direction TB
        subgraph Entry["ゲートウェイ担当のGPUノード"]
            G["PAIRゲートウェイ"]
            P["PAIR"]
            M1["推論エンジン＋GPU"]
        end
        subgraph Worker["別のGPUノード"]
            Q["PAIR"]
            M2["推論エンジン＋GPU"]
        end
        G -->|このノード上のPAIRに渡す| P
        P --> M1
        P <-->|PAIRのノード間通信| Q
        Q --> M2
    end

    USB["PAIR Boot USB<br/>GPUノードを起動する媒体"]
    A -->|クラスタ参加後にPAIR同士で通信| P
    B -->|共通DNS名へHTTPS＋トークン| G
    USB -. 起動 .-> Entry
    USB -. 起動 .-> Worker

    classDef direct fill:#e0edff,stroke:#385f93,color:#142e4d
    classDef gateway fill:#ddf4ed,stroke:#287464,color:#123f37
    classDef boot fill:#fff0d6,stroke:#98682e,color:#513413
    class A,P,Q direct
    class B,G gateway
    class USB boot
```

実線は推論の要求を渡す経路、点線はGPUノードの起動を示します。図では2台を例にしています。ゲートウェイ候補を複数台に設定した場合、学生は同じ共通DNS名を使い、共有IP（VIP）を持つノードが要求を受け付けます。

- **PAIR（NVIDIA PAIR）**は、クラスタで利用できるモデルを探し、推論要求を処理できるノードへ振り分けます。各GPUノードでは実際の推論を推論エンジンとGPUが行います。
- **PAIR Boot USB**は、対応するGPU搭載PCを起動し、PAIRが動くLinux環境を立ち上げるための媒体です。ゲートウェイとして設定したノードでは、PAIRとあわせてゲートウェイも起動します。
- **PAIRゲートウェイ**は、共通DNS名で **PAIRゲートウェイ推論API** を提供します。HTTPSで受け付けた要求のトークンを確認し、そのノード上のPAIRに渡します。PAIRは必要に応じて別のGPUノードへ推論を中継します。

## 学生が接続するときの違い

|  | 方法A　ノートPC上でPAIRを使う | 方法B　PAIRゲートウェイ推論APIを使う |
| --- | --- | --- |
| ノートPCで用意するもの | PAIRと、VS Codeなどの推論対応アプリ | VS CodeなどのOpenAI互換API対応アプリ |
| 最初の設定 | 管理者が案内するノードとペアリングしてクラスタに参加する | 管理者が案内するAPIのURL、トークン、モデルIDを設定する。案内があれば公開CA証明書も登録する |
| アプリの接続先 | 自分のノートPC上で動くPAIR。例は `http://127.0.0.1:8080/v1` | 共通DNS名のゲートウェイ。例は `https://pair-lab.example.com/v1` |
| ノートPCの扱い | PAIRクラスタのメンバーとして表示される | クラスタ外のAPI利用端末として接続する |

**管理者からAPIのURLとトークンが案内されている場合は方法B**です。学生のアプリは、管理者が案内するネットワークからゲートウェイに接続します。PAIR Boot USBは、図のGPUノードを立ち上げる側で使います。


## Wi-Fiなどから接続するとき

学生のノートPCがWi-Fiなどで接続し、PAIRのGPUノードと同じネットワークセグメントに参加できない場合、この構成ではPAIR経由でクラスタを利用できません。管理者から案内されたネットワークから、**PAIRゲートウェイ推論APIへHTTPSで接続**してください。そのネットワークからゲートウェイの共通DNS名に到達できることが条件です。

GPUノードや学生のノートPCを増やしたとき、一部のノートPCがクラスタにうまく参加できない事例がありました。原因は未特定で、PAIR本体の問題か、その場所のWi-Fiまたはネットワーク環境の問題かは分かっていません。

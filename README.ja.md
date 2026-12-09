<div align="center">

# feishu-muse-bridge

[English](README.md) · [简体中文](README.zh-CN.md) · **日本語**

Feishu(飛書)のボットを Muse につなぎます。Feishu でボットに話しかける、または @メンションすると、Muse が返信します。

[![CI](https://github.com/ysenman/feishu-muse-bridge/actions/workflows/ci.yml/badge.svg)](https://github.com/ysenman/feishu-muse-bridge/actions/workflows/ci.yml)
[![バージョン](https://img.shields.io/github/v/release/ysenman/feishu-muse-bridge?label=%E3%83%90%E3%83%BC%E3%82%B8%E3%83%A7%E3%83%B3)](https://github.com/ysenman/feishu-muse-bridge/releases)
[![ライセンス](https://img.shields.io/badge/%E3%83%A9%E3%82%A4%E3%82%BB%E3%83%B3%E3%82%B9-MIT-blue)](LICENSE)
![Python](https://img.shields.io/badge/Python-3.10%2B-3776AB?logo=python&logoColor=white)

[機能](#機能) · [MuseとFeishuの連携](#museとfeishuの連携) · [動作方式と制限](#動作方式と制限) · [デプロイ](#デプロイ) · [内部構造](#内部構造) · [よくある質問](#よくある質問) · [コントリビュート](#コントリビュート) · [Issue を報告する](https://github.com/ysenman/feishu-muse-bridge/issues/new/choose)

</div>

---

チャットのほかに、ファイルの送受信、PDF の内容の読み取り、音声メッセージの送信、クラウドドキュメントと Bitable(多次元テーブル)の読み書き、タスクとリマインダーの作成、グループ告知の管理、メッセージの転送もできます。

> Feishu は Lark の中国版です。このプロジェクトは現在、Feishu 中国版のみに対応しています。

## 機能

| 機能 | 説明 |
|---|---|
| 個別チャットとグループチャット | 個別チャットではそのまま返信し、グループではボットを @メンションします。`ALLOWED_OPEN_IDS` で利用者を制限できます |
| 切断からの復旧 | ハートビートの監視、ゲートウェイの自動再起動、起動時の過去 24 時間分のメッセージの回収。[切断からの復旧](#切断からの復旧)を参照 |
| メッセージキュー | `message_id` で重複を除き、5 分以上前のメッセージは破棄します(ゲートウェイ再起動時の再処理を防ぐため)。同じグループは順番に処理します。返信の前にまず担当を確保し、送信に失敗したら印を付けて再試行します。[キューの信頼性](#キューの信頼性)を参照 |
| 転送メッセージ | 転送された内容をすべて読み取り、1.5 秒以内に続けて届いたメッセージをまとめて処理し、返信は 1 回だけにします |
| 引用返信 | メッセージに返信したとき、引用された内容も worker に渡します |
| 処理中の表示 | worker が処理を始めると元のメッセージに Typing リアクションを付け、返信後に外します |
| 長い返信 | 4000 文字を超える返信は自動で分割し、@メンションは最初の部分にだけ付けます。短い返信はテキスト、長い返信はカードで送ります |
| 画像、ファイル、音声、動画 | 受信も送信もできます。1 ファイル 30 MB まで。送信に失敗したときは代わりにテキストで知らせます |
| PDF | 受信した PDF をダウンロードして Muse に渡し、内容を読み取ります。8 MB ほどの PDF で動作を確認しています |
| 音声メッセージ | Muse は音声メッセージを送れ、Feishu で正常に受信・再生できます |
| ドキュメント | Feishu 公式 API で Markdown をドキュメントに変換し、作成後に自動であなたへ共有します。ドキュメントのコメントにも対応します |
| タスク | 作成(リマインダーは 1 つまで。先に期限の設定が必要)、検索、更新、完了、サブタスク |
| グループ管理 | グループの作成、メンバーの追加、グループの解散、告知の読み書き |
| Wiki、ドライブ、Bitable | Wiki を使うには、ボットをスペースのメンバーに追加する必要があります。Wiki 検索は user_access_token でしか使えません |
| チャット履歴 | 1 件のメッセージの取得や、直近のメッセージの一覧表示 |
| 権限チェック | `check_scopes.py` が、付与済みの権限と未付与の権限を機能別に一覧表示します |
| エラー処理 | 統一したエラー形式(code と log_id 付き)。明確に再試行できるエラーコードだけを再試行します |

## MuseとFeishuの連携

このプロジェクトが行うのは、メッセージの受け渡しと Feishu API の呼び出しだけです。考えるのは Muse です。Feishu は入口と結果の置き場所(チャット、ドキュメント、タスク、Bitable、グループ)を担い、Muse は理解、読み取り、生成、判断を担います。次の組み合わせがすでに使えます。

| Feishu でやること | Muse がすること | 結果が置かれる場所 |
|---|---|---|
| PDF を送る | ダウンロードして文字レイヤーを抽出し、内容を読んで、要望に合わせて要約したり質問に答えたりする | チャットのテキスト返信。長い内容は自動でカードにして送る |
| 画像やスクリーンショットを送る | 画像を開き、文字を読み取って、画面の内容を説明する | テキスト返信 |
| 動画を送る | 最大 8 フレームを抽出して内容を説明する(音声は聞けない) | テキスト返信 |
| 「明日の午後 3 時に会議があると教えて」と言う | 時刻を解釈し(UTC+8)、タイトル、期限、事前リマインダーに分ける | リマインダー付きの Feishu タスク。既定ではあなたに割り当てる |
| 「ドキュメントを作って、…を書いて」と言う | 要望どおりに Markdown の本文を書く。表が含まれるときは、表は作れないと知らせる | Feishu ドキュメント。自動であなたに共有され、返信にリンクが付く |
| 最近のチャット履歴を読むよう頼む | メッセージを読んで要点を自分でまとめる | テキスト返信。頼めばドキュメントにも書く |
| メッセージを 1 件または複数転送する | まず全文を読み取り、1.5 秒以内に続くメッセージを 1 回の処理にまとめる | 返信は 1 回だけ |
| ファイル、画像、音声を頼む | Muse が内容(画像、音声、ドキュメントなど)を生成し、`send_image.py` や `send_file.py` で送る | チャットの画像、ファイル、音声メッセージ(WebP は先に PNG へ変換。1 ファイル 30 MB まで) |
| 資料の整理や情報の記録を頼む | Bitable、Wiki、ドライブを読み書きする | 対応するテーブル、Wiki のノード、ドライブのファイル |
| グループの作成や告知の投稿を頼む | グループを作り、メンバーを追加し、告知を書く(グループの削除には `--confirm` が必須) | Feishu のグループ |
| 権限エラー(99991672) | エラーを読み、足りない権限と有効にする場所を知らせる。同じ問題は 5 分間に 1 回だけ通知する | チャットのテキストメッセージ |

### つなぎ方

- **必要なときだけ起動**:hook は普段はごく軽いスクリプトを動かすだけで、トークンを消費しません。新しいメッセージが来たときだけ Muse を起こすので、長期間つないだままにできます。
- **1 つのプロンプトで複数のツール**:`hooks/feishu-new-message.prompt.md` に、メッセージの種類と対応するスクリプトをルールとして書いてあり、Muse がどれを使うか判断します。新しい機能を足すには、通常はスクリプトを 1 つ書いて、プロンプトに 1 行足すだけです。
- **読み取りと書き込みを分離**:メッセージの読み取りとファイルのダウンロードはローカルのスクリプトで行います。Feishu への書き戻しは必ず `queue_api.py` を通し、まず担当を確保し、送信してから完了にし、失敗したら再試行できます。プロンプトでは、認証情報を読むときに表示しないよう Muse に求めています。
- **自己復旧**:ウォッチドッグは切断を見つけると、まず自分でサービスを再起動し、直らないときだけ Muse を起こして調べさせます。復旧後の通知は 1 回だけです。
- **Muse 自身の定期タスクからも使える**:これらのスクリプトは独立したコマンドラインツールです。Muse に既にある定期タスク(たとえば毎朝のブリーフィング)から `send_card.py` や `send_image.py` を呼べば、結果を Feishu に送れます。

### 制約

- 返信は非同期で、通常は 1 分以内です。即時の返信が必要な用途には向きません。
- 受信した音声メッセージの内容は理解できず、動画の音声は聞こえません。詳しくは[動作方式と制限](#動作方式と制限)を参照してください。
- ボットは既定で `ALLOWED_OPEN_IDS` に含まれる人だけに応答し、グループでは @メンションが必要です。
- Muse の判断が正しいとは限りません。削除や外部への送信を伴う操作は、まず内容を復唱させてから確認することをおすすめします。

## 動作方式と制限

Muse には、外部のプログラムがメッセージを押し込めるチャット用のインターフェースがなく、Feishu 用のコネクタもありません。そのためこのプロジェクトは非同期のキューを使います。

1. `gateway.py` が Feishu の長時間接続でメッセージを受け取り、ローカルの SQLite に保存します。
2. Muse の hook が 5 秒ごとにキューを確認し、新しいメッセージがあれば worker を起こします。
3. worker が返信を書き、ローカルの `queue_api.py` を呼び出し、ゲートウェイが Feishu へ送り返します。

メッセージを送ってから返信が届くまでは、通常 1 分以内で、ほとんどは worker の起動に使われます。即時の返信が必要なら、この方式は向きません。

そのほかの制限:

- Muse は電話をかけたり、リアルタイムの音声通話をしたりできません。Feishu はボットに通話やストリーミングの API を公開していません。
- Muse は音声メッセージを送れ、Feishu で正常に受信・再生できます。受信した音声メッセージは文字起こしされないため、Muse は内容を理解できません。必要なら faster-whisper などの音声認識(STT)を自分で追加してください。
- 動画は抽出したフレーム(最大 8 枚)だけが見え、音声は聞こえません。
- Feishu 中国版のみに対応しています。`.env` の `FEISHU_DOMAIN` は予約項目で、コードはまだ読み込んでいません。

## 動作要件

- Python 3.10 以上(開発には 3.12 を使用)
- `ffmpeg` と `ffprobe`。動画のフレーム抽出と、音声・動画の長さの取得に使います。システムのパッケージマネージャーで入れてください(例:`sudo apt install ffmpeg`)
- 自社開発の企業アプリを作成して公開できる Feishu アカウント。長時間接続は自社開発アプリでのみ使え、ストアアプリでは使えません
- 常時起動しているマシン。自分の PC、VPS、Muse の VM のどれでも構いません。`queue_api.py` はローカルだけで待ち受けるため、Muse の worker はゲートウェイと同じマシンで動かす必要があります

## デプロイ

### 1. Feishu アプリを設定する

1. [Feishu オープンプラットフォーム](https://open.feishu.cn)で自社開発の企業アプリを作成し、「ボット」機能を追加します。
2. 「権限管理」で必要な権限を有効にします。完全な一覧は、機能別に `check_scopes.py` に書かれています。
   - メッセージの送受信(必須):`im:message`、`im:message.p2p_msg:readonly`、`im:message.group_at_msg:readonly`、`im:message:send_as_bot`、`im:resource`、`im:message:readonly`、`im:message:recall`、`im:message.reactions:read`、`im:message.reactions:write_only`、`contact:user.base:readonly`
   - ドキュメント:`docx:document`、`docx:document:create`、`docx:document:readonly`、`docx:document.block:convert`、`drive:drive`、`drive:drive:readonly`、`drive:permission`、`docs:document.comment:read/create/update`
   - タスク:`task:task:read`、`task:task:write`(または `task:task:writeonly`)
   - グループ:`im:chat:create`、`im:chat`、`im:chat:readonly`、`im:chat:read`、`im:chat:update`、`im:chat.members:read`、`im:chat.announcement:read`、`im:chat.announcement:write_only`
   - Wiki と Bitable:`wiki:wiki` 関連の権限と `bitable:app`(新しい名前は `base:*`)。Wiki を使うには、ボットをスペースのメンバーにも追加する必要があります。
3. 「イベントとコールバック」で「長時間接続でイベントを受信する」を選び、`im.message.receive_v1` を追加します。`im.message.message_read_v1` は任意です。
4. 「バージョン管理とリリース」でバージョンを作成して公開します。権限やイベントを変えるたびに再公開が必要で、管理者の承認後に有効になります。権限を有効にしただけで公開しないと、API は 99991672 を返し続けます。
5. 「認証情報と基本情報」で App ID と App Secret をコピーします。次の手順で使います。

### 2. インストール

```bash
git clone https://github.com/ysenman/feishu-muse-bridge.git
cd feishu-muse-bridge
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env
```

次に `.env` を編集します。

| 変数 | 説明 |
|---|---|
| `FEISHU_APP_ID` / `FEISHU_APP_SECRET` | Feishu アプリの認証情報 |
| `ALLOWED_OPEN_IDS` | ボットの利用を許可する open_id。複数ならカンマで区切ります。空の場合は誰でも使えるため、本番での利用はおすすめしません |
| `FEISHU_OWNER_OPEN_ID` | あなた自身の open_id。新しいドキュメントは既定でこの人に共有され、タスクとサブタスクもこの人に割り当てられます |
| `FEISHU_DM_CHAT_ID` | あなたとボットの個別チャットの chat_id。ゲートウェイが起動時に取りこぼしたメッセージを回収するのに使い、`forward.py` と `read_history.py` も既定でこれを使い、`chat.py` は個別チャットの誤削除を防ぐのにも使います。空の場合は回収を行いません |
| `QUEUE_API_KEY` | キュー API の秘密鍵。十分に長いランダムな文字列にしてください。空の場合、`queue_api.py` は起動を拒否します。ローカルでのデバッグ時だけ `QUEUE_API_ALLOW_NO_AUTH=1` を設定して許可します |
| `QUEUE_DB` / `QUEUE_API_HOST` / `QUEUE_API_PORT` | 既定値は `messages.db`、`127.0.0.1`、`8765`。通常は変更不要です |
| `DOWNLOAD_DIR` | ダウンロードしたファイルの保存先。既定は `./downloads` |
| `FEISHU_BOT_OPEN_ID`(任意) | ボット自身の open_id。@メンションの解析時にボットを除外するために使います。なくても動作します |
| `FEISHU_USER_ACCESS_TOKEN`(任意) | Wiki 検索とタスク検索にだけ必要で、OAuth で取得します |

open_id や chat_id を手に入れる一番簡単な方法は、先にゲートウェイを起動し、Feishu でボットにメッセージを 1 件送って、`messages.db` の `open_id` と `chat_id` の列を見ることです。Feishu の連絡先 API で open_id を調べることもできます。

### 3. 起動と動作確認

```bash
bash start.sh
curl -s http://127.0.0.1:8765/health   # {"ok": true} が返る
```

Feishu でボットに「こんにちは」と送ります。ゲートウェイのログに `im.message.receive_v1` が出て、`messages.db` に `status=new` の行が 1 件増えるはずです。`muse_poll` でキューを直接見ることもできます。

```bash
export PYTHONPATH="$(pwd)"
./.venv/bin/python -m feishu_bridge.tools.muse_poll
./.venv/bin/python -m feishu_bridge.core.check_scopes   # 権限もあわせて確認
./.venv/bin/python -m feishu_bridge.core.doctor        # 読み取り専用の自己診断:設定、サービス、hook、権限
```

この段階では、ボットはまだ返信しません。手順 5 で hook を設定してからです。

### 4. systemd で常駐させる(推奨)

`start.sh` で起動したプロセスは、マシンを再起動すると消えます。長期間動かすなら systemd に任せてください。

```bash
bash systemd/install.sh   # root または sudo が必要
systemctl status feishu-gateway feishu-queue-api
```

インストールスクリプトがテンプレート内の `@BRIDGE_DIR@` をリポジトリの実際のパスに置き換えるので、リポジトリはどこに置いても構いません。サービスは `Restart=always` で設定されており、プロセスのクラッシュやマシンの再起動のあとに自動で立ち上がります。マシンを移すときは、リポジトリをもう一度 clone してインストールスクリプトを再実行するだけです。

### 5. hook を登録する

Muse の hook は、定期的に動く軽量なスクリプトです。普段はトークンを消費せず、条件を満たしたときだけ worker を起こします。このプロジェクトでは 2 つ使います。

| hook | スクリプト | プロンプト | 間隔 |
|---|---|---|---|
| `feishu-new-message` | `hooks/feishu-new-message.sh` | `hooks/feishu-new-message.prompt.md` | 5 秒 |
| `feishu-bridge-watchdog` | `hooks/feishu-bridge-watchdog.sh` | `hooks/feishu-bridge-watchdog.prompt.md` | 30 秒 |

Muse に次の手順で登録させてください。

1. 2 つの `.sh` スクリプトを Muse の hook スクリプト用ディレクトリ(既定は `~/hooks/scripts/`)に置きます。スクリプトは、リポジトリが `~/workspace/feishu-muse-bridge` にあるものとして動きます。別の場所に置く場合は、環境変数 `FEISHU_BRIDGE_DIR` を設定してください。
2. hook 登録 API で 2 つの hook を作成します。id、スクリプトのパス、間隔は上の表のとおりに入れ、worker のプロンプトには対応する `.prompt.md` ファイルの全文を使います。
3. 新しく作った hook は、既定では無効です。まず dry run を 1 回行い、silent が返れば(理由は "feishu bridge healthy" または "no new feishu message")スクリプトに問題はないので、有効にします。

`feishu-new-message` のプロンプトには、ファイル、タスク、ドキュメント、コメント、転送、グループ、カード、Wiki、Bitable など、あらゆる種類のメッセージの処理方法と、権限が足りないときにユーザーへ何と伝えるかがすでに書かれています。

hook のない環境では、定期ジョブで代用できます。3〜5 分ごとに `GET /queue/new` を呼び、返信を書いたら `X-Api-Key: <QUEUE_API_KEY>` ヘッダー付きで `POST /queue/<id>/reply` を呼びます。結果は同じですが、返信は遅くなります。

## 内部構造

### アーキテクチャ

```
Feishu クライアント
  → Feishu クラウド
  → gateway.py(lark-oapi の長時間接続。im.message.receive_v1 を購読)
  → messages.db(SQLite のキュー:重複排除、5 分以上前の古いメッセージの破棄、同じグループは順番に処理)
  → hook feishu-new-message(5 秒ごとにキューを確認し、新しいメッセージがあるときだけ worker を起こす)
  → Muse worker:メッセージを読み、返信を書き、POST /queue/<id>/reply
  → queue_api.py(127.0.0.1:8765)→ gateway.py がメッセージを送信
  → Feishu クラウド → ユーザー
```

もう 1 つ、ウォッチドッグの hook `feishu-bridge-watchdog` があり、30 秒ごとにサービスと長時間接続のハートビートを確認します。サービスが止まっていれば自分で再起動し、再起動できないときだけ agent を起こします。下の[切断からの復旧](#切断からの復旧)を参照してください。

### 切断からの復旧

ゲートウェイのプロセスが動いていても、長時間接続がつながっているとは限りません。そのため、プロセスの確認に加えて、ハートビートと回収の仕組みがあります。

- **ハートビート**:ゲートウェイは接続状態を `wss_status.json` に書き込みます。オンラインかどうか、最後のハートビートと最後にイベントを受け取った時刻、直近の回収結果が含まれます。オンライン中は 30 秒ごとにハートビートを更新します。
- **ウォッチドッグ**:毎回、unit ファイル、サービスの状態、キュー API の `/health` を確認してから、ハートビートを見ます。ハートビートが 180 秒更新されない、またはファイルが存在しない場合は切断とみなし、ゲートウェイを再起動します。
- **切断の記録**:ウォッチドッグは hook の state に、切断ごとの開始時刻と原因を記録します。復旧後、切断が 60 秒を超えていたら、worker を 1 回起こして、どれだけ止まっていたか、メッセージを回収できたかを Feishu で知らせます。60 秒以内の切断では通知しません。直らないときは、agent を起こすのは 10 分間に最大 1 回で、修復中は通知を送らず、復旧後に 1 通だけ送ります。
- **最新の通知だけを残す**:復旧通知は `send_outage_notice.py` が送ります。先に新しい通知を送り、送信に成功してから前回の通知を撤回します。前回の message_id は `last_outage_notice.json`(実行時の状態で、`.gitignore` に入っています)に記録されます。撤回に失敗したものは撤回待ちの一覧に残り、次回の実行時に再試行されます。そのため 1 日に何度切断しても Feishu に残るのは最新の通知だけで、最悪の場合でも、新旧 2 通が一時的に並ぶだけです。Feishu は 24 時間以内に送ったメッセージしか撤回できないため、それより古い通知は残り、再試行もされません。
- **マシンの入れ替え**:マシンの入れ替え中はウォッチドッグも止まっているため、復旧後に切断の経過は見えません。そのときは unit ファイルがないことに気づいて unit を再インストールしてサービスを起動し、ハートビートファイルにある最後のハートビートから切断時間を見積もります。60 秒を超えていれば、同じように復旧通知を送り、原因は `vm-replaced` と記録します。
- **起動時の回収**:ゲートウェイは起動するたびに、HTTP API で過去 24 時間のメッセージを取得し、切断中に取りこぼしたものをキューに入れます。`message_id` で重複を除き、キューに 24 時間以内の同じ文面のメッセージがあれば、再送信後にもう一度答えないようスキップします。個別チャットでは先に `FEISHU_DM_CHAT_ID` の設定が必要で、グループでは、ボットを @メンションしたメッセージだけを回収します。回収するのは 1 つのチャットにつき直近 5 件までで、それより古いものは回収できません。

この仕組みには 2 つの制限があります。24 時間より古いメッセージと、1 つのチャットで 5 件を超える古いメッセージは回収できないため、再送が必要です。また、ウォッチドッグはゲートウェイと同じマシンで動いているため、マシン自体が落ちたり入れ替えられたりするとウォッチドッグも止まり、マシンが戻ってから回収することになります。切断時間は、最後のハートビートからの見積もりしかできません。

### キューの信頼性

- **担当の確保**:worker は返信の前に `POST /queue/<id>/claim` を呼び、メッセージを `processing` にします。同じメッセージを 2 回確保しようとすると 409 が返るので、2 つの worker が両方で返信することはありません。確保から 5 分たっても返信がなければ、hook がメッセージを `new` に戻します。
- **送信してから完了にする**:`POST /queue/<id>/reply` はまず返信を Feishu へ送り、すべて成功してから `done` にします。送信に失敗したときは `send_failed` にして、理由を `send_error` 列に記録し、502 を返します。hook は `send_failed` のメッセージをもう一度起こすので、worker が再試行できます。
- **途中からの再送**:長い返信は分割して送り、送信済みの数を `sent_chunks` に記録します。再試行では、まだ送っていない部分から続けるため、最初からやり直すことはありません。
- **停滞の通知**:同じメッセージが 3 回続けて起こされても処理が終わらないと、hook の payload に `stuck: true` が付きます。worker はまずそれを飛ばして後のメッセージを処理し、そのあとで停滞の原因をユーザーに伝えてください。
- **入力の検証**:`reply_text` が文字列でない、空である、20000 文字を超えている場合、あるいは `id` が数字だけでない場合は、400 を返します。
- **転送の重複排除**:10 分以内に同じ転送が再度届いても、スキップします。記録は `forwarded_flushed` テーブルに保存され、ゲートウェイを再起動しても有効です。
- **同時書き込み**:`messages.db` は WAL モードで、busy_timeout は 10 秒です。キューへの追加でロックが衝突したら 3 回再試行します。WAL により `messages.db-wal` と `messages.db-shm` の 2 つのファイルが増えます(どちらも `.gitignore` に入っています)。バックアップするときは、先に `PRAGMA wal_checkpoint(TRUNCATE)` を実行するか、この 2 つのファイルも一緒にコピーしてください。
- **自動クリーンアップ**:ゲートウェイは起動するたびに、30 日より前の `done` のメッセージを削除し(`new`、`send_failed`、`processing` は対象外)、7 日より前の動画フレームのディレクトリ(名前は `<ファイル名>_frames_*` の形で、1 時間以内に変更されたものは削除しない)も片付けます。フレームのディレクトリは手動でも片付けられます:`python -m feishu_bridge.tools.prune_old_frames [--days 7] [--dry-run]`。メッセージの削除は元に戻せません。残しておきたい場合は、先に `messages.db` をバックアップしてください。

### ディレクトリ構成

すべての Python モジュールは `feishu_bridge/` パッケージにあり、`python -m feishu_bridge.<パッケージ>.<モジュール>` で実行します。実行前に `PYTHONPATH` をリポジトリのルートに設定してください(`start.sh`、systemd、hook ではすでに設定済みです)。

| モジュール | 用途 |
|---|---|
| `core/gateway.py` | Feishu の長時間接続。メッセージをキューに入れ、テキスト、ファイル、カードを送る。起動時にデータベースの移行、古いデータの整理、取りこぼしの回収を行う |
| `core/queue_api.py` | ローカルのキュー API:`GET /queue/new`、`POST /queue/<id>/claim`、`/renew`、`/reply`、`/health` |
| `core/feishu_api.py` | 共通モジュール:tenant token、統一エラー形式、エラーコードに応じた再試行 |
| `core/feishu_util.py` | 返信の分割、Markdown リンクの処理、宛先 ID の解析 |
| `core/path_guard.py` | 送信ファイルのパスの許可リスト:`outgoing/`、ダウンロードディレクトリ、システムの一時ディレクトリだけを許可し、`.env` やデータベースなどは常に拒否する |
| `core/maintenance.py` | バックグラウンドの保守:ログのローテーションと、残った Typing リアクションの削除 |
| `core/doctor.py` | 読み取り専用の自己診断。項目ごとに OK / WARN / FAIL を出力する。ファイルは変更せず、メッセージも送らず、秘密情報も表示しない |
| `core/check_scopes.py` | アプリにどの権限が付いているかを確認する |
| `send/send_file.py` / `send/send_image.py` | ファイル、動画、音声、画像を送る(WebP は先に PNG へ変換) |
| `send/send_card.py` | カードメッセージを送る。短い返信はテキスト、長い返信はカードで送る |
| `send/typing_indicator.py` | 元のメッセージに Typing リアクションを付ける・外す。処理中であることを示す |
| `send/recall_message.py` | ボット自身が送ったメッセージを撤回する(24 時間以内) |
| `send/send_outage_notice.py` | 切断からの復旧通知を送り、送信に成功してから前回の通知を撤回する。Feishu には最新の 1 通だけが残る |
| `tools/muse_poll.py` | キューのメッセージを表示する。デバッグ用で、Muse は呼び出さない |
| `tools/mention.py` | @メンションの書式処理(テキストとカードの 2 種類) |
| `tools/fetch_resource.py` | メッセージ内の画像、ファイル、動画、音声をダウンロードする。ダウンロード中にサイズを数え、30 MB を超えたらすぐに中止し、ディスクには書き込まない |
| `tools/extract_pdf.py` / `tools/extract_video.py` | PDF の文字レイヤーと動画のフレームを抽出する(PDF の内容の読み取りは Muse が行う)。動画のフレーム抽出では ffprobe を 30 秒、ffmpeg を 300 秒に制限し、タイムアウトするとエラーで終了する |
| `tools/prune_old_frames.py` | 動画のフレーム抽出で残った古いディレクトリを片付ける。ゲートウェイの起動時に 1 回自動で実行され、手動でも実行できる |
| `tools/create_task.py` / `tools/task.py` | タスクの作成(リマインダー 1 つまで)。タスクの検索、更新、完了、サブタスクの管理 |
| `tools/create_doc.py` | ドキュメントを作成して Markdown を書き込む。既定であなたに共有する |
| `tools/doc_comments.py` | ドキュメントのコメント |
| `tools/chat.py` | グループの作成、メンバーの追加、グループの解散、告知の読み書き |
| `tools/forward.py` | 転送、まとめて転送、撤回 |
| `tools/read_history.py` / `tools/read_context.py` | チャット履歴の読み取り。同じ会話の直近のメッセージを文脈として読み取る。`/clear` で区切れる |
| `tools/wiki.py` / `tools/drive.py` / `tools/bitable.py` | Wiki、ドライブ、Bitable |
| `tools/group_assistant.py` | グループアシスタント:@メンションでのタスク作成とグループ議事録のためのデータ取得とローカル圧縮 |
| `tools/intent_classifier.py` | 各メッセージに意図のラベルを付ける(記録のみで、ルーティングは変えない) |
| `tools/fast_path.py` | ファストパス:天気などの決まったコマンドは、Muse を起こさずスクリプトが直接返信する。カードの確認アクションの実行も担当する |
| `tools/get_weather.py` / `tools/get_market.py` | ボットのメニューが使う天気と市況の取得スクリプト |
| `hooks/` | 2 つの hook のスクリプトと worker のプロンプト |
| `systemd/` | systemd のサービステンプレートとインストールスクリプト |
| `MENU.md` | ボットのメニューと定型文の対応 |
| `research/feishu-muse-skill-draft.md` | worker 向けの操作マニュアルの草稿。スクリプトの使い方と Feishu API の落とし穴を含む |

## セキュリティ

- `.env` はすでに `.gitignore` に入っています。コミットしないでください。App Secret、トークン、`QUEUE_API_KEY` は、`.env` かサーバーの環境変数にだけ置いてください。
- `ALLOWED_OPEN_IDS` は、まず自分だけにしてください。
- `messages.db` と `downloads/` には、Feishu のメッセージ本文とファイルがそのまま入っています。自分のマシンにだけ置き、定期的に整理してください。
- グループ、ファイル、レコードの削除には、必ず `--confirm` が必要です。`chat.py` は、`FEISHU_DM_CHAT_ID` が指す個別チャットを削除しません。この変数が設定されていないと、スクリプトはどれが個別チャットか判別できないため、既定でグループの削除を拒否します。個別チャットではないと確認できたときは、`--allow-unprotected` を付けて許可できます。

## コントリビュート

Issue と Pull Request を歓迎します。手順と要件は [CONTRIBUTING.md](CONTRIBUTING.md) を参照してください。セキュリティ上の問題は、公開の Issue にせず、[SECURITY.md](SECURITY.md) に従って非公開で報告してください。

## よくある質問

### API が 99991672 を返す

権限が足りません。`check_scopes.py` を実行してどれが足りないか確認し、Feishu のコンソールで有効にしてから、バージョンを作成して公開してください。同じ呼び出しを何度も再試行しないでください。

### 長時間接続がつながらず、`SSL: WRONG_VERSION_NUMBER` のようなエラーが出る

マシンが外部に出るのに HTTPS プロキシを経由する必要があります。`gateway.py` は環境変数のプロキシ設定を読み込みます。systemd で動かすときは、サービスがそこから環境変数を読むため、`HTTPS_PROXY` を `/etc/environment` に書いてください。

### Wiki 検索またはタスク検索が 99991663 / 99991672 を返す

この 2 つの API は `user_access_token` しか受け付けません。tenant token で呼ぶと、権限を有効にしていても拒否されます。OAuth でユーザーのトークンを取得し、`FEISHU_USER_ACCESS_TOKEN` に設定してください。

### `check_scopes.py` で、ある権限が「user 身分のみ」と表示される

同じ権限が、tenant 身分と user 身分に別々に付与されることがあります。このプロジェクトは tenant token で API を呼ぶため、原則として tenant 身分の付与が必要です。ただし「user 身分のみ」と表示されても、tenant での呼び出しが必ず失敗するとは限らず、最終的には実際の呼び出し結果で判断します。

### 返信が何通かに分かれた

4000 文字を超える返信は分割して送られます。これは正常な動作で、@メンションは最初の部分にだけ付きます。

### `queue_api.py` が起動してすぐに終了する

多くの場合、`.env` の `QUEUE_API_KEY` が空です。秘密鍵のない API は認証がないのと同じなので、既定では起動を拒否します。秘密鍵を設定してください。`QUEUE_API_ALLOW_NO_AUTH=1` は、ローカルで一時的にデバッグするときにだけ使ってください。

### 返信が送信失敗と表示される(API が 502 を返した)

Feishu 側が受け付けず、メッセージは `send_failed` になっています。理由は `messages.db` の `send_error` 列にあります。hook が worker をもう一度起こして再試行し、送信済みの部分は再送されません。何度再試行しても失敗するときは、まず理由を確認してください。よくある原因は、権限の不足と、ボットがグループにいないことです。

### アップグレード後に `messages.db-wal` と `messages.db-shm` が増えた

これは WAL モードの正常な付属ファイルです。削除したり、`messages.db` だけをコピーしたりしないでください。バックアップの方法は[キューの信頼性](#キューの信頼性)を参照してください。古いデータベースに足りない列やインデックスは、ゲートウェイまたは `queue_api.py` の起動時に自動で追加されるので、手作業での移行は不要です。

### サービスが止まった

まず `systemctl status feishu-gateway feishu-queue-api` を実行し、次に `wss_status.json` の `connected` と `last_heartbeat_at` を確認してください。ウォッチドッグの hook が 30 秒ごとに確認して復旧を試み、直らないときだけ agent を起こします。ゲートウェイが再起動すると、過去 24 時間に取りこぼしたメッセージ(個別チャットと、グループでボットを @メンションしたもの)を自動で回収します。それより古いものは再送が必要です。

## 免責事項

- これは個人が開発した非公式のプロジェクトです。Feishu、北京飞书科技有限公司(Beijing Feishu Technology Co., Ltd.)、ByteDance、Muse とは一切関係がなく、それらの承認や支援も受けていません。「Feishu」「Lark」「Muse」などの名称と商標は、それぞれの所有者に帰属します。
- このプロジェクトを使うには、自分で Feishu アプリを申請し、[Feishu オープンプラットフォーム](https://open.feishu.cn)の関連規約、所属組織の規則、お住まいの地域の法令を守る必要があります。
- ボットはチャットの内容とファイルを読み取り、保存します。デプロイする前に、これらのデータを扱う権利があることを確認し、ボットが参加するグループの他のメンバーに知らせてください。
- ソフトウェアは「現状のまま」提供され、いかなる保証もありません。使用によって生じたデータの損失、アカウントの制限、費用の発生、その他の損害は、利用者自身が負担します。詳しくは [LICENSE](LICENSE) を参照してください。

## 謝辞

- [m1heng/clawdbot-feishu](https://github.com/m1heng/clawdbot-feishu)(MIT):権限の一覧、重複排除と期限切れのルール、@メンションの書式、処理中の表示、エラーの再試行方針などは、このプロジェクトを参考に設計しました。コードはコピーしていません。
- Tencent Cloud 開発者コミュニティの記事「OpenClaw の Feishu 連携 10 ステップ」([リンク](https://cloud.tencent.com/developer/article/2649054)、中国語):ゲートウェイの長時間接続の書き方は、この記事を参考にしました。
- [lark-oapi](https://github.com/larksuite/oapi-sdk-python):Feishu 公式の Python SDK。

## ライセンス

[MIT](LICENSE) © 2026 ysenman

## LINUX DO コミュニティ

[Linux.do](https://linux.do/) コミュニティのご支援に感謝します。

## NodeLoc コミュニティ

[NodeLoc](https://www.nodeloc.com/) コミュニティのご支援に感謝します。

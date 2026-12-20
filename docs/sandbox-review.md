# 仕様単位の隔離試験

開発用の試験です。Python と Node.js 24.18.1 で確認しました。
作業ディレクトリは manage.py のある開発コピーです。

## 実行例

次の PowerShell で、架空の操作番号と承認フラグを掛けるだけの
WebAssembly モジュールを一時フォルダーに作り、試験します。

~~~powershell
$trial = New-Item -Type Directory -Path (Join-Path $env:TEMP ([guid]::NewGuid().ToString()))
$modulePath = Join-Path $trial 'policy.wasm'
$planPath = Join-Path $trial 'review.json'
python -c "import pathlib,sys; pathlib.Path(sys.argv[1]).write_bytes(bytes.fromhex('0061736d01000000 01070160027f7f017f 03020100 070a01066465636964650000 0a09010700200020016c0b'))" $modulePath
@'
{
  "spec": "ORDER@1",
  "kind": "agent",
  "required": ["deny", "allow"],
  "cases": [
    {"criterion": "deny", "inputs": [7, 0], "expected": 0},
    {"criterion": "allow", "inputs": [7, 1], "expected": 7}
  ]
}
'@ | Set-Content -Encoding utf8 $planPath
python manage.py sandbox-review $modulePath $planPath
~~~

通常アプリは kind を app にして run、エージェントの判断処理は agent にして
decide をエクスポートします。どちらも引数は32ビット整数2個、戻り値は同整数1個です。
各ケースは独立したプロセスで実行し、時間上限は各5秒です。
入力は架空の数値に限定します。出力には期待値と実測値が含まれます。

## 判定の読み方

- met（終了値0）　宣言された必須条件にそれぞれ試験があり、全件一致。
- unmet（1）　少なくとも1件が不一致。保留と混在する場合も未達。
- pending（2）　不一致はないものの、試験の欠落、実行拒否、時間切れなどがある。
- 設定不備も終了値2。判定JSONは生成されず、エラーを標準エラー出力に示す。

結果は標準出力のJSONで、仕様版、計画とモジュールのSHA-256、条件別の試験結果を含みます。
レビュー担当者が別管理する仕様ファイルを照合する場合は
`python manage.py sandbox-review $modulePath $planPath --baseline approved.json` を使います。
上例の仕様ファイルは `{"spec":"ORDER@1","kind":"agent","required":["deny","allow"]}` です。
仕様版、種別、必須条件の集合が異なると実行前に終了値2で停止します。
JSONの重複キーは拒否します。結果の scope が baseline なら指定ファイルとの照合済み、
plan なら試験計画内だけの判定です。ファイルの承認状態や期待値の妥当性は人が確認します。
現段階では試験計画の正当性、承認者の本人性、実際の外部操作の制御は検証対象外です。
WASIやホスト関数は提供しません。Webサーバー、DB、モデル呼び出しを含む製品の試験は別環境が必要です。

## ローカルの計画承認と履歴

単独利用の開発用機能です。架空の試験データを使います。計画の承認者は元の仕様と必須条件、
期待値を照合してから、端末に表示された計画を確認し、版付きIDを手入力します。
入力の転送による承認は受け付けません。

~~~powershell
python manage.py sandbox-spec approve $planPath
python manage.py sandbox-review $modulePath $planPath --approved
python manage.py sandbox-spec history ORDER
python manage.py sandbox-spec history ORDER --html (Join-Path $trial 'history.html')
~~~

同じ仕様名で最後に承認した版を現行とし、同じ版の再登録は拒否します。
実行開始時と結果保存時に承認版を確認し、新版には旧版の評価を引き継ぎません。
履歴HTMLは出力時点の写しで、既存ファイルには上書きできません。
計画、入力、期待値、実測値、UTC時刻は開発コピーの data/sandbox-specs.sqlite3 に保存します。
履歴はローカル端末での確認記録です。利用者の本人認証、担当分離、製品の正式受領は別工程です。
通常の試験と --baseline の結果はこの履歴に登録しません。

## 作業ボードで確認する

開発版の作業ボードから「仕様レビュー」を開き、仕様名を選びます。
サーバーが使うデータフォルダー内の sandbox-specs.sqlite3 を読み取ります。
CLIで登録した結果を見るには同じ開発コピーの既定データフォルダーを使います。
新版は未評価で始まります。上記の --approved で新版の試験を実行後、画面を再読み込みします。
「検証した版の照合」で計画と成果物のハッシュを確認できます。

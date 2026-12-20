# 14.4 世代・期限管理（Windows開発版）

運用担当向けのコマンド。利用前に元端末から独立した保管先を選定し、管理責任者が暗号化、読書き権限、共有上の排他・復旧と承認記録を確認する。これらの実証が済むまで実運用には使用しない。プログラムは承認記録の存在を確認する。記録の真偽・ファイルへの直接アクセスの制限は運用側で確認する。

管理者だけが変更できる data/retention-policy.json に次の項目を設定する。Git対象外。認証情報、個人名、保管内容を含めない。

|項目|内容|
|---|---|
|store、environment|保管先番号、14.1と同一の環境ID|
|share|承認済みの別機器上のUNCフォルダー。直下に8桁のバックアップ世代ディレクトリを置く|
|approved、approval|承認済みの場合のみ真偽値 true と決裁番号|
|independence、encryption、access|独立性、暗号化、権限試験の証跡番号を個別に指定|
|manager、operators|責任者のWindows SID文字列、運用担当のSID文字列の配列|

開発ルートから以下を実行。実際の承認と一致する設定でのみ使用する。

```powershell
python -B -X utf8 team_factory_retention.py recovery 00000001
python -B -X utf8 team_factory_retention.py drill 00000001 2026-12-18T12:00:00+09:00
python -B -X utf8 team_factory_retention.py list
python -B -X utf8 team_factory_retention.py decide 00000001 recovery 保全継続 "関連世代あり"
```

recovery は14.1の検証を通った世代の checked_at を起算点に30日。drill は drills/00000001.json のような確定済み訓練記録を登録し、指定した記録確定日時から90日。番号は区分ごとに一意。時差を含む日時を指定する。登録は手動。list の due_now が真なら確認対象、related は同一内容を参照する他の登録済み世代、history は判断履歴。判断は責任者のみで「処理待ち」「保全継続」の二択。理由を必ず記入する。期限は削除日ではない。台帳は共有先直下の retention.sqlite3 に保存する。

試験は python -B -X utf8 -m unittest discover -s tests -p test_factory_retention.py 。撤回時はコマンド使用を停止し、台帳と原本を保持する。既存の14.1処理は変更しない。

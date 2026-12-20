# 采来 Windows 試用版（2026-12-20）

架空データでの練習とデモ用。試用版の実装は今回の範囲で完了。個人評価は保留。実データや認証情報を入力しないでください。

## shop01 文具店デモ

[デモ結果](采来_デモガイド/文具店/shop01_デモ結果.md) ・ [操作マニュアル](采来_デモガイド/操作マニュアル.html) ・ [開発引継ぎ](software-factory/采来_開発引継ぎ_20261220.html) ・ [完成判定書](software-factory/采来_完成判定_20261220.html)

HTML はチェックアウト後にブラウザーで開いてください。集計見本は単独で動作します。引継ぎと判定書は公開用の抜粋です。

## ソースの配置

このディレクトリが作業用の Work に相当します。新しいチェックアウトで、リポジトリ直下から次の PowerShell 操作で共通コードを配置します。既存の試用環境への上書きには使わないでください。

    $trial = 'trial/采来_試用版'
    New-Item -ItemType Directory -Path "$trial/Build" -ErrorAction Stop
    git archive --format=tar -o "$trial/Build/source.tar" HEAD -- . ':(exclude)trial'
    tar -xf "$trial/Build/source.tar" -C "$trial/Build"

Windows の Python と Tk、Edge、ローカルの Ollama と qwen2.5:7b を使います。試用版フォルダー内の Engine には Python に対応した quickjs-ng 0.18.0.2 が必要です。起動入口は「采来を開く.pyw」です。操作は同じ場所の「使い方.md」を参照してください。比較票は software-factory/pilot/solo-v2 にあります。

## 別途用意するもの

解析用の PEReader は dnfile 0.18.0、dncil 1.0.2、pefile 2024.8.26、ArithmeticReader は capstone 5.0.6、JSReader は Node.js と acorn 8.15.0 を使用します。PGTest/driver は psycopg と psycopg-binary 3.3.10 を使用します。PostgreSQL や Zig を使う機能の配置は「使い方.md」を参照してください。

配布用バイナリ、台帳、個人比較記録、過去の成果物、退避データは含みません。このソースからの再構築と再試験は行っていません。

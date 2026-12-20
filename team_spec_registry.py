"""Local, single-operator approval history for offline acceptance tests."""
import argparse
from contextlib import closing
from html import escape
import json
from pathlib import Path
from urllib.parse import urlencode
import sqlite3
import sys

from team_sandbox import read_object, review, validate_plan


DATABASE = Path(__file__).resolve().parent / 'data' / 'sandbox-specs.sqlite3'


def current(db, name):
    return db.execute(
        'SELECT id, plan FROM approvals WHERE name=? ORDER BY id DESC LIMIT 1',
        (name,)).fetchone()


def register(plan):
    groups = validate_plan(plan)
    if not all(groups.values()):
        raise ValueError('Every required criterion needs a test.')
    name = plan['spec'].split('@')[0]
    DATABASE.parent.mkdir(exist_ok=True)
    with closing(sqlite3.connect(DATABASE)) as db, db:
        db.executescript("""
            CREATE TABLE IF NOT EXISTS approvals (
                id INTEGER PRIMARY KEY, name TEXT NOT NULL, spec TEXT UNIQUE NOT NULL,
                plan TEXT NOT NULL, created TEXT DEFAULT CURRENT_TIMESTAMP);
            CREATE TABLE IF NOT EXISTS reviews (
                id INTEGER PRIMARY KEY, approval INTEGER NOT NULL REFERENCES approvals(id),
                report TEXT NOT NULL, created TEXT DEFAULT CURRENT_TIMESTAMP);
        """)
        previous = current(db, name)
        if db.execute('SELECT 1 FROM approvals WHERE spec=?', (plan['spec'],)).fetchone():
            raise ValueError('Version already registered. Use a new version.')
        print(json.dumps(plan, ensure_ascii=False, indent=2))
        if previous:
            print('Supersedes:', json.loads(previous[1])['spec'])
        if not sys.stdin.isatty() or input('Approve by entering the exact spec ID: ') != plan['spec']:
            raise ValueError('Approval cancelled.')
        db.execute('BEGIN IMMEDIATE')
        if current(db, name) != previous:
            raise ValueError('Current approval changed. Review again.')
        db.execute('INSERT INTO approvals(name, spec, plan) VALUES (?, ?, ?)',
                   (name, plan['spec'], json.dumps(plan)))


def approved_review(module, plan):
    if not DATABASE.is_file():
        raise ValueError('No approved plans.')
    with closing(sqlite3.connect(DATABASE)) as db, db:
        name = str(plan.get('spec', '')).split('@')[0]
        record = current(db, name)
        if not record or json.dumps(json.loads(record[1]), sort_keys=True) != json.dumps(plan, sort_keys=True):
            raise ValueError('Plan differs from current approval.')
        report = review(module, json.loads(record[1]))
        report.update(scope='approved', approval_id=record[0])
        # Keep the write lock short, while rejecting a superseded result.
        db.execute('BEGIN IMMEDIATE')
        if current(db, name) != record:
            raise ValueError('Approval changed during execution. Repeat with the current plan.')
        db.execute('INSERT INTO reviews(approval, report) VALUES (?, ?)',
                   (record[0], json.dumps(report)))
        return report


def history(name, database=None):
    database = database or DATABASE
    if not database.is_file():
        return []
    with closing(sqlite3.connect(database.resolve().as_uri() + '?mode=ro', uri=True)) as db:
        rows = db.execute("""
            SELECT a.spec, a.created, r.created, r.report,
                   CASE WHEN r.id IS NULL THEN a.plan END FROM approvals a
            LEFT JOIN reviews r ON r.approval=a.id WHERE a.name=?
            ORDER BY a.id DESC, r.id DESC
        """, (name,))
        return [dict(spec=spec, approved_utc=approved, reviewed_utc=stamp,
                     report=json.loads(report) if report else None,
                     required=json.loads(plan)['required'] if plan else [])
                for spec, approved, stamp, report, plan in rows]


def review_page(database, name):
    names = []
    if database.is_file():
        with closing(sqlite3.connect(database.resolve().as_uri() + '?mode=ro', uri=True)) as db:
            names = [row[0] for row in db.execute(
                'SELECT name FROM approvals GROUP BY name ORDER BY MAX(id) DESC')]
    if not name and names:
        name = names[0]
    links = ['<header class="app-header"><a href="/" class="brand">采来</a><nav class="app-tabs" aria-label="画面の切り替え"><a href="/">作業ボード</a><a href="/spec-reviews" aria-current="page">仕様レビュー</a></nav></header><main id="content" tabindex="-1"><h1>仕様レビュー</h1><nav aria-label="仕様を選択">']
    for ident in names:
        selected = ' aria-current="page"' if ident == name else ''
        links.append(f'<a href="?{urlencode({"name": ident})}"{selected}>{escape(ident)}</a>')
    links.append('</nav>')
    from ael_wbs.review import panel, EVIDENCE
    from ael_wbs.trace import REPORT, panel as trace_panel
    trace=database.with_name(REPORT)
    links.append(trace_panel(trace) if trace.is_file() else panel(database.with_name(EVIDENCE)))
    return history_html(history(name, database), ''.join(links))


def history_html(rows, navigation=''):
    style = '<link rel="stylesheet" href="/theme.css"><link rel="stylesheet" href="/spec-reviews.css"><script defer src="/shell.js"></script>'  if navigation else (
        '<style>' + (Path(__file__).parent / 'web/spec-reviews.css').read_text(encoding='utf8') + '</style>')
    parts = ['<!doctype html><html lang="ja"><meta charset="utf-8"><title>采来｜仕様レビュー</title>',
             '<meta name="viewport" content="width=device-width,initial-scale=1">',
             style, navigation or '<h1>采来 ｜ 仕様レビュー履歴</h1>',
             '<p>時刻はUTC。試験の結果と製品の正式受領は別に管理します。</p>']
    if not rows:
        parts.append('<p>この仕様の承認履歴はありません。</p>')
    labels = {'met': '達成', 'unmet': '未達', 'pending': '保留'}
    for row in rows:
        version = '現行版' if row['spec'] == rows[0]['spec'] else '旧版'
        parts.append(f'<article><h2>{escape(row["spec"])}　{version}</h2>計画承認 {escape(row["approved_utc"])}')
        report = row['report']
        if report is None:
            parts.append('<p>未評価　次の必須条件をこの版で検証してください。</p><ul>')
            parts.extend(f'<li>{escape(key)}</li>' for key in row['required'])
            parts.append('</ul></article>')
            continue
        passed = sum(item['status'] == 'met' for item in report['criteria'])
        parts.append(f'<p>評価 {escape(row["reviewed_utc"])}　<strong class="{report["status"]}">{labels[report["status"]]}</strong>'
                     f'　必須条件 {passed} / {len(report["criteria"])} 件達成</p><ul>')
        for item in sorted(report['criteria'], key=lambda c: c['status']=='met'):
            parts.append(f'<li>{escape(item["criterion"])}　<strong class="{item["status"]}">{labels[item["status"]]}</strong>')
            for case in item['results']:
                detail = case.get('reason') or f'期待値 {case["expected"]} ／ 実測値 {case["actual"]}'
                parts.append(f'<br>{escape(detail)}')
            parts.append('</li>')
        parts.append(f'</ul><details><summary>検証した版の照合（SHA-256）</summary>計画 <code>{escape(report["plan_sha256"])}</code><br>'
                     f'成果物 <code>{escape(report["module_sha256"])}</code></details></article>')
    return ''.join(parts) + ('</main>' if navigation else '') + '</html>'


def main(argv):
    parser = argparse.ArgumentParser(prog='manage.py sandbox-spec')
    commands = parser.add_subparsers(dest='command', required=True)
    commands.add_parser('approve').add_argument('plan', type=Path)
    listing = commands.add_parser('history')
    listing.add_argument('name', help='spec ID without @version')
    listing.add_argument('--html', type=Path, help='create a new local report')
    args = parser.parse_args(argv)
    try:
        if args.command == 'approve':
            register(read_object(args.plan))
        elif args.html:
            page = history_html(history(args.name))
            with args.html.open('x', encoding='utf-8') as output:
                output.write(page)
        else:
            print(json.dumps(history(args.name), indent=2))
    except (OSError, ValueError, EOFError) as exc:
        parser.error(str(exc))

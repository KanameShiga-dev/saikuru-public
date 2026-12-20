"""demo01 商品別受注集計。金額は整数円。"""
import csv
import re
import sys
from collections import defaultdict
from io import StringIO
from pathlib import Path
from openpyxl import Workbook
from openpyxl.styles import Font, PatternFill, Alignment
from openpyxl.utils import get_column_letter

COLUMNS = ['商品名', '数量', '単価']
LIMIT = 999_999_999_999_999


def aggregate(source):
    raw = source.read_bytes()
    try:
        text = raw.decode('utf-8-sig')
    except UnicodeDecodeError:
        text = raw.decode('cp932')
    rows = csv.reader(StringIO(text, newline=''), strict=True)
    header = next(rows, None)
    totals = defaultdict(lambda: [0, 0])
    warnings = []
    valid = 0
    if not text.strip():
        return [], [], 0
    header = [s.strip() for s in header]
    if any(header.count(k) != 1 for k in COLUMNS):
        raise ValueError('見出しに「商品名」「数量」「単価」を各1列指定してください。')
    indices = [header.index(k) for k in COLUMNS]
    for fields in rows:
        if not fields:
            continue
        if len(fields) != len(header):
            warnings.append([rows.line_num, '列数が見出しと一致しません'])
            continue
        name, qty, price = [fields[i].strip() for i in indices]
        if not name or len(name)>255 or re.search(r'[\x00-\x1f\ufffe\uffff]', name):
            reason = '商品名が空、長すぎる、または制御文字を含みます'
        elif not re.fullmatch('[0-9]{1,15}', qty) or int(qty)==0:
            reason = '数量は1以上の整数で指定してください'
        elif not re.fullmatch('[0-9]{1,15}', price):
            reason = '単価は0以上の整数円で指定してください'
        else:
            {{aggregation}}
            valid += 1
            continue
        warnings.append([rows.line_num, reason])
    result = [[k,*totals[k]] for k in sorted(totals)]
    if any(sum(row[i] for row in result)>LIMIT for i in (1,2)):
        raise ValueError('Excelで正確に扱える15桁を超えています。入力を分割してください。')
    return result, warnings, valid


def write_sheet(ws, title, note, headers, widths, rows, color):
    ws.sheet_view.showGridLines = False
    ws.sheet_properties.tabColor = color
    for i,width in enumerate(widths,1):
        ws.column_dimensions[get_column_letter(i)].width = width
    for i,label in enumerate([title,note],1):
        ws.merge_cells(start_row=i,start_column=1,end_row=i,end_column=len(widths))
        c=ws.cell(i,1,label)
        c.font=Font(name='Yu Gothic',bold=True,size=16 if i==1 else 11,color='FFFFFF' if i==1 else color)
        c.fill=PatternFill('solid',fgColor=color if i==1 else 'EEF4F5')
        c.alignment=Alignment(vertical='center',indent=1)
        ws.row_dimensions[i].height=36 if i==1 else 28
    ws.append(headers)
    for row in rows:
        ws.append(row)
    for cells in ws.iter_rows(min_row=3):
        n=cells[0].row
        ws.row_dimensions[n].height=25
        for c in cells:
            if isinstance(c.value,str):
                c.data_type='s'
            c.font=Font(name='Yu Gothic',bold=n==3,color='FFFFFF' if n==3 else '193948')
            c.fill=PatternFill('solid',fgColor=color if n==3 else ('F0F6F6' if n%2 else 'FFFFFF'))
            c.alignment=Alignment(vertical='center',indent=1)
            if c.data_type=='n':
                c.number_format='#,##0'
    ws.freeze_panes='A4'
    ws.auto_filter.ref=f'A3:{get_column_letter(len(widths))}{ws.max_row}'


def generate(source):
    source=Path(source)
    if source.suffix.lower()!='.csv':
        raise ValueError('CSVファイルを選択してください。')
    rows, warnings, valid=aggregate(source)
    units=sum(r[1] for r in rows)
    sales=sum(r[2] for r in rows)
    book=Workbook()
    report=book.active
    report.title='商品別集計'
    status=f'有効 {valid}件　除外 {len(warnings)}件　商品 {len(rows)}種類'
    write_sheet(report,'受注データ集計',status+('　※ 警告シートを確認' if warnings else ''),
                ['商品名','受注数量','売上金額（円）'],[40,19,24],rows,'10575B')
    report.append(['合計',units,sales])
    for c in report[report.max_row]:
        c.fill=PatternFill('solid',fgColor='D4EBE5')
        c.font=Font(name='Yu Gothic',bold=True,color='134C47')
        if c.column>1:c.number_format='#,##0'
    write_sheet(book.create_sheet('警告'),'入力チェック',f'除外 {len(warnings)}件　｜　CSVの行番号を確認してください。',
                ['行番号','除外理由'],[15,72],warnings,'934910')
    from io import BytesIO
    buffer=BytesIO()
    book.save(buffer)
    target=source.with_name(source.stem+'_集計.xlsx')
    i=1
    while True:
        try:
            stream=target.open('xb')
            break
        except FileExistsError:
            i+=1
            target=source.with_name(f'{source.stem}_集計_{i}.xlsx')
    with stream:
        stream.write(buffer.getbuffer())
    return target,f'{status}\n数量 {units:,}　売上 {sales:,}円',len(warnings)


if __name__=='__main__':
    if len(sys.argv)>1:
        try:
            path,message,count=generate(sys.argv[1])
        except (OSError,ValueError,csv.Error) as exc:
            sys.exit(str(exc))
        print(message, path.name, '警告シートを確認' if count else '')
    else:
        import tkinter as tk
        from tkinter import filedialog,messagebox
        import os
        root=tk.Tk()
        root.withdraw()
        chosen=filedialog.askopenfilename(title='受注CSVを選択',initialdir=Path(__file__).parent,filetypes=[('受注データ','*.csv')])
        if chosen:
            try:
                path,message,count=generate(chosen)
            except (OSError,ValueError,csv.Error) as exc:
                messagebox.showerror('集計できません',str(exc))
            else:
                if messagebox.askyesno('集計完了',message+'\n'+str(path)+'\n'+('警告シートを確認してください。\n' if count else '')+'Excelで開きますか？',icon='warning' if count else 'info'):
                    os.startfile(path)
        root.destroy()

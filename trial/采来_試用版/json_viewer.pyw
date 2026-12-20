"""Trial JSON viewer. Program code runs only in a separate QuickJS process."""
from pathlib import Path
import json,subprocess,sys,tkinter as tk
root=Path(__file__).resolve().parent
cases=json.loads((root/'tests.json').read_text('utf8'))
def execute():
    try:
        value=json.loads(entry.get('1.0','end'))
        run=subprocess.run([str(Path(sys.executable).with_name('python.exe')),'-I','-B','-X','utf8',str(root/'run_json.py')],input=json.dumps(value),encoding='utf8',capture_output=True,timeout=5,creationflags=subprocess.CREATE_NO_WINDOW,check=True)
        text=json.dumps(json.loads(run.stdout),ensure_ascii=False,indent=2)
    except ValueError:text='入力をJSON形式にしてください。'
    except (OSError,subprocess.SubprocessError):text='実行できません。入力の形式や実行環境を確認してください。'
    result.delete('1.0','end')
    result.insert('1.0',text)
w=tk.Tk()
w.title('采来 ｜ 生成プログラムの試用')
tk.Label(w,text='入力 JSON　最初のテスト例を表示しています',pady=10).pack()
entry=tk.Text(w,width=65,height=8)
entry.pack(padx=16)
entry.insert('1.0',json.dumps(cases[0]['input'],ensure_ascii=False,indent=2))
tk.Button(w,text='実行して結果を表示',command=execute,bg='#006b60',fg='white',pady=6).pack(pady=12)
result=tk.Text(w,width=65,height=10)
result.pack(padx=16,pady=8)
w.mainloop()

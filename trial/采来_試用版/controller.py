"""Local trial controller. Only the child connected to this controller can be stopped."""
import ctypes
import json
import os
from pathlib import Path
import queue
import re
import socket
import subprocess
import sys
import threading
import time
import tkinter as tk
from tkinter import messagebox
from http.client import HTTPConnection
from contextlib import closing

ROOT=Path(__file__).resolve().parent
EDGE=Path(os.environ['ProgramFiles(x86)'])/'Microsoft/Edge/Application/msedge.exe'
PYTHON=Path(sys.executable).with_name('python.exe')
FLAGS=subprocess.CREATE_NO_WINDOW

def environment(folder):
    env={k:v for k,v in os.environ.items() if k.upper() in ('SYSTEMROOT','WINDIR','COMSPEC','PATHEXT','NUMBER_OF_PROCESSORS','PROCESSOR_ARCHITECTURE','OS')}
    for name in ('HOME','USERPROFILE','APPDATA','LOCALAPPDATA','TEMP','TMP','CODEX_HOME','CLAUDE_CONFIG_DIR','COPILOT_HOME'):
        path=folder/('profile' if name in ('HOME','USERPROFILE') else name)
        path.mkdir(exist_ok=True,parents=True)
        env[name]=str(path)
    env['PATH']=os.pathsep.join([str(PYTHON.parent),env['SYSTEMROOT']+'\\System32'])
    env['PYTHONUTF8']='1'
    env['PYTHONDONTWRITEBYTECODE']='1'
    return env


class Panel:
    def __init__(self,root,verification=False):
        self.window=root
        self.home=ROOT/('Verification' if verification else 'Trial')
        self.proc=None
        self.addr=None
        self.closing=False
        self.phase='idle'
        self.events=queue.Queue()
        root.title('采来 ｜ 統合版の試用')
        root.configure(bg='#edf3f3')
        root.resizable(False,False)
        root.protocol('WM_DELETE_WINDOW',self.close)
        top=tk.Frame(root,bg='#123f46',padx=28,pady=20)
        top.pack(fill='x')
        def label(parent,text,size,fg,bold=False):
            widget=tk.Label(parent,text=text,bg=parent['bg'],fg=fg,font=('Yu Gothic UI',size,'bold' if bold else 'normal'),anchor='w',justify='left')
            widget.pack(fill='x')
            return widget
        label(top,'采来　｜　統合版の試用',19,'white',True)
        label(top,'このPC専用　・　架空データのみ　・　稼働版とは別保存',10,'#c7e7e5')
        body=tk.Frame(root,padx=28,pady=19,bg='#edf3f3')
        body.pack(fill='both')
        self.status=label(body,'● 停止中',13,'#234449',True)
        self.note=label(body,'「起動」で試用画面が開きます。',10,'#234449')
        controls=tk.Frame(body,bg=body['bg'])
        controls.pack(fill='x',pady=15)
        def button(text,fn,color,col):
            b=tk.Button(controls,text=text,font=('Yu Gothic UI',12,'bold'),width=11,pady=10,command=fn,bg=color,fg='white',disabledforeground='#d3dddd',relief='flat',cursor='hand2')
            b.grid(row=0,column=col,padx=4)
            return b
        self.start_button=button('▶  起動',self.start,'#006b60',0)
        self.open_button=button('画面を開く',self.show,'#37586f',1)
        self.stop_button=button('■  終了',self.stop,'#964426',2)
        self.busy=False
        self.ai=tk.Button(body,text='demo01専用　Excel版のAI開発 → 試験 → ZIP作成',command=self.build_order,bg='#006b60',fg='white',font=('Yu Gothic UI',11,'bold'),pady=6)
        self.ai.pack(fill='x')
        import catalog
        tk.Button(body,text='既存DBの構造を解析（読取専用）',command=lambda:catalog.dialog(root)).pack(fill='x',pady=3)
        import compatibility
        tk.Button(body,text='DLL・通信の入出力例を解析（実行なし）',command=lambda:compatibility.dialog(root)).pack(fill='x',pady=3)
        import source_analysis
        tk.Button(body,text='.NET DLL・サービス実装を解析（例不要）',command=lambda:source_analysis.dialog(root)).pack(fill='x',pady=3)
        import native_source
        tk.Button(body,text='x64 DLL・JavaScriptを照合（例不要）',command=lambda:native_source.dialog(root)).pack(fill='x',pady=3)
        import independent
        tk.Button(body,text='x64 DLL・C#を照合（数値例なし）',command=lambda:independent.dialog(root)).pack(fill='x',pady=3)
        tk.Button(body,text='固定式にないDLLを数値CSVで照合',command=lambda:independent.dialog(root,True)).pack(fill='x',pady=3)
        self.delivery=tk.Button(body,text='成果物フォルダーを開く',command=lambda:os.startfile(ROOT/'Delivery'))
        self.delivery.pack(fill='x',pady=5)
        (ROOT/'Delivery').mkdir(exist_ok=True)
        label(body,'① 担当者で入力・提出　　② 承認者に切替　　③ 承認',10,'#264750',True)
        label(body,'提出済みの作業は次回も残ります。未提出の入力は終了前に確認してください。',9,'#384f53')
        label(body,'ブラウザーを閉じても試用版は動作します。終了はこの画面から行います。',9,'#384f53')
        self.state('idle','停止中','「起動」で試用画面が開きます。')
        root.after(100,self.poll)

    def state(self,phase,title,note):
        self.ai.config(state='normal' if phase=='running' and not self.busy else 'disabled')
        self.phase=phase
        self.status.config(text='● '+title)
        self.note.config(text=note)
        self.start_button.config(state='normal' if phase=='idle' else 'disabled')
        for b in [self.open_button,self.stop_button]:
            b.config(state='normal' if phase=='running' else 'disabled')

    def start(self):
        if self.phase!='idle':return
        self.state('starting','起動中','試用データと接続を確認しています。')
        threading.Thread(target=self.launch,daemon=True).start()

    def launch(self):
        try:
            self.proc=subprocess.Popen([str(PYTHON),'-B','-X','utf8',str(ROOT/'trial_server.py')],
                cwd=ROOT/'Build',env=environment(self.home),creationflags=FLAGS,
                stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=subprocess.DEVNULL,encoding='utf8')
            line=self.proc.stdout.readline()
            match=re.search(r'http://127\.0\.0\.1:(\d+)',line)
            if not match:raise RuntimeError('startup')
            port=int(match[1])
            with closing(HTTPConnection('127.0.0.1',port,timeout=10)) as http:
                http.request('GET','/health')
                if json.loads(http.getresponse().read())['status']!='ok':raise RuntimeError('health')
            self.events.put(('ready',port))
        except (OSError,RuntimeError,ValueError,KeyError):
            if self.proc and self.proc.poll() is None:self.proc.stdin.close()
            self.events.put(('error',None))

    def show(self):
        if self.phase!='running':return
        try:
            subprocess.Popen([str(EDGE),'--user-data-dir='+str(self.home/'Edge'),'--no-first-run',
                '--disable-background-networking','--app='+self.addr+'/shared-wbs'],stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
        except OSError:
            self.note.config(text='Edgeを開けません。ブラウザーで '+self.addr+'/shared-wbs を開いてください。')

    def build_order(self):
        import demo_ai
        port=int(self.addr.split(':')[-1])
        self.busy=True
        self.ai.config(state='disabled')
        self.stop_button.config(state='disabled')
        self.note.config(text='承認済みの第3版を確認中')
        def worker():
            try:
                path=demo_ai.run(port,lambda t:self.events.put(('progress',t)))
            except (OSError,subprocess.SubprocessError,ValueError,RuntimeError,KeyError,TypeError,AttributeError) as exc:
                self.events.put(('failed',type(exc).__name__))
            else:self.events.put(('delivered',path.name))
        threading.Thread(target=worker,daemon=True).start()

    def stop(self):
        if self.busy:return
        if self.phase!='running':return
        self.state('stopping','終了中','保存領域を閉じています。')
        threading.Thread(target=self.shutdown,daemon=True).start()

    def shutdown(self):
        try:
            out,_=self.proc.communicate('stop\n',timeout=40)
            with closing(socket.socket()) as s:
                s.settimeout(1)
                closed=s.connect_ex(('127.0.0.1',int(self.addr.split(':')[-1])))!=0
            ok=self.proc.returncode==0 and 'trial-closed' in out and closed
            self.events.put(('closed' if ok else 'error',None))
        except (OSError,subprocess.TimeoutExpired):
            self.events.put(('error',None))

    def poll(self):
        try:event,value=self.events.get_nowait()
        except queue.Empty:event=None
        if event=='progress':
            self.note.config(text=value)
        elif event in ('failed','delivered'):
            self.busy=False
            if event=='delivered':
                self.delivery.config(state='normal')
                self.state('running','8件合格　｜　受け渡し完了',value)
            else:self.state('running','作成中止　｜　'+value,'承認版・Ollama・試験環境を確認してください。')
            if self.closing:self.stop()
        elif event=='ready':
            self.addr='http://127.0.0.1:'+str(value)
            self.state('running','稼働中　｜　操作できます',self.addr+'/shared-wbs')
            if self.closing:self.stop()
            else:self.show()
        elif event=='closed':
            self.state('idle','終了しました','開いていた試用画面は閉じてください。「起動」で続けられます。')
        elif event=='error' or self.phase=='running' and self.proc.poll() is not None:
            live=self.proc and self.proc.poll() is None
            self.state('waiting' if live else 'idle','状態を確認できません','終了を確認してください。データは初期化していません。')
        elif self.phase=='waiting' and self.proc.poll() is not None:
            self.state('idle','停止を確認','データを初期化せずに停止しました。')
        if self.closing and self.phase=='idle':
            self.window.destroy()
            return
        self.window.after(100,self.poll)

    def close(self):
        self.closing=True
        if self.phase=='idle':self.window.destroy()
        elif self.phase=='running':self.stop()


if __name__=='__main__':
    ctypes.windll.user32.SetProcessDPIAware()
    kernel=ctypes.WinDLL('kernel32',use_last_error=True)
    kernel.CreateMutexW.restype=ctypes.c_void_p
    lock=kernel.CreateMutexW(None,False,'Local\\SaikuruDemoPanel1218')
    if ctypes.get_last_error()==183:
        ctypes.windll.user32.MessageBoxW(None,'すでに試用版の操作画面を開いています。','采来',64)
    elif lock:
        window=tk.Tk()
        Panel(window)
        window.mainloop()
    else:raise ctypes.WinError()

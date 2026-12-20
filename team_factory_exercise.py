"""14.7 simulated cutover only. No production listener or remote controls."""
from dataclasses import dataclass,field
from datetime import date
from pathlib import Path
import json

from team_factory_restore import audit,require


@dataclass
class Exercise:
    version: str
    operator: str
    deputy: str
    people: tuple
    failures: list = field(default_factory=list)
    messages: list = field(default_factory=list)
    steps: list = field(default_factory=list)

    def stop(self,second,cause):
        self.failures.append((second,cause))

    def report(self,second,actor):
        require(actor in (self.operator,self.deputy),'担当外')
        self.messages.append((second,actor))

    @property
    def start(self):
        return min((t for t,_ in self.failures),default=None)

    def evaluate(self,*,finish=None,saved_loss=None,losses=None,duplicates=None):
        violations=[]
        missing=[]
        def check(name,value,limit):
            if value is None:
                missing.append(name)
            elif not 0<=value<=limit:
                violations.append(name)
        elapsed=None if finish is None or self.start is None else finish-self.start
        check('停止から再開',elapsed,3600)
        check('確定済み損失',saved_loss,0)
        check('重複',duplicates,0)
        if not self.people:
            missing.append('対象者')
        for user in self.people:
            check('未保存 '+user,(losses or {}).get(user),900)
        times=[t for t,_ in self.messages]
        if self.start is None or not times:
            missing.append('第一報')
        else:
            check('第一報',times[0]-self.start,300)
            for a,b in zip(times,times[1:]):
                check('継続報',b-a,900)
            if finish is not None:
                check('最終連絡から再開',finish-times[-1],900)
        if [s[0] for s in self.steps]!=['照合','許可','閲覧','試験登録','再読込','通常受付（模擬）']:
            missing.append('再開証跡')
        elif finish is None or self.steps[-1][1]!=finish:
            missing.append('再開確認時刻')
        return dict(result='未達' if violations else '保留' if missing else '達成',
                    violations=violations,missing=missing,elapsed=elapsed,losses=losses,
                    saved_loss=saved_loss,duplicates=duplicates)

    def resume(self,vault,folder,expected,restored,*,reviewer,manager,stopped,results,
               times,probe,device):
        require(self.start is not None and not self.steps and len(times)==6 and
                list(times)==sorted(times) and times[0]>=self.start,'停止起点・順序を確認してください。')
        require(not restored['unresolved'],'予約確認が終わっていません。')
        require(reviewer and manager and len({reviewer,manager,self.operator,self.deputy})==4,
                '独立照合と責任者の許可が必要です。')
        require(stopped and results,'外部実行の停止と結果確認が必要です。')
        inspected=audit(folder,expected)
        require(not inspected['unresolved'] and all(restored[k]==v for k,v in inspected.items()),
                '未解決の予約または照合不一致')
        end=restored['end']
        epoch=restored['epoch']
        with vault.transaction() as (db,head):
            require(head['frozen'] and head['epoch']==epoch and head['seq']==end and
                    head['owner']!=device,'切替元の状態不一致')
            current,_=vault._history(db,head)
            require(all(current[k]==v for k,v in expected.items()),'独立先の内容不一致')
        self.steps.extend([('照合',times[0],reviewer),('許可',times[1],manager),
                           ('閲覧',times[2],device)])
        vault.activate(epoch,device,end)
        passed=False
        try:
            confirmed=probe(device,epoch,end)
            require(confirmed==end+1,'架空登録の番号不一致')
            self.steps.append(('試験登録',times[3],device))
            with vault.transaction() as (db,head):
                require(head['seq']==confirmed and head['owner']==device and not head['frozen']
                        and head['epoch']==epoch,'重複または更新権の変更')
                current,_=vault._history(db,head)
                require(current['operation']=='resume_probe','試験登録の再読込不一致')
            self.steps.extend([('再読込',times[4],device),('通常受付（模擬）',times[5],device)])
            passed=True
        finally:
            if not passed:
                vault.freeze(epoch)

    def record(self,path,kind,verdict,*,evidence,correction,next_date):
        require(kind in ('初回','変更後','四半期','再試験') and evidence and self.version and
                (verdict['result']=='達成' or correction),'計画・是正記録不足')
        entry=dict(**vars(self),kind=kind,verdict=verdict,evidence=evidence,correction=correction,
                   next_date=date.fromisoformat(next_date).isoformat())
        with Path(path).open('a',encoding='utf8') as stream:
            stream.write(json.dumps(entry,ensure_ascii=False)+'\n')

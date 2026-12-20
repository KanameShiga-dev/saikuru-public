"""Execute a synthetic local-only recovery exercise and write 9.1 evidence."""
import argparse
from datetime import date,timedelta,datetime,timezone
import json
import os
from pathlib import Path
import sys
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0,str(Path(__file__).resolve().parent/'tests'))
from test_factory_exercise import ExerciseTests
import team_factory_drafts as drafts
from team_factory_incident import Drill
from team_factory_vault import Conflict,Client
from test_factory_vault import operation


class Scenario(ExerciseTests):
    def before_freeze(self):
        self.board=SimpleNamespace(vault=self.vault,sequence=6,project='sample',closed=False,
                                   stalled=False,epoch=1,drafts={'primary':self.root/'drafts.db'})
        drafts.provision(self.board.drafts['primary'])
        self.items=[dict(owner=u,item=u,revision=1) for u in self.runbook.people]
        self.origin=int(datetime.now(timezone.utc).timestamp())
        self.saved={}
        for user,gap in zip(self.runbook.people,[600,900]):
            with patch('team_factory_drafts.time.time',return_value=self.origin-gap):
                self.saved[user]=drafts.request(self.board,user,self.items,dict(
                    action='draft_save',item=user,version=1,
                    values=dict(proposal='demo',extra='',editor='synthetic')))
        with patch.dict(os.environ,{'SAIKURU_INCIDENT_DRILL':'1'}):
            self.drill=Drill(self.root/'store',dict(manager='ops',approver='deputy'))
        self.runbook.messages.clear()
        for sec,kind in [(0,'start'),(60,'take'),(300,'report'),(1200,'report'),(2100,'report'),(3000,'report')]:
            actor='ops' if not sec else 'deputy'
            with patch('team_factory_incident.time.time_ns',return_value=(self.origin+sec)*10**9):
                log=self.drill.handle(self.board,actor,dict(action='incident_'+kind,
                                     source='受付異常',detail='synthetic'))
            if kind=='report':
                self.runbook.report(log['events'][-1]['at_ms']//1000-self.origin,actor)
        self.incident=log

    def execute(self,out):
        self.setUp()
        try:
            self.prepare()
            with self.assertRaises(Conflict):
                self.users['pm'].apply(operation('late',6),self.fail)
            losses={}
            for user,original in self.saved.items():
                record,=drafts.request(self.board,user,self.items,dict(action='draft_list',item=user))['rows']
                self.assertEqual(record,original)
                losses[user]=self.origin-record['saved']//1000
            self.assertEqual(self.result['decisions'],2)
            with patch('team_vm.run_hyperv') as vm:
                self.resume()
                buyer=Client(self.port,self.vault.authorize('new','buyer'),2)
                receipt=buyer.apply(operation('accept_release',5),self.fail)
                self.assertEqual(receipt['seq'],6)
                vm.assert_not_called()
            self.metrics.update(losses=losses,saved_loss=6-self.result['end'])
            verdict=self.runbook.evaluate(**self.metrics)
            self.assertEqual(verdict['result'],'達成')
            out.mkdir()
            details=dict(simulated=True,ref=self.result,incident=self.incident,
                         receipt=receipt['seq'],old_write_rejected=True,probe_count=1,
                         loss_method='模擬時計。停止から最終控えまでの差を未保存時間の上限として算定')
            (out/'evidence.json').write_text(json.dumps(details,ensure_ascii=False,indent=2),encoding='utf8')
            due=(date.today()+timedelta(days=90)).isoformat()
            self.runbook.record(out/'plan.jsonl','初回',verdict,evidence='evidence.json',
                                correction='架空試験・実機判定は別途',next_date=due)
            for kind,trigger in [('変更後','DB・手順・保管先変更後、利用再開前'),
                                 ('四半期',due),('再試験','未達時に是正内容を記録し再試験')]:
                plan=dict(kind=kind,version=self.runbook.version,operator=self.runbook.operator,
                          deputy=self.runbook.deputy,next_date=trigger,status='計画・未実施',
                          evidence=None,correction=None)
                with (out/'plan.jsonl').open('a',encoding='utf8') as stream:
                    stream.write(json.dumps(plan,ensure_ascii=False)+'\n')
            print(verdict)
        finally:
            self.doCleanups()


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('new_output',type=Path)
    Scenario().execute(parser.parse_args().new_output)

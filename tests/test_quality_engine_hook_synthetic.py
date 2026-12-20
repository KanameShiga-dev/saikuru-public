"""SQAH recording hook in the engine, at the final document review: no AI, provider or normal DB."""
import hashlib
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from team_config import default_config
from team_engine import Engine
from team_store import Store

DONE = {'status': 'done', 'summary': '完了', 'checks': ['確認：本文'], 'pending_checks': [], 'question': ''}
FINDING = {'status': 'needs_changes', 'summary': '重大度：低。表現を分けて書くとよい。', 'checks': ['確認：本文'],
           'pending_checks': [], 'question': ''}


class HookTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.store = Store(self.temp.name)
        config = default_config()
        config['approved_roots'] = [self.temp.name]
        self.engine = Engine(self.store, config, {'codex': ['fixture'], 'claude': ['fixture']}, 'http://127.0.0.1:1')
        self.addCleanup(self.store.db.close)
        self.addCleanup(self.engine.handoff.close)
        self.reviewer_result = DONE

    def document_job(self, owned=True):
        # Start at the last document review. No planner, provider or real approval is involved.
        job = self.store.put('job', dict(id='doc-fixture', title='資料', goal='内部資料を作る',
            project=self.temp.name, document_source=self.temp.name, document_format='md',
            document_manifest_required=True, status='reviewing'))
        if owned:
            document = self.root / 'guide.md'
            document.write_text('# 案内\nok\n', encoding='utf-8')
            (self.root / ('.saikuru-owned-' + job['id'] + '.json')).write_text(
                json.dumps({'guide.md': hashlib.sha256(document.read_bytes()).hexdigest()}), encoding='utf-8')
        return job

    def finish_review(self, job):
        review = self.engine.new_task(job, '資料レビュー', '本文を確認', 'reviewer',
                                      repair=self.engine.config['max_repairs'])
        self.store.update(review['id'], status='running')
        self.engine._finish(self.store.get(review['id']), self.reviewer_result.copy())
        return self.store.get(job['id'])['status']

    def lines(self):
        path = self.store.directory / 'quality' / 'document-qa.jsonl'
        return [json.loads(l) for l in path.read_text(encoding='utf-8').splitlines()] if path.exists() else []

    def test_reaching_acceptance_records_the_owned_deliverable(self):
        job = self.document_job()
        self.assertEqual(self.finish_review(job), 'awaiting_acceptance')
        records = self.lines()
        self.assertEqual([(r['job_id'], r['file']) for r in records], [(job['id'], 'guide.md')])
        self.assertEqual(records[0]['overall'], 'passed')

    def test_a_failing_recorder_never_holds_up_acceptance(self):
        job = self.document_job()
        with mock.patch('team_quality_document.record_job_deliverables', side_effect=RuntimeError('boom')):
            self.assertEqual(self.finish_review(job), 'awaiting_acceptance')
        self.assertEqual(self.lines(), [])
        self.assertTrue(any(a['kind'] == 'completion' for a in self.store.all('approval')))

    def test_nothing_is_recorded_without_a_document_source_or_a_manifest(self):
        self.engine._record_document_quality({'id': 'job-x', 'project': self.temp.name})
        self.engine._record_document_quality({'id': 'job-x', 'project': self.temp.name, 'document_source': self.temp.name})
        self.engine._record_document_quality({})
        self.assertEqual(self.lines(), [])

    def test_accepting_a_stopped_job_without_a_fix_also_records(self):
        # This board action exists only when an administrator enables the relaxation (off by default).
        self.engine.config['document_review_relaxed'] = True
        self.reviewer_result = FINDING
        job = self.document_job()
        self.assertEqual(self.finish_review(job), 'blocked')
        self.assertEqual(self.lines(), [])           # stopped at the repair limit: nothing is offered yet
        self.engine.accept_without_fix(job['id'])
        self.assertEqual(self.store.get(job['id'])['status'], 'awaiting_acceptance')
        self.assertEqual([r['file'] for r in self.lines()], ['guide.md'])

    def test_recording_leaves_the_deliverable_and_the_approval_flow_alone(self):
        job = self.document_job()
        document = self.root / 'guide.md'
        before = document.read_bytes()
        self.assertEqual(self.finish_review(job), 'awaiting_acceptance')
        self.assertEqual(document.read_bytes(), before)
        completions = [a for a in self.store.all('approval') if a['kind'] == 'completion' and a['status'] == 'pending']
        self.assertEqual(len(completions), 1)


if __name__ == '__main__':
    unittest.main()

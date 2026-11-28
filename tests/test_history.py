"""Regression tests using local synthetic Codex rollout files; no login needed."""
import importlib.util
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1] / 'codex_web_repo'
sys.path.insert(0, str(ROOT))

class HistoryTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.home = Path(self.temp.name) / 'codex'
        os.environ['CODEX_HOME'] = str(self.home)
        sys.modules.pop('codex_accounts', None)
        spec = importlib.util.spec_from_file_location('codex_web_test', ROOT / 'codex-web.py')
        self.web = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.web)
        self.sid = '12345678-1234-4234-9234-123456789abc'
        account = self.home / 'accounts' / 'test' / 'home'
        path = account / 'sessions' / '2026' / '11' / ('rollout-' + self.sid + '.jsonl')
        path.parent.mkdir(parents=True)
        (self.home / 'accounts' / 'index.json').write_text(json.dumps({'test': {}}))
        records = [
            {'type': 'session_meta', 'payload': {'id': self.sid, 'cwd': '/workspace'}},
            {'type': 'response_item', 'payload': {'type': 'message', 'role': 'user', 'content': [{'type':'input_text', 'text':'hello'}]}},
            {'type': 'response_item', 'payload': {'type': 'message', 'role': 'assistant', 'content': [{'type':'output_text', 'text':'hi'}]}},
            {'type': 'event_msg', 'payload': {'type':'agent_message', 'message':'hi'}},
        ]
        path.write_text(''.join(json.dumps(x) + '\n' for x in records))
        self.account = account

    def test_sessions_from_account_can_be_listed_and_read(self):
        listing = self.web.list_sessions(home=self.account, slug='test')
        self.assertEqual(listing[0]['id'], self.sid)
        session = self.web.read_session('test', self.sid)
        self.assertEqual([m['text'] for m in session['messages']], ['hello', 'hi'])
        self.assertEqual(session['account'], 'test')

    def test_unknown_account_and_path_are_rejected(self):
        with self.assertRaises(ValueError): self.web.read_session('test', '../../etc/passwd')
        with self.assertRaises(FileNotFoundError): self.web.read_session('../test', self.sid)
        with self.assertRaises(FileNotFoundError): self.web.read_session('unknown', self.sid)

if __name__ == '__main__': unittest.main()

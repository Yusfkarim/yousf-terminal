"""Offline regression tests for local Codex skill management."""
import importlib
import os
from pathlib import Path
import sys
import tempfile
import unittest
ROOT = Path(__file__).resolve().parents[1] / 'codex_web_repo'
sys.path.insert(0, str(ROOT))
import codex_skills as skills

class SkillTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.old_home = os.environ.get('HOME')
        os.environ['HOME'] = self.tmp.name
        self.addCleanup(self.restore_home)
    def restore_home(self):
        if self.old_home is None: os.environ.pop('HOME', None)
        else: os.environ['HOME'] = self.old_home
    def test_official_defaults_and_custom_skill(self):
        skills.ensure_defaults()
        root = Path(self.tmp.name) / '.agents' / 'skills'
        for name in skills.DEFAULTS: self.assertTrue((root / name / 'SKILL.md').is_file())
        skills.create('test-skill', 'Describe the trigger', 'Instructions go here.')
        self.assertIn('name: "test-skill"', (root / 'test-skill' / 'SKILL.md').read_text())
        with self.assertRaises(FileExistsError): skills.create('test-skill','changed','changed')
        self.assertIn('Instructions go here.', (root / 'test-skill' / 'SKILL.md').read_text())
    def test_names_and_catalog_are_restricted(self):
        for name in ('../escape', '/tmp/file', 'UPPER', '', 'two/parts'):
            with self.assertRaises(ValueError): skills.create(name,'description','instructions')
        with self.assertRaises(ValueError): skills.install('not-in-the-catalog')
        self.assertEqual(skills.install('playwright'), 'playwright')
        with self.assertRaises(FileExistsError): skills.install('playwright')

if __name__ == '__main__': unittest.main()

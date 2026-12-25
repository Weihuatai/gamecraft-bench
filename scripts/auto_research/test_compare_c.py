"""Offline checks for Group C. No model, Docker, or judge calls."""
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
import compare_c as c


class TestRepair(unittest.TestCase):
    def test_split_and_repair_prompt(self):
        self.assertEqual(len(set(c.TASKS)), 24)
        self.assertTrue(set(c.PILOT) <= set(c.split["dev"]))
        self.assertEqual(c.REPAIR_PROMPT.count("{{BRIEF}}"), 1)

    def setUp(self):
        temp=tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.p=Path(temp.name)
        self.demo=self.p/'game/demo_outputs/test.json'
        self.demo.parent.mkdir(parents=True)
        self.demo.write_text('[]')
        (self.p/'agent').mkdir()
        self.m=dict(traces={'test':c.sha(self.demo)},runtime={'image':'offline'},settings={},protocol='test')
        self.freeze()

    def freeze(self):
        c.save(self.p/'agent/frozen.json',{'project':c.hashes(self.p/'game')})

    def blocked(self,reason):
        with patch.object(c.subprocess,'run') as process:
            with self.assertRaisesRegex(ValueError,reason):
                c.finish({},self.p,None,None,self.m)
            process.assert_not_called()

    def test_modified_game(self):
        (self.p/'game/extra').write_text('new')
        self.blocked('Modified frozen game')

    def test_repair_changed_inputs(self):
        self.demo.write_text('[1]')
        self.freeze()
        self.blocked('Input change')

    def test_changed_preview_settings(self):
        preview=self.p/c.PRE/'replay_manifest.json'
        preview.parent.mkdir(parents=True)
        c.save(preview,dict(self.m,project_sha256=c.hashes(self.p/'game'),settings={'fps':1}))
        self.blocked('Replay mismatch')


if __name__=='__main__':
    unittest.main()

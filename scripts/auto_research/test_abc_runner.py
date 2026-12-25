"""Offline launcher checks. No model calls, credentials, or containers."""
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
import abc_runner as abc


class LauncherTests(unittest.TestCase):
    def test_entrypoints(self):
        for group, count in [('a',4), ('b',4), ('c',4), ('d',4), ('all',12)]:
            name = 'abc' if group=='all' else 'group_'+group
            out = subprocess.check_output([str(abc.ROOT/'scripts'/f'run_{name}.sh'),
                                           '--dry-run', '--fast'], cwd='/', text=True)
            self.assertIn('new jobs: fast',out)
            self.assertEqual(len(out.splitlines()),count+1)
            if group in ('c','d'):
                self.assertEqual(out.count('<- '),4)

    def test_full(self):
        opts,pairs = abc.arguments(['--full'])
        self.assertEqual(len(set(pairs)),48)
        self.assertEqual(len({abc.name(g,t,n) for g in 'abc' for t,n in pairs}),144)
        self.assertFalse(opts.fast)
        self.assertEqual(opts.workers,4)

    def test_complete_study(self):
        plan = subprocess.check_output(
            [str(abc.ROOT/'scripts/run_abcd.sh'), '--full', '--dry-run'], cwd='/', text=True)
        jobs = [line.split('new ', 1)[-1].split('check existing ', 1)[-1].strip()
                for line in plan.splitlines()[1:]]
        self.assertEqual(len(jobs), 192)
        self.assertEqual(len({line.split()[0] for line in jobs}), 192)
        for task in abc.TASKS:
            for n in (1, 2):
                self.assertIn(f"{abc.name('c',task,n,True)} <- {abc.name('b',task,n)}", jobs)
                self.assertIn(f"{abc.name('d',task,n)} <- {abc.name('a',task,n)}", jobs)

    def test_explicit_repeat(self):
        _,pairs = abc.arguments(['c','--task','strategy-skirmish','--repeat','2'])
        self.assertEqual(pairs,[('strategy-skirmish',2)])
        self.assertEqual(abc.name('b',*pairs[0]),'strategy-skirmish_plan_v2_terra_s2')
        self.assertEqual(abc.name('c',*pairs[0]),'strategy-skirmish_pbr_v3_terra_s2')

    def test_existing_incomplete_is_preserved(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(abc,'JOBS',Path(tmp)), \
             patch.object(abc,'OUT',Path(tmp)), patch.object(subprocess,'run') as run:
            task = 'strategy-skirmish'
            (Path(tmp)/abc.name('b',task,1)).mkdir()
            with self.assertRaisesRegex(ValueError,'Preserving'):
                abc.execute('b',task,1,'fast')
            run.assert_not_called()

    def test_dispatch(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(abc,'JOBS',Path(tmp)), \
             patch.object(abc,'OUT',Path(tmp)), patch.object(abc,'validated',return_value={'tier':'fast','score':1}), \
             patch.object(subprocess,'run') as run:
            run.return_value.returncode=0
            for group in ('a','b'):
                abc.execute(group,'strategy-skirmish',1,'fast')
                cmd=run.call_args.args[0]
                self.assertEqual('--plan-v2' in cmd, group=='b')
                self.assertEqual(run.call_args.kwargs['env']['GAMECRAFT_CODEX_TIER'],'fast')


if __name__=='__main__':
    unittest.main()

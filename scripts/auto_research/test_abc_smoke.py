"""Fresh checkout smoke test with fake CLIs, no network, models or Docker daemon."""
import csv
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[2]

FAKE = r'''#!/usr/bin/env python3
from pathlib import Path
import sys,json,hashlib
def digest(data):
    return hashlib.sha256(data).hexdigest()
def capture(job):
    game=job/'game'
    preview=job/'verify/replay-preview'
    files={f.relative_to(game).as_posix():digest(f.read_bytes()) for f in game.rglob('*') if f.is_file()}
    frame=preview/'demos/demo/frames/frame_00000.png'
    frame.parent.mkdir(parents=True,exist_ok=True)
    frame.write_bytes(bytes.fromhex("89504e470d0a1a0a")+b"test")
    (frame.parent.parent/"demo.mp4").write_bytes(b"test")
    m=dict(runtime=dict(image='mock',godot='godot',ffmpeg='ffmpeg',runner='gd',capture='py'),
           settings=dict(fps=30,viewport=[640,480],record_size=[640,480],frame_interval_seconds=.5,
                         max_demo_seconds=20,max_demos=10),protocol='godot-process-frame-v2',
           project_sha256=digest(json.dumps(files,sort_keys=True).encode()),
           traces={'demo':files['demo_outputs/demo.json']},
           demos={'demo':dict(sample_frames=[0],frames_sha256=[digest(frame.read_bytes())],video_sha256=digest(b'test'))})
    (preview/'replay_manifest.json').write_text(json.dumps(m))

a=sys.argv
if Path(a[0]).name=='codex':
    job=Path(a[a.index('-o')+1]).parents[1]
    prompt=sys.stdin.read()
    assert 'gpt-6.1-terra' in a and 'model_reasoning_effort="high"' in a and 'service_tier="fast"' in a
    if job.name == 'work':
        branch = Path(a[a.index('-o')+1]).parent.name
        (job.parent/'game/project.godot').write_text(branch)
    elif '_pbr_v3' in job.name:
        assert 'Identify what most limits' in prompt and '../../../assets/library/' in prompt
        assert (job/'CONTRACT_PLAN.md').is_file() and not (job/'verifier').exists()
        (job/'REPAIR.md').write_text('checked demo')
        (job/'game/project.godot').write_text('repaired')
        if '_pbr_v3shot_' in job.name:
            import subprocess
            assert 'python3 shot.py' in prompt
            subprocess.check_output(['python3','shot.py','--scenario','demo'],timeout=30)
    else:
        if '_plan_v2_' in job.name:
            assert 'Plan before building' in prompt
            (job/'CONTRACT_PLAN.md').write_text('plan')
        (job/'game/project.godot').write_text('initial')
        (job/'game/demo_outputs').mkdir()
        (job/'game/demo_outputs/demo.json').write_text('{}')
        capture(job)
    print(json.dumps(dict(type='turn.completed',usage=dict(input_tokens=3,cached_input_tokens=1,output_tokens=2))))
elif 'inspect' in a or 'create' in a:
    print('mock')
elif 'shot' in a:
    folder=Path(next(i for i in a if i.endswith('dst=/work/checks')).split('src=')[1].split(',')[0])
    (folder/'game.png').write_bytes(bytes.fromhex('89504e470d0a1a0a')+bytes(1024))
elif '--capture-reference' in a:
    mount=next(i for i in a if i.endswith('dst=/work/project'))
    game = Path(a[a.index('--project')+1]).relative_to('/work/project')
    capture(Path(mount.split('src=')[1].split(',')[0])/game.parent)
elif 'cp' in a and '/logs/verifier/' in a[-2]:
    d=Path(a[-1])
    (d/'replay_manifest.json').write_bytes((d.parent/'verify/replay-preview/replay_manifest.json').read_bytes())
    (d/'breakdown.json').write_text(json.dumps(dict(build_ok=True,errors=[],reward=0.6,
                                                    judge={'model':'qwen4-max'},demos=[{}])))
'''

MOCK_SDK = """
import json
from types import SimpleNamespace as NS
class APIConnectionError(Exception): pass
class APITimeoutError(Exception): pass
class OpenAI:
    def __init__(self, **kwargs):
        self.chat = NS(completions=self)
    def __enter__(self): return self
    def __exit__(self, *args): pass
    def create(self, messages, **kwargs):
        if "preferred_base" in str(messages):
            answer = dict(preferred_base="branch_da", da_wins=["depth"], mv_wins=["feedback"],
                          conflict_risks=["inputs"], synthesis_steps=["add feedback"])
        else:
            answer = dict(winner="tie", axis_notes=dict(M_V="ok",D_A="ok"), rationale="equal")
        return NS(usage=None, choices=[NS(message=NS(content=json.dumps(answer)))])
"""


class CleanCheckout(unittest.TestCase):
    def test_all(self):
        with tempfile.TemporaryDirectory() as temp:
            base=Path(temp)/'test checkout'
            for file in ['scripts/run_abc.sh', 'scripts/run_abcd.sh', 'scripts/run_group_d.sh',
                         'scripts/auto_research/run_idea8_pareto_pdr.sh', 'gamecraft_bench/__init__.py','scripts/run_codex_gpt_6_1_terra.sh',
                         'scripts/run_codex_gpt_6_2.sh','splits/a2_split_v1.json',
                         'scripts/auto_research/game-dev',
                         'scripts/auto_research/run_idea1_contract_plan.sh','scripts/auto_research/abc_runner.py',
                         'scripts/auto_research/shot_client.py','scripts/auto_research/shot_renderer.py',
                         'scripts/auto_research/compare_c.py',
                         'tools/screenshot.sh','tools/screenshot.gd']:
                (base/file).parent.mkdir(parents=True,exist_ok=True)
                shutil.copy2(ROOT/file,base/file)
            shutil.copytree(ROOT/'gamecraft_bench/auto_research',base/'gamecraft_bench/auto_research')
            (base/'openai.py').write_text(MOCK_SDK)
            for d in ['assets/library','assets/library-oga','tasks/strategy-skirmish/tests','bin']:
                (base/d).mkdir(parents=True)
            for file in ['instruction.md','tests/rubric.json']:
                (base/'tasks/strategy-skirmish'/file).write_text('mock')
            for tool in ['docker','codex','godot']:
                f=base/'bin'/tool
                f.write_text(FAKE)
                f.chmod(0o755)
            env=dict(PATH=str(base/'bin')+os.pathsep+os.environ['PATH'],HOME=temp,
                     GAMECRAFT_BENCH_JUDGE_MODEL='qwen4-max',
                     GAMECRAFT_BENCH_JUDGE_OPENAI_BASE_URL='https://invalid.invalid',
                     GAMECRAFT_BENCH_JUDGE_OPENAI_API_KEY='offline')
            cmd=[str(base/'scripts/run_abc.sh'),'-p','strategy-skirmish','--fast']
            for attempt in range(2):
                r=subprocess.run(cmd,cwd=temp,env=env,capture_output=True,text=True)
                if r.returncode:
                    self.fail(r.stdout+r.stderr+''.join(f.read_text()[-600:] for f in base.rglob('*.log')))
                self.assertEqual(r.stdout.count('Reuse '),3*attempt)
            with (base/'jobs/compare24/abc_all.csv').open() as f:
                rows=list(csv.DictReader(f))
            self.assertEqual([r['group'] for r in rows],list('ABC'))
            self.assertEqual(rows[-1]['combined_output_tokens'],'4')
            r=subprocess.run(cmd+['--screenshots'],cwd=temp,env=env,capture_output=True,text=True)
            if r.returncode:
                self.fail(r.stdout+r.stderr+''.join(f.read_text()[-800:] for f in base.rglob('*.log')))
            self.assertEqual(r.stdout.count('Reuse '),2)
            with (base/'jobs/compare24/abc_all_shot.csv').open() as f:
                shot=list(csv.DictReader(f))[-1]
            self.assertEqual(shot['session_shots'],'1')
            self.assertEqual(shot['final_shots'],'1')

            full = [str(base/'scripts/run_abcd.sh'), '-p', 'strategy-skirmish', '--fast']
            for attempt in range(2):
                r = subprocess.run(full, cwd=temp, env=env, capture_output=True, text=True)
                if r.returncode:
                    self.fail(r.stdout+r.stderr+''.join(f.read_text()[-600:] for f in base.rglob('*.log')))
                self.assertEqual(r.stdout.count('Reuse '), 3+attempt)
                with (base/'jobs/compare24/abcd.csv').open() as f:
                    rows = list(csv.DictReader(f))
                self.assertEqual([r['group'] for r in rows], list('ABCD'))
                game = base/'jobs/manual'/rows[-1]['job']
                summary = json.loads((game/'run_summary.json').read_text())
                self.assertEqual(len(summary['valid_candidates']),4)
                self.assertEqual(len(summary['tournament_bracket']['matches']),3)
                self.assertEqual(rows[-1]['combined_output_tokens'], '8')
                if attempt:
                    self.assertEqual(first, summary)
                first = summary


if __name__=='__main__':
    unittest.main()

"""Workflow C: repair the matching planned game with fixed replay inputs."""
from contextlib import nullcontext
import hashlib, json, os, shutil, subprocess, time, traceback
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
REPAIR_PROMPT = """Improve an existing Godot game in one replay-guided repair session. Aim for a complete, polished game that delivers the experience described in the original brief.

## Inspect the game

Read the brief, CONTRACT_PLAN.md, and relevant source code. Treat the brief as the source of requirements and the plan as context.

View representative frames from every demo in before/demos/. Follow the player's experience from the first decision through gameplay, progression, and outcomes wherever shown. Compare what you see with the brief. Use code and runtime logs to investigate unclear behavior.

Identify what most limits the game today. Can players understand their choices and see the consequences? Do different units, enemies, abilities, or encounters create meaningful variation? Which parts still feel unfinished?

## Improve the player experience

Use your judgment to prioritize changes with the greatest player impact. You may address multiple issues and refactor related systems when necessary. If the core loop works, look for missing content, repetitive encounters, weak feedback, or unfinished presentation.

Where graphics look temporary, inspect the local asset libraries for suitable sprites, tiles, textures, or icons. Choose assets that fit the game's style and make important elements easier to distinguish. Include required licenses. Preserve intentional visual styles and working gameplay.

## Validate and submit

Run local checks and inspect screenshots of the revised game. Revisit the situations that motivated your changes. Check that the improvements are visible in normal play and that controls, progression, and outcomes still work.

Keep control bindings, scenario IDs, seeds, demo inputs, and the evaluation harness unchanged. Never add demo-specific behavior or hardcoded outcomes. Do not access hidden tests, rubrics, scores, judge feedback, or other experiments.

Work alone and submit one version without generating or ranking alternatives. In REPAIR.md, briefly connect the main changes to replay evidence, summarize your checks, and note remaining limitations.

## Original Game Brief

{{BRIEF}}
"""
JOBS = ROOT/'jobs/manual'
LOG = ROOT/'jobs/compare24/C'
PRE = 'verify/replay-preview'
PILOT = ('strategy-skirmish','shooter-neon-arena','strategy-towerdefense','shooter-wave-commander')
IMAGE = os.getenv('GAMECRAFT_BENCH_DOCKER_IMAGE','gamecraft-verifier-smoke:d64cc5d-judge-usage')
CTX = os.getenv('GAMECRAFT_BENCH_DOCKER_CONTEXT','colima-gamecraft-bench')
SOL_DEV = os.getenv('GAMECRAFT_SOL_DEV') == '1'
MODEL = 'gpt-6.2-sol' if SOL_DEV else 'gpt-6.1-terra'
TAG = 'sol62fast' if SOL_DEV else 'terra'
if SOL_DEV:
    LOG = ROOT/'jobs/sol-dev/C'

def check(ok,msg):
    if not ok:
        raise ValueError(msg)

def read(p):
    return json.loads(p.read_text())

def save(p,d):
    tmp=p.with_suffix('.tmp')
    tmp.write_text(json.dumps(d,indent=2)+'\n')
    tmp.replace(p)

def sha(p):
    return hashlib.sha256(p.read_bytes()).hexdigest()

def hashes(game):
    entries={}
    for p in game.rglob('*'):
        rel=p.relative_to(game)
        check(not p.is_symlink(),p)
        if rel.parts[0]!='.godot' and p.is_file():
            entries[rel.as_posix()]=sha(p)
    return hashlib.sha256(json.dumps(entries,sort_keys=True).encode()).hexdigest()

def source(r):
    t=r['task']
    check(t in TASKS and r['repeat'] in ('1','2'),t)
    suffix=f'_{TAG}_s'+r['repeat']
    target = '_pbr_v3' if r.get('version') == 'v3' else '_pbr1'
    if r.get('screenshots'):
        check(r['version']=='v3',t)
        target = '_pbr_v3shot'
    check(r['source']==t+'_plan_v2'+suffix and r['target']==t+target+suffix,t)
    b=JOBS/r['source']
    m=read(b/PRE/'replay_manifest.json')
    check(hashes(b/'game')==m['project_sha256']==r['source_project_sha256'],b)
    check(m==read(b/'verifier/replay_manifest.json') and (b/'CONTRACT_PLAN.md').read_text().strip(),b)
    check(len(m['traces'])==int(r['demos']) and m['traces'].keys()==m['demos'].keys(),b)
    for name,d in m['demos'].items():
        frames=b/PRE/'demos'/name/'frames'
        check(d['sample_frames'] and all(sha(frames/f'frame_{n:05d}.png')==d['frames_sha256'][n]
                                        for n in d['sample_frames']),frames)
    return m

split=read(ROOT/'splits/a2_split_v1.json')
TASKS=split['dev']+split['core_test']+split['extended_test']
def v3_pair(task, repeat, tier, screenshots=False):
    check(task in TASKS and repeat in (1,2) and tier in ('fast','default'), task)
    suffix = f'_{TAG}_s{repeat}'
    name = task+'_plan_v2'+suffix
    b = JOBS/name
    summary = read(b/'run_summary.json')
    check((summary['task'],summary['experiment'],summary['model'],summary['reasoning_effort']) ==
          (task,'plan_then_build_v2',MODEL,'high'), b)
    m = read(b/PRE/'replay_manifest.json')
    return dict(task=task, repeat=str(repeat), version='v3', tier=tier, source=name,
                screenshots=screenshots, target=task+('_pbr_v3shot' if screenshots else '_pbr_v3')+suffix, source_project_sha256=m['project_sha256'],
                demos=len(m['traces']))

def repair(r,p,b,log):
    a=p/'agent'
    a.mkdir()
    shutil.copytree(b/'game',p/'game',ignore=shutil.ignore_patterns('.godot'))
    shutil.copy2(b/'CONTRACT_PLAN.md',p/'CONTRACT_PLAN.md')
    shutil.copytree(b/PRE/'demos',p/'before/demos',ignore=shutil.ignore_patterns('*.mp4'))
    brief=(ROOT/'tasks'/r['task']/'instruction.md').read_text()
    setup="""Paths for this repair session: work in the current directory. Map /workspace/game/ to ./game/.
Only change game/ (except demo_outputs/) and REPAIR.md. The brief describes the original build, so preserve existing demo files even if it mentions creating them. Inspect representative images from each demo with view_image, and cite the demo IDs in REPAIR.md.
For local checks use /Applications/Godot.app/Contents/MacOS/Godot --headless --path game --quit-after 5 with HOME and user data under a temporary directory. The harness handles official replays after submission. Read assets only from ../../assets/library/ and ../../assets/library-oga/ and copy any used assets and licenses into game/. Do not read parent files, other jobs, credentials or use network services.

"""
    tier = r['tier']
    godot = os.getenv('GODOT_BIN') or shutil.which('godot') or '/Applications/Godot.app/Contents/MacOS/Godot'
    setup = setup.replace('../../assets/', '../../../assets/').replace('/Applications/Godot.app/Contents/MacOS/Godot',godot)
    renderer = nullcontext([])
    if r.get('screenshots'):
        from shot_renderer import serve
        renderer = serve(p, read(b/PRE/'replay_manifest.json')['runtime']['image'])
        setup += """Screenshot tool for this workspace (overrides any screenshot instructions below):
After editing the game, run python3 shot.py --scenario ID --frames 60 with an actual gameplay scenario ID from game/demo_outputs/*.json. Omit --scenario if none is defined. This renders the current project in an offline Linux Godot/Xvfb process. Wait for the path and open the PNG with view_image. Inspect at least one revised gameplay screenshot before submission, repeat after further changes, and cite the PNG filename and visible details in REPAIR.md. If the request fails, inspect the reported error and retry. Do not invoke graphical Godot, screencapture, Docker or game-dev yourself. Local Godot is for --headless checks only. Do not edit shot.py or checks/.

"""
    prompt=setup+REPAIR_PROMPT.replace('{{BRIEF}}',brief)
    (a/'prompt.md').write_text(prompt)
    (a/'requested_service_tier').write_text(tier+'\n')
    env={k:v for k,v in os.environ.items() if not k.startswith(('OPENAI_','DASHSCOPE_','GAMECRAFT_BENCH_JUDGE','CODEX_API_KEY'))}
    cmd=['codex','exec','-C',str(p),'-m',MODEL,'-c','model_reasoning_effort="high"',
         '-c',f'service_tier="{tier}"','-s','workspace-write','--ephemeral','--json','-o',str(a/'final_message.md'),'-']
    start=time.monotonic()
    check(prompt.count(brief)==1,'Original task must appear exactly once')
    with renderer as receipts, (a/'codex_events.jsonl').open('x') as out:
        subprocess.run(cmd,cwd=p,input=prompt,text=True,stdout=out,stderr=log,env=env,check=True)
    check((p/'REPAIR.md').read_text().strip(),'No repair report')
    events=[json.loads(s) for s in (a/'codex_events.jsonl').read_text().splitlines() if s.strip()]
    check(sum(e['type']=='turn.completed' for e in events)==1,'Expected one repair')
    check((p/'CONTRACT_PLAN.md').read_bytes()==(b/'CONTRACT_PLAN.md').read_bytes(),'Plan changed')
    project=hashes(p/'game')
    if r.get('screenshots'):
        print('Session screenshots',len(receipts),'matching final game',
              sum(x['project_sha256']==project for x in receipts),file=log,flush=True)
        save(a/'screenshots.json',receipts)
    save(a/'frozen.json',dict(repair_sec=round(time.monotonic()-start),project=project,
                             screenshots=receipts,source_project=r['source_project_sha256'],
                             prompt_sha256=sha(a/'prompt.md'),script_sha256=sha(Path(__file__))))

def finish(r,p,b,log,m):
    frozen=read(p/'agent/frozen.json')
    check(hashes(p/'game')==frozen['project'],'Modified frozen game')
    check({f.stem:sha(f) for f in (p/'game/demo_outputs').glob('*.json')}==m['traces'],'Input change')
    start=time.monotonic()
    img=m['runtime']['image']
    preview=p/PRE/'replay_manifest.json'
    if not preview.exists():
        print('Capture',p.name,flush=True,file=log)
        subprocess.run([str(JOBS/'game-dev'),'run',p.name,'env','GAMECRAFT_BENCH_REPLAY_IMAGE_ID='+img,
            'python','-m','gamecraft_bench.verifier','--project','/work/project/game',
            '--output','/work/project/'+PRE,'--capture-reference'],cwd=ROOT,check=True,stdout=log,
            stderr=subprocess.STDOUT,env=dict(os.environ,GAMECRAFT_BENCH_DOCKER_CONTEXT=CTX,GAMECRAFT_BENCH_DOCKER_IMAGE=img))
        frozen['capture_sec']=round(time.monotonic()-start)
        save(p/'agent/frozen.json',frozen)
    c=read(preview)
    check(c['project_sha256']==frozen['project'] and all(c[k]==m[k] for k in ('traces','protocol','runtime','settings')),'Replay mismatch')
    if not (p/'verifier/breakdown.json').exists():
        print('Judge',p.name,flush=True,file=log)
        subprocess.run(['scripts/run_codex_gpt_6_1_terra.sh','-p','tasks/'+r['task'],'--job-name',p.name,
                        '--model',MODEL,'--eval-only','--docker-image',img],cwd=ROOT,stdout=log,stderr=subprocess.STDOUT,check=True)
    d=read(p/'verifier/breakdown.json')
    check(d['build_ok'] and not d.get('errors') and d['reward'] is not None and d['judge']['model']=='qwen4-max'
          and len(d['demos'])==int(r['demos']) and c==read(p/'verifier/replay_manifest.json'),'Invalid evaluation')
    old=read(b/'run_summary.json')
    summary=read(p/'run_summary.json')
    u=summary['codex_usage']
    check(u['turns']==1 and u['output_tokens']>0,'Missing usage')
    summary.update(experiment='plan_build_replay_repair_'+r.get('version','v2'),source_job=b.name,repair_passes=1,
                   gen_wall_sec=frozen['repair_sec'],source_usage=old['codex_usage'],repair=frozen,
                   combined_usage={k:v+old['codex_usage'][k] for k,v in u.items()})
    save(p/'run_summary.json',summary)
    source(r)
    print('Scored',p.name,d['reward'],file=log,flush=True)

def run(r):
    p,b=JOBS/r['target'],JOBS/r['source']
    with (LOG/(p.name+'.log')).open('a') as log:
        try:
            m=source(r)
            if not p.exists():
                p.mkdir()
                print('Repair',p.name,flush=True,file=log)
                repair(r,p,b,log)
            check((p/'agent/requested_service_tier').read_text().strip()==r.get('tier','default'), 'Existing tier mismatch')
            finish(r,p,b,log,m)
            return True
        except Exception:
            traceback.print_exc(file=log)
            print('Check',p.name,flush=True)
            return False

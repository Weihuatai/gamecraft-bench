"""Run matched task/repeat pairs for A (direct), B (plan), C (repair B), D (specialists on A)."""
import argparse
import csv
import fcntl
import json
import os
from pathlib import Path
import shutil
from statistics import mean
import subprocess
import sys
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait

import compare_c as repair
from compare_c import ROOT, JOBS, PRE, MODEL, PILOT, TASKS, CTX, IMAGE, check, read, hashes

HERE = Path(__file__).resolve().parent
OUT = ROOT/('jobs/sol-dev' if repair.SOL_DEV else 'jobs/compare24')
SHELL = {'a': ['scripts/run_codex_gpt_6_1_terra.sh'],
         'b': ['scripts/auto_research/run_idea1_contract_plan.sh', '--plan-v2']}


def arguments(argv):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('group', nargs='?', choices=['a','b','c','d','all','abcd'], default='all')
    scope = parser.add_mutually_exclusive_group()
    scope.add_argument('--full', action='store_true', help='All 24 tasks, both repeats by default')
    scope.add_argument('-p', '--task', choices=TASKS, action='append', help='Task ID, repeatable')
    scope.add_argument('--pilot', action='store_true', help='Four dev tasks (default)')
    parser.add_argument('--repeat', choices=['1','2','both'], help='Default 1, both with --full')
    parser.add_argument('-j', '--workers', type=int, choices=range(1,5), default=4)
    parser.add_argument('--screenshots', action='store_true', help='C V3 with Docker/Xvfb during repair, separate job namespace')
    parser.add_argument('--fast', action='store_true', help='Request Fast for new jobs')
    parser.add_argument('--dry-run', action='store_true', help='Show plan without writing or running jobs')
    args = parser.parse_args(argv)
    tasks = TASKS if args.full else list(dict.fromkeys(args.task or PILOT))
    repeat = args.repeat or ('both' if args.full else '1')
    pairs = [(task,n) for n in ([1,2] if repeat=='both' else [int(repeat)]) for task in tasks]
    return args, pairs


def name(group, task, repeat, screenshots=False):
    if group == 'd':
        return f"ar_idea8_{name('a', task, repeat)}_{repair.TAG}"
    suffix = {'a':'', 'b':'_plan_v2', 'c':'_pbr_v3shot' if screenshots else '_pbr_v3'}[group]
    return f'{task}{suffix}_{repair.TAG}_s{repeat}'


def validated(group, task, repeat, screenshots=False):
    job = JOBS/name(group,task,repeat,screenshots)
    s = read(job/'run_summary.json')
    check((s['task'],s['model'],s['reasoning_effort'])==(task,MODEL,'high'),job)
    score = job
    if group=='a' and repeat==1 and not repair.SOL_DEV and not s.get('eval'):
        score = JOBS/f'{task}_terra_qwen4_s1'
    preview = read(score/PRE/'replay_manifest.json')
    check(hashes(job/'game')==preview['project_sha256'],job)
    check(preview==read(score/'verifier/replay_manifest.json'),score)
    bd = read(score/'verifier/breakdown.json')
    check(bd['build_ok'] and bd['judge']['model']=='qwen4-max' and not bd.get('errors')
          and bd['reward'] is not None and len(bd['demos'])==len(preview['traces'])>0,score)
    if group=='b':
        check(s['experiment']=='plan_then_build_v2' and (job/'CONTRACT_PLAN.md').read_text().strip(),job)
    if group=='c':
        validated('b',task,repeat)
        src = name('b',task,repeat)
        check(s['experiment']=='plan_build_replay_repair_v3' and s['source_job']==src,job)
        before = read(JOBS/src/PRE/'replay_manifest.json')
        check(all(preview[k]==before[k] for k in ('traces','settings','runtime','protocol')),job)
        check((job/'REPAIR.md').read_text().strip() and s['repair']['project']==preview['project_sha256'],job)
    if group == 'd':
        base = validated('a', task, repeat)
        original = read(JOBS/base['score_job']/PRE/'replay_manifest.json')
        check(s['experiment'] == 'ar_idea8_pareto_pdr' and s['source_job'] == base['job'], job)
        check(hashes(job/'work/p0/game') == original['project_sha256'], 'Source A changed')
        check(all(preview[k] == original[k] for k in ('traces','settings','runtime','protocol')),
              'D changed replay inputs or settings')
        winner = s['tournament_winner']
        check(winner in ('p0','branch_da','branch_mv','branch_fused')
              and winner in s['valid_candidates'], 'Invalid selected candidate')
        check(hashes(job/'work'/winner/'game') == preview['project_sha256'], 'Selected candidate changed')
        s['requested_service_tier'] = (job/'agent/requested_service_tier').read_text().strip()
        keys = ('input_tokens', 'cached_input_tokens', 'output_tokens')
        u = dict.fromkeys(keys, 0)
        for events in (job/'work').glob('branch_*/codex_events.jsonl'):
            for line in events.read_text().splitlines():
                if not line.strip():
                    continue
                event = json.loads(line)
                if event.get('type') == 'turn.completed':
                    for k in keys:
                        u[k] += event['usage'].get(k, 0)
        combined = {k: base[k]+u[k] for k in keys}
    else:
        u = s['codex_usage']
        check(u['output_tokens']>0, 'No recorded model output in '+job.name)
        combined = s.get('combined_usage',u)
    shots = s.get('repair',{}).get('screenshots',[])
    if group=='c' and screenshots:
        check(s['repair']['source_project']==before['project_sha256'],job)
        for shot in shots:
            check(repair.sha(job/'checks'/shot['file'])==shot['sha256'],job)
    return dict(session_shots=len(shots),final_shots=sum(i['project_sha256']==preview['project_sha256'] for i in shots),
                group=group.upper(), task=task, repeat=repeat, job=job.name,
                score_job=score.name, tier=s.get('requested_service_tier','unknown'),
                score=round(100*bd['reward'],6), demos=len(bd['demos']),
                input_tokens=u['input_tokens'],cached_input_tokens=u['cached_input_tokens'],
                output_tokens=u['output_tokens'],combined_output_tokens=combined['output_tokens'],
                combined_total_tokens=combined['input_tokens']+combined['output_tokens'])


def prepare(groups):
    for tool in ('docker','codex'):
        check(shutil.which(tool),f'Missing {tool}')
    if 'd' in groups:
        check(shutil.which('rsync'), 'Install rsync for D')
        subprocess.run(['python3','-c','import openai'], check=True)
    if 'c' in groups:
        godot = os.environ.get('GODOT_BIN') or shutil.which('godot') or '/Applications/Godot.app/Contents/MacOS/Godot'
        check(os.access(godot,os.X_OK),'Set GODOT_BIN to the Godot 4 executable')
    for item in ('library','library-oga'):
        check((ROOT/'assets'/item).is_dir(),f'Install assets/{item} first (see README.md)')
    subprocess.run(['bash','-ec','''
        if [[ -f .env ]]; then source .env; fi
        [[ "${GAMECRAFT_BENCH_JUDGE:-openai}" == openai &&
           "${GAMECRAFT_BENCH_JUDGE_MODEL:-}" == qwen4-max &&
           -n "${GAMECRAFT_BENCH_JUDGE_OPENAI_API_KEY:-}" &&
           -n "${GAMECRAFT_BENCH_JUDGE_OPENAI_BASE_URL:-}" ]] ||
           { echo 'Configure Qwen4-Max in .env (see README.md)' >&2; exit 1; }
    '''],cwd=ROOT,check=True)
    (JOBS/'.runtime').mkdir(parents=True,exist_ok=True)
    for src,dst in [(HERE/'game-dev', JOBS/'game-dev')]+[
        (ROOT/'tools'/f,JOBS/'.runtime'/f) for f in ('screenshot.gd','screenshot.sh')]:
        if not dst.exists():
            shutil.copy2(src,dst)
    subprocess.run([str(JOBS/'game-dev'),'doctor'],cwd=ROOT,check=True)


def execute(group,task,n,tier,screenshots=False):
    target = name(group,task,n,screenshots)
    job = JOBS/target
    if (job/'run_summary.json').is_file():
        result = validated(group,task,n,screenshots)
        print('Reuse',target,result['tier'],result['score'])
        return result
    log = OUT/group.upper()/(target+'.log')
    log.parent.mkdir(exist_ok=True)
    print('Run',target,tier)
    if group == 'd':
        source = validated('a', task, n)
        check(not job.exists(), f'Preserving incomplete job {job}. Inspect {log}')
        cmd = ['scripts/auto_research/run_idea8_pareto_pdr.sh', '-p', 'tasks/'+task,
               '--model', MODEL, '--source-job', source['job'], '--job-name', target]
        with log.open('a') as stream:
            subprocess.run(cmd, cwd=ROOT, env=dict(os.environ, GAMECRAFT_CODEX_TIER=tier),
                           stdout=stream, stderr=subprocess.STDOUT, check=True)
    elif group=='c':
        validated('b',task,n)
        row = repair.v3_pair(task,n,tier,screenshots)
        check(repair.source(row)['runtime']['image']==subprocess.check_output(
            ['docker','--context',CTX,'image','inspect','--format','{{.Id}}',IMAGE],text=True).strip(),
            'B replay image mismatch')
        check(repair.run(row),f'See {log}')
    else:
        check(not job.exists(), f'Preserving incomplete job {job}. Inspect {log}')
        cmd = SHELL[group]+['--model',MODEL,'-p','tasks/'+task,'--job-name',target]
        with log.open('a') as stream:
            code = subprocess.run(cmd,cwd=ROOT,env=dict(os.environ,GAMECRAFT_CODEX_TIER=tier),
                                  stdout=stream,stderr=subprocess.STDOUT).returncode
        check(code==0,f'Runner failed for {target}. See {log}')
    result = validated(group,task,n,screenshots)
    check(result['tier']==tier,'Unexpected requested service tier')
    print('Scored',target,result['score'])
    return result


def main(argv):
    args,pairs = arguments(argv)
    groups = 'abc' if args.group=='all' else args.group
    tier = 'fast' if args.fast else 'default'
    print(f'{MODEL} high | new jobs: {tier} | workers: {args.workers} | {len(groups)*len(pairs)} jobs')
    if args.dry_run:
        for g in groups:
            for task,n in pairs:
                job = JOBS/name(g,task,n,args.screenshots)
                status = 'check existing' if job.exists() else 'new'
                base = {'c':'b','d':'a'}.get(g)
                print(status, job.name, '<- '+name(base,task,n) if base else '')
        return
    OUT.mkdir(parents=True,exist_ok=True)
    with (OUT/'abc.lock').open('a') as lock:
        fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        if 'c' in groups:
            repair.LOG.mkdir(exist_ok=True)
            pilot_lock = (repair.LOG/'pilot.lock').open('a')
            fcntl.flock(pilot_lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        if groups == 'd':
            for task,n in pairs:
                check((JOBS/name('a',task,n)/'run_summary.json').is_file(),
                      f'Missing A job for {task} repeat {n}. Run Group A first.')
        if groups=='c':
            for task,n in pairs:
                check((JOBS/name('b',task,n)/'run_summary.json').is_file(),
                      f'Missing B job for {task} repeat {n}. Run Group B first.')
        if any(not (JOBS/name(g,t,n,args.screenshots)/'run_summary.json').is_file()
               for g in groups for t,n in pairs):
            prepare(groups)
        results = []
        failures = []
        suffix = '_shot' if args.screenshots else ''
        dest = OUT/('abcd.csv' if args.group == 'abcd' else f'abc_{args.group}{suffix}.csv')
        with ThreadPoolExecutor(max_workers=args.workers) as pool:
            for group in groups:
                pending = iter(pairs)
                active = {}
                blocked = False
                while True:
                    while not blocked and len(active)<args.workers:
                        pair = next(pending,None)
                        if pair is None:
                            break
                        task,n = pair
                        future = pool.submit(execute,group,task,n,tier,args.screenshots)
                        active[future] = name(group,task,n,args.screenshots)
                    if not active:
                        break
                    for future in wait(active,return_when=FIRST_COMPLETED).done:
                        target = active.pop(future)
                        try:
                            results.append(future.result())
                        except Exception as exc:
                            print('Failed',target,str(exc),flush=True)
                            failures.append(target)
                            events = JOBS/target/'agent/codex_events.jsonl'
                            last = events.read_text(errors='replace')[-1800:].lower() if events.exists() else ''
                            if group!='c' or len(failures)>=3 or any(err in last for err in
                                    ('usage limit','out of credits','rate limit','unauthorized')):
                                blocked = True
                            continue
                        tmp = dest.with_suffix('.tmp')
                        with tmp.open('w',newline='') as f:
                            writer = csv.DictWriter(f,fieldnames=list(results[0]))
                            writer.writeheader()
                            writer.writerows(sorted(results,key=lambda r:(r['group'],r['repeat'],TASKS.index(r['task']))))
                        tmp.replace(dest)
                        print(f'Completed {len(results)}/{len(groups)*len(pairs)}',flush=True)
                check(not failures, f'Inspect failed jobs: {failures}')
        print('Summary',dest)
        for group in groups:
            scores = [r['score'] for r in results if r['group'] == group.upper()]
            print(f'{group.upper()}  n={len(scores)}  mean={mean(scores):.2f}')


if __name__=='__main__':
    try:
        main(sys.argv[1:])
    except (ValueError, OSError, subprocess.CalledProcessError, KeyError) as exc:
        sys.exit(f'ABC stopped: {exc}')

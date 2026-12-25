"""Serve bounded, job-local screenshot requests while Codex edits the game."""
from contextlib import contextmanager
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import threading

from compare_c import JOBS, CTX, check, hashes, read, sha

CLIENT = Path(__file__).with_name('shot_client.py')


def publish(path, data):
    # Always create a fresh file before replacing an untrusted destination.
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as tmp:
        tmp.write(data)
    Path(tmp.name).replace(path)


def render(job, image, scenario=None, frames=60):
    check(type(frames) is int and 1 <= frames <= 300, 'Use 1–300 frames')
    check(scenario is None or isinstance(scenario,str) and
          re.fullmatch(r'[a-zA-Z0-9_.-]{1,96}',scenario), 'Invalid scenario ID')
    with tempfile.TemporaryDirectory(dir=JOBS, prefix='gcshot_') as temp:
        snap = Path(temp)
        game=job/'game'
        check(not game.is_symlink() and game.is_dir(), 'Missing game folder')
        shutil.copytree(game,snap/'game',symlinks=True,ignore=shutil.ignore_patterns('.godot'))
        project=hashes(snap/'game')
        cmd=[str(JOBS/'game-dev'),'shot',snap.name,'--frames',str(frames)]
        if scenario:
            cmd.extend(['--scenario',scenario])
        proc=subprocess.run(cmd,cwd=JOBS,env=dict(os.environ,GAMECRAFT_BENCH_DOCKER_CONTEXT=CTX,
                            GAMECRAFT_BENCH_DOCKER_IMAGE=image),stdout=subprocess.PIPE,
                            stderr=subprocess.STDOUT,text=True,timeout=180)
        check(proc.returncode==0,proc.stdout[-1500:])
        images=list((snap/'checks').glob('shot.*/game.png'))
        check(len(images)==1 and not images[0].is_symlink(), 'Missing screenshot')
        png=images[0].read_bytes()
        check(png.startswith(b'\x89PNG\r\n\x1a\n') and len(png)>512,'Invalid PNG')
        return png,dict(project_sha256=project,scenario=scenario,frames=frames,
                        width=int.from_bytes(png[16:20],'big'),height=int.from_bytes(png[20:24],'big'))


@contextmanager
def serve(job,image):
    folder=job/'checks'
    folder.mkdir(exist_ok=True)
    shutil.copy2(CLIENT,job/'shot.py')
    stop=threading.Event()
    receipts=[]
    def worker():
        while not stop.wait(.25):
            if folder.is_symlink():
                return
            for req in folder.glob('*.request'):
                if not re.fullmatch('[a-f0-9]{32}',req.stem) or req.is_symlink():
                    continue
                req=req.rename(req.with_suffix('.processing'))
                try:
                    check(req.stat().st_size<1024,'Invalid screenshot request')
                    args=read(req)
                    png,result=render(job,image,args.get('scenario'),args.get('frames',60))
                    path=req.with_suffix('.png')
                    publish(path,png)
                    result.update(file=path.name,sha256=sha(path))
                    receipts.append(result)
                except Exception as exc:
                    result={'error':str(exc)}
                publish(req.with_suffix('.reply'),json.dumps(result).encode())
    thread=threading.Thread(target=worker,daemon=True)
    thread.start()
    try:
        yield receipts
    finally:
        stop.set()
        thread.join()

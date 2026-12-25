"""Request one PNG of this job's current game from the local renderer."""
import argparse
import json
from pathlib import Path
import time
import uuid

if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--scenario', help='An existing demo scenario, omit for title')
    parser.add_argument('--frames', type=int, default=60, choices=None)
    args = parser.parse_args()
    folder = Path(__file__).resolve().parent/'checks'
    ticket = uuid.uuid4().hex
    temp = folder/(ticket+'.tmp')
    temp.write_text(json.dumps(vars(args)))
    temp.replace(folder/(ticket+'.request'))
    reply = folder/(ticket+'.reply')
    deadline = time.monotonic()+240
    while not reply.is_file():
        if time.monotonic()>deadline:
            raise SystemExit('Renderer timed out. Check checks/ for diagnostics.')
        time.sleep(.3)
    result=json.loads(reply.read_text())
    if 'error' in result:
        raise SystemExit(result['error'])
    print('Screenshot ready. Inspect with view_image:',folder/(ticket+'.png'))

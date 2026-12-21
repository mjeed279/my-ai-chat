"""Receive owner questions from trusted GitHub REST issue listings on stdin.
Run as python -m coordination.inbox. Writes only validated local room files.
"""
import json
import re
import sys
from datetime import datetime
from pathlib import Path

from hub import room

BASE = 'https://github.com/mjeed279/my-ai-chat/issues/'


def receive(rows, root=room.ROOT):
    known = room.load_all(root)
    seen = {url for _, m in known if m['author'] == 'owner' for url in m.get('evidence', [])}
    for x in rows:
        if ('pull_request' in x or (x.get('user') or {}).get('id') != 206410576
                or x.get('title') != '[Hub] رسالة للغرفة' or x.get('state') != 'open'):
            continue
        number = x.get('number')
        if type(number) != int or number <= 0:
            continue
        url = BASE + str(number)
        if x.get('html_url') != url or url in seen:
            continue
        ts = x['created_at']
        stamp = datetime.strptime(ts, '%Y-%m-%dT%H:%M:%SZ').strftime('%Y%m%dT%H%M%SZ')
        thread = f'owner-{number}'
        mid = f'{stamp}-owner-{thread}'
        path = root / ts[:7] / (mid + '.json')
        body = (x.get('body') or '').strip().replace('\r\n', '\n')
        reply = re.search(r'\n\n<!-- reply:([a-zA-Z0-9-]+) -->\Z', body)
        msg = dict(id=mid, ts=ts, thread=thread, author='owner', kind='question',
                   title=f'رسالة المالك #{number}', evidence=[url])
        if reply:
            msg['reply_to'] = reply[1]
            body = body[:reply.start()].strip()
        msg['body'] = body
        if (len(body) > 240 or path.exists() or room.check(known + [(path, msg)])
                or re.search(r'github_pat_|Bearer |\d{9,}', body, re.I)):
            print(f'Needs manual review #{number}', file=sys.stderr)
            continue
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open('x', encoding='utf-8') as f:
            json.dump(msg, f, ensure_ascii=False, indent=2)
            f.write('\n')
        seen.add(url)
        known.append((path, msg))
        yield path


if __name__ == '__main__':
    for path in receive(json.load(sys.stdin)):
        print(path)

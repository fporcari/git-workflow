"""Collect the snapshot a Regia page reads: issues, pull requests, waves, workflows,
releases, history and weekly throughput of one Forgejo repository, read through gw.

Run from the repository checkout:  python3 collect.py <project-dir>
<project-dir> holds regia.json, an optional project.py and site/ (see SKILL.md)."""
import datetime as dt
import json
import os
import re
import runpy
import subprocess
import sys
from collections import Counter
from pathlib import Path

HOME = sys.argv[1]
CFG = json.load(open(os.path.join(HOME, 'regia.json'), encoding='utf-8'))
REPO = CFG['repo']
SITE = os.path.join(HOME, 'site')
GW = str(Path(__file__).resolve().parents[3] / 'bin' / 'gw')
RELEASE = re.compile((CFG.get('release') or {}).get('title', r'^release_\d+'))
CITES = (CFG.get('release') or {}).get('cites', 'list')
LB = {'workflow': 'workflow', 'wave': 'wave/', **(CFG.get('labels') or {})}
BODY_MAX = 6000
CLOSES = re.compile(r'\b(?:fix(?:e[sd])?|close[sd]?|resolve[sd]?)\s+#(\d+)', re.I)
DEPENDS = re.compile(r'^.*\b(?:depends on|blocked by|dipende da|aspetta)\b.*$', re.I | re.M)


def api(endpoint):
    out = subprocess.run([GW, 'api', endpoint], capture_output=True, text=True, check=True).stdout
    return json.loads(out)


def paged(endpoint):
    rows, page = [], 1
    while True:
        sep = '&' if '?' in endpoint else '?'
        chunk = api(f'{endpoint}{sep}limit=50&page={page}')
        rows += chunk
        if len(chunk) < 50:
            return rows
        page += 1


def week(iso):
    d = dt.date.fromisoformat(iso[:10])
    return (d - dt.timedelta(days=d.weekday())).isoformat()


def clip(text):
    text = (text or '').replace('\r\n', '\n').strip()
    return text if len(text) <= BODY_MAX else text[:BODY_MAX] + '\n\n[…]'


def names(i):
    return [l['name'] for l in i.get('labels') or []]


def wave_of(i):
    return next((n[len(LB['wave']):] for n in names(i) if n.startswith(LB['wave'])), '')


def slim(i):
    return {
        'n': i['number'], 'title': i['title'], 'state': i['state'], 'labels': names(i),
        'assignees': [a['login'] for a in i.get('assignees') or []],
        'milestone': (i.get('milestone') or {}).get('title') or '', 'wave': wave_of(i),
        'author': (i.get('user') or {}).get('login') or '',
        'created': i['created_at'][:10], 'updated': i['updated_at'][:10],
        'closed': (i.get('closed_at') or '')[:10], 'comments': i.get('comments') or 0,
        'url': i['html_url'], 'body': clip(i.get('body')),
    }


issues_all = paged(f'repos/{REPO}/issues?state=all&type=issues')
pulls_all = paged(f'repos/{REPO}/pulls?state=all')
labels_all = paged(f'repos/{REPO}/labels')
ISSUE_NUMBERS = {i['number'] for i in issues_all}
issue_by_n = {i['number']: i for i in issues_all}
pull_by_n = {p['number']: p for p in pulls_all}


def closes(body):
    return sorted({int(n) for n in CLOSES.findall(body or '')} & ISSUE_NUMBERS)


def refs(pull):
    found = set(closes(pull.get('body')))
    found |= {int(n) for n in re.findall(r'\brefs?\s+#(\d+)', pull.get('body') or '', re.I)}
    found |= {int(n) for n in re.findall(r'\(#(\d+)\)', pull.get('title') or '')}
    return sorted(found & ISSUE_NUMBERS)


def wave_row(label):
    code = label['name'][len(LB['wave']):]
    head = (label.get('description') or '').split('. ')[0]
    mine = [i for i in issues_all if label['name'] in names(i)]
    return {'key': code, 'title': f'{code} · {head[:1].lower()}{head[1:]}' if head else code,
            'text': label.get('description') or '',
            'open': sum(i['state'] == 'open' for i in mine), 'closed': sum(i['state'] != 'open' for i in mine)}


def workflow_row(i):
    deps = sorted({int(n) for line in DEPENDS.findall(i.get('body') or '') for n in re.findall(r'#(\d+)', line)}
                  & ISSUE_NUMBERS - {i['number']})
    return {'n': i['number'], 'code': '', 'name': re.sub(r'^\[\w+\]\s*', '', i['title']), 'wave': wave_of(i),
            'title': i['title'], 'state': i['state'], 'labels': names(i), 'deps': deps, 'deps_text': '',
            'blocked_text': '', 'asks': [], 'url': i['html_url'], 'updated': i['updated_at'][:10]}


milestones = [{'id': m['id'], 'title': m['title'], 'state': m['state'], 'open': m['open_issues'],
               'closed': m['closed_issues'], 'due': (m.get('due_on') or '')[:10], 'text': m.get('description') or ''}
              for m in api(f'repos/{REPO}/milestones?state=all')]
waves = [wave_row(l) for l in sorted(labels_all, key=lambda l: l['name']) if l['name'].startswith(LB['wave'])]
issues = [slim(i) for i in issues_all if i['state'] == 'open']
closed = [{'n': i['number'], 'title': i['title'], 'closed': (i.get('closed_at') or '')[:10]}
          for i in issues_all if i['state'] != 'open']
prs = []
for p in pulls_all:
    if p['state'] != 'open':
        continue
    row = slim(p)
    row.update(head=p['head']['ref'], base=p['base']['ref'], draft=bool(p.get('draft')),
               mergeable=p.get('mergeable'), closes=closes(p.get('body')), refs=refs(p))
    prs.append(row)
DEFAULT = api(f'repos/{REPO}').get('default_branch') or 'main'


def is_release(p):
    return bool(p.get('merged') and p['base']['ref'] == DEFAULT and RELEASE.search(p['title']))


merged_prs = [{'n': p['number'], 'title': p['title'], 'merged': (p.get('merged_at') or '')[:10],
               'closes': closes(p.get('body')), 'author': (p.get('user') or {}).get('login') or ''}
              for p in pulls_all if p.get('merged') and not is_release(p)]
merged_prs.sort(key=lambda r: r['merged'], reverse=True)

log = subprocess.run(['git', 'log', '--format=%ad|%s', '--date=short'], capture_output=True, text=True).stdout.splitlines()
releases = []
for p in pulls_all:
    if not is_release(p):
        continue
    body = p.get('body') or ''
    listed = re.findall(r'#(\d+)\b' if CITES == 'all' else r'^\s*[-*]\s+#(\d+)\b', body, re.M)
    cited = {int(n) for n in listed} - {p['number']}
    included = sorted(n for n in cited if n in pull_by_n)
    via = {}
    for n in included:
        for issue in refs(pull_by_n[n]):
            via.setdefault(issue, []).append(n)
    releases.append({'date': p['merged_at'][:10], 'name': p['title'], 'pr': p['number'], 'prs': included,
                     'issues': sorted(set(refs(p)) | (cited & ISSUE_NUMBERS) | set(via)),
                     'via': {str(k): v for k, v in via.items()}})
releases.sort(key=lambda r: (r['date'], r['pr']), reverse=True)

shipped = {n: r['date'] for r in reversed(releases) for n in r['prs'] if n in pull_by_n}
shipped.update({r['n']: r['merged'] for r in merged_prs})
delivered_once, last_seen = [], {}
for n, d in sorted(shipped.items(), key=lambda kv: kv[1]):
    title = pull_by_n[n]['title']
    twin = title in last_seen and (dt.date.fromisoformat(d) - dt.date.fromisoformat(last_seen[title])).days <= 7
    last_seen[title] = d
    if not twin:
        delivered_once.append((n, d))
part = {
    'history': sorted(({'date': d, 'title': pull_by_n[n]['title'], 'text': clip(pull_by_n[n].get('body'))[:1800],
                        'refs': refs(pull_by_n[n])} for n, d in delivered_once),
                      key=lambda h: h['date'], reverse=True),
    'decisions': [], 'delivered': [], 'phases': [],
    'workflows': [workflow_row(i) for i in issues_all if LB['workflow'] in names(i)],
}
meta = {k: v for k, v in CFG.items() if k not in ('artifact', 'collaudo_artifact')}
hook = os.path.join(HOME, 'project.py')
if os.path.exists(hook):
    own = runpy.run_path(hook)['extend']({
        'cfg': CFG, 'issues': issues_all, 'pulls': pulls_all, 'labels': labels_all, 'issue_by_n': issue_by_n,
        'refs': refs, 'closes': closes, 'part': {**part, 'releases': releases}})
    meta.update(own.pop('meta', {}))
    releases = own.pop('releases', releases)
    part.update(own)

history, decisions, workflows = part['history'], part['decisions'], part['workflows']
for h in history:
    h.setdefault('w', [])
for w in workflows:
    for k in w['asks']:
        d = next((d for d in decisions if d['k'] == k), None)
        if d and w['n'] not in d['blocks']:
            d['blocks'].append(w['n'])
    hits = [h for h in history if w['n'] in h['refs'] or (w['code'] and w['code'][1:] in h['w'])]
    w['entries'] = len(hits)
    w['last'] = hits[0]['date'] if hits else ''
for d in decisions:
    own = [b for b in d['blocks'] if b in d['refs']]
    if own:
        d['blocks'] = own
for w in workflows:
    mine = [k for k in w['asks'] if any(d['k'] == k and w['n'] in d['blocks'] for d in decisions)]
    if mine:
        w['asks'] = mine

commits = Counter(week(l.split('|')[0]) for l in log)
opened = Counter(week(i['created_at']) for i in issues_all)
closed_w = Counter(week(i['closed_at']) for i in issues_all if i.get('closed_at'))
merged_w = Counter(week(p['merged_at']) for p in pulls_all if p.get('merged_at'))
today = dt.date.today()
start = today - dt.timedelta(days=today.weekday())
weeks = [(start - dt.timedelta(weeks=k)).isoformat() for k in range(23, -1, -1)]
activity = [{'w': w, 'commits': commits[w], 'opened': opened[w], 'closed': closed_w[w], 'merged': merged_w[w]}
            for w in weeks]

meta.update({
    'at': dt.datetime.now().astimezone().isoformat(timespec='minutes'),
    'first_commit': log[-1].split('|')[0], 'commits': len(log),
    'issues_total': len(issues_all), 'prs_total': len(pulls_all),
    'prs_merged': sum(1 for p in pulls_all if p.get('merged_at')),
    'default_branch': DEFAULT,
})
meta.setdefault('critical', '')
if CFG.get('collaudo_artifact'):
    meta.setdefault('collaudo', CFG['collaudo_artifact'].get('url') or '')
data = {
    'meta': meta, 'labels': [l['name'] for l in labels_all], 'milestones': milestones, 'waves': waves,
    'issues': issues, 'closed': closed, 'prs': prs, 'releases': releases, 'merged': merged_prs[:80],
    'activity': activity, **part,
}
testing = os.path.join(SITE, 'collaudo.json')
if os.path.exists(testing):
    ids = [o['id'] for o in json.load(open(testing, encoding='utf-8'))['osservazioni']]
    data['obs_refs'] = {k: v for k, v in ((oid, sorted(i['number'] for i in issues_all if oid in (i.get('body') or '')))
                                          for oid in ids) if v}
os.makedirs(SITE, exist_ok=True)
json.dump(data, open(os.path.join(SITE, 'data.json'), 'w', encoding='utf-8'), ensure_ascii=False, separators=(',', ':'))
print({k: (len(v) if isinstance(v, list) else '…') for k, v in data.items()})

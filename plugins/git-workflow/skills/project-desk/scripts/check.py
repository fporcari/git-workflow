"""Open a project page offline, with a stubbed archive, and report what it shows.
No network, no desktop bridge: it proves the page renders its data, not that the
published artifact or the installed app works.

    python3 check.py <project-dir> [--shot <png>] [--tab <name>]     the Regia, with its real snapshot
    python3 check.py <project-dir> --collaudo [--shot <png>]         the testers' page, with sample rounds

Prints what each part shows (for the Regia one line per tab and sub-tab), then the
JavaScript errors. Exit 1 when there is any error or the page cannot be driven."""
import html
import json
import os
import re
import subprocess
import sys
import tempfile

CHROME = '/Applications/Google Chrome.app/Contents/MacOS/Google Chrome'
STUB = r"""<script>
(()=>{const store={docs:{},drafts:{},decisions:{},wf:{},live:{},sel:{},giro:{}};
 const subs={};const snap=c=>({docs:Object.entries(store[c]||{}).map(([id,v])=>({id,exists:true,data:()=>v})),metadata:{fromCache:false}});
 const fire=c=>(subs[c]||[]).forEach(f=>f(snap(c)));
 const db={collection:c=>({onSnapshot:(n)=>{(subs[c]=subs[c]||[]).push(n);setTimeout(()=>n(snap(c)),50);return()=>{}}}),
  doc:p=>{const[c,id]=p.split('/');return {set:async d=>{(store[c]=store[c]||{})[id]=d;fire(c)},delete:async()=>{delete store[c][id];fire(c)}}}};
 const user={id:async()=>"u1",can:async()=>true,profiles:async ids=>Object.fromEntries(ids.map(i=>[i,{name:"Tester"}]))};
 const sample=async(input)=>{const last=Array.isArray(input)?input[input.length-1].content:input;window.__lastPrompt=Array.isArray(input)?input[0].content:input;
  return {text:"Stub answer to: "+last.slice(0,60)+"\n\n```proposte\n[{\"title\":\"[TASK] Stub proposal\",\"labels\":[],\"body\":\"## Context\\nstub\"}]\n```"}};
 window.claude={use:async n=>({db,user,sample,desktop:null})[n]??null};
 const of=window.fetch,js=v=>Promise.resolve(v?new Response(JSON.stringify(v)):new Response('',{status:404}));
 window.fetch=(u,...a)=>u==='data.json'?js(window.__DATA):u==='collaudo.json'?js(window.__COL):u==='icon.png'?js(null):of(u,...a);
})();
</script>
"""
DRIVER = r"""<script>
window.__errs=[];addEventListener('error',e=>__errs.push('ERR '+e.message+' @'+e.lineno));addEventListener('unhandledrejection',e=>__errs.push('REJ '+(e.reason&&e.reason.message||e.reason)));
setTimeout(async()=>{const out=[];const w=ms=>new Promise(r=>setTimeout(r,ms));const $=id=>document.getElementById(id);const t=e=>((e||{}).textContent||'').replace(/\s+/g,' ').trim();
 try{
 out.push('title: '+t($('ptitle'))+' | '+t($('obig'))+' | flows='+document.querySelectorAll('.wf').length);
 for(const b of [...document.querySelectorAll('#tabs button')].filter(b=>!b.hidden)){b.click();await w(70);const v=b.dataset.tab,sec=document.querySelector('[data-view='+v+']');
  const line=p=>out.push(p+': rows='+sec.querySelectorAll('.row').length+' det='+t(sec.querySelector('.detail')).slice(0,70));line(v);
  const sb=()=>[...sec.querySelectorAll('button[data-s]')];for(let i=0;i<sb().length;i++){const n=t(sb()[i]);sb()[i].click();await w(50);line('  '+v+' / '+n)}}
 document.querySelector('#tabs [data-tab=oggi]').click();await w(60);const f=document.querySelector('.wf');if(f){f.click();await w(50);out.push('flow: '+t($('wfd')).slice(0,120))}
 $('chatbtn').click();await w(50);$('cin').value='Stato del progetto';$('cform').requestSubmit();await w(400);
 out.push('chat: '+t($('clog')).slice(0,110)+' | prompt '+(window.__lastPrompt||'').length+' chars');
 const want=location.search.slice(1);if(want){$('cclose').click();document.querySelector('#tabs [data-tab='+want+']').click()}
 }catch(e){out.push('DRIVER '+e.message+' '+(e.stack||'').split('\n')[1])}
 const p=document.createElement('pre');p.id='__t';p.hidden=true;p.textContent=out.concat(__errs).join('\n');document.body.appendChild(p)},900);
</script>
"""


C_STUB = r"""<script>
(()=>{const store=__SEED__;
 const subs={};const doc=(c,id)=>({id,exists:!!(store[c]||{})[id],data:()=>(store[c]||{})[id]});
 const snap=(c,f,dir)=>{let ids=Object.keys(store[c]||{});if(f)ids.sort((a,b)=>{const x=store[c][a][f],y=store[c][b][f];return (x>y?1:x<y?-1:0)*(dir==='desc'?-1:1)});return {docs:ids.map(i=>doc(c,i)),metadata:{fromCache:false}}};
 const fire=c=>(subs[c]||[]).forEach(f=>f());
 const coll=(c,f,dir)=>({orderBy:(g,d)=>coll(c,g,d),onSnapshot:ok=>{(subs[c]=subs[c]||[]).push(()=>ok(snap(c,f,dir)));setTimeout(()=>ok(snap(c,f,dir)),40);return()=>{}},
  doc:id=>({set:async d=>{(store[c]=store[c]||{})[id]=d;fire(c)},update:async d=>{Object.assign(store[c][id],d);fire(c)},
   onSnapshot:ok=>{(subs[c]=subs[c]||[]).push(()=>ok(doc(c,id)));setTimeout(()=>ok(doc(c,id)),40);return()=>{}}})});
 const comments={canSendToClaude:async()=>'available',anchorFor:async()=>({}),sendToClaude:async m=>{window.__sent=m.text}};
 window.claude={use:async n=>({db:{collection:c=>coll(c)},comments})[n]??null};
 const of=window.fetch;window.fetch=(u,...a)=>u==='page.json'?Promise.resolve(window.__PAGE?new Response(JSON.stringify(window.__PAGE)):new Response('',{status:404})):of(u,...a);
})();
</script>
"""
C_SEED = {
    'giri': {'g1': {'giro': '01/03', 'ordine': 1, 'titolo': 'Primo giro', 'testo': 'Sample first round.'},
             'g2': {'giro': '08/03', 'ordine': 2, 'titolo': 'Secondo giro', 'testo': 'Sample second round.', 'noti': ['Left for later']}},
    'prove': {'p1': {'giro': '01/03', 'ordine': 1, 'titolo': 'Old entry', 'stato': 'da provare', 'chi': 'user.a', 'n': '#1', 'testo': 'Try it.', 'ok': '2026-03-02T10:00:00Z'},
              'p2': {'giro': '08/03', 'ordine': 2, 'titolo': 'Ready entry', 'stato': 'da provare', 'chi': 'user.a', 'n': '#2', 'testo': 'Try this.', 'ok': ''},
              'p3': {'giro': '08/03', 'ordine': 3, 'titolo': 'Coming entry', 'stato': 'in arrivo', 'chi': 'user.b', 'n': '#3', 'testo': 'Not yet live.', 'ok': ''},
              'p0': {'giro': '', 'ordine': 0, 'titolo': 'Entry without a round', 'stato': 'da provare', 'chi': '', 'n': '', 'testo': '', 'ok': ''}},
    'osservazioni': {'o1': {'tipo': 'osservazione', 'pagina': 'Sample page', 'utente': 'user.a', 'fatto': 'Did this.', 'atteso': 'That.',
                            'successo': 'Something else.', 'creato': '2026-03-08T09:00:00Z', 'numero': '7', 'risposta': 'Fixed in the next round.', 'verificata': ''}},
    'release': {'stato': {'nota': 'Sample status note.'}},
}
C_DRIVER = r"""<script>
window.__errs=[];addEventListener('error',e=>__errs.push('ERR '+e.message+' @'+e.lineno));addEventListener('unhandledrejection',e=>__errs.push('REJ '+(e.reason&&e.reason.message||e.reason)));
setTimeout(async()=>{const out=[];const w=ms=>new Promise(r=>setTimeout(r,ms));const $=id=>document.getElementById(id);const t=e=>((e||{}).textContent||'').replace(/\s+/g,' ').trim();
 try{
 out.push('title: '+t($('ttl'))+' | '+t($('sub')));
 out.push('round: '+t($('rel'))+' | entries='+$('rel-list').querySelectorAll('li:not(.vuoto)').length+' | note='+t($('rel-agg'))+' | left out='+$('rel-noti-list').children.length);
 out.push('past rounds: '+[...document.querySelectorAll('#rel-past details')].map(d=>t(d.querySelector('summary'))+' ('+d.querySelectorAll('li').length+')').join(', '));
 out.push('side: address='+(!$('addr-box').hidden)+' users='+$('users').rows.length+' options='+$('utente').options.length);
 out.push('sent: '+$('list').querySelectorAll('.item').length+' open, '+$('ok-list').querySelectorAll('.item').length+' confirmed');
 const box=$('rel-list').querySelector('input[type=checkbox]');box.click();await w(120);out.push('tick: '+t($('rel-list').querySelector('li.fatta .check')));
 $('fatto').value='Check run';$('f').requestSubmit();await w(200);out.push('send: '+t($('status'))+' | open now '+$('list').querySelectorAll('.item').length+' | to Claude '+(window.__sent||'').split('\n')[0]);
 }catch(e){out.push('DRIVER '+e.message+' '+(e.stack||'').split('\n')[1])}
 const p=document.createElement('pre');p.id='__t';p.hidden=true;p.textContent=out.concat(__errs).join('\n');document.body.appendChild(p)},700);
</script>
"""


def embed(path):
    return open(path, encoding='utf-8').read().replace('</', '<\\/') if os.path.exists(path) else 'null'


def one(page, old, new):
    assert page.count(old) == 1, 'page layout not recognised'
    return page.replace(old, new)


home, args = sys.argv[1], sys.argv[2:]
shot = args[args.index('--shot') + 1] if '--shot' in args else None
tab = args[args.index('--tab') + 1] if '--tab' in args else ''
if '--collaudo' in args:
    folder = os.path.join(home, 'collaudo')
    page = open(os.path.join(folder, 'index.html'), encoding='utf-8').read()
    seed = f"<script>window.__PAGE={embed(os.path.join(folder, 'page.json'))};</script>\n"
    page = one(page, '<script>\n(async function () {', C_STUB.replace('__SEED__', json.dumps(C_SEED)) + seed + '<script>\n(async function () {')
    page = one(page, '</body>', C_DRIVER + '</body>')
else:
    site = os.path.join(home, 'site')
    page = open(os.path.join(site, 'index.html'), encoding='utf-8').read()
    seed = f"<script>window.__DATA={embed(os.path.join(site, 'data.json'))};window.__COL={embed(os.path.join(site, 'collaudo.json'))};</script>\n"
    page = one(page, '<script>\n(async()=>{', STUB + seed + '<script>\n(async()=>{')
    page = page.replace('<div id="toast"', DRIVER + '<div id="toast"', 1)
with tempfile.TemporaryDirectory() as tmp:
    test = os.path.join(tmp, 'test.html')
    open(test, 'w', encoding='utf-8').write(page)
    url = 'file://' + test + ('?' + tab if tab else '')
    base = [CHROME, '--headless=new', '--disable-gpu', '--hide-scrollbars', '--window-size=1440,1000', '--virtual-time-budget=12000']
    dom = subprocess.run([*base, '--dump-dom', url], capture_output=True, text=True).stdout
    if shot:
        subprocess.run([*base, '--screenshot=' + os.path.abspath(shot), url], capture_output=True)
m = re.search(r'<pre id="__t"[^>]*>(.*?)</pre>', dom, re.S)
report = html.unescape(m.group(1)) if m else 'DRIVER no result: the page did not finish loading'
print(report)
sys.exit(1 if re.search(r'^(ERR|REJ|DRIVER) ', report, re.M) else 0)

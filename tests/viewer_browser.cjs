'use strict';
// Optional end-to-end checks. Only a generated library and a temporary home are used.
const {test} = require('node:test');
const assert = require('node:assert/strict');
const {spawn} = require('node:child_process');
const {once} = require('node:events');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');
const {createInterface} = require('node:readline');
const {chromium} = require('playwright-core');

const root = '00000000-0000-0000-0000-000000000001';
const child = 'agent-worker';

function fixture(base) {
  const dir = path.join(base, 'claude-' + root);
  const sessions = {
    [root]: {role:'main', parent:null},
    [child]: {role:'subagent', parent:root},
    ['recall-' + root]: {role:'recall', parent:null}
  };
  function journal(id, entries, context=dir) {
    const dest = path.join(context, 'sessions', id);
    fs.mkdirSync(dest, {recursive:true});
    const lines = entries.map(([kind,value,ms],i) => JSON.stringify({
      kind, seq:i+1, event_id:id+'-'+i, payload:typeof value==='string'?{text:value}:value,
      ts:new Date(Date.UTC(2026,0,1)+(ms??i*1000)).toISOString()
    }));
    fs.writeFileSync(path.join(dest, 'events.jsonl'), lines.join('\n')+'\n');
  }
  const reply=(text,ms)=>['item.completed',{item:{type:'agentMessage',phase:'final_answer',text}},ms];
  journal(root, [
    ['user.message','Prepare a demo'], ['user.message','Check results'],
    ['item.started',{item:{type:'commandExecution',command:'git status'}},1100],
    ['item.completed',{item:{type:'commandExecution',status:'completed',exitCode:0}},1200],
    reply('All checks passed',1800)
  ]);
  const notes=Array.from({length:70}, (_,i)=>['note','Observation '+i,i*1000]);
  notes.splice(2,0,reply('Reviewed the output',1500));
  journal(child, notes);
  journal('recall-' + root, [['user.message','Input only']]);
  fs.writeFileSync(path.join(dir,'.claude-tree.json'), JSON.stringify({version:1, root, sessions}));
  const mixed=path.join(base,'codex-'+dual);
  journal(dual,[['user.message','Native request']],mixed);
  journal('hook-'+dual,[['user.message','Callback request']],mixed);
  journal('hook-'+hookOnly,[['user.message','Only callbacks']],path.join(base,'codex-'+hookOnly));
}

const dual='00000000-0000-0000-0000-000000000002';
const hookOnly='00000000-0000-0000-0000-000000000003';

async function openViewer(t){
  const temp = fs.mkdtempSync(path.join(os.tmpdir(),'contexts-ui-'));
  t.after(()=>fs.rmSync(temp,{recursive:true,force:true}));
  fixture(temp);
  const server = spawn('./ctx',['--archive',temp,'viewer','--port','0'],{
    cwd:path.resolve(__dirname,'..'), stdio:['ignore','pipe','inherit']
  });
  t.after(async ()=>{
    if(server.exitCode===null && server.signalCode===null){
      const closed=once(server,'exit');
      server.kill('SIGINT');
      await closed;
    }
  });
  const output=createInterface({input:server.stdout});
  const [url]=await once(output,'line');
  const browser=await chromium.launch({channel:'chrome',headless:true});
  t.after(()=>browser.close());
  const page=await browser.newPage();
  page.setDefaultTimeout(6000);
  return {page,url,temp};
}

test('Codex defaults to native and keeps alternate recordings under Data sources',async t=>{
  const {page,url}=await openViewer(t);
  const link=id=>url+'?context=codex-'+id+'&session='+id;
  const starts=[];
  await page.route(/\/api\/review(?:\?|$)/,route=>{
    if(route.request().method()!=='POST')return route.continue();
    starts.push(route.request().url());
    return route.abort();
  });
  const toggle=page.getByText('Data sources',{exact:true});
  const hook=page.getByRole('button',{name:'Plugin hooks',exact:true});
  const native=page.getByRole('button',{name:'Native log',exact:true});
  const text=page.locator('#timeline .message.user .prose').first();
  await page.goto(link(dual));
  await text.waitFor();
  assert.equal(await text.innerText(),'Native request');
  const review=page.locator('#review-action');
  await review.click();
  await page.waitForSelector('#review-confirm[open]');
  await page.keyboard.press('Escape');
  await page.waitForSelector('#review-confirm',{state:'hidden'});
  assert.equal(await page.locator('#source-choice').count(),0);
  assert.ok(!await hook.isVisible());
  await toggle.focus();
  await page.keyboard.press('Enter');
  assert.equal(await native.getAttribute('aria-pressed'),'true');
  await page.keyboard.press('Escape');
  assert.ok(!await hook.isVisible());
  assert.ok(await toggle.evaluate(el=>el===document.activeElement));
  await toggle.click();
  await page.click('#title');
  assert.ok(!await hook.isVisible());
  await toggle.click();
  await hook.click();
  await page.waitForSelector('.recording-source');
  assert.equal(await text.innerText(),'Callback request');
  assert.equal(await review.isVisible(),false);
  const saved=page.url();
  assert.equal(new URL(saved).searchParams.get('source'),'hook');
  await page.goBack();
  await text.waitFor();
  assert.equal(await text.innerText(),'Native request');
  await page.goto(saved);
  await page.waitForSelector('.recording-source');
  assert.equal(await text.innerText(),'Callback request');
  await toggle.click();
  assert.equal(await hook.getAttribute('aria-pressed'),'true');
  await native.click();
  await text.waitFor();
  assert.equal(await text.innerText(),'Native request');
  await page.click('#drawer-toggle');
  await page.fill('#library-search','Plugin hooks');
  assert.equal(await page.locator('.session-select').count(),2);
  assert.equal(await page.locator('.session-select.selected small').innerText(),'Native log');
  await page.locator('.session-select:not(.selected)').click();
  await text.waitFor();
  assert.equal(new URL(page.url()).searchParams.get('session'),hookOnly);
  assert.equal(await text.innerText(),'Only callbacks');
  assert.equal(await toggle.count(),0);
  assert.equal(await page.locator('#source-choice').count(),0);
  await page.goto(link(hookOnly));
  await text.waitFor();
  assert.equal(await text.innerText(),'Only callbacks');
  assert.equal(await review.isVisible(),false);
  assert.deepEqual(starts,[]);
});

test('chronological session, role filters, directory and original event history', {timeout:45000}, async t=>{
  const {page,url,temp}=await openViewer(t);
  await page.addInitScript(()=>{
    Object.defineProperty(navigator,'clipboard',{value:{
      async writeText(text){window.copiedText=text;}
    }});
  });
  async function checkIds(session) {
    const header=page.locator('#location-top');
    assert.equal(await header.locator('.id-details').count(),0);
    for(const [name,value] of [['Session',session],['Context','claude-'+root]]){
      const kind=name.toLowerCase(),label=name+' ID';
      assert.ok(await header.getByText(label,{exact:true}).isVisible());
      const code=header.locator('code.'+kind+'-id');
      assert.ok(await code.isVisible());
      assert.equal(await code.textContent(),value);
      await header.getByRole('button',{name:'Copy '+kind+' ID',exact:true}).click();
      await page.locator('#notice').filter({hasText:label+' copied'}).waitFor();
      assert.equal(await page.evaluate(()=>window.copiedText),value);
    }
  }
  const errors=[], evidence=[];
  page.on('pageerror',e=>errors.push(e.message));
  page.on('request',req=>{
    const u=new URL(req.url());
    if(u.pathname.startsWith('/api/evidence/'))evidence.push(u);
  });
  await page.goto(url);
  await page.waitForSelector('#timeline .entry');
  assert.equal(await page.getAttribute('html','lang'),'en');
  assert.equal(await page.isVisible('#review-action'),false);
  assert.equal(await page.isVisible('#explorer'),false);
  await checkIds(root);
  assert.equal(await page.locator('#phase-index .phase-anchor').count(),2);
  await page.click('#summary-toggle');
  assert.equal(await page.innerText('#summary-title'),'Session summary');
  await page.click('#summary-toggle');
  await page.keyboard.press('Control+k');
  await page.waitForSelector('#archive-name');
  assert.equal(await page.textContent('#archive-name'),'Archive: '+path.basename(temp));
  await page.fill('#library-search',child);
  const caret=page.locator('.context-caret');
  assert.equal(await caret.getAttribute('aria-expanded'),'true');
  await caret.click();
  assert.equal(await caret.getAttribute('aria-expanded'),'false');
  await page.click('#locate');
  await page.click('.session-select.selected');
  assert.equal(await page.isVisible('#explorer'),false);

  // The worker responds between the main agent's tool run and reply.
  await page.locator('.phase-anchor').nth(1).click();
  const phaseURL=page.url();
  assert.match(new URL(phaseURL).hash,/^#phase\//);
  const entries=page.locator('#stage-1 .entry');
  assert.deepEqual(await entries.evaluateAll(rows=>rows.slice(0,5).map(row=>
    row.querySelector('.prose, .activity-title strong').textContent)),
    ['Check results','Observation 1','2 tool events','Reviewed the output','All checks passed']);
  assert.equal(await page.getAttribute('.message.child','data-session'),child);
  assert.equal(await page.getAttribute('.message.main','data-session'),root);
  assert.equal(await page.locator('.log-line').count(),0);
  await page.click('.activity-summary');
  await page.waitForSelector('.log-line');
  assert.deepEqual(await page.locator('.log-number').allTextContents(),['#3','#4']);
  await page.locator('.log-line').first().click();
  await page.waitForSelector('#event-id:not(:empty)');
  assert.equal(await page.innerText('#event-id'),'Event ID '+root+'-2');
  assert.match(await page.innerText('#evidence-text'),/git status/);
  await page.keyboard.press('Escape');
  await page.waitForURL(phaseURL);
  assert.ok(await page.isVisible('.log-line'));

  const filter=role=>page.click('#role-filters [data-role='+role+']');
  await filter('user');
  assert.deepEqual(await page.locator('.entry .prose').allTextContents(),['Prepare a demo','Check results']);
  await filter('main');
  assert.deepEqual(await page.locator('.entry .prose').allTextContents(),['All checks passed']);
  await filter('tool');
  assert.equal(await page.locator('.entry').count(),1);
  assert.ok(await page.isVisible('.activity-summary'));
  await filter('child');
  assert.equal(await page.locator('.entry').count(),71);
  assert.ok(await page.locator('.entry').evaluateAll((rows,id)=>rows.every(r=>r.dataset.session===id),child));
  await page.click('.message.child .author');
  assert.ok(await page.isVisible('.clear-agent'));
  await page.click('.clear-agent');
  await page.click('#find-toggle');
  await page.fill('#find','reviewed');
  assert.deepEqual(await page.locator('.entry .prose').allTextContents(),['Reviewed the output']);
  await page.keyboard.press('Escape');
  assert.equal(await page.isVisible('#find'),false);
  await page.click('#first-event');

  await page.click('#open-records');
  await page.selectOption('#record-phase',{index:2});
  await page.selectOption('#record-agent',child);
  await page.selectOption('#record-kind','other');
  await page.click('#record-bottom button:last-child');
  await page.waitForSelector('.event-row');
  const saved=page.url();
  const query=new URL(saved).searchParams;
  assert.equal(query.get('page'),'2');
  assert.equal(query.get('agent'),child);
  assert.ok(query.get('phase'));
  assert.ok(!query.has('view'));
  await page.reload();
  await page.waitForSelector('.event-row');
  assert.match(await page.innerText('#records-count'),/31–60 of 69 events/);
  assert.equal(await page.inputValue('#record-kind'),'other');
  assert.equal(await page.inputValue('#record-agent'),child);
  assert.equal(await page.inputValue('#record-phase'),query.get('phase'));
  assert.equal(await page.locator('.event-row small').first().innerText(),'Observation 39');
  await page.locator('.event-row').nth(12).click();
  await page.waitForSelector('#event-id:not(:empty)');
  assert.match(await page.innerText('#evidence-text'),/Observation 27/);
  const scroll=await page.$eval('#event-records',e=>e.scrollTop);
  await page.keyboard.press('Escape');
  await page.waitForSelector('#evidence',{state:'hidden'});
  assert.equal(page.url(),saved);
  assert.equal(await page.$eval('#event-records',e=>e.scrollTop),scroll);
  await page.goForward();
  await page.waitForSelector('#event-id:not(:empty)');
  assert.equal(evidence.length,3);
  assert.ok(evidence.every(u=>u.searchParams.get('view')));
  await page.click('#close-evidence');
  await page.waitForURL(saved);
  await page.keyboard.press('Escape');
  await page.waitForSelector('#event-records',{state:'hidden'});
  assert.ok(!new URL(page.url()).searchParams.has('page'));
  await page.selectOption('#source-choice','claude-recall');
  await page.waitForSelector('#page:not([hidden])');
  assert.equal(new URL(page.url()).searchParams.get('source'),'claude-recall');
  assert.equal(await page.inputValue('#record-agent'),'');
  assert.match(await page.innerText('#subtitle'),/input history/i);
  assert.deepEqual(await page.locator('.entry .prose').allTextContents(),['Input only']);
  await page.click('#drawer-toggle');
  await page.click('.session-select.selected');
  assert.equal(new URL(page.url()).searchParams.get('source'),'claude-recall');
  await page.setViewportSize({width:375,height:780});
  await checkIds(root);
  await page.click('#drawer-toggle');
  assert.ok(await page.locator('main').evaluate(e=>e.inert));
  await page.keyboard.press('Escape');
  assert.equal(await page.evaluate(()=>document.activeElement.id),'drawer-toggle');
  assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth),375);
  await page.click('#drawer-toggle');
  await page.fill('#library-search',child);
  await page.locator('.session-select').filter({hasText:'Subagent'}).click();
  await page.waitForSelector('#page:not([hidden])');
  await checkIds(child);
  assert.deepEqual(errors,[]);
});

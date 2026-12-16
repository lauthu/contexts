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
  function journal(id, entries) {
    const dest = path.join(dir, 'sessions', id);
    fs.mkdirSync(dest, {recursive:true});
    const lines = entries.map(([kind,text],i) => JSON.stringify({
      kind, seq:i+1, event_id:id+'-'+i, payload:{text},
      ts:new Date(Date.UTC(2026,0,1,0,0,i)).toISOString()
    }));
    fs.writeFileSync(path.join(dest, 'events.jsonl'), lines.join('\n')+'\n');
  }
  journal(root, [['user.message','Prepare a demo'], ['user.message','Check results']]);
  journal(child, Array.from({length:70}, (_,i)=>['note','Observation '+i]));
  journal('recall-' + root, [['user.message','Input only']]);
  fs.writeFileSync(path.join(dir,'.claude-tree.json'), JSON.stringify({version:1, root, sessions}));
}

test('directory, shared phase filters, page history and evidence', {timeout:45000}, async t=>{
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
  const errors=[], evidence=[];
  page.on('pageerror',e=>errors.push(e.message));
  page.on('request',req=>{
    const u=new URL(req.url());
    if(u.pathname.startsWith('/api/evidence/'))evidence.push(u);
  });
  await page.goto(url);
  await page.waitForSelector('#archive-name');
  assert.equal(await page.textContent('#archive-name'),path.basename(temp));
  assert.equal(await page.getAttribute('html','lang'),'en');
  assert.equal(await page.innerText('#summary-title'),'Session summary');
  await page.fill('#library-search',child);
  const caret=page.locator('.context-caret');
  assert.equal(await caret.getAttribute('aria-expanded'),'true');
  await caret.click();
  assert.equal(await caret.getAttribute('aria-expanded'),'false');
  await page.click('#locate');
  await page.click('[data-tab=phases]');
  await page.locator('.phase').nth(1).locator('.work-row:not(.root-work) .agent-filter').click();
  assert.equal(await page.inputValue('#record-agent'),child);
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
  await page.click('[data-tab=timeline]');
  assert.equal(await page.inputValue('#phase-select'),'1');
  assert.equal(await page.inputValue('#agent-select'),child);
  await page.goBack();
  assert.equal(page.url(),saved);
  await page.locator('.event-row').nth(12).click();
  await page.waitForSelector('#event-id:not(:empty)');
  const scroll=await page.evaluate(()=>scrollY);
  await page.keyboard.press('Escape');
  await page.waitForSelector('#evidence',{state:'hidden'});
  assert.equal(page.url(),saved);
  assert.equal(await page.evaluate(()=>scrollY),scroll);
  await page.goForward();
  await page.waitForSelector('#event-id:not(:empty)');
  assert.equal(evidence.length,2);
  assert.ok(evidence.every(u=>u.searchParams.get('view')));
  await page.click('#close-evidence');
  await page.waitForURL(saved);
  await page.click('.source-group button:last-child');
  await page.waitForSelector('#page:not([hidden])');
  assert.equal(new URL(page.url()).searchParams.get('source'),'claude-recall');
  assert.equal(await page.inputValue('#record-agent'),'');
  assert.match(await page.innerText('#subtitle'),/input history/i);
  await page.click('.session-select.selected');
  assert.equal(new URL(page.url()).searchParams.get('source'),'claude-recall');
  await page.setViewportSize({width:375,height:780});
  await page.click('#drawer-toggle');
  assert.ok(await page.locator('main').evaluate(e=>e.inert));
  await page.keyboard.press('Escape');
  assert.equal(await page.evaluate(()=>document.activeElement.id),'drawer-toggle');
  assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth),375);
  assert.deepEqual(errors,[]);
});

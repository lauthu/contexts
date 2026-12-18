'use strict';
// Exercise a complete turn and an interrupted turn using only synthetic public events.
const assert = require('node:assert/strict');
const {test} = require('node:test');
const path = require('node:path');
const {chromium} = require('playwright-core');

const main='demo-root', worker='worker-1', other='worker-2';
const selection={context:'demo',session:main,source:'native',edition:'latest'};
const library={defaultSelection:selection,contexts:[{
  id:selection.context,title:'Run checks',sessions:[{id:main,title:'Run checks',sources:['native']}]
}]};
const at=s=>new Date(Date.UTC(2026,0,1,0,0,s)).toISOString();
const event=(seq,s,kind,type,data={})=>({seq,at:at(s),kind,type,...data});
const call=(seq,s,peerId,preview='send_message')=>event(seq,s,'tool','item.started',{
  preview,peerId,...(preview==='send_message'?{transfer:'send'}:{taskName:'checks'})
});
const command=(seq,s,commandLabel,exitCode)=>event(seq,s,'tool','item.completed',{
  command:true,commandLabel,exitCode,status:exitCode?'failed':'completed'
});
const reply=(seq,s,message)=>event(seq,s,'assistant','item.completed',{phase:'final_answer',message});
const ref=(session,seq)=>({session,seq,sha256:'a'.repeat(64)});
const review={
  worker,startSeq:1,endSeq:6,replySeq:5,assignments:[ref(main,1),ref(main,3)],
  generator:'Codex',generatedAt:at(18),
  goal:[{text:'Check the build and produce a small example.',refs:[ref(main,1),ref(main,3)]}],
  approach:[{text:'Run the project build.',refs:[ref(worker,2)]},
    {text:'Write a sample Python file.',refs:[ref(worker,4)]}],
  issues:[{text:'The build returned exit code 1.',refs:[ref(worker,2)]}],
  outcome:[{text:'The worker reported that its tests passed.',refs:[ref(worker,5)]}]
};
const interrupted={...review,startSeq:7,endSeq:9,replySeq:null,assignments:[ref(main,5)],
  goal:[{text:'Run a follow-up check.',refs:[ref(main,5)]}],approach:[],
  issues:[{text:'The worker stopped before replying.',refs:[ref(worker,9)]}],outcome:[]};
const model={root:main,viewVersion:'work-version',
  story:{phases:[{title:'Check the build',start:at(0)}]},
  subagentReviews:[review,interrupted],
  agents:[
    {id:main,name:'Main',events:[
      call(1,0,worker,'spawn_agent'),call(2,3,worker),call(3,5,worker,'followup_task'),
      call(4,6,other),call(5,11,worker,'followup_task'),
      event(6,13,'tool','item.started',{transfer:'send',intendedPeerId:worker,unsentSeq:7}),
      event(7,13,'tool','item.completed')
    ]},
    // Both workers share a name. Only the peer on a call can disambiguate them.
    {id:other,parent:main,name:'checks',events:[
      event(1,1,'lifecycle','turn.started'),command(2,2,'other-command',1),reply(3,7,'Other result')
    ]},
    {id:worker,parent:main,name:'checks',events:[
      event(1,1,'lifecycle','turn.started'),command(2,2,'make',1),call(3,4,main),
      {...command(4,8,'cat',0),fileAction:'Write Python file'},reply(5,9,'Tests passed'),
      event(6,10,'lifecycle','turn.completed',{status:'completed'}),
      event(7,12,'lifecycle','turn.started'),command(8,13,'later-command',1),
      event(9,14,'lifecycle','turn.completed',{status:'aborted'}),
      event(10,15,'lifecycle','turn.started'),reply(11,16,'Unrelated later reply')
    ]}
  ]
};

test('work log follows the worker and turn, preserves evidence and marks an unanswered abort',async t=>{
  const browser=await chromium.launch({channel:'chrome',headless:true});
  t.after(()=>browser.close());
  const page=await browser.newPage();
  page.setDefaultTimeout(5000);
  const errors=[],requests=[];
  page.on('pageerror',e=>errors.push(e.message));
  await page.route('**/*',route=>{
    const url=new URL(route.request().url()),name=url.pathname.slice(1)||'index.html';
    if(['index.html','app.js','library.js','worklog.js','style.css'].includes(name))
      return route.fulfill({path:path.join(__dirname,'../contexts/web_assets',name)});
    if(name==='api/library')return route.fulfill({json:library});
    if(name==='api/session')return route.fulfill({json:model});
    if(name.startsWith('api/evidence/')){
      requests.push(url);
      if(url.searchParams.get('field')==='target')return route.fulfill({json:{target:'example.py'}});
      return route.fulfill({json:{text:'Build returned 1',kind:'tool',eventId:'demo-command'}});
    }
    return route.abort();
  });
  await page.goto('http://localhost/');
  const card=(id,seq)=>page.locator('.message.child[data-session="'+id+'"][data-seq="'+seq+'"]');
  const response=card(worker,5);
  const panel=response.locator('.subagent-review');
  await panel.waitFor();
  assert.equal(new URL(page.url()).hash,'');
  assert.ok(await panel.evaluate(el=>el.open));
  assert.deepEqual(await panel.locator('dt').allTextContents(),['Goal','Approach','Issues','Outcome']);
  assert.deepEqual(await panel.locator('ol .prose').allTextContents(),review.approach.map(c=>c.text));
  assert.equal(await panel.locator('.subagent-claim .ref').count(),6);
  assert.equal(await card(other,3).locator('.subagent-review').count(),0);
  assert.equal(await card(worker,11).locator('.subagent-review').count(),0);
  for(const seq of [1,3]){
    assert.equal(await card(main,seq).locator('.subagent-review').evaluate(el=>el.open),false);
    await card(main,seq).locator('.jump-message').click();
    assert.ok(await response.evaluate(e=>document.activeElement===e));
  }
  const log=response.locator('details.work-log');
  await log.locator('summary').click();
  const steps=log.locator('button.work-step');
  const addresses=()=>steps.evaluateAll(rows=>rows.map(r=>r.dataset.session+'/'+r.dataset.seq));
  await steps.first().waitFor();
  const all=await addresses();
  const expected=[worker+'/2',main+'/2',worker+'/3',worker+'/4'];
  assert.deepEqual(all.filter(key=>expected.includes(key)),expected);
  assert.ok(all.every(key=>!key.startsWith(other+'/')));
  assert.ok(!all.includes(main+'/4')&&!all.includes(worker+'/8'));
  assert.match(await log.innerText(),/make/);
  assert.equal(requests.length,0);

  await log.locator('button[data-work-filter="issues"]').click();
  assert.deepEqual(await addresses(),[worker+'/2']);
  const workURL=page.url();
  await steps.first().click();
  await page.waitForSelector('#event-id:not(:empty)');
  assert.equal(requests.at(-1).pathname,'/api/evidence/'+worker+'/2');
  assert.equal(requests.at(-1).searchParams.get('view'),model.viewVersion);
  assert.equal(await page.innerText('#evidence-text'),'Build returned 1');
  await page.keyboard.press('Escape');
  await page.waitForURL(workURL);
  await page.waitForSelector('#evidence',{state:'hidden'});
  assert.ok(await log.evaluate(e=>e.open));
  assert.deepEqual(await addresses(),[worker+'/2']);
  await log.locator('button[data-work-filter="all"]').click();
  assert.deepEqual(await addresses(),all);
  await log.locator('[data-work-filter="writes"]').click();
  await log.getByText('example.py · Write Python file').waitFor();
  assert.equal(new URL(page.url()).hash,'#work/'+worker+'/5/writes');
  assert.equal(requests.at(-1).searchParams.get('view'),model.viewVersion);
  await page.reload();
  await log.getByText('example.py · Write Python file').waitFor();
  assert.deepEqual(await addresses(),[worker+'/4']);

  const aborted=card(main,5);
  assert.match(await aborted.innerText(),/Aborted/);
  assert.equal(await aborted.locator('.jump-message').count(),0);
  await aborted.locator('.subagent-review-toggle').click();
  assert.equal(await aborted.locator('.subagent-issues .prose').innerText(),interrupted.issues[0].text);
  assert.equal(await aborted.locator('.subagent-outcome .review-empty').count(),1);
  assert.equal(new URL(page.url()).hash,'#review/'+main+'/5');
  await aborted.locator('.work-toggle').click();
  await aborted.locator('[data-work-filter="messages"]').click();
  assert.match(await aborted.locator('.work-step').innerText(),/Unsent/);
  assert.equal(await aborted.locator('.work-step').getAttribute('data-seq'),'7');
  await page.setViewportSize({width:320,height:760});
  await page.goto('http://localhost/#work/'+worker+'/5');
  await steps.first().waitFor();
  assert.ok(await log.evaluate(e=>e.open));
  assert.equal(await panel.evaluate(e=>e.open),false);
  assert.deepEqual(await addresses(),all);
  assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth),320);

  const hash='#review/'+worker+'/5';
  await page.goto('http://localhost/'+hash);
  await page.reload();
  await panel.locator('.subagent-goal .ref').first().waitFor();
  assert.ok(await panel.evaluate(e=>e.open));
  assert.equal(await log.evaluate(e=>e.open),false);
  assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth),320);
  assert.ok(await panel.evaluate(e=>{
    const pos=e.getBoundingClientRect();
    return pos.top>=document.querySelector('.filter-bar').getBoundingClientRect().bottom-1&&pos.top<innerHeight;
  }));
  for(const [section,id,seq] of [['goal',main,1],['approach',worker,2],['outcome',worker,5]]){
    const cite=panel.locator('.subagent-'+section+' .ref').first();
    assert.equal(await cite.getAttribute('href'),'#event/'+id+'/'+seq);
    await cite.scrollIntoViewIfNeeded();
    const y=await page.evaluate(()=>scrollY);
    await cite.click();
    await page.waitForSelector('#event-id:not(:empty)');
    assert.equal(requests.at(-1).pathname,'/api/evidence/'+id+'/'+seq);
    assert.equal(requests.at(-1).searchParams.get('view'),model.viewVersion);
    await page.keyboard.press('Escape');
    await page.waitForSelector('#evidence',{state:'hidden'});
    assert.equal(new URL(page.url()).hash,hash);
    assert.ok(await panel.evaluate(el=>el.open));
    assert.equal(await page.evaluate(()=>scrollY),y);
  }
  assert.deepEqual(errors,[]);
});

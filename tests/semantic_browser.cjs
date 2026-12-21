'use strict';
// Browser-only exercise with synthetic, versioned API responses. No model call or local history.
const assert = require('node:assert/strict');
const {test} = require('node:test');
const path = require('node:path');
const {chromium} = require('playwright-core');

const root='demo-root', child='demo-worker', context='codex-'+root;
const featured={context,session:root};
const defaultSelection={...featured,source:'native',edition:'snapshot'};
const library={featured,defaultSelection,contexts:[{
  id:context,title:'Compare two algorithms',
  sessions:[{id:root,title:'Algorithm validation',sources:['native','hook']}]
}]};
const stages=Array.from({length:14},(_,i)=>({
  start:new Date(Date.UTC(2026,0,1,i)).toISOString(),title:'Check sample '+(i+1),text:'Phase notes'
}));
stages[0].titleLabel='Progress update';
stages[1].title='Progress update · A literal heading';
stages[2].titleLabel='Work resumed';
const claim=(text,i=0,session=root)=>({text,refs:[{session,seq:i+1}]});
const semantic={
  generator:'Codex',generatedAt:'2026-01-01T16:00:00Z',title:'Compare results across samples',
  overview:claim('Results matched on the same samples. The gains apply only to this experiment.'),
  phases:stages.map(({start},i)=>({
    start,title:'Increase the sample size and compare measurements for trial '+(i+1),
    goal:claim('Check whether the results hold for a larger sample.',i),
    decision:claim('Double the sample size and keep all other settings unchanged.',i,child),
    failure:i===0?null:claim('The first run used a random seed that we did not record, so we could not reproduce it.',i),
    conclusion:claim('The outputs matched in this run. We did not repeat the test.',i)
  }))
};
const agent=id=>({id,name:id,events:stages.map((s,i)=>({
  seq:i+1,kind:'assistant',at:s.start,type:'item.completed',phase:'final_answer',
  message:(id===root?'Trial finished ':'Sample verified ')+(i+1)
}))});
const model={
  root,agents:[agent(root),agent(child)],story:{mode:'automatic',phases:stages,summary:[]},
  capturedAt:semantic.generatedAt,viewVersion:'demo-version'
};
model.agents[0].events[0].phase='commentary';
// A task can have a visible name but no archived instruction. Connect that
// assignment to the worker's next response, preserving its original author.
model.agents[0].events.splice(5,0,{
  seq:15,kind:'tool',type:'item.started',preview:'spawn_agent',taskName:child,
  at:'2026-01-01T04:55:00Z'
});

test('inline reviews, phase links and version-scoped evidence on one timeline',async t=>{
  const browser=await chromium.launch({channel:'chrome',headless:true});
  t.after(()=>browser.close());
  const page=await browser.newPage({viewport:{width:1440,height:900}});
  page.setDefaultTimeout(5000);
  const errors=[],requests=[];
  let standalone=false;
  page.on('pageerror',e=>errors.push(e.message));
  await page.route('**/*',route=>{
    const u=new URL(route.request().url()),name=u.pathname.slice(1)||'index.html';
    if(!name.startsWith('api/')){
      if(!['index.html','app.js','library.js','worklog.js','style.css'].includes(name))return route.abort();
      return route.fulfill({path:path.join(__dirname,'../contexts/web_assets',name)});
    }
    requests.push(u);
    const json=value=>route.fulfill({json:value});
    if(name==='api/library')return standalone?route.fulfill({status:404}):json(library);
    if(name==='api/session'){
      if(standalone)return json({...model,viewVersion:undefined});
      if(u.searchParams.get('source')==='hook')return json({...model,viewVersion:'hook-version'});
      if(u.searchParams.get('edition')==='snapshot')return json({...model,viewVersion:'snapshot-version',semanticAvailable:true});
      return json({...model,semantic});
    }
    if(name==='api/events')return json({items:[],total:0,offset:0});
    if(name.startsWith('api/evidence/'))return json({text:'Original text',kind:'assistant',eventId:'event-9'});
    return route.abort();
  });
  await page.goto('http://localhost/');
  const phases=page.locator('#timeline .flow-phase');
  const anchors=page.locator('#phase-index .phase-anchor');
  await page.waitForSelector('.review-link');
  assert.equal(await page.inputValue('#edition-choice'),'snapshot');
  assert.equal(await phases.count(),14);
  assert.equal(await phases.first().locator('h3').innerText(),stages[0].title);
  assert.doesNotMatch(await phases.first().locator('.phase-heading').innerText(),/Progress update/);
  assert.equal(await phases.first().locator('.message.main .message-tag').innerText(),'Update');
  assert.equal(await anchors.first().locator('.phase-name').innerText(),stages[0].title);
  assert.doesNotMatch(await page.locator('#jump option').first().textContent(),/Progress update/);
  assert.equal(await phases.nth(1).locator('h3').innerText(),stages[1].title);
  assert.equal(await phases.nth(1).locator('.phase-tag').count(),0);
  assert.equal(await phases.nth(2).locator('.phase-tag').innerText(),stages[2].titleLabel);
  await page.click('.review-link');
  await page.waitForSelector('#summary .overview-claim');
  assert.equal(new URL(page.url()).searchParams.get('edition'),'latest');
  assert.equal(new URL(page.url()).hash,'#semantic');
  assert.equal(await page.innerText('#summary .overview-claim .prose'),semantic.overview.text);
  assert.equal(await page.innerText('#capture'),'Jan 2, 00:00:00');
  assert.equal(await anchors.count(),14);
  assert.equal(await phases.first().locator('h3').innerText(),semantic.phases[0].title);
  assert.equal(await phases.nth(2).locator('.phase-tag').count(),0);
  await phases.first().locator('.phase-notes').click();
  assert.deepEqual(await phases.first().locator('.claims dt').allTextContents(),
    ['Goal changes','Key decisions','Failed attempts','Conclusion']);
  assert.equal(await phases.first().locator('.review-failure .review-empty').count(),1);
  assert.deepEqual(await phases.first().locator('.message .prose').allTextContents(),
    ['Trial finished 1','Sample verified 1']);

  const assignment=phases.nth(4).locator('.message.child[data-seq="15"]');
  assert.doesNotMatch(await assignment.innerText(),/spawn_agent/);
  await assignment.locator('.jump-message').click();
  const response=phases.nth(5).locator('.message.child');
  assert.ok(await response.evaluate(e=>e===document.activeElement));
  await response.locator('.jump-message').click();
  assert.ok(await assignment.evaluate(e=>e===document.activeElement));
  await assignment.locator('.author').click();
  assert.ok(await assignment.evaluate(e=>e===document.activeElement));
  await page.click('.clear-agent');

  await anchors.nth(8).click();
  const stageURL=page.url();
  assert.equal(decodeURIComponent(new URL(stageURL).hash),'#phase/'+stages[8].start);
  await page.reload();
  const stage=phases.nth(8);
  await page.waitForFunction(()=>document.querySelectorAll('.phase-anchor')[8]?.getAttribute('aria-current')==='step');
  assert.ok(await stage.evaluate(el=>{
    const y=el.getBoundingClientRect().top;
    return y>=document.querySelector('.filter-bar').getBoundingClientRect().bottom-1&&y<innerHeight;
  }));
  await stage.locator('.phase-notes').click();
  assert.equal(await stage.locator('.review-decision .prose').innerText(),semantic.phases[8].decision.text);
  assert.equal(await stage.locator('.review-failure .prose').innerText(),semantic.phases[8].failure.text);
  await stage.locator('.review-decision .ref').click();
  await page.waitForSelector('#event-id:not(:empty)');
  const evidence=requests.at(-1);
  assert.equal(evidence.pathname,'/api/evidence/'+child+'/9');
  assert.equal(evidence.searchParams.get('view'),model.viewVersion);
  assert.equal(evidence.searchParams.get('edition'),'latest');
  assert.equal(await page.innerText('#evidence-text'),'Original text');
  await page.keyboard.press('Escape');
  await page.waitForURL(stageURL);
  await page.waitForSelector('#evidence',{state:'hidden'});
  await stage.locator('.notes .text-action').click();
  await page.waitForSelector('#event-records[open] #record-rows .empty');
  assert.equal(await page.inputValue('#record-phase'),stages[8].start);
  assert.equal(requests.at(-1).searchParams.get('phase'),stages[8].start);
  assert.equal(requests.at(-1).searchParams.get('view'),model.viewVersion);
  await page.goBack();
  await page.waitForSelector('#event-records',{state:'hidden'});
  assert.equal(page.url(),stageURL);
  assert.ok(await stage.locator('.claims').isVisible());

  await page.setViewportSize({width:375,height:780});
  await page.selectOption('#jump','2');
  await page.waitForURL(u=>decodeURIComponent(u.hash)==='#phase/'+stages[2].start);
  assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth),375);
  await page.setViewportSize({width:320,height:780});
  assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth),320);
  await page.getByText('Data sources',{exact:true}).click();
  const panel=page.locator('.source-options');
  assert.ok(await panel.isVisible());
  const box=await panel.boundingBox();
  assert.ok(box.x>=0&&box.x+box.width<=320);
  await panel.getByRole('button',{name:'Plugin hooks'}).click();
  await page.waitForSelector('#timeline .flow-phase');
  assert.equal(new URL(page.url()).searchParams.get('source'),'hook');
  assert.equal(await page.locator('#edition-choice').count(),0);
  assert.equal(await phases.first().locator('h3').innerText(),stages[0].title);
  assert.equal(await page.locator('.overview-claim, .review-link, .claims').count(),0);

  // Bare legacy links should still select the latest recording and open the requested review.
  await page.goto('http://localhost/#semantic/'+encodeURIComponent(stages[8].start));
  await stage.locator('.claims').waitFor();
  assert.equal(await page.inputValue('#jump'),'8');
  assert.equal(new URL(page.url()).searchParams.get('edition'),'latest');
  assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth),320);
  await page.goto('http://localhost/#semantic');
  await page.waitForSelector('#summary .overview-claim');
  assert.equal(new URL(page.url()).searchParams.get('edition'),'latest');

  // A single-session server serves the same timeline without a catalog or version token.
  standalone=true;
  await page.goto('http://localhost/?standalone=1#phase/'+encodeURIComponent(stages[8].start));
  await stage.waitFor();
  assert.equal(await page.inputValue('#jump'),'8');
  assert.equal(await page.locator('#drawer-toggle').isVisible(),false);
  await stage.locator('.message.child .original').click();
  await page.waitForSelector('#event-id:not(:empty)');
  assert.equal(requests.at(-1).pathname,'/api/evidence/'+child+'/9');
  assert.equal(requests.at(-1).search,'');
  await page.goBack();
  await page.waitForSelector('#evidence',{state:'hidden'});
  assert.equal(decodeURIComponent(new URL(page.url()).hash),'#phase/'+stages[8].start);
  assert.deepEqual(errors,[]);
});

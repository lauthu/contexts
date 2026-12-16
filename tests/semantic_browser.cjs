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
const agent=id=>({id,name:id,events:stages.map((s,i)=>({seq:i+1,kind:'assistant',at:s.start}))});
const model={
  root,agents:[agent(root),agent(child)],story:{mode:'automatic',phases:stages,summary:[]},
  capturedAt:semantic.generatedAt,viewVersion:'demo-version'
};

test('review links, stage navigation and version-scoped evidence',async t=>{
  const browser=await chromium.launch({channel:'chrome',headless:true});
  t.after(()=>browser.close());
  const page=await browser.newPage({viewport:{width:1440,height:900}});
  page.setDefaultTimeout(5000);
  const errors=[],requests=[];
  page.on('pageerror',e=>errors.push(e.message));
  await page.route('**/*',route=>{
    const u=new URL(route.request().url()),name=u.pathname.slice(1)||'index.html';
    if(!name.startsWith('api/')){
      if(!['index.html','app.js','library.js','style.css'].includes(name))return route.abort();
      return route.fulfill({path:path.join(__dirname,'../contexts/web_assets',name)});
    }
    requests.push(u);
    const json=value=>route.fulfill({json:value});
    if(name==='api/library')return json(library);
    if(name==='api/session'){
      if(u.searchParams.get('source')==='hook')return json(model);
      if(u.searchParams.get('edition')==='snapshot')return json({...model,semanticAvailable:true});
      return json({...model,semantic});
    }
    if(name==='api/events')return json({items:[],total:0,offset:0});
    if(name.startsWith('api/evidence/'))return json({text:'Original text',kind:'assistant',eventId:'event-9'});
    return route.abort();
  });
  await page.goto('http://localhost/');
  await page.click('.review-link');
  await page.waitForSelector('#semantic-title');
  assert.equal(new URL(page.url()).searchParams.get('edition'),'latest');
  assert.equal(new URL(page.url()).hash,'#semantic');
  assert.equal(await page.locator('.review-phase').count(),14);
  assert.equal(await page.innerText('[data-tab=semantic]'),'Semantic review');
  assert.deepEqual(await page.locator('.review-phase').first().locator('dt').allTextContents(),
    ['Goal changes','Key decisions','Failed attempts','Conclusion']);
  assert.equal(await page.innerText('#capture'),'Jan 2, 00:00:00');
  assert.equal(await page.locator('.review-failure .review-empty').count(),1);
  const links=page.locator('#review-index a');
  await links.nth(9).click();
  const stageURL=page.url();
  assert.equal(decodeURIComponent(new URL(stageURL).hash),'#semantic/'+stages[8].start);
  await page.reload();
  await page.waitForSelector('#review-index a:nth-child(10)[aria-current]');
  const stage=page.locator('.review-phase').nth(8);
  assert.ok(await stage.evaluate(el=>el.getBoundingClientRect().top>=100));
  await stage.locator('.review-decision .ref').click();
  await page.waitForSelector('#event-id:not(:empty)');
  const evidence=requests.at(-1);
  assert.equal(evidence.pathname,'/api/evidence/'+child+'/9');
  assert.equal(evidence.searchParams.get('view'),model.viewVersion);
  assert.equal(await page.innerText('#evidence-text'),'Original text');
  await page.keyboard.press('Escape');
  await page.waitForURL(stageURL);
  await stage.locator('.phase-actions button').last().click();
  await page.waitForSelector('#record-rows .empty');
  assert.equal(await page.inputValue('#record-phase'),stages[8].start);
  await page.goBack();
  await stage.locator('.phase-actions button').first().click();
  assert.equal(await page.inputValue('#phase-select'),'8');
  await page.goBack();
  await page.setViewportSize({width:375,height:780});
  await page.selectOption('#review-select',{index:3});
  await page.click('#review-next');
  await page.waitForURL(u=>decodeURIComponent(u.hash)==='#semantic/'+stages[3].start);
  assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth),375);
  await page.setViewportSize({width:320,height:780});
  assert.ok(await page.locator('#work-tabs').evaluate(el=>el.scrollWidth<=el.clientWidth));
  await page.click('.source-group button:last-child');
  await page.waitForSelector('[data-tab=top][aria-current]');
  assert.equal(await page.locator('[data-tab=semantic], .review-link, .review-phase').count(),0);
  await page.goto('http://localhost/#semantic');
  await page.waitForSelector('#semantic-title');
  assert.equal(new URL(page.url()).searchParams.get('edition'),'latest');
  assert.deepEqual(errors,[]);
});

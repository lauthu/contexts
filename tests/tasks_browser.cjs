'use strict';
// A recurring task and a worker shared between two tasks in a growing native session.
const assert = require('node:assert/strict');
const {test} = require('node:test');
const path = require('node:path');
const {chromium} = require('playwright-core');

const root='demo-root', worker='demo-worker';
const selection={context:'codex-'+root,session:root,source:'native',edition:'latest'};
const library={defaultSelection:selection,contexts:[{
  id:selection.context,title:'Build a library',
  sessions:[{id:root,title:'Build a library',sources:['native','hook']}]
}]};
const at=s=>new Date(Date.UTC(2026,0,1,0,0,s)).toISOString();
const request=(seq,s,message)=>({seq,at:at(s),kind:'user',type:'user.message',message,taskRequest:seq});
const reply=(seq,s,message,taskRequest)=>({seq,at:at(s),kind:'assistant',type:'item.completed',phase:'final_answer',message,taskRequest});
const assign=(seq,s,taskRequest,preview)=>({seq,at:at(s),kind:'tool',type:'item.started',
  taskName:'checks',peerId:worker,taskRequest,preview});
const turn=(seq,s,taskRequest,type)=>({seq,at:at(s),kind:'lifecycle',taskRequest,type});
const claim=(text,seq,session=root)=>({text,refs:[{session,seq,sha256:'a'.repeat(64)}]});
const taskReview={
  title:'Prepare the library for release',overview:claim('The build passed and the guide is ready.',8),
  generator:'Codex',generatedAt:at(15),coveredAt:at(14),coverage:{[root]:8,[worker]:8},
  eventCount:16,newEventCount:3,
  tasks:[
    {title:'Verify the build',requests:[1,7],summary:claim('The second build also passed.',8),
      workers:[{worker,summary:claim('Checked the test suite.',4,worker)}]},
    {title:'Update documentation',requests:[4],summary:claim('Added installation instructions.',6),
      workers:[{worker,summary:claim('Reviewed the examples.',7,worker)}]}
  ]
};
const model={root,viewVersion:'tasks-version',capturedAt:at(20),eventCount:19,
  story:{mode:'automatic',phases:[{start:at(0),title:'First phase'}],summary:[]},
  agents:[
    {id:root,name:'Main',events:[
      request(1,0,'Build the package.'),assign(2,1,1,'spawn_agent'),reply(3,2,'Build passed.',1),
      request(4,3,'Write a guide.'),assign(5,8,4,'followup_task'),reply(6,12,'Guide updated.',4),
      request(7,13,'Retry the build.'),reply(8,14,'Build passed again.',7),
      {...request(9,17,'Publish the package.'),taskRequest:undefined},reply(10,18,'Waiting for approval.'),
      {...reply(11,19,'Waiting for approval.'),repeatOf:10}
    ]},
    {id:worker,parent:root,name:'checks',events:[
      // The first delegation completes after a different task has already started.
      turn(1,2,1,'turn.started'),{...reply(2,4,'Starting tests.',1),phase:'commentary'},
      {seq:3,at:at(5),kind:'tool',type:'item.completed',command:true,commandLabel:'make check',exitCode:0,taskRequest:1},
      reply(4,6,'All tests passed.',1),turn(5,7,1,'turn.completed'),
      turn(6,9,4,'turn.started'),reply(7,10,'The guide examples work.',4),turn(8,11,4,'turn.completed')
    ]}
  ]
};

async function viewer(t,session){
  const browser=await chromium.launch({channel:'chrome',headless:true});
  t.after(()=>browser.close());
  const page=await browser.newPage({viewport:{width:1280,height:800}});
  page.setDefaultTimeout(5000);
  const errors=[],evidence=[];
  page.on('pageerror',e=>errors.push(e.message));
  await page.route('**/*',route=>{
    const url=new URL(route.request().url()),name=url.pathname.slice(1)||'index.html';
    if(['index.html','app.js','library.js','worklog.js','style.css'].includes(name))
      return route.fulfill({path:path.join(__dirname,'../contexts/web_assets',name)});
    if(name==='api/library')return route.fulfill({json:library});
    if(name==='api/session')return route.fulfill({json:url.searchParams.get('source')==='hook'?
      {...model,viewVersion:'hook-version'}:session});
    if(name.startsWith('api/evidence/')){
      evidence.push(url);
      return route.fulfill({json:{at:at(10),text:'The guide examples work.',eventId:'example-7',kind:'assistant'}});
    }
    return route.abort();
  });
  return {page,errors,evidence};
}

test('tasks group requests across turns and link to the right worker and original events',async t=>{
  const {page,errors,evidence}=await viewer(t,{...model,taskReview});
  await page.goto('http://localhost/');
  const sections=page.locator('.task-section:not(.new-activity)');
  const anchors=page.locator('#phase-index .phase-anchor[href^="#task/"]');
  await sections.first().waitFor();
  assert.equal(await page.innerText('#title'),taskReview.title);
  assert.ok(await page.locator('#summary').isVisible());
  assert.ok((await page.innerText('#summary')).includes(taskReview.overview.text));
  assert.match(await page.innerText('#task-coverage'),/3 new events/);
  assert.deepEqual(await sections.locator('h3').allTextContents(),taskReview.tasks.map(task=>task.title));
  assert.deepEqual(await anchors.evaluateAll(rows=>rows.map(a=>a.hash)),['#task/1','#task/4']);
  assert.deepEqual(await anchors.locator('.outline-input').allTextContents(),['+1']);
  assert.equal(await anchors.locator('.outline-input .flag').count(),0);
  assert.equal(await sections.nth(1).locator('.follow-up-toggle').count(),0);
  assert.equal(await page.locator('.new-activity .follow-up-toggle').count(),0);
  assert.equal(await page.locator('#show-tasks,#show-timeline').count(),0);
  assert.equal(await page.getByText('View in timeline',{exact:true}).count(),0);
  async function expand(panel){
    if(!await panel.evaluate(el=>el.open))await panel.locator(':scope > summary').click();
  }
  const toggle=sections.first().locator('button.task-toggle');
  const build=sections.first().locator('.task-timeline'),guide=sections.nth(1).locator('.task-timeline');
  assert.equal(await toggle.getAttribute('aria-expanded'),'false');
  assert.equal(await build.locator('.entries').count(),0);
  await toggle.click();
  await build.locator('.message.main').first().waitFor();
  assert.equal(await toggle.getAttribute('aria-expanded'),'true');
  assert.deepEqual(await build.locator('.message').evaluateAll(rows=>rows.map(r=>r.dataset.session+'/'+r.dataset.seq)),
    [root+'/1',root+'/2',root+'/3',worker+'/2',worker+'/4',root+'/7',root+'/8']);
  assert.deepEqual(await build.locator('.message.user .prose').allTextContents(),['Build the package.','Retry the build.']);
  assert.deepEqual(await build.locator('.message.main .prose').allTextContents(),['Build passed.','Build passed again.']);
  assert.doesNotMatch(await build.innerText(),/guide|Publish the package/);
  const assigned=build.locator('.message.child[data-session="'+root+'"]');
  const result=build.locator('.message.child[data-session="'+worker+'"][data-seq="4"]');
  await assigned.locator('.jump-message').click();
  assert.ok(await result.evaluate(e=>document.activeElement===e));
  await expand(result.locator('details.work-log'));
  await result.locator('.work-step').first().waitFor();
  assert.match(await result.innerText(),/make check/);
  assert.doesNotMatch(await result.innerText(),/guide/);
  await toggle.click();
  await build.waitFor({state:'hidden'});
  assert.equal(await toggle.getAttribute('aria-expanded'),'false');
  for(const [i,task] of taskReview.tasks.entries()){
    const section=sections.nth(i);
    assert.ok((await section.locator('.task-summary').innerText()).includes(task.summary.text));
    await expand(section.locator('details.task-workers'));
    assert.ok((await section.locator('.task-worker').innerText()).includes(task.workers[0].summary.text));
  }
  await anchors.nth(1).click();
  await page.waitForURL(u=>u.hash==='#task/4');
  await guide.locator('.message.main').waitFor();
  assert.match(await guide.innerText(),/The guide examples work/);
  assert.doesNotMatch(await guide.innerText(),/Build passed|All tests passed|Publish the package/);
  await page.reload();
  await guide.locator('.message.user').waitFor();
  const panel=sections.nth(1).locator('details.task-workers');
  await expand(panel);
  await panel.locator('.task-worker .ref').click();
  await page.waitForSelector('#event-id:not(:empty)');
  assert.equal(evidence.at(-1).pathname,'/api/evidence/'+worker+'/7');
  assert.equal(evidence.at(-1).searchParams.get('view'),model.viewVersion);
  assert.equal(await page.innerText('#evidence-text'),'The guide examples work.');
  await page.keyboard.press('Escape');
  await page.waitForURL(u=>u.hash==='#task/4');
  await page.waitForSelector('#evidence',{state:'hidden'});
  assert.ok(await panel.evaluate(el=>el.open));

  await page.click('#task-coverage a[href="#unreviewed"]');
  const recent=page.locator('.new-activity');
  await recent.locator('.message.user[data-seq="9"]').waitFor();
  assert.match(await recent.innerText(),/Waiting for approval/);
  assert.doesNotMatch(await recent.innerText(),/Retry the build|Guide updated/);
  assert.equal(await recent.locator('.message.main').count(),1);
  await recent.locator('.message.main .original').click();
  await page.waitForSelector('#cluster-events');
  assert.deepEqual(await page.locator('#cluster-events option').evaluateAll(opts=>opts.map(o=>o.value)),['10','11']);
  await page.selectOption('#cluster-events','11');
  await page.waitForURL(u=>u.hash==='#event/'+root+'/11');
  await page.keyboard.press('Escape');
  await page.waitForSelector('#evidence',{state:'hidden'});
  await recent.locator('.message.main').waitFor();
  await page.setViewportSize({width:320,height:760});
  await page.goto('http://localhost/#request/7');
  await build.locator('.message.user[data-seq="7"]:focus').waitFor();
  assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth),320);
  await page.click('#role-filters [data-role="main"]');
  await build.locator('.message.main').first().waitFor();
  assert.equal(await build.locator('.message.child:visible,.message.user:visible').count(),0);
  await page.click('#role-filters [data-role="all"]');
  await page.click('#find-toggle');
  await page.fill('#find','Guide updated');
  await page.locator('.task-timeline .message.main[data-seq="6"]').waitFor();
  assert.equal(await page.locator('.task-timeline .message.main:visible').count(),1);
  await page.getByText('Data sources',{exact:true}).click();
  await page.getByRole('button',{name:'Plugin hooks'}).click();
  await page.waitForSelector('#timeline .message.user[data-seq="9"]');
  assert.equal(await sections.count(),0);
  assert.equal(await page.locator('button.task-toggle').count(),0);
  assert.deepEqual(errors,[]);
});

test('stages split one task inline and preserve cross-stage worker links and evidence',async t=>{
  const session=structuredClone({...model,taskReview});
  const stages=[
    {start:1,title:'Run the build',summary:claim('Assigned a worker to run tests.',2)},
    {start:3,title:'Verify the results',summary:claim('The worker confirmed the build.',4,worker)}
  ];
  session.taskReview.tasks[0].stages=stages;
  for(const agent of session.agents){
    for(const event of agent.events){
      if([1,7].includes(event.taskRequest))event.stageStart=agent.id===root&&event.seq<3?1:3;
    }
  }
  const {page,errors,evidence}=await viewer(t,session);
  await page.goto('http://localhost/#task/1');
  const task=page.locator('.task-section').first(),parts=task.locator('.task-stage');
  await parts.first().waitFor();
  const outline=page.locator('#phase-index');
  assert.deepEqual(await outline.locator('.outline-stage-count').allTextContents(),['2 stages']);
  const staged=outline.getByRole('link',{name:/01.*2 stages.*08:00.*Verify the build/});
  assert.equal(await staged.getAttribute('href'),'#task/1');
  assert.equal(await outline.locator('[href="#task/4"] .outline-stage-count').count(),0);
  assert.deepEqual(await parts.locator('h4').allTextContents(),stages.map(s=>s.title));
  assert.deepEqual(await parts.locator('.stage-summary p').allTextContents(),stages.map(s=>s.summary.text));
  assert.deepEqual(await parts.locator('time').evaluateAll(ts=>ts.map(t=>t.dateTime)),[at(0),at(2)]);
  assert.deepEqual(await parts.locator('.task-counts').allTextContents(),['2 events','8 events · 1 subagent']);
  assert.equal(await task.locator('.task-workers').count(),1);
  assert.equal(await task.locator('.entries').count(),0);
  const followUps=task.locator('.follow-up-toggle');
  await followUps.click();
  const followUp=task.locator('.follow-up-link');
  assert.equal(await followUp.getAttribute('href'),'#request/7');
  assert.match(await followUp.innerText(),/Stage 02/);
  assert.match(await followUp.innerText(),/Retry the build/);
  assert.equal(await task.locator('.entries').count(),0);
  await followUps.click();
  const first=parts.first(),second=parts.nth(1);
  await first.locator('.stage-toggle').click();
  await page.waitForURL(u=>u.hash==='#stage/1/1');
  assert.equal(await first.locator('.entries').count(),1);
  assert.equal(await second.locator('.entries').count(),0);
  await first.locator('.jump-message').click();
  const result=second.locator('.message.child[data-seq="4"]');
  assert.ok(await result.evaluate(e=>document.activeElement===e));
  assert.equal(await task.locator('.entries:visible').count(),2);
  assert.deepEqual(await parts.locator('.message').evaluateAll(es=>es.map(e=>e.dataset.session+'/'+e.dataset.seq)),
    [root+'/1',root+'/2',root+'/3',worker+'/2',worker+'/4',root+'/7',root+'/8']);
  await page.reload();
  await second.locator('.entries').waitFor();
  assert.equal(await first.locator('.entries').count(),0);
  await second.locator('.stage-summary .ref').click();
  await page.waitForSelector('#event-id:not(:empty)');
  assert.equal(evidence.at(-1).pathname,'/api/evidence/'+worker+'/4');
  assert.equal(evidence.at(-1).searchParams.get('view'),session.viewVersion);
  await page.keyboard.press('Escape');
  await page.waitForURL(u=>u.hash==='#stage/1/3');
  await page.goto('http://localhost/#work/'+root+'/2');
  await first.locator('.work-log[open] .work-step').first().waitFor();
  assert.match(await first.innerText(),/make check/);
  await page.setViewportSize({width:320,height:760});
  await page.goto('http://localhost/#request/7');
  await second.locator('.message.user[data-seq="7"]:focus').waitFor();
  assert.deepEqual(await page.locator('#jump option').allTextContents(),
    ['01 · 2 stages · 1 follow-up · Verify the build','02 · Update documentation','New activity']);
  assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth),320);
  await page.click('#role-filters [data-role="main"]');
  assert.equal(await parts.count(),1);
  assert.equal(await parts.locator('h4').innerText(),stages[1].title);
  await page.click('#find-toggle');
  await page.fill('#find','Build passed again.');
  assert.equal(await parts.locator('.message:visible').count(),1);
  await page.goto('http://localhost/#stage/1/1');
  await first.locator('.message.user').waitFor();
  assert.equal(await parts.count(),2);
  assert.deepEqual(errors,[]);
});

test('follow-ups use reviewed main requests and distinguish mid-turn inputs from later turns',async t=>{
  const session=structuredClone({...model,taskReview});
  const main=session.agents[0];
  main.events=[turn(1,0,2,'turn.started'),request(2,1,'Initial request'),
    reply(3,2,'Progress',2),request(4,3,'Change priority'),turn(5,4,4,'turn.completed'),
    turn(6,5,7,'turn.started'),request(7,6,'Check results'),reply(8,7,'Done',7),
    {...request(9,9,'New activity'),taskRequest:undefined}];
  session.taskReview.tasks=[{...taskReview.tasks[0],requests:[2,4,7]}];
  const {page,errors}=await viewer(t,session);
  await page.goto('http://localhost/');
  const task=page.locator('.task-section'),toggle=task.locator('.follow-up-toggle');
  await toggle.waitFor();
  assert.equal(await toggle.innerText(),'2 follow-ups');
  assert.equal(await page.locator('.outline-input').innerText(),'+2');
  assert.equal(await page.locator('.outline-input .flag').count(),1);
  assert.match(await page.locator('.outline-input').getAttribute('aria-label'),/2 follow-ups.*1 mid-turn/);
  await toggle.click();
  const links=task.locator('.follow-up-link');
  assert.deepEqual(await links.evaluateAll(list=>list.map(a=>a.hash)),['#request/4','#request/7']);
  assert.match(await links.first().innerText(),/Mid-turn/);
  assert.doesNotMatch(await links.last().innerText(),/Mid-turn/);
  await links.first().click();
  await page.waitForURL(u=>u.hash==='#request/4');
  await task.locator('.message.user[data-seq="4"]:focus').waitFor();
  assert.deepEqual(await task.locator('.message.user .message-tag').allTextContents(),['Mid-turn','Follow-up']);
  await page.click('#role-filters [data-role="main"]');
  await links.last().click();
  await task.locator('.message.user[data-seq="7"]:focus').waitFor();
  assert.equal(await page.locator('#role-filters [data-role="all"]').getAttribute('aria-pressed'),'true');
  assert.deepEqual(errors,[]);
});

// Exercise only the browser side of generation. No request leaves the mock archive.
async function reviewViewer(t,reviewed=false){
  const session={...model,selection,reviewAction:{state:reviewed?'outdated':'unreviewed',language:'Simplified Chinese'}};
  if(reviewed)session.taskReview=taskReview;
  const {page,errors}=await viewer(t,session);
  const posts=[];
  const job={status:'idle',message:''};
  await page.route(/\/api\/review(?:\/status)?(?:\?|$)/,route=>{
    const request=route.request(),url=new URL(request.url());
    if(request.method()==='POST'){
      posts.push(request);
      Object.assign(job,{status:'running',message:'Checking which tasks need stages.'});
    }else if(url.pathname!=='/api/review/status')return route.abort();
    return route.fulfill({json:job});
  });
  await page.goto('http://localhost/');
  const action=page.locator('#review-action'),dialog=page.locator('#review-confirm');
  await action.waitFor();
  return {page,errors,posts,session,job,action,dialog};
}

test('only confirming starts a review and the finished review replaces the raw timeline',async t=>{
  const {page,errors,posts,session,job,action,dialog}=await reviewViewer(t);
  assert.equal(await page.innerText('.filter-line h2'),'Timeline');
  assert.match(await page.innerText('#review-status'),/No AI review yet/);
  assert.match(await action.innerText(),/Generate AI review/);
  await action.click();
  await dialog.waitFor();
  assert.match(await dialog.innerText(),/model usage|tokens|quota/i);
  assert.match(await dialog.innerText(),/Simplified Chinese/);
  await dialog.getByRole('button',{name:'Cancel'}).click();
  await dialog.waitFor({state:'hidden'});
  assert.equal(posts.length,0);

  await action.click();
  await page.click('#review-start');
  await dialog.waitFor({state:'hidden'});
  const running=page.locator('#review-status').filter({hasText:/Checking which tasks need stages/});
  await running.waitFor();
  assert.ok(!await action.isVisible()||await action.isDisabled());
  await page.reload();
  await running.waitFor();
  assert.ok(!await action.isVisible()||await action.isDisabled());
  assert.equal(posts.length,1);
  const target=new URL(posts[0].url());
  assert.equal(target.pathname,'/api/review');
  assert.deepEqual(Object.fromEntries(target.searchParams),selection);
  assert.equal(posts[0].headers()['x-contexts-review'],'confirm');
  assert.equal(posts[0].postData(),null);

  // Simulate events appended while the model was running.
  session.viewVersion='after-review';
  session.taskReview=taskReview;
  session.reviewAction.state='outdated';
  Object.assign(job,{status:'succeeded',message:'Review complete.'});
  await page.waitForSelector('#phase-index a[href="#task/1"]');
  assert.equal(await page.innerText('.filter-line h2'),'Tasks');
  assert.equal(await page.innerText('#title'),taskReview.title);
  assert.match(await page.innerText('#task-coverage'),/3 new events/);
  await action.waitFor();
  assert.match(await page.innerText('#review-status'),/3 new events/);
  assert.match(await action.innerText(),/Update review/);
  assert.equal(posts.length,1);
  assert.deepEqual(errors,[]);
});

test('an unsuccessful update keeps the previous tasks and never retries automatically',async t=>{
  const {page,errors,job,posts,action,dialog}=await reviewViewer(t,true);
  await page.setViewportSize({width:320,height:760});
  assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth),320);
  await action.click();
  await dialog.waitFor();
  assert.equal(await dialog.evaluate(d=>d.scrollWidth<=d.clientWidth),true);
  await page.click('#review-start');
  await page.locator('#review-status').filter({hasText:/Checking which tasks need stages/}).waitFor();
  Object.assign(job,{status:'failed',message:'Could not verify the updated task summaries.'});
  await page.locator('#review-status').filter({hasText:/Could not verify/}).waitFor();
  assert.ok(await action.isEnabled());
  assert.equal(await page.locator('.task-section:not(.new-activity)').count(),2);
  await action.click();
  await page.keyboard.press('Escape');
  await dialog.waitFor({state:'hidden'});
  await page.getByText('Data sources',{exact:true}).click();
  await page.getByRole('button',{name:'Plugin hooks'}).click();
  await page.waitForSelector('#timeline .flow-phase');
  assert.equal(await action.isVisible(),false);
  assert.equal(await page.locator('#review-status').isVisible(),false);
  assert.equal(posts.length,1);
  assert.deepEqual(errors,[]);
});

test('a completed review stays on the selected source and a no-op update reports reuse',async t=>{
  const {page,errors,job,posts,session,action}=await reviewViewer(t,true);
  session.taskReview={...taskReview,newEventCount:0};
  session.reviewAction.state='current';
  await action.click();
  await page.click('#review-start');
  await page.locator('#review-panel[data-state="running"]').waitFor();
  await page.getByText('Data sources',{exact:true}).click();
  await page.getByRole('button',{name:'Plugin hooks'}).click();
  await page.waitForSelector('#timeline .flow-phase');
  Object.assign(job,{status:'succeeded',result:{mode:'incremental',increment:{added_events:3}}});
  await page.getByText('Data sources',{exact:true}).click();
  await page.getByRole('button',{name:'Native log'}).click();
  await page.locator('#review-panel[data-state="current"]').waitFor();
  assert.match(await page.innerText('#review-status'),/16 events covered/);
  assert.equal(posts.length,1);
  await action.click();
  await page.click('#review-start');
  await page.locator('#review-status').filter({hasText:/Checking which tasks need stages/}).waitFor();
  Object.assign(job,{status:'succeeded',result:{mode:'reused'}});
  await page.locator('#notice').filter({hasText:/No model calls/}).waitFor();
  assert.equal(posts.length,2);
  assert.deepEqual(errors,[]);
});

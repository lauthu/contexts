'use strict';
const el = id => document.getElementById(id);
const kinds = ['user', 'assistant', 'tool', 'lifecycle', 'other'];
const labels = {user:'User input', assistant:'Assistant message', tool:'Tool activity', lifecycle:'Lifecycle', other:'Other'};
const date = new Intl.DateTimeFormat('en-US', {timeZone:'Asia/Shanghai',month:'short',day:'numeric'});
const clock = new Intl.DateTimeFormat('en-GB', {timeZone:'Asia/Shanghai',hour:'2-digit',minute:'2-digit',hourCycle:'h23'});
const seconds = new Intl.DateTimeFormat('en-GB', {timeZone:'Asia/Shanghai',hour:'2-digit',minute:'2-digit',second:'2-digit',hourCycle:'h23'});
const numeric = new Intl.NumberFormat('en-US');
const unitLabel = (n, unit) => n === 1 ? unit : unit + 's';
const counted = (n, unit) => numeric.format(n) + ' ' + unitLabel(n, unit);
const state = {agents:[], phases:[], selected:[], filter:'all', query:'', agent:'', current:-1};
let fetchNumber=0, restoreHash='#timeline', scrollFrame=0;
const library = window.ContextsLibrary;
const node = (tag, cls, text) => {
  const result = document.createElement(tag);
  if (cls) result.className = cls;
  if (text !== undefined) result.textContent = text;
  return result;
};
function timeText(ts, precise=false) {
  return Number.isFinite(ts) ? date.format(ts) + ', ' + (precise ? seconds : clock).format(ts) : 'Unknown';
}
// Date.parse drops fractional milliseconds, which can move an event across a phase boundary.
function eventTime(value) {
  const micros = String(value).match(/\.(\d{3})(\d{1,3})\d*(?:Z|[+-]\d\d:\d\d)$/);
  return Date.parse(value) + (micros ? Number('0.' + micros[2]) : 0);
}
function duration(ms) {
  const minutes = Math.floor(ms / 60000);
  if (minutes >= 60) return Math.floor(minutes / 60) + 'h' + (minutes%60 ? ' ' + minutes%60 + 'm' : '');
  if (minutes) return minutes + 'm';
  return Math.max(0, Math.round(ms / 1000)) + 's';
}
function inline(parent, text) {
  // Render the two common inline marks with text nodes. Archived HTML stays inert.
  String(text || '').split(/(`[^`\n]+`|\*\*[^*\n]+\*\*)/g).forEach(part => {
    if (part.startsWith('`') && part.endsWith('`') && part.length > 2) parent.append(node('code','',part.slice(1,-1)));
    else if (part.startsWith('**') && part.endsWith('**') && part.length > 4) parent.append(node('strong','',part.slice(2,-2)));
    else parent.append(document.createTextNode(part));
  });
}
function evidenceHref(session, seq) {
  return '#event/' + encodeURIComponent(session) + '/' + encodeURIComponent(seq);
}
function refs(parent, references, compactSession) {
  const line = node('div', 'ref-list');
  for (const ref of references || []) {
    const agent = state.agents.find(a=>a.id===ref.session);
    if (!agent || !Number.isInteger(ref.seq)) continue;
    const label = agent.name + ' #' + ref.seq;
    const a = node('a','ref',ref.session===compactSession ? '#' + ref.seq : label);
    a.title = label;
    a.setAttribute('aria-label', 'View original record ' + label);
    a.href = evidenceHref(ref.session, ref.seq);
    a.addEventListener('click',event=>{
      if(event.metaKey||event.ctrlKey||event.shiftKey||event.altKey)return;
      event.preventDefault();
      showEvent(ref.session,ref.seq);
    });
    line.append(a);
  }
  if (line.childElementCount) parent.append(line);
}

const paths={
  check:'m5 12 4 4L19 6',
  flag:'M5 21V4c5-4 9 4 15 0v10c-6 4-10-4-15 0',
  user:'M16 8a4 4 0 1 1-8 0 4 4 0 0 1 8 0M5 20v-1a5 5 0 0 1 5-5h4a5 5 0 0 1 5 5v1',
  main:'M10 4c0 6-2 8-8 9 6 1 8 3 8 9 1-6 3-8 9-9-6-1-8-3-9-9Zm8-2v6m-3-3h6',
  child:'M8 5a2.5 2.5 0 1 1-5 0 2.5 2.5 0 0 1 5 0Zm13 6a2.5 2.5 0 1 1-5 0 2.5 2.5 0 0 1 5 0Zm0 8a2.5 2.5 0 1 1-5 0 2.5 2.5 0 0 1 5 0ZM5.5 7.5V16a3 3 0 0 0 3 3H16M5.5 8a3 3 0 0 0 3 3H16',
  tool:'m5 6 6 6-6 6m8 0h7', lifecycle:'M3 12h5l3-8 4 16 2-8h4', other:'M5 5h14v14H5zM9 10h6m-6 4h4',
  calendar:'M5 5h14a2 2 0 0 1 2 2v12a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V7a2 2 0 0 1 2-2ZM8 3v4m8-4v4M3 10h18',
  clock:'M21 12a9 9 0 1 1-18 0 9 9 0 0 1 18 0ZM12 7v5l4 2',
  layers:'m3 7 9-5 9 5-9 5-9-5Zm0 5 9 5 9-5M3 17l9 5 9-5',
  search:'M17 10a7 7 0 1 1-14 0 7 7 0 1 1 14 0Zm-2 5 6 6',
  up:'M12 20V4m-6 6 6-6 6 6',down:'M12 4v16m-6-6 6 6 6-6',
  jump:'M6 18 18 6M7 6h11v11',chevron:'m9 6 6 6-6 6',
  summary:'M6 3h12a2 2 0 0 1 2 2v14a2 2 0 0 1-2 2H6a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2Zm2 5h8m-8 4h8m-8 4h4',
  copy:'M10 8h9a2 2 0 0 1 2 2v9a2 2 0 0 1-2 2h-9a2 2 0 0 1-2-2v-9a2 2 0 0 1 2-2ZM15 5V4a1 1 0 0 0-1-1H4a1 1 0 0 0-1 1v10a1 1 0 0 0 1 1h1',
  link:'M10 13a4 4 0 0 0 6 0l4-4a4 4 0 0 0-6-6l-2 2m2 6a4 4 0 0 0-6 0l-4 4a4 4 0 0 0 6 6l2-2'
};
function icon(name) {
  const s=document.createElementNS('http://www.w3.org/2000/svg','svg');
  s.setAttribute('viewBox','0 0 24 24');s.setAttribute('aria-hidden','true');
  s.setAttribute('class','icon '+name);
  const p=document.createElementNS(s.namespaceURI,'path');p.setAttribute('d',paths[name]);s.append(p);
  return s;
}
function button(cls,text,action) {
  const b=node('button',cls,text); b.type='button'; b.onclick=action;
  return b;
}
function timeNode(e) {
  const t=node('time','timestamp',seconds.format(e.ms));
  t.dateTime=e.at;t.title=timeText(e.ms,true)+' · Shanghai time';return t;
}
const ordinal=i=>String(i+1).padStart(2,'0');
const roleNames={all:'All',user:'User',main:'Main agent',child:'Subagents',tool:'Tools'};
const humanName=name=>String(name||'').replace(/[_-]+/g,' ').trim();
const byDate = new Intl.DateTimeFormat('en-US',{timeZone:'Asia/Shanghai',year:'numeric',month:'short',day:'numeric'});
function agentName(agent,i){
  if(agent.id===state.root)return state.uncertain?'Archived messages':'Main agent';
  if(!agent.name || agent.name===agent.id || /^agent-[0-9a-f]{6,}$/i.test(agent.name))return 'Subagent '+i;
  return humanName(agent.name);
}
const workLog=window.ContextsWorkLog({state,node,button,icon,timeNode,counted,duration,showEvent});
function bindSubagentReviews(rows,reviews){
  if(!reviews?.length)return;
  // The server verifies the event addresses and content for this view. Use
  // those addresses directly, even when several workers have the same name.
  const cards=new Map();
  for(const e of rows)if(e.role==='child')cards.set(e.session+'/'+e.seq,e);
  for(const review of reviews){
    if(!state.byID.has(review.worker)||review.worker===state.root)continue;
    const reply=cards.get(review.worker+'/'+review.replySeq);
    if(reply?.kind==='assistant'&&reply.seq>review.startSeq&&reply.seq<review.endSeq)reply.turnReview=review;
    for(const ref of review.assignments){
      const task=cards.get(ref.session+'/'+ref.seq);
      if(task&&workLog.isAssignment(task)&&!task.unsentSeq&&(!task.peerId||task.peerId===review.worker))
        task.turnReview=review;
    }
  }
}
function makePhases(model){
  const story=model.story||{},review=model.semantic;
  state.root=model.root; state.uncertain=!!model.ownershipUncertain;
  state.agents=(model.agents||[]).slice().sort((a,b)=>Number(b.id===model.root)-Number(a.id===model.root))
    .map((a,i)=>({...a,raw:a.name,name:agentName(a,i)}));
  state.byID=new Map(state.agents.map(a=>[a.id,a]));
  state.byName=new Map();
  for(const a of state.agents.slice(1)){
    for(const key of new Set([a.raw,a.id].filter(Boolean)))
      state.byName.set(key,state.byName.has(key)?null:a);
  }
  const rows=[];
  for(const [order,a] of state.agents.entries()){
    for(const raw of a.events||[]){
      const ms=eventTime(raw.at);
      if(!Number.isFinite(ms))continue;
      const kind=kinds.includes(raw.kind)?raw.kind:'other';
      const role=workLog.isAssignment(raw)?'child':kind==='user'||kind==='assistant'?
        (a.id!==state.root?'child':kind==='user'?'user':'main'):kind==='other'&&raw.message?'other':'tool';
      rows.push({...raw,ms,kind,role,session:a.id,order});
    }
  }
  rows.sort((a,b)=>a.ms-b.ms||a.order-b.order||a.seq-b.seq);
  if(!model.taskReview)workLog.link(rows);
  bindSubagentReviews(rows,model.subagentReviews);
  state.start=rows[0]?.ms??eventTime(model.start);
  state.end=rows.at(-1)?.ms??eventTime(model.end);
  state.phases=(story.phases||[]).map((p,i)=>({...p,ms:eventTime(p.start),review:review?.phases?.[i],events:[]}));
  if(rows.length&&(!state.phases.length||state.phases[0].ms>state.start)){
    state.phases.unshift({start:rows[0].at,ms:state.start,title:state.phases.length?'Before the first phase':'Session activity',events:[]});
  }
  let i=0;
  for(const row of rows){
    while(i+1<state.phases.length && row.ms>=state.phases[i+1].ms)i++;
    state.phases[i].events.push(row);
  }
  for(const [index,p] of state.phases.entries()){
    p.index=index;
    p.title=p.review?.title||p.title||('Phase '+ordinal(index));
    p.end=state.phases[index+1]?.ms??Math.max(p.ms,state.end);
  }
  state.rows=rows;
}

function metric(name,text,action){
  const m=action?button('metric',text,action):node('span','metric',text);
  m.prepend(icon(name));el('metrics').append(m);
  return m;
}
function setSummary(open){
  el('summary').hidden=!open;
  el('summary-toggle').setAttribute('aria-expanded',String(open));
}
function heading(data){
  const story=data.story||{}, review=state.tasks?data.taskReview:data.semantic;
  el('title').textContent=state.tasks?review.title:story.title||'Session timeline';
  document.title=el('title').textContent+' · Contexts';
  el('subtitle').hidden=!story.subtitle;
  el('subtitle').textContent=story.subtitle||'';
  el('metrics').replaceChildren();
  if(state.rows.length){
    const end=state.tasks?eventTime(review.coveredAt):state.end;
    const same=byDate.format(state.start)===byDate.format(end);
    const span=(same?'':date.format(state.start)+' – ')+byDate.format(end);
    metric('calendar',span).title=timeText(state.start,true)+' – '+timeText(end,true)+' · Shanghai time';
    if(!state.tasks)metric('clock',duration(end-state.start));
  }
  const children=state.agents.length-1;
  if(state.tasks){
    metric('user',counted(review.tasks.reduce((sum,p)=>sum+p.requests.length,0),'user input'));
    const workers=Object.keys(review.coverage).length-1;
    if(workers)metric('child',counted(workers,'subagent'));
  }else if(children>0)metric('child',counted(children,'subagent'));
  const total=(state.tasks?'Full log · ':'')+counted(state.rows.length,'event');
  const log=metric('layers',total,library.active?()=>library.openRecords():null);
  if(library.active){
    log.id='open-records';log.title='Open the full event log';log.append(icon('jump'));
  }
  if(data.source==='hook')el('metrics').append(node('span','recording-source','Plugin hooks'));
  el('metrics').append(node('span','timezone','Shanghai time'));
  const list=el('summary-list');list.replaceChildren();
  const categories=state.tasks?[]:story.summary||[];
  if(review){
    const overview=node('div','overview-claim');
    claim(overview,review.overview,state.tasks?state.root:null);list.append(overview);
    if(!state.tasks){
      const meta=node('div','review-source',review.generator+' · Generated ');
      meta.append(node('time','',timeText(eventTime(review.generatedAt),true)));
      list.append(meta);
    }
  }
  if(story.highlight)list.append(node('p','highlight',story.highlight));
  const parent=review?node('details','auto-summary'):list;
  if(review&&categories.length){
    parent.append(node('summary','','Activity summary'));list.append(parent);
  }
  for(const item of categories){
    const box=node('section','summary-entry');
    box.append(node('h3','',item.heading));
    claim(box,item);parent.append(box);
  }
  if(!list.childElementCount)list.append(node('p','empty','No summary is available for this recording.'));
  const origin=el('summary-source');origin.replaceChildren();
  if(data.capturedAt){
    origin.append(node('span','',data.featuredTimeline?'Curated snapshot · ':'Captured '));
    const time=node('time','',timeText(eventTime(data.capturedAt),true));
    time.id='capture';origin.append(time,document.createTextNode(' · Shanghai time'));
  }
  setSummary(state.tasks);
}
function claim(parent,item,compactSession){
  if(!item?.text)return;
  const p=node('p','prose');inline(p,item.text);parent.append(p);refs(parent,item.refs,compactSession);
}
function subagentReview(e,assigned){
  const review=e.turnReview,box=node('details','subagent-review');
  const toggle=node('summary','subagent-review-toggle');
  const source=node('span','subagent-review-source','Generated by '+review.generator+' · ');
  const time=node('time','',timeText(eventTime(review.generatedAt)));
  time.dateTime=review.generatedAt;
  source.title='Generated by '+review.generator+' · '+timeText(eventTime(review.generatedAt),true)+' · Shanghai time';
  source.append(time);
  toggle.append(icon('chevron'),node('strong','','Subagent review'),
    node('span','review-worker',state.byID.get(review.worker).name),source);
  const dl=node('dl','subagent-claims');
  for(const [key,label] of [['goal','Goal'],['approach','Approach'],['issues','Issues'],['outcome','Outcome']]){
    const row=node('div','subagent-'+key),content=node('dd');
    const items=review[key];
    if(items.length){
      const list=node(key==='approach'?'ol':'ul');
      for(const item of items){
        const li=node('li','subagent-claim');
        claim(li,item,review.worker);list.append(li);
      }
      content.append(list);
    }else content.append(node('span','review-empty','None documented for this turn.'));
    row.append(node('dt','',label),content);dl.append(row);
  }
  box.append(toggle,dl);
  box.open=e.reviewOpen??!assigned;
  const hash='#review/'+encodeURIComponent(e.session)+'/'+e.seq;
  // Programmatic expansion on initial render must not replace a work log,
  // phase or evidence link. Only update the URL on a user toggle.
  toggle.onclick=()=>{
    e.reviewOpen=!box.open;
    if(e.reviewOpen)history.replaceState(history.state,'',hash);
    else if(location.hash===hash)history.replaceState(history.state,'',location.pathname+location.search);
  };
  return box;
}
function phaseNotes(p){
  const body=node('div','notes-body');
  if(p.review){
    const dl=node('dl','claims');
    for(const [key,name] of [['goal','Goal changes'],['decision','Key decisions'],['failure','Failed attempts'],['conclusion','Conclusion']]){
      const line=node('div','review-'+key),dd=node('dd');
      line.append(node('dt','',name),dd);
      if(p.review[key])claim(dd,p.review[key]);
      else dd.append(node('span','review-empty','None recorded for this phase.'));
      dl.append(line);
    }
    body.append(dl);
  }else claim(body,p);
  for(const work of p.agents||[]){
    const a=state.byID.get(work.session);
    if(!a||!work.text)continue;
    const section=node('section','work');
    section.append(button('work-label',a.name,()=>focusAgent(a.id,p)));
    claim(section,work);body.append(section);
  }
  if(library.active)body.append(button('text-action','Open phase event log',()=>library.openRecords({phase:p.start})));
  return body;
}
function phaseHeading(p,section){
  const header=node('header','phase-heading');
  const title=node('h3','',p.title);title.title=p.title;
  header.append(node('span','index',ordinal(p.index)),title);
  // The message below already marks commentary as an update.
  if(!p.review&&p.titleLabel&&p.titleLabel!=='Progress update'){
    header.append(node('span','phase-tag',p.titleLabel));
  }
  const range=node('span','phase-range',clock.format(p.ms)+' – '+clock.format(p.end));
  range.title=timeText(p.ms,true)+' – '+timeText(p.end,true)+' · Shanghai time';
  header.append(range);
  if(p.review||p.text||p.agents?.length){
    const toggle=button('phase-notes',p.review?'Phase review':'Phase notes',()=>notes.hidden?reveal(true):reveal(false));
    const notes=node('div','notes');notes.id='notes-'+p.index;notes.hidden=true;
    toggle.setAttribute('aria-controls',notes.id);toggle.setAttribute('aria-expanded','false');
    toggle.append(icon('chevron'));header.append(toggle);section.append(header,notes);
    function reveal(active){
      if(active&&!notes.childElementCount)notes.append(phaseNotes(p));
      notes.hidden=!active;toggle.setAttribute('aria-expanded',String(active));
    }
    p.reveal=reveal;
  }else section.append(header);
}
function agentButton(a,p,event){
  const b=button('author',a.name,()=>focusAgent(a.id,p,event));
  b.title='Show only '+a.name+' · '+a.id;
  return b;
}
function focusAgent(id,p,event){
  state.agent=id;state.filter='all';
  renderFlow();
  if(state.cards.has(event))locateMessage(event);
  else jumpTo(p.index);
}
function locateMessage(event){
  if(state.tasks)revealRow(event);
  const card=state.cards.get(event);
  if(!card)return;
  card.focus({preventScroll:true});
  card.scrollIntoView({block:'start'});
}
function relatedMessage(card,e,assigned){
  const target=e.reply||e.assignment;
  const line=node('div','related');
  if(assigned){
    const source=state.byID.get(e.session);
    line.append(node('span','', 'From '+source.name));
  }
  if(target&&matches(target)){
    const stamp=byDate.format(e.ms)===byDate.format(target.ms)?seconds.format(target.ms):timeText(target.ms,true);
    const jump=button('jump-message',(assigned?'Next reply':'Assignment')+' · '+stamp,()=>{
      locateMessage(target);
      const stage=state.phases[target.sectionIndex]?.stageByStart?.get(target.stageStart);
      if(stage)history.replaceState(history.state,'',stage.hash);
    });
    jump.append(icon(assigned?'down':'up'));
    line.append(jump);
  }
  if(line.childElementCount)card.append(line);
}
function evidenceButton(e,group=[]){
  const related=group.length>1?' +'+(group.length-1):'';
  const b=button('original','#'+e.seq+related,()=>showEvent(e.session,e.seq,group));
  b.title='Open original record · '+state.byID.get(e.session).name+' #'+e.seq;
  if(related)b.title+=' · '+counted(group.length,'related record');
  b.setAttribute('aria-label',b.title);
  b.append(icon('jump'));return b;
}
function badge(role){
  const mark=node('span','badge');mark.append(icon(role));return mark;
}
function detailsRow(e,p){
  const row=button('log-line','',()=>showEvent(e.session,e.seq));
  const command=(e.fileAction||e.commandLabel||'Command')+(Number.isInteger(e.exitCode)?' · Exit '+e.exitCode:'');
  row.append(timeNode(e),node('span','log-subject',state.byID.get(e.session).name),
    node('span','log-type',e.label||e.type||labels[e.kind]),node('span','log-detail',e.commandLabel?command:e.preview||e.status||''),
    node('span','log-number','#'+e.seq));
  return row;
}
function activity(rows,p){
  const first=rows[0], last=rows.at(-1),tools=rows.filter(r=>r.kind==='tool');
  const group=node('details','entry activity');
  const header=node('summary','activity-summary');
  const subjects=new Set(rows.map(e=>e.session));
  const labelsUsed=new Set(rows.map(e=>e.preview||e.label||labels[e.kind]));
  const types=Array.from(new Set(tools.map(e=>e.preview).filter(Boolean)));
  const line=node('span','activity-title');
  const count=rows.length-tools.length;
  const title=tools.length?counted(tools.length,'tool event'):rows.length<=2?
    [...labelsUsed].join(' · '): counted(rows.length,'session event');
  line.append(node('strong','',title));
  if(tools.length&&count)line.append(node('span','plus-count',' + '+count+' more'));
  if(subjects.size>1)line.append(node('span','log-subject',counted(subjects.size,'agent')));
  else if(first.session!==state.root)line.append(node('span','log-subject',state.byID.get(first.session).name));
  if(types.length)line.append(node('span','tool-names',types.slice(0,3).join('  ·  ')));
  header.append(badge(tools.length?'tool':'lifecycle'),line,icon('chevron'));
  const time=timeNode(first);
  if(last.ms-first.ms>=1000)time.append(' – '+seconds.format(last.ms));
  header.append(time);
  group.append(header);
  // Tools and lifecycle events dominate large sessions. Materialize their log rows on demand.
  group.ontoggle=()=>{
    if(!group.open||group.childElementCount>1)return;
    const body=node('div','log-lines');group.append(body);
    let page=0;
    function showPage(){
      body.replaceChildren();
      const start=page*40;
      for(const e of rows.slice(start,start+40))body.append(detailsRow(e,p));
      if(rows.length>40){
        const nav=node('div','log-pager');
        const move=delta=>{page+=delta;showPage();header.scrollIntoView({block:'start'});};
        const prev=button('quiet-btn','Previous',()=>move(-1));
        const next=button('quiet-btn','Next',()=>move(1));
        prev.disabled=page===0;next.disabled=start+40>=rows.length;
        nav.append(prev,node('span','', (start+1)+'–'+Math.min(rows.length,start+40)+' of '+numeric.format(rows.length)),next);
        body.append(nav);
      }
    }
    showPage();
  };
  return group;
}

function messageRow(e,phase,parts){
  const a=state.byID.get(e.session),assigned=workLog.isAssignment(e);
  const worker=assigned?workLog.destination(e):a;
  const role=e.role, child=role==='child';
  const message=node('article','entry message '+role);message.dataset.seq=e.seq;message.dataset.session=e.session;
  message.tabIndex=-1;
  for(const part of parts)state.cards.set(part,message);
  const card=node('div','message-card'), header=node('div','message-head');
  const title=child?'Subagent':role==='user'?(e.label?.includes('unverified')?'Submitted input':'User input'):
      role==='main'?a.name:e.label||'Note';
  header.append(node('strong','speaker',title));
  if(child){
    if(worker)header.append(agentButton(worker,phase,e));
    else if(e.taskName)header.append(node('span','task-name',humanName(e.taskName)));
  }else if(role==='other'&&a.id!==state.root)header.append(agentButton(a,phase,e));
  const label=assigned?(/followup_task$/.test(e.preview||'')?'Follow-up':'Assigned'):
      child&&e.kind==='user'?'Task':role==='user'&&e.followUp?e.followUp:e.phase==='final_answer'?'Response':
      e.phase==='commentary'?'Update':e.type==='assistant.delta'?'Streaming':'';
  const meta=node('span','message-meta');
  if(label)meta.append(node('span','message-tag',label));
  meta.append(timeNode(e),evidenceButton(e,parts));
  header.append(meta);
  card.append(header);
  let text=assigned?e.taskText||'':role==='user'?inputText(e):e.message||e.preview||e.label||'View original record';
  if(e.type==='assistant.delta'&&parts.length>1){
    text=parts.map(part=>part.message||'').join('')||text;
  }
  const prose=node('div','prose');
  const collapsed=text.length>340||text.split('\n').length>5;
  const expandable=collapsed||e.truncated||e.taskText?.endsWith('…');
  const display=short=>{
    prose.replaceChildren();
    const excerpt=short?text.split('\n').slice(0,5).join('\n').slice(0,340).trimEnd():text;
    inline(prose,excerpt+(excerpt.length<text.length?'…':''));
  };
  if(text){display(collapsed);card.append(prose);}
  if(expandable){
    const toggle=button('text-action expand-message','Show more',()=>{
      if(!collapsed || (toggle.getAttribute('aria-expanded')==='true' && e.truncated)){
        showEvent(e.session,e.seq,parts);return;
      }
      const wasOpen=toggle.getAttribute('aria-expanded')==='true';
      display(wasOpen);toggle.setAttribute('aria-expanded',String(!wasOpen));
      toggle.textContent=wasOpen?'Show more':e.truncated?'View full record':'Show less';
    });
    if(collapsed)toggle.setAttribute('aria-expanded','false');
    else toggle.textContent='View full record';
    card.append(toggle);
  }
  if(assigned||e.assignment)relatedMessage(card,e,assigned);
  if(e.turnReview)card.append(subagentReview(e,assigned));
  if(assigned||e.run)workLog.append(card,e);
  message.append(badge(role),card);return message;
}
function matches(e){
  if(state.agent&&e.session!==state.agent&&workLog.destination(e)?.id!==state.agent)return false;
  if(state.filter!=='all'){
    if(state.filter==='tool'){
      if(e.kind!=='tool')return false;
    }else if(state.filter==='child'){
      if(e.role!=='child'&&e.session===state.root&&!e.peerId&&!e.intendedPeerId)return false;
    }else if(e.role!==state.filter)return false;
  }
  if(!state.query)return true;
  return [e.message,e.label,e.preview,e.commandLabel,e.fileAction,e.taskName,e.taskText,state.agents[e.order].name,'#'+e.seq]
    .some(v=>v&&v.toLocaleLowerCase().includes(state.query));
}
function appendEvents(section,rows,p){
  const list=node('div','entries');
  let i=0;
  while(i<rows.length){
    let e=rows[i];const start=i++;
    if(start>0&&e.ms-rows[start-1].ms>=1800000&&state.filter==='all'&&!state.agent&&!state.query){
      list.append(node('div','time-gap',duration(e.ms-rows[start-1].ms)+' between events · '+timeText(e.ms)));
    }
    if(e.role==='tool'){
      while(i<rows.length&&rows[i].role==='tool'&&rows[i].ms-rows[i-1].ms<1800000)i++;
      list.append(activity(rows.slice(start,i),p));continue;
    }
    if(e.type==='assistant.delta'&&e.itemId){
      // Only coalesce adjacent fragments in the same thread and phase.
      while(i<rows.length&&rows[i].itemId===e.itemId&&rows[i].session===e.session&&rows[i].type==='assistant.delta')i++;
      const final=rows[i];
      if(final?.session===e.session&&final.itemId===e.itemId&&final.type==='item.completed'&&final.message){
        e=final;i++;
      }
    }
    // Keep both sources reachable in the evidence selector for a repeated reply.
    while(rows[i]?.repeatOf&&rows[i].repeatOf===rows[i-1].seq&&rows[i].session===e.session&&rows[i].taskRequest===e.taskRequest){
      if(rows[i].turnReview)e=rows[i];
      i++;
    }
    list.append(messageRow(e,p,rows.slice(start,i)));
  }
  section.append(list);
}
// Group by owning request. Another task may run between two related requests.
function taskSections(review){
  const main=new Map(state.rows.filter(e=>e.session===state.root&&e.kind==='user').map(e=>[e.seq,e]));
  const owners=new Map();
  const sections=review.tasks.map((task,index)=>{
    const first=main.get(task.requests[0]);
    const p={...task,index,events:[],ms:first.ms,start:first.at,hash:'#task/'+first.seq};
    p.followUps=task.requests.slice(1).map(seq=>main.get(seq));
    for(const input of p.followUps)input.followUp='Follow-up';
    for(const seq of task.requests)owners.set(seq,p);
    return p;
  });
  // A task may span turns. Only label an input mid-turn when the main journal
  // records an earlier request for the same task within an explicit turn.
  let turn;
  for(const event of state.byID.get(state.root).events){
    if(event.type==='turn.started')turn=new Set();
    if(event.type==='turn.completed')turn=null;
    if(!turn||event.kind!=='user'||!owners.has(event.seq))continue;
    const task=owners.get(event.seq);
    if(turn.has(task))main.get(event.seq).followUp='Mid-turn';
    turn.add(task);
  }
  const fresh={index:sections.length,title:'New activity',hash:'#unreviewed',events:[],fresh:true};
  for(const row of state.rows){
    const p=owners.get(row.taskRequest)||fresh;
    p.events.push(row);
    row.sectionIndex=p.index;
  }
  if(fresh.events.length){
    fresh.ms=fresh.events[0].ms;fresh.start=fresh.events[0].at;
    sections.push(fresh);
  }
  // Pair assignments with replies within the task, even across stage boundaries.
  for(const p of sections){
    workLog.link(p.events);
    if(p.followUps?.length){
      p.midTurnCount=p.followUps.filter(e=>e.followUp==='Mid-turn').length;
      p.inputLabel=counted(p.followUps.length,'follow-up')+' after the opening request'+
        (p.midTurnCount?' · '+p.midTurnCount+' mid-turn':'');
    }
    if(!p.stages?.length)continue;
    const stages=new Map(p.stages.map((stage,index)=>[stage.start,{
      ...stage,index,participants:new Set(),hash:'#stage/'+p.requests[0]+'/'+stage.start
    }]));
    // Keep the full task timeline available for partially annotated recordings.
    if(!p.events.every(e=>stages.has(e.stageStart)))continue;
    for(const e of p.events){
      const stage=stages.get(e.stageStart);
      if(e.session===state.root&&e.seq===e.stageStart)stage.first=e;
      if(e.session!==state.root)stage.participants.add(e.session);
      stage.last=e;
    }
    if([...stages.values()].every(s=>s.first))p.stageByStart=stages;
  }
  return sections;
}
function workerSummaries(p){
  const team=node('details','task-workers'),toggle=node('summary');
  toggle.append(icon('child'),document.createTextNode(counted(p.workers.length,'subagent')),icon('chevron'));
  team.append(toggle);
  for(const worker of p.workers){
    const row=node('div','task-worker'),summary=node('div');
    claim(summary,worker.summary,worker.worker);
    const agent=state.byID.get(worker.worker);
    const name=node('strong','',agent.name);name.title=agent.id;
    row.append(name,summary);team.append(row);
  }
  team.open=!!p.teamOpen;
  team.ontoggle=()=>{if(team.isConnected)p.teamOpen=team.open;};
  return team;
}
function inputText(e){
  const text=e.message||e.preview||e.label||'';
  const reply=text.match(/^<send_user_message_question_reply>\s*([\s\S]*?)\s*<\/send_user_message_question_reply>\s*$/);
  if(reply){
    try{
      const items=JSON.parse(reply[1]);
      if(Array.isArray(items)&&items.length&&items.every(item=>typeof item?.question==='string'&&typeof item.answer==='string'))
        return items.map(item=>item.question+'\n'+item.answer).join('\n\n');
    }catch{ /* Preserve the visible excerpt for partial records. */ }
  }
  return text;
}
function followUpList(p,head,section){
  const list=node('div','follow-up-list');
  list.id='follow-ups-'+p.index;
  const toggle=button('follow-up-toggle',counted(p.followUps.length,'follow-up'),()=>{
    p.showFollowUps=!p.showFollowUps;
    reveal();
  });
  toggle.prepend(icon(p.midTurnCount?'flag':'user'));
  toggle.append(icon('chevron'));
  toggle.setAttribute('aria-controls',list.id);
  toggle.title=p.inputLabel;
  head.append(toggle);
  section.append(list);
  function reveal(){
    list.hidden=!p.showFollowUps;
    toggle.setAttribute('aria-expanded',String(!list.hidden));
    if(list.hidden||list.childElementCount)return;
    for(const input of p.followUps){
      const link=node('a','follow-up-link');
      link.href='#request/'+input.seq;
      const meta=node('span','follow-up-meta');
      const stamp=timeNode(input);
      if(byDate.format(p.ms)!==byDate.format(input.ms))stamp.textContent=timeText(input.ms,true);
      meta.append(stamp);
      const stage=p.stageByStart?.get(input.stageStart);
      if(stage)meta.append(node('span','','Stage '+ordinal(stage.index)));
      if(input.followUp==='Mid-turn')meta.append(node('strong','','Mid-turn'));
      link.append(meta,node('span','follow-up-text',inputText(input)||'User input #'+input.seq),icon('jump'));
      link.onclick=event=>{
        if(event.metaKey||event.ctrlKey||event.shiftKey||event.altKey)return;
        event.preventDefault();
        if(location.hash!==link.hash)history.pushState(null,'',link.hash);
        locateMessage(input);
      };
      list.append(link);
    }
  }
  reveal();
}
function renderTask(p,section,rows,filtered){
  section.classList.add(p.fresh?'new-activity':'task-section');
  const head=node('header','phase-heading');
  if(!p.fresh)head.append(node('span','index',ordinal(p.index)));
  head.append(node('h3','',p.title));
  const time=node('time','phase-range',timeText(p.ms));time.dateTime=p.start;
  section.append(head);
  if(p.followUps?.length)followUpList(p,head,section);
  head.append(time);
  if(!p.fresh){
    const summary=node('div','task-summary');
    claim(summary,p.summary,state.root);
    section.append(summary);
  }
  taskDisclosure(p,section,rows,filtered);
}
function renderStages(p,body,filtered){
  for(const stage of p.stageByStart.values()){
    if(!stage.rows.length)continue;
    const section=node('section','task-stage'),head=node('header','stage-heading');
    stage.section=section;
    const from=stage.first.ms,to=stage.last.ms;
    const end=byDate.format(from)===byDate.format(to)?clock.format(to):timeText(to);
    const time=node('time','phase-range',timeText(from)+(to-from>=60000?' – '+end:''));
    time.dateTime=stage.first.at;time.title=timeText(from,true)+' – '+timeText(to,true)+' · Shanghai time';
    head.append(node('span','stage-number','Stage '+ordinal(stage.index)),node('h4','',stage.title),time);
    const summary=node('div','stage-summary');
    claim(summary,stage.summary,state.root);
    section.append(head,summary);
    taskDisclosure(p,section,stage.rows,filtered,stage);
    body.append(section);
  }
}
function taskDisclosure(p,section,rows,filtered,stage){
  const item=stage||p,staged=!!item.stageByStart;
  const actions=node('div','task-actions'),body=node('div',staged?'task-stages':stage?'stage-timeline task-timeline':'task-timeline');
  body.id='task-timeline-'+p.index+(stage?'-'+stage.index:'');
  const name=staged?counted([...item.stageByStart.values()].filter(s=>s.rows.length).length,'stage'):'Timeline';
  const toggle=button(stage?'task-toggle stage-toggle':'task-toggle',name,()=>{
    const open=body.hidden;
    const above=section.getBoundingClientRect().top<document.querySelector('.filter-bar').getBoundingClientRect().bottom;
    item.reveal(open);
    if(open){
      history.replaceState(history.state,'',item.hash);
      if(actions.getBoundingClientRect().bottom>innerHeight-140)section.scrollIntoView({block:'start'});
    }else{
      if(location.hash===item.hash||/^#(work|review|request)\//.test(location.hash)||
         (staged&&location.hash.startsWith('#stage/'+p.requests[0]+'/')))
        history.replaceState(history.state,'',stage?p.hash:'#tasks');
      if(above)section.scrollIntoView({block:'start'});
    }
  });
  toggle.prepend(icon('chevron'));
  toggle.setAttribute('aria-controls',body.id);
  toggle.setAttribute('aria-label',name+' for '+item.title);
  const label=filtered?counted(rows.length,'matching event'):counted(rows.length,'event');
  const inputs=item.requests&&!filtered?counted(item.requests.length,'user input')+' · ':'';
  const team=stage?.participants.size&&!filtered?' · '+counted(stage.participants.size,'subagent'):'';
  actions.append(toggle,node('span','task-counts',inputs+label+team));
  if(item.workers?.length)actions.append(workerSummaries(p));
  section.append(actions,body);
  function reveal(open){
    // Build cards on first expansion and preserve nested work logs on collapse.
    if(open&&!body.childElementCount){
      if(staged)renderStages(p,body,filtered);
      else appendEvents(body,rows,p);
    }
    body.hidden=!open;
    toggle.setAttribute('aria-expanded',String(open));
  }
  item.reveal=open=>{
    item.expanded=open;
    reveal(open);
  };
  reveal(filtered||!!item.expanded);
}
function setupOutline(data){
  const review=data.taskReview,tasks=!!review;
  state.tasks=tasks;
  state.timeline=state.phases;
  if(tasks)state.phases=taskSections(review);
  document.querySelector('.filter-line h2').textContent=tasks?'Tasks':'Timeline';
  document.querySelector('.outline-heading h2').textContent=tasks?'Tasks':'Timeline';
  el('task-coverage').hidden=!tasks;
  el('page').classList.toggle('tasks-mode',tasks);
  document.querySelector('#mobile-jump span').textContent=tasks?'Task':'Phase';
  el('jump').setAttribute('aria-label',tasks?'Jump to task':'Jump to phase');
  heading(data);outline();
  if(tasks){
    const status=el('task-coverage');
    const label=review.generator+' review through '+timeText(eventTime(review.coveredAt),true);
    status.title='Generated '+timeText(eventTime(review.generatedAt),true)+' · Shanghai time';
    status.replaceChildren(node('span','',label+' · '+counted(review.eventCount,'event')));
    refs(status,[{session:state.root,seq:review.coverage[state.root]}]);
    if(review.newEventCount){
      const next=node('a','text-action',counted(review.newEventCount,'new event'));
      next.href='#unreviewed';next.append(icon('jump'));status.append(next);
    }
  }
  renderFlow();
}
function revealRow(row){
  if(!matches(row))resetFilters();
  if(!state.tasks)return;
  const p=state.phases[row.sectionIndex];
  p.reveal(true);
  const stage=p.stageByStart?.get(row.stageStart);
  stage?.reveal(true);
  return stage;
}
function outline(){
  const column=el('phase-index'), jump=el('jump');
  column.replaceChildren();jump.replaceChildren();
  el('phase-count').textContent=state.tasks?counted(state.data.taskReview.tasks.length,'task'):counted(state.phases.length,'phase');
  for(const p of state.phases){
    const a=node('a','phase-anchor');
    a.href=state.tasks?p.hash:'#phase/'+encodeURIComponent(p.start);
    a.onclick=event=>{
      if(event.metaKey||event.ctrlKey||event.shiftKey||event.altKey)return;
      event.preventDefault();jumpTo(p.index);
    };
    a.title=p.title;
    const time=node('time','',p.fresh?'New':state.tasks?ordinal(p.index):clock.format(p.ms));
    time.dateTime=p.start;time.title=timeText(p.ms,true);
    const line=node('span','phase-label');
    const stages=p.stageByStart?counted(p.stageByStart.size,'stage'):'';
    line.append(time);
    if(stages)line.append(node('span','outline-stage-count',stages));
    const followUps=p.followUps?.length?counted(p.followUps.length,'follow-up'):'';
    if(followUps){
      const flag=node('span','outline-input','+'+p.followUps.length);
      flag.prepend(icon(p.midTurnCount?'flag':'user'));
      flag.title=p.inputLabel;
      flag.setAttribute('role','img');
      flag.setAttribute('aria-label',p.inputLabel);
      line.append(flag);
    }
    line.append(node('span','phase-duration',state.tasks?clock.format(p.ms):duration(p.end-p.ms)));
    a.append(line,node('span','phase-name',p.title));
    if(!p.index||byDate.format(p.ms)!==byDate.format(state.phases[p.index-1].ms))
      column.append(node('div','date-divider',date.format(p.ms)));
    column.append(a);p.anchor=a;
    const label=p.fresh?p.title:[ordinal(p.index),stages,followUps,p.title].filter(Boolean).join(' · ');
    jump.add(new Option(label,p.index));
  }
}
function renderFlow(){
  const flow=el('timeline');flow.replaceChildren();
  state.cards=new Map();
  const active=el('active-agent');active.hidden=!state.agent;active.replaceChildren();
  if(state.agent){
    const a=state.byID.get(state.agent);
    const clear=button('clear-agent',a.name+'  ×',()=>{
      const i=state.current;
      const top=document.querySelector('.filter-bar').getBoundingClientRect().bottom;
      const near=[...state.cards].find(([,card])=>card.getBoundingClientRect().bottom>top);
      state.agent='';renderFlow();
      if(near&&matches(near[0]))locateMessage(near[0]);
      else jumpTo(i);
    });
    clear.title='Clear agent filter';
    active.append(node('span','','Showing only'),clear);
  }
  for(const b of el('role-filters').children)b.setAttribute('aria-pressed',String(b.dataset.role===state.filter));
  let total=0;
  for(const p of state.phases){
    const rows=p.events.filter(matches),filtered=!!(state.agent||state.query||state.filter!=='all');
    const dim=filtered&&!rows.length;
    p.anchor.classList.toggle('dimmed',dim);
    p.anchor.setAttribute('aria-disabled',String(dim));
    el('jump').options[p.index].disabled=dim;
    p.section=null;p.reveal=null;
    if(p.stageByStart){
      for(const stage of p.stageByStart.values()){
        stage.section=null;stage.reveal=null;stage.rows=[];
      }
      for(const row of rows)p.stageByStart.get(row.stageStart).rows.push(row);
    }
    if(dim)continue;
    total+=rows.length;
    const section=node('section','flow-phase');section.id='stage-'+p.index;
    p.section=section;
    if(state.tasks)renderTask(p,section,rows,filtered);
    else{
      phaseHeading(p,section);
      appendEvents(section,rows,p);
    }
    flow.append(section);
  }
  el('matches').textContent=counted(total,'event');
  if(!flow.childElementCount){
    const empty=node('div','empty-state');
    empty.append(node('p','',state.rows.length?'No events match these filters.':'This session has no visible events yet.'));
    if(state.rows.length)empty.append(button('quiet-btn','Clear filters',resetFilters));
    flow.append(empty);
  }
  el('end').replaceChildren();
  if(total){
    el('end').append(node('span','',total===state.rows.length?'End of recorded activity':counted(total,'matching event')));
    if(library.active)el('end').append(button('text-action','Open event log',()=>library.openRecords()));
  }
  updateOffsets();trackPhase();
}
function markPhase(i){
  if(state.current===i)return;
  state.phases[state.current]?.anchor.removeAttribute('aria-current');
  state.current=i;el('jump').value=String(i);
  const a=state.phases[i]?.anchor;
  if(!a)return;
  a.setAttribute('aria-current','step');
  const parent=el('phase-index'),view=parent.getBoundingClientRect(),rect=a.getBoundingClientRect();
  if(rect.bottom>view.bottom)parent.scrollTop+=rect.bottom-view.bottom+12;
  else if(rect.top<view.top)parent.scrollTop+=rect.top-view.top-30;
}
function trackPhase(){
  if(el('page').hidden)return;
  const line=document.querySelector('.filter-bar').getBoundingClientRect().bottom+36;
  let at=-1;
  for(const p of state.phases){
    if(!p.section)continue;
    if(at<0||p.section.getBoundingClientRect().top<=line)at=p.index;
    else break;
  }
  if(scrollY>0&&scrollY+innerHeight>=document.documentElement.scrollHeight-2)
    at=state.phases.filter(p=>p.section).at(-1)?.index??-1;
  markPhase(at);
}
function updateOffsets(){
  const top=document.querySelector('.topbar').offsetHeight;
  document.documentElement.style.setProperty('--bar',top+'px');
  document.documentElement.style.setProperty('--filters',document.querySelector('.filter-bar').offsetHeight+'px');
}
function jumpTo(i,save=true,review=false){
  const p=state.phases[i];if(!p?.section)return;
  if(state.tasks||review)p.reveal?.(true);
  if(save){
    const hash=state.tasks?p.hash:'#'+(review?'semantic':'phase')+'/'+encodeURIComponent(p.start);
    if(location.hash!==hash)history.pushState(null,'',hash);
  }
  p.section.scrollIntoView({block:'start'});markPhase(i);
}
function routeTimeline(){
  if(el('page').hidden||el('evidence').open||el('event-records').open)return;
  const hash=location.hash;
  if(state.tasks){
    if(!hash||hash==='#tasks'){window.scrollTo(0,0);return;}
    if(hash.startsWith('#task/')||hash==='#unreviewed'){
      const p=state.phases.find(p=>p.hash===hash);
      if(p&&!p.section)resetFilters();
      if(p)jumpTo(p.index,false);
      return;
    }
    const match=hash.match(/^#stage\/(\d+)\/(\d+)$/);
    if(match){
      const p=state.phases.find(p=>p.requests?.[0]===Number(match[1]));
      const stage=p?.stageByStart?.get(Number(match[2]));
      if(stage){
        if(!stage.rows.length)resetFilters();
        p.reveal(true);stage.reveal(true);
        stage.section.scrollIntoView({block:'start'});markPhase(p.index);
      }
      return;
    }
    const request=hash.match(/^#request\/(\d+)$/);
    if(request){
      const row=state.rows.find(e=>e.session===state.root&&e.seq===Number(request[1]));
      if(row)locateMessage(row);
      return;
    }
  }
  if(hash==='#semantic'||hash==='#summary'){
    setSummary(true);window.scrollTo(0,0);return;
  }
  if(hash==='#top'){window.scrollTo(0,0);return;}
  if(hash==='#latest'){
    if(state.tasks){
      const last=state.phases.filter(p=>p.section).at(-1);
      last?.reveal(true);
      if(last?.stageByStart)[...last.stageByStart.values()].filter(s=>s.section).at(-1)?.reveal(true);
    }
    el('end').scrollIntoView({block:'end'});return;
  }
  if(hash==='#phases'||hash==='#timeline'){jumpTo(0,false);return;}
  const work=hash.match(/^#(work|review)\/([^/]+)\/(\d+)(?:\/([a-z]+))?$/);
  if(work){
    let id;try{id=decodeURIComponent(work[2]);}catch{return;}
    const event=state.rows.find(e=>e.session===id&&e.seq===Number(work[3]));
    if(!event)return;
    revealRow(event);
    const card=state.cards.get(event);
    const review=card?.querySelector('.subagent-review');
    if(review)review.open=event.reviewOpen=work[1]==='review';
    if(work[1]==='review'){
      if(!review){locateMessage(event);return;}
      review.querySelector('summary').focus({preventScroll:true});
      review.scrollIntoView({block:'start'});
      return;
    }
    const log=card?.querySelector('.work-log');
    if(log)log.open=true;
    locateMessage(event);
    return;
  }
  const m=hash.match(/^#(phase|semantic)\/(.+)$/);
  if(!m)return;
  let start;try{start=decodeURIComponent(m[2]);}catch{return;}
  // Legacy links to chronological phases still land in the owning task.
  if(state.tasks){
    const first=state.timeline.find(p=>p.start===start)?.events[0];
    if(first){
      const stage=revealRow(first);
      if(state.cards.has(first))locateMessage(first);
      else if(stage)stage.section.scrollIntoView({block:'start'});
      else jumpTo(first.sectionIndex,false);
    }
    return;
  }
  const i=state.phases.findIndex(p=>p.start===start);
  if(i<0)return;
  if(!state.phases[i].section)resetFilters();
  jumpTo(i,false,m[1]==='semantic');
}

function showEvent(session,seq,cluster=[]) {
  state.selected=cluster;
  const hash=evidenceHref(session,seq);
  if(location.hash!==hash){
    history.pushState({evidence:true,tab:window.ContextsLibrary?.exitHash()},'',hash);
  }
  openHash();
}
function parseHash(){
  const m=location.hash.match(/^#event\/([^/]+)\/(\d+)$/);if(!m)return null;
  try{return {session:decodeURIComponent(m[1]),seq:Number(m[2])};}catch{return null;}
}
async function openHash(){
  if(window.ContextsLibrary?.active&&!window.ContextsLibrary.loaded)return;
  const ref=parseHash(),d=el('evidence');
  const request=++fetchNumber;
  if(!ref){if(d.open)d.close();restoreHash=location.hash||'#timeline';return;}
  if(!d.open)d.showModal();
  d.scrollTop=0;
  const selected=state.selected.filter(e=>e.session===ref.session);
  const active=selected.some(e=>e.seq===ref.seq);
  el('cluster-label').hidden=!active||selected.length<2;
  if(active) {
    const select=el('cluster-events');select.replaceChildren(...selected.map(e=>new Option(timeText(e.ms,true)+' · '+labels[e.kind]+' #'+e.seq,String(e.seq))));
    select.value=String(ref.seq);select.onchange=()=>{
      history.replaceState(history.state,'',evidenceHref(ref.session,Number(select.value)));
      openHash();
    };
  }
  el('event-id').textContent='';el('evidence-meta').textContent='';el('evidence-text').textContent='Loading original record…';
  try{
    if(!state.agents.some(a=>a.id===ref.session)||!Number.isSafeInteger(ref.seq)||ref.seq<1)throw new Error('Unavailable');
    const resp=await fetch('/api/evidence/'+encodeURIComponent(ref.session)+'/'+ref.seq+(window.ContextsLibrary?.evidenceQuery()||''),{credentials:'same-origin'});
    if(resp.status===409&&window.ContextsLibrary?.active&&request===fetchNumber){
      const refresh=node('button','retry','Refresh session');refresh.type='button';refresh.onclick=()=>window.ContextsLibrary.refresh();
      el('evidence-text').replaceChildren(document.createTextNode('This view expired or the original record changed. Refresh the session. If the problem persists, check the archive. '),refresh);return;
    }
    if(!resp.ok)throw new Error(String(resp.status));const r=await resp.json();if(request!==fetchNumber)return;
    const a=state.agents.find(agent=>agent.id===ref.session);
    el('evidence-meta').textContent=a.name+' · #'+ref.seq+' · '+timeText(Date.parse(r.at),true)+' · '+(labels[r.kind]||r.kind||'');
    el('evidence-text').textContent=typeof r.text==='string'?r.text:JSON.stringify(r.text??'',null,2);
    el('event-id').textContent=r.eventId?'Event ID '+r.eventId:'';
  }catch{if(request===fetchNumber)el('evidence-text').textContent='This record is unavailable. It may fall outside the current snapshot.';}
}
function closeEvidence(){
  if(parseHash()&&history.state?.evidence){
    history.back();
    return;
  }
  if(el('evidence').open)el('evidence').close();
  const previous=restoreHash.startsWith('#phase/')?restoreHash:(window.ContextsLibrary?.active?window.ContextsLibrary.exitHash():restoreHash);
  if(parseHash())history.replaceState(null,'',location.pathname+location.search+(previous||'#timeline'));
  fetchNumber++;
  if(window.ContextsLibrary?.active)window.ContextsLibrary.route();
}
function cancelEvidence(){
  fetchNumber++;state.selected=[];
  if(el('evidence').open)el('evidence').close();
}
function setFind(open){
  el('find-row').hidden=!open;
  el('find-toggle').setAttribute('aria-expanded',String(open));
  if(open)el('find').focus({preventScroll:true});
  else {el('find').value='';state.query='';}
  updateOffsets();
}
function resetFilters(){
  setFind(false);
  state.agent='';state.filter='all';renderFlow();
}
function draw(data){
  state.selected=[];state.agent='';state.filter='all';state.current=-1;
  restoreHash='#top';
  makePhases(data);
  state.data=data;
  setFind(false);
  el('status').hidden=true;el('page').hidden=false;
  for(const b of el('role-filters').children){
    b.hidden=b.dataset.role!=='all'&&!state.rows.some(e=>b.dataset.role===e.role||
        (b.dataset.role==='child'&&e.session!==state.root)||(b.dataset.role==='tool'&&e.kind==='tool'));
  }
  setupOutline(data);
}
function toggleSearch(){
  const open=el('find-row').hidden;
  setFind(open);
  if(!open){renderFlow();el('find-toggle').focus({preventScroll:true});}
}
function bind(){
  for(const b of document.querySelectorAll('.copy-link')){
    b.setAttribute('aria-label','Copy link');b.prepend(icon('link'));
  }
  for(const [key,name] of Object.entries(roleNames)){
    const b=button('filter '+key,name,()=>{
      const phase=state.current;
      state.filter=key;state.agent='';renderFlow();
      const target=state.phases.find(p=>p.section&&p.index>=phase)||state.phases.find(p=>p.section);
      if(scrollY>0&&target)jumpTo(target.index,false);
    });
    b.dataset.role=key;
    if(key!=='all')b.prepend(icon(key));
    el('role-filters').append(b);
  }
  el('first-event').prepend(icon('up'));
  el('first-event').onclick=()=>{
    if(location.hash!=='#top')history.pushState(null,'','#top');
    window.scrollTo(0,0);
  };
  el('last-event').append(icon('down'));
  el('last-event').onclick=()=>{
    if(location.hash!=='#latest')history.pushState(null,'','#latest');
    routeTimeline();
  };
  el('jump').onchange=ev=>jumpTo(Number(ev.target.value));
  el('summary-toggle').prepend(icon('summary'));
  el('summary-toggle').append(icon('chevron'));
  el('summary-toggle').onclick=()=>{
    const open=el('summary').hidden;
    setSummary(open);
    if(!open&&['#semantic','#summary'].includes(location.hash))history.replaceState(null,'','#top');
  };
  el('find-toggle').append(icon('search'));
  el('find-toggle').onclick=el('clear-find').onclick=toggleSearch;
  el('find').onkeydown=ev=>{if(ev.key==='Escape'){ev.preventDefault();toggleSearch();}};
  el('find').oninput=ev=>{
    state.query=ev.target.value.trim().toLocaleLowerCase();
    renderFlow();if(scrollY>0)el('timeline').scrollIntoView({block:'start'});
  };
  window.addEventListener('scroll',()=>{
    if(!scrollFrame)scrollFrame=requestAnimationFrame(()=>{scrollFrame=0;trackPhase();});
  },{passive:true});
  const resize=new ResizeObserver(()=>{updateOffsets();trackPhase();});
  for(const selector of ['.topbar','.filter-bar','#timeline'])resize.observe(document.querySelector(selector));
}
async function load(){
  try{
    if(await library.init({draw,cancelEvidence,openEvidence:openHash,showEvent,routeTimeline,icon}))return;
    const response=await fetch('/api/session',{credentials:'same-origin'});
    if(!response.ok)throw Error();
    draw(await response.json());routeLocation();
  }catch{
    el('page').hidden=true;el('status').hidden=false;
    el('status').replaceChildren(document.createTextNode('Could not load the local session.'),button('retry','Retry',load));
  }
}
function routeLocation(){
  if(library.active){library.route();return;}
  const wasOpen=el('evidence').open;
  openHash();
  if(!wasOpen&&!parseHash())routeTimeline();
}
el('close-evidence').onclick=closeEvidence;
el('evidence').addEventListener('cancel',ev=>{ev.preventDefault();closeEvidence();});
el('evidence').addEventListener('click',ev=>{if(ev.target===el('evidence')){const b=ev.target.getBoundingClientRect();if(ev.clientX<b.left||ev.clientX>b.right||ev.clientY<b.top||ev.clientY>b.bottom)closeEvidence();}});
// Browsers fire both events for one history traversal with a different fragment.
let lastPop='';
window.addEventListener('popstate',()=>{
  lastPop=location.href;
  routeLocation();
});
window.addEventListener('hashchange',event=>{
  // An earlier navigation's hashchange may arrive after the next popstate.
  if(event.newURL!==location.href)return;
  if(event.newURL!==lastPop)routeLocation();
  lastPop='';
});

bind();
load();

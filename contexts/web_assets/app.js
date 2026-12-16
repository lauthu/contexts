'use strict';
const el = id => document.getElementById(id);
const kinds = ['user', 'assistant', 'tool', 'lifecycle', 'other'];
const labels = {user:'User input', assistant:'Assistant message', tool:'Tool activity', lifecycle:'Lifecycle', other:'Other'};
const colors = {user:'#ae5732', assistant:'#007d68', tool:'#52798e', lifecycle:'#a58533', other:'#8b8d97'};
const date = new Intl.DateTimeFormat('en-US', {timeZone:'Asia/Shanghai',month:'short',day:'numeric'});
const clock = new Intl.DateTimeFormat('en-GB', {timeZone:'Asia/Shanghai',hour:'2-digit',minute:'2-digit',hourCycle:'h23'});
const seconds = new Intl.DateTimeFormat('en-GB', {timeZone:'Asia/Shanghai',hour:'2-digit',minute:'2-digit',second:'2-digit',hourCycle:'h23'});
const numeric = new Intl.NumberFormat('en-US');
const unitLabel = (n, unit) => n === 1 ? unit : unit + 's';
const counted = (n, unit) => numeric.format(n) + ' ' + unitLabel(n, unit);
const state = {agents:[], phases:[], root:null, start:0, end:0, phase:-1, agent:'', events:[], selected:[], hover:null};
let fetchNumber = 0, restoreHash = '#timeline', detailPhase;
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
  String(text || '').split(/(`[^`\n]+`)/g).forEach(part => {
    if (part.startsWith('`') && part.endsWith('`') && part.length > 2) parent.append(node('code','',part.slice(1,-1)));
    else parent.append(document.createTextNode(part));
  });
}
function evidenceHref(session, seq) {
  return '#event/' + encodeURIComponent(session) + '/' + encodeURIComponent(seq);
}
function refs(parent, references, compact=false) {
  const line = node('div', 'ref-list');
  for (const ref of references || []) {
    const agent = state.agents.find(a=>a.id===ref.session);
    if (!agent || !Number.isInteger(ref.seq)) continue;
    const label = agent.name + ' #' + ref.seq;
    const a = node('a','ref',compact ? '#' + ref.seq : label);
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
function empty(parent,text) { parent.append(node('p','empty',text)); }
function phaseEnd(i) { return i+1<state.phases.length ? state.phases[i+1].ms : state.end; }
function phaseRange(i) {
  const start = state.phases[i].ms, end = phaseEnd(i);
  const time = end - start < 60000 ? seconds : clock;
  const from = date.format(start) + ', ' + time.format(start);
  if (start === end) return from;
  const to = (date.format(start) === date.format(end) ? '' : date.format(end) + ', ') + time.format(end);
  return from + ' – ' + to;
}
function phaseAnchor(phase) {
  return 'phase/' + phase.start;
}
function showPhaseIndex(automatic) {
  const nav=el('stage-index');
  nav.replaceChildren();
  nav.hidden=!automatic || !state.phases.length;
  if (nav.hidden) return;
  const list=node('div','stage-links');
  nav.append(list);
  const rest=node('div','stage-links');
  for (const [i, phase] of state.phases.entries()) {
    const link=node('a','stage-link shade-'+i%4);
    link.href='#phase/'+encodeURIComponent(phase.start);
    link.title=phaseRange(i)+' · '+phase.title;
    const time=node('time','',clock.format(phase.ms));
    time.dateTime=phase.start;
    link.append(time, node('span','',phase.title));
    (i<4 ? list : rest).append(link);
  }
  if (rest.childElementCount) {
    const more=node('details','more-work');
    more.append(node('summary','',counted(rest.childElementCount,'more phase')),rest);
    nav.append(more);
  }
}
function scrollToPhase() {
  if (!location.hash.startsWith('#phase/')) return;
  try {
    const target=el(decodeURIComponent(location.hash.slice(1)));
    if (target) requestAnimationFrame(()=>target.scrollIntoView({block:'start'}));
  } catch { /* Malformed URL fragment. */ }
}

function agentWork(parent, phase, filterable=false) {
  if (!phase.agents?.length) return;
  const makeList = (entries) => {
    const list = node('dl', 'agent-work');
    for (const work of entries) {
      const isRoot = work.session === state.root;
      const name = work.name || (isRoot ? 'Main agent' : work.session);
      const row = node('div', 'work-row' + (isRoot ? ' root-work' : ''));
      const term = node('dt'), description = node('dd');
      if (filterable) {
        const button = node('button', 'agent-filter', name);
        button.type = 'button';
        button.title = 'Filter timeline by ' + name;
        button.dataset.filterSession = work.session;
        button.setAttribute('aria-pressed', String(work.session === state.agent));
        button.onclick = () => filterAgent(work.session);
        term.append(button);
      } else if(window.ContextsLibrary?.active && state.agents.length>1) {
        const button=node('button','agent-filter',name);
        button.type='button';
        button.title='View events from '+name+' in this phase';
        button.setAttribute('aria-label',button.title);
        button.onclick=()=>window.ContextsLibrary.setScope(phase.start,work.session,'events');
        term.append(button);
      } else {
        term.textContent = name;
        term.title = name;
      }
      const action = node('p', 'story-text');
      inline(action, work.text);
      description.append(action);
      refs(description, work.refs, true);
      row.append(term, description);
      list.append(row);
    }
    return list;
  };
  const people = [...phase.agents].sort((a,b) => Number(b.session === state.root) - Number(a.session === state.root));
  if (people.length <= 3) {
    parent.append(makeList(people));
    return;
  }
  parent.append(makeList(people.slice(0,2)));
  const more = node('details', 'more-work');
  more.open = filterable && people.slice(2).some(person => person.session === state.agent);
  more.append(node('summary', '', counted(people.length - 2,'more subagent')), makeList(people.slice(2)));
  parent.append(more);
}
function longestGap() {
  let start=0,end=0;
  for(let i=1;i<state.events.length;i++) {
    if (state.events[i]-state.events[i-1]>end-start) {start=state.events[i-1];end=state.events[i];}
  }
  return end>start ? {start,end} : null;
}
function showStory(story, curated) {
  el('title').textContent = story.title || 'Session viewer';
  document.title = (story.title || 'Session viewer') + ' · Contexts';
  const automatic = story.mode === 'automatic';
  let source = '';
  if (automatic) source='Automatic review of visible events';
  else if (curated) source=story.agentWorkMode==='automatic'?'Curated phases with automatic agent summaries':'Curated snapshot';
  el('subtitle').textContent=[source,story.subtitle].filter(Boolean).join(' · ');
  el('subtitle').hidden=!el('subtitle').textContent;
  el('page').classList.toggle('automatic-review', automatic);
  const phaseLink=el('summary-phases');
  phaseLink.hidden=!automatic || !state.phases.length;
  phaseLink.textContent='View ' + counted(state.phases.length,'phase');
  showPhaseIndex(automatic);
  el('highlight').hidden=!story.highlight;
  el('highlight-text').textContent=story.highlight || '';
  const phaseSelect=el('phase-select'), agentSelect=el('agent-select');
  phaseSelect.closest('label').hidden=!state.phases.length;agentSelect.closest('label').hidden=state.agents.length<2;
  phaseSelect.replaceChildren(new Option('All phases','-1')); agentSelect.replaceChildren(new Option('All agents',''));
  state.phases.forEach((p,i)=>phaseSelect.add(new Option((i+1)+' · '+p.title,String(i))));
  const phaseKey=el('phase-key');phaseKey.replaceChildren();
  state.phases.forEach((p,i)=>{
    const button=node('button','phase-shortcut shade-'+(i%4));
    button.type='button';button.title=p.title;button.setAttribute('aria-pressed','false');
    button.append(node('time','',clock.format(p.ms)),node('span','',p.title));
    button.addEventListener('click',()=>choosePhase(i));phaseKey.append(button);
  });phaseKey.hidden=!state.phases.length;
  state.agents.forEach(a=>agentSelect.add(new Option(a.name,a.id)));
  el('legend').replaceChildren(...kinds.map(kind=>{
    const chip=node('span','legend-key');chip.append(node('i','swatch '+kind),document.createTextNode(labels[kind]));return chip;
  }));
  const metrics=el('metrics');metrics.replaceChildren();
  const metric=(value,label)=>{const box=node('div','metric');box.append(node('strong','',value),node('span','',label));metrics.append(box);};
  const countMetric=(n,unit)=>metric(numeric.format(n),unitLabel(n,unit));
  metric(duration(state.end-state.start),'Session span');
  countMetric(state.agents.length,state.ownershipUncertain?'Archive track':'Agent');
  countMetric(state.events.length,'Visible event');
  if(state.phases.length)countMetric(state.phases.length,'Phase');
  else if(state.gap)metric(duration(state.gap.end-state.gap.start),'Longest gap');
  el('summary-list').replaceChildren();
  for(const section of story.summary||[]){
    const card=node('article','summary-card');card.append(node('h3','',section.heading));
    const p=node('p','story-text');inline(p,section.text);card.append(p);refs(card,section.refs);el('summary-list').append(card);
  }
  if(!el('summary-list').childElementCount) empty(el('summary-list'),'This snapshot has no session summary.');
  el('phase-list').replaceChildren();
  state.phases.forEach((p,i)=>{
    const article=node('article','phase'), body=node('div','phase-body');
    article.id=phaseAnchor(p);
    article.tabIndex=-1;
    const t=node('time','',automatic ? phaseRange(i) : timeText(p.ms));t.dateTime=p.start;
    body.append(node('h3','',p.title));const desc=node('p','story-text');inline(desc,p.text);body.append(desc);refs(body,p.refs);
    agentWork(body,p);
    article.append(t,body,phaseActions(i));
    el('phase-list').append(article);
  });
  if(!state.phases.length) empty(el('phase-list'),'This snapshot has no recorded phases.');
}
function phaseActions(i) {
  const actions=node('div','phase-actions');
  for(const [tab,label] of [['timeline','Timeline'],['events','Events']]){
    if(tab==='events'&&!window.ContextsLibrary?.active)continue;
    const b=node('button','',label);
    b.type='button';
    b.addEventListener('click',()=>{
      if(window.ContextsLibrary?.active)window.ContextsLibrary.setScope(state.phases[i].start,'',tab);
      else {
        choosePhase(i);
        location.hash='timeline';
        el('timeline').scrollIntoView();
      }
    });
    actions.append(b);
  }
  return actions;
}

// The server binds each claim to this version's events and phase boundaries.
// Present the attached review separately from the automatic event summary.
function reviewClaim(parent,claim) {
  const text=node('p','story-text');
  inline(text,claim.text);
  parent.append(text);
  refs(parent,claim.refs);
}
function reviewPhase(phase,i) {
  const article=node('article','review-phase panel');
  article.id='semantic/'+phase.start;
  article.tabIndex=-1;
  const header=node('header','review-head'),heading=node('div','review-heading');
  const time=node('time','',phaseRange(i));
  time.dateTime=phase.start;
  heading.append(time,node('h3','',phase.title));
  header.append(node('span','review-number',String(i+1).padStart(2,'0')),heading,phaseActions(i));
  const claims=node('dl','review-claims');
  for(const [k,label] of [['goal','Goal changes'],['decision','Key decisions'],['failure','Failed attempts'],['conclusion','Conclusion']]){
    const row=node('div','review-'+k),body=node('dd');
    if(phase[k])reviewClaim(body,phase[k]);
    else body.append(node('p','review-empty','None recorded for this phase.'));
    row.append(node('dt','',label),body);
    claims.append(row);
  }
  article.append(header,claims);
  return article;
}
function renderReview(review) {
  const content=el('review-content'),index=el('review-index'),select=el('review-select');
  content.replaceChildren();
  index.replaceChildren();
  select.replaceChildren();
  if(!review)return;
  const summary=node('article','review-overview panel');
  const meta=node('div','review-meta');
  const generated=node('time','','Generated '+timeText(Date.parse(review.generatedAt))+' · Shanghai time');
  generated.dateTime=review.generatedAt;
  meta.append(node('strong','','Session summary'),generated);
  const title=node('h2','',review.title);
  title.id='semantic-title';
  summary.append(meta,title);
  reviewClaim(summary,review.overview);
  summary.append(node('p','review-source',review.generator+' used excerpts from visible messages. Check the linked records to distinguish measurements from inferences.'));
  content.append(summary);

  const overview=node('a','review-anchor','Session summary');
  overview.href='#semantic';
  overview.append(node('small','',counted(review.phases.length,'phase')));
  index.append(overview);
  select.add(new Option('Session summary · '+counted(review.phases.length,'phase'),'#semantic'));
  for(const [i,phase] of review.phases.entries()){
    const link=node('a','review-anchor');
    const num=String(i+1).padStart(2,'0');
    link.href='#semantic/'+encodeURIComponent(phase.start);
    link.append(node('span','',num),node('span','',phase.title));
    index.append(link);
    select.add(new Option(num+' · '+phase.title,link.hash));
    content.append(reviewPhase(phase,i));
  }
  const jump=offset=>index.children[select.selectedIndex+offset]?.click();
  select.onchange=()=>jump(0);
  el('review-prev').onclick=()=>jump(-1);
  el('review-next').onclick=()=>jump(1);
}

// Both navigation layouts follow the passage being read. Scrolling never
// creates history entries, so Back still returns to the last explicit jump.
let reviewFrame;
function markReviewLocation() {
  if(el('semantic').hidden||el('page').hidden)return;
  cancelAnimationFrame(reviewFrame);
  reviewFrame=requestAnimationFrame(()=>{
    const index=el('review-index'),select=el('review-select');
    if(!index.children.length||el('semantic').hidden)return;
    const articles=el('review-content').children;
    const threshold=Math.max(el('work-tabs').getBoundingClientRect().bottom,
      select.parentElement.getBoundingClientRect().bottom)+40;
    let active=0;
    while(active+1<articles.length&&articles[active+1].getBoundingClientRect().top<=threshold)active++;
    if(window.scrollY>0 && window.scrollY+window.innerHeight>=document.documentElement.scrollHeight-1){
      active=articles.length-1;
    }
    const link=index.children[active];
    if(link.hasAttribute('aria-current'))return;
    index.querySelector('[aria-current]')?.removeAttribute('aria-current');
    link.setAttribute('aria-current','location');
    select.selectedIndex=active;
    el('review-prev').disabled=active===0;
    el('review-next').disabled=active===articles.length-1;
    const row=link.getBoundingClientRect(),box=index.getBoundingClientRect();
    if(row.top<box.top)index.scrollTop+=row.top-box.top-6;
    if(row.bottom>box.bottom)index.scrollTop+=row.bottom-box.bottom+6;
  });
}
function showReviewLocation() {
  if(location.hash.startsWith('#semantic/')){
    try {
      const article=el(decodeURIComponent(location.hash.slice(1)));
      if(article)article.scrollIntoView({block:'start'});
    } catch { /* Malformed fragment. */ }
  }
  markReviewLocation();
}
window.addEventListener('scroll',markReviewLocation,{passive:true});
window.addEventListener('resize',markReviewLocation);
function withinScope(e,i) {
  return i<0 || (e.ms>=state.phases[i].ms && (i===state.phases.length-1 ? e.ms<=state.end : e.ms<phaseEnd(i)));
}
function scope() {
  if(state.phase<0) return [state.start,state.end];
  let lo=Infinity,hi=-Infinity;
  for(const a of state.agents) for(const e of a.events) if(withinScope(e,state.phase)) {lo=Math.min(lo,e.ms);hi=Math.max(hi,e.ms);}
  const boundary=[state.phases[state.phase].ms,phaseEnd(state.phase)];
  if(!Number.isFinite(lo)) return boundary;
  const pad=Math.max(1000,(hi-lo)*.014);
  return [Math.max(boundary[0],lo-pad), Math.min(boundary[1],hi+pad)];
}
function makeRow(name, classes='') {
  const row=node('div','plot-row '+classes);
  const label=node('div','plot-label'), cell=node('div','plot-cell'), canvas=node('canvas');
  const isChild=classes==='child-row';if(isChild) label.append(node('i','branch-sign'));
  const caption=node('span','lane-name',name);caption.title=name;label.append(caption);
  cell.append(canvas);row.append(label,cell);el('chart').append(row);
  const width=Math.max(1,Math.floor(cell.getBoundingClientRect().width));
  const height=canvas.offsetHeight;const ratio=Math.min(window.devicePixelRatio||1,3);
  canvas.width=Math.round(width*ratio);canvas.height=Math.round(height*ratio);
  const ctx=canvas.getContext('2d');ctx.scale(ratio,ratio);
  return {canvas,ctx,width,height};
}
function timeTicks(lo,hi,width) {
  const slots=Math.max(2,Math.floor(width/(width<520?85:138)));
  const intervals=[1000,5000,10000,30000,60000,120000,300000,600000,900000,1800000,3600000,7200000,10800000,14400000,21600000,43200000,86400000,172800000,604800000];
  const step=intervals.find(x=>x>=(hi-lo)/slots)||Math.ceil((hi-lo)/slots/86400000)*86400000;
  const offset=8*3600000;
  const ticks=[];
  for(let ts=Math.ceil((lo+offset)/step)*step-offset;ts<=hi;ts+=step) ticks.push(ts);
  if(!ticks.length)ticks.push(lo);return ticks;
}
function drawGrid(ctx,width,height,lo,hi,ticks,gap) {
  const x=ts=>(ts-lo)/(hi-lo)*width;
  if(gap){
    const left=Math.max(0,x(gap.start)),right=Math.min(width,x(gap.end));
    if(right>left) {
      ctx.fillStyle='#f3f2ed';ctx.fillRect(left,0,right-left,height);
      ctx.strokeStyle='#e5e4dc';ctx.lineWidth=1;ctx.save();ctx.beginPath();ctx.rect(left,0,right-left,height);ctx.clip();
      for(let p=left-height;p<right;p+=10) {ctx.beginPath();ctx.moveTo(p,0);ctx.lineTo(p+height,height);ctx.stroke();}
      ctx.restore();
    }
  }
  ctx.strokeStyle='#dce4e1';ctx.lineWidth=1;ctx.beginPath();
  for(const ts of ticks){const px=Math.floor(x(ts))+.5;ctx.moveTo(px,0);ctx.lineTo(px,height);}
  ctx.stroke();
}
function viewportGap(lo,hi) {
  const g=state.gap;
  return g && g.start>=lo && g.end<=hi && g.end-g.start>=Math.max(3600000,(hi-lo)*.1) ? g : null;
}
function drawAxis(lo,hi) {
  const {ctx,width,height}=makeRow('Shanghai','axis');const ticks=timeTicks(lo,hi,width);
  ctx.font='10px monospace';ctx.fillStyle='#53676a';ctx.textBaseline='middle';
  let right=-Infinity;
  for(const ts of ticks){
    const x=(ts-lo)/(hi-lo)*width;
    const label=(hi-lo>12*3600000?date.format(ts)+', ':'')+(hi-lo<120000?seconds:clock).format(ts);
    const w=ctx.measureText(label).width;const pos=Math.max(3,Math.min(width-w-2,x+4));
    if(pos>right+5){ctx.fillText(label,pos,height/2);right=pos+w;}
  }
  return ticks;
}
function applyScope(phase,agent){
  state.phase=state.phases.findIndex(p=>p.start===phase);
  state.agent=agent;
  el('phase-select').value=String(state.phase);
  el('agent-select').value=agent;
}
function updateScope(i,agent) {
  const phase=state.phases[i]?.start||'';
  if(window.ContextsLibrary?.active)window.ContextsLibrary.setScope(phase,agent);
  else {applyScope(phase,agent);renderChart();}
}
function choosePhase(i) {
  updateScope(i,state.agent);
}
function filterAgent(id) {
  updateScope(state.phase,state.agent===id?'':id);
}
function phaseDetail(){
  const detail=el('phase-detail');
  for(const [i,button] of [...el('phase-key').children].entries())button.setAttribute('aria-pressed',String(i===state.phase));
  const p=state.phases[state.phase];
  detail.hidden=!p;
  if (p === detailPhase) {
    for (const button of detail.querySelectorAll('[data-filter-session]')) {
      const selected = button.dataset.filterSession === state.agent;
      button.setAttribute('aria-pressed', String(selected));
      if (selected && button.closest('details')) button.closest('details').open=true;
    }
    return;
  }
  detailPhase=p;
  detail.replaceChildren();
  if (!p) return;
  const top=node('div','detail-top');
  top.append(node('h3','',p.title));const reset=node('button','back-overview','All phases');reset.type='button';reset.onclick=()=>updateScope(-1,'');
  top.append(reset);detail.append(top);
  const text=node('p','story-text');inline(text,p.text);detail.append(text);
  refs(detail,p.refs);
  if (p.agents?.length) {
    agentWork(detail,p,true);
    return;
  }
  const participants=state.agents.filter(a=>a.events.some(e=>withinScope(e,state.phase)));
  if(participants.length){
    const list=node('div','detail-agents');list.append(node('span','','Active agents'));
    for(const a of participants){
      const b=node('button','',a.name);b.type='button';
      b.setAttribute('aria-pressed',String(state.agent===a.id));b.title='Filter by this agent';
      b.dataset.filterSession=a.id;
      b.onclick=()=>filterAgent(a.id);
      list.append(b);
    }
    detail.append(list);
  }
}
function phaseBand(lo,hi){
  if(!state.phases.length)return;
  const row=node('div','plot-row phase-band');
  const label=node('div','plot-label'), track=node('div','plot-cell phase-track');
  label.append(node('span','lane-name','Phases'));row.append(label,track);el('chart').append(row);
  for(const [i,p] of state.phases.entries()){
    const next=phaseEnd(i);const start=Math.max(lo,p.ms),end=Math.min(hi,next);
    if(end<=start)continue;
    const left=100*(start-lo)/(hi-lo),width=100*(end-start)/(hi-lo);
    const button=node('button','phase-segment shade-'+(i%4));button.type='button';
    button.style.left=left+'%';button.style.width=width+'%';
    const full=p.title+' · '+timeText(p.ms)+' — '+timeText(next);
    button.setAttribute('aria-label',full+'. Select this phase.');button.title=full;
    const pixels=track.clientWidth*width/100;
    if(pixels>38)button.append(node('span','',p.title.split(/[,\uFF0C]/)[0]));
    button.addEventListener('pointermove',e=>showTip(e.clientX,e.clientY,full));button.addEventListener('pointerleave',hideTip);
    button.addEventListener('focus',()=>{const pos=button.getBoundingClientRect();showTip(pos.left,pos.bottom,full);});
    button.addEventListener('blur',hideTip);
    button.addEventListener('click',()=>{hideTip();choosePhase(i);el('phase-key').children[i]?.focus({preventScroll:true});});
    button.addEventListener('keydown',e=>{
      if(e.key==='Enter'||e.key===' '){e.preventDefault();button.click();return;}
      if(e.key==='ArrowRight'||e.key==='ArrowLeft'){e.preventDefault();(e.key==='ArrowRight'?button.nextElementSibling:button.previousElementSibling)?.focus();}
    });
    track.append(button);
  }
}
function showEvent(session,seq,cluster=[]) {
  state.selected=cluster;
  const hash=evidenceHref(session,seq);
  if(location.hash!==hash){
    history.pushState({evidence:true,tab:window.ContextsLibrary?.exitHash()},'',hash);
  }
  openHash();
}
function openEvents(agent, events) {
  if(!events.length)return;
  const cluster=events.map(e=>({session:agent.id,seq:e.seq,kind:e.kind,ms:e.ms}));
  showEvent(agent.id,events[0].seq,cluster);
}
function hideTip(){el('tip').hidden=true;}
function showTip(x,y,text) {
  const tip=el('tip');tip.textContent=text;tip.hidden=false;
  tip.style.left=Math.max(4,Math.min(window.innerWidth-tip.offsetWidth-5,x+12))+'px';
  tip.style.top=Math.max(4,Math.min(window.innerHeight-tip.offsetHeight-5,y+12))+'px';
}
function drawLane(agent,events,lo,hi,ticks,gap) {
  const root=agent.id===state.root;
  const {canvas,ctx,width,height}=makeRow(agent.name,root?'root-row':'child-row');
  drawGrid(ctx,width,height,lo,hi,ticks,gap);
  canvas.setAttribute('aria-label',agent.name+', '+counted(events.length,'event')+'. Use the arrow keys to browse and Enter to view.');
  const bucket=width>500?4:3;
  const bins=new Map();
  for(const e of events){
    const x=Math.min(width-1,Math.max(0,((e.ms-lo)/(hi-lo))*width));
    const k=Math.floor(x/bucket);
    if(!bins.has(k)) bins.set(k,{k,events:[],counts:{}});const bin=bins.get(k);
    bin.events.push(e);bin.counts[e.kind]=(bin.counts[e.kind]||0)+1;
  }
  const ordered=[...bins.values()];let current=0;
  function paint(focus=false){
    ctx.clearRect(0,0,width,height);drawGrid(ctx,width,height,lo,hi,ticks,gap);
    ctx.strokeStyle='#dbe4e0';ctx.beginPath();ctx.moveTo(0,height-6.5);ctx.lineTo(width,height-6.5);ctx.stroke();
    for(const bin of ordered) {
      const n=bin.events.length,total=Math.min(height-5,8+6*Math.log2(n+1));
      let y=height-6;
      for(const kind of kinds){
        if(!bin.counts[kind])continue;
        const h=total*bin.counts[kind]/n;y-=h;ctx.fillStyle=colors[kind];ctx.fillRect(bin.k*bucket,y,Math.max(1,bucket-1),Math.max(1,h));
      }
    }
    if(focus&&ordered[current]) {const x=ordered[current].k*bucket;ctx.strokeStyle='#152c2b';ctx.strokeRect(Math.max(.5,x-1),1,Math.min(width-x,bucket+1),height-3);}
  }
  paint();
  if(!ordered.length)return;
  canvas.tabIndex=0;canvas.classList.add('interactive');
  const binAt=x=>{
    const candidate=ordered.reduce((best,b)=>Math.abs(b.k*bucket+bucket/2-x)<Math.abs(best.k*bucket+bucket/2-x)?b:best,ordered[0]);
    return Math.abs(candidate.k*bucket+bucket/2-x)<=Math.max(7,bucket*2)?candidate:null;
  };
  function describe(bin){return agent.name+' · '+timeText(bin.events[0].ms,true)+'\n'+kinds.filter(k=>bin.counts[k]).map(k=>labels[k]+' '+bin.counts[k]).join(' · ');}
  canvas.addEventListener('pointermove',ev=>{
    const bin=binAt(ev.clientX-canvas.getBoundingClientRect().left);if(bin)showTip(ev.clientX,ev.clientY,describe(bin));else hideTip();
  });
  canvas.addEventListener('pointerleave',hideTip);
  canvas.addEventListener('click',ev=>{
    const bin=binAt(ev.clientX-canvas.getBoundingClientRect().left);
    if(bin){hideTip();openEvents(agent,bin.events);}
  });
  canvas.addEventListener('keydown',ev=>{
    if(ev.key==='Enter'||ev.key===' '){ev.preventDefault();hideTip();openEvents(agent,ordered[current].events);return;}
    if(!['ArrowLeft','ArrowRight','Home','End'].includes(ev.key))return;
    ev.preventDefault();current=ev.key==='Home'?0:ev.key==='End'?ordered.length-1:Math.max(0,Math.min(ordered.length-1,current+(ev.key==='ArrowLeft'?-1:1)));
    paint(true);const pos=canvas.getBoundingClientRect();showTip(pos.left+ordered[current].k*bucket,pos.top,describe(ordered[current]));
  });
  canvas.addEventListener('blur',()=>{hideTip();paint();});
}
function renderChart(){
  const chart=el('chart');chart.replaceChildren();hideTip();phaseDetail();
  if(!state.events.length){
    el('range').textContent='';el('plot-stats').textContent='0 events';empty(chart,'This snapshot has no visible events.');return;
  }
  let [lo,hi]=scope();if(hi<=lo){lo-=500;hi+=500;}
  const gap=viewportGap(lo,hi),ticks=drawAxis(lo,hi);
  phaseBand(lo,hi);
  if(gap){
    const {ctx,width,height}=makeRow('Longest gap','axis gap-row');
    const x=(gap.start-lo)/(hi-lo)*width,end=(gap.end-lo)/(hi-lo)*width;
    ctx.fillStyle='#e6e6dc';ctx.fillRect(x,0,end-x,height);
    ctx.fillStyle='#495551';ctx.textAlign='center';ctx.textBaseline='middle';ctx.font='10px sans-serif';
    const txt=clock.format(gap.start)+' – '+clock.format(gap.end)+' · '+duration(gap.end-gap.start);
    const short=duration(gap.end-gap.start);
    if(ctx.measureText(txt).width<end-x-4)ctx.fillText(txt,(x+end)/2,height/2);else if(ctx.measureText(short).width<end-x-4)ctx.fillText(short,(x+end)/2,height/2);
  }
  let lanes=0,n=0;
  for(const a of state.agents){
    if(state.agent&&a.id!==state.agent)continue;
    const visible=a.events.filter(e=>e.ms>=lo&&e.ms<=hi&&withinScope(e,state.phase));
    if(state.phase>=0&&!state.agent&&!visible.length)continue;
    drawLane(a,visible,lo,hi,ticks,gap);lanes++;n+=visible.length;
  }
  if(!n)empty(chart,'No visible events in this range.');
  el('range').textContent=timeText(lo,true)+' — '+timeText(hi,true)+' · Shanghai time';
  el('plot-stats').textContent=counted(n,'event')+' · '+counted(lanes,'agent')+' · Bar height shows events per time interval';
}
function parseHash(){
  const m=location.hash.match(/^#event\/([^/]+)\/(\d+)$/);if(!m)return null;
  try{return {session:decodeURIComponent(m[1]),seq:Number(m[2])};}catch{return null;}
}
async function openHash(){
  if(window.ContextsLibrary?.active&&!window.ContextsLibrary.loaded)return;
  const ref=parseHash(),d=el('evidence');hideTip();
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
function loadState(data){
  state.root=data.root;state.phase=-1;state.agent='';state.selected=[];
  state.ownershipUncertain=Boolean(data.ownershipUncertain);
  restoreHash=parseHash()?'':location.hash;
  const rootName=state.ownershipUncertain?'Archived events':'Main agent';
  state.agents=(data.agents||[]).map(a=>({...a,name:a.id===state.root?rootName:a.name||a.id,events:(a.events||[]).map(e=>({...e,ms:eventTime(e.at),kind:kinds.includes(e.kind)?e.kind:'other'})).filter(e=>Number.isFinite(e.ms)).sort((x,y)=>x.ms-y.ms||x.seq-y.seq)}));
  const rootIndex=state.agents.findIndex(a=>a.id===state.root);if(rootIndex>0)state.agents.unshift(state.agents.splice(rootIndex,1)[0]);
  state.events=state.agents.flatMap(a=>a.events.map(e=>e.ms)).sort((x,y)=>x-y);
  const first=eventTime(data.start),last=eventTime(data.end);
  state.start=Number.isFinite(first)?first:state.events[0]??0;state.end=Number.isFinite(last)?last:state.events.at(-1)??state.start;
  if(state.events.length){state.start=Math.min(state.start,state.events[0]);state.end=Math.max(state.end,state.events.at(-1));}
  state.gap=longestGap();
  const story=data.story||{};
  state.phases=(story.phases||[]).map(p=>({...p,ms:eventTime(p.start)})).filter(p=>Number.isFinite(p.ms)).sort((a,b)=>a.ms-b.ms);
  const captured=Date.parse(data.capturedAt);el('capture').textContent=timeText(captured,true);
  if(Number.isFinite(captured))el('capture').dateTime=new Date(captured).toISOString();
  el('page').hidden=false;el('status').hidden=true;
  showStory(story, data.featuredTimeline || story.mode === 'curated');
  renderReview(data.semantic);
  if(!window.ContextsLibrary?.active){
    renderChart();openHash();
    if(['#summary','#phases','#timeline'].includes(location.hash))document.querySelector(location.hash).scrollIntoView();
    scrollToPhase();
  }
}
async function load(){
  try {
    if(window.ContextsLibrary&&await window.ContextsLibrary.init({
      draw:loadState,drawChart:renderChart,openEvidence:openHash,showEvent,scrollToPhase,showReviewLocation,setScope:applyScope,
      cancelEvidence:()=>{fetchNumber++;state.selected=[];hideTip();if(el('evidence').open)el('evidence').close();}
    }))return;
    const resp=await fetch('/api/session',{credentials:'same-origin'});if(!resp.ok)throw new Error(String(resp.status));loadState(await resp.json());}
  catch {el('page').hidden=true;el('status').hidden=false;const retry=node('button','retry','Retry');retry.type='button';retry.onclick=load;el('status').replaceChildren(document.createTextNode('Could not load the local session snapshot.'),retry);}
}
el('phase-select').onchange=ev=>choosePhase(Number(ev.target.value));
el('agent-select').onchange=ev=>updateScope(state.phase,ev.target.value);
el('close-evidence').onclick=closeEvidence;
el('evidence').addEventListener('cancel',ev=>{ev.preventDefault();closeEvidence();});
el('evidence').addEventListener('click',ev=>{if(ev.target===el('evidence')){const b=ev.target.getBoundingClientRect();if(ev.clientX<b.left||ev.clientX>b.right||ev.clientY<b.top||ev.clientY>b.bottom)closeEvidence();}});
function routeLocation(){if(window.ContextsLibrary?.active)window.ContextsLibrary.route();else openHash();}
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
let chartWidth=0, redraw=0;
new ResizeObserver(entries=>{const width=entries[0].contentRect.width;if(width!==chartWidth&&width>0){chartWidth=width;cancelAnimationFrame(redraw);redraw=requestAnimationFrame(()=>{if(!el('page').hidden)renderChart();});}}).observe(el('chart'));
load();

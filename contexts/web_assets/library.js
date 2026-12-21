'use strict';
window.ContextsLibrary = (() => {
  const $ = id => document.getElementById(id);
  const make = (tag, cls, text) => {
    const n = document.createElement(tag);
    if (cls) n.className=cls;
    if (text!==undefined) n.textContent=text;
    return n;
  };
  const sources={native:'Native log',hook:'Plugin hooks',claude:'Claude Code log','claude-recall':'Input history',recorded:'Local recording'};
  const types={user:'User input',assistant:'Assistant message',tool:'Tool activity',lifecycle:'Lifecycle',other:'Other'};
  const stamp = new Intl.DateTimeFormat('en-US',{timeZone:'Asia/Shanghai',month:'short',day:'numeric',hour:'2-digit',minute:'2-digit',hourCycle:'h23'});
  const exactStamp = new Intl.DateTimeFormat('en-US',{...stamp.resolvedOptions(),second:'2-digit'});
  const shortDate=(value,format=stamp)=>{const t=Date.parse(value);return Number.isFinite(t)?format.format(t):'';};
  const numeric=new Intl.NumberFormat('en-US');
  const fmt=n=>numeric.format(n);
  const counted=(n,unit)=>fmt(n)+' '+unit+(n===1?'':'s');
  const ellipsis=id=>String(id||'').length>18?String(id).slice(0,8)+'…'+String(id).slice(-4):String(id||'');
  const button=(cls,text,action)=>{const b=make('button',cls,text);b.type='button';b.onclick=action;return b;};
  const providers = {all:'All', codex:'Codex', claude:'Claude Code'};
  const C = {active:false, provider:'all', collapsed:new Set(), collapsedFamilies:new Set(),contexts:new Map(),children:new Map(),roots:[],expanded:new Set(),families:new Set(),
    limit:36,selection:null,loadedKey:'',pendingKey:'',request:0,eventsRequest:0,directoryRequest:0,offset:0,
    pageSize:30,kind:'',agent:'',phase:'',eventsKey:'',model:null,search:'',modelController:null,eventController:null};
  let hooks;
  function nameOf(c) { const t=String(c?.title||'').trim();return t&&t!==c.id?t:'Untitled context · '+ellipsis(c?.id); }
  function sessionName(s,c) { const t=String(s?.title||'').trim();return (t&&t!==s.id?t:(c.sessions.length===1?nameOf(c):'Session '+ellipsis(s.id))); }
  function listSources(s){return [...new Set((s?.sources||[]).filter(k=>Object.hasOwn(sources,k)))];}
  function sourceLabel(s,forSearch=false){
    const available=listSources(s);
    const label=available.filter(k=>forSearch||k!=='hook'||!available.includes('native'))
      .map(k=>sources[k]).join(' / ')||'No events';
    if(s.role==='main')return label+' · Main session';
    return s.role==='subagent'?label+' · Subagent':label;
  }
  function key(sel){return JSON.stringify([sel?.context,sel?.session,sel?.source,sel?.edition]);}
  function featured(sel){return C.featured&&sel&&sel.context===C.featured.context&&sel.session===C.featured.session&&sel.source==='native';}
  function sourceChoice(s){const available=listSources(s);return ['native','claude','claude-recall','recorded','hook'].find(x=>available.includes(x))||available[0];}
  function normalized(params) {
    const context=params.get('context'),sid=params.get('session');
    if(!context&&!sid&&!params.has('source')&&!params.has('edition')){
      if(!C.defaultSelection?.context)return null;
      return normalized(new URLSearchParams(Object.entries(C.defaultSelection).filter(([,v])=>typeof v==='string')));
    }
    const c=C.contexts.get(context);if(!c)throw Error('This context is missing from the session list.');
    if(!sid){if(params.has('source')||params.has('edition'))throw Error('Select a session before choosing a source.');return {context:c.id};}
    const s=c.sessions.find(e=>e.id===sid);if(!s)throw Error('This session does not belong to the selected context.');
    if(!listSources(s).length)return {context,session:sid};
    const source=params.get('source')||sourceChoice(s);
    if(!listSources(s).includes(source))throw Error('This source is unavailable for the selected session.');
    const sel={context,session:sid,source};
    const edition=params.get('edition')||(featured(sel)?'snapshot':'latest');
    if(edition!=='latest'&&!(edition==='snapshot'&&featured(sel)))throw Error('This version is unavailable for the selected source.');
    sel.edition=edition;return sel;
  }
  function params(sel=C.selection) {
    const p=new URLSearchParams();
    for(const k of ['context','session','source','edition'])if(sel?.[k])p.set(k,sel[k]);
    return p;
  }
  function readParams() {
    const p=params();if(C.model?.viewVersion)p.set('view',C.model.viewVersion);return p;
  }
  function drawer(open) {
    const pane=$('explorer'), wasOpen=!pane.hidden;
    document.body.classList.toggle('drawer-open',open);
    $('drawer-toggle').setAttribute('aria-expanded',String(open));
    $('drawer-backdrop').hidden=!open;
    $('top').inert=open;
    document.querySelector('.topbar').inert=open;
    pane.hidden=!open;
    if(open){
      if(!wasOpen&&!C.search&&C.provider==='all')locate();
      $('library-search').focus({preventScroll:true});
    }else if(wasOpen)$('drawer-toggle').focus({preventScroll:true});
  }
  function trapDrawer(event) {
    const pane=$('explorer');
    const controls=[...pane.querySelectorAll('button:not(:disabled), input, [href], [tabindex="0"]')]
      .filter(el=>el.getClientRects().length);
    if(!controls.length)return;
    const first=controls[0],last=controls.at(-1);
    if(!pane.contains(document.activeElement) || document.activeElement===(event.shiftKey?first:last)){
      event.preventDefault();
      (event.shiftKey?last:first).focus();
    }
  }
  function navigate(sel,hash='',replace=false) {
    drawer(false);
    const u=new URL(location.href);
    u.search=params(sel);
    u.hash=hash;
    if(replace)history.replaceState(null,'',u);
    else history.pushState(null,'',u);
    window.scrollTo(0,0);
    route();
  }
  function selectSession(c,s,source,edition) {
    // A directory item may have multiple sources and a curated edition.
    // Reopening the selected item should keep the reader's current version.
    if(!source && C.loadedKey && C.selection?.context===c.id && C.selection.session===s.id){
      drawer(false);
      return;
    }
    source=source||sourceChoice(s);
    const sel={context:c.id,session:s.id,source,edition};
    if(source && !edition)sel.edition=featured(sel)?'snapshot':'latest';
    if(key(sel)===key(C.selection) && C.loadedKey){drawer(false);return;}
    navigate(sel);
  }
  function provider(c) {
    const keys=c.sessions.flatMap(listSources);
    if(keys.includes('claude')||keys.includes('claude-recall'))return 'claude';
    if(keys.includes('native')||keys.includes('hook'))return 'codex';
    return '';
  }
  function toggle(set, id) {
    if(set.has(id))set.delete(id);
    else set.add(id);
  }
  function resetTree() {
    C.limit=36;
    C.collapsed.clear();
    C.collapsedFamilies.clear();
    $('explorer-scroll').scrollTop=0;
    buildTree();
  }
  function locate() {
    if($('explorer').hidden)return;
    const current=$('context-tree').querySelector('.context-line.active');
    if(!current)return;
    const scroller=$('explorer-scroll'),box=scroller.getBoundingClientRect(),item=current.getBoundingClientRect();
    if(item.top<box.top || item.bottom>box.bottom-36)scroller.scrollTop+=item.top-box.top-12;
  }
  function expandSelection(c) {
    if(!c)return;
    C.expanded.add(c.id);
    if(c.sessions.some(s=>s.role==='subagent'&&s.id===C.selection?.session))C.families.add(c.id);
    const seen=new Set([c.id]);
    while(c.parentContext&&C.contexts.has(c.parentContext)&&!seen.has(c.parentContext)){
      seen.add(c.parentContext);C.expanded.add(c.parentContext);C.families.add(c.parentContext);c=C.contexts.get(c.parentContext);
    }
  }
  function buildTree() {
    const q=C.search.trim().toLocaleLowerCase(),matches=new Set(),ancestors=new Set();
    const matchesQuery=values=>values.some(v=>v.toLocaleLowerCase().includes(q));
    const filtering=q||C.provider!=='all';
    if(filtering)for(const c of C.contexts.values()){
      if(C.provider!=='all' && provider(c)!==C.provider)continue;
      const names=[c.id,nameOf(c),c.name||'',...c.sessions.flatMap(s=>[s.id,s.title||'',sourceLabel(s,true)])];
      if(q && !matchesQuery(names))continue;
      matches.add(c.id);
      const seen=new Set([c.id]);
      let p=c.parentContext;
      while(p&&C.contexts.has(p)&&!seen.has(p)){
        ancestors.add(p);seen.add(p);p=C.contexts.get(p).parentContext;
      }
    }
    for(const b of $('provider-filter').children)b.setAttribute('aria-pressed',String(b.dataset.provider===C.provider));
    $('locate').hidden=!C.selection;
    const tree=$('context-tree');
    tree.replaceChildren();
    const visible=c=>!filtering||matches.has(c.id)||ancestors.has(c.id);
    const roots=C.roots.filter(visible);
    const rootCount=C.roots.length<C.contexts.size?' · '+fmt(C.roots.length)+' top-level':'';
    $('explorer-summary').textContent=filtering ? counted(matches.size,'matching context') : counted(C.contexts.size,'context')+rootCount;
    function disclosure(cls,c,expanded,collapsed,auto,text){
      const open=auto?!collapsed.has(c.id):expanded.has(c.id);
      const b=button(cls,(open?'▾':'▸')+(text?' '+text:''),()=>{
        toggle(auto?collapsed:expanded,c.id);
        buildTree();
        const selector='.'+cls+'[data-context="'+CSS.escape(c.id)+'"]';
        tree.querySelector(selector)?.focus({preventScroll:true});
      });
      b.dataset.context=c.id;
      b.setAttribute('aria-expanded',String(open));
      b.setAttribute('aria-label',(open?'Collapse ':'Expand ')+(text||nameOf(c)));
      return b;
    }
    function entry(c,path){
      if(path.has(c.id))return document.createDocumentFragment();
      const wrap=make('div','context-entry'),line=make('div','context-line');
      const caret=disclosure('context-caret',c,C.expanded,C.collapsed,Boolean(q));
      const label=button('context-select','',()=>{
        C.expanded.add(c.id);
        const main=c.sessions.find(s=>s.role==='main'&&listSources(s).length);
        if(main||c.sessions.length===1)selectSession(c,main||c.sessions[0]);else navigate({context:c.id});
      });
      label.title=nameOf(c);label.append(make('span','tr-title',nameOf(c)));
      const children=C.children.get(c.id)||[];
      const threads=c.sessions.filter(s=>s.role!=='subagent');
      const workers=c.sessions.filter(s=>s.role==='subagent');
      const details=[providers[provider(c)], shortDate(c.activityAt)];
      if(threads.length!==1)details.push(counted(threads.length,'session'));
      if(children.length+workers.length)details.push(counted(children.length+workers.length,'subagent'));
      const meta=make('small','tr-meta',details.filter(Boolean).join(' · '));
      meta.title=children.length+workers.length?'Last activity including subagents':'Last activity';
      label.append(meta);
      if(C.selection?.context===c.id)line.classList.add('active');
      line.append(caret,label);wrap.append(line);
      if(caret.getAttribute('aria-expanded')==='false')return wrap;
      const body=make('div','tree-body');
      if(!c.sessions.length)body.append(make('p','tree-empty','No sessions yet'));
      function renderSession(s){
        const b=button('session-select','',()=>selectSession(c,s));
        b.title=sessionName(s,c)+' · '+s.id;
        if(C.selection?.context===c.id&&C.selection.session===s.id){b.classList.add('selected');b.setAttribute('aria-current','true');}
        const stamp=shortDate(s.updatedAt),name=sessionName(s,c);
        const caption=c.sessions.length===1&&name===nameOf(c)?['Session',stamp].filter(Boolean).join(' · '):name;
        b.append(make('span','',caption),make('small','',sourceLabel(s)));
        body.append(b);
      }
      threads.forEach(renderSession);
      // Both native child contexts and Claude subagent sessions are opt-in.
      const found=q?workers.filter(s=>matchesQuery([s.id,s.title||'',sourceLabel(s,true)])):[];
      const auto=Boolean(q)&&(ancestors.has(c.id)||Boolean(found.length));
      const sessions=auto?found:workers;
      const shown=auto?children.filter(visible):children;
      const count=shown.length+sessions.length;
      if(count){
        const family=disclosure('children-toggle',c,C.families,C.collapsedFamilies,auto,'Subagents ('+count+')');
        body.append(family);
        if(family.getAttribute('aria-expanded')==='true'){
          sessions.forEach(renderSession);
          for(const child of shown)body.append(entry(child,new Set([...path,c.id])));
        }
      }
      wrap.append(body);return wrap;
    }
    const prioritized=roots.slice(0,C.limit);
    if(C.selection){
      let selected=C.contexts.get(C.selection.context);const seen=new Set();
      while(selected&&C.contexts.has(selected.parentContext)&&!seen.has(selected.id)){seen.add(selected.id);selected=C.contexts.get(selected.parentContext);}
      if(selected&&visible(selected)&&!prioritized.includes(selected))prioritized.push(selected);
    }
    for(const c of prioritized)tree.append(entry(c,new Set()));
    if(!roots.length)tree.append(make('p','tree-empty',filtering?'No matching contexts or sessions.':'No contexts yet.'));
    if(roots.length>C.limit)tree.append(button('tree-more','Show more contexts',()=>{C.limit+=36;buildTree();}));
  }
  function loadCatalog(data){
    const label=$('archive-name');
    label.hidden=!data.archiveName;
    label.textContent=data.archiveName?'Archive: '+data.archiveName:'';
    label.title=label.textContent;
    C.defaultSelection=data.defaultSelection||null;C.featured=data.featured||null;C.contexts=new Map();C.children=new Map();
    for(const val of data.contexts||[])C.contexts.set(val.id,{...val,activityAt:val.updatedAt,sessions:Array.isArray(val.sessions)?val.sessions:[]});
    C.roots=[];
    for(const c of C.contexts.values()){if(c.parentContext&&C.contexts.has(c.parentContext)){
      if(!C.children.has(c.parentContext))C.children.set(c.parentContext,[]);C.children.get(c.parentContext).push(c);
    }else C.roots.push(c);}
    const order=[...C.roots];
    for(let i=0;i<order.length;i++)for(const child of C.children.get(order[i].id)||[])order.push(child);
    const time=c=>Date.parse(c.activityAt)||0;
    for(let i=order.length-1;i>=0;i--){
      const child=order[i],parent=C.contexts.get(child.parentContext);
      if(parent&&time(child)>time(parent))parent.activityAt=child.activityAt;
    }
    const recent=(a,b)=>time(b)-time(a)||a.id.localeCompare(b.id);
    C.roots.sort(recent);for(const children of C.children.values())children.sort(recent);
    if(!C.contexts.has(C.defaultSelection?.context)&&C.roots.length)C.defaultSelection={context:C.roots[0].id};
  }
  function hideRecords() {
    ++C.eventsRequest;
    C.eventController?.abort();
    C.eventsKey='';
    C.focusList=false;
    if($('event-records').open)$('event-records').close();
    $('record-rows').replaceChildren();
    pagination(0);
  }
  function clearPanel() {
    clearTimeout(C.reviewTimer);
    $('review-panel').hidden=true;
    if($('review-confirm').open)$('review-confirm').close();
    hooks.cancelEvidence();
    hideRecords();
    $('page').hidden=true;$('context-overview').hidden=true;$('status').hidden=true;
    $('review-available').replaceChildren();
    C.model=null;
  }
  function setupReview(model) {
    const info=model.reviewAction;
    if(!info)return;
    const panel=$('review-panel'),action=$('review-action'),dialog=$('review-confirm');
    const query=params().toString(),signal=C.modelController.signal;
    const tasks=model.taskReview,language=info.language;
    const labels={
      unreviewed:[model.semantic?'No AI task review yet':'No AI review yet','Group related requests into tasks.'],
      incomplete:['Partial AI review','Task summaries saved. Stage selection is pending.'],
      current:['AI reviewed',counted(tasks?.eventCount||0,'event')+' covered'],
      outdated:['AI reviewed',counted(tasks?.newEventCount||0,'new event')+' to review'],
      language_changed:['Review language changed','Regenerate summaries in '+language+'.'],
      invalid:['Review out of date','The saved evidence has changed. Inspect it before running ctx review --refresh.']
    };
    const verb=tasks?'Update review':'Generate AI review';
    let watching=false;
    function display(state,label,detail){
      panel.dataset.state=state;
      if($('review-label').textContent!==label)$('review-label').textContent=label;
      if($('review-detail').textContent!==detail)$('review-detail').textContent=detail;
      action.textContent=verb;
      action.hidden=state==='running'||info.state==='invalid';
      action.disabled=state==='running';
      panel.hidden=false;
    }
    function prompt(){
      $('review-question').textContent=verb+'?';
      $('review-target').textContent=model.sessionTitle||model.story.title;
      $('review-plan').textContent=(info.state==='language_changed'?'Regenerate the full review in '+language+'.':
        tasks?'Check for new events and finish pending work in '+language+'. Reuse verified summaries where possible.':
        'Group requests by goal and summarize tasks, stages and subagent work in '+language+'.')+
        ' The original events stay in your archive.';
      $('review-start').textContent=verb;
      dialog.showModal();
    }
    async function completed(result){
      history.replaceState(null,'',viewURL({},'#tasks'));
      await route(true);
      if(C.model?.taskReview&&params().toString()===query){
        const mode=result?.mode;
        if(mode==='reused')notice('Review is up to date. No model calls needed.');
        else if(mode==='incremental')notice('Review updated · '+counted(result.increment.added_events,'new event'));
        else notice('Review ready · '+counted(C.model.taskReview.tasks.length,'task'));
      }
    }
    async function check(start=false){
      try{
        const res=await fetch((start?'/api/review?':'/api/review/status?')+query,{
          cache:'no-store',signal,...(start?{method:'POST',headers:{'X-Contexts-Review':'confirm'}}:{})
        });
        if(!res.ok)throw Error();
        const job=await res.json();
        if(signal.aborted)return;
        action.onclick=prompt;
        if(job.status==='running'){
          watching=true;
          display('running','AI review in progress',job.message);
          C.reviewTimer=setTimeout(()=>check(),1500);
        }else if(job.status==='succeeded'&&watching){
          if($('event-records').open||$('evidence').open){
            display('current','AI review ready','');
            action.textContent='View tasks';
            action.onclick=()=>completed(job.result);
          }else completed(job.result);
        }else if(job.status==='failed'&&info.state!=='invalid'){
          display('failed','Review failed',job.message);
        }else{
          display(info.state,...labels[info.state]);
        }
      }catch{
        if(signal.aborted)return;
        display('failed','Status unavailable','Check again before starting another review.');
        action.textContent='Check status';
        action.onclick=()=>check();
      }
    }
    $('review-cancel').onclick=$('review-close').onclick=()=>dialog.close();
    $('review-start').onclick=()=>{
      if(!dialog.open||signal.aborted)return;
      dialog.close();
      watching=true;
      display('running','Starting AI review…','');
      check(true);
    };
    check();
  }
  function status(message,retry) {
    const n=$('status');n.replaceChildren(document.createTextNode(message));
    if(retry)n.append(button('retry','Retry',retry));n.hidden=false;
  }
  function appendId(container,kind,value) {
    const label=kind+' ID',action='Copy '+kind.toLowerCase()+' ID';
    const code=make('code',kind.toLowerCase()+'-id');
    // Keep the distinguishing suffix visible when the header is narrow.
    code.append(make('span','',value.slice(0,-6)),value.slice(-6));
    code.title=value;
    const copy=button('copy-id','',async()=>{
      try{
        await navigator.clipboard.writeText(value);
        notice(label+' copied');
      }catch{window.prompt(action,value);}
    });
    copy.title=action;
    copy.setAttribute('aria-label',action);
    copy.append(hooks.icon('copy'));
    container.append(make('span','',label),code,copy);
  }
  function dataSources(c,s,sel) {
    const menu=make('details','data-sources');
    const toggle=make('summary','quiet-btn');
    toggle.append(hooks.icon('layers'),'Data sources',hooks.icon('chevron'));
    const panel=make('div','source-options');
    for(const [source,description] of [
      ['native','Session history recorded by Codex'],
      ['hook','Events captured by the plugin']
    ]){
      const choice=button('source-option','',()=>{
        menu.open=false;
        if(sel.source!==source)selectSession(c,s,source);
        // The header is rebuilt synchronously when the recording changes.
        $('library-location').querySelector('.data-sources summary')?.focus({preventScroll:true});
      });
      choice.setAttribute('aria-pressed',String(sel.source===source));
      choice.setAttribute('aria-label',sources[source]);
      choice.append(make('strong','',sources[source]),make('small','',description));
      if(sel.source===source)choice.append(hooks.icon('check'));
      panel.append(choice);
    }
    menu.append(toggle,panel);
    return menu;
  }
  function locationBar(c,s,sel) {
    const area=$('library-location');area.replaceChildren();area.hidden=false;
    const ids=$('location-top');
    ids.replaceChildren();
    if(s)appendId(ids,'Session',s.id);
    appendId(ids,'Context',c.id);
    if(!sel.source)return;
    function chooser(id,label,choices,current,action){
      const field=make('select');
      field.id=id;
      field.setAttribute('aria-label',label);
      field.title=label;
      for(const [value,text] of choices)field.add(new Option(text,value));
      field.value=current;
      field.onchange=()=>action(field.value);
      area.append(field);
    }
    const available=listSources(s);
    if(available.includes('native')&&available.includes('hook')){
      area.append(dataSources(c,s,sel));
    }else if(available.length>1){
      chooser('source-choice','Source',available.map(k=>[k,sources[k]]),sel.source,k=>selectSession(c,s,k));
    }
    if(featured(sel)){
      chooser('edition-choice','Version',[['snapshot','Snapshot'],['latest','Latest']],sel.edition,
        k=>selectSession(c,s,sel.source,k));
    }
    if(sel.edition==='latest'){
      const refresh=button('quiet-btn','',()=>route(true));
      refresh.id='refresh-session';
      refresh.title='Refresh session';
      refresh.setAttribute('aria-label',refresh.title);
      refresh.innerHTML='<svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M21 11a9 9 0 1 0-2.4 7.1M21 4v7h-7"/></svg>';
      area.append(refresh);
    }
  }
  function showGroup(c) {
    const panel=$('context-overview');panel.replaceChildren(make('h1','',nameOf(c)));
    panel.append(make('p','',c.sessions.length?'Choose a session in this context.':'This context has no sessions yet.'));
    for(const s of c.sessions)panel.append(button('context-session-link',sessionName(s,c)+' · '+sourceLabel(s),()=>selectSession(c,s)));
    panel.hidden=false;
  }
  function showEmptySession(c,s) {
    const panel=$('context-overview');
    panel.replaceChildren(make('h1','',sessionName(s,c)),make('p','','No events are available for this session yet.'));
    panel.hidden=false;
  }
  function latestReviewLink() {
    const latest={...C.selection,edition:'latest'};
    const link=make('a','review-link','Latest summary');
    link.title='Open the latest summary and any matching semantic review';
    link.href='?'+params(latest)+'#semantic';
    link.append(make('span','',' →'));
    link.addEventListener('click',event=>{
      if(event.metaKey||event.ctrlKey||event.shiftKey||event.altKey)return;
      event.preventDefault();
      navigate(latest,'semantic');
    });
    return link;
  }
  function routeView() {
    const records=$('event-records'), evidence=$('evidence');
    const closing=records.open||evidence.open;
    const hash=location.hash, query=new URLSearchParams(location.search);
    const original=hash.startsWith('#event/');
    const inspector=hash==='#events'||(original&&history.state?.tab==='#events')
      ||(!hash&&['agent','phase','kind','page'].some(k=>query.has(k)));
    if(!original&&evidence.open)hooks.openEvidence();
    if(inspector){
      readScope();
      if(!records.open)records.showModal();
      if(C.eventsKey!==eventsKey())loadEvents();
    }else if(records.open)hideRecords();
    if(original){
      hooks.openEvidence();
      return;
    }
    // Keep the reader's position after a dialog closes, including the
    // enclosing phase, expanded event groups and in-memory filters.
    if(inspector||closing)return;
    if(/^#semantic(?:\/|$)/.test(hash)&&!C.model.semantic){
      if(C.selection.edition==='snapshot'&&C.model.semanticAvailable){
        navigate({...C.selection,edition:'latest'},hash,true);
        return;
      }
      notice('No matching semantic review for this version. Showing the activity summary.');
    }
    hooks.routeTimeline();
  }
  function recordAuthor(id, agent) {
    if (id===C.model.root) return C.model.ownershipUncertain?'Archived events':'Main agent';
    return agent?.name||ellipsis(id);
  }
  function setupEvents() {
    const phases=C.model.story?.phases||[],agents=C.model.agents||[];
    $('record-phase').closest('label').hidden=!phases.length;
    $('record-agent').closest('label').hidden=agents.length<2;
    $('record-phase').replaceChildren(new Option('All phases',''),...phases.map((p,i)=>new Option((i+1)+' · '+p.title,p.start)));
    $('record-kind').replaceChildren(new Option('All',''),...Object.entries(types).map(([k,v])=>new Option(v,k)));
    $('record-agent').replaceChildren(new Option('All agents',''),...agents.map(a=>new Option(recordAuthor(a.id,a),a.id)));
  }
  // The URL describes what to show. Only API calls carry the temporary view token.
  function viewURL(scope,hash=location.hash) {
    const u=new URL(location.href);
    u.search=params();
    for(const k of ['phase','agent','kind'])if(scope[k])u.searchParams.set(k,scope[k]);
    if(scope.offset)u.searchParams.set('page',String(1+scope.offset/C.pageSize));
    u.hash=hash;
    return u;
  }
  // The inspector owns one history entry. Filter and page changes update
  // that entry, so Back (or Escape) returns directly to the timeline.
  function openRecords({phase='',agent='',kind=''}={}) {
    if(!C.model)return;
    const url=viewURL({phase,agent,kind},'#events');
    history.pushState({records:true},'',url);
    routeView();
  }
  function closeRecords() {
    if(history.state?.records){
      history.back();
      return;
    }
    // A copied link may be the first page in this browser tab.
    history.replaceState(null,'',viewURL({},'#timeline'));
    hideRecords();
  }
  function changeView(changes) {
    const scope={phase:C.phase,agent:C.agent,kind:C.kind,offset:C.offset,...changes};
    history.replaceState(history.state,'',viewURL(scope,'#events'));
    routeView();
  }
  function readScope() {
    const p=new URLSearchParams(location.search);
    let invalid=false;
    for(const k of ['phase','agent','kind']){
      const select=$('record-'+k),value=p.get(k)||'';
      select.value=value;
      C[k]=select.value;
      if(value!==C[k]){
        select.value='';
        invalid=true;
      }
    }
    const page=Number(p.get('page'));
    C.offset=!invalid&&Number.isInteger(page)&&page>0&&page<1e8?(page-1)*C.pageSize:0;
    $('clear-filters').disabled=!(C.phase||C.agent||C.kind);
    const url=viewURL(C,location.hash||'#events');
    if(location.href!==url.href)history.replaceState(history.state,'',url);
    if(invalid)notice('Some filters are unavailable in this version and have been cleared.');
  }
  function eventsKey(){return JSON.stringify([C.phase,C.agent,C.kind,C.offset]);}
  function pagination(total) {
    const last=Math.ceil(total/C.pageSize),page=1+C.offset/C.pageSize;
    for(const id of ['record-pages','record-bottom']){
      const bar=$(id);
      bar.replaceChildren();
      if(last<2)continue;
      const go=n=>{
        const target=Math.max(1,Math.min(last,n));
        if(target===page)return;
        C.focusList=true;
        changeView({offset:(target-1)*C.pageSize});
      };
      const prev=button('pager','Previous',()=>go(page-1));
      const next=button('pager','Next',()=>go(page+1));
      prev.disabled=page===1;
      next.disabled=page===last;
      if(id==='record-pages'){
        const form=make('form'),input=make('input');
        input.type='number';input.min=1;input.max=last;input.value=page;input.inputMode='numeric';
        input.setAttribute('aria-label','Go to page');
        form.onsubmit=e=>{e.preventDefault();go(Number(input.value)||page);};
        form.append(input,make('span','',' of '+last),make('button','pager','Go'));
        bar.append(prev,form,next);
      }else bar.append(prev,make('span','',page+' of '+last),next);
    }
  }
  async function loadEvents() {
    if(!C.selection?.session||!C.model)return;
    const guard=++C.eventsRequest;
    C.eventController?.abort();
    C.eventController=new AbortController();
    C.eventsKey=eventsKey();
    const qs=readParams();
    qs.set('offset',String(C.offset));
    qs.set('limit',String(C.pageSize));
    qs.set('clamp','1');
    for(const k of ['phase','kind','agent'])if(C[k])qs.set(k,C[k]);
    const list=$('record-rows');
    $('event-records').scrollTop=0;
    list.scrollTop=0;
    list.replaceChildren(make('p','empty','Loading events…'));
    pagination(0);
    $('records-count').textContent='';
    try{
      const resp=await fetch('/api/events?'+qs,{cache:'no-store',signal:C.eventController.signal});
      if(resp.status===409&&guard===C.eventsRequest){
        list.replaceChildren(make('p','empty','This view expired or the original record changed. Refresh the session. If the problem persists, check the archive.'),button('retry','Refresh session',()=>route(true)));return;
      }
      if(!resp.ok)throw Error(String(resp.status));
      const data=await resp.json();
      if(guard!==C.eventsRequest||C.eventsKey!==eventsKey())return;
      if(data.offset!==C.offset){
        C.offset=data.offset;
        C.eventsKey=eventsKey();
        history.replaceState(history.state,'',viewURL(C));
      }
      const items=data.items||[],total=Number(data.total)||0;
      list.replaceChildren();
      const range=items.length ? fmt(C.offset+1)+'–'+fmt(C.offset+items.length)+' of ' : '';
      $('records-count').textContent=range+counted(total,'event')+' · Newest first';
      pagination(total);
      const agents=new Map((C.model.agents||[]).map(a=>[a.id,a]));
      for(const e of items){
        const session=e.session||C.model.root,kind=Object.hasOwn(types,e.kind)?e.kind:'other';
        const row=button('event-row','',()=>hooks.showEvent(session,e.seq));
        const time=make('time','event-time',shortDate(e.at,exactStamp)),tag=make('span','event-kind');
        time.dateTime=e.at;
        time.title=e.at;
        tag.append(make('i',kind),document.createTextNode(types[kind]));
        const body=make('span','event-preview'),head=make('span','event-head');
        head.append(make('strong','',e.label||e.type||types[kind]));
        if(agents.size>1)head.append(make('span','event-author',recordAuthor(session,agents.get(session))));
        body.append(head);
        if(e.preview)body.append(make('small','',e.preview));
        row.append(time,tag,body,make('span','event-seq','#'+e.seq));list.append(row);
      }
      if(!items.length)list.append(make('p','empty','No events match these filters.'));
      if(C.focusList && $('event-records').open){
        C.focusList=false;
        list.querySelector('.event-row')?.focus({preventScroll:true});
      }
    }catch(e){if(guard!==C.eventsRequest||e.name==='AbortError')return;list.replaceChildren(make('p','empty','Could not load this page of events.'),button('retry','Retry',loadEvents));}
  }
  async function route(force=false) {
    if(!C.active)return;
    let sel;try{sel=normalized(new URL(location.href).searchParams);}catch(e){
      C.modelController?.abort();C.request++;C.pendingKey='';C.loadedKey='';C.selection=null;clearPanel();$('location-top').replaceChildren();$('library-location').hidden=true;buildTree();status(e.message);return;
    }
    const k=key(sel);
    if(sel&&!new URLSearchParams(location.search).has('context')){
      const url=new URL(location.href);
      params(sel).forEach((v,k)=>url.searchParams.set(k,v));
      history.replaceState(history.state,'',url);
    }
    if(!force&&C.pendingKey===k)return;
    if(!force&&C.loadedKey===k&&C.model){routeView();return;}
    const n=++C.request;C.modelController?.abort();C.modelController=new AbortController();
    C.pendingKey=k;C.loadedKey='';C.selection=sel;clearPanel();
    if(!sel){C.pendingKey='';buildTree();$('location-top').replaceChildren();$('library-location').hidden=true;status('No sessions yet. Import your Codex or Claude Code history into this archive, then select Refresh.');return;}
    const c=C.contexts.get(sel.context);expandSelection(c);buildTree();locate();
    const s=c.sessions.find(r=>r.id===sel.session);locationBar(c,s,sel);
    if(!s){C.pendingKey='';showGroup(c);return;}
    if(!sel.source){C.pendingKey='';showEmptySession(c,s);return;}
    status('Loading the selected session…');const qs=params(sel);if(force)qs.set('refresh','1');
    try{
      const res=await fetch('/api/session?'+qs,{cache:'no-store',signal:C.modelController.signal});
      if(!res.ok)throw Error(String(res.status));const data=await res.json();if(n!==C.request)return;
      if(data.selection&&['context','session','source','edition'].some(f=>data.selection[f]&&data.selection[f]!==sel[f]))throw Error('The response does not match the selected session.');
      C.loadedKey=k;C.pendingKey='';
      const featuredStory=data.featuredTimeline===true || data.story?.mode==='curated';
      const story={...data.story,
        title:featuredStory?(data.story?.title||sessionName(s,c)):sessionName(s,c),
        subtitle:data.story?.subtitle&&data.story.subtitle!==data.root?data.story.subtitle:'',
        phases:data.story?.phases||[]
      };
      C.model={...data,story,source:sel.source};
      setupEvents();
      if(sel.edition==='snapshot'&&data.semanticAvailable)$('review-available').append(latestReviewLink());
      hooks.draw(C.model);
      setupReview(C.model);
      routeView();
    }catch(e){if(n!==C.request||e.name==='AbortError')return;C.pendingKey='';C.loadedKey='';C.model=null;status('Could not load the selected session.',()=>route(true));}
  }
  async function refreshCatalog() {
    const n=++C.directoryRequest;
    try{const res=await fetch('/api/library?refresh=1',{cache:'no-store'});if(!res.ok)throw Error();
      const data=await res.json();if(n!==C.directoryRequest)return;loadCatalog(data);route(true);
    }catch{if(n===C.directoryRequest)$('explorer-summary').textContent='Refresh failed. Showing the previous session list.';}
  }
  let noticeTimer;
  function notice(text) {
    const bar=$('notice');
    bar.hidden=false;
    bar.textContent=text;
    clearTimeout(noticeTimer);
    noticeTimer=setTimeout(()=>{bar.hidden=true;},3000);
  }
  const copied=new WeakSet();
  async function copyURL(b) {
    const href=location.href;
    try{
      await navigator.clipboard.writeText(href);
      if(copied.has(b))return;
      const contents=[...b.childNodes];
      copied.add(b);
      b.textContent='Copied';
      setTimeout(()=>{b.replaceChildren(...contents);copied.delete(b);},1500);
    }catch{window.prompt('Copy local session link',href);}
  }
  function setupDirectory() {
    if(!/Mac|iPhone|iPad/.test(navigator.platform)){
      for(const key of document.querySelectorAll('#drawer-toggle kbd, .search-box kbd'))key.textContent='Ctrl K';
    }
    $('drawer-toggle').onclick=()=>drawer(true);
    $('drawer-close').onclick=$('drawer-backdrop').onclick=()=>drawer(false);
    $('explorer').setAttribute('role','dialog');
    $('explorer').setAttribute('aria-modal','true');
    function dismissSources(event){
      const menu=document.querySelector('.data-sources[open]');
      if(menu&&!menu.contains(event.target))menu.open=false;
    }
    document.addEventListener('click',dismissSources);
    document.addEventListener('focusin',dismissSources);
    window.addEventListener('keydown',e=>{
      if($('evidence').open||$('event-records').open||$('review-confirm').open)return;
      if(e.key==='Escape'){
        const menu=document.querySelector('.data-sources[open]');
        if(menu){
          e.preventDefault();
          menu.open=false;
          menu.querySelector('summary').focus();
          return;
        }
      }
      if(e.key==='Tab'&&!$('explorer').hidden)trapDrawer(e);
      if(e.key==='Escape'&&!$('explorer').hidden){
        e.preventDefault();
        drawer(false);
        return;
      }
      if((e.ctrlKey||e.metaKey)&&e.key.toLowerCase()==='k'){
        e.preventDefault();
        drawer(true);
        $('library-search').select();
      }
    });
    for(const [k,label] of Object.entries(providers)){
      const b=button('picker',label,()=>{C.provider=k;resetTree();});
      b.dataset.provider=k;
      $('provider-filter').append(b);
    }
    $('library-search').oninput=e=>{C.search=e.target.value;resetTree();};
    $('explorer-scroll').onscroll=e=>{$('recent').hidden=e.target.scrollTop<24;};
    $('recent').onclick=()=>{
      $('explorer-scroll').scrollTop=0;
      $('context-tree').querySelector('.context-select')?.focus({preventScroll:true});
    };
    $('locate').onclick=()=>{
      C.provider='all';
      C.search=$('library-search').value='';
      expandSelection(C.contexts.get(C.selection?.context));
      resetTree();
      locate();
      $('context-tree').querySelector('.active .context-select')?.focus({preventScroll:true});
    };
    $('refresh-library').onclick=refreshCatalog;
    for(const b of document.querySelectorAll('.copy-link')){
      b.hidden=false;
      b.onclick=()=>copyURL(b);
    }
  }
  async function init(operations) {
    hooks=operations;
    const res=await fetch('/api/library',{cache:'no-store'});
    if(res.status===404)return false;
    if(!res.ok)throw Error('The session list is unavailable.');const data=await res.json();
    C.active=true;document.body.classList.add('library');$('explorer').hidden=true;
    document.querySelector('.library-header').hidden=false;$('drawer-toggle').hidden=false;
    setupDirectory();
    const records=$('event-records');
    $('close-records').onclick=closeRecords;
    records.addEventListener('cancel',event=>{
      event.preventDefault();
      closeRecords();
    });
    records.addEventListener('click',event=>{
      if(event.target!==records)return;
      const box=records.getBoundingClientRect();
      if(event.clientX<box.left||event.clientX>box.right||event.clientY<box.top||event.clientY>box.bottom)closeRecords();
    });
    for(const k of ['phase','kind','agent']){
      $('record-'+k).onchange=e=>changeView({[k]:e.target.value,offset:0});
    }
    $('clear-filters').onclick=()=>changeView({phase:'',kind:'',agent:'',offset:0});
    loadCatalog(data);await route();return true;
  }
  return {init,route,get active(){return C.active;},get loaded(){return Boolean(C.model);},
    openRecords,
    evidenceQuery(){return C.selection?.session?'?'+readParams().toString():'';},
    refresh(){return route(true);},
    exitHash(){return $('event-records').open?'#events':location.hash.startsWith('#event/')?'#timeline':location.hash||'#timeline';}};
})();

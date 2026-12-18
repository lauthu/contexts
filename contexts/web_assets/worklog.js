'use strict';

// Derive work logs from the same visible, versioned rows as the main timeline.
// A message send or a tool result does not imply that the worker replied.
window.ContextsWorkLog = function({state, node, button, icon, timeNode, counted, duration, showEvent}) {
  const isAssignment=e=>!!(e.taskName||e.taskText||e.transfer==='assign');
  const isFollowUp=e=>/followup_task$/.test(e.preview||'');
  const isReply=e=>e.kind==='assistant' && e.type!=='assistant.delta' &&
    (!e.phase||e.phase==='final_answer') && !!e.message;
  const issue=e=>Number.isInteger(e.exitCode)&&e.exitCode!==0 || ['failed','aborted','interrupted','cancelled'].includes(e.status);
  const statuses={aborted:'Aborted',interrupted:'Interrupted',cancelled:'Canceled',failed:'Failed',completed:'Completed'};

  function destination(e){
    const id=e.peerId||e.intendedPeerId;
    const worker=id?state.byID.get(id):state.byName.get(e.taskName);
    if(!worker||worker.id===state.root||worker.id===e.session)return null;
    if(!id&&worker.parent&&worker.parent!==e.session)return null;
    return worker;
  }

  function link(rows){
    const active=new Map();
    function begin(worker){
      const run={worker,tasks:[],steps:[]};
      active.set(worker.id,run);
      return run;
    }
    for(const e of rows){
      let own=active.get(e.session);
      if(e.type==='turn.started' && e.session!==state.root){
        if(!own||own.start||own.reply)own=begin(state.byID.get(e.session));
        own.start=e;
      }
      if(own){
        if(e.type==='turn.completed'){
          own.end=e;
          active.delete(e.session);
        }else if(isReply(e)){
          own.reply=e;
          e.run=own;
          e.assignment=own.tasks[0];
          for(const task of own.tasks)task.reply=e;
        }
        if(e.command||e.transfer==='send'||e.type==='turn.started'||e.type==='turn.completed'||
           e.kind==='assistant'&&e.type!=='assistant.delta'||e.kind==='user'||
           e.kind==='tool'&&(e.type==='item.started'||issue(e))||e.kind==='other'&&e.message){
          own.steps.push(e);
        }
        if(own.reply&&!own.start)active.delete(e.session);
      }
      if(isAssignment(e)){
        if(e.unsentSeq)continue;
        const worker=destination(e);
        if(!worker)continue;
        let run=active.get(worker.id);
        // Repeated follow-ups in a single open turn share its response.
        if(!run||run.reply||!run.start||!isFollowUp(e))run=begin(worker);
        run.tasks.push(e);
        run.steps.push(e);
        e.run=run;
      }else if(e.transfer==='send'&&e.peerId!==e.session){
        active.get(e.peerId||e.intendedPeerId)?.steps.push(e);
      }
    }
  }

  function outcome(run){
    if(!run)return 'No matching worker in this view';
    const status=statuses[run.end?.status];
    if(run.reply)return status&&status!=='Completed'?status:'';
    if(!run.start&&!run.end&&run.steps.length===run.tasks.length)return 'No worker activity recorded';
    return (status?status+' · ':'')+'No final reply recorded';
  }

  function stepType(e){
    if(e.command)return 'commands';
    if(e.transfer==='send')return 'messages';
    if(e.kind==='assistant'||e.kind==='user')return 'conversation';
    return 'events';
  }

  function stepText(e,run){
    const actor=state.byID.get(e.session).name;
    if(run.tasks.includes(e))return (isFollowUp(e)?'Follow-up':'Assignment')+' from '+actor;
    if(e.transfer==='send')return e.session===run.worker.id?
      'To '+(state.byID.get(e.peerId)?.name||'unknown recipient'):'From '+actor;
    if(e.command)return e.fileAction||e.commandLabel||e.preview||'Command';
    if(e.type==='turn.started')return 'Turn started';
    if(e.type==='turn.completed')return 'Turn ended';
    if(e.message)return e.message;
    return e.preview||e.label||e.type;
  }
  function stepRow(e,run){
    const seq=e.unsentSeq||e.seq;
    const row=button('work-step','',()=>showEvent(e.session,seq));
    row.dataset.session=e.session;
    row.dataset.seq=seq;
    row.dataset.kind=stepType(e);
    row.classList.toggle('issue',issue(e)||!!e.unsentSeq);
    const label=e.command?'Command':e.transfer==='send'?'Message':
      isReply(e)?'Reply':e.kind==='assistant'?'Update':e.kind==='user'?'Input':
      run.tasks.includes(e)?'Task':e.kind==='tool'?'Tool':'Session';
    const status=e.unsentSeq?'Unsent':Number.isInteger(e.exitCode)?'Exit '+e.exitCode:statuses[e.status]||'';
    row.append(timeNode(e),node('span','step-type',label),node('span','step-text',stepText(e,run)),
      node('span','step-status',status),node('span','log-number','#'+seq));
    row.title=state.byID.get(e.session).name+' #'+seq+' · Open original record';
    return row;
  }

  // Only the file filter requests names. The versioned endpoint returns no
  // path, script, command output or other arguments.
  async function targetName(row,e){
    const params=new URLSearchParams(window.ContextsLibrary.evidenceQuery());
    params.set('field','target');
    try{
      const response=await fetch('/api/evidence/'+encodeURIComponent(e.session)+'/'+e.seq+'?'+params);
      if(!response.ok)return;
      const {target}=await response.json();
      if(target&&row.isConnected)row.querySelector('.step-text').textContent=target+' · '+e.fileAction;
    }catch{
      // Keep the action label if the immutable view has expired.
    }
  }

  function contents(run,steps,counts,hash){
    const body=node('div','work-body'),filters=node('div','work-filters');
    const list=node('div','work-steps');
    const hint=[];
    if(run.tasks.length>1)hint.push(counted(run.tasks.length,'assignment')+' in one turn.');
    if(run.tasks.some(e=>!e.taskText))hint.push('Assignment text unavailable for '+run.tasks.filter(e=>!e.taskText).map(e=>'#'+e.seq).join(', ')+'.');
    if(counts.messages){
      const outgoing=steps.filter(e=>e.transfer==='send'&&!e.unsentSeq&&e.session===run.worker.id).length;
      const unsent=steps.filter(e=>e.transfer==='send'&&e.unsentSeq).length;
      const directions=[(counts.messages-outgoing-unsent)+' in',outgoing+' out'];
      if(unsent)directions.push(unsent+' unsent');
      hint.push('Message calls show direction only ('+directions.join(', ')+').');
    }
    if(hint.length)body.append(node('p','work-hint',hint.join(' ')));
    body.append(filters,list);
    const labels={all:'All',commands:'Commands',writes:'File writes',messages:'Messages',conversation:'Updates & replies',issues:'Command issues'};
    for(const [filter,label] of Object.entries(labels)){
      if(!counts[filter])continue;
      const control=button('work-filter',label+' '+counts[filter],()=>select(filter));
      control.dataset.workFilter=filter;
      filters.append(control);
    }
    function select(filter){
      if(location.hash.startsWith(hash+'/')||location.hash===hash)
        history.replaceState(history.state,'',hash+(filter==='all'?'':'/'+filter));
      for(const b of filters.children)b.setAttribute('aria-pressed',String(b.dataset.workFilter===filter));
      const items=filter==='all'?steps:steps.filter(e=>filter==='issues'?e.command&&issue(e):
        filter==='writes'?e.fileAction:stepType(e)===filter);
      list.replaceChildren();
      let offset=0;
      function more(){
        const end=Math.min(items.length,offset+30);
        for(;offset<end;offset++){
          const e=items[offset],row=stepRow(e,run);
          list.append(row);
          if(filter==='writes')targetName(row,e);
        }
        if(offset<items.length){
          const next=button('text-action work-more','Show more ('+(items.length-offset)+' remaining)',()=>{
            next.remove();more();
          });
          list.append(next);
        }
      }
      more();
    }
    const selected=location.hash.slice(hash.length+1);
    select(Object.hasOwn(labels,selected)&&counts[selected]?selected:'all');
    return body;
  }

  function append(card,event){
    if(event.unsentSeq){
      card.append(button('text-action work-outcome','Assignment not sent · #'+event.unsentSeq,
        ()=>showEvent(event.session,event.unsentSeq)));
      return;
    }
    const run=event.run;
    const result=outcome(run);
    if(result)card.append(node('div','work-outcome',result));
    if(!run)return;
    // The shell wrapper, output and command completion may describe one
    // operation. Count only completed commands and retain their source links.
    const hasCommands=run.steps.some(e=>e.command);
    const steps=run.steps.filter(e=>!(hasCommands&&e.type==='item.started'&&
      /^(?:functions\.)?(?:exec|exec_command|write_stdin)(?: · |$)/.test(e.preview)&&!issue(e)));
    const counts={all:steps.length,commands:0,writes:0,messages:0,conversation:0,events:0,issues:0};
    for(const step of steps){
      counts[stepType(step)]++;
      if(step.fileAction)counts.writes++;
      if(step.command&&issue(step))counts.issues++;
    }
    if(!steps.length||steps.length===run.tasks.length)return;
    const box=node('details','work-log'),toggle=node('summary','work-toggle');
    const finish=run.end||run.reply;
    const metrics=[];
    if(finish)metrics.push(duration(finish.ms-steps[0].ms));
    if(counts.commands)metrics.push(counted(counts.commands,'command'));
    if(counts.messages)metrics.push(counted(counts.messages,'message call'));
    if(!counts.commands&&!counts.messages)metrics.push(counted(steps.length,'event'));
    toggle.append(icon('chevron'),node('strong','','Work log'),node('span','work-counts',metrics.join(' · ')));
    if(counts.issues)toggle.append(node('span','work-warn',counted(counts.issues,'command issue')));
    box.append(toggle);
    box.ontoggle=()=>{
      if(!box.isConnected)return;
      const hash='#work/'+encodeURIComponent(event.session)+'/'+event.seq;
      const current=location.hash===hash||location.hash.startsWith(hash+'/');
      if(box.open){
        if(!current&&!location.hash.startsWith('#event/'))history.replaceState(history.state,'',hash);
        if(box.childElementCount===1)box.append(contents(run,steps,counts,hash));
      }else if(current)history.replaceState(history.state,'',location.pathname+location.search);
    };
    card.append(box);
  }
  return {link,append,isAssignment,destination};
};

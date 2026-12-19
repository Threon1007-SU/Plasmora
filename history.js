function formatVersionTime(value){
 const date=new Date(value);
 return Number.isNaN(date.getTime())?String(value||'—'):date.toLocaleString('zh-CN',{year:'numeric',month:'2-digit',day:'2-digit',hour:'2-digit',minute:'2-digit',second:'2-digit',hour12:false});
}

function invalidateVersionPreviews(id){
 for(const key of Object.keys(state.versionPreviews))if(key.startsWith(`${id}:`))delete state.versionPreviews[key];
}

function resetHistoryState(){
 state.versionPreviews={};state.historyItems=[];state.historyPlasmid=null;state.historyVersion=null;
 delete state.historyReturn;
}

function renderVersionEntries(items,selected,compareIds=[]){
 const cmpSet=new Set(compareIds||[]);
 return items.map(version=>`<div class="history-card-wrap"><label class="history-compare-check" title="勾选两个版本进行比较"><input type="checkbox" data-compare-version="${version.id}" ${cmpSet.has(version.id)?'checked':''} aria-label="选择 ${esc(version.name)} 用于比较"/></label><button type="button" class="history-card ${version.id===selected?'selected':''}" data-version-id="${version.id}"><time>${esc(formatVersionTime(version.time))}</time><strong>${esc(version.name)}</strong><span>${version.latest?'最新版本 · ':''}${version.original?'导入原件':'日副本'} · ${(version.size/1024).toFixed(1)} KB</span></button></div>`).join('');
}

function drawHistoryList(){
 $('#history-title').textContent=state.plasmids.find(p=>p.id===state.historyPlasmid)?.name||'文件副本';
 $('#history-count').textContent=`${state.historyItems.length} 个`;
 const validIds=new Set(state.historyItems.map(v=>v.id));
 state.historyCompareIds=(state.historyCompareIds||[]).filter(id=>validIds.has(id));
 $('#history-list').innerHTML=renderVersionEntries(state.historyItems,state.historyVersion,state.historyCompareIds);
 const cmpBtn=$('#history-compare-selected');
 if(cmpBtn)cmpBtn.classList.toggle('hidden',state.historyCompareIds.length!==2);
 $('#history-list').querySelectorAll('[data-compare-version]').forEach(cb=>{
  cb.onchange=()=>{
   const vid=Number(cb.dataset.compareVersion);
   if(cb.checked){
    if(state.historyCompareIds.length>=2){
     cb.checked=false;
     toast('一次最多选择两个版本比较');
     return;
    }
    state.historyCompareIds.push(vid);
   }else{
    state.historyCompareIds=state.historyCompareIds.filter(x=>x!==vid);
   }
   if(cmpBtn)cmpBtn.classList.toggle('hidden',state.historyCompareIds.length!==2);
  };
 });
 $('#history-list').querySelectorAll('[data-version-id]').forEach(button=>{
  const versionId=Number(button.dataset.versionId);
  button.onclick=()=>{
   state.historyVersion=versionId;state.activeFeature=null;state.featureQuery='';state.primerQuery='';
   state.highlightRange=null;
   drawHistoryList();renderDetail();
  };
  button.oncontextmenu=event=>{
   event.preventDefault();event.stopPropagation();
   const plasmidId=state.historyPlasmid;
   button.onclick();
   openVersionActions(plasmidId,versionId,event);
  };
 });
}

function openVersionActions(plasmidId,versionId,event){
 openContextMenu(event,[['snapgene','在 SnapGene 中打开'],['delete','删除副本','danger']],async action=>{
  if(action==='delete'){openDeleteVersion(plasmidId,versionId);return}
  if(action!=='snapgene')return;
  if(!window.pywebview?.api?.open_in_snapgene){toast('请在桌面程序中打开 SnapGene');return}
  try{
   const result=await window.pywebview.api.open_in_snapgene(plasmidId,versionId);
   if(result.error)throw new Error(result.error);
   toast(result.method==='association'?'已用 .dna 关联程序打开所选副本':'已在 SnapGene 中打开所选副本');
  }catch(error){toast(error.message)}
 });
}

function openDeleteVersion(plasmidId,versionId){
 const version=state.historyItems.find(v=>v.id===versionId);
 if(!version)return;
 if(state.historyItems.length<=1){toast('每条质粒至少保留一个版本；删除整个质粒请在总仓库操作');return}
 openActionDialog('确认删除副本',`“${version.name}”（${formatVersionTime(version.time)}）将移入回收站。${version.latest?'删除后会切换到最近保留的版本。':''}`,
  '<div class="dialog-buttons"><button class="button" id="cancel-version-delete">取消</button><button class="button danger-button" id="confirm-version-delete">移入回收站</button></div>','SECOND CONFIRMATION');
 $('#cancel-version-delete').onclick=closeActionDialog;
 $('#confirm-version-delete').onclick=async()=>{
  const button=$('#confirm-version-delete');button.disabled=true;
  try{
   await api(`/api/plasmids/${plasmidId}/versions/${versionId}`,{method:'DELETE'});
   invalidateVersionPreviews(plasmidId);delete state.previews[plasmidId];
   await loadPlasmids();renderList();
   if(state.view==='history'&&state.historyPlasmid===plasmidId)await refreshHistory();
   closeActionDialog();toast('副本已移入回收站');
  }catch(error){toast(error.message)}finally{button.disabled=false}
 };
}

async function openHistory(id,versionId=null){
 closeContextMenu();
 try{
  const result=await api(`/api/plasmids/${id}/versions`);
  invalidateVersionPreviews(id);
  if(state.view!=='history')state.historyReturn={view:state.view,groupFilter:state.groupFilter,selected:state.selected};
  state.historyPlasmid=id;state.historyItems=result.versions;
  state.historyVersion=result.versions.some(v=>v.id===versionId)?versionId:(result.versions.find(v=>v.latest)||result.versions[0])?.id??null;
  state.view='history';state.activeFeature=null;state.featureQuery='';state.primerQuery='';
  $('#detail-panel').replaceChildren();drawHistoryList();render();
 }catch(error){toast(error.message)}
}

async function loadVersionPreview(id,versionId){
 const key=`${id}:${versionId}`;
 const request=state.versionPreviews[key]||{loading:true};state.versionPreviews[key]=request;
 let preview;
 try{preview=await api(`/api/plasmids/${id}/versions/${versionId}/preview`)}
 catch(error){preview={error:error.message}}
 // Notifications and restores can invalidate a request while it is in flight.
 // A late response must not repopulate the cache or replace a newer preview.
 if(state.versionPreviews[key]!==request)return;
 state.versionPreviews[key]=preview;
 if(state.view==='history'&&state.historyPlasmid===id&&state.historyVersion===versionId)renderDetail();
}

async function refreshHistory(){
 const id=state.historyPlasmid,result=await api(`/api/plasmids/${id}/versions`);
 if(state.view!=='history'||state.historyPlasmid!==id)return;
 state.historyItems=result.versions;
 invalidateVersionPreviews(id);
 if(!result.versions.some(v=>v.id===state.historyVersion))state.historyVersion=(result.versions.find(v=>v.latest)||result.versions[0])?.id??null;
 drawHistoryList();renderDetail();
}

function attachVersionSubmenu(id){
 const menu=$('#context-menu'),button=menu.querySelector('[data-action="history"]');
 if(!button)return;
 const branch=document.createElement('div');branch.className='context-branch';button.replaceWith(branch);branch.append(button);
 button.setAttribute('aria-haspopup','menu');button.setAttribute('aria-expanded','false');
 button.insertAdjacentHTML('beforeend','<span class="context-chevron" aria-hidden="true">›</span>');
 let submenu=null,request=0;
 async function show(){
  if(submenu)return;
  const ticket=++request;submenu=document.createElement('div');submenu.className='context-submenu';submenu.setAttribute('role','menu');
  submenu.innerHTML='<div class="history-menu-caption">正在读取副本…</div>';branch.append(submenu);button.setAttribute('aria-expanded','true');place();
  try{
   const result=await api(`/api/plasmids/${id}/versions`);
   if(ticket!==request||!button.isConnected||!submenu)return;
   submenu.innerHTML='<div class="history-menu-caption">最近五条 · 时间，文件名</div>'+result.versions.slice(0,5).map(v=>`<button type="button" class="history-menu-item" role="menuitem" data-version-id="${v.id}"><time>${esc(formatVersionTime(v.time))}</time><span>${esc(v.name)}</span></button>`).join('')+'<div class="history-menu-caption">单击“查看该文件所有副本”进入完整列表</div>';
   submenu.querySelectorAll('[data-version-id]').forEach(item=>item.onclick=e=>{e.stopPropagation();openHistory(id,Number(item.dataset.versionId))});place();
  }catch(error){if(submenu)submenu.textContent=error.message}
 }
 function place(){
  if(!submenu)return;
  const rect=button.getBoundingClientRect();submenu.style.left='0px';submenu.style.top='0px';
  const size=submenu.getBoundingClientRect(),gap=8;
  const right=rect.right+size.width+gap<=window.innerWidth;
  submenu.style.left=`${Math.max(gap,right?rect.right-2:rect.left-size.width+2)}px`;
  submenu.style.top=`${Math.max(gap,Math.min(rect.top,window.innerHeight-size.height-gap))}px`;
 }
 branch.onpointerenter=show;button.onfocus=show;
 branch.onpointerleave=()=>{request++;submenu?.remove();submenu=null;button.setAttribute('aria-expanded','false')};
 button.onkeydown=async e=>{if(e.key==='ArrowRight'){e.preventDefault();await show();submenu?.querySelector('button')?.focus()}};
}

$('#history-back').onclick=()=>{
 const previous=state.historyReturn||{view:'library',groupFilter:null,selected:state.historyPlasmid};
 Object.assign(state,previous);state.historyCompareIds=[];$('#history-detail-panel').replaceChildren();render();
};
$('#history-compare-selected')?.addEventListener('click',()=>{
 if((state.historyCompareIds||[]).length!==2||typeof openCompareWithTargets!=='function')return;
 // Order older as reference, newer as query
 const items=state.historyItems;
 const [a,b]=state.historyCompareIds.map(vid=>items.find(v=>v.id===vid)).filter(Boolean);
 if(!a||!b)return;
 const [refV,qryV]=String(a.time||'').localeCompare(String(b.time||''))<=0?[a,b]:[b,a];
 openCompareWithTargets(
  {kind:'version',plasmidId:state.historyPlasmid,versionId:refV.id},
  {kind:'version',plasmidId:state.historyPlasmid,versionId:qryV.id}
 );
});
$('#history-compare-cross')?.addEventListener('click',()=>{
 if(typeof openCompareWithTargets!=='function')return;
 openCompareWithTargets(
  {kind:'version',plasmidId:state.historyPlasmid,versionId:state.historyVersion},
  null
 );
});
$('#daily-versions').onchange=async e=>{
 const checkbox=e.target,requested=checkbox.checked;checkbox.disabled=true;
 $('#daily-versions-status').textContent=requested?'正在保护现有原件，请稍候…':'正在保存设置…';
 try{
  const result=window.pywebview?.api?.set_daily_versions?await window.pywebview.api.set_daily_versions(requested):await api('/api/settings/daily_versions',{method:'POST',body:JSON.stringify({enabled:requested})});
  if(result.error)throw new Error(result.error);
  if(result.cancelled){checkbox.checked=state.dailyVersions;return}
  state.dailyVersions=result.enabled;checkbox.checked=result.enabled;
  toast(result.enabled?'已启用按日副本，原件已受保护':'已关闭按日副本，历史版本仍保留');
 }catch(error){checkbox.checked=state.dailyVersions;toast(error.message)}
 finally{checkbox.disabled=false;$('#daily-versions-status').textContent='启用时先保护现有原件；备份和目录迁移会包含历史副本。'}
};

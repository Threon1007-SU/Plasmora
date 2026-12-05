'use strict';
const $ = id => document.getElementById(id);
const esc = value => String(value ?? '').replace(/[&<>"']/g, ch => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[ch]));
let state = {groups:[]}, selected = 'all', busy = false, toastTimer;
let groupFilterSignature = null;
const number = value => value == null ? '—' : (Math.abs(value) > 0 && Math.abs(value) < .0001 ? value.toExponential(3) : new Intl.NumberFormat('en-US',{maximumFractionDigits:4}).format(value));
const products = () => state.groups.flatMap(g => g.products);
const productName = p => p.display_name || p.pair_id;
const visibleGroups = () => state.groups.filter(g => selected === 'all' || selected === g.id);
const included = p => p.included && !p.selection_required;
const blocked = p => p.calculation_blocked || p.role_confirmation_required || p.selection_required;
const ready = g => g.products.length > 0 && g.summary?.dna_volume_ul != null;
function renderGroupTabs(){
  const signature=JSON.stringify(state.groups.map(g=>[g.id,g.name]));
  if(signature!==groupFilterSignature){
    $('group-filter').innerHTML='<option value="all">全部质粒</option>'+state.groups.map(g=>'<option value="'+esc(g.id)+'">'+esc(g.name)+'</option>').join('');
    groupFilterSignature=signature;
  }
  $('group-filter').value=selected;
}
function toast(text) { $('toast').textContent=text; $('toast').hidden=false; clearTimeout(toastTimer); toastTimer=setTimeout(()=>$('toast').hidden=true,4500); }
async function api(endpoint, body={}) {
  const response=await fetch('/api/recombination/'+endpoint,{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(body)});
  if (!response.ok) { const data=await response.json(); throw new Error(data.error || '操作失败'); }
  return endpoint==='export' ? response.blob() : response.json();
}
function render() {
  if(selected!=='all'&&!state.groups.some(g=>g.id===selected))selected='all';
  const all=products(), count=state.groups.filter(ready).length;
  $('group-count').textContent=state.groups.length;
  $('pending-count').textContent=all.filter(p=>included(p)&&p.concentration==null).length;
  $('complete-count').textContent=count;
  renderGroupTabs();
  const totalWarnings=state.groups.reduce((sum,g)=>sum+g.warnings.length,0);
  $('warning-count').textContent=totalWarnings;
  $('edit').disabled=busy||!visibleGroups().some(g=>g.products.some(included));
  $('pairing').disabled=busy||!visibleGroups().some(g=>g.primers?.length);
  $('clear').disabled=busy||!state.groups.length;
  $('import').disabled=busy;
  $('export').disabled=busy||!state.groups.length || count!==state.groups.length;
  $('empty').hidden=state.groups.length>0;
  $('table-wrap').hidden=!state.groups.length;
  $('products-body').innerHTML=visibleGroups().map(renderGroup).join('');
  $('status').textContent=state.groups.length ? (count===state.groups.length?'全部完成，可以导出配方':'完成全部组后可导出配方') : '添加质粒后开始计算';
}
function groupNeedsReview(g){return g.needs_pairing||!g.products.some(included)||g.products.filter(included).some(blocked);}
function renderGroup(g){
  const s=g.summary,done=ready(g),review=groupNeedsReview(g),active=g.products.filter(included);
  const shown=g.products.filter(p=>included(p)||$('show-excluded').checked),hidden=g.products.length-shown.length;
  const status=done?'已完成':review?'待核对配对 / 载体':'待填写浓度';
  const rows=shown.map(p=>'<tr class="'+(!included(p)?'unselected-product':'')+'"><td><button class="pair-link" data-pair="'+esc(p.pairing_id)+'" data-source="'+esc(g.id)+'">'+esc(productName(p))+' · '+esc(p.template_name)+'</button><span class="role '+(p.role==='载体'?'vector':'')+'">'+esc(p.role)+(p.cross_file?' · 跨文件':'')+(!included(p)?' · 未选用':blocked(p)?' · 待核对':'')+'</span></td><td class="number" data-label="长度 bp">'+number(p.length_bp)+'</td><td data-label="浓度 ng/μL">'+(!included(p)?'—':'<button class="concentration-link number" data-concentration-group="'+esc(g.id)+'" data-concentration-pair="'+esc(p.pairing_id)+'" aria-label="'+esc(g.name+' / '+productName(p)+' 浓度')+'">'+(p.concentration==null?'填写':number(p.concentration))+'</button>')+'</td><td class="number volume" data-label="加入体积 μL">'+number(p.volume_ul)+'</td></tr>').join('');
  return '<section class="calculation-group"><div class="group-heading"><div class="group-title"><h2>'+esc(g.name)+'</h2><p class="group-state">'+active.length+' 个已选产物 · '+status+'</p></div><div class="group-actions">'+(g.primers?.length?'<button class="'+(review?'button':'text-button')+'" data-pairing-group="'+esc(g.id)+'">'+(review?'核对配对':'配对 / 版本')+'</button>':'')+'<button class="text-button" data-file-group="'+esc(g.id)+'">文件详情</button><button type="button" class="button compact"'+(busy?' disabled':'')+' data-remove-group="'+esc(g.id)+'" aria-label="'+esc('删除此组体系：'+g.name)+'">删除此组体系</button></div></div>'+
    (rows?'<div class="table-scroll"><table class="products-table"><thead><tr><th scope="col">PCR 产物</th><th scope="col">长度 bp</th><th scope="col">浓度 ng/μL</th><th scope="col">加入体积 μL</th></tr></thead><tbody>'+rows+'</tbody></table></div>':'<p class="group-notice">'+(g.products.length?'请在「核对配对」中选择本次使用的产物。':'未识别到完整产物，请查看文件详情或核对配对。')+'</p>')+
    (hidden?'<p class="group-notice">另有 '+hidden+' 个未选用的候选产物</p>':'')+
    '<div class="recipe"><span>DNA 合计<strong class="number">'+number(s?.dna_volume_ul)+' μL</strong></span><span>2× 重组酶<strong class="number">'+number(s?.enzyme_2x_volume_ul)+' μL</strong></span><span class="recipe-total">总体积<strong class="number">'+number(s?.final_volume_ul)+' μL</strong></span>'+(!done?'<span class="recipe-state">'+status+'</span>':'')+'</div></section>';
}
function acceptLibraryBatch(result) {
  document.querySelectorAll('dialog[open]').forEach(dialog=>dialog.close());
  state=result; selected='all'; render();
  const imported=result.imported || [];
  const needs=state.groups.find(g=>imported.includes(g.id)&&g.needs_pairing);
  const valid=state.groups.filter(g=>imported.includes(g.id)&&g.products.some(included));
  if(needs)openPairings(needs.id);
  else if(valid.length)openConcentrations(valid);
  else showWarnings();
}
window.acceptLibraryBatch=acceptLibraryBatch;
function chooseLibrary() {
  if(document.querySelector('dialog[open]')){toast('请先关闭当前窗口，再添加质粒');return;}
  window.parent.openRecombinationPicker();
}

function openConcentrations(groups=visibleGroups(),pairId=null) {
  groups=groups.filter(g=>g.products.some(included));
  if(!groups.length)return;
  $('concentration-error').textContent=''; $('batch-value').value='';
  $('concentration-fields').innerHTML=groups.map(g=>'<h3 class="concentration-group">'+esc(g.name)+'</h3>'+g.products.filter(included).map((p,index)=>{
    const id='conc-'+g.id+'-'+index;
    return '<div class="concentration-row"><label for="'+id+'">'+esc(productName(p))+'<span>'+esc(p.template_name)+'</span></label><span class="number">'+number(p.length_bp)+' bp</span><span class="row-role">'+esc(p.role)+'</span><input id="'+id+'" type="number" step="any" min="0" required inputmode="decimal" placeholder="ng/μL" value="'+(p.concentration??'')+'" data-group="'+g.id+'" data-pair="'+esc(p.pairing_id)+'" aria-label="'+esc(g.name+' / '+productName(p)+' 浓度 ng/μL')+'"></div>';
  }).join('')).join('');
  $('concentration-dialog').showModal();
  const fields=Array.from($('concentration-fields').querySelectorAll('input'));
  (fields.find(input=>input.dataset.pair===pairId)||fields[0])?.focus();
}
function showInfo(title,text) { $('info-title').textContent=title; $('info-content').textContent=text; if(!$('info-dialog').open)$('info-dialog').showModal(); }
function showWarnings() {
  const messages=state.groups.flatMap(g=>g.warnings);
  showInfo('提示与文件管理',messages.length ? messages.join('\n\n') : '当前没有导入提示。');
  for(const g of state.groups) {
    if(g.primers?.length){
      const edit=document.createElement('button');edit.className='button compact';edit.textContent='处理配对：'+g.name;
      edit.onclick=()=>{$('info-dialog').close();openPairings(g.id);};$('info-content').append(document.createElement('br'),edit);
    }
    const b=document.createElement('button'); b.className='button compact';b.textContent='删除此组体系：'+g.name;
    b.addEventListener('click',()=>removeGroup(g.id));
    $('info-content').append(document.createElement('br'),b);
  }
}
async function removeGroup(groupId){
  const group=state.groups.find(g=>g.id===groupId);
  if(busy||!group)return;
  busy=true;render();
  try{
    state=await api('remove',{group:groupId});
    $('info-dialog').close();
    toast('已删除“'+group.name+'”的重组体系');
  }catch(error){toast(error.message);}finally{busy=false;render();}
}
function showFile(groupId){
  const g=state.groups.find(g=>g.id===groupId);if(!g)return;
  const s=g.source||{};
  showInfo('文件详情',[
    '质粒：'+g.name,'仓库编号：'+(s.plasmid_id??'—'),'读取副本：'+(s.version_name||'—'),
    '读取时间：'+(s.captured_at||'—'),'SHA-256：'+(s.sha256||'—'),'',...g.warnings
  ].join('\n'));
}
function showProduct(group,pair) {
  const g=state.groups.find(g=>g.id===group),p=g?.products.find(p=>p.pairing_id===pair);if(!p)return;
  showInfo('PCR 产物详情',[
    '组别：'+g.name,'引物对：'+productName(p),'正向引物：'+p.forward_primer,'反向引物：'+p.reverse_primer,'PCR 模板：'+p.template_name,
    '退火温度（名称）：'+(p.annealing_c==null?'旧命名未提供':number(p.annealing_c)+' °C'),'粗略长度（名称）：'+(p.rough_length_bp==null?'旧命名未提供':number(p.rough_length_bp)+' bp'),
    '实际扩增长度：'+number(p.length_bp)+' bp','类型：'+p.role,
    '目标质量：'+(!included(p)||blocked(p)?'待核对':number(p.target_mass_ng)+' ng'),
    '','长度依据：按文件中的结合位置、线性 / 环状拓扑与完整引物序列计算；名称里的粗略长度不参与质量计算。',p.note
  ].join('\n'));
  if(included(p)&&p.role_confirmation_required&&p.length_bp===Math.max(...g.products.filter(included).map(p=>p.length_bp))) {
    const b=document.createElement('button');b.className='button primary';b.textContent='将此并列最长片段确认为载体';
    b.onclick=async()=>{try{state=await api('vector',{group,pair});render();$('info-dialog').close();toast('已确认载体');}catch(e){toast(e.message);}};
    $('info-content').append(document.createElement('br'),b);
  }
}

let pairingDrafts=new Map(), pairingGroup=null, pairingSaving=false, concentrationSaving=false;
const pairingFile=()=>state.groups.find(g=>g.id===pairingGroup);
const pairingDraft=()=>pairingDrafts.get(pairingGroup);
function newPairingDraft(g){return {rows:g.pairings.map(p=>({...p})),ignored:new Set(g.ignored),revision:g.revision,dirty:false};}
function openPairings(groupId=null){
  const groups=state.groups.filter(g=>g.primers?.length);if(!groups.length){toast('当前没有可配对的引物');return;}
  pairingDrafts=new Map(groups.map(g=>[g.id,newPairingDraft(g)]));
  pairingGroup=groups.some(g=>g.id===groupId)?groupId:(groups.find(g=>g.needs_pairing)||groups[0]).id;
  $('pairing-group').innerHTML=groups.map(g=>'<option value="'+g.id+'">'+esc(g.name)+(g.needs_pairing?' · 待处理':'')+'</option>').join('');
  $('pairing-group').value=pairingGroup;renderPairings();$('pairing-dialog').showModal();
  $('primer-inventory').open=false;
}
function primerOptionLabel(p){return '#'+(p.id+1)+' '+p.name+(p.origin?.external?' [来自 '+p.origin.file+']':'');}
function pairSources(row,g){
  const f=g.primers[row.forward],r=g.primers[row.reverse];
  if(!f?.origin?.external&&!r?.origin?.external)return '';
  return '跨文件：F 来源 '+(f?.origin?.file||g.name)+'；R 来源 '+(r?.origin?.file||g.name)+'；结合位置以当前文件为准';
}
function renderPairings(){
  const g=pairingFile(),d=pairingDraft();if(!g||!d)return;
  for(const option of $('pairing-group').options){const file=state.groups.find(g=>g.id===option.value);option.textContent=file.name+(file.needs_pairing?' · 待处理':'');}
  const used=new Set(d.rows.flatMap(p=>[p.forward,p.reverse]).filter(Number.isInteger));
  const unpaired=g.primers.filter(p=>!p.origin?.external&&!used.has(p.id)&&!d.ignored.has(p.id));
  const options=value=>'<option value="">请选择引物</option>'+g.primers.filter(p=>!d.ignored.has(p.id)).map(p=>'<option value="'+p.id+'"'+(p.id===value?' selected':'')+'>'+esc(primerOptionLabel(p))+'</option>').join('');
  $('pairing-status').textContent=d.rows.filter(p=>p.included===true).length+' 个产物已选用 · '+unpaired.length+' 条引物待配对 · '+g.primers.filter(p=>!p.origin?.external&&d.ignored.has(p.id)).length+' 条已忽略'+(d.dirty?' · 有未保存更改':'');
  $('primer-inventory-label').textContent=unpaired.length?'处理 '+unpaired.length+' 条未配对引物 / 忽略设置':'查看全部引物 / 忽略设置';
  const selects=(p,i)=>'<div class="pairing-selects"><label>正向引物 F<select data-field="forward" aria-label="第 '+(i+1)+' 对正向引物">'+options(p.forward)+'</select></label><span class="pair-arrow">↔</span><label>反向引物 R<select data-field="reverse" aria-label="第 '+(i+1)+' 对反向引物">'+options(p.reverse)+'</select></label></div>';
  $('pairing-rows').innerHTML=d.rows.length?d.rows.map((p,i)=>`
    <section class="pairing-row ${p.included==null?'pending-choice':''}" data-row="${i}">
      <div class="pairing-row-top"><label class="pair-check"><input type="checkbox" data-field="included"${p.included===true?' checked':''}>计入配方</label>
        <span>${p.mode==='auto'?'自动配对':'手动配对'} · ${p.included==null?'待选择版本':p.included?'已选用':'未选用'}${p.length_bp==null?'':' · '+number(p.length_bp)+' bp'}</span>
        <button type="button" class="text-button" data-remove="${i}" aria-label="移除第 ${i+1} 对">移除此对</button></div>
      ${p.mode==='auto'?'<div class="pair-names"><b>F</b><span>'+esc(g.primers[p.forward]?.name)+'</span><b>R</b><span>'+esc(g.primers[p.reverse]?.name)+'</span></div><details><summary>调整引物</summary>'+selects(p,i)+'</details>':selects(p,i)}
      ${p.mode==='manual'?`<label class="pairing-name">引物组名称<input type="text" data-field="name" value="${esc(p.name)}" placeholder="留空使用默认名称" autocomplete="off"></label>`:''}
      ${pairSources(p,g)?'<p class="cross-file-source">'+esc(pairSources(p,g))+'</p>':''}
      ${p.error?'<p class="pairing-row-error">'+esc(p.error)+(p.included===false?'（未选用，不影响配方）':'')+'</p>':''}
    </section>`).join(''):'<p class="pairing-empty">尚无配对。点击下方按钮，选择两条引物。</p>';
  $('primer-list').innerHTML=g.primers.map(p=>{
    const count=d.rows.filter(row=>row.forward===p.id||row.reverse===p.id).length, ignored=d.ignored.has(p.id);
    const status=count?'已参与 '+count+' 对':p.origin?.external?'本批次其他文件的可借用引物':ignored?'已忽略':p.naming?'未找到唯一匹配，待处理':'未识别命名，待处理';
    const binding=p.strands.length===0?'无有效结合位点':p.strands.map(s=>s===0?'＋链':'−链').join(' / ');
    return '<div class="primer-item '+(!count&&!ignored?'unpaired-primer':'')+'"><div><strong>'+esc(primerOptionLabel(p))+'</strong><span>'+p.sequence_length+' nt · '+esc(binding)+' · '+esc(status)+'</span></div><label><input type="checkbox" data-ignore="'+p.id+'"'+(ignored?' checked':'')+(count?' disabled':'')+'>忽略</label></div>';
  }).join('');
  $('pairing-next').disabled=!d.rows.some(p=>p.included===true);
  $('pairing-error').textContent='';
}
$('pairing-group').onchange=e=>{if(pairingDraft().dirty){e.target.value=pairingGroup;$('pairing-error').textContent='请先保存当前文件的更改，再切换文件。';return;}pairingGroup=e.target.value;renderPairings();};
$('pairing-rows').oninput=e=>{
  if(e.target.dataset.field!=='name')return;
  const d=pairingDraft(),row=e.target.closest('[data-row]');
  d.rows[Number(row.dataset.row)].name=e.target.value;
  if(!d.dirty)$('pairing-status').textContent+=' · 有未保存更改';
  d.dirty=true;
};
$('pairing-rows').onchange=e=>{
  const field=e.target.dataset.field,row=e.target.closest('[data-row]');if(!field||!row)return;
  const d=pairingDraft(),p=d.rows[Number(row.dataset.row)];
  if(field==='included')p.included=e.target.checked;
  else if(field==='forward'||field==='reverse'){p[field]=e.target.value===''?null:Number(e.target.value);p.mode='manual';p.error='';p.length_bp=null;p.template_name=null;}
  else return;
  d.dirty=true;renderPairings();
};
$('pairing-rows').onclick=e=>{const b=e.target.closest('[data-remove]');if(b){const d=pairingDraft();d.rows.splice(Number(b.dataset.remove),1);d.dirty=true;renderPairings();}};
$('add-pair').onclick=()=>{const d=pairingDraft();d.rows.push({forward:null,reverse:null,included:true,mode:'manual'});d.dirty=true;renderPairings();$('pairing-rows').lastElementChild?.querySelector('select')?.focus();};
for(const [id,value]of [['select-pairs',true],['deselect-pairs',false]])$(id).onclick=()=>{const d=pairingDraft();d.rows.forEach(p=>p.included=value);d.dirty=true;renderPairings();};
$('primer-list').onchange=e=>{if(e.target.dataset.ignore!=null){const d=pairingDraft(),id=Number(e.target.dataset.ignore);if(e.target.checked)d.ignored.add(id);else d.ignored.delete(id);d.dirty=true;renderPairings();}};
$('ignore-unpaired').onclick=()=>{const d=pairingDraft(),used=new Set(d.rows.flatMap(p=>[p.forward,p.reverse]));pairingFile().primers.filter(p=>!used.has(p.id)).forEach(p=>d.ignored.add(p.id));d.dirty=true;renderPairings();};
function lockPairingForm(value){pairingSaving=value;$('pairing-form').inert=value;$('save-pairings').disabled=value;}
$('reset-pairings').onclick=async()=>{if(pairingSaving)return;const group=pairingGroup;lockPairingForm(true);try{state=await api('reset-pairings',{group});pairingDrafts.set(group,newPairingDraft(state.groups.find(g=>g.id===group)));render();renderPairings();toast('当前文件已恢复自动配对');}catch(e){$('pairing-error').textContent=e.message;}finally{lockPairingForm(false);}};
async function savePairings(){
  if(pairingSaving)return false;const d=pairingDraft(),group=pairingGroup;
  if(d.rows.some(p=>!Number.isInteger(p.forward)||!Number.isInteger(p.reverse))){$('pairing-error').textContent='请为每一对选择两条引物，或移除未填写的行。';return false;}
  lockPairingForm(true);
  try{state=await api('pairings',{group,pairings:d.rows.map(p=>({forward:p.forward,reverse:p.reverse,included:p.included===true,mode:p.mode,name:p.name??''})),ignored:Array.from(d.ignored),revision:d.revision});pairingDrafts.set(group,newPairingDraft(state.groups.find(g=>g.id===group)));render();renderPairings();toast('当前文件的配对和版本选择已保存');return true;}
  catch(error){$('pairing-error').textContent=error.message;return false;}finally{lockPairingForm(false);}
}
$('pairing-form').onsubmit=async e=>{e.preventDefault();await savePairings();};
$('pairing-next').onclick=async()=>{
  if(!await savePairings())return;
  const g=pairingFile();
  if(groupNeedsReview(g)){$('pairing-error').textContent='仍有未处理的引物、无效配对或待确认的载体。请先核对；并列载体可关闭此窗口后点击产物确认。';return;}
  $('pairing-dialog').close();openConcentrations([g]);
};
$('import').onclick=chooseLibrary;
$('empty-import').onclick=chooseLibrary;
$('group-filter').onchange=e=>{selected=e.target.value;render();};
$('show-excluded').onchange=render;
$('products-body').onclick=e=>{
  if(busy)return;
  const button=e.target.closest('button');if(!button)return;const d=button.dataset;
  if(d.pair!=null)showProduct(d.source,d.pair);
  else if(d.pairingGroup!=null)openPairings(d.pairingGroup);
  else if(d.removeGroup!=null)removeGroup(d.removeGroup);
  else if(d.fileGroup!=null)showFile(d.fileGroup);
  else if(d.concentrationGroup!=null)openConcentrations(state.groups.filter(g=>g.id===d.concentrationGroup),d.concentrationPair);
};
$('edit').onclick=()=>openConcentrations();
$('pairing').onclick=()=>openPairings(selected==='all'?null:selected);
$('warnings').onclick=showWarnings;
$('clear').onclick=()=>{if(state.groups.length)$('confirm-dialog').showModal();};
$('confirm-clear').onclick=async()=>{try{state=await api('clear');selected='all';render();$('confirm-dialog').close();}catch(e){toast(e.message);}};
document.querySelectorAll('.close-dialog').forEach(b=>b.onclick=()=>b.closest('dialog').close());
$('pairing-dialog').addEventListener('cancel',e=>{if(pairingSaving)e.preventDefault();});
$('concentration-dialog').addEventListener('cancel',e=>{if(concentrationSaving)e.preventDefault();});
$('apply-all').onclick=()=>{const value=Number($('batch-value').value);if(!Number.isFinite(value)||value<=0){$('concentration-error').textContent='统一浓度必须为大于 0 的有效数字。';$('batch-value').focus();return;} $('concentration-fields').querySelectorAll('input').forEach(input=>{input.value=value;input.removeAttribute('aria-invalid');});$('concentration-error').textContent='';};
$('concentration-form').onsubmit=async event=>{
  event.preventDefault();if(concentrationSaving)return;const inputs=Array.from($('concentration-fields').querySelectorAll('input'));const entries=[];
  for(const input of inputs){const value=Number(input.value);input.removeAttribute('aria-invalid');if(!input.value.trim()||!Number.isFinite(value)||value<=0){$('concentration-error').textContent='请填写大于 0 的有效浓度。';input.setAttribute('aria-invalid','true');input.focus();return;}entries.push({group:input.dataset.group,pair:input.dataset.pair,value});}
  concentrationSaving=true;$('concentration-form').inert=true;
  try{state=await api('concentrations',{entries});render();$('concentration-dialog').close();toast('浓度已保存，重组配方已更新');}catch(error){$('concentration-error').textContent=error.message;}finally{concentrationSaving=false;$('concentration-form').inert=false;}
};
$('export').onclick=async()=>{
  const button=$('export');button.disabled=true;
  try{
    const desktop=window.parent.pywebview?.api;
    if(desktop?.export_recombination){
      const result=await desktop.export_recombination();
      if(result.error)throw new Error(result.error);
      if(!result.cancelled)toast('计算结果已保存');
    }else{
      const blob=await api('export'),url=URL.createObjectURL(blob),a=document.createElement('a');
      a.href=url;a.download='Plasmora-重组体系计算结果.csv';document.body.append(a);a.click();a.remove();
      setTimeout(()=>URL.revokeObjectURL(url),5000);toast('计算结果已导出');
    }
  }catch(error){toast(error.message);}finally{render();}
};
$('help').onclick=()=>showInfo('使用说明',[
 '1. 点击「添加质粒」，批量选择 Plasmora 中的质粒。也可从质粒列表、分组或搜索结果点击「重组计算」。每次最多添加 100 个。',
 '2. 先选择需要的版本组合，完成手动配对或明确忽略无关引物，然后填写每个 PCR 产物的实测浓度（ng/μL）。',
 '3. 点击表中浓度或「批量填写浓度」录入实测值，每组下方显示配方。完成全部组后点击「导出配方」，CSV 可用 Excel 打开。',
 '每组右上角的「删除此组体系」用于删除该组的计算记录。若其他组借用了它的引物，相关配对会重新检查。可在「文件详情」中查看文件来源、校验值和读取时间。',
 '',
 '新命名：05f6-JH97-68-922',
 '05：配对编号；f/r：正反向；6：约 600 bp；JH97：PCR 模板；68：退火温度；922：区分编号。',
 '旧命名：01-MI01-f-708 / 01-MI01-r-708，继续兼容。编号、模板名和日期必须相同，f 与 r 配对，保留前导零和模板名大小写。',
 '版本命名：02v1-LH446-r-1018。v1、v2 等只标记版本；日期 1018 表示 10 月 18 日。版本号不限制配对，一条基础 f 可配多条带版本的 r，反之亦然。只有 v2 时也会直接匹配。',
 '带 v 的版本组合可在本批次文件之间配对：抬头编号、模板名和日期必须相同，F/R 方向互补；版本号不限制配对。编号保留前导零，模板名区分大小写。至少一条引物带 v 才会跨文件匹配；其他格式仍按原规则在文件内匹配。每个 .dna 文件仍各算一组，版本选择与浓度各自保存。',
 '手动选择 F、R 后，可在「引物组名称」中填写自定义名称。该名称会显示在结果和 CSV 中。同一引物可用于多对。不参与本次计算的引物可标记为忽略。',
 '',
 '跨文件候选会标明来源文件；外部引物在当前文件中无法确认结合位置或存在多个同等可信位置时，不输出最终体积。实际长度以文件中的结合位置和完整引物为准。支持环状序列跨起点，计入引物 5′ 添加序列。已选用的最长片段定义为载体，其余为插入片段；如并列最长，请点击候选引物对并确认载体。未选用的产物不参与浓度录入、质量、体积汇总和配方导出。',
 '',
 '载体质量 = 长度 × 0.01 ng；插入质量 = 长度 × 0.03 ng。体积 = 质量 ÷ 浓度。',
 '不另加水或其他缓冲液时，2× 重组酶体积 = DNA 体积合计；最终体积 = 2 × DNA 体积合计。',
 '',
 '缺少引物、方向异常或同等可信的多个结合位置会阻止该组配方导出。导入提示中可移除问题组，修正后重新导入。',
 '每组使用添加时最新副本的文件快照。相同仓库质粒、相同内容再次添加会保留浓度；内容变化后作为新组加入，旧组保留供核对，可在导入提示中移除。文件名相同的不同仓库质粒分别计算。CSV 附有仓库编号、副本名、校验值和读取时间。',
 '界面体积最多显示 4 位小数，计算使用原始精度，CSV 保留 9 位有效数字。当前批次保存在运行内存中，请在关闭软件前导出。'
].join('\n\n'));
document.addEventListener('keydown',e=>{if(e.ctrlKey&&e.key.toLowerCase()==='o'&&!document.querySelector('dialog[open]')){e.preventDefault();chooseLibrary();}});
function applyParentTheme(){
  const styles=window.parent.getComputedStyle(window.parent.document.documentElement);
  for(const [name,source] of Object.entries({ink:'bg',text:'text',muted:'muted',subtle:'muted',gold:'accent','gold-light':'accent',line:'line',panel:'panel'})){
    document.documentElement.style.setProperty('--'+name,styles.getPropertyValue('--theme-'+source));
  }
  document.documentElement.dataset.theme=window.parent.document.documentElement.dataset.theme||'nocturne';
}
applyParentTheme();
new MutationObserver(applyParentTheme).observe(window.parent.document.documentElement,{attributes:true,attributeFilter:['data-theme']});
api('state').then(data=>{state=data;render();}).catch(error=>toast('本地计算服务连接失败：'+error.message));

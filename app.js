const themes=[
  {id:'nocturne',name:'夜航玻璃',note:'深夜蓝 · 香槟金',bg:'#0b1322',panel:'#132139',accent:'#e4b863',text:'#edf3fb',muted:'#92a2b8',swatches:['#0b1322','#7c9cc4','#e4b863']},
  {id:'ocean',name:'月光海湾',note:'海军蓝 · 冰川蓝',bg:'#091724',panel:'#102b3c',accent:'#72c6dc',text:'#edf8fb',muted:'#9bb9c3',swatches:['#091724','#368aa7','#72c6dc']},
  {id:'forest',name:'苔原森林',note:'松针绿 · 柔和鼠尾草',bg:'#101b1b',panel:'#1b302d',accent:'#91c3a2',text:'#eef7f0',muted:'#a2b7aa',swatches:['#101b1b','#477a64','#91c3a2']},
  {id:'violet',name:'暮色鸢尾',note:'石板紫 · 淡紫罗兰',bg:'#171522',panel:'#27243a',accent:'#b7a5e8',text:'#f2eff9',muted:'#b1abc3',swatches:['#171522','#7261a3','#b7a5e8']},
  {id:'amber',name:'琥珀实验室',note:'石墨黑 · 蜂蜜琥珀',bg:'#1b1711',panel:'#30261a',accent:'#e9b45f',text:'#fbf4e8',muted:'#c2b39b',swatches:['#1b1711','#986b32','#e9b45f']},
  {id:'paper',name:'实验记录纸',note:'暖白 · 实验室蓝',bg:'#eef2f5',panel:'#ffffff',accent:'#347aa5',text:'#172430',muted:'#5e6c76',swatches:['#eef2f5','#347aa5','#77a78e']},
  {id:'corporate-clean',name:'企业简洁风',note:'石板浅灰 · 专业蓝',bg:'#f8fafc',panel:'#ffffff',accent:'#2563eb',text:'#111827',muted:'#4b5563',swatches:['#f8fafc','#ffffff','#2563eb']}
];
const VIRTUAL_THRESHOLD=80;
const ROW_HEIGHTS={table:40,card:78};
const state={
  plasmids:[],groups:[],synonymClusters:[],previews:{},noteDrafts:{},noteStatus:{},noteErrors:{},
  selected:null,selectedIds:new Set(),visibleItems:[],listMode:'table',mobileDetailOpen:false,listScrollTop:0,
  view:'library',groupFilter:null,featureQuery:'',activeFeature:null,mapShowAll:false,highlightRange:null,
  activeSnapshotUid:null,snapshotPreviews:{},
  search:'',searchDetails:true,searchPrimers:false,previewMode:'plasmid',primerQuery:'',sortOrder:'name_asc',
  toastTimer:null,storage:null,theme:'nocturne',closeBehavior:'ask',dailyVersions:false,
  historyPlasmid:null,historyVersion:null,historyItems:[],historyCompareIds:[],versionPreviews:{},
  repoSyncError:'',indexStatus:null
};
const $=s=>document.querySelector(s);
const pendingNoteSaves=new Map();
let plasmidListRequest;
const _normCache=new WeakMap();
let _virtualState={items:[],rowHeight:40,start:-1,end:-1};
let _listScrollRaf=null;
let _isComposingSearch=false;
const esc=s=>String(s??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
const norm=s=>String(s||'').toLocaleLowerCase().replace(/[\s_-]+/g,'');
const fileNameCollator=new Intl.Collator('zh-CN',{numeric:true,sensitivity:'base'});

function getNormalizedPlasmid(p){
  let cached=_normCache.get(p);
  if(cached&&cached.nameRaw===p.name&&cached.tagsRaw===p.tags&&cached.noteRaw===p.note&&cached.primersRaw===p.primerNames)return cached;
  cached={
    nameRaw:p.name,tagsRaw:p.tags,noteRaw:p.note,primersRaw:p.primerNames,
    name:norm(p.name),
    tags:(p.tags||[]).map(norm),
    note:norm(p.note),
    primers:(p.primerNames||[]).map(norm)
  };
  _normCache.set(p,cached);
  return cached;
}

async function api(path,options={}){
  const r=await fetch(path,{headers:{'Content-Type':'application/json',...(options.headers||{})},...options});
  const data=await r.json().catch(()=>({}));
  if(!r.ok){
    const err=new Error(data.error||`请求失败 (${r.status})`);
    err.status=r.status;
    err.code=data.code||null;
    err.data=data;
    throw err;
  }
  return data;
}
function toast(msg){const t=$('#toast');if(!t)return;t.textContent=msg;t.classList.add('show');clearTimeout(state.toastTimer);state.toastTimer=setTimeout(()=>t.classList.remove('show'),2800)}
function groupName(){if(state.view==='favorites')return '我的收藏';if(state.view==='recent')return '最近查看';return state.groupFilter===null?'全部质粒':state.groups.find(g=>g.id===state.groupFilter)?.name||'全部质粒'}
function synonymTerms(q){const n=norm(q),cluster=state.synonymClusters.find(c=>c.terms.some(term=>norm(term)===n));return cluster?cluster.terms.map(norm):[n]}
function matches(p,q){return pickerMatches(p,q,state.searchDetails,state.searchPrimers)}
function pickerMatches(p,q,includeDetails,includePrimers=false){
  if(!q)return true;
  const terms=synonymTerms(q);
  const c=getNormalizedPlasmid(p);
  for(let i=0;i<terms.length;i++){
    const term=terms[i];
    if(!term)continue;
    if(c.name.includes(term))return true;
    if(includeDetails){
      if(c.note.includes(term))return true;
      for(let j=0;j<c.tags.length;j++)if(c.tags[j].includes(term))return true;
    }
    if(includePrimers){
      for(let j=0;j<c.primers.length;j++)if(c.primers[j].includes(term))return true;
    }
  }
  return false;
}
function dragExportDescriptor(p,origin){return `application/octet-stream:${p.name.replace(/[\r\n:]/g,'_')}:${origin}/api/file/${p.id}`}
function hitBadge(p,q){
  if(!q)return '';
  const terms=synonymTerms(q);
  const direct=norm(q);
  const c=getNormalizedPlasmid(p);
  if(state.searchDetails){
    const tagIdx=c.tags.findIndex(t=>terms.some(term=>term&&t.includes(term)));
    if(tagIdx!==-1){
      const syn=direct&&!c.tags[tagIdx].includes(direct);
      return `<span class="tag-chip primary">${syn?'同义词 · ':''}标签 · ${esc(p.tags[tagIdx])}</span>`;
    }
    if(terms.some(t=>t&&c.note.includes(t)))return '<span class="tag-chip primary">备注匹配</span>';
  }
  if(state.searchPrimers){
    const pIdx=c.primers.findIndex(name=>terms.some(t=>t&&name.includes(t)));
    if(pIdx!==-1)return `<span class="tag-chip primary">引物 · ${esc(p.primerNames[pIdx])}</span>`;
  }
  if(direct&&!c.name.includes(direct)&&terms.some(t=>t&&c.name.includes(t))){
    return '<span class="tag-chip primary">同义词匹配</span>';
  }
  return '';
}
function updateSearchScope(){
  const hint=$('#search-scope-hint');
  const input=$('#search');
  const clearBtn=$('#search-clear');
  if(clearBtn)clearBtn.classList.toggle('hidden',!state.search);
  const pending=state.searchPrimers&&state.plasmids.some(p=>p.primerIndexed===false);
  if(hint){
    hint.textContent=pending?'已有质粒的引物信息正在后台补齐…':!state.searchDetails&&!state.searchPrimers?'仅搜索文件名；同义词集群生效':'文件名始终参与搜索；同义词集群生效';
    hint.classList.toggle('is-prominent',pending||(!state.searchDetails&&!state.searchPrimers));
  }
  if(input)input.placeholder='搜索质粒';
}
function filtered(){
  const q=state.search;
  const view=state.view;
  const gf=state.groupFilter;
  const incDet=state.searchDetails;
  const incPri=state.searchPrimers;
  const terms=q?synonymTerms(q):null;
  const out=[];
  for(let i=0;i<state.plasmids.length;i++){
    const p=state.plasmids[i];
    if(view==='favorites'){if(!p.favorite)continue}
    else if(view==='recent'){if(!p.lastViewedAt)continue}
    else if(gf!==null&&!(p.groupIds||[]).includes(gf))continue;
    if(terms){
      const c=getNormalizedPlasmid(p);
      let ok=false;
      for(let t=0;t<terms.length&&!ok;t++){
        const term=terms[t];
        if(!term)continue;
        if(c.name.includes(term)){ok=true;break}
        if(incDet){
          if(c.note.includes(term)){ok=true;break}
          for(let j=0;j<c.tags.length;j++){if(c.tags[j].includes(term)){ok=true;break}}
        }
        if(!ok&&incPri){
          for(let j=0;j<c.primers.length;j++){if(c.primers[j].includes(term)){ok=true;break}}
        }
      }
      if(!ok)continue;
    }
    out.push(p);
  }
  return out;
}
function sortedPlasmids(items){
  const byName=(a,b)=>fileNameCollator.compare(a.name,b.name)||a.id-b.id;
  if(state.view==='recent')return [...items].sort((a,b)=>String(b.lastViewedAt||'').localeCompare(String(a.lastViewedAt||''))||byName(a,b));
  const order=state.sortOrder;
  return [...items].sort((a,b)=>{
    if(order==='name_desc')return -byName(a,b);
    if(order==='import_new')return String(b.importedAt||'').localeCompare(String(a.importedAt||''))||byName(a,b);
    if(order==='import_old')return String(a.importedAt||'').localeCompare(String(b.importedAt||''))||byName(a,b);
    if(order==='size_large')return (b.size||0)-(a.size||0)||byName(a,b);
    if(order==='size_small')return (a.size||0)-(b.size||0)||byName(a,b);
    return byName(a,b);
  });
}

function getBatchSelectionStats(visibleItems=state.visibleItems){
  const totalSelected=state.selectedIds.size;
  let visibleSelected=0;
  for(let i=0;i<visibleItems.length;i++){
    if(state.selectedIds.has(visibleItems[i].id))visibleSelected++;
  }
  return {totalSelected,visibleSelected,hiddenSelected:totalSelected-visibleSelected,visibleCount:visibleItems.length};
}

function updateBatchBar(visibleItems=state.visibleItems){
  const bar=$('#batch-bar');
  const master=$('#table-master-select');
  const stats=getBatchSelectionStats(visibleItems);
  if(master){
    master.disabled=!visibleItems.length;
    master.checked=visibleItems.length>0&&stats.visibleSelected===visibleItems.length;
    master.indeterminate=stats.visibleSelected>0&&stats.visibleSelected<visibleItems.length;
  }
  if(!bar)return;
  bar.classList.toggle('hidden',stats.totalSelected===0);
  if(stats.totalSelected===0)return;
  const label=$('#batch-count-label');
  if(label){
    label.textContent=stats.hiddenSelected>0
      ?`已选 ${stats.totalSelected} 条，当前可见 ${stats.visibleSelected} 条`
      :`已选 ${stats.totalSelected} 条`;
  }
  const inspectBtn=$('#batch-inspect-selected');
  if(inspectBtn)inspectBtn.classList.toggle('hidden',stats.totalSelected===0);
  const selAllBtn=$('#batch-select-visible');
  if(selAllBtn)selAllBtn.disabled=stats.visibleCount===0||stats.visibleSelected===stats.visibleCount;
  const deselBtn=$('#batch-deselect-visible');
  if(deselBtn)deselBtn.disabled=stats.visibleSelected===0;
  const cmpBtn=$('#batch-compare');
  if(cmpBtn)cmpBtn.title=stats.totalSelected===2?'直接比较所选两条质粒':'进入差异比较并选择对象';
}

function renderPlasmidRowHtml(p){
  const accession=(p.name.match(/\b[A-Z]{1,4}\d+\b/i)||[])[0]||'DNA';
  const checked=state.selectedIds.has(p.id);
  const selected=state.selected===p.id;
  const bpText=p.seqLength!=null?`${p.seqLength.toLocaleString()} bp`:'—';
  const topoText=p.topologyConfirmed===false?'待确认':p.circular===true?'环状':p.circular===false?'线性':'—';
  const topoClass=p.topologyConfirmed===false?'topo-unknown':p.circular===false?'topo-linear':'topo-circular';
  const dateText=String(p.modifiedAt||p.importedAt||'').slice(0,10);
  const statusBadge=p.hasAlignments?'<span class="status-pill status-align" title="文件中包含测序比对记录">有比对</span>':'';
  const snapBadge=p.snapshotCount>0?`<span class="status-pill status-snap" title="已有 ${p.snapshotCount} 个固定快照">快照×${p.snapshotCount}</span>`:'';
  const hit=hitBadge(p,state.search);

  if(state.listMode==='table'){
    return `<article class="plasmid-row ${selected?'selected':''} ${checked?'is-checked':''}" data-id="${p.id}" draggable="false" title="${esc(p.name)}">` +
      `<label class="row-check-wrap" data-no-preview="1"><input type="checkbox" class="row-select-cb" data-select-id="${p.id}" ${checked?'checked':''} aria-label="勾选 ${esc(p.name)}"/></label>` +
      `<span class="plasmid-id">${esc(accession)}</span>` +
      `<div class="row-name-cell"><span class="plasmid-name" title="${esc(p.name)}">${esc(p.name)}</span>${hit}</div>` +
      `<span class="row-len mono-num">${esc(bpText)}</span>` +
      `<span class="row-topo"><span class="topo-badge ${topoClass}">${topoText}</span>${statusBadge}${snapBadge}</span>` +
      `<span class="row-date mono-num">${esc(dateText)}</span>` +
      `<div class="row-actions" data-no-preview="1">` +
        `<button class="favorite-toggle ${p.favorite?'is-favorite':''}" type="button" data-favorite="${p.id}" aria-label="${p.favorite?'取消收藏':'收藏质粒'}" title="${p.favorite?'取消收藏':'收藏质粒'}">${p.favorite?'★':'☆'}</button>` +
        `<button class="row-more-btn" type="button" data-more-actions="${p.id}" aria-label="更多操作" title="更多操作">⋯</button>` +
      `</div>` +
    `</article>`;
  }

  const tags=(p.tags||[]).slice(0,3);
  return `<article class="plasmid-card ${selected?'selected':''} ${checked?'is-checked':''}" data-id="${p.id}" draggable="false" title="单击预览；勾选批量操作；拖出复制 .dna；Shift 拖入分组">` +
    `<div class="plasmid-title-row">` +
      `<label class="row-check-wrap" data-no-preview="1"><input type="checkbox" class="row-select-cb" data-select-id="${p.id}" ${checked?'checked':''} aria-label="勾选 ${esc(p.name)}"/></label>` +
      `<span class="plasmid-id">${esc(accession)}</span>` +
      `<span class="plasmid-name" title="${esc(p.name)}">${esc(p.name)}</span>` +
      `<button class="favorite-toggle ${p.favorite?'is-favorite':''}" type="button" data-favorite="${p.id}" aria-label="${p.favorite?'取消收藏':'收藏质粒'}" title="${p.favorite?'取消收藏':'收藏质粒'}">${p.favorite?'★':'☆'}</button>` +
      `<button class="row-more-btn" type="button" data-more-actions="${p.id}" aria-label="更多操作" title="更多操作">⋯</button>` +
    `</div>` +
    `<div class="plasmid-meta">` +
      `<span class="mono-num">${esc(bpText)}</span>` +
      `<span class="topo-badge ${topoClass}">${topoText}</span>` +
      `${statusBadge}${snapBadge}` +
      `<span class="mono-num">${esc(dateText)}</span>` +
    `</div>` +
    `<div class="mini-tags">${hit}${tags.map(t=>`<span class="tag-chip">${esc(t)}</span>`).join('')}</div>` +
  `</article>`;
}

function renderVirtualSlice(force=false){
  const list=$('#plasmid-list');
  if(!list||!_virtualState.items.length)return;
  const {items,rowHeight}=_virtualState;
  const scrollTop=list.scrollTop||0;
  const viewH=list.clientHeight||560;
  const overscan=10;
  const start=Math.max(0,Math.floor(scrollTop/rowHeight)-overscan);
  const end=Math.min(items.length,Math.ceil((scrollTop+viewH)/rowHeight)+overscan);
  if(!force&&start===_virtualState.start&&end===_virtualState.end)return;
  _virtualState.start=start;
  _virtualState.end=end;
  const slice=list.querySelector('.virtual-slice');
  if(!slice)return;
  slice.style.top=`${start*rowHeight}px`;
  let html='';
  for(let i=start;i<end;i++)html+=renderPlasmidRowHtml(items[i]);
  slice.innerHTML=html;
}

function renderGroups(){
  const box=$('#group-list');
  if(!box)return;
  box.innerHTML=state.groups.map(g=>`<button class="group-row ${state.view==='library'&&state.groupFilter===g.id?'active':''}" data-group="${g.id}" title="可拖入 .dna 文件；右键管理分组"><i class="group-dot"></i><span>${esc(g.name)}</span><span class="group-num">${g.count}</span></button>`).join('');
  box.querySelectorAll('[data-group]').forEach(b=>{
    b.onclick=()=>{
      closeContextMenu();
      closeMobileSidebar();
      state.groupFilter=Number(b.dataset.group);
      state.view='library';
      state.mobileDetailOpen=false;
      render();
    };
    b.oncontextmenu=e=>{e.preventDefault();openGroupActions(Number(b.dataset.group),e)};
  });
}

function renderList(){
  updateSearchScope();
  const list=$('#plasmid-list');
  if(!list)return;
  const items=sortedPlasmids(filtered());
  state.visibleItems=items;
  const allEl=$('#all-count'),favEl=$('#favorite-count'),recEl=$('#recent-count'),statEl=$('#stat-count'),resEl=$('#result-count');
  if(allEl)allEl.textContent=state.plasmids.length;
  if(favEl)favEl.textContent=state.plasmids.filter(p=>p.favorite).length;
  if(recEl)recEl.textContent=state.plasmids.filter(p=>p.lastViewedAt).length;
  if(statEl)statEl.textContent=items.length;
  if(resEl)resEl.textContent=`${items.length} 个结果`;

  const colHead=$('#table-col-header');
  if(colHead)colHead.classList.toggle('hidden',state.listMode!=='table');
  list.classList.toggle('mode-table',state.listMode==='table');
  list.classList.toggle('mode-card',state.listMode==='card');
  updateBatchBar(items);

  if(!items.length){
    _virtualState={items:[],rowHeight:ROW_HEIGHTS[state.listMode]||40,start:-1,end:-1};
    const isEmptySearch=Boolean(state.search);
    const empty=state.view==='favorites'&&!isEmptySearch?'尚无收藏的质粒':state.view==='recent'&&!isEmptySearch?'尚无最近查看的质粒':state.plasmids.length?'没有匹配的质粒':'尚未导入质粒。点击右上角“导入质粒”添加 .dna 文件。';
    const actions=state.plasmids.length&&(isEmptySearch||state.groupFilter!==null||state.view!=='library')
      ?`<div class="empty-actions"><button type="button" class="button button-sm" id="reset-search-filters">清空筛选条件</button>${(!state.searchDetails||!state.searchPrimers)&&isEmptySearch?'<button type="button" class="button button-sm button-gold" id="expand-search-scope">扩大搜索范围（含 Feature 与引物）</button>':''}</div>`
      :'';
    list.innerHTML=`<div class="no-results"><p>${empty}</p>${actions}</div>`;
    return;
  }

  if(items.length>VIRTUAL_THRESHOLD){
    const rowHeight=ROW_HEIGHTS[state.listMode]||40;
    const totalHeight=items.length*rowHeight;
    _virtualState={items,rowHeight,start:-1,end:-1};
    const existingSpacer=list.querySelector('.virtual-spacer');
    if(existingSpacer){
      existingSpacer.style.height=`${totalHeight}px`;
    }else{
      list.innerHTML=`<div class="virtual-spacer" style="height:${totalHeight}px;position:relative"><div class="virtual-slice" style="position:absolute;left:0;right:0;top:0"></div></div>`;
    }
    renderVirtualSlice(true);
  }else{
    _virtualState={items:[],rowHeight:ROW_HEIGHTS[state.listMode]||40,start:-1,end:-1};
    let html='';
    for(let i=0;i<items.length;i++)html+=renderPlasmidRowHtml(items[i]);
    list.innerHTML=html;
  }
}

function updateSelectedRowDom(previousId,nextId){
  const list=$('#plasmid-list');
  if(!list)return;
  if(previousId!=null)list.querySelector(`[data-id="${previousId}"]`)?.classList.remove('selected');
  if(nextId!=null)list.querySelector(`[data-id="${nextId}"]`)?.classList.add('selected');
  const recEl=$('#recent-count');
  if(recEl)recEl.textContent=state.plasmids.filter(p=>p.lastViewedAt).length;
}

const typeColors={CDS:'#e4b863',promoter:'#80a9d2',rep_origin:'#7cb79f',enhancer:'#c899ba',terminator:'#91a9c4',polyA_signal:'#c8a477',regulatory:'#be9564',intron:'#8c99aa',primer_bind:'#83bab7',protein_bind:'#c18b77'};
function color(f){return typeColors[f.type]||'var(--accent)'}
function polar(r,pos,len){const a=-Math.PI/2+(pos-1)/len*Math.PI*2;return [170+r*Math.cos(a),170+r*Math.sin(a)]}
function arcPath(start,end,r,len){if(start===end)return '';let s=start,e=end;if(e<s)e+=len;const [x1,y1]=polar(r,s,len),[x2,y2]=polar(r,e,len),large=e-s>len/2?1:0;return `M ${x1.toFixed(2)} ${y1.toFixed(2)} A ${r} ${r} 0 ${large} 1 ${x2.toFixed(2)} ${y2.toFixed(2)}`}

function matchingFeatureIndices(p){
  const q=norm(state.featureQuery);
  if(!q)return new Set();
  const out=new Set();
  const feats=p.features||[];
  for(let i=0;i<feats.length;i++){
    const f=feats[i];
    const qualText=Object.values(f.qualifiers||{}).flat().join(' ');
    if(norm(`${f.name} ${f.type} ${f.searchText||''} ${qualText}`).includes(q))out.add(i);
  }
  return out;
}

function renderMap(p){
  if(typeof renderEnhancedMap==='function'){
    return renderEnhancedMap(p,{
      showAll:state.mapShowAll,
      activeFeature:state.activeFeature,
      featureQuery:state.featureQuery,
      matchedFeatureIndices:matchingFeatureIndices(p),
      highlightRange:state.highlightRange
    });
  }
  const drawn=(p.features||[]).flatMap((f,i)=>(f.segments||[]).map(seg=>({f,i,seg}))).filter(x=>x.seg[0]>=1&&x.seg[1]<=p.length).slice(0,100);
  const paths=drawn.map(x=>{const r=112+(x.i%4)*10;return `<path class="feature-arc" data-feature="${x.i}" data-feature-name="${esc(x.f.name)}" d="${arcPath(x.seg[0],x.seg[1],r,p.length)}" stroke="${color(x.f)}"/>`}).join('');
  return `<div class="map-wrap"><svg class="map-svg" viewBox="0 0 340 340" role="img" aria-label="质粒 feature 图谱"><circle class="map-ring" cx="170" cy="170" r="127"/><circle class="map-inner" cx="170" cy="170" r="48"/>${paths}<text class="map-center-title" x="170" y="165">${p.length.toLocaleString()} bp</text><text class="map-center-sub" x="170" y="184">${p.circular?'CIRCULAR':'LINEAR'}</text></svg><div class="map-tooltip" id="map-tooltip" role="tooltip"></div><div class="map-caption">${drawn.length} 个注释区段</div></div>`;
}

function renderFeatures(p){
  const q=norm(state.featureQuery);
  const matched=matchingFeatureIndices(p);
  const features=q?(p.features||[]).filter((_,i)=>matched.has(i)):(p.features||[]);
  const rows=features.map(f=>{
    const original=p.features.indexOf(f);
    const range=(f.segments||[]).map(s=>`${s[0].toLocaleString()}–${s[1].toLocaleString()}${s[0]>s[1]?' (跨起点)':''}`).join(', ');
    const isAct=state.activeFeature===original;
    const detail=isAct?`<div class="feature-detail">${Object.entries(f.qualifiers||{}).map(([k,v])=>`<div><strong>${esc(k)}:</strong> ${esc(v.join('; '))}</div>`).join('')||'此 feature 没有额外注释。'}<div>方向：${f.direction===1?'正向（＋）':f.direction===2?'反向（−）':'未标注'}</div></div>`:'';
    return `<div class="feature-row ${isAct?'is-active':''}" data-feature-row="${original}"><i class="feature-swatch" style="background:${color(f)}"></i><div><div class="feature-label">${esc(f.name)}</div><div class="feature-kind">${esc(f.type)}</div>${detail}</div><span class="feature-range mono-num">${range||'—'}</span></div>`;
  }).join('');
  return `<div class="detail-section"><div class="section-title"><span>Feature 注释</span><small>${features.length} / ${(p.features||[]).length}</small></div><input class="feature-search" id="feature-search" placeholder="在这个质粒内筛选 feature…" value="${esc(state.featureQuery)}"/><div>${rows||'<div class="no-results">没有匹配的 feature</div>'}</div></div>`;
}

function renderPreviewMode(p){
  const snapCount=Array.isArray(p.snapshots)?p.snapshots.length:(p.snapshotCount||0);
  const snapTab=p.snapshotUid?'':`<button type="button" data-preview-mode="snapshots" aria-pressed="${state.previewMode==='snapshots'}">固定快照 <span>${snapCount}</span></button>`;
  return `<div class="preview-mode" role="group" aria-label="预览内容">` +
    `<button type="button" data-preview-mode="plasmid" aria-pressed="${state.previewMode==='plasmid'}">质粒图谱</button>` +
    `<button type="button" data-preview-mode="primers" aria-pressed="${state.previewMode==='primers'}">引物信息 <span>${(p.primers||[]).length}</span></button>` +
    `<button type="button" data-preview-mode="alignments" aria-pressed="${state.previewMode==='alignments'}">序列比对信息 <span>${(p.alignments||[]).length}</span></button>` +
    snapTab +
  `</div>`;
}

function renderMapLegend(){return `<div class="map-legend">${[['CDS','#e4b863'],['Promoter','#80a9d2'],['Origin','#7cb79f'],['Other','#7d91ad']].map(([n,c])=>`<span><i class="legend-dot" style="background:${c}"></i>${n}</span>`).join('')}</div>`}

function renderPrimers(p){
  const primers=p.primers||[],q=norm(state.primerQuery),visible=primers.map((primer,index)=>({primer,index})).filter(({primer})=>!q||norm(primer.name).includes(q));
  const cards=visible.map(({primer,index})=>{
    const sites=(primer.bindingSites||[]).map(site=>`<li><span>${site.strand===-1?'反向（−）':'正向（＋）'} · ${site.start.toLocaleString()}–${site.end.toLocaleString()} bp${site.end<site.start?' · 跨越起点':''}</span>${site.meltingTemperature==null?'':`<span>Tm ${esc(site.meltingTemperature)} °C</span>`}</li>`).join('');
    return `<article class="primer-card"><div class="primer-heading"><h3>${esc(primer.name||'未命名引物')}</h3><button type="button" class="button" data-copy-primer="${index}" ${primer.sequence?'':'disabled'}>复制序列</button></div><div class="primer-meta">${primer.length} nt${primer.gcPercent==null?'':` · GC ${primer.gcPercent}%`}</div><div class="primer-sequence"><span>5′</span><code>${esc(primer.sequence||'未保存序列')}</code><span>3′</span></div>${primer.description?`<p class="primer-description">${esc(primer.description)}</p>`:''}<div class="primer-sites"><strong>结合位置</strong>${sites?`<ul>${sites}</ul>`:'<p>未保存满足文件杂交条件的结合位点</p>'}</div></article>`;
  }).join('');
  return `<div class="primer-panel"><div class="section-title"><span>文件中保存的引物</span><small>${visible.length} / ${primers.length}</small></div>${primers.length?`<input class="feature-search" id="primer-search" placeholder="在这个质粒内筛选引物名称…" value="${esc(state.primerQuery)}"/>`:''}${cards||`<div class="no-results">${primers.length?'没有匹配的引物':'这个 .dna 文件未保存引物信息'}</div>`}${primers.length?'<p class="primer-footnote">结合位置采用 1 起始坐标；Tm 为文件中保存的结合位点数值。</p>':''}</div>`;
}

function renderAlignments(p){
  const alignments=p.alignments||[];
  if(!alignments.length)return '<div class="no-results">这个 .dna 文件未保存序列比对记录</div>';
  const rows=alignments.map(({name,firstSeenAt})=>{
    const firstSeen=firstSeenAt?`<time datetime="${esc(firstSeenAt)}">${esc(formatVersionTime(firstSeenAt))}</time>`:'未记录';
    return `<tr><td>${esc(name||'未命名序列')}</td><td>${firstSeen}</td></tr>`;
  }).join('');
  const fileDate=p.alignmentFileDate?`<p class="alignment-file-date">文件修改日期（SnapGene） <time datetime="${esc(p.alignmentFileDate)}">${esc(p.alignmentFileDate)}</time></p>`:'';
  return `<table class="alignment-table"><thead><tr><th scope="col">比对序列名称</th><th scope="col">首次发现时间</th></tr></thead><tbody>${rows}</tbody></table>${fileDate}`;
}

function renderSnapshotsTab(p,meta){
  const list=p.snapshots||[];
  const rows=list.map(s=>`<article class="snapshot-card"><div class="snapshot-card-head"><div><strong>${esc(s.label||s.name)}</strong><small>${esc(formatVersionTime(s.createdAt))} · ${(s.size/1024).toFixed(1)} KB · SHA ${esc(s.sha256.slice(0,12))}…${s.referenceCount?` · 引用 ${s.referenceCount} 处`:''}</small>${s.reason?`<p class="snapshot-reason">${esc(s.reason)}</p>`:''}</div><div class="snapshot-card-actions"><button type="button" class="button button-sm" data-view-snapshot="${esc(s.snapshotUid)}">查看</button><button type="button" class="button button-sm" data-compare-snapshot="${esc(s.snapshotUid)}">与工作版比较</button><button type="button" class="delete-link" data-delete-snapshot="${esc(s.snapshotUid)}">删除</button></div></div></article>`).join('');
  return `<div class="snapshots-panel"><div class="section-title"><span>固定只读快照</span><button type="button" class="button button-sm button-gold" id="pin-new-snapshot">＋ 固定当前内容为快照</button></div><p class="subtitle">固定快照独立保存字节副本，即使当天工作副本再次修改或关闭按日副本，仍可随时回看和比较差异。</p>${rows||'<div class="no-results">尚未为该质粒创建固定快照</div>'}</div>`;
}

function renderPreviewContent(p,meta=null){
  if(state.previewMode==='primers')return renderPrimers(p);
  if(state.previewMode==='alignments')return renderAlignments(p);
  if(state.previewMode==='snapshots')return renderSnapshotsTab(p,meta);
  return renderMap(p)+renderMapLegend();
}

function renderAssignments(p){
  const groups=state.groups.filter(g=>(p.groupIds||[]).includes(g.id));
  return `<div class="detail-section"><div class="section-title"><span>所属分组</span><small>仅显示 · 右键或点“⋯”可修改</small></div><div class="group-chips">${groups.length?groups.map(g=>`<span class="group-label">${esc(g.name)}</span>`).join(''):'<span class="subtitle">尚未加入分组</span>'}</div></div>`;
}

function noteStatusText(id){
  const st=state.noteStatus[id];
  if(st==='saving')return '<span class="note-status status-saving">保存中…</span>';
  if(st==='error')return `<span class="note-status status-error">保存失败：${esc(state.noteErrors[id]||'请重试')}</span><button type="button" class="link-btn" id="retry-note">重试</button><button type="button" class="link-btn" id="copy-note-draft">复制草稿</button>`;
  if(Object.hasOwn(state.noteDrafts,id))return '<span class="note-status status-draft">草稿（未保存）</span>';
  if(st==='saved')return '<span class="note-status status-saved">已保存</span>';
  return '';
}

function renderNote(p){
  const value=Object.hasOwn(state.noteDrafts,p.id)?state.noteDrafts[p.id]:(p.note??'');
  return `<div class="detail-section plasmid-note-section"><div class="section-title"><span>条目备注</span><small>条目备注，所有版本共享 · Ctrl+S 保存</small></div><textarea class="plasmid-note" id="plasmid-note" maxlength="10000" placeholder="记录来源、构建信息或实验提示…">${esc(value)}</textarea><div class="note-footer"><div class="note-footer-left"><span id="note-length">${value.length} / 10000</span><span id="note-status-wrap">${noteStatusText(p.id)}</span></div><button class="button button-gold" id="save-note" type="button">保存备注</button></div></div>`;
}

function renderDetail(){
  const history=state.view==='history';
  const meta=state.plasmids.find(x=>x.id===(history?state.historyPlasmid:state.selected));
  const panel=document.querySelector(history?'#history-detail-panel':'#detail-panel');
  if(!panel)return;
  const q=s=>panel.querySelector(s);

  if(!meta){
    panel.innerHTML=`<div class="empty-detail"><div class="empty-orbit">⌁</div><h2>选择一个质粒</h2><p>打开时读取原件，查看线性或环状图谱、引物、比对与固定快照</p></div>`;
    return;
  }

  const viewingSnapshot=!history&&Boolean(state.activeSnapshotUid);
  const key=viewingSnapshot?state.activeSnapshotUid:`${meta.id}:${state.historyVersion}`;
  const preview=viewingSnapshot?state.snapshotPreviews[key]:(history?state.versionPreviews[key]:state.previews[meta.id]);

  if(!preview||preview.loading){
    panel.innerHTML=`<div class="detail-sticky-header"><div class="detail-head"><div>${!history?'<button type="button" class="button button-sm detail-back-btn" id="detail-back-list">← 返回结果</button>':''}<h2>${esc(meta.name)}</h2><div class="detail-sub">${((meta.size||0)/1024/1024).toFixed(2)} MB · 本机原件</div></div></div></div><div class="detail-scroll-body"><div class="loading">正在读取原件并生成预览…</div></div>`;
    q('#detail-back-list')?.addEventListener('click',returnToNarrowList);
    if(!preview){
      if(viewingSnapshot)loadSnapshotPreview(state.activeSnapshotUid);
      else if(history){state.versionPreviews[key]={loading:true};loadVersionPreview(meta.id,state.historyVersion)}
      else loadPreview(meta.id);
    }
    return;
  }

  if(preview.error){
    panel.innerHTML=`<div class="detail-sticky-header"><div class="detail-head"><div>${!history?'<button type="button" class="button button-sm detail-back-btn" id="detail-back-list">← 返回结果</button>':''}<h2>${esc(meta.name)}</h2></div>${history?'':`<a class="small-icon" href="/api/file/${meta.id}" download title="下载原始文件">⇩</a>`}</div></div><div class="detail-scroll-body"><div class="no-results">${esc(preview.error)}</div></div>`;
    q('#detail-back-list')?.addEventListener('click',returnToNarrowList);
    return;
  }

  const p=preview;
  const displayName=viewingSnapshot?(p.label||p.name):(history?p.name:meta.name);
  const histItem=history?state.historyItems.find(v=>v.id===state.historyVersion):null;
  const isHistoricalNonLatest=history&&histItem&&!histItem.latest;
  const sha=viewingSnapshot?p.sha256:(history?(p.sha256||meta.sha256):(p.sha256||meta.sha256));
  const versionBanner=viewingSnapshot
    ?`<div class="version-banner is-snapshot"><span><strong>正在查看固定快照（只读）</strong> · 创建于 ${esc(formatVersionTime(p.createdAt))}</span><div class="version-banner-actions"><button type="button" class="button button-sm" id="compare-this-with-working">⇄ 与工作版比较</button><button type="button" class="button button-sm" id="exit-snapshot-view">返回工作版</button></div></div>`
    :isHistoricalNonLatest
      ?`<div class="version-banner is-history"><span><strong>正在查看历史版</strong> · ${esc(formatVersionTime(p.versionTime||histItem?.time))} · ${histItem?.original?'导入原件':'历史日副本'}</span><div class="version-banner-actions"><button type="button" class="button button-sm" id="compare-history-with-latest">⇄ 与当前版比较</button><button type="button" class="button button-sm" id="pin-history-snapshot">固定为快照</button></div></div>`
      :`<div class="version-banner is-working"><span><strong>当前工作版</strong> · 更新于 ${esc(String(meta.modifiedAt||meta.importedAt||'').slice(0,16).replace('T',' '))} · SHA ${esc(String(sha||'').slice(0,10))}</span><div class="version-banner-actions"><button type="button" class="button button-sm" id="detail-compare-btn">⇄ 比较</button>${!history?'<button type="button" class="button button-sm" id="detail-history-btn">◷ 历史副本</button>':''}<button type="button" class="button button-sm" id="detail-pin-btn">固定快照</button></div></div>`;

  const highlightBanner=state.highlightRange
    ?`<div class="highlight-banner"><span>已定位区间：<code>${state.highlightRange.start.toLocaleString()}–${state.highlightRange.end.toLocaleString()} bp</code>${state.highlightRange.label?` · ${esc(state.highlightRange.label)}`:''}</span><button type="button" class="link-btn" id="clear-map-highlight">清除定位</button></div>`
    :'';

  const topoBadge=p.topologyConfirmed===false?'拓扑待确认':(p.circular?'环状序列':'线性序列');

  panel.innerHTML=
    `<div class="detail-sticky-header">` +
      `<div class="detail-head">` +
        `<div class="detail-title-wrap">` +
          `${!history?'<button type="button" class="button button-sm detail-back-btn" id="detail-back-list">← 返回结果</button>':''}` +
          `<h2 title="${esc(displayName)}">${esc(displayName)}</h2>` +
          `<div class="detail-sub">${p.length.toLocaleString()} bp · ${topoBadge} · ${(p.features||[]).length} 个 feature · ${((meta.size||0)/1024/1024).toFixed(2)} MB</div>` +
        `</div>` +
        `<div class="detail-actions">` +
          `<button class="small-icon detail-favorite ${meta.favorite?'is-favorite':''}" id="detail-favorite" title="${meta.favorite?'取消收藏':'收藏质粒'}" aria-label="${meta.favorite?'取消收藏':'收藏质粒'}">${meta.favorite?'★':'☆'}</button>` +
          `${history||viewingSnapshot?'':`<a class="small-icon" href="/api/file/${meta.id}" download title="下载当前工作版 .dna (${esc(meta.name)})" style="display:grid;place-items:center;text-decoration:none">⇩</a>`}` +
          `<button class="small-icon" id="copy-name" title="复制文件名">⧉</button>` +
          `${!history?`<button class="small-icon" id="detail-more-btn" title="更多操作">⋯</button>`:''}` +
        `</div>` +
      `</div>` +
      versionBanner +
      renderPreviewMode(p) +
    `</div>` +
    `<div class="detail-scroll-body">` +
      highlightBanner +
      renderPreviewContent(p,meta) +
      renderNote(meta) +
      `<div id="plasmid-assignments">${renderAssignments(meta)}</div>` +
      `${state.previewMode==='plasmid'?renderFeatures(p):''}` +
      `<div class="detail-section"><div class="section-title"><span>仓库与校验信息</span><small>持久标识 · SHA-256</small></div><div class="feature-detail"><div><strong>文件大小：</strong>${((meta.size||0)/1024).toFixed(1)} KB · <strong>导入于：</strong>${esc(String(meta.importedAt||'').replace('T',' '))}</div>${meta.entryUid?`<div><strong>条目 ID：</strong><code class="mono-inline">${esc(meta.entryUid)}</code></div>`:''}<div><strong>目录：</strong>${esc(state.storage?.path||'')}</div><div><strong>SHA-256：</strong><code class="mono-inline sha-full">${esc(sha||'')}</code></div></div></div>` +
    `</div>`;

  q('#detail-back-list')?.addEventListener('click',returnToNarrowList);
  q('#detail-favorite').onclick=()=>toggleFavorite(meta.id);
  q('#detail-more-btn')?.addEventListener('click',e=>openPlasmidActions(meta.id,e));
  q('#clear-map-highlight')?.addEventListener('click',()=>{state.highlightRange=null;renderDetail()});
  q('#detail-history-btn')?.addEventListener('click',()=>openHistory(meta.id));
  q('#detail-compare-btn')?.addEventListener('click',()=>{
    if(typeof openCompareWithTargets==='function'){
      openCompareWithTargets({kind:'plasmid',plasmidId:meta.id},null);
    }
  });
  q('#detail-pin-btn')?.addEventListener('click',()=>openCreateSnapshotDialog(meta.id,history?state.historyVersion:null));
  q('#pin-new-snapshot')?.addEventListener('click',()=>openCreateSnapshotDialog(meta.id,null));
  q('#pin-history-snapshot')?.addEventListener('click',()=>openCreateSnapshotDialog(meta.id,state.historyVersion));
  q('#exit-snapshot-view')?.addEventListener('click',()=>{state.activeSnapshotUid=null;renderDetail()});
  q('#compare-this-with-working')?.addEventListener('click',()=>{
    if(typeof openCompareWithTargets==='function'){
      openCompareWithTargets({kind:'snapshot',snapshotUid:state.activeSnapshotUid},{kind:'plasmid',plasmidId:meta.id});
    }
  });
  q('#compare-history-with-latest')?.addEventListener('click',()=>{
    if(typeof openCompareWithTargets==='function'){
      openCompareWithTargets({kind:'version',plasmidId:meta.id,versionId:state.historyVersion},{kind:'plasmid',plasmidId:meta.id});
    }
  });
  panel.querySelectorAll('[data-view-snapshot]').forEach(btn=>btn.onclick=()=>{
    state.activeSnapshotUid=btn.dataset.viewSnapshot;
    state.previewMode='plasmid';
    renderDetail();
  });
  panel.querySelectorAll('[data-compare-snapshot]').forEach(btn=>btn.onclick=()=>{
    if(typeof openCompareWithTargets==='function'){
      openCompareWithTargets({kind:'snapshot',snapshotUid:btn.dataset.compareSnapshot},{kind:'plasmid',plasmidId:meta.id});
    }
  });
  panel.querySelectorAll('[data-delete-snapshot]').forEach(btn=>btn.onclick=()=>handleDeleteSnapshot(btn.dataset.deleteSnapshot,meta.id));

  bindNoteEditor(meta.id,q('#plasmid-note'),q('#note-length'),q('#save-note'),q('#note-status-wrap'));

  const tooltip=q('#map-tooltip'),map=q('.map-wrap');
  panel.querySelectorAll('.feature-arc, .feature-linear, .map-feat-label').forEach(el=>{
    el.addEventListener('click',()=>{
      state.activeFeature=Number(el.dataset.feature);
      renderDetail();
      const row=panel.querySelector(`[data-feature-row="${state.activeFeature}"]`);
      row?.scrollIntoView?.({block:'nearest',behavior:'smooth'});
    });
    if((el.classList.contains('feature-arc')||el.classList.contains('feature-linear'))&&tooltip&&map){
      el.addEventListener('pointerenter',e=>{
        const rng=el.dataset.featureRange||el.closest('[data-feature-range]')?.dataset.featureRange||'';
        tooltip.textContent=rng?`${el.dataset.featureName} (${rng})`:el.dataset.featureName;
        tooltip.classList.add('visible');
        placeMapTooltip(e,map,tooltip);
      });
      el.addEventListener('pointermove',e=>placeMapTooltip(e,map,tooltip));
      el.addEventListener('pointerleave',()=>tooltip.classList.remove('visible'));
    }
  });
  panel.querySelector('[data-map-toggle-all]')?.addEventListener('click',e=>{
    state.mapShowAll=e.currentTarget.dataset.mapToggleAll==='true';
    renderDetail();
  });
  panel.querySelectorAll('[data-feature-row]').forEach(el=>el.addEventListener('click',()=>{
    const idx=Number(el.dataset.featureRow);
    state.activeFeature=state.activeFeature===idx?null:idx;
    renderDetail();
  }));
  q('#feature-search')?.addEventListener('input',e=>{
    if(e.isComposing)return;
    state.featureQuery=e.target.value;
    const pos=e.target.selectionStart;
    renderDetail();
    const input=q('#feature-search');
    if(input){input.focus();input.setSelectionRange(pos,pos)}
  });
  panel.querySelectorAll('[data-preview-mode]').forEach(button=>button.onclick=()=>{
    state.previewMode=button.dataset.previewMode;
    renderDetail();
  });
  q('#primer-search')?.addEventListener('input',e=>{
    if(e.isComposing)return;
    state.primerQuery=e.target.value;
    const pos=e.target.selectionStart;
    renderDetail();
    const input=q('#primer-search');
    if(input){input.focus();input.setSelectionRange(pos,pos)}
  });
  panel.querySelectorAll('[data-copy-primer]').forEach(button=>button.onclick=async()=>{
    try{await navigator.clipboard.writeText(p.primers[Number(button.dataset.copyPrimer)].sequence);toast('引物序列已复制')}
    catch(error){toast('无法复制序列：'+error.message)}
  });
  q('#copy-name').onclick=async()=>{
    try{await navigator.clipboard.writeText(displayName);toast('文件名已复制')}
    catch(error){toast('无法复制文件名：'+error.message)}
  };
}

function refreshNoteStatusEl(id,statusEl,input){
  if(!statusEl)return;
  statusEl.innerHTML=noteStatusText(id);
  statusEl.querySelector?.('#retry-note')?.addEventListener('click',()=>{
    const btn=$('#save-note');
    if(btn&&typeof btn.onclick==='function')btn.onclick();
  });
  statusEl.querySelector?.('#copy-note-draft')?.addEventListener('click',async()=>{
    try{await navigator.clipboard.writeText(input?.value??state.noteDrafts[id]??'');toast('草稿已复制到剪贴板')}
    catch(e){toast('复制失败：'+e.message)}
  });
}

function bindNoteEditor(id, input, length, button, statusEl=null) {
  refreshNoteStatusEl(id,statusEl,input);
  input.oninput=()=>{
    state.noteDrafts[id]=input.value;
    state.noteStatus[id]='draft';
    delete state.noteErrors[id];
    length.textContent=`${input.value.length} / 10000`;
    refreshNoteStatusEl(id,statusEl,input);
  };
  button.onclick=async()=>{
    button.disabled=true;
    state.noteStatus[id]='saving';
    delete state.noteErrors[id];
    refreshNoteStatusEl(id,statusEl,input);
    try {
      await savePlasmidNote(id,input.value);
      state.noteStatus[id]=Object.hasOwn(state.noteDrafts,id)?'draft':'saved';
      refreshNoteStatusEl(id,statusEl,input);
      renderList();
      toast(Object.hasOwn(state.noteDrafts,id)?'备注已保存，后续修改仍是草稿':'备注已保存');
    } catch(error) {
      state.noteStatus[id]='error';
      state.noteErrors[id]=error.message;
      refreshNoteStatusEl(id,statusEl,input);
      if(error.code==='NOTE_CONFLICT'&&typeof openNoteConflictDialog==='function'){
        openNoteConflictDialog(id,input.value,error.data);
      }else{
        toast(error.message);
      }
    } finally {
      button.disabled=false;
    }
  };
}

function openNoteConflictDialog(id,localDraft,conflict){
  openActionDialog(
    '备注版本冲突',
    `保存时检测到该条目备注已被更新（提交修订 #${conflict.expectedRev}，仓库最新 #${conflict.currentRev}）。本地草稿已保留。`,
    `<div class="conflict-compare-grid">` +
      `<div class="conflict-box"><strong>本地草稿</strong><pre>${esc(localDraft)}</pre></div>` +
      `<div class="conflict-box"><strong>仓库当前已保存值</strong><pre>${esc(conflict.currentNote||'')}</pre></div>` +
    `</div>` +
    `<div class="dialog-buttons">` +
      `<button type="button" class="button" id="note-conflict-copy">复制本地草稿</button>` +
      `<button type="button" class="button" id="note-conflict-take-server">采用仓库最新值</button>` +
      `<button type="button" class="button button-gold" id="note-conflict-overwrite">用本地草稿覆盖</button>` +
    `</div>`,
    'CONFLICT'
  );
  $('#note-conflict-copy').onclick=async()=>{
    try{await navigator.clipboard.writeText(localDraft);toast('本地草稿已复制')}catch(e){toast(e.message)}
  };
  $('#note-conflict-take-server').onclick=()=>{
    const plasmid=state.plasmids.find(item=>item.id===id);
    if(plasmid){plasmid.note=conflict.currentNote||'';plasmid.noteRev=conflict.currentRev}
    delete state.noteDrafts[id];
    state.noteStatus[id]='saved';
    closeActionDialog();
    renderDetail();
    renderList();
    toast('已采用仓库最新备注');
  };
  $('#note-conflict-overwrite').onclick=async()=>{
    const plasmid=state.plasmids.find(item=>item.id===id);
    if(plasmid)plasmid.noteRev=conflict.currentRev;
    try{
      await savePlasmidNote(id,localDraft,{forceOverwrite:true});
      state.noteStatus[id]='saved';
      closeActionDialog();
      renderDetail();
      renderList();
      toast('已用本地草稿保存');
    }catch(err){toast(err.message)}
  };
}

function savePlasmidNote(id, note, options={}) {
  const pending=pendingNoteSaves.get(id);
  const ready=pending ? pending.catch(()=>{}) : Promise.resolve();
  const request=ready.then(async()=>{
    const currentPlasmid=state.plasmids.find(item=>item.id===id);
    const payload={note};
    if(!options.forceOverwrite&&currentPlasmid&&typeof currentPlasmid.noteRev==='number'){
      payload.expectedRev=currentPlasmid.noteRev;
    }
    const result=await api(`/api/plasmids/${id}/note`,{method:'PATCH',body:JSON.stringify(payload)});
    const plasmid=state.plasmids.find(item=>item.id===id);
    if(plasmid){
      plasmid.note=result.note;
      if(typeof result.noteRev==='number')plasmid.noteRev=result.noteRev;
    }
    if(state.noteDrafts[id]===note)delete state.noteDrafts[id];
  }).finally(()=>{
    if(pendingNoteSaves.get(id)===request)pendingNoteSaves.delete(id);
  });
  pendingNoteSaves.set(id,request);
  return request;
}

async function loadSnapshotPreview(uid){
  const req={loading:true};
  state.snapshotPreviews[uid]=req;
  let preview;
  try{preview=await api(`/api/snapshots/${uid}/preview`)}
  catch(error){preview={error:error.message}}
  if(state.snapshotPreviews[uid]!==req)return;
  state.snapshotPreviews[uid]=preview;
  if(state.activeSnapshotUid===uid&&state.view!=='history')renderDetail();
}

function openCreateSnapshotDialog(plasmidId,versionId=null){
  const p=state.plasmids.find(x=>x.id===plasmidId);
  if(!p)return;
  openActionDialog(
    '创建固定只读快照',
    `为“${p.name}”保存当前字节内容的独立只读快照。后续修改或重命名不会影响该快照。`,
    `<form class="action-form" id="create-snapshot-form">` +
      `<label>快照标签（可选）<input name="label" placeholder="例如：测序验收前快照 / 送测版本" maxlength="120"/></label>` +
      `<label>说明（可选）<input name="reason" placeholder="记录固定快照的原因或用途" maxlength="500"/></label>` +
      `<div class="dialog-buttons"><button type="button" class="button" id="cancel-action">取消</button><button type="submit" class="button button-gold">保存固定快照</button></div>` +
    `</form>`,
    'FIXED SNAPSHOT'
  );
  $('#cancel-action').onclick=closeActionDialog;
  $('#create-snapshot-form').onsubmit=async e=>{
    e.preventDefault();
    const fd=new FormData(e.target);
    try{
      await api(`/api/plasmids/${plasmidId}/snapshots`,{
        method:'POST',
        body:JSON.stringify({versionId,label:fd.get('label'),reason:fd.get('reason')})
      });
      delete state.previews[plasmidId];
      await loadPlasmids();
      renderList();
      renderDetail();
      closeActionDialog();
      toast('已创建固定快照');
    }catch(err){toast(err.message)}
  };
}

async function handleDeleteSnapshot(uid,plasmidId){
  openActionDialog(
    '删除固定快照',
    '若该快照未被验收、家谱或批次引用，将被永久移除。',
    '<div class="dialog-buttons"><button type="button" class="button" id="cancel-action">取消</button><button type="button" class="button danger-button" id="confirm-delete-snap">删除快照</button></div>',
    'CONFIRM DELETE'
  );
  $('#cancel-action').onclick=closeActionDialog;
  $('#confirm-delete-snap').onclick=async()=>{
    try{
      await api(`/api/snapshots/${uid}`,{method:'DELETE'});
      delete state.snapshotPreviews[uid];
      if(state.activeSnapshotUid===uid)state.activeSnapshotUid=null;
      delete state.previews[plasmidId];
      await loadPlasmids();
      renderList();
      renderDetail();
      closeActionDialog();
      toast('固定快照已删除');
    }catch(err){
      if(err.code==='SNAPSHOT_REFERENCED'&&err.data?.references){
        const refList=err.data.references.map(r=>`<li><strong>${esc(r.refType)}</strong> · ${esc(r.label||r.refId)}</li>`).join('');
        openActionDialog('无法删除：快照仍被引用',err.message,`<ul class="ref-block-list">${refList}</ul><div class="dialog-buttons"><button type="button" class="button button-gold" id="cancel-action">知道了</button></div>`,'REFERENCED');
        $('#cancel-action').onclick=closeActionDialog;
      }else{
        toast(err.message);
      }
    }
  };
}

function placeMapTooltip(e,map,tooltip){const rect=map.getBoundingClientRect();tooltip.style.left=`${Math.max(8,Math.min(e.clientX-rect.left+12,rect.width-tooltip.offsetWidth-8))}px`;tooltip.style.top=`${Math.max(8,e.clientY-rect.top-36)}px`}

async function loadPreview(id){
  const request={loading:true};
  state.previews[id]=request;
  let preview;
  try{preview=await api(`/api/plasmids/${id}/preview`)}catch(error){preview={error:error.message}}
  if(state.previews[id]!==request)return;
  state.previews[id]=preview;
  if(preview.metadataChanged){
    try{
      await loadPlasmids();
      if(state.previews[id]!==preview)return;
      renderList();
      toast('质粒标签、引物名称与序列索引已更新');
    }catch(error){if(state.previews[id]===preview)toast(error.message)}
  }
  if(state.previews[id]===preview&&state.selected===id&&state.view!=='history')renderDetail();
}

function selectPlasmid(id,options={}){
  const prevId=state.selected;
  const list=$('#plasmid-list');
  if(list)state.listScrollTop=list.scrollTop;
  state.selected=id;
  state.activeFeature=null;
  state.featureQuery='';
  state.primerQuery='';
  state.mapShowAll=false;
  state.activeSnapshotUid=null;
  if(!options.keepHighlight)state.highlightRange=null;
  state.mobileDetailOpen=true;
  syncNarrowPaneMode();
  const item=state.plasmids.find(p=>p.id===id);
  if(item)item.lastViewedAt=new Date().toISOString();
  if(state.view==='recent')renderList();
  else updateSelectedRowDom(prevId,id);
  renderDetail();
  api(`/api/plasmids/${id}/view`,{method:'POST',body:'{}'}).then(result=>{
    if(item)item.lastViewedAt=result.lastViewedAt;
    if(state.view==='recent')renderList();
  }).catch(err=>toast(err.message));
}

function returnToNarrowList(){
  state.mobileDetailOpen=false;
  syncNarrowPaneMode();
  const list=$('#plasmid-list');
  if(list){
    list.scrollTop=state.listScrollTop||0;
    if(_virtualState.items.length)renderVirtualSlice(true);
  }
}

function syncNarrowPaneMode(){
  const ws=$('#library-workspace');
  if(!ws)return;
  const narrow=typeof window!=='undefined'&&window.innerWidth<=960;
  ws.classList.toggle('narrow-detail-open',Boolean(narrow&&state.mobileDetailOpen&&state.selected!=null));
}

function closeMobileSidebar(){
  $('#sidebar')?.classList.remove('open');
  $('#sidebar-backdrop')?.classList.add('hidden');
  $('#sidebar-toggle')?.setAttribute('aria-expanded','false');
}

async function toggleFavorite(id){
  const item=state.plasmids.find(p=>p.id===id);
  if(!item)return;
  try{
    const result=await api(`/api/plasmids/${id}/favorite`,{method:'PATCH',body:JSON.stringify({favorite:!item.favorite})});
    item.favorite=result.favorite;
    if(state.view==='favorites'&&!item.favorite&&state.selected===id){state.selected=null;state.mobileDetailOpen=false}
    render();
    toast(item.favorite?'已收藏质粒':'已取消收藏');
  }catch(err){toast(err.message)}
}

function closeContextMenu(){const menu=$('#context-menu');if(!menu)return;menu.classList.add('hidden');menu.replaceChildren()}
function openContextMenu(event,items,onSelect){
  const menu=$('#context-menu');
  menu.innerHTML=items.map(([key,label,kind=''])=>`<button type="button" class="context-item ${kind}" role="menuitem" data-action="${key}">${esc(label)}</button>`).join('');
  menu.style.left='0px';menu.style.top='0px';menu.classList.remove('hidden');
  const rect=menu.getBoundingClientRect(),gap=8;
  const clientX=event?.clientX??(event?.currentTarget?.getBoundingClientRect?.().right??100);
  const clientY=event?.clientY??(event?.currentTarget?.getBoundingClientRect?.().bottom??100);
  menu.style.left=`${Math.max(gap,Math.min(clientX,window.innerWidth-rect.width-gap))}px`;
  menu.style.top=`${Math.max(gap,Math.min(clientY,window.innerHeight-rect.height-gap))}px`;
  menu.onclick=e=>{const button=e.target.closest('[data-action]');if(!button)return;const action=button.dataset.action;closeContextMenu();onSelect(action)};
  menu.querySelector('button')?.focus({preventScroll:true});
}
function closeActionDialog(){$('#action-modal')?.classList.add('hidden');const content=$('#action-content');if(content)content.innerHTML=''}
function openActionDialog(title,subtitle,content,eyebrow='LIBRARY ACTION'){
  closeContextMenu();
  $('#action-title').textContent=title;
  $('#action-subtitle').textContent=subtitle;
  $('#action-eyebrow').textContent=eyebrow;
  $('#action-content').innerHTML=content;
  $('#action-modal').classList.remove('hidden');
  $('#action-content button, #action-content input')?.focus();
}
function openPlasmidActions(id,event){
  const p=state.plasmids.find(x=>x.id===id);
  if(!p)return;
  openContextMenu(event,[
    ['snapgene','在 SnapGene 中打开'],
    ['compare','与其他质粒或版本比较'],
    ['history','查看该文件所有副本'],
    ['snapshot','固定当前内容为只读快照'],
    ['export','导出 .dna 文件'],
    ['rename','重命名质粒'],
    ['groups','修改质粒分组'],
    ['delete','删除质粒（移入回收站）','danger']
  ],async action=>{
    if(action==='history')openHistory(id);
    if(action==='compare'&&typeof openCompareWithTargets==='function')openCompareWithTargets({kind:'plasmid',plasmidId:id},null);
    if(action==='snapshot')openCreateSnapshotDialog(id,null);
    if(action==='export')exportSinglePlasmid(id);
    if(action==='rename')openRenamePlasmid(id);
    if(action==='groups')openPlasmidGroups(id);
    if(action==='delete')openDeletePlasmid(id);
    if(action==='snapgene'){
      if(!window.pywebview?.api?.open_in_snapgene){toast('请在桌面程序中打开 SnapGene');return}
      try{
        const result=await window.pywebview.api.open_in_snapgene(id);
        if(result.error)throw new Error(result.error);
        toast(result.method==='association'?'已用 .dna 关联程序打开':'已在 SnapGene 中打开');
      }catch(err){toast(err.message)}
    }
  });
  if(typeof attachVersionSubmenu==='function')attachVersionSubmenu(id);
}
async function exportSinglePlasmid(id){
  if(!window.pywebview?.api?.export_plasmid){toast('请在 Plasmora 桌面程序中导出');return}
  try{
    const result=await window.pywebview.api.export_plasmid(id);
    if(result.cancelled)return;
    if(result.error)throw new Error(result.error);
    toast(`已导出 ${result.name}`);
  }catch(err){toast(err.message)}
}
function openGroupActions(id,event){
  const g=state.groups.find(x=>x.id===id);
  if(!g)return;
  openContextMenu(event,[['rename','重命名分组'],['delete','删除分组','danger']],action=>{
    if(action==='rename')openRenameGroup(id);
    if(action==='delete')openDeleteGroup(id);
  });
}
function openRenamePlasmid(id){
  const p=state.plasmids.find(x=>x.id===id);
  if(!p)return;
  openActionDialog('重命名质粒','只更改仓库中的显示文件名，DNA 原件与持久条目标识保持不变。',`<form class="action-form" id="rename-plasmid-form"><input name="name" value="${esc(p.name)}" maxlength="200" required/><div class="dialog-buttons"><button type="button" class="button" id="cancel-action">取消</button><button class="button button-gold" type="submit">保存名称</button></div></form>`);
  $('#cancel-action').onclick=closeActionDialog;
  $('#rename-plasmid-form').onsubmit=async e=>{
    e.preventDefault();
    try{
      await api(`/api/plasmids/${id}`,{method:'PATCH',body:JSON.stringify({name:new FormData(e.target).get('name')})});
      await loadPlasmids();render();closeActionDialog();toast('质粒名称已更新');
    }catch(err){toast(err.message)}
  };
}
function openRenameGroup(id){
  const g=state.groups.find(x=>x.id===id);
  if(!g)return;
  openActionDialog('重命名分组','分组内的质粒不会改变。',`<form class="action-form" id="rename-group-form"><input name="name" value="${esc(g.name)}" maxlength="40" required/><div class="dialog-buttons"><button type="button" class="button" id="cancel-action">取消</button><button class="button button-gold" type="submit">保存名称</button></div></form>`);
  $('#cancel-action').onclick=closeActionDialog;
  $('#rename-group-form').onsubmit=async e=>{
    e.preventDefault();
    try{
      await api(`/api/groups/${id}`,{method:'PATCH',body:JSON.stringify({name:new FormData(e.target).get('name')})});
      await loadGroups();await loadPlasmids();render();closeActionDialog();toast('分组名称已更新');
    }catch(err){toast(err.message)}
  };
}
function openDeletePlasmid(id){
  const p=state.plasmids.find(x=>x.id===id);
  if(!p)return;
  openActionDialog('确认删除质粒',`“${p.name}”及其副本、固定快照将一起移入回收站，保留原件、备注和分组，之后可以恢复。`,`<div class="dialog-buttons"><button class="button" id="cancel-action">取消</button><button class="button danger-button" id="confirm-delete">移入回收站</button></div>`,'SECOND CONFIRMATION');
  $('#cancel-action').onclick=closeActionDialog;
  const confirm=$('#confirm-delete');
  confirm.onclick=async()=>{
    confirm.disabled=true;
    try{
      await pendingNoteSaves.get(id)?.catch(()=>{});
      await api(`/api/plasmids/${id}`,{method:'DELETE'});
      delete state.previews[id];delete state.noteDrafts[id];delete state.noteStatus[id];delete state.noteErrors[id];
      state.selectedIds.delete(id);
      invalidateVersionPreviews(id);
      if(state.selected===id){state.selected=null;state.mobileDetailOpen=false}
      await Promise.all([loadPlasmids(),loadGroups()]);render();closeActionDialog();toast('质粒已移入回收站');
    }catch(error){toast(error.message)}finally{confirm.disabled=false}
  };
}
function openDeleteGroup(id){
  const g=state.groups.find(x=>x.id===id);
  if(!g)return;
  openActionDialog('确认删除分组',`将删除“${g.name}”分组；其中的质粒仍保留在总仓库，不会删除文件。`,`<div class="dialog-buttons"><button class="button" id="cancel-action">取消</button><button class="button danger-button" id="confirm-delete">确认删除分组</button></div>`,'SECOND CONFIRMATION');
  $('#cancel-action').onclick=closeActionDialog;
  $('#confirm-delete').onclick=async()=>{
    try{
      await api(`/api/groups/${id}`,{method:'DELETE'});
      if(state.groupFilter===id)state.groupFilter=null;
      await Promise.all([loadGroups(),loadPlasmids()]);render();closeActionDialog();toast('分组已删除');
    }catch(err){toast(err.message)}
  };
}
function syncSelectAll(master,ids,selected){const count=ids.filter(id=>selected.has(id)).length;master.disabled=!ids.length;master.checked=ids.length>0&&count===ids.length;master.indeterminate=count>0&&count<ids.length}
function openPlasmidGroups(id){
  const p=state.plasmids.find(x=>x.id===id);
  if(!p)return;
  const selected=new Set(p.groupIds);
  openActionDialog('修改质粒分组',p.name,`${state.groups.length?'<label class="select-all-row"><input type="checkbox" id="groups-select-all"/><span>全选分组</span></label>':''}<div class="choice-list" id="membership-list">${state.groups.map(g=>`<label class="choice-row"><input type="checkbox" value="${g.id}" ${selected.has(g.id)?'checked':''}/><span>${esc(g.name)}</span></label>`).join('')||'<p class="subtitle">尚未创建分组。请先从侧栏新建分组。</p>'}</div><div class="dialog-buttons"><button class="button" id="cancel-action">取消</button><button class="button button-gold" id="save-memberships">保存分组</button></div>`);
  const master=$('#groups-select-all'),list=$('#membership-list');
  if(master){
    const sync=()=>syncSelectAll(master,state.groups.map(g=>g.id),new Set([...list.querySelectorAll('input:checked')].map(el=>Number(el.value))));
    master.onchange=()=>{list.querySelectorAll('input[type=checkbox]').forEach(el=>el.checked=master.checked);sync()};
    list.onchange=sync;sync();
  }
  $('#cancel-action').onclick=closeActionDialog;
  const save=$('#save-memberships');
  save.onclick=async()=>{
    save.disabled=true;
    const groupIds=[...list.querySelectorAll('input:checked')].map(el=>Number(el.value));
    try{
      await api(`/api/plasmids/${id}/groups`,{method:'POST',body:JSON.stringify({group_ids:groupIds})});
      await Promise.all([loadGroups(),loadPlasmids()]);render();closeActionDialog();toast('质粒分组已更新');
    }catch(error){toast(error.message)}finally{save.disabled=false}
  };
}
function openBatchAddToGroup(){
  const ids=[...state.selectedIds];
  if(!ids.length){toast('请先勾选质粒');return}
  if(!state.groups.length){toast('尚无分组，请先从侧栏新建分组');return}
  openActionDialog('批量加入分组',`将已选的 ${ids.length} 条质粒加入所选分组（保留原有分组关系）。`,
    `<div class="choice-list" id="batch-group-list">${state.groups.map(g=>`<label class="choice-row"><input type="checkbox" value="${g.id}"/><span>${esc(g.name)}</span></label>`).join('')}</div>` +
    `<div class="dialog-buttons"><button type="button" class="button" id="cancel-action">取消</button><button type="button" class="button button-gold" id="confirm-batch-group">确认加入</button></div>`,
    'BATCH GROUP'
  );
  $('#cancel-action').onclick=closeActionDialog;
  $('#confirm-batch-group').onclick=async()=>{
    const groupIds=[...$('#batch-group-list').querySelectorAll('input:checked')].map(el=>Number(el.value));
    if(!groupIds.length){toast('请至少选择一个分组');return}
    const btn=$('#confirm-batch-group');btn.disabled=true;
    try{
      for(const gid of groupIds){
        const existing=state.plasmids.filter(p=>(p.groupIds||[]).includes(gid)).map(p=>p.id);
        const merged=[...new Set([...existing,...ids])];
        await api(`/api/groups/${gid}/members`,{method:'POST',body:JSON.stringify({plasmid_ids:merged})});
      }
      await Promise.all([loadGroups(),loadPlasmids()]);
      render();closeActionDialog();
      toast(`已将 ${ids.length} 条质粒加入 ${groupIds.length} 个分组`);
    }catch(err){toast(err.message)}finally{btn.disabled=false}
  };
}
function openInspectSelectedModal(){
  const visibleSet=new Set(state.visibleItems.map(p=>p.id));
  const selectedItems=state.plasmids.filter(p=>state.selectedIds.has(p.id));
  const rows=selectedItems.map(p=>{
    const hidden=!visibleSet.has(p.id);
    return `<div class="trash-row"><div><strong>${esc(p.name)}</strong><small>${hidden?'当前筛选下隐藏':'当前列表可见'} · ${p.seqLength!=null?p.seqLength.toLocaleString()+' bp':'—'}</small></div><button type="button" class="button button-sm" data-unselect-one="${p.id}">移出选择</button></div>`;
  }).join('')||'<div class="no-results">当前未选中任何质粒</div>';
  openActionDialog('查看全部已选质粒',`共已选 ${selectedItems.length} 条（其中 ${selectedItems.filter(p=>!visibleSet.has(p.id)).length} 条在当前筛选条件外）。`,
    `<div class="trash-list">${rows}</div><div class="dialog-buttons"><button type="button" class="button" id="clear-all-from-modal">清空全部选择</button><button type="button" class="button button-gold" id="cancel-action">关闭</button></div>`,
    'BATCH SELECTION'
  );
  $('#cancel-action').onclick=closeActionDialog;
  $('#clear-all-from-modal').onclick=()=>{state.selectedIds.clear();closeActionDialog();renderList()};
  document.querySelectorAll('[data-unselect-one]').forEach(btn=>btn.onclick=()=>{
    state.selectedIds.delete(Number(btn.dataset.unselectOne));
    renderList();
    if(state.selectedIds.size)openInspectSelectedModal();
    else closeActionDialog();
  });
}
function openGroupPicker(id){
  const g=state.groups.find(x=>x.id===id);
  if(!g)return;
  const selected=new Set(state.plasmids.filter(p=>p.groupIds.includes(id)).map(p=>p.id));
  openActionDialog(`添加到“${g.name}”`,'从全部质粒中勾选，保存后更新这个分组。',`<input class="picker-search" id="picker-search" placeholder="搜索全部质粒…" autocomplete="off"/><label class="picker-scope"><input type="checkbox" id="picker-search-details" ${state.searchDetails?'checked':''}/><span>包含 Feature 与备注</span></label><label class="picker-scope"><input type="checkbox" id="picker-search-primers" ${state.searchPrimers?'checked':''}/><span>搜索引物名称</span></label><div class="picker-selection-actions"><label class="select-all-row"><input type="checkbox" id="picker-select-all"/><span id="picker-select-all-label">全选全部质粒</span></label><button type="button" class="button" id="picker-none">全不选</button></div><div class="picker-count" id="picker-count"></div><div class="choice-list plasmid-picker" id="picker-list"></div><div class="dialog-buttons"><button class="button" id="cancel-action">取消</button><button class="button button-gold" id="save-group-picker">保存分组</button></div>`,'SELECT PLASMIDS');
  const list=$('#picker-list'),master=$('#picker-select-all'),clear=$('#picker-none');
  let visible=[];
  function update(){syncSelectAll(master,visible.map(p=>p.id),selected);clear.disabled=!selected.size;$('#picker-count').textContent=`已选 ${selected.size} / 全部 ${state.plasmids.length}`}
  function draw(){const q=$('#picker-search').value.trim(),includeDetails=$('#picker-search-details').checked;visible=state.plasmids.filter(p=>pickerMatches(p,q,includeDetails,$('#picker-search-primers').checked));$('#picker-select-all-label').textContent=q?'全选当前搜索结果':'全选全部质粒';list.innerHTML=visible.map(p=>`<label class="choice-row"><input type="checkbox" value="${p.id}" ${selected.has(p.id)?'checked':''}/><span>${esc(p.name)}</span></label>`).join('')||'<div class="no-results">没有匹配的质粒</div>';update()}
  draw();
  $('#picker-search').oninput=draw;clear.onclick=()=>{selected.clear();draw()};$('#picker-search-details').onchange=draw;$('#picker-search-primers').onchange=draw;
  master.onchange=()=>{for(const p of visible){if(master.checked)selected.add(p.id);else selected.delete(p.id)}draw()};
  list.onchange=e=>{if(!e.target.matches('input[type=checkbox]'))return;const id=Number(e.target.value);if(e.target.checked)selected.add(id);else selected.delete(id);update()};
  $('#cancel-action').onclick=closeActionDialog;
  $('#save-group-picker').onclick=async()=>{try{await api(`/api/groups/${id}/members`,{method:'POST',body:JSON.stringify({plasmid_ids:[...selected]})});await Promise.all([loadGroups(),loadPlasmids()]);render();closeActionDialog();toast('分组质粒已更新')}catch(err){toast(err.message)}};
}
function openBulkExport(preselectedIds=null){
  const useExplicit=Array.isArray(preselectedIds)&&preselectedIds.length>0;
  const eligible=useExplicit?state.plasmids.filter(p=>preselectedIds.includes(p.id)):sortedPlasmids(filtered());
  if(!eligible.length){toast('当前列表没有可导出的质粒');return}
  const selected=new Set(eligible.map(p=>p.id));
  openActionDialog('批量导出质粒',`从${useExplicit?'已勾选':'当前列表'}的 ${eligible.length} 个质粒中选择，导出最新工作版为 ZIP 并附带 CSV 清单。`,`<input class="picker-search" id="export-search" placeholder="筛选待导出质粒…" autocomplete="off"/><div class="picker-selection-actions"><label class="select-all-row"><input type="checkbox" id="export-select-all"/><span id="export-select-label">全选列表</span></label><button type="button" class="button" id="export-none">全不选</button></div><div class="picker-count" id="export-count"></div><div class="choice-list plasmid-picker" id="export-list"></div><div class="dialog-buttons"><button class="button" id="cancel-action">取消</button><button class="button button-gold" id="save-export">选择保存位置</button></div>`,'BULK EXPORT');
  const list=$('#export-list'),master=$('#export-select-all'),clear=$('#export-none');
  let visible=[];
  function update(){syncSelectAll(master,visible.map(p=>p.id),selected);clear.disabled=!selected.size;$('#export-count').textContent=`已选 ${selected.size} / 候选 ${eligible.length}`}
  function draw(){const q=norm($('#export-search').value);visible=eligible.filter(p=>!q||norm(p.name).includes(q)||p.tags.some(t=>norm(t).includes(q))||norm(p.note).includes(q));$('#export-select-label').textContent=q?'全选当前搜索结果':'全选列表';list.innerHTML=visible.map(p=>`<label class="choice-row"><input type="checkbox" value="${p.id}" ${selected.has(p.id)?'checked':''}/><span>${esc(p.name)} <small style="color:var(--theme-muted)">(${esc(String(p.modifiedAt||p.importedAt||'').slice(0,10))})</small></span></label>`).join('')||'<div class="no-results">没有匹配的质粒</div>';update()}
  draw();
  $('#export-search').oninput=draw;clear.onclick=()=>{selected.clear();draw()};
  master.onchange=()=>{for(const p of visible){if(master.checked)selected.add(p.id);else selected.delete(p.id)}draw()};
  list.onchange=e=>{if(!e.target.matches('input[type=checkbox]'))return;const id=Number(e.target.value);if(e.target.checked)selected.add(id);else selected.delete(id);update()};
  $('#cancel-action').onclick=closeActionDialog;
  $('#save-export').onclick=async()=>{
    if(!selected.size){toast('请至少选择一个质粒');return}
    if(!window.pywebview?.api?.export_plasmids){toast('请在桌面程序中导出');return}
    const button=$('#save-export');button.disabled=true;
    try{
      const result=await window.pywebview.api.export_plasmids([...selected]);
      if(result.cancelled)return;
      if(result.error)throw new Error(result.error);
      closeActionDialog();toast(`已导出 ${result.count} 个质粒`);
    }catch(err){toast(err.message)}finally{button.disabled=false}
  };
}
function openDataTools(){openActionDialog('备份与恢复','备份包含数据库、分组、同义词、备注、固定快照及所有托管的 .dna 文件。',`<div class="data-tools"><button class="button button-gold" id="create-backup">创建完整备份</button><button class="button" id="choose-restore">从备份恢复</button></div>`,'LOCAL DATA');$('#create-backup').onclick=async()=>{if(!window.pywebview?.api?.backup_library){toast('请在桌面程序中备份');return}const button=$('#create-backup');button.disabled=true;try{const result=await window.pywebview.api.backup_library();if(result.cancelled)return;if(result.error)throw new Error(result.error);closeActionDialog();toast(`已备份 ${result.count} 个质粒`)}catch(err){toast(err.message)}finally{button.disabled=false}};$('#choose-restore').onclick=async()=>{if(!window.pywebview?.api?.choose_backup_for_restore){toast('请在桌面程序中恢复');return}const button=$('#choose-restore');button.disabled=true;try{const info=await window.pywebview.api.choose_backup_for_restore();if(info.cancelled)return;if(info.error)throw new Error(info.error);openActionDialog('确认恢复备份',`备份创建于 ${info.createdAt||'未知时间'}，包含 ${info.count} 个质粒。恢复会替换当前仓库的记录和托管文件。`,`<div class="dialog-buttons"><button class="button" id="cancel-action">取消</button><button class="button danger-button" id="confirm-restore">确认恢复</button></div>`,'CONFIRM RESTORE');$('#cancel-action').onclick=closeActionDialog;$('#confirm-restore').onclick=async()=>{const confirm=$('#confirm-restore');confirm.disabled=true;try{const result=await window.pywebview.api.restore_backup();if(result.error)throw new Error(result.error);state.previews={};state.snapshotPreviews={};state.activeSnapshotUid=null;state.noteDrafts={};state.noteStatus={};state.selected=null;state.selectedIds.clear();state.view='library';state.groupFilter=null;state.search='';$('#search').value='';await Promise.all([loadSettings(),loadPlasmids(),loadGroups(),loadSynonymClusters()]);render();renderSynonymClusters();renderThemes();closeActionDialog();toast(`已恢复 ${result.count} 个质粒`)}catch(err){toast(err.message)}finally{confirm.disabled=false}}}catch(err){toast(err.message)}finally{button.disabled=false}}}
function parseClusterTerms(value){return value.split(/[,，;；\n]+/).map(term=>term.trim()).filter(Boolean)}
function renderSynonymClusters(){const box=$('#cluster-list');if(!box)return;box.innerHTML=state.synonymClusters.map(c=>`<div class="cluster-row"><div class="cluster-terms">${c.terms.map(term=>`<span class="cluster-term">${esc(term)}</span>`).join('')}</div><div class="cluster-actions"><button class="button" data-edit-cluster="${c.id}">编辑</button><button class="delete-link" data-delete-cluster="${c.id}">删除</button></div></div>`).join('')||'<div class="no-results">尚无同义词集群</div>';box.querySelectorAll('[data-edit-cluster]').forEach(b=>b.onclick=()=>openEditSynonymCluster(Number(b.dataset.editCluster)));box.querySelectorAll('[data-delete-cluster]').forEach(b=>b.onclick=()=>openDeleteSynonymCluster(Number(b.dataset.deleteCluster)))}
function openEditSynonymCluster(id){const cluster=state.synonymClusters.find(c=>c.id===id);if(!cluster)return;openActionDialog('编辑同义词集群','同一集群中的任意词都可以搜到其他词。加入另一集群的词会合并两个集群。',`<form class="action-form" id="edit-cluster-form"><textarea name="terms" class="cluster-editor" rows="5" required>${esc(cluster.terms.join('，'))}</textarea><div class="dialog-buttons"><button type="button" class="button" id="cancel-action">取消</button><button class="button button-gold" type="submit">保存集群</button></div></form>`);$('#cancel-action').onclick=closeActionDialog;$('#edit-cluster-form').onsubmit=async e=>{e.preventDefault();try{await api(`/api/synonym-clusters/${id}`,{method:'PATCH',body:JSON.stringify({terms:parseClusterTerms(new FormData(e.target).get('terms'))})});await loadSynonymClusters();renderSynonymClusters();renderList();closeActionDialog();toast('同义词集群已更新')}catch(err){toast(err.message)}}}
function openDeleteSynonymCluster(id){const cluster=state.synonymClusters.find(c=>c.id===id);if(!cluster)return;openActionDialog('删除同义词集群',`将移除这 ${cluster.terms.length} 个词之间的搜索关联。`,`<div class="dialog-buttons"><button class="button" id="cancel-action">取消</button><button class="button danger-button" id="confirm-delete-cluster">确认删除</button></div>`);$('#cancel-action').onclick=closeActionDialog;$('#confirm-delete-cluster').onclick=async()=>{try{await api(`/api/synonym-clusters/${id}`,{method:'DELETE'});await loadSynonymClusters();renderSynonymClusters();renderList();closeActionDialog();toast('同义词集群已删除')}catch(err){toast(err.message)}}}
function renderThemes(){const box=$('#theme-grid');if(!box)return;box.innerHTML=themes.map(t=>`<button class="theme-card ${state.theme===t.id?'active':''}" data-theme-choice="${t.id}"><span class="theme-swatches">${t.swatches.map(c=>`<i style="background:${c}"></i>`).join('')}</span><strong>${esc(t.name)}</strong><small>${esc(t.note)}</small><span class="theme-selected">${state.theme===t.id?'当前使用':'应用配色'}</span></button>`).join('');box.querySelectorAll('[data-theme-choice]').forEach(b=>b.onclick=async()=>{const id=b.dataset.themeChoice;try{await api('/api/settings/theme',{method:'POST',body:JSON.stringify({theme:id})});applyTheme(id);renderThemes();toast(`已切换为“${themes.find(t=>t.id===id).name}”`)}catch(e){toast(e.message)}})}
function applyTheme(id){state.theme=themes.some(t=>t.id===id)?id:'nocturne';if(typeof document!=='undefined')document.documentElement.dataset.theme=state.theme}

function render(){
  if(state.selected&&!filtered().some(p=>p.id===state.selected)){state.selected=null;state.mobileDetailOpen=false}
  renderGroups();
  renderList();
  renderDetail();
  syncNarrowPaneMode();
  const viewNames={recombination:'重组计算',aliases:'同义词集群',settings:'设置',history:'文件副本',dedup:'全库查重',compare:'差异比较',seqsearch:'序列搜索'};
  $('#recombination-view')?.classList.toggle('hidden',state.view!=='recombination');
  if(state.view==='recombination'&&typeof ensureRecombinationFrame==='function')ensureRecombinationFrame();
  $('#crumb-current').textContent=viewNames[state.view]||groupName();
  $('#page-title').textContent=viewNames[state.view]||groupName();
  $('#add-to-group')?.classList.toggle('hidden',state.groupFilter===null||state.view!=='library');
  $('#library-view')?.classList.toggle('hidden',!['library','favorites','recent'].includes(state.view));
  $('#aliases-view')?.classList.toggle('hidden',state.view!=='aliases');
  $('#settings-view')?.classList.toggle('hidden',state.view!=='settings');
  $('#history-view')?.classList.toggle('hidden',state.view!=='history');
  $('#dedup-view')?.classList.toggle('hidden',state.view!=='dedup');
  $('#compare-view')?.classList.toggle('hidden',state.view!=='compare');
  $('#seqsearch-view')?.classList.toggle('hidden',state.view!=='seqsearch');
  const sortSel=$('#sort-order');if(sortSel)sortSel.disabled=state.view==='recent';
  document.querySelectorAll('.nav-item[data-view]').forEach(b=>b.classList.toggle('active',b.dataset.view===state.view));
  document.querySelectorAll('[data-list-mode]').forEach(b=>b.setAttribute('aria-pressed',String(b.dataset.listMode===state.listMode)));
  if(state.view==='dedup'&&typeof renderDedupView==='function')renderDedupView();
  if(state.view==='compare'&&typeof renderCompareView==='function')renderCompareView();
  if(state.view==='seqsearch'&&typeof renderSeqSearchView==='function')renderSeqSearchView();
}

async function loadPlasmids(){
  const request={},previews=state.previews;
  plasmidListRequest=request;
  const result=await api('/api/plasmids');
  if(plasmidListRequest!==request||state.previews!==previews)return;
  state.plasmids=result.plasmids;
  const validIds=new Set(state.plasmids.map(p=>p.id));
  for(const id of [...state.selectedIds])if(!validIds.has(id))state.selectedIds.delete(id);
  if(state.selected&&!validIds.has(state.selected))state.selected=null;
}
async function loadGroups(){state.groups=await api('/api/groups')}
async function loadSynonymClusters(){state.synonymClusters=await api('/api/synonym-clusters')}
async function loadIndexSummary(){
  try{
    const info=await api('/api/sequence/index-status');
    state.indexStatus=info;
    const el=$('#repo-index-text');
    if(el){
      el.textContent=info.partial
        ?`已索引 ${info.indexed}/${info.total}${info.failed?`（失败 ${info.failed}）`:''}`
        :`已全部索引 (${info.total} 条)`;
    }
  }catch(_){}
}
async function loadSettings(){
  const [storage,theme,sort,close,daily]=await Promise.all([
    api('/api/storage'),api('/api/settings/theme'),api('/api/settings/sort'),
    api('/api/settings/close_behavior'),api('/api/settings/daily_versions')
  ]);
  state.dailyVersions=daily.enabled;
  if($('#daily-versions'))$('#daily-versions').checked=daily.enabled;
  state.storage=storage;state.sortOrder=sort.sort;state.closeBehavior=close.behavior;
  if($('#repo-path'))$('#repo-path').textContent=storage.path;
  if($('#sort-order'))$('#sort-order').value=sort.sort;
  applyTheme(theme.theme);
  const radio=document.querySelector(`input[name="close-behavior"][value="${state.closeBehavior}"]`);
  if(radio)radio.checked=true;
  if(typeof localStorage!=='undefined'){
    const savedMode=localStorage.getItem('plasmora.listMode');
    if(savedMode==='card'||savedMode==='table')state.listMode=savedMode;
    const savedSplit=Number(localStorage.getItem('plasmora.splitRatio'));
    if(savedSplit>=0.25&&savedSplit<=0.72)applySplitRatio(savedSplit);
  }
}
function applySplitRatio(ratio){
  const ws=$('#library-workspace');
  if(!ws)return;
  const pct=Math.max(25,Math.min(72,ratio*100));
  ws.style.setProperty('--split-left',`${pct.toFixed(1)}%`);
}
function dragHasType(event,type){return [...(event.dataTransfer?.types||[])].includes(type)}
function dropGroupAt(target){const row=target?.closest?.('.group-row[data-group]');return row?Number(row.dataset.group):null}
function clearDropVisual(){$('#drop-overlay')?.classList.add('hidden');document.querySelectorAll('.group-row.drop-target').forEach(row=>row.classList.remove('drop-target'))}
function showDropVisual(groupId){const group=state.groups.find(item=>item.id===groupId);$('#drop-overlay-title').textContent=group?`释放以导入到“${group.name}”`:'释放以导入到总仓库';$('#drop-overlay').classList.remove('hidden');document.querySelectorAll('.group-row.drop-target').forEach(row=>row.classList.remove('drop-target'));if(group)document.querySelector(`.group-row[data-group="${group.id}"]`)?.classList.add('drop-target')}
function closeImportConflict(){$('#import-conflict-modal').classList.add('hidden');$('#import-conflict-content').innerHTML=''}
function openImportConflict(result){
  clearDropVisual();
  const {incoming,existing,sequenceMatches}=result.conflict;
  $('#import-conflict-title').textContent=`同名文件：${incoming.name}`;
  $('#import-conflict-progress').textContent=`第 ${result.position} / ${result.total} 个文件 · 请决定保留哪些内容`;
  const seqHint=sequenceMatches?.hasAny
    ?`<div class="import-seq-hint"><strong>序列识别提示：</strong>${sequenceMatches.exactMatches?.length?`与仓库中 ${sequenceMatches.exactMatches.length} 条记录序列等价（如 ${esc(sequenceMatches.exactMatches[0].name)}）`:'与仓库中已有条目存在局部相似或同名异序列'}。不会自动合并或覆盖，请自行决定保留方式。</div>`
    :'';
  $('#import-conflict-content').innerHTML=`${seqHint}<div class="conflict-records"><div class="conflict-record conflict-incoming"><strong>本次新导入的文件</strong><span>${esc(incoming.name)}</span><small>${(incoming.size/1024).toFixed(1)} KB · SHA-256 ${esc(incoming.sha256.slice(0,16))}…</small></div><div class="conflict-existing-title">仓库中已有的文件${existing.length>1?' · 请选择一条比较':''}</div>${existing.map((item,index)=>`<label class="conflict-record"><input type="radio" name="conflict-existing" value="${item.id}" ${index===0?'checked':''}/><span><strong>仓库中已有 · #${item.id}</strong><span>${esc(item.name)}</span><small>${(item.size/1024).toFixed(1)} KB · 导入于 ${esc(item.importedAt.slice(0,10))} · SHA-256 ${esc(item.sha256.slice(0,16))}…</small></span></label>`).join('')}</div><div class="conflict-options"><div><strong>保留两份</strong><p>新文件会以“(1)”“(2)”等编号存入仓库。</p><button class="button button-gold" id="conflict-copy" type="button">保留两份并自动编号</button></div><div><strong>只保留一份</strong><p>保留所选原件，或用新文件替换它。替换会保留原有分组、备注和收藏。</p><div class="conflict-choice-buttons"><button class="button" id="conflict-keep" type="button">保留仓库原件</button><button class="button danger-button" id="conflict-replace" type="button">用新文件替换</button></div></div></div><div class="dialog-buttons"><button class="button" id="conflict-cancel" type="button">停止后续导入</button></div>`;
  $('#import-conflict-modal').classList.remove('hidden');
  $('#conflict-copy').onclick=()=>resolveImportConflict('copy');
  $('#conflict-keep').onclick=()=>resolveImportConflict('keep_existing');
  $('#conflict-replace').onclick=()=>resolveImportConflict('replace');
  $('#conflict-cancel').onclick=cancelPendingImport;
  $('#conflict-copy').focus();
}
async function resolveImportConflict(action){const buttons=[...$('#import-conflict-content').querySelectorAll('button')];buttons.forEach(button=>button.disabled=true);try{const existingId=Number($('#import-conflict-content input[name="conflict-existing"]:checked')?.value)||null;const result=await window.pywebview.api.resolve_import(action,existingId);if(result.error)throw new Error(result.error);await handleImportResult(result)}catch(error){toast(error.message);buttons.forEach(button=>button.disabled=false)}}
async function cancelPendingImport(){try{const result=await window.pywebview.api.cancel_import();closeImportConflict();if(result.cancelled)return;await handleImportResult(result)}catch(error){toast(error.message)}}
async function handleImportResult(result){
  clearDropVisual();
  if(result.cancelled)return;
  if(result.error){toast(result.error);return}
  if(result.pending){openImportConflict(result);return}
  closeImportConflict();
  state.plasmids=result.plasmids;
  state.previews={};
  state.selected=null;
  state.mobileDetailOpen=false;
  state.view='library';
  state.groupFilter=result.groupId??null;
  state.search='';
  if($('#search'))$('#search').value='';
  await Promise.all([loadGroups(),loadIndexSummary()]);
  render();
  const n=result.imported.length,d=result.duplicates.length,s=result.skipped?.length||0,r=result.replaced?.length||0,g=result.grouped||0,errors=result.errors.length;
  const seqHints=result.imported.filter(item=>item.sequenceMatches?.exactMatches?.length);
  const seqNote=seqHints.length?` · 发现 ${seqHints.length} 项与已有记录序列等价（可在“全库查重”查看）`:'';
  toast(`${result.cancelledRemaining?'已停止后续导入 · ':''}导入 ${n} 个，重复 ${d} 个${s?`，保留原件 ${s} 个`:''}${r?`，替换 ${r} 个`:''}${g?`，加入分组 ${g} 个`:''}${errors?`，失败 ${errors} 个`:''}${seqNote}`);
  if(errors)console.warn('导入失败',result.errors);
}
async function initialize(){
  try{
    await Promise.all([loadSettings(),loadPlasmids(),loadGroups(),loadSynonymClusters()]);
    render();renderSynonymClusters();renderThemes();
    loadIndexSummary();
  }catch(e){
    $('#plasmid-list').innerHTML=`<div class="no-results">无法连接本机服务：${esc(e.message)}<br/>请启动 Plasmora 桌面程序。</div>`;
  }
}

$('#search').addEventListener('compositionstart',()=>{_isComposingSearch=true});
$('#search').addEventListener('compositionend',e=>{
  _isComposingSearch=false;
  state.search=e.target.value.trim();
  renderList();
  if(state.selected&&!state.visibleItems.some(p=>p.id===state.selected))state.selected=null;
  renderDetail();
});
$('#search').addEventListener('input',e=>{
  if(_isComposingSearch||e.isComposing)return;
  state.search=e.target.value.trim();
  renderList();
  if(state.selected&&!state.visibleItems.some(p=>p.id===state.selected))state.selected=null;
  renderDetail();
});
$('#search-clear')?.addEventListener('click',()=>{
  $('#search').value='';
  state.search='';
  renderList();
  renderDetail();
  $('#search').focus();
});

function refreshSearchScope(){renderList();if(state.selected&&!state.visibleItems.some(p=>p.id===state.selected))state.selected=null;renderDetail()}
$('#search-details').onchange=e=>{state.searchDetails=e.target.checked;refreshSearchScope()};
$('#search-primers').onchange=e=>{state.searchPrimers=e.target.checked;refreshSearchScope()};

// Delegated event handling on #plasmid-list (P1: zero per-row bindings)
(function bindDelegatedListEvents(){
  const list=$('#plasmid-list');
  if(!list)return;
  let dragStart=null;
  list.addEventListener('scroll',()=>{
    if(!_virtualState.items.length)return;
    if(_listScrollRaf)return;
    _listScrollRaf=requestAnimationFrame(()=>{_listScrollRaf=null;renderVirtualSlice(false)});
  },{passive:true});

  list.addEventListener('click',e=>{
    if(e.target.closest('#reset-search-filters')){
      $('#search').value='';state.search='';state.groupFilter=null;state.view='library';render();return;
    }
    if(e.target.closest('#expand-search-scope')){
      state.searchDetails=true;state.searchPrimers=true;
      $('#search-details').checked=true;$('#search-primers').checked=true;
      refreshSearchScope();return;
    }
    const favBtn=e.target.closest('[data-favorite]');
    if(favBtn){e.stopPropagation();toggleFavorite(Number(favBtn.dataset.favorite));return}
    const moreBtn=e.target.closest('[data-more-actions]');
    if(moreBtn){e.stopPropagation();openPlasmidActions(Number(moreBtn.dataset.moreActions),e);return}
    if(e.target.closest('[data-no-preview]')||e.target.matches('.row-select-cb'))return;
    const row=e.target.closest('[data-id]');
    if(!row)return;
    closeContextMenu();
    selectPlasmid(Number(row.dataset.id));
  });

  list.addEventListener('change',e=>{
    const cb=e.target.closest('.row-select-cb');
    if(!cb)return;
    const id=Number(cb.dataset.selectId);
    if(cb.checked)state.selectedIds.add(id);
    else state.selectedIds.delete(id);
    cb.closest('[data-id]')?.classList.toggle('is-checked',cb.checked);
    updateBatchBar(state.visibleItems);
  });

  list.addEventListener('contextmenu',e=>{
    const row=e.target.closest('[data-id]');
    if(!row)return;
    e.preventDefault();
    openPlasmidActions(Number(row.dataset.id),e);
  });

  list.addEventListener('mousedown',e=>{
    if(e.button!==0||e.target.closest('[data-no-preview], .favorite-toggle, .row-more-btn, input'))return;
    const row=e.target.closest('[data-id]');
    if(!row)return;
    row.draggable=Boolean(e.shiftKey);
    dragStart=e.shiftKey?null:{x:e.clientX,y:e.clientY,id:Number(row.dataset.id),row};
  });

  list.addEventListener('mousemove',e=>{
    if(!dragStart||!(e.buttons&1))return;
    if(Math.hypot(e.clientX-dragStart.x,e.clientY-dragStart.y)<8)return;
    const id=dragStart.id;
    dragStart=null;
    if(!window.pywebview?.api?.start_file_drag){toast('请在桌面程序中拖出质粒');return}
    window.pywebview.api.start_file_drag(id).then(result=>{if(result.error)toast(result.error)}).catch(error=>toast(error.message));
  });

  list.addEventListener('mouseup',()=>{
    if(dragStart?.row)dragStart.row.draggable=false;
    dragStart=null;
  });

  list.addEventListener('dragstart',e=>{
    const row=e.target.closest('[data-id]');
    if(!row)return;
    const p=state.plasmids.find(x=>x.id===Number(row.dataset.id));
    if(!p)return;
    e.dataTransfer.effectAllowed='copy';
    e.dataTransfer.setData('application/x-plasmora-id',String(p.id));
  });

  list.addEventListener('dragend',e=>{
    const row=e.target.closest('[data-id]');
    if(row)row.draggable=false;
    dragStart=null;
    clearDropVisual();
  });
})();

// List mode toggle & batch selection bar wiring
document.querySelectorAll('[data-list-mode]').forEach(btn=>btn.onclick=()=>{
  const mode=btn.dataset.listMode;
  if(mode!=='table'&&mode!=='card')return;
  state.listMode=mode;
  if(typeof localStorage!=='undefined')localStorage.setItem('plasmora.listMode',mode);
  document.querySelectorAll('[data-list-mode]').forEach(b=>b.setAttribute('aria-pressed',String(b.dataset.listMode===mode)));
  const list=$('#plasmid-list');
  if(list)list.scrollTop=0;
  renderList();
});

$('#table-master-select')?.addEventListener('change',e=>{
  for(const p of state.visibleItems){
    if(e.target.checked)state.selectedIds.add(p.id);
    else state.selectedIds.delete(p.id);
  }
  renderList();
});
$('#batch-select-visible')?.addEventListener('click',()=>{
  for(const p of state.visibleItems)state.selectedIds.add(p.id);
  renderList();
});
$('#batch-deselect-visible')?.addEventListener('click',()=>{
  for(const p of state.visibleItems)state.selectedIds.delete(p.id);
  renderList();
});
$('#batch-clear-all')?.addEventListener('click',()=>{
  state.selectedIds.clear();
  renderList();
});
$('#batch-inspect-selected')?.addEventListener('click',openInspectSelectedModal);
$('#batch-add-group')?.addEventListener('click',openBatchAddToGroup);
$('#batch-export')?.addEventListener('click',()=>openBulkExport([...state.selectedIds]));
$('#batch-compare')?.addEventListener('click',()=>{
  const ids=[...state.selectedIds];
  if(typeof openCompareWithTargets!=='function')return;
  if(ids.length>=2){
    openCompareWithTargets({kind:'plasmid',plasmidId:ids[0]},{kind:'plasmid',plasmidId:ids[1]});
  }else if(ids.length===1){
    openCompareWithTargets({kind:'plasmid',plasmidId:ids[0]},null);
  }
});
$('#batch-recomb')?.addEventListener('click',async()=>{
  const ids=[...state.selectedIds];
  if(!ids.length)return;
  if(typeof openRecombinationWithIds==='function'){
    openRecombinationWithIds(ids);
  }else{
    $('#bulk-recombination')?.click();
  }
});

// Resizable split pane (U2)
(function bindPaneSplitter(){
  const splitter=$('#pane-splitter');
  const ws=$('#library-workspace');
  if(!splitter||!ws)return;
  let dragging=false;
  splitter.addEventListener('pointerdown',e=>{
    if(window.innerWidth<=960)return;
    dragging=true;
    splitter.setPointerCapture(e.pointerId);
    document.body.classList.add('is-resizing-pane');
  });
  splitter.addEventListener('pointermove',e=>{
    if(!dragging)return;
    const rect=ws.getBoundingClientRect();
    if(rect.width<=0)return;
    const ratio=Math.max(0.28,Math.min(0.68,(e.clientX-rect.left)/rect.width));
    applySplitRatio(ratio);
  });
  function stopDrag(){
    if(!dragging)return;
    dragging=false;
    document.body.classList.remove('is-resizing-pane');
    const val=parseFloat(ws.style.getPropertyValue('--split-left'));
    if(!Number.isNaN(val)&&typeof localStorage!=='undefined'){
      localStorage.setItem('plasmora.splitRatio',String(val/100));
    }
  }
  splitter.addEventListener('pointerup',stopDrag);
  splitter.addEventListener('pointercancel',stopDrag);
})();

// Narrow-screen sidebar drawer & Repo popover (U2)
$('#sidebar-toggle')?.addEventListener('click',()=>{
  const sb=$('#sidebar');
  const open=!sb.classList.contains('open');
  sb.classList.toggle('open',open);
  $('#sidebar-backdrop')?.classList.toggle('hidden',!open);
  $('#sidebar-toggle').setAttribute('aria-expanded',String(open));
});
$('#sidebar-close')?.addEventListener('click',closeMobileSidebar);
$('#sidebar-backdrop')?.addEventListener('click',closeMobileSidebar);
$('#repo-menu-toggle')?.addEventListener('click',e=>{
  e.stopPropagation();
  const pop=$('#repo-popover');
  const open=pop.classList.contains('hidden');
  pop.classList.toggle('hidden',!open);
  $('#repo-menu-toggle').setAttribute('aria-expanded',String(open));
  if(open)loadIndexSummary();
});
$('#open-dedup-quick')?.addEventListener('click',()=>{
  $('#repo-popover')?.classList.add('hidden');
  state.view='dedup';state.groupFilter=null;render();
});
$('#open-seq-search')?.addEventListener('click',()=>{
  state.view='seqsearch';state.groupFilter=null;render();
});
window.addEventListener('resize',()=>{
  closeContextMenu();
  syncNarrowPaneMode();
  if(_virtualState.items.length)renderVirtualSlice(true);
});

$('#import-plasmids').onclick=async()=>{if(!window.pywebview?.api?.import_plasmids){toast('请从 Plasmora 桌面程序导入文件');return}const b=$('#import-plasmids');b.disabled=true;try{await handleImportResult(await window.pywebview.api.import_plasmids())}catch(e){toast(e.message)}finally{b.disabled=false}};
$('#choose-storage').onclick=async()=>{
  $('#repo-popover')?.classList.add('hidden');
  if(!window.pywebview?.api?.choose_storage_directory){toast('请从 Plasmora 桌面程序更改存储位置');return}
  try{const result=await window.pywebview.api.choose_storage_directory();if(result.cancelled)return;if(result.error)throw new Error(result.error);state.storage={path:result.path};$('#repo-path').textContent=result.path;toast(`存储位置已更新，迁移 ${result.moved} 个文件`)}catch(e){toast(e.message)}
};
$('#backup-tools').onclick=openDataTools;
$('#bulk-export').onclick=()=>openBulkExport(state.selectedIds.size?[...state.selectedIds]:null);
document.querySelectorAll('input[name="close-behavior"]').forEach(input=>input.onchange=async()=>{const previous=state.closeBehavior;try{const result=await api('/api/settings/close_behavior',{method:'POST',body:JSON.stringify({behavior:input.value})});state.closeBehavior=result.behavior;toast('关闭方式已保存')}catch(error){state.closeBehavior=previous;document.querySelector(`input[name="close-behavior"][value="${previous}"]`).checked=true;toast(error.message)}});
window.plasmoraShowCloseChoice=()=>{$('#remember-close-choice').checked=false;$('#close-choice-modal').classList.remove('hidden');$('#close-to-tray').focus()};
$('#cancel-close-choice').onclick=()=>$('#close-choice-modal').classList.add('hidden');
for(const [selector,behavior] of [['#close-to-tray','tray'],['#close-quit','quit']])$(selector).onclick=async()=>{const remember=$('#remember-close-choice').checked;if(!window.pywebview?.api?.resolve_close){toast('请在桌面程序中操作');return}try{const result=await window.pywebview.api.resolve_close(behavior,remember);if(result.error)throw new Error(result.error);if(remember){state.closeBehavior=behavior;document.querySelector(`input[name="close-behavior"][value="${behavior}"]`).checked=true}$('#close-choice-modal').classList.add('hidden')}catch(error){toast(error.message)}};
document.querySelectorAll('.nav-item[data-view]').forEach(b=>b.onclick=()=>{closeMobileSidebar();state.view=b.dataset.view;state.groupFilter=null;state.mobileDetailOpen=false;render()});
$('#add-group').onclick=()=>$('#modal').classList.remove('hidden');
$('#close-modal').onclick=()=>$('#modal').classList.add('hidden');
$('#modal').onclick=e=>{if(e.target.id==='modal')$('#modal').classList.add('hidden')};
$('#group-form').onsubmit=async e=>{e.preventDefault();const name=new FormData(e.target).get('name');try{await api('/api/groups',{method:'POST',body:JSON.stringify({name})});await loadGroups();state.groupFilter=null;state.view='library';e.target.reset();$('#modal').classList.add('hidden');render();toast('分组已创建')}catch(err){toast(err.message)}};
$('#cluster-form').onsubmit=async e=>{e.preventDefault();try{const terms=parseClusterTerms(new FormData(e.target).get('terms'));await api('/api/synonym-clusters',{method:'POST',body:JSON.stringify({terms})});await loadSynonymClusters();e.target.reset();renderSynonymClusters();renderList();toast('同义词集群已保存')}catch(err){toast(err.message)}};
$('#sort-order').onchange=async e=>{const previous=state.sortOrder;state.sortOrder=e.target.value;renderList();try{await api('/api/settings/sort',{method:'POST',body:JSON.stringify({sort:state.sortOrder})})}catch(err){state.sortOrder=previous;e.target.value=previous;renderList();toast(err.message)}};
initialize();
$('#add-to-group').onclick=()=>{if(state.groupFilter!==null)openGroupPicker(state.groupFilter)};
$('#close-action').onclick=closeActionDialog;
$('#action-modal').onclick=e=>{if(e.target.id==='action-modal')closeActionDialog()};
document.addEventListener('pointerdown',e=>{
  if(!$('#context-menu').contains(e.target))closeContextMenu();
  const pop=$('#repo-popover'),btn=$('#repo-menu-toggle');
  if(pop&&!pop.classList.contains('hidden')&&!pop.contains(e.target)&&!btn?.contains(e.target)){
    pop.classList.add('hidden');btn?.setAttribute('aria-expanded','false');
  }
});
document.addEventListener('scroll',closeContextMenu,true);
window.addEventListener('blur',closeContextMenu);

// Unified keyboard shortcuts (Section 5.4)
document.addEventListener('keydown',e=>{
  if(e.isComposing)return;
  if(e.key==='Escape'){
    if(!$('#import-conflict-modal').classList.contains('hidden')){cancelPendingImport();e.preventDefault();return}
    const menu=$('#context-menu');
    if(!menu.classList.contains('hidden')){closeContextMenu();e.preventDefault();return}
    const pop=$('#repo-popover');
    if(pop&&!pop.classList.contains('hidden')){pop.classList.add('hidden');$('#repo-menu-toggle')?.setAttribute('aria-expanded','false');e.preventDefault();return}
    if(!$('#modal').classList.contains('hidden')){$('#modal').classList.add('hidden');e.preventDefault();return}
    if(!$('#close-choice-modal').classList.contains('hidden')){$('#close-choice-modal').classList.add('hidden');e.preventDefault();return}
    closeActionDialog();
    return;
  }
  const menu=$('#context-menu');
  if(!menu.classList.contains('hidden')&&(e.key==='ArrowDown'||e.key==='ArrowUp')){
    const buttons=[...menu.querySelectorAll('button')],index=buttons.indexOf(document.activeElement);
    buttons[(index+(e.key==='ArrowDown'?1:buttons.length-1))%buttons.length]?.focus();
    e.preventDefault();return;
  }
  if((e.ctrlKey||e.metaKey)&&e.key.toLowerCase()==='f'){
    if(['library','favorites','recent'].includes(state.view)){
      const s=$('#search');
      if(s){e.preventDefault();s.focus();s.select()}
    }
    return;
  }
  if((e.ctrlKey||e.metaKey)&&e.key.toLowerCase()==='s'){
    const saveBtn=$('#save-note');
    if(saveBtn&&!saveBtn.disabled&&state.selected!=null&&Object.hasOwn(state.noteDrafts,state.selected)){
      e.preventDefault();saveBtn.click();
    }
    return;
  }
  const inInput=Boolean(e.target?.closest?.('input, textarea, select, [contenteditable]'));
  const modalOpen=!$('#action-modal').classList.contains('hidden')||!$('#modal').classList.contains('hidden')||!$('#import-conflict-modal').classList.contains('hidden');
  if(inInput||modalOpen||!['library','favorites','recent'].includes(state.view))return;
  if(e.key==='ArrowDown'||e.key==='ArrowUp'){
    const items=state.visibleItems;
    if(!items.length)return;
    e.preventDefault();
    const idx=items.findIndex(p=>p.id===state.selected);
    const nextIdx=idx===-1?0:Math.max(0,Math.min(items.length-1,idx+(e.key==='ArrowDown'?1:-1)));
    selectPlasmid(items[nextIdx].id);
    const list=$('#plasmid-list');
    if(list&&_virtualState.items.length){
      const targetTop=nextIdx*_virtualState.rowHeight;
      if(targetTop<list.scrollTop||targetTop+_virtualState.rowHeight>list.scrollTop+list.clientHeight){
        list.scrollTop=Math.max(0,targetTop-list.clientHeight/3);
        renderVirtualSlice(true);
      }
    }else{
      list?.querySelector(`[data-id="${items[nextIdx].id}"]`)?.scrollIntoView?.({block:'nearest'});
    }
  }else if(e.key===' '&&state.selected!=null){
    e.preventDefault();
    if(state.selectedIds.has(state.selected))state.selectedIds.delete(state.selected);
    else state.selectedIds.add(state.selected);
    const row=$('#plasmid-list')?.querySelector(`[data-id="${state.selected}"]`);
    if(row){
      const checked=state.selectedIds.has(state.selected);
      row.classList.toggle('is-checked',checked);
      const cb=row.querySelector('.row-select-cb');
      if(cb)cb.checked=checked;
    }
    updateBatchBar(state.visibleItems);
  }
});

window.plasmoraDropGroupId=null;
window.plasmoraDropCompleted=handleImportResult;
$('#close-import-conflict').onclick=cancelPendingImport;
$('#import-conflict-modal').onclick=event=>{if(event.target.id==='import-conflict-modal')cancelPendingImport()};
document.addEventListener('dragenter',event=>{if(dragHasType(event,'Files'))showDropVisual(dropGroupAt(event.target))},true);
document.addEventListener('dragover',event=>{const groupId=dropGroupAt(event.target);if(dragHasType(event,'Files')){event.preventDefault();event.dataTransfer.dropEffect='copy';window.plasmoraDropGroupId=groupId;showDropVisual(groupId)}else if(dragHasType(event,'application/x-plasmora-id')){clearDropVisual();if(groupId!==null){event.preventDefault();event.dataTransfer.dropEffect='copy';document.querySelector(`.group-row[data-group="${groupId}"]`)?.classList.add('drop-target')}}},true);
document.addEventListener('dragleave',event=>{if(!event.relatedTarget)clearDropVisual()},true);
document.addEventListener('drop',async event=>{const groupId=dropGroupAt(event.target);if(dragHasType(event,'Files')){event.preventDefault();window.plasmoraDropGroupId=groupId;clearDropVisual();return}const id=Number(event.dataTransfer?.getData('application/x-plasmora-id'));if(!id)return;event.preventDefault();clearDropVisual();if(groupId===null)return;try{await api(`/api/groups/${groupId}/plasmids`,{method:'POST',body:JSON.stringify({plasmid_id:id})});await Promise.all([loadGroups(),loadPlasmids()]);render();toast('已加入分组')}catch(error){toast(error.message)}},true);

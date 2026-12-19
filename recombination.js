/* The calculator has its own document so its imported styles and dialogs stay
   inside the workbench. The iframe is kept alive when changing library views. */
function ensureRecombinationFrame() {
  const frame = $('#recombination-frame');
  if (!frame.getAttribute('src')) frame.src = '/recombination/index.html?v=0.10.3';
  return frame;
}

async function openRecombinationPicker(eligible = state.plasmids, preselect = false) {
  if (!eligible.length) { toast('请先导入质粒，再进行重组计算'); return; }
  const selected = new Set(preselect ? eligible.slice(0, 100).map(p => p.id) : []);
  openActionDialog('选择要计算的质粒',
    '每个质粒读取当前最新副本，独立计算一组。每批最多 100 个；相同文件再次添加会保留浓度。',
    `<input class="picker-search" id="assembly-search" placeholder="搜索名称、Feature、备注或引物…" autocomplete="off"/>
     <div class="picker-selection-actions">
       <label class="select-all-row"><input type="checkbox" id="assembly-all"/><span>全选当前搜索结果</span></label>
       <button type="button" class="button" id="assembly-none">全不选</button>
     </div>
     <div class="picker-count" id="assembly-count"></div><div class="choice-list plasmid-picker" id="assembly-list"></div>
     <p id="assembly-error" role="alert"></p>
     <div class="dialog-buttons"><button class="button" id="assembly-cancel">取消</button><button class="button button-gold" id="assembly-add">添加到计算批次</button></div>`, 'BATCH ASSEMBLY');
  const list = $('#assembly-list'), master = $('#assembly-all'), clear = $('#assembly-none');
  let visible = [];
  let adding = false;
  function update() {
    syncSelectAll(master, visible.map(p => p.id), selected);
    $('#assembly-count').textContent = `已选 ${selected.size} / ${eligible.length} 个质粒（每批最多 100 个）`;
    clear.disabled = adding || !selected.size;
    $('#assembly-add').disabled = adding || !selected.size || selected.size > 100;
  }
  function draw() {
    const q = $('#assembly-search').value.trim();
    visible = sortedPlasmids(eligible.filter(p => pickerMatches(p, q, true, true)));
    list.innerHTML = visible.map(p => `<label class="choice-row"><input type="checkbox" value="${p.id}" ${selected.has(p.id) ? 'checked' : ''}/><span>${esc(p.name)}</span></label>`).join('') || '<div class="no-results">没有匹配的质粒</div>';
    update();
  }
  $('#assembly-search').oninput = draw;
  clear.onclick = () => {
    selected.clear();
    $('#assembly-error').textContent = '';
    draw();
  };
  master.onchange = () => {
    if (master.checked && new Set([...selected, ...visible.map(p => p.id)]).size > 100) {
      $('#assembly-error').textContent = '每批最多 100 个，请缩小搜索范围或分批添加。'; update(); return;
    }
    visible.forEach(p => master.checked ? selected.add(p.id) : selected.delete(p.id)); draw();
  };
  list.onchange = event => {
    if (!event.target.matches('input[type=checkbox]')) return;
    const id = Number(event.target.value);
    event.target.checked ? selected.add(id) : selected.delete(id); update();
  };
  $('#assembly-cancel').onclick = closeActionDialog;
  $('#assembly-add').onclick = async () => {
    const button = $('#assembly-add');
    if (adding || !selected.size || selected.size > 100) return;
    adding = true;
    update();
    $('#assembly-error').textContent = '正在读取所选质粒的序列和引物…';
    try {
      const result = await api('/api/recombination/import', {method: 'POST', body: JSON.stringify({plasmid_ids: [...selected]})});
      closeActionDialog();
      state.view = 'recombination'; render();
      const frame = ensureRecombinationFrame();
      const apply = () => {
        if (frame.contentWindow.acceptLibraryBatch) frame.contentWindow.acceptLibraryBatch(result);
        else frame.addEventListener('load', () => frame.contentWindow.acceptLibraryBatch(result), {once: true});
      };
      apply();
    } catch (error) {
      if ($('#assembly-add') === button) {
        $('#assembly-error').textContent = error.message;
        adding = false;
        update();
      }
      else toast(error.message);
    }
  };
  draw();
}

function openRecombinationWithIds(ids) {
  const idSet = new Set(ids || []);
  const subset = state.plasmids.filter(p => idSet.has(p.id));
  openRecombinationPicker(subset.length ? subset : sortedPlasmids(filtered()), true);
}

$('#bulk-recombination').onclick = () => {
  if (state.selectedIds?.size) {
    openRecombinationWithIds([...state.selectedIds]);
  } else {
    openRecombinationPicker(sortedPlasmids(filtered()), true);
  }
};

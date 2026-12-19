/* Plasmora v0.11 Sequence Tools UI:
 * - A1: Read-only Library Deduplication & Sequence Index Manager
 * - A2: Pairwise Plasmid / Version / Fixed Snapshot Diff + CSV Export + Map Jump
 * - A3: Library DNA, Protein (CDS & 6-frame), and Primer Sequence Search + Map Jump
 */

const seqToolsState = {
  dedupReport: null,
  dedupLoading: false,
  dedupPollTimer: null,
  compareRef: { kind: 'plasmid', plasmidId: null, versionId: null, snapshotUid: null },
  compareQry: { kind: 'plasmid', plasmidId: null, versionId: null, snapshotUid: null },
  compareCdsIndex: null,
  compareGeneticCode: 1,
  compareResult: null,
  compareLoading: false,
  compareError: '',
  versionOptionsCache: {},
  searchMode: 'dna',
  searchQuery: '',
  searchIncludeHistory: false,
  searchIncludeSixFrame: false,
  searchGeneticCode: 1,
  searchResult: null,
  searchError: '',
  searchLoading: false,
};

const RELATION_LABELS = {
  identical_file: { text: '文件完全相同', cls: 'rel-exact' },
  identical_sequence_diff_annotation: { text: '序列相同 · 注释不同', cls: 'rel-seq' },
  identical_sequence_diff_topology: { text: '序列相同 · 拓扑不同', cls: 'rel-warn' },
  circular_shifted: { text: '环状起点不同', cls: 'rel-shift' },
  reverse_complement: { text: '反向互补', cls: 'rel-rc' },
  same_name_diff_sequence: { text: '同名异序列', cls: 'rel-danger' },
  local_similar: { text: '局部相似', cls: 'rel-similar' },
};

function renderRelationBadges(relations, details = {}) {
  return (relations || []).map(rel => {
    const meta = RELATION_LABELS[rel] || { text: rel, cls: 'rel-seq' };
    let extra = '';
    if (rel === 'circular_shifted' && details?.shiftOffset) {
      extra = ` (+${details.shiftOffset} bp)`;
    }
    return `<span class="rel-badge ${meta.cls}">${esc(meta.text + extra)}</span>`;
  }).join('');
}

// ---------------------------------------------------------------------------
// Jump to Coordinate on Map (shared by A2 Diff & A3 Sequence Search)
// ---------------------------------------------------------------------------

async function jumpToCoordinate(target, start, end, label = '') {
  if (!target) return;
  const range = (start >= 1 && end >= 1) ? { start: Number(start), end: Number(end), label } : null;
  state.previewMode = 'plasmid';
  if (target.kind === 'snapshot' && target.snapshotUid) {
    if (target.plasmidId && state.plasmids.some(p => p.id === target.plasmidId)) {
      state.view = 'library';
      state.groupFilter = null;
      state.selected = target.plasmidId;
      state.activeSnapshotUid = target.snapshotUid;
      state.highlightRange = range;
      state.mobileDetailOpen = true;
      render();
      return;
    }
  }
  if (target.kind === 'version' && target.plasmidId && target.versionId && target.versionId !== 0) {
    state.highlightRange = range;
    await openHistory(target.plasmidId, target.versionId);
    state.highlightRange = range;
    renderDetail();
    return;
  }
  if (target.plasmidId && state.plasmids.some(p => p.id === target.plasmidId)) {
    state.view = 'library';
    state.groupFilter = null;
    state.search = '';
    const searchEl = $('#search');
    if (searchEl) searchEl.value = '';
    state.highlightRange = range;
    render();
    selectPlasmid(target.plasmidId, { keepHighlight: true });
    return;
  }
  toast('无法定位到对应条目，可能已被删除');
}

// ---------------------------------------------------------------------------
// A1: Deduplication & Sequence Index View
// ---------------------------------------------------------------------------

async function loadDedupReport(ensure = false) {
  seqToolsState.dedupLoading = true;
  renderDedupMarkup();
  try {
    seqToolsState.dedupReport = await api(`/api/sequence/dedup?similar=1${ensure ? '&ensure=1' : ''}`);
    if (seqToolsState.dedupReport?.indexStatus?.job?.running) {
      scheduleDedupPoll();
    }
  } catch (err) {
    seqToolsState.dedupReport = { error: err.message };
  } finally {
    seqToolsState.dedupLoading = false;
    renderDedupMarkup();
  }
}

function scheduleDedupPoll() {
  clearTimeout(seqToolsState.dedupPollTimer);
  seqToolsState.dedupPollTimer = setTimeout(async () => {
    if (state.view !== 'dedup') return;
    try {
      const status = await api('/api/sequence/index-status');
      if (seqToolsState.dedupReport && !seqToolsState.dedupReport.error) {
        seqToolsState.dedupReport.indexStatus = status;
      }
      renderDedupMarkup();
      if (status.job?.running) {
        scheduleDedupPoll();
      } else {
        await loadPlasmids();
        await loadDedupReport(false);
      }
    } catch (_) {}
  }, 700);
}

async function startSequenceReindex(opts = {}) {
  try {
    await api('/api/sequence/reindex', { method: 'POST', body: JSON.stringify(opts) });
    toast('已在后台启动序列索引更新');
    scheduleDedupPoll();
    const status = await api('/api/sequence/index-status');
    if (seqToolsState.dedupReport && !seqToolsState.dedupReport.error) {
      seqToolsState.dedupReport.indexStatus = status;
    }
    renderDedupMarkup();
  } catch (err) {
    toast(err.message);
  }
}

function renderDedupView() {
  if (!seqToolsState.dedupReport && !seqToolsState.dedupLoading) {
    loadDedupReport(false);
  } else {
    renderDedupMarkup();
  }
}

function renderDedupMarkup() {
  const box = $('#dedup-content');
  if (!box) return;
  if (seqToolsState.dedupLoading && !seqToolsState.dedupReport) {
    box.innerHTML = '<div class="loading">正在分析全库序列指纹与相似关系…</div>';
    return;
  }
  const rep = seqToolsState.dedupReport;
  if (!rep) {
    box.innerHTML = '<div class="no-results">点击右上角“刷新查重报告”开始分析。</div>';
    return;
  }
  if (rep.error) {
    box.innerHTML = `<div class="no-results">查重报告加载失败：${esc(rep.error)}</div>`;
    return;
  }

  const idx = rep.indexStatus || {};
  const job = idx.job || {};
  $('#dedup-reindex-cancel')?.classList.toggle('hidden', !job.running);

  const indexBanner =
    `<section class="tool-card glass-panel">` +
      `<div class="tool-card-head">` +
        `<div>` +
          `<h3>序列索引状态</h3>` +
          `<p class="subtitle">已索引 <strong>${idx.indexed ?? 0}</strong> / 共 ${idx.total ?? 0} 条` +
            `${idx.pending ? ` · 未处理 ${idx.pending} 条` : ''}` +
            `${idx.failed ? ` · 失败 ${idx.failed} 条` : ''}` +
            `${job.running ? ` · 后台构建中 (${job.processed}/${job.total})` : ''}</p>` +
        `</div>` +
        `<div class="tool-card-actions">` +
          `${idx.failed ? '<button type="button" class="button button-sm" id="dedup-retry-failed">仅重试失败项</button>' : ''}` +
        `</div>` +
      `</div>` +
      `${job.running ? `<progress class="inline-progress" max="${Math.max(1, job.total)}" value="${job.processed}"></progress>` : ''}` +
      `${idx.partial && !job.running ? '<div class="warn-strip">当前存在未建立或失败的序列索引，查重报告仅覆盖已索引条目。点击“补全未索引”即可增量完成。</div>' : ''}` +
      `${(idx.failedItems || []).length ? `<details class="failed-details"><summary>查看 ${idx.failedItems.length} 条索引失败原因</summary><ul>${idx.failedItems.map(f => `<li><strong>${esc(f.name)}</strong>：${esc(f.error)}</li>`).join('')}</ul></details>` : ''}` +
    `</section>`;

  const s = rep.summary || {};
  const summaryRow =
    `<div class="stat-strip">` +
      `<div class="stat-tile"><strong>${s.exactGroupCount || 0}</strong><span>序列等价候选组</span></div>` +
      `<div class="stat-tile ${s.sameNameDiffCount ? 'is-danger' : ''}"><strong>${s.sameNameDiffCount || 0}</strong><span>同名异序列提醒</span></div>` +
      `<div class="stat-tile"><strong>${s.similarPairCount || 0}</strong><span>局部相似候选对</span></div>` +
      `<div class="stat-tile"><strong>${s.unconfirmedTopologyCount || 0}</strong><span>拓扑待确认</span></div>` +
      `<div class="stat-tile"><strong>${s.ambiguousCount || 0}</strong><span>含模糊碱基条目</span></div>` +
    `</div>`;

  // 1. Same name, different sequence (high priority alert)
  const sameNameSection = (rep.sameNameDiffSequence || []).length
    ? `<section class="tool-card glass-panel">` +
        `<div class="tool-card-head"><div><h3>同名异序列（高优先核对）</h3><p class="subtitle">以下记录使用相同文件名但 DNA 序列不同，建议比较差异并区分命名。</p></div></div>` +
        rep.sameNameDiffSequence.map(grp =>
          `<div class="dedup-group">` +
            `<div class="dedup-group-head"><strong>${esc(grp.name)}</strong><span class="rel-badge rel-danger">同名异序列 · ${grp.members.length} 条</span></div>` +
            grp.pairs.map(pair =>
              `<div class="dedup-pair-row">` +
                `<div><span>#${pair.leftId} ${esc(pair.leftName)} (${pair.leftLength.toLocaleString()} bp)</span> ⇄ <span>#${pair.rightId} ${esc(pair.rightName)} (${pair.rightLength.toLocaleString()} bp)</span></div>` +
                `<div class="dedup-pair-actions"><button type="button" class="button button-sm button-gold" data-dedup-compare="${pair.leftId}:${pair.rightId}">⇄ 对比差异</button></div>` +
              `</div>`
            ).join('') +
          `</div>`
        ).join('') +
      `</section>`
    : '';

  // 2. Exact canonical groups
  const exactSection =
    `<section class="tool-card glass-panel">` +
      `<div class="tool-card-head"><div><h3>序列等价候选组（完全相同 / 仅注释不同 / 环状起点不同 / 反向互补）</h3><p class="subtitle">保持独立条目与历史原件，不自动合并或删除；点击“对比差异”可查看逐项区别。</p></div></div>` +
      ((rep.exactGroups || []).length
        ? rep.exactGroups.map(grp =>
            `<div class="dedup-group">` +
              `<div class="dedup-group-head">` +
                `<div><strong>${grp.length.toLocaleString()} bp · ${grp.circular ? '环状' : '线性'}</strong> · ${grp.members.length} 条记录 ${grp.hasAmbiguous ? '<span class="rel-badge rel-warn">含模糊碱基</span>' : ''}</div>` +
                `<div class="rel-badges">${renderRelationBadges(grp.relations)}</div>` +
              `</div>` +
              `<div class="dedup-members">${grp.members.map(m =>
                `<span class="dedup-member-chip"><button type="button" class="link-btn" data-dedup-open="${m.id}">#${m.id} ${esc(m.name)}</button><small>${esc(String(m.importedAt || '').slice(0, 10))}</small></span>`
              ).join('')}</div>` +
              `<div class="dedup-pairs">${grp.pairs.map(pair =>
                `<div class="dedup-pair-row">` +
                  `<div class="dedup-pair-info"><span>${esc(pair.leftName)}</span> ⇄ <span>${esc(pair.rightName)}</span> ${renderRelationBadges(pair.relations, pair.details)}</div>` +
                  `<div class="dedup-pair-actions"><button type="button" class="button button-sm" data-dedup-compare="${pair.leftId}:${pair.rightId}">⇄ 对比差异</button></div>` +
                `</div>`
              ).join('')}</div>` +
            `</div>`
          ).join('')
        : '<div class="no-results">未发现序列完全等价的多条记录。</div>') +
    `</section>`;

  // 3. Local similarity pairs
  const similarSection =
    `<section class="tool-card glass-panel">` +
      `<div class="tool-card-head"><div><h3>局部相似候选（k-mer 覆盖估算）</h3><p class="subtitle">包含单碱基/小片段突变变体与共享骨架的构建；骨架相似仅作线索。</p></div></div>` +
      ((rep.similarPairs || []).length
        ? rep.similarPairs.map(pair =>
            `<div class="dedup-pair-row">` +
              `<div class="dedup-pair-info">` +
                `<div><strong>${esc(pair.leftName)}</strong> (${pair.leftLength.toLocaleString()} bp) ⇄ <strong>${esc(pair.rightName)}</strong> (${pair.rightLength.toLocaleString()} bp) ${renderRelationBadges(pair.relations)}${pair.backboneClue ? '<span class="rel-badge rel-clue">骨架相似线索</span>' : ''}</div>` +
                `<small class="subtitle">${esc(pair.basis)}</small>` +
              `</div>` +
              `<div class="dedup-pair-actions"><button type="button" class="button button-sm" data-dedup-compare="${pair.leftId}:${pair.rightId}">⇄ 对比差异</button></div>` +
            `</div>`
          ).join('')
        : '<div class="no-results">未发现达到阈值的局部相似候选对。</div>') +
    `</section>`;

  // 4. Unconfirmed topology section (if any)
  const topoSection = (rep.unconfirmedTopology || []).length
    ? `<section class="tool-card glass-panel">` +
        `<div class="tool-card-head"><div><h3>拓扑待确认条目</h3><p class="subtitle">拓扑确认前不执行环状起点等价合并，请人工确认环状或线性。</p></div></div>` +
        rep.unconfirmedTopology.map(item =>
          `<div class="dedup-pair-row">` +
            `<div><strong>${esc(item.name)}</strong> (${item.length.toLocaleString()} bp)</div>` +
            `<div class="dedup-pair-actions">` +
              `<button type="button" class="button button-sm" data-confirm-topo="${item.id}:1">确认为环状</button>` +
              `<button type="button" class="button button-sm" data-confirm-topo="${item.id}:0">确认为线性</button>` +
            `</div>` +
          `</div>`
        ).join('') +
      `</section>`
    : '';

  box.innerHTML = indexBanner + summaryRow + sameNameSection + exactSection + similarSection + topoSection;

  box.querySelector('#dedup-retry-failed')?.addEventListener('click', () => startSequenceReindex({ onlyFailed: true }));
  box.querySelectorAll('[data-dedup-open]').forEach(btn => btn.onclick = () => {
    const id = Number(btn.dataset.dedupOpen);
    jumpToCoordinate({ kind: 'plasmid', plasmidId: id }, 0, 0);
  });
  box.querySelectorAll('[data-dedup-compare]').forEach(btn => btn.onclick = () => {
    const [a, b] = btn.dataset.dedupCompare.split(':').map(Number);
    openCompareWithTargets({ kind: 'plasmid', plasmidId: a }, { kind: 'plasmid', plasmidId: b });
  });
  box.querySelectorAll('[data-confirm-topo]').forEach(btn => btn.onclick = async () => {
    const [id, circ] = btn.dataset.confirmTopo.split(':').map(Number);
    try {
      await api(`/api/plasmids/${id}/topology`, { method: 'PATCH', body: JSON.stringify({ confirmed: true, circular: Boolean(circ) }) });
      await loadPlasmids();
      await loadDedupReport(false);
      toast('已确认序列拓扑并更新指纹');
    } catch (err) { toast(err.message); }
  });
}

// ---------------------------------------------------------------------------
// A2: Pairwise Diff Comparison View
// ---------------------------------------------------------------------------

async function fetchTargetVersions(plasmidId) {
  if (!plasmidId) return { versions: [], snapshots: [] };
  const [verRes, snapRes] = await Promise.all([
    api(`/api/plasmids/${plasmidId}/versions`).catch(() => ({ versions: [] })),
    api(`/api/plasmids/${plasmidId}/snapshots`).catch(() => ({ snapshots: [] })),
  ]);
  const data = { versions: verRes.versions || [], snapshots: snapRes.snapshots || [] };
  seqToolsState.versionOptionsCache[plasmidId] = data;
  return data;
}

async function openCompareWithTargets(refSpec, qrySpec) {
  state.view = 'compare';
  state.groupFilter = null;
  if (refSpec) seqToolsState.compareRef = { kind: 'plasmid', plasmidId: null, versionId: null, snapshotUid: null, ...refSpec };
  if (qrySpec) seqToolsState.compareQry = { kind: 'plasmid', plasmidId: null, versionId: null, snapshotUid: null, ...qrySpec };
  else if (!seqToolsState.compareQry.plasmidId || seqToolsState.compareQry.plasmidId === seqToolsState.compareRef.plasmidId) {
    const fallback = state.plasmids.find(p => p.id !== seqToolsState.compareRef.plasmidId) || state.plasmids[0];
    if (fallback) seqToolsState.compareQry = { kind: 'plasmid', plasmidId: fallback.id, versionId: null, snapshotUid: null };
  }
  seqToolsState.compareCdsIndex = null;
  seqToolsState.compareResult = null;
  seqToolsState.compareError = '';
  render();
  const ids = [...new Set([seqToolsState.compareRef.plasmidId, seqToolsState.compareQry.plasmidId].filter(Boolean))];
  await Promise.all(ids.map(fetchTargetVersions));
  renderCompareMarkup();
  if ((seqToolsState.compareRef.plasmidId || seqToolsState.compareRef.snapshotUid) &&
      (seqToolsState.compareQry.plasmidId || seqToolsState.compareQry.snapshotUid)) {
    await runComparison();
  }
}

async function runComparison() {
  const ref = seqToolsState.compareRef;
  const qry = seqToolsState.compareQry;
  if (!(ref.plasmidId || ref.snapshotUid) || !(qry.plasmidId || qry.snapshotUid)) {
    toast('请选择参考端与待比较端');
    return;
  }
  seqToolsState.compareLoading = true;
  seqToolsState.compareError = '';
  renderCompareMarkup();
  try {
    seqToolsState.compareResult = await api('/api/compare', {
      method: 'POST',
      body: JSON.stringify({
        ref,
        query: qry,
        cdsIndex: seqToolsState.compareCdsIndex,
        geneticCode: seqToolsState.compareGeneticCode,
      }),
    });
  } catch (err) {
    seqToolsState.compareResult = null;
    seqToolsState.compareError = err.message;
  } finally {
    seqToolsState.compareLoading = false;
    renderCompareMarkup();
  }
}

async function exportComparisonCsv() {
  if (!seqToolsState.compareResult) return;
  try {
    const resp = await fetch('/api/compare/export', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        ref: seqToolsState.compareRef,
        query: seqToolsState.compareQry,
        cdsIndex: seqToolsState.compareCdsIndex,
        geneticCode: seqToolsState.compareGeneticCode,
      }),
    });
    if (!resp.ok) {
      const err = await resp.json().catch(() => ({}));
      throw new Error(err.error || '导出失败');
    }
    const blob = await resp.blob();
    const url = URL.createObjectURL(blob);
    const a = document.createElement('a');
    a.href = url;
    a.download = 'Plasmora-差异比较报告.csv';
    document.body.appendChild(a);
    a.click();
    a.remove();
    setTimeout(() => URL.revokeObjectURL(url), 1000);
    toast('差异表 CSV 已导出');
  } catch (err) {
    toast(err.message);
  }
}

function targetVersionSelectValue(spec) {
  if (spec.kind === 'snapshot' && spec.snapshotUid) return `snap:${spec.snapshotUid}`;
  if (spec.kind === 'version' && spec.versionId != null) return `ver:${spec.versionId}`;
  return 'latest';
}

function renderTargetSelectorCard(side, title, spec) {
  const plasmidOptions = state.plasmids.map(p =>
    `<option value="${p.id}" ${p.id === spec.plasmidId ? 'selected' : ''}>${esc(p.name)}${p.seqLength ? ` (${p.seqLength.toLocaleString()} bp)` : ''}</option>`
  ).join('');
  const cache = spec.plasmidId ? (seqToolsState.versionOptionsCache[spec.plasmidId] || { versions: [], snapshots: [] }) : { versions: [], snapshots: [] };
  const currentVal = targetVersionSelectValue(spec);
  const versionOptions =
    `<option value="latest" ${currentVal === 'latest' ? 'selected' : ''}>当前工作版（最新）</option>` +
    cache.versions.map(v =>
      `<option value="ver:${v.id}" ${currentVal === `ver:${v.id}` ? 'selected' : ''}>${v.original ? '导入原件' : '历史副本'} · ${esc(formatVersionTime(v.time))} (${esc(v.name)})</option>`
    ).join('') +
    cache.snapshots.map(s =>
      `<option value="snap:${esc(s.snapshotUid)}" ${currentVal === `snap:${s.snapshotUid}` ? 'selected' : ''}>固定快照 · ${esc(s.label || s.name)} (${esc(formatVersionTime(s.createdAt))})</option>`
    ).join('');

  return (
    `<div class="compare-picker-card">` +
      `<div class="compare-picker-title"><span class="side-pill side-${side}">${title}</span></div>` +
      `<label class="field-label">质粒条目` +
        `<select class="select-input" data-compare-plasmid="${side}">` +
          `<option value="">— 选择质粒 —</option>${plasmidOptions}` +
        `</select>` +
      `</label>` +
      `<label class="field-label">版本 / 快照` +
        `<select class="select-input" data-compare-version="${side}" ${spec.plasmidId ? '' : 'disabled'}>` +
          `${versionOptions}` +
        `</select>` +
      `</label>` +
    `</div>`
  );
}

function renderCompareView() {
  if (!seqToolsState.compareRef.plasmidId && state.plasmids.length) {
    seqToolsState.compareRef.plasmidId = state.selected || state.plasmids[0].id;
  }
  if (!seqToolsState.compareQry.plasmidId && state.plasmids.length > 1) {
    const other = state.plasmids.find(p => p.id !== seqToolsState.compareRef.plasmidId);
    if (other) seqToolsState.compareQry.plasmidId = other.id;
  } else if (!seqToolsState.compareQry.plasmidId && state.plasmids.length === 1) {
    seqToolsState.compareQry.plasmidId = state.plasmids[0].id;
  }
  renderCompareMarkup();
  const toLoad = [seqToolsState.compareRef.plasmidId, seqToolsState.compareQry.plasmidId]
    .filter(id => id && !seqToolsState.versionOptionsCache[id]);
  if (toLoad.length) {
    Promise.all([...new Set(toLoad)].map(fetchTargetVersions)).then(renderCompareMarkup);
  }
}

function renderCompareMarkup() {
  const box = $('#compare-content');
  if (!box) return;
  const exportBtn = $('#compare-export-csv');
  if (exportBtn) exportBtn.disabled = !seqToolsState.compareResult;

  const pickerBar =
    `<section class="tool-card glass-panel">` +
      `<div class="compare-pickers">` +
        renderTargetSelectorCard('ref', '参考端 (Reference)', seqToolsState.compareRef) +
        renderTargetSelectorCard('qry', '待比较端 (Query)', seqToolsState.compareQry) +
      `</div>` +
      `<div class="compare-controls">` +
        `<label class="inline-field">遗传密码表` +
          `<select id="compare-genetic-code" class="select-input select-sm">` +
            `<option value="1" ${seqToolsState.compareGeneticCode === 1 ? 'selected' : ''}>标准密码表 (Table 1)</option>` +
            `<option value="2" ${seqToolsState.compareGeneticCode === 2 ? 'selected' : ''}>脊椎动物线粒体 (Table 2)</option>` +
            `<option value="11" ${seqToolsState.compareGeneticCode === 11 ? 'selected' : ''}>细菌/质体 (Table 11)</option>` +
          `</select>` +
        `</label>` +
        `<button type="button" class="button button-gold" id="run-compare-btn" ${seqToolsState.compareLoading ? 'disabled' : ''}>${seqToolsState.compareLoading ? '比较中…' : '⇄ 执行差异比较'}</button>` +
      `</div>` +
    `</section>`;

  let resultHtml = '';
  if (seqToolsState.compareLoading) {
    resultHtml = '<div class="loading">正在对齐起点/方向并计算序列、注释与引物差异…</div>';
  } else if (seqToolsState.compareError) {
    resultHtml = `<div class="no-results">比较失败：${esc(seqToolsState.compareError)}</div>`;
  } else if (seqToolsState.compareResult) {
    const res = seqToolsState.compareResult;
    const sum = res.summary;
    const aln = res.alignment;
    const cds = res.cdsAnalysis || {};
    const effectsById = new Map((cds.effects || []).map(e => [e.diffId, e]));

    const statusClass = res.dnaChanged ? 'diff-banner-changed' : 'diff-banner-same';
    const statusTitle = res.dnaChanged
      ? `发现 ${sum.dnaTotal} 处 DNA 差异（替换 ${sum.substitutions} · 插入 ${sum.insertions} · 缺失 ${sum.deletions}）`
      : 'DNA 序列未变化';

    const cdsOptions = (cds.cdsList || []).map(c =>
      `<option value="${c.index}" ${c.index === cds.selectedCdsIndex ? 'selected' : ''}>${esc(c.name)} (${c.lengthBp} bp${c.completeFrame ? '' : ' · 读框不完整'})</option>`
    ).join('');

    const dnaRows = (res.dnaDiffs || []).map(d => {
      const eff = effectsById.get(d.id);
      const kindMap = { substitution: '替换', insertion: '插入', deletion: '缺失' };
      const refCoord = `${d.refStart.toLocaleString()}–${d.refEnd.toLocaleString()}`;
      const qryCoord = `${d.qryStart.toLocaleString()}–${d.qryEnd.toLocaleString()}${d.qryWrapsOrigin ? ' (跨起点)' : ''}`;
      const strandText = d.qryStrand === -1 ? '反向 (−)' : '正向 (＋)';
      return (
        `<tr class="diff-row-clickable">` +
          `<td class="mono-num">#${d.id}</td>` +
          `<td><span class="diff-kind kind-${d.kind}">${kindMap[d.kind] || d.kind}</span></td>` +
          `<td class="mono-num">${refCoord}</td>` +
          `<td class="mono-num">${qryCoord} <small>${strandText}</small></td>` +
          `<td class="mono-seq"><span class="seq-ref">${esc(d.refSeq || '—')}</span> → <span class="seq-qry">${esc(d.qrySeq || '—')}</span>${d.truncated ? '…' : ''}</td>` +
          `<td>${eff ? `<strong>${esc(eff.notation)}</strong> <small>${esc(eff.label)}</small>` : '<span class="muted">—</span>'}</td>` +
          `<td class="jump-cell">` +
            `<button type="button" class="link-btn" data-jump-side="ref" data-jump-start="${d.refStart}" data-jump-end="${d.refEnd}" data-jump-label="差异 #${d.id} 参考">参考</button>` +
            `<button type="button" class="link-btn" data-jump-side="qry" data-jump-start="${d.qryStart}" data-jump-end="${d.qryEnd}" data-jump-label="差异 #${d.id} 待比较">待比较</button>` +
          `</td>` +
        `</tr>`
      );
    }).join('');

    const featRows = (res.featureDiffs || []).map(f => {
      const stMap = { added: '新增', removed: '删除', modified: '修改' };
      const rSeg = (f.refSegments || []).map(s => `${s[0]}–${s[1]}`).join(', ') || '—';
      const qSeg = (f.qrySegments || []).map(s => `${s[0]}–${s[1]}`).join(', ') || '—';
      const jumpRef = f.refSegments?.[0] ? `<button type="button" class="link-btn" data-jump-side="ref" data-jump-start="${f.refSegments[0][0]}" data-jump-end="${f.refSegments[0][1]}" data-jump-label="${esc(f.name)}">参考</button>` : '';
      const jumpQry = f.qrySegments?.[0] ? `<button type="button" class="link-btn" data-jump-side="qry" data-jump-start="${f.qrySegments[0][0]}" data-jump-end="${f.qrySegments[0][1]}" data-jump-label="${esc(f.name)}">待比较</button>` : '';
      return `<tr><td><span class="diff-kind kind-${f.status}">${stMap[f.status] || f.status}</span></td><td><strong>${esc(f.name)}</strong> <small>${esc(f.type)}</small></td><td class="mono-num">${esc(rSeg)}</td><td class="mono-num">${esc(qSeg)}</td><td>${esc((f.changes || []).join('、'))}</td><td class="jump-cell">${jumpRef}${jumpQry}</td></tr>`;
    }).join('');

    const primerRows = (res.primerDiffs || []).map(p => {
      const stMap = { added: '新增', removed: '删除', modified: '修改' };
      return `<tr><td><span class="diff-kind kind-${p.status}">${stMap[p.status] || p.status}</span></td><td><strong>${esc(p.name)}</strong></td><td>${esc((p.changes || []).join('、'))}</td><td class="mono-seq">${esc(p.refSequence || '—')}</td><td class="mono-seq">${esc(p.qrySequence || '—')}</td></tr>`;
    }).join('');

    resultHtml =
      `<section class="tool-card glass-panel">` +
        `<div class="diff-banner ${statusClass}">` +
          `<div>` +
            `<strong>${statusTitle}</strong>` +
            `<p>${(sum.notes || []).map(esc).join(' · ')}</p>` +
          `</div>` +
          `<div class="diff-endpoints">` +
            `<span>参考：${esc(res.reference.name)} (${esc(res.reference.versionLabel)} · ${res.reference.length.toLocaleString()} bp · ${res.reference.circular ? '环状' : '线性'})</span>` +
            `<span>待比较：${esc(res.query.name)} (${esc(res.query.versionLabel)} · ${res.query.length.toLocaleString()} bp · ${res.query.circular ? '环状' : '线性'})</span>` +
          `</div>` +
        `</div>` +
        `<div class="stat-strip">` +
          `<div class="stat-tile"><strong>${sum.substitutions}</strong><span>碱基替换</span></div>` +
          `<div class="stat-tile"><strong>${sum.insertions}</strong><span>插入</span></div>` +
          `<div class="stat-tile"><strong>${sum.deletions}</strong><span>缺失</span></div>` +
          `<div class="stat-tile"><strong>${sum.featuresAdded + sum.featuresRemoved + sum.featuresModified}</strong><span>Feature 变更 (+${sum.featuresAdded}/-${sum.featuresRemoved}/~${sum.featuresModified})</span></div>` +
          `<div class="stat-tile"><strong>${sum.primersAdded + sum.primersRemoved + sum.primersModified}</strong><span>引物变更 (+${sum.primersAdded}/-${sum.primersRemoved}/~${sum.primersModified})</span></div>` +
        `</div>` +
      `</section>` +

      // DNA & AA section
      `<section class="tool-card glass-panel">` +
        `<div class="tool-card-head">` +
          `<div><h3>DNA 序列与编码区氨基酸变化</h3><p class="subtitle">坐标为 1 起始闭区间；点击“参考”或“待比较”直接跳至对应图谱区间。</p></div>` +
          `${(cds.cdsList || []).length ? `<label class="inline-field">参考编码区<select id="compare-cds-select" class="select-input select-sm">${cdsOptions}</select></label>` : ''}` +
        `</div>` +
        `${(cds.warnings || []).map(w => `<div class="warn-strip">${esc(w)}</div>`).join('')}` +
        (dnaRows
          ? `<div class="table-wrap"><table class="data-table"><thead><tr><th>#</th><th>类型</th><th>参考坐标</th><th>待比较坐标</th><th>碱基变化 (参考 → 待比较)</th><th>氨基酸影响</th><th>定位</th></tr></thead><tbody>${dnaRows}</tbody></table></div>`
          : `<div class="no-results">DNA 序列内容完全一致${aln.originShifted ? `（仅环状起点偏移 ${aln.qryShift} bp）` : ''}${aln.strandFlipped ? '（反向互补）' : ''}。</div>`) +
      `</section>` +

      // Feature diffs
      `<section class="tool-card glass-panel">` +
        `<div class="tool-card-head"><div><h3>Feature 注释差异 (${(res.featureDiffs || []).length})</h3></div></div>` +
        (featRows
          ? `<div class="table-wrap"><table class="data-table"><thead><tr><th>变化</th><th>Feature</th><th>参考区间</th><th>待比较区间</th><th>变更字段</th><th>定位</th></tr></thead><tbody>${featRows}</tbody></table></div>`
          : '<div class="no-results">Feature 注释无差异。</div>') +
      `</section>` +

      // Primer diffs
      `<section class="tool-card glass-panel">` +
        `<div class="tool-card-head"><div><h3>引物差异 (${(res.primerDiffs || []).length})</h3></div></div>` +
        (primerRows
          ? `<div class="table-wrap"><table class="data-table"><thead><tr><th>变化</th><th>引物名称</th><th>变更项</th><th>参考序列 (5′→3′)</th><th>待比较序列 (5′→3′)</th></tr></thead><tbody>${primerRows}</tbody></table></div>`
          : '<div class="no-results">保存的引物无差异。</div>') +
      `</section>`;
  } else {
    resultHtml = '<div class="tool-card glass-panel"><div class="no-results">选择参考端与待比较端后，点击“执行差异比较”。</div></div>';
  }

  box.innerHTML = pickerBar + resultHtml;

  box.querySelectorAll('[data-compare-plasmid]').forEach(sel => sel.onchange = async () => {
    const side = sel.dataset.comparePlasmid;
    const pid = Number(sel.value) || null;
    const target = side === 'ref' ? seqToolsState.compareRef : seqToolsState.compareQry;
    target.kind = 'plasmid';
    target.plasmidId = pid;
    target.versionId = null;
    target.snapshotUid = null;
    if (side === 'ref') seqToolsState.compareCdsIndex = null;
    if (pid) await fetchTargetVersions(pid);
    renderCompareMarkup();
  });

  box.querySelectorAll('[data-compare-version]').forEach(sel => sel.onchange = () => {
    const side = sel.dataset.compareVersion;
    const target = side === 'ref' ? seqToolsState.compareRef : seqToolsState.compareQry;
    const val = sel.value;
    if (val === 'latest') {
      target.kind = 'plasmid'; target.versionId = null; target.snapshotUid = null;
    } else if (val.startsWith('ver:')) {
      target.kind = 'version'; target.versionId = Number(val.slice(4)); target.snapshotUid = null;
    } else if (val.startsWith('snap:')) {
      target.kind = 'snapshot'; target.snapshotUid = val.slice(5); target.versionId = null;
    }
    if (side === 'ref') seqToolsState.compareCdsIndex = null;
  });

  box.querySelector('#compare-genetic-code')?.addEventListener('change', e => {
    seqToolsState.compareGeneticCode = Number(e.target.value) || 1;
    if (seqToolsState.compareResult) runComparison();
  });
  box.querySelector('#compare-cds-select')?.addEventListener('change', e => {
    seqToolsState.compareCdsIndex = Number(e.target.value);
    runComparison();
  });
  box.querySelector('#run-compare-btn')?.addEventListener('click', runComparison);
  box.querySelectorAll('[data-jump-side]').forEach(btn => btn.onclick = () => {
    const spec = btn.dataset.jumpSide === 'ref' ? seqToolsState.compareRef : seqToolsState.compareQry;
    jumpToCoordinate(spec, Number(btn.dataset.jumpStart), Number(btn.dataset.jumpEnd), btn.dataset.jumpLabel);
  });
}

// ---------------------------------------------------------------------------
// A3: Full-Library DNA / Protein / Primer Sequence Search View
// ---------------------------------------------------------------------------

function renderSeqSearchView() {
  const box = $('#seqsearch-content');
  if (!box) return;
  const mode = seqToolsState.searchMode;
  const res = seqToolsState.searchResult;

  const formHtml =
    `<section class="tool-card glass-panel">` +
      `<div class="seqsearch-modes" role="tablist" aria-label="序列搜索模式">` +
        `<button type="button" role="tab" data-ss-mode="dna" aria-selected="${mode === 'dna'}">DNA 序列</button>` +
        `<button type="button" role="tab" data-ss-mode="protein" aria-selected="${mode === 'protein'}">蛋白序列</button>` +
        `<button type="button" role="tab" data-ss-mode="primer" aria-selected="${mode === 'primer'}">引物反查</button>` +
      `</div>` +
      `<form id="seqsearch-form" class="seqsearch-form">` +
        `<textarea id="seqsearch-input" class="seqsearch-textarea" rows="4" placeholder="${mode === 'protein' ? '粘贴氨基酸序列（如 MVSKGEELFT），自动忽略空白、数字与 FASTA 标题行…' : '粘贴 5′→3′ DNA / 引物序列（支持 IUPAC 简并碱基），自动忽略空白、数字与 FASTA 标题行…'}">${esc(seqToolsState.searchQuery)}</textarea>` +
        `<div class="seqsearch-options">` +
          `<label class="search-scope"><input type="checkbox" id="ss-include-history" ${seqToolsState.searchIncludeHistory ? 'checked' : ''}/><span>包含历史版本（默认仅查最新工作版）</span></label>` +
          `${mode === 'protein' ? `<label class="search-scope"><input type="checkbox" id="ss-six-frame" ${seqToolsState.searchIncludeSixFrame ? 'checked' : ''}/><span>包含六框翻译（无 CDS 注释时也能检索）</span></label>` : ''}` +
          `${mode === 'protein' ? `<label class="inline-field">密码表<select id="ss-genetic-code" class="select-input select-sm"><option value="1" ${seqToolsState.searchGeneticCode === 1 ? 'selected' : ''}>标准 (Table 1)</option><option value="2" ${seqToolsState.searchGeneticCode === 2 ? 'selected' : ''}>线粒体 (Table 2)</option><option value="11" ${seqToolsState.searchGeneticCode === 11 ? 'selected' : ''}>细菌 (Table 11)</option></select></label>` : ''}` +
          `<button type="submit" class="button button-gold" id="ss-submit" ${seqToolsState.searchLoading ? 'disabled' : ''}>${seqToolsState.searchLoading ? '搜索中…' : '⌖ 开始全库序列搜索'}</button>` +
        `</div>` +
      `</form>` +
      `${seqToolsState.searchError ? `<div class="error-strip">${esc(seqToolsState.searchError)}</div>` : ''}` +
    `</section>`;

  let resultsHtml = '';
  if (seqToolsState.searchLoading) {
    resultsHtml = '<div class="loading">正在检索全库序列…</div>';
  } else if (res) {
    const cov = res.coverage || {};
    const partialWarn = cov.partial
      ? `<div class="warn-strip"><strong>部分结果：</strong>已扫描 ${cov.scannedCount} / ${cov.totalCount} 份文件` +
        `${cov.failedCount ? `（${cov.failedCount} 份读取失败）` : ''}` +
        `${cov.indexIndexed < cov.indexTotal ? `；序列索引 ${cov.indexIndexed}/${cov.indexTotal}` : ''}。` +
        `<button type="button" class="link-btn" id="ss-fix-index">补全索引</button></div>`
      : '';

    const summaryBar =
      `<div class="tool-card glass-panel">` +
        `<div class="tool-card-head">` +
          `<div><h3>搜索结果（${res.totalMatches} 条命中记录）</h3>` +
            `<p class="subtitle">有效检索长度 ${res.queryLength} ${res.mode === 'protein' ? 'aa' : 'nt'} · 已查 ${cov.scannedCount}/${cov.totalCount} 份${res.includeHistory ? '（含历史版本）' : '（仅最新工作版）'} · 耗时 ${res.elapsedMs} ms</p>` +
          `</div>` +
        `</div>` +
        partialWarn +
      `</div>`;

    if (res.mode === 'primer') {
      const savedHtml = (res.savedPrimerResults || []).length
        ? res.savedPrimerResults.map(item =>
            `<article class="search-hit-card">` +
              `<div class="search-hit-head"><div><strong>${esc(item.name)}</strong> <span class="ver-chip ${item.isLatest ? '' : 'is-hist'}">${esc(item.versionLabel)}</span></div>` +
              `<button type="button" class="button button-sm" data-ss-jump-plasmid="${item.plasmidId}" data-ss-jump-ver="${item.versionId ?? ''}" data-ss-start="0" data-ss-end="0" data-ss-label="${esc(item.primers[0]?.primerName || '')}">打开引物页</button></div>` +
              `<ul class="hit-list">${item.primers.map(pr =>
                `<li><strong>${esc(pr.primerName)}</strong> (${pr.length} nt · ${pr.matchKind === 'exact' ? '完全匹配' : pr.matchKind === 'subsequence' ? '包含检索序列' : '被检索序列包含'}) · ` +
                `${pr.bindingSites.length ? `文件保存 ${pr.bindingSites.length} 处结合位点` : '<span class="muted">模板无完整结合位点记录</span>'}<br/><code class="mono-seq">5′-${esc(pr.sequence)}-3′</code></li>`
              ).join('')}</ul>` +
            `</article>`
          ).join('')
        : '<div class="no-results">未在已保存的引物列表中命中。</div>';

      const tmplHtml = (res.templateMatchResults || []).length
        ? res.templateMatchResults.map(item => renderSequenceHitCard(item, 'primer')).join('')
        : '<div class="no-results">未在质粒 DNA 模板序列中命中完整匹配位置。</div>';

      resultsHtml = summaryBar +
        `<section class="tool-card glass-panel"><div class="tool-card-head"><h3>文件中保存的引物 (${(res.savedPrimerResults || []).length})</h3></div>${savedHtml}</section>` +
        `<section class="tool-card glass-panel"><div class="tool-card-head"><h3>模板中匹配的位置 (${(res.templateMatchResults || []).length})</h3></div>${tmplHtml}</section>`;
    } else {
      const cards = (res.results || []).length
        ? res.results.map(item => renderSequenceHitCard(item, res.mode)).join('')
        : `<div class="no-results">${cov.partial ? '在已扫描范围内未找到匹配项（部分文件不可用，请先检查索引状态）。' : '全库中未找到匹配项。'}</div>`;
      resultsHtml = summaryBar + `<section class="tool-card glass-panel">${cards}</section>`;
    }
  }

  box.innerHTML = formHtml + resultsHtml;

  box.querySelectorAll('[data-ss-mode]').forEach(btn => btn.onclick = () => {
    seqToolsState.searchMode = btn.dataset.ssMode;
    seqToolsState.searchResult = null;
    seqToolsState.searchError = '';
    renderSeqSearchView();
  });
  box.querySelector('#seqsearch-input')?.addEventListener('input', e => {
    seqToolsState.searchQuery = e.target.value;
  });
  box.querySelector('#ss-include-history')?.addEventListener('change', e => {
    seqToolsState.searchIncludeHistory = e.target.checked;
  });
  box.querySelector('#ss-six-frame')?.addEventListener('change', e => {
    seqToolsState.searchIncludeSixFrame = e.target.checked;
  });
  box.querySelector('#ss-genetic-code')?.addEventListener('change', e => {
    seqToolsState.searchGeneticCode = Number(e.target.value) || 1;
  });
  box.querySelector('#seqsearch-form')?.addEventListener('submit', async e => {
    e.preventDefault();
    seqToolsState.searchQuery = $('#seqsearch-input').value;
    seqToolsState.searchLoading = true;
    seqToolsState.searchError = '';
    renderSeqSearchView();
    try {
      seqToolsState.searchResult = await api('/api/search/sequence', {
        method: 'POST',
        body: JSON.stringify({
          mode: seqToolsState.searchMode,
          query: seqToolsState.searchQuery,
          includeHistory: seqToolsState.searchIncludeHistory,
          includeSixFrame: seqToolsState.searchIncludeSixFrame,
          geneticCode: seqToolsState.searchGeneticCode,
        }),
      });
    } catch (err) {
      seqToolsState.searchResult = null;
      seqToolsState.searchError = err.message;
    } finally {
      seqToolsState.searchLoading = false;
      renderSeqSearchView();
    }
  });
  box.querySelector('#ss-fix-index')?.addEventListener('click', () => {
    state.view = 'dedup';
    render();
    startSequenceReindex({ onlyPending: true });
  });
  box.querySelectorAll('[data-ss-jump-plasmid]').forEach(btn => btn.onclick = async () => {
    const pid = Number(btn.dataset.ssJumpPlasmid);
    const vid = btn.dataset.ssJumpVer ? Number(btn.dataset.ssJumpVer) : null;
    const start = Number(btn.dataset.ssStart);
    const end = Number(btn.dataset.ssEnd);
    const label = btn.dataset.ssLabel || '';
    const isHist = btn.dataset.ssIsLatest === 'false' && vid;
    if (start === 0 && end === 0) {
      state.previewMode = 'primers';
      await jumpToCoordinate(isHist ? { kind: 'version', plasmidId: pid, versionId: vid } : { kind: 'plasmid', plasmidId: pid }, 0, 0);
      state.previewMode = 'primers';
      renderDetail();
      return;
    }
    await jumpToCoordinate(
      isHist ? { kind: 'version', plasmidId: pid, versionId: vid } : { kind: 'plasmid', plasmidId: pid },
      start, end, label
    );
  });
}

function renderSequenceHitCard(item, mode) {
  const hitsHtml = (item.hits || []).map(h => {
    const strand = h.strand === -1 ? '反向 (−)' : '正向 (＋)';
    const wrap = h.wrapsOrigin ? ' <span class="rel-badge rel-shift">跨起点</span>' : '';
    const sourceBadge = h.sourceLabel
      ? `<span class="rel-badge ${h.source === 'annotated_cds' ? 'rel-exact' : 'rel-clue'}">${esc(h.sourceLabel)}</span>`
      : '';
    const label = h.sourceLabel ? `${h.sourceLabel} ${h.start}–${h.end} bp` : `序列命中 ${h.start}–${h.end} bp (${h.strand === -1 ? '−' : '＋'})`;
    return (
      `<li>` +
        `<span>${sourceBadge} <code>${h.start.toLocaleString()}–${h.end.toLocaleString()} bp</code> · ${strand}${wrap}</span>` +
        `<button type="button" class="link-btn" data-ss-jump-plasmid="${item.plasmidId}" data-ss-jump-ver="${item.versionId ?? ''}" data-ss-is-latest="${item.isLatest}" data-ss-start="${h.start}" data-ss-end="${h.end}" data-ss-label="${esc(label)}">定位图谱</button>` +
      `</li>`
    );
  }).join('');

  return (
    `<article class="search-hit-card">` +
      `<div class="search-hit-head">` +
        `<div>` +
          `<strong>${esc(item.name)}</strong> ` +
          `<span class="ver-chip ${item.isLatest ? '' : 'is-hist'}">${esc(item.versionLabel)}</span> ` +
          `<small>${item.length.toLocaleString()} bp · ${item.circular ? '环状' : '线性'} · 命中 ${item.hitCount} 处</small>` +
        `</div>` +
      `</div>` +
      `<ul class="hit-list">${hitsHtml}</ul>` +
    `</article>`
  );
}

// Wire top-level buttons for Dedup & Compare views
$('#dedup-refresh')?.addEventListener('click', () => loadDedupReport(false));
$('#dedup-reindex-pending')?.addEventListener('click', () => startSequenceReindex({ onlyPending: true }));
$('#dedup-reindex-all')?.addEventListener('click', () => startSequenceReindex({ onlyPending: false }));
$('#dedup-reindex-cancel')?.addEventListener('click', async () => {
  try {
    await api('/api/sequence/reindex/cancel', { method: 'POST', body: '{}' });
    toast('已请求取消后台索引');
  } catch (err) { toast(err.message); }
});
$('#compare-swap')?.addEventListener('click', () => {
  const tmp = { ...seqToolsState.compareRef };
  seqToolsState.compareRef = { ...seqToolsState.compareQry };
  seqToolsState.compareQry = tmp;
  seqToolsState.compareCdsIndex = null;
  renderCompareMarkup();
  if (seqToolsState.compareResult) runComparison();
});
$('#compare-export-csv')?.addEventListener('click', exportComparisonCsv);

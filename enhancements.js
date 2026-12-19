const progressTitles = {
  import: '正在导入质粒', export: '正在导出质粒', sync: '正在同步仓库', backup: '正在创建备份',
  verify: '正在校验备份', restore: '正在恢复仓库', preserve: '正在保全受损仓库', move: '正在迁移原件', versioning: '正在保护原件并启用按日副本'
};

window.plasmoraProgress = function (update) {
  const panel = document.querySelector('#operation-progress');
  if (update.phase === 'done') {
    panel.classList.add('hidden');
    document.querySelector('#cancel-operation').disabled = false;
    document.querySelector('#cancel-operation').textContent = '完成当前文件后取消';
    return;
  }
  panel.classList.remove('hidden');
  document.querySelector('#operation-title').textContent = progressTitles[update.phase] || '正在处理';
  document.querySelector('#operation-message').textContent = update.message || '正在准备…';
  const bar = document.querySelector('#operation-bar');
  if (update.total > 0) {
    bar.max = update.total;
    bar.value = update.current;
    document.querySelector('#operation-count').textContent = `${update.current} / ${update.total}`;
  } else {
    bar.removeAttribute('value');
    document.querySelector('#operation-count').textContent = '';
  }
};

document.querySelector('#cancel-operation').onclick = async () => {
  const button = document.querySelector('#cancel-operation');
  button.disabled = true;
  button.textContent = '已请求取消，等待当前文件完成…';
  try {
    await window.pywebview.api.cancel_operation();
  } catch (error) {
    toast(error.message);
    button.disabled = false;
  }
};

let syncingRepository = false;
function setRepoStatusIndicator(hasError, message = '') {
  const btn = document.querySelector('#repo-menu-toggle');
  const dot = document.querySelector('#repo-status-dot');
  const label = document.querySelector('#repo-status-label');
  if (!btn || !dot || !label) return;
  btn.classList?.toggle?.('has-error', Boolean(hasError));
  dot.classList?.toggle?.('is-error', Boolean(hasError));
  label.textContent = hasError ? (message || '同步异常') : (message || '本机已同步');
}

async function applyRepositoryUpdates(result, automatic = false) {
  if (result.updated.length) {
    for (const id of result.updated) {
      delete state.previews[id];
      invalidateVersionPreviews(id);
    }
    await loadPlasmids();
    renderList();
    if (state.view === 'history' && result.updated.includes(state.historyPlasmid)) {
      await refreshHistory();
    } else if (state.view !== 'history' && result.updated.includes(state.selected)) {
      state.activeFeature = null;
      renderDetail();
    }
    toast(`${automatic ? '已自动同步' : '已同步'} ${result.updated.length} 个质粒的索引`);
  }
  if (result.errors.length) {
    setRepoStatusIndicator(true, `同步异常 (${result.errors.length})`);
    toast(`${result.errors.length} 项无法同步，请查看日志或手动同步仓库`);
  } else {
    setRepoStatusIndicator(false, '本机已同步');
  }
}
async function syncRepository(quiet = false) {
  if (syncingRepository || !window.pywebview?.api?.sync_repository) {
    if (!quiet) toast('请在桌面程序中同步仓库');
    return;
  }
  syncingRepository = true;
  try {
    const result = await window.pywebview.api.sync_repository();
    if (result.cancelled) {
      toast('已停止同步');
      return;
    }
    if (result.error) throw new Error(result.error);
    await applyRepositoryUpdates(result);
    if (!result.updated.length && !result.errors.length && !quiet) {
      toast('仓库记录已是最新');
    }
  } catch (error) {
    toast(error.message);
  } finally {
    syncingRepository = false;
  }
}

document.querySelector('#sync-repository').onclick = () => syncRepository();
let receivingRepositoryUpdates = false;
let repositoryUpdateError = false;
async function receiveRepositoryUpdates() {
  if (receivingRepositoryUpdates || syncingRepository || !state.storage ||
      !window.pywebview?.api?.take_repository_updates ||
      !document.querySelector('#operation-progress').classList.contains('hidden')) return;
  receivingRepositoryUpdates = true;
  try {
    // Drain completed notifications only; this call never scans or parses files.
    const result = await window.pywebview.api.take_repository_updates();
    await applyRepositoryUpdates(result, true);
    repositoryUpdateError = false;
  } catch (error) {
    if (!repositoryUpdateError) toast('无法接收仓库更新，请手动同步仓库');
    repositoryUpdateError = true;
  } finally {
    receivingRepositoryUpdates = false;
  }
}
setInterval(receiveRepositoryUpdates, 2000);

let preparingForUpdate = false;
window.plasmoraCancelUpdate = () => {
  document.body.inert = false;
};
window.plasmoraPrepareForUpdate = async () => {
  if (preparingForUpdate ||
      !document.querySelector('#operation-progress').classList.contains('hidden') ||
      !document.querySelector('#import-conflict-modal').classList.contains('hidden')) return {ready: false};
  preparingForUpdate = true;
  document.body.inert = true;
  try {
    for (const [id, note] of Object.entries(state.noteDrafts)) {
      // Deleted records can leave a draft in memory; they no longer need saving.
      if (!state.plasmids.some(item => item.id === Number(id))) continue;
      await savePlasmidNote(Number(id), note);
    }
    toast('备注已保存，正在退出以安装更新…');
    return {ready: true};
  } catch (error) {
    document.body.inert = false;
    toast(`无法保存备注，暂未退出：${error.message}。处理后在安装器中点击重试。`);
    return {ready: false, failed: true};
  } finally {
    preparingForUpdate = false;
  }
};

async function showTrash() {
  try {
    const result = await api('/api/trash');
    const content = result.items.length ? result.items.map(item =>
      `<div class="trash-row"><div><strong>${esc(item.name)}</strong><small>${item.reason === 'version_deleted' ? '已删除的副本' : item.reason === 'replaced' ? '替换前的版本' : '已删除'} · ${esc(item.deletedAt.replace('T', ' '))}</small></div>` +
      `<div class="trash-actions"><button class="button" data-restore="${item.id}">恢复</button><button class="delete-link" data-purge="${item.id}">永久删除</button></div></div>`
    ).join('') : '<div class="no-results">回收站是空的</div>';
    openActionDialog('回收站', '删除的质粒、副本和替换前的版本可以在这里恢复。',
      `<div class="trash-list">${content}</div><div class="dialog-buttons"><button class="button" id="close-trash">关闭</button></div>`, 'RECOVERY');
    document.querySelector('#close-trash').onclick = closeActionDialog;
    document.querySelectorAll('[data-restore]').forEach(button => button.onclick = async () => {
      button.disabled = true;
      try {
        const restored = await api(`/api/trash/${button.dataset.restore}/restore`, {method: 'POST', body: '{}'});
        if(restored.kind==='version')invalidateVersionPreviews(restored.id);
        await Promise.all([loadPlasmids(), loadGroups()]);
        if(restored.kind==='version'&&state.view==='history'&&state.historyPlasmid===restored.id)await refreshHistory();
        render();
        toast(`已恢复“${restored.name}”`);
        await showTrash();
      } catch (error) {
        toast(error.message);
        button.disabled = false;
      }
    });
    document.querySelectorAll('[data-purge]').forEach(button => button.onclick = () => {
      const id = Number(button.dataset.purge);
      const item = result.items.find(row => row.id === id);
      openActionDialog('永久删除', `将永久删除“${item.name}”的可恢复副本。`,
        '<div class="dialog-buttons"><button class="button" id="cancel-purge">取消</button><button class="button danger-button" id="confirm-purge">永久删除</button></div>',
        'SECOND CONFIRMATION');
      document.querySelector('#cancel-purge').onclick = showTrash;
      document.querySelector('#confirm-purge').onclick = async () => {
        try {
          await api(`/api/trash/${id}`, {method: 'DELETE'});
          toast('已永久删除');
          await showTrash();
        } catch (error) {
          toast(error.message);
        }
      };
    });
  } catch (error) {
    toast(error.message);
  }
}
document.querySelector('#trash-tools').onclick = showTrash;

function confirmRestore(info) {
  openActionDialog('确认恢复备份',
    `备份创建于 ${info.createdAt || '未知时间'}，包含 ${info.count} 个质粒。当前仓库会先保存；若原仓库缺失或损坏，则保全原索引与可读文件，并保留旧文件。`,
    '<div class="dialog-buttons"><button class="button" id="cancel-restore">取消</button><button class="button danger-button" id="confirm-restore">确认恢复</button></div>',
    'CONFIRM RESTORE');
  document.querySelector('#cancel-restore').onclick = closeActionDialog;
  document.querySelector('#confirm-restore').onclick = async () => {
    const button = document.querySelector('#confirm-restore');
    button.disabled = true;
    try {
      const result = await window.pywebview.api.restore_backup();
      if (result.cancelled) {
        toast('已取消恢复，原仓库保持可用');
        return;
      }
      if (result.error) throw new Error(result.error);
      state.previews = {};
      if (state.snapshotPreviews) state.snapshotPreviews = {};
      state.activeSnapshotUid = null;
      resetHistoryState();
      state.noteDrafts = {};
      if (state.noteStatus) state.noteStatus = {};
      if (state.selectedIds?.clear) state.selectedIds.clear();
      state.selected = null;
      state.view = 'library';
      state.groupFilter = null;
      state.search = '';
      document.querySelector('#search').value = '';
      await Promise.all([loadSettings(), loadPlasmids(), loadGroups(), loadSynonymClusters()]);
      render();
      renderSynonymClusters();
      renderThemes();
      closeActionDialog();
      if (result.rollbackIncomplete) {
        showRecoveryResult(result);
        toast(`已恢复 ${result.count} 个质粒；受损原仓库已保全`);
      } else {
        toast(`已恢复 ${result.count} 个质粒；旧仓库已自动备份`);
      }
    } catch (error) {
      toast(error.message);
    } finally {
      button.disabled = false;
    }
  };
}

async function openRecoveryArchive(name) {
  try {
    if (!window.pywebview?.api?.open_recovery_archive) throw new Error('请在桌面程序中查看保全包');
    const result = await window.pywebview.api.open_recovery_archive(name);
    if (result.error) throw new Error(result.error);
  } catch (error) {toast(error.message)}
}

function showRecoveryResult(result) {
  const name = String(result.rollbackPath).split(/[\\/]/).pop();
  openActionDialog('恢复完成：原仓库不完整',
    `已恢复 ${result.count} 个质粒。原仓库已保全 ${result.preservedFileCount} 个可读文件，${result.unavailableFileCount} 个文件无法读取；原索引及缺失记录已保留，旧文件未清理。`,
    `<p>此保全包不能作为完整备份直接恢复。打开后可按 manifest.json 的清单提取有效 .dna 文件并重新导入；原备注与分组保存在 library.sqlite3 中。</p><div class="feature-detail">${esc(result.rollbackPath)}</div>`+
    '<div class="dialog-buttons"><button class="button" id="close-recovery">关闭</button><button class="button button-gold" id="open-recovery">打开保全包</button></div>', 'RECOVERY');
  document.querySelector('#close-recovery').onclick = closeActionDialog;
  document.querySelector('#open-recovery').onclick = () => openRecoveryArchive(name);
}

function openEnhancedDataTools() {
  openActionDialog('备份与恢复', '完整备份包含数据库、分组、备注及所有托管的 .dna 文件。',
    '<div class="data-tools"><button class="button button-gold" id="create-backup">创建完整备份</button><button class="button" id="choose-restore">从文件恢复</button><button class="button" id="show-rollback">查看自动备份</button></div>',
    'LOCAL DATA');
  document.querySelector('#create-backup').onclick = async event => {
    if (!window.pywebview?.api?.backup_library) return toast('请在桌面程序中备份');
    const button = event.currentTarget;
    button.disabled = true;
    try {
      const result = await window.pywebview.api.backup_library();
      if (result.cancelled) return toast('已取消备份');
      if (result.error) throw new Error(result.error);
      closeActionDialog();
      toast(`已备份 ${result.count} 个质粒`);
    } catch (error) {
      toast(error.message);
    } finally {
      button.disabled = false;
    }
  };
  document.querySelector('#choose-restore').onclick = async () => {
    if (!window.pywebview?.api?.choose_backup_for_restore) return toast('请在桌面程序中恢复');
    try {
      const info = await window.pywebview.api.choose_backup_for_restore();
      if (info.cancelled) return;
      if (info.error) throw new Error(info.error);
      confirmRestore(info);
    } catch (error) {
      toast(error.message);
    }
  };
  document.querySelector('#show-rollback').onclick = showRollbackBackups;
}

async function showRollbackBackups() {
  try {
    const result = await api('/api/rollback');
    const content = result.items.length ? result.items.map(item =>
      `<div class="trash-row"><div><strong>${esc(item.name)}</strong><small>${(item.size / 1024 / 1024).toFixed(1)} MB${item.incomplete?' · 保全包：原仓库不完整，含原索引与可读文件':''}</small></div>`+
      (item.incomplete?`<button class="button" data-recovery="${esc(item.name)}">打开保全包</button>`:`<button class="button" data-rollback="${esc(item.name)}">选择恢复</button>`)+ '</div>'
    ).join('') : '<div class="no-results">尚无恢复前自动备份</div>';
    openActionDialog('恢复前自动备份', '完整自动备份可以直接恢复；受损仓库保全包用于提取原索引和可读文件。',
      `<div class="trash-list">${content}</div><div class="dialog-buttons"><button class="button" id="back-to-backups">返回</button></div>`,
      'ROLLBACK');
    document.querySelector('#back-to-backups').onclick = openEnhancedDataTools;
    document.querySelectorAll('[data-recovery]').forEach(button => button.onclick = () => openRecoveryArchive(button.dataset.recovery));
    document.querySelectorAll('[data-rollback]').forEach(button => button.onclick = async () => {
      try {
        const info = await window.pywebview.api.choose_rollback_for_restore(button.dataset.rollback);
        if (info.error) throw new Error(info.error);
        confirmRestore(info);
      } catch (error) {
        toast(error.message);
      }
    });
  } catch (error) {
    toast(error.message);
  }
}

document.querySelector('#backup-tools').onclick = openEnhancedDataTools;
api('/api/about').then(info => {
  document.querySelector('#about-version').textContent = `版本 ${info.version}`;
}).catch(() => {
  document.querySelector('#about-version').textContent = '版本未知';
});
document.querySelector('#open-log-folder').onclick = async () => {
  try {
    const result = await window.pywebview.api.open_log_folder();
    if (result.error) throw new Error(result.error);
  } catch (error) {
    toast(error.message);
  }
};
document.querySelector('#open-project-page').onclick = async () => {
  try {
    const result = await window.pywebview.api.open_project_page();
    if (result.error) throw new Error(result.error);
  } catch (error) {
    toast(error.message);
  }
};

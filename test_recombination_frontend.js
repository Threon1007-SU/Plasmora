const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');

const source = fs.readFileSync('recombination/app.js', 'utf8');
const elements = new Map();
function element(id) {
  if (!elements.has(id)) elements.set(id, {innerHTML: '', textContent: '', disabled: false, hidden: false, value: '',
    querySelectorAll: () => [], querySelector: () => null, options: [], addEventListener() {},
    showModal() { this.open = true; }, close() { this.open = false; }});
  return elements.get(id);
}
const scope = {Intl, Map, Set, window: {}, document: {getElementById: element,querySelectorAll:()=>[]}};
vm.runInNewContext(source.slice(0, source.indexOf("$('help').onclick")) + `
  globalThis.hooks={number,ready,included,newPairingDraft,render,acceptLibraryBatch,primerOptionLabel,pairSources,removeGroup,savePairings,
    setState(value){state=value;},getState(){return state;},
    setApi(value){api=value;toast=()=>{};},
    setDraft(g){pairingGroup=g.id;pairingDrafts.set(g.id,newPairingDraft(g));return pairingDraft();},
    replaceDialogs(pairing,concentrations,warnings){openPairings=pairing;openConcentrations=concentrations;showWarnings=warnings;}};
`, scope);
const hooks = scope.hooks;
const product = {pairing_id: 'p0-p1', pair_id: '01-1', included: true, selection_required: false,
  length_bp: 600, target_mass_ng: 6, concentration: 100, volume_ul: .06, role: '载体', template_name: '<template>',
  calculation_blocked: false, role_confirmation_required: false};
const group = {id: 'one', name: '<construct>', products: [product], warnings: [], primers: [{id: 0}],
  pairings: [{forward: 0, reverse: 1, included: true}], ignored: [], source: {plasmid_id: 1, version_name: '<revision>.dna', sha256: 'abc123'},
  summary: {dna_volume_ul: .06, enzyme_2x_volume_ul: .06, final_volume_ul: .12}};
hooks.setState({groups: [group]}); hooks.render();
assert.equal(element('export').disabled, false);
assert.match(element('products-body').innerHTML, /0\.12/);
assert.match(element('products-body').innerHTML, /&lt;construct&gt;/);
assert.match(element('products-body').innerHTML, /data-file-group="one"/);
assert.doesNotMatch(element('products-body').innerHTML, /abc123/, 'Source hashes belong in details');
assert.doesNotMatch(element('products-body').innerHTML, /<template>/);
assert.match(element('products-body').innerHTML, /data-remove-group="one"/);
assert.match(element('products-body').innerHTML, /删除此组体系/);
const excluded = {...product, pairing_id: 'excluded', included: false, pair_id: 'excluded-candidate'};
hooks.setState({groups: [{...group, products:[product,excluded]}]});hooks.render();
assert.doesNotMatch(element('products-body').innerHTML, /excluded-candidate/);
element('show-excluded').checked=true;hooks.render();
assert.match(element('products-body').innerHTML, /excluded-candidate/);
element('show-excluded').checked=false;
assert.equal(hooks.number(.0000001), '1.000e-7');
assert.equal(hooks.number(1.673), '1.673');
assert.match(hooks.primerOptionLabel({id:1,name:'02v2-X-r-1018',origin:{external:true,file:'other.dna'}}),/来自 other\.dna/);
assert.match(hooks.pairSources({forward:0,reverse:1},{name:'current',primers:[{origin:{file:'current',external:false}},{origin:{file:'other',external:true}}]}),/F 来源 current；R 来源 other/);
const draft = hooks.newPairingDraft(group);
draft.rows[0].included = false; draft.ignored.add(2);
assert.equal(group.pairings[0].included, true, 'Editing a draft must not mutate saved pairings');
assert.equal(group.ignored.length, 0);
hooks.setState({groups: [group, {...group, id: 'two', products: [], summary: null}]}); hooks.render();
assert.equal(element('export').disabled, true, 'One unreadable group must prevent partial final export');
hooks.setState({groups: [{...group, summary: {...group.summary, dna_volume_ul: null}}]}); hooks.render();
assert.equal(element('export').disabled, true, 'Unresolved concentrations, selection or vector must block final export');
const opened = [];
hooks.replaceDialogs(id => opened.push(['pairing', id]), groups => opened.push(['concentration', groups.map(g => g.id)]), () => opened.push(['warnings']));
hooks.acceptLibraryBatch({groups: [group, {...group, id: 'two', needs_pairing: true}], imported: ['two']});
assert.equal(opened[0][0], 'pairing'); assert.equal(opened[0][1], 'two');
opened.length = 0;
hooks.acceptLibraryBatch({groups: [group, {...group, id: 'two'}], imported: ['two']});
assert.equal(opened[0][0], 'concentration'); assert.equal(opened[0][1].join(','), 'two');
assert.match(source, /window\.parent\.pywebview\?\.api/);
assert.match(source, /desktop\.export_recombination\(\)/);

const parentSource = fs.readFileSync('recombination.js', 'utf8');
const nodes = new Map();
function node(selector) {
  if (!nodes.has(selector)) nodes.set(selector, {value: '', innerHTML: '', textContent: '', disabled: false, checked: false});
  return nodes.get(selector);
}
const items = Array.from({length: 101}, (_, i) => ({id: i + 1, name: `DNA-${i + 1}`}));
let posted;
const parent = {state: {plasmids: items}, Set, Number, JSON,
  $: node, toast() {}, openActionDialog() {}, closeActionDialog() {}, render() {},
  syncSelectAll(master, ids, selected) { master.checked = ids.length > 0 && ids.every(id => selected.has(id)); },
  sortedPlasmids: items => items, pickerMatches: (p, q) => p.name.includes(q), esc: s => s,
  api: async (url, options) => { posted = JSON.parse(options.body); return {groups: [], imported: []}; },
};
vm.runInNewContext(parentSource + '\nglobalThis.openPicker=openRecombinationPicker;', parent);
(async () => {
  hooks.setState({groups: [group,{...group,id:'two'}]});
  let removed;
  hooks.setApi(async(action,body)=>{removed={action,body};return {groups:[{...group,id:'two'}]};});
  await hooks.removeGroup('one');
  assert.equal(removed.action,'remove');assert.equal(removed.body.group,'one');
  assert.equal(hooks.getState().groups.length,1);
  assert.equal(hooks.getState().groups[0].id,'two');
  assert.equal(hooks.getState().groups[0].products[0].concentration,100);
  assert.equal(element('export').disabled,false);
  hooks.setApi(async()=>{throw new Error('移除失败');});
  await hooks.removeGroup('two');
  assert.equal(hooks.getState().groups.length,1,'Failure must retain the batch');

  const pairingGroup={...group,revision:8,primers:[{id:0,name:'F',strands:[0]},{id:1,name:'R',strands:[1]}]};
  hooks.setState({groups:[pairingGroup]});
  const edited=hooks.setDraft(pairingGroup);edited.dirty=true;
  edited.rows[0].mode='manual';
  const nameField={dataset:{field:'name'},value:'自定义名称',closest:()=>({dataset:{row:'0'}})};
  element('pairing-rows').oninput({target:nameField});
  let saved;
  hooks.setApi(async(action,body)=>{saved={action,body};return {groups:[pairingGroup]};});
  assert.equal(await hooks.savePairings(),true);
  assert.equal(saved.body.revision,8);
  assert.equal(saved.body.pairings[0].name,'自定义名称');
  hooks.setDraft(pairingGroup);
  hooks.setState({groups:[{...pairingGroup,revision:9}]});
  await hooks.savePairings();
  assert.equal(saved.body.revision,8,'Submission must use the revision from the original draft');
  opened.length=0;
  await element('pairing-next').onclick();
  assert.equal(opened[0][0],'concentration','Saving and advancing must open the new saved products');
  hooks.setApi(async()=>{throw new Error('保存失败');});
  opened.length=0;
  await element('pairing-next').onclick();
  assert.equal(opened.length,0,'Failed pairing save must not advance to concentrations');
  await parent.openPicker(items, true);
  assert.match(node('#assembly-count').textContent, /已选 100/);
  node('#assembly-search').value = '101'; node('#assembly-search').oninput();
  node('#assembly-all').checked = true; node('#assembly-all').onchange();
  assert.match(node('#assembly-error').textContent, /每批最多 100/);
  assert.match(node('#assembly-count').textContent, /已选 100/);
  const frame = {contentWindow: {acceptLibraryBatch() {}}, getAttribute() { return 'loaded'; }};
  nodes.set('#recombination-frame', frame);
  node('#assembly-search').value = ''; node('#assembly-search').oninput();
  await node('#assembly-add').onclick();
  assert.equal(posted.plasmid_ids.length, 100, 'Hidden selections must survive search filtering');
  assert.equal(parent.state.view, 'recombination');
  await parent.openPicker(items, true);
  node('#assembly-search').value = '101'; node('#assembly-search').oninput();
  node('#assembly-none').onclick();
  assert.match(node('#assembly-count').textContent, /已选 0/);
  assert.equal(node('#assembly-add').disabled, true);
  node('#assembly-search').value = ''; node('#assembly-search').oninput();
  assert.doesNotMatch(node('#assembly-list').innerHTML, / checked/);
  console.log('Recombination: simplified rendering, single-group removal, save-before-next, workflow routing, file isolation, native export, search selection and batch limit: OK');
})().catch(error => { console.error(error); process.exitCode = 1; });

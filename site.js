'use strict';
const get = id => document.getElementById(id);
const data = async path => {
  const response = await fetch(path);
  if (!response.ok) throw new Error(path);
  return response.json();
};
const label = id => 'D' + String(id).padStart(2, '0');
function mapDemo({nodes, edges, paths, keys}) {
  const svg = get('graph');
  const node = id => nodes[id - 1];
  const warm = '#ffb775', mint = '#7fe5cd';
  const stories = [
    [document.querySelector('h1').textContent, get('summary').textContent],
    ['109 decisions depend on it.', 'Each person now appears on only one side of the split. You only need the accuracy report today. How many of those 109 choices could change that report?']
  ];
  let stage = 0, selected = 52;
  const make = (name, attrs, parent=svg) => {
    const el = document.createElementNS('http://www.w3.org/2000/svg', name);
    for (const [key,val] of Object.entries(attrs)) el.setAttribute(key,val);
    parent.append(el);
    return el;
  };
  function describe(id) {
    get('node').textContent=label(id);
    get('description').textContent=id===1 && stage ? 'Split by person' : node(id).text;
  }
  function focus(id) {
    if (stage && paths[id]) {
      stage=2; selected=id; paint();
    } else describe(id);
  }
  function paint() {
    const current = stage===2 ? selected : 1;
    const count = paths[selected].length;
    const later = Object.keys(paths).length - count;
    const active = new Set(stage===2 ? [1,...paths[current]] : [1]);
    const highlight = id => active.has(id) ? mint : stage && paths[id] ? warm : '#8a9ba9';
    const screen = stories[stage] || [
      count + ' to review. ' + later + ' can wait.',
      'The teal path shows the choices to check for ' + label(current) + '. The rest of the affected work stays pending. You can continue in the same Codex chat.'
    ];
    document.querySelector('h1').textContent=screen[0];
    get('summary').textContent=screen[1];
    get('legend').textContent=['255 dependencies','109 to review',count+' on this path'][stage];
    get('legend').style.color=stage===2?mint:stage?warm:'';
    get('reset').hidden=!stage;
    get('watch').hidden=!!stage;
    get('advance').hidden=stage===2;
    get('advance').textContent=stage?'Check report D52':'Split by person';
    get('try').hidden=stage!==2;
    get('paths').hidden=stage!==2;
    get('target').value=String(selected);
    get('trail').replaceChildren();
    if (stage===2) {
      get('listTitle').textContent=count+' '+(count===1?'decision':'decisions')+' on this path';
      for (const id of [...paths[selected]].sort((a,b) => a-b)) {
        const li=document.createElement('li'), tag=document.createElement('b');
        tag.textContent=label(id);
        li.append(tag,node(id).text);
        get('trail').append(li);
      }
    }
    svg.replaceChildren();
    const track=make('g', {class:'edge'});
    const selectedEdges=make('g', {class:'edge'});
    for (const [a,b,...parts] of edges) {
      const route=active.has(a)&&active.has(b);
      const flagged=stage && (a===1 || paths[a]) && paths[b];
      const d='M'+node(a).xy.join(' ')+parts.map(p=>(p.length===2?' L':' C')+p.join(' ')).join('');
      make('path',{d,stroke:route?mint:flagged?'#a47548':'#586b78','stroke-width':route?5:2.2,opacity:route?1:stage===2?.42:.75},route?selectedEdges:track);
    }
    for (const {id,xy:[cx,cy]} of nodes) {
      const hot=id===current || id===1 || id===52 && stage===1;
      const radius=hot?13:keys.includes(id)?10:7.2;
      const fill=highlight(id);
      if(hot) make('circle',{cx,cy,r:20,fill:'none',stroke:fill,'stroke-width':2.5});
      const dot=make('circle',{cx,cy,fill,r:radius,class:'dot',opacity:stage===2 && !active.has(id)?.64:1});
      dot.addEventListener('pointerenter',()=>describe(id));
      dot.addEventListener('click',()=>focus(id));
      if(hot) {
        const first=id===1;
        make('text',{x:Math.min(1300,cx+(first?26:0)),y:cy<60?cy+65:cy+(first?61:-43),'text-anchor':first?'start':'middle',fill,class:'map-label'}).textContent=label(id);
      }
    }
    svg.setAttribute('aria-label',get('legend').textContent+' in this 190-decision example. '+screen[0]);
    describe(current);
  }
  for(const {id,title,text} of nodes) {
    if(paths[id]) get('target').add(new Option(label(id)+' · '+(title || text),id));
  }
  get('target').onchange=e=>focus(Number(e.target.value));
  get('advance').onclick=()=>{
    stage++;paint();
    if(stage===2) get('try').focus({preventScroll:true});
  };
  get('advance').disabled=false;
  get('reset').onclick=()=>{
    stage=0;selected=52;get('trail').parentNode.open=false;paint();
    get('advance').focus({preventScroll:true});
  };
  svg.addEventListener('pointerleave',()=>describe(stage===2?selected:1));
  paint();
}
function chatDemo({runs}) {
  let mode='native';
  function draw(id, values, written) {
    const container=get(id);
    container.replaceChildren();
    for(let n=1;n<=6;n++) {
      const cell=document.createElement('b');
      const included=values.includes(n);
      const future=n>written;
      cell.className=included?'present':future?'future':'past';
      cell.textContent=future?'·':String(n);
      cell.setAttribute('aria-label','Turn '+n+(included?' included':future?' not written yet':' omitted'));
      container.append(cell);
    }
  }
  function render() {
    const i=Number(get('turn').value);
    const stock=mode==='stock';
    get('record').disabled=stock;
    get('record').parentNode.hidden=stock;
    const quiet=!stock && !get('record').checked;
    const run=runs[quiet?'quiet-'+mode:mode];
    const row=run[i-1];
    const next=row.after_record;
    get('calls').textContent=run.reduce((n,r)=>n+r.model_requests,0)+' requests total';
    get('turnLabel').textContent='Turn '+i+' of 6';
    get('turn').setAttribute('aria-valuetext',get('turnLabel').textContent);
    get('question').textContent=row.prompt;
    draw('user',row.user,i);
    draw('assistant',row.assistant,i-1);
    get('beforeLabel').textContent=next?'Replies before':'Prior replies';
    get('afterRow').hidden=!next;
    if(next) {
      get('afterLabel').textContent='Replies after';
      draw('after',next.assistant,i-1);
    }
    get('selectionRow').hidden=get('ruleRow').hidden=get('toolRow').hidden=stock || quiet;
    get('callsMade').textContent=(next||row).tool_decisions.join(' + ') || 'None';
    const beforeRule=row.rules.includes('I01');
    const afterRule=next?next.rules.includes('I01'):beforeRule;
    get('rule').textContent=beforeRule===afterRule?(beforeRule?'In scope':'Out of scope'):
      afterRule?'Enters scope':'Leaves scope';
    const cards=record=>record.decisions.join(' + ') || 'None';
    get('path').textContent=cards(row)+(next?' → '+cards(next):'');
    get('explain').textContent=stock?'Stock Codex keeps the previous replies in this run.'
      :quiet?'Tracking adds instructions for Codex. With no choices recorded here, all earlier replies stay in place.'
      :i===1?'The first decision brings the file order rule into the next request in this same turn.'
      :i===5 && mode==='native'?'The four export replies drop out. Codex still sees your five prompts and the earlier choices inside tool calls.'
      :i===5?'D03 starts the log viewer. Codex still sees all four export replies and the earlier tool calls.'
      :i===2?'D01 selects a web download. Your file order rule travels with it.'
      :i<5?'The preview depends on the export. The file order rule still applies.'
      :mode==='portable'?'The map points to the viewer. All five previous replies remain in this request.'
      :'Only reply 5 concerns the viewer. All six user prompts remain in this request.';
    for(const el of document.querySelectorAll('[data-mode]')) {
      el.setAttribute('aria-pressed',el.dataset.mode===mode);
    }
  }
  get('turn').oninput=render;
  get('record').onchange=render;
  for(const el of document.querySelectorAll('[data-mode]')) el.onclick=()=>{mode=el.dataset.mode;render()};
  render();
}
const film=get('film'), recording=film.querySelector('video');
get('watch').onclick=e=>{
  if(!film.showModal || !recording.canPlayType('video/mp4; codecs="avc1.640029"'))return;
  e.preventDefault();
  if(!recording.poster)recording.poster='preview.png?v=224';
  film.showModal();
  recording.currentTime=0;
  recording.play().catch(()=>{});
};
film.onclose=()=>recording.pause();
get('close').onclick=()=>film.close();
data('sample.json').then(mapDemo).catch(()=>{get('advance').hidden=true;get('description').textContent='Map unavailable. Watch the terminal recording instead.'});
data('six-turns.json?v=2').then(chatDemo).catch(()=>{get('comparison').textContent='Reload to try the six-turn replay.'});

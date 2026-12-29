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
  function render() {
    const i=Number(get('turn').value);
    const stock=mode==='stock';
    get('record').disabled=stock;
    get('record').parentNode.hidden=stock;
    const quiet=!stock && !get('record').checked;
    const row=runs[quiet?'quiet-'+mode:mode][i-1];
    get('turnLabel').textContent='Turn '+i+' of 6';
    get('question').textContent=row.prompt;
    for(const role of ['assistant','user']) {
      get(role).replaceChildren();
      for(let n=1;n<=6;n++) {
        const b=document.createElement('b');
        const future=n>i || role==='assistant' && n===i;
        const included=row[role].includes(n);
        b.className=included?'present':future?'future':'past';
        b.textContent=future?'·':String(n);
        b.setAttribute('aria-label','Turn '+n+(included?' included':future?' not written yet':' omitted'));
        get(role).append(b);
      }
    }
    const info=stock?'Stock Codex keeps the ordinary chat history.'
      :quiet?'Tracking is on. The assistant records no choices, so the graph leaves the earlier replies in place.'
      :i===1?'There are no recorded choices yet.'
      :i===5?'The new topic just arrived. All four earlier replies are still in this request.'
      :i<5?'The export work is still relevant. Its prior replies remain in the request.'
      :mode==='portable'?'The graph now points to the log viewer. All five previous replies remain in chat.'
      :'Only reply 5 concerns the log viewer. The four earlier replies stay in your history. All six user messages remain in the request.';
    get('explain').textContent=info;
    document.querySelectorAll('[data-mode]').forEach(el=>el.setAttribute('aria-pressed',el.dataset.mode===mode));
  }
  get('turn').oninput=render;
  get('record').onchange=render;
  for(const el of document.querySelectorAll('[data-mode]')) el.onclick=()=>{mode=el.dataset.mode;render()};
  render();
}
const film=get('film'), recording=film.querySelector('video');
get('watch').onclick=e=>{
  if(!film.showModal || !recording.canPlayType('video/mp4'))return;
  e.preventDefault();
  film.showModal();
  recording.play().catch(()=>{});
};
film.onclose=()=>recording.pause();
get('close').onclick=()=>film.close();
data('sample.json').then(mapDemo).catch(()=>{get('advance').hidden=true;get('description').textContent='Map unavailable. Watch the terminal recording instead.'});
data('six-turns.json').then(chatDemo).catch(()=>{get('comparison').textContent='Reload to try the six-turn replay.'});

// Rendering only. The recorded values remain authoritative. Energized paths
// are three-valued deductions from scan-end samples, never execution evidence.
"use strict";
const $ = id => document.getElementById(id);
const data = JSON.parse($("data").textContent);
const replay = data.mode === "replay";
let editor = null;
const groups = [
  ["I", "输入", data.signals.inputs], ["Q", "输出", data.signals.outputs],
  ["M", "内部变量与引脚", data.watch_types || {}], ["?", "声明可见 · 未采样", {}]
];
const types = new Map(), keys = [], ioKeys = new Set();
function bindPoints() {
  groups[0][2]=data.signals.inputs;
  groups[1][2]=data.signals.outputs;
  groups[2][2]=data.watch_types || {};
  types.clear(); ioKeys.clear();
  for (const [group, , map] of groups.slice(0,3))
    for (const [name,type] of Object.entries(map)) {
      const key=name.toUpperCase();
      types.set(key,type);
      if (group==="I" || group==="Q") ioKeys.add(key);
    }
  // Keep declared-but-omitted leaves visible without inventing a value,
  // a hardware address or a binding for another build's data.
  const absent=Object.entries(data.declared || {}).filter(([name])=>!types.has(name));
  groups[3][2]=Object.fromEntries(absent);
  for (const [name,type] of absent) types.set(name,type);
  keys.splice(0,keys.length,...types.keys());
}
bindPoints();
const esc = value => String(value).replaceAll("&","&amp;").replaceAll("<","&lt;")
  .replaceAll(">","&gt;").replaceAll('"',"&quot;").replaceAll("'","&#39;");
const plot = $("viewport");
let tab = data.networks.some(n => n.kind !== "st") ? "ladder" : "source";
let selected = "", line = 0, timer, following = !replay, index = 0;
let frames = replay ? data.traces[0].frames : [];
const historyFrames = [];
let gap = false, hasSample = false;
let currentFrame=null, onlyUnknown=false, onlyIO=false;
// A browser-local, scan-end snapshot, never a source of current values.
// Comparing two observations says nothing about transitions between them.
let baseFrame=null, onlyChanged=false;
function forgetBase() { baseFrame=null; onlyChanged=false; }
// Active only during synchronous drawing of a particular FB definition.
// Relative names in one instance must never resolve to another instance.
let pointScope="";
let quality = replay ? "replay" : "starting", age = 0, values = {};
const known = v => v !== null && v !== undefined;
const tone = v => !known(v) ? "warn" : typeof v === "number" ? "num" : v ? "on" : "off";
const text = (v, key) => !known(v) ? "未知" : typeof v === "boolean" ? (v ? "1" : "0") :
  String(v) + (types.get(pointScope+key) === "TIME" ? " ms" : "");
const value = key => values[pointScope+key] ?? null;
const tag = key => `<span class="value ${tone(value(key))}">${esc(text(value(key),key))}</span>`;
const pad = n => String(n).padStart(2,"0");
const healthy = () => ["running","completed","stopped","replay"].includes(quality);
const related = (key, ref) => key === ref || key.startsWith(ref + ".") || key.startsWith(ref+"[");
const keysFor = name => types.has(name) ? [name] : keys.filter(key => related(key,name));
const lineKeys = n => [...new Set((data.references[n-1] || []).flatMap(keysFor))];
const captions = {replaced:"本地程序已切换，请刷新",idle:"离线编辑",running:"实时监视", replay:"场景回放", starting:"等待采样", completed:"已结束 · 历史值",
  stopped:"已停止 · 历史值", "stale-unverified":"数据过期", "sample-unverified":"采样校验失败",
  "bundle-changed-unverified":"构建已改变", offline:"连接中断", unknown:"采样停止 · 未知",
  "exited-unverified":"运行状态未确认", faulted:"运行异常"};
const descriptions = {events:"本次扫描实际执行的已跟踪语句 · 数值取自每条语句完成时",
  edit:"编辑同一份 ST 草稿",ladder:"通路按扫描末值推导 · 点击线圈查看条件", source:"行内标注为扫描末值 · 点击变量联动定位",
  timeline:"横轴为采样帧 · 各行独立缩放 · 点击曲线定位"};

function signals() {
  const query = $("filter").value.trim().toUpperCase();
  // Count the displayed frame's actual readings, including zero and FALSE.
  // Text searches and unknown/change filters never inflate coverage.
  $("ioOnly").hidden=!ioKeys.size || ioKeys.size===keys.length;
  if ($("ioOnly").hidden) onlyIO=false;
  $("ioOnly").setAttribute("aria-pressed",String(onlyIO));
  $("ioOnly").title=onlyIO?"显示全部变量和引脚":"只看项目输入和输出";
  const scope=onlyIO?[...ioKeys]:keys;
  const missing=scope.filter(k=>!known(value(k))).length;
  const comparable=baseFrame ? scope.filter(k=>known(baseFrame.values[k]) && known(value(k))) : [];
  const changes=new Set(comparable.filter(k=>baseFrame.values[k]!==value(k)));
  if (!comparable.length) onlyChanged=false;
  $("baselineTools").hidden=data.mode==="offline";
  $("captureBase").disabled=!currentFrame || missing===scope.length;
  $("captureBase").textContent=baseFrame?"基准 #"+baseFrame.scan:"设为基准";
  $("captureBase").title=baseFrame?"基准 #"+baseFrame.scan+" · 点击改用当前显示帧":"以当前显示的采样帧作为比较基准";
  $("clearBase").hidden=!baseFrame;
  $("changedOnly").disabled=!comparable.length;
  $("changedOnly").textContent="只看变化"+(baseFrame?" "+(comparable.length?changes.size:"—"):"");
  $("changedOnly").title=baseFrame?"两帧均有值 "+comparable.length+" / "+scope.length+" · 未知值不参与比较":"请先设置基准帧";
  $("changedOnly").setAttribute("aria-pressed",String(onlyChanged));
  $("unknownOnly").textContent="未知 "+missing;
  $("unknownOnly").setAttribute("aria-pressed",String(onlyUnknown));
  $("unknownOnly").title=onlyUnknown?"取消未知过滤":"仅查看当前没有有效数值的接口";
  let html = "", count = 0;
  for (const [symbol,title,map] of groups) {
    if (onlyIO && symbol!=="I" && symbol!=="Q") continue;
    const rows = Object.keys(map).filter(k => (!onlyUnknown || !known(value(k.toUpperCase()))) &&
      (!onlyChanged || changes.has(k.toUpperCase())) &&
      (k.toUpperCase()+" "+map[k]).includes(query));
    if (!rows.length) continue;
    count += rows.length;
    html += `<div class="group"><b>${symbol}</b>${title}<span>${rows.length}</span></div>`;
    for (const name of rows) {
      const key = name.toUpperCase(), v = value(key);
      const previous=changes.has(key)?text(baseFrame.values[key],key):"";
      const hint=known(v)?(previous?previous+" → ":"")+text(v,key):
        symbol==="?"?"仅声明，未绑定采样":!hasSample?(captions[quality]||"未采样"):"本帧没有有效值";
      html += `<button class="point ${selected===key?"selected":""}" data-key="${esc(key)}" draggable="${!!data.editor}"
        aria-pressed="${selected===key}" title="${esc(name)} · ${esc(map[name])} · ${esc(hint)}">
        <i class="lamp ${tone(v)}"></i><span class="name">${esc(name)}</span>
        <span class="type">${esc(map[name])}</span>
        ${previous?'<span class="previous">'+esc(previous)+' →</span>':""}${tag(key)}</button>`;
    }
  }
  $("total").textContent = "有值 "+(scope.length-missing)+"/"+scope.length;
  $("total").title=(onlyIO?"输入输出":"全部变量")+" · 当前帧有值数 / 总数 · 筛选后显示 "+count+" 项";
  $("signals").innerHTML = html || '<p class="empty">'+(onlyChanged&&!changes.size?"可比较的接口均与基准相同":"没有匹配的变量")+'</p>';
}

// Resolve scalar comparisons only. Unknown inputs, unsupported expressions
// and ambiguous numeric operations cannot assert a path. No eval or ST VM.
function operand(raw) {
  const s = raw.trim();
  if (types.has(pointScope+s)) return types.get(pointScope+s) === "TIME" ? null : value(s);
  if (/^(TRUE|FALSE)$/.test(s)) return s==="TRUE";
  if (/^[+-]?\d+(?:\.\d+)?(?:E[+-]?\d+)?$/.test(s) && Number.isFinite(+s)) return +s;
  const mod = /^\(\s*([A-Z_]\w*)\s+MOD\s+(\d+)\s*\)$/.exec(s);
  if (mod && Number.isInteger(value(mod[1])) && +mod[2]>0) return value(mod[1]) % +mod[2];
  return null;
}
function contact(c) {
  if (c.unobserved || c.before_write || !hasSample) return null;
  if (c.variable==="TRUE" || c.variable==="FALSE") return c.variable==="TRUE";
  if (!c.op) return typeof value(c.variable) === "boolean" ? value(c.variable) : null;
  let a = operand(c.left), b = operand(c.right);
  if (!known(a) || !known(b) || typeof a !== typeof b) return null;
  if ([types.get(pointScope+c.left),types.get(pointScope+c.right)].includes("REAL")) {
    a = Math.fround(a); b = Math.fround(b);
    if (!Number.isFinite(a) || !Number.isFinite(b)) return null;
  }
  return ({"=":a===b,"<>":a!==b,"<":a<b,"<=":a<=b,">":a>b,">=":a>=b})[c.op] ?? null;
}
const and = (a,b) => a===false || b===false ? false : a===true && b===true ? true : null;
const or = (a,b) => a===true || b===true ? true : a===false && b===false ? false : null;
const closed = c => known(contact(c)) ? contact(c) !== c.negated : null;
const power = paths => hasSample ? paths.reduce((acc,path) =>
  or(acc, path.reduce((v,c) => and(v,closed(c)), true)), false) : null;

// Explain the first open contact of each parallel branch, never inferring a
// failed write or the historical cause of a latched value from this sample.
function inspect() {
  const rows = [];
  if (selected && tab==="ladder" && hasSample) {
    for (const r of data.networks) {
      if (r.target!==selected || !["coil","set","reset"].includes(r.kind)) continue;
      const title = {coil:"通路",set:"置位条件",reset:"复位条件"}[r.kind];
      if (r.flow_unknown || r.dynamic_target) continue;
      const paths=r.effective_paths||r.paths;
      const result = power(paths);
      const state = !known(result) ? "未知" : result ? "成立" : "不成立";
      const reasons = [];
      if (!result) {
        for (const path of paths) {
          const c = path.find(p=>closed(p)===false) || path.find(p=>!known(closed(p)));
          if (!c) continue;
          const name = c.op ? (c.negated?"NOT ":"")+c.variable : c.variable;
          const why = !known(closed(c)) ? " 未知" : c.op ? " 不成立" :
            " = "+text(value(c.variable))+"（需 "+(c.negated?0:1)+"）";
          const key = c.op ? c.left : c.variable;
          const link = types.has(key) ? `<button data-key="${esc(key)}">${esc(name)}</button>` : esc(name);
          reasons.push(link+why);
        }
      }
      const blockers = [...new Set(reasons)];
      const extra = blockers.length>4?" 等 "+blockers.length+" 项":"";
      rows.push(`<span class="${tone(result)}">L${r.line} ${title}${state}　${blockers.slice(0,4).join("、")}${extra}</span>`);
    }
  }
  $("inspection").hidden = !rows.length;
  $("inspection").innerHTML = `<b>${esc(selected)} = ${esc(text(value(selected),selected))}</b>　`+rows.join("");
}
const label = (x,y,s,cls="",anchor="middle") =>
  `<text x="${x}" y="${y}" class="${cls}" text-anchor="${anchor}">${esc(s)}</text>`;
const wire = (x,y,x2,y2,v) => `<path d="M${x} ${y} L${x2} ${y2}" class="wire ${tone(v)}"/>`;
const picked = key => selected && selected===pointScope+key ? "picked" : "";
function element(key, content, hint) {
  const interactive = types.has(pointScope+key) ? `data-key="${esc(pointScope+key)}"` : "";
  return `<g ${interactive}><title>${esc(hint)}</title>${content}</g>`;
}
function drawContact(c,x,y) {
  const key = c.op ? c.left : c.variable, v = contact(c);
  const cls = tone(closed(c));
  const status = c.before_write ? "写入前未知" : c.op && known(v) ?
    text(operand(c.left))+" "+c.op+" "+text(operand(c.right)) : text(v,key);
  const symbol = c.op ?
    `<rect x="-21" y="-11" width="42" height="22" rx="2" class="symbol ${cls}"/>` +
      label(0,4,c.negated ? ({"=":"<>","<>":"=",">=":"<","<=":">",">":"<=","<":">="})[c.op] : c.op,cls) :
    `<path class="symbol ${cls}" d="M-10 -11v22 M10 -11v22 ${c.negated?"M-14 14L14 -14":""}"/>`;
  return element(key, `<g transform="translate(${x} ${y})">` +
    '<rect x="-29" y="-32" width="58" height="66" fill="transparent"/>' +
    label(0,-19,c.op && c.negated ? "NOT ("+c.variable+")" : c.variable,"label "+picked(key))+symbol+
    label(0,28,status,c.op?cls:tone(v))+"</g>", c.variable+" · "+(c.negated?"取反 · ":"")+status);
}
function drawCoil(r,x,y,total) {
  const v = r.dynamic_target?null:value(r.target), letter = ({set:"S",reset:"R"})[r.kind] || "";
  // A later network may overwrite this same output in the same scan.
  // Only the path energizes the symbol. The caption is the final reading.
  const state = tone(total);
  return element(r.target, `<g transform="translate(${x} ${y})">` +
    '<rect x="-29" y="-32" width="58" height="66" fill="transparent"/>' +
    label(0,-19,r.target,"label "+picked(r.target)) +
    `<path class="symbol ${state}" d="M-8 -12Q-23 0 -8 12 M8 -12Q23 0 8 12"/>` +
    label(0,4,letter,state)+label(0,28,"末值 "+text(v,r.target),tone(v))+"</g>",r.text);
}

// Show actual block pins, including the elapsed time and state accumulated by
// MatIEC. An unconditional FB call is not a TRUE output or proof of activity.
function pinReading(r,k) {
  // The reference shows its actual variable after the scan. A compiler
  // may also expose a separate copy of the pin at the last invocation.
  const ref = r.inouts?.[k];
  const pinKey = r.target+"."+k;
  const key = ref || (r.procedure ? r.observed?.[k] : pinKey);
  const v = key ? value(key) : null;
  const desc = (ref?"↔ ":"")+k+"  "+text(v,key);
  let hint = key ? (ref || r.procedure ? "实参扫描末值 · " : "")+key+" · "+text(v,key) : "无独立采样";
  if (ref && !r.procedure && known(value(pinKey))) hint+=" · 引脚 "+pinKey+" = "+text(value(pinKey),pinKey);
  return {key:key||"",v,desc,hint};
}
function drawBlock(r,x,y,w,inputs,outputs) {
  const rows = Math.max(1,inputs.length,outputs.length), h = 32 + 23*rows;
  const left = x-w/2, top = y-h/2;
  let html = `<rect class="block" x="${left}" y="${top}" width="${w}" height="${h}" rx="4"/>
    <rect class="block-title" x="${left+1}" y="${top+1}" width="${w-2}" height="24" rx="3"/>`;
  html += label(left+12,top+17,r.block,"label","start")+label(left+w-12,top+17,r.procedure?"过程":r.target,"note","end");
  function pin(k,i,out) {
    const {key,v,desc,hint} = pinReading(r,k);
    const yy = top+42+i*23;
    const link = out ? r.outputs[k] : r.pins[k];
    let row = label(left+(out?w-12:12),yy,desc,tone(v)+" "+picked(key),out?"end":"start");
    if (link) {
      const a = left+(out?w:0), b = a+(out?17:-17);
      row += wire(a,yy-4,b,yy-4,v);
      row += label(b+(out?6:-6),yy,link,"note",out?"start":"end");
    }
    return `<g data-pin="${esc(k)}">${element(key,row,hint)}</g>`;
  }
  inputs.forEach((k,i)=>html+=pin(k,i,false));
  outputs.forEach((k,i)=>html+=pin(k,i,true));
  return html;
}

function drawing(r, available, editable) {
  if (r.kind==="st") return `<pre class="raw">${esc(r.text)}</pre>`;
  if (r.kind==="label") {
    const name=esc(r.target)+":";
    const target=editable?`<button data-action="rename_label">${name}</button>`:`<b>${name}</b>`;
    return `<div class="jump"><span>⚑</span>标签 ${target}</div>`;
  }
  if (r.kind==="jump") return '<div class="jump"><span>↱</span><b>'+esc(r.target)+
    '</b> '+(r.target==="EXIT"?"退出当前循环":"结束当前调用")+'</div>';
  const block = r.kind==="block", move = r.kind==="move", jump = r.kind==="goto";
  const paths = r.paths.length ? r.paths : [[]];
  const cols = Math.max(0,...paths.map(p=>p.length));
  const inputs = r.inputs || [], outputs = r.results || [];
  const guarded = !r.paths.length || cols>0;
  const longest = arr => Math.max(0,...arr.map(s=>s.length));
  const fieldWidth = Math.max(134, 8*longest(paths.flat().map(c=>c.variable+(c.op?"      ":"")))+34);
  const pinWidth = names => 8*longest(names.map(k=>pinReading(r,k).desc));
  const boxWidth = block ? Math.max(272, 8*(r.target.length+r.block.length)+60,
    60+pinWidth(inputs)+pinWidth(outputs)) : 0;
  const margin = block ? Math.max(135, 8*longest([...Object.values(r.pins),...Object.values(r.outputs)])+55) : 0;
  const actionWidth = block ? boxWidth+margin*2 : move ? Math.max(250,8*(r.expression.length+r.target.length)+92)
    : jump ? Math.max(208,8*r.target.length+120) : Math.max(154,8*r.target.length+42);
  const w = Math.max(available, cols*fieldWidth+actionWidth+85);
  const h = Math.max(90,paths.length*70+14, block? 58+23*Math.max(inputs.length,outputs.length,1):0);
  const cy = h/2, left = 26, right = w-26;
  const start = left+20, end = right-actionWidth, target = end+actionWidth/2;
  const first = cy-(paths.length-1)*35, last = cy+(paths.length-1)*35;
  let html = `<svg role="img" aria-label="${esc(r.text)}" width="${w}" height="${h}" viewBox="0 0 ${w} ${h}">
    <path class="rail" d="M${left} 0V${h} M${right} 0V${h}"/>`;
  const supply = hasSample && !r.flow_unknown ? (r.supply_paths ? power(r.supply_paths) : true) : null;
  const total = and(supply,power(r.paths));
  if (!block || guarded) {
    html += wire(left,cy,start,cy,supply)+wire(start,first,start,last,supply);
    html += wire(end,first,end,last,total);
    paths.forEach((path,i)=>{
      const y = first + i*70;
      let from = start, v = hasSample ? and(supply,r.paths.length>0) : null;
      path.forEach((c,j)=>{
        const x = start+Math.round((end-start)*(j+.5)/path.length);
        const dx = c.op ? 21 : 10;
        html += wire(from,y,x-dx,y,v) + `<g data-path="${i}" data-contact="${j}">${drawContact(c,x,y)}</g>`;
        from=x+dx; v=and(v,closed(c));
      });
      html+=wire(from,y,end,y,v);
      if (!path.length && !r.flow_unknown)
        html+=label((start+end)/2,y-9,r.paths.length?"TRUE":"FALSE",tone(v));
    });
  }
  if (jump) {
    const offset=end+12;
    html+=wire(end,cy,offset,cy,total);
    html+=`<g ${editable?'data-action="redirect"':""}><title>修改跳转目标</title>
      <path class="block" d="M${offset} ${cy-25} H${right-16} L${right} ${cy} L${right-16} ${cy+25} H${offset}Z"/>`;
    html+=label(target,cy-4,(r.destination>r.id?"↳":"↰")+" JMP "+r.target,"label")+"</g>";
    html+=`<g ${editable?'data-follow="'+r.destination+'"':""}>`+
      label(target,cy+15,(editable?"定位网络 ":"网络 ")+pad(r.destination+1)+(editable?" ↗":""),"note")+"</g>";
  } else if (block) {
    const x = guarded ? target : w/2;
    if (guarded) html+=wire(end,cy,x-boxWidth/2,cy,total);
    html+=drawBlock(r,x,cy,boxWidth,inputs,outputs);
  } else if (move) {
    const dx = actionWidth/2-18;
    html+=wire(end,cy,target-dx,cy,total)+wire(target+dx,cy,right,cy,total);
    html+=`<rect class="block" x="${target-dx}" y="${cy-29}" width="${dx*2}" height="58" rx="4"/>`;
    html+='<g data-action="rhs">'+label(target,cy-7,r.expression+" → "+r.target,"label "+picked(r.target))+"</g>";
    const result=r.dynamic_target?null:value(r.target);
    html+='<g data-action="target">'+label(target,cy+16,text(result,r.target),tone(result))+"</g>";
  } else {
    html+=wire(end,cy,target-15,cy,total)+'<g data-coil="">'+drawCoil(r,target,cy,total)+"</g>";
    html+=wire(target+15,cy,right,cy,total);
    if (r.guard_paths) {
      const enable = power(r.guard_paths);
      html+=label(left+9,14,"EN "+text(enable),tone(enable),"start");
    }
  }
  return html+"</svg>";
}

// Only a matching compiler site with the same source position may contribute
// an execution count. A missing event in a truncated scan proves nothing.
function executions(n,prefix) {
  if (!hasSample || !currentFrame?.trace || !data.trace_sites || n.start==null) return "";
  if (n.column==null) {
    const prefix=Array.from(data.source).slice(0,n.start).join("");
    n.column=Array.from(prefix.slice(prefix.lastIndexOf("\n")+1)).length+1;
  }
  const site=data.trace_sites.find(s=>s.kind!=="read" && s.line===n.line && s.column===n.column && s.target===prefix+n.target);
  if (!site) return "";
  const events=currentFrame.trace.filter(ev=>ev.site===site.site);
  const partial=currentFrame.trace_dropped>0;
  if (!events.length && partial) return "";
  let caption=events.length?(partial?"至少 ":"")+"执行 "+events.length+" 次":"未执行";
  const show=events=>{
    const series=events.map(e=>(e.target!==site.target?e.target+" = ":"")+text(e.values[e.target],e.target));
    return (series.length>5?[...series.slice(0,2),"…",...series.slice(-2)]:series).join(" → ");
  };
  if (events.length===1 && site.kind==="assign" && !site.dynamic && known(events[0].values[site.target])
      && events[0].values[site.target]!==value(site.target)) {
    caption+=" · 写入 "+text(events[0].values[site.target],site.target);
  } else if ((events.length>1 || events.length && site.dynamic) && site.kind==="assign") {
    caption+=" · "+show(events);
  }
  const ids=new Set(data.trace_sites.filter(s=>s.kind==="read" && s.statement===site.site).map(s=>s.site));
  const reads=currentFrame.trace.filter(e=>ids.has(e.site));
  const hint=currentFrame.trace.filter(e=>ids.has(e.site)||e.site===site.site)
    .map(e=>Object.entries(e.values).map(([k,v])=>k+" = "+text(v,k)).join("  ")).join("\n");
  return `<span class="ran ${events.length?"done":""}" title="${esc(hint||caption)}">${esc(caption)}</span>`+
    (reads.length?`<span class="reads" title="${esc(hint)}">读取 ${esc(show(reads))}</span>`:"");
}

// Pin values are the bound variables at scan end, never evaluations of
// arbitrary expressions. A nested result is a link, not a sampled value.
function instructionPins(n,editable) {
  if (!n.calls?.length) return "";
  function item(content,title,attrs="") {
    return editable && attrs?`<button type="button" ${attrs} title="${esc(title)}">${content}</button>`:
      `<span title="${esc(title)}">${content}</span>`;
  }
  const names={statement:"调用",rhs:"运算",pin:"引脚",condition:"条件",selector:"选择",from:"起点",to:"终点",by:"步长"};
  const nodes=n.calls.map(call=>{
    const title=(call.kind==="unknown"?"签名未知 · ":"")+(names[call.role]||"调用")+" · L"+call.line;
    const head=item(esc(call.name),title,call.renamable?`data-call="${call.id}"`:"");
    const ports=call.ports.map((p,i)=>{
      const link=p.child==null?esc(p.value):"↳ "+esc(n.calls[p.child].name);
      const label=esc(p.formal||p.name);
      const info=p.type?" · "+p.type:"";
      const arrow=p.direction==="inout"?" ↔ ":p.direction==="out"?" → ":p.direction==="arg" && !p.formal?" · ":" ← ";
      return item(`<b>${label}</b>${arrow}${link}`+(p.variable?tag(p.variable):""),
        title+info+" · "+p.value+(p.variable?" · 扫描末值":""),p.editable?`data-call="${call.id}" data-port="${i}"`:"");
    });
    return `<div class="instruction"><strong>${head}</strong>${ports.join("")}</div>`;
  });
  const result=n.kind==="instruction" && n.target?
    '<div class="result">'+item(esc(n.rhs),"修改运算表达式",'data-action="instruction_rhs"')+
    item("→ "+esc(n.target)+tag(n.target),"赋值目标 · 扫描末值",'data-action="instruction_target"')+"</div>":"";
  return `<div class="pins">${nodes.join("")}${result}</div>`;
}
function controlHeader(n, editable=false) {
  return (n.controls || []).map((region,i)=>{
    const can=editable && region.fields.some(f=>f.editable);
    const title="第 "+region.line+" 行"+(can?" · 修改控制条件":"");
    // A loop index can already be past its upper bound at scan end. These
    // labels must not be mistaken for the predicate at an earlier iteration.
    const fields=region.fields.map(f=>f.value.trim().toUpperCase());
    if (region.counter) fields.push(region.counter);
    const readings=[...new Set(fields)].filter(k=>hasSample && types.has(pointScope+k));
    const content=esc(region.text)+(readings.length?'<small>末值 '+readings.map(k=>
      esc(k)+" = "+esc(text(value(k),k))).join(" · ")+"</small>":"");
    return can?`<button type="button" data-region="${i}" title="${title}">${content}</button>`:
      `<span title="${title}">${content}</span>`;
  }).join('<i>›</i>');
}
function networkBody(n,width,editable=false,prefix="") {
  const ran=executions(n,prefix);
  pointScope=prefix;
  const status=hasSample;
  try {
    const parts=[controlHeader(n,editable),ran];
    if (n.flow_unknown) {
      if (hasSample) parts.push('<span class="uncertain">路径未推导</span>');
      hasSample=false;
    }
    const header=parts.filter(Boolean).join("");
    return (header?'<div class="scope">'+header+"</div>":"")+
      (n.kind==="instruction"?"":drawing(n,width,editable))+instructionPins(n,editable);
  } finally {hasSample=status;pointScope="";}
}
function ladder() {
  const gutter = window.innerWidth<=760?43:window.innerWidth<=980?52:72;
  const available = plot.clientWidth-gutter;
  return data.networks.map((r,i)=>{
    const refs = new Set(lineKeys(r.line));
    for (const c of r.paths.flat()) {
      refs.add(c.variable);
      if (c.op) for (const k of [c.left,c.right]) refs.add(k);
    }
    const hit = selected ? refs.has(selected) : r.line===line;
    return `<div class="network ${hit?"hit":""}" data-line="${r.line}">
      <div class="idx"><b>${pad(i+1)}</b><button data-source="${r.line}" title="定位 ST 第 ${r.line} 行">L${r.line} ↗</button></div>
      <div class="drawing">${networkBody(r,available)}</div></div>`;
  }).join("");
}

function source() {
  const keyword = /\b(PROGRAM|END_PROGRAM|VAR|VAR_INPUT|VAR_OUTPUT|END_VAR|IF|THEN|ELSIF|ELSE|END_IF|NOT|AND|OR|XOR|MOD|TRUE|FALSE|CONFIGURATION|END_CONFIGURATION|RESOURCE|END_RESOURCE|TASK)\b/gi;
  return '<div class="code">'+data.source.split("\n").map((s,i)=>{
    const arrays = data.indexed?.[i+1] || [];
    const refs = [...new Set([...lineKeys(i+1), ...arrays.flatMap(keysFor).slice(0,64)])];
    const hit = line===i+1 || refs.includes(selected);
    const comment = /^\s*(\(\*|\/\/|\*)/.test(s);
    const html = comment ? esc(s) : esc(s).replace(keyword,"<b>$1</b>");
    return `<div class="line ${hit?"hit":""} ${comment?"comment":""}" data-line="${i+1}">
      <span>${i+1}</span><div class="statement"><code>${html}</code><div class="badges">`+
      (arrays.length?'<span class="array-note">动态下标 · 组内扫描末值</span>':"")+
      refs.map(k=>`<button class="value ${tone(value(k))}" data-key="${esc(k)}">${esc(k)} = ${esc(text(value(k),k))}</button>`).join("")+
      "</div></div></div>";
  }).join("")+"</div>";
}

function timeline() {
  if (!frames.length) return '<p class="empty">等待第一帧数据</p>';
  const n = frames.length, x = i => n===1 ? 500 : i*1000/(n-1);
  return keys.map(k=>{
    const samples = frames.map(f=>f.values[k]);
    const numbers = samples.filter(known).map(Number);
    const bit = types.get(k)==="BOOL";
    const lo = bit ? 0 : Math.min(...numbers), hi = bit ? 1 : Math.max(...numbers);
    const y = v => lo===hi ? 25 : 43-36*(Number(v)-lo)/(hi-lo);
    let path = "";
    samples.forEach((v,i)=>{
      if (!known(v)) return;
      const step = known(samples[i-1]) && !frames[i].gapBefore ?
        `H${x(i)} V${y(v)}` : `M${x(i)} ${y(v)}h0.1`;
      path += step;
    });
    const cursor = healthy() || !following;
    const range = numbers.length ? text(lo,k)+" – "+text(hi,k) : "未知";
    return `<div class="trace ${selected===k?"hit":""}">
      <button data-key="${esc(k)}">${esc(k)} ${tag(k)}</button>
      <svg role="img" aria-label="${esc(k+" "+range)}" viewBox="0 0 1000 50" preserveAspectRatio="none">
      <title>${esc(k+" · "+range)}</title>
      <path d="${path}" stroke="${bit?"#008468":"#135eb7"}" fill="none" stroke-linecap="round"
       stroke-width="2" vector-effect="non-scaling-stroke"/>
      ${cursor?`<path d="M${x(index)} 0v50" stroke="#c46410" stroke-width="2" vector-effect="non-scaling-stroke"/>`:""}
      </svg></div>`;
  }).join("");
}

// Each event is emitted at a validated statement site. Multiple rows may
// share a line or even a site (loop). Never reconstruct them from end values.
function events(frame) {
  if (!frame) return '<p class="empty">暂无可用采样</p>';
  if (!frame.trace) return '<p class="empty">此构建未开启执行轨迹</p>';
  const lost = frame.trace_dropped ? `<p class="event-note">容量限制，本扫描另有 ${frame.trace_dropped} 条未记录。</p>` : "";
  return lost+(frame.trace.map((item,i)=>{
    const hits = Object.entries(item.values);
    const hit = selected ? hits.some(([k])=>related(k,selected)) : item.line===line;
    return `<div class="event-row ${hit?"hit":""}">
      <span>${pad(i+1)}</span><button data-source="${item.line}" title="列 ${item.column}">L${item.line} ↗</button>
      <div><strong>${item.kind==="call"?"调用":item.kind==="read"?"读取":"赋值"}　${esc(item.target)}</strong>
      <div class="badges">${hits.map(([k,v])=>`<button class="value ${tone(v)}" data-key="${esc(k)}">${esc(k)} = ${esc(text(v,k))}</button>`).join("")}</div></div></div>`;
  }).join("") || '<p class="empty">本次扫描未记录语句事件</p>');
}

function render(locate=false) {
  // Keep the source of a native drag in the DOM, freezing the *whole* frame.
  // Invalid or replaced samples always take priority over a pending gesture.
  if (editor?.dragging()) {
    if (quality==="running" || quality==="replay") {
      $("status").textContent="拖动中 · 画面已冻结";
      $("status").className="";
      return;
    }
    editor.cancelDrag();
  }
  const frame = healthy() || !following ? frames[index] : null;
  currentFrame=frame;
  hasSample = !!frame;
  values = frame?.values || {};
  const historical = !following && !replay && data.mode!=="offline";
  showIdentity();
  $("status").textContent = (historical?"已冻结 · ":"") + (historical&&quality==="running" ? "历史值" : captions[quality] || "未确认");
  $("status").className = !healthy()?"warn":quality==="running" && following?"running":"";
  $("scan").textContent = frame?"#"+frame.scan+(replay?" / "+frames.length:""):"—";
  $("elapsed").textContent = frame?Number(frame.elapsed_ms.toFixed(2))+" ms":"—";
  $("timing").textContent = [data.cycle_ms?"周期 "+data.cycle_ms+" ms":"",
    following && quality==="running" ? "样本 "+age+" ms 前":""].filter(Boolean).join(" · ");
  document.querySelector('[data-tab="events"]').hidden = !data.trace_sites?.length && !frame?.trace;
  $("explanation").textContent = descriptions[tab];
  $("clear").hidden = !selected && !line;
  $("clear").textContent = (selected || "L"+line)+" ×";
  $("clear").title = "清除定位";
  document.querySelectorAll("[data-tab]").forEach(btn=>btn.setAttribute("aria-pressed",String(btn.dataset.tab===tab)));
  const warnings = tab==="edit" ? [] : [...data.warnings];
  if (data.watch_limited) warnings.push("复合类型或维度超过采样能力，部分成员不可用。");
  if (data.omitted) warnings.push("采样容量限制，已省略 "+data.omitted+" 个内部观测点。");
  if (!healthy() && quality!=="starting" && quality!=="idle") warnings.unshift("当前值不可用。历史采样仅供回看。");
  $("notice").hidden = !warnings.length;
  $("notice").textContent = warnings.join(" ");
  if (replay) {
    const passed = data.traces[$("scenario").selectedIndex].passed;
    $("scenario-state").textContent = passed?"通过":"失败";
    $("scenario-state").className = passed?"":"warn";
  } else {
    $("live-caption").textContent = "最近 "+frames.length+" 帧 · "+(following?"跟随采样":"冻结查看");
  }
  $("seek").max = Math.max(0,frames.length-1);
  $("seek").value = index;
  $("seek").disabled = frames.length<2;
  $("prev").disabled = !index;
  $("next").disabled = index>=frames.length-1;
  const active = replay ? !!timer : following;
  const caption = replay ? (active?"暂停":"播放") : (active?"冻结画面":"返回最新帧");
  $("play").disabled = frames.length===0;
  $("play").title = caption;
  $("play").setAttribute("aria-label",caption);
  $("play").innerHTML = `<svg viewBox="0 0 24 24"><path d="${active?"M6 5h4v14H6zm8 0h4v14h-4z":"M7 4v16l13-8z"}"/></svg>`;
  const focused = document.activeElement;
  const scroll = [...plot.querySelectorAll(".drawing")].map(d=>d.scrollLeft);
  signals();
  inspect();
  if (editor) {
    editor.paint(tab==="edit",locate);
    plot.hidden = tab==="edit";
    if (plot.hidden) return;
  }
  plot.className = tab;
  plot.innerHTML = tab==="ladder" ? ladder() : tab==="source" ? source() : tab==="events" ? events(frame) : timeline();
  plot.querySelectorAll(".drawing").forEach((d,i)=>{ if (scroll[i]) d.scrollLeft=scroll[i]; });
  if (focused.dataset.key || focused.dataset.source) {
    const attr = focused.dataset.key ? "key" : "source";
    const area = focused.classList.contains("point") ? $("signals") : plot;
    const btn = [...area.querySelectorAll("button[data-"+attr+"]")].find(el=>el.dataset[attr]===focused.dataset[attr]);
    btn?.focus({preventScroll:true});
  }
  if (locate) {
    const hit = plot.querySelector(".hit");
    if (hit) hit.scrollIntoView({block:"center",inline:"nearest"});
    else plot.scrollTop = 0;
  }
}

function pause() { clearInterval(timer); timer = null; following = false; }
function seek(i) {
  if (!frames.length) return;
  pause(); index = Math.max(0,Math.min(i,frames.length-1)); render();
}
$("play").onclick = ()=>{
  if (!replay) {
    following = !following;
    if (following) frames = historyFrames.slice();
    if (following) index = Math.max(0,frames.length-1);
  } else if (timer) pause();
  else {
    if (index===frames.length-1) index=0;
    timer = setInterval(()=>{
      if (index < frames.length-1) index++;
      if (index === frames.length-1) pause();
      render();
    },500);
  }
  render();
};
$("seek").oninput = e=>seek(Number(e.target.value));
$("prev").onclick = ()=>seek(index-1);
$("next").onclick = ()=>seek(index+1);
$("scenario").onchange = e=>{
  forgetBase();
  pause(); frames = data.traces[e.target.selectedIndex].frames; index=0; render();
};
$("filter").oninput = signals;
$("ioOnly").onclick = ()=>{onlyIO=!onlyIO;signals();};
$("unknownOnly").onclick = ()=>{onlyUnknown=!onlyUnknown;onlyChanged=false;signals();};
$("captureBase").onclick = ()=>{
  if (!currentFrame) return;
  baseFrame={scan:currentFrame.scan, values:{...currentFrame.values}};
  onlyChanged=onlyUnknown=false;
  signals();
};
$("changedOnly").onclick=()=>{onlyChanged=!onlyChanged;onlyUnknown=false;signals();};
$("clearBase").onclick=()=>{forgetBase();signals();};
$("clear").onclick = ()=>{selected=""; line=0; render();};
document.addEventListener("click", e=>{
  if (editor && e.composedPath().includes($("studio"))) return;
  const el = e.target.closest("[data-tab],[data-key],[data-source],.trace svg");
  if (!el) return;
  if (el.matches(".trace svg")) {
    const rect=el.getBoundingClientRect();
    seek(Math.round((e.clientX-rect.left)*(frames.length-1)/rect.width)); return;
  }
  if (el.dataset.tab) tab=el.dataset.tab;
  else if (el.dataset.source) {tab="source"; line=Number(el.dataset.source); selected="";}
  else {selected = selected===el.dataset.key?"":el.dataset.key; line=0;}
  render(true);
});
const sessionId = () => replay ? data.traces[$("scenario").selectedIndex]?.run_id : data.run_id;
function showIdentity() {
  // Source and session belong to the observed program or selected scenario.
  // A save only changes the draft on disk. It never updates this identity.
  const run=sessionId();
  const source=data.source_sha256?.slice(0,8) || "未知";
  const label=data.mode==="offline"?"工程 ST":quality==="replaced"?"原 ST":"ST";
  const session=data.interfaces_only?"观察会话":"会话";
  const summary=label+" "+source+(run?" · "+session+" "+run.slice(0,8):"");
  const field=$("sampleVersion");
  if (field.textContent!==summary) field.textContent=summary;
  field.title=summary+" · 采样信息中可查看完整标识";
}
$("details").onclick = ()=>{
  const run = sessionId();
  const rows = {"来源":$("origin").textContent,"目标":data.target,[data.interfaces_only?"本机观察会话":"会话"]:run,
    "源码 SHA-256":data.source_sha256,"构建":data.build_hash,"程序":data.program_hash,"可执行文件":data.binary_sha256};
  if (replay) Object.assign(rows,{"报告创建时间":data.created_at,"场景 SHA-256":data.scenarios_sha256});
  if (data.vendor_catalog_sha256) rows["厂商接口声明 SHA-256（未验证执行）"]=data.vendor_catalog_sha256;
  if (data.application_target) rows["工程目标（未连接）"]=data.application_target;
  $("info").innerHTML = "<dl>"+Object.entries(rows).map(([k,v])=>`<dt>${k}</dt><dd>${esc(v||"未知")}</dd>`).join("")+
    "</dl>线圈和引脚显示采样值。通路由扫描末值推导，不能证明某条语句实际执行。"+
    (data.trace_sites?.length ? "执行轨迹仅涵盖已插桩语句。" : "")+
    (data.mode==="offline"?"未关联任何运行或回放。":data.mode==="adapter"?"接口值与来源由项目适配器报告，未独立核实设备写入。":"本机 MatIEC 运行结果，未连接物理 I/O。")+
    (replay?"回放每 500 ms 前进一扫描，底栏时间为 IEC 虚拟时间。":"仅保留浏览器最近 300 帧，采样间可能漏掉短脉冲。");
  $("identity").showModal();
};
// Apply the producer's live-sample age limit in the browser too. In a
// background tab timers can be delayed. Recheck on return and count transport
// time conservatively, even when the next HTTP response has not arrived yet.
let expiresAt=0,expiryTimer;
function expireSample() {
  if (!expiresAt || quality!=="running") return;
  clearTimeout(expiryTimer);
  const left=expiresAt-Date.now();
  if (left>0) expiryTimer=setTimeout(expireSample,left);
  else ingest({status:"stale-unverified",frame:null});
}
document.addEventListener("visibilitychange",expireSample);
window.addEventListener("pageshow",expireSample);
function ingest(item) {
  clearTimeout(expiryTimer); expiresAt=0;
  if (data.editor?.live && item.run_id && (item.run_id!==data.run_id || item.source_sha256!==data.source_sha256)) {
    forgetBase();
    pause(); historyFrames.length=0; frames=[]; index=0; following=true;
    quality="replaced"; data.warnings.unshift("运行会话已更新，请导出未保存的草稿并刷新页面。");
    render(); return;
  }
  quality = item.status;
  age = item.age_ms || 0;
  if (quality==="running") {
    const budget=Math.max(500,3*(data.runtime_sample_ms || data.interval_ms));
    if (!item.frame || age>=budget) quality="stale-unverified";
    else {
      expiresAt=Date.now()+budget-age;
      expiryTimer=setTimeout(expireSample,budget-age);
    }
  }
  if (item.frame && healthy()) {
    const prev = historyFrames.at(-1);
    if (!prev || prev.scan!==item.frame.scan) {
      historyFrames.push({...item.frame,gapBefore:gap});
      if (historyFrames.length>300) historyFrames.shift();
      gap=false;
    } else if (item.status!=="running") historyFrames[historyFrames.length-1]=item.frame;
    if (following) { frames=historyFrames.slice(); index=frames.length-1; }
  } else gap=true;
  render();
}
async function poll() {
  const started=Date.now();
  const abort = new AbortController();
  const timeout = setTimeout(()=>abort.abort(),Math.max(1000,data.interval_ms*2));
  try {
    const res = await fetch("sample",{cache:"no-store",signal:abort.signal});
    if (!res.ok) throw new Error("sample unavailable");
    const item=await res.json();
    item.age_ms=(item.age_ms || 0)+Math.max(0,Date.now()-started);
    ingest(item);
  } catch {
    ingest({status:"offline"});
  } finally { clearTimeout(timeout); }
  if (["running","starting","stale-unverified","offline"].includes(quality)) setTimeout(poll,data.interval_ms);
}

$("project").textContent = data.project;
const locationName=data.mode==="adapter"?"外部":data.mode==="offline"?"离线":"本机";
$("origin").textContent=data.application_target?"本机模拟 · "+data.application_target+" 未连接":locationName+" · "+data.target;
$("origin").title=$("origin").textContent;
document.title = data.project+" · PLC-IDF 逻辑监视";
$("scenario").hidden = !replay;
$("live-caption").hidden = replay;
$("scenario-state").hidden = !replay;
if (replay) {
  for (const trace of data.traces) $("scenario").add(new Option(trace.name));
}
window.addEventListener("resize",()=>render());
if (data.interfaces_only) {
  tab="timeline";
  $("origin").textContent+=" · 接口快照";
  for (const id of ["source","ladder"]) document.querySelector('[data-tab="'+id+'"]').hidden=true;
}
if (data.editor) {
  if (data.mode==="offline") {
    quality="idle"; following=false;
    $("live-caption").hidden=true;
    for (const btn of document.querySelectorAll("nav [data-tab]")) btn.hidden=true;
    document.querySelector("footer").hidden=true;
  }
  for (const [tabName,title] of [["ladder","采样梯形图"],["source","采样 ST"]]) {
    document.querySelector('[data-tab="'+tabName+'"]').lastChild.textContent=title;
  }
  editor=createEditor();
  tab="edit";
}
render();
if (!replay && data.mode!=="offline") poll();

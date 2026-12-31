// The ST string is authoritative. Changes are pure server-side source edits
// until an explicit, revision-checked save. An older response can never win
// over a newer text edit, and only matching builds may color a draft.
function createEditor() {
  const input=$("draft"), graph=$("draftgraph"), props=$("properties");
  const button=document.createElement("button");
  button.dataset.tab="edit";
  button.innerHTML='<svg viewBox="0 0 24 24"><path d="M4 4h7M4 4v16h16v-7M9 15l1-4L19 2l3 3-9 9z"/></svg>双向编辑';
  document.querySelector("nav").prepend(button);
  $("details").lastChild.textContent="采样信息";
  $("filename").textContent=data.editor.name;
  $("compare").hidden=$("verify").hidden=!data.editor.verify;
  $("restartLocal").hidden=!data.editor.live;
  document.title=data.project+" · PLC-IDF 双向编辑";
  let model=null, parsed=null, saved="", revision="", pending, version=0;
  let active=0, path=0, contactIndex=0, pin="", locked=false, busy=false;
  let history=[], future=[], lastTyped=0, previous="", dragging=null, op=null, level=0;
  let unit="";
  // The XML buffer may be incomplete while typing. Keep the last valid ST
  // revision until the matching import and analysis have both succeeded.
  const xml=$("xmlDraft");
  let xmlSource=null, lastXml="", xmlError=null, xmlPending=false, xmlRequest=0, xmlDebounce;
  const fbd=$("fbdView"), canvas=$("fbdCanvas");
  let fbdText="", fbdSource=null;
  const prefix=()=>unit?unit+".":"";
  const row=()=>model?.networks[active], atom=()=>row()?.paths[path]?.[contactIndex];
  const synced=()=>!xmlPending && model && parsed===input.value;
  const changed=()=>xmlPending || input.value!==saved;
  const same=()=>synced() && input.value===data.source && data.mode!=="offline" && quality!=="replaced";
  function binding() {
    // Compare against the observed source, independently of both the disk
    // revision and XML synchronization. Saving cannot bind a new program.
    const mode=data.mode==="offline"?"offline":quality==="replaced"?"replaced":
      !revision?"pending":xmlPending || input.value!==data.source?"different":same()?"matched":"pending";
    const source=replay?"回放版":data.mode==="adapter"?"上报版":"运行版";
    const labels={offline:"",replaced:"原会话已失效",different:"草稿未绑定",
      matched:"草稿与"+source+"一致",pending:"核对草稿中"};
    const hint={offline:"离线编辑 · 当前未接入采样",replaced:"请导出未保存的草稿并刷新",
      different:"变量栏显示"+source+" · 草稿数值未知",
      matched:"图中数值为扫描末值 · 分支单独标注",pending:"等待解析完成"};
    const badge=$("binding");
    if (document.body.dataset.binding!==mode) {
      document.body.dataset.binding=mode;
      badge.hidden=mode==="offline";
      badge.textContent=labels[mode];
      badge.title=hint[mode];
      $("signalTitle").textContent=mode==="different"?
        replay?"回放变量":data.mode==="adapter"?"外部变量":"运行变量":"变量监视";
    }
    if (tab==="edit") $("explanation").textContent=hint[mode];
  }
  const note=(message="",warn=false)=>{
    $("ednote").textContent=message;
    $("ednote").className=warn?"warn":"";
    $("ednote").hidden=!message;
  };
  const problem=e=>note(e.message||String(e),true);
  const call=async (action,fields={})=>{
    const res=await fetch("draft",{method:"POST",headers:{"Content-Type":"application/json","X-PLC-IDF":"draft"},
      body:JSON.stringify({action,...fields}),cache:"no-store"});
    if (!res.headers.get("content-type")?.includes("application/json")) throw Error("编辑服务未响应，请先导出草稿。");
    const answer=await res.json();
    if (!res.ok) throw Error(answer.error || "无法完成操作");
    return answer;
  };
  function state() {
    const status=$("syncState");
    const failed=xmlError===input.value, complete=synced() && xmlSource===parsed;
    const label=xmlPending?(failed?"XML 待修正":"正在读取 XML"):!synced()?"正在解析 ST":
      failed?"XML 未同步":complete?(fbdSource===parsed?"ST · LD · FBD · XML 已同步":"ST · LD · XML 已同步"):"正在生成 XML";
    if (status.textContent!==label) status.textContent=label;
    status.className=failed?"warn":complete?"synced":"";
    status.title=failed?$("xmlMode").title:complete?"同一份草稿 · 未验证编译及设备执行":label;
    $("modified").textContent=locked?"处理中…":changed()?"● 未保存":"已保存";
    $("modified").classList.toggle("dirty",changed());
    $("undo").disabled=locked || xmlPending || !history.length;
    $("redo").disabled=locked || xmlPending || !future.length;
    $("save").disabled=locked || xmlPending || !revision || !changed();
    $("verify").disabled=locked || xmlPending || busy || !revision;
    $("download").disabled=xmlPending;
    $("portable").hidden=!(xmlSource===parsed && $("unitInfo").dataset.recursive)
      && (!!unit || !model?.networks.some(n=>n.kind==="label"));
    $("portable").disabled=locked || !synced();
    $("fbdMode").disabled=locked || !complete || fbdSource!==parsed;
    $("fbdOut").disabled=$("fbdMode").disabled;
    canvas.inert=$("fbdMode").disabled;
    $("stMode").disabled=locked || xmlPending;
    $("xmlMode").disabled=locked || !synced();
    $("xmlMode").classList.toggle("exchangeFailed",!xmlPending && synced() && xmlError===input.value);
    $("xmlReset").hidden=!xmlPending;
    xml.readOnly=locked || (!xmlPending && xmlSource!==input.value);
    $("compare").disabled=locked || busy || !revision || !synced();
    const kind=$("ldFormat").value==="fbd"?"FBD":"LD";
    $("xmlout").textContent="导出 "+kind;
    $("compare").textContent=changed()?"对比已保存版":"校验 "+kind+" 往返";
    $("compare").title=changed()?"逐扫描对比已保存 ST 与当前草稿的接口值":"将 ST 按所选梯形图格式导出并重新导入，逐扫描对比两份程序的接口值";
    $("xmlout").disabled=locked || !synced();
    $("ldFormat").disabled=locked || busy;
    $("unitPick").disabled=locked || !synced();
    $("restartLocal").disabled=locked || changed() || !revision;
    $("restartLocal").title=changed()?"先保存 ST 再重新编译":"以初始状态重新启动本机程序";
    $("verify").textContent=busy?"验证中…":"验证草稿";
    $("insert").disabled=locked || !synced() || !(row()?.can_insert || model?.can_insert);
    $("addCall").hidden=!!unit;
    $("addCall").disabled=locked || !synced() || !(row()?.can_insert || model?.can_insert || row()?.kind==="instruction");
    $("wrap").disabled=locked || !synced() || row()?.wrap_last==null;
    $("wrap").title=$("wrap").disabled?"请先选择可编辑的同层网络":"将当前及后续同层网络放进条件分支或循环";
    $("import").disabled=$("reload").disabled=locked || xmlPending;
    $("rungcount").textContent=synced()?model.networks.length+" 个网络":"";
    binding();
  }
  function decorate() {
    const kw=/\b(?:PROGRAM|END_PROGRAM|FUNCTION_BLOCK|END_FUNCTION_BLOCK|FUNCTION|END_FUNCTION|JMP|GOTO|VAR|VAR_INPUT|VAR_OUTPUT|VAR_IN_OUT|END_VAR|IF|THEN|ELSIF|ELSE|END_IF|CASE|OF|END_CASE|FOR|TO|BY|DO|END_FOR|WHILE|END_WHILE|REPEAT|UNTIL|END_REPEAT|EXIT|RETURN|NOT|AND|OR|XOR|MOD|TRUE|FALSE|CONFIGURATION|END_CONFIGURATION|RESOURCE|END_RESOURCE|TASK|WITH|ON|BOOL|TIME|REAL|DINT|INT|ARRAY|STRUCT|END_STRUCT)\b|((?<!&#)\b\d+(?:\.\d+)?\b)/gi;
    let comments=false;
    const pieces=input.value.split("\n");
    const style=i=>synced() && row() && i>=row().line && i<=row().end_line?"active":"";
    $("highlight").innerHTML=pieces.map((line,i)=>{
      const com=comments || /^\s*(\(\*|\/\/)/.test(line);
      if (line.includes("(*")) comments=true;
      if (line.includes("*)")) comments=false;
      return `<span class="${style(i+1)}">${com?'<span class="com">'+esc(line)+'</span>':esc(line).replace(kw,(v,n)=>'<span class="'+(n?"num":"kw")+'">'+v+'</span>')}</span>`;
    }).join("");
    $("numbers").innerHTML=pieces.map((_,i)=>`<span class="${style(i+1)}" data-line="${i+1}">${i+1}</span>`).join("");
    syncScroll();
  }
  function syncScroll() {
    $("highlight").scrollLeft=input.scrollLeft;
    $("numbers").scrollTop=$("highlight").scrollTop=input.scrollTop;
  }
  // Show the selected line's scan-end values outside the editable text.
  // A partial draft cannot inherit readings or pin layouts from an old build.
  let cursorLine=1;
  function watchLine() {
    const strip=$("linewatch");
    const refs=synced() ? model.references[cursorLine-1] || [] : [];
    const bound=same();
    const names=new Set(refs.flatMap(ref=>{
      const matches=bound?keysFor(ref):[];
      return matches.length?matches:[ref];
    }));
    const arrays=bound?model.indexed?.[cursorLine]||[]:[];
    for (const array of arrays)
      for (const key of keysFor(prefix()+array)) names.add(key);
    const caption=bound?"扫描末值":data.mode==="offline"?"未采样":"未绑定";
    const html='<b>L'+cursorLine+' · '+caption+(arrays.length?" · 数组全组":"")+'</b>'+[...names].map(key=>{
      const v=bound?value(key):null;
      return `<span class="value ${tone(v)}">${esc(key)} = ${esc(text(v,key))}</span>`;
    }).join("");
    strip.hidden=!names.size;
    if (strip.innerHTML!==html) strip.innerHTML=html;
  }
  function position() {
    const before=input.value.slice(0,input.selectionStart), at=before.split("\n").length;
    $("position").textContent="Ln "+at+" · Col "+(before.length-before.lastIndexOf("\n"));
    if (cursorLine!==at) {cursorLine=at; $("linewatch").scrollLeft=$("linewatch").scrollTop=0;}
    watchLine();
    return at;
  }
  function toSource(focus=false,n=row()) {
    if (!row()) return;
    const start=Array.from(input.value).slice(0,n.start).join("").length;
    input.setSelectionRange(start,start);
    if (focus) input.focus({preventScroll:true});
    input.scrollTop=Math.max(0,(n.line-1)*23-input.clientHeight*.35);
    input.scrollLeft=0;
    position(); syncScroll();
  }
  function choose(id, fromSource=false, slot=null, pinName="") {
    if (!synced() || !model.networks[id]) return;
    active=id; path=slot?.path??0; contactIndex=slot?.contact??0; pin=pinName;
    decorate(); controls(); paint(true,fromSource,false);
    if (!fromSource) toSource();
  }
  function fromCursor() {
    const at=position();
    if (!synced()) return;
    const here=model.units.filter(u=>u.line<=at && at<=u.end_line);
    if (here.length && !here.some(u=>u.id===unit)) {
      switchUnit(here[0].id,false);return;
    }
    const cursor=Array.from(input.value.slice(0,input.selectionStart)).length;
    let index=model.networks.findIndex(n=>n.start<=cursor && cursor<n.end);
    if (index<0) index=model.networks.findIndex(n=>n.controls?.some(r=>r.line===at ||
      r.fields.some(f=>f.start<=cursor && cursor<=f.end)));
    if (index<0) index=model.networks.findIndex(n=>(at>=n.line && at<=n.end_line) || at===n.guard_line);
    if (index>=0 && index!==active && tab==="edit") choose(index,true);
  }
  function controls() {
    const n=row(), c=atom();
    state();
    if (!synced() || !n) {props.textContent="可直接编辑 ST，也可导入 PLCopen XML 或结构化 LD 文件。";return;}
    const tools=[];
    function add(id,caption,when=true) {
      if (when) tools.push(`<button data-op="${id}">${caption}</button>`);
    }
    let name="网络 "+pad(active+1)+" · "+(pin?n.target+"."+pin:c?c.variable:n.target||n.calls?.[0]?.name||"ST");
    function contacts() {
      add("toggle",c.negated?"转常开":"转常闭");
      add("replace","替换"); add("series","＋ 串联"); add("parallel","＋ 并联");
      add("remove","删触点",n.paths.flat().length>1);
    }
    if (n.kind==="label" || n.kind==="goto") {
      if (n.kind==="label") add("rename_label","重命名标签");
      else {
        add("redirect","跳转目标");
        add("guard",n.guard?"修改跳转条件":"＋ 条件");
        if (c && n.guard) contacts();
      }
      add("delete","删除网络",n.can_delete);
    } else if (n.kind==="instruction") {
      add("instruction_target","改目标",!!n.target);
      add("instruction_rhs","表达式",!!n.rhs);
      add("island","编辑整条语句");
    } else if (n.editable) {
      if (c && !pin && n.kind!=="jump") contacts();
      if (n.kind==="block") add("pin","编辑引脚");
      else if (n.kind==="jump") add("jump","修改跳转",n.jump_options.length>1);
      else {
        add("target","改目标");
        add("rhs","表达式");
        add("coil",n.kind==="set"?"改复位":n.kind==="reset"?"改置位":"置位 / 复位",n.kind!=="move");
      }
      add("guard",n.guard?"修改分支条件":"＋ 条件");
      add("up","上移",n.can_up); add("down","下移",n.can_down);
      add("delete","删除网络",n.can_delete);
    }
    if (n.kind==="st") add("island","编辑 ST 块");
    add("locate","定位 ST");
    props.innerHTML=`<span class="focus">${esc(name)}</span><div class="edit-tools">${tools.join("")}</div>`+
      (n.editable?"":'<span class="desc">此语句保留 ST 原文。</span>');
  }
  function paint(visible,locate=false,followSelection=true) {
    $("studio").hidden=!visible;
    if (!visible) {binding();return;}
    watchLine();
    watchFbd();
    if (dragging) return;
    state();
    if (!synced()) {
      graph.innerHTML=xmlPending?'<p class="empty">等待有效的 PLCopen XML，上一版 ST 已保留。</p>':
        '<p class="empty">正在同步 ST…</p>'; props.textContent="";return;
    }
    if (locate && followSelection && selected && !unit.startsWith("@")) {
      // Prefer the actual writer, then a bound call port, then expressions
      // and guards. Standalone function locals have no instance snapshot.
      const hit=key=>key && related(selected,prefix()+key);
      const match=model.networks.find(n=>hit(n.target)) ||
        model.networks.find(n=>[n.inouts,n.outputs,n.observed].some(p=>Object.values(p||{}).some(hit)) ||
          n.calls?.some(c=>c.ports.some(p=>hit(p.variable)))) ||
        model.networks.find(n=>n.paths.flat().some(c=>hit(c.variable)) ||
          model.references.slice(n.line-1,n.end_line).some(refs=>refs.some(key=>related(selected,key))));
      if (match && active!==match.id) {active=match.id; path=contactIndex=0;pin="";decorate();controls();toSource();}
    }
    const old=[...graph.querySelectorAll(".drawing")].map(el=>el.scrollLeft);
    const baseline=values, status=hasSample;
    if (!same() || unit.startsWith("@")) { values={}; hasSample=false; }
    try {
      graph.innerHTML=model.networks.map((n,i)=>{
        const content=networkBody(n,graph.clientWidth-50,true,prefix());
        return `<div class="network ${i===active?"chosen":""} ${n.editable?"":"locked"}" data-id="${i}">
          <div class="idx" draggable="${n.can_up||n.can_down}" title="拖动编号调整同级网络"><b>${pad(i+1)}</b><small>L${n.line}</small></div>
          <div class="drawing">${content}</div></div>`;
      }).join("") || '<p class="empty">'+esc(model.warnings.join(" ")||"还没有网络，点击「＋ 网络」添加。")+'</p>';
    } finally { values=baseline; hasSample=status; }
    graph.querySelectorAll(".drawing").forEach((el,i)=>{if(old[i]) el.scrollLeft=old[i];});
    const picked=graph.querySelector(".chosen");
    if (picked) {
      if (pin) [...picked.querySelectorAll("[data-pin]")].find(el=>el.dataset.pin===pin)?.classList.add("picked-contact");
      else picked.querySelector(`[data-path="${path}"][data-contact="${contactIndex}"]`)?.classList.add("picked-contact");
      if (locate) picked.scrollIntoView({block:"nearest",inline:"nearest"});
    }
  }
  function accept(answer, select=null) {
    model=answer.model; parsed=answer.source;
    unit=model.unit;
    const picker=$("unitPick");
    picker.replaceChildren(...model.units.map(u=>new Option(u.kind==="function"?"函数 · "+u.name:
      u.id?u.name+" · "+u.id:u.name,u.id)));
    picker.value=unit; picker.hidden=model.units.length<2;
    const info=[];
    if (data.editor.vendor_count) info.push("已加载 "+data.editor.vendor_count+" 项外部声明，未验证厂商执行");
    if ($("unitInfo").dataset.recursive && xmlSource===parsed) info.push($("unitInfo").dataset.recursive);
    if (unit) {
      const current=model.units.find(u=>u.id===unit);
      const count=model.units.filter(u=>u.name===current.name).length;
      info.push(current.kind==="function"?
        "修改 "+current.name+" 会影响所有调用处 · 函数局部变量没有独立的扫描末值":
        "观察 "+unit+" · 修改 "+current.name+" 定义会影响全部 "+count+" 个实例");
    }
    $("unitInfo").textContent=info.join(" · ");
    $("unitInfo").hidden=!info.length;
    active=Math.max(0,Math.min(select??active,model.networks.length-1));
    path=contactIndex=0;pin=""; selected="";
    decorate(); controls(); paint(tab==="edit",true);
    if (select!==null) toSource(); else fromCursor();
    if (model.warnings.length) note(model.warnings.slice(0,2).join(" "),true);
    if (xmlSource!==input.value) refreshXml();
    else if (!fbd.hidden && fbdSource===parsed) {
      const selectedName=model.units.find(u=>u.id===unit)?.name;
      const option=Array.from($("fbdPou").options).find(o=>o.value.toUpperCase()===selectedName?.toUpperCase());
      if (option && model.units.some(u=>u.name.toUpperCase()===$("fbdPou").value.toUpperCase()))
        $("fbdPou").value=option.value;
      drawFbd();
    }
  }
  // Work on a detached XML document. The import/analysis gate owns the
  // revision and undo stack, so a rejected graph never changes saved ST.
  function setFbd(result,source) {
    fbdText=result.fbd||"";
    fbdSource=fbdText?source:null;
    $("fbdMode").title=result.fbd_error||"编辑 PLCopen 功能块图";
    if (!fbd.hidden) {
      if (fbdText) drawFbd(); else language(false);
    }
  }
  $("fbdMode").onclick=()=>{
    language(false);
    $("stWrap").hidden=true;fbd.hidden=false;
    $("stMode").setAttribute("aria-pressed","false");
    $("fbdMode").setAttribute("aria-pressed","true");
    $("filename").textContent="功能块图";
    const current=model.units.find(u=>u.id===unit);
    $("fbdPou").replaceChildren(new Option(current?.name||"MAIN"));
    drawFbd();
  };
  $("fbdOut").onclick=()=>download(fbdText,"program.fbd.xml","application/xml");
  $("fbdPou").onchange=()=>{
    const target=model.units.find(u=>u.name.toUpperCase()===$("fbdPou").value.toUpperCase());
    if (target) switchUnit(target.id,true);
    drawFbd();
  };
  function watchFbd() {
    if (fbd.hidden) return;
    const bound=same() && healthy() && fbdSource===parsed;
    for (const badge of canvas.querySelectorAll("[data-reading]")) {
      const key=badge.dataset.reading, v=bound?value(key):null;
      badge.textContent=known(v)?text(v,key):"—";
      badge.className="value "+tone(v);
    }
  }
  function drawFbd() {
    const doc=new DOMParser().parseFromString(fbdText,"application/xml");
    const pick=$("fbdPou"), previous=pick.value;
    const pous=Array.from(doc.getElementsByTagNameNS("*","pou"));
    pick.replaceChildren(...pous.map(p=>new Option(p.getAttribute("name"))));
    if (pous.some(p=>p.getAttribute("name")===previous)) pick.value=previous;
    const body=pous[pick.selectedIndex]?.getElementsByTagNameNS("*","FBD")[0];
    const selectedUnit=model.units.find(u=>u.id===unit);
    const current=selectedUnit?.name.toUpperCase()===pick.value.toUpperCase()?selectedUnit:null;
    if (!body) return canvas.replaceChildren();
    const sheet=document.createElement("div"), links=document.createElementNS("http://www.w3.org/2000/svg","svg");
    sheet.className="fbdSheet";sheet.append(links);
    const nodes=new Map(Array.from(body.children,n=>[n.getAttribute("localId"),n]));
    const attr=(n,k)=>n.getAttribute(k)||"";
    const text=n=>n.querySelector("expression")?.textContent||attr(n,"typeName")||attr(n,"label")||attr(n,"name")||n.localName;
    const commit=()=>{
      if (!synced() || locked || input.value!==fbdSource) return;
      xml.value=new XMLSerializer().serializeToString(doc);
      xml.oninput();
    };
    const feedback=link=>{
      const origin=nodes.get(attr(link,"refLocalId")), dest=link.closest("block");
      return origin?.hasAttribute("instanceName") && dest &&
        +attr(origin,"executionOrderId")>=+attr(dest,"executionOrderId");
    };
    // Replacing a feedback link with an explicit operand needs its own
    // ordered input node. Only discard genuinely unused, pure leaves.
    function reconnect(wire,target,raw) {
      const old=nodes.get(attr(wire,"refLocalId"));
      if(raw.startsWith("=")){
        const value=raw.slice(1).trim();
        if (!value) return;
        const source=doc.createElementNS(body.namespaceURI,"inVariable");
        const expr=doc.createElementNS(body.namespaceURI,"expression");
        expr.textContent=value; source.append(expr);
        source.setAttribute("localId",String(Math.max(...Array.from(nodes.keys(),Number))+1));
        body.insertBefore(source,target);
        let index=0;
        for (const n of body.children) n.setAttribute("executionOrderId",String(++index));
        wire.setAttribute("refLocalId",attr(source,"localId"));
        wire.removeAttribute("formalParameter");
      } else {
        const match=/^(\d+)(?:\.([A-Za-z_]\w*))?$/.exec(raw);
        if (!match || !nodes.has(match[1])) return note("找不到该来源节点",true);
        wire.setAttribute("refLocalId",match[1]);
        if (match[2]) wire.setAttribute("formalParameter",match[2]); else wire.removeAttribute("formalParameter");
      }
      if (old?.localName==="inVariable" && !body.querySelector('connection[refLocalId="'+attr(old,"localId")+'"]')) old.remove();
      commit();
    }
    let w=0,h=0;
    for (const [id,n] of nodes) {
      const pos=n.querySelector("position"), x=Number(attr(pos,"x")), y=Number(attr(pos,"y"));
      const width=Number(attr(n,"width")),height=Number(attr(n,"height"));
      w=Math.max(w,x+width+25); h=Math.max(h,y+height+25);
      const box=document.createElement("div"), title=document.createElement("button");
      box.className="fbdBox "+n.localName;
      Object.assign(box.style,{left:x+"px",top:y+"px",width:width+"px",height:height+"px"});
      title.textContent=(attr(n,"negated")==="true"?"¬ ":"")+text(n);
      title.title="#"+id+" "+n.localName+" "+attr(n,"instanceName");
      if (n.hasAttribute("instanceName")) title.textContent+=" · "+attr(n,"instanceName");
      const expr=n.querySelector("expression");
      const field=["typeName","label","name"].find(a=>n.hasAttribute(a));
      title.disabled=!expr&&!field;
      title.onclick=()=>{
        const value=prompt("修改 "+n.localName+" #"+id,text(n))?.trim();
        if (!value || value===text(n)) return;
        if(n.localName==="label"){
          for (const jump of body.querySelectorAll("jump"))
            if(attr(jump,"label").toUpperCase()===text(n).toUpperCase()) jump.setAttribute("label",value);
        }
        if (expr) expr.textContent=value; else n.setAttribute(field,value);
        commit();
      };
      box.append(title);
      for(const pin of n.querySelectorAll("variable")) {
        const rel=pin.querySelector("relPosition");
        if (!rel) continue;
        const b=document.createElement("button"), wire=pin.querySelector("connection");
        b.className=wire?"feed":"sink";b.textContent=attr(pin,"formalParameter");
        b.style.top=(Number(attr(rel,"y"))-10)+"px";b.disabled=!wire;
        if(pin.parentElement.localName==="inOutVariables") b.textContent="↔ "+b.textContent;
        if (wire) {
          const ref=attr(wire,"refLocalId"), old=ref+"."+attr(wire,"formalParameter");
          const src=nodes.get(ref), name=src?.getAttribute("instanceName");
          b.title="来自 #"+old+(name?" · "+name+"."+attr(wire,"formalParameter"):"")+" · 点击改接";
          if(feedback(wire)){
            b.textContent="↶ "+b.textContent;
            b.classList.add("feedback");
            b.title+=" · 反馈，取本次调用前保存的输出";
          } else if(name) b.title+=" · 取前面已执行实例的输出";
          b.onclick=()=>{
            const val=prompt("输入来源编号（如 4.OUT）或 =变量名、=常量",old.replace(/\.$/,""))?.trim();
            if (val) reconnect(wire,n,val);
          };
        }
        box.append(b);
      }
      for (const conn of n.querySelectorAll("connection")) {
        const line=document.createElementNS(links.namespaceURI,"polyline");
        line.setAttribute("points",Array.from(conn.children,p=>attr(p,"x")+","+attr(p,"y")).join(" "));
        if (feedback(conn)) line.classList.add("feedback");
        links.append(line);
      }
      const number=document.createElement("small");number.textContent="#"+id;
      if (expr && current && current.kind!=="function" && !/^(TRUE|FALSE)$/i.test(expr.textContent) &&
          /^[a-z_]\w*(?:\.\w+|\[\d+\])*$/i.test(expr.textContent)) {
        const badge=document.createElement("small");
        badge.dataset.reading=current.prefix+expr.textContent.toUpperCase();
        badge.title="匹配程序的扫描末值";
        box.append(badge);
      }
      box.append(number);sheet.append(box);
    }
    sheet.style.width=w+"px";sheet.style.height=h+"px";
    canvas.replaceChildren(sheet);watchFbd();
  }

  function language(useXML) {
    fbd.hidden=true;
    $("fbdMode").setAttribute("aria-pressed","false");
    xml.hidden=!useXML; $("stWrap").hidden=useXML;
    $("xmlMode").setAttribute("aria-pressed",String(useXML));
    $("stMode").setAttribute("aria-pressed",String(!useXML));
    $("filename").textContent=useXML?"PLCopen LD · 保存为 ST":data.editor.name;
    if (!useXML) syncScroll();
    state();
  }
  async function refreshXml() {
    const id=++xmlRequest,source=input.value;
    xmlSource=xmlError=null;xml.readOnly=true;
    $("xmlMode").title="正在同步 PLCopen XML…";
    xml.value="正在生成 PLCopen XML…";
    try {
      const result=await call("export_ld",{source,format:"plcopen"});
      if (id!==xmlRequest || input.value!==source) return;
      xml.value=lastXml=result.xml; xmlSource=source; setFbd(result,source);
      $("xmlMode").title="PLCopen LD 已同步 · 修改 XML 将重建 ST 和梯形图";
      showRecursion(result);
      state();
    } catch(e) {
      if (id===xmlRequest && input.value===source) {
        xmlSource=null;xmlError=source;xml.value="";
        $("xmlMode").title="未同步 · "+e.message;
        if (!xml.hidden) {language(false);problem(e);}
        state();
      }
    }
  }
  function showRecursion(result) {
    const el=$("unitInfo");
    el.dataset.recursive=result.recursive_functions?.length?
      "递归调用 "+result.recursive_functions.join("、")+" · 仅静态检查，未验证终止和栈深度":"";
    if (el.dataset.recursive && !el.textContent.includes(el.dataset.recursive)) {
      el.textContent=[el.textContent,el.dataset.recursive].filter(Boolean).join(" · ");
      el.hidden=false;
    }
  }
  $("xmlMode").onclick=()=>{
    if (!xml.hidden) return;
    language(true);
    if (xmlSource!==input.value) refreshXml();
    note("XML 改动会重建 ST 和梯形图，原注释与排版可能变化。保存写入 ST，导出 LD 可保留 XML 文件。");
  };
  $("stMode").onclick=()=>{language(false);toSource(true);};
  $("xmlReset").onclick=()=>{
    clearTimeout(xmlDebounce);++xmlRequest;
    xmlPending=false;xmlError=null;xml.value=lastXml;
    $("xmlMode").title="PLCopen LD 已同步";
    language(false);note();controls();paint(true);
  };
  xml.oninput=()=>{
    clearTimeout(xmlDebounce);
    const id=++xmlRequest;
    xmlPending=true;xmlError=null;note();paint(true);
    xmlDebounce=setTimeout(async()=>{
      try {
        const result=await call("import",{xml:xml.value});
        if (id!==xmlRequest) return;
        let answer;
        try {answer=await call("analyze",{source:result.source,unit});}
        catch(e) {
          if (!unit || id!==xmlRequest) throw e;
          answer=await call("analyze",{source:result.source,unit:""});
        }
        if (id!==xmlRequest) return;
        if (input.value!==answer.source) remember(input.value);
        if (!answer.model.networks.length && answer.model.warnings.length)
          throw Error(answer.model.warnings[0]);
        const exchange=await call("export_ld",{source:answer.source,format:"plcopen"});
        if (id!==xmlRequest) return;
        const fromFbd=!fbd.hidden || new DOMParser().parseFromString(xml.value,"application/xml").getElementsByTagNameNS("*","FBD").length>0;
        if (fromFbd && !exchange.fbd) throw Error(exchange.fbd_error || "无法回读 FBD");
        if (fromFbd) xml.value=exchange.xml;
        xmlPending=false; xmlSource=answer.source;lastXml=xml.value;
        setFbd(exchange,answer.source);
        $("xmlMode").title="PLCopen LD 已同步";
        showRecursion(result);
        draft(answer.source,answer,active);
        note("已从 XML 更新 ST 草稿与梯形图 · 未写入工程。");
      } catch(e) {
        if (id===xmlRequest) {
          if (!fbd.hidden) language(true);
          xmlError=input.value;$("xmlMode").title=e.message;
          problem(e);state();
        }
      }
    },260);
  };
  async function analyze(select=null) {
    const v=++version;
    try {
      const result=await call("analyze",{source:input.value,unit});
      if (v===version) accept(result,select);
    } catch(e) {
      if (v!==version) return;
      // A text edit may remove or rename an instance. Return to MAIN without
      // overwriting the draft or keeping values from the vanished binding.
      if (unit) {unit="";await analyze(0);problem(e);return;}
      graph.textContent="";problem(e);
    }
  }
  function switchUnit(id,locate) {
    if (!synced() || locked || unit===id) return;
    unit=id;active=0;parsed=null;paint(true);
    analyze(locate?0:null);
  }
  $("unitPick").onchange=e=>switchUnit(e.target.value,true);
  function remember(old) {
    history.push(old);
    if (history.length>80) history.shift();
    future=[]; lastTyped=0;
  }
  function draft(next,answer=null,id=null,parse=true) {
    clearTimeout(pending); ++version; note();
    input.value=previous=next;
    if (answer) accept(answer,id);
    else {parsed=null; decorate(); state(); paint(tab==="edit"); if (parse) analyze();}
  }
  function undo(forward=false) {
    if (locked || xmlPending) return;
    const [from,to]=forward?[future,history]:[history,future];
    if (!from.length) return;
    to.push(input.value); lastTyped=0; draft(from.pop());
  }
  async function change(edit) {
    if (!synced() || locked) return;
    const v=++version;
    const where=["insert","insert_call"].includes(edit.op)?active+(row()?1:0):edit.op==="up"?active-1:edit.op==="down"?active+1:edit.to??active;
    locked=true; input.readOnly=true; state();
    try {
      const action=["portable","insert_call"].includes(edit.op)?edit.op:"change";
      const answer=await call(action,{source:input.value,unit,edit:{network:row()?.id??-1,path,contact:contactIndex,
        source_sha256:model.source_sha256,...edit}});
      if (v!==version) return;
      if (answer.xml) {
        ++xmlRequest;xmlError=null;xmlSource=answer.source;
        xml.value=lastXml=answer.xml;setFbd(answer,answer.source);showRecursion(answer);
        $("xmlMode").title="PLCopen LD 已同步";
      }
      remember(input.value); draft(answer.source,answer,where);
      if (edit.op==="portable") {
        const translated=[answer.jumps_translated?"跳转":"",answer.tail_calls_translated?"尾递归":"",
          answer.recurrences_translated?"单分支整数递推":""].filter(Boolean);
        note(translated.join("和")+"已转换为同一扫描内的循环，可撤销。请核对新程序并重新编译。");
      }
      $("editModal").close();
    } catch(e) {
      if ($("editModal").open) $("formerror").textContent=e.message;
      else problem(e);
    } finally {locked=false;input.readOnly=false;state();}
  }

  function field(label,id,value,options=[]) {
    return `<label>${esc(label)}<input id="${id}" required value="${esc(String(value||"").replace(/[\r\n]+/g," "))}" list="${id}list" autocomplete="off"></label>
      <datalist id="${id}list">${options.map(s=>`<option value="${esc(s)}"></option>`).join("")}</datalist>`;
  }
  function select(label,id,items,current) {
    return `<label>${label}<select id="${id}">${items.map(([k,caption])=>
      `<option value="${esc(k)}" ${k===current?"selected":""}>${esc(caption)}</option>`).join("")}</select></label>`;
  }
  // This form is populated only from the current program's resolved call
  // signatures. Recheck both the draft digest and all bindings on the server.
  function callRequest() {
    const edit={op:"insert_call",name:$("callName").value,inputs:{},outputs:{}};
    for (const el of $("callPins").querySelectorAll("input")) {
      const key=el.dataset.pin, value=el.value.trim();
      if (el.dataset.group==="result") edit.result=value;
      else if (value) edit[el.dataset.group][key]=value;
    }
    return edit;
  }
  function showPins(item,writable) {
    const box=$("callPins");
    box.replaceChildren();
    function add(group,name,type,caption,write,optional=false) {
      const label=document.createElement("label");
      label.textContent=caption+" · "+name+"  "+type;
      const input=document.createElement("input"),options=document.createElement("datalist");
      input.required=group!=="outputs" && !optional;
      input.autocomplete="off";input.spellcheck=false;
      input.dataset.group=group;input.dataset.pin=name;
      input.placeholder=!input.required?"可留空":write?"选择可写变量":"变量或表达式";
      options.id="pins-"+group+"-"+name;
      input.setAttribute("list",options.id);
      for (const k of write?writable:Object.keys(model.types))
        if (model.types[k]===type) options.append(new Option(k,k));
      label.append(input,options);box.append(label);
    }
    const optional=Object.keys(item.inputs).slice(item.min_inputs ?? Infinity);
    for (const [pin,type] of Object.entries(item.inputs)) {
      const ref=Object.hasOwn(item.inouts,pin), skip=optional.includes(pin);
      add("inputs",pin,type,ref?"↔ 双向":skip?"← 可选":"← 输入",ref,skip);
    }
    for (const [pin,type] of Object.entries(item.outputs)) add("outputs",pin,type,"→ 输出",true);
    if (item.result) add("result","OUT",item.result,"→ 返回值",true);
    $("callHelp").textContent=(row()?"插入到网络 "+pad(active+1)+" 后，沿用所在分支。":"创建首个网络。")+
      (item.external?"外部指令只核对声明，执行需要对应的库。":"双向引脚与返回值须连接不同的可写变量。");
    const preview=()=>{
      const req=callRequest(), args=[];
      for (const k of Object.keys(item.inputs)) {
        if (optional.includes(k) && !req.inputs[k] && !optional.slice(optional.indexOf(k)+1).some(p=>req.inputs[p])) break;
        args.push((item.result?"":k+" := ")+(req.inputs[k]||"…"));
      }
      for (const [k,v] of Object.entries(req.outputs)) args.push(k+" => "+v);
      $("callPreview").textContent=(item.result?(req.result||"…")+" := ":"")+item.name+"("+args.join(", ")+");";
      $("formerror").textContent="";
    };
    box.oninput=preview;preview();
  }
  $("addCall").onclick=async()=>{
    if (!synced() || locked || unit) return;
    const base=version, network=row()?.id??-1;
    try {
      const {items,writable}=await call("call_palette",{source:input.value,edit:{network,source_sha256:model.source_sha256}});
      if (base!==version || network!==(row()?.id??-1) || !synced() || locked || $("editModal").open) return;
      if (!items.length) return note("请先在 ST 声明函数或功能块实例，也可以载入工程外部指令声明。",true);
      op="insert_call";
      $("modalTitle").textContent="插入指令";
      const roles={block:"功能块",function:"函数",procedure:"过程"};
      const list=items.map(i=>[i.name,roles[i.kind]+" · "+i.name+(i.type!==i.name?" ("+i.type+")":"")]);
      $("fields").innerHTML=select("工程指令","callName",list)+
        '<div id="callPins"></div><p id="callHelp"></p><pre id="callPreview" aria-label="生成的 ST 预览"></pre>';
      $("callName").onchange=()=>showPins(items[$("callName").selectedIndex],writable);
      $("callName").onchange();$("editModal").showModal();$("callName").focus();
    } catch(e) {if(base===version) problem(e);}
  };
  function wrapRequest() {
    const fields={};
    for (const el of $("wrapFields").querySelectorAll("input")) {
      if (el.value.trim()) fields[el.id.slice(2)]=el.value.trim();
    }
    return {op:"wrap",kind:$("wrapKind").value,last:Number($("wrapLast").value),fields};
  }
  function setupWrap(n,names,bits) {
    // Use the same pure source operation for preview and application. A late
    // response must never replace a new range, an error or a later dialog.
    const panel=$("wrapFields"),preview=$("wrapPreview"),kind=$("wrapKind");
    const integers=names.filter(k=>/^U?[SD]?INT$/.test(model.types[k]));
    const counters=integers.filter(k=>/^[A-Z_]\w*$/.test(k) && model.writable.includes(k) &&
      !n.controls.some(c=>c.counter===k));
    let timer,seq=0;
    function update() {
      const request=++seq;
      clearTimeout(timer);
      $("formerror").textContent="";
      preview.textContent="填好参数后可在这里预览 ST。";
      if (panel.querySelector(":invalid")) return;
      const source=input.value,edit=wrapRequest();
      const tail=Array.from(source).length-model.networks[edit.last].wrap_end;
      const current=()=>seq===request && preview.isConnected && $("editModal").open &&
        !locked && input.value===source;
      timer=setTimeout(async ()=>{
        if (!current()) return;
        try {
          const result=await call("change",{source,unit,edit:{...edit,network:n.id,source_sha256:model.source_sha256}});
          if (current()) preview.textContent=Array.from(result.source).slice(n.start,tail?-tail:undefined).join("");
        } catch(e) {
          if (current()) preview.textContent=e.message;
        }
      },180);
    }
    kind.onchange=()=>{
      const what=kind.value;
      if (what==="FOR") {
        panel.innerHTML=field("计数变量","w_counter","",counters)+field("步长（默认 1）","w_by","")+
          field("起始值","w_from","",integers)+field("终止值","w_to","",integers);
        $("w_by").required=false;
      } else if (what==="CASE") {
        panel.innerHTML=field("整数选择表达式","w_selector","",integers)+field("分支标签","w_labels","");
        $("w_labels").placeholder="如 0, 2..4";
      } else {
        panel.innerHTML=field(what==="REPEAT"?"退出条件（UNTIL）":"执行条件（BOOL）","w_condition","",bits);
      }
      $("wrapHelp").textContent={
        IF:"条件成立时执行所选网络。",CASE:"仅当选择值匹配标签时执行所选网络。",
        FOR:"请使用可写整数变量和非零整数步长，核对步长方向、计数范围和数组边界。",
        WHILE:"先判断再执行。请确认循环体能让条件变为假。",
        REPEAT:"至少执行一次。请确认循环体能让退出条件变为真。"
      }[what];
      update();
    };
    panel.oninput=$("wrapLast").onchange=update;
    kind.onchange();
  }
  function edit(id,regionIndex=0) {
    if (locked || !synced()) return;
    const n=row(), c=atom();
    if (id==="locate") {language(false);toSource(true);return;}
    if (["toggle","up","down","remove","delete"].includes(id)) return change({op:id});
    if (id==="coil" && n.kind!=="coil") return change({op:id,value:n.kind==="set"?"reset":"set"});
    op=id;level=regionIndex;
    const names=Object.keys(model.types);
    const bits=[...names.filter(name=>model.types[name]==="BOOL"),
      ...keys.filter(k=>types.get(k)==="BOOL" && k.startsWith(prefix())).map(k=>k.slice(prefix().length))];
    const titles={port:"编辑指令端口",instruction_name:"修改调用名称",instruction_target:"修改赋值目标",instruction_rhs:"修改运算表达式",
      target:"修改赋值目标",rhs:"修改赋值表达式",guard:"编辑分支条件",pin:"编辑功能块引脚",wrap:"添加分支或循环",
      rename_label:"重命名标签",redirect:"修改跳转目标",
      control:"修改 "+(n?.controls?.[level]?.kind||"")+" 控制条件",jump:"修改控制跳转",island:"编辑保留的 ST 块",
      replace:"替换触点",series:"串联触点",parallel:"并联支路",insert:"插入网络",coil:"转换为锁存线圈"};
    $("modalTitle").textContent=titles[id];
    let form="";
    if (id==="wrap") {
      if (n?.wrap_last==null) return;
      const range=model.networks.slice(n.id,n.wrap_last+1).map(r=>[String(r.id),
        (r===n?"仅网络 "+pad(n.id+1):"网络 "+pad(n.id+1)+" – "+pad(r.id+1))+" · "+r.target]);
      form='<div class="wrap-range">'+select("控制结构","wrapKind",[["IF","IF 条件"],["CASE","CASE 选择"],
        ["FOR","FOR 计数循环"],["WHILE","WHILE 循环"],["REPEAT","REPEAT 循环"]])+
        select("同层网络范围","wrapLast",range)+'</div><div id="wrapFields"></div>'+
        '<p id="wrapHelp"></p><pre id="wrapPreview" aria-label="生成的 ST 预览" aria-live="polite"></pre>';
    } else if (id==="port" || id==="instruction_name") {
      const fn=n.calls[level.call], p=fn.ports[level.port];
      form=p?field(fn.name+" · "+(p.formal||p.name)+(p.type?" · "+p.type:""),"arg",p.value,
        ["out","inout"].includes(p.direction)?model.writable:names):field("指令或实例名","arg",fn.name);
      if (p?.direction==="inout") form+="<p>双向引脚必须绑定同类型的可写变量。显示值取自实参的扫描末值。</p>";
      if (fn.kind==="unknown") form+="<p>未找到声明。这里只检查调用格式，需由目标编译器验证引脚类型。</p>";
      toSource(false,p||fn);
    } else if (id==="instruction_rhs") {
      form=field("右侧表达式","arg",n.rhs,names);
    } else if (id==="instruction_target") {
      form=field("目标","arg",n.target,model.writable);
    } else if (id==="control") {
      const region=n.controls[level];
      const choices=region.fields.filter(f=>f.editable).map(f=>[f.key,f.label]);
      form=select("控制字段","controlField",choices)+field("新值","arg","")+
        "<p>将修改第 "+region.line+" 行开始的控制结构，影响其中的所有网络。</p>";
    } else if (id==="rename_label") {
      form=field("新标签名","arg",n.target)+"<p>同步更新当前程序单元中指向此标签的全部跳转。</p>";
    } else if (id==="redirect") {
      const labels=model.networks.filter(r=>r.kind==="label").map(r=>[r.target,r.target+" · L"+r.line]);
      form=select("目标标签","arg",labels,n.target);
    } else if (id==="jump") {
      form=select("跳转指令","arg",n.jump_options.map(k=>[k,k==="EXIT"?"EXIT · 退出循环":"RETURN · 结束调用"]),n.target);
    } else if (id==="island") {
      form='<label>块内源码<textarea id="arg" required spellcheck="false" rows="8"></textarea></label>'+
        "<p>保留原始 ST 语义。确认后重建图形，编译验证前不会更新运行程序。</p>";
    } else if (id==="insert") {
      form=select("网络类型","kind",[["coil","普通线圈"],["set","置位 S"],["reset","复位 R"],["move","运算赋值"],["raw","功能块调用或单条 ST"],
          ["label","声明标签"],["goto","JMP · 跳转到标签"],
          ...(n?.jump_options||[]).map(j=>[j,j==="EXIT"?"EXIT · 退出循环":"RETURN · 结束调用"])])+
        field("目标变量","dest","",model.writable)+field("导通条件或表达式","arg","",names)+
        '<p>插入到所选网络之后，沿用所在分支。新变量请先在 ST 中声明。</p>';
    } else if (id==="pin") {
      const options=[...n.inputs,...n.results].map(k=>[k,(n.inouts?.[k]?"双向 ↔  ":n.inputs.includes(k)?"输入  ":"输出  ")+k]);
      form=select("引脚","pinname",options,pin)+field("变量或引脚参数","arg","",names);
    } else if (id==="coil") {
      form=select("锁存方式","arg",[["set","置位 S"],["reset","复位 R"]])+"<p>将原表达式作为条件，条件为假时保留原值。</p>";
    } else {
      const old={target:n.target,rhs:n.rhs,guard:n.guard,replace:c?.variable||""}[id];
      form=field({target:"目标",rhs:"右侧表达式",guard:"BOOL 条件"}[id]||"触点变量或比较表达式","arg",old,
        id==="target"?model.writable:id==="rhs"?names:[...new Set(bits)]);
      if (id==="guard") form+="<p>修改 IF 或 ELSIF 会影响同一分支中的其他语句和后续分支。</p>";
      if (["series","parallel","replace"].includes(id)) form+='<label><span><input type="checkbox" style="width:auto" id="invert"> 取反（常闭）</span></label>';
    }
    $("fields").innerHTML=form;
    $("formerror").textContent="";
    if (id==="wrap") setupWrap(n,names,bits);
    if (id==="island") $("arg").value=n.text;
    if (id==="control") {
      const update=()=>{
        const field=n.controls[level].fields.find(f=>f.key===$("controlField").value);
        $("arg").value=field.value;
        toSource(false,field);
      };
      $("controlField").onchange=update;update();
    }
    if (id==="replace" && c?.negated) $("invert").checked=true;
    if (id==="pin") {
      const update=()=>{const k=$("pinname").value;$("arg").value=n.pins[k]??n.outputs[k]??"";};
      $("pinname").onchange=update;update();
    }
    if (id==="insert") $("kind").onchange=()=>{
      const jump=["EXIT","RETURN"].includes($("kind").value),raw=$("kind").value==="raw";
      const branch=["label","goto"].includes($("kind").value);
      $("dest").disabled=$("dest").parentNode.hidden=raw||jump||branch;
      $("arg").disabled=jump;$("arg").parentNode.hidden=jump;
      $("arg").parentNode.firstChild.textContent=branch?"标签名":raw?"单条 ST（含分号）":"导通条件或表达式";
      const options=branch?model.networks.filter(r=>r.kind==="label").map(r=>r.target):names;
      $("arglist").replaceChildren(...options.map(k=>new Option(k,k)));
    };
    $("editModal").showModal();
    const focus=$("wrapKind")||$("dest")||$("arg");focus.focus();focus.select?.();
  }
  $("editform").onsubmit=e=>{
    e.preventDefault();
    if (op==="insert_call") return change(callRequest());
    if (op==="wrap") return change(wrapRequest());
    let value=$("arg").value.trim();
    if (op==="port" || op==="instruction_name") return change({op,value,...level});
    if ($("invert")?.checked) value="NOT ("+value+")";
    if (op==="insert") {
      const kind=$("kind").value, dest=$("dest").value.trim();
      if (["EXIT","RETURN"].includes(kind)) value=kind+";";
      else if (kind==="label") value+=":";
      else if (kind==="goto") value="JMP "+value+";";
      else if (kind!=="raw") value=["set","reset"].includes(kind)?
        `IF ${value} THEN ${dest} := ${kind==="set"?"TRUE":"FALSE"}; END_IF;`:`${dest} := ${value};`;
    }
    change({op,value,pin:$("pinname")?.value,level,field:$("controlField")?.value});
  };
  $("cancel").onclick=()=>$("editModal").close();
  $("wrap").onclick=()=>edit("wrap");
  $("insert").onclick=()=>edit("insert");
  $("portable").onclick=()=>change({op:"portable",to:0});
  props.onclick=e=>{const id=e.target.closest("[data-op]")?.dataset.op;if(id) edit(id);};
  const slotOf=e=>{
    const hit=e.target.closest("[data-contact]")?.dataset;
    return hit?{path:Number(hit.path),contact:Number(hit.contact)}:null;
  };
  graph.onclick=e=>{
    const id=e.target.closest("[data-id]")?.dataset.id;
    if (id==null || locked || !synced()) return;
    const pinName=e.target.closest("[data-pin]")?.dataset.pin;
    const region=e.target.closest("[data-region]")?.dataset.region;
    const action=e.target.closest("[data-action]")?.dataset.action;
    const follow=e.target.closest("[data-follow]")?.dataset.follow;
    if (follow!=null) {
      choose(Number(follow));
      graph.querySelector(".chosen")?.scrollIntoView({block:"center",inline:"nearest"});
      return;
    }
    const fn=e.target.closest("[data-call]")?.dataset;
    choose(Number(id),false,slotOf(e),pinName);
    if (fn) edit(fn.port==null?"instruction_name":"port",{call:Number(fn.call),port:fn.port==null?undefined:Number(fn.port)});
    else if (region!=null) edit("control",Number(region));
    else if (action && row()?.editable) edit(action);
    else if (pinName && row()?.editable) edit("pin");
    else if (e.target.closest("[data-coil]") && row()?.editable) edit("target");
  };
  function dragBegin(e) {
    const num=e.target.closest(".idx[draggable=true]"), symbol=e.target.closest(".point");
    if (!synced() || (!num && !symbol)) return;
    dragging=num?{network:Number(num.parentElement.dataset.id)}:{key:symbol.dataset.key};
    e.dataTransfer.effectAllowed=num?"move":"copy";
    e.dataTransfer.setData("text/plain",dragging.key??String(dragging.network));
    if (quality==="running" || quality==="replay") render();
  }
  graph.ondragstart=dragBegin;
  $("signals").ondragstart=dragBegin;
  const undrop=()=>graph.querySelectorAll(".drop").forEach(x=>x.classList.remove("drop"));
  graph.ondragover=e=>{
    if (!dragging) return;
    e.preventDefault();undrop();e.target.closest(".network")?.classList.add("drop");
    e.dataTransfer.dropEffect=dragging.key?"copy":"move";
  };
  graph.ondrop=e=>{
    e.preventDefault(); const from=dragging;dragging=null;undrop();
    // Replacing a drag source while applying a drop can suppress dragend.
    // Resume even for a drop outside the selected instance.
    if (from) queueMicrotask(()=>render());
    const to=e.target.closest("[data-id]")?.dataset.id;
    if (!from || to==null) return;
    if (!from.key) {if (from.network!==Number(to)) change({network:from.network,op:"move",to:Number(to)});return;}
    if (!from.key.startsWith(prefix())) return note("请拖入当前实例内的变量。",true);
    from.key=from.key.slice(prefix().length);
    const slot=slotOf(e), coil=e.target.closest("[data-coil]"), pin=e.target.closest("[data-pin]")?.dataset.pin;
    const fn=e.target.closest("[data-port]")?.dataset;
    const target=e.target.closest("[data-action]")?.dataset.action;
    choose(Number(to),false,slot,pin);
    if (fn) return change({op:"port",call:Number(fn.call),port:Number(fn.port),value:from.key});
    if (target==="instruction_target") return change({op:target,value:from.key});
    if (row()?.kind==="instruction") return note("请将变量拖到对应的指令端口。",true);
    const action=pin?"pin":coil?"target":slot?"replace":e.shiftKey?"parallel":atom()?"series":"rhs";
    change({op:action,value:slot && atom()?.negated?"NOT "+from.key:from.key,pin});
  };
  function cancelDrag() {dragging=null;undrop();}
  document.addEventListener("dragend",()=>{cancelDrag();render();});
  input.onscroll=syncScroll;
  input.oninput=()=>{
    if (Date.now()-lastTyped>600 || future.length) remember(previous);
    lastTyped=Date.now(); previous=input.value;
    ++version;parsed=null;clearTimeout(pending);
    note();decorate();position();paint(true);pending=setTimeout(analyze,165);
  };
  input.onclick=input.onkeyup=fromCursor;
  input.onkeydown=e=>{
    if(e.key==="Tab") {
      e.preventDefault();input.setRangeText("    ",input.selectionStart,input.selectionEnd,"end");input.oninput();
    }
  };
  $("numbers").onclick=e=>{
    const n=Number(e.target.dataset.line);
    if(n) {
      const start=input.value.split("\n").slice(0,n-1).join("\n").length+(n===1?0:1);
      input.setSelectionRange(start,start);input.focus();fromCursor();
    }
  };
  $("undo").onclick=()=>undo(); $("redo").onclick=()=>undo(true);
  document.addEventListener("keydown",e=>{
    if (tab!=="edit" || $("editModal").open || !(e.metaKey||e.ctrlKey)) return;
    const k=e.key.toLowerCase();
    if (k==="s") {e.preventDefault();$("save").click();}
    if ((k==="z" || k==="y") && e.target!==xml) {e.preventDefault();undo(k==="y"||e.shiftKey);}
  });
  window.addEventListener("beforeunload",e=>{if(changed()){e.preventDefault();e.returnValue=true;}});
  $("restartLocal").onclick=async ()=>{
    if (!data.editor.live || changed() || locked) return;
    locked=true; input.readOnly=true; state();
    note("正在编译已保存的 ST，新本地实例从初始值开始。");
    try {
      await call("restart_local",{source:input.value,revision,run_id:data.run_id});
      location.reload();
    } catch(e) {locked=false; input.readOnly=false; state(); problem(e);}
  };
  $("save").onclick=async ()=>{
    const source=input.value;
    locked=true;input.readOnly=true;state();
    try {
      const result=await call("save",{source,revision});
      revision=result.revision;saved=source;
      note("已保存工程 ST · 未下装，现有运行不受影响。");
    } catch(e) {problem(e);} finally {locked=false;input.readOnly=false;state();}
  };
  async function load() {
    if (changed() && !confirm("重新载入会放弃当前草稿，继续吗？")) return;
    locked=true;input.readOnly=true;state();
    try {
      const result=await call("read");
      saved=result.source;revision=result.revision; history=[];future=[];
      draft(saved,null,null,false);await analyze();
      if (row()) toSource();
    } catch(e) {problem(e);} finally {locked=false;input.readOnly=!revision;state();}
  }
  $("reload").onclick=load;
  function download(contents,name,type) {
    const a=document.createElement("a");
    a.href=URL.createObjectURL(new Blob([contents],{type}));
    a.download=name;a.click();setTimeout(()=>URL.revokeObjectURL(a.href),1000);
  }
  $("download").onclick=()=>download(input.value,data.editor.name,"text/plain;charset=utf-8");
  $("ldFormat").onchange=state;
  $("xmlout").onclick=async ()=>{
    const source=input.value,format=$("ldFormat").value;
    try {
      const result=format==="plcopen" && xmlSource===source && !xmlPending?
        {xml:xml.value}:await call("export_ld",{source,format});
      if (input.value!==source) return note("草稿已改变，请重新导出。",true);
      const base=data.editor.name.replace(/\.st$/i,"");
      if (format==="fbd") {
        if (!result.fbd) throw Error(result.fbd_error || "FBD 无法导出");
        download(result.fbd,base+".fbd.xml","application/xml;charset=utf-8");
        note("已导出 PLCopen FBD · 连接已回读");
      } else if (format==="structured") {
        download(result.graph,base+".ld.json","application/json;charset=utf-8");
        note("已导出 PLC-IDF 结构化梯形图 · 重建 ST 与草稿一致 · 未执行程序");
      } else {
        download(result.xml,base+".ld.xml","application/xml;charset=utf-8");
        note("已导出 PLCopen LD · 图形连线和类型已回读 · 未执行程序");
      }
    } catch(e) {problem(e);}
  };
  $("compare").onclick=async ()=>{
    const source=input.value, base=revision, roundtrip=!changed(),format=$("ldFormat").value;
    busy=true;state();note("正在编译两份本地程序，并对比每一次扫描的接口值…");
    try {
      const report=await call("compare",{source,revision,roundtrip,format});
      if (input.value!==source || base!==revision) return note("草稿或已保存版已变化，未采用旧版对比结果。",true);
      const f=report.first;
      const title=(roundtrip?format==="structured"?"ST → 结构化 LD → ST":format==="fbd"?"ST → FBD → ST":"ST → PLCopen LD → ST":"已保存版 → 草稿")+
        " · "+report.scans+" 次扫描 · "+report.interfaces+" 个接口";
      const failed=report.runs.some(run=>run.summary.failed);
      const detail=f?"首处差异 "+f.scenario+"  #"+f.scan+"  "+f.elapsed_ms+" ms  "+f.signal+
        "  "+text(f.before,f.signal)+" → "+text(f.after,f.signal)+" · 共 "+report.differences+" 处差异":"所测接口值一致";
      const conversions=(report.jumps_translated?" · 已转换 JMP":"")+(report.tail_calls_translated?" · 已转换尾递归":"")+
        (report.recurrences_translated?" · 已转换整数递推":"");
      note(title+conversions+" · "+detail+(failed?" · 有验收场景失败":" · 两版均通过场景验收"),!!f || failed);
    } catch(e) {problem(e);} finally {busy=false;state();}
  };
  $("import").onclick=()=>$("xml").click();
  $("xml").onchange=async e=>{
    const file=e.target.files[0];e.target.value="";
    if (!file) return;
    if (file.size>4*1024*1024) return note("梯形图文件上限为 4 MiB",true);
    // Only a draft change can invalidate a file import. Background XML
    // rendering after undo may still be in flight for this same revision.
    const before=input.value, beforeVersion=version;
    try {
      const xml=await file.text();
      const native=file.name.toLowerCase().endsWith(".json");
      const map_io=!native && !data.application_target && data.target==="open-linux" && /\baddress\s*=/i.test(xml)
        && confirm("文件含地址。将支持的 BOOL 地址改为本地内存变量？不保留物理绑定。");
      const result=await call("import",native?{graph:xml,format:"structured"}:{xml,map_io});
      // Publish the new text and its actual network selection together.
      // A user may still type into either buffer during network analysis.
      const answer=await call("analyze",{source:result.source,unit:""});
      if (before!==input.value || beforeVersion!==version || xmlPending)
        return note("草稿已改变，请重新导入。",true);
      const mapped=Object.keys(result.memory_mappings||{}).length;
      const details=native?"保留图内的 ST 声明与任务。":`其中 ${mapped} 个地址将转为内存变量。任务周期 ${result.cycle_ms} ms。`;
      if (!confirm(`导入 ${result.networks} 个网络到当前草稿？${details}工程的接口清单不会自动更改，可撤销。`)) return;
      remember(input.value);active=0;unit="";
      xmlSource=null;
      $("ldFormat").value=native?"structured":"plcopen";draft(answer.source,answer,0);
      note("已导入草稿。请核对接口与任务设置，保存前不会替换工程文件。");
    } catch(e) {problem(e);}
  };
  $("verify").onclick=async ()=>{
    busy=true;state();const versionText=input.value;
    note("正在临时目录编译草稿并回放工程场景…");
    try {
      const answer=await call("verify",{source:versionText});
      if (input.value!==versionText) return note("草稿已变动，未采用旧版验证结果。",true);
      pause(); Object.assign(data,answer.view);
      bindPoints();
      $("scenario").replaceChildren(...data.traces.map(t=>new Option(t.name)));
      $("scenario").selectedIndex=Math.max(0,data.traces.findIndex(t=>!t.passed));
      $("scenario").onchange({target:$("scenario")});
      const s=answer.summary;
      note(`草稿回放 · ${s.passed}/${s.scenarios} 个场景通过 · ${s.assertions_passed}/${s.assertions} 条断言通过 · 未写入工程`,!!s.failed);
    } catch(e) {problem(e);} finally {busy=false;state();}
  };
  const divider=$("divider");
  function resize(x) {
    const rect=$("panes").getBoundingClientRect();
    const pct=Math.max(23,Math.min(72,100*(x-rect.left)/rect.width));
    $("studio").style.setProperty("--split",pct+"%");
    paint(true);
  }
  divider.onpointerdown=e=>{divider.setPointerCapture(e.pointerId);divider.classList.add("moving");};
  divider.onpointermove=e=>{if(divider.hasPointerCapture(e.pointerId)) resize(e.clientX);};
  divider.onlostpointercapture=()=>divider.classList.remove("moving");
  divider.onkeydown=e=>{
    if (["ArrowLeft","ArrowRight"].includes(e.key)) resize(divider.getBoundingClientRect().left+(e.key==="ArrowRight"?30:-30));
  };
  load();
  // Pull clean changes from disk (including edits made by an external ST
  // editor). Never replace a dirty local draft, even during network delays.
  let checking=false;
  setInterval(async ()=>{
    if (!revision || checking || locked || busy || dragging || $("editModal").open || document.hidden) return;
    const base=revision;
    checking=true;
    try {
      const disk=await call("read");
      if (disk.revision===base || revision!==base || locked || busy || $("editModal").open) return;
      if (changed()) {note("磁盘 ST 已修改，当前草稿已保留。请先导出，再重新载入。",true); return;}
      saved=disk.source; revision=disk.revision; history=[];future=[];draft(saved);
      note("已同步外部文件修改。");
    } catch {note("无法检查磁盘版本，当前草稿已保留。",true);}
    finally {checking=false;}
  },1500);
  return {paint,dragging:()=>!!dragging,cancelDrag};
}

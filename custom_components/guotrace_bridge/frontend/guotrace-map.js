/* GuoTrace · offline shipment map. SPDX-License-Identifier: GPL-3.0-only */
const colors = ["#147bf3", "#008a7a", "#8554e7", "#cf661a", "#007fae", "#c5487a"];
const major = new Set("北京 上海 天津 重庆 广州 深圳 杭州 南京 成都 郑州 合肥 武汉 济南 南昌 西安 长沙 沈阳 福州 贵阳 哈尔滨 青岛 昆明 海口 厦门 南宁 大连 长春 乌鲁木齐 石家庄 拉萨 兰州 太原 西宁 银川 呼和浩特 宁波 苏州".split(" "));
let pending;

function loadAtlas(version) {
  if (!pending) {
    pending = fetch("/guotrace_bridge/guotrace-atlas.json?v=" + encodeURIComponent(version), {credentials:"same-origin"})
      .then(response => {
        if (!response.ok) throw Error("atlas unavailable");
        return response.json();
      }).then(data => ({
        index: cityIndex(data.cities),
        labels: Object.entries(data.cities).sort(([a,x],[b,y]) =>
          Number(major.has(b)) - Number(major.has(a)) || x[2] - y[2]),
        land: new Path2D(data.land), lakes: new Path2D(data.lakes), rivers: new Path2D(data.rivers),
      })).catch(error => { pending = null; throw error; });
  }
  return pending;
}

export function cityIndex(cities) {
  const names = Object.keys(cities).sort((a,b) => b.length-a.length);
  const lookup = new RegExp(names.filter(n => /^[\u3400-\u9fff]+$/.test(n)).join("|"), "gu");
  return (text, structured = false) => {
    const value = String(text || "").slice(0, 160).split(/电话|热线|联系|收件人|签收人|如有|客服|详情|地址[:：]|收货地址|寄件人/)[0];
    for (const match of value.matchAll(lookup)) {
      const name = match[0], before = value.slice(0,match.index), after = value.slice(match.index+name.length);
      // Ignore streets named after cities and mentions unrelated to a scan.
      if (/^(?:大道|街道|路|大街|公路|街|巷|小区|大学|银行|酒店|公寓|花园|大厦|公司|航空|商城)/.test(after)) continue;
      if (/^(?:朝阳|和平|东方|安宁|龙海|长安|新城|东宁|兴城|永安|兴宁|义马|北安|临海|新郑|江山|高安|北海|开原|安康)$/.test(name) &&
          !/^(?:市|中转|分拨|转运|中心|集散|】|\])/.test(after) && !(structured && value===name)) continue;
      if ((structured && value===name) || /^(?:市|分拨|转运|集散|分拣|中转|快递|处理|物流|仓|中心|站|网点|港|机场|【|】|\])/.test(after) ||
          /(?:离开|到达|抵达|到达了|到|发自|运抵|来自|寄自|已到|^)[\s【\[（(]*$/.test(before)) {
        const [x,y] = cities[name];
        return {name,x,y};
      }
    }
    return null;
  };
}

const onward = /(?:正[在]?|已|将)?(?:发往|开往|去往|寄往|前往|运往|送往|将到达|即将抵达|即将到达|目的城市|下一站[：:]?|目的地[：:]?)/;
function scan(event, find) {
  const line = String(event.text || "").slice(0,280).split(/预计|预计将|预估|客服电话|如有|收件人/)[0];
  const [past, future] = line.split(onward,2);
  const location = String(event.location || "");
  const forwarded = future && find(future);
  // Never promote an estimate or the copied destination into a scan.
  const fallback = !onward.test(location) && !/预计|预估|即将/.test(location) &&
    !/预计|预估|即将/.test(event.text) && (!onward.test(line) || forwarded) && find(location,true);
  const place = find(past) || (fallback && fallback.name !== forwarded?.name ? fallback : null);
  const next = future && !/^(?:下一站|途中)/.test(future.trim()) ? find(future) : null;
  return {place, next};
}

export function routeFor(parcel, find, toTime) {
  const events = (Array.isArray(parcel.timeline) ? parcel.timeline : []).filter(e => e?.text || e?.location).slice(0,100);
  // Providers normally return newest first. Only reorder when dates are trustworthy.
  const stamp = value => Number(toTime(value)) || 0;
  if(events.every(e=>stamp(e.time))) events.sort((a,b)=>stamp(b.time)-stamp(a.time));
  const latest = {text:parcel.latest_event, location:parcel.latest_location, time:parcel.latest_time};
  const includeLatest = (latest.text || latest.location) && (!events.length || !stamp(events[0].time) ||
    (stamp(latest.time) && stamp(latest.time) >= stamp(events[0].time)));
  if (includeLatest) {
    if (!events.length || events[0].text !== latest.text) events.unshift(latest);
    else if (!events[0].location && latest.location) events[0] = latest;
  }
  let points = [];
  let next = null;
  for (const event of events) {
    const node = scan(event, find);
    if (!points.length && !next && node.next) next = node.next;
    if (!node.place || points.at(-1)?.name === node.place.name) continue;
    points.push({...node.place,time:event.time});
  }
  points.reverse();
  // Platform scans have stronger evidence than city names inferred from text.
  const resolve = names => (Array.isArray(names) ? names.slice(0,64) : [])
    .map(name=>find(name,true)).filter(Boolean)
    .filter((node,i,all)=>i===0 || all[i-1].name!==node.name);
  const scans = resolve(parcel.route_cities);
  const lastObserved = points.at(-1);
  const origin = find(parcel.origin_city,true);
  // Preserve the ordered platform scans. Fill missing intermediate stops only
  // between matching anchors; do not infer backwards travel from an older scan.
  if (scans.length) {
    if (scans.length>1 && scans[0].name!==scans.at(-1).name && (origin?.name===scans.at(-1).name ||
        (!origin && lastObserved?.name===scans[0].name && points[0]?.name===scans.at(-1).name))) {
      scans.reverse();
    }
    const merged=[];
    let cursor=-1;
    for (const p of scans) {
      const index=points.findIndex((q,i)=>i>cursor && q.name===p.name);
      if(index>=0) {
        if(cursor>=0 || scans.length===1 || (origin && points[0]?.name===origin.name)) {
          for(const between of points.slice(cursor+1,index))
            if(!scans.some(q=>q.name===between.name))merged.push(between);
        }
        cursor=index;
      }
      merged.push(index<0?p:points[index]);
    }
    const anchored=cursor>=0 && points[cursor].name===scans.at(-1).name;
    const fresh=includeLatest && stamp(latest.time) && scan(latest,find).place?.name===lastObserved?.name;
    if((anchored || fresh) && lastObserved?.time && stamp(lastObserved.time) && !scans.some(p=>p.name===lastObserved.name)) {
      const tail=anchored ? points.slice(cursor+1) : [lastObserved];
      for(const item of tail) if(stamp(item.time) && merged.at(-1).name!==item.name)merged.push(item);
    }
    points=merged;
  }
  const dest = find(parcel.destination_city,true);
  const current = points.at(-1);
  const closed = !["in_transit","out_for_delivery"].includes(parcel.canonical_status);
  const plan = closed ? [] : resolve(parcel.predicted_cities);
  const seenCities=new Set(points.map(p=>p.name));
  let done=-1;
  for(let i=0;i<plan.length;i++) {
    if(plan[i].name===current?.name){done=i;break;}
    if(seenCities.has(plan[i].name))done=i;
  }
  if (done >= 0) plan.splice(0, done+1);
  if (current && dest?.name === current.name) {
    plan.length=0;
    next=null;
  }
  if (closed || next?.name === current?.name || (scans.length && !plan.length && !lastObserved?.time)) next = null;
  if (next && seenCities.has(next.name) && next.name!==dest?.name) next=null;
  if (plan.length) next = plan[0];
  else if (next) plan.push(next);
  if (!closed && dest && dest.name !== current?.name) {
    const atDest = plan.findIndex(n=>n.name===dest.name);
    if (atDest >= 0) plan.splice(atDest+1);
    else plan.push(dest);
  }
  return {points, origin, current, plan, dest, next};
}

// Coordinates match the local atlas (Web Mercator degrees × 100).
// This is a viewport envelope, not a political boundary layer.
export const CHINA_VIEW = {left:7300, right:13550, top:-6450, bottom:-380};
const clamp = (n,lo,hi)=>Math.min(hi,Math.max(lo,n));
const MAX_ZOOM=10;

export function fitView(width,height,nodes,focus=null,size=40) {
  const box=CHINA_VIEW;
  const pad=Math.min(size/2+18,Math.min(width,height)*.21);
  const w=Math.max(1,width-2*pad), h=Math.max(1,height-2*pad);
  const min=Math.min(w/(box.right-box.left),h/(box.bottom-box.top),MAX_ZOOM);
  let left=Infinity,right=-Infinity,top=Infinity,bottom=-Infinity;
  for(const p of nodes) {
    if(!p || !Number.isFinite(p.x) || !Number.isFinite(p.y)) continue;
    left=Math.min(left,p.x);right=Math.max(right,p.x);
    top=Math.min(top,p.y);bottom=Math.max(bottom,p.y);
  }
  if(!Number.isFinite(left)) return {x:(box.left+box.right)/2,y:(box.top+box.bottom)/2,zoom:min,min,pad};
  const x=focus?.x ?? (left+right)/2, y=focus?.y ?? (top+bottom)/2;
  const spanX=2*Math.max(x-left,right-x),spanY=2*Math.max(y-top,bottom-y);
  return {x,y,zoom:Math.max(min,Math.min(w/Math.max(1,spanX),h/Math.max(1,spanY),2.8)),min,pad};
}

export function boundView(view,width,height) {
  const {zoom,min,pad}=view, box=CHINA_VIEW;
  function limit(c,a,b,span) {
    const edge=Math.max(0,(span/2-pad)/zoom);
    if(zoom<=min+1e-9 || 2*edge>=b-a) return (a+b)/2;
    return clamp(c,a+edge,b-edge);
  }
  return {...view,x:limit(view.x,box.left,box.right,width),y:limit(view.y,box.top,box.bottom,height)};
}

export function zoomView(view,factor,width,height,x=width/2,y=height/2) {
  const zoom=clamp(view.zoom*factor,view.min,MAX_ZOOM);
  if(zoom===view.zoom) return view;
  const k=1/view.zoom-1/zoom;
  return boundView({...view,x:view.x+(x-width/2)*k,y:view.y+(y-height/2)*k,zoom},width,height);
}

// Start afresh at every scale. Only icons that collide on screen are merged.
// Repeating after centroids change prevents new collisions at grid boundaries.
export function clusterPins(markers,diameter) {
  const step=diameter+15;
  let groups=markers.map(m=>({...m,nodes:[m.node]})).sort((a,b)=>a.x-b.x || a.y-b.y);
  for(;;) {
    const grid=new Map(),out=[];
    for(const m of groups) {
      const i=Math.floor(m.x/step),j=Math.floor(m.y/step);
      let near=null,dist=Infinity;
      for(let x=i-1;x<=i+1;x++)for(let y=j-1;y<=j+1;y++) {
        const hit=grid.get(x+":"+y);
        if(!hit)continue;
        const dx=hit.x-m.x,dy=hit.y-m.y;
        if(Math.abs(dx)<step && Math.abs(dy)<step && dx*dx+dy*dy<dist){
          near=hit;dist=dx*dx+dy*dy;
        }
      }
      if(!near){ grid.set(i+":"+j,m);out.push(m);continue; }
      const count=near.rows.length+m.rows.length;
      near.x+=(m.x-near.x)*m.rows.length/count;
      near.y+=(m.y-near.y)*m.rows.length/count;
      near.nodes=near.nodes.concat(m.nodes);
      near.rows=near.rows.concat(m.rows);
    }
    if(out.length===groups.length)return out;
    groups=out;
  }
}

// Keep the observed city fixed. Only the clickable thumbnails move.
// Reserve the centre for the city dot (or a page button for large groups).
export function fanSlots(x,y,count,diameter,width,height,reserved=[]) {
  const step=diameter+12, pad=diameter/2+6;
  const limit=Math.min(8,count);
  const slots=[];
  function offer(px,py) {
    if(px<pad || px>width-pad || py<pad || py>height-pad) return;
    if(Math.hypot(px-x,py-y)<diameter/2+25) return;
    if(reserved.some(([l,t,r,b])=>px+pad>l && px-pad<r && py+pad>t && py-pad<b))return;
    if(slots.some(p=>Math.abs(p.x-px)<step-1 && Math.abs(p.y-py)<step-1))return;
    slots.push({x:px,y:py});
  }
  const radius=Math.max(step+6,step/(2*Math.sin(Math.PI/Math.max(2,limit)))*1.35);
  const edge=Math.min(x,y,width-x,height-y);
  const inward=edge===y?Math.PI/2:edge===height-y?-Math.PI/2:edge===width-x?Math.PI:0;
  const half=edge<pad+radius && limit<=5;
  const angle=half?inward-Math.PI/2:limit===2?0:-Math.PI/2;
  const stride=half?Math.PI/Math.max(1,limit-1):2*Math.PI/limit;
  const reach=half?Math.max(radius,step/(2*Math.sin(stride/2))*1.3):radius;
  for(let n=0;n<limit;n++) {
    const a=angle+stride*n;
    offer(x+Math.cos(a)*reach,y+Math.sin(a)*reach);
  }
  // Near a screen edge or another cluster, use the nearest clear slots.
  for(let ring=1;ring<=4 && slots.length<limit;ring++){
    for(let i=-ring;i<=ring && slots.length<limit;i++){
      for(let j=-ring;j<=ring && slots.length<limit;j++) {
        if(Math.max(Math.abs(i),Math.abs(j))===ring)offer(x+i*step,y+j*step);
      }
    }
  }
  return slots;
}

function colorFor(key) {
  let hash = 0;
  for (const letter of String(key)) hash = (hash * 31 + letter.charCodeAt(0)) >>> 0;
  return colors[((hash ^ (hash >>> 16)) >>> 0) % colors.length];
}

function makeView(canvas, atlas, routes, dark, choose, size, theme={}) {
  const ctx = canvas.getContext("2d");
  const pins = canvas.parentNode.querySelector(".gt-map-pins");
  const preview = canvas.parentNode.querySelector(".gt-map-preview");
  const buttons = new Map();
  const hide = () => { preview.hidden=true; };
  function thumbnail(url,onFail) {
    const el=document.createElement("img");
    el.alt="";el.draggable=false;el.referrerPolicy="no-referrer";el.decoding="async";
    el.onerror=()=>{ el.remove();onFail?.(); };
    el.src=url;
    return el;
  }
  function show(pin) {
    const {name,rows,x,y,radius}=pin.marker;
    preview.replaceChildren();
    function add(parent,tag,value,cls="") {
      const child=document.createElement(tag);
      child.textContent=value;child.className=cls;parent.append(child);return child;
    }
    add(preview,"strong",name+" · "+rows.length+" 件"+(pin.marker.more?"　点击换一组":pin.marker.cluster?"　点击放大":rows.length>1?"　点击展开":""));
    const limit=height<270?1:height<380?2:3;
    for(const r of rows.slice(0,limit)) {
      const line=add(preview,"div","");
      if(r.image) line.append(thumbnail(r.image));
      const copy=add(line,"div","","copy");
      add(copy,"b",r.title);
      const summary=[pin.marker.cluster?r.current?.name:"",r.status,r.carrier,r.updated].filter(Boolean).join(" · ");
      if(summary) add(copy,"small",summary);
      if(r.eta) add(copy,"small",r.eta,"estimate");
      else if(r.next) add(copy,"small","预计下一站 "+r.next.name);
    }
    if(rows.length>limit) add(preview,"small","还有 "+(rows.length-limit)+" 件");
    preview.hidden=false;
    const w=preview.offsetWidth,h=preview.offsetHeight,gap=radius+12;
    const right=x+gap+w<=width-6, left=x-gap-w>=6;
    const l=right ? x+gap : left ? x-gap-w : x-w/2;
    const t=right||left ? y-h/2 : y<height/2 ? y+gap : y-gap-h;
    preview.style.left=Math.max(6,Math.min(width-w-6,l))+"px";
    preview.style.top=Math.max(5,Math.min(height-h-5,t))+"px";
  }
  function pinFor(marker) {
    const {name,rows,x,y,color,key}=marker;
    let button=buttons.get(key);
    if(!button) {
      button=document.createElement("button");
      button.type="button";
      button.onpointerenter=e=>{if(e.pointerType==="mouse")show(button);};
      button.onpointerleave=button.onblur=hide;
      button.onfocus=()=>{if(button.matches(":focus-visible"))show(button);};
      button.onkeydown=e=>{if(e.key==="Escape")hide();};
      button.onclick=()=>{hide();activate(button.marker);};
      buttons.set(key,button);pins.append(button);
    }
    const changed=button.marker?.rows[0]!==rows[0] || button.marker?.rows.length!==rows.length ||
      button.marker?.more!==marker.more;
    button.marker=marker;
    button.style.setProperty("--pin",color);
    if(changed) {
      button.className="gt-pin"+(marker.cluster?" gt-cluster":"")+(marker.group?" gt-leaf":"");
      button.replaceChildren();
      const action=marker.more?"换一组":marker.cluster?"点击放大":rows.length>1?"点击展开":rows[0].title;
      button.setAttribute("aria-label",name+" · "+rows.length+" 件 · "+action);
      const image=marker.more?null:rows[0].image;
      if(image) button.append(thumbnail(image,()=>{ if(button.marker.rows[0].image===image) button.classList.add("dot"); }));
      else if(!marker.more) button.classList.add("dot");
      if(marker.more) {
        button.classList.add("gt-more");
        button.textContent="+"+marker.more;
      } else if(marker.group) {
        const badge=document.createElement("b");
        badge.textContent=String(marker.number);
        button.append(badge);
      }
      if(rows.length>1 && !marker.more) {
        const count=document.createElement("b");
        count.textContent=rows.length;button.append(count);
      }
    }
    button.style.left=x+"px";button.style.top=y+"px";
  }
  let width=0, height=0, zoom=1, centerX=0, centerY=0, selected=null, drag=null;
  let targets=[], frame=0, stopped=false, expanded=null;
  const offsets=new Map();
  const palette = theme.palette || (dark
    ? ["#122738","#223746","#1e4054","#355668","#90aabc","#e2f1ff","#132535"]
    : ["#c7e2fa","#f0f4f7","#b8dbf7","#9ccbed","#71869b","#173d64","#ffffff"]);
  let [sea,land,lake,river,muted,ink,paper] = palette;
  const pos = p => [(p.x-centerX)*zoom+width/2,(p.y-centerY)*zoom+height/2];
  const stage=canvas.parentNode;
  const controls=stage.querySelector(".gt-zoom");
  const zoomOut=stage.querySelector("[data-zoom=out]");
  const zoomIn=stage.querySelector("[data-zoom=in]");
  let minimum=0,padding=0;
  function camera(){return {x:centerX,y:centerY,zoom,min:minimum,pad:padding};}
  function apply(view) {
    if(view.zoom<zoom){expanded=null;offsets.clear();}
    centerX=view.x; centerY=view.y; zoom=view.zoom; minimum=view.min; padding=view.pad;
    zoomOut.disabled=zoom<=minimum+1e-8;
    zoomIn.disabled=zoom>=MAX_ZOOM-1e-8;
    schedule();
  }
  function fit() {
    if(!width||!height)return;
    const nodes=[];
    for(const r of selected?[selected]:routes) {
      nodes.push(...r.points,...r.plan,r.origin);
      if(!r.current && !r.plan.length && !r.origin && r.dest)nodes.push(r.dest);
    }
    const focus=selected?.current || null;
    const view=fitView(width,height,nodes,focus,width<500?Math.min(size,40):size);
    // An explicit item focus is always centred, even for a city near the edge.
    apply(focus ? view : boundView(view,width,height));
  }
  function activate(marker) {
    if(marker.more) {
      offsets.set(marker.key,(marker.offset+marker.step)%marker.rows.length);
      schedule();
    } else if(marker.group) {
      choose(marker.group,marker.rows[0]);
    } else if(marker.cluster && zoom<MAX_ZOOM-.001) {
      const view=fitView(width,height,marker.nodes,null,size);
      view.zoom=Math.min(MAX_ZOOM,Math.max(zoom*1.8,view.zoom));
      apply(boundView(view,width,height));
    } else if(marker.rows.length>1 && marker.key && !marker.compact) {
      expanded=marker.key;
      offsets.delete(marker.key);
      schedule();
    } else choose(marker.rows);
  }
  function wheel(event) {
    if(event.ctrlKey||event.metaKey||!event.deltaY||!width||event.target.closest?.(".gt-zoom")) return;
    const rect=canvas.getBoundingClientRect();
    const delta=event.deltaY*(event.deltaMode===1?16:event.deltaMode===2?height:1);
    const view=zoomView(camera(),Math.exp(-clamp(delta,-220,220)*.0025),width,height,
      (event.clientX-rect.left)*width/rect.width,(event.clientY-rect.top)*height/rect.height);
    if(view.zoom===zoom)return;
    event.preventDefault();
    apply(view);
  }
  stage.addEventListener("wheel",wheel,{passive:false});
  function schedule() {
    if (!frame && !stopped) frame=requestAnimationFrame(draw);
  }
  function segment(nodes, color, dash, size, alpha) {
    if (nodes.length<2) return;
    ctx.save(); ctx.lineJoin="round";ctx.lineCap="round";ctx.globalAlpha=alpha;
    ctx.beginPath();nodes.forEach((p,i)=>i ? ctx.lineTo(...pos(p)) : ctx.moveTo(...pos(p)));
    if (!dash) {ctx.lineWidth=size+3;ctx.strokeStyle=paper;ctx.stroke();}
    else ctx.setLineDash([7,6]);
    ctx.lineWidth=size;ctx.strokeStyle=color;ctx.stroke();
    ctx.setLineDash([]);
    // Use real section endpoints for direction, including on overlapping routes.
    if(selected || routes.length<16) for(let i=1;i<nodes.length;i++) {
      const [ax,ay]=pos(nodes[i-1]),[bx,by]=pos(nodes[i]);
      const d=Math.hypot(bx-ax,by-ay);
      if(d<80)continue;
      ctx.save();ctx.translate((ax+bx)/2,(ay+by)/2);ctx.rotate(Math.atan2(by-ay,bx-ax));
      ctx.beginPath();ctx.moveTo(-4,-4);ctx.lineTo(2,0);ctx.lineTo(-4,4);
      ctx.lineWidth=2.6;ctx.stroke();ctx.restore();
    }
    ctx.restore();
  }
  function dot(x,y,r,color,border=paper,stroke=2) {
    ctx.beginPath();ctx.arc(x,y,r,0,Math.PI*2);ctx.fillStyle=color;ctx.fill();
    ctx.strokeStyle=border;ctx.lineWidth=stroke;ctx.stroke();
  }
  function draw() {
    frame=0;
    if (stopped || !width || !height) return;
    targets=[];
    // Extra space on ultrawide and portrait cards is a neutral gutter. Do not
    // expose the larger source atlas when the camera reaches national scale.
    const [west,north]=pos({x:CHINA_VIEW.left,y:CHINA_VIEW.top});
    const [east,south]=pos({x:CHINA_VIEW.right,y:CHINA_VIEW.bottom});
    ctx.fillStyle=paper;ctx.fillRect(0,0,width,height);
    ctx.fillStyle=river;ctx.globalAlpha=.25;
    if(west>0||north>0||east<width||south<height) {
      for(let y=10;y<height;y+=18)for(let x=10;x<width;x+=18) {
        if(x<west||x>east||y<north||y>south)ctx.fillRect(x,y,1.5,1.5);
      }
    }
    ctx.globalAlpha=1;
    ctx.save();
    ctx.beginPath();ctx.rect(west,north,east-west,south-north);ctx.clip();
    ctx.fillStyle=sea;ctx.fillRect(0,0,width,height);
    ctx.save();ctx.translate(width/2-centerX*zoom,height/2-centerY*zoom);ctx.scale(zoom,zoom);
    ctx.fillStyle=land;ctx.fill(atlas.land,"evenodd");
    ctx.lineWidth=.8/zoom;ctx.strokeStyle=river;ctx.stroke(atlas.land);
    ctx.fillStyle=lake;ctx.fill(atlas.lakes,"evenodd");
    ctx.lineWidth=1.2/zoom;ctx.stroke(atlas.rivers);ctx.restore();
    function fade(x,y,dx,dy) {
      const gradient=ctx.createLinearGradient(x,y,x+dx,y+dy);
      ctx.fillStyle=paper;
      const solid=ctx.fillStyle;
      gradient.addColorStop(0,solid);
      gradient.addColorStop(1,/^#[a-f0-9]{6}$/i.test(solid)?solid+"00":"transparent");
      ctx.fillStyle=gradient;ctx.fillRect(0,0,width,height);
    }
    const feather=Math.min(25,(east-west)/9,(south-north)/9);
    if(west>0)fade(west,0,feather,0);
    if(east<width)fade(east,0,-feather,0);
    if(north>0)fade(0,north,0,feather);
    if(south<height)fade(0,south,0,-feather);
    ctx.restore();
    const occupied = [[0,height-22,158,height]];
    function free(x,y,w,h) {
      if(x<3 || y<3 || x+w>width-3 || y+h>height-3 ||
        occupied.some(b=>x<b[2] && y<b[3] && x+w>b[0] && y+h>b[1])) return false;
      occupied.push([x-4,y-4,x+w+4,y+h+4]);return true;
    }
    ctx.textBaseline="middle";
    const shown = selected ? [selected] : routes;
    const markers=new Map();
    function add(node,r,type) {
      if (!node) return;
      const key=(type==="scan"?"scan/":"hint/")+node.name;
      if (!markers.has(key)) markers.set(key,{node,rows:[],type});
      const m=markers.get(key);
      if(type==="scan") m.type=type;
      if(!m.rows.includes(r)) m.rows.push(r);
    }
    for(const r of shown) {
      const c=r.color;
      segment(r.points,c,false,selected?4:2.7,selected?1:.78);
      if (r.origin && r.points.length && r.origin.name!==r.points[0].name)
        segment([r.origin,r.points[0]],c,true,2,.7);
      const anchor = r.current || r.origin;
      if(anchor) segment([anchor,...r.plan],theme.planned||"#119c87",true,2.7,.88);
      for(const p of r.points) dot(...pos(p),3.4,paper,c,2);
      add(r.current,r,"scan");
      if (selected || !r.current) {
        if(r.origin || r.points.length>1) add(r.origin || r.points[0],r,"start");
        if(r.plan.length) add(r.plan.at(-1),r,r.dest ? "dest":"next");
        if(r.next) add(r.next,r,"next");
        if(!r.current && !r.plan.length && !r.origin && r.dest) add(r.dest,r,"dest");
      }
    }
    ctx.font='600 13px system-ui, sans-serif';
    hide();
    const pinList=[], actual=new Set();
    const diameter=width<500 ? Math.min(40,size) : size;
    pins.style.setProperty("--diameter",diameter+"px");
    const anchors=[], symbols=[];
    for(const {node,rows,type} of markers.values()){
      const [x,y]=pos(node);
      if(x<0||y<0||x>width||y>height)continue;
      (type==="scan"?anchors:symbols).push({node,rows,type,x,y});
    }
    const groups=clusterPins(anchors,diameter);
    const busy=groups.some(p=>p.x+diameter/2+8>width-56 && p.y+diameter/2+8>height-128);
    controls.style.top=busy?"8px":"auto";
    controls.style.bottom=busy?"auto":"12px";
    occupied.push(busy?[width-54,0,width,124]:[width-54,height-132,width,height]);
    const pendingFans=[];
    for(const group of groups){
      const {x,y,rows,nodes}=group;
      const radius=diameter/2+6;
      const cluster=nodes.length>1;
      const name=cluster?nodes.length+" 个城市":nodes[0].name;
      const key=nodes.map(n=>n.name).sort().join("/");
      const color=cluster ? (dark?"#235890":"#12579c") : rows[0].color;
      const box=[x-radius,y-radius-5,x+radius+6,y+radius];
      occupied.push(box);
      const pin={key,name,x,y,rows,color,cluster,nodes,radius,box};
      if(rows.length>1 && (expanded===key || zoom>=MAX_ZOOM-.001)){
        pendingFans.push(pin);
      } else {
        pinList.push(pin);actual.add(key);pinFor(pin);
      }
    }
    for(const pin of pendingFans) {
      const {x,y,rows,key,name}=pin;
      const slots=fanSlots(x,y,rows.length,diameter,width,height,occupied.filter(b=>b!==pin.box));
      if(!slots.length) {
        // A very small or crowded canvas still has an accessible next-item path.
        pin.compact=true;pinList.push(pin);actual.add(key);pinFor(pin);continue;
      }
      const offset=(offsets.get(key)||0)%rows.length;
      for(const [i,slot] of slots.entries()){
        const index=(offset+i)%rows.length, row=rows[index];
        const [cx,cy]=pos(row.current);
        ctx.save();
        ctx.beginPath();ctx.moveTo(cx,cy);ctx.lineTo(slot.x,slot.y);
        ctx.lineWidth=3;ctx.strokeStyle=paper;ctx.stroke();
        ctx.lineWidth=1.5;ctx.strokeStyle=row.color;ctx.stroke();
        ctx.restore();
        dot(cx,cy,4,row.color,paper,1.5);
        const r=diameter/2+5;
        occupied.push([slot.x-r,slot.y-r-5,slot.x+r+6,slot.y+r]);
        const leaf={...slot,key:key+"#"+index,name:row.current.name,rows:[row],group:rows,
          color:row.color,radius:r,number:index+1};
        actual.add(leaf.key);pinFor(leaf);
      }
      if(slots.length<rows.length) {
        Object.assign(pin,{more:rows.length-slots.length,step:slots.length,offset,cluster:false});
        actual.add(key);pinFor(pin);
      }
      const centerRadius=slots.length<rows.length?20:5;
      pin.box.splice(0,4,x-centerRadius,y-centerRadius,x+centerRadius,y+centerRadius);
      pinList.push({...pin,captionOnly:true,radius:centerRadius});
    }
    for(const {node,rows,type,x,y} of symbols){
      // Secondary city dots may lose their label, never move them off the route.
      const color=type==="start"?rows[0].color:theme.planned||"#038a72";
      if(!free(x-16,y-16,32,32))continue;
      pinList.push({name:node.name,x,y,rows,symbol:({start:"发",dest:"收",next:"下"})[type],color,radius:15});
    }
    for(const [name,button] of buttons) {
      if(!actual.has(name)) {button.remove();buttons.delete(name);}
    }
    for (const marker of pinList) {
      const {name:caption,x,y,rows,radius}=marker;
      const w=ctx.measureText(caption).width+19;
      const above=marker.captionOnly && radius===5 ? y-34 : y-radius-32;
      for (const [l,t] of [[x-w/2,above],[x-w/2,y+radius+6],[x+radius+6,y-13],[x-w-radius-6,y-13]]) {
        if (!free(l,t,w,26)) continue;
        ctx.fillStyle=paper;ctx.shadowColor="#112b4f28";ctx.shadowBlur=7;
        ctx.beginPath();ctx.roundRect(l,t,w,26,9);ctx.fill();ctx.shadowBlur=0;
        ctx.fillStyle=ink;ctx.fillText(caption,l+9.5,t+13);
        if(!marker.captionOnly) targets.push({l,t,w,h:26,marker});
        break;
      }
    }
    for(const [name,[px,py,minor]] of atlas.labels) {
      if(markers.has("scan/"+name) || markers.has("hint/"+name) || (minor && zoom<.72) || (zoom<.15 && !major.has(name))) continue;
      const [x,y]=pos({x:px,y:py});
      if(x<0||x>width||y<0||y>height) continue;
      ctx.font=(major.has(name)?"600 13":"12")+"px system-ui,sans-serif";
      const m=ctx.measureText(name).width;
      if(!free(x-3,y-9,m+13,18)) continue;
      dot(x,y,1.8,muted,land,1);ctx.fillStyle=muted;ctx.fillText(name,x+6,y);
    }
    for(const {x,y,rows,symbol,color} of pinList) {
      if(!symbol) continue;
      ctx.save();ctx.globalAlpha=.16;dot(x,y,19,color,color,1);ctx.restore();
      dot(x,y,13,color,paper,2.5);
      ctx.fillStyle="#fff";ctx.font="bold 12px system-ui,sans-serif";ctx.textAlign="center";
      ctx.fillText(symbol,x,y,22);ctx.textAlign="start";
      targets.push({l:x-18,t:y-18,w:36,h:36,marker:{rows}});
    }
  }
  const resize = new ResizeObserver(() => {
    const w=canvas.clientWidth,h=canvas.clientHeight;
    if(!w||!h||(width===w && height===h))return;
    width=w;height=h;
    const dpr=Math.min(2,window.devicePixelRatio||1);
    canvas.width=Math.ceil(width*dpr);canvas.height=Math.ceil(height*dpr);
    ctx.setTransform(dpr,0,0,dpr,0,0);fit();
  });
  resize.observe(canvas);
  canvas.onpointerdown=e=>{
    if(e.button!==0 || drag) return;
    drag={x:e.clientX,y:e.clientY,cx:centerX,cy:centerY,id:e.pointerId};
    canvas.setPointerCapture(e.pointerId);
  };
  canvas.onpointermove=e=>{
    if(!drag||drag.id!==e.pointerId) return;
    if(Math.hypot(drag.x-e.clientX,drag.y-e.clientY)<4)return;
    apply(boundView({...camera(),x:drag.cx+(drag.x-e.clientX)/zoom,y:drag.cy+(drag.y-e.clientY)/zoom},width,height));
  };
  canvas.onpointercancel=canvas.onlostpointercapture=()=>{drag=null;};
  canvas.onpointerup=e=>{
    if(!drag||drag.id!==e.pointerId) return;
    const tap=Math.hypot(e.clientX-drag.x,e.clientY-drag.y)<6;drag=null;
    if(!tap)return;
    const box=canvas.getBoundingClientRect(),x=e.clientX-box.left,y=e.clientY-box.top;
    const hit=targets.slice().reverse().find(t=>x>=t.l&&x<=t.l+t.w&&y>=t.t&&y<=t.t+t.h);
    if(hit) activate(hit.marker);
    else if(expanded){expanded=null;offsets.clear();schedule();}
  };
  return {
    setTheme(next) {
      if(stopped||!next || (theme.palette && JSON.stringify(theme)===JSON.stringify(next)))return;
      theme=next;
      [sea,land,lake,river,muted,ink,paper]=theme.palette;
      for(const r of routes)r.color=theme.route||colorFor(r.id);
      schedule();
    },
    focus(row) { selected=row;expanded=null;offsets.clear();fit(); },
    zoom(factor) { if(width)apply(zoomView(camera(),factor,width,height)); },
    dispose() { stopped=true;stage.removeEventListener("wheel",wheel);resize.disconnect();cancelAnimationFrame(frame); },
  };
}

export async function mountMap(container, records, options) {
  const atlas=await loadAtlas(options.version);
  if(!container.isConnected || !options.current())return;
  const routes=records.map(item=>({
    ...item, color:options.theme?.route || colorFor(item.id), ...routeFor(item.parcel,atlas.index,options.timestamp),
  }));
  const known=routes.filter(r=>r.current);
  const mapped=routes.filter(r=>r.current||r.origin||r.plan.length||r.dest);
  const canvas=container.querySelector("canvas");
  const readout=container.querySelector(".gt-map-info");
  const count=container.querySelector(".gt-map-count");
  count.textContent=known.length+" / "+routes.length+" 件有扫描城市";
  const legend=container.querySelector(".gt-map-key");
  let stack=[], page=0;
  const blank=container.querySelector(".gt-map-empty");
  const view=makeView(canvas,atlas,routes,options.dark,(rows,chosen=rows[0])=>{
    stack=rows;page=Math.max(0,rows.indexOf(chosen));select(chosen,true);
  },options.size,options.theme);
  function button(label,callback) {
    const el=document.createElement("button");
    el.type="button";el.textContent=label;el.onclick=callback;
    readout.append(el);
  }
  function describe(title,description) {
    const box=document.createElement("div");
    for(const [element,text] of [["strong",title],["small",description]]) {
      const line=document.createElement(element);
      line.textContent=text;
      box.append(line);
    }
    readout.append(box);
  }
  function select(row,fromMap=false) {
    const unlocated=!!row && !(row.current||row.origin||row.dest||row.plan.length);
    if(blank) blank.hidden=!unlocated;
    view.focus(row);
    options.save(row?.id);
    readout.replaceChildren();
    for(const r of routes) {
      r.node?.classList.toggle("gt-selected",row===r);
      r.node?.querySelector(".gt-locate")?.setAttribute("aria-pressed",String(row===r));
    }
    if(!row) {
      describe(mapped.length?"全部路线":"暂无可定位的包裹",
        mapped.length?"点数字放大，点同城商品图展开，点卡片定位":"仍可查看包裹详情，等待平台提供城市节点");
      return;
    }
    if(fromMap) options.reveal(row);
    const path=row.points.map(p=>p.name);
    const last=path.length>3?["…",...path.slice(-3)]:path;
    let progress=last.join(" → ") || (unlocated?(options.missingHint || "暂无扫描城市，可在 Docker 网页点「查看物流 → 更新轨迹」"): "暂无扫描城市");
    if(row.next) progress+=" · 预计下一站 "+row.next.name;
    if(row.dest && row.plan.length && row.dest.name!==row.next?.name) progress+=" · 目的地 "+row.dest.name;
    if(!row.current && row.origin) progress+=" · 发件地 "+row.origin.name;
    if(!row.current && !row.plan.length && row.dest) progress+=" · 目的地 "+row.dest.name;
    if(row.eta) progress+=" · "+row.eta;
    describe(row.title,progress);
    if(stack.length>1) button((page+1)+"/"+stack.length+" 下一件",()=>{
      page=(page+1)%stack.length;select(stack[page],true);
    });
    if(options.details) button("查看物流",()=>options.details(row.parcel));
    button("全部",()=>select(null));
  }
  container.querySelector("[data-zoom=in]").onclick=()=>view.zoom(1.55);
  container.querySelector("[data-zoom=out]").onclick=()=>view.zoom(1/1.55);
  container.querySelector("[data-zoom=fit]").onclick=()=>select(null);
  for(const r of routes) {
    const b=r.node?.querySelector(".gt-locate");
    if(!b)continue;
    const label=r.current?.name || (r.origin || r.dest || r.plan.length ? "查看起终点" : "");
    b.textContent=label ? "定位 · "+label : "暂无定位";
    b.disabled=false;
    b.classList.toggle("no-city",!label);
    b.style.setProperty("--pin",r.color);
    b.onclick=()=>locate(r,true);
  }
  function locate(row,revealMap=false) {
    stack=row.current ? routes.filter(r=>r.current?.name===row.current.name) : [row];
    page=stack.indexOf(row);
    select(row);
    if(revealMap && container.getBoundingClientRect().bottom<100)
      container.scrollIntoView({block:"nearest"});
  }
  const original=routes.find(r=>r.id===options.selected);
  if(original?.current) {
    stack=routes.filter(r=>r.current?.name===original.current.name);
    page=stack.indexOf(original);
  }
  select(original || null);
  legend.hidden=false;
  view.locate=parcel=>{
    const row=routes.find(r=>r.parcel===parcel || (parcel.parcel_id && parcel.parcel_id===r.parcel.parcel_id && parcel.entry_id===r.parcel.entry_id));
    if(row) locate(row);
  };
  return view;
}

/* Read-only dashboard. The server token stays in Home Assistant. */
(()=>{
const safe=s=>String(s??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
const states={all:'全部',ready_for_pickup:'待取件',exception:'异常',out_for_delivery:'派送中',in_transit:'运输中',pending_shipment:'待发货',other:'其他',done:'已完成'};
// Only translate state codes. Never pass through platform messages or account secrets.
const syncTips=new Map([
 ['token_refresh',['临时令牌更新未完成','等下次同步，无需反复登录']],
 ['network',['连接异常','检查网络，等待下次同步']],
 ['partial',['部分同步','只读到部分数据，等待下次同步']],
 ['expired',['需重新登录','请在 Docker 原账号中核对登录状态']],
 ['verify',['需要验证','先查看 Docker 账号管理中的平台提示']],
 ['limit',['平台限流','自动同步已暂停，请稍后再试']],
 ['error',['同步异常','请在 Docker 账号管理中查看原因']]
]);
function syncTip(a){
 if(!a.sync_state||a.sync_state==='ok')return null;
 return syncTips.get(a.sync_state)||syncTips.get('error')
}
function syncNotice(meta,accounts){
 if(meta.account_ref!=='all'){
  const tip=syncTip(meta);
  if(!tip)return '';
  const time=new Date(Number(meta.last_sync)*1000);
  const last=meta.last_sync>0&&Number.isFinite(time.getTime())?' · 上次成功 '+time.toLocaleString('zh-CN',{month:'2-digit',day:'2-digit',hour:'2-digit',minute:'2-digit',hour12:false}):'';
  return tip[0]+' · '+(meta.sync_enabled===false?'已关闭定时同步，请查看账号管理':tip[1])+last
 }
 const counts=new Map();
 for(const {attributes:a} of accounts){
  if(a.account_ref==='all')continue;
  const tip=syncTip(a);
  if(tip)counts.set(tip[0],(counts.get(tip[0])||0)+1)
 }
 if(!counts.size&&!meta.attention_count)return '';
 const summary=[...counts].map(([name,n])=>name+' '+n+' 个').join('、');
 return (summary||'有账号需要检查')+'。切换账号查看原因，或打开裹迹 → 账号管理。'
}
class DockerParcels extends HTMLElement {
 constructor(){super();this.attachShadow({mode:'open'});this.group='all';this.account='all';this.gen=0}
 static getStubConfig(){return {title:'我的快递',card_height:360}}
 getCardSize(){return this.config?.card_height?7:12}
 setConfig(config){this.config=config;this.map=config.display_mode==='map'&&!config.card_height;this.draw()}
 connectedCallback(){this.draw()}
 disconnectedCallback(){this.gen++;this.view?.dispose()}
 set hass(h){
  const dark=h.themes?.darkMode??matchMedia('(prefers-color-scheme:dark)').matches;
  const rows=Object.values(h.states).filter(s=>s.state!=='unavailable'&&s.attributes.guotrace_docker&&(!this.config?.server||s.attributes.guotrace_docker===this.config.server));
  if(this.dark===dark&&this.rows&&this.rows.length===rows.length&&rows.every((r,i)=>r===this.rows[i]))return;
  this.dark=dark;this.rows=rows;this.draw()
 }
 draw(){
  if(!this.rows||!this.config||!this.isConnected)return;
  const root=this.shadowRoot,gen=++this.gen,c=this.config,compact=!!c.card_height;
  this.view?.dispose();this.view=null;
  const servers=[...new Set(this.rows.map(r=>r.attributes.guotrace_docker))];
  const server=servers.includes(this.server)?this.server:servers[0];
  if(this.server!==server){this.selected=null;this.account='all';this.server=server}
  if(!server||!/^https:\/\//i.test(server)){root.innerHTML='<ha-card><p style="padding:18px">等待裹迹 Docker 同步，请检查连接器状态。</p></ha-card>';return}
  const all=this.rows.filter(r=>r.attributes.guotrace_docker===server);
  const accounts=all.filter(r=>r.attributes.group==='all');
  if(!accounts.some(r=>r.attributes.account_ref===this.account))this.account='all';
  const scoped=Object.fromEntries(all.filter(r=>r.attributes.account_ref===this.account).map(r=>[r.attributes.group,r]));
  const meta=scoped.all?.attributes||{};
  const notice=syncNotice(meta,accounts);
  const full=c.show_tracking_number===true;
  const days=meta.completed_days??14;
  const range=days===-1?'全部时间':days===0?'仅未完成':'近 '+days+' 天';
  const parcels=Object.keys(states).filter(k=>k!=='all'&&(this.group==='all'||k===this.group)).flatMap(k=>scoped[k]?.attributes.parcels||[]);
  const map=this.map&&meta.has_details;
  const height=compact?Math.min(1200,Math.max(210,Number(c.card_height)||360)):0;
  root.innerHTML=`<link rel="stylesheet" href="/guotrace_bridge/style.css"><style>
  :host{--gt-accent:var(--primary-color);--gt-muted:var(--secondary-text-color);--gt-border:var(--divider-color);--gt-surface:var(--card-background-color);--gt-accent-soft:color-mix(in srgb,var(--gt-accent) 10%,transparent)}
  *{box-sizing:border-box}ha-card{padding:${compact?12:18}px;display:flex;flex-direction:column;gap:12px;height:${height?height+'px':'auto'};overflow:hidden;color:var(--primary-text-color)}
  header,nav,.gt-map-info,.gt-map-key{display:flex;align-items:center;gap:7px}header{flex-wrap:wrap}header b{font-size:18px;margin-right:auto}
  select,button,a{font:inherit;cursor:pointer;color:inherit;background:var(--gt-surface);border:1px solid var(--gt-border);border-radius:10px;padding:8px 10px;text-decoration:none;white-space:nowrap}
  select{max-width:42%}a,button.active,strong{color:var(--gt-accent)}button.active{background:var(--gt-accent-soft);border-color:var(--gt-accent)}nav{overflow:auto;flex:none;padding-bottom:3px}
  main{display:grid;gap:12px;grid-template-columns:${map?'minmax(0,1.6fr) minmax(300px,1fr)':'minmax(0,1fr)'};min-height:0}
  section{display:grid;gap:10px;align-content:start;grid-template-columns:repeat(auto-fill,minmax(min(100%,${compact?420:330}px),1fr));min-height:0;overflow:auto;max-height:${map?'62vh':'none'}}
  article{border:1px solid var(--gt-border);padding:12px;border-radius:14px;display:flex;gap:12px;align-items:start;min-width:0}article img{width:${compact?60:92}px;aspect-ratio:1;border-radius:10px;object-fit:cover}
  article div{min-width:0;overflow-wrap:anywhere}h4{margin:4px 0;display:-webkit-box;-webkit-line-clamp:${compact?1:2};-webkit-box-orient:vertical;overflow:hidden}small{color:var(--gt-muted)}strong{display:block;font-size:18px}
  .note{color:var(--warning-color,#dd9310)}aside{display:flex;min-width:0;flex-direction:column;height:62vh;gap:6px;overflow:hidden;border-radius:12px}.gt-map-key,.gt-map-info{flex-wrap:wrap}.gt-selected{border-color:var(--gt-accent)}[hidden]{display:none!important}
  dialog{width:min(420px,90vw);border-radius:18px;border:1px solid var(--gt-border);background:var(--gt-surface,#fff);color:var(--primary-text-color);overflow-wrap:anywhere;padding:20px;max-height:82vh}
  dialog::backdrop{background:#0008}dialog input{display:block;width:100%;border:1px solid var(--gt-border);background:transparent;color:inherit;border-radius:8px;padding:10px;margin-top:6px}
  article .summary{font-size:13px;color:var(--gt-accent);padding:6px;border:0}
  aside{min-height:340px}header b{min-width:90px}.gt-map-stage{isolation:isolate}
  @media(max-width:850px){main{grid-template-columns:minmax(0,1fr)}aside{height:40vh}section{max-height:none}}
  </style><ha-card><header><b>${safe(c.title||'裹迹 Docker')}</b>
  ${servers.length>1?'<select id="server" aria-label="选择服务器">'+servers.map(s=>'<option '+(s===server?'selected':'')+'>'+safe(s)+'</option>').join('')+'</select>':''}
  <select id="account" aria-label="切换账号">${accounts.map(({attributes:a})=>'<option value="'+safe(a.account_ref)+'" '+(a.account_ref===this.account?'selected':'')+'>'+safe(a.account||'全部账号')+(syncTip(a)?' · '+syncTip(a)[0]:'')+'</option>').join('')}</select>
  ${!compact&&meta.has_details?'<button id="map">'+(this.map?'列表':'地图')+'</button>':''}
  <a href="${safe(server)}" target="_blank" rel="noopener noreferrer">打开裹迹 ↗</a></header>
  <nav>${Object.entries(states).map(([k,v])=>'<button data-k="'+k+'" class="'+(this.group===k?'active':'')+'">'+v+' '+safe(scoped[k]?.state||0)+'</button>').join('')}</nav>
  ${notice?'<small class="note" role="status">'+safe(notice)+'</small>':''}
  ${full&&meta.has_details&&!meta.has_full_tracking?'<small class="note">显示完整运单号需要在 Docker 的「接入 HA」中额外授权，再在 HA 重新配置令牌。</small>':''}
  ${this.group==='done'?'<small>已完成范围 · '+safe(range)+'　可在 Docker「接入 HA」中设置</small>':''}
  <main>${map?'<aside><div class="gt-map-count"></div><div class="gt-map-stage"><canvas></canvas><div class="gt-map-pins"></div><div class="gt-map-empty" hidden>暂无定位</div><div class="gt-map-preview" hidden></div><div class="gt-zoom"><button data-zoom="in">＋</button><button data-zoom="out">−</button><button data-zoom="fit">⌖</button></div><small class="gt-atlas">Natural Earth · city-geo</small></div><div class="gt-map-key" hidden><span>扫描节点</span><span>计划方向</span> 城市示意</div><div class="gt-map-info"></div></aside>':''}<section></section></main></ha-card>`;
  const picker=root.querySelector('#server');if(picker)picker.onchange=e=>{this.server=e.target.value;this.account=this.group='all';this.selected=null;this.draw()};
  root.querySelector('#account').onchange=e=>{this.account=e.target.value;this.group='all';this.draw()};
  for(const btn of root.querySelectorAll('nav button'))btn.onclick=()=>{this.group=btn.dataset.k;this.draw()};
  const toggle=root.querySelector('#map');if(toggle)toggle.onclick=()=>{this.map=!this.map;this.draw()};
  const section=root.querySelector('section');
  if(!parcels.length)section.textContent=!meta.has_details?'当前授权仅显示数量。地图和包裹动态提醒需要在 Docker 生成包含明细的令牌，并在 HA 重新配置。':'暂无符合条件的包裹';
  const entries=parcels.map(p=>{
   const node=document.createElement('article');
   const tracking=full&&((meta.has_full_tracking&&p.tracking_number)||p.masked_tracking_number);
   node.innerHTML=(p.image_url&&c.show_images!==false?'<img loading="lazy" referrerpolicy="no-referrer" src="'+safe(p.image_url)+'" alt="">':'')+
      '<div><b>'+(p.followed?'★ ':'')+safe(states[p.group])+'</b> <small>'+safe([p.carrier,c.show_account!==false?p.account:''].filter(Boolean).join(' · '))+'</small><h4>'+safe(p.title)+'</h4>'+
      (tracking?'<small style="display:block;overflow-wrap:anywhere;user-select:text">运单 '+safe(tracking)+'</small>':'')+
      (p.pickup_code&&c.show_pickup!==false?'<strong>'+(p.pickup_source==='manual'?'补录取件码 ':'取件码 ')+safe(p.pickup_code)+'</strong>':'')+
      '<small>'+safe((c.show_pickup!==false&&p.pickup_station)||p.estimated_delivery||p.latest_time)+'</small>'+(this.map?'<br><button class="gt-locate">定位</button>':'')+(!compact?'<button class="summary">查看物流</button>':'')+'</div>';
   const summary=node.querySelector('.summary');if(summary)summary.onclick=()=>this.detail(p,server);
   if(map)node.onclick=e=>{if(!e.target.closest('button'))this.view?.locate(p)};
   section.append(node);
   return {id:p.entry_id+':'+p.parcel_id,title:p.title,parcel:p,node,image:c.show_images!==false?p.image_url:'',eta:p.estimated_delivery}
  });
  if(map)this.mount(root.querySelector('aside'),entries,gen,server)
 }
 detail(p,server){
  const dialog=document.createElement('dialog');
  dialog.setAttribute('aria-label','物流摘要');
  const cities=(p.route_cities||[]);
  const path=Array.isArray(cities)?cities.map(x=>typeof x==='string'?x:x?.city||x?.name).filter(Boolean).join(' → '):'';
  const full=this.config.show_tracking_number===true;
  const lines=[['物流状态',states[p.group]],['快递公司',p.carrier],['运单',(full&&p.tracking_number)||p.masked_tracking_number],
    ['最新时间',p.latest_time],['扫描城市',path],['预计送达',p.estimated_delivery],
    ['取件站',this.config.show_pickup!==false&&p.pickup_station],[p.pickup_source==='manual'?'补录取件码':'取件码',this.config.show_pickup!==false&&p.pickup_code]];
  dialog.innerHTML='<header><b>物流摘要</b><button aria-label="关闭">✕</button></header><h4>'+safe(p.title)+'</h4>'+
    lines.filter(([,v])=>v).map(([k,v])=>'<p><small>'+k+'　</small>'+safe(v)+'</p>').join('')+
    (!full&&p.tracking_number?'<button class="reveal" type="button">查看完整运单号</button>':'')+
    (p.watch_id?'<label>蓝图跟踪标识<input readonly aria-label="蓝图跟踪标识" value="'+safe(p.watch_id)+'"></label><p><small>'+(p.followed?'★ 已关注':'未关注')+' · 在 Docker 的包裹详情中设置关注</small></p>':'')+
    '<p><a href="'+safe(server)+'" target="_blank" rel="noopener noreferrer">到 Docker 查看完整轨迹 ↗</a></p>';
  dialog.querySelector('button').onclick=()=>dialog.close();
  const reveal=dialog.querySelector('.reveal');
  if(reveal)reveal.onclick=()=>{
   const n=document.createElement('p');
   n.style.userSelect='text';n.textContent='完整运单号　'+p.tracking_number;reveal.replaceWith(n)
  };
  const field=dialog.querySelector('input');if(field)field.onclick=()=>field.select();
  dialog.onclose=()=>dialog.remove();
  this.shadowRoot.append(dialog);dialog.showModal()
 }
 async mount(box,entries,gen,server){
  try {
   const {mountMap}=await import('/guotrace_bridge/guotrace-map.js?v=0.4.10');
   if(gen!==this.gen)return;
   const map=await mountMap(box,entries,{version:1,current:()=>gen===this.gen,timestamp:t=>Date.parse(t)||0,
     dark:this.dark,size:40,selected:this.selected,save:id=>this.selected=id,details:p=>this.detail(p,server),reveal:r=>r.node?.scrollIntoView({block:'nearest'})});
   if(gen===this.gen)this.view=map;else map?.dispose()
  }catch{if(gen===this.gen)box.textContent='地图暂时不可用'}
 }
}
if(!customElements.get('guotrace-docker-card')){
 customElements.define('guotrace-docker-card',DockerParcels);
 (window.customCards ||= []).push({type:'guotrace-docker-card',name:'裹迹 Docker',description:'读取局域网 Docker 包裹和取件码'})
}
class DockerMapPanel extends HTMLElement {
 constructor(){
  super();
  const root=this.attachShadow({mode:'open'});
  root.innerHTML='<style>:host{display:block;height:100%;overflow:auto;color:var(--primary-text-color)}header{height:56px;display:flex;align-items:center;gap:12px;padding:0 12px;background:var(--app-header-background-color,var(--primary-color));color:var(--app-header-text-color,white);font-size:19px}guotrace-docker-card{display:block;max-width:1850px;margin:auto;padding:clamp(6px,1.4vw,22px)}</style><header><ha-menu-button></ha-menu-button>裹迹 Docker</header><guotrace-docker-card></guotrace-docker-card>';
  this.card=root.querySelector('guotrace-docker-card');
  this.card.setConfig({title:'包裹地图',display_mode:'map'});
 }
 set hass(value){
  this.shadowRoot.querySelector('ha-menu-button').hass=value;
  this.card.hass=value;
 }
 set narrow(value){this.shadowRoot.querySelector('ha-menu-button').narrow=value}
}
if(!customElements.get('guotrace-docker-panel'))customElements.define('guotrace-docker-panel',DockerMapPanel);
})();

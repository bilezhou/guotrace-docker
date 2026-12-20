/* Read-only dashboard. The server token stays in Home Assistant. */
(()=>{
const safe=s=>String(s??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
const states={all:'全部',ready_for_pickup:'待取件',exception:'异常',out_for_delivery:'派送中',in_transit:'运输中',pending_shipment:'待发货',other:'其他',done:'已完成'};
class DockerParcels extends HTMLElement {
 constructor(){super();this.attachShadow({mode:'open'});this.group='all';this.account='all';this.gen=0}
 static getStubConfig(){return {title:'我的快递',card_height:360}}
 getCardSize(){return this.config?.card_height?7:12}
 setConfig(config){this.config=config;this.map=config.display_mode==='map'&&!config.card_height;this.draw()}
 connectedCallback(){this.draw()}
 disconnectedCallback(){this.gen++;this.view?.dispose()}
 set hass(h){
  const rows=Object.values(h.states).filter(s=>s.attributes.guotrace_docker&&(!this.config?.server||s.attributes.guotrace_docker===this.config.server));
  if(this.rows&&this.rows.length===rows.length&&rows.every((r,i)=>r===this.rows[i]))return;
  this.rows=rows;this.draw()
 }
 draw(){
  if(!this.rows||!this.config||!this.isConnected)return;
  const root=this.shadowRoot,gen=++this.gen,c=this.config,compact=!!c.card_height;
  this.view?.dispose();this.view=null;
  const server=this.rows[0]?.attributes.guotrace_docker;
  if(!server||!/^https:\/\//i.test(server)){root.innerHTML='<ha-card><p style="padding:18px">等待裹迹 Docker 同步，请检查连接器状态。</p></ha-card>';return}
  const all=this.rows.filter(r=>r.attributes.guotrace_docker===server);
  const accounts=all.filter(r=>r.attributes.group==='all');
  if(!accounts.some(r=>r.attributes.account_ref===this.account))this.account='all';
  const scoped=Object.fromEntries(all.filter(r=>r.attributes.account_ref===this.account).map(r=>[r.attributes.group,r]));
  const meta=scoped.all?.attributes||{};
  const parcels=Object.keys(states).filter(k=>k!=='all'&&(this.group==='all'||k===this.group)).flatMap(k=>scoped[k]?.attributes.parcels||[]);
  const height=compact?Math.min(1200,Math.max(210,Number(c.card_height)||360)):0;
  root.innerHTML=`<link rel="stylesheet" href="/guotrace_bridge/style.css"><style>
  :host{--gt-accent:var(--primary-color);--gt-muted:var(--secondary-text-color);--gt-border:var(--divider-color);--gt-surface:var(--card-background-color);--gt-accent-soft:color-mix(in srgb,var(--gt-accent) 10%,transparent)}
  *{box-sizing:border-box}ha-card{padding:${compact?12:18}px;display:flex;flex-direction:column;gap:12px;height:${height?height+'px':'auto'};overflow:hidden;color:var(--primary-text-color)}
  header,nav,.gt-map-info,.gt-map-key{display:flex;align-items:center;gap:7px}header{flex-wrap:wrap}header b{font-size:18px;margin-right:auto}
  select,button,a{font:inherit;cursor:pointer;color:inherit;background:var(--gt-surface);border:1px solid var(--gt-border);border-radius:10px;padding:8px 10px;text-decoration:none;white-space:nowrap}
  select{max-width:42%}a,button.active,strong{color:var(--gt-accent)}button.active{background:var(--gt-accent-soft);border-color:var(--gt-accent)}nav{overflow:auto;flex:none;padding-bottom:3px}
  main{display:grid;gap:12px;grid-template-columns:${this.map?'minmax(0,1.6fr) minmax(300px,1fr)':'minmax(0,1fr)'};min-height:0}
  section{display:grid;gap:10px;align-content:start;grid-template-columns:repeat(auto-fill,minmax(min(100%,${compact?420:330}px),1fr));min-height:0;overflow:auto;max-height:${this.map?'62vh':'none'}}
  article{border:1px solid var(--gt-border);padding:12px;border-radius:14px;display:flex;gap:12px;align-items:start;min-width:0}article img{width:${compact?60:92}px;aspect-ratio:1;border-radius:10px;object-fit:cover}
  article div{min-width:0;overflow-wrap:anywhere}h4{margin:4px 0;display:-webkit-box;-webkit-line-clamp:${compact?1:2};-webkit-box-orient:vertical;overflow:hidden}small{color:var(--gt-muted)}strong{display:block;font-size:18px}
  .note{color:var(--warning-color,#dd9310)}aside{display:flex;min-width:0;flex-direction:column;height:62vh;gap:6px;overflow:hidden;border-radius:12px}.gt-map-key,.gt-map-info{flex-wrap:wrap}.gt-selected{border-color:var(--gt-accent)}[hidden]{display:none!important}
  @media(max-width:850px){main{grid-template-columns:minmax(0,1fr)}aside{height:40vh}section{max-height:none}}
  </style><ha-card><header><b>${safe(c.title||'裹迹 Docker')}</b>
  <select aria-label="切换账号">${accounts.map(({attributes:a})=>'<option value="'+safe(a.account_ref)+'" '+(a.account_ref===this.account?'selected':'')+'>'+safe(a.account||'全部账号')+'</option>').join('')}</select>
  ${!compact&&meta.has_details?'<button id="map">'+(this.map?'列表':'地图')+'</button>':''}
  <a href="${safe(server)}" target="_blank" rel="noopener noreferrer">打开裹迹 ↗</a></header>
  <nav>${Object.entries(states).map(([k,v])=>'<button data-k="'+k+'" class="'+(this.group===k?'active':'')+'">'+v+' '+safe(scoped[k]?.state||0)+'</button>').join('')}</nav>
  ${meta.attention_count||meta.sync_state&&meta.sync_state!=='ok'?'<small class="note">有账号需要检查，可能显示上次结果。请在裹迹里查看。</small>':''}
  <main>${this.map?'<aside><div class="gt-map-count"></div><div class="gt-map-stage"><canvas></canvas><div class="gt-map-pins"></div><div class="gt-map-empty" hidden>暂无定位</div><div class="gt-map-preview" hidden></div><div class="gt-zoom"><button data-zoom="in">＋</button><button data-zoom="out">−</button><button data-zoom="fit">⌖</button></div><small class="gt-atlas">Natural Earth · city-geo</small></div><div class="gt-map-key" hidden><span>扫描节点</span><span>计划方向</span> 城市示意</div><div class="gt-map-info"></div></aside>':''}<section></section></main></ha-card>`;
  root.querySelector('select').onchange=e=>{this.account=e.target.value;this.group='all';this.draw()};
  for(const btn of root.querySelectorAll('nav button'))btn.onclick=()=>{this.group=btn.dataset.k;this.draw()};
  const toggle=root.querySelector('#map');if(toggle)toggle.onclick=()=>{this.map=!this.map;this.draw()};
  const section=root.querySelector('section');
  if(!parcels.length)section.textContent=!meta.has_details?'当前授权仅显示数量。':'暂无符合条件的包裹';
  const entries=parcels.map(p=>{
   const node=document.createElement('article');
   node.innerHTML=(p.image_url&&c.show_images!==false?'<img loading="lazy" referrerpolicy="no-referrer" src="'+safe(p.image_url)+'" alt="">':'')+
      '<div><b>'+safe(states[p.group])+'</b> <small>'+safe([p.carrier,c.show_account!==false?p.account:''].filter(Boolean).join(' · '))+'</small><h4>'+safe(p.title)+'</h4>'+
      (p.pickup_code&&c.show_pickup!==false?'<strong>取件码 '+safe(p.pickup_code)+'</strong>':'')+
      '<small>'+safe(p.pickup_station||p.estimated_delivery||p.latest_time)+'</small>'+(this.map?'<br><button class="gt-locate">定位</button>':'')+'</div>';
   if(this.map)node.onclick=e=>{if(!e.target.closest('button'))this.view?.locate(p)};
   section.append(node);
   return {id:p.entry_id+':'+p.parcel_id,title:p.title,parcel:p,node,image:p.image_url,eta:p.estimated_delivery}
  });
  if(this.map)this.mount(root.querySelector('aside'),entries,gen,server)
 }
 async mount(box,entries,gen,server){
  try {
   const {mountMap}=await import('/guotrace_bridge/guotrace-map.js?v=0.1.1');
   if(gen!==this.gen)return;
   const map=await mountMap(box,entries,{version:1,current:()=>gen===this.gen,timestamp:t=>Date.parse(t)||0,
     dark:matchMedia('(prefers-color-scheme:dark)').matches,size:40,save:()=>{},details:()=>window.open(server,'_blank','noopener,noreferrer'),reveal:r=>r.node?.scrollIntoView({block:'nearest'})});
   if(gen===this.gen)this.view=map;else map?.dispose()
  }catch{if(gen===this.gen)box.textContent='地图暂时不可用'}
 }
}
if(!customElements.get('guotrace-docker-card')){
 customElements.define('guotrace-docker-card',DockerParcels);
 (window.customCards ||= []).push({type:'guotrace-docker-card',name:'裹迹 Docker',description:'读取局域网 Docker 包裹和取件码'})
}
})();

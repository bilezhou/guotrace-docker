import {mountMap} from '/guotrace/guotrace-map.js';
const $ = s=>document.querySelector(s);
const sites={cainiao:"菜鸟",taobao:"淘宝",jd:"京东",pdd:"拼多多",fengchao:"丰巢",xiaomi:"小米快递"};
const methods={web:'官网扫码',cookie:'Cookie',qr:'直接扫码',sms:'短信验证码'};
const modes={cainiao:['qr','web','cookie'],taobao:['qr','web','cookie'],jd:['web','cookie'],pdd:['web','cookie'],xiaomi:['qr','cookie'],fengchao:['sms']};
const labels={ready_for_pickup:"待取件",out_for_delivery:"派送中",in_transit:"运输中",pending_shipment:"待发货",delivered:"已签收",picked_up:"已取件",returned:"已退回",cancelled:"已取消",exception:"异常",unknown:"其他"};
const groups={all:"全部",ready_for_pickup:"待取件",exception:"异常",out_for_delivery:"派送中",in_transit:"运输中",pending_shipment:"待发货",done:"已完成",other:"其他"};
const states={ok:'同步正常',partial:'部分同步',token_refresh:'临时令牌更新未完成',expired:'需重新登录',limit:'平台限流',verify:'需要验证',network:'连接异常',error:'同步异常'};
const esc=v=>String(v??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
const stamp=v=>typeof v==='number'?v*1000: Date.parse(v)||0;
const date=v=>stamp(v)?new Date(stamp(v)).toLocaleString('zh-CN',{month:'2-digit',day:'2-digit',hour:'2-digit',minute:'2-digit',hour12:false}):'';
const opt=(v,t,s)=>'<option value="'+esc(v)+'" '+(v===s?'selected':'')+'>'+esc(t)+'</option>';
let data={accounts:[],busy:[]},page='list',group='all',hiding=false,filter='',view=null,selected=null,version=0;
let token='',poll,timer,flowGeneration=0,followed=false;
let listRevision=0,loadingList=false;
const modal=$('#modal'),content=$('#content');
let expiryTimer,expiresAt=0,lastActivity=0;
const idleMinutes=()=>Number($('#idle').value==='custom'?$('#idleMinutes').value:$('#idle').value);
function idleHelp(){
 const custom=$('#idle').value==='custom';
 $('#customIdle').hidden=!custom;
 $('#idleMinutes').disabled=!custom;
 $('#idleHint').textContent=idleMinutes()>60
   ?'仅在私人设备上选择。关闭浏览器后仍可能保持解锁，最长 30 天。自动读取取件码请用「账号管理 → 快捷指令」。'
   :'仅限本次浏览器会话。在共用设备上请使用短时锁定。'
}
$('#idle').onchange=$('#idleMinutes').oninput=idleHelp;
function checkExpiry(){
 clearTimeout(expiryTimer);
 if(!expiresAt)return;
 const ms=expiresAt-Date.now();
 if(ms>0)expiryTimer=setTimeout(checkExpiry,Math.min(ms,86400000));
 else if(AbortSignal.timeout)api('session_status',{},AbortSignal.timeout(5000)).catch(()=>lock());
 else lock()
}
document.addEventListener('visibilitychange',()=>{if(!document.hidden)checkExpiry()});
function active(e){
 if(!e.isTrusted||$('#main').hidden||e.target.closest?.('#lock')||Date.now()-lastActivity<60000)return;
 lastActivity=Date.now();
 api('activity').catch(()=>{})
}
for(const event of ['click','keydown'])document.addEventListener(event,active,true);
function toast(msg){(modal.open?modal:document.body).append($('#toast'));clearTimeout(timer);$('#toast').textContent=msg;$('#toast').hidden=false;timer=setTimeout(()=>$('#toast').hidden=true,5500)}
function lock(){
 listRevision++;loadingList=false;
 clearTimeout(expiryTimer);expiresAt=0;
 $('#idle').value='60';$('#idleMinutes').value='';idleHelp();
 $('#main').hidden=true;$('#gate').hidden=false;$('#password').value='';$('#password').focus();
 view?.dispose();view=null;data={accounts:[],busy:[]};selected=null;filter='';group='all';hiding=false;
 for(const id of ['map','list','totals','accounts','account','alert','meta'])$('#'+id).replaceChildren();
 $('#search').value='';followed=false;$('#accessHelp').open=false;
 $('.filters').classList.remove('expanded');$('#moreFilters').textContent='筛选';$('#moreFilters').setAttribute('aria-expanded','false');
 $('#password').type='password';const reveal=$('[data-reveal=password]');reveal.textContent='显示';reveal.setAttribute('aria-pressed','false');
 if(modal.open)modal.close();
}
async function api(path,payload={},signal){
 const r=await fetch('/api/'+path,{method:'POST',headers:{'Content-Type':'application/json','X-GuoTrace':'1'},body:JSON.stringify(payload),cache:'no-store',signal});
 if(r.status===401){lock();throw Error('请先输入访问码。')}
 if(r.ok&&r.headers.has('X-GuoTrace-Remaining')){
  expiresAt=Date.now()+1000*Math.max(1,Number(r.headers.get('X-GuoTrace-Remaining')));
  checkExpiry()
 }
 const value=await r.json();
 if(!r.ok)throw Object.assign(Error(value.error||'操作未完成。'),{status:r.status,ended:value.workspace_ended===true});
 return value
}
async function run(action,button){
 if(button?.disabled)return;
 if(button)button.disabled=true;
 try{return await action()}catch(e){toast(e.message||'连接中断，请重试。')}
 finally{if(button)button.disabled=false}
}
function panel(title,html){
 $('#title').textContent=title;
 content.innerHTML=html;
 if(!modal.open)modal.showModal();
 content.scrollTop=0;
}
async function stopFlow(){
 const old=token;token='';clearTimeout(poll);flowGeneration++;
 if(old)await api('close',{token:old}).catch(()=>{});
}
modal.addEventListener('close',()=>{document.body.append($('#toast'));stopFlow();content.replaceChildren();modal.className=''});
$('#close').onclick=()=>modal.close();
document.addEventListener('click',e=>{
 const button=e.target.closest('[data-reveal]');
 if(!button)return;
 const input=document.getElementById(button.dataset.reveal),show=input.type==='password';
 input.type=show?'text':'password';button.textContent=show?'隐藏':'显示';
 button.setAttribute('aria-pressed',String(show))
});
function changeAccess(proof){
 const field=(id,label,old=false)=>'<label for="'+id+'">'+label+'</label><div class="secret"><input type="password" id="'+id+'" required maxlength="128" autocomplete="'+(old?'current':'new')+'-password"><button type="button" data-reveal="'+id+'" aria-pressed="false">显示</button></div>';
 panel(proof?'设置自己的访问码':'修改访问码',
  '<form id="accessForm">'+(proof?'<p>已用初始码解锁。换成好记的长口令，下次就能直接使用。</p>':field('currentKey','当前访问码',true))+
  field('newKey','新访问码')+'<small>至少 6 位，建议使用 12 位以上的独立口令。</small>'+
  field('confirmKey','再次输入新访问码')+
  '<p class="fine">保存后，其他浏览器需要重新解锁。快递账号和 HA 连接保持不变。</p>'+
  '<p id="accessError" role="alert" hidden></p><div class="btns"><button type="button" id="later">'+(proof?'下次再说':'取消')+'</button><button type="submit" class="primary">保存访问码</button></div></form>');
 const form=$('#accessForm'),error=$('#accessError');
 $('#later').onclick=()=>modal.close();
 $(proof?'#newKey':'#currentKey').focus();
 form.onsubmit=async e=>{
  e.preventDefault();
  const save=form.querySelector('[type=submit]'),key=$('#newKey').value;
  if(save.disabled)return;
  const warn=(msg,selector)=>{error.hidden=false;error.textContent=msg;$(selector)?.focus()};
  if([...key].length<6||key.trim()!==key)return warn('至少输入 6 位，首尾不要留空格。','#newKey');
  if(key!==$('#confirmKey').value)return warn('两次输入的访问码不一致。','#confirmKey');
  error.hidden=true;save.disabled=true;save.textContent='保存中…';
  try{
   await api('change_access',{new_key:key,...(proof?{setup_token:proof}:{current:$('#currentKey').value})});
   if(form.isConnected)modal.close();
   toast('访问码已更新，下次请使用新访问码。')
  }catch(err){
   if(form.isConnected)warn(err.message||'保存失败，请检查连接。',proof?'#newKey':'#currentKey')
  }finally{save.disabled=false;save.textContent='保存访问码'}
 }
}
$('#security').onclick=()=>changeAccess();
$('#unlock').onsubmit=e=>{e.preventDefault();run(async()=>{
 const result=await api('unlock',{key:$('#password').value,idle_minutes:idleMinutes()});
 $('#password').value='';lastActivity=Date.now();
 const bridge=location.hash==='#bridge';
 await update();
 if(result.setup_token&&!bridge&&!modal.open)changeAccess(result.setup_token)
},$('#unlock button[type=submit]'))};
$('#lock').onclick=()=>run(async()=>{await api('logout');lock()});
async function update(quiet=false){
 // A slow poll must not undo an edit, reopen a locked page, or starve slow connections.
 if(quiet&&loadingList)return;
 const revision=++listRevision;
 loadingList=true;
 let next;
 try{next=await api('list')}finally{if(revision===listRevision)loadingList=false}
 if(revision!==listRevision)return;
 if(quiet&&JSON.stringify(next)===JSON.stringify(data))return;
 data=next;
 $('#gate').hidden=true;$('#main').hidden=false;
 render();
 if(location.hash==='#bridge'){
  history.replaceState(null,'',location.pathname+location.search);
  nav('accounts');$('#ha').click()
 }
}
function nav(next){
 page=next;selected=null;render();
 window.scrollTo(0,0)
}
for(const b of document.querySelectorAll('[data-page]'))b.onclick=()=>nav(b.dataset.page);
$('#account').onchange=e=>{filter=e.target.value;group='all';render()};
$('#moreFilters').onclick=e=>{
 const expanded=$('.filters').classList.toggle('expanded');
 e.currentTarget.setAttribute('aria-expanded',String(expanded));
 e.currentTarget.textContent=expanded?'收起':'筛选'
};
$('#search').oninput=()=>{group='all';render()};
function preference(key){
 try{return localStorage.getItem(key)}catch{return null}
}
function remember(key,value){
 try{localStorage.setItem(key,value)}catch{toast('浏览器无法保存设置，本次打开期间有效。')}
}
const choices={sites,groups:Object.fromEntries(Object.entries(groups).filter(([key])=>key!=='all'))};
function readDisplay(){
 let saved;
 try{saved=JSON.parse(preference('gt.display'))}catch{}
 const muted={};
 for(const [key,options] of Object.entries(choices)){
  const keys=Object.keys(options);
  const names=keys.filter(k=>Array.isArray(saved?.[key])&&saved[key].includes(k));
  muted[key]=names.length===keys.length?[]:names
 }
 return muted
}
let muted=readDisplay();
const customized=()=>!!(muted.groups.length||muted.sites.length);
const visibleAccounts=()=>data.accounts.filter(a=>hiding||!muted.sites.includes(a.site));
$('#display').onclick=()=>{
 const section=(key,label)=>'<fieldset><legend>'+label+'</legend><div>'+
  Object.entries(choices[key]).map(([k,v])=>'<label class="check"><input type="checkbox" name="'+key+'" value="'+k+'" '+(muted[key].includes(k)?'':'checked')+'>'+v+'</label>').join('')+
  '</div></fieldset>';
 panel('显示设置','<form id="prefs"><p>勾选要在包裹列表和地图中显示的内容。</p>'+
  section('sites','平台')+section('groups','包裹状态')+
  '<p class="fine">设置保存在此浏览器。不会停止同步，也不会更改 HA 的统计和提醒。在「已隐藏」中可找回手动隐藏的包裹。</p>'+
  '<div class="btns"><button type="button" id="resetDisplay" class="link">恢复全选</button><button id="applyDisplay" class="primary">保存设置</button></div></form>');
 const form=$('#prefs');
 $('#resetDisplay').onclick=()=>form.querySelectorAll('input').forEach(el=>el.checked=true);
 form.onsubmit=e=>{
  e.preventDefault();
  const values=new FormData(form),next={};
  for(const [key,options] of Object.entries(choices)){
   const checked=values.getAll(key);
   if(!checked.length)return toast(key==='sites'?'请至少选择一个平台。':'请至少选择一种包裹状态。');
   next[key]=Object.keys(options).filter(k=>!checked.includes(k))
  }
  muted=next;group='all';selected=null;
  modal.close();remember('gt.display',JSON.stringify(muted));render()
 }
};
const retention=$('#retention'),savedDays=preference('gt.days');
if(Array.from(retention.options).some(option=>option.value===savedDays))retention.value=savedDays;
retention.onchange=e=>{remember('gt.days',e.target.value);group='all';render()};
$('#hidden').onclick=()=>{hiding=!hiding;followed=false;group='all';render()};
$('#followed').onclick=()=>{followed=!followed;group='all';render()};
$('#add').onclick=()=>add();
$('#refresh').onclick=()=>run(()=>sync(page==='accounts'?'':filter));
async function sync(id){
 const refresh=$('#refresh');refresh.disabled=true;
 try{
  const {started}=await api('sync',{id});toast('已开始同步 '+started+' 个账号');await update()
 }finally{refresh.disabled=page!=='accounts'&&filter?data.busy.includes(filter):data.busy.length>0}
}
function groupOf(status){
 return ['delivered','picked_up','cancelled','returned'].includes(status)?'done':(groups[status]?status:'other')
}
function rows(scope){
 const query=$('#search').value.toLowerCase().trim();
 const days=Number($('#retention').value);
 const candidates=[];
 for(const a of scope){
  for(const row of a.rows){
   const p={...row,a,note:a.notes?.[row.parcel_id]||'',hidden:a.hidden?.includes(row.parcel_id)||false};
   p.followed=a.watch?.[row.parcel_id]??!!a.follow_all;
   if(p.hidden!==hiding)continue;
   p.g=groupOf(p.canonical_status);
   p.t=stamp(p.sort_time);
   p.matches=!query||[p.title,p.note,p.carrier,p.tracking_number,p.pickup_station,p.pickup_code].some(v=>v?.toLowerCase().includes(query));
   candidates.push(p)
  }
 }
 const seen=new Map(),unique=[];
 for(const p of candidates.sort((a,b)=>b.t-a.t||Number(b.g==='done')-Number(a.g==='done')||Number(!!b.pickup_code)-Number(!!a.pickup_code))){
  const id=p.tracking_number?.trim().toUpperCase();
  if(id&&!hiding&&/^[A-Z0-9_-]{1,128}$/.test(id)){
   const prior=seen.get(id);
   if(prior){
    prior.matches||=p.matches;prior.followed||=p.followed;
    if(prior.a.id!==p.a.id&&/^(?=.*[0-9])[A-Z0-9-]{8,48}$/.test(id)){
     if((!prior.title||prior.title==='快递包裹')&&p.title)prior.title=p.title;
     if(!prior.image_url&&p.image_url)prior.image_url=p.image_url
    }
    continue
   }
   seen.set(id,p)
  }
  unique.push(p)
 }
 // A hidden completion must still supersede older in-transit and pickup scans.
 return unique.filter(p=>p.matches&&(!followed||p.followed)&&(hiding||(!muted.groups.includes(p.g)&&
   (p.g!=='done'||days===-1||(days&&p.t>=Date.now()-days*86400000)))))
  .sort((a,b)=>Object.keys(groups).indexOf(a.g)-Object.keys(groups).indexOf(b.g)||b.t-a.t)
}
function render(){
 const accounts=page==='accounts',map=page==='map';
 versionLabel(accounts);
 const all=data.accounts,available=accounts?all:visibleAccounts();
 if(!available.some(a=>a.id===filter))filter='';
 const custom=customized()&&!hiding;
 $('#display').classList.toggle('active',custom);
 $('#display').hidden=hiding;
 $('#display').title=custom?'已按所选平台和状态显示':'选择显示的平台和状态';
 retention.hidden=hiding||muted.groups.includes('done');
 for(const b of document.querySelectorAll('[data-page]'))b.classList.toggle('active',page===b.dataset.page);
 $('#headline').textContent=accounts?'账号管理':map?'物流地图':hiding?'已隐藏包裹':followed?'已关注包裹':'我的包裹';
 const scope=available.filter(a=>accounts||!filter||a.id===filter);
 $('.actions').classList.toggle('manage',accounts);
 $('#moreFilters').classList.toggle('active',!!(filter||followed||hiding||(!retention.hidden&&retention.value!=='14')));
 const busy=scope.filter(a=>data.busy.includes(a.id)).length;
 const recent=date(Math.max(0,...scope.map(a=>a.last||0)));
 const summary=scope.length===1?(filter&&!accounts?scope[0].name:scope[0].enabled?'每 '+data.interval+' 分钟同步':'自动同步已暂停'):scope.length+' 个账号';
 $('#meta').textContent=all.length?summary+' · '+(busy?'正在同步 '+busy+' 个账号':recent?'最近同步 '+recent:'暂无同步记录'):'支持菜鸟、淘宝、京东、拼多多、丰巢和小米快递';
 $('#dashboard').hidden=accounts;$('#accounts').hidden=!accounts;
 $('#ha').hidden=!accounts;$('#shortcuts').hidden=!accounts;
 $('#refresh').hidden=!all.length;
 $('#refresh').textContent=busy?'同步中…':filter&&!accounts?'刷新当前账号':'刷新全部';
 $('#refresh').disabled=busy>0||((accounts||!filter)&&data.busy.length>0);
 $('#add').textContent='＋ 添加账号';
 $('#account').innerHTML=opt('',custom&&muted.sites.length?'所选平台':'全部账号',filter)+available.map(a=>opt(a.id,a.name,filter)).join('');
 const bad=scope.filter(a=>a.state!=='ok');
 $('#alert').hidden=accounts||!bad.length;
 $('#alert').textContent=bad.length>1?bad.length+' 个账号需要处理，当前保留上次记录　查看账号 →':bad.map(a=>a.name+' · '+(states[a.state]||'需检查')).join('')+'　查看账号 →';
 $('#alert').onclick=()=>nav('accounts');
 const hiddenCount=(filter?scope:all).reduce((n,a)=>n+a.rows.filter(p=>a.hidden?.includes(p.parcel_id)).length,0);
 $('#hidden').classList.toggle('active',hiding);$('#hidden').textContent=hiding?'返回包裹':'已隐藏 '+hiddenCount;
 $('#hidden').setAttribute('aria-pressed',String(hiding));
 $('#followed').hidden=hiding;$('#followed').classList.toggle('active',followed);
 $('#followed').textContent=(followed?'★':'☆')+' 只看关注';$('#followed').setAttribute('aria-pressed',String(followed));
 view?.dispose();view=null;version++;
 $('#map').replaceChildren();$('#list').replaceChildren();$('#accounts').replaceChildren();
 if(accounts){renderAccounts();return}
 const list=rows(scope);
 const counts={all:list.length};
 for(const p of list)counts[p.g]=(counts[p.g]||0)+1;
 const exception=group==='exception'||!!counts.exception;
 const tabs=Object.entries(groups).filter(([k])=>(hiding||!muted.groups.includes(k))&&(k!=='exception'||exception));
 $('#totals').style.setProperty('--columns',tabs.length);
 $('#totals').style.setProperty('--mobile-columns',tabs.length>4?Math.ceil(tabs.length/2):tabs.length);
 $('#totals').classList.toggle('tall',tabs.length===7||tabs.length===5);
 $('#totals').innerHTML=tabs.map(([k,v])=>
  '<button class="total '+(k===group?'active':'')+'" aria-pressed="'+(k===group)+'" data-group="'+k+'"><span>'+v+'</span><strong>'+(counts[k]||0)+'</strong></button>').join('');
 for(const el of document.querySelectorAll('.total'))el.onclick=()=>{group=el.dataset.group;render()};
 $('[data-group=ready_for_pickup]')?.classList.toggle('available',list.some(p=>p.g==='ready_for_pickup'));
 const show=list.filter(p=>group==='all'||p.g===group);
 $('#layout').classList.toggle('split',map);$('#map').hidden=!map;
 if(!show.length)empty($('#list'),!all.length);
 const stations=!map&&!hiding&&group==='ready_for_pickup'?pickupStations(show):null;
 const entries=show.map(p=>{
  const node=document.createElement('article');
  node.className='parcel';
  node.innerHTML='<div class="pair">'+photo(p)+'<div class="desc">'+tag(p)+'<h3>'+(p.followed?'★ ':'')+esc(p.note||p.title)+'</h3><small>'+esc([p.carrier,p.a.name,p.masked_tracking_number].filter(Boolean).join(' · '))+'</small></div></div>'+
    (p.pickup_code?'<button class="pickup"><span>'+(p.pickup_source==='manual'?'补录取件码':'取件码')+'</span><b>'+esc(p.pickup_code)+'</b><span>复制</span></button>':'')+
    (stations?pickupHint(p):'<p>'+esc((p.g==='ready_for_pickup'&&p.pickup_station)||p.latest_event||'暂无物流信息')+'</p>')+
    '<div class="line"><small>'+esc(date(p.latest_time))+'</small>'+(map?'<button class="gt-locate">定位</button>':'')+'<button class="link">查看物流 ›</button></div>';
  node.querySelector('.link').onclick=e=>{e.stopPropagation();detail(p)};
  const ticket=node.querySelector('.pickup');
  if(ticket)ticket.onclick=()=>copyText(p.pickup_code,ticket.querySelector('b'));
  node.onclick=e=>{if(!e.target.closest('button'))map?view?.locate(p):detail(p)};
  const addTicket=node.querySelector('.add-ticket');
  if(addTicket)addTicket.onclick=()=>{
   detail(p);$('.ticket').open=true;$('#ticketCode').focus()
  };
  (stations?stations.get(stationOf(p)):$('#list')).append(node);
  return {id:p.entry_id+':'+p.parcel_id,title:p.note||p.title,parcel:p,node,image:p.image_url,eta:p.estimated_delivery}
 });
 if(map)showMap(entries,version);
}
const stationOf=p=>p.pickup_station?.trim()||'';
function pickupStations(rows){
 const byStation=new Map();
 for(const p of rows){
  const name=stationOf(p);
  if(!byStation.has(name))byStation.set(name,{count:0,codes:0});
  const summary=byStation.get(name);
  summary.count++;
  if(p.pickup_code)summary.codes++
 }
 const lists=new Map();
 for(const [name,{count,codes}] of [...byStation].sort(([a],[b])=>Number(!a)-Number(!b))){
  const section=document.createElement('section');
  section.className='station';
  section.innerHTML='<div class="line"><h3>'+esc(name||'未提供站点')+'</h3><small>'+count+' 件 · '+codes+' 件有码</small></div><div class="tickets"></div>';
  $('#list').append(section);
  lists.set(name,section.querySelector('.tickets'))
 }
 return lists
}
function pickupHint(p){
 if(p.pickup_code)return '';
 if(p.pickup_withheld)return '<p>取件信息受限，请在原平台查看</p>';
 return '<p>暂未获得取件码'+(p.can_add_ticket?' · <button class="link add-ticket">补录取件码</button>':'，请在原平台查看')+'</p>'
}
function photo(p){
 return '<div class="photo"><svg viewBox="0 0 240 222"><use href="#box"/></svg>'+(p.image_url?'<img loading="lazy" referrerpolicy="no-referrer" alt="" src="'+esc(p.image_url)+'">':'')+'</div>'
}
document.addEventListener('error',e=>{if(e.target.matches?.('.photo img'))e.target.remove()},true);
function tag(p){
 return '<div class="line"><span class="badge '+p.g+'">'+(labels[p.canonical_status]||'其他')+'</span>'+(!p.a.enabled||!['ok','partial'].includes(p.a.state)?'<small>上次记录</small>':'')+'</div>'
}
function empty(node,first){
 const title=first?'把第一个账号接进来':$('#search').value.trim()?'没有匹配的包裹':group!=='all'?'暂无「'+groups[group]+'」包裹':hiding?'没有隐藏的包裹':followed?'暂无已关注的包裹':'这里暂时没有包裹';
 const custom=!first&&!hiding&&customized();
 const hint=first?'连接已有购物或快递账号，自动同步包裹和取件信息。':custom?'可在「显示设置」中重新勾选平台和包裹状态。':followed?'在包裹详情里选择「关注此包裹」，即可在这里查看。':'可以切换账号或调整已完成订单的显示时间。';
 node.innerHTML='<section class="empty"><svg viewBox="0 0 500 300"><use href="#scene"/></svg><h2>'+title+'</h2><p>'+hint+'</p><button class="primary">'+(first?'添加账号':'清除筛选')+'</button></section>';
 if(custom){
  const btn=document.createElement('button');
  btn.textContent='显示设置';btn.onclick=$('#display').onclick;node.querySelector('section').append(btn)
 }
 node.querySelector('button').onclick=()=>{if(first)add();else{filter='';hiding=followed=false;group='all';$('#search').value='';render()}}
}
async function copyText(value,element){
 try{await navigator.clipboard.writeText(value);toast('已复制')}
 catch{
  if(!element)return toast('无法复制，请允许浏览器使用剪贴板。');
  getSelection()?.selectAllChildren(element);toast('已选中取件码，请长按或按 Ctrl+C 复制。')
 }
}
async function showMap(entries,gen){
 const box=$('#map');
 box.innerHTML='<div class="gt-map-count"></div><div class="gt-map-stage"><canvas></canvas><div class="gt-map-pins"></div><div class="gt-map-empty" hidden>暂无定位</div><div class="gt-map-preview" hidden></div><div class="gt-zoom"><button data-zoom="in">＋</button><button data-zoom="out">−</button><button data-zoom="fit">⌖</button></div><small class="gt-atlas">Natural Earth · city-geo</small></div><div class="gt-map-key" hidden><span>扫描节点</span><span>计划方向</span> 城市示意</div><div class="gt-map-info"></div>';
 try{
  const mounted=await mountMap(box,entries,{version:1,missingHint:"暂无扫描城市，请在「查看物流」中刷新",current:()=>gen===version,timestamp:stamp,dark:matchMedia('(prefers-color-scheme:dark)').matches,size:40,save:id=>selected=id,selected,details:detail,reveal:r=>r.node?.scrollIntoView({block:'nearest'})});
  if(gen===version)view=mounted;else mounted?.dispose()
 }catch{if(gen===version)box.textContent='地图暂时无法加载，请刷新重试。'}
}

function ticketEditor(p){
 if(!p.can_add_ticket||p.hidden)return '';
 const edit=p.pickup_source==='manual';
 return '<details class="ticket"><summary>'+(edit?'编辑补录 · 有效至 '+esc(date(p.manual_until)):'补录取件码')+'</summary>'+
  '<form id="ticketForm" autocomplete="off"><p class="fine">保存后这件包裹会显示为待取件，最多保留 7 天。共用此网页和有 HA 明细权限的人都能看到，已开启的提醒可能触发。不会发给购物平台。</p>'+
  '<label>取件码<input id="ticketCode" required minlength="2" maxlength="32" placeholder="例如 03-008" value="'+esc(edit?p.pickup_code:'')+'"></label>'+
  '<label>驿站简称（选填）<input id="ticketStation" maxlength="60" placeholder="例如 小区东门" value="'+esc(p.manual_station)+'"></label>'+
  '<div class="btns"><button class="primary">保存取件码</button>'+(edit?'<button type="button" class="danger" id="clearTicket">撤销补录</button>':'')+'</div></form></details>'
}
function detail(p){
 const params={id:p.entry_id,parcel:p.parcel_id};
 const single=['cainiao','taobao','pdd'].includes(p.a.site);
 panel('包裹详情','<div class="pair">'+photo(p)+'<div class="desc">'+tag(p)+'<h3>'+esc(p.title)+'</h3><small>'+esc(p.a.name)+' · '+esc(p.carrier||sites[p.a.site])+'</small></div></div>'+
 (p.tracking_number?'<button id="copy" class="soft">复制单号　'+esc(p.masked_tracking_number)+'</button>':'')+
 (p.pickup_code?'<button id="code" class="pickup">'+(p.pickup_source==='manual'?'复制补录码':'复制取件码')+'　<b>'+esc(p.pickup_code)+'</b></button>':'')+
 '<p>'+esc([p.pickup_station,p.estimated_delivery,p.latest_event].filter(Boolean).join(' · '))+'</p>'+
 ticketEditor(p)+
 '<label>HA 物流提醒<select id="watch">'+opt('auto','跟随账号设置（'+(p.a.follow_all?'已关注':'未关注')+'）',p.a.watch?.[p.parcel_id]==null?'auto':'')+opt('yes','★ 关注此包裹',p.a.watch?.[p.parcel_id]===true?'yes':'')+opt('no','不关注此包裹',p.a.watch?.[p.parcel_id]===false?'no':'')+'</select></label><p class="fine">在 HA 创建「裹迹 Docker · 包裹动态提醒」，选择「只提醒已关注」。关注后从下一次物流变化开始提醒。</p>'+
 '<div class="edit"><input id="note" maxlength="100" aria-label="包裹备注" placeholder="给这个包裹加备注" value="'+esc(p.note)+'"><button id="saveNote">保存</button><button id="hide">'+(p.hidden?'恢复':'隐藏')+'</button></div>'+
 '<div class="line"><h3>物流轨迹</h3>'+(p.tracking_number?'<button id="track" class="link">'+(single?'更新轨迹':'刷新当前账号')+'</button>':'')+'</div><div id="timeline"></div>');
 function trace(events){$('#timeline').innerHTML=events?.length?events.map(e=>'<div class="event"><small>'+esc([date(e.time)||e.time,e.location].filter(Boolean).join(' · '))+'</small><div>'+esc(e.text)+'</div></div>').join(''):'<p>平台尚未返回可用轨迹。</p>'}
 trace(p.timeline);
 const form=$('#ticketForm');
 if(form){
  const save=(remove,button)=>run(async()=>{
   const input=remove?{remove:true}:{code:$('#ticketCode').value,station:$('#ticketStation').value};
   await api('ticket',{...params,...input});
   if(form.isConnected)modal.close();
   await update();toast(remove?'已撤销补录，恢复平台状态':'取件码已保存，可在待取件中查看')
  },button);
  form.onsubmit=e=>{e.preventDefault();save(false,form.querySelector('.primary'))};
  if($('#clearTicket'))$('#clearTicket').onclick=e=>save(true,e.currentTarget)
 }
 for(const [id,value] of [['copy',p.tracking_number],['code',p.pickup_code]]){
  if($('#'+id))$('#'+id).onclick=()=>copyText(value,$('#'+id+' b'))
 }
 $('#watch').onchange=e=>run(async()=>{
  const value=e.target.value;
  await api('watch',{...params,value:value==='auto'?null:value==='yes'});
  await update();toast('关注设置已保存')
 },e.currentTarget);
 $('#saveNote').onclick=e=>run(async()=>{
  const input=$('#note'),text=input.value;
  await api('note',{...params,text});
  input.defaultValue=text;
  toast('备注已保存');await update()
 },e.currentTarget);
 $('#hide').onclick=e=>run(async()=>{await api('hide',{...params,hidden:!p.hidden});modal.close();await update()},e.currentTarget);
 const track=$('#track');
 if(track)track.onclick=()=>run(async()=>{
  const label=track.textContent;
  track.textContent='刷新中…';
  try{
   if(!single){
    await sync(params.id);
    if(!track.isConnected||!modal.open)return;
    const editing=Array.from(content.querySelectorAll('input')).some(input=>input.value!==input.defaultValue);
    if(editing)toast('已开始同步，保留了未保存的输入。保存后可在列表查看最新状态。');
    else modal.close();
    return
   }
   await api('timeline',params);
   await update();
   if(!modal.open||!track.isConnected)return;
   const a=data.accounts.find(x=>x.id===params.id),row=a?.rows.find(x=>x.parcel_id===params.parcel);
   if(!row){modal.close();toast('包裹列表已变化，请重新选择。');return}
   const top=content.scrollTop,active=document.activeElement.id;
   const draft=$('.ticket')?.open?[$('#ticketCode').value,$('#ticketStation').value]:null;
   detail({...row,a,g:groupOf(row.canonical_status),note:$('#note').value,
    title:p.title,image_url:p.image_url,hidden:p.hidden});
   if(draft&&$('.ticket')){
    $('.ticket').open=true;$('#ticketCode').value=draft[0];$('#ticketStation').value=draft[1]
   }
   const focus=document.getElementById(active);
   (focus&&modal.contains(focus)?focus:$('#track')).focus({preventScroll:true});
   content.scrollTop=top;
   toast('物流已刷新 · '+(labels[row.canonical_status]||'其他'))
  }finally{track.textContent=label}
 },track)
}
function versionLabel(accounts=page==='accounts'){
 const info=data.updates;
 $('#versions').hidden=!info||(!accounts&&!info.available);
 $('#versions').textContent=info?.available?'有新版 '+info.latest:'版本更新';
 $('#versionFoot').textContent=info?'Docker '+info.current+' · '+(info.available?'有新版本':'检查更新'):'Docker';
}
function versions(){
 const info=data.updates;
 if(!info)return;
 const repo='https://github.com/bilezhou/guotrace-docker/blob/main/';
 const state=info.failed?'本次未查到版本，请稍后重试。查件不受影响。':
   info.available?'发现新版本 '+info.latest:info.checked?(info.current===info.latest?'已是最新版本':'当前版本高于远端版本'):'尚未检查';
 panel('Docker 版本更新','<div class="release"><small>当前版本 '+esc(info.current)+'</small>'+
  '<h3 role="status">'+esc(state)+'</h3>'+
  (info.checked?'<small>上次成功检查 '+esc(date(info.checked))+' · 远端 '+esc(info.latest)+'</small>':'')+
  '<p>版本文件暂时无法访问时，会改查 GitHub Releases。检查不发送账号或包裹信息，也不会自动安装或重启。</p>'+
  '<label class="check"><input type="checkbox" id="daily" '+(info.auto?'checked':'')+'> 每天自动检查一次</label>'+
  '<button class="primary" id="checkNow">立即检查</button>'+
  '<p>'+(info.supervisor?'请在 HA 应用商店更新「裹迹 Docker · 独立仓库」。HACS 只更新连接器。':'NAS 可在主机开启定时安装，启动失败会尝试回滚。HA 连接器可用 HACS 单独更新。')+'</p>'+
  '<div class="btns">'+
  (info.supervisor?'<a target="_blank" rel="noopener noreferrer" href="https://my.home-assistant.io/redirect/supervisor_app/?app=94242326_guotrace">打开 HA 应用 ↗</a>'+
   '<a target="_blank" rel="noopener noreferrer" href="'+repo+'UPDATING.md#haos-应用">商店没有更新？核对来源 ↗</a>':'')+
  '<a target="_blank" rel="noopener noreferrer" href="'+repo+'CHANGELOG.md">查看更新日志 ↗</a>'+
  '<a target="_blank" rel="noopener noreferrer" href="'+repo+(info.supervisor?'docker/DOCS.md':'UPDATING.md')+'">升级教程 ↗</a></div></div>');
 const button=$('#checkNow'),daily=$('#daily');
 function submit(path,payload){
  return run(async()=>{
   daily.disabled=true;button.textContent='正在检查…';
   try{
    const value=await api(path,payload);
    if(!$('#main').hidden){data.updates=value;versionLabel()}
   }finally{
    if(button.isConnected&&modal.open)versions()
   }
  },button)
 }
 button.onclick=()=>submit('check_version',{});
 daily.onchange=()=>submit('auto_version',{enabled:daily.checked})
}
$('#versionFoot').onclick=$('#versions').onclick=versions;
function renderAccounts(){
 if(!data.accounts.length)return empty($('#accounts'),true);
 for(const a of data.accounts){
  const card=document.createElement('article');card.className='account';
  const busy=data.busy.includes(a.id);
  const source=a.site==='jd'&&a.method==='cookie'?(a.jd_site==='desktop'?' · 电脑网页':a.jd_site==='mobile'?' · 手机网页':''):'';
  card.innerHTML='<div class="line"><span class="site '+a.site+'">'+sites[a.site]+'</span><span class="badge '+(a.state!=='ok'?'other':'')+'">'+(busy?'同步中':!a.enabled?'已暂停':states[a.state])+'</span></div>'+
   '<h2>'+esc(a.name)+'</h2><small>'+methods[a.method]+source+' · '+a.rows.length+' 条记录</small><p>上次成功　'+(date(a.last)||'暂无')+
   '<br>凭据更新　'+(date(a.changed)||'暂无变化')+'</p><p class="warn">'+esc(a.message)+'</p>'+
   '<div class="btns"><button data-do="sync">同步</button><button data-do="login">重新登录</button><button data-do="edit">设置</button></div>';
  card.querySelector('[data-do=sync]').onclick=e=>run(()=>sync(a.id),e.currentTarget);
  card.querySelector('[data-do=login]').onclick=()=>add(a);
  card.querySelector('[data-do=edit]').onclick=()=>edit(a);
  $('#accounts').append(card)
 }
}
function edit(a){
 panel('账号设置','<label>账号名称<input id="name" maxlength="36" value="'+esc(a.name)+'"></label><label class="check"><input id="enabled" type="checkbox" '+(a.enabled?'checked':'')+'>定时同步</label><label class="check"><input id="followAll" type="checkbox" '+(a.follow_all?'checked':'')+'>默认关注这个账号的全部包裹</label><p>单件关注设置优先。HA 提醒需另建 Docker 版蓝图自动化。</p><p>停止定时同步后仍可手动更新。移除账号将同时删除本机保存的包裹和登录资料。</p><div class="line"><button class="danger" id="remove">移除账号</button><button class="primary" id="save">保存设置</button></div>');
 $('#save').onclick=e=>run(async()=>{await api('edit',{id:a.id,name:$('#name').value,enabled:$('#enabled').checked,follow_all:$('#followAll').checked});modal.close();await update()},e.currentTarget);
 $('#remove').onclick=e=>run(async()=>{if(confirm('确认移除「'+a.name+'」及本地保存的数据？')){await api('remove',{id:a.id});modal.close();await update()}},e.currentTarget)
}
function add(a,draft){
 modal.classList.remove('browser');
 panel(a?'重新登录':'添加账号','<label>快递平台<select id="site" '+(a?'disabled':'')+'>'+Object.entries(sites).map(([k,v])=>opt(k,v,a?.site)).join('')+'</select></label>'+
 '<label>账号名称<input id="name" maxlength="36"></label><div id="modes" class="btns"></div><div id="method"></div><p class="fine">仅添加本人或获授权的账号。登录资料保存在当前 NAS 上，请勿向他人提供访问码。</p>');
 const site=$('#site'),name=$('#name');
 function select(){
  const key=site.value;
  name.value=a?.name||'我的'+sites[key];
  $('#modes').innerHTML=modes[key].map(k=>'<button data-mode="'+k+'">'+methods[k]+'</button>').join('');
  function use(k){
   for(const btn of $('#modes').children)btn.classList.toggle('active',btn.dataset.mode===k);
   const tips={jd:'请用京东 App 扫码，进入国内站「我的订单」。',pdd:'在拼多多订单页选择官网提供的授权入口。仅支持扫码或点击确认。',taobao:'使用手机淘宝扫码确认，授权后保存。',cainiao:'菜鸟包裹通过淘宝物流页授权，请用对应淘宝账号。',xiaomi:'用小米账号扫码授权小米快递。'};
   const keys={jd:'请使用京东国内站「我的订单」列表页。电脑网页需要 pin 和 thor，手机网页需要 pt_pin 和 pt_key。请勿混用两个账号。',taobao:'淘宝物流页的完整 Cookie，需包含 unb。',cainiao:'淘宝物流页的完整 Cookie，需包含 unb。',pdd:'拼多多订单页 Cookie，需包含 PDDAccessToken 和 pdd_user_id 或 pdduid。',xiaomi:'需包含同一账号的 cUserId 和 assistant_serviceToken 或 serviceToken。'};
   const urls={jd:'https://order.jd.com/center/list.action',pdd:'https://mobile.yangkeduo.com/orders.html',taobao:'https://h5.m.taobao.com/mlapp/olist.html',cainiao:'https://h5.m.taobao.com/mlapp/olist.html',xiaomi:'https://account.xiaomi.com/'};
   const cookieHelp=key==='jd'?
    '<label>Cookie 来源<select id="jdSource"><option value="auto">自动识别（两种都有时优先电脑）</option><option value="desktop">电脑网页</option><option value="mobile">手机网页</option></select></label>'+
    '<div class="btns"><a href="'+urls.jd+'" target="_blank" rel="noreferrer">电脑订单页 ↗</a><a href="https://trade.m.jd.com/order/orderlist_jdm.shtml" target="_blank" rel="noreferrer">手机订单页 ↗</a></div>':
    '<a href="'+urls[key]+'" target="_blank" rel="noreferrer">打开官网 ↗</a>';
   $('#method').innerHTML=(k==='cookie'?'<p>'+keys[key]+'</p>'+cookieHelp+'<label>Cookie<textarea id="cookie" rows="3" autocomplete="off" spellcheck="false" placeholder="只粘贴本人的 Cookie 值"></textarea></label>':
    k==='sms'?'<label>丰巢绑定的手机号<input type="tel" id="phone" maxlength="11" placeholder="请输入本人手机号"></label><p>继续后由丰巢发送登录验证码。</p>':
    '<p>'+tips[key]+(k==='web'?' 网页可点击，不能输入密码。需要文本输入时请改用 Cookie。':' 二维码有效期由平台决定。')+'</p>')+
    (k==='web'&&a?.method==='web'?'<label class="check"><input id="clean" type="checkbox"> 用全新窗口登录（默认沿用独立浏览器）</label>':'')+'<button id="start" class="primary wide">'+({cookie:'验证并同步',web:'打开官网登录窗口',sms:'发送验证码',qr:'获取二维码'})[k]+'</button>';
   $('#start').onclick=e=>run(async()=>{
    if(!name.value.trim())throw Error('请填写账号名称');
    const args={site:key,id:a?.id||'',name:name.value,method:k};
    const el=e.currentTarget;el.textContent=k==='web'?'正在启动浏览器，请稍候…':'正在连接…';
    const started=Date.now();
    const progress=k==='web'?setInterval(()=>{
     el.textContent='正在打开官网 · '+Math.floor((Date.now()-started)/1000)+' 秒'
    },1000):null;
    try{
     if(k==='cookie'){
      if(!$('#cookie').value.trim())throw Error('请填写 Cookie');
      if(key==='jd')args.jd_source=$('#jdSource').value;
      const result=await api('import',{...args,text:$('#cookie').value});
      modal.close();toast('已保存，读取到 '+result.count+' 条记录。'+(result.message||''));await update();return
     }
     const gen=flowGeneration;
     const out=await api('begin',{...args,phone:$('#phone')?.value,clean:$('#clean')?.checked});
     if(!modal.open||gen!==flowGeneration){await api('close',{token:out.token});return}
     token=out.token;
     workspace(k,key,out,tips[key],a,args)
    }finally{clearInterval(progress);el.textContent='再次尝试'}
   },e.currentTarget)
  }
  for(const btn of $('#modes').children)btn.onclick=()=>use(btn.dataset.mode);
  use(modes[key].includes(a?.method)?a.method:modes[key][0])
 }
 if(draft)site.value=draft.site;
 site.onchange=select;select();
 if(draft){name.value=draft.name;$('#modes [data-mode="'+draft.method+'"]')?.click()}
}
function workspace(mode,key,out,tip,account,draft){
 const id=token,web=mode==='web';
 modal.classList.toggle('browser',web&&key!=='pdd');
 panel(sites[key]+'登录', (mode==='sms'?'<label>丰巢短信验证码<input id="sms" type="text" inputmode="numeric" autocomplete="one-time-code" maxlength="8"></label>':
  web?'<div class="line webnav"><span id="host">正在连接官网…</span><button class="link" id="zoomQr" hidden>放大扫码</button><button class="link" id="home">返回订单页</button></div>'+
  '<div id="loading" role="status">正在加载登录页，请稍候…</div><img hidden class="frame" id="frame" alt="官网授权页面"><canvas id="bigQr" width="480" height="480" hidden aria-label="京东官网扫码区域"></canvas>'+
  '<p class="fine">'+tip+' 若平台要求输入密码或验证，请关闭并使用其他登录方式。</p>':
  '<img class="qr" alt="扫码登录" src="data:image/png;base64,'+out.image+'"><p>'+tip+'</p>')+
  '<div class="line"><p role="status" id="status">'+(mode==='qr'?'等待扫码':web?'等待官网画面':'确认后请保存登录状态')+'</p><button class="soft" id="retry" hidden>重试画面</button><button class="primary" id="commit" '+(mode==='sms'?'':'disabled')+'>保存并同步</button></div>');
 const state=$('#status'),save=$('#commit');
 const frame=$('#frame'),zoom=$('#zoomQr'),big=$('#bigQr'),retry=$('#retry'),loading=$('#loading');
 let last=0,waiting=false,frameBusy=false,failures=0,box=null,enlarge=window.innerWidth<700;
 function ended(message){
  if(id!==token||!modal.open)return;
  token='';clearTimeout(poll);
  modal.classList.remove('browser');
  panel(sites[key]+'登录','<p role="alert" id="status">'+esc(message)+'</p>'+
   '<p class="fine">本次授权未保存。'+(account?'原账号和包裹记录已保留。':'')+'</p>'+
   '<button class="primary wide" id="backToLogin">返回登录设置</button>');
  $('#backToLogin').onclick=()=>add(account,draft)
 }
 function showFrame(){
  const crop=box&&enlarge;
  zoom.hidden=!box;zoom.textContent=crop?'查看完整官网':'放大扫码';
  frame.hidden=!!crop;big.hidden=!crop;loading.hidden=true;
  if(!crop)return;
  const ctx=big.getContext('2d');
  ctx.imageSmoothingEnabled=false;ctx.fillStyle='white';ctx.fillRect(0,0,480,480);
  ctx.drawImage(frame,...box,24,24,432,432)
 }
 function pending(slow){
  failures++;
  retry.hidden=failures<2;save.disabled=true;
  frame.hidden=big.hidden=zoom.hidden=loading.hidden=true;
  loading.textContent=failures>=6?'官网画面暂时不可用，请重试画面或返回订单页。':slow?'官网响应较慢，正在重新获取画面…':'正在等待官网显示登录内容…';
  loading.hidden=false;
  state.textContent=failures>=6?'已暂停自动重试':'正在自动重试 · '+failures+'/6';
  if(failures<6)poll=setTimeout(tick,Math.min(4000,1000*failures))
 }
 async function tick(extra={}){
  if(!id||token!==id||waiting)return;
  if(frameBusy){if(extra.x!==undefined||extra.home)setTimeout(()=>tick(extra),180);return}
  frameBusy=true;clearTimeout(poll);
  try{
   if(web){
    const ctrl=new AbortController(),deadline=setTimeout(()=>ctrl.abort(),extra.home?57000:24000);
    let r;
    try{r=await api('frame',{token:id,...extra},ctrl.signal)}finally{clearTimeout(deadline)}
    if(id!==token||waiting)return;
    if(r.url)$('#host').textContent=r.url;
    if(r.stage==='authorized'){
     frame.hidden=big.hidden=zoom.hidden=retry.hidden=true;loading.hidden=false;
     loading.textContent='已收到京东登录授权。请点击「保存并同步」核对国内订单。';
     state.textContent='无需再次扫码';save.disabled=false;
     return
    }
    if(r.pending){pending(r.slow);if(r.redirect)loading.textContent='正在确认京东国内站授权…';return}
    frame.src='data:image/jpeg;base64,'+r.image;
    await frame.decode();
    if(id!==token||waiting)return;
    box=r.box;failures=0;retry.hidden=true;save.disabled=false;
    showFrame();
    state.textContent=r.scanned?'已扫码，请在京东 App 确认登录。已确认请稍候。':box?'请用京东 App 扫码并在手机上确认':'完成官网授权后，请保存并同步。';
   }else{
    const r=await api('check',{token:id});
    if(id!==token)return;
    if(r.status==='CONFIRMED'){state.textContent='已确认，请保存';save.disabled=false;return}
    if(['CANCELED','CANCELLED','EXPIRED','LOCAL_TIMEOUT'].includes(r.status)){state.textContent='二维码已失效，请关闭后重试。';return}
    state.textContent=r.status==='SCANED'||r.status==='SCANNED'?'请在手机确认':'等待扫码'
   }
   if(id===token&&!waiting)poll=setTimeout(tick,web?1250:3000)
  }catch(e){
   if(token!==id||waiting)return;
   if(e.ended)return ended(e.message);
   if(web&&(!e.status||e.status>=500)){pending(true);return}
   if(web){retry.hidden=false;frame.hidden=big.hidden=zoom.hidden=loading.hidden=true;save.disabled=true}
   state.textContent=e.message
  }
  finally{frameBusy=false}
 }
 if(web){
  zoom.onclick=()=>{enlarge=!enlarge;showFrame()};
  retry.onclick=()=>{failures=0;retry.hidden=true;state.textContent='重新获取中…';tick()};
  $('#home').onclick=()=>{failures=0;tick({home:true})};
  $('#frame').onclick=e=>{const b=e.target.getBoundingClientRect();tick({x:Math.floor((e.clientX-b.left)*out.width/b.width),y:Math.floor((e.clientY-b.top)*out.height/b.height)})};
  $('#frame').onwheel=e=>{if(Date.now()-last>450){last=Date.now();tick({wheel:e.deltaY})}};
 }
 if(mode!=='sms')tick();
 save.onclick=()=>run(async()=>{
  waiting=true;clearTimeout(poll);state.textContent='正在核对账号和订单…';
  const start=Date.now(),progress=setInterval(()=>{state.textContent='正在核对订单 · '+Math.floor((Date.now()-start)/1000)+' 秒，请勿重复扫码'},1000);
  try{
   const result=await api('save',{token:id,code:$('#sms')?.value});
   if(id===token){token='';modal.close();toast('账号已保存，读取到 '+result.count+' 条记录。'+(result.message||''))}
   await update()
  }catch(e){
   if(e.ended)return ended(e.message);
   state.textContent=e.message;throw e
  }
  finally{clearInterval(progress);waiting=false;if(web&&id===token&&modal.open)poll=setTimeout(tick,1500)}
 },save)
}
$('#shortcuts').onclick=e=>run(async()=>{
 const info=await api('pickup_status');
 if(page==='accounts'&&!$('#main').hidden)pickupPanel(info)
},e.currentTarget);
function pickupPanel(info){
 const until=info.expires?new Date(info.expires*1000).toLocaleString('zh-CN')+' 到期':'直到手动撤销';
 const status=info.active?'已授权 · '+until:info.created?'已过期，请重新生成':'尚未授权';
 panel('快捷指令 · 取件提醒','<div id="feed"><p>只读已启用账号中未隐藏的待取件码和匿名编号。锁定网页或重启服务后仍有效，无需接入 HA。</p>'+
  '<p class="soft">'+esc(status)+'</p>'+
  '<label>GET 地址<textarea rows="2" id="feedUrl" readonly spellcheck="false"></textarea></label>'+
  '<button class="link" id="copyUrl">复制地址</button>'+
  (info.key?'<label>Authorization 请求头的值（仅显示一次）<textarea rows="2" id="feedKey" autocomplete="off" readonly spellcheck="false"></textarea></label>'+
    '<button class="primary" id="copyFeed">复制请求头的值</button>':
    '<label>新令牌有效期<select id="feedDays"><option value="365">1 年（365 天）</option><option value="30">30 天</option><option value="custom">自定义天数</option><option value="0">直到手动撤销</option></select></label>'+
    '<label id="feedCustom" hidden>天数（1 至 365）<input type="number" id="feedCount" min="1" max="365" step="1" required inputmode="numeric"></label>')+
  '<p class="fine">持有令牌的人能读取取件码。仅限可信内网，请勿分享令牌或把它放进网址。重新生成后旧令牌立即失效。</p>'+
  '<div class="bridge-buttons">'+(!info.key?'<button id="feedCreate" class="primary">'+(info.active?'重新生成':'生成取件令牌')+'</button>':'')+
  (info.active?'<button id="feedRevoke" class="danger">撤销授权</button>':'')+
  '<a href="https://github.com/bilezhou/guotrace-docker/blob/main/shortcuts.md" target="_blank" rel="noopener noreferrer">设置教程 ↗</a></div></div>');
 const address=$('#feedUrl');
 address.value=location.origin+'/api/v1/pickups';
 async function copy(field){
  field.focus();field.select();
  try{await navigator.clipboard.writeText(field.value);toast('已复制')}
  catch{toast('请手动复制选中的内容。')}
 }
 $('#copyUrl').onclick=()=>copy(address);
 const box=$('#feed');
 async function change(action,days){
  if(info.active&&!confirm('当前快捷指令的取件令牌将立即失效，确定继续吗？'))return;
  const result=await api(action,{days});
  if(modal.open&&box.isConnected)pickupPanel(result)
 }
 if(info.active)$('#feedRevoke').onclick=e=>run(()=>change('pickup_revoke'),e.currentTarget);
 if(info.key){
  const field=$('#feedKey');field.value='Bearer '+info.key;
  $('#copyFeed').onclick=()=>copy(field)
 }else{
  const days=$('#feedDays'),count=$('#feedCount');
  days.onchange=()=>{$('#feedCustom').hidden=days.value!=='custom'};
  $('#feedCreate').onclick=e=>run(async()=>{
   const custom=days.value==='custom';
   if(custom&&!count.reportValidity())return;
   await change('pickup_create',custom?count.valueAsNumber:Number(days.value))
  },e.currentTarget)
 }
}
$('#ha').onclick=e=>run(async()=>{
 const info=await api('ha_status');
 if(page==='accounts'&&!$('#main').hidden)bridgePanel(info)
},e.currentTarget);
function bridgePanel(info){
 const days=[[0,'仅未完成'],[3,'近 3 天'],[7,'近 7 天'],[14,'近 14 天'],[30,'近 30 天'],[-1,'全部时间']];
 const history=days.find(([d])=>d===(info.completed_days??14))?.[1]||'近 14 天';
 panel('接入 Home Assistant',
  '<p>① <a href="/ha-bridge.zip" download>下载裹迹 Docker 连接器 '+esc(data.updates?.current)+'</a>，把压缩包里的 custom_components/guotrace_bridge 放到 HA 配置目录的 custom_components 下，重启 HA。</p>'+
  '<p>已有连接器只需备份并覆盖原目录，无需重新生成令牌。开启「版本更新 → 每天自动检查一次」后，HA 的「连接器更新」实体也能提示新版本。</p>'+
  '<p>② 在 HA「设置 → 设备与服务 → 添加集成」搜索「裹迹 Docker」，输入下方地址和只读令牌。每分钟读取 NAS 已同步的结果。</p>'+
  '<p>③ 重启后刷新 HA，在侧边栏点「裹迹 Docker」查看地图。打开「设置 → 自动化与场景 → 蓝图」，选择新增待取件或包裹动态提醒。查看地图和使用动态提醒需要明细授权。</p>'+
  (info.local_address?'<p id="haLocalHint" class="fine">网页使用自定义域名，HA 仍请填写内网直连地址。网页证书续期后，原只读令牌仍可用。'+
    (info.local_address.startsWith('https://127.')?' 当前只绑定本机，跨设备接入请先设置局域网 IP。':'')+'</p>':'')+
  '<label>Docker 地址<input id="haAddress" readonly></label>'+
  (info.active?'<p>已有令牌 · '+(info.full_tracking?'含明细和完整运单号':info.details?'含明细，运单脱敏':'仅状态和数量')+' · '+history+' · '+date(info.created)+' 创建</p>':'<p>暂未授权。令牌可读取所有账号的名称、同步状态和包裹数量，隐藏的包裹除外。</p>')+
  (info.key?'<label>只读令牌（仅显示一次）<textarea id="haKey" rows="3" readonly spellcheck="false"></textarea></label><p class="fine">请直接复制到自己的 HA，关闭后无法再次查看。</p>':'')+
  '<label class="check"><input id="haDetails" type="checkbox" '+(info.details?'checked':'')+'> 包含商品名、图片、城市路线、脱敏运单、驿站及取件码</label>'+
  '<label class="check"><input id="haTracking" type="checkbox" '+(info.full_tracking?'checked':'')+'> 额外允许完整运单号</label>'+
  '<p class="fine">开启后，有权读取 HA 实体或只读接口的人可看到所有账号的完整单号，卡片隐藏也不例外。共用屏幕建议保持关闭。</p>'+
  '<label>HA 已完成包裹范围<select id="haHistory">'+days.map(([d,t])=>'<option value="'+d+'" '+(t===history?'selected':'')+'>'+t+'</option>').join('')+'</select></label>'+
  '<p class="fine">仅影响 HA，不改变网页筛选。全部时间限已同步的记录。未完成件不受限。更改选项后需重新生成令牌，再到 HA 重新配置，旧令牌立即失效。</p>'+
  '<div class="bridge-buttons">'+(info.key?'<button id="haCopy" class="primary">复制令牌</button>':'')+
  '<button id="haCreate" '+(!info.key?'class="primary"':'')+'>'+(info.active?'重新生成':'生成只读令牌')+'</button>'+
  (info.active?'<button class="danger" id="haRevoke">撤销</button>':'')+'</div>');
 $('#haAddress').value=info.local_address||location.origin;
 const details=$('#haDetails'),tracking=$('#haTracking');
 function syncScope(){
  tracking.disabled=!details.checked;
  if(!details.checked)tracking.checked=false
 }
 details.onchange=syncScope;syncScope();
 if(info.key){
  const key=$('#haKey');key.value=info.key;
  $('#haCopy').onclick=async()=>{
   key.focus();key.select();
   try{await navigator.clipboard.writeText(key.value);toast('已复制只读令牌')}
   catch{toast('令牌已选中，请手动复制')}
  }
 }
 const active=$('#haCreate');
 async function change(path){
  if(info.active&&!confirm('旧令牌将立即失效，确定继续吗？'))return;
  const result=await api(path,{details:details.checked,full_tracking:details.checked&&tracking.checked,completed_days:Number($('#haHistory').value)});
  if(modal.open&&active.isConnected)bridgePanel(result)
 }
 active.onclick=()=>run(()=>change('ha_create'),active);
 if(info.active)$('#haRevoke').onclick=e=>run(()=>change('ha_revoke'),e.currentTarget)
}
update().catch(()=>lock());
setInterval(()=>{if(!$('#main').hidden&&!modal.open&&!document.hidden)update(true).catch(()=>{})},6000);

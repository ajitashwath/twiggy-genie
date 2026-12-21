const $=s=>document.querySelector(s)
const paths={pin:'M20 10c0 6-8 12-8 12S4 16 4 10a8 8 0 1 1 16 0 M15 10a3 3 0 1 1-6 0 3 3 0 1 1 6 0',clock:'M22 12a10 10 0 1 1-20 0 10 10 0 1 1 20 0 M12 6v6l4 2',user:'M16 8a4 4 0 1 1-8 0 4 4 0 1 1 8 0 M4 21a8 7 0 0 1 16 0',plus:'M5 12h14M12 5v14',bag:'M4 7h16l1 14H3Z M8 10V6a4 4 0 0 1 8 0v4',mic:'M9 5a3 3 0 0 1 6 0v6a3 3 0 0 1-6 0Z M5 10v1a7 7 0 0 0 14 0v-1M12 18v4',arrow:'M12 20V4m-7 7 7-7 7 7',shield:'M12 2 3 6v5q0 8 9 11 9-3 9-11V6Z M8 12l3 3 5-6',leaf:'M4 20 15 9M6 18Q-3 5 21 3Q22 24 6 18',edit:'M3 7h5m4 0h9M3 17h10m4 0h4M8 4v6h4V4ZM13 14v6h4v-6Z'}
const icon=k=>'<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="'+paths[k]+'"/></svg>'
document.querySelectorAll('[data-icon]').forEach(i=>i.innerHTML=icon(i.dataset.icon))
let token=localStorage.token,p,busy=false,voice=false,lastOrders={},cartData
const feed=$('#feed'),modal=$('#modal'),dialog=$('dialog'),welcome=$('#welcome'),msg=$('#message')
function node(parent,cls,txt='',tag='div'){
 const el=document.createElement(tag);el.className=cls;el.textContent=txt;parent.append(el);return el
}
function button(parent,text,fn,cls=''){
 const el=node(parent,cls,text,'button');el.onclick=fn;return el
}
async function api(url,data,method,stream=false){
 const r=await fetch('/api/'+url,{method:method||(data?'POST':'GET'),headers:{'Content-Type':'application/json',Authorization:'Bearer '+token},body:data?JSON.stringify(data):undefined})
 if(!r.ok){
  if(r.status===401&&token&&!url.startsWith('login')){localStorage.clear();location.reload()}
  const err=(await r.json()).detail
  throw Error(typeof err==='string'?err:err?.[0]?.msg||'Please check your details')
 }
 return stream?r:r.json()
}
async function read(r,fn){
 let pending=''
 for await(const chunk of r.body.pipeThrough(new TextDecoderStream())){
  const lines=(pending+chunk).split('\n');pending=lines.pop()
  for(const line of lines)if(line&&line[0]!==':')fn(JSON.parse(line.replace(/^data: /,'')))
 }
}
function post(cls,txt){
 welcome.hidden=true
 const e=node(feed,cls,txt)
 feed.scrollTop=feed.scrollHeight
 return e
}
async function cart(){
 const c=cartData=await api('cart'),box=$('#cart')
 $('#count').textContent=$('#mobileCount').textContent=c.items.reduce((n,i)=>n+i.quantity,0)
 box.replaceChildren()
 if(!c.items.length){
  box.innerHTML='<div id="empty"><svg><use href="/art.svg#bag"/></svg><b>Your cart is empty</b><p>Tell Genie what you’re craving to add your first dish.</p></div>'
  return
 }
 node(box,'',c.restaurant,'b')
 for(const i of c.items){
  const line=node(box,'line')
  node(line,'',i.name,'b')
  node(line,'',i.veg_type+' · Spice '+i.spice_level+'/5 · '+(i.allergens.join(', ')||'No listed allergens'),'small')
  const row=node(line,'row'),qty=node(row,'qty')
  const change=async n=>{
   if(busy)return
   try{await api('tools/add_to_cart',{dish_id:i.id,mode:'set',quantity:i.quantity+n});await cart();if(cartData.items.length)ask('Preview');else post('notice','Cart cleared.')}catch(e){post('notice',e.message)}
  }
  button(qty,'−',()=>change(-1));node(qty,'',i.quantity);button(qty,'+',()=>change(1))
  node(row,'','₹'+i.price*i.quantity,'b')
 }
 node(box,'',c.address+', '+c.city+' · '+c.eta_minutes+' min','small')
 const row=node(box,'row')
 node(row,'','Total','b');node(row,'','₹'+c.total,'b')
 if(c.over_budget||c.requires_second_confirmation)node(box,'notice','Two approvals needed for this total.')
 button(box,'Review order',()=>ask('Preview'),'primary')
 button(box,'Invite friends',shareCart,'share')
 button(box,'Clear cart',()=>ask('Clear cart'))
}
async function ask(text){
 if(!text.trim()||busy)return
 busy=true;$('#send').disabled=true;msg.value='';$('aside').classList.remove('open')
 document.querySelectorAll('.actions,.choice').forEach(x=>x.remove())
 post('bubble mine',text)
 let reply,preview=false,alternative=false
 try{
  await read(await api('chat',{message:text,local_only:!$('#gemini').checked},'POST',true),({event,data})=>{
   if(event==='interpreter'&&$('#gemini').checked)post('trace',data.source==='gemini'?'Gemini · request interpreted':'Local rules · '+data.reason.replaceAll('_',' '))
   if(event==='tool'){
    const trace=post('trace','↳  '+data.name.replaceAll('_',' '))
    const detail=node(trace,'',JSON.stringify(data.args,null,2),'small');detail.hidden=true
    trace.onclick=()=>detail.hidden=!detail.hidden
   }
   if(event==='preview')preview=true
   if(event==='alternative')alternative=true
   if(event==='options')data.forEach((d,i)=>button(feed,(i+1)+'. '+d.quantity+' × '+d.name+' · ₹'+d.price*d.quantity+' · '+d.eta_minutes+' min · '+d.restaurant,()=>ask('Option '+(i+1)),'choice'))
   if(event==='text'){reply??=post('bubble','');reply.textContent+=data}
   feed.scrollTop=feed.scrollHeight
  })
  if(alternative||preview||reply?.textContent.includes('yes again')){
   const a=post('actions','')
   button(a,alternative?'Add alternative for review':preview?'Yes, continue':'Yes, approve total',()=>ask('Yes'),'primary')
   button(a,'No thanks',()=>ask('No'))
  }
  if(voice&&reply&&window.speechSynthesis){const speech=new SpeechSynthesisUtterance(reply.textContent);speech.lang='en-IN';speechSynthesis.speak(speech)}
  await cart()
 }catch(e){post('notice',e.message)}
 finally{busy=false;voice=false;$('#send').disabled=false;feed.scrollTop=feed.scrollHeight}
}
function show(title){
 modal.replaceChildren();node(modal,'',title,'h2')
 if(!dialog.open)dialog.showModal()
}
function shareCart(){
 show('Group order')
 node(modal,'','Friends with the link can add dishes from this restaurant for 30 minutes, up to your budget. Only you can review and place the order.','p')
 node(modal,'','Creating a new link replaces the previous one.','small')
 const result=node(modal,'')
 button(modal,'Create invitation link',async()=>{
   try{
    const {invite}=await api('group/create',{})
    result.replaceChildren()
    const link=node(result,'','','input')
    link.readOnly=true;link.value=location.origin+'/#join='+invite
    link.setAttribute('aria-label','Group invitation link')
    const copy=button(result,'Copy link',async()=>{
     try{await navigator.clipboard.writeText(link.value);copy.textContent='Copied'}
     catch{link.focus();link.select();copy.textContent='Select and copy the link'}
    },'share')
   }catch(e){result.textContent=e.message}
 },'primary')
 button(modal,'Stop sharing',async()=>{
   try{await api('group/close',{});result.textContent='All invitations to this cart have ended.'}
   catch(e){result.textContent=e.message}
 })
}
async function joinCart(invite){
 show('Join a group order')
 try{
  const data=await api('group/menu',{invite})
  node(modal,'',data.restaurant+' · '+data.city,'b')
  node(modal,'','The host reviews and places the order. Menu choices follow both profiles and the remaining budget.','p')
  button(modal,'Check my preferences · '+p.diet+' · '+(p.allergens.join(', ')||'No exclusions'),profile,'share')
  if(!data.dishes.length)node(modal,'notice','No dishes fit the current group order.')
  const status=node(modal,'')
  for(const d of data.dishes){
   const line=node(modal,'line')
   const row=node(line,'row')
   node(row,'',d.name+' · ₹'+d.price,'b')
   const add=button(row,'Add',async()=>{
    add.disabled=true
    try{
     await api('group/add',{invite,dish_id:d.id,quantity:1})
     add.textContent='Added';status.textContent=d.name+' added to the group cart.'
    }catch(e){add.textContent='Unavailable';status.textContent=e.message;modal.scrollIntoView()}
   },'primary')
   node(line,'',d.veg_type+' · '+(d.allergens.join(', ')||'No listed allergens'),'small')
  }
 }catch(e){node(modal,'error',e.message)}
}
function auth(signup){
 show(signup?'Create an account':'Log in')
 const f=node(modal,'','','form')
 f.innerHTML='<label>Email<input type="email" required name="email"></label><label>Password<input type="password" minlength="8" required name="password" placeholder="At least 8 characters"></label><button class="primary">Continue</button>'
 const err=node(modal,'error')
 f.onsubmit=async e=>{
  e.preventDefault()
  try{
   const data=Object.fromEntries(new FormData(f))
   if(signup)data.profile=p
   const result=await api(signup?'signup':'login',data)
   localStorage.token=result.token;localStorage.email=data.email;location.reload()
  }catch(e){err.textContent=e.message}
 }
 button(modal,signup?'Log in instead':'Create an account',()=>auth(!signup))
}
function profile(){
 show('Your preferences')
 const f=node(modal,'','','form')
 f.innerHTML='<label>Delivery city<select name="city">'+['Bengaluru','Mumbai','Delhi','Pune','Chennai','Hyderabad'].map(c=>'<option>'+c+'</option>').join('')+'</select></label><label>Address<input required name="address" maxlength="200"></label><div class="row"><label class="half">Latitude<input type="number" step="any" name="lat"></label><label class="half">Longitude<input type="number" step="any" name="lng"></label></div><small>Leave both blank to estimate travel from the city centre.</small><div class="row"><label class="half">Diet<select name="diet"><option value="veg">Vegetarian</option><option value="jain">Jain</option><option value="nonveg">Non-veg</option><option value="eggetarian">Eggetarian</option></select></label><label class="half">Budget (₹)<input type="number" min="1" required name="budget"></label></div><label>Allergens, comma separated<input name="allergens" placeholder="e.g. peanut, dairy"><small>Peanut, tree nut, egg, shellfish, dairy, soy, gluten</small></label><small>Saving preferences clears the current cart.</small><button class="primary">Save preferences</button>'
 for(const [k,v] of Object.entries(p))f.elements[k].value=v??''
 const err=node(modal,'error')
 f.onsubmit=async e=>{
  e.preventDefault()
  try{
   const d=Object.fromEntries(new FormData(f))
   d.allergens=d.allergens.split(',').map(x=>x.trim()).filter(Boolean)
   d.lat=d.lat||null;d.lng=d.lng||null
   await api('profile',d,'PUT');location.reload()
  }catch(e){err.textContent=e.message}
 }
 if(localStorage.email)button(modal,'Log out · '+localStorage.email,async()=>{await api('logout',{});localStorage.clear();location.reload()})
 else button(modal,'Log in or sign up',()=>auth(false))
}
async function history(){
 show('Your orders')
 const orders=await api('orders')
 if(!orders.length)node(modal,'','No orders yet.','p')
 for(const o of orders){
  node(modal,'',o.restaurant+' · ₹'+o.total,'b')
  node(modal,'',o.items.map(i=>i.quantity+' × '+i.name).join(', '),'p')
  node(modal,'notice',o.status.replaceAll('_',' '))
  if(['PLACED','ACCEPTED'].includes(o.status))button(modal,'Cancel this order',async()=>{
   try{await api('tools/cancel_order',{order_id:o.order_id});history()}catch(e){node(modal,'error',e.message)}
  })
 }
 if(orders.length)button(modal,'Reorder my usual',()=>{dialog.close();ask('My usual')},'primary')
}
async function listen(){
 while(true){
  try{
   await read(await api('events',null,'GET',true),({orders,cart:updated})=>{
    if(JSON.stringify(updated)!==JSON.stringify(cartData)){
     if(!busy&&cartData&&updated.total>cartData.total){
      document.querySelectorAll('.actions,.choice').forEach(x=>x.remove())
      post('notice','Cart updated. Review the new total before ordering.')
     }
     cart()
    }
    for(const o of orders){
     if(lastOrders[o.order_id]&&lastOrders[o.order_id]!==o.status)post('notice',o.restaurant+' · '+o.status.replaceAll('_',' '))
     lastOrders[o.order_id]=o.status
    }
   })
  }catch{await new Promise(r=>setTimeout(r,3000))}
 }
}
async function init(){
 if(!token)token=localStorage.token=(await api('eval/token',{city:'Bengaluru',diet:'veg',budget:500,allergens:[]})).token
 p=await api('profile')
 const mode=await api('chat/config')
 $('#aiMode').hidden=!mode.gemini_configured
 $('#gemini').checked=mode.gemini_configured&&localStorage.gemini!=='off'
 $('#gemini').onchange=()=>{localStorage.gemini=$('#gemini').checked?'on':'off'}
 $('#city').textContent=p.city
 $('#accountName').textContent=localStorage.email?'Profile':'Guest'
 for(const [k,label] of [['leaf',{veg:'Vegetarian',jain:'Jain',eggetarian:'Eggetarian',nonveg:'Non-veg'}[p.diet]],['','₹'+p.budget+' budget'],...(p.allergens.length?[['shield','Avoid '+p.allergens.join(', ')]]:[]),['edit','Preferences']]){
  const btn=button($('#prefs'),label,profile)
  if(k)btn.insertAdjacentHTML('afterbegin',icon(k))
 }
 $('#profileBtn').onclick=$('#locationBtn').onclick=profile
 $('#historyBtn').onclick=history
 $('#close').onclick=()=>dialog.close()
 $('#mobileCart').onclick=()=>{$('aside').classList.add('open');cart()}
 $('#closeCart').onclick=()=>$('aside').classList.remove('open')
 $('#newChat').onclick=async()=>{if(busy)return;await api('chat',{message:'No'}).then(r=>r.text());feed.replaceChildren(welcome);welcome.hidden=false;msg.focus()}
 $('#composer').onsubmit=e=>{e.preventDefault();ask(msg.value)}
 document.querySelectorAll('[data-prompt]').forEach(b=>b.onclick=()=>ask(b.dataset.prompt))
 $('#mic').onclick=()=>{
  const Speech=window.SpeechRecognition||window.webkitSpeechRecognition
  if(!Speech)return post('notice','Speech recognition is unavailable in this browser.')
  const s=new Speech();s.lang='en-IN'
  s.onstart=()=>msg.placeholder='Listening…'
  s.onend=()=>msg.placeholder='Tell Genie what you’d like to eat…'
  s.onresult=e=>{voice=true;ask(e.results[0][0].transcript)}
  s.onerror=()=>post('notice','Couldn’t hear you. Check microphone access or type your request.')
  s.start()
 }
 await cart();listen()
 const openInvitation=()=>{
  const invite=new URLSearchParams(location.hash.slice(1)).get('join')
  if(invite)joinCart(invite)
 }
 window.addEventListener('hashchange',openInvitation)
 dialog.addEventListener('close',()=>{if(location.hash.startsWith('#join='))window.history.replaceState(null,'',location.pathname)})
 openInvitation()
}
init().catch(e=>post('notice',e.message))

const state={me:null,dataScope:'owned',project:null,projects:[],targets:[],tasks:[],selected:new Set(),targetInstructions:new Map(),expandedTasks:new Set(),statusPolling:false,reviewTask:null,reviewTarget:null,currentReview:null,viewNode:null,reviewArtifact:null,conversationId:null,preparedReviewTask:null,preparedReviewContext:null,conversationReady:false,conversationPreparing:null,conversationPreparingTask:null,history:null,memberProject:null,activityCursors:new Map(),activityEvents:new Map(),activityCommunicationIds:new Map(),reviewAcknowledgedActivity:new Map(),activitySource:null,activityStreamKey:null,activityReconnectTimer:null,activityConnected:false,taskStatusSource:null,taskStatusStreamId:null,taskStatusRevision:null,reviewRefreshPromise:null,reviewRefitSubmitting:new Set(),newResultTargets:new Set(),globalStatusSource:null,globalStatusRevision:null,globalStatusReconnectTimer:null};
const $=s=>document.querySelector(s);const $$=s=>[...document.querySelectorAll(s)];
async function api(url,options={}){const res=await fetch(url,options);if(res.status===401){location.href='/login';throw new Error('请先登录')}const data=await res.json().catch(()=>({detail:'请求失败'}));if(!res.ok)throw new Error(typeof data.detail==='string'?data.detail:JSON.stringify(data.detail));return data}
function toast(text){const el=$('#toast');el.textContent=text;el.classList.add('show');setTimeout(()=>el.classList.remove('show'),2200)}
const imageDialog=$('#image-dialog');
const imageStage=imageDialog.querySelector('.image-dialog-stage');
const dialogImage=$('#image-dialog-content');
const imageZoomIn=$('#image-zoom-in');
const imageZoomOut=$('#image-zoom-out');
const imageZoomFit=$('#image-zoom-fit');
const imageZoomLevel=$('#image-zoom-level');
const maxImageZoom=8;
const imageView={zoom:1,width:0,height:0,x:0,y:0,drag:null};

function positionImage(){
  const stageWidth=imageStage.clientWidth;
  const stageHeight=imageStage.clientHeight;
  const width=imageView.width*imageView.zoom;
  const height=imageView.height*imageView.zoom;
  imageView.x=width<=stageWidth?(stageWidth-width)/2:Math.max(stageWidth-width,Math.min(0,imageView.x));
  imageView.y=height<=stageHeight?(stageHeight-height)/2:Math.max(stageHeight-height,Math.min(0,imageView.y));
  dialogImage.style.transform=`translate3d(${imageView.x}px,${imageView.y}px,0) scale(${imageView.zoom})`;
  imageStage.classList.toggle('can-pan',width>stageWidth||height>stageHeight);
  imageZoomLevel.value=`${Math.round(imageView.zoom*100)}%`;
  imageZoomOut.disabled=imageView.zoom===1;
  imageZoomIn.disabled=!imageView.width||imageView.zoom===maxImageZoom;
  imageZoomFit.disabled=!imageView.width||imageView.zoom===1;
}

function fitDialogImage(){
  if(!imageDialog.open||!dialogImage.naturalWidth)return;
  const scale=Math.min(1,Math.max(1,imageStage.clientWidth-32)/dialogImage.naturalWidth,
    Math.max(1,imageStage.clientHeight-32)/dialogImage.naturalHeight);
  imageView.width=dialogImage.naturalWidth*scale;
  imageView.height=dialogImage.naturalHeight*scale;
  dialogImage.style.width=`${imageView.width}px`;
  dialogImage.style.height=`${imageView.height}px`;
  positionImage();
}

function zoomDialogImage(value,x=imageStage.clientWidth/2,y=imageStage.clientHeight/2){
  if(!imageView.width)return;
  const next=Math.max(1,Math.min(maxImageZoom,value));
  const ratio=next/imageView.zoom;
  imageView.x=x-(x-imageView.x)*ratio;
  imageView.y=y-(y-imageView.y)*ratio;
  imageView.zoom=next;
  positionImage();
}

function endImageDrag(){
  const drag=imageView.drag;
  imageView.drag=null;
  imageStage.classList.remove('is-dragging');
  if(drag&&imageStage.hasPointerCapture(drag.id))imageStage.releasePointerCapture(drag.id);
}

let modalLoad=0;
function openImageModal(url,title='拟合结果大图',preview=''){
  if(!url)return;
  endImageDrag();
  Object.assign(imageView,{zoom:1,width:0,height:0,x:0,y:0});
  dialogImage.style.width='0px';
  dialogImage.style.height='0px';
  $('#image-dialog-title').textContent=title;
  dialogImage.alt=title;
  const load=++modalLoad;
  dialogImage.src=preview||url;
  if(preview&&preview!==url){
    const original=new Image();
    original.fetchPriority='high';
    $('#image-dialog-title').textContent=title+' · 正在加载原图…';
    original.onload=()=>{
      if(load!==modalLoad||!imageDialog.open)return;
      dialogImage.src=url;
      $('#image-dialog-title').textContent=title;
    };
    original.onerror=()=>{
      if(load===modalLoad)$('#image-dialog-title').textContent=title+' · 原图加载失败，当前为预览';
    };
    original.src=url;
  }
  imageDialog.showModal();
  positionImage();
  if(dialogImage.complete)fitDialogImage();
}

dialogImage.addEventListener('load',fitDialogImage);
new ResizeObserver(fitDialogImage).observe(imageStage);
imageDialog.addEventListener('close',endImageDrag);
imageZoomIn.addEventListener('click',()=>zoomDialogImage(imageView.zoom*1.25));
imageZoomOut.addEventListener('click',()=>zoomDialogImage(imageView.zoom/1.25));
imageZoomFit.addEventListener('click',()=>zoomDialogImage(1));
imageStage.addEventListener('wheel',event=>{
  if(!imageView.width)return;
  event.preventDefault();
  const bounds=imageStage.getBoundingClientRect();
  const unit=event.deltaMode===1?16:event.deltaMode===2?bounds.height:1;
  zoomDialogImage(imageView.zoom*Math.exp(-event.deltaY*unit*0.002),event.clientX-bounds.left,event.clientY-bounds.top);
},{passive:false});
imageStage.addEventListener('pointerdown',event=>{
  if(event.button!==0||imageView.drag||!imageStage.classList.contains('can-pan'))return;
  imageView.drag={id:event.pointerId,x:event.clientX-imageView.x,y:event.clientY-imageView.y};
  imageStage.setPointerCapture(event.pointerId);
  imageStage.classList.add('is-dragging');
});
imageStage.addEventListener('pointermove',event=>{
  const drag=imageView.drag;
  if(drag?.id!==event.pointerId)return;
  imageView.x=event.clientX-drag.x;
  imageView.y=event.clientY-drag.y;
  positionImage();
});
for(const name of ['pointerup','pointercancel','lostpointercapture']){
  imageStage.addEventListener(name,event=>{if(imageView.drag?.id===event.pointerId)endImageDrag()});
}
imageStage.addEventListener('keydown',event=>{
  const movement={ArrowLeft:[48,0],ArrowRight:[-48,0],ArrowUp:[0,48],ArrowDown:[0,-48]}[event.key];
  if(!movement)return;
  event.preventDefault();
  imageView.x+=movement[0];
  imageView.y+=movement[1];
  positionImage();
});
function bindZoomButtons(container=document){container.querySelectorAll('[data-zoom-url]').forEach(button=>button.onclick=event=>{event.stopPropagation();openImageModal(button.dataset.zoomUrl,button.dataset.zoomTitle||'拟合结果大图')})}
function esc(value){return String(value??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#039;'}[c]))}
function formatMetric(value){if(value===null||value===undefined||value==='')return '—';const number=Number(value);return Number.isFinite(number)?number.toFixed(3):'—'}
function formatTime(value){if(!value)return '—';const date=new Date(value);return Number.isNaN(date.getTime())?String(value).replace('T',' ').slice(0,16):new Intl.DateTimeFormat('zh-CN',{timeZone:'Asia/Shanghai',year:'numeric',month:'2-digit',day:'2-digit',hour:'2-digit',minute:'2-digit',hour12:false}).format(date).replaceAll('/','-')}
function targetKey(target){return `${target.project_id}::${target.galaxy_id}`}
function selectedTargets(){return state.targets.filter(target=>state.selected.has(targetKey(target)))}
function statusTag(value){const labels={Finalizing:'运行中',Running:'运行中',Pending:'运行中',CancelRequested:'运行中',Cancelled:'已停止',PartialCancelled:'部分停止',Completed:'成功',Success:'成功',Failed:'失败',PartialFailed:'部分失败',Unreviewed:'未审核'};const cls=String(value||'pending').toLowerCase();return `<span class="tag ${cls}">${esc(labels[value]||value||'—')}</span>`}
function isActiveFitStatus(value){return ['Pending','Running','Finalizing','CancelRequested'].includes(value)}
function setView(name){if(name!=='review')closeReviewStreams();$$('.view').forEach(v=>v.classList.toggle('active',v.id===`view-${name}`));$$('.topbar nav button').forEach(b=>b.classList.toggle('active',b.dataset.view===(name==='review'?'tasks':name)));location.hash=name;
  if(name==='data'&&!state.dataStarted){
    state.dataStarted=true;
    Promise.all([loadProjectOptions(),loadTargets()]).catch(error=>{state.dataStarted=false;toast(error.message)});
  }
  if(name==='tasks')loadTasks();if(name==='review'){requestAnimationFrame(normalizeReviewLayout);loadReviewTasks()}}
$$('[data-view]').forEach(b=>b.onclick=()=>setView(b.dataset.view));$$('[data-view-jump]').forEach(b=>b.onclick=()=>setView(b.dataset.viewJump));

const REVIEW_LAYOUT_DEFAULTS={left:270,right:430};
function reviewLayoutStorageKey(){return `galaxy-platform:review-layout:${state.me?.user_id||state.me?.username||'default'}`}
function readReviewLayout(){try{return {...REVIEW_LAYOUT_DEFAULTS,...JSON.parse(localStorage.getItem(reviewLayoutStorageKey())||'{}')}}catch(_err){return {...REVIEW_LAYOUT_DEFAULTS}}}
function writeReviewLayout(value){try{localStorage.setItem(reviewLayoutStorageKey(),JSON.stringify(value))}catch(_err){/* Browser storage may be disabled. */}}
function reviewLayoutLimits(layout,widths=readReviewLayout()){
  const total=layout.getBoundingClientRect().width;const handles=32;const centerMin=520;
  const left=Math.max(210,Math.min(420,Number(widths.left)||REVIEW_LAYOUT_DEFAULTS.left));
  const rightMax=Math.max(320,Math.min(650,total-handles-centerMin-left));
  const right=Math.max(320,Math.min(rightMax,Number(widths.right)||REVIEW_LAYOUT_DEFAULTS.right));
  const leftMax=Math.max(210,Math.min(420,total-handles-centerMin-right));
  return {left:Math.min(left,leftMax),right};
}
function applyReviewLayout(widths,{save=false}={}){const layout=$('.review-layout');if(!layout)return;const next=reviewLayoutLimits(layout,widths);layout.style.setProperty('--review-left',`${next.left}px`);layout.style.setProperty('--review-right',`${next.right}px`);if(save)writeReviewLayout(next);return next}
function normalizeReviewLayout(){const layout=$('.review-layout');if(!layout||layout.getBoundingClientRect().width<1100)return;applyReviewLayout(readReviewLayout())}
function initReviewSplitters(){
  const layout=$('.review-layout');if(!layout)return;applyReviewLayout(readReviewLayout());
  $$('[data-review-splitter]').forEach(handle=>{
    const side=handle.dataset.reviewSplitter;
    const moveBy=delta=>{const current=reviewLayoutLimits(layout,{left:parseFloat(getComputedStyle(layout).getPropertyValue('--review-left'))||REVIEW_LAYOUT_DEFAULTS.left,right:parseFloat(getComputedStyle(layout).getPropertyValue('--review-right'))||REVIEW_LAYOUT_DEFAULTS.right});if(side==='left')current.left+=delta;else current.right-=delta;applyReviewLayout(current,{save:true})};
    handle.onkeydown=event=>{if(!['ArrowLeft','ArrowRight','Home'].includes(event.key))return;event.preventDefault();if(event.key==='Home'){applyReviewLayout(REVIEW_LAYOUT_DEFAULTS,{save:true});return}moveBy(event.key==='ArrowRight'?10:-10)};
    handle.ondblclick=()=>applyReviewLayout(REVIEW_LAYOUT_DEFAULTS,{save:true});
    handle.onpointerdown=event=>{if(event.button!==0)return;event.preventDefault();const startX=event.clientX;const start=reviewLayoutLimits(layout,{left:parseFloat(getComputedStyle(layout).getPropertyValue('--review-left'))||REVIEW_LAYOUT_DEFAULTS.left,right:parseFloat(getComputedStyle(layout).getPropertyValue('--review-right'))||REVIEW_LAYOUT_DEFAULTS.right});handle.setPointerCapture(event.pointerId);handle.classList.add('dragging');document.body.classList.add('review-resizing');
      const move=moveEvent=>{const delta=moveEvent.clientX-startX;applyReviewLayout(side==='left'?{...start,left:start.left+delta}:{...start,right:start.right-delta})};
      const finish=()=>{handle.removeEventListener('pointermove',move);handle.removeEventListener('pointerup',finish);handle.removeEventListener('pointercancel',finish);handle.classList.remove('dragging');document.body.classList.remove('review-resizing');const current={left:parseFloat(getComputedStyle(layout).getPropertyValue('--review-left')),right:parseFloat(getComputedStyle(layout).getPropertyValue('--review-right'))};writeReviewLayout(reviewLayoutLimits(layout,current))};
      handle.addEventListener('pointermove',move);handle.addEventListener('pointerup',finish);handle.addEventListener('pointercancel',finish);
    };
  });
  window.addEventListener('resize',normalizeReviewLayout);
}

async function boot(){const me=JSON.parse($('#viewer').textContent);state.me=me;if(me.must_change_password){location.href='/change-password';return}$('#account-name').textContent=me.display_name;$('#user-management-open').classList.toggle('hidden',me.role!=='admin');initReviewSplitters();$('#project-select').onchange=()=>{state.project=$('#project-select').value;state.selected.clear();state.targetInstructions.clear();syncDataScopeControls();showProjectTargets()};const initial=location.hash.slice(1)||'data';
  setView(['data','tasks','review'].includes(initial)?initial:'data');
  connectGlobalStatusStream()}

$('#change-password-open').onclick=()=>{$('#password-form').reset();$('#password-form .form-error').textContent='';$('#password-dialog').showModal()};
$('#password-form').onsubmit=async event=>{event.preventDefault();const form=event.currentTarget;const error=form.querySelector('.form-error');error.textContent='';try{await api('/api/change-password',{method:'POST',headers:{'content-type':'application/json'},body:JSON.stringify(Object.fromEntries(new FormData(form)))});$('#password-dialog').close();form.reset();toast('密码修改成功，其他登录会话已失效')}catch(err){error.textContent=err.message}};

function modelCredentialControl(format,hasKey=false){return format==='vertex'?`<span>Service Account JSON</span><textarea name="api_key" rows="7" autocomplete="off" placeholder="${hasKey?'已配置；留空则不修改':'粘贴完整的 service_account JSON'}"></textarea><small>需要 project_id、client_email、private_key 和 token_uri；凭据会加密保存。</small>`:`<span>API Key</span><input name="api_key" type="password" autocomplete="new-password" placeholder="${hasKey?'已配置；留空则不修改':'请输入 API Key'}">`}
const MODEL_FORMAT_LABELS={anthropic:'Anthropic compatible',openai:'OpenAI compatible',gemini:'Gemini native',vertex:'Vertex Service Account'};
function modelEndpointLabel(value){if(!value)return '—';try{return new URL(value).host||value}catch(_err){return value}}
function modelActiveSummary(setting){
  const configured=Boolean(setting.has_api_key&&setting.base_url&&setting.model_name);
  if(!configured)return '<section class="model-active-summary platform"><b>当前生效：平台内置模型</b><span>该用途尚未设置个人 API。</span></section>';
  const testLabel=setting.test_status==='success'?'连接测试成功':setting.test_status==='failed'?'连接测试失败':'尚未测试连接';
  return `<section class="model-active-summary ${esc(setting.test_status||'untested')}"><div><b>当前个人设置已生效</b><span class="model-active-test">${esc(testLabel)}</span></div><dl><div><dt>API</dt><dd>${esc(MODEL_FORMAT_LABELS[setting.api_format]||setting.api_format)}</dd></div><div><dt>模型</dt><dd>${esc(setting.model_name)}</dd></div><div><dt>Endpoint</dt><dd title="${esc(setting.base_url)}">${esc(modelEndpointLabel(setting.base_url))}</dd></div><div><dt>更新时间</dt><dd>${esc(formatTime(setting.updated_at))}</dd></div></dl>${setting.tested_at?`<small>最近测试：${esc(formatTime(setting.tested_at))}${setting.test_message?` · ${esc(setting.test_message)}`:''}</small>`:''}</section>`
}
function modelSettingCard(setting){const formats=setting.supported_formats||[setting.api_format];const configured=Boolean(setting.has_api_key&&setting.base_url&&setting.model_name);const status=setting.test_status==='success'?`✓ 已启用 · ${setting.test_message||'连接成功'}`:setting.test_status==='failed'?`⚠ 已启用 · ${setting.test_message||'上次连接测试失败'}`:configured?'已保存并启用；尚未测试连通性':'未配置；使用平台内置模型';return `<form class="model-setting-card" data-model-purpose="${esc(setting.purpose)}"><header><div><h3>${esc(setting.label)}</h3><p>${esc(setting.description)}</p></div><span>${configured?'用户配置':'平台默认'}</span></header>${modelActiveSummary(setting)}<label>API 格式<select name="api_format" required>${formats.map(format=>`<option value="${esc(format)}" ${format===setting.api_format?'selected':''}>${esc(MODEL_FORMAT_LABELS[format]||format)}</option>`).join('')}</select></label><label>API URL<input name="base_url" type="url" required value="${esc(setting.base_url)}" placeholder="${setting.api_format==='vertex'?'https://us-central1-aiplatform.googleapis.com':'https://api.example.com'}"></label><label class="model-credential">${modelCredentialControl(setting.api_format,setting.has_api_key)}</label><label>Model name<input name="model_name" required value="${esc(setting.model_name)}" placeholder="${setting.api_format==='vertex'?'例如 gemini-2.5-pro':'例如 glm-5.3'}"></label><div class="model-setting-footer"><span class="model-test-status ${esc(setting.test_status||'untested')}">${esc(status)}</span><div>${configured?'<button class="danger-outline model-delete" type="button">删除个人配置</button>':''}<button class="secondary model-save" type="submit">保存</button><button class="primary model-test" type="button">测试连接</button></div></div><p class="form-error"></p></form>`}
async function loadModelSettings(){const settings=await api('/api/model-settings');$('#model-settings-list').innerHTML=settings.map(modelSettingCard).join('');$$('.model-setting-card').forEach(form=>{form.onsubmit=event=>{event.preventDefault();return saveModelSetting(form)};form.querySelector('.model-test').onclick=()=>testModelSetting(form);const remove=form.querySelector('.model-delete');if(remove)remove.onclick=()=>deleteModelSetting(form);form.querySelector('[name=api_format]').onchange=event=>{form.querySelector('.model-credential').innerHTML=modelCredentialControl(event.target.value,false);if(event.target.value==='vertex'&&!form.querySelector('[name=base_url]').value)form.querySelector('[name=base_url]').value='https://us-central1-aiplatform.googleapis.com'}})}
async function saveModelSetting(form){const error=form.querySelector('.form-error');error.textContent='';const payload=Object.fromEntries(new FormData(form));try{const saved=await api(`/api/model-settings/${form.dataset.modelPurpose}`,{method:'PUT',headers:{'content-type':'application/json'},body:JSON.stringify(payload)});const credential=form.querySelector('[name=api_key]');credential.value='';credential.placeholder='已配置；留空则不修改';form.querySelector('header span').textContent='用户配置';form.querySelector('.model-active-summary').outerHTML=modelActiveSummary(saved);form.querySelector('.model-test-status').className='model-test-status untested';form.querySelector('.model-test-status').textContent='已保存并启用，尚未测试连通性';toast(`${form.querySelector('h3').textContent}已保存并启用`);return saved}catch(err){error.textContent=err.message;throw err}}
async function deleteModelSetting(form){const label=form.querySelector('h3').textContent;if(!confirm(`确定删除“${label}”的个人 API 配置？\n\n删除后，后续新任务将使用平台默认 API；已运行任务不受影响。`))return;const button=form.querySelector('.model-delete');const error=form.querySelector('.form-error');error.textContent='';button.disabled=true;try{await api(`/api/model-settings/${form.dataset.modelPurpose}`,{method:'DELETE'});toast(`${label}已回退到平台默认 API`);await loadModelSettings()}catch(err){error.textContent=err.message;button.disabled=false}}
async function testModelSetting(form){const button=form.querySelector('.model-test');const status=form.querySelector('.model-test-status');const badge=form.querySelector('header span');button.disabled=true;status.className='model-test-status testing';status.textContent='正在测试…';try{await saveModelSetting(form);const result=await api(`/api/model-settings/${form.dataset.modelPurpose}/test`,{method:'POST'});const label=result.tool_call_verified?'工具调用测试成功':'连接成功';status.className='model-test-status success';status.textContent=`✓ ${label} · ${result.latency_ms} ms`;badge.textContent='用户配置';const summary=form.querySelector('.model-active-summary');summary.className='model-active-summary success';summary.querySelector('.model-active-test').textContent=label;toast(`${form.querySelector('h3').textContent} · ${label}`)}catch(err){status.className='model-test-status failed';status.textContent=`⚠ 用户配置仍已启用；${err.message}`;badge.textContent='用户配置';const summary=form.querySelector('.model-active-summary');if(summary){summary.className='model-active-summary failed';const test=summary.querySelector('.model-active-test');if(test)test.textContent='连接测试失败'}}finally{button.disabled=false}}
$('#model-settings-open').onclick=async()=>{$('#model-settings-dialog').showModal();$('#model-settings-list').innerHTML='<div class="empty">正在读取模型设置…</div>';try{await loadModelSettings()}catch(err){$('#model-settings-list').innerHTML=`<div class="empty">${esc(err.message)}</div>`}};

async function loadUsers(){const users=await api('/api/admin/users');$('#user-rows').innerHTML=users.map(user=>`<tr><td><b>${esc(user.display_name)}</b><small>${esc(user.username)}</small></td><td>${user.role==='admin'?'管理员':'普通用户'}</td><td>${user.is_active?'<span class="tag success">启用</span>':'<span class="tag failed">停用</span>'}${user.must_change_password?'<small>等待首次修改密码</small>':''}</td><td>${user.password_reset_requested_at?`<span class="tag pending">待处理</span><small>${formatTime(user.password_reset_requested_at)}</small>`:'<span class="muted">—</span>'}</td><td>${formatTime(user.last_login_at)}</td><td><div class="user-actions">${user.user_id!==state.me.user_id?`<button class="secondary user-status" data-user-id="${esc(user.user_id)}" data-active="${user.is_active?'0':'1'}">${user.is_active?'停用':'启用'}</button><button class="link-button user-reset-password" data-user-id="${esc(user.user_id)}" data-username="${esc(user.username)}">${user.password_reset_requested_at?'处理重置':'重置密码'}</button>`:'<span class="muted">当前账号</span>'}</div></td></tr>`).join('');$$('.user-status').forEach(button=>button.onclick=async()=>{await api(`/api/admin/users/${button.dataset.userId}`,{method:'PATCH',headers:{'content-type':'application/json'},body:JSON.stringify({is_active:button.dataset.active==='1'})});toast(button.dataset.active==='1'?'账号已启用':'账号已停用');await loadUsers()});$$('.user-reset-password').forEach(button=>button.onclick=async()=>{const password=prompt(`请为 ${button.dataset.username} 设置至少 8 位的临时密码`);if(password===null)return;try{await api(`/api/admin/users/${button.dataset.userId}/reset-password`,{method:'POST',headers:{'content-type':'application/json'},body:JSON.stringify({temporary_password:password})});toast('临时密码已重置，该用户下次登录必须修改密码');await loadUsers()}catch(err){toast(err.message)}})}
$('#user-management-open').onclick=async()=>{const form=$('#create-user-form');form.reset();form.querySelector('.form-error').textContent='';$('#users-dialog').showModal();try{await loadUsers()}catch(err){toast(err.message)}};
$('#create-user-form').onsubmit=async event=>{event.preventDefault();const form=event.currentTarget;const error=form.querySelector('.form-error');error.textContent='';try{await api('/api/admin/users',{method:'POST',headers:{'content-type':'application/json'},body:JSON.stringify(Object.fromEntries(new FormData(form)))});form.reset();toast('用户已创建，请将临时密码安全地提供给用户');await loadUsers()}catch(err){error.textContent=err.message}};

function selectedProject(){return state.projects.find(project=>project.project_id===state.project)||null}
async function loadProjectOptions(preferredProject=null){const scope=state.dataScope;const projects=await api(`/api/projects?scope=${scope}`);if(scope!==state.dataScope)return;state.projects=projects;const previous=preferredProject||state.project;state.project=state.projects.some(project=>project.project_id===previous)?previous:'';const select=$('#project-select');const allLabel=state.dataScope==='shared'?(state.projects.length?'全部共享项目':'暂无共享项目'):'全部我的项目';select.innerHTML=`<option value="">${allLabel}</option>${state.projects.map(project=>`<option value="${esc(project.project_id)}">${esc(project.project_name)}${state.dataScope==='shared'?` · 所有者：${esc(project.owner_username)}`:''}</option>`).join('')}`;select.value=state.project;syncDataScopeControls()}
function syncDataScopeControls(){const owned=state.dataScope==='owned';$$('[data-data-scope]').forEach(button=>button.classList.toggle('active',button.dataset.dataScope===state.dataScope));$('#upload-open').classList.toggle('hidden',!owned);$('#fit-open').classList.toggle('hidden',!owned);$('#stop-selected').classList.toggle('hidden',!owned);$('#shared-data-note').classList.toggle('hidden',owned);$('#project-members-open').classList.toggle('hidden',!owned||!selectedProject());$('#select-all').disabled=false;if(!owned)state.targetInstructions.clear();updateSelection()}
async function switchDataScope(scope){if(scope===state.dataScope)return;state.dataScope=scope;state.project='';state.selected.clear();state.targetInstructions.clear();state.projects=[];state.scopeTargets=[];syncDataScopeControls();showProjectTargets();
  $('#project-select').replaceChildren();
  try{await Promise.all([loadProjectOptions(),loadTargets()])}catch(error){toast(error.message)}
}
$$('[data-data-scope]').forEach(button=>button.onclick=()=>switchDataScope(button.dataset.dataScope));

async function loadProjectMembers(){if(!state.memberProject)return;const members=await api(`/api/projects/${state.memberProject.project_id}/members`);$('#project-members-caption').textContent=`${members.length} 位只读成员`;$('#project-members-empty').classList.toggle('hidden',members.length>0);$('.members-table').classList.toggle('hidden',members.length===0);$('#project-member-rows').innerHTML=members.map(member=>`<tr><td><b>${esc(member.display_name)}</b><small>${esc(member.username)}</small></td><td><span class="tag">Viewer · 只读</span></td><td>${formatTime(member.created_at)}</td><td><button class="link-button remove-project-member" data-user-id="${esc(member.user_id)}" data-username="${esc(member.username)}">移除</button></td></tr>`).join('');$$('.remove-project-member').forEach(button=>button.onclick=async()=>{if(!confirm(`确定从项目中移除 ${button.dataset.username}？`))return;try{await api(`/api/projects/${state.memberProject.project_id}/members/${button.dataset.userId}`,{method:'DELETE'});toast('项目成员已移除');await loadProjectMembers();await loadProjectOptions(state.memberProject.project_id)}catch(err){toast(err.message)}})}
$('#project-members-open').onclick=async()=>{const project=selectedProject();if(!project)return;state.memberProject=project;$('#project-members-title').textContent=`${project.project_name} · 成员管理`;const form=$('#project-member-form');form.reset();form.querySelector('.form-error').textContent='';$('#project-members-dialog').showModal();try{await loadProjectMembers()}catch(err){toast(err.message)}};
$('#project-member-form').onsubmit=async event=>{event.preventDefault();const form=event.currentTarget;const error=form.querySelector('.form-error');error.textContent='';try{await api(`/api/projects/${state.memberProject.project_id}/members`,{method:'POST',headers:{'content-type':'application/json'},body:JSON.stringify(Object.fromEntries(new FormData(form)))});form.reset();toast('项目成员已添加');await loadProjectMembers();await loadProjectOptions(state.memberProject.project_id)}catch(err){error.textContent=err.message}};

let targetRequest=0;
function showProjectTargets(background=false){
  const rows=state.scopeTargets||[];
  const targets=state.project?rows.filter(t=>t.project_id===state.project):rows;
  if(background&&JSON.stringify(targets)===JSON.stringify(state.targets))return;
  state.targets=targets;
  for(const target of targets){
    const key=targetKey(target);
    if(!state.targetInstructions.has(key)&&target.initial_fit_instruction)state.targetInstructions.set(key,target.initial_fit_instruction);
  }
  renderTargets();
}
async function loadTargets(background=false){
  const scope=state.dataScope;
  if(background&&state.loadingTargets)return;
  const request=++targetRequest;
  state.loadingTargets=true;
  try{
    const rows=await api(`/api/targets?scope=${scope}`);
    if(scope!==state.dataScope||request!==targetRequest)return;
    if(background&&document.activeElement?.matches('[data-row-instruction],[data-row-components]'))return;
    state.scopeTargets=rows;
    showProjectTargets(background);
  }finally{
    if(request===targetRequest)state.loadingTargets=false;
  }
}
function fitFields(target,key,owned,instruction){
  const components=target.expert_components||'';
  if(!owned)return `<td class="readonly-fit">${esc(components)||'—'}</td><td class="readonly-fit">${esc(instruction)||'—'}</td>`;
  return `<td><textarea maxlength="8000" aria-label="限定成分" data-row-components="${esc(key)}" placeholder="留空使用普通模式">${esc(components)}</textarea></td>
    <td><textarea maxlength="8000" aria-label="其他拟合要求" data-row-instruction="${esc(key)}" placeholder="添加拟合要求">${esc(instruction)}</textarea></td>`;
}
function galaxyRow(t,index){
  const owned=state.dataScope==='owned'&&t.access_role==='owner';
  const key=targetKey(t);
  const updated=formatTime(t.latest_task_updated_at||t.updated_at||'');
  const active=owned&&isActiveFitStatus(t.latest_task_status)&&t.latest_fit_task_id;
  const thumbnail=t.thumbnail_url
    ? `<button class="source-thumb-button" type="button" data-zoom-url="${esc(t.thumbnail_url)}" data-zoom-title="${esc(t.display_name)} · 原始图像"><img loading="${index<3?'eager':'lazy'}" decoding="async" src="${esc(t.thumbnail_url)}?compact=true" alt="${esc(t.display_name)} 原始图像"></button>`
    : `<div class="source-thumb-empty" title="${esc(t.thumbnail_error||'尚未生成原图预览')}">暂无预览</div>`;
  return `<tr>
    <td><input class="target-check" type="checkbox" aria-label="选择 ${esc(t.galaxy_id)}" value="${esc(key)}" ${state.selected.has(key)?'checked':''}></td>
    <td><strong>${esc(t.display_name||t.galaxy_id)}</strong>
      ${t.display_name&&t.display_name!==t.galaxy_id?`<small>${esc(t.galaxy_id)}</small>`:''}
      <div class="galaxy-meta"><span>${t.data_type==='single_band'?'单波段':'多波段'}</span>
        <span class="galaxy-mode ${t.expert_components?'expert':''}">${t.expert_components?'专家模式':'普通模式'}</span></div></td>
    <td>${thumbnail}</td>
    <td>${esc(t.project_name)}${owned?'':`<small>所有者：${esc(t.owner_username)}</small>`}</td>
    <td class="history-cell"><button class="link-button history-from-data" data-target="${esc(t.galaxy_id)}" data-project="${esc(t.project_id)}">${t.result_count} 个结果 · 查看历史</button>
      <small>${t.accepted_node_id?`已接受 ${esc(t.accepted_node_id)}`:'尚未接受结果'}</small></td>
    ${fitFields(t,key,owned,initialInstruction(t))}
    <td>${statusTag(t.latest_task_status||'未拟合')}<small class="galaxy-time">${esc(updated)}</small></td>
    <td>${owned?`<div class="target-row-actions">
      ${active?`<button class="danger-outline stop-one-target" data-task="${esc(t.latest_fit_task_id)}" data-target="${esc(t.galaxy_id)}">停止</button>`:''}
      <button type="button" class="link-button fit-one-target" data-target-key="${esc(key)}">拟合</button>
      <button class="link-button delete-target" data-project="${esc(t.project_id)}" data-target="${esc(t.galaxy_id)}" data-name="${esc(t.display_name)}">删除</button></div>`:'—'}</td>
  </tr>`;
}
function renderTargets(){
  const q=$('#target-search').value.trim().toLowerCase();
  const targets=state.targets.filter(t=>!q||t.galaxy_id.toLowerCase().includes(q)||t.display_name.toLowerCase().includes(q)||t.project_name.toLowerCase().includes(q));
  $('#data-summary').textContent=`${targets.length} 个目标 · ${state.selected.size} 个已选`;
  $('#target-empty').classList.toggle('hidden',targets.length>0);
  $('#target-empty b').textContent=state.dataScope==='owned'?'还没有星系数据':'还没有共享项目数据';
  $('#target-empty span').textContent=state.dataScope==='owned'?'上传 image、sigma、PSF、mask 和可选的 feedme 文件后即可创建批量拟合。':'项目所有者添加你为成员后，共享数据会显示在这里。';
  $('#target-rows').innerHTML=targets.map(galaxyRow).join('');
  bindZoomButtons($('#target-rows'));
  $$('.target-check').forEach(el=>el.onchange=()=>{if(el.checked){const target=state.targets.find(item=>targetKey(item)===el.value);const selectedProject=selectedTargets()[0]?.project_id;if(selectedProject&&target?.project_id!==selectedProject){el.checked=false;toast('一次操作只能选择同一项目的星系');return}state.selected.add(el.value)}else state.selected.delete(el.value);updateSelection()});
  $$('[data-row-components],[data-row-instruction]').forEach(input=>{
    const expert=input.hasAttribute('data-row-components');
    const key=input.dataset.rowComponents??input.dataset.rowInstruction;
    const target=state.targets.find(t=>targetKey(t)===key);
    const field=expert?'expert_components':'initial_fit_instruction';
    let saved=target[field]||'';
    input.oninput=()=>{
      const value=input.value.trim();
      target[field]=value;
      if(expert){
        const badge=input.closest('tr').querySelector('.galaxy-mode');
        badge.textContent=value?'专家模式':'普通模式';
        badge.classList.toggle('expert',!!value);
      }
      else state.targetInstructions.set(key,value);
    };
    input.onchange=async()=>{
      const value=input.value.trim();
      if(value===saved)return;
      input.disabled=true;
      try{
        const result=await api(`/api/projects/${encodeURIComponent(target.project_id)}/targets/${encodeURIComponent(target.galaxy_id)}/initial-instruction`,{
          method:'PUT',headers:{'content-type':'application/json'},body:JSON.stringify({[expert?'expert_components':'instruction']:value})});
        saved=result[field];target.updated_at=result.updated_at;
        toast(target.display_name+' 的'+(expert?'限定成分':'其他要求')+'已保存');
      }catch(err){input.value=saved;input.oninput();toast(err.message)}
      finally{input.disabled=false}
    };
  });
  $$('.history-from-data').forEach(el=>el.onclick=()=>openHistory(el.dataset.project,el.dataset.target,false));
  $$('.stop-one-target').forEach(button=>button.onclick=async()=>{if(!confirm(`确定停止 ${button.dataset.target} 的当前拟合？未完成节点将被回收。`))return;button.disabled=true;try{await api(`/api/fit-tasks/${button.dataset.task}/targets/${encodeURIComponent(button.dataset.target)}/stop`,{method:'POST'});toast(`${button.dataset.target} 已停止`);await loadTargets()}catch(err){toast(err.message);button.disabled=false}});updateSelection();
  $$('.delete-target').forEach(button=>button.onclick=async()=>{if(!confirm(`确定删除 ${button.dataset.name}？\n\n删除后可在同一项目上传相同 GalaxyID 和文件名。已有拟合记录及其输入会保留，可在对应任务中查看。`))return;button.disabled=true;try{await api(`/api/projects/${button.dataset.project}/targets/${encodeURIComponent(button.dataset.target)}`,{method:'DELETE'});state.selected.delete(`${button.dataset.project}::${button.dataset.target}`);state.targetInstructions.delete(`${button.dataset.project}::${button.dataset.target}`);toast(`${button.dataset.name} 已删除`);await loadProjectOptions(state.project);await loadTargets()}catch(err){toast(err.message);button.disabled=false}});updateSelection();
}
function updateSelection(){const selected=selectedTargets();const active=selected.filter(target=>isActiveFitStatus(target.latest_task_status)&&target.latest_fit_task_id);$('#fit-open').disabled=state.dataScope!=='owned'||!state.selected.size;$('#export-open').disabled=!state.selected.size;$('#selected-count').textContent=state.selected.size?`(${state.selected.size})`:'';$('#stop-selected').disabled=!active.length;$('#stop-selected').textContent=active.length?`停止选中目标 (${active.length})`:'停止选中目标';$('#data-summary').textContent=state.dataScope==='owned'?`${state.targets.length} 个目标 · ${state.selected.size} 个已选`:`${state.targets.length} 个共享目标 · ${state.selected.size} 个已选`}
let searchTimer;
$('#target-search').oninput=()=>{clearTimeout(searchTimer);searchTimer=setTimeout(renderTargets,150)};$('#select-all').onchange=e=>{if(e.target.checked&&!state.project){e.target.checked=false;toast('请先选择一个 Project name，再进行项目内全选');return}state.targets.forEach(t=>e.target.checked?state.selected.add(targetKey(t)):state.selected.delete(targetKey(t)));renderTargets()};
async function requestExport(url,options={},retry=true){
  let response;
  try{response=await fetch(url,options)}
  catch(error){
    if(retry){await new Promise(resolve=>setTimeout(resolve,1200));return requestExport(url,options,false)}
    throw new Error('网络连接中断，请检查网络后重新打开导出窗口')
  }
  if(response.status===401){location.href='/login';throw new Error('请先登录')}
  const data=await response.json().catch(()=>null);
  // Repeating the same snapshot reuses its pending or ready export job.
  if(!data && retry && [404,502,503,504].includes(response.status)){
    await new Promise(resolve=>setTimeout(resolve,1200));
    return requestExport(url==='/api/exports'?'/api/data-bundles':url,options,false);
  }
  if(!response.ok||!data?.export_id){
    throw new Error(typeof data?.detail==='string'?data.detail:'导出请求异常（HTTP '+response.status+'，'+url+'），请检查访问入口或网络代理');
  }
  return data;
}
async function waitForExport(exportId){
  const status=$('#export-status'),error=$('#export-error');
  for(let attempt=0;attempt<660;attempt++){
    if(!$('#export-dialog').open||state.exportId!==exportId)return;
    const job=await requestExport(`/api/exports/${encodeURIComponent(exportId)}`);
    if(state.exportId!==exportId)return;
    if(job.status==='Ready'){
      state.currentExport=job;status.innerHTML=`<b>ZIP 已准备完成</b><span>${esc(job.file_name)} · ${job.file_size?`${(job.file_size/1024/1024).toFixed(2)} MB`:'大小未知'} · SHA256 ${esc((job.sha256||'').slice(0,16))}…</span>`;$('#export-download').disabled=false;$('#export-script').disabled=false;return job
    }
    if(job.status==='Failed'){throw new Error(job.error_message||'导出失败')}
    status.innerHTML=`<b>${job.status==='Building'?'正在整理文件与节点关系…':'正在排队准备导出…'}</b><span>源数据只保存一份，拟合节点按 fit-XX / round-XX[-分支] 整理。</span>`;
    await new Promise(resolve=>setTimeout(resolve,attempt<40?750:3000));
  }
  error.textContent='导出准备时间较长，请稍后重新打开并重试。';throw new Error(error.textContent)
}
$('#export-open').onclick=async()=>{const targets=selectedTargets();if(!targets.length)return;const projectIds=[...new Set(targets.map(target=>target.project_id))];if(projectIds.length!==1){toast('一次只能导出同一项目的星系');return}state.currentExport=null;state.exportId=null;$('#export-caption').textContent=`${targets[0].project_name} · ${targets.length} 个星系`;$('#export-error').textContent='';$('#export-download').disabled=true;$('#export-script').disabled=true;$('#export-status').innerHTML='<b>正在创建独立导出批次…</b><span>每个批次使用独立目录，并包含 export-manifest.json；不会在脚本中写入用户名或密码。</span>';$('#export-dialog').showModal();try{const result=await requestExport('/api/exports',{method:'POST',headers:{'content-type':'application/json'},body:JSON.stringify({project_id:projectIds[0],galaxy_ids:targets.map(target=>target.galaxy_id)})});if(result.reused)$('#export-status').innerHTML='<b>正在复用内容完全相同的有效导出…</b><span>相同数据快照不会重复打包。</span>';state.exportId=result.export_id;await waitForExport(result.export_id)}catch(err){$('#export-status').textContent='导出未完成';$('#export-error').textContent=err.message}};
$('#export-download').onclick=()=>{if(state.currentExport)location.href=`/api/exports/${encodeURIComponent(state.currentExport.export_id)}/download`};
$('#export-script').onclick=async()=>{if(!state.currentExport)return;const button=$('#export-script');button.disabled=true;try{const response=await fetch(`/api/exports/${encodeURIComponent(state.currentExport.export_id)}/script`,{method:'POST'});if(!response.ok){const data=await response.json().catch(()=>({detail:'脚本生成失败'}));throw new Error(data.detail||'脚本生成失败')}const blob=await response.blob();const url=URL.createObjectURL(blob);const anchor=document.createElement('a');anchor.href=url;anchor.download=`download_${state.currentExport.export_id}.py`;anchor.click();setTimeout(()=>URL.revokeObjectURL(url),1000);toast('下载脚本已生成；Token 24 小时内有效')}catch(err){toast(err.message)}finally{button.disabled=false}};
$('#stop-selected').onclick=async()=>{const targets=selectedTargets().filter(target=>isActiveFitStatus(target.latest_task_status)&&target.latest_fit_task_id);if(!targets.length)return;if(!confirm(`确定停止选中的 ${targets.length} 个正在运行或等待中的目标？未完成节点将被回收。`))return;const button=$('#stop-selected');button.disabled=true;try{const result=await api('/api/fit-targets/stop',{method:'POST',headers:{'content-type':'application/json'},body:JSON.stringify({targets:targets.map(target=>({fit_task_id:target.latest_fit_task_id,galaxy_id:target.galaxy_id}))})});targets.forEach(target=>state.selected.delete(targetKey(target)));toast(result.errors?.length?`已停止 ${result.stopped.length} 个，${result.errors.length} 个未停止`:`已停止 ${result.stopped.length} 个目标`);await loadTargets()}catch(err){toast(err.message)}finally{updateSelection()}};

const uploadForm=$('#upload-form');
function updateUploadForm(){const project=uploadForm.elements.project_name.value.trim();const dataType=uploadForm.querySelector('[name=data_type]:checked');const file=uploadForm.elements.archive.files[0];$('#upload-submit').disabled=!(project&&dataType&&file);$('#archive-caption').textContent=file?file.name:'请上传一个 ZIP 包'}
$('#upload-open').onclick=()=>{uploadForm.reset();uploadForm.querySelector('.form-error').textContent='';updateUploadForm();$('#upload-dialog').showModal()};
uploadForm.oninput=updateUploadForm;uploadForm.onchange=updateUploadForm;uploadForm.onreset=()=>setTimeout(updateUploadForm);uploadForm.onsubmit=async e=>{e.preventDefault();const error=uploadForm.querySelector('.form-error');error.textContent='';$('#upload-submit').disabled=true;try{const result=await api('/api/projects/import',{method:'POST',body:new FormData(uploadForm)});uploadForm.reset();$('#upload-dialog').close();toast(`已导入 ${result.target_count} 个星系记录${result.component_count?`，读取 ${result.component_count} 份限定成分`:''}`);state.dataScope='owned';await loadProjectOptions(result.project_id);state.selected.clear();state.targetInstructions.clear();await loadTargets()}catch(err){error.textContent=err.message;updateUploadForm()}};
const fitForm=$('#fit-form');
const fitDialog=$('#fit-dialog');
const fitRoundMode=fitForm.elements.round_limit_mode;
const fitSubmit=fitForm.querySelector('[type=submit]');
let fitDialogTargets=[];
let fitFromRow=false;

$('#target-rows').addEventListener('click',event=>{
  const button=event.target.closest('.fit-one-target');
  if(!button)return;
  const target=state.targets.find(item=>targetKey(item)===button.dataset.targetKey);
  if(target&&state.dataScope==='owned'&&target.access_role==='owner')openFitDialog([target],true);
});

function workflowLabel(task){
  if(task.workflow_mode==='mixed')return '普通 / 专家混合模式';
  return task.workflow_mode==='expert' ? '专家模式 · '+(task.expert_components||'按星系指定') : '普通模式';
}
function initialInstruction(target){
  return state.targetInstructions.get(targetKey(target))??target.initial_fit_instruction??'';
}
const syncFitRoundMode=()=>{
  const multiBand=fitDialogTargets.some(target=>target.data_type==='multi_band');
  const unlimited=fitRoundMode.value==='agent';
  const field=$('#fit-max-round-field');
  $('#fit-multiband-mode').classList.toggle('hidden',!multiBand);
  const mode=fitForm.elements.fitting_mode;
  mode.disabled=!multiBand;
  const reserve=multiBand?({'All Stages':2,'Image then SED':1}[mode.value]||0):0;
  fitForm.elements.fit_max_round.min=String(1+reserve);
  $('#fit-stage-hint').textContent=reserve
    ? 'Agent 先选出最佳图像轮次，再拟合 SED。'+(reserve===2?'联合拟合使用 SED 生成的新 .lyric。':'')+(unlimited?'':'总轮次中为后续阶段预留 '+reserve+' 轮。')
    : 'Agent 参考初始 .lyric 和拟合说明，根据残差调整图像模型。';
  field.classList.toggle('disabled',unlimited);
  field.querySelector('input').disabled=unlimited;
};
fitRoundMode.onchange=syncFitRoundMode;
fitForm.elements.fitting_mode.onchange=syncFitRoundMode;

async function openFitDialog(targets,fromRow=false){
  if(!targets.length||fitForm.dataset.submitting==='1')return;
  fitDialogTargets=targets;
  fitFromRow=fromRow;
  if(fromRow)fitForm.reset();
  fitRoundMode.value='strict';
  fitForm.elements.fitting_mode.value='All Stages';
  fitForm.elements.fit_max_round.value=targets[0].data_type==='multi_band'?'8':'3';
  const first=targets[0];
  const single=targets.length===1;
  $('#fit-common-instruction').classList.toggle('hidden',single);
  fitForm.elements.common_instruction.disabled=single;
  const nameInput=fitForm.elements.task_name;
  nameInput.value='';
  nameInput.dataset.suggested='';
  nameInput.placeholder='正在生成默认任务名…';
  const requestId=crypto.randomUUID?.()||`${Date.now()}-${Math.random()}`;
  fitForm.dataset.requestId=requestId;
  const error=fitForm.querySelector('.form-error');
  error.textContent='';
  fitSubmit.textContent=single?'开始拟合':'开始批量拟合';
  fitSubmit.disabled=true;
  $('#fit-dialog-title').textContent=single?'创建拟合任务':'创建批量拟合任务';
  $('#fit-target-caption').textContent=single?`${first.project_name} · ${first.display_name}`:`${first.project_name} · ${targets.length} 个目标`;
  const experts=targets.filter(t=>t.expert_components).length;
  $('#per-target-instructions').innerHTML=`<header><b>按星系自动选择模式</b><span>专家 ${experts} · 普通 ${targets.length-experts}</span></header>
    <div>${targets.map(t=>`<article><b>${esc(t.display_name)} · ${t.expert_components?'专家模式':'普通模式'}</b>
    ${t.expert_components?`<p>限定成分：${esc(t.expert_components)}</p>`:''}
    ${initialInstruction(t)?`<p>其他要求：${esc(initialInstruction(t))}</p>`:''}</article>`).join('')}</div>`;
  syncFitRoundMode();
  fitDialog.showModal();
  const params=new URLSearchParams({project_id:first.project_id});
  if(single)params.set('galaxy_id',first.galaxy_id);
  try{
    const suggestion=await api(`/api/fit-tasks/default-name?${params}`);
    if(fitForm.dataset.requestId===requestId&&!nameInput.value){
      nameInput.value=suggestion.task_name;
      nameInput.dataset.suggested=suggestion.task_name;
    }
  }catch{
    if(fitForm.dataset.requestId===requestId)error.textContent='暂时无法生成默认任务名，可手动填写。';
  }finally{
    if(fitForm.dataset.requestId===requestId){
      nameInput.placeholder='请输入任务名称';
      fitSubmit.disabled=false;
    }
  }
}

$('#fit-open').onclick=()=>openFitDialog(selectedTargets());
fitForm.onsubmit=async event=>{
  event.preventDefault();
  const targets=fitDialogTargets;
  if(!targets.length||fitSubmit.disabled||fitForm.dataset.submitting==='1')return;
  fitForm.dataset.submitting='1';
  fitSubmit.disabled=true;
  fitSubmit.textContent='正在创建任务…';
  const error=fitForm.querySelector('.form-error');
  error.textContent='';
  const data=Object.fromEntries(new FormData(fitForm));
  const targetInstructions=Object.fromEntries(targets.map(target=>[
    target.galaxy_id,initialInstruction(target),
  ]));
  const payload={
    project_id:targets[0].project_id,target_ids:targets.map(target=>target.galaxy_id),
    target_components:Object.fromEntries(targets.map(t=>[t.galaxy_id,t.expert_components||''])),
    common_instruction:data.common_instruction,note:data.note,fitting_mode:data.fitting_mode,
    fit_max_round:data.round_limit_mode==='agent'?0:Number(data.fit_max_round),
    target_instructions:targetInstructions,request_id:fitForm.dataset.requestId,
  };
  if(data.task_name!==fitForm.elements.task_name.dataset.suggested)payload.task_name=data.task_name;
  try{
    const result=await api('/api/fit-tasks',{method:'POST',headers:{'content-type':'application/json'},body:JSON.stringify(payload)});
    fitDialog.close();
    if(!fitFromRow){
      state.selected.clear();
    }
    toast(result.idempotent_replay?`重复提交已拦截，继续使用任务 ${result.fit_task_id}`:`任务 ${result.task_name||result.fit_task_id} 已创建`);
    setView('tasks');
  }catch(err){error.textContent=err.message}
  finally{
    fitForm.dataset.submitting='0';
    fitSubmit.disabled=false;
    fitSubmit.textContent=targets.length===1?'开始拟合':'开始批量拟合';
  }
};

function taskFailureDetails(task){const failures=task.failure_details||[];if(!failures.length)return '<p class="muted">任务已标记失败，但没有保存具体错误信息。</p>';return failures.map(item=>`<article><header><b>${esc(item.galaxy_id)}</b><span>Fit Task：${esc(item.fit_task_id)}</span>${item.communication_task_id?`<span>Communication：${esc(item.communication_task_id)}</span>`:''}</header><pre>${esc(item.error_message||'未记录错误信息')}</pre></article>`).join('')}
function roundLimitText(value){return Number(value)===0?'AI 自行决定（不设上限）':`总计最多 ${Number(value)||3} 轮`}
function instructionSnapshotHtml(snapshot,compact=false){
  if(!snapshot)return '<p class="muted">该历史节点没有可关联的拟合要求快照。</p>';
  const effective=(snapshot.effective_instruction||'').trim();const common=(snapshot.common_instruction||'').trim();const target=(snapshot.target_instruction||'').trim();
  return `<div class="instruction-audit ${compact?'compact':''}"><div><span>本次执行要求</span><p class="${effective?'':'muted'}">${esc(effective||'未填写文字要求；按配置文件执行')}</p></div><dl><div><dt>统一要求</dt><dd>${esc(common||'无')}</dd></div><div><dt>${snapshot.instruction_mode==='replace'?'Refine 要求':'目标初始要求'}</dt><dd>${esc(target||'无')}</dd></div><div><dt>拟合起点</dt><dd>${esc(snapshot.base_node_id||'源数据')}</dd></div><div><dt>轮次策略</dt><dd>${esc(roundLimitText(snapshot.fit_max_round))}</dd></div></dl></div>`
}
function taskAttempts(task){const attempts=task.task_ids||[{fit_task_id:task.fit_task_id,task_status:task.task_status,target_count:task.target_count}];return `<div class="task-attempt-list">${attempts.map((attempt,index)=>{const targets=attempt.targets||[];return `<details class="task-attempt"><summary><span class="attempt-kind">${index===0?'初次执行':`${attempt.entry_source==='restart_stopped'?'重新开始':'重试'} ${index}`}</span><b>${esc(attempt.fit_task_id)}</b>${statusTag(attempt.task_status)}<small>${attempt.target_count} 个目标 · ${formatTime(attempt.created_at)}</small><span class="attempt-config-toggle"><span class="show-label">查看拟合配置</span><span class="hide-label">收起拟合配置</span></span></summary><div class="task-attempt-instructions"><section><span>统一拟合要求</span><p class="${attempt.common_instruction?.trim()?'':'muted'}">${esc(attempt.common_instruction?.trim()||'无')}</p><small>轮次配置：${esc(roundLimitText(attempt.fit_max_round))}${attempt.fitting_mode?' · '+esc({'All Stages':'全部阶段','Image then SED':'Image → SED','Image Fitting':'仅 Image'}[attempt.fitting_mode]||attempt.fitting_mode):''}</small></section>${targets.map(target=>`<section><header><b>${esc(target.galaxy_id)}</b>${statusTag(target.fitting_status)}</header><p>${target.expert_components?'专家模式 · '+esc(target.expert_components):'普通模式'}</p><span>${target.instruction_mode==='replace'?'本次 Refine 要求':'其他特定拟合要求'}</span><p class="${target.target_instruction?.trim()?'':'muted'}">${esc(target.target_instruction?.trim()||'无')}</p><small>拟合起点：${esc(target.base_node_id||'源数据')}</small></section>`).join('')}</div></details>`}).join('')}</div>`}
function taskCreatedTime(task){const attempts=task.task_ids||[];const latest=attempts.reduce((value,item)=>Math.max(value,Date.parse(item.created_at)||0),0);return latest||(Date.parse(task.created_at)||0)}
async function loadTasks(){state.tasks=await api('/api/fit-tasks');state.tasks.sort((a,b)=>taskCreatedTime(b)-taskCreatedTime(a));$('#task-empty').classList.toggle('hidden',state.tasks.length>0);$('.task-table').classList.toggle('hidden',state.tasks.length===0);$('#task-cards').innerHTML=state.tasks.map(t=>{const hasFailure=['Failed','PartialFailed'].includes(t.task_status);const active=(t.active_count||0)>0||t.task_status==='Running';const canReview=t.task_type==='batch'&&((t.success_count||0)>0||['Completed','PartialFailed','PartialCancelled'].includes(t.task_status));const attemptCount=t.attempt_count||t.task_ids?.length||1;const expanded=state.expandedTasks.has(t.fit_task_id);const displayStatus=t.display_status||t.task_status;const detail=`<tr class="task-detail-row ${expanded?'':'hidden'}" data-task-detail="${esc(t.fit_task_id)}"><td colspan="7"><div class="task-inline-detail"><section><h3>执行记录</h3>${taskAttempts(t)}</section>${hasFailure?`<section class="task-failure-details"><div class="failure-title"><b>当前失败详情</b><span>${t.failed_count||t.failure_details?.length||0} 个目标</span></div>${taskFailureDetails(t)}</section>`:''}</div></td></tr>`;const row=`<tr class="task-row"><td><span class="eyebrow">${esc(t.project_name)}</span><b>${esc(t.task_name)}</b><small>${esc(workflowLabel(t))}</small><small>${esc(t.common_instruction||'未填写统一拟合要求')}</small></td><td><button class="link-button task-detail-toggle" data-id="${esc(t.fit_task_id)}" aria-expanded="${expanded}">${attemptCount} 个 Task ▾</button></td><td><b>${t.success_count||0} / ${t.target_count}</b><small>${displayStatus==='Finalizing'?'拟合已完成，正在生成最终报告':(t.failed_count?`${t.failed_count} 个失败`:(t.cancelled_count?`${t.cancelled_count} 个已停止`:'目标完成情况'))}</small></td><td><span>Accept <b>${t.accept_count||0}</b></span><span>Refine <b>${t.refine_count||0}</b></span></td><td>${hasFailure?`<button class="task-failure-toggle" data-id="${esc(t.fit_task_id)}" aria-expanded="${expanded}" title="查看失败原因">${statusTag(displayStatus)}</button>`:statusTag(displayStatus)}</td><td>${formatTime(t.latest_activity_at||t.updated_at)}</td><td><div class="task-row-actions">${canReview?`<button class="secondary review-task" data-id="${esc(t.fit_task_id)}">进入审核</button>`:''}${active?`<button class="danger-outline stop-fit-task" data-id="${esc(t.fit_task_id)}" data-count="${t.active_count||t.target_count}">停止任务</button>`:''}${hasFailure?`<button class="primary retry-failed-task" data-id="${esc(t.fit_task_id)}" data-count="${t.failed_count||t.failure_details?.length||0}">重试失败目标</button>`:''}</div></td></tr>`;return row+detail}).join('');const toggleDetail=id=>{const panel=$(`[data-task-detail="${id}"]`);if(!panel)return;const opening=panel.classList.contains('hidden');panel.classList.toggle('hidden',!opening);if(opening)state.expandedTasks.add(id);else state.expandedTasks.delete(id);$$(`[data-id="${id}"]`).filter(button=>button.classList.contains('task-detail-toggle')||button.classList.contains('task-failure-toggle')).forEach(button=>button.setAttribute('aria-expanded',String(opening)))};$$('.task-detail-toggle,.task-failure-toggle').forEach(button=>button.onclick=()=>toggleDetail(button.dataset.id));$$('.review-task').forEach(b=>b.onclick=()=>{state.reviewTask=b.dataset.id;setView('review')});$$('.stop-fit-task').forEach(button=>button.onclick=async()=>{if(!confirm(`确定停止该任务中 ${button.dataset.count} 个正在运行或等待中的目标？未完成节点将被回收。`))return;button.disabled=true;try{const result=await api(`/api/fit-tasks/${button.dataset.id}/stop`,{method:'POST'});toast(result.errors?.length?`已停止 ${result.stopped.length} 个，${result.errors.length} 个未停止`:`任务已停止，共 ${result.stopped.length} 个目标`);await loadTasks()}catch(err){toast(err.message);button.disabled=false}});$$('.retry-failed-task').forEach(button=>button.onclick=async()=>{const count=Number(button.dataset.count||0);if(!confirm(`将使用原配置重新拟合 ${count} 个失败目标，并在当前批次中新增一个执行 Task。是否继续？`))return;button.disabled=true;try{const result=await api(`/api/fit-tasks/${button.dataset.id}/retry-failed`,{method:'POST'});toast(`当前批次已新增执行 Task ${result.fit_task_id}`);await loadTasks()}catch(err){toast(err.message);button.disabled=false}})}

async function stopWholeTask(fitTaskId,count,after){if(!confirm(`确定停止该任务中 ${count} 个正在运行或等待中的目标？后续目标不会再启动，未完成节点将被回收。`))return;const result=await api(`/api/fit-tasks/${fitTaskId}/stop`,{method:'POST'});toast(result.errors?.length?`已停止 ${result.stopped.length} 个，${result.errors.length} 个未停止`:`任务已停止，共 ${result.stopped.length} 个目标`);if(after)await after()}
let pendingFailedRetry=null;
async function retryFailedTargets(fitTaskId,count,after,sourceButton=null){
  // Refine callbacks can finish while this workspace is open. Always read
  // fresh failure details instead of trusting the task-list cache.
  state.tasks=await api('/api/fit-tasks');
  const task=state.tasks.find(item=>item.fit_task_id===fitTaskId);
  if(!task){toast('没有找到当前拟合任务');return}
  const failures=task.failure_details||[];
  $('#retry-task-caption').textContent=`${task.project_name} · ${task.task_name} · ${workflowLabel(task)} · ${task.fit_task_id}`;
  $('#retry-common-instruction').textContent=task.common_instruction?.trim()||'未设置统一拟合要求';
  const unlimited=Number(task.fit_max_round)===0;
  $('#retry-round-setting').textContent=unlimited?'AI 自行决定（不设上限）':`限制总拟合轮次：${task.fit_max_round} 轮`;
  $('#retry-round-hint').textContent=unlimited?'由 Agent 判断何时停止拟合。':`所有实际 ${fitterLabel(task.data_type)} 拟合均计入，包括仲裁拟合。`;
  $('#retry-target-count').textContent=`${failures.length||Number(count)||0} 个失败目标`;
  $('#retry-target-list').innerHTML=failures.length?failures.map(item=>`<article><header><b>${esc(item.galaxy_id)}</b><span>执行 Task：${esc(item.fit_task_id)}</span></header><div><span>${item.instruction_mode==='replace'?'失败的 Refine 拟合要求':'目标特定要求'}</span><p class="${item.target_instruction?.trim()?'':'muted'}">${esc(item.target_instruction?.trim()||'无；仅使用统一拟合要求')}</p></div>${item.base_node_id?`<small>拟合起点：${esc(item.base_node_id)}</small>`:'<small>拟合起点：源数据</small>'}</article>`).join(''):'<div class="empty"><span>没有可重新拟合的失败目标</span></div>';
  $('#retry-error').textContent='';
  $('#retry-confirm-submit').disabled=!failures.length;
  pendingFailedRetry={fitTaskId,after,sourceButton};
  $('#retry-failed-dialog').showModal();
}
$('#retry-confirm-submit').onclick=async event=>{
  if(!pendingFailedRetry)return;const button=event.currentTarget;button.disabled=true;button.textContent='正在提交…';$('#retry-error').textContent='';
  try{const result=await api(`/api/fit-tasks/${pendingFailedRetry.fitTaskId}/retry-failed`,{method:'POST'});$('#retry-failed-dialog').close();toast(`已新增执行 Task ${result.fit_task_id}`);const after=pendingFailedRetry.after;pendingFailedRetry=null;if(after)await after()}
  catch(err){$('#retry-error').textContent=err.message}
  finally{button.disabled=false;button.textContent='确认重新拟合'}
};
loadTasks=async function(){
  state.tasks=await api('/api/fit-tasks');state.tasks.sort((a,b)=>taskCreatedTime(b)-taskCreatedTime(a));$('#task-empty').classList.toggle('hidden',state.tasks.length>0);$('.task-table').classList.toggle('hidden',state.tasks.length===0);
  $('#task-cards').innerHTML=state.tasks.map(t=>{const hasFailure=(t.failed_count||0)>0;const active=(t.active_count||0)>0;const expanded=state.expandedTasks.has(t.fit_task_id);const displayStatus=t.display_status||t.task_status;const detail=`<tr class="task-detail-row ${expanded?'':'hidden'}" data-task-detail="${esc(t.fit_task_id)}"><td colspan="7"><div class="task-inline-detail"><section><h3>执行记录</h3>${taskAttempts(t)}</section>${hasFailure?`<section class="task-failure-details"><div class="failure-title"><b>失败详情</b><span>${t.failed_count} 个目标</span></div>${taskFailureDetails(t)}</section>`:''}</div></td></tr>`;return `<tr class="task-row"><td><span class="eyebrow">${esc(t.project_name)}</span><b>${esc(t.task_name)}</b><small>${esc(workflowLabel(t))}</small><small>${esc(t.common_instruction||'未填写统一拟合要求')}</small></td><td><button class="link-button task-detail-toggle" data-id="${esc(t.fit_task_id)}" aria-expanded="${expanded}">${t.attempt_count||1} 个执行 Task ▾</button></td><td><b>${t.success_count||0} / ${t.target_count}</b><small>${active?`${t.active_count} 个正在执行`:hasFailure?`${t.failed_count} 个失败`:'目标完成情况'}</small></td><td><span>Accept <b>${t.accept_count||0}</b></span><span>Refine <b>${t.refine_count||0}</b></span></td><td>${statusTag(displayStatus)}</td><td>${formatTime(t.latest_activity_at||t.updated_at)}</td><td><div class="task-row-actions"><button class="secondary review-task" data-id="${esc(t.fit_task_id)}">${active?'查看进度 / 审核':'查看任务'}</button>${active?`<button class="danger-outline stop-fit-task" data-id="${esc(t.fit_task_id)}" data-count="${t.active_count}">停止任务</button>`:''}${hasFailure?`<button class="primary retry-failed-task" data-id="${esc(t.fit_task_id)}" data-count="${t.failed_count}">重试失败目标</button>`:''}${t.can_restart?`<button class="secondary restart-fit-task" data-id="${esc(t.fit_task_id)}" data-count="${t.cancelled_count}">重新开始</button>`:''}${t.can_delete?`<button class="danger-outline delete-fit-task" data-id="${esc(t.fit_task_id)}">删除任务</button>`:''}</div></td></tr>${detail}`}).join('');
  const toggle=id=>{const panel=$(`[data-task-detail="${id}"]`);if(!panel)return;const open=panel.classList.contains('hidden');panel.classList.toggle('hidden',!open);open?state.expandedTasks.add(id):state.expandedTasks.delete(id)};
  $$('.task-detail-toggle').forEach(button=>button.onclick=()=>toggle(button.dataset.id));$$('.review-task').forEach(button=>button.onclick=()=>{state.reviewTask=button.dataset.id;setView('review')});$$('.stop-fit-task').forEach(button=>button.onclick=async()=>{button.disabled=true;try{await stopWholeTask(button.dataset.id,button.dataset.count,loadTasks)}catch(err){toast(err.message);button.disabled=false}});$$('.retry-failed-task').forEach(button=>button.onclick=async()=>{try{await retryFailedTargets(button.dataset.id,button.dataset.count,loadTasks,button)}catch(err){toast(err.message)}});decorateTaskRefitButtons()
  $$('.restart-fit-task').forEach(button=>button.onclick=async()=>{
    if(!confirm(`将 ${button.dataset.count} 个已停止目标按原任务设置从源数据重新拟合。继续吗？`))return;
    button.disabled=true;
    try{
      const result=await api(`/api/fit-tasks/${encodeURIComponent(button.dataset.id)}/restart`,{method:'POST'});
      state.expandedTasks.add(button.dataset.id);
      toast(`已从头开始重新拟合 ${result.target_count} 个目标`);
      await loadTasks();
    }catch(err){toast(err.message);button.disabled=false}
  });
  $$('.delete-fit-task').forEach(button=>button.onclick=async()=>{
    if(!confirm('确定删除此拟合任务？任务将从列表隐藏，已有拟合历史和文件会保留。'))return;
    const taskId=button.dataset.id;
    button.disabled=true;
    try{
      await api(`/api/fit-tasks/${encodeURIComponent(taskId)}`,{method:'DELETE'});
      state.expandedTasks.delete(taskId);
      toast('拟合任务已删除');
      await loadTasks();
    }catch(err){toast(err.message);button.disabled=false}
  });
}

async function refreshVisibleStatus(){if(!state.me||document.hidden||state.statusPolling)return;const active=$('.view.active')?.id;state.statusPolling=true;try{if(active==='view-data'){await loadTargets(true)}else if(active==='view-tasks'){await loadTasks()}}catch(err){console.warn('状态自动刷新失败',err)}finally{state.statusPolling=false}}
function connectGlobalStatusStream(){
  if(document.hidden||!state.me)return;
  if(state.globalStatusSource&&state.globalStatusSource.readyState!==EventSource.CLOSED)return;if(state.globalStatusReconnectTimer){clearTimeout(state.globalStatusReconnectTimer);state.globalStatusReconnectTimer=null}
  const source=new EventSource('/api/live/fit-status/stream');state.globalStatusSource=source;
  source.addEventListener('status',event=>{if(state.globalStatusSource!==source)return;const payload=JSON.parse(event.data);if(state.globalStatusRevision&&state.globalStatusRevision!==payload.revision)refreshVisibleStatus();state.globalReconnectDelay=2500;state.globalStatusRevision=payload.revision});
  source.onerror=()=>{if(state.globalStatusSource!==source)return;source.close();state.globalStatusSource=null;state.globalStatusReconnectTimer=setTimeout(connectGlobalStatusStream,state.globalReconnectDelay||2500);state.globalReconnectDelay=Math.min(60000,(state.globalReconnectDelay||2500)*2)};
}
setInterval(refreshVisibleStatus,30000);document.addEventListener('visibilitychange',()=>{
  if(document.hidden){state.globalStatusSource?.close();state.globalStatusSource=null;return}
  connectGlobalStatusStream();refreshVisibleStatus()
});window.addEventListener('focus',()=>{connectGlobalStatusStream();refreshVisibleStatus()});
function fitterLabel(dataType){return dataType==='multi_band'?'GalfitS':'GALFIT'}
function activityKey(){return `${state.reviewTask||''}::${state.reviewTarget||''}`}
function renderTargetActivity(serviceError=''){
  const key=activityKey();const events=state.activityEvents.get(key)||[];const target=state.currentReview;const list=$('#task-activity-list');const current=$('#activity-current-stage');
  if(!target){current.textContent='—';list.innerHTML='<p class="muted">选择目标后显示拟合操作</p>';return}
  const labels={Pending:'等待调度',Running:'拟合流程运行中',Success:'拟合已完成',Failed:'拟合失败',CancelRequested:'正在停止',Cancelled:'拟合已停止'};current.textContent=labels[target.fitting_status]||target.fitting_status||'—';list.innerHTML=serviceError?`<p class="activity-error">${esc(serviceError)}</p>`:`<p class="muted">${esc(labels[target.fitting_status]||'暂无操作记录')}</p>`
  const live=state.activityConnected?'SSE 实时':'SSE 连接中';
  const terminal=new Set(['Success','Failed','Cancelled']);
  if(events.length){current.textContent=terminal.has(target.fitting_status)?(labels[target.fitting_status]||target.fitting_status):`${live} · ${events.at(-1).label}`;list.innerHTML=[...events].reverse().map((event,index)=>{const interrupted=target.fitting_status==='Cancelled'&&event.label==='工具返回错误'&&String(event.detail||'').includes('Connection closed');const label=interrupted?'停止任务时已中断当前工具':event.label;return `<article class="activity-item ${index===0?'current':''}"><i></i><div><div class="activity-title"><b>${esc(label)}</b><span>${esc(event.source||'System')} · ${esc(event.event_type||'event')} · #${esc(event.sequence)}</span></div>${event.detail?`<p>${esc(event.detail)}</p>`:''}<time>${formatTime(event.created_at)}</time></div></article>`}).join('');return}
  current.textContent=labels[target.fitting_status]||target.fitting_status||'—';list.innerHTML=serviceError?`<p class="activity-error">${esc(serviceError)}</p>`:`<p class="muted">${esc(labels[target.fitting_status]||'暂无操作记录')}</p>`
}
async function loadTargetActivity(force=false){
  if(!state.reviewTask||!state.reviewTarget)return;const key=activityKey();const after=force?0:(state.activityCursors.get(key)||0);
  try{const result=await api(`/api/fit-tasks/${state.reviewTask}/targets/${encodeURIComponent(state.reviewTarget)}/activity?after=${after}`);const previousCommunication=state.activityCommunicationIds.get(key);if(previousCommunication&&result.communication_task_id&&previousCommunication!==result.communication_task_id&&!force){state.activityCursors.delete(key);state.activityEvents.delete(key);state.activityCommunicationIds.set(key,result.communication_task_id);return loadTargetActivity(true)}state.activityCommunicationIds.set(key,result.communication_task_id||'');const existing=force?[]:(state.activityEvents.get(key)||[]);const merged=[...existing,...(result.events||[])].filter((event,index,rows)=>rows.findIndex(item=>item.sequence===event.sequence)===index).slice(-500);state.activityEvents.set(key,merged);state.activityCursors.set(key,result.next_offset||after);renderTargetActivity(result.service_error||'')}catch(err){renderTargetActivity(err.message)}
}

function closeActivityStream(){if(state.activitySource){state.activitySource.close();state.activitySource=null}if(state.activityReconnectTimer){clearTimeout(state.activityReconnectTimer);state.activityReconnectTimer=null}state.activityStreamKey=null;state.activityConnected=false}
function closeTaskStatusStream(){if(state.taskStatusSource){state.taskStatusSource.close();state.taskStatusSource=null}state.taskStatusStreamId=null;state.taskStatusRevision=null}
function closeReviewStreams(){selectionVersion++;closeActivityStream();closeTaskStatusStream()}
function mergeActivityEvent(payload){
  const key=activityKey();if(!key||key!==state.activityStreamKey)return;const existing=state.activityEvents.get(key)||[];
  const sequence=Number(payload.sequence)||0;const acknowledged=state.reviewAcknowledgedActivity.get(key)||0;
  const merged=[...existing,payload].filter((event,index,rows)=>rows.findIndex(item=>item.sequence===event.sequence&&item.communication_task_id===event.communication_task_id)===index).slice(-500);
  state.activityEvents.set(key,merged);state.activityCursors.set(key,Math.max(state.activityCursors.get(key)||0,sequence));if(payload.communication_task_id)state.activityCommunicationIds.set(key,payload.communication_task_id);
  if(sequence>acknowledged&&['fit_round_finished','local_platform.files_copied'].includes(payload.event_type))notifyCurrentReviewUpdate(state.reviewTarget);
  renderTargetActivity()
}
function connectTargetActivity(force=false){
  if(!state.reviewTask||!state.reviewTarget||$('.view.active')?.id!=='view-review')return;const key=activityKey();
  if(!force&&state.activitySource&&state.activityStreamKey===key&&state.activitySource.readyState!==EventSource.CLOSED)return;
  closeActivityStream();state.activityStreamKey=key;const after=force?0:(state.activityCursors.get(key)||0);
  const source=new EventSource(`/api/fit-tasks/${encodeURIComponent(state.reviewTask)}/targets/${encodeURIComponent(state.reviewTarget)}/activity/stream?after=${after}`);state.activitySource=source;
  source.onopen=()=>{if(state.activitySource===source&&state.activityStreamKey===key){state.activityConnected=true;renderTargetActivity()}};
  source.addEventListener('snapshot',event=>{if(state.activityStreamKey!==key)return;const payload=JSON.parse(event.data);state.activityCommunicationIds.set(key,payload.communication_task_id||'');renderTargetActivity()});
  source.addEventListener('reset',event=>{if(state.activityStreamKey!==key)return;const payload=JSON.parse(event.data);const previous=state.activityCommunicationIds.get(key);if(previous&&previous!==payload.communication_task_id){state.activityEvents.delete(key);state.activityCursors.delete(key);state.reviewAcknowledgedActivity.delete(key)}state.activityCommunicationIds.set(key,payload.communication_task_id||'');renderTargetActivity()});
  source.addEventListener('activity',event=>{if(state.activityStreamKey===key)mergeActivityEvent(JSON.parse(event.data))});
  source.addEventListener('service_error',event=>{if(state.activityStreamKey===key)renderTargetActivity(JSON.parse(event.data).message||'实时连接暂时中断')});
  source.addEventListener('terminal',event=>{if(state.activityStreamKey!==key)return;mergeActivityEvent(JSON.parse(event.data));state.activityConnected=false;source.close();if(state.activitySource===source)state.activitySource=null;loadTargetActivity().catch(()=>{})});
  source.onerror=()=>{if(state.activitySource!==source||state.activityStreamKey!==key)return;state.activityConnected=false;source.close();state.activitySource=null;renderTargetActivity('SSE 实时连接暂时中断');loadTargetActivity().catch(()=>{});state.activityReconnectTimer=setTimeout(()=>connectTargetActivity(true),2500)};
}
function reviewUpdateKey(galaxyId=state.reviewTarget){return `${state.reviewTask||''}::${galaxyId||''}`}
function markReviewUpdate(galaxyId=state.reviewTarget){if(!galaxyId)return false;const key=reviewUpdateKey(galaxyId);const isNew=!state.newResultTargets.has(key);state.newResultTargets.add(key);if(galaxyId===state.reviewTarget)renderReviewUpdateIndicator();return isNew}
function notifyCurrentReviewUpdate(galaxyId=state.reviewTarget){if(!galaxyId||galaxyId!==state.reviewTarget)return false;const isNew=markReviewUpdate(galaxyId);if(isNew)toast('当前星系有新结果，可点击“有新结果”载入');return isNew}
function clearReviewUpdate(galaxyId=state.reviewTarget){const key=reviewUpdateKey(galaxyId);state.newResultTargets.delete(key);state.reviewAcknowledgedActivity.set(key,state.activityCursors.get(key)||0);renderReviewUpdateIndicator()}
function renderReviewUpdateIndicator(){const indicator=$('#review-update-indicator');if(!indicator)return;indicator.classList.toggle('hidden',!state.newResultTargets.has(reviewUpdateKey()))}
function reviewIsEditing(){return !!document.activeElement?.matches('#message-input,#refine-instruction,input,textarea')}
function reviewUiSnapshot(){
  const scroll={};['#messages','#review-text','#review-files','.preview-stage','#task-activity-list'].forEach(selector=>{const element=$(selector);if(element)scroll[selector]={top:element.scrollTop,left:element.scrollLeft}});
  return {taskId:state.reviewTask,galaxyId:state.reviewTarget,nodeId:state.viewNode?.node_id||null,tab:state.reviewTab||'fit',artifact:state.reviewArtifact?{...state.reviewArtifact}:null,refineInstruction:$('#refine-instruction')?.value??'',messageInput:$('#message-input')?.value??'',scroll};
}
function restoreReviewUi(snapshot){
  if(!snapshot||state.reviewTask!==snapshot.taskId||state.reviewTarget!==snapshot.galaxyId)return;
  const refine=$('#refine-instruction');if(refine)refine.value=snapshot.refineInstruction;
  const message=$('#message-input');if(message)message.value=snapshot.messageInput;
  Object.entries(snapshot.scroll||{}).forEach(([selector,position])=>{const element=$(selector);if(element){element.scrollTop=position.top;element.scrollLeft=position.left}});
}
async function refreshReviewWorkspace({manual=false}={}){
  if(state.reviewRefreshPromise)return state.reviewRefreshPromise;
  if(!manual&&reviewIsEditing()){markReviewUpdate();return false}
  const snapshot=reviewUiSnapshot();clearReviewUpdate(snapshot.galaxyId);const button=$('#review-refresh');if(button){button.disabled=true;button.classList.add('refreshing')}
  const run=(async()=>{try{await loadReviewDetail({preserve:snapshot});requestAnimationFrame(()=>restoreReviewUi(snapshot));if(manual)toast('已刷新当前星系结果');return true}catch(err){markReviewUpdate(snapshot.galaxyId);if(manual)toast(err.message);else console.warn('SSE 终态刷新失败',err);return false}finally{if(button){button.disabled=false;button.classList.remove('refreshing')}}})();
  state.reviewRefreshPromise=run;try{return await run}finally{if(state.reviewRefreshPromise===run)state.reviewRefreshPromise=null}
}
function reviewExecutionProgressText(target){
  if(target.fitting_status==='Pending')return '等待执行';
  if(target.fitting_status==='CancelRequested')return '正在停止';
  if(target.fitting_status==='Failed')return '拟合失败';
  if(target.fitting_status==='Cancelled')return '拟合已停止';
  if(target.execution_current_round)return `本次第 ${target.execution_current_round} 轮`;
  if(target.execution_completed_rounds)return `本次已完成 ${target.execution_completed_rounds} 轮`;
  return target.fitting_status==='Success'?'拟合成功':'正在执行拟合';
}
function connectTaskStatusStream(){
  if(!state.reviewTask||$('.view.active')?.id!=='view-review')return;if(state.taskStatusSource&&state.taskStatusStreamId===state.reviewTask&&state.taskStatusSource.readyState!==EventSource.CLOSED)return;
  closeTaskStatusStream();const taskId=state.reviewTask;state.taskStatusStreamId=taskId;const source=new EventSource(`/api/fit-tasks/${encodeURIComponent(taskId)}/status/stream`);state.taskStatusSource=source;
  source.addEventListener('status',event=>{
    if(state.taskStatusSource!==source||state.reviewTask!==taskId)return;
    const payload=JSON.parse(event.data);
    const targets=new Map((state.reviewData?.targets||[]).map(target=>[target.galaxy_id,target]));
    for(const update of payload.targets||[]){
      const target=targets.get(update.galaxy_id);
      if(!target)continue;
      const previousStatus=target.fitting_status;
      Object.assign(target,update);
      const row=$(`.review-target-item[data-target="${CSS.escape(target.galaxy_id)}"]`);
      const caption=row?.querySelector('.review-target-caption');
      const stillRunning=isActiveFitStatus(target.fitting_status);
      const wasRunning=isActiveFitStatus(previousStatus);
      if(caption&&(stillRunning||wasRunning))caption.textContent=reviewExecutionProgressText(target);
      const badge=row?.querySelector('.tag');
      if(badge&&previousStatus!==target.fitting_status)badge.outerHTML=statusTag(target.fitting_status);
      if(['Success','Failed','Cancelled'].includes(target.fitting_status)&&previousStatus!==target.fitting_status){
        notifyCurrentReviewUpdate(target.galaxy_id);
        if(target.galaxy_id===state.reviewTarget)renderTargetActivity();
      }
    }
    state.taskStatusRevision=payload.revision;
  });
  source.onerror=()=>{if(state.taskStatusSource!==source||state.reviewTask!==taskId)return;source.close();state.taskStatusSource=null;setTimeout(()=>{if(state.reviewTask===taskId)connectTaskStatusStream()},2500)};
}

async function loadReviewTasks(){
  state.tasks=await api('/api/fit-tasks');
  state.tasks.sort((a,b)=>taskCreatedTime(b)-taskCreatedTime(a));
  const reviewable=state.tasks;
  const select=$('#review-task-select');
  select.innerHTML=reviewable.map(task=>`<option value="${task.fit_task_id}">${esc(task.project_name)} · ${esc(task.task_name)} · ${esc(task.fit_task_id)}</option>`).join('');
  if(!reviewable.length){$('#review-task-meta').textContent='暂无拟合任务';return}
  if(!state.reviewTask||!reviewable.some(task=>task.fit_task_id===state.reviewTask))state.reviewTask=reviewable[0].fit_task_id;
  select.value=state.reviewTask;
  select.onchange=()=>{closeReviewStreams();state.reviewTask=select.value;state.reviewTarget=null;state.viewNode=null;state.reviewArtifact=null;state.reviewTab='fit';state.preparedReviewTask=null;state.preparedReviewContext=null;state.conversationId=null;state.conversationReady=false;state.reviewData=null;$('#messages').innerHTML='<div class="muted">当前任务还没有对话记录</div>';loadReviewDetail()};
  await loadReviewDetail();
}
function reviewDetailUrl(task,galaxy){
  const params=new URLSearchParams({compact:'true'});
  if(galaxy)params.set('focus',galaxy);
  return '/api/fit-tasks/'+encodeURIComponent(task)+'?'+params;
}
let selectionVersion=0;
async function loadReviewDetail(options={}){
  const requestedTask=state.reviewTask;
  if(state.reviewData?.task?.fit_task_id!==requestedTask){state.conversationId=null;state.conversationReady=false;$('#messages').innerHTML='<div class="muted">当前任务还没有对话记录</div>'}
  const version=++selectionVersion;
  const data=await api(reviewDetailUrl(requestedTask,state.reviewTarget));
  if(state.reviewTask!==requestedTask||version!==selectionVersion)return;
  state.reviewData=data;state.conversationId=data.task.conversation_id;
  $('#activity-fitter').textContent=fitterLabel(data.task.data_type);
  $('#review-task-meta').textContent=`${data.task.target_count} 个目标 · ${workflowLabel(data.task)} · ${data.task.data_type} · ${data.task.fit_task_id}`;
  const fitCounts={Pending:0,Running:0,Finalizing:0,Success:0,Failed:0,Cancelled:0};const reviewCounts={Unreviewed:0,Accept:0,Refine:0};
  data.targets.forEach(target=>{const status=target.fitting_status;fitCounts[status]=(fitCounts[status]||0)+1;if(target.node)reviewCounts[target.review_status||'Unreviewed']++});
  const reviewed=reviewCounts.Accept+reviewCounts.Refine;const active=(fitCounts.Pending||0)+(fitCounts.Running||0)+(fitCounts.Finalizing||0)+(fitCounts.CancelRequested||0);
  const runningCount=(fitCounts.Pending||0)+(fitCounts.Running||0)+(fitCounts.Finalizing||0)+(fitCounts.CancelRequested||0);
  $('#review-stats').innerHTML=`<span class="stat">总目标 <b>${data.targets.length}</b></span><span class="stat">运行中 <b>${runningCount}</b></span><span class="stat">成功 <b>${fitCounts.Success||0}</b></span><span class="stat">失败 <b>${fitCounts.Failed||0}</b></span><span class="stat">未审核 <b>${reviewCounts.Unreviewed}</b></span><span class="stat accept">Accept <b>${reviewCounts.Accept}</b></span><span class="stat refine">Refine <b>${reviewCounts.Refine}</b></span>`;
  const reviewableCount=data.targets.filter(target=>!!target.node).length;$('#review-progress').textContent=`${reviewed} / ${reviewableCount} 已审核`;
  const stopButton=$('#workspace-stop-task');stopButton.classList.toggle('hidden',!active);stopButton.dataset.count=active;
  const retryButton=$('#workspace-retry-failed');retryButton.classList.toggle('hidden',!(fitCounts.Failed||0));retryButton.dataset.count=fitCounts.Failed||0;
  $('#review-target-list').innerHTML=data.targets.map(target=>{const aiRecommended=!!target.node&&target.node.node_id===target.ai_selected_node_id;const status=target.fitting_status;const activeStatus=isActiveFitStatus(status);const nodeText=activeStatus?reviewExecutionProgressText(target):(target.node?.display_name?`第 ${target.node.display_name} 轮`:(status==='Failed'?'拟合失败':status==='Cancelled'?'拟合已停止':'等待执行'));const error=status==='Failed'&&target.error_message?`<small class="target-error-summary">${esc(target.error_message.slice(0,90))}</small>`:'';return `<button class="review-target-item ${state.reviewTarget===target.galaxy_id?'active':''}" data-target="${esc(target.galaxy_id)}"><span class="galaxy-thumb"></span><span class="grow"><b>${esc(target.display_name)}</b><small class="review-target-caption">${esc(nodeText)}${!activeStatus&&aiRecommended?' · ★ AI 推荐':''}</small>${error}</span>${statusTag(target.fitting_status==='Success'&&target.node?(target.review_status||'Unreviewed'):status)}</button>`}).join('');
  $$('.review-target-item').forEach(button=>button.onclick=()=>selectReviewTarget(button.dataset.target));
  const first=data.targets.find(target=>target.galaxy_id===state.reviewTarget)||data.targets.find(target=>target.node)||data.targets[0];
  if(first)await selectReviewTarget(first.galaxy_id,false);
  if(options.preserve?.nodeId&&state.currentReview?.nodes?.some(node=>node.node_id===options.preserve.nodeId)){
    const select=$('#review-node-select');select.value=options.preserve.nodeId;state.viewNode=state.currentReview.nodes.find(node=>node.node_id===options.preserve.nodeId)||state.viewNode;state.reviewArtifact=options.preserve.artifact||state.reviewArtifact;renderReviewNode();await showReviewTab(options.preserve.tab||state.reviewTab||'fit');
  }
  renderReviewUpdateIndicator();connectTaskStatusStream();
  const conversationKey=`${data.task.fit_task_id}:${state.currentReview?.galaxy_id||''}`;
  if(state.preparedReviewContext===conversationKey)await loadMessages();else await prepareReviewConversation();
}
function nodeStatusBadges(target,nodeId){const badges=[];if(nodeId&&nodeId===target?.ai_selected_node_id)badges.push('<span class="node-badge ai">★ AI 推荐</span>');if(nodeId&&nodeId===target?.review_result_node_id)badges.push('<span class="node-badge current">当前审核</span>');if(nodeId&&nodeId===target?.accepted_node_id)badges.push('<span class="node-badge accepted">✓ 已接受</span>');return badges.join('')}
function nodeExecutionGroups(nodes){
  const ordered=[...(nodes||[])].sort((a,b)=>String(a.created_at||'').localeCompare(String(b.created_at||''))||(a.round_index-b.round_index)||(a.child_index-b.child_index)||a.node_id.localeCompare(b.node_id));
  const groups=[];const byTask=new Map();
  ordered.forEach(node=>{
    const taskId=node.fit_task_id||node.instruction_snapshot?.fit_task_id||'legacy';
    let group=byTask.get(taskId);
    if(!group){group={taskId,nodes:[],taskName:node.instruction_snapshot?.task_name||'',executionIndex:node.fit_execution||groups.length+1};byTask.set(taskId,group);groups.push(group)}
    group.nodes.push(node);
  });
  groups.forEach((group,groupIndex)=>group.nodes.forEach(node=>{node._executionIndex=node.fit_execution||group.executionIndex||groupIndex+1;node._executionRound=node.round_index||1}));
  return groups;
}
function nodeExecutionLabel(node){return node?(node.display_label||`第 ${node._executionIndex||node.fit_execution||1} 次拟合 · 第 ${node._executionRound||node.round_index||1} 轮`):''}
function groupedNodeOptions(nodes,{continueLabel=false}={}){
  return nodeExecutionGroups(nodes).map(group=>{
    const first=group.nodes[0];const groupLabel=`第 ${first._executionIndex} 次拟合${group.taskName?` · ${group.taskName}`:''}`;
    const options=group.nodes.map(node=>{const branch=node.round_branch?` · 分支 ${node.round_branch}`:'';const label=`第 ${node.round_index} 轮${branch}${node.result_summary?.galfits_stage?" · "+node.result_summary.galfits_stage:""}`;return `<option value="${esc(node.node_id)}">${continueLabel?'从 ':''}${esc(label)}${continueLabel?' 继续':''}</option>`}).join('');
    return `<optgroup label="${esc(groupLabel)}">${options}</optgroup>`;
  }).join('');
}
function reviewNodeSequence(){return nodeExecutionGroups(state.currentReview?.nodes||[]).flatMap(group=>group.nodes)}
function selectReviewNode(nodeId){
  const nodes=reviewNodeSequence();const node=nodes.find(item=>item.node_id===nodeId);if(!node)return;
  const select=$('#review-node-select');select.value=node.node_id;state.reviewArtifact=null;state.viewNode=node;
  const base=$('#refine-base-node');if(base)base.value=node.node_id;updateRefineBaseHint();renderReviewNode();showReviewTab('fit')
}
function stepReviewNode(offset){const nodes=reviewNodeSequence();const index=nodes.findIndex(node=>node.node_id===state.viewNode?.node_id);const next=nodes[index+offset];if(next)selectReviewNode(next.node_id)}
function populateRefineBaseNodes(nodes,preferredNodeId){
  const select=$('#refine-base-node');if(!select)return;
  const previous=select.value;
  select.innerHTML=`<option value="__source__">从头重新拟合（源数据）</option>${groupedNodeOptions(nodes,{continueLabel:true})}`;
  const wanted=preferredNodeId||previous;
  select.value=nodes.some(node=>node.node_id===wanted)?wanted:'__source__';
  updateRefineBaseHint();
}
function updateRefineBaseHint(){
  const select=$('#refine-base-node');const hint=$('#refine-base-hint');if(!select||!hint)return;
  if(select.value==='__source__'){hint.textContent='将从源数据重新开始，创建一条独立拟合分支（新节点为第 1 轮）。';return}
  const node=(state.currentReview?.nodes||[]).find(item=>item.node_id===select.value);
  hint.textContent=node?`将以${nodeExecutionLabel(node)}（${node.node_id}）的配置为参考，创建新的拟合分支。`:'请选择一个成功节点作为拟合起点。';
}
async function selectReviewTarget(galaxyId,reloadMessages=true){
  const version=++selectionVersion;
  const data=state.reviewData,task=state.reviewTask;
  const pending=data.targets.find(item=>item.galaxy_id===galaxyId);
  if(!pending)return;
  if(pending.detail_pending){
    try{
      const response=await api(reviewDetailUrl(task,galaxyId));
      if(version!==selectionVersion||data!==state.reviewData||task!==state.reviewTask)return;
      const detail=response.targets.find(item=>item.galaxy_id===galaxyId);
      if(!detail||detail.detail_pending)throw new Error('目标数据已变化，请刷新任务');
      Object.assign(pending,detail,{detail_pending:false});
    }catch(error){if(version===selectionVersion)toast(error.message);return}
  }
  if(state.reviewTarget&&state.reviewTarget!==galaxyId)state.reviewArtifact=null;
  state.reviewTarget=galaxyId;const target=state.reviewData.targets.find(item=>item.galaxy_id===galaxyId);state.currentReview=target;
  $$('.review-target-item').forEach(button=>button.classList.toggle('active',button.dataset.target===galaxyId));
  $('#review-target-title').textContent=target.display_name;
  renderReviewUpdateIndicator();
  const nodes=target.nodes||[];const executionGroups=nodeExecutionGroups(nodes);const latestNode=executionGroups.at(-1)?.nodes.at(-1);const selectedId=target.review_result_node_id||target.node?.node_id||latestNode?.node_id;
  const select=$('#review-node-select');
  select.innerHTML=nodes.length?groupedNodeOptions(nodes):'<option value="">暂无成功节点</option>';
  select.disabled=!nodes.length;select.value=nodes.some(node=>node.node_id===selectedId)?selectedId:(latestNode?.node_id||'');
  state.viewNode=nodes.find(node=>node.node_id===select.value)||target.node||null;
  populateRefineBaseNodes(nodes,state.viewNode?.node_id);
  select.onchange=()=>selectReviewNode(select.value);
  const activeStatuses=new Set(['Pending','Running','CancelRequested']);const targetActive=activeStatuses.has(target.fitting_status);
  $$('[data-decision]').forEach(button=>button.classList.toggle('active',!targetActive&&button.dataset.decision===(target.review_status||'')));
  const reviewable=!!state.viewNode&&!targetActive&&!target.read_only;$$('[data-decision]').forEach(button=>button.disabled=!reviewable);$('.decision').classList.toggle('is-disabled',!reviewable);
  $('.decision h3').textContent=target.read_only?'历史结果 · 仅查看':'结果标记';
  const nextTab=reloadMessages?'fit':(state.reviewTab||'fit');$('#refine-instruction').value=target.refine_instruction||'';syncRefinePanel();syncCurrentRefitSubmissionState();renderReviewNode();await showReviewTab(nextTab);connectTargetActivity();
  if(reloadMessages){const contextKey=`${state.reviewTask}:${galaxyId}`;if(state.preparedReviewContext===contextKey)await loadMessages();else await prepareReviewConversation()}
}
function renderReviewNode(){
  const target=state.currentReview;const node=state.viewNode;const summary=node?.result_summary||{};
  $('[data-result-tab="summary"]').textContent=node?.data_type==='multi_band'?'GalfitS 摘要':'summary.md';
  const existingInstruction=$('.review-instruction-audit');if(existingInstruction?.open)state.reviewInstructionOpen=true;
  updateRefineBaseHint();
  $('#review-node-badges').innerHTML=nodeStatusBadges(target,node?.node_id);
  $('#review-node-id').textContent=node?(node.display_label||node.node_id):'尚未选择结果节点';
  $('#review-node-id').title=node?.node_id?`节点 ID：${node.node_id}`:'';
  const sequence=reviewNodeSequence();const nodeIndex=sequence.findIndex(item=>item.node_id===node?.node_id);
  $('#review-prev-node').disabled=nodeIndex<=0;$('#review-next-node').disabled=nodeIndex<0||nodeIndex>=sequence.length-1;
  const targets=state.reviewData?.targets||[];const targetIndex=targets.findIndex(item=>item.galaxy_id===state.reviewTarget);$('#review-next-target').disabled=targetIndex<0||targetIndex>=targets.length-1;
  const changed=!!node&&!target?.read_only&&node.node_id!==target?.review_result_node_id;$('#set-review-node').classList.toggle('hidden',!changed);$('#set-review-node').disabled=!changed;
  const aiDifferent=target?.ai_selected_node_id&&target.ai_selected_node_id!==node?.node_id?`<span>AI 推荐节点 <b>${esc(target.ai_selected_node_id)}</b></span>`:'';
  $('#result-meta').innerHTML=node?`<span class="result-node-meta">节点 <small>${esc(node.node_id)}</small></span><span>Reduced χ² <b>${formatMetric(summary.reduced_chisq??summary.chi2_nu)}</b></span><span>BIC <b>${formatMetric(summary.bic_eff??summary.bic)}</b></span>${aiDifferent}<details class="review-instruction-audit" ${state.reviewInstructionOpen?'open':''}><summary><span class="show-label">▸ 查看本轮拟合要求</span><span class="hide-label">▾ 收起本轮拟合要求</span></summary>${instructionSnapshotHtml(node.instruction_snapshot,true)}</details>`:'';
  if(node?.data_type==='multi_band'){
    if(summary.galfits_stage)$('#result-meta').insertAdjacentHTML('afterbegin',`<span>拟合阶段 <b>${esc(summary.galfits_stage)}</b></span>`);
    const bands=Object.entries(summary.per_band_chisq||{});
    if(bands.length){
      const metrics=bands.map(([band,value])=>`${esc(band)} <b>${formatMetric(value)}</b>`).join(' · ');
      $('#result-meta').insertAdjacentHTML('beforeend',`<span>逐波段约化 χ² · ${metrics}</span>`);
    }
    if(node.fit_type==='human'){
      $('#result-meta').insertAdjacentHTML('beforeend','<span class="muted">按 .lyric 单轮拟合 · 文字说明为任务记录</span>');
    }
  }
  const instructionDetails=$('.review-instruction-audit');if(instructionDetails)instructionDetails.ontoggle=()=>{state.reviewInstructionOpen=instructionDetails.open};
}
$('#review-prev-node').onclick=()=>stepReviewNode(-1);
$('#review-next-node').onclick=()=>stepReviewNode(1);
$('#review-next-target').onclick=()=>{const targets=state.reviewData?.targets||[];const index=targets.findIndex(item=>item.galaxy_id===state.reviewTarget);if(targets[index+1])selectReviewTarget(targets[index+1].galaxy_id)};
$('#set-review-node').onclick=async()=>{const node=state.viewNode;if(!node||!state.currentReview)return;await api(`/api/fit-tasks/${state.reviewTask}/targets/${state.reviewTarget}/select-node`,{method:'POST',headers:{'content-type':'application/json'},body:JSON.stringify({node_id:node.node_id})});toast('已设置为最佳拟合节点');await loadReviewDetail()};
$('#review-update-indicator').onclick=()=>refreshReviewWorkspace({manual:true});
$$('[data-result-tab]').forEach(button=>button.onclick=()=>showReviewTab(button.dataset.resultTab));
$$('[data-decision]').forEach(b=>b.onclick=async()=>{if(!state.currentReview)return;await api(`/api/fit-tasks/${state.reviewTask}/targets/${state.reviewTarget}/review`,{method:'POST',headers:{'content-type':'application/json'},body:JSON.stringify({decision:b.dataset.decision})});toast(`已标记为 ${b.dataset.decision}`);await loadReviewDetail()});
async function prepareReviewConversation(silent=false){const taskId=state.reviewTask;const galaxyId=state.currentReview?.galaxy_id||'';const preparingKey=`${taskId}:${galaxyId}`;if(state.conversationPreparing&&state.conversationPreparingTask===preparingKey)return state.conversationPreparing;const run=async()=>{const status=$('#chat-ready-status');if(state.reviewTask===taskId&&state.currentReview?.galaxy_id===galaxyId){status.textContent='AI 准备中…';status.className='chat-ready-status preparing';status.title='';state.conversationReady=false}try{const query=galaxyId?`?galaxy_id=${encodeURIComponent(galaxyId)}`:'';const result=await api(`/api/fit-tasks/${taskId}/conversation/prepare${query}`,{method:'POST'});if(state.reviewTask!==taskId||state.currentReview?.galaxy_id!==galaxyId)return false;state.conversationId=result.conversation_id;state.conversationReady=!!result.ready;status.textContent=result.ready?'AI 已就绪':'上下文已整理';status.className=`chat-ready-status ${result.ready?'ready':'warning'}`;if(result.ready){state.preparedReviewTask=result.fit_task_id;state.preparedReviewContext=preparingKey}if(!result.ready&&result.error)status.title=result.error;if(!silent)await loadMessages(taskId,result.conversation_id,galaxyId);return !!result.ready}catch(err){if(state.reviewTask===taskId&&state.currentReview?.galaxy_id===galaxyId){status.textContent='AI 暂不可用';status.className='chat-ready-status warning';status.title=err.message}return false}};const promise=run();state.conversationPreparing=promise;state.conversationPreparingTask=preparingKey;try{return await promise}finally{if(state.conversationPreparing===promise){state.conversationPreparing=null;state.conversationPreparingTask=null}}}
async function loadMessages(expectedTask=state.reviewTask,conversationId=null,expectedGalaxy=state.currentReview?.galaxy_id||''){const id=conversationId||state.conversationId||state.reviewData?.task?.conversation_id;if(!id){if(state.reviewTask===expectedTask)$('#messages').innerHTML='<div class="muted">当前星系还没有对话记录</div>';return}const query=expectedGalaxy?`?galaxy_id=${encodeURIComponent(expectedGalaxy)}`:'';const rows=await api(`/api/conversations/${id}/messages${query}`);if(state.reviewTask!==expectedTask||state.conversationId!==id||state.currentReview?.galaxy_id!==expectedGalaxy)return;$('#messages').innerHTML=rows.length?rows.map(messageHtml).join(''):'<div class="muted">当前星系还没有对话记录</div>';$('#messages').scrollTop=$('#messages').scrollHeight}
function messageHtml(m){const content=m.role==='assistant'?renderMarkdown(m.content):esc(m.content).replace(/\n/g,'<br>');return `<div class="message ${m.role}">${content}</div>`}
$('#history-open').onclick=()=>state.reviewTarget&&openHistory(state.reviewData.task.project_id,state.reviewTarget,!state.currentReview?.read_only,state.currentReview);
$('#workspace-stop-task').onclick=async event=>{const button=event.currentTarget;button.disabled=true;try{await stopWholeTask(state.reviewTask,button.dataset.count,loadReviewDetail)}catch(err){toast(err.message);button.disabled=false}};
$('#workspace-retry-failed').onclick=async event=>{const button=event.currentTarget;try{await retryFailedTargets(state.reviewTask,button.dataset.count,async()=>{await loadReviewTasks();await loadReviewDetail()},button)}catch(err){toast(err.message)}};

function reviewImageUrl(url){
  return url&&url.includes('/nodes/')&&url.includes('/artifacts/')?url+'?preview=true':url;
}

function mountResultGallery(container,node){
  const pictures=node?.result_images;
  if(!pictures?.length)return false;
  const components=pictures.filter(pic=>pic.kind==='component');
  const gallery=document.createElement('div');
  gallery.className='fit-gallery';
  gallery.innerHTML='<div class="fit-picture-tabs" role="group" aria-label="拟合图片"></div><div class="fit-pictures"></div>';
  const tabs=gallery.firstElementChild, body=gallery.lastElementChild;
  const choices=components.length?[null,...pictures]:pictures;
  let generation=0;
  const warmed=new Set();
  async function warmOtherTabs(current,version){
    if(!container.classList.contains('preview-stage')||navigator.connection?.saveData)return;
    for(const pic of pictures){
      if(version!==generation||!gallery.isConnected||document.hidden)return;
      if(warmed.has(pic.url)||current.includes(pic)||pic.kind==='other')continue;
      const preload=new Image();
      preload.fetchPriority='low';
      preload.src=reviewImageUrl(pic.url);
      try{await preload.decode();warmed.add(pic.url)}catch{}
    }
  }
  function select(index){
    const version=++generation;
    const selected=choices[index];
    const visible=selected?[selected]:components;
    Array.from(tabs.children).forEach((button,i)=>button.setAttribute('aria-pressed',String(i===index)));
    body.classList.toggle('grid-pictures',visible.length>1);
    body.replaceChildren();
    body.scrollTop=0;
    for(const pic of visible){
      const card=document.createElement('div');
      card.className='fit-picture';
      const title=[node.display_name||node.galaxy_id,'第 '+node.round_index+' 轮',node.result_summary?.galfits_stage,pic.label].filter(Boolean).join(' · ');
      card.innerHTML=`<button type="button" class="fit-enlarge" title="点击放大" aria-label="放大 ${esc(pic.label)}"><img alt="${esc(pic.label)}"></button>
        <div><button type="button" class="fit-caption">${esc(pic.label)} · ⛶ 放大</button><a href="${esc(pic.url)}?download=1" download="${esc(pic.name)}">下载</a></div>`;
      const img=card.querySelector('img');
      img.decoding='async';
      img.fetchPriority='high';
      img.alt='加载中 · '+pic.label;
      img.onload=()=>{
        img.alt=pic.label;
        warmed.add(pic.url);
        if(visible.length===1)warmOtherTabs(visible,version);
      };
      img.onerror=()=>{
        img.onerror=()=>{img.alt='图片加载失败 · '+pic.name};
        img.src=pic.url;
      };
      img.src=reviewImageUrl(pic.url);
      card.querySelectorAll('button').forEach(button=>button.onclick=()=>openImageModal(pic.url,title,img.naturalWidth?img.getAttribute('src'):''));
      body.append(card);
    }
  }
  choices.forEach((pic,i)=>{
    const button=document.createElement('button');
    button.type='button';
    button.textContent=pic?pic.label:'全部成分 ('+components.length+')';
    button.title=pic?pic.name:'并排查看所有成分';
    button.onclick=()=>select(i);
    tabs.append(button);
  });
  tabs.hidden=choices.length===1;
  select(0);
  container.append(gallery);
  return true;
}

function mountHistoryGallery(panel,node){
  const preview=panel.querySelector('.node-preview');
  if(preview&&node.result_images?.length){
    preview.replaceChildren();
    mountResultGallery(preview,node);
  }
}

function nodeFiles(node,includeFitImage=node?.data_type==="multi_band"){const files=[...(node?.input_dir_file_list||[]),...(node?.output_dir_file_list||[])];return includeFitImage?files:files.filter(file=>file.type!=='fit_image')}
function artifactKey(file){return `${file?.type||''}:${file?.name||''}:${file?.url||''}`}
function artifactLabel(file){const exactNameTypes=new Set(['config','constraint','fit_log','fit_instruction','artifact','summary','fit_image']);if(exactNameTypes.has(file.type)&&file.name)return file.name;const labels={fit_image:'拟合结果图',summary:'summary.md',agent_analysis:'Agent 分析',round_status:'round_status.json',artifact:'结果文件'};return labels[file.type]||file.name||'文件'}
function artifactButtons(node){return nodeFiles(node).map((file,index)=>`<button data-artifact-index="${index}">${esc(artifactLabel(file))}</button>`).join('')||'<span class="muted">暂无可查看文件</span>'}
function bindArtifactButtons(container,node,viewer){
  const isReviewPanel=container.id==='review-files';
  const buttons=[...container.querySelectorAll('[data-artifact-index]')];
  buttons.forEach(button=>button.onclick=async event=>{
    event.stopPropagation();buttons.forEach(item=>item.classList.remove('active'));button.classList.add('active');
    const file=nodeFiles(node)[Number(button.dataset.artifactIndex)];
    if(file&&isReviewPanel)state.reviewArtifact={nodeId:node.node_id,key:artifactKey(file)};
    if(file)await renderArtifactInline(file,viewer)
  });
  if(isReviewPanel&&state.reviewArtifact?.nodeId===node.node_id){
    const files=nodeFiles(node);const index=files.findIndex(file=>artifactKey(file)===state.reviewArtifact.key);const button=buttons[index];
    if(button){button.classList.add('active');renderArtifactInline(files[index],viewer)}
  }
}
async function renderArtifactInline(file,viewer){if(!viewer)return;const name=(file.name||'file').toLowerCase();const url=file.url;viewer.innerHTML='<div class="muted" style="padding:14px">正在读取文件…</div>';if(!url){viewer.innerHTML='<div class="muted" style="padding:14px">文件标识无效</div>';return}if(/\.(png|jpe?g|gif|webp|svg)$/.test(name)){viewer.innerHTML=`<div class="node-preview"><img src="${url}" alt="${esc(file.name)}"><a class="fit-download" href="${esc(url)}?download=1" download="${esc(file.name)}">下载</a><button class="image-zoom" data-zoom-url="${url}" data-zoom-title="${esc(file.name)}">⛶ 放大</button></div>`;bindZoomButtons(viewer);return}if(name.endsWith('.pdf')){viewer.innerHTML=`<iframe title="${esc(file.name)}" src="${url}" style="width:100%;height:340px;border:0"></iframe>`;return}if(/\.(md|txt|json|log|feedme|cons?|constrain|prior|yaml|yml|csv)$/.test(name)||['summary','agent_analysis','working_note','round_status','config','constraint','fit_log'].includes(file.type)){const response=await fetch(url);viewer.innerHTML=response.ok?`<pre>${esc(await response.text())}</pre>`:'<div class="muted" style="padding:14px">文件读取失败</div>';return}viewer.innerHTML=`<div class="download-card"><div><b>${esc(file.name)}</b><div class="muted">该文件需要下载后使用对应软件查看</div></div><a href="${url}?download=1">下载文件</a></div>`}

// The node dropdown is a preview control.  It does not change the review
// result until the user explicitly clicks "设置最佳拟合节点".
async function showReviewTab(tab){
  state.reviewTab=tab;$$('[data-result-tab]').forEach(button=>button.classList.toggle('active',button.dataset.resultTab===tab));
  const stage=$('.preview-stage');const image=$('#review-preview');const zoom=$('#review-zoom');const placeholder=$('#preview-placeholder');const text=$('#review-text');const filesPanel=$('#review-files');const activityPanel=$('#review-activity');
  stage.querySelector('.fit-gallery')?.remove();
  image.classList.add('hidden');zoom.classList.add('hidden');placeholder.classList.add('hidden');text.classList.add('hidden');filesPanel.classList.add('hidden');activityPanel.classList.add('hidden');stage.classList.toggle('document-view',tab!=='fit');
  if(tab==='activity'){activityPanel.classList.remove('hidden');renderTargetActivity();return}
  const node=state.viewNode;if(!node){const target=state.currentReview;if(target?.fitting_status==='Failed'){placeholder.innerHTML=`<div class="fit-error-state"><b>拟合失败</b><p>${esc(target.error_message||'未记录具体错误信息')}</p><span>可点击页面上方“重新拟合失败目标”再次提交。</span></div>`}else if(target?.fitting_status==='Cancelled'){placeholder.textContent='该目标已停止，未生成可审核结果'}else{placeholder.textContent=target?.fitting_status==='Running'?'拟合正在进行，完成后结果会自动显示':'当前目标还没有可展示的成功结果'}placeholder.classList.remove('hidden');return}
  if(tab==='fit'){if(mountResultGallery(stage,node))return;image.src=reviewImageUrl(node.preview_url)||'';image.classList.toggle('hidden',!node.preview_url);zoom.classList.toggle('hidden',!node.preview_url);zoom.onclick=()=>openImageModal(node.preview_url,`${state.currentReview.display_name} · 第 ${node.round_index} 轮`,image.naturalWidth?image.getAttribute('src'):'');placeholder.textContent='当前节点没有结果预览图';placeholder.classList.toggle('hidden',!!node.preview_url);return}
  if(tab==='summary'||tab==='analysis'){const type=tab==='summary'?'summary':'agent_analysis';const file=nodeFiles(node).find(item=>item.type===type);text.classList.remove('hidden');if(!file){text.textContent=tab==='summary'?'当前节点没有拟合摘要':'当前节点没有 Agent 分析文件';return}const response=await fetch(file.url);if(response.ok){const content=await response.text();text.innerHTML=file.name?.toLowerCase().endsWith('.gssummary')?`<pre>${esc(content)}</pre>`:renderMarkdown(content)}else{text.textContent='文件读取失败'}return}
  filesPanel.classList.remove('hidden');const available=nodeFiles(node);filesPanel.innerHTML=available.length?`<div class="file-buttons">${artifactButtons(node)}</div><div class="inline-file-viewer"></div>`:'<div class="file-list-empty">当前节点没有其他结果文件</div>';if(available.length)bindArtifactButtons(filesPanel,node,filesPanel.querySelector('.inline-file-viewer'));
}

async function openHistory(projectId,galaxyId,allowSelect,reviewTarget=null){
  const params=new URLSearchParams();
  if(reviewTarget?.source_version_id)params.set('source_version_id',reviewTarget.source_version_id);
  const data=await api(`/api/projects/${encodeURIComponent(projectId)}/targets/${encodeURIComponent(galaxyId)}/history?${params}`);
  const reviewSelected=reviewTarget?.review_result_node_id;
  const initial=reviewSelected||data.target.accepted_node_id||[...data.nodes].reverse().find(node=>node.fitting_status==='Success')?.node_id||data.nodes[0]?.node_id;
  state.history={data,allowSelect,selectedNodeId:initial,compare:new Set(),aiNodeId:reviewTarget?.ai_selected_node_id||null,reviewNodeId:reviewTarget?.review_result_node_id||null,acceptedNodeId:reviewTarget?.accepted_node_id||data.target.accepted_node_id||null};
  $('#history-title').textContent=`${data.target.display_name} · 历史拟合关系`;
  renderHistory();
  $('#history-dialog').showModal();
  $('#history-dialog').focus();
}
function renderHistory(){
  const history=state.history;if(!history)return;
  const nodes=[...history.data.nodes].sort((a,b)=>(a.round_index-b.round_index)||(a.child_index-b.child_index)||a.node_id.localeCompare(b.node_id));
  const ids=new Set(nodes.map(node=>node.node_id));const children=new Map();
  nodes.forEach(node=>{const parent=ids.has(node.parent_node_id)?node.parent_node_id:'__source__';children.set(parent,[...(children.get(parent)||[]),node])});
  children.forEach(items=>items.sort((a,b)=>(a.round_index-b.round_index)||(a.created_at||'').localeCompare(b.created_at||'')||a.node_id.localeCompare(b.node_id)));
  const visited=new Set();const roots=children.get('__source__')||[];
  const branches=roots.map(node=>historyTreeBranch(node,children,history,visited)).join('');
  const orphans=nodes.filter(node=>!visited.has(node.node_id)).map(node=>historyTreeBranch(node,children,history,visited)).join('');
  const tree=branches+orphans;
  $('#history-content').innerHTML=tree?`<div class="relationship-tree"><ul><li><div class="history-source-dot" title="${esc(history.data.target.current_source_version_id||'Source')}">源数据</div><ul>${tree}</ul></li></ul></div>`:'<div class="history-empty-state"><b>暂无拟合节点</b><span>可以从该源数据创建新的拟合任务</span></div>';
  $('#history-content').querySelectorAll('[data-history-node]').forEach(button=>button.onclick=()=>selectHistoryNode(button.dataset.historyNode));
  $('#history-content').querySelectorAll('[data-compare-node]').forEach(button=>button.onclick=event=>{event.stopPropagation();toggleCompare(button.dataset.compareNode)});
  renderHistoryDetail();updateCompareBar();
  requestAnimationFrame(()=>$('#history-content').querySelector('[data-history-node].selected')?.scrollIntoView({block:'nearest',inline:'nearest'}));
}
function historyTreeBranch(node,children,history,visited){if(visited.has(node.node_id))return'';visited.add(node.node_id);const descendants=(children.get(node.node_id)||[]).map(child=>historyTreeBranch(child,children,history,visited)).join('');return `<li>${historyNodeDot(node,history)}${descendants?`<ul>${descendants}</ul>`:''}</li>`}
function historyTreeMarkers(node,history){const markers=[];if(node.is_ai_recommended||node.node_id===history.aiNodeId)markers.push('<span class="tree-marker ai">★ AI 推荐</span>');if(node.is_human_reviewed)markers.push(`<span class="tree-marker human">✓ 人工${node.human_review_status==='Accept'?'接受':'审核'}</span>`);if(node.node_id===history.reviewNodeId&&!node.is_human_reviewed)markers.push('<span class="tree-marker human">当前审核</span>');return markers.join('')}
function historyNodeDot(node,history){const selected=history.selectedNodeId===node.node_id;const compared=history.compare.has(node.node_id);return `<div class="history-tree-node"><div class="history-dot-row"><button type="button" class="history-round-dot ${node.fitting_status.toLowerCase()} ${selected?'selected':''} ${compared?'compare-selected':''}" data-history-node="${esc(node.node_id)}" title="${esc(node.display_label||node.node_id)}">${esc(node.display_id||`第 ${node.round_index} 轮`)}</button><button type="button" class="history-compare-dot ${compared?'compare-picked':''}" data-compare-node="${esc(node.node_id)}" title="${compared?'取消比较':'加入结果比较'}">${compared?'✓':'＋'}</button></div><div class="history-tree-markers">${historyTreeMarkers(node,history)}</div></div>`}
function historyBadges(nodeId,history){const node=history.data.nodes.find(item=>item.node_id===nodeId);const badges=[];if(node?.is_ai_recommended||nodeId===history.aiNodeId)badges.push('<span class="node-badge ai">★ AI 推荐</span>');if(node?.is_human_reviewed)badges.push(`<span class="node-badge accepted">✓ 人工${node.human_review_status==='Accept'?'接受':'审核'}</span>`);if(nodeId===history.reviewNodeId&&!node?.is_human_reviewed)badges.push('<span class="node-badge current">当前审核</span>');if(nodeId===history.acceptedNodeId)badges.push('<span class="node-badge accepted">✓ 已接受</span>');return badges.join('')}
function selectHistoryNode(nodeId){if(!state.history||state.history.selectedNodeId===nodeId)return;state.history.selectedNodeId=nodeId;renderHistory()}
function navigateHistoryTree(key){const history=state.history;if(!history||!history.selectedNodeId)return;const nodes=history.data.nodes;const current=nodes.find(node=>node.node_id===history.selectedNodeId);if(!current)return;let target=null;if(key==='ArrowUp'){const parent=nodes.find(node=>node.node_id===current.parent_node_id);target=(parent?.fit_task_id===current.fit_task_id?parent:null)||nodes.filter(node=>node.fit_task_id===current.fit_task_id&&node.round_index<current.round_index).sort((a,b)=>b.round_index-a.round_index)[0]}else if(key==='ArrowDown'){target=nodes.filter(node=>node.parent_node_id===current.node_id&&node.fit_task_id===current.fit_task_id).sort((a,b)=>a.round_index-b.round_index)[0]||nodes.filter(node=>node.fit_task_id===current.fit_task_id&&node.round_index>current.round_index).sort((a,b)=>a.round_index-b.round_index)[0]}else{const parallel=nodes.filter(node=>node.round_index===current.round_index).sort((a,b)=>(a.created_at||'').localeCompare(b.created_at||'')||a.node_id.localeCompare(b.node_id));const index=parallel.findIndex(node=>node.node_id===current.node_id);target=key==='ArrowLeft'?parallel[index-1]:parallel[index+1]}if(target)selectHistoryNode(target.node_id)}
function renderHistoryDetail(){
  const history=state.history;const node=history?.data.nodes.find(item=>item.node_id===history.selectedNodeId);if(!node){$('#history-detail').innerHTML='<div class="empty">点击节点查看详细信息</div>';return}
  const summary=node.result_summary||{};const components=(summary.model_components||[]).join(' + ')||'—';
  $('#history-detail').innerHTML=`<div class="history-detail-heading"><strong>${esc(node.display_label||`第 ${node.round_index} 轮`)}</strong><div class="node-status-badges">${historyBadges(node.node_id,history)}</div></div><small class="history-node-id">节点 ${esc(node.node_id)}</small><span class="muted">父节点：${esc(node.parent_display_id||node.parent_node_id||'源数据')}</span><div class="node-preview">${node.preview_url?`<img src="${esc(reviewImageUrl(node.preview_url))}" alt="${esc(node.node_id)} 拟合结果"><button class="image-zoom" data-zoom-url="${esc(node.preview_url)}" data-zoom-title="${esc(node.display_label||node.node_id)} · 拟合结果">⛶ 放大</button>`:'<span>暂无结果预览图</span>'}</div><div class="metric-grid"><div><span>Reduced χ²</span><b>${formatMetric(summary.reduced_chisq??summary.chi2_nu)}</b></div><div><span>BIC_eff</span><b>${formatMetric(summary.bic_eff??summary.bic)}</b></div><div><span>模型成分</span><b>${esc(components)}</b></div><div><span>收敛状态</span><b>${esc(summary.convergence_status||node.fitting_status)}</b></div></div><section class="node-instruction-section"><h4>本轮拟合要求</h4>${instructionSnapshotHtml(node.instruction_snapshot)}</section><div class="file-section"><h4>节点配置与结果文件</h4><div class="file-buttons">${artifactButtons(node)}</div><div class="inline-file-viewer"></div></div>${history.allowSelect&&node.fitting_status==='Success'?`<button class="primary" id="detail-select-node">设为本次审核结果</button>`:''}`;
  mountHistoryGallery($('#history-detail'),node);
  bindZoomButtons($('#history-detail'));bindArtifactButtons($('#history-detail'),node,$('#history-detail').querySelector('.inline-file-viewer'));const select=$('#detail-select-node');if(select)select.onclick=async()=>{await api(`/api/fit-tasks/${state.reviewTask}/targets/${history.data.target.galaxy_id}/select-node`,{method:'POST',headers:{'content-type':'application/json'},body:JSON.stringify({node_id:node.node_id})});$('#history-dialog').close();toast('已切换当前审核节点');await loadReviewDetail()};
}
function toggleCompare(nodeId){const picked=state.history.compare;if(picked.has(nodeId))picked.delete(nodeId);else if(picked.size<2)picked.add(nodeId);else{toast('一次最多比较两个节点');return}renderHistory()}
function updateCompareBar(){const ids=[...(state.history?.compare||[])];const labels=ids.map(id=>state.history?.data?.nodes?.find(node=>node.node_id===id)?.display_label||id);$('#compare-caption').textContent=labels.length?labels.join(' ↔ '):'尚未选择比较节点';$('#compare-open').disabled=ids.length!==2}
$('#history-dialog').onkeydown=event=>{if(!['ArrowUp','ArrowDown','ArrowLeft','ArrowRight'].includes(event.key)||['INPUT','TEXTAREA','SELECT'].includes(event.target.tagName))return;event.preventDefault();navigateHistoryTree(event.key)};
$('#compare-open').onclick=()=>{const nodes=[...state.history.compare].map(id=>state.history.data.nodes.find(node=>node.node_id===id)).filter(Boolean);if(nodes.length!==2)return;$('#compare-title').textContent=`${state.history.data.target.display_name} · 两个拟合节点比较`;$('#compare-content').innerHTML=nodes.map(compareColumn).join('');bindZoomButtons($('#compare-content'));$('#compare-content').querySelectorAll('.compare-column').forEach((column,index)=>{mountHistoryGallery(column,nodes[index]);bindArtifactButtons(column,nodes[index],column.querySelector('.inline-file-viewer'))});$('#compare-dialog').showModal()};
function compareColumn(node){const summary=node.result_summary||{};return `<section class="compare-column"><header><strong>${esc(node.display_label||`第 ${node.round_index} 轮`)}</strong><small class="history-node-id">节点 ${esc(node.node_id)}</small><span class="muted">父节点：${esc(node.parent_display_id||node.parent_node_id||'源数据')}</span></header><div class="node-preview">${node.preview_url?`<img src="${esc(reviewImageUrl(node.preview_url))}" alt="拟合结果"><button class="image-zoom" data-zoom-url="${esc(node.preview_url)}" data-zoom-title="${esc(node.display_label||node.node_id)} · 拟合结果">⛶ 放大</button>`:'<span>暂无结果预览图</span>'}</div><div class="metric-grid"><div><span>Reduced χ²</span><b>${formatMetric(summary.reduced_chisq??summary.chi2_nu)}</b></div><div><span>BIC_eff</span><b>${formatMetric(summary.bic_eff??summary.bic)}</b></div><div><span>模型成分</span><b>${esc((summary.model_components||[]).join(' + ')||'—')}</b></div><div><span>收敛状态</span><b>${esc(summary.convergence_status||node.fitting_status)}</b></div></div><div class="file-section"><h4>节点文件</h4><div class="file-buttons">${artifactButtons(node)}</div><div class="inline-file-viewer"></div></div></section>`}

function chooseRefitComponents(targets){
  const dialog=$('#refit-workflow-dialog'), form=$('#refit-workflow-form');
  $('#refit-mode-targets').innerHTML=targets.map(t=>`<article>
    <label>${esc(t.galaxy_id)}<select><option value="standard">普通模式</option><option value="expert" ${t.expert_components?'selected':''}>专家模式</option></select></label>
    <label>限定成分<textarea maxlength="8000" placeholder="例如 bulge(sersic), disk(sersic)">${esc(t.expert_components||t.saved_components||'')}</textarea></label>
  </article>`).join('');
  const rows=$$('#refit-mode-targets article');
  rows.forEach(row=>{
    const mode=row.querySelector('select'), input=row.querySelector('textarea');
    mode.onchange=()=>{
      input.disabled=mode.value==='standard';
      input.parentElement.classList.toggle('hidden',input.disabled);
      input.required=!input.disabled;
    };
    mode.onchange();
  });
  return new Promise(resolve=>{
    let result=null;
    $('#cancel-refit-mode').onclick=()=>dialog.close();
    form.onsubmit=e=>{
      e.preventDefault();
      const entries=[];
      for(const [i,row] of rows.entries()){
        const input=row.querySelector('textarea');
        if(!input.disabled&&!input.value.trim()){toast('专家模式请填写限定成分');input.focus();return}
        entries.push([targets[i].galaxy_id,input.disabled?'':input.value.trim()]);
      }
      result=Object.fromEntries(entries);
      dialog.close();
    };
    dialog.addEventListener('close',()=>{form.onsubmit=null;resolve(result)},{once:true});
    dialog.showModal();
  });
}
async function submitReviewRefit(fitTaskId,galaxyIds,button,refineInstructions=null,baseNodeIds=null,markRefine=null){
  const submissionKeys=(galaxyIds||[]).map(galaxyId=>`${fitTaskId}:${galaxyId}`);
  if(submissionKeys.some(key=>state.reviewRefitSubmitting.has(key))){toast('该目标已在提交，请稍候');return}
  submissionKeys.forEach(key=>state.reviewRefitSubmitting.add(key));
  const original=button.textContent;button.disabled=true;button.textContent='正在提交…';
  try{
    const detail=await api(`/api/fit-tasks/${fitTaskId}?compact=true`);
    const targets=detail.targets.filter(t=>galaxyIds?galaxyIds.includes(t.galaxy_id):t.review_status==='Refine');
    if(!targets.length){toast('没有待重新拟合的目标');return}
    const targetComponents=await chooseRefitComponents(targets);
    if(!targetComponents)return;
    if(markRefine)await markRefine();
    const result=await api(`/api/fit-tasks/${fitTaskId}/refit`,{method:'POST',headers:{'content-type':'application/json'},body:JSON.stringify({galaxy_ids:galaxyIds||null,refine_instructions:refineInstructions,base_node_ids:baseNodeIds,target_components:targetComponents})});
    (galaxyIds||[]).forEach(galaxyId=>{const target=state.reviewData?.targets?.find(item=>item.galaxy_id===galaxyId);if(target){target.fitting_status='Pending';target.error_message=null}});
    toast(`已进入拟合队列：${result.target_count} 个目标`);
    if(galaxyIds?.includes(state.reviewTarget))await loadReviewDetail({preserve:reviewUiSnapshot()});else if(!galaxyIds)await loadTasks();
  }catch(err){toast(err.message)}finally{
    submissionKeys.forEach(key=>state.reviewRefitSubmitting.delete(key));
    if(button.id==='refit-current')syncCurrentRefitSubmissionState();else{button.disabled=false;button.textContent=original}
  }
}
function syncCurrentRefitSubmissionState(){const button=$('#refit-current');if(!button)return;const submitting=state.reviewRefitSubmitting.has(`${state.reviewTask}:${state.reviewTarget}`);button.disabled=submitting;button.textContent=submitting?'正在提交…':'保存要求并重新拟合'}
function syncRefinePanel(){const activeStatuses=new Set(['Pending','Running','CancelRequested']);const visible=!!state.currentReview&&!state.currentReview.read_only&&!activeStatuses.has(state.currentReview.fitting_status)&&$('[data-decision="Refine"]')?.classList.contains('active');$('#refine-panel')?.classList.toggle('hidden',!visible);syncCurrentRefitSubmissionState()}
function syncCurrentRefitButton(){syncRefinePanel()}
const decisionPanel=document.querySelector('.decision');if(decisionPanel)new MutationObserver(syncCurrentRefitButton).observe(decisionPanel,{subtree:true,attributes:true,attributeFilter:['class']});
$('#refine-base-node')?.addEventListener('change',updateRefineBaseHint);
$('#refit-current').onclick=async()=>{
  if(!state.reviewTask||!state.reviewTarget)return;
  const instruction=$('#refine-instruction').value.trim();
  if(!instruction){toast('请先填写本轮修改要求');$('#refine-instruction').focus();return}
  const baseNodeId=$('#refine-base-node')?.value||state.viewNode?.node_id||'__source__';
  const taskId=state.reviewTask, galaxy=state.reviewTarget, nodeId=state.viewNode?.node_id||null;
  const markRefine=()=>api(`/api/fit-tasks/${taskId}/targets/${encodeURIComponent(galaxy)}/review`,{method:'POST',headers:{'content-type':'application/json'},body:JSON.stringify({decision:'Refine',refine_instruction:instruction,node_id:nodeId})});
  await submitReviewRefit(state.reviewTask,[state.reviewTarget],$('#refit-current'),{[state.reviewTarget]:instruction},{[state.reviewTarget]:baseNodeId},markRefine);
};
$$('[data-decision]').forEach(button=>button.onclick=async()=>{
  if(!state.currentReview||!state.viewNode)return;
  const decision=button.dataset.decision;
  const instruction=decision==='Refine'?$('#refine-instruction').value.trim():'';
  await api(`/api/fit-tasks/${state.reviewTask}/targets/${state.reviewTarget}/review`,{method:'POST',headers:{'content-type':'application/json'},body:JSON.stringify({decision,refine_instruction:instruction,node_id:state.viewNode.node_id})});
  state.currentReview.review_status=decision;state.currentReview.refine_instruction=instruction;
  $$('[data-decision]').forEach(item=>item.classList.toggle('active',item===button));syncRefinePanel();toast(`已标记为 ${decision}`);
  if(decision==='Accept')await loadReviewDetail();
});

$('#message-form').onsubmit=async event=>{
  event.preventDefault();const input=$('#message-input');const content=input.value.trim();if(!content||!state.conversationId)return;
  const button=event.currentTarget.querySelector('button');button.disabled=true;button.textContent='发送中…';
  try{const contextKey=`${state.reviewTask}:${state.currentReview?.galaxy_id||''}`;const ready=state.conversationReady&&state.preparedReviewContext===contextKey?true:await prepareReviewConversation(true);if(!ready){toast('AI 尚未准备完成，请稍后重试');return}const rows=await api(`/api/conversations/${state.conversationId}/messages`,{method:'POST',headers:{'content-type':'application/json'},body:JSON.stringify({content,context_node_id:state.viewNode?.node_id||null,galaxy_id:state.currentReview?.galaxy_id||null})});input.value='';$('#messages').insertAdjacentHTML('beforeend',rows.map(messageHtml).join(''));$('#messages').scrollTop=$('#messages').scrollHeight}catch(err){toast(err.message)}finally{button.disabled=false;button.textContent='发送'}
};
$('#message-input').addEventListener('keydown',event=>{if(event.key!=='Enter'||event.shiftKey||event.isComposing)return;event.preventDefault();if(!$('#message-form button').disabled)$('#message-form').requestSubmit()});
function decorateTaskRefitButtons(){
  $$('#task-cards .retry-failed-task').forEach(button=>{button.textContent='重新拟合失败目标'});
  $$('#task-cards .task-row').forEach((row,index)=>{
    const task=state.tasks[index];const actions=row.querySelector('.task-row-actions');if(!task||!actions)return;
    if(task.task_type==='batch'&&(task.success_count||0)>0&&!actions.querySelector('.review-task')){const button=document.createElement('button');button.className='secondary review-task';button.dataset.id=task.fit_task_id;button.textContent=task.task_status==='Running'?'查看进度 / 审核':'进入审核';button.onclick=()=>{state.reviewTask=task.fit_task_id;setView('review')};actions.prepend(button)}
    if((task.refine_count||0)>0&&task.task_status!=='Running'&&!actions.querySelector('.refit-task')){const button=document.createElement('button');button.className='primary refit-task';button.dataset.id=task.fit_task_id;button.textContent=`批量重新拟合 Refine (${task.refine_count})`;actions.appendChild(button)}
  })
}
const taskCards=$('#task-cards');if(taskCards){taskCards.addEventListener('click',event=>{const button=event.target.closest('.refit-task');if(button)submitReviewRefit(button.dataset.id,null,button)})}
function markdownInline(value){return esc(value).replace(/`([^`]+)`/g,'<code>$1</code>').replace(/\*\*([^*]+)\*\*/g,'<strong>$1</strong>').replace(/\*([^*]+)\*/g,'<em>$1</em>')}
function markdownCells(line){return line.trim().replace(/^\|/,'').replace(/\|$/,'').split('|').map(cell=>cell.trim())}
function renderMarkdown(raw){
  const lines=String(raw||'').replace(/\r/g,'').split('\n');const html=[];let index=0;
  const special=line=>/^\s*(#{1,4}\s|```|[-*_]{3,}\s*$|>\s?|[-*+]\s+|\d+\.\s+)/.test(line);
  while(index<lines.length){const line=lines[index];if(!line.trim()){index++;continue}
    if(line.trim().startsWith('```')){const language=line.trim().slice(3);const code=[];index++;while(index<lines.length&&!lines[index].trim().startsWith('```'))code.push(lines[index++]);if(index<lines.length)index++;html.push(`<pre data-language="${esc(language)}"><code>${esc(code.join('\n'))}</code></pre>`);continue}
    const heading=line.match(/^\s*(#{1,4})\s+(.+)$/);if(heading){const level=heading[1].length;html.push(`<h${level}>${markdownInline(heading[2])}</h${level}>`);index++;continue}
    if(/^\s*[-*_]{3,}\s*$/.test(line)){html.push('<hr>');index++;continue}
    if(line.includes('|')&&index+1<lines.length&&/^\s*\|?\s*:?-{3,}/.test(lines[index+1])){const headers=markdownCells(line);index+=2;const rows=[];while(index<lines.length&&lines[index].includes('|')&&lines[index].trim())rows.push(markdownCells(lines[index++]));html.push(`<table><thead><tr>${headers.map(cell=>`<th>${markdownInline(cell)}</th>`).join('')}</tr></thead><tbody>${rows.map(row=>`<tr>${headers.map((_,cellIndex)=>`<td>${markdownInline(row[cellIndex]||'')}</td>`).join('')}</tr>`).join('')}</tbody></table>`);continue}
    if(/^\s*>/.test(line)){const quote=[];while(index<lines.length&&/^\s*>/.test(lines[index]))quote.push(lines[index++].replace(/^\s*>\s?/,''));html.push(`<blockquote>${quote.map(markdownInline).join('<br>')}</blockquote>`);continue}
    if(/^\s*[-*+]\s+/.test(line)){const items=[];while(index<lines.length&&/^\s*[-*+]\s+/.test(lines[index]))items.push(lines[index++].replace(/^\s*[-*+]\s+/,''));html.push(`<ul>${items.map(item=>`<li>${markdownInline(item)}</li>`).join('')}</ul>`);continue}
    if(/^\s*\d+\.\s+/.test(line)){const items=[];while(index<lines.length&&/^\s*\d+\.\s+/.test(lines[index]))items.push(lines[index++].replace(/^\s*\d+\.\s+/,''));html.push(`<ol>${items.map(item=>`<li>${markdownInline(item)}</li>`).join('')}</ol>`);continue}
    const paragraph=[line.trim()];index++;while(index<lines.length&&lines[index].trim()&&!special(lines[index])&&!(lines[index].includes('|')&&index+1<lines.length&&/^\s*\|?\s*:?-{3,}/.test(lines[index+1]))){paragraph.push(lines[index].trim());index++}html.push(`<p>${paragraph.map(markdownInline).join('<br>')}</p>`)
  }
  return html.join('');
}
const baseShowReviewTab=showReviewTab;
showReviewTab=async function(tab){
  await baseShowReviewTab(tab);if(tab!=='analysis')return;
  const currentNode=state.currentReview?.node;const reportNode=state.currentReview?.report_node||currentNode;const viewer=$('#review-text');
  if(!currentNode||!viewer)return;
  viewer.classList.remove('hidden');
  if(!reportNode){viewer.innerHTML='<div class="empty">本次拟合没有 Agent 分析资料</div>';return}
  const files=nodeFiles(reportNode);
  const report=files.find(file=>/^analysis_report(?:_|\.)/i.test(file.name||''))||files.find(file=>file.type==='agent_analysis');
  const workingNote=files.find(file=>file.type==='working_note'||/working_note/i.test(file.name||''));
  const documents=[report&&{label:'Agent 分析报告',file:report},workingNote&&{label:'工作记录',file:workingNote}].filter(Boolean);
  if(!documents.length){viewer.innerHTML='<div class="empty">本次拟合没有 Agent 分析资料</div>';return}
  viewer.innerHTML=`<div class="report-source"><span>本次拟合报告</span><b>来源：第 ${esc(reportNode.round_index)} 轮 · ${esc(reportNode.node_id)}</b></div><div class="report-document-tabs">${documents.map((item,index)=>`<button class="${index===0?'active':''}" data-report-document="${index}">${esc(item.label)}</button>`).join('')}</div><div class="report-document"><div class="muted">正在读取报告…</div></div>`;
  const body=viewer.querySelector('.report-document');
  const openDocument=async index=>{const item=documents[index];viewer.querySelectorAll('[data-report-document]').forEach((button,buttonIndex)=>button.classList.toggle('active',buttonIndex===index));const response=await fetch(item.file.url);body.innerHTML=response.ok?renderMarkdown(await response.text()):'<div class="empty">文件读取失败</div>'};
  viewer.querySelectorAll('[data-report-document]').forEach((button,index)=>button.onclick=()=>openDocument(index));
  await openDocument(0);
};
boot().then(()=>{decorateTaskRefitButtons();syncCurrentRefitButton()}).catch(err=>toast(err.message));

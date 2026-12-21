'use strict';
const $=s=>document.querySelector(s);
const esc=v=>String(v??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
const paths={
 home:'M3 10L12 3L21 10V20H15V14H9V20H3Z', rules:'M4 6H10 M14 6H20 M4 12H5 M9 12H20 M4 18H14 M18 18H20 M14 6a2 2 0 1 1-4 0a2 2 0 0 1 4 0 M9 12a2 2 0 1 1-4 0a2 2 0 0 1 4 0 M18 18a2 2 0 1 1-4 0a2 2 0 0 1 4 0',
 clock:'M21 12a9 9 0 1 1-18 0a9 9 0 1 1 18 0 M12 7V12L15 14',
 settings:'M10 3H14L15 5L17 6L19 6L21 10L19 12L21 14L19 18L17 18L15 19L14 21H10L9 19L7 18L5 18L3 14L5 12L3 10L5 6L7 6L9 5Z M15 12a3 3 0 1 1-6 0a3 3 0 1 1 6 0',
 bell:'M4 17H20L18 14V10A6 6 0 0 0 6 10V14Z M10 20Q12 22 14 20 M12 2V4', play:'M6 4L20 12L6 20Z',stop:'M5 5H19V19H5Z',
 shield:'M12 3L20 6V12Q20 18 12 22Q4 18 4 12V6Z M9 12L11 14L15 10',
 plus:'M12 5V19 M5 12H19',close:'M6 6L18 18 M18 6L6 18', arrow:'M9 6L15 12L9 18',back:'M15 5L8 12L15 19',
 comment:'M21 11Q21 19 12 19H9L4 21L5 16Q3 14 3 11Q3 4 12 4Q21 4 21 11Z M8 10H16 M8 14H13',
 post:'M5 3H15L20 8V21H5Z M14 3V9H20 M9 13H16 M9 17H14',
 bin:'M4 6H20 M9 6V3H15V6 M6 6L7 21H17L18 6 M10 10V17 M14 10V17',
 bump:'M5 16L12 9L19 16 M5 10L12 3L19 10 M12 10V21',
 refresh:'M20 11A8 8 0 1 0 18 17 M20 5V11H14',
 check:'M4 12L9 17L20 6',up:'M6 14L12 8L18 14',down:'M6 10L12 16L18 10'
};
const icon=k=>'<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="'+paths[k]+'"/></svg>';
const logo='<svg viewBox="0 0 44 44"><rect width="44" height="44" rx="14" fill="#182D5A"/><path d="M8 35L19 10Q22 4 25 10L36 35H30L22 17L14 35Z" fill="white"/><path d="M17 30H27L22 38Z" fill="#79E9D2"/><ellipse cx="22" cy="11" rx="13" ry="4.4" stroke="#79E9D2" fill="none" stroke-width="2.2"/></svg>';
const art='<svg class="art" viewBox="0 0 200 200" fill="none"><g stroke="#7da3dd" stroke-opacity=".26"><circle cx="104" cy="100" r="83"/><circle cx="104" cy="100" r="58"/><circle cx="104" cy="100" r="33"/><path d="M104 17V183M21 100H187M45 41L163 159M45 159L163 41" stroke-dasharray="3 6"/></g><path d="M104 100L123 19A83 83 0 0 1 175 57Z" fill="#74efd3" opacity=".1"/><path d="M104 100L175 57" stroke="#68e5ce" stroke-width="1.4"/><g fill="#7ee6d1"><circle cx="104" cy="100" r="5"/><circle cx="104" cy="100" r="12" opacity=".16"/><circle cx="154" cy="70" r="4"/><circle cx="79" cy="76" r="3"/></g><circle cx="60" cy="136" r="4" fill="#94c4ff"/></svg>';
const send=(type,params={})=>Android.send(JSON.stringify({type,...params}));
const scopes=['게시글','댓글','둘 다'], actions={DELETE:'삭제',BLOCK:'차단',BOTH:'차단 후 삭제',BUMP:'끌올',HEAD:'말머리 변경',SET:'개념글 등록',REL:'개념글 해제'};
const kinds={TITLE:'제목',BODY:'본문',EITHER:'제목 또는 본문',HEAD:'말머리 ID',MEDIA:'이미지 또는 동영상 첨부',OVER:'글댓합 초과',AT_MOST:'글댓합 이하',HISTORY_ID:'승리의 니케 갤러리 이용 이력',GUEST:'비회원 전체',FOREIGN:'해외 또는 VPN 추정 비회원',LOCAL:'일반 비회원 추정',ICON:'디시콘 ID',NICK:'닉네임'};
const postOnly=['TITLE','EITHER','HEAD','MEDIA'], texts=['TITLE','BODY','EITHER','NICK'],numbers=['HEAD','OVER','AT_MOST'];
const nav=[['home','홈'],['rules','규칙'],['clock','끌올'],['settings','설정']];
let s,tab=0,edit=null,toastTimer;
const money=n=>Number(n||0).toLocaleString('ko-KR');
const slot=i=>String(i>>1).padStart(2,'0')+(i%2?':30':':00');
const clone=o=>JSON.parse(JSON.stringify(o));
const btn=(cmd,label,ic='',cls='')=>'<button class="btn '+cls+'" data-do="'+cmd+'">'+(ic?icon(ic):'')+label+'</button>';
const square=(cmd,ic,label,cls='ico')=>'<button class="'+cls+'" data-do="'+cmd+'" aria-label="'+label+'">'+icon(ic)+'</button>';
const tag=(t,col='soft')=>'<span class="tag '+col+'">'+t+'</span>';
const togg=(cmd,v,label)=>'<button class="toggle '+(v?'active':'')+'" role="switch" aria-label="'+esc(label)+'" aria-checked="'+!!v+'" data-do="'+cmd+'"></button>';
const section=(name,cmd='',label='')=>'<div class="row section"><h2>'+name+'</h2>'+(cmd?'<button class="link" data-do="'+cmd+'">'+label+'</button>':'')+'</div>';
const empty=(ic,t,p)=>'<div class="card empty"><div class="symbol">'+icon(ic)+'</div><h3>'+t+'</h3><p>'+p+'</p></div>';
const line=(ic,t,p,control='',col='soft')=>'<div class="line"><span class="symbol '+col+'">'+icon(ic)+'</span><div class="grow"><h3>'+t+'</h3><small>'+p+'</small></div>'+control+'</div>';
const planName=p=>(['BOTH','BLOCK'].includes(p.action)?(p.hours<24?p.hours+'시간 ':p.hours/24+'일 '):'')+actions[p.action]+(p.action==='HEAD'?' #'+p.head:'');
const condName=c=>kinds[c.kind]+(c.value?' '+esc(c.value):'')+(texts.includes(c.kind)?(c.exact?' 일치':' 포함'):'')+(c.positive?'':' (아님)');
function toast(t){const a=$('aside');a.textContent=t;a.hidden=false;clearTimeout(toastTimer);toastTimer=setTimeout(()=>a.hidden=true,4000)}
function receive(state){
 const old=JSON.stringify(s);s=state;
 if(JSON.stringify(state)!==old) render();
}
function render(){
 const root=$('#screen'), y=root.scrollTop;
 $('#header').innerHTML=(tab?'<b>'+['','규칙','예약 끌올','설정'][tab]+'</b>':'<div class="brand">'+logo+'앤젤라</div>')+
 '<div class="group">'+(tab===0?square('records','bell','알림 내역')+square('manual','shield','게시물 관리'):tab===1?square('new','plus','새 규칙'):tab===2?square('newtime','plus','예약 추가'):tag('v1.0.0','plain'))+'</div>';
 $('nav').innerHTML=nav.map(([k,t],i)=>'<button data-do="tab:'+i+'" class="'+(tab===i?'on':'')+'"><span>'+icon(k)+'</span>'+t+'</button>').join('');
 root.innerHTML=[home,rules,times,settings][tab]();root.scrollTop=y;
}
function logs(limit=100){
 const a=s.logs.slice(0,limit);return !a.length?empty('bell','아직 알림이 없습니다','규칙에 맞는 새 글과 댓글이 여기에 표시됩니다.'):'<div class="card">'+a.map(e=>line(e.comment?'comment':e.post?'post':'bell',esc(e.title),esc(e.text)+'<br>'+esc(e.time),e.post?'<div class="group">'+(s.auth?square('target:'+e.post+':'+e.comment,'shield','이 항목 관리','clear'):'')+square('log:'+e.post,'arrow','글 열기','clear')+'</div>':'',e.comment?'mint':'soft')).join('')+'</div>';
}
function home(){
 const on=s.running;
 return '<div class="hero">'+art+'<div class="status '+(on?'live':'')+'"><span class="dot"></span>'+(on?'감시 중':'감시 대기')+'</div><h1>로보토미 코퍼레이션</h1><small>마이너 갤러리</small>'+
 btn('watch',on?'감시 중지':'감시 시작',on?'stop':'play',on?'stop':'')+'</div>'+
 '<div class="card stats">'+[['활성 규칙',s.rules.filter(r=>r.enabled).length,'tab:1'],['오늘 감지',s.matches,'records'],['오늘 처리',s.done,'records']].map(([t,n,c])=>'<button data-do="'+c+'"><small>'+t+'</small><b>'+money(n)+'</b></button>').join('')+'</div>'+
 (s.info?'<div class="note">'+esc(s.info)+'</div>':'')+
 '<div class="card">'+line('shield','게시물 관리',s.auth?'관리 계정 연결됨':'로그인 없이 알림을 받을 수 있습니다',square('manual','arrow','관리 열기','clear'))+
 line('clock','다음 끌올',esc(s.next||'예약된 글이 없습니다'),square('tab:2','arrow','예약 열기','clear'),'mint')+'</div>'+
 section('최근 알림','records','전체 보기')+logs(4);
}
function rules(){
 return '<p>위에서부터 먼저 일치하는 규칙 하나를 적용합니다.</p><div class="section"></div>'+
 s.rules.map((r,i)=>'<div class="card rule-card '+(r.enabled?'':'off')+'"><div class="row"><button class="block title" data-do="rule:'+i+'">'+esc(r.name)+'</button>'+togg('enable:'+i,r.enabled,'규칙 사용')+'</div>'+
 '<button class="block" data-do="rule:'+i+'"><div class="group wrap">'+tag(scopes[r.scope])+tag(r.all?'모두 일치':'하나만 일치','plain')+tag(r.immediate?planName(r.plan):'알림만',r.immediate?'amber':'mint')+'</div><div class="sub">'+r.conditions.map(condName).join('<br>')+'</div></button>'+
 '<div class="row divider"><div class="group">'+(i?square('up:'+i,'up','위로','clear'):'')+(i<s.rules.length-1?square('down:'+i,'down','아래로','clear'):'')+'</div><button class="link" data-do="rule:'+i+'">규칙 편집</button></div></div>').join('')+
 (!s.rules.length?empty('rules','등록된 규칙이 없습니다','제목과 내용, 작성자 등을 조건으로 지정하세요.'):'')+btn('new','규칙 추가','plus');
}
function times(){
 return '<p>한국 시간으로 30분 단위, 글마다 하루 최대 6회입니다. 자정은 00:00을 선택하세요.</p>'+
 (!s.bg?'<div class="note">백그라운드 실행이 꺼져 있습니다. 앱을 열어 둔 동안에만 예약을 실행합니다.</div>':'<div class="section"></div>')+
 s.schedules.map((r,i)=>'<div class="card"><div class="row"><button class="title grow block" data-do="time:'+i+'">글 #'+r.post+'</button>'+togg('timeon:'+i,r.enabled,'예약 사용')+'</div><button class="block" data-do="time:'+i+'"><div class="group wrap tags">'+r.slots.map(n=>tag(slot(n))).join('')+'</div><div class="sub">매일 반복</div></button></div>').join('')+
 (!s.schedules.length?empty('bump','예약된 끌올이 없습니다','인증한 계정으로 원하는 시각에 글을 올리세요.'):'')+btn('newtime','예약 추가','plus');
}
function settings(){
 return '<div class="card">'+line('shield','관리자 계정',s.auth?'권한 확인 완료':'선택 사항입니다. 로그인은 권장하지 않습니다.',square(s.auth?'logout':'login','arrow',s.auth?'로그아웃':'계정 인증','clear'))+
 '<p>계정 정보는 기기의 Android Keystore 키로 암호화합니다.</p><br>'+btn(s.auth?'logout':'login',s.auth?'로그아웃 및 저장 정보 삭제':'계정 인증','','soft')+'</div>'+
 section('감시 환경')+'<div class="card">'+
 line('bell','알림',s.notifications?'기기 알림이 켜져 있습니다':'알림 권한이 필요합니다',square('notifications','arrow','알림 설정','clear'))+
 line('clock','백그라운드 실행','화면을 닫아도 감시와 예약을 유지합니다',togg('background',s.bg,'백그라운드 실행'),'mint')+
 '<label>조회 간격</label>'+segment('interval',['15초','30초','1분','3분'],[15,30,60,180].indexOf(s.interval))+
 '<p>댓글은 최근 1페이지에서 개수가 바뀐 글을 우선 확인합니다. 절전 상태에서는 지연될 수 있습니다.</p></div>'+
 section('승리의 니케 갤러리 이력')+'<div class="card"><h2>'+money(s.ids)+'개 식별 코드</h2><p>'+esc(s.indexInfo)+'</p><br>'+btn('update',s.busy?'갱신 중':'최근 글 갱신','refresh','soft')+btn('import','PC 대조 파일 가져오기','','soft')+
 '<p>작성 이력의 해시만 이 기기에 보관합니다. 기록에 없는 활동은 확인할 수 없습니다.</p></div>'+
 '<p>해외 및 VPN 여부는 공개 IP 앞 두 자리의 추정치입니다. 혼재하거나 알 수 없는 경우에는 일치로 판단하지 않습니다.</p>';
}
function segment(id,labels,n){return '<div class="segment">'+labels.map((v,i)=>'<button data-do="'+id+':'+i+'" class="'+(n===i?'on':'')+'">'+v+'</button>').join('')+'</div>'}
function input(key,val,holder,num=false,max=64){return '<input autocomplete="off" data-key="'+key+'" maxlength="'+max+'" '+(num?'inputmode="numeric"':'')+' placeholder="'+holder+'" value="'+esc(val)+'">'}
function select(key,items,value,cls=''){return '<select class="'+cls+'" data-key="'+key+'">'+Object.entries(items).map(([k,v])=>'<option value="'+k+'" '+(String(value)===k?'selected':'')+'>'+v+'</option>').join('')+'</select>'}
function openModal(kind,index=-1){
 if((kind==='time'||kind==='manual')&&!s.auth){send('login');return}
 let d={};
 if(kind==='rule')d=index<0?{id:'',name:'',scope:0,all:true,enabled:true,immediate:false,conditions:[{kind:'TITLE',positive:true,exact:false,value:''}],plan:plan()}:clone(s.rules[index]);
 if(kind==='time')d=index<0?{post:'',slots:[],enabled:true}:clone(s.schedules[index]);
 if(kind==='manual')d={post:'',comment:'',isComment:false,plan:plan()};
 edit={kind,index,d};$('#modal').hidden=false;draw(true);
}
function plan(){return {action:'DELETE',hours:1,reason:'',head:-1}}
function closeModal(){edit=null;$('#modal').hidden=true;$('#modal').innerHTML=''}
function back(){if(edit)closeModal();else if(tab){tab=0;render()}else send('exit')}
function planUI(d,isComment){
 const p=d.plan;
 const opts=Object.fromEntries(Object.entries(actions).filter(([k])=>!isComment||['DELETE','BLOCK','BOTH'].includes(k)));
 return '<label>처리 방법</label>'+select('action',opts,p.action)+
 (['BLOCK','BOTH'].includes(p.action)?'<label>차단 기간</label>'+select('hours',{1:'1시간',6:'6시간',24:'1일',168:'7일',744:'31일'},p.hours)+'<label>차단 사유</label>'+input('reason',p.reason,'한 줄로 20자 이내',false,20):'')+
 (p.action==='HEAD'?'<label>새 말머리 ID</label>'+input('head',p.head<0?'':p.head,'숫자를 입력하세요',true,9):'');
}
function conditionUI(c,i,scope){
 const opts=Object.fromEntries(Object.entries(kinds).filter(([k])=>!scope||!postOnly.includes(k)));
 return '<div class="cond"><div class="row">'+select('kind:'+i,opts,c.kind)+square('remove:'+i,'close','조건 삭제','clear')+'</div>'+
 (texts.includes(c.kind)||numbers.includes(c.kind)||c.kind==='ICON'?'<div class="group">'+input('value:'+i,c.value,c.kind==='ICON'?'쉼표로 구분한 번호':numbers.includes(c.kind)?'숫자를 입력하세요':'검색어를 입력하세요',numbers.includes(c.kind),512)+
 (texts.includes(c.kind)?select('exact:'+i,{0:'포함',1:'일치'},+c.exact,'small'):'')+'</div>':'')+
 (c.kind==='ICON'?'<button class="link" data-do="example:'+i+'">예시 3종 넣기</button><small>1조기업 림버스, 프문 경각심콘, 프문 경각심콘 댓글</small>':'')+
 segment('positive:'+i,['맞을 때','아닐 때'],c.positive?0:1)+'</div>';
}
function draw(reset=false){
 const {kind,index,d}=edit;const root=$('#modal'),y=reset?0:$('.scroll').scrollTop;
 let content='',title='',save='저장';
 if(kind==='records'){title='알림 내역';content=logs()}
 if(kind==='rule'){
  title=index<0?'새 규칙':'규칙 편집';
  content='<div class="card"><label>규칙 이름</label>'+input('name',d.name,'예시  디시콘 알림')+'<label>대상</label>'+segment('scope',scopes,d.scope)+
   '<label>조건 조합</label>'+segment('all',['모두 일치','하나만 일치'],d.all?0:1)+'</div>'+
   section('조건 '+d.conditions.length+'개','add','＋ 조건 추가')+d.conditions.map((c,i)=>conditionUI(c,i,d.scope)).join('')+
   section('처리')+'<div class="card">'+segment('immediate',['알림만','바로 처리'],+d.immediate)+(d.immediate?planUI(d,d.scope!==0):'')+
   '<div class="row section"><h3>규칙 사용</h3>'+togg('enabled',d.enabled,'규칙 사용')+'</div></div>';
 }
 if(kind==='manual'){
  title='게시물 관리';save='대상과 조치 확인';
  content='<div class="card">'+segment('isComment',['게시글','댓글'],+d.isComment)+'<label>글번호</label>'+input('post',d.post,'글번호',true,12)+
   (d.isComment?'<label>댓글 번호</label>'+input('comment',d.comment,'댓글 자체의 번호',true,12):'')+planUI(d,d.isComment)+'</div><div class="note">대상과 권한을 다시 확인한 뒤 실행 여부를 묻습니다.</div>';
 }
 if(kind==='time'){
  title=index<0?'끌올 예약':'예약 편집';
  const part=(from,to)=>'<div class="hours">'+Array.from({length:to-from},(_,i)=>i+from).map(i=>'<button class="chip '+(d.slots.includes(i)?'on':'')+'" aria-pressed="'+d.slots.includes(i)+'" data-do="slot:'+i+'">'+slot(i)+'</button>').join('')+'</div>';
  content='<div class="card"><label>글번호</label>'+input('post',d.post,'끌올할 글번호',true,12)+'<div class="row section"><h3>매일 반복</h3>'+tag(d.slots.length+' / 6','mint')+'</div><div class="group wrap">'+d.slots.map(i=>'<button class="chip on" data-do="slot:'+i+'">'+slot(i)+' ×</button>').join('')+'</div><p>한국 시간 기준입니다. 자정은 00:00입니다.</p></div>'+
  '<div class="card"><h3>오전</h3>'+part(0,24)+'<h3>오후</h3>'+part(24,48)+'</div>';
 }
 root.innerHTML='<header>'+square('close','back','뒤로','clear')+'<b>'+title+'</b><div class="clear"></div></header><div class="scroll">'+content+'</div>'+
 (kind==='records'?'':'<footer>'+(index>=0?btn('delete','','bin','danger'):'')+btn('save',save)+'</footer>');
 $('.scroll').scrollTop=y;
}
function setRules(list){send('rules',{list})}
function setTimes(list){send('times',{list})}
function saveEdit(remove){
 const {kind,index,d}=edit;
 if(kind==='manual'){send('manual',{post:d.post,comment:d.isComment?d.comment:0,plan:d.plan});return}
 const list=clone(kind==='time'?s.schedules:s.rules);
 if(remove)list.splice(index,1);else if(index<0)list.push(d);else list[index]=d;
 if(kind==='time')setTimes(list);else setRules(list);
}
function saved(){if(edit)closeModal()}
function eventKey(e){
 const el=e.target;if(!el.dataset.key||!edit)return;
 const [k,i]=el.dataset.key.split(':'),v=el.value,d=edit.d;
 if(k==='kind'){d.conditions[i]={kind:v,value:'',positive:true,exact:v==='NICK'};draw()}
 else if(k==='value')d.conditions[i].value=v;
 else if(k==='exact')d.conditions[i].exact=v==='1';
 else if(['action','reason','head','hours'].includes(k)){d.plan[k]=['hours','head'].includes(k)?(v===''?-1:Number(v)):v;if(k==='action')draw()}
 else d[k]=v;
}
document.addEventListener('input',e=>{if(e.target.tagName==='INPUT')eventKey(e)});
document.addEventListener('change',e=>{if(e.target.tagName==='SELECT')eventKey(e)});
document.addEventListener('click',e=>{
 const el=e.target.closest('[data-do]');if(!el)return;
 const [cmd,a,b]=el.dataset.do.split(':'),i=Number(a),d=edit?.d;
 switch(cmd){
 case 'tab':tab=i;render();$('#screen').scrollTop=0;return;
 case 'watch':send(s.running?'stop':'start');return;
 case 'records':case 'manual':case 'rule':case 'time':openModal(cmd,a==null?-1:i);return;
 case 'new':openModal('rule');return;
 case 'newtime':openModal('time');return;
 case 'log':send('open',{post:i});return;
 case 'target':if(!s.auth){send('login');return}openModal('manual');Object.assign(edit.d,{post:i,comment:Number(b)||'',isComment:Number(b)>0});draw(true);return;
 case 'login':case 'logout':case 'notifications':case 'update':case 'import':send(cmd);return;
 case 'interval':send('interval',{seconds:[15,30,60,180][i]});return;
 case 'background':send('background',{on:!s.bg});return;
 case 'timeon':{const l=clone(s.schedules);l[i].enabled=!l[i].enabled;setTimes(l);return}
 case 'enable':case 'up':case 'down':{
 const l=clone(s.rules);if(cmd==='enable')l[i].enabled=!l[i].enabled;else {const j=i+(cmd==='up'?-1:1);[l[i],l[j]]=[l[j],l[i]]}setRules(l);return}
 case 'close':closeModal();return;
 case 'save':saveEdit(false);return;
 case 'delete':saveEdit(true);return;
 case 'scope':if(i&&d.conditions.some(c=>postOnly.includes(c.kind))){toast('게시글 전용 조건을 먼저 삭제하세요.');return}d.scope=i;if(i&&!['DELETE','BLOCK','BOTH'].includes(d.plan.action))d.plan=plan();break;
 case 'all':d.all=i===0;break;
 case 'enabled':d.enabled=!d.enabled;break;
 case 'immediate':if(i&&!s.auth){toast('설정에서 관리자 계정을 먼저 인증하세요.');return}d.immediate=!!i;break;
 case 'isComment':d.isComment=!!i;d.plan=plan();break;
 case 'add':d.conditions.push({kind:'BODY',value:'',positive:true,exact:false});break;
 case 'positive':d.conditions[i].positive=b==='0';break;
 case 'remove':d.conditions.splice(i,1);break;
 case 'example':d.conditions[i].value='175802, 173164, 173163';break;
 case 'slot':if(d.slots.includes(i))d.slots=d.slots.filter(x=>x!==i);else if(d.slots.length===6){toast('한 글에 하루 최대 6개까지 선택하세요.');return}else {d.slots.push(i);d.slots.sort((x,y)=>x-y)}break;
 default:return;
 }
 draw();
});
send('ready');

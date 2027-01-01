// The profile page of the Mini App. The options' ids and limits are
// casting_filter/profile.py's and form.py's too, which check every change again.
/* ---------- dates: "YYYY-MM-DD", the day in Moscow; arithmetic in UTC ---------- */
const DAY=864e5,WD=["пн","вт","ср","чт","пт","сб","вс"];
const MON=["января","февраля","марта","апреля","мая","июня","июля","августа","сентября","октября","ноября","декабря"];
const mskToday=()=>new Intl.DateTimeFormat("en-CA",{timeZone:"Europe/Moscow",year:"numeric",month:"2-digit",day:"2-digit"}).format(new Date());
let today=mskToday();
const add=(d,n)=>new Date(Date.parse(d)+n*DAY).toISOString().slice(0,10);
const dow=d=>(new Date(d).getUTCDay()+6)%7;
const dd=d=>+d.slice(8), mm=d=>+d.slice(5,7)-1;
const full=d=>`${dd(d)} ${MON[mm(d)]}`, sh=d=>MON[mm(d)].slice(0,3).replace("мая","май");
const plural=(n,a,b,c)=>n%10==1&&n%100!=11?a:[2,3,4].includes(n%10)&&![12,13,14].includes(n%100)?b:c;
const days=n=>`${n} ${plural(n,"день","дня","дней")}`;
const rub=n=>String(n).replace(/\B(?=(\d{3})+$)/g," ")+" ₽";
const cap=s=>s[0].toUpperCase()+s.slice(1);
const dot=s=>{s=s.trim().split(/\s+/).join(" ");return /[.!?]$/.test(s)?s:s+"."};
const esc=s=>String(s??"").replace(/[&<>"]/g,c=>({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;"}[c]));
function runs(ds){const o=[];for(const d of [...ds].sort()){const l=o.at(-1);l&&add(l[1],1)==d?l[1]=d:o.push([d,d])}
  return o.map(([a,b])=>a==b?`${dd(a)} ${sh(a)}`:mm(a)==mm(b)?`${dd(a)}-${dd(b)} ${sh(a)}`:`${dd(a)} ${sh(a)} - ${dd(b)} ${sh(b)}`)}

/* ---------- the questions ---------- */
const KINDS=[["Съёмки",[["film","Роли в кино и сериалах","роли в кино и сериалах"],["extras","Массовка, групповка, дублёры","массовка, групповка, дублёры"],["ads","Реклама и клипы","съёмки в рекламе и клипах"],["reels","Рилс, обзоры, блогеры","рилс, обзоры, съёмки у блогеров"],["photo","Фото, каталоги, показы","фотосъёмки, каталоги, показы"],["beauty","Модели для причёсок и макияжа","модели для причёсок, макияжа и маникюра"],["tv","ТВ-шоу и реалити","участие в ТВ-шоу и реалити"],["audience","Зрители и болельщики","зрители и болельщики"]]],
["Сцена и праздники",[["theatre","Театр и мюзиклы","театр и мюзиклы"],["voice","Озвучка","озвучка и работа диктором"],["dance","Танцы","танцы и хореография"],["vocal","Вокал","вокал"],["instr","Игра на инструментах","игра на музыкальных инструментах"],["host","Ведущие","работа ведущим"],["anim","Аниматоры, ростовые куклы","работа аниматором или ростовой куклой"],["circus","Цирковые номера и фокусы","цирковые номера и фокусы"]]],
["Мероприятия",[["promo","Промо и листовки","промо и листовки"],["hostess","Хостес и встреча гостей","хостес и встреча гостей"],["tables","Модельные столы","модельные столы"],["waiter","Официанты, бармены, гардероб","официанты, бармены, гардероб"]]],
["Другая работа",[["admin","Администраторы","администратор в салоне, клубе или ресторане"],["office","Офис и продажи","офисная работа и продажи"],["courier","Курьеры и водители","курьеры и водители"],["helper","Помощники, склад, охрана","помощники, упаковка, склад, охрана"],["master","Фотографы, диджеи, визажисты","работа фотографом, видеографом, диджеем, визажистом, аквагримёром, мастером мастер-классов"]]],
["Откровенное",[["lingerie","Съёмки в белье и купальнике","съёмки в белье и купальнике"],["nude","Обнажение в кадре","обнажение в кадре"],["strip","Стриптиз и эротика","стриптиз и эротика"],["escort","Эскорт и свидания","эскорт и свидания"]]],
["График",[["perm","Постоянная работа","постоянная работа с графиком"],["night","Ночные смены","ночные смены"]]],
["Остальное",[["other","Всё, чего нет в списке","любая другая работа"]]]];
const ALLK=KINDS.flatMap(g=>g[1]),KN=Object.fromEntries(ALLK.map(k=>[k[0],k[1]]));
const SEX=[["m","Мужской"],["f","Женский"]];
const LEN=[["short","Короткие","короткие"],["mid","Средние","средней длины"],["shoulder","До плеч","до плеч"],["long","Длинные","длинные"],["bald","Бритая голова"]];
const HAIR=[["blond","Светлые","светлые","блондин","блондинка"],["ltbrown","Светло-русые","светло-русые"],["brown","Русые","русые"],["dkbrown","Тёмно-русые","тёмно-русые"],["chestnut","Каштановые","каштановые","шатен","шатенка"],["black","Чёрные","чёрные","брюнет","брюнетка"],["red","Рыжие","рыжие"],["grey","Седые","седые"],["bright","Яркие","яркого цвета (окрашены)"]];
const EYES=[["blue","Голубые"],["grey","Серые"],["green","Зелёные"],["brown","Карие"]];
const BODY=[["thin","Худощавое"],["slim","Стройное"],["mid","Среднее"],["stocky","Плотное"],["full","Полное"]];
const TYPE=[["slav","Славянский или европейский","славянский, европейский"],["south","Южный","южный: балканский, средиземноморский"],["cauc","Кавказский","кавказский"],["asian","Азиатский","азиатский"],["afr","Африканский","африканский"]];
const FEAT=[["tattoo","Тату на видном месте","тату на видном месте"],["pierce","Пирсинг на лице","пирсинг на лице"],["braces","Брекеты","брекеты"],["muscle","Подкачанное тело"],["lashes","Наращённые ресницы","наращённые ресницы","f"],["nails","Длинные ногти или гель-лак","длинные ногти или гель-лак","f"],["filler","Пластика или увеличенные губы","заметная пластика или увеличенные губы"]];
const BEARD=[["no","Нет","Бороды и усов нет."],["can","Есть, могу сбрить","Есть борода или усы, могу сбрить."],["keep","Есть, не сбрею","Есть борода или усы, сбривать не буду."]];
const TRAVEL=[["city","Только по городу","Работаю только в этом городе: в область и в другие города не езжу."],["region","Город и область","Работаю в городе и в области, в другие города не езжу."],["paid","Другие города, если оплатят дорогу","Работаю в городе и в области. В другие города езжу, только если дорогу оплачивает заказчик."],["any","Куда угодно","Работаю в городе и в области, в другие города тоже езжу."]];
const NEEDS=[["cut","Стрижка","стрижка"],["dye","Окрашивание волос","окрашивание волос"],["kiss","Поцелуи в кадре","поцелуи в кадре"],["lang","Язык, которого я не знаю"],["owncar","Своя машина","своя машина"],["med","Медкнижка","медкнижка"],["tax","Само­занятость или ИП","самозанятость или ИП"],["ru","Гражданство РФ","гражданство РФ"],["edu","Актёрское образование","актёрское образование"],["exp","Опыт съёмок","опыт съёмок"]];
const get=(L,id)=>L.find(x=>x[0]==id);
/* the form for applications (form.py) */
const TAX=[["self","Само­занятость"],["ip","ИП"],["both","И то и другое"],["no","Нет"]];
const FIRST=[["mine","Мой"],["agent","Агента"]];
const FILES=[["video","Видеовизитка"],["profile","Фото в профиль"],["front","Фото анфас"],["photo","Другие фото"]];

/* ---------- the answers, and saving them ---------- */
const olderOk=p=>p.older&&p.play&&p.play[0]<p.older&&p.older<=p.play[1];
const hourOk=p=>!(p.shift&&p.hour)||p.hour*12>=p.shift;
function groups(p,day){const g=new Map();for(const d of Object.keys(p.days).sort())if(d>=day){const k=JSON.stringify([p.days[d],!!p.onl[d]]);g.set(k,[...(g.get(k)||[]),d])}
  return [...g].map(([k,ds])=>[...JSON.parse(k),ds])}


const tg=window.Telegram?.WebApp;
// P: the answers. T: the text the filter reads, from the bot.
let P=null,T="",FT="",BOT=null;  // FT: the text the application bot writes from; BOT: its @name
const NESTED=["off","cond","days","onl","form","files"];
const WHO=(tg?.initDataUnsafe?.user?.first_name??"").slice(0,40);
const TAG="queue:"+(tg?.initDataUnsafe?.user?.id??"");
// What isn't saved yet, as one change; sent: the part on its way. Kept on the
// phone too, for when it closes meanwhile.
let queue={},sent=null,timer=0,tries=0,clearSt=0;
const merge=(a,b)=>{const o={...a};for(const k in b){o[k]=NESTED.includes(k)?{...o[k],...b[k]}:b[k];
  if(k=="files")for(const i in b[k])o[k][i]=[...new Set([...(a[k]?.[i]||[]),...b[k][i]])]}return o};
// had: what the bot holds, by answer. seen: per answer in the queue, all the bot
// may hold if nobody else changed it: what it had, and what was sent since. A
// queue left on the phone doesn't go over anything else (load).
let had={},seen={};
const each=(c,f)=>{for(const k in c)if(NESTED.includes(k))for(const i in c[k])f(k+"."+i,c[k][i],k,i);else f(k,c[k],k)};
const norm1=v=>v==null||v===""||v===false||(Array.isArray(v)&&!v.length)?"":JSON.stringify(Array.isArray(v)?[...v].sort():v);
const held=s=>{const o={};each({...s.answers,started:s.started,maybe:s.maybe,form:s.form||{}},(p,v)=>o[p]=norm1(v));return o};
const settle=()=>{const o={};each(queue,(p,v,k)=>{if(k!="files")o[p]=[had[p]??""]});seen=o};
const waiting=()=>sent||Object.keys(queue).length>0;
function keep(){const q=merge(sent||{},queue);try{Object.keys(q).length?localStorage.setItem(TAG,JSON.stringify({q,seen})):localStorage.removeItem(TAG)}catch{}
  try{waiting()?tg.enableClosingConfirmation():tg.disableClosingConfirmation()}catch{}}
function status(s,gone){const e=$("stat");clearTimeout(clearSt);if(e.textContent!=s)e.textContent=s;if(gone)clearSt=setTimeout(()=>e.textContent="",2000)}
/* put("height",170), put("off",true,"promo"), null clears; put("files",[ids to drop],"front") */
function put(k,v,id){if(k!="files")seen[id===undefined?k:k+"."+id]??=[had[id===undefined?k:k+"."+id]??""];queue=merge(queue,{[k]:id===undefined?v:{[id]:v}});keep();clearTimeout(timer);tries=0;timer=setTimeout(flush,id===undefined&&typeof v!="boolean"?800:150)}
async function api(change){const c=new AbortController(),t=setTimeout(()=>c.abort(),20000);
  try{return await fetch("/api/profile",{method:change?"PATCH":"GET",headers:{Authorization:"tma "+tg.initData,...(change&&{"Content-Type":"application/json"})},body:change&&JSON.stringify(change),signal:c.signal,keepalive:!!change})}
  finally{clearTimeout(t)}}
async function flush(){clearTimeout(timer);if(sent||!waiting())return;
  sent=queue;queue={};each(sent,(p,v)=>seen[p]?.push(norm1(v)));keep();status("Сохраняю...");let r=null,s=null;
  try{r=await api(sent);if(r.ok)s=await r.json()}catch{}
  if(s){sent=null;tries=0;T=s.text;FT=s.form_text;had=held(s);settle();keep();if(!queue.files)setFiles(s.files);if($("txt"))$("txt").textContent=T||EMPTY;if($("ftxt"))$("ftxt").textContent=FT||FEMPTY;
    if(s.bad.length)status("Не сохранено: проверь ответы");else status("Сохранено",true);
    if(waiting())flush();return}
  // The bot can't take it as it is: sent again, it would hold up all the rest.
  if(r&&[400,413].includes(r.status)){sent=null;settle();keep();if(waiting())return flush();return status("Не сохранено: проверь ответы")}
  queue=merge(sent,queue);sent=null;keep();
  if(r&&[401,403].includes(r.status))return closed(r.status);
  status("Нет связи, сохраню позже");timer=setTimeout(flush,[2,5,15,30][Math.min(tries++,3)]*1000)}
addEventListener("online",()=>{if(P)flush()});
const EMPTY="Пока пусто: ограничений нет.",FEMPTY="Пока пусто.";
function closed(code){P=null;$("bar").hidden=true;try{tg.BackButton.hide()}catch{}
  const[h,t,again]=code==403?["Нет доступа","Профиль открывается по приглашению."]:code==401?["Открой заново","Закрой профиль и открой его ещё раз из бота. Несохранённое не пропадёт."]:["Не получилось загрузить профиль","Проверь связь и попробуй ещё раз.",1];
  app.innerHTML=head(h,t)+(again?`<button class="main" id="retry">Повторить</button>`:"")}
async function load(){app.innerHTML=`<p class="mute">Загружаю профиль...</p>`;
  if(!tg?.initData)return closed(401);
  let r=null,s=null;try{r=await api();if(r.ok)s=await r.json()}catch{}
  if(!s)return closed(r?.status);
  had=held(s);queue={};seen={};let old=null,lost=false;try{old=JSON.parse(localStorage.getItem(TAG))}catch{}
  each(old?.q,(p,v,k,i)=>{if(k!="files"&&!old.seen?.[p]?.includes(had[p]??"")){if(norm1(v)!=(had[p]??""))lost=true;return}
    queue=merge(queue,{[k]:i===undefined?v:{[i]:v}});if(k!="files")seen[p]=old.seen[p]});
  // A day's online switch goes with its mark: not without the one it was set with.
  for(const d in queue.onl||{})if(d in(old.q.days||{})&&!(d in(queue.days||{}))){delete queue.onl[d];delete seen["onl."+d];lost=true}
  if(queue.onl&&!Object.keys(queue.onl).length)delete queue.onl;keep();
  const a=s.answers;P={...a,started:s.started,old:s.old,maybe:s.maybe,off:new Set(Object.keys(a.off||{})),cond:a.cond||{},days:a.days||{},onl:a.onl||{},form:s.form,files:s.files||{}};T=s.text;FT=s.form_text;BOT=s.bot;
  // On top of the bot's answers, those that didn't get to it last time.
  for(const k in queue){const q=queue[k];if(k=="form"&&!P.form)continue;if(k=="files"){for(const i in q)dropFiles(i,q[i]);continue}if(k=="off")for(const i in q)q[i]?P.off.add(i):P.off.delete(i);
    else if(NESTED.includes(k))for(const i in q)q[i]?P[k][i]=q[i]:delete P[k][i];
    else if(q===null)delete P[k];else P[k]=q}
  for(const d in P.onl)if(!P.days[d]||P.days[d][0]=="pay")delete P.onl[d];
  const want=new URLSearchParams(location.search).get("s");
  if(!P.started&&!P.old&&!P.sex&&!["dates","form"].includes(want)){tour=true;show("me")}else show(want||"home");
  if(waiting())flush();else if(lost)status("Старые правки не сохранил: ответы уже меняли")}
function dropFiles(k,ids){const L=(P.files[k]||[]).filter(x=>!ids.includes(x));L.length?P.files[k]=L:delete P.files[k]}
function setFiles(f){f=f||{};if(!P||JSON.stringify(f)==JSON.stringify(P.files))return;P.files=f;if(cur=="ffile")show(cur)}

/* ---------- small pieces of a screen ---------- */
const $=id=>document.getElementById(id);
const app=$("app"),barin=$("barin");
const opt=(k,v,t,on,multi)=>`<label class="opt"><input type="${multi?"checkbox":"radio"}" id="o-${k}-${v||"none"}" name="${k}" value="${v}" ${on?"checked":""}><span class="face">${t}</span></label>`;
const one=(k,title,L,o={})=>`<fieldset id="fs-${k}" ${o.dis?"disabled":""}><legend class="lab" style="margin-bottom:8px">${title}</legend><div class="opts ${o.wide?"one":""}">${(o.must?"":opt(k,"","Не указано",!P[k]))+L.map(x=>opt(k,x[0],x[1],P[k]==x[0])).join("")}</div>${o.hint?`<p class="mute">${o.hint}</p>`:""}</fieldset>`;
const gone=(k,title,L,def="")=>{const v=P.form[k]||def;return `<fieldset id="fs-${k}"><legend class="lab" style="margin-bottom:8px">${title}</legend><div class="opts">${(def?"":opt("form."+k,"","Не указано",!v))+L.map(x=>opt("form."+k,x[0],x[1],v==x[0])).join("")}</div></fieldset>`};
const many=(k,title,L)=>`<fieldset><legend class="lab" style="margin-bottom:8px">${title} <span class="mute" style="font-weight:400">можно несколько</span></legend><div class="opts">${L.map(x=>opt(k,x[0],x[1],(P[k]||[]).includes(x[0]),1)).join("")}</div></fieldset>`;
const inp=(k,label,val,o={})=>`<div class="fld"><label class="lab" for="f-${k}">${label}</label><input class="in" id="f-${k}" data-f="${k}" ${o.num?'inputmode="numeric"':""} ${o.max?`maxlength="${o.max}"`:""} ${o.type?`type="${o.type}"`:""} autocomplete="off" value="${esc(val)}" aria-describedby="h-${o.h||k}">${o.h?"":`<p class="hint" id="h-${k}"></p>`}</div>`;
const sw=(id,label,on,dis)=>`<span class="sw"><input type="checkbox" role="switch" id="${id}" aria-label="${label}" ${on?"checked":""} ${dis?"disabled":""}><span class="face"></span></span>`;
const head=(t,sub)=>`<h1 id="h" tabindex="-1">${t}</h1>${sub?`<p class="mute">${sub}</p>`:""}`;

/* ---------- text fields: parse gives {v} or {e} ---------- */
const digits=s=>s.replace(/[\s ₽]/g,"");
const num=(a,b,msg)=>s=>{s=digits(s);if(!/^\d+$/.test(s))return{e:"Только цифры, например "+(a>=500?5000:a>=140?170:a>=50?800:25)};s=+s;return s<a||s>b?{e:msg}:{v:s}};
const F={
 height:{p:num(140,220,"Рост в сантиметрах, от 140 до 220"),h:()=>"Например, 168"},
 size:{p:s=>{const m=digits(s).match(/^(\d\d)(?:-(\d\d))?$/);return m&&m[1]>=38&&m[1]<=70&&m[1]%2==0&&(!m[2]||(+m[2]==+m[1]+2&&m[2]<=70))?{v:m[0]}:{e:"Российский размер: 44 или 44-46"}},h:()=>"Российский: 44 или 44-46"},
 age:{p:num(1,99,"Возраст от 1 до 99"),h:()=>"Сколько тебе лет. Например, 24"},
 older:{p:num(5,90,"Возраст от 5 до 90"),h:()=>!P.play?"Сначала укажи игровой возраст":P.older&&!olderOk(P)?"Вне игрового возраста, поэтому не учитывается":P.older?`Роли ${P.older}-${P.older+10} не придут, а ${P.older-3}-${P.older+5} придут.`:"Например, 25: роли 25-35 не придут, а 22-30 придут."},
 shift:{p:num(500,1e6,"Сумма от 500 ₽"),h:()=>P.shift?`Короткую смену бот пересчитает: за 6 часов - от ${rub(Math.ceil(P.shift/2))}.`:"Например, 4000. Короткие смены бот пересчитает."},
 hour:{p:num(50,1e5,"Ставка от 50 ₽"),h:()=>"Только если в посте ставка за час.",x:()=>hourOk(P)?"":`12 часов по ${rub(P.hour)} - меньше минимума за смену. Поставь от ${rub(Math.ceil(P.shift/12))} или сотри.`},
 city:{p:s=>({v:s}),h:()=>"Например, Москва"},
 langs:{p:s=>({v:s}),h:()=>"Например: английский свободно, испанский"},
};
/* the form's fields: t label, h hint, p parse; area: long text */
const like=(re,e)=>s=>re.test(s)?{v:s}:{e},MAIL=like(/^[^\s@]+@[^\s@]+\.[\p{L}\d_]+$/u,"Не похоже на адрес почты"),URLP=like(/^https?:\/\/\S+$/,"Вставь ссылку целиком, она начинается с https://");
const G={
 name:{t:"Фамилия, имя, отчество",max:100},
 birth:{t:"Дата рождения",type:"date",h:"Возраст в заявках бот посчитает сам.",p:s=>/^\d{4}-/.test(s)&&s>="1920-01-01"&&s<=today?{v:s}:{e:"Проверь год"}},
 citizen:{t:"Гражданство",max:60},
 weight:{t:"Вес, кг",num:1,max:3,h:" ",p:s=>/^\d+$/.test(s)&&s>=20&&s<=250?{v:+s}:{e:"От 20 до 250"}},
 shoe:{t:"Размер обуви",max:4,h:" ",p:s=>{s=s.replace(".",",");return /^(2[5-9]|3\d|4\d|50)(,5)?$/.test(s)?{v:s}:{e:"Например, 42 или 42,5"}}},
 edu:{t:"Образование",area:1000,h:"Институт, мастерская, курсы, год выпуска."},
 theatre:{t:"Опыт в театре",area:3000},
 film:{t:"Опыт в кино",area:3000},
 skills:{t:"Навыки",area:1500,h:"Перечисли все. В заявку бот впишет только те, о которых спрашивает кастинг."},
 phone:{t:"Мой телефон",type:"tel",max:25,h:"Например, +7 900 123-45-67",p:like(/^\+?[\d\s()-]{7,25}$/,"Только цифры, пробелы, скобки и дефисы")},
 agent:{t:"Телефон агента",max:100,h:"Можно с именем."},
 mail:{t:"Почта",type:"email",max:100,h:"Её бот пишет, если просят почту.",p:MAIL},
 mail2:{t:"Вторая почта",type:"email",max:100,h:"Например, на Google: её - если просят именно там.",p:MAIL},
 tg:{t:"Telegram",max:100},
 inst:{t:"Инстаграм",max:200},
 vk:{t:"ВКонтакте",max:200},
 kinolift:{t:"Кинолифт",max:200},
 sites:{t:"Другие профессиональные платформы",area:1000,h:"Кинолифт и эти ссылки бот вписывает, только если их просят."},
 video:{t:"Видеовизитка",type:"url",max:500,h:" ",p:URLP},
 video2:{t:"Видеовизитка, вторая ссылка",type:"url",max:500,h:" ",p:URLP},
 photo:{t:"Фотовизитка",type:"url",max:500,h:" ",p:URLP},
 photo2:{t:"Фотовизитка, вторая ссылка",type:"url",max:500,h:" ",p:URLP},
 other:{t:"Другое",area:8000},
};
const gf=k=>{const g=G[k],v=esc(P.form[k]),a=`class="in" id="f-${k}" data-f="${k}" ${g.h?`aria-describedby="h-${k}"`:""} maxlength="${g.area||g.max||20}"`;
  return `<div class="fld"><label class="lab" for="f-${k}">${g.t}</label>${g.area?`<textarea ${a}>${v}</textarea>`:`<input ${a} type="${g.type||"text"}" ${g.num?'inputmode="numeric"':""} autocomplete="off" value="${v}">`}${g.h?`<p class="hint low" id="h-${k}">${g.h}</p>`:""}</div>`};
function gfield(el,done){const k=el.dataset.f,g=G[k],s=el.value.trim(),h=$("h-"+k),had=P.form[k]??"";let r=s?g.p?g.p(s):{v:s}:{v:""};
  if(r.v!==undefined&&r.v!==had){r.v===""?delete P.form[k]:P.form[k]=r.v;put("form",r.v===""?null:r.v,k)}
  if(!h||!g.p)return;const e=r.e&&(done||h.classList.contains("bad"))?r.e:"";
  h.textContent=e||g.h;h.classList.toggle("bad",!!e);el.setAttribute("aria-invalid",!!e)}
function hint(k,err){const e=err||F[k]?.x?.()||"",h=$("h-"+k),i=$("f-"+k);if(!h)return;h.textContent=e||F[k].h();h.classList.toggle("bad",!!e);i?.setAttribute("aria-invalid",!!e)}
function play(done){const a=digits($("f-pa").value),b=digits($("f-pb").value),h=$("h-play");let e="";
  if(!a&&!b){if(P.play)delete P.play,put("play",null)}
  else if(!a||!b)e="Заполни оба поля или оставь оба пустыми";
  else if(!/^\d+$/.test(a+b)||+a<5||+b>90)e="Возраст цифрами, от 5 до 90";
  else if(+a>+b)e="Первое число должно быть меньше";
  else if(String(P.play)!=[+a,+b])P.play=[+a,+b],put("play",P.play);
  if(!done&&!h.classList.contains("bad"))e="";
  h.textContent=e||"Каких ролей ждёшь. Если пусто, бот сравнивает с настоящим возрастом.";h.classList.toggle("bad",!!e);
  $("f-older").disabled=!P.play;hint("older")}
function girth(done){const v=[0,1,2].map(i=>digits($("f-g"+i).value)),h=$("h-girth");let e="";
  if(v.every(x=>!x)){if(P.girth)delete P.girth,put("girth",null)}
  else if(v.some(x=>!x))e="Заполни все три или оставь все пустыми";
  else if(v.some(x=>!/^\d+$/.test(x)||+x<40||+x>180))e="Сантиметры цифрами, от 40 до 180";
  else if(String(P.girth)!=String(v.map(Number)))P.girth=v.map(Number),put("girth",P.girth);
  if(!done&&!h.classList.contains("bad"))e="";
  h.textContent=e||"Пригодится для модельных съёмок. Например, 90, 60, 90";h.classList.toggle("bad",!!e)}
function field(el,done){const k=el.dataset.f;if(G[k])return gfield(el,done);if(/^g\d$/.test(k))return girth(done);if(k=="pa"||k=="pb")return play(done);
  if(k=="cond"){const id=el.dataset.kind,v=el.value.trim();if(v==(condOf(id)||""))return;if(id=="free"){P.free_cond=v;put("free_cond",v||null)}else{P.cond[id]=v;put("cond",v,id)}paintKind(id);return}
  if(k=="own"){$("cnt").textContent=`${el.value.length} из 1000`;const v=el.value.trim();if(v!=(P.own||"")){P.own=v;put("own",v||null)}return}
  if(!F[k])return;
  const s=el.value.trim(),bad=$("h-"+k).classList.contains("bad");
  if(!s&&k=="age"&&P.started)return hint(k,done?`Без возраста нельзя. Пока действует прежний: ${P.age}`:"");
  if(!s){if(P[k]!==undefined){delete P[k];put(k,null)}hint(k)}
  else{const r=F[k].p(s);if(r.e)hint(k,done||bad?r.e:"");else{if(P[k]!==r.v){P[k]=r.v;put(k,r.v)}hint(k)}}
  if(k=="shift"&&$("h-hour"))hint("hour")}

/* ---------- kinds of work ---------- */
const isOn=id=>id=="free"?!P.free_off:!P.off.has(id), condOf=id=>id=="free"?P.free_cond:P.cond[id];
const setOn=(id,on)=>{if(id=="free"){P.free_off=!on;put("free_off",!on)}else{on?P.off.delete(id):P.off.add(id);put("off",!on,id)}};
const under=id=>!isOn(id)?"Не присылать":condOf(id)?cap(condOf(id)):"Присылать";
const kindRow=(id,t)=>`<div class="row ${isOn(id)?"":"off"}" id="r-${id}"><button class="name" id="n-${id}" data-go="kind-${id}"><b>${t}</b><small id="u-${id}">${esc(under(id))}</small></button>${sw("s-"+id,t,isOn(id))}</div>`;
// Which instruments: asked right in the list, it is that kind's condition.
const instr=()=>`<div class="row sub"><input class="in" id="f-instr" data-f="cond" data-kind="instr" maxlength="150" autocomplete="off" aria-label="На чём играешь" placeholder="Например: только гитара" value="${esc(P.cond.instr)}" ${isOn("instr")?"":"disabled"}></div>`;
function paintKind(id){if(id=="instr"&&$("f-instr"))$("f-instr").disabled=!isOn(id);$("r-"+id)?.classList.toggle("off",!isOn(id));if($("u-"+id))$("u-"+id).textContent=under(id);if($("s-"+id))$("s-"+id).checked=isOn(id)}
const grpText=i=>KINDS[i][1].every(k=>P.off.has(k[0]))?"Включить все":"Выключить все";

/* ---------- calendar ---------- */
let page=0,sel=new Set(),mode="days",from=null,undo=null,msg="";
const markText=m=>m[0]=="busy"?"не могу весь день":m[0]=="short"?"только короткие смены":m[0]=="hours"?"не могу "+[m[1]&&"с "+m[1],m[2]&&"до "+m[2]].filter(Boolean).join(" "):`только от ${rub(m[1])}`;
function cellText(m){if(!m)return"";if(m[0]=="busy")return"не могу";if(m[0]=="short")return"коротк.";
  if(m[0]=="hours"){const[a,b]=[m[1],m[2]].map(x=>x&&(x.endsWith(":00")?+x.slice(0,2):NaN));return Number.isNaN(a)||Number.isNaN(b)?"часы":m[1]&&m[2]?`${a}-${b}`:m[1]?`с ${a}`:`до ${b}`}
  return m[1]<1000?"от "+m[1]:"от "+String(Math.round(m[1]/100)/10).replace(".",",")+"к"}
const first=()=>add(today,-dow(today)+35*page);
function paintCal(){const s=first(),e=add(s,34);$("span").textContent=`${full(s)} - ${full(e)}`;$("pv").disabled=!page;$("nx").disabled=page==3;
  [...$("cal").querySelectorAll(".day")].forEach((b,i)=>{const d=add(s,i),past=d<today,m=past?null:P.days[d],mo=dd(d)==1||i==0;
    b.dataset.d=d;b.disabled=past;b.className=`day ${m?m[0]=="busy"?"busy":"cond":""} ${d==today?"today":""}`;
    b.setAttribute("aria-pressed",sel.has(d));b.setAttribute("aria-label",`${full(d)}, ${WD[dow(d)]}${m?", "+markText(m):""}`);
    b.children[0].textContent=mo?`${dd(d)} ${sh(d)}`:dd(d);b.children[0].className=mo?"m":"";b.children[1].textContent=cellText(m)});
  const has=sel.size>0,marked=[...sel].some(d=>P.days[d]);
  for(const a of ["busy","short","hours","pay"])$("a-"+a).setAttribute("aria-disabled",!has);
  $("a-clear").setAttribute("aria-disabled",!marked);$("a-undo").setAttribute("aria-disabled",!undo);
  const L=[...sel].sort(),d=L[0];
  $("say").textContent=msg||(from?`Начало: ${full(d)}. Теперь нажми последний день.`:!has?(mode=="days"?"Выбери дни, потом нажми, что с ними.":"Нажми первый день периода."):
    L.length==1?`${full(d)}, ${WD[dow(d)]}`+(P.days[d]?": "+markText(P.days[d])+".":". Отметки нет."):`${plural(L.length,"Выбран","Выбрано","Выбрано")} ${days(L.length)}: ${runs(L).slice(0,3).join(", ")}${runs(L).length>3?"...":""}`);
  const g=groups(P,today);$("marks").innerHTML=g.length?`<div class="list">${g.map(([m,on,ds],i)=>`<div class="row"><button class="name" id="g-${i}" data-g="${ds.join()}"><b>${cap(esc(markText(m)))}</b><small style="white-space:normal">${runs(ds).join(", ")}</small></button></div>${m[0]=="pay"?"":`<div class="row"><span class="name"><small>Онлайн-работу всё равно присылать</small></span>${sw("w-"+i,"Онлайн-работу всё равно присылать: "+esc(markText(m))+", "+runs(ds).join(", "),on||P.online,P.online)}</div>`}`).join("")}</div>`:`<p class="mute">Отметок нет: бот считает, что ты можешь в любой день.</p>`}
function mark(m){const L=[...sel];undo=L.map(d=>[d,P.days[d],P.onl[d]]);for(const d of L)setDay(d,m);
  msg=cap(runs(L).slice(0,3).join(", "))+(runs(L).length>3?"...":"")+": "+(m?markText(m):"отметка снята")+".";sel.clear();from=null}
function setDay(d,m){m?P.days[d]=m:delete P.days[d];put("days",m||null,d);if(!m||m[0]=="pay")setOnl(d,false)}
// Online work in spite of the day's mark.
function setOnl(d,on){if(!!on==!!P.onl[d])return;on?P.onl[d]=true:delete P.onl[d];put("onl",on||null,d)}
function act(a){msg="";
  if(a=="undo"){if(undo){for(const[d,m,on]of undo){setDay(d,m);setOnl(d,on)}undo=null;msg="Вернул как было."}}
  else if(!sel.size)msg="Сначала выбери дни в календаре.";
  else if(a=="clear"){if([...sel].some(d=>P.days[d]))mark(null);else msg="На выбранных днях отметок нет."}
  else if(a=="busy"||a=="short")mark([a]);
  else return go(a=="hours"?"hours":"sum");
  paintCal()}
const onlText=()=>P.online?"Присылать":"По отметкам";
const same=t=>{const L=[...sel].map(d=>JSON.stringify(P.days[d]||0));const m=L.length&&L.every(x=>x==L[0])?JSON.parse(L[0]):0;return m&&m[0]==t?m:[t,"",""]};

/* ---------- screens ---------- */
const TOUR=["me","place","work","pay","dates","look","needs","own"];
let cur="home",tour=false,need=false;const scr={};
const listN=(L,n)=>L.slice(0,n).join(", ")+(L.length>n?` и ещё ${L.length-n}`:"");
const lbl=(L,k)=>P[k]&&get(L,P[k])[1].toLowerCase();
const BRIEF={
 dates(){const L=Object.keys(P.days).filter(d=>d>=today).sort(),r=runs(L);return !L.length?"Отметок нет":r.slice(0,2).join(", ")+(r.length>2?` и ещё ${days(L.filter(d=>!runs(L.slice(0,L.indexOf(d)+1))[2]?false:true).length)}`:"")},
 work(){const c=ALLK.filter(k=>!P.off.has(k[0])&&P.cond[k[0]]).length;return [P.off.size&&"Выключено: "+P.off.size,c&&(P.off.size?"с условием: ":"С условием: ")+c].filter(Boolean).join(", ")||"Всё"},
 pay(){return cap([P.shift&&`от ${rub(P.shift)} за смену`,P.hour&&hourOk(P)&&`от ${rub(P.hour)} в час`,P.free_off&&"без бесплатных"].filter(Boolean).join(", ")||"любая")},
 me(){return cap([P.sex&&get(SEX,P.sex)[1].toLowerCase(),P.age&&`${P.age} ${plural(P.age,"год","года","лет")}`,P.play&&`играю ${P.play.join("-")}`].filter(Boolean).join(", ")||"не заполнено")},
 look(){return cap([P.height&&P.height+" см",P.len=="bald"?"бритая голова":lbl(HAIR,"hair"),P.eyes&&"глаза "+lbl(EYES,"eyes"),lbl(BODY,"body")].filter(Boolean).slice(0,3).join(", ")||"не заполнено")},
 place(){return !P.city&&!P.travel?"Где угодно":!P.city?"Укажи город":P.city+(P.travel?", "+lbl(TRAVEL,"travel"):". Выбери, куда ездить")},
 needs(){const L=NEEDS.filter(x=>(P.needs||[]).includes(x[0])).map(x=>x[1].toLowerCase());return cap(L.length?listN(L,2):"ограничений нет")},
 own(){return P.own||"Не заполнено"}};
const TITLE={dates:"Когда не могу",work:"Что присылать",pay:"Оплата",me:"Кто я",look:"Внешность",place:"Город и поездки",needs:"Чего не предлагать",own:"Своими словами"};
const FTITLE={fme:"О себе",fexp:"Образование, опыт, навыки",fcon:"Контакты",fweb:"Соцсети и платформы",fcard:"Визитки по ссылкам",ffile:"Фото и видео",fother:"Другое"};
const FKEYS={fme:["name","birth","citizen","tax","weight","shoe"],fexp:["edu","theatre","film","skills"],fcon:["phone","agent","mail","mail2","tg"],fweb:["inst","vk","kinolift","sites"],fcard:["video","video2","photo","photo2"],fother:["other"]};
const SHORT={name:"ФИО",tax:"самозанятость",weight:"вес",phone:"телефон",agent:"агент",sites:"другие платформы",video2:"видеовизитка 2",photo2:"фотовизитка 2"};
const FBRIEF=s=>{if(s=="ffile"){const L=FILES.filter(f=>P.files[f[0]]);return L.length?L.map(f=>`${f[1].toLowerCase()}: ${P.files[f[0]].length}`).join(", "):"Пока нет"}
  if(s=="fother")return P.form.other||"Пусто";const K=FKEYS[s],no=K.filter(k=>!P.form[k]);
  return !no.length?"Заполнено":no.length==K.length?"Не заполнено":"Осталось: "+no.map(k=>SHORT[k]||(/^(Tele|ВК|Инст|Кино)/.test(G[k].t)?G[k].t:G[k].t.toLowerCase())).join(", ")};
const link=(k,t,small)=>`<div class="row"><button class="name" id="b-${k}" data-go="${k}"><b>${t}</b><small>${esc(cap(small))}</small></button><span class="chev" aria-hidden="true">›</span></div>`;
const fdone=()=>{const K=Object.values(FKEYS).flat().filter(k=>k!="other");return[K.filter(k=>P.form[k]).length,K.length]};

/* ---------- search over the settings ---------- */
let q="",aim=null,hits=[];
const norm=s=>s.toLowerCase().replace(/ё/g,"е").replace(/\u00ad/g,"");
const SYN={film:"актёр",instr:"музыка гитара пианино скрипка барабаны",voice:"диктор дубляж",anim:"праздники детские",photo:"модель каталог",waiter:"официант бармен",courier:"доставка",free:"бартер опыт tfp",promo:"промоутер",dance:"танцор"};
function index(){const I=[],add=(t,s,id,w="")=>I.push({t,s,id,w:norm(t+" "+w)});
  for(const k in TITLE)add(TITLE[k],k,"",{dates:"календарь занят даты дни отпуск",pay:"деньги гонорар ставка",needs:"требования",own:"пожелания другое"}[k]);
  for(const[t,s,id,w]of[["Возраст","me","f-age"],["Игровой возраст","me","f-pa"],["Не присылать роли от возраста","me","f-older"],["Рост","look","f-height"],["Размер одежды","look","f-size"],["Обхваты: грудь, талия, бёдра","look","f-g0","параметры"],["Город","place","f-city"],["Языки, кроме русского","needs","f-langs","английский иностранный"],["Оплата за смену","pay","f-shift","минимум"],["Оплата за час","pay","f-hour","почасовая минимум"]])add(t,s,id,w);
  for(const[k,t,L,s]of[["sex","Пол",SEX,"me"],["len","Длина волос",LEN,"look"],["hair","Цвет волос",HAIR,"look"],["eyes","Глаза",EYES,"look"],["body","Телосложение",BODY,"look"],["type","Типаж",TYPE,"look"],["feat","Есть у меня",FEAT.filter(x=>!x[3]||x[3]==P.sex),"look"],...(P.sex=="m"?[["beard","Борода и усы",BEARD,"look"]]:[]),["travel","Куда ездить на работу",TRAVEL,"place"],["needs","Не присылать, если нужны",NEEDS,"needs"]]){
    if(k!="feat"&&k!="needs")add(t,s,"fs-"+k,k=="travel"?"командировка область":"");
    for(const x of L)add(`${t}: ${x[1]}`,s,`o-${k}-${x[0]}`),I.at(-1).w=norm(x[1]+" "+(k=="feat"||k=="hair"?x.slice(2).join(" "):""))}
  for(const[id,t,w]of ALLK)I.push({kind:id,t,w:norm(t+" "+w+" "+(SYN[id]||""))});
  I.push({kind:"free",t:"Бесплатная работа",w:norm("Бесплатная работа "+SYN.free)});
  add("Сомнительные кастинги","home","maybe");add("Онлайн-работа в любое время","dates","online","удалённо удалёнка дистанционно из дома видеосвязь");
  if(P.form){for(const s in FTITLE)add(FTITLE[s],s,"",s=="ffile"?"фотографии анфас профиль видеовизитка":"");
    for(const s in FKEYS)for(const k of FKEYS[s])if(k!="other")add(k=="tax"?"Самозанятость или ИП":G[k].t,s,k=="tax"?"fs-tax":"f-"+k,{name:"фио",inst:"instagram",vk:"вк",tg:"телеграм тг",mail:"email яндекс",mail2:"email gmail гугл google",edu:"институт мастерская курсы",video:"яндекс диск",photo:"яндекс диск",video2:"гугл google диск",photo2:"гугл google диск"}[k]);
    add("Какой телефон писать в заявке","fcon","fs-first","номер приоритет агент")}
  return I}
function search(s){const ws=norm(s).match(/[a-zа-я0-9]+/g)||[];if(!ws.length)return[];
  const cut=w=>w.slice(0,w.length>5?-2:w.length>3?-1:undefined),I=index().map(e=>({...e,W:e.w.split(/[^a-zа-я0-9]+/)}));
  const by=f=>I.filter(e=>ws.every(w=>e.W.some(x=>x.startsWith(f(w)))));
  return [...new Set([...by(w=>w),...by(cut)])].slice(0,25)}
function paintSearch(){const on=!!q.trim();$("rest").hidden=on;$("found").hidden=!on;if(!on)return;hits=search(q);
  $("found").innerHTML=hits.length?`<div class="list">${hits.map((e,i)=>e.kind?kindRow(e.kind,e.t):`<div class="row"><button class="name" id="hit-${i}" data-hit="${i}"><b>${esc(e.t)}</b><small>${e.s=="home"?"Мой профиль":TITLE[e.s]||"Анкета для заявок: "+(e.id?FTITLE[e.s].toLowerCase():"раздел")}</small></button><span class="chev" aria-hidden="true">›</span></div>`).join("")}</div>`
    :`<p class="mute">Такой настройки нет. Особые пожелания можно написать в «Своими словами».</p>`}

const V={
 // Whose it is: a link made by someone else would open theirs.
 home:()=>head(WHO?`Профиль: ${esc(WHO)}`:"Мой профиль",P.started?"Кастинги приходят по этому профилю.":P.old&&P.sex?"Здесь твой прежний профиль. Проверь его и включи.":P.old?"Кастинги пока приходят по прежнему тексту. Ответь на то, что для тебя важно, и включи этот профиль.":"Ответь на то, что для тебя важно. Пустое бот не учитывает.")+
  `<input class="in" id="find" type="search" enterkeyhint="search" autocomplete="off" placeholder="Поиск по настройкам" aria-label="Поиск по настройкам" value="${esc(q)}"><div id="found" hidden></div><div id="rest">
  <div class="list">${Object.keys(TITLE).map(k=>link(k,TITLE[k],BRIEF[k]())).join("")}</div>
  ${P.form?`<div class="grp"><div class="list">${link("form","Анкета для заявок",(([a,b])=>a?`Заполнено ${a} из ${b}`:"Не заполнена")(fdone()))}</div><p class="mute">Из неё второй бот пишет отклики. На то, какие кастинги приходят, она не влияет.</p></div>`:""}
  <div class="grp"><div class="list"><div class="row"><span class="name"><b>Сомнительные кастинги</b><small id="mb">${P.maybe?"Присылать":"Не присылать"}</small></span>${sw("maybe","Присылать сомнительные кастинги",P.maybe)}</div></div>
  <p class="mute">Когда из поста не ясно, подходит ли он: не указана оплата, возраст роли на границе, неизвестна длина смены.</p></div>
  <div class="list"><div class="row"><button class="name" id="b-text" data-go="text"><b>Как это прочитает бот</b><small>Готовый текст из твоих ответов</small></button><span class="chev" aria-hidden="true">›</span></div></div></div>`,
 form:()=>head("Анкета для заявок","Второй бот берёт отсюда ответы, когда пишет отклик. Рост, размеры, внешность и языки он берёт из профиля, здесь их повторять не нужно.")+
  `<div class="list">${Object.keys(FTITLE).map(k=>link(k,FTITLE[k],FBRIEF(k))).join("")}</div><div class="list">${link("ftext","Как это прочитает бот заявок","Готовый текст из твоих ответов")}</div>`,
 ftext:()=>head("Как это прочитает бот заявок")+`<pre id="ftxt">${esc(FT||FEMPTY)}</pre>`,
 fme:()=>head(FTITLE.fme)+gf("name")+gf("birth")+gf("citizen")+gone("tax","Самозанятость или ИП",TAX)+`<div class="two">${gf("weight")}${gf("shoe")}</div>`,
 fexp:()=>head(FTITLE.fexp)+["edu","theatre","film","skills"].map(gf).join(""),
 fcon:()=>head(FTITLE.fcon)+gf("phone")+gf("agent")+gone("first","Какой телефон писать в заявке",FIRST,"mine")+`<p class="mute" style="margin-top:-12px">Второй бот впишет, только если кастинг просит именно его.</p>`+gf("mail")+gf("mail2")+gf("tg"),
 fweb:()=>head(FTITLE.fweb)+["inst","vk","kinolift","sites"].map(gf).join(""),
 fcard:()=>head(FTITLE.fcard,"Проверь, что по ссылке может открыть любой. Бот пишет первую ссылку. Вторую, например на другом диске, - если просят именно его.")+FKEYS.fcard.map(gf).join(""),
 ffile:()=>head(FTITLE.ffile,"Бот пришлёт их вместе с заявкой, если кастинг их просит.")+`<div class="list">${FILES.map(([k,t])=>`<div class="row"><span class="name"><b>${t}</b><small>${P.files[k]?"Сохранено: "+P.files[k].length:"Нет"}</small></span><button class="txt" id="del-${k}" data-del="${k}" ${P.files[k]?"":'style="visibility:hidden"'}>Убрать</button><button class="txt pad" id="add-${k}" data-add="${k}" ${BOT?"":"disabled"}>Добавить</button></div>`).join("")}</div>
  <p class="mute">${BOT?"«Добавить» откроет чат с ботом заявок. Нажми там «Старт», если он его покажет, и пришли файлы.":"Бот заявок сейчас не отвечает, файлы можно будет добавить позже."}</p>`,
 fother:()=>head(FTITLE.fother,"Всё, чему не нашлось места в других разделах. Если что-то отсюда уже есть там, здесь это лучше стереть.")+`<div class="fld"><textarea class="in" id="f-other" data-f="other" maxlength="8000" aria-label="Другое">${esc(P.form.other)}</textarea></div>`,
 text:()=>head("Как это прочитает бот")+`<pre id="txt">${esc(T||EMPTY)}</pre><p class="mute">Рекламу курсов и закрытые наборы бот не присылает никому.</p>`,
 me:()=>head(TITLE.me)+one("sex","Пол",SEX,{must:1})+`<p class="hint bad" id="needsex" style="margin-top:-12px;min-height:20px">${need&&!P.sex?"Нужно, чтобы начать":""}</p>`+
  inp("age","Возраст",P.age,{num:1,max:2})+
  `<div class="fld"><h2>Игровой возраст, лет</h2><div class="two"><input class="in" id="f-pa" data-f="pa" inputmode="numeric" autocomplete="off" aria-label="Игровой возраст от" aria-describedby="h-play" value="${P.play?.[0]??""}"><input class="in" id="f-pb" data-f="pb" inputmode="numeric" autocomplete="off" aria-label="Игровой возраст до" aria-describedby="h-play" value="${P.play?.[1]??""}"></div><p class="hint" id="h-play"></p></div>`+
  inp("older","Не присылать роли от возраста",P.older,{num:1}),
 look:()=>head(TITLE.look,"Заполни то, из-за чего могут не взять. Чем больше указано, тем строже отбор.")+
  `<div class="two">${inp("height","Рост, см",P.height,{num:1})}${inp("size","Размер одежды",P.size,{max:5})}</div>`+
  `<div class="fld"><h2>Обхваты, см</h2><div class="three">${["Грудь","Талия","Бёдра"].map((t,i)=>`<label>${t}<input class="in" id="f-g${i}" data-f="g${i}" inputmode="numeric" maxlength="3" autocomplete="off" aria-describedby="h-girth" value="${P.girth?.[i]??""}"></label>`).join("")}</div><p class="hint" id="h-girth"></p></div>`+
  one("len","Длина волос",LEN)+one("hair","Цвет волос",HAIR,{dis:P.len=="bald"})+one("eyes","Глаза",EYES)+one("body","Телосложение",BODY)+
  one("type","Типаж",TYPE,{hint:"Если указать, кастинги на другой типаж не придут."})+many("feat","Есть у меня",FEAT.filter(x=>!x[3]||x[3]==P.sex))+(P.sex=="m"?one("beard","Борода и усы",BEARD):""),
 place:()=>head(TITLE.place)+inp("city","Город",P.city,{max:40})+one("travel","Куда ездить на работу",TRAVEL,{wide:1,hint:"Бот учитывает город, только когда заполнено и то и другое."}),
 needs:()=>head(TITLE.needs)+many("needs","Не присылать, если в посте обязательно нужны",NEEDS)+inp("langs","Языки, кроме русского",P.langs,{max:100}),
 pay:()=>head(TITLE.pay)+inp("shift","За смену 12 часов, от, ₽",P.shift,{num:1})+inp("hour","За час, от, ₽",P.hour,{num:1})+
  `<div class="grp"><div class="list">${kindRow("free","Бесплатная работа")}</div><p class="mute">За опыт, фото, TFP, бартер. Нажми на название, чтобы добавить условие.</p></div><p class="mute">Если оплаты в посте нет, кастинг считается сомнительным.</p>`,
 work:()=>head(TITLE.work,"Выключи лишнее. Нажми на название, чтобы добавить условие.")+KINDS.map(([g,ks],i)=>`<section class="grp"><div class="gh"><h2>${g}</h2>${ks.length>1?`<button class="txt" id="all-${i}" data-all="${i}">${grpText(i)}</button>`:""}</div><div class="list">${ks.map(k=>kindRow(k[0],k[1])+(k[0]=="instr"?instr():"")).join("")}</div>${ks[0][0]=="other"?`<p class="mute">Если выключить, придёт только то, что включено выше.</p>`:""}</section>`).join(""),
 kind:id=>head(id=="free"?"Бесплатная работа":KN[id])+`<div class="list"><div class="row"><span class="name"><b>Присылать</b></span>${sw("s-"+id,"Присылать",isOn(id))}</div></div>
  <div class="fld"><label class="lab" for="f-cond">Условие, если подходит не всё</label><textarea class="in" id="f-cond" data-f="cond" data-kind="${id}" maxlength="150" style="min-height:96px" ${isOn(id)?"":"disabled"}>${esc(condOf(id))}</textarea><p class="hint">Например: «только если платят от 10000 ₽», «только гитара», «немного потанцевать можно, номера нет».</p></div>`,
 own:()=>head(TITLE.own,"То, чего нет в других блоках. Бот прочитает это вместе с ними. Пол и возраст ролей бот берёт только из «Кто я»: если написать здесь «присылай и детские роли», они не придут.")+`<div class="fld"><textarea class="in" id="f-own" data-f="own" maxlength="1000" aria-label="Своими словами">${esc(P.own)}</textarea><p class="mute" id="cnt">${(P.own||"").length} из 1000</p></div>
  <div class="fld"><h2>О чём часто забывают</h2><ul><li>Дела каждую неделю: «По будням до 15:00 учусь, работу в это время не присылай»</li><li>Наименьшая сумма за выход: «Меньше 1500 ₽ за выход не присылай, даже если это час работы»</li><li>Реклама, после которой нельзя сниматься у конкурентов: «До марта не присылай рекламу банков»</li><li>Аллергия или страх животных</li></ul></div>`,
 dates:()=>head(TITLE.dates)+`<div class="grp"><div class="opts" role="radiogroup" aria-label="Как выбирать дни">${opt("mode","days","По одному",mode=="days")+opt("mode","period","Период",mode=="period")}</div>
  <div class="nav"><button id="pv" data-pg="-1" aria-label="Предыдущие 5 недель">‹</button><span id="span"></span><button id="nx" data-pg="1" aria-label="Следующие 5 недель">›</button></div>
  <div class="cal" id="cal">${WD.map(w=>`<div class="wd">${w}</div>`).join("")}${Array.from({length:35},(_,i)=>`<button class="day" id="c-${i}"><b></b><small></small></button>`).join("")}</div></div>
  <div class="grp"><h2>Отмечено</h2><div id="marks"></div></div>
  <div class="grp"><div class="list"><div class="row"><span class="name"><b>Онлайн-работа в любое время</b><small id="onl">${onlText()}</small></span>${sw("online","Присылать онлайн-работу в любое время",P.online)}</div></div><p class="mute">Если включить, работа из дома или по видеосвязи придёт и тогда, когда ты не можешь. Если выключить, решает переключатель у каждой отметки.</p></div><p class="mute">Дела каждую неделю в одно время? Напиши о них в «Своими словами».</p>`,
 hours:()=>{const m=same("hours");return head("Не могу в часы",`Дни: ${runs(sel).join(", ")}`)+`<div class="fld"><div class="two"><label class="fld"><span class="lab">С</span><input class="in" id="t-a" type="time" value="${m[1]}"></label><label class="fld"><span class="lab">До</span><input class="in" id="t-b" type="time" value="${m[2]}"></label></div><p class="hint" id="h-t">Можно заполнить одно поле: только «до 15:00» или только «с 18:00».</p></div><p class="mute">Если дела до утра, отметь вечер и следующее утро отдельно.</p>`},
 sum:()=>{const m=same("pay");return head("Только от суммы",`Дни: ${runs(sel).join(", ")}`)+`<div class="fld"><label class="lab" for="t-s">Присылать, если платят от, ₽</label><input class="in" id="t-s" inputmode="numeric" autocomplete="off" value="${m[1]}"><p class="hint" id="h-t">За всю работу в этот день, без пересчёта на 12 часов.</p></div>`}};
const parent=s=>s=="hours"||s=="sum"?"dates":s=="kind-free"?"pay":s.startsWith("kind-")?"work":FTITLE[s]||s=="ftext"?"form":"home";
const go=s=>show(s);
function show(s){
  if((s=="hours"||s=="sum")&&!sel.size)s="dates";
  const ok=V[s]||(s.startsWith("kind-")&&(KN[s.slice(5)]||s=="kind-free"));if(!ok||(!P.form&&(s=="form"||parent(s)=="form")))s="home";
  scr[cur]=scrollY;const back=parent(cur)==s&&s!="home";
  if(s=="home")tour=false;if(!["dates","hours","sum"].includes(s)){sel.clear();from=null;undo=null;msg="";mode="days";page=0}
  if(s!="me")need=false;
  today=mskToday();cur=s;app.innerHTML=s.startsWith("kind-")?V.kind(s.slice(5)):V[s]();
  try{s=="home"?tg.BackButton.hide():tg.BackButton.show()}catch{}
  const nx=tour&&TOUR.includes(s)?`<button class="main" id="next">${s=="own"?"К профилю":"Дальше"}</button>`:"";
  barin.innerHTML=s=="dates"?`<p id="say" role="status"></p><div class="acts"><button class="act" id="a-busy" data-a="busy">Не могу весь день</button><button class="act" id="a-short" data-a="short">Только короткие смены</button><button class="act" id="a-hours" data-a="hours">Не могу в часы...</button><button class="act" id="a-pay" data-a="pay">Только от суммы...</button><button class="act" id="a-clear" data-a="clear">Снять отметку</button><button class="act" id="a-undo" data-a="undo">Вернуть</button></div>${nx}`
    :s=="hours"||s=="sum"?`<button class="main" id="tset">Отметить ${days(sel.size)}</button>`:s=="home"&&!P.started?`<button class="main" id="start">${P.old?"Включить этот профиль":"Начать получать кастинги"}</button>`:nx;
  $("bar").hidden=!barin.innerHTML;document.body.style.paddingBottom=$("bar").hidden?"0":$("bar").offsetHeight+"px";
  if(s=="dates")paintCal();
  for(const k in F)if($("h-"+k))hint(k,k=="age"&&need&&!P.age?"Нужно, чтобы начать":"");
  if(s=="me")play(false);if(s=="look")girth(false);if(s=="home")paintSearch();
  scrollTo(0,back||s=="home"?scr[s]||0:0);$("h").focus({preventScroll:true});
  // Found by the search: shown where it is, in colour for a moment.
  let e=aim&&$(aim);aim=null;if(e){e=e.type=="radio"||e.type=="checkbox"?e.closest(".opt,.row"):e.closest(".fld,fieldset")||e;e.scrollIntoView({block:"center"});e.classList.add("hit");setTimeout(()=>e.classList.remove("hit"),2500)}}
// Files come through the chat: what is there now, after coming back from it.
async function recount(){try{const r=await api();if(!r.ok)return;const s=await r.json();FT=s.form_text;BOT=s.bot;if(!waiting())setFiles(s.files)}catch{}}
const sure=(t,f)=>{try{tg.showConfirm(t,ok=>{if(ok)f()})}catch{f()}};

/* ---------- taps ---------- */
addEventListener("click",e=>{const t=e.target.closest("button");if(!t)return;const d=t.dataset;
  if(t.id=="retry")return load();
  if(!P)return;
  if(t.id=="next")return go(TOUR[TOUR.indexOf(cur)+1]||"home");
  if(t.id=="start"){if(!P.sex||!P.age){need=true;return go("me")}P.started=true;put("started",true);return show("home")}
  if(t.id=="tset"){const bad=x=>{$("h-t").textContent=x;$("h-t").classList.add("bad")};
    if(cur=="hours"){const a=$("t-a").value,b=$("t-b").value;if(!a&&!b)return bad("Заполни хотя бы одно поле.");if(a&&b&&a>=b)return bad("«До» должно быть позже, чем «с».");mark(["hours",a,b])}
    else{const r=num(500,1e6,"Сумма от 500 ₽")($("t-s").value);if(r.e)return bad(r.e);mark(["pay",r.v])}
    return go("dates")}
  if(d.go)return go(d.go);
  if(d.hit){const h=hits[d.hit];if(h.s=="home")q="";aim=h.id;return go(h.s)}
  if(d.add){try{tg.openTelegramLink(`https://t.me/${BOT}?start=add_${d.add}`)}catch{}return}
  if(d.del)return sure("Убрать эти файлы из анкеты?",()=>{const ids=P.files[d.del]||[];dropFiles(d.del,ids);put("files",ids,d.del);show("ffile")});
  if(d.a)return act(d.a);
  if(d.pg){page+=+d.pg;msg="";return paintCal()}
  if(d.g){sel=new Set(d.g.split(","));from=null;msg="";return paintCal()}
  if(d.d){msg="";const x=d.d;if(mode=="days")sel.has(x)?sel.delete(x):sel.add(x);
    else if(from){const[a,b]=[from,x].sort();sel=new Set();for(let y=a;y<=b;y=add(y,1))sel.add(y);from=null}
    else{sel=new Set([x]);from=x}return paintCal()}
  if(d.all){const ks=KINDS[d.all][1],on=ks.every(k=>P.off.has(k[0]));ks.forEach(k=>{setOn(k[0],on);paintKind(k[0])});t.textContent=grpText(d.all)}});
addEventListener("change",e=>{const t=e.target,k=t.name;
  if(t.id=="maybe"){P.maybe=t.checked;$("mb").textContent=P.maybe?"Присылать":"Не присылать";return put("maybe",P.maybe)}
  if(t.id=="online"){P.online=t.checked;$("onl").textContent=onlText();paintCal();return put("online",P.online)}
  if(t.id.startsWith("w-")){undo=null;const ds=$("g-"+t.id.slice(2)).dataset.g.split(",");for(const d of ds)setOnl(d,t.checked);paintCal();return [...document.querySelectorAll("#marks [data-g]")].find(b=>b.dataset.g.split(",").includes(ds[0]))?.closest(".row").nextElementSibling?.querySelector("input")?.focus({preventScroll:true})}
  if(t.id.startsWith("s-")){const id=t.id.slice(2);setOn(id,t.checked);paintKind(id);if($("f-cond"))$("f-cond").disabled=!t.checked;
    const i=KINDS.findIndex(g=>g[1].some(x=>x[0]==id));if($("all-"+i))$("all-"+i).textContent=grpText(i);return}
  if(k=="mode"){mode=t.value;sel.clear();from=null;msg="";return paintCal()}
  if(!k)return;
  if(k.startsWith("form.")){const i=k.slice(5);t.value?P.form[i]=t.value:delete P.form[i];return put("form",t.value||null,i)}
  if(t.type=="radio"){t.value?P[k]=t.value:delete P[k];if(k=="len")$("fs-hair").disabled=t.value=="bald";if(k=="sex")$("needsex").textContent=""}
  else P[k]=t.checked?[...(P[k]||[]),t.value]:P[k].filter(x=>x!=t.value);
  put(k,P[k]?.length?P[k]:null)});
addEventListener("input",e=>{if(P&&e.target.id=="find"){q=e.target.value;return paintSearch()}if(P&&e.target.dataset?.f)field(e.target,false)});
addEventListener("focusout",e=>{if(P&&e.target.dataset?.f&&e.target.isConnected)field(e.target,true)});
document.addEventListener("visibilitychange",()=>{if(!P)return;flush();if(!document.hidden&&cur=="ffile"&&!waiting())recount();if(!document.hidden&&today!=mskToday())show(cur)});
const theme=()=>{document.documentElement.dataset.theme=tg?.colorScheme=="dark"?"dark":"light";const c=getComputedStyle(document.documentElement).getPropertyValue("--bg").trim();
  try{tg.setHeaderColor(c);tg.setBackgroundColor(c);tg.setBottomBarColor(c)}catch{}};
theme();
try{tg.ready();tg.expand();tg.disableVerticalSwipes()}catch{}  // older apps lack some of these
try{tg.onEvent("themeChanged",theme);tg.BackButton.onClick(()=>show(parent(cur)))}catch{}
load();

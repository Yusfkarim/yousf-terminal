#!/usr/bin/env python3
"""Generate cursor-web.html and antigravity-web.html from one clean template."""

TEMPLATE = r'''<!doctype html>
<html lang="ku" dir="rtl">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover">
<title>__TITLE__</title>
<style>
:root{--bg:#0a0d13;--panel:#10151f;--panel2:#161d2b;--line:#212a3c;--fg:#e7ecf5;--dim:#8792a6;--accent:#8b7cff;--ok:#4ade80;--err:#f87171;--warn:#fbbf24;--mono:ui-monospace,SFMono-Regular,Menlo,Consolas,monospace}
*{box-sizing:border-box;margin:0;padding:0}
html{background:var(--bg)}
html,body{height:100%;overflow-x:hidden;max-width:100%}
body{background:var(--bg);color:var(--fg);font:15px/1.5 system-ui,-apple-system,"Segoe UI",Roboto,sans-serif;display:flex;flex-direction:column;overscroll-behavior:none}
header{display:flex;flex-wrap:wrap;gap:6px;align-items:center;padding:9px 10px;border-bottom:1px solid var(--line);background:var(--panel);max-width:100%}
#dot{width:9px;height:9px;border-radius:99px;background:#3a4356;flex:none;margin:0 2px}
#dot.on{background:var(--ok);box-shadow:0 0 7px var(--ok)}
select,button,input,textarea{font:inherit;color:var(--fg);background:var(--panel2);border:1px solid var(--line);border-radius:10px}
select{padding:8px 6px;flex:1;min-width:0;font-size:13px}
button{padding:8px 10px;cursor:pointer;font-size:13px}
header button{font-weight:600;white-space:nowrap;position:relative}
#langBtn{font-size:11px;padding:8px 8px;color:var(--dim);font-family:var(--mono)}
.badgeN{display:none;background:var(--accent);color:#fff;border-radius:99px;font-size:10px;min-width:16px;height:16px;line-height:16px;text-align:center;padding:0 4px;margin-inline-start:5px;vertical-align:1px}
.badgeN.show{display:inline-block}
#modes{display:flex;gap:6px;padding:8px 10px 9px;background:var(--panel);border-bottom:1px solid var(--line)}
#modes button{flex:1;font-size:12.5px;padding:7px 4px;color:var(--dim);background:transparent}
#modes button.sel{color:#fff;border-color:var(--accent);background:#221d3a}
main{flex:1;overflow-y:auto;padding:12px 10px 16px;display:flex;flex-direction:column;gap:9px;scroll-behavior:smooth}
.msg{border:1px solid var(--line);border-radius:14px;padding:9px 12px 10px;background:var(--panel);display:flex;flex-direction:column;gap:7px;animation:fin .16s ease}
.msg.user{background:#141a28;border-color:#28324a}
.head{display:flex;align-items:center;gap:8px;font-size:11.5px;color:var(--dim)}
.who{font-weight:700;font-size:12.5px;color:var(--accent);letter-spacing:.2px}
.msg.user .who{color:#9db4ff}
.live{color:var(--ok);font-size:10.5px;font-family:var(--mono);direction:ltr;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;max-width:45%}
.live:empty{display:none}
.when{margin-inline-start:auto;font-variant-numeric:tabular-nums}
.rw{background:none;border:1px solid transparent;color:#525d73;font-size:12px;width:22px;height:22px;border-radius:99px;display:flex;align-items:center;justify-content:center;cursor:pointer;line-height:1;transition:.15s}
.rw:hover{color:var(--ok);border-color:#1f4d3a;background:#0c1a12;box-shadow:0 0 8px #4ade8033}
.body{white-space:pre-wrap;overflow-wrap:anywhere;font-size:14.5px;line-height:1.55}
.body:empty{display:none}
.foot{font-size:11px;color:var(--dim);font-variant-numeric:tabular-nums;direction:ltr;text-align:end;display:flex;justify-content:space-between;gap:10px;flex-wrap:wrap}
.mmeta{direction:ltr;unicode-bidi:plaintext;opacity:.85}
.dots{display:inline-flex;gap:4px;padding:5px 2px}
.dots i{width:6px;height:6px;border-radius:99px;background:var(--accent);animation:bp 1s infinite ease-in-out}
.dots i:nth-child(2){animation-delay:.15s}.dots i:nth-child(3){animation-delay:.3s}
@keyframes bp{0%,80%,100%{opacity:.25;transform:scale(.8)}40%{opacity:1;transform:scale(1)}}
.term{background:#06080d;border:1px solid #1b2333;border-radius:10px;padding:8px 10px;font-family:var(--mono);font-size:11.8px;direction:ltr;text-align:left;max-height:230px;overflow:auto}
.tcmd{color:#7ee787;white-space:pre-wrap;overflow-wrap:anywhere}
.tcmd .spin{display:inline-block;width:8px;height:8px;border:2px solid #26314a;border-top-color:#7ee787;border-radius:99px;margin-left:7px;animation:rot .8s linear infinite;vertical-align:-1px}
.term.ok .tcmd::after{content:" ✓";color:var(--ok)}
.term.fail .tcmd::after{content:" ✗";color:var(--err)}
.tout{color:#a7b1c2;margin-top:6px;white-space:pre-wrap;overflow-wrap:anywhere}
.tout:empty{display:none}
.note{align-self:center;background:#121826;border:1px solid var(--line);color:var(--dim);border-radius:99px;padding:4px 13px;font-size:11.5px;text-align:center;animation:fin .16s ease;max-width:100%;overflow-wrap:anywhere}
.note b{color:var(--accent)}
#qbar{display:none;gap:6px;flex-wrap:wrap;padding:7px 10px 0;background:var(--panel);font-size:11px;color:var(--dim)}
#qbar.show{display:flex}
#qbar .q{background:#141a28;border:1px solid var(--line);border-radius:99px;padding:2px 10px;max-width:60%;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
footer{display:flex;gap:7px;padding:9px 10px;border-top:1px solid var(--line);background:var(--panel)}
#prompt{flex:1;resize:none;padding:10px 12px;min-height:44px;max-height:38vh;font-size:14.5px}
#send{background:var(--accent);border-color:var(--accent);color:#fff;font-weight:700;padding:8px 16px}
#stop{display:none;background:#33121a;border-color:#6d1d24;color:#fecaca;font-weight:700}
#drawer{position:fixed;inset:0;background:#000a;display:none;z-index:9;overflow:hidden}
#drawer.open{display:block}
#sheet{position:absolute;left:0;right:0;bottom:0;width:100%;max-width:100vw;max-height:84vh;overflow-y:auto;overflow-x:hidden;background:var(--panel);border-top:1px solid var(--line);border-radius:18px 18px 0 0;padding:14px 14px 20px}
#sheet h2{font-size:16px;margin-bottom:12px;display:flex;align-items:center}
#sheet h2 button{margin-inline-start:auto;background:none;border:none;color:var(--dim);font-size:17px}
.hint{color:var(--dim);font-size:12px;margin:-6px 0 10px}
.row{display:flex;gap:7px;margin-bottom:10px}
.row input{flex:1;padding:10px 12px}
.row button{background:var(--accent);border-color:var(--accent);color:#fff;font-weight:700}
.card{border:1px solid var(--line);border-radius:13px;padding:10px 12px;margin-bottom:8px;background:var(--panel2);max-width:100%;min-width:0}
.card .name{font-weight:700;font-size:14px;display:flex;align-items:center;gap:7px;flex-wrap:wrap}
.st{font-size:12px;color:var(--dim);margin-top:4px;overflow-wrap:anywhere;word-break:break-word}
.st.ok{color:var(--ok)}
.st.warn{color:var(--warn)}
.badge{font-size:10px;padding:1px 7px;border:1px solid var(--line);border-radius:99px;color:var(--dim);font-weight:400}
.badge.ok{color:var(--ok);border-color:#1f4d3a}
.badge.dead{color:var(--err);border-color:#6d1d24}
.card a{color:var(--accent);font-size:12px;overflow-wrap:anywhere}
.acts{display:flex;gap:6px;margin-top:9px;flex-wrap:wrap}
.acts button{padding:6px 11px;font-size:12px;border-radius:8px}
.acts button.go{color:#c7f0d4;border-color:#1f4d3a;background:#10241a}
.acts button.danger{color:#fecaca;border-color:#6d1d24;background:#33121a}
.coderow{display:flex;gap:6px;margin-top:8px;flex-wrap:wrap}
.coderow input{min-width:0;flex:1 1 140px}
.coderow input{flex:1;padding:7px 9px;font-size:12.5px}
#systext{width:100%;min-height:150px;padding:10px;font-size:13px;line-height:1.5}
@keyframes rot{to{transform:rotate(360deg)}}
@keyframes fin{from{opacity:0;transform:translateY(4px)}}
__MDCSS__
</style>
</head>
<body>
<header>
  <span id="dot"></span>
  <select id="model"></select>
  <button id="accountsBtn">Accounts<span class="badgeN" id="planBadge"></span></button>
  <button id="chatsBtn">Chats<span class="badgeN" id="chatsBadge"></span></button>
  <button id="provBtn" title="custom LLM providers">LLM<span class="badgeN" id="provBadge"></span></button>
  <button id="sysBtn" title="system prompt">⚙</button>
  <button id="langBtn">EN</button>
</header>
<div id="modes">__MODES__</div>
<main id="chat"></main>
<div id="qbar"></div>
<footer>
  <textarea id="prompt" rows="1" placeholder="__PLACEHOLDER__"></textarea>
  <button id="send">Send</button>
  <button id="stop">Stop</button>
</footer>
<div id="drawer"><div id="sheet"></div></div>
<script>
const API="__API__", LSKEY="__LSKEY__", BOT="__BOT__", DEAD=4102444800, MODELKEY="__LSKEY__-model";
function metaTxt(m,a){return "\u2699 "+(m||"")+(a?" \u00b7 "+a:"")}
function saveModelPref(){try{localStorage.setItem(MODELKEY,$("#model").value)}catch(e){}}
function restoreModelPref(){const v=localStorage.getItem(MODELKEY);if(!v)return;const sel=$("#model");for(const o of sel.options){if(o.value===v){sel.value=v;return}}}
let MODE="__MODE0__", sessionId=null, running=false, queue=[];
const $=s=>document.querySelector(s);
const esc=s=>String(s??"").replace(/[&<>"]/g,c=>({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;"}[c]));
const now=()=>new Date().toLocaleTimeString([],{hour:"2-digit",minute:"2-digit"});
__MDJS__
const I18N={
ku:{accounts:"ئەکاونتەکان",chats:"چاتەکان",send:"ناردن",stop:"وەستان",you:"تۆ",
ready:"ئامادەیە — چاتەکان خۆکار پاشەکەوت دەکرێن",saved:"چاتە پاشەکەوتکراوەکان",
newchat:"+ چاتی نوێ",open:"کردنەوە",rename:"ناو گۆڕین",del:"سڕینەوە",
nochats:"هیچ چاتێک پاشەکەوت نەکراوە — هەر ناردنێک خۆکار پاشەکەوت دەبێت",
sys:"پرۆمتی سیستەم",save:"پاشەکەوت",sysHint:"بۆ هەر runـێک لە workspace جێبەجێ دەبێت",
prov:"پرۆڤایدەرەکان",provHint:"تەنیا base URL + کلیل — دوگمەکە هەموو مۆدێلەکان ڕادەکێشێت. کلیلەکان خۆکار دەگۆڕدرێن؛ هەڵبژێرە چی ڕوودەدات کاتێک سنورێک تەواو دەبێت.",
fetch:"ڕاکێشانی مۆدێلەکان",addprov:"زیادکردنی پرۆڤایدەر",test:"تێست",remove:"سڕینەوە",
addkey:"+ کلیل",models:"مۆدێلەکان",nokeys:"هیچ کلیلێک نییە",keyok:"تەندروست",
parked:"پارککراو",dead:"مردوو بەیەکجاری",revive:"زیندووکردنەوە",resets:"تازە دەبێتەوە",
onlimitDel:"لە سنوردا: سڕینی کلیل",onlimitWait:"لە سنوردا: چاوەڕێی تازەبوونەوە",
rmprov:"سڕینەوەی پرۆڤایدەر",rewindTip:"گەڕانەوە: ئەم وەڵامە، هەموو دوای ئەم، و هەموو کارەکانیان دەسڕێتەوە",
rewindQ:"بگەڕێیتەوە بۆ نامەی ",rewindQ2:"؟\nهەموو چی دوای ئەمە لە چات و لە workspace دەسڕێنەوە.",
rewound:"گەڕایەوە",failed:"شکستی هێنا",switch:"ئەکاونتەکە سنوری تەواو بوو — بێ وەستان کارەکە بەردەوامە لەسەر ئەکاونتی دواتر",
waiting:"چاوەڕێی تازەبوونەوەی ئەکاونت…",
acctwait:"هەموو ئەکاونتەکان سنوریان تەواو بووە — کارەکە ناوەستێت، دووبارە هەوڵدەدرێتەوە دوای ",
acctwait2:" چرکە",
authIssue:"خزمەتگوزارەکە ئەم سێرڤەرە بە ئامێرێکی نەناسراو دەناسێت — لە ئیمەیڵی ئاگاداریەوە یەکجار پشتڕاستی بکە، یان ئەکاونتەکە دووبارە ببەستەوە",
keyrot:"کلیلی ",keyrot2:" سنوری لێگیرا — ",keyrotDead:"مردووە بەیەکجاری (کاتی تازەبوونەوە نەدۆزرایەوە)",
keyrotWait:"پارککراو تا تازە دەبێتەوە",keyrotDel:"سڕایەوە",keynext:" — کلیلی دواتر بەکاردێت",
keywait:"هەموو کلیلەکان پارککراون — چاوەڕێی ",keywait2:" چرکە بۆ تازەبوونەوە",
queued:"لە ڕیزدایە",connecting:"پەیوەندیکردن…",running:"جێبەجێکردن: ",streaming:"وەڵامدانەوە…",
tools:"ئامراز",acctSheet:"ئەکاونتەکان",add:"زیادکردن",label:"ناونیشان",
base:"base url — http://127.0.0.1:11434 یان https://api.host/v1",
keyph:"کلیلی API (بۆ لۆکاڵ ئێختیاریە)",fetching:"ڕادەکێشێت…",fetchFail:"شکستی هێنا: ",
modelsGot:"مۆدێل هاتن: ",nomodels:"هیچ — ڕایانبکێشە",ph:"پرسیارێک بنووسە…",
nolimit:"هیچ سنورێک تۆمار نەکراوە بۆ ئەم ئەکاونتە",limitHit:"سنوری بەکارهێنان لێگیرا ",
resetsAt:"تازە دەبێتەوە: ",retryIn:"هەوڵدانەوە لە ",quotaLeft:"ماوە",quotaUnknown:"سنور نەزانراوە",
mode_agent:"دانان (ئەیجەنت)",mode_plan:"پلان",mode_ask:"پرسیار",mode_auto:"خۆکار",mode_accept_edits:"پەسەندی دەستکاری"},
en:{accounts:"Accounts",chats:"Chats",send:"Send",stop:"Stop",you:"you",
ready:"ready — chats are saved automatically",saved:"Saved chats",newchat:"+ New chat",
open:"Open",rename:"Rename",del:"Delete",nochats:"No saved chats yet — every send is saved automatically",
sys:"System prompt",save:"Save",sysHint:"Applied to every run in the workspace",
prov:"LLM providers",provHint:"Base URL + keys only — the button pulls every model. Keys rotate on their own; pick what happens when a key hits its limit.",
fetch:"Fetch models",addprov:"Add provider",test:"Test",remove:"Remove",addkey:"+ key",
models:"models",nokeys:"no keys yet",keyok:"ok",parked:"parked",dead:"dead forever",revive:"Revive",
resets:"resets",onlimitDel:"on limit: delete key",onlimitWait:"on limit: wait for reset",
rmprov:"Remove",rewindTip:"rewind: deletes this reply, everything after it, and all the work they did",
rewindQ:"Rewind to message ",rewindQ2:"?\nEverything after it goes from the chat AND the workspace.",
rewound:"rewound",failed:"failed",switch:"usage limit — continuing on the next account without stopping",
waiting:"waiting for an account reset…",
acctwait:"every account is out of usage — the job keeps waiting and retries in ",
acctwait2:"s",
authIssue:"The vendor sees this server as an unrecognized device - approve it once from the security email, or sign the account in again",
keyrot:"key ",keyrot2:" hit its limit — ",keyrotDead:"dead for good (no reset time found)",
keyrotWait:"parked until reset",keyrotDel:"deleted",keynext:" — using next key",
keywait:"all keys parked — waiting ",keywait2:"s for a reset",queued:"queued",
connecting:"connecting…",running:"running: ",streaming:"streaming…",tools:"tools",
acctSheet:"accounts",add:"Add",label:"label",base:"base url — http://127.0.0.1:11434 or https://api.host/v1",
keyph:"api key (optional for local)",fetching:"fetching…",fetchFail:"failed: ",
modelsGot:"models fetched: ",nomodels:"none — fetch them",ph:"Ask anything…",
nolimit:"no usage limit recorded yet for this account",limitHit:"usage limit hit ",
resetsAt:"resets: ",retryIn:"auto-retry in ",quotaLeft:"left",quotaUnknown:"limit unknown",
mode_agent:"build (agent)",mode_plan:"plan",mode_ask:"ask",mode_auto:"auto",mode_accept_edits:"accept-edits"}};
let LANG=localStorage.getItem("ui-lang")||"ku";
const T=k=>(I18N[LANG]&&I18N[LANG][k])||I18N.en[k]||k;
function applyLang(){
  document.documentElement.dir=LANG==="ku"?"rtl":"ltr";document.documentElement.lang=LANG;
  $("#accountsBtn").firstChild.textContent=T("accounts");
  $("#chatsBtn").firstChild.textContent=T("chats");
  $("#send").textContent=T("send");$("#stop").textContent=T("stop");
  $("#prompt").placeholder=T("ph");$("#langBtn").textContent=LANG==="ku"?"EN":"KU";
  document.querySelectorAll("#modes button").forEach(b=>{b.textContent=T("mode_"+b.dataset.mode.replace("-","_"))});
}
async function api(p,o){const r=await fetch(API+p,o);if(!r.ok){let t="";try{t=(await r.json()).error||""}catch(e){}throw new Error(t||("HTTP "+r.status))}return r.json()}
function note(html){const d=document.createElement("div");d.className="note";d.innerHTML=html;$("#chat").appendChild(d);d.scrollIntoView({block:"end"});return d}
function shellish(n){return /shell|command|bash|terminal/i.test(n||"")}
function setLive(box,txt){const l=box.querySelector(".live");if(l)l.textContent=txt||""}
function killDots(box){const d=box.querySelector(".dots");if(d)d.remove()}
function addMsg(role,text,turnNo,ts,model,acct){
  const d=document.createElement("div");d.className="msg "+(role==="user"?"user":"bot");
  const h=document.createElement("div");h.className="head";
  h.innerHTML='<span class="who">'+(role==="user"?T("you"):BOT)+'</span><span class="live"></span><span class="when">'+(ts||now())+"</span>";
  if(role==="user"&&turnNo){const b=document.createElement("button");b.className="rw";b.title=T("rewindTip");b.textContent="↩";b.onclick=()=>rewind(turnNo);h.appendChild(b);}
  d.appendChild(h);
  const body=document.createElement("div");body.className="body";body.dir="auto";
  body.innerHTML=text?'<div class="md">'+md(text)+'</div>':"";d.appendChild(body);
  const f=document.createElement("div");f.className="foot";
  if(role!=="user"){const m=document.createElement("span");m.className="mmeta";f.appendChild(m);
    const pf=document.createElement("span");pf.className="perf";f.appendChild(pf);
    if(model||acct)m.textContent=metaTxt(model,acct);}
  d.appendChild(f);
  $("#chat").appendChild(d);d.scrollIntoView({block:"end"});return d;
}
function showTool(p,box){
  let t=null;
  if(p.phase==="start"){
    t=document.createElement("div");t.className="term run";t.dataset.tid=p.id||"";
    const c=document.createElement("div");c.className="tcmd";
    c.textContent=(shellish(p.name)?"$ ":"⚙ "+(p.name||"tool")+": ")+(shellish(p.name)?(p.cmd||p.name):((p.cmd)||""));
    const sp=document.createElement("span");sp.className="spin";c.appendChild(sp);
    t.appendChild(c);t.appendChild(document.createElement("pre")).className="tout";
    box.appendChild(t);setLive(box,T("running")+(p.cmd||p.name||"").slice(0,44));
  }else{
    t=p.id?box.querySelector('.term[data-tid="'+CSS.escape(p.id)+'"]'):null;
    if(!t)t=box.querySelector(".term.run");
    if(!t)return;
    t.classList.remove("run");t.classList.add(p.ok===false?"fail":"ok");
    const sp=t.querySelector(".spin");if(sp)sp.remove();
    if(p.out){const pre=t.querySelector(".tout");pre.textContent=(pre.textContent?pre.textContent+"\n":"")+p.out;}
    setLive(box,T("streaming"));
  }
  box.scrollIntoView({block:"end"});
}
async function loadModels(){try{const d=await api("models");$("#model").innerHTML=d.models.map(m=>'<option value="'+esc(m)+'">'+esc(m)+"</option>").join("");restoreModelPref()}catch(e){}}
async function loadAccounts(){try{const d=await api("accounts");const n=d.accounts.filter(a=>a.signed_in).length;$("#dot").classList.toggle("on",n>0);const b=$("#planBadge");b.textContent=n?String(n):"";b.classList.toggle("show",n>0);return d.accounts}catch(e){return[]}}
async function loadChatsBadge(){try{const d=await api("sessions");const b=$("#chatsBadge");b.textContent=d.sessions.length?String(d.sessions.length):"";b.classList.toggle("show",d.sessions.length>0)}catch(e){}}
let provList=[];
async function loadProviders(){try{provList=(await api("providers")).providers||[]}catch(e){provList=[]}
 const sel=$("#model");sel.querySelectorAll("optgroup.prov").forEach(x=>x.remove());
 if(provList.length){const g=document.createElement("optgroup");g.className="prov";g.label="custom / local LLM";
  provList.forEach(p=>(p.models||[]).forEach(m=>{const o=document.createElement("option");o.value="prov:"+p.id+"|"+m;o.textContent=p.label+" · "+m;g.appendChild(o)}));
  if(g.children.length)sel.appendChild(g)}
 const b=$("#provBadge");b.textContent=provList.length?String(provList.length):"";b.classList.toggle("show",provList.length>0);restoreModelPref()}
function openSheet(html){$("#sheet").innerHTML='<h2>'+html.t+'</h2>'+html.b;$("#drawer").classList.add("open")}
$("#drawer").addEventListener("click",e=>{if(e.target.id==="drawer")$("#drawer").classList.remove("open")});
$("#sheet").addEventListener("click",async e=>{if(e.target.id==="rfBtn"){e.target.disabled=true;try{await api("accounts?refresh=1")}catch(err){}accountsSheet()}});
$("#model").addEventListener("change",saveModelPref);
$("#modes").querySelectorAll("button").forEach(b=>b.onclick=()=>{$("#modes").querySelectorAll("button").forEach(x=>x.classList.remove("sel"));b.classList.add("sel");MODE=b.dataset.mode});
/* ---- sessions ---- */
function saveCurrent(){try{if(sessionId)localStorage.setItem(LSKEY,sessionId)}catch(e){}}
function clearCurrent(){try{localStorage.removeItem(LSKEY)}catch(e){}}
function replay(turns){$("#chat").innerHTML="";let u=0;(turns||[]).forEach(t=>{if(t.role==="user")u++;addMsg(t.role,t.text,t.role==="user"?u:0,t.ts?new Date(t.ts*1000).toLocaleTimeString([],{hour:"2-digit",minute:"2-digit"}):"",t.role==="user"?undefined:t.model,t.role==="user"?undefined:t.account)});if(!(turns||[]).length)note("<b>"+BOT+"</b> "+T("ready"))}
async function openSession(id){const s=await api("session?id="+encodeURIComponent(id));sessionId=s.id;replay(s.turns);saveCurrent();$("#drawer").classList.remove("open")}
async function newChat(){sessionId=null;clearCurrent();replay([]);$("#drawer").classList.remove("open")}
async function rewind(turnNo){
  if(!sessionId||running)return;
  if(!confirm(T("rewindQ")+turnNo+T("rewindQ2")))return;
  try{
    const d=await api("rewind",{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify({session:sessionId,turn:turnNo})});
    sessionId=d.session.id;replay(d.session.turns);
    note("<b>↩ "+T("rewound")+"</b> — "+esc(d.detail));
    saveCurrent();loadChatsBadge();
  }catch(e){note("<b>"+T("failed")+":</b> "+esc(e.message))}
}
async function chatsSheet(){
  const d=await api("sessions");
  openSheet({t:T("saved")+' <button id="x">✕</button>',b:'<div class="row"><button id="newChatBtn" class="go" style="flex:1">'+T("newchat")+'</button></div><div id="sessList">'+
    (d.sessions.map(s=>'<div class="card"><div class="name"><span>'+esc(s.title)+'</span><span class="badge">'+s.turns+" msg</span></div>"+
      '<div class="st">'+new Date(s.updated*1000).toLocaleString()+(s.account?" · "+esc(s.account):"")+"</div>"+
      '<div class="acts"><button class="go" data-open="'+esc(s.id)+'">'+T("open")+'</button><button data-ren="'+esc(s.id)+'">'+T("rename")+'</button><button class="danger" data-del="'+esc(s.id)+'">'+T("del")+"</button></div></div>").join("")||'<div class="st">'+T("nochats")+"</div>")+"</div>"});
  $("#x").onclick=()=>$("#drawer").classList.remove("open");
  $("#newChatBtn").onclick=newChat;
  $("#sessList").querySelectorAll("[data-open]").forEach(b=>b.onclick=()=>openSession(b.dataset.open));
  $("#sessList").querySelectorAll("[data-ren]").forEach(b=>b.onclick=async()=>{const t=prompt("New title:");if(t===null)return;await api("sessions/rename",{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify({id:b.dataset.ren,title:t})});chatsSheet()});
  $("#sessList").querySelectorAll("[data-del]").forEach(b=>b.onclick=async()=>{if(!confirm(T("del")+"?"))return;await api("sessions/forget",{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify({id:b.dataset.del})});if(b.dataset.del===sessionId)newChat();else chatsSheet();loadChatsBadge()});
}
/* ---- accounts ---- */
function fmtLimit(l){if(!l)return T("nolimit");const when=l.at?new Date(l.at*1000).toLocaleString():"";let s="⛔ "+T("limitHit")+when;if(l.reset)s+=" · "+T("resetsAt")+esc(l.reset);if(l.parked&&l.until)s+=" · "+T("retryIn")+Math.max(0,Math.round(l.until-Date.now()/1000))+"s";if(l.msg)s+=" · "+esc(l.msg.slice(0,140));return s}
function acctCard(a){return '<div class="card" data-slug="'+esc(a.slug)+'"><div class="name">'+esc(a.label)+' <span class="badge'+(a.signed_in?" ok":"")+'">'+(a.signed_in?"signed in":"not signed in")+"</span></div>"+(a.email?'<div class="st">'+esc(a.email)+"</div>":"")+'<div class="st'+(a.limit?" warn":"")+'" id="lim-'+esc(a.slug)+'">'+fmtLimit(a.limit)+'</div><div class="st" id="st-'+esc(a.slug)+'">'+(a.signed_in?"in the pool — used automatically; on limit, the next account takes over":"loading…")+"</div>"+(a.signed_in?"":__NOTSIGNED__)+'<div class="acts"><button class="danger" data-rm="'+esc(a.slug)+'">'+T("remove")+"</button>"+(a.signed_in?"":'<button data-retry="'+esc(a.slug)+'">new link</button>')+"</div></div>"}
async function accountsSheet(){const list=await loadAccounts();openSheet({t:T("acctSheet")+' __TITLE__ <button id=rfBtn title="refresh">⟳</button> <button id=x>✕</button>',b:'<div class="row"><input id="newLabel" placeholder="'+T("label")+'"><button id="addBtn">'+T("add")+'</button></div><div id="acctList">'+(list.map(a=>acctCard(a)).join("")||'<div class="st">No accounts yet.</div>')+"</div>"});
 $("#x").onclick=()=>$("#drawer").classList.remove("open");
 $("#addBtn").onclick=async()=>{const label=$("#newLabel").value.trim();const d=await api("accounts/login",{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify({label})});await accountsSheet();const card=document.querySelector('[data-slug="'+d.slug+'"]');if(card)card.scrollIntoView({block:"center"})};
 $("#acctList").querySelectorAll("[data-rm]").forEach(b=>b.onclick=async()=>{if(!confirm(T("remove")+" "+b.dataset.rm+"?"))return;await api("accounts/remove",{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify({slug:b.dataset.rm})});accountsSheet()});
 $("#acctList").querySelectorAll("[data-retry]").forEach(b=>b.onclick=async()=>{await api("accounts/login",{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify({slug:b.dataset.retry,label:b.dataset.retry})});accountsSheet()});
 __CODEWIRE__}
async function pollStates(){for(const el of [...document.querySelectorAll('[id^="st-"]')]){const slug=el.id.slice(3);try{const st=await api("accounts/login?slug="+encodeURIComponent(slug));const card=el.closest(".card");const lw=card&&card.querySelector("[id^=lim-]");if(lw){lw.textContent=fmtLimit(st.limit);if(st.limit)lw.className="st warn"}
 if(st.state==="ready"){el.className="st ok";el.textContent="signed in — in the pool; on limit, the next account takes over";if(card){const bd=card.querySelector(".badge");if(bd){bd.classList.add("ok");bd.textContent="signed in"}card.querySelectorAll("[data-retry],.coderow,a").forEach(x=>x.remove())}loadAccounts()}
 else{el.textContent=st.detail;if(st.url&&!el.parentElement.querySelector("a")){const a=document.createElement("a");a.href=st.url;a.target="_blank";a.textContent="__LINKLABEL__";el.appendChild(document.createElement("br"));el.appendChild(a)}}}catch(e){}}}
/* ---- system prompt ---- */
async function sysSheet(){let t="";try{t=(await api("system-prompt")).text||""}catch(e){}
 openSheet({t:T("sys")+' <button id="x">✕</button>',b:'<div class="hint">'+T("sysHint")+' (__HOWAPPLIED__).</div><textarea id="systext">'+esc(t)+'</textarea><div class="row" style="margin-top:10px"><button id="sysSave" class="go" style="flex:1">'+T("save")+"</button></div>"});
 $("#x").onclick=()=>$("#drawer").classList.remove("open");
 $("#sysSave").onclick=async()=>{await api("system-prompt",{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify({text:$("#systext").value})});note("<b>⚙</b> "+T("save")+" ✓");$("#drawer").classList.remove("open")};}
/* ---- providers ---- */
function keyRow(p,k){const nows=Date.now()/1000;const dead=k.until>=DEAD;const parked=!dead&&k.until>nows;
 const q=k.quota||{};const quota=(q.remaining!=null?q.remaining+" "+T("quotaLeft")+(q.limit!=null?" / "+q.limit:""):(q.detail&&q.detail.indexOf("no quota")<0?q.detail:T("quotaUnknown")));
 return '<div class="st" style="display:flex;align-items:center;gap:6px;margin-top:5px"><span class="badge'+(dead?" dead":(parked?"":" ok"))+'" style="flex:none">'+(dead?T("dead"):(parked?T("parked"):T("keyok")))+'</span><span style="flex:1;font-family:var(--mono);font-size:11.5px;direction:ltr;text-align:start">'+esc(k.masked)+(parked?" · "+T("resets")+" "+new Date(k.until*1000).toLocaleTimeString():"")+(dead?"":" · "+esc(quota))+"</span>"+
  '<button data-kt="'+esc(p.id)+'" data-kid="'+esc(k.id)+'" class="go" style="padding:3px 9px;font-size:11px">'+T("test")+"</button>"+
  (dead?'<button data-kv="'+esc(p.id)+'" data-kid="'+esc(k.id)+'" style="padding:3px 9px;font-size:11px">'+T("revive")+"</button>":"")+
  '<button data-kr="'+esc(p.id)+'" data-kid="'+esc(k.id)+'" class="danger" style="padding:3px 8px;font-size:11px">✕</button></div>'+
  (k.msg?'<div class="st warn" style="margin-top:2px">'+esc(k.msg)+"</div>":"")}
async function provSheet(){const d=await api("providers");let fetched=[];
 openSheet({t:T("prov")+' <button id="x">✕</button>',b:
  '<div class="hint">'+T("provHint")+'</div><div id="provList">'+
  (d.providers.map(p=>'<div class="card"><div class="name">'+esc(p.label)+' <span class="badge">'+esc(p.wire)+'</span><span class="badge">'+esc(p.strategy)+"</span></div>"+
   '<div class="st" style="direction:ltr;text-align:start">'+esc(p.base)+"</div>"+
   '<div class="st" style="margin:4px 0">'+T("models")+": "+((p.models||[]).length?esc((p.models||[]).slice(0,4).join(", "))+((p.models||[]).length>4?" +"+((p.models||[]).length-4):""):T("nomodels"))+"</div>"+
   ((p.keys||[]).map(k=>keyRow(p,k)).join("")||'<div class="st warn">'+T("nokeys")+"</div>")+
   '<div class="coderow"><input kp="'+esc(p.id)+'" placeholder="'+T("keyph")+'"><button data-ka="'+esc(p.id)+'" class="go">'+T("addkey")+'</button></div>'+
   '<div class="acts"><button class="go" data-fm="'+esc(p.id)+'">'+T("fetch")+'</button><button data-st="'+esc(p.id)+'">'+(p.strategy==="wait"?T("onlimitDel"):T("onlimitWait"))+'</button><button data-pt="'+esc(p.id)+'">'+T("test")+'</button><button class="danger" data-del="'+esc(p.id)+'">'+T("rmprov")+"</button></div></div>").join("")||'<div class="st">No custom providers yet.</div>')+
  '</div><div class="row" style="margin-top:10px"><input id="pLabel" placeholder="'+T("label")+'"><select id="pWire" style="flex:0 0 92px"><option value="openai">openai</option><option value="ollama">ollama</option></select><select id="pStrategy" style="flex:0 0 128px"><option value="wait">'+T("onlimitWait")+'</option><option value="delete">'+T("onlimitDel")+"</option></select></div>"+
  '<div class="row"><input id="pBase" placeholder="'+T("base")+'"></div>'+
  '<div class="row"><input id="pKey" type="password" placeholder="'+T("keyph")+'"><button id="pFetch" class="go">'+T("fetch")+'</button></div>'+
  '<div class="st" id="pFetchRes" style="margin-bottom:8px"></div>'+
  '<div class="row"><button id="pAdd" style="flex:1">'+T("addprov")+"</button></div>"});
 const post=(a,b)=>api(a,{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify(b)});
 $("#x").onclick=()=>$("#drawer").classList.remove("open");
 $("#pFetch").onclick=async()=>{const el=$("#pFetchRes");el.textContent=T("fetching");try{const r=await post("providers/models",{base:$("#pBase").value.trim(),wire:$("#pWire").value,key:$("#pKey").value});fetched=r.models;el.className="st ok";el.textContent=T("modelsGot")+r.models.length+" — "+r.models.slice(0,6).join(", ")+(r.models.length>6?" …":"")}catch(e){el.className="st warn";el.textContent=T("fetchFail")+e.message}};
 $("#pAdd").onclick=async()=>{await post("providers",{label:$("#pLabel").value.trim(),base:$("#pBase").value.trim(),wire:$("#pWire").value,strategy:$("#pStrategy").value,keys:$("#pKey").value?[$("#pKey").value]:[],models:fetched});loadModels();loadProviders();provSheet()};
 $("#provList").querySelectorAll("[data-fm]").forEach(b=>b.onclick=async()=>{try{const r=await post("providers/models",{id:b.dataset.fm});note("<b>"+T("models")+":</b> "+r.models.length);loadModels();loadProviders();provSheet()}catch(e){note("<b>"+T("fetchFail")+"</b>"+esc(e.message))}});
 $("#provList").querySelectorAll("[data-st]").forEach(b=>b.onclick=async()=>{const cur=(provList.find(x=>x.id===b.dataset.st)||{}).strategy;await post("providers/strategy",{id:b.dataset.st,strategy:cur==="wait"?"delete":"wait"});provSheet()});
 $("#provList").querySelectorAll("[data-pt]").forEach(b=>b.onclick=async()=>{const r=await post("providers/test",{id:b.dataset.pt});note(r.ok?"<b>"+T("keyok")+":</b> "+esc(r.detail):"<b>"+T("failed")+":</b> "+esc(r.detail));provSheet()});
 $("#provList").querySelectorAll("[data-del]").forEach(b=>b.onclick=async()=>{if(!confirm(T("rmprov")+"?"))return;await post("providers/remove",{id:b.dataset.del});loadModels();loadProviders();provSheet()});
 $("#provList").querySelectorAll("[data-ka]").forEach(b=>b.onclick=async()=>{const inp=document.querySelector('input[kp="'+b.dataset.ka+'"]');if(!inp||!inp.value.trim())return;await post("providers/keys",{id:b.dataset.ka,key:inp.value});provSheet()});
 $("#provList").querySelectorAll("[data-kr]").forEach(b=>b.onclick=async()=>{if(!confirm(T("remove")+"?"))return;await post("providers/keys/remove",{id:b.dataset.kr,kid:b.dataset.kid});provSheet()});
 $("#provList").querySelectorAll("[data-kt]").forEach(b=>b.onclick=async()=>{const r=await post("providers/keys/test",{id:b.dataset.kt,kid:b.dataset.kid});note(r.ok?"<b>"+T("keyok")+":</b> "+esc(r.detail):"<b>"+T("failed")+":</b> "+esc(r.detail));provSheet()});
 $("#provList").querySelectorAll("[data-kv]").forEach(b=>b.onclick=async()=>{await post("providers/keys/revive",{id:b.dataset.kv,kid:b.dataset.kid});provSheet()});}
/* ---- queue ---- */
function renderQueue(){const q=$("#qbar");if(!queue.length){q.classList.remove("show");q.innerHTML="";return}
 q.classList.add("show");q.innerHTML=queue.map((x,i)=>'<span class="q">'+(i+1)+". "+esc(x.slice(0,60))+"</span>").join("")}
/* ---- run ---- */
async function run(forced){const prompt=(forced!==undefined?forced:$("#prompt").value).trim();
 if(!prompt)return;
 if(running){queue.push(prompt);renderQueue();note("<b>"+T("queued")+":</b> "+esc(prompt.slice(0,60)));return;}
 $("#prompt").value="";running=true;$("#send").style.display="none";$("#stop").style.display="";
 addMsg("user",prompt);
 const box=addMsg("bot","");const body=box.querySelector(".body");const foot=box.querySelector(".foot");
 const mmeta=box.querySelector(".mmeta"),perf=box.querySelector(".perf");
 body.innerHTML='<span class="dots"><i></i><i></i><i></i></span>';setLive(box,T("connecting"));
 const rawT={v:""};const paint=()=>{body.innerHTML=rawT.v?'<div class="md">'+md(rawT.v)+'</div>':""};
 const t0=Date.now();let tools=0;
 let ctl;try{ctl=new AbortController();
  const r=await fetch(API+"run",{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify((()=>{const mv=$("#model").value;const isProv=mv.startsWith("prov:");const rest=mv.slice(5);const pid=rest.split("|")[0];const pmod=rest.split("|")[1]||"";return {prompt,model:isProv?(pmod||mv):mv,mode:MODE,session_id:sessionId||undefined,provider:isProv?pid:undefined}})()),signal:ctl.signal});
  if(!r.ok){let t="";try{t=(await r.json()).error||""}catch(e){}throw new Error(t||("HTTP "+r.status))}
  const rd=r.body.getReader();const dec=new TextDecoder();let buf="";
  while(true){const{done:dn,value:vl}=await rd.read();if(dn)break;buf+=dec.decode(vl,{stream:true});
   let i;while((i=buf.indexOf("\n\n"))>=0){const raw=buf.slice(0,i);buf=buf.slice(i+2);
    const ev=/^event: (\w+)/m.exec(raw);const dt=/^data: (.*)$/m.exec(raw);if(!ev||!dt)continue;const name=ev[1];let payload={};try{payload=JSON.parse(dt[1])}catch(e){}
    if(name==="event"){const t=payload.delta||payload.text||(typeof payload.content==="string"?payload.content:"")||((payload.message&&payload.message.content)||[]).map(b=>b.text||"").join("");if(t){killDots(box);setLive(box,T("streaming"));rawT.v+=t;if(!box._p)box._p=requestAnimationFrame(()=>{box._p=0;paint();box.scrollIntoView({block:"end"})})}}
    else if(name==="tool"){tools++;killDots(box);showTool(payload,box)}
    else if(name==="switch"){if(payload.reset){rawT.v="";body.innerHTML='<span class="dots"><i></i><i></i><i></i></span>';setLive(box,T("connecting"))}
     note("↻ "+T("switch")+" — "+esc(payload.from||"")+" → "+esc(payload.to||""))}
    else if(name==="wait"){rawT.v="";body.innerHTML='<span class="dots"><i></i><i></i><i></i></span>';setLive(box,T("waiting"));
     note("⏳ "+T("acctwait")+payload.secs+T("acctwait2")+(payload.round?" ("+payload.round+"/"+(payload.max||4)+")":""))}
    else if(name==="keyrotate"){note("🔑 "+T("keyrot")+esc(payload.key)+T("keyrot2")+(payload.strategy==="delete"?T("keyrotDel"):(payload.strategy==="dead"?T("keyrotDead"):T("keyrotWait")))+T("keynext"))}
    else if(name==="keywait"){note("⏳ "+T("keywait")+payload.secs+T("keywait2"))}
    else if(name==="error"){box.style.borderColor="#6d1d24";killDots(box);setLive(box,"");rawT.v+=(rawT.v?"\n":"")+(payload.auth?T("authIssue")+"\n":"")+(payload.text||payload.message||payload.error||"error");paint()}
    else if(name==="done"){killDots(box);setLive(box,"");if(payload.model||payload.account)mmeta.textContent=metaTxt(payload.model,payload.account);perf.textContent="exit "+payload.code+" · "+((Date.now()-t0)/1000).toFixed(1)+"s"+(tools?" · "+tools+" "+T("tools"):"");if(payload.session){sessionId=payload.session;saveCurrent()}loadChatsBadge()}
    box.scrollIntoView({block:"end"})}}
 }catch(e){if(e.name!=="AbortError"){box.style.borderColor="#6d1d24";killDots(box);setLive(box,"");rawT.v+=(rawT.v?"\n":"")+e.message;paint();perf.textContent=T("failed")+" · "+((Date.now()-t0)/1000).toFixed(1)+"s"}}
 finally{running=false;$("#send").style.display="";$("#stop").style.display="none";loadAccounts();
  if(queue.length){const nx=queue.shift();renderQueue();run(nx)}}}
$("#send").onclick=()=>run();
$("#prompt").addEventListener("keydown",e=>{if(e.key==="Enter"&&!e.shiftKey){e.preventDefault();run()}});
$("#stop").onclick=async()=>{try{await api("stop",{method:"POST"})}catch(e){}};
$("#accountsBtn").onclick=accountsSheet;
$("#chatsBtn").onclick=chatsSheet;
$("#sysBtn").onclick=sysSheet;
$("#provBtn").onclick=provSheet;
$("#langBtn").onclick=()=>{LANG=LANG==="ku"?"en":"ku";localStorage.setItem("ui-lang",LANG);applyLang()};
loadModels();loadAccounts();loadChatsBadge();loadProviders();applyLang();
setInterval(()=>{if($("#drawer").classList.contains("open"))pollStates()},2500);
(async()=>{try{const id=localStorage.getItem(LSKEY);if(id){await openSession(id)}else replay([])}catch(e){replay([])}})();
</script>
</body>
</html>
'''

MODES_CURSOR = '<button data-mode="agent" class="sel">build (agent)</button><button data-mode="plan">plan</button><button data-mode="ask">ask</button>'
MODES_AGY = '<button data-mode="auto" class="sel">auto</button><button data-mode="accept-edits">accept-edits</button><button data-mode="plan">plan</button>'

NOTSIGNED_CURSOR = '""'
NOTSIGNED_AGY = ('\'<div class="coderow"><input code-for="\'+esc(a.slug)+\'" placeholder="paste authorization code">'
                 '<button data-code="\'+esc(a.slug)+\'" class="go">Submit code</button></div>\'')

CODEWIRE_AGY = ('$("#acctList").querySelectorAll("[data-code]").forEach(b=>b.onclick=async()=>{'
                'const inp=document.querySelector(\'input[code-for="\'+b.dataset.code+\'"]\');if(!inp||!inp.value.trim())return;'
                'const d=await api("accounts/code",{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify({slug:b.dataset.code,code:inp.value})});'
                'note(d.ok?"<b>agy</b> "+esc(d.detail):"<b>agy</b> "+esc(d.detail));if(d.ok)accountsSheet()});')




MDCSS = open("webmd.css").read()
MDJS = open("webmd.js").read()
TEMPLATE = TEMPLATE.replace("__MDCSS__", MDCSS).replace("__MDJS__", MDJS)

out_cursor = (TEMPLATE
    .replace("__TITLE__", "Cursor Web")
    .replace("__MODES__", MODES_CURSOR)
    .replace("__MODE0__", "agent")
    .replace("__PLACEHOLDER__", "Ask Cursor to build something…")
    .replace("__API__", "/tool-cursor/api/")
    .replace("__LSKEY__", "cursor-web-current-session")
    .replace("__BOT__", "cursor")
    .replace("__NOTSIGNED__", NOTSIGNED_CURSOR)
    .replace("__CODEWIRE__", "")
    .replace("__LINKLABEL__", "open sign-in link")
    .replace("__HOWAPPLIED__", "saved as a .cursor/rules file in the workspace"))

out_agy = (TEMPLATE
    .replace("__TITLE__", "Antigravity CLI")
    .replace("__MODES__", MODES_AGY)
    .replace("__MODE0__", "auto")
    .replace("__PLACEHOLDER__", "Ask Antigravity to build something…")
    .replace("__API__", "/tool-antigravity/api/")
    .replace("__LSKEY__", "agy-web-current-session")
    .replace("__BOT__", "agy")
    .replace("__NOTSIGNED__", NOTSIGNED_AGY)
    .replace("__CODEWIRE__", CODEWIRE_AGY)
    .replace("__LINKLABEL__", "open Google sign-in link")
    .replace("__HOWAPPLIED__", "saved as a managed block in AGENTS.md in the workspace"))

open("cursor-web.html", "w").write(out_cursor)
open("antigravity-web.html", "w").write(out_agy)
print("generated", len(out_cursor), len(out_agy))

/* shared markdown renderer — pure string -> html (input must be esc()'d first) */
function md(text){
  const F=[];
  let s=esc(text||"");
  s=s.replace(/```([\w-]*)[ \t]*\n?([\s\S]*?)(?:```|$)/g,(m,lang,code)=>{F.push({lang:lang||"",code:code.replace(/\n$/,"")});return "\u0000F"+(F.length-1)+"\u0000";});
  const inline=t=>t
    .replace(/`([^`\n]+)`/g,"<code>$1</code>")
    .replace(/\*\*([^*\n]+)\*\*/g,"<b>$1</b>")
    .replace(/(^|[\s(])\*([^*\n]+)\*(?=[\s).,;!؟،:]|$)/g,"$1<i>$2</i>")
    .replace(/\[([^\]\n]+)\]\((https?:\/\/[^\s)]+)\)/g,'<a href="$2" target="_blank" rel="noopener">$1</a>');
  const out=[];let para=[],list=null,quote=[];
  const flushP=()=>{if(para.length){out.push('<p dir="auto">'+para.join("<br>")+"</p>");para=[];}};
  const flushL=()=>{if(list){out.push("<"+list.t+">"+list.items.map(i=>'<li dir="auto">'+i+"</li>").join("")+"</"+list.t+">");list=null;}};
  const flushQ=()=>{if(quote.length){out.push('<blockquote dir="auto">'+quote.join("<br>")+"</blockquote>");quote=[];}};
  const flushAll=()=>{flushP();flushL();flushQ();};
  for(const line of s.split("\n")){
    let m;
    if((m=/^\u0000F(\d+)\u0000$/.exec(line.trim()))){flushAll();out.push("\u0000F"+m[1]+"\u0000");continue;}
    if(!line.trim()){flushAll();continue;}
    if(/^(-{3,}|\*{3,}|_{3,})$/.test(line.trim())){flushAll();out.push("<hr>");continue;}
    if((m=/^(#{1,6})\s+(.*)$/.exec(line))){flushAll();const l=Math.min(m[1].length,4);out.push("<h"+l+' dir="auto">'+inline(m[2])+"</h"+l+">");continue;}
    if((m=/^&gt;\s?(.*)$/.exec(line))){flushP();flushL();quote.push(inline(m[1]));continue;}
    if((m=/^\s*[-*•]\s+(.*)$/.exec(line))){flushP();flushQ();if(!list||list.t!=="ul"){flushL();list={t:"ul",items:[]};}list.items.push(inline(m[1]));continue;}
    if((m=/^\s*\d+[.)]\s+(.*)$/.exec(line))){flushP();flushQ();if(!list||list.t!=="ol"){flushL();list={t:"ol",items:[]};}list.items.push(inline(m[1]));continue;}
    flushL();flushQ();para.push(inline(line));
  }
  flushAll();
  return out.join("").replace(/\u0000F(\d+)\u0000/g,(m,i)=>{const f=F[+i];
    return '<div class="cb"><div class="cbh"><span>'+esc(f.lang||"shell")+'</span></div><pre dir="ltr"><code>'+f.code+"</code></pre></div>";});
}

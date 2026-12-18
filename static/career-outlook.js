(() => {
if (customElements.get('vc-outlook')) return
customElements.define('vc-outlook', class extends HTMLElement {
 connectedCallback() {
 if (this.shadowRoot) return
 const {profiles,saved,checked}=JSON.parse(this.dataset.forecast)
 const P=k=>profiles[k],keys=Object.keys(profiles),esc=s=>String(s).replaceAll('&','&amp;').replaceAll('<','&lt;').replaceAll('>','&gt;').replaceAll('"','&quot;')
 let who=keys[0],stat=P(who).pitch?'K':'HR',period='total',selected=4
 const shadow=this.attachShadow({mode:'open'})
 const style=document.createElement('link')
 style.rel='stylesheet';style.href=this.dataset.style
 const identity=P(who)
 const note=identity.exit?'<p class="move">'+esc(({FA:'Elected free agency',REL:'Released',RET:'Retired'})[identity.exit])+' · '+esc(identity.departed)+' · Former organization '+esc(identity.previous)+'</p>':''
 shadow.innerHTML='<details class="outlook"><summary><svg width="22" height="22" viewBox="0 0 32 32" aria-hidden="true"><path d="M4 24V14 M12 22V8 M20 20V4 M28 26V12" stroke="currentColor" stroke-width="3" stroke-linecap="round"/><path d="M4 20 12 16 20 11 28 18" stroke="currentColor" stroke-width="2" fill="none"/></svg><span class="title">Career Outlook</span><span class="roleText"></span><span class="headline"></span><span class="arrow" aria-hidden="true"></span></summary>'+note+'<div id="ranges"></div></details>'
 const panel=shadow.querySelector('details')
 panel.hidden=true
 style.onload=style.onerror=()=>{panel.hidden=false}
 shadow.prepend(style)
 const outer=shadow.querySelector('details'),root=shadow.querySelector('#ranges')
 outer.open=this.hasAttribute('expanded')||location.hash==='#career-outlook'
const stats={HR:'Home runs',PA:'Plate appearances',R:'Runs',RBI:'Runs batted in',SB:'Stolen bases',AVG:'Batting average',OPS:'On-base plus slugging',HR600:'Home runs per 600 PA',K:'Strikeouts',IP:'Innings pitched'}
const format=(n,middle=false)=>n==null?'—':(['AVG','OPS'].includes(stat)?n.toFixed(3).replace(/^0\./,'.'):n.toLocaleString('en-US',{minimumFractionDigits:middle||['HR600','IP'].includes(stat)?1:0,maximumFractionDigits:1}))
const percent=v=>(v*100).toFixed(1)+'%'
const choices=(arr,attr,sel)=>arr.map(([k,label])=>'<button '+attr+'="'+k+'" aria-pressed="'+(k===sel)+'">'+label+'</button>').join('')
const earlierRole=this.dataset.earlierRole
const pairs=JSON.parse(this.dataset.seasonPair || '{}')
function comparison(key) {
 const hp=pairs[key], pitch=P(key).pitch
 const work=pitch?'IP':'PA', count=pitch?'K':'HR'
 const first=saved[key][0].annual
 const pair=(label,a,b,note)=>`<div class="scenario">
   <div class="scenarioTop"><strong>${label}</strong><span class="numbers"><b>${esc(a)}</b> ${work} <span aria-hidden="true">·</span> <b>${esc(b)}</b> ${count}</span></div>
   <p>${note}</p></div>`
 const context=pitch?'Includes missed time and possible moves between the rotation and bullpen.':'Includes seasons with reduced playing time or no MLB appearances.'
 let note='Uses the playing time projected for his 2027 role.'
 if(hp?.earlier) note='Uses an earlier preseason estimate outside the club depth charts.'
 if(hp?.earlier && earlierRole==='starter') note='This earlier forecast assumes a starting role. Steamer projects relief work.'
 if(hp?.earlier && earlierRole==='hitter') note='This earlier estimate uses his playing history. He is outside the club depth charts.'
 if(hp?.conditional) note='Assumes he’s available in his projected role.'
 if(hp?.baseline) note=(pitch?'Uses a baseline for his pitching role.':'Uses a baseline for his age.')+(hp.conditional?' Assumes availability in that role.':'')
 if(hp?.usage) note=esc(hp.usage)
 if(hp?.callup) note=esc(hp.callup)
 const side=keys.length>1?'<div class="role" role="group" aria-label="Player role">'+choices(keys.map(k=>[k,P(k).pitch?'Pitching':'Hitting']),'data-side',key)+'</div>':''
 return `<section class="opening" aria-label="2027 projections">
  <div class="stripe"><strong>2027 projections</strong>${side}</div>
  <div class="pair">
   ${pair('Career Outlook',first[work][1].toFixed(1),first[count][1].toFixed(1),context)}
   ${hp?pair(hp.callup?'H+P · Call-up scenario':hp.usage?'H+P · Conditional':hp.earlier?'H+P · Earlier estimate':hp.baseline?'H+P baseline':'ValuCast H+P',hp.work,hp.count,note):'<div class="scenario"><strong>ValuCast H+P</strong><p>No matching 2027 projection for this role.</p></div>'}
  </div>
 </section>`
}
function renderRanges(focus){
 const player=P(who),pitch=player.pitch,data=saved[who],year=2027+selected,tot=period==='total',rate=['AVG','OPS','HR600'].includes(stat)
 // Through the first season and that season alone cover exactly the same window.
 const vals=data.map((r,i)=>r[i===0?'annual':period][stat]??[null,null,null]), pick=vals[selected],active=data[selected].active
 const max=Math.max(...vals.flat().filter(x=>x!==null),.001), min=rate&&stat!=='HR600'?Math.max(0,Math.min(...vals.flat().filter(Number.isFinite))-.01):0
 const span=max-min,step=Math.pow(10,Math.floor(Math.log10(span/4))),unit=[1,1.25,1.5,2,2.5,3,4,5,6,8,10].find(x=>x*step*4>=span)*step
 const floor=Math.floor(min/unit)*unit,inc=Math.ceil((max-floor)/4/step*4)/4*step
 const pos=v=>100*(v-floor)/(inc*4)
 const narrow=n=>Number(n.toFixed(3)).toString().replace(/^0\./,'.')
 const annual=!tot||selected===0,windowName=annual?String(year):'2027–'+year
 const labels=(pitch?['K','IP']:['PA','HR','R','RBI','SB','AVG','OPS','HR600']).map(k=>[k,k==='HR600'?'HR / 600 PA':k])
 const bands=vals.map((v,i)=>{
  if(v[0]===null)return '<button data-year="'+i+'" aria-label="'+(2027+i)+', too few simulations" aria-pressed="'+(i===selected)+'"><span class="vcRail blank">—</span><span>’'+(27+i)+'</span></button>'
  let tag=(tot?'Through ':'In ')+(2027+i)+', '+stats[stat]+', conservative '+format(v[0])+', expected '+format(v[1],true)+', optimistic '+format(v[2])
  return '<button data-year="'+i+'" aria-label="'+tag+'" title="'+tag+'" aria-pressed="'+(i===selected)+'"><span class="vcRail"><i class="whisker" style="bottom:'+pos(v[0])+'%;height:'+(pos(v[2])-pos(v[0]))+'%"></i><i class="vcDot" style="bottom:'+pos(v[1])+'%"></i></span><span>’'+(27+i)+'</span></button>'
 }).join('')
 const axis=Array.from({length:5},(_,i)=>'<span style="bottom:'+(25*i)+'%">'+narrow(floor+inc*i)+'</span>').join('')
 const rows=vals.map((v,i)=>'<tr class="'+(i===selected?'chosen':'')+'"><td>'+(2027+i)+'</td><td>'+(+player.age+i)+'</td><td>'+format(v[0])+'</td><td>'+format(v[1],true)+'</td><td>'+format(v[2])+'</td><td>'+percent(data[i].active)+'</td></tr>').join('')
 let opened=Array.from(root.querySelectorAll('details'),d=>d.open)
 let caption=tot?'Each column includes every season from 2027 through that year.':'Each column covers one season.'
 caption+=rate?' Rates include only simulated stretches with at least 100 PA.':' Missed seasons contribute zero.'
 const pt=pitch?'at least one MLB out':'at least one MLB plate appearance'
 if(vals.some(v=>v[0]==null))caption+=' A dash means too few scenarios reached 100 PA to estimate a rate.'
 root.dataset.card=who
 const headline=shadow.querySelector('.headline')
 headline.textContent=windowName+' · '+format(pick[1],true)+' '+(stat==='HR600'?'HR / 600 PA':stat)+(pick[1]==null?'':' expected')
 shadow.querySelector('.roleText').textContent=(pitch?'Pitching':'Hitting')+' · 2027–36'
 root.innerHTML=
 comparison(who)+
 '<div class="sheet"><div class="stripe"><div class="role"><strong>'+esc(stats[stat])+'</strong></div><div class="period" role="group" aria-label="Forecast period">'+choices([['total','Cumulative'],['annual','Single season']],'data-period',period)+'</div></div>'+
 '<div class="inner"><div class="metrics" role="group" aria-label="Statistic">'+choices(labels,'data-stat',stat)+'</div><p class="brief">'+caption+'</p>'+
 '<div class="frame"><div class="graph"><div class="graphKey"><i></i>Scenario range <b></b>Expected<span>Select a year to explore</span></div><div class="columns" role="group" aria-label="Select a year using arrow keys"><div class="vcTicks">'+axis+'</div>'+bands+'</div></div>'+
 '<div class="readout" aria-live="polite"><div><div class="tag">'+windowName+' · Age '+(+player.age+selected)+(annual?'':' in '+year)+'</div><div class="big" id="expect">'+format(pick[1],true)+'</div><div class="sub">Expected '+(stat==='OPS'?'OPS':stat==='HR600'?'HR per 600 PA':stats[stat].toLowerCase())+'</div></div>'+
 '<div class="limits"><span>Conservative<b id="low">'+format(pick[0])+'</b></span><span>Optimistic<b id="high">'+format(pick[2])+'</b></span></div>'+
 '<div class="prob"><strong>'+percent(active)+'</strong> active in '+year+'<div class="meter"><i style="width:'+active*100+'%"></i></div><div class="sub">Chance of '+pt+' that season.</div></div></div></div>'+
 '<p class="fine">These projections do not affect Dynasty Value.'+(pitch?' Innings are shown in decimals.':'')+'</p></div></div>'+
 '<details><summary>See all ten '+(tot?'cumulative':'annual')+' estimates</summary><table><thead><tr><th>'+(tot?'Through':'Year')+'</th><th>Age</th><th>Low</th><th>Expected</th><th>High</th><th>Active</th></tr></thead><tbody>'+rows+'</tbody></table><p class="fine">Active always refers to that single season.</p></details>'+
 '<details><summary>How to read these scenarios</summary><p>The marker shows the average across simulated careers. The bar runs from a conservative outcome to an optimistic one. Results can fall outside that range. A few especially productive seasons can even pull the average above the bar.</p><p>'+(pitch?'A starter may shift to relief or return after missing a season. Those changes affect both innings and strikeouts.':'The outlook accounts for changes in playing time and production. A hitter can miss an entire season and return the next year.')+'</p><p>Cumulative totals follow the same player across seasons. Adding the high or low ends of individual years would give a misleading range.</p></details>'+
 '<p class="endnote">'+esc(checked)+'</p>'
 root.querySelectorAll('details').forEach((d,i)=>d.open=!!opened[i])
 if(focus)root.querySelector(focus)?.focus({preventScroll:true})
}
root.onclick=e=>{
 const btn=e.target.closest('button');if(!btn)return
 const t=btn.dataset
 if(t.side){who=t.side;stat=P(who).pitch?'K':'HR'}
 if(t.period)period=t.period
 if(t.stat)stat=t.stat
 if(t.year!==undefined)selected=+t.year
 const k=Object.keys(t)[0];renderRanges('[data-'+k+'="'+t[k]+'"]')
}
root.onkeydown=e=>{
 if(!e.target.hasAttribute('data-year'))return
 let j=({ArrowLeft:selected-1,ArrowRight:selected+1,Home:0,End:9})[e.key]
 if(j!==undefined){e.preventDefault();selected=Math.max(0,Math.min(9,j));renderRanges('[data-year="'+selected+'"]')}
}

 renderRanges()
 }
})
})()

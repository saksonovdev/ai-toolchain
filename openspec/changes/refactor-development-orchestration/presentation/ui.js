(()=>{
const $=id=>document.getElementById(id),all=sel=>[...document.querySelectorAll(sel)]
const deck=$('deck'), reader=$('reader'), slides=all('.slide'), chapters=$('chapters'), articles=all('article')
const mobile=matchMedia('(max-width: 900px)'), query=chapters.querySelector('input')
const fold=t=>t.toLocaleLowerCase('ru').replaceAll('ё','е').replace(/\s+/g,' ')
const index=new Map(articles.map(a=>[a.id,fold(a.textContent)]))
const pad=n=>String(n).padStart(2,'0')
slides.forEach((s,i)=>s.dataset.page=pad(i+1)+' / '+slides.length)
for(const t of all('article table')){
 const names=[...t.querySelectorAll('th')].map(th=>th.textContent)
 for(const cell of t.querySelectorAll('td'))cell.dataset.label=names[cell.cellIndex]||''
}
let number=1, docId='design', reading=false, start, previous='', priorScroll=0, seek=false, resume=false
const updateNav=()=>{
 const terms=fold(query.value).split(' ').filter(Boolean)
 for(const a of all('.doclink')){
  const id=a.hash.slice(1)
  a.hidden=!terms.every(term=>index.get(id).includes(term)||fold(a.textContent).includes(term))
  if(reading&&id===docId)a.setAttribute('aria-current','page')
  else a.removeAttribute('aria-current')
 }
 for(const g of all('.navgroup'))g.hidden=!g.querySelector('a:not([hidden])')
 $('noresults').hidden=!!chapters.querySelector('a:not([hidden])')
}
function clearMarks(){
 for(const mark of all('article mark')){
  const parent=mark.parentNode
  mark.replaceWith(mark.textContent)
  parent.normalize()
 }
}
function highlight(article){
 const term=fold(query.value).trim()
 if(!term)return
 // Ищем в исходной строке: один пробел в запросе может занять несколько
 // символов, а splitText ожидает смещения до свёртки пробелов.
 const pattern=term.replace(/[.*+?^${}()|[\]\\]/g,'\\$&').replaceAll('е','[её]').replaceAll(' ','\\s+')
 const phrase=new RegExp(pattern,'iu')
 const text=document.createTreeWalker(article,NodeFilter.SHOW_TEXT)
 const matches=[]
 for(let node=text.nextNode();node;node=text.nextNode()){
  if(node.parentElement.closest('details,.article-end,thead'))continue
  const found=phrase.exec(node.data)
  if(found)matches.push([node,found.index,found[0].length])
 }
 for(const [node,pos,length] of matches){
  const match=node.splitText(pos)
  match.splitText(length)
  const m=document.createElement('mark')
  match.replaceWith(m);m.append(match)
 }
}
query.oninput=()=>{clearMarks();updateNav()}
function focusCurrent(){
 const a=chapters.querySelector('[aria-current]')
 if(a&&a.offsetParent&&(a.offsetTop>chapters.scrollTop+chapters.clientHeight-45||a.offsetTop<chapters.scrollTop))
  chapters.scrollTop=Math.max(0,a.offsetTop-130)
}
function layout(){
 if(mobile.matches)$('mobilenav').append(chapters)
 else{$('lib').close();reader.prepend(chapters);focusCurrent()}
}
layout();mobile.addEventListener('change',layout)
function navigate(id){
 if(id===decodeURIComponent(location.hash.slice(1)))render()
 else location.hash=id
}
const change=n=>{if(n>=1&&n<=slides.length)navigate('s'+n)}
const printStyle=document.createElement('style');document.head.append(printStyle)
function render(){
 for(const d of all('dialog[open]'))d.close()
 let id=''
 try{id=decodeURIComponent(location.hash.slice(1))}catch{}
 const dest=$(id),article=dest?.closest('article')
 if(reading)priorScroll=window.scrollY
 reading=!!article
 if(reading){
  docId=article.id
  previous=id
 }else if(slides.includes(dest))number=slides.indexOf(dest)+1
 else number=1
 const slide=slides[number-1],badge=pad(number)
 const body=document.body
 body.classList.toggle('is-dark',!reading&&slide.classList.contains('dark'))
 body.classList.toggle('reading',reading)
 printStyle.textContent=reading?'@page{size:A4 portrait;margin:16mm}':'@page{size:320mm 180mm;margin:0}'
 $('present').setAttribute('aria-pressed',!reading)
 $('read').setAttribute('aria-pressed',reading)
 $('readerbar').hidden=reader.hidden=!reading
 deck.hidden=document.querySelector('footer').hidden=reading
 for(const s of slides)s.hidden=s!==slide
 for(const a of articles)a.hidden=a!==article
 $('readerbar').querySelector('b').textContent=$('num').textContent=badge
 $('prev').disabled=number===1;$('next').disabled=number===slides.length
 for(const a of all('#toc nav a,.meter a')){
  const k=Number(a.hash.slice(2))
  a.classList.toggle('past',k<number)
  if(k===number)a.setAttribute('aria-current','step')
  else a.removeAttribute('aria-current')
 }
 const heading=reading?article.querySelector('h1')?.textContent:slide.getAttribute('aria-label')
 $('live').textContent=heading;document.title=heading+' · autodev RFC'
 window.scrollTo(0,0)
 if(reading){
  updateNav()
  focusCurrent()
  clearMarks()
  highlight(article)
  if(resume)window.scrollTo(0,priorScroll)
  else if(dest!==article)dest.scrollIntoView({block:'start',inline:'nearest'})
  else if(seek)article.querySelector('mark')?.scrollIntoView({block:'center',inline:'nearest'})
 }else deck.scrollTop=0
 seek=resume=false
}
history.scrollRestoration='manual'
window.onhashchange=render
document.addEventListener('click',e=>{
 const a=e.target.closest('a[href^="#"]')
 if(a&&!e.ctrlKey&&!e.metaKey&&!e.altKey&&!e.shiftKey){
  seek=a.classList.contains('doclink')&&!!query.value
  e.preventDefault();navigate(decodeURIComponent(a.hash.slice(1)))
 }
})
$('present').onclick=()=>{if(reading)change(number)}
$('read').onclick=()=>{
 if(reading)return
 resume=!!previous
 navigate(previous||'design')
}
for(const b of all('.back'))b.onclick=()=>change(number)
$('prev').onclick=()=>change(number-1);$('next').onclick=()=>change(number+1)
$('print').onclick=()=>window.print()
if(!document.fullscreenEnabled)$('fullscreen').hidden=true
$('fullscreen').onclick=async()=>{
 try{if(document.fullscreenElement)await document.exitFullscreen();else await document.documentElement.requestFullscreen()}
 catch{$('fullscreen').hidden=true}
}
document.onfullscreenchange=()=>{
 const b=$('fullscreen')
 b.title=document.fullscreenElement?'Выйти из полноэкранного режима':'На весь экран'
 b.setAttribute('aria-label',b.title)
}
$('contents').onclick=()=>{
 $('toc').showModal()
 $('toc').querySelector('[aria-current]').scrollIntoView({block:'center'})
}
$('library').onclick=()=>{$('lib').showModal();$('lib').scrollTop=0}
$('close').onclick=()=>$('toc').close()
$('closelib').onclick=()=>$('lib').close()
for(const d of all('dialog'))d.onclick=e=>{
 const r=d.getBoundingClientRect()
 if(e.target===d&&(e.clientX<r.left||e.clientX>r.right||e.clientY<r.top||e.clientY>r.bottom))d.close()
}
document.addEventListener('keydown',e=>{
 if(e.metaKey||e.ctrlKey||e.altKey||e.shiftKey||document.querySelector('dialog[open]')||e.target.matches('input,textarea'))return
 if(reading){
  if(e.key==='Escape'&&!document.fullscreenElement)change(number)
  return
 }
 let n=number
 if(['ArrowRight','PageDown'].includes(e.key))n++
 else if(['ArrowLeft','PageUp'].includes(e.key))n--
 else if(e.key==='Home')n=1
 else if(e.key==='End')n=slides.length
 else if(e.key===' '&&!e.target.closest('button,a')&&deck.scrollHeight-deck.clientHeight-deck.scrollTop<3)n++
 else return
 e.preventDefault();change(n)
})
deck.addEventListener('touchstart',e=>{start=e.touches.length===1?e.touches[0]:null},{passive:true})
deck.addEventListener('touchcancel',()=>start=null)
deck.addEventListener('touchend',e=>{
 if(!start||e.touches.length)return
 const dx=e.changedTouches[0].clientX-start.clientX,dy=e.changedTouches[0].clientY-start.clientY
 start=null
 if(Math.abs(dx)>65&&Math.abs(dx)>Math.abs(dy)*1.8)change(number-Math.sign(dx))
},{passive:true})
render()
})()

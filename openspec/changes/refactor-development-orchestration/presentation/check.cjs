const {chromium}=require('playwright-core')
const assert=require('node:assert/strict')
const fs=require('node:fs')
const path=require('node:path')
const url=require('node:url').pathToFileURL(path.join(__dirname,'index.html')).href
;(async()=>{
 const browser=await chromium.launch(process.env.CHROME_PATH?{executablePath:process.env.CHROME_PATH}:{channel:'chrome'})
 try{
 const p=await browser.newPage({viewport:{width:1440,height:900}})
 p.setDefaultTimeout(10000)
 const errors=[]
 p.on('pageerror',e=>errors.push(String(e)))
 p.on('request',req=>{if(!req.url().startsWith('file:'))errors.push(req.url())})
 await p.goto(url)
 const broken=await p.evaluate(()=>[...document.links].filter(a=>{
  const href=a.getAttribute('href')
  if(href.startsWith('#'))return !document.getElementById(decodeURIComponent(href.slice(1)))
  return href!=='autodev-rfc.pdf'&&!href.startsWith('https://')
 }).map(a=>a.href))
 assert.deepEqual(broken,[])
 assert.equal(await p.locator('article h1').count(),43)
 assert.equal(await p.locator('tr[id^="case-"]').count(),55)
 for(const [width,height] of [[1440,900],[1280,720],[1024,768],[1920,1080],[768,1024],[390,844],[320,640]]){
  await p.setViewportSize({width,height})
  const problems=await p.evaluate(()=>{
   const deck=document.querySelector('#deck'),over=[]
   for(const s of deck.children){
    deck.querySelectorAll('.slide').forEach(x=>x.hidden=x!==s)
    const diff=deck.scrollHeight-deck.clientHeight
    if(deck.scrollWidth>deck.clientWidth||innerWidth>900&&diff>1||s.id==='s1'&&diff>1)over.push([s.id,diff,deck.scrollWidth-deck.clientWidth])
   }
   deck.querySelectorAll('.slide').forEach(x=>x.hidden=x.id!=='s1')
   return over
  })
  assert.deepEqual(problems,[],`Переполнение при ширине ${width}: ${JSON.stringify(problems)}`)
 }
 await p.setViewportSize({width:1280,height:720})
 await p.keyboard.press('ArrowRight')
 await p.waitForSelector('#s2:visible')
 await p.click('#contents')
 await p.click('#toc [href="#s16"]')
 await p.click('#s16 a[href="#case-S2"]')
 await p.waitForSelector('#case-S2:visible')
 const inView=async selector=>{
  const pos=await p.locator(selector).first().boundingBox()
  assert.ok(pos&&pos.y>=50&&pos.y<720,`Цель вне видимой области: ${selector}`)
 }
 await inView('#case-S2')
 const bottom=await p.evaluate(()=>{window.scrollTo(0,document.documentElement.scrollHeight);return scrollY})
 await p.click('#readerbar .back')
 await p.waitForSelector('#s16:visible')
 await p.click('#read')
 await p.waitForSelector('#case-S2:visible')
 assert.ok(Math.abs(await p.evaluate(()=>scrollY)-bottom)<2)
 await p.click('#readerbar .back')
 await p.waitForSelector('#s16:visible')
 await p.click('#s16 a[href="#case-S2"]')
 await p.waitForSelector('#case-S2:visible')
 await inView('#case-S2')
 await p.fill('#chapters input','обязательства планирования')
 await p.click('#chapters [href="#design"]')
 await p.waitForSelector('#design mark:visible')
 const phrase=await p.locator('#design mark').first().textContent()
 assert.equal(phrase.replace(/\s+/g,' '),'обязательства планирования')
 await inView('#design mark')
 await p.fill('#chapters input','')
 await p.click('#readerbar .back')
 await p.waitForSelector('#s16:visible')
 await p.keyboard.press('End')
 await p.waitForSelector('#s19:visible')
 await p.click('#s19 [href="#design"]')
 await p.waitForSelector('#design:visible')
 const readerPdf=await p.pdf({preferCSSPageSize:true,printBackground:true})
 assert.ok(readerPdf.toString('latin1').match(/\/Type \/Page\b/g)?.length>1)
 await p.setViewportSize({width:390,height:844})
 await p.click('#library')
 await p.fill('input','исчерпанной')
 await p.click('#lib [href="#budget"]')
 await p.waitForSelector('#budget:visible')
 assert.deepEqual(await p.evaluate(()=>{
  const bad=[]
  const articles=[...document.querySelectorAll('article')]
  for(const a of articles){
   articles.forEach(b=>b.hidden=b!==a)
   if(document.documentElement.scrollWidth>innerWidth)bad.push([a.id,document.documentElement.scrollWidth])
  }
  articles.forEach(a=>a.hidden=a.id!=='budget')
  return bad
 }),[])
 await p.click('#present')
 await p.waitForSelector('#s19:visible')
 await p.setViewportSize({width:1280,height:720})
 await p.click('#contents')
 await p.click('#toc [href="#s15"]')
 await p.click('#s15 a[href="#design--d0a-внешняя-работа"]')
 await p.waitForSelector('#design--d0a-внешняя-работа:visible')
 await p.click('#present')
 await p.waitForSelector('#s15:visible')
 await p.emulateMedia({media:'print'})
 assert.equal(await p.locator('.comparisons b:visible').count(),20)
 assert.equal(await p.locator('.comparisons a:visible,#s16 .note:visible').count(),0)
 assert.deepEqual(await p.evaluate(()=>[...document.querySelectorAll('.slide')].filter(s=>s.scrollHeight-s.clientHeight>1||s.scrollWidth-s.clientWidth>1).map(s=>s.id)),[])
 const pdf=await p.pdf({preferCSSPageSize:true,printBackground:true})
 const pages=pdf.toString('latin1').match(/\/Type \/Page\b/g)?.length
 assert.equal(pages,19)
 // У печатной версии нет приложений HTML, поэтому все ссылки убраны.
 assert.equal(/\/Subtype\s*\/Link\b|\/Dest\b/.test(pdf.toString('latin1')),false)
 assert.deepEqual(errors,[])
 fs.writeFileSync(path.join(__dirname,'autodev-rfc.pdf'),pdf)
 console.log('Проверены 19 слайдов, 43 документа и 55 ссылочных целей испытаний. PDF сохранён.')
 }finally{await browser.close()}
})().catch(err=>{console.error(err);process.exitCode=1})

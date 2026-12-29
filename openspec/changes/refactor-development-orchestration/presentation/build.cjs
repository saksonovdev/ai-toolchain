const fs=require('node:fs'),path=require('node:path')
const review=path.resolve(__dirname,'../../../..'), out=path.join(__dirname,'index.html')
const get=f=>fs.readFileSync(path.resolve(__dirname,f),'utf8')
const md=require('markdown-it')({html:false,linkify:false})
const esc=md.utils.escapeHtml
const slug=s=>s.trim().toLowerCase().replace(/[^\p{L}\p{N}\p{M} _-]/gu,'').replaceAll(' ','-')
const sha='e372868e845005f2b00c06d9fb96890761038de4'
const spec='openspec/changes/refactor-development-orchestration/', research='docs/agents/research/'
const files=new Map, catalog=[]
function group(name,base,entries){
 catalog.push({name,docs:entries.map(([key,title,rel=key])=>{
  const file=path.resolve(review,base+rel+(rel.endsWith('.py')?'':'.md'))
  const doc={key,title,file,source:get(file),headings:[]}
  files.set(file,doc)
  return doc
 })})
}
group('Архитектура','',[
 ['design','Текст RFC',spec+'design'],['adr','ADR-0004 · autodev','docs/decisions/0004-autodev'],
 ['proposal','Предложение',spec+'proposal'],['map','Карта системы',spec+'evidence/architecture'],['queue','Аудит очереди',spec+'evidence/queue']
])
group('Устройство и внедрение',spec,[
 ['protocol','Протокол контроллера'],['iteration','Стандарт итерации'],['cli','CLI и команды','cli-layout'],
 ['goals','Допуск по цели'],['budget','Первое исправление B1','request-budget'],['rollout','План внедрения'],
 ['tasks','Задачи реализации'],['tests','Программа испытаний','verification']
])
group('OpenSpec · требования',spec+'specs/',[
 ['boundaries','K · Контракты срезов','development-boundaries/spec'],['tooling','M · Инструменты','development-tooling/spec'],
 ['quota','Q · Квота GitHub','github-request-budget/spec'],['cycle','U · Итерация','development-iteration/spec'],
 ['supervision','S, R · Восстановление','development-supervision/spec'],['isolation','P · Изоляция','development-isolation/spec'],
 ['objectives','G · Утверждённая цель','development-goals/spec']
])
group('Исследование',research,[
 ['sources','Методика и References','README'],['audit','Аудит остановок'],['history','История исправлений'],
 ['github','Измерения GitHub'],['matrix','Сравнение механизмов']
])
const projects=[['symphony','Symphony','Отличать простой от вопроса','S2'],['agent-orchestrator','Agent Orchestrator','Разделять доставку и результат','S3'],['ovenspring','Oven Spring','Ограничивать раунды исправлений','R3'],['orca','Orca','Подтверждать остановку писателя','S4'],['gastown','Gas Town','Замечать пропущенный такт','S5'],['bb','bb','Сверять цепочку входных данных','S6'],['oh-my-opencode-slim','oh-my-opencode-slim','Изолировать контексты ролей','U1'],['coral','Coral','Связывать отзыв с версией','R2'],['paperclip','Paperclip','Закреплять задачу до доставки','P1'],['harnsy','harnsy','Сохранять результат до ответа','S3']]
group('Десять аналогов',research,projects.map(([k,t])=>[k,t]))
group('Воспроизводимые опыты',research,[
 ['measure','Замер запросов','measure-requests.py'],['replay','Трассы истории','replay-history.py'],['probe','Проверки границ','probe-boundaries.py'],
 ['model','Модель двух задач','iteration-model.py'],['recovery','Модель восстановления','recovery-model.py']
])
group('Исходные инструкции','',[['current','Процесс на базовой версии','docs/agents/README'],['gh-guide','Справочник GitHub Apps','docs/tools/github'],['package','Как продолжить работу',spec+'README']])
const pinned='https://github.com/saksonovdev/ai-toolchain/'
const external=(href,t)=>`<a href="${esc(href)}" target="_blank" rel="noopener noreferrer">${t}</a>`
const link=(id,text,cls='')=>`<a class="${cls}" href="#${esc(id)}">${text}</a>`
const toc=(doc)=>doc.headings.filter(x=>x.level===2||x.level===3&&!['adr','protocol','iteration','cli','queue','gh-guide'].includes(doc.key))
const testIds=[]
function render(doc){
 const {key,file,source}=doc
 if(file.endsWith('.py'))return `<h1>${path.basename(file)}</h1><p>Исходный текст исследовательского скрипта. Условия запуска — в соответствующем исследовании.</p><pre><code>${esc(source)}</code></pre>`
 const tokens=md.parse(source.replace(/<!--[\s\S]*?-->/g,''),{})
 const ids=new Map()
 for(let i=0;i<tokens.length;i++){
  const t=tokens[i],next=tokens[i+1]
  if(t.type==='heading_open'&&t.tag!=='h1'){
   const title=next.content.replaceAll('`',''), base=slug(next.content), n=ids.get(base)||0
   ids.set(base,n+1)
   const id=key+'--'+base+(n?'-'+n:'')
   t.attrSet('id',id)
   doc.headings.push({id,title:title.replace(/^Requirement: /,'').replace(/^ADDED Requirements$/,'Требования'),level:+t.tag[1]})
   if(title.startsWith('Requirement: ')||title.startsWith('Scenario: ')||title==='ADDED Requirements'){
    const text=title.replace(/^Requirement: /,'Требование · ').replace(/^Scenario: /,'Сценарий · ').replace(/^ADDED Requirements$/,'Требования')
    if(next.children.length===1)next.children[0].content=text
   }
  }
  if(t.type==='tr_open'&&key==='tests'&&/^[UKMQSRPG]\d+$/.test(tokens[i+2]?.content)){
   const code=tokens[i+2].content;t.attrSet('id','case-'+code);testIds.push(code)
  }
  if(t.type==='table_open')t.attrSet('class','cols-'+tokens.slice(i+1,tokens.findIndex((tt,j)=>j>i&&tt.type==='thead_close')).filter(a=>a.type==='th_open').length)
  for(const a of t.children||[]){
   if(a.type!=='link_open')continue
   const href=a.attrGet('href')
   if(!href.startsWith('https://')){
    const [name,anchor]=decodeURI(href).split('#')
    const dest=name?path.resolve(path.dirname(file),name):file
    if(dest===out||dest===path.join(__dirname,'autodev-rfc.pdf')){
     a.attrSet('href',dest===out?'#s1':'autodev-rfc.pdf')
     continue
    }
    const local=files.get(dest)
    if(local){
     a.attrSet('href','#'+local.key+(anchor?'--'+anchor:''))
     continue
    }
    const rel=path.relative(review,dest)
    if(rel.startsWith('..')||!fs.existsSync(dest))throw new Error(`${file} ${href} ${rel}`)
    a.attrSet('href',pinned+(fs.statSync(dest).isDirectory()?'tree/':'blob/')+sha+'/'+rel+(anchor?'#'+anchor:''))
   }
   a.attrSet('target','_blank');a.attrSet('rel','noopener noreferrer')
  }
 }
 let html=md.renderer.render(tokens,md.options,{}).replace(/<table /g,'<div class="tablebox" tabindex="0"><table ').replaceAll('</table>','</table></div>')
 if(key==='design'){
  const labels={'Context':'Контекст','Goals / Non-Goals':'Цели и границы','Decisions':'Решения','Risks / Trade-offs':'Риски и компромиссы','Migration Plan':'Порядок внедрения'}
  for(const h of doc.headings)if(labels[h.title]){html=html.replace('>'+h.title+'<','>'+labels[h.title]+'<');h.title=labels[h.title]}
 }
 if(key==='adr'||key==='matrix')html=html.replace(/<td>((?:[UKMQSRPG]\d+(?:–[UKMQSRPG]\d+)?(?:, )?)+)<\/td>/g,(_,s)=>`<td>${s.replace(/[UKMQSRPG]\d+/g,c=>link('case-'+c,c))}</td>`)
 return html
}
for(const doc of files.values())doc.html=render(doc)
if(testIds.length!==55)throw Error('Изменилась программа испытаний. Сверьте сводку и ссылки.')
const paths={
 'next':'M4 12h16m-7-7 7 7-7 7','prev':'M20 12H4m7-7-7 7 7 7','arrow':'M5 19 19 5M6 5h13v13',
 'menu':'M3 5h2m4 0h12M3 12h2m4 0h12M3 19h2m4 0h12',
 'screen':'M9 4H4v5m11-5h5v5M4 15v5h5m6 0h5v-5',
 'print':'M6 8V3h12v5M6 17H3V8h18v9h-3M6 14h12v7H6zM17 11h1',
 'book':'M12 6Q6 3 2 5v14q5-2 10 1 5-3 10-1V5q-5-2-10 1v14',
 'slides':'M3 4h18v13H3zM12 17v4M8 21h8',
 'close':'M5 5l14 14m0-14L5 19','chev':'m9 6 6 6-6 6',
 'search':'M17 17l5 5M18 10.5A7.5 7.5 0 1 1 3 10.5a7.5 7.5 0 1 1 15 0',
 'focus':'M4 4h16v16H4zM4 10h16M10 10v10',
 'git':'M9 12a3 3 0 1 1 6 0 3 3 0 0 1-6 0M2 12h7m6 0h7',
 'calendar':'M3 5h18v16H3zM3 10h18M8 3v4m8-4v4'
}
function icon(id){return `<svg class="icon" aria-hidden="true" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="${paths[id]}"/></svg>`}
function control(id,title,svg,text=''){return `<button class="control" id="${id}" title="${title}" aria-label="${title}">${icon(svg)}${text?`<span>${text}</span>`:''}</button>`}
const brand=`<svg aria-hidden="true" width="31" height="31" viewBox="0 0 32 32"><path d="M16 1 31 9 16 17 1 9Z" fill="#c0f55b" stroke="#181d18" stroke-width="1.6"/><path d="m1 14 15 8 15-8v4l-15 8-15-8zm0 7 15 8 15-8v3l-15 8-15-8z" fill="#181d18"/></svg>`
const go=(id,title)=>link(id,`${title} ${icon('arrow')}`,'more')
const page=(tag,heading,body,more,tone='',note='')=>({tag,heading,tone,html:`<div class="slidebody"><div class="eyebrow">${tag.replace(/^\d+/,n=>String(Number(n)+1).padStart(2,'0'))}</div><h2>${heading}</h2>${body}<div class="notes">${more}${note?`<span class="note">${note}</span>`:''}</div></div>`})
const intro=text=>`<p class="intro">${text}</p>`
const rows=(list,style='')=>`<div class="rows ${style}">${list.map(([name,desc,num],i)=>`<div class="row"><span class="rnum">${num||('0'+(i+1)).slice(-2)}</span><strong>${name}</strong><span>${desc}</span></div>`).join('')}</div>`
const flow=(steps,active)=>`<ol class="flow">${steps.map(([name,detail],i)=>`<li ${i===active?'class="accent"':''}><span class="mono">0${i+1}</span><b>${name}</b><span>${detail}</span></li>`).join('')}</ol>`
const band=text=>`<div class="band">${icon('git')}<span>${text}</span></div>`
const glossary=(arr)=>`<div class="glossary">${arr.map(([k,v])=>`<div><b>${k}</b><span>${v}</span></div>`).join('')}</div>`
const slides=[
 {tag:'RFC · Обзор',heading:'Непрерывная автономная разработка',tone:'cover',html:`<div class="hero">
 <section><div class="eyebrow">RFC <i></i> Проект для ревью</div>
 <h1>autodev<span>.</span></h1>
 <h2>Непрерывная автономная разработка</h2>
 <p>Как довести задачу от требования до поставки, если агент остановился или GitHub не ответил.</p>
 <div class="meta"><span>${icon('calendar')}27 декабря 2026</span><span>${icon('git')}540da9d</span></div></section>
 <figure>${get('stack.svg')}</figure></div>`},
 page('01 / Контекст','Когда безопасная остановка становится тупиком',
 intro('В журнале стоит <code>pending</code>. Этой отметки недостаточно, чтобы понять, что делать дальше.')+
 `<div class="split"><div class="bigfact"><b>0</b><span>отправленных PATCH</span><p>В опыте <code>budget</code> запись уже считалась возможной, хотя клиент отказал до выхода в сеть.</p></div>
 <div class="reasons"><h3>Три разных ситуации</h3>${glossary([['Агент работает','Проверить последний результат и срок.'],['Процесс остановился','Сверить дерево, дочерние процессы и журнал.'],['Сервис мог принять запись','Прочитать исходный объект. Повтор пока запрещён.']])}</div></div>`,
 go('history--десять-трасс-завершения-ревью','Трассы на истории'),'','Опыт на снимке PR №51, а не диагноз живой выдачи'),
 page('02 / Решение','Один контроллер, изолированные этапы',
 intro('Модульный монолит. Координатор выбирает следующий шаг, каждый пакет отвечает за свои правила и состояние.')+
 `<div class="arch"><div class="bus"><b>autodev-cli</b><span>Наблюдение · выбор · сверка · передача поручений</span></div>
 <div class="pipes">${['Требования','План','Разработка','Проверки','Ревью','Поставка'].map((t,i)=>`<div><small>0${i+1}</small><b>${t}</b><span>порт</span></div>`).join('')}</div>
 <div class="rail">Границы инструментов<span>OpenSpec &nbsp; / &nbsp; GitHub &nbsp; / &nbsp; Task &nbsp; / &nbsp; prek &nbsp; / &nbsp; OpenCode</span></div></div>`+
 band('Срезы общаются через публичные действия. Соседний пакет не читает и не меняет чужой журнал напрямую.'),
 go('adr--карта-пакетов','Карта 13 срезов'),'','Упрощённая схема · один профиль ai-toolchain'),
 page('03 / Порты и адаптеры','Что должен доказать инструмент?',
 intro('Пример — проверка ревью. Пакет определяет смысл вердикта. Форматы ответа GitHub остаются за его границей.')+
 flow([['Входной порт','Сверить вердикт для текущего кандидата.'],['Правило среза','Сопоставить обе вершины, дерево, раунд и автора.'],['Выходные порты','Получить предмет ревью, отзыв и итог проверки.'],['Инструмент','gh-cli читает PR, App, Check Run и журнал.']],1)+
 band('При смене базы прошлое одобрение устарело. Если чтение недоступно, нужен срок сверки. Один флаг «одобрено» скрыл бы разницу.'),
 go('adr--пример-договора-ревью','Договор ревью'),'dark','Без новых адаптеров и второго профиля'),
 page('04 / Планирование','Требование, задача и допуск — разные факты',
 rows([
 ['OpenSpec','Что требуется и чем это проверить? Принятые требования отделены от предложений. Для изменения практики нужен согласованный дизайн.'],
 ['Backlog','Что делать раньше? Владелец задаёт приоритет и зависимости. Доска Backlog.md из №46 пока только предложена.'],
 ['GitHub Issues','Что именно поручено? Один стабильный ID работы, измеримый результат и критерии без дубликатов.'],
 ['Допуск','Для очереди проверить 🚀 на самом issue или действующую метку agent:ready от уполномоченного человека. Запрет имеет приоритет.']
 ])+band('План или назначение бота не дают права на запись. Перед действием проверяем свежие права, обсуждения и границы задачи.'),
 go('adr--backlog-и-openspec','План и допуск'),'','PlanAgent пока работает только на чтение'),
 page('05 / Инструменты','Три CLI с разными полномочиями',
 `<div class="toolbox"><div class="tree"><span>tools/</span>${[['autodev-cli/','управление циклом'],['gh-cli/','Git и GitHub'],['tg-cli/','боты и каналы'],['lib/','хранение и HTTP']].map(([a,b],i)=>`<div><em>${i===3?'└':'├'}─</em><b>${a}</b><small>${b}</small></div>`).join('')}</div>
 <div>${glossary([['autodev-cli','Назначает работу и сверяет переходы. Не пишет от имени ревьюера.'],['gh-cli','Проверяет права и ведёт журнал операций. Правила одинаковы для прямого вызова и контроллера.'],['tg-cli','Проверяет конкретную пару бот–канал. Режим write не отправляет анонс.']])}</div></div>`+
 band('Общая библиотека не выбирает роль и не решает, повторять ли запись. В hack/scripts/ остаются небольшие скрипты.'),
 go('cli','Интерфейсы и карта команд'),'','Целевая структура · один репозиторий'),
 page('06 / Работа агентов','Одно дерево задачи, отдельные контексты',
 `<div class="ownership"><div><span class="mono">ai-toolchain/</span><b>Чистая main</b><p>Доверенные правила, CLI, зависимости и реестр выдач.</p></div>
 <div class="transfer">${icon('next')}<span>поручение</span></div>
 <div><span class="mono">ai-toolchain.worktrees/ai-N/</span><b>Задача N · ветка ai/N</b><p>Свой индекс, изменения и журналы. Проверка кандидата без рабочих ключей.</p></div></div>`+
 `<div class="roleline">${[['PlanAgent','Критерии и зависимости'],['DevAgent','Дерево и проверки'],['CodeReviewAgent','Независимый вердикт'],['ReleaseAgent','Оценка выпуска по SHA']].map(([n,d])=>`<div><b>${n}</b><span>${d}</span></div>`).join('')}</div>`+
 band('При перезапуске сохраняем прежнее дерево. Записка объясняет, где искать доказательства, но не передаёт право записи.'),
 go('adr--кто-передаёт-работу','Контракт передачи'),'','Рабочий диалог автора не передаётся ревьюеру'),
 page('07 / Контроллер','Каждый такт начинается со сверки',
 `<div class="split tick"><div class="bigfact"><b>15<span> мин</span></b><span>период таймера</span><p>После сна — одна сверка накопленных обязательств. Пропущенные выдачи не воспроизводятся.</p></div>
 ${rows([['Доверие','Проверить основную копию до запуска кода.'],['Наблюдение','Сверить запреты, эффекты и сроки всех ролей.'],['Выбор','Сначала восстановление и завершение, затем новая работа.'],['Передача','Закрепить выдачу и бюджет до запуска агента.']],'compact')}</div>`+
 band('Пока разработчик занят, контроллер продолжает наблюдение. Отдельная сессия или таймаут не заменяют доказательство прогресса.'),
 go('adr--как-проходит-один-такт','Алгоритм Scheduler'),'dark','Один писатель на ресурс'),
 page('08 / Состояние','Что должно пережить смену сессии',
 rows([
 ['Task','Какой результат нужен? Стабильный ID работы, версия требований и решение о допуске.'],
 ['Attempt','Кому выдана задача? Исходная база, worktree, бюджет и версия профиля.'],
 ['Agent','Кто может писать? Роль, сессия, поколение и последняя контрольная точка.'],
 ['Operation','Что мог принять сервис? Ключ, стадия, ожидаемый эффект и подтверждение.'],
 ['Scheduler','Что пора проверить? Расписание, такт, причина ожидания и следующий срок.']
 ],'states')+band('Для каждой незавершённой работы известны ответственный, последний результат, следующий шаг и срок проверки.'),
 go('protocol--переходы','Таблицы переходов'),'','История хранится вне чата'),
 page('09 / Восстановление','Граница, после которой нельзя повторять',
 intro('Ключ операции сохраняется до отправки. Возможность отправки и подтверждённый результат — два разных факта.')+
 `<div class="boundary"><div><small>01 / Намерение</small><b>prepared</b><p>Проверить права и квоту. Отказ до отправки можно доказать.</p></div><div><small>02 / Граница</small><b>exposed</b><p>Записать стадию на диск до вызова транспорта.</p></div><div><small>03 / Сверка</small><b>confirmed<span> / </span>uncertain</b><p>Найти точный эффект либо сохранить неизвестность и срок.</p></div></div>`+
 band('После потери ответа читаем исходный объект по тому же ключу. Пустой поиск, перезапуск и смена профиля не разрешают новую запись.'),
 go('protocol--operation','Все исходы операции'),'','Однозначный отказ без эффекта фиксируется отдельно'),
 page('10 / Бюджет GitHub','HTTP 403: когда можно снова читать?',
 intro('Срок ограничения общий для клиентов одной квоты. Обычный отказ в правах нельзя маскировать ожиданием.')+
 `<div class="timeline">${[['10:00','Лимит исчерпан','Остаток 0. Сброс квоты назначен на 10:35.'],['10:15','Такт таймера','Срок ещё действует. Запрос не отправляется.'],['10:30','Проверка CI','Нет раннего чтения даже после перезапуска.'],['10:35','Одна проба','Из двух клиентов только один проверяет доступность.']].map(([t,n,d])=>`<div><b>${t}</b><i></i><strong>${n}</strong><p>${d}</p></div>`).join('')}</div>`+
 band('Учитываем самый поздний из применимых сроков. Резерв запроса не разрешает запись. Локальный разбор просрочки идёт независимо от сети.'),
 go('tests--контрольная-трасса-q1','Контрольная трасса Q1'),'','Пример в UTC · ближайший такт после сброса — 10:45'),
 page('11 / Независимое ревью','Один вердикт, три внешних действия',
 `<div class="reviewline">${['POST check','POST review','PATCH check'].map((x,i)=>`<div><span>${['Создать проверку','Опубликовать отзыв','Зафиксировать итог'][i]}</span><b>${x}</b></div>`).join(icon('next'))}</div>`+
 rows([['Отзыв не отправлен','Если неотправка доказана и соблюдены остальные условия, возможен только обоснованный отрицательный итог.'],['Ответ потерян','Сверить конкретную публикацию. До подтверждения нельзя повторить отзыв или завершить проверку.'],['База сменилась','Сохранить прежний исход. Дождаться актуальной базы, проверить пару вершин и дерево, провести новое ревью.']],'verdict'),
 go('protocol--как-закончить-прерванное-ревью','Протокол ревью'),'dark','Прежнее одобрение не разрешает новое слияние'),
 page('12 / Качество','До кода — критерий и проверка отказа',
 rows([['Проект','Зафиксировать условия перехода и инвариант. Показать, что при неизвестном условии запись невозможна.'],['Компонентный тест','Проверить наблюдаемый эффект и восстановление. Для исправления — один и тот же тест до и после.'],['Task и prek','Task запускает проверки. Хук проверяет индекс, Gitleaks и применимые линтеры. Изменённое дерево блокирует коммит.'],['Ревью и CI','Проверить точную версию кандидата на актуальной базе. Удалять только настоящие дубли. Сверить Guide, README и Landing.']])+
 band('На базовой версии CI проверяет README и Markdown. Компонентные тесты в Actions — отдельная задача №37.'),
 go('iteration--как-доказать-корректность-по-построению','Инварианты I-A — I-G'),'','Для прав, повторов и гонок — перебор трасс'),
 page('13 / Интеграция','Один MR на все маршруты autodev',
 intro('Резерв берём до открытия запроса на слияние. Резерв охватывает черновики, но не MR людей и агентов вне autodev.')+
 flow([['Резерв','Сверить свои MR и выдачи.'],['Ревью + CI','Проверить кандидата и обе вершины.'],['Merge','Сверить итоговое дерево, CI и оценку SHA.'],['Локальный CD','Проверить сборку и активную версию.'],['Git Cleanup','Сверить архив и чистоту дерева. Освободить место.']],2)+
 `<div class="bracket"><span>После merge место занято до подтверждённой очистки</span></div>`+
 band('Если main продвинулась, сверяем каждое слияние и его CI. Доставляем проверенную текущую версию, сохранившую результат задачи.'),
 go('iteration--от-открытия-mr-до-освобождения-места','Условия интеграции'),'','Очистка — после отдельной приёмки'),
 page('14 / Внешняя работа','Работа продолжается и без Scheduler',
 rows([['Одна задача','Авторы работают параллельно в своих ветках. Внешний MR проходит ревью и CI без Scheduler, даже при ремонте контроллера.'],['Остались правки','После rebase сохраняем полезные изменения в том же MR. Повторяем ревью и CI. Для закрытого issue нужны открытие и свежий допуск.'],['Деревья совпали','Проверяем критерии и исходы операций. После закрытия своего MR без слияния возвращаем место. Ветка и журналы сохраняются.']],'limits')+
 band('Backlog задаёт приоритеты, OpenSpec хранит требования, Git показывает изменения. Autodev сохраняет обычный порядок работы.'),
 go('design--d0a-внешняя-работа','Граница управления'),'','U9 · U10 · U11 · U12'),
 page('15 / Исследование','Что взяли из десяти проектов',
 `<div class="comparisons">${projects.map(([id,n,d,t])=>`<div>${link(id,n+icon('arrow'))}<b>${esc(n)}</b><span>${d}</span>${link('case-'+t,t,'case')}<b class="case">${esc(t)}</b></div>`).join('')}</div>`+
 band('Изучили код, тесты и документацию десяти проектов. Каждый механизм проверяем на сценариях ai-toolchain.'),
 go('adr--из-каких-примеров-взяты-механизмы','Механизмы → OpenSpec → испытания'),'','Название открывает разбор, код — испытание'),
 page('16 / Проверяемость','Что проверено и что ещё предстоит',
 `<div class="proof"><div><h3>Выполнено на снимках</h3>${[['303','существующих Python-теста прошли'],['19','парных опытов на 16 исправлениях'],['10','трасс прерванного ревью воспроизведены']].map(([a,b])=>`<div><b>${a}</b><span>${b}</span></div>`).join('')}</div>
 <div><h3>План приёмки OpenSpec</h3>${[['7','спецификаций с 39 требованиями'],['133','сценария с наблюдаемым результатом'],['55','испытаний для 58 задач реализации']].map(([a,b])=>`<div><b>${a}</b><span>${b}</span></div>`).join('')}</div></div>`+
 band('Две ограниченные модели дали 30 контрпримеров при ослаблении условий. Это не заменяет проверку работающего контроллера и реальных блокировок.'),
 go('tests','Программа испытаний'),'','На основе версии 540da9d'),
 page('17 / Внедрение','Каждая ступень — проверяемая поставка',
 rows([['Исходная точка','Сверить результат №40, журналы и актуальную main.','A'],['Квота GitHub','Сохранить причину 403, согласовать срок между клиентами, убрать повторные чтения.','B'],['Выделение CLI','Библиотека и тесты → tg-cli → gh-cli → autodev-cli → команды и миграция таймера.','M'],['Одна выдача','Сравнить решения без записи. Затем проверить восстановление, один MR autodev, CD и очистку.','C'],['Два маршрута','Отдельно принять параллельную подготовку независимых задач. Место MR общее для маршрутов autodev.','D'],['Допуск по цели','Отдельно проверить подтверждение версии, предел расходов, отзыв и критерии результата.','E']],'roadmap'),
 go('rollout--порядок-поставок','План, приёмка и откат'),'','Новые полномочия требуют отдельной приёмки'),
 page('18 / Решение для ревью','Первый шаг — сохранить срок после 403',
 intro('Начать с B1 после завершения исходной выдачи. Критерий успеха: повторная проверка Apps до срока не делает публичного запроса.')+
 `<div class="closing">${[['Граница внедрения','Один профиль ai-toolchain. Определяем порты существующих инструментов без новых адаптеров.'],['Что доказать до запуска','Остановку прежнего писателя, защиту актуальной базы и независимую сверку паузы таймера.'],['Проверка независимости','Провести внешний MR ремонта через обязательное ревью и CI при недоступном Scheduler.']].map(([a,b])=>`<div><b>${a}</b><p>${b}</p></div>`).join('')}</div>`,
 go('budget','Прочитать проект B1')+go('design','Полный RFC')+go('adr','ADR-0004'),'dark')
]
const no=n=>String(n).padStart(2,'0')
const groupMarkup=catalog.map(g=>`<section class="navgroup"><h3>${g.name}</h3>${g.docs.map(d=>link(d.key,d.title,'doclink')).join('')}</section>`).join('')
const articles=Array.from(files.values()).map(d=>{
 const heads=toc(d)
 const index=heads.length>1?`<details class="onpage"><summary>В этом документе</summary>${heads.map(h=>link(h.id,esc(h.title),'level'+h.level)).join('')}</details>`:''
 const text=d.html.replace('</h1>','</h1>'+index)
 return `<article data-key="${d.key}" id="${d.key}" hidden>${text}<div class="article-end">${link(d.key,'К началу документа ↑')}<button class="back">Вернуться к слайдам</button></div></article>`
}).join('')
const html=`<!doctype html><html lang="ru"><head>
<meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover">
<meta name="description" content="Архитектурный RFC autodev: изолированные этапы, порты инструментов и безопасное восстановление разработки.">
<title>autodev — RFC · ai-toolchain</title>
<style>${get('style.css')}</style></head>
<body>
<header>
 <a href="#s1" class="brand" aria-label="ai-toolchain · первый слайд">${brand}<b>ai-toolchain</b><i></i><span>RFC</span></a>
 <div class="modes" aria-label="Режим просмотра"><button id="present">${icon('slides')}Слайды</button><button id="read">${icon('book')}Текст RFC</button></div>
 <div class="utils">${control('print','Печать / Сохранить PDF','print')}${control('fullscreen','На весь экран','screen')}</div>
</header>
<main id="deck" aria-label="Презентация">
${slides.map((s,i)=>`<section class="slide ${s.tone}" id="s${i+1}" aria-roledescription="слайд" aria-label="${i+1} из ${slides.length}. ${s.heading}" ${i?'hidden':''}>${s.html}</section>`).join('')}
</main>
<footer>${control('contents','Содержание презентации','menu','Содержание')}
<nav class="meter" aria-label="Перейти к слайду">${slides.map((s,i)=>`<a href="#s${i+1}" aria-label="${i+1}. ${s.heading}" title="${i+1}. ${s.heading}"></a>`).join('')}</nav>
<div class="pager"><div class="count"><b id="num">01</b> / ${no(slides.length)}</div>${control('prev','Предыдущий слайд (←)','prev')}${control('next','Следующий слайд (→)','next')}</div></footer>
<aside id="readerbar" hidden><button class="back">${icon('prev')}<span>К слайду</span> <b></b></button>${control('library','Документы RFC','menu','Документы')}</aside>
<main id="reader" hidden><nav id="chapters" aria-label="Документы RFC">
<label class="search">${icon('search')}<input type="search" aria-label="Найти документ по фразе" placeholder="Поиск по текстам"></label>
<div id="noresults" hidden>Совпадений нет</div>${groupMarkup}</nav><div id="articles">${articles}</div></main>
<dialog id="toc" aria-labelledby="toc-title"><div class="dialogtop"><h2 id="toc-title">Содержание</h2>${control('close','Закрыть содержание','close')}</div>
<nav>${slides.map((s,i)=>link(`s${i+1}`,`<small>${no(i+1)}</small><span>${i?s.heading:'autodev · Обложка'}</span>${icon('chev')}`)).join('')}</nav></dialog>
<dialog id="lib"><div class="dialogtop"><h2>Документы</h2>${control('closelib','Закрыть документы','close')}</div><div id="mobilenav"></div></dialog>
<div id="live" class="visually-hidden" aria-live="polite"></div>
<noscript><style>body{display:block;overflow:auto}header,footer,.more,.onpage{display:none!important}.slide[hidden],#reader[hidden],article[hidden]{display:block!important}.slide{min-height:80vh;padding:5vw}#chapters{display:none}</style></noscript>
<script>${get('ui.js')}</script></body></html>`
const ids=Array.from(html.matchAll(/ id="([^"]+)"/g),m=>m[1])
const missing=Array.from(new Set(Array.from(html.matchAll(/href="#([^"]+)"/g),m=>m[1]).filter(x=>!ids.includes(x))))
const duplicates=ids.filter((x,i)=>ids.indexOf(x)!==i)
if(missing.length||duplicates.length)throw Error(JSON.stringify({missing,duplicates}))
if(html.includes('/Users/')||html.includes('/private/var/'))throw Error('local paths')
fs.writeFileSync(out,html+'\n')
console.log({slides:slides.length,documents:files.size,tests:testIds.length,anchors:ids.length,links:[...html.matchAll(/href="#/g)].length,bytes:Buffer.byteLength(html)})

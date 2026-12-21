import { lstatSync, readdirSync, readFileSync, realpathSync, rmSync } from 'node:fs'
import { join } from 'node:path'
import { createInterface } from 'node:readline/promises'
import { fileURLToPath } from 'node:url'

function requireDirectory(path, relative) {
  const entry = lstatSync(path)
  if (!entry.isDirectory()) {
    throw new Error(`${relative}: ожидается обычный каталог, а не файл или ссылка.`)
  }
}

async function confirmRemoval() {
  if (!process.stdin.isTTY) {
    throw new Error('Запустите task skills:project:remove в терминале для подтверждения удаления.')
  }
  const prompt = createInterface({ input: process.stdin, output: process.stderr })
  try {
    const answer = await prompt.question(
      'Удалить каталоги скиллов из lock-файла, включая локальные правки? Введите remove: ',
    )
    if (answer !== 'remove') throw new Error('Удаление отменено.')
  } finally {
    prompt.close()
  }
}

async function removeLockedSkills(taskRoot) {
  const root = realpathSync(taskRoot)
  const scriptRoot = realpathSync(fileURLToPath(new URL('../../', import.meta.url)))
  if (root !== scriptRoot || root !== realpathSync(process.cwd())) {
    throw new Error('Корень Taskfile не совпадает с проектом скрипта удаления.')
  }
  await confirmRemoval()
  const path = (relative) => join(root, relative)
  const hasEntry = (parent, name) => readdirSync(path(parent)).includes(name)

  const lockPath = path('skills-lock.json')
  if (!lstatSync(lockPath).isFile()) {
    throw new Error('skills-lock.json должен быть обычным файлом.')
  }
  const lock = JSON.parse(readFileSync(lockPath, 'utf8'))
  if (lock?.version !== 2 || !lock.skills ||
      typeof lock.skills !== 'object' || Array.isArray(lock.skills)) {
    throw new Error('Ожидается skills-lock.json версии 2 со списком скиллов.')
  }
  const names = Object.keys(lock.skills)
  if (names.some((name) => !/^[a-z0-9]+(?:-[a-z0-9]+)*$/.test(name))) {
    throw new Error('В skills-lock.json есть недопустимое имя скилла.')
  }

  if (!hasEntry('.', '.agents')) {
    console.log('Локальные скиллы из lock-файла не установлены.')
    return
  }
  requireDirectory(path('.agents'), '.agents')
  if (!hasEntry('.agents', 'skills')) {
    console.log('Локальные скиллы из lock-файла не установлены.')
    return
  }
  requireDirectory(path('.agents/skills'), '.agents/skills')

  // Validate every target before deleting any of them.
  const entries = new Set(readdirSync(path('.agents/skills')))
  const targets = names.filter((name) => entries.has(name)).map((name) => `.agents/skills/${name}`)
  for (const target of targets) requireDirectory(path(target), target)
  if (targets.length === 0) console.log('Локальные скиллы из lock-файла не установлены.')
  for (const target of targets) {
    rmSync(path(target), { recursive: true })
    console.log(`Удалён каталог ${target}.`)
  }
}

try {
  await removeLockedSkills(process.argv[2])
} catch (error) {
  console.error(error.message)
  process.exitCode = 1
}

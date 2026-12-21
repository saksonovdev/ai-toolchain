# Работа с изменением OpenSpec

Подставьте вместо `add-demo` имя своего изменения латиницей в `kebab-case`.
Для уже начатой работы найдите имя через `task spec:change:list`.

1. Создайте изменение: `task spec:change:new CHANGE=add-demo`.
2. Откройте статус: `task spec:change:status CHANGE=add-demo`. Для каждого готового
   к заполнению артефакта получите подсказку командой
   `task spec:artifact:instructions CHANGE=add-demo ARTIFACT=proposal`, подставляя
   `proposal`, `design`, `specs` или `tasks` по статусу. Для новой
   спецификации добавьте `## Purpose`: он попадёт в основную спецификацию
   при первом архивировании.
3. Получите план реализации: `task spec:artifact:instructions CHANGE=add-demo ARTIFACT=apply`.
   Выполните задачи и отмечайте их после фактической проверки.
4. Запустите `task spec:change:validate CHANGE=add-demo` и `task lint`. Первая команда
   проверяет структуру выбранного изменения, вторая — весь проект.
   Они не заменяют проверки поведения, описанные в `tasks.md`.
5. После слияния изучите `task spec:artifact:instructions CHANGE=add-demo ARTIFACT=archive`.
   Чтобы перенести требования в `openspec/specs/` и переместить изменение в
   `openspec/changes/archive/`, явно подтвердите запись командой
   `task spec:change:archive CHANGE=add-demo CONFIRM=archive`. Она не архивирует
   изменение с незаполненными артефактами или открытыми задачами.
   Проверьте получившийся diff и повторите `task lint`.

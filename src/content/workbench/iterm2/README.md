# Команда от ИИ в iTerm2: проверка перед запуском

Получите команду в Composer — поле подготовки команд iTerm2.
Проверьте подсказку модели до запуска и выведите `iterm2-demo`.

[Оглавление руководства][toc]

## Установите iTerm2 и подключите модель

1. На macOS 13 или новее скачайте [iTerm2 3.7.9][download], распакуйте
   архив и перенесите приложение в `/Applications`.
2. С разрешения администратора скачайте официальный
   [iTerm2 AI Plugin][plugin]. Распакуйте архив плагина и перенесите
   приложение из него в `/Applications`: отдельно запускать его не нужно.
3. Откройте [**Settings → General → AI → General**][settings].
   Для изменения **Consent** нужен пароль администратора. После согласия
   на использование ИИ выберите доступную модель в **AI Model**.
   Если провайдер требует ключ API, вводите его только в настройках
   провайдера. Оставьте автоматические ИИ-подсказки в Composer выключенными
   и не открывайте AI Chat: для упражнения нужна только ручная подсказка.

## Запросите команду в Composer

1. Откройте новую локальную вкладку и перейдите в пустой учебный каталог.
   Выберите [**View → Show Composer**][menu], а не **View → Auto Composer**.
   Для ручного Composer не нужна Shell Integration.
2. Перед отправкой откройте [**Settings → General → AI → Prompts**][prompts]
   и проверьте шаблон **Edit > Engage Artificial Intelligence**. Если в нём
   есть рабочие данные, вывод сессии или учётные данные (в том числе
   в подстановках), не отправляйте запрос. [Штатный шаблон 3.7.9][default-prompt]
   добавляет к запросу тип оболочки (`shell`) и сведения о системе (`uname`).
3. Введите запрос ниже в Composer. iTerm2 отправит запрос выбранной модели:
   не добавляйте ключи, рабочие данные или вывод терминала. Оставив фокус
   в Composer, нажмите `⌘Y` (**Edit → Engage Artificial Intelligence**).

```text
Предложи одну команду с /bin/echo, которая печатает iterm2-demo
отдельной строкой. Верни только команду, без пояснений.
```

## Проверьте команду перед запуском

В Composer должна быть ровно одна строка `/bin/echo iterm2-demo` без
выделения. В терминале отдельной строки `iterm2-demo` ещё нет.
Если что-то не совпадает, не запускайте команду.

Нажмите [`⇧Return`][composer] (Shift + Return). Сочетание запускает
выделенный текст, а без выделения — всё содержимое поля.
Теперь под командой в терминале должна появиться строка:

```text
iterm2-demo
```

Вернитесь к [выбору приложений](../../INDEX.md#дополнительные-приложения).

[toc]: ../../INDEX.md
[download]: https://iterm2.com/downloads.html
[plugin]: https://iterm2.com/ai-plugin.html
[settings]: https://iterm2.com/documentation-preferences-general.html
[menu]: https://iterm2.com/documentation-menu-items.html
[prompts]: https://github.com/gnachman/iTerm2/blob/v3.7.9/sources/Settings/Base.lproj/PreferencePanel.xib#L7569-L7623
[default-prompt]: https://github.com/gnachman/iTerm2/blob/v3.7.9/sources/Settings/iTermPreferences.m#L294-L298
[composer]: https://github.com/gnachman/iTerm2/blob/v3.7.9/sources/StatusBar/Components/iTermStatusBarLargeComposerViewController.m#L326-L421

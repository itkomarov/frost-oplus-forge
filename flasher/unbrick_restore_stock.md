# Восстановление стоковой прошивки MIUI V13.0.17.0.RGFRUXM на POCO C40 (`frost`)

Данная инструкция предназначена для гарантированного отката **Xiaomi POCO C40 (`frost`, чипсет JLQ JR510)** на заводскую эталонную базу **MIUI 13 (`V13.0.17.0.RGFRUXM`, Android 11, VNDK 30)** — если смартфон застрял в `FASTBOOT` / `fastbootd`, был прерван процесс разметки динамического раздела `super`, обнаружен незавершённый Virtual A/B мердж (`snapshot-update-status != none`), либо требуется подготовить чистый стоковый `vendor` перед установкой **Frost Oxygen/Realme Forge**.

> [!CAUTION]
> **ГЛАВНОЕ ПРАВИЛО БЕЗОПАСНОСТИ ДЛЯ JLQ JR510:**
> В MiFlash и заводских скриптах **ВСЕГДА** выбирайте режим **`clean all`** (`flash_all.bat` / `flash_all.sh`) и **КАТЕГОРИЧЕСКИ НИКОГДА НЕ ВЫБИРАЙТЕ `clean all and lock`** (`flash_all_lock.bat` / `flash_all_lock.sh`). На платформе JLQ JR510 нет бесплатного публичного обхода авторизации аварийного режима (EDL/BROM) — закрытие загрузчика на неродном регионе или изменённой разметке превратит плату в кирпич до обращения в АСЦ.

---

## 1. Что понадобится

1. **Заводской Fastboot-архив (`.tgz`) именно версии `V13.0.17.0.RGFRUXM`:**
   - Полное имя архива: `frost_ru_global_images_V13.0.17.0.RGFRUXM_20231106.0000.00_11.0_global_*.tgz`
   - Важно: скачивайте именно **Fastboot ROM (`.tgz`, ~3.2–3.6 ГБ)**, а не Recovery ZIP (`.zip`).
2. **Аппаратные требования USB для контроллера DWC2 (JLQ JR510):**
   - Подключайте кабель в **задний порт USB 2.0** на материнской плате (чёрный разъём) или через внешний USB 2.0 хаб. Избегайте передней панели корпуса и капризных портов USB 3.x на некоторых платах AMD без промежуточного USB 2.0 разветвителя.
3. **Android SDK Platform-Tools (`r33+`)** или утилита **XiaoMiFlash** (для Windows).

---

## 2. Перевод POCO C40 в аппаратный Bootloader Fastboot

1. Полностью выключите смартфон (если экран завис — удерживайте кнопку **Питание (Power)** 12–15 секунд до гашения подсветки).
2. Зажмите одновременно **Громкость вниз (`Vol-`) + Питание (`Power`)** и держите ~8–10 секунд до появления оранжевой/белой надписи **`FASTBOOT`** на чёрном фоне.
   - *Примечание:* если на экране светится цветной логотип `FASTBOOTD` (пользовательский режим), выполните с ПК `fastboot reboot bootloader` или снова удерживайте `Vol- + Power` 12 секунд, чтобы попасть в первичный загрузчик (`is-userspace: no`).
   - Команда `fastboot boot <img_file>` загрузчиком POCO C40 аппаратно **не поддерживается** — никогда не используйте её.

---

## 3. Полное восстановление через Windows (консоль или MiFlash)

### Вариант А — Прямой запуск `flash_all.bat` (рекомендуется, без риска случайно нажать Lock)

1. Распакуйте архив `.tgz` архиватором **7-Zip** или **WinRAR** (сначала из `.tgz` извлекается `.tar`, затем из `.tar` — папка прошивки).
2. Переместите распакованную папку в корень диска без пробелов и кириллицы, например:
   `C:\frost_V13.0.17.0\`
   *(Внутри должны лежать `flash_all.bat`, `flash_all_except_storage.bat` и подпапка `images\`.)*
3. **Удалите файл `flash_all_lock.bat`** из этой папки сразу после распаковки, чтобы исключить случайный запуск блокировки загрузчика.
4. Откройте терминал (`cmd.exe` или PowerShell) в папке с установленным `fastboot.exe` (либо скопируйте содержимое Google `platform-tools` прямо в `C:\frost_V13.0.17.0\`) и проверьте связь:
   ```bat
   fastboot devices
   fastboot getvar product
   ```
   Ответ должен содержать серийный номер и строку `product: frost`.
5. Запустите полную чистую прошивку всех заводских разделов (`super`, `boot_a/b`, `vendor_boot_a/b`, `vbmeta_a/b`, модемы и очистку `userdata`):
   ```bat
   cd /d C:\frost_V13.0.17.0
   .\flash_all.bat
   ```
6. Дождитесь завершения отправки всех sparse-блоков `super.img` (занимает 4–8 минут). После `Finished` смартфон автоматически перезагрузится в чистую MIUI `V13.0.17.0.RGFRUXM`.

### Вариант Б — Через программу XiaoMiFlash

1. Распакуйте `.tgz` -> `.tar` в `C:\frost_V13.0.17.0\`.
2. Откройте **XiaoMiFlash**, нажмите **Select** и укажите `C:\frost_V13.0.17.0`.
3. Нажмите **Refresh** — устройство отобразится в таблице.
4. **В правом нижнем углу переключите радиокнопку на `clean all`** (проверьте дважды — по умолчанию MiFlash всегда ставит опасный `clean all and lock`!).
5. Нажмите **Flash** и дождитесь статуса `success` (зелёная полоса) и перезагрузки телефона.

---

## 4. Полное восстановление через Linux

1. Распакуйте заводской архив в короткую директорию и удалите скрипт блокировки загрузчика:
   ```bash
   mkdir -p ~/frost_stock
   tar -xzf frost_ru_global_images_V13.0.17.0.RGFRUXM_*.tgz -C ~/frost_stock --strip-components=1
   rm -f ~/frost_stock/flash_all_lock.sh ~/frost_stock/flash_all_lock.bat
   ```
2. Проверьте, что телефон виден в первичном `fastboot`:
   ```bash
   fastboot getvar product
   fastboot getvar unlocked
   ```
   Убедитесь, что выводится `product: frost` и `unlocked: yes`.
3. Запустите штатный скрипт полной прошивки без блокировки:
   ```bash
   cd ~/frost_stock
   chmod +x ./flash_all.sh
   bash ./flash_all.sh
   ```

---

## 5. Быстрое оживление без полной перезаписи `super` (если сбит только `boot` / `vbmeta` или слот)

Если вы экспериментировали только с ядром (`boot.img`) или модулем, а раздел `super` в порядке:

```bash
# В режиме Bootloader Fastboot (Vol- + Power):
fastboot --disable-verity --disable-verification flash vbmeta_a images/vbmeta.img
fastboot --disable-verity --disable-verification flash vbmeta_b images/vbmeta.img
fastboot flash boot_a images/boot.img
fastboot flash boot_b images/boot.img
fastboot reboot
```

После успешной загрузки в MIUI `V13.0.17.0.RGFRUXM` (достаточно дойти до экрана первоначальной настройки MIUI) смартфон полностью готов к повторной чистой установке **Frost Oxygen/Realme Forge** через `flash_windows.ps1 --clean` или `./flash_linux.sh --clean`.

# Пошаговое руководство по аренде Linux VDS и сборке Frost Forge

Сборка полноценного порта **RealmeUI 3.0 / ColorOS 12.1 / OxygenOS 12.1** вместе с компиляцией ядра **Linux 5.4.242** требует нативного окружения Linux (`ext4`/`erofs`, символьные ссылки чувствительного к регистру rootfs, SELinux-контексты `e2fsdroid`, компилятор AOSP Clang).

Самый быстрый, чистый и дешёвый способ собрать прошивку, даже если у вас слабый домашний ноутбук на Windows — арендовать **облачный сервер с почасовой оплатой (Hourly Cloud VDS)** на 1–2 часа, собрать релизный архив на гигабитном канале сервера, скачать готовый `.zip` себе на ПК и удалить сервер.

---

## 1. Рекомендуемая конфигурация VDS

При создании виртуального сервера у любого облачного провайдера (Timeweb Cloud, Aeza, Selectel, Hetzner, VDSina, DigitalOcean, Vultr и др.) выбирайте следующие параметры:

| Параметр | Минимум | Рекомендуется (Оптимум) | Почему это важно |
| :--- | :--- | :--- | :--- |
| **Операционная система** | Ubuntu 22.04 LTS (`x86_64`) | **Ubuntu 22.04 LTS** или **24.04 LTS (`x86_64`)** | Чистый образ **без** ISPmanager/Docker/панелей. На ARM-серверах (`aarch64`) предсобранный `clang-r416183b` x86_64 не запустится! |
| **Процессор (vCPU)** | 4 ядра vCPU | **6–8 ядер vCPU** | На 8 потоках компиляция ядра с LTO/Clang занимает ~7 минут, декомпиляция/сборка `smali` и упаковка `system.img` — ещё ~8 минут. |
| **Оперативная память** | 8 ГБ (+ 8 ГБ swap) | **16 ГБ RAM** | Компоновка ядра, `baksmali`/`smali` для жирного `services.jar` и распаковка `payload.bin` активно используют ОЗУ и файловый кэш. |
| **Накопитель** | 80 ГБ SSD | **90–100 ГБ NVMe SSD** | Архивы стока + донора (~9 ГБ) + распакованные `super.img` (~18 ГБ) + исходники ядра и Clang (~8 ГБ) + `staging_system` и `dist/*.zip` (~20 ГБ) в пике занимают ~55–65 ГБ. |
| **Сеть** | 100 Мбит/с | **1 Гбит/с** | Скачивание прошивок (4–5 ГБ каждая) и тулчейна в 16 потоков через `aria2c` проходит за 1–2 минуты. |

> [!TIP]
> **Экономия бюджета**: сервер конфигурации `8 vCPU / 16 GB RAM / 100 GB NVMe` с почасовым биллингом стоит около **10–25 ₽/час** (или ~$0.15–$0.30/час). Вся процедура от создания сервера до скачивания готового архива укладывается в **40–60 минут**! Не забудьте полностью **удалить** (а не просто выключить) VDS в панели хостера после скачивания прошивки, чтобы списания прекратились.

---

## 2. Первичный вход на VDS и защита от обрыва связи (`tmux`)

Откройте **PowerShell** или **Терминал** на своём ПК и подключитесь к арендованному серверу по IP-адресу:

```bash
ssh root@<IP_ВАШЕГО_VDS>
```

Сразу запустите терминальный мультиплексор **`tmux`**, чтобы сборка гарантированно продолжилась на сервере даже в случае кратковременного разрыва вашего домашнего интернета:

```bash
apt-get update && apt-get install -y tmux git
tmux new -s frost
```

*(Если окно SSH случайно закрылось во время сборки, просто снова зайдите по `ssh root@<IP_ВАШЕГО_VDS>` и введите `tmux attach -t frost` — вы вернётесь прямо к бегущему логу сборки!)*

> [!NOTE]
> Если вы взяли бюджетный тариф с **8 ГБ ОЗУ**, перед сборкой создайте 8 ГБ swap-файла на NVMe-диске:
> ```bash
> fallocate -l 8G /swapfile && chmod 600 /swapfile && mkswap /swapfile && swapon /swapfile
> ```

---

## 3. Клонирование кухни и автонастройка окружения (`setup-vds`)

### Быстрый авто-бутстрап одной командой (рекомендуется!)
На только что созданном Ubuntu 22.04 / 24.04 VDS выполните одну команду — скрипт сам создаст 8 ГБ NVMe swap, поставит все зависимости, склонирует репозиторий и откроет интерактивную русскую TUI-панель управления внутри защищённой сессии `tmux`:

```bash
curl -fsSL https://raw.githubusercontent.com/itkomarov/frost-oplus-forge/main/vds_quickstart.sh | bash
```

### Или пошаговое клонирование вручную
Клонируйте репозиторий на диск сервера (в `/root/frost-oplus-forge` или `/opt/frost-oplus-forge`, где достаточно свободного места — проверьте через `df -h`):

```bash
cd /root
git clone https://github.com/itkomarov/frost-oplus-forge.git
cd frost-oplus-forge
chmod +x forge.sh
```

Запустите автоматическую установку всех системных пакетов и утилит для работы с образами Android:

```bash
./forge.sh setup-vds
```

Что делает `setup-vds`:
- Устанавливает `openjdk-17-jdk-headless`, `python3`, `aria2`, `bc`, `bison`, `flex`, `libssl-dev`, `libelf-dev`, `lz4`, `zstd`, `erofs-utils`, `android-sdk-libsparse-utils` (`simg2img`/`img2simg`), `e2fsprogs`, `apktool`, `smali`, `aapt`/`aapt2`, `apksigner`, `zipalign`, `shellcheck`.
- Устанавливает в локальный каталог `toolchain/bin/` автономные бинарники `payload-dumper-go`, `lpunpack`/`lpmake`, `magiskboot` и `e2fsdroid`.

Убедитесь, что все скрипты, конфиги и тесты репозитория в полном порядке:

```bash
./forge.sh verify
```

> [!TIP]
> **Интерактивная русская панель управления на VDS**: если не хочется вводить длинные флаги вручную, вы можете управлять подготовкой сервера, проверкой архива донора (`python3 tools/verify_donor.py <путь_к_донору.zip>`), сборкой и раздачей готового `.zip` через наглядное терминальное меню:
> ```bash
> python3 tools/frost_tui.py
> ```

---

## 4. Подготовка архивов донора (`--donor`) и стока (`--stock`)

Для полной сборки конвейеру нужны два исходных архива (подробный список совместимых моделей и версий см. в **[docs/DONOR_GUIDE_RU.md](DONOR_GUIDE_RU.md)**):
1. **Стоковая прошивка POCO C40**: `frost_ru_global_images_V13.0.17.0.RGFRUXM_..._11.0_...tgz` (Fastboot `.tgz` или Recovery `.zip` строго версии `V13.0.17.0.RGFRUXM`).
2. **Донорская прошивка Oplus Android 12**: Full OTA `.zip` (содержащий `payload.bin`) от RealmeUI 3.0 (`RMX3363` / `RMX3392`), ColorOS 12.1 или OxygenOS 12.1 (`KB2005` / `LE2101`).

### Вариант А (самый быстрый): передача прямых URL-ссылок
Если у вас есть прямые HTTP/HTTPS-ссылки на архивы с зеркал прошивок, качать их на домашний ПК не нужно — передайте URL напрямую в `--donor` и `--stock` (или скачайте заранее в папку `downloads/` на самом VDS с помощью `aria2c -x16 -s16 -d downloads "<URL>"`).

### Вариант Б: загрузка уже скачанных архивов со своего ПК на VDS
Если архивы уже лежат на вашем компьютере с Windows, создайте папку `downloads` на VDS (`mkdir -p /root/frost-oplus-forge/downloads`) и отправьте файлы из локального окна **PowerShell** (на вашем ПК, не внутри VDS):

```powershell
scp "D:\Firmwares\RMX3363_11.C.12_OTA.zip" root@<IP_ВАШЕГО_VDS>:/root/frost-oplus-forge/downloads/
scp "D:\Firmwares\frost_ru_global_images_V13.0.17.0.RGFRUXM.tgz" root@<IP_ВАШЕГО_VDS>:/root/frost-oplus-forge/downloads/
```

---

## 5. Запуск полной сборки (`./forge.sh all`)

Вернитесь в сессию `tmux` на VDS и запустите полный автоматический конвейер:

```bash
./forge.sh all \
  --profile realmeui3_max \
  --donor downloads/RMX3363_11.C.12_OTA.zip \
  --stock downloads/frost_ru_global_images_V13.0.17.0.RGFRUXM.tgz \
  --jobs "$(nproc)"
```

*(Доступные профили `--profile`: **`realmeui3_max`** — максимум фишек RealmeUI 3.0; **`coloros12_full`** — полный ColorOS 12.1; **`oxygenos12_clean`** — чистый и лёгкий OxygenOS 12.1.)*

### Этапы, которые `forge.sh all` выполнит автоматически:
1. **`fetch`** — проверка и распаковка стокового `super.img` + `boot.img` (`work/stock_frost`) и донорского `payload.bin` / `erofs` / `ext4` (`work/donor_oplus`) с сохранением таблицы прав `fs_config` и контекстов SELinux `file_contexts`.
2. **`kernel`** — клонирование `frost-r-oss` (`Linux 5.4.242`), интеграция **KernelSU-Next** + **SUSFS v2.4.0** + аппаратных патчей JR510 (`0001..0003`), загрузка AOSP `clang-r416183b` и компиляция `out/kernel/Image.gz` + `out/kernel/AnyKernel3-frost-ksu.zip`.
3. **`hal-pack`** — сборка пакета драйверных фиксов `frost` (исправленный `libhubconnection-flush-fixed.so`, Bluetooth audio policy, keylayout сканера отпечатка, `init.frost.fixes.rc`, `init.frost.oplus_mounts.rc`, SELinux CIL и блобы `IMS/VoLTE` + `FM`).
4. **`port-rom`** — сплющивание разделов `system` + `system_ext` + `product` + всех 9 разделов Oplus `my_*` в единый System-as-Root каталог `work/staging_system`, проброс моста `VNDK 30` (`com.android.vndk.v30.apex`) и наложение `hal-pack`.
5. **`smali-patch`** — декомпиляция `framework.jar`, `services.jar` и `OplusSystemUI.apk`, внедрение байткод-патчей (отключение тяжёлого QS-блюра, снятие проверок подписи APK/даунгрейда, убийство телеметрии Oplus, фикс `LockSettings` под `VNDK 30`) и обратная сборка с выравниванием `zipalign`.
6. **`tuning` + `media-dsp` + `connectivity` + `power-thermal` + `gaming` + `stealth`** — калибровка PSI LMKD и ZRAM 2.5 ГБ (`lz4`) под 4 ГБ ОЗУ, настройки Mali-G52, Cortex-A55 ART, аппаратных видеокодеков 1080p60, звука `sia81xx`, стека `TCP BBR + fq` + VoLTE РФ/СНГ, быстрой зарядки 18 Вт (`sgm4154x` + Deep Doze), демона `frost-gamed`, стелс-модуля SUSFS v2.4.0 и удаление ~80+ мусорных пакетов.
7. **`custom-mods` + `ui-pack`** — внедрение XML-разблокировок 90 флагманских функций Oplus, компиляция статических RRO-оверлеев (`FrostFrameworkOverlay`, `FrostSystemUIOverlay`), генерация 60fps Cyber-Neon `bootanimation.zip` + звуков UI и упаковка модуля **Frost Control Center WebUI** для KernelSU-Next.
8. **`repack`** — перепаковка `out/boot.img` (Boot Header v3, `lz4_legacy` ramdisk), генерация `out/vbmeta.img` (`AVB0`, `flags=0x03`) и сборка сжатого sparse-образа `out/system.img` с точными SELinux-метками через `mke2fs` + `e2fsdroid` + `resize2fs -M` + `img2simg`.
9. **`package`** — формирование готового релизного Fastbootd ZIP-архива **и** прошиваемого TWRP/OrangeFox ZIP-архива в папке **`dist/`** вместе с `flash_windows.ps1`, `flash_linux.sh`, инструкцией восстановления и `SHA256SUMS.txt`.

### Полезные команды поэтапного запуска и ускорение за счёт готового ядра (`--skip-kernel`)
Если вы скачали предсобранное ядро из GitHub Releases одной командой (`python3 tools/download_prebuilt_kernel.py`) или ядро уже лежит в `out/kernel/Image.gz`, добавьте флаг `--skip-kernel` (экономит ~10 минут аренды VDS!):

```bash
python3 tools/download_prebuilt_kernel.py
./forge.sh all \
  --skip-kernel \
  --profile oxygenos12_clean \
  --donor downloads/KB2005_11.C.36_OTA.zip \
  --stock downloads/frost_ru_global_images_V13.0.17.0.RGFRUXM.tgz
```

Любую стадию можно перезапустить отдельно (`./forge.sh tuning`, `./forge.sh custom-mods`, `./forge.sh repack`, `./forge.sh package`).

---

## 6. Скачивание готового архива `dist/*.zip` с VDS на домашний ПК

Проверьте содержимое папки `dist/` на VDS:

```bash
ls -lh /root/frost-oplus-forge/dist/
cat /root/frost-oplus-forge/dist/*/SHA256SUMS.txt 2>/dev/null || ls -lh /root/frost-oplus-forge/dist/*.zip
```

### Способ 1: Скачивание по `scp` (рекомендуется, шифрованный канал SSH)
На **своём ПК** откройте PowerShell / терминал и выполните:

```powershell
mkdir C:\FrostRelease -Force
scp "root@<IP_ВАШЕГО_VDS>:/root/frost-oplus-forge/dist/*.zip" C:\FrostRelease\
```

### Способ 2: Скачивание через встроенный HTTP-сервер Python (браузером или менеджером закачек)
Если удобнее скачать файл браузером или многопоточным загрузчиком:

1. На **VDS** запустите раздачу каталога `dist/` на локальном интерфейсе:
   ```bash
   python3 -m http.server 8080 --bind 127.0.0.1 --directory /root/frost-oplus-forge/dist
   ```
2. На **своём ПК** пробросьте безопасный SSH-туннель (даже не нужно открывать порты в файрволе сервера!):
   ```powershell
   ssh -N -L 8080:127.0.0.1:8080 root@<IP_ВАШЕГО_VDS>
   ```
3. Откройте в браузере на своём ПК адрес **`http://127.0.0.1:8080/`** и скачайте `.zip`-архив прошивки.

*(Если хотите раздать напрямую по внешнему IP сервера без туннеля: запустите `ufw allow 8080/tcp` и `python3 -m http.server 8080 --directory /root/frost-oplus-forge/dist`, скачайте файл по `http://<IP_ВАШЕГО_VDS>:8080/`, и сразу после скачивания остановите сервер `Ctrl+C`.)*

После того как архив скачан и успешно открывается локальным архиватором (7-Zip / проводник Windows) без ошибок CRC — **можете смело удалять арендованный VDS в панели провайдера**.

---

## 7. Бесплатная сборка ТОЛЬКО ядра через GitHub Actions (без VDS!)

Если вам нужно только свежее кастомное ядро **Linux 5.4.242 + KernelSU-Next + SUSFS v2.4.0 + фиксы JR510** (в виде прошиваемого архива `AnyKernel3-frost-ksu.zip` и `Image.gz`), арендовать VDS вообще не требуется — GitHub соберёт его на своих серверах `ubuntu-22.04` абсолютно бесплатно!

1. Репозиторий проекта уже подключён к GitHub: **`https://github.com/itkomarov/frost-oplus-forge`**.
2. Откройте вкладку **Actions** вашего репозитория на GitHub.
3. В левом меню выберите workflow **Build Frost Kernel** (`.github/workflows/build-kernel.yml`).
4. Нажмите кнопку **Run workflow** -> **Run workflow**.
5. Через ~8–12 минут откройте завершившийся запуск и скачайте внизу страницы блок **Artifacts**:
   - `AnyKernel3-frost-ksu.zip` — готовый архив ядра с KernelSU-Next и SUSFS (с патчем `mount_apex`, исключающим зависание `losetup` в TWRP на `frost`).
   - `Image.gz` — сжатый образ ядра (его можно положить в `out/kernel/Image.gz` на VDS и запускать `./forge.sh all --skip-kernel`, экономя время аренды сервера!).
   - `SHA256SUMS.txt` — контрольные суммы артефактов.

---

Готовый архив скачан? Переходите к инструкции по безопасной прошивке и настройке KernelSU-Next: **[docs/FLASHING_AND_KSU_RU.md](FLASHING_AND_KSU_RU.md)**.

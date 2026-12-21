# FROST OXYGEN/REALME FORGE — POCO C40 (`frost` / JLQ JR510)

**Автоматизированный конвейер сборки портов RealmeUI 3.0 / OxygenOS 12.1 / ColorOS 12.1 (Android 12) и ядра Linux 5.4.242 (KernelSU-Next + SUSFS v2.4.0) для Xiaomi POCO C40 (`frost`, 4/64 ГБ)**

---

## О проекте

**Frost Oxygen/Realme Forge** — специализированная инженерная кухня под арендованный Linux VDS (Ubuntu 22.04 / 24.04 x86_64), превращающая бюджетный **Xiaomi POCO C40 (`frost`)** на редком чипсете **JLQ JR510** в быстрый, автономный и максимально кастомизируемый аппарат со стабильными **60 FPS** и чистым ядерным рутом.

В отличие от универсальных Treble GSI-сборок, которые на JR510 страдают от вечного жора батареи из-за зависшего HAL датчиков, заиканий интерфейса из-за Kawase-размытия на одноядерном Mali-G52 MC1, отвала Bluetooth-аудио, паник ядра по USB и нехватки места в разделе `super`, **Frost Forge** собирает монолитный, дедуплицированный образ `system.img`, сохраняя нетронутым родной раздел `vendor` от стоковой прошивки **`V13.0.17.0.RGFRUXM`** и закрывая все аппаратные болячки платформы на пяти уровнях: **Ядро -> HAL/Драйверы -> Графика Mali-G52 -> Память 4 ГБ/ART -> Байткод Smali и RRO**.

---

## Сводная архитектура целевой платформы

| Компонент | Спецификация POCO C40 (`frost`) и контракт Frost Forge |
| :--- | :--- |
| **Устройство и модели** | Xiaomi POCO C40 (`frost` / `220333QPG` / `220333QPI` / `220333QL`) |
| **Процессор (SoC)** | **JLQ JR510** (`aarch64`, 4x Cortex-A55 @ 2.0 ГГц + 4x Cortex-A55 @ 1.5 ГГц) |
| **Графика (GPU)** | **ARM Mali-G52 MC1** (Bifrost, модуль `mali_kbase.ko` в `vendor_boot`, KABI `5.4.219`) |
| **Память и накопитель** | **4 ГБ LPDDR4x** + **2.5 ГБ ZRAM (`lz4`)** / **64 ГБ eMMC 5.1** |
| **Дисплей и питание** | 6.71" IPS `720x1650` (`320 dpi`, `60 Гц`, 11-бит подсветка `0..2047`), АКБ **6000 мА·ч** (`sgm4154x`) |
| **Опорный сток (Vendor)** | MIUI 13 Android 11 (`R`, **VNDK 30**), строго сборка **`V13.0.17.0.RGFRUXM`** (`vendor_a/b` не перезаписывается) |
| **Ядро** | `MiCode/Xiaomi_Kernel_OpenSource` (`frost-r-oss`, **Linux 5.4.242**), компилятор AOSP `clang-r416183b`, 100% KABI-совместимость со стоковыми `.ko` |
| **Root и скрытие** | **KernelSU-Next** (`CONFIG_KSU_MANUAL_HOOK=y`, менеджер `v3.4.2`) + **SUSFS v2.4.0** + встроенный **Frost Control Center WebUI** |
| **Целевые оболочки** | **RealmeUI 3.0** (`realmeui3_max`) / **ColorOS 12.1** (`coloros12_full`) / **OxygenOS 12.1** (`oxygenos12_clean`) — Android 12 (`SDK 31`) |
| **Геометрия `super.img`** | A/B + Virtual A/B, общий размер `9,797,894,144` байт (~9.12 ГБ), бюджет слота `4.65 ГБ`, сплющенный SAS `system.img` `<= 3.75 ГБ` (`ext4`) |
| **Протокол прошивки** | Boot Header v3 (`lz4_legacy`), **запрет `fastboot boot`** (ограничение бутлоадера JR510), запись `system` в `fastbootd` чанками **`-S 4M`**, AVB `vbmeta` `flags=0x03` |

---

## Почему стоковая MIUI и обычные GSI тормозят на JR510 — и что исправлено здесь

### 1. Ядро Linux 5.4.242 (`kernel/`)
- **Сохранение KABI `5.4.219` под модули `vendor_boot`**: включены `CONFIG_SHADOW_CALL_STACK=y` и `CONFIG_SHADOW_CALL_STACK_VMAP=y` без нарушения раскладки ядерных структур, благодаря чему проприетарные модули `mali_kbase.ko` (GPU), `jlq_ion_heaps_dlkm.ko` (ION-аллокатор) и `qca_cld3_wlan.ko` (Wi-Fi) загружаются без ошибок CRC/vermagic.
- **Фикс паники ядра DWC2 USB FunctionFS**: патч `drivers/usb/dwc2/gadget.c` выставляет `quirk_ep_out_aligned_size` при активном Descriptor DMA, предотвращая переполнение slab-буфера и спонтанные перезагрузки при передаче коротких пакетов по ADB/MTP.
- **Фикс Use-After-Free в аудиоподсистеме APR/Q6ASM**: добавлена защита `SRCU` в `drivers/soc/jlq/audio-kernel/ipc/apr.c`, порт-ориентированная дерегистрация `apr_deregister_port` в `q6asm.c`, корректная маршрутизация `FM / VoIP` в `msm-pcm-routing-v2.c` и защита от разыменования `NULL` в драйвере усилителя `sia81xx`.
- **Исправление CPU Cooling и Wi-Fi `icnss2`**: корректная регистрация и освобождение `cpufreq_cooling` при hotplug кластеров (`cpufreq.c`), устраняющая утечки и троттлинг.
- **Сетевой и компрессионный стек**: алгоритм **TCP BBR** + планировщик пакетов **FQ** по умолчанию, аппаратно-дружелюбные кодеки ZRAM (`LZ4`, `LZ4HC`, `ZSTD`).
- **KernelSU-Next + SUSFS v2.4.0**: прямые ручные хуки (`CONFIG_KSU_MANUAL_HOOK=y`) в `fs/exec.c`, `fs/open.c`, `fs/read_write.c`, `fs/stat.c` и `drivers/input/input.c` (нулевые накладные расходы в отличие от `kprobes`), поддержка `overlayfs` / `tmpfs xattr` для метамодулей и полное отключение спама SUSFS в лог ядра (`# CONFIG_KSU_SUSFS_ENABLE_LOG is not set`).

### 2. Аппаратные HAL-фиксы POCO C40 (`device/frost/`)
- **Убийство вечного Wakelock'а сенсор-хаба (Deep Sleep Fix)**: стоковая библиотека `/vendor/lib64/libhubconnection.so` (`a18bb566...`) на кастомных прошивках бесконечно спамит `flush`-запросами и не даёт процессору уснуть. Скрипт `frost-early-hal.sh` на этапе `post-fs-data` проверяет контрольные суммы, монтирует исправленную библиотеку `libhubconnection-flush-fixed.so` (`63713863...`) с контекстом `u:object_r:vendor_file:s0` и перезапускает `vendor.sensors-hal-2-1`.
- **Восстановление Bluetooth-аудио (A2DP + гарнитура)**: автоматическая генерация и bind-mount исправленного `bluetooth_qti_audio_policy_configuration.xml` (`name="bluetooth_qti"` -> `name="bluetooth"`) с контекстом `u:object_r:vendor_configs_file:s0`.
- **Подавление фантомных нажатий сканера отпечатка (`uinput-fpc`)**: раскладка `Vendor_0666_Product_0888.kl` блокирует паразитные события D-Pad / `DPAD_CENTER` при касании заднего сканера после разблокировки, не затрагивая работу Biometric HAL.
- **Отключение фонового убийцы eMMC-памяти**: `init.frost.fixes.rc` принудительно останавливает стоковые отладочные сервисы `vendor.tcpdump` и непрерывный дисковый `vendor logcat`, освобождая полосу пропускания eMMC 5.1 и CPU.
- **11-битная яркость (`2047` уровней), фикс `CneApp` и VoLTE/FM**: автоконфигурация `persist.sys.qcom-brightness=2047`, выдача `INTERACT_ACROSS_USERS` проверенному `CneApp.apk` (`ed8a1c8a...`) против циклических крашей и автоматический перенос блобов `IMS/VoLTE` и `fm_helium.so` из стока.

### 3. Ускорение графики Mali-G52 MC1 и отключение тяжёлого блюра (`tuning/` + `patches/smali/`)
- Одноядерный GPU **Mali-G52 MC1** физически задыхается на многопроходном Гауссовом/Kawase-размытии фона шторки и окон Android 12, роняя фреймрейт до 20–30 FPS.
- Комплекс вырезает тяжёлый блюр сразу в двух местах: через системные свойства SurfaceFlinger (`ro.surface_flinger.supports_background_blur=0`, `persist.sys.sf.disable_blurs=1`, `debug.sf.blurs_are_expensive=1`) и прямо в байткоде `OplusSystemUI.apk` (`BlurUtils->supportsBlursOnWindows()Z` возвращает `0`), оставляя стильную полупрозрачную тонировку Oplus при **стабильных 60 FPS**.
- Включены `skiaglthreaded`, `debug.sf.latch_unsignaled=1`, точные смещения фаз VSync (`2 мс / 6 мс`) и повышенная частота опроса окна касаний (`180 событий/сек`).

### 4. Калибровка под 4 ГБ ОЗУ, ядра Cortex-A55 и eMMC 5.1 (`tuning/`)
- **ZRAM 2.5 ГБ на алгоритме `lz4`** (`swappiness=100`, `page-cluster=0`) — мгновенная распаковка страниц без перегрева слабых ядер Cortex-A55.
- **PSI LMKD под 4 ГБ RAM** (`psi_partial_stall_ms=70`, `psi_complete_stall_ms=700`, `thrashing_limit=30`, `extra_free_kbytes=24576`, лимит до 20 фоновых процессов без постоянных перезагрузок мессенджеров и браузера).
- **Инструкции Cortex-A55 для ART/Dalvik** (`dalvik.vm.isa.arm64.variant=cortex-a55`, куча `256m / 512m`, компиляция `speed-profile`), агрессивный отклик `schedutil` (`up_rate_limit_us=500`), буст активного приложения `uclamp.min=15%` и настройка очередей `mmcblk0` (`read_ahead_kb=256`, `rq_affinity=2`, `iostats=0`).
- **Умный деблоат (~80+ целей)**: вычищены китайские сервисы HeyTap Cloud/Browser/Market/Pictorial, фоновая аналитика Oplus DCS/OBrain/KeKe/LogKit и мёртвые аппы от чужих чипсетов при 100% сохранении Лаунчера, Smart Sidebar, Игрового пространства HyperBoost, Тем, Гибких окон и Omoji.

### 5. Oplus SAS-кухня, патчинг Dalvik/Smali и максимум кастомизации (`kitchen/`, `patches/smali/`, `customizations/`)
- **Сплющивание Oplus `my_*` в бюджет `super` POCO C40**: все 9 фирменных разделов Oplus (`my_product`, `my_stock`, `my_heytap`, `my_region`, `my_bigball`, `my_manifest`, `my_carrier`, `my_company`, `my_engineering`) + `product` + `system_ext` объединяются внутри `system.img` и пробрасываются в `/mnt/vendor/my_*` через `init.frost.oplus_mounts.rc` и SELinux CIL-правила, а мост `com.android.vndk.v30.apex` связывает Android 12 (`SDK 31`) со стоковым вендором Android 11 (`VNDK 30`).
- **Байткод-патчер `framework.jar` и `services.jar`**: отключение жёсткой проверки подписи APK v2+ и `StrictJarVerifier`, разрешение даунгрейда системных пакетов/тем, блокировка фоновых wakelock'ов телеметрии Oplus и защита `LockSettingsService` на `VNDK 30` Gatekeeper.
- **Флагманские фишки + Frost Control Center WebUI**: разблокированы Smart Sidebar, Гибкие окна, Pro Gamer / HyperBoost HUD, Omoji, формы тайлов QS, Monet, Edge Lighting, клонирование любых приложений; вшиты статические RRO под каплевидный вырез `frost` (`49px`) и честный профиль батареи **6000 мА·ч**, а также модуль **Frost Control Center** с графической веб-панелью внутри менеджера KernelSU-Next.

### 6. Мультимедиа, Связь, Игровой движок, Быстрая зарядка 18 Вт и Стелс SUSFS
- **Аппаратные кодеки, Звук `sia81xx` и Camera2 (`media_dsp/`)**: мост `CCodec`/`OMX` для плавного 1080p60 видео без софтверного троттлинга CPU, безопасный конфиг аудиоэффектов под усилитель `sia81xx` (25 шагов громкости, Bluetooth SBC-HD/AAC/aptX/LDAC) и совместимость `Camera2 HAL3` (13 МП + 2 МП + 5 МП).
- **Низкий пинг BBR, быстрый GPS и VoLTE РФ/СНГ (`connectivity/`)**: `sysctl`-профиль `TCP BBR + fq` (`tcp_fastopen=3`, `tcp_notsent_lowat=16384`), ускоренный захват спутников GPS/ГЛОНАСС (`gps_debug.conf`) и преднастроенные профили Internet + IMS VoLTE APN для операторов России и Казахстана (**МТС, МегаФон, Yota, Билайн, Tele2/T2, Kcell/Activ, Altel**).
- **Контроллер зарядки 18 Вт + АКБ 6000 мА·ч + Deep Doze (`power_thermal/`)**: прямое управление током контроллера `sgm4154x` / `sd7601` и топливомера `sh366101` по термодатчикам JLQ `tsens` (вместо несовместимого Oplus VOOC), опция ограничения заряда до 80% и глубокий сон `Deep Doze` (~0.5% расхода за ночь).
- **Игровой демон `frost-gamed` (`gaming_engine/`)**: автоматическое распознавание запуска игр (PUBG, Standoff 2, CoD Mobile, MLBB, Genshin и др.), буст кластера `policy4` (2.0 ГГц) и GPU Mali-G52, привязка прерываний тачскрина Novatek `nt36xxx` к быстрому ядру и очистка страничного кэша.
- **Стелс-защита банков и Mir Pay (`security_spoof/`)**: спуфинг статуса загрузчика (`verifiedbootstate=green`), релизного отпечатка `V13.0.17.0.RGFRUXM` и строки ядра `5.4.219-qgki` через ядерные хуки **SUSFS v2.4.0** (`frost_stealth_guard.zip`).
- **Визуальный Cyber-GT пакет (`themes_and_ui/`) + TUI и EFS-бэкапы (`tools/`, `ota_recovery/`)**: генератор 60 FPS бут-анимации `720x1650` и низколатентных звуков интерфейса на чистом Python, интерактивная русская панель управления VDS `tools/frost_tui.py`, анализатор доноров `tools/verify_donor.py`, ADB-бенчмарк `tools/bench_frost_adb.py`, скрипты резервного копирования IMEI/EFS и сборщик установочного архива под TWRP/OrangeFox.

---

## Быстрый старт (сборка на Linux VDS за 4 шага)

> Для полной сборки ROM требуется сервер **Ubuntu 22.04 / 24.04 x86_64** (рекомендуется 4–8 vCPU, 16 ГБ RAM, 80–100 ГБ NVMe SSD). Подробная инструкция: [docs/VDS_BUILD_GUIDE_RU.md](docs/VDS_BUILD_GUIDE_RU.md).

```bash
# Вариант А (1 команда на свежем Ubuntu 22.04/24.04 VDS — поднимает 8 ГБ swap, ставит тулчейн и открывает русскую TUI-панель в tmux):
curl -fsSL https://raw.githubusercontent.com/itkomarov/frost-oplus-forge/main/vds_quickstart.sh | bash

# Вариант Б (пошаговый CLI-конвейер вручную):
git clone https://github.com/itkomarov/frost-oplus-forge.git
cd frost-oplus-forge
chmod +x forge.sh

# 2. Автоматическая установка всех пакетов Ubuntu и утилит Android-образов
./forge.sh setup-vds

# 3. Проверка целостности репозитория, патчей, схем и модулей (работает на Linux и Windows)
./forge.sh verify

# 4. Полный конвейер сборки (скачивание/распаковка -> ядро -> HAL -> порт -> Smali -> тюнинг -> DSP/Сеть/Питание/Игры/Stealth/UI -> ZIP + TWRP ZIP)
./forge.sh all \
  --profile realmeui3_max \
  --donor /path/or/url/to/RMX3363_RealmeUI3_FullOTA.zip \
  --stock /path/or/url/to/frost_ru_global_images_V13.0.17.0.RGFRUXM.tgz \
  --jobs "$(nproc)"
```

По завершении готовый к прошивке релизный архив со скриптами под Windows (`flash_windows.ps1`) и Linux (`flash_linux.sh`), образами `system.img`, `boot.img`, `vbmeta.img`, `AnyKernel3-frost-ksu.zip` и `SHA256SUMS.txt` появится в каталоге **`dist/`**.

---

## Карта репозитория

```text
frost-oplus-forge/
├── forge.sh                        # Главный CLI-оркестратор конвейера сборки и проверки
├── vds_quickstart.sh               # 1-командный бутстрап свежего VDS (8 ГБ swap + tmux + TUI)
├── Dockerfile.vds & Makefile       # Воспроизводимая сборка в Ubuntu 22.04 контейнере и шорткаты make
├── ARCHITECTURE.md                 # Архитектурный контракт модулей и параметров железа frost
├── configs/
│   ├── frost.env                   # Мастер-конфиг железа JR510, коммитов ядра/Clang и SHA-256 блобов
│   └── partitions_frost.json       # Схема разделов super.img (A/B VAB) и карта слияния Oplus my_*
├── lib/
│   ├── common.sh                   # Общая библиотека логирования, проверок SHA-256 и загрузок для VDS
│   └── python_common.py            # Парсер prop/env, генератор LF-файлов и реестр FsMetadataRegistry
├── kernel/
│   ├── configs/                    # Фрагменты KSU-Next + SUSFS v2.4.0 и KABI-безопасного тюнинга JR510
│   ├── patches/                    # Патчи 0001..0003 (KernelSU-Next, SUSFS, DWC2 USB, APR Audio, CPUFreq)
│   ├── anykernel/anykernel.sh      # Установщик AnyKernel3 под Boot Header v3 (A/B) для POCO C40
│   ├── build_kernel.sh             # Автономная сборка Linux 5.4.242 через AOSP clang-r416183b
│   └── repack_boot.sh              # Перепаковка стокового boot.img с сохранением lz4_legacy ramdisk
├── device/frost/
│   ├── blobs/sensors/              # Пропатченный libhubconnection-flush-fixed.so (фикс жора в простое)
│   ├── bin/                        # Скрипты ранней подмены HAL сенсоров/BT и прав CneApp
│   ├── init/                       # Init RC-скрипты фиксов JR510 и bind-монтирования /mnt/vendor/my_*
│   ├── keylayout/                  # Подавление фантомных нажатий сканера uinput-fpc
│   ├── sepolicy/ & vintf/ & ims/   # SELinux CIL-правила, VINTF-матрица и манифесты блобов VoLTE/FM
│   └── hal/build_hal_pack.sh       # Сборщик аппаратного оверлея HAL под сток V13.0.17.0.RGFRUXM
├── kitchen/
│   ├── profiles/                   # JSON-профили портов: realmeui3_max, coloros12_full, oxygenos12_clean
│   ├── setup_vds.sh                # Установка зависимостей Ubuntu 22.04/24.04 и тулчейна образов
│   ├── fetch_sources.sh            # Загрузка и верификация архивов донора и стока
│   ├── unpack_firmware.py          # Универсальный распаковщик payload.bin / super.img / erofs / ext4
│   ├── port_oplus.py               # Сплющивание разделов Oplus в SAS system и мост SDK 31 -> VNDK 30
│   └── repack_images.sh            # Слияние SELinux/fs_config и сборка sparse ext4 system.img
├── patches/smali/
│   ├── rules/                      # Детерминированные правила патчинга framework, services и SystemUI
│   └── patch_framework.py          # Автономный движок baksmali/smali + встроенный self-test
├── tuning/
│   ├── ram_4gb/                    # Конфигурация PSI LMKD и ZRAM 2.5 ГБ (lz4)
│   ├── gpu_mali_g52/               # Ускорение SurfaceFlinger / HWUI и отключение Kawase-блюра
│   ├── cpu_jr510/ & dalvik/        # Настройки планировщика schedutil, I/O eMMC и ART под Cortex-A55
│   ├── debloat/                    # Выверенный список удаления китайского/фонового мусора Oplus
│   └── apply_tuning.py             # Применение всех оптимизаций на staging rootfs
├── customizations/
│   ├── oplus_features/             # XML-разблокировка флагманских функций RealmeUI 3.0 / OOS 12.1
│   ├── overlays/                   # Исходники и сборщик статических RRO (вырез экрана, АКБ 6000 мА·ч)
│   ├── ksu_modules/                # Исходники модуля Frost Control Center с интерактивным WebUI
│   └── inject_customizations.py    # Инжектор XML-фич, RRO и ZIP-модуля KernelSU в прошивку
├── themes_and_ui/                  # Генератор 60fps бут-анимации 720x1650, звуков UI и пресетов 0.5x
├── media_dsp/                      # Мост аппаратных кодеков 1080p60, звук sia81xx и Camera2 HAL3
├── connectivity/                   # TCP BBR + fq sysctl, быстрый GPS/ГЛОНАСС и VoLTE APN РФ/СНГ
├── power_thermal/                  # Контроллер 18W зарядки sgm4154x (6000 мА·ч) и профиль Deep Doze
├── gaming_engine/                  # Демон frost-gamed: буст CPU/Mali-G52 и привязка IRQ тача nt36xxx
├── security_spoof/                 # Стелс-модуль SUSFS v2.4.0 (Mir Pay / банки / зелёный Verified Boot)
├── ota_recovery/                   # Бэкап разделов IMEI/EFS (modemst1/2, fsg) и сборщик TWRP/OFox ZIP
├── tools/                          # Русская TUI-панель VDS, предпроверка донора и ADB-бенчмарк телефона
├── flasher/
│   ├── vbmeta/make_vbmeta.py       # Генератор чистого AVB 2.0 vbmeta.img (flags=0x03) на чистом Python
│   ├── flash_windows.ps1           # Безопасный прошивальщик под Windows (fastbootd, -S 4M, ретраи USB)
│   ├── flash_linux.sh              # Безопасный прошивальщик под Linux
│   ├── unbrick_restore_stock.md    # Инструкция экстренного отката на стоковую MIUI 13
│   └── package_release.py          # Финальный упаковщик релизного архива и SHA256SUMS.txt
├── .github/workflows/
│   ├── build-kernel.yml            # Бесплатная облачная сборка ядра и AnyKernel3 в GitHub Actions
│   └── verify-forge.yml            # Автоматический CI-контроль тестов и синтаксиса при каждом пуше
├── tests/
│   ├── run_all_checks.py           # Кроссплатформенный раннер статических и интеграционных проверок
│   └── test_forge_suite.py         # Полный набор unittest-проверок (LF/BOM, AST, патчи, dry-run стадий)
└── docs/
    ├── VDS_BUILD_GUIDE_RU.md       # Пошаговый мануал по аренде VDS, сборке ROM и выгрузке архива
    ├── DONOR_GUIDE_RU.md           # Гид по выбору между RealmeUI 3 / ColorOS 12 / OOS 12 и поиску доноров
    └── FLASHING_AND_KSU_RU.md      # Инструкция по прошивке POCO C40, KernelSU-Next и панели WebUI
```

---

## Документация (на русском языке)

1. **[Руководство по аренде Linux VDS и сборке прошивки](docs/VDS_BUILD_GUIDE_RU.md)** — какие параметры сервера выбрать за копейки с почасовой оплатой, как запустить сборку в `tmux`, забрать готовый `.zip` на ПК и как собрать ядро бесплатно через GitHub Actions.
2. **[Гид по выбору профиля и прошивок-доноров](docs/DONOR_GUIDE_RU.md)** — детальное сравнение `realmeui3_max`, `coloros12_full` и `oxygenos12_clean`, точные модели доноров (`RMX3363`, `RMX3392`, `KB2005` и др.) и требования к стоку `V13.0.17.0.RGFRUXM`.
3. **[Инструкция по прошивке POCO C40, KernelSU-Next и Frost Control Center WebUI](docs/FLASHING_AND_KSU_RU.md)** — проверка вендора перед стартом, запуск `flash_windows.ps1`, почему на JR510 категорически нельзя вызывать `fastboot boot`, нюансы драйверов `fastbootd`, установка менеджера `KernelSU-Next v3.4.2` и управление телефоном через встроенный WebUI.
4. **[Экстренное восстановление стоковой MIUI 13 (`V13.0.17.0.RGFRUXM`)](flasher/unbrick_restore_stock.md)** — быстрый возврат к заводскому состоянию через Fastboot / MiFlash.

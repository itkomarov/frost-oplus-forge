# Резервное копирование IMEI / NVRAM и сборщик TWRP / OrangeFox ZIP (`ota_recovery/`)

Модуль `ota_recovery/` отвечает за две критически важные задачи для **Xiaomi POCO C40 (`frost` / JLQ JR510)**:
1. Полное резервное копирование уникальных радиомодульных разделов (`IMEI`, `modemst1`, `modemst2`, `fsg`, `fsc`, `persist`, калибровок `nvram`/`cali`), загрузочной цепочки `A/B` и разметки `super` перед любыми экспериментами с прошивкой.
2. Упаковку готовых образов (`out/system.img`, `out/boot.img` или `out/kernel/Image.gz`, `out/vbmeta.img`) в установочный архив **TWRP / OrangeFox Recovery** (`FrostForge-TWRP-<profile>.zip`).

---

## 1. Резервное копирование разделов перед прошивкой

Подключите телефон в режиме **TWRP / OrangeFox Recovery** (с включённым ADB) либо в загруженной системе Android с выданным root-доступом для `Shell` (`com.android.shell`) в **KernelSU-Next / Magisk**.

### Windows (PowerShell)
```powershell
.\ota_recovery\backup_frost_partitions.ps1
```

### Linux / macOS
```bash
bash ./ota_recovery/backup_frost_partitions.sh
```

### Что сохраняется в `backups/frost_<serial>_<timestamp>/`:
- **Уникальные разделы устройства (`partitions/`)**: `modemst1`, `modemst2`, `fsg`, `fsc`, `persist`, `persistbak`, а также присутствующие на плате JLQ JR510 разделы `nvram`, `nvdata`, `nvcfg`, `cali`, `calinv`, `prodnv`, `modem_nv`, `rf_nv`, `secinfo`, `proinfo`, `devinfo`, `frp`, `misc`.
- **Загрузочные разделы слотов A и B (`partitions/`)**: `boot_a`, `boot_b`, `vendor_boot_a`, `vendor_boot_b`, `vbmeta_a`, `vbmeta_b`, `vbmeta_system_a/b`, `vbmeta_vendor_a/b`, `dtbo_a`, `dtbo_b`.
- **Геометрия `super` и метаданные (`meta/`)**: полный вывод `lpdump` (`super_lpdump.txt`, слоты `0` и `1`), бинарный дамп заголовка `LpMetadata` первых 2 МиБ раздела `super` (`super_lpmetadata_header_2m.bin`), карта `/dev/block/by-name` и снимок `getprop`.
- **Сквозная проверка SHA-256**: каждый снятый образ сверяется с `sha256sum` блочного устройства на самом телефоне и записывается в `SHA256SUMS.txt` и `BACKUP_MANIFEST.json`.
- **Автономные скрипты возврата**: внутри папки бэкапа автоматически создаются `restore_backup.ps1` и `restore_backup.sh` (`--mode boot`, `--mode efs`, `--mode all`).

---

## 2. Сборка установочного архива для TWRP / OrangeFox (`make_twrp_zip.py`)

При запуске `./forge.sh package` (или вручную) скрипт собирает архив `dist/FrostForge-TWRP-<profile>.zip`:

```bash
python3 ota_recovery/make_twrp_zip.py --out-dir out --dist-dir dist --profile realmeui3_max
```

### Возможности установщика `META-INF/com/google/android/update-binary`:
- Проверяет совместимость устройства (`ro.product.device` / `ro.build.product` == `frost` и региональные индексы `220333Q*`).
- Автоматически определяет активный слот A/B (`_a` или `_b`).
- Проверяет `SHA-256` всех образов внутри ZIP до начала записи в `eMMC`.
- Прошивает `vbmeta_<slot>` (`AVB 2.0` flags `0x03`) и `boot_<slot>` (`Boot Header v3` с KernelSU-Next + SUSFS v2.4.0, либо на лету перепаковывает `Image.gz` через `magiskboot`).
- Освобождает место в `super` за счёт удаления дублирующих `product_<slot>` / `system_ext_<slot>` (не трогая стоковый `vendor_<slot>`!) и расширяет `system_<slot>` через `lptools`.
- Записывает `system.img` через `simg2img` (для sparse-образов) или `dd` (для raw-образов) с отображением русской шкалы прогресса в TWRP / OrangeFox.
- **Чистая установка по имени файла**: если переименовать архив, добавив слово `wipe` или `clean` (например, `FrostForge-TWRP-realmeui3_max-wipe.zip`), установщик дополнительно очистит `/metadata` и `/data` с сохранением внутренней памяти `/data/media`.

### Самопроверка генератора (Windows / Linux без телефона)
```bash
python3 ota_recovery/make_twrp_zip.py --self-test
```

#!/bin/bash
# ========================================
# ChayOS Boot Customization Script
# ========================================

GREEN='\033[0;32m'
YELLOW='\033[1;33m'
RED='\033[0;31m'
NC='\033[0m'

echo -e "${GREEN}=== Настройка ChayOS ===${NC}"

# --- 1. Проверка прав ---
if [ "$EUID" -ne 0 ]; then 
  echo -e "${RED}Запусти скрипт через sudo!${NC}"
  exit 1
fi

# --- 2. Поиск твоего логотипа ---
LOGO_SRC="/home/pi/ChayOK/logo.png"
if [ ! -f "$LOGO_SRC" ]; then
    echo -e "${RED}Логотип не найден: $LOGO_SRC${NC}"
    echo -e "${YELLOW}Положи свой логотип (PNG) в папку ChayOK как logo.png и запусти снова.${NC}"
    exit 1
fi

# --- 3. Скрываем текст и радужный экран ---
echo -e "${YELLOW}[1/3] Отключаю лишние сообщения при загрузке...${NC}"

# Отключаем радужный экран (GPU splash)
if ! grep -q "disable_splash=1" /boot/firmware/config.txt; then
    echo "disable_splash=1" >> /boot/firmware/config.txt
    echo -e "${GREEN}  -> Радужный экран отключен.${NC}"
else
    echo -e "${GREEN}  -> Радужный экран уже отключен.${NC}"
fi

# Отключаем логи ядра и логотип Raspberry Pi
# Параметры: quiet (тишина), logo.nologo (убрать малинку), vt.global_cursor_default=0 (убрать курсор)
CMDLINE="/boot/firmware/cmdline.txt"
if ! grep -q "logo.nologo" "$CMDLINE"; then
    # Добавляем параметры в конец единственной строки
    sed -i '$ s/$/ quiet logo.nologo vt.global_cursor_default=0/' "$CMDLINE"
    echo -e "${GREEN}  -> Логи и логотип ядра отключены.${NC}"
else
    echo -e "${GREEN}  -> Параметры тишины уже применены.${NC}"
fi

# --- 4. Замена картинки Plymouth (Тема pix) ---
echo -e "${YELLOW}[2/3] Меняю картинку загрузки (Plymouth)...${NC}"

THEME_DIR="/usr/share/plymouth/themes/pix"
SPLASH_FILE="$THEME_DIR/splash.png"

if [ -d "$THEME_DIR" ]; then
    # Делаем бэкап оригинальной картинки, если его еще нет
    if [ ! -f "${SPLASH_FILE}.bak" ]; then
        cp "$SPLASH_FILE" "${SPLASH_FILE}.bak"
        echo -e "${GREEN}  -> Создана резервная копия splash.png.bak${NC}"
    fi
    
    # Копируем твой логотип
    cp "$LOGO_SRC" "$SPLASH_FILE"
    echo -e "${GREEN}  -> Картинка заменена на твой логотип.${NC}"
    
    # Обновляем initramfs, чтобы Plymouth увидел новую картинку
    echo -e "${YELLOW}  -> Обновляю initramfs (это может занять минуту)...${NC}"
    plymouth-set-default-theme --rebuild-initrd pix
else
    echo -e "${RED}  -> Папка Plymouth не найдена. Возможно, у тебя другая версия OS.${NC}"
fi

# --- 5. Завершение ---
echo -e "${GREEN}[3/3] Готово!${NC}"
echo -e "${GREEN}========================================${NC}"
echo -e "Перезагрузи Raspberry Pi командой: ${YELLOW}sudo reboot${NC}"
echo -e "После перезагрузки ты увидишь свой логотип без лишнего текста."

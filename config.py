# Конфигурация бота
import os

# Токен бота - получите у @BotFather
BOT_TOKEN = os.getenv("BOT_TOKEN", "YOUR_BOT_TOKEN_HERE")

# ID администраторов (можно добавить несколько)
# Узнать свой ID можно у @userinfobot
# В .env указывайте через запятую: ADMIN_IDS=123456789,987654321
_admin_ids_str = os.getenv("ADMIN_IDS", "")
if _admin_ids_str:
    ADMIN_IDS = [int(x.strip()) for x in _admin_ids_str.split(",") if x.strip()]
else:
    ADMIN_IDS = [123456789]  # Замените на ваш Telegram ID

# Лимиты API Telegram
# Бот может отправлять до 30 сообщений в секунду
# Для рассылки рекомендуется 25-29 сообщений в секунду
MESSAGES_PER_SECOND = int(os.getenv("MESSAGES_PER_SECOND", "25"))
BROADCAST_DELAY = 1 / MESSAGES_PER_SECOND  # ~0.04 секунды между сообщениями

# Пути к файлам данных
DATA_DIR = "data"
USERS_FILE = os.path.join(DATA_DIR, "users.json")
MESSAGES_FILE = os.path.join(DATA_DIR, "scheduled_messages.json")

# Часовой пояс (Москва)
TIMEZONE = os.getenv("TIMEZONE", "Europe/Moscow")

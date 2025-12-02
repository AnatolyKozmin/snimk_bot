"""
Telegram бот для рассылки сообщений с админ-панелью
Автор: AI Assistant
"""

import asyncio
import json
import os
import logging
from datetime import datetime
from typing import Optional

from aiogram import Bot, Dispatcher, F, Router
from aiogram.filters import Command, StateFilter
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import Message, ReplyKeyboardMarkup, KeyboardButton, ReplyKeyboardRemove
from aiogram.enums import ParseMode
from apscheduler.schedulers.asyncio import AsyncIOScheduler
from apscheduler.triggers.cron import CronTrigger
import pytz

from config import (
    BOT_TOKEN, ADMIN_IDS, MESSAGES_PER_SECOND, BROADCAST_DELAY,
    DATA_DIR, USERS_FILE, MESSAGES_FILE, TIMEZONE
)

# Настройка логирования
logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s - %(name)s - %(levelname)s - %(message)s'
)
logger = logging.getLogger(__name__)

# Инициализация бота и диспетчера
bot = Bot(token=BOT_TOKEN)
dp = Dispatcher()
router = Router()
dp.include_router(router)

# Планировщик задач
scheduler = AsyncIOScheduler(timezone=pytz.timezone(TIMEZONE))

# Московский часовой пояс
moscow_tz = pytz.timezone(TIMEZONE)


# ============== СОСТОЯНИЯ FSM ==============
class AdminStates(StatesGroup):
    """Состояния для админ-панели"""
    main_menu = State()
    add_message_text = State()
    add_message_time = State()
    add_message_confirm = State()
    delete_message = State()
    instant_broadcast_text = State()
    instant_broadcast_confirm = State()


# ============== РАБОТА С JSON ==============
def ensure_data_dir():
    """Создание папки для данных если её нет"""
    if not os.path.exists(DATA_DIR):
        os.makedirs(DATA_DIR)


def load_users() -> list:
    """Загрузка списка пользователей"""
    ensure_data_dir()
    if os.path.exists(USERS_FILE):
        try:
            with open(USERS_FILE, 'r', encoding='utf-8') as f:
                return json.load(f)
        except (json.JSONDecodeError, FileNotFoundError):
            return []
    return []


def save_users(users: list):
    """Сохранение списка пользователей"""
    ensure_data_dir()
    with open(USERS_FILE, 'w', encoding='utf-8') as f:
        json.dump(users, f, ensure_ascii=False, indent=2)


def add_user(user_id: int, username: str = None, first_name: str = None):
    """Добавление нового пользователя"""
    users = load_users()
    
    # Проверяем, есть ли уже такой пользователь
    for user in users:
        if user['user_id'] == user_id:
            # Обновляем данные
            user['username'] = username
            user['first_name'] = first_name
            user['last_active'] = datetime.now(moscow_tz).isoformat()
            save_users(users)
            return False  # Пользователь уже был
    
    # Добавляем нового
    users.append({
        'user_id': user_id,
        'username': username,
        'first_name': first_name,
        'joined': datetime.now(moscow_tz).isoformat(),
        'last_active': datetime.now(moscow_tz).isoformat(),
        'is_active': True
    })
    save_users(users)
    return True  # Новый пользователь


def get_active_users() -> list:
    """Получение активных пользователей"""
    users = load_users()
    return [u for u in users if u.get('is_active', True)]


def mark_user_inactive(user_id: int):
    """Отметка пользователя как неактивного (заблокировал бота)"""
    users = load_users()
    for user in users:
        if user['user_id'] == user_id:
            user['is_active'] = False
            break
    save_users(users)


def load_scheduled_messages() -> list:
    """Загрузка запланированных сообщений"""
    ensure_data_dir()
    if os.path.exists(MESSAGES_FILE):
        try:
            with open(MESSAGES_FILE, 'r', encoding='utf-8') as f:
                return json.load(f)
        except (json.JSONDecodeError, FileNotFoundError):
            return []
    return []


def save_scheduled_messages(messages: list):
    """Сохранение запланированных сообщений"""
    ensure_data_dir()
    with open(MESSAGES_FILE, 'w', encoding='utf-8') as f:
        json.dump(messages, f, ensure_ascii=False, indent=2)


def add_scheduled_message(text: str, time_str: str) -> dict:
    """Добавление нового запланированного сообщения"""
    messages = load_scheduled_messages()
    
    # Генерируем ID
    msg_id = 1
    if messages:
        msg_id = max(m['id'] for m in messages) + 1
    
    new_message = {
        'id': msg_id,
        'text': text,
        'time': time_str,  # формат "HH:MM"
        'created': datetime.now(moscow_tz).isoformat(),
        'is_active': True
    }
    
    messages.append(new_message)
    save_scheduled_messages(messages)
    return new_message


def delete_scheduled_message(msg_id: int) -> bool:
    """Удаление запланированного сообщения"""
    messages = load_scheduled_messages()
    original_len = len(messages)
    messages = [m for m in messages if m['id'] != msg_id]
    
    if len(messages) < original_len:
        save_scheduled_messages(messages)
        return True
    return False


def get_active_scheduled_messages() -> list:
    """Получение активных запланированных сообщений"""
    messages = load_scheduled_messages()
    return [m for m in messages if m.get('is_active', True)]


# ============== РАССЫЛКА ==============
async def broadcast_message(text: str, exclude_user_id: int = None) -> dict:
    """
    Рассылка сообщения всем пользователям с учетом лимитов API
    
    Лимиты Telegram:
    - До 30 сообщений в секунду для рассылки
    - Используем 25 для безопасности
    """
    users = get_active_users()
    
    success_count = 0
    fail_count = 0
    blocked_count = 0
    
    for user in users:
        user_id = user['user_id']
        
        # Пропускаем указанного пользователя (например, админа)
        if exclude_user_id and user_id == exclude_user_id:
            continue
        
        try:
            await bot.send_message(
                chat_id=user_id,
                text=text,
                parse_mode=ParseMode.HTML
            )
            success_count += 1
            logger.info(f"✅ Сообщение отправлено пользователю {user_id}")
            
        except Exception as e:
            error_msg = str(e).lower()
            
            # Проверяем, заблокировал ли пользователь бота
            if 'blocked' in error_msg or 'deactivated' in error_msg or 'not found' in error_msg:
                mark_user_inactive(user_id)
                blocked_count += 1
                logger.warning(f"🚫 Пользователь {user_id} заблокировал бота")
            else:
                fail_count += 1
                logger.error(f"❌ Ошибка отправки {user_id}: {e}")
        
        # Задержка для соблюдения лимитов API
        await asyncio.sleep(BROADCAST_DELAY)
    
    return {
        'success': success_count,
        'failed': fail_count,
        'blocked': blocked_count,
        'total': len(users)
    }


async def scheduled_broadcast(msg_id: int):
    """Выполнение запланированной рассылки"""
    messages = load_scheduled_messages()
    message = next((m for m in messages if m['id'] == msg_id), None)
    
    if not message or not message.get('is_active', True):
        logger.warning(f"Сообщение {msg_id} не найдено или неактивно")
        return
    
    logger.info(f"🚀 Начинаем рассылку сообщения #{msg_id}")
    result = await broadcast_message(message['text'])
    
    logger.info(
        f"📊 Рассылка #{msg_id} завершена: "
        f"✅ {result['success']} | ❌ {result['failed']} | 🚫 {result['blocked']}"
    )
    
    # Уведомляем админов о результате
    for admin_id in ADMIN_IDS:
        try:
            await bot.send_message(
                admin_id,
                f"📊 <b>Автоматическая рассылка #{msg_id} завершена</b>\n\n"
                f"✅ Успешно: {result['success']}\n"
                f"❌ Ошибки: {result['failed']}\n"
                f"🚫 Заблокировали: {result['blocked']}\n"
                f"👥 Всего пользователей: {result['total']}",
                parse_mode=ParseMode.HTML
            )
        except Exception as e:
            logger.error(f"Не удалось уведомить админа {admin_id}: {e}")


def setup_scheduler():
    """Настройка планировщика задач"""
    # Очищаем старые задачи
    scheduler.remove_all_jobs()
    
    messages = get_active_scheduled_messages()
    
    for msg in messages:
        try:
            hour, minute = map(int, msg['time'].split(':'))
            
            # Создаем триггер для ежедневного выполнения по московскому времени
            trigger = CronTrigger(
                hour=hour,
                minute=minute,
                timezone=moscow_tz
            )
            
            scheduler.add_job(
                scheduled_broadcast,
                trigger=trigger,
                args=[msg['id']],
                id=f"broadcast_{msg['id']}",
                replace_existing=True
            )
            
            logger.info(f"📅 Запланирована рассылка #{msg['id']} на {msg['time']} MSK")
            
        except Exception as e:
            logger.error(f"Ошибка настройки рассылки #{msg['id']}: {e}")


# ============== КЛАВИАТУРЫ ==============
def get_admin_keyboard() -> ReplyKeyboardMarkup:
    """Главная клавиатура админа"""
    keyboard = ReplyKeyboardMarkup(
        keyboard=[
            [KeyboardButton(text="📝 Добавить рассылку"), KeyboardButton(text="📋 Список рассылок")],
            [KeyboardButton(text="🗑 Удалить рассылку"), KeyboardButton(text="📊 Статистика")],
            [KeyboardButton(text="📢 Мгновенная рассылка"), KeyboardButton(text="🔄 Обновить планировщик")],
            [KeyboardButton(text="❌ Выйти из админки")]
        ],
        resize_keyboard=True
    )
    return keyboard


def get_confirm_keyboard() -> ReplyKeyboardMarkup:
    """Клавиатура подтверждения"""
    keyboard = ReplyKeyboardMarkup(
        keyboard=[
            [KeyboardButton(text="✅ Подтвердить"), KeyboardButton(text="❌ Отменить")]
        ],
        resize_keyboard=True
    )
    return keyboard


def get_cancel_keyboard() -> ReplyKeyboardMarkup:
    """Клавиатура отмены"""
    keyboard = ReplyKeyboardMarkup(
        keyboard=[
            [KeyboardButton(text="❌ Отменить")]
        ],
        resize_keyboard=True
    )
    return keyboard


# ============== ОБРАБОТЧИКИ ==============
@router.message(Command("start"))
async def cmd_start(message: Message):
    """Команда /start"""
    user = message.from_user
    is_new = add_user(user.id, user.username, user.first_name)
    
    if is_new:
        logger.info(f"🆕 Новый пользователь: {user.id} (@{user.username})")
    
    await message.answer(
        f"👋 Привет, <b>{user.first_name}</b>!\n\n"
        "Добро пожаловать! Вы подписаны на рассылку уведомлений.\n"
        "Вы будете получать важные сообщения автоматически.",
        parse_mode=ParseMode.HTML
    )


@router.message(Command("oleg_admin"))
async def cmd_admin(message: Message, state: FSMContext):
    """Вход в админ-панель"""
    if message.from_user.id not in ADMIN_IDS:
        await message.answer("⛔ У вас нет доступа к админ-панели.")
        return
    
    await state.set_state(AdminStates.main_menu)
    await message.answer(
        "🔐 <b>Админ-панель</b>\n\n"
        "Выберите действие:",
        parse_mode=ParseMode.HTML,
        reply_markup=get_admin_keyboard()
    )


# === Главное меню админа ===
@router.message(AdminStates.main_menu, F.text == "📝 Добавить рассылку")
async def admin_add_message(message: Message, state: FSMContext):
    """Начало добавления рассылки"""
    await state.set_state(AdminStates.add_message_text)
    await message.answer(
        "📝 <b>Добавление новой рассылки</b>\n\n"
        "Отправьте текст сообщения для рассылки.\n"
        "Поддерживается HTML-разметка:\n"
        "<code>&lt;b&gt;жирный&lt;/b&gt;</code>\n"
        "<code>&lt;i&gt;курсив&lt;/i&gt;</code>\n"
        "<code>&lt;code&gt;код&lt;/code&gt;</code>",
        parse_mode=ParseMode.HTML,
        reply_markup=get_cancel_keyboard()
    )


@router.message(AdminStates.main_menu, F.text == "📋 Список рассылок")
async def admin_list_messages(message: Message):
    """Список запланированных рассылок"""
    messages = get_active_scheduled_messages()
    
    if not messages:
        await message.answer(
            "📋 <b>Список рассылок пуст</b>\n\n"
            "Добавьте новую рассылку через меню.",
            parse_mode=ParseMode.HTML
        )
        return
    
    text = "📋 <b>Запланированные рассылки:</b>\n\n"
    
    for msg in messages:
        text += (
            f"🔹 <b>#{msg['id']}</b> — {msg['time']} MSK\n"
            f"<i>{msg['text'][:100]}{'...' if len(msg['text']) > 100 else ''}</i>\n\n"
        )
    
    await message.answer(text, parse_mode=ParseMode.HTML)


@router.message(AdminStates.main_menu, F.text == "🗑 Удалить рассылку")
async def admin_delete_start(message: Message, state: FSMContext):
    """Начало удаления рассылки"""
    messages = get_active_scheduled_messages()
    
    if not messages:
        await message.answer(
            "📋 <b>Список рассылок пуст</b>\n\n"
            "Нечего удалять.",
            parse_mode=ParseMode.HTML
        )
        return
    
    text = "🗑 <b>Удаление рассылки</b>\n\nВыберите номер для удаления:\n\n"
    
    for msg in messages:
        text += f"🔹 <b>#{msg['id']}</b> — {msg['time']} MSK\n"
    
    text += "\nОтправьте номер рассылки (только цифру):"
    
    await state.set_state(AdminStates.delete_message)
    await message.answer(text, parse_mode=ParseMode.HTML, reply_markup=get_cancel_keyboard())


@router.message(AdminStates.main_menu, F.text == "📊 Статистика")
async def admin_stats(message: Message):
    """Статистика бота"""
    users = load_users()
    active_users = [u for u in users if u.get('is_active', True)]
    messages = get_active_scheduled_messages()
    
    # Получаем текущее московское время
    now_moscow = datetime.now(moscow_tz)
    
    await message.answer(
        f"📊 <b>Статистика бота</b>\n\n"
        f"👥 Всего пользователей: <b>{len(users)}</b>\n"
        f"✅ Активных: <b>{len(active_users)}</b>\n"
        f"🚫 Заблокировали: <b>{len(users) - len(active_users)}</b>\n\n"
        f"📝 Запланировано рассылок: <b>{len(messages)}</b>\n\n"
        f"🕐 Московское время: <b>{now_moscow.strftime('%H:%M:%S')}</b>",
        parse_mode=ParseMode.HTML
    )


@router.message(AdminStates.main_menu, F.text == "📢 Мгновенная рассылка")
async def admin_instant_broadcast(message: Message, state: FSMContext):
    """Мгновенная рассылка"""
    await state.set_state(AdminStates.instant_broadcast_text)
    await message.answer(
        "📢 <b>Мгновенная рассылка</b>\n\n"
        "Отправьте текст для немедленной рассылки всем пользователям.\n"
        "⚠️ Сообщение будет отправлено сразу!",
        parse_mode=ParseMode.HTML,
        reply_markup=get_cancel_keyboard()
    )


@router.message(AdminStates.main_menu, F.text == "🔄 Обновить планировщик")
async def admin_refresh_scheduler(message: Message):
    """Обновление планировщика"""
    setup_scheduler()
    
    jobs = scheduler.get_jobs()
    
    await message.answer(
        f"🔄 <b>Планировщик обновлён!</b>\n\n"
        f"Активных задач: <b>{len(jobs)}</b>",
        parse_mode=ParseMode.HTML
    )


@router.message(AdminStates.main_menu, F.text == "❌ Выйти из админки")
async def admin_exit(message: Message, state: FSMContext):
    """Выход из админки"""
    await state.clear()
    await message.answer(
        "👋 Вы вышли из админ-панели.",
        reply_markup=ReplyKeyboardRemove()
    )


# === Добавление рассылки ===
@router.message(AdminStates.add_message_text, F.text == "❌ Отменить")
@router.message(AdminStates.add_message_time, F.text == "❌ Отменить")
@router.message(AdminStates.add_message_confirm, F.text == "❌ Отменить")
@router.message(AdminStates.delete_message, F.text == "❌ Отменить")
@router.message(AdminStates.instant_broadcast_text, F.text == "❌ Отменить")
@router.message(AdminStates.instant_broadcast_confirm, F.text == "❌ Отменить")
async def cancel_action(message: Message, state: FSMContext):
    """Отмена текущего действия"""
    await state.set_state(AdminStates.main_menu)
    await message.answer(
        "❌ Действие отменено.\n\nВыберите действие:",
        reply_markup=get_admin_keyboard()
    )


@router.message(AdminStates.add_message_text)
async def add_message_text(message: Message, state: FSMContext):
    """Получение текста рассылки"""
    await state.update_data(message_text=message.text)
    await state.set_state(AdminStates.add_message_time)
    
    await message.answer(
        "⏰ <b>Укажите время рассылки</b>\n\n"
        "Формат: <code>HH:MM</code> (24-часовой формат)\n"
        "Пример: <code>09:30</code> или <code>18:00</code>\n\n"
        "⚠️ Время указывается по Москве (MSK)",
        parse_mode=ParseMode.HTML,
        reply_markup=get_cancel_keyboard()
    )


@router.message(AdminStates.add_message_time)
async def add_message_time(message: Message, state: FSMContext):
    """Получение времени рассылки"""
    time_str = message.text.strip()
    
    # Валидация времени
    try:
        hour, minute = map(int, time_str.split(':'))
        if not (0 <= hour <= 23 and 0 <= minute <= 59):
            raise ValueError
    except:
        await message.answer(
            "❌ <b>Неверный формат времени!</b>\n\n"
            "Используйте формат <code>HH:MM</code>\n"
            "Пример: <code>09:30</code>",
            parse_mode=ParseMode.HTML
        )
        return
    
    formatted_time = f"{hour:02d}:{minute:02d}"
    await state.update_data(message_time=formatted_time)
    
    data = await state.get_data()
    
    await state.set_state(AdminStates.add_message_confirm)
    await message.answer(
        f"📝 <b>Проверьте данные:</b>\n\n"
        f"⏰ Время: <b>{formatted_time} MSK</b> (ежедневно)\n\n"
        f"📄 Текст:\n{data['message_text']}\n\n"
        f"Всё верно?",
        parse_mode=ParseMode.HTML,
        reply_markup=get_confirm_keyboard()
    )


@router.message(AdminStates.add_message_confirm, F.text == "✅ Подтвердить")
async def add_message_confirm(message: Message, state: FSMContext):
    """Подтверждение добавления рассылки"""
    data = await state.get_data()
    
    new_msg = add_scheduled_message(data['message_text'], data['message_time'])
    
    # Обновляем планировщик
    setup_scheduler()
    
    await state.set_state(AdminStates.main_menu)
    await message.answer(
        f"✅ <b>Рассылка #{new_msg['id']} добавлена!</b>\n\n"
        f"Сообщение будет отправляться ежедневно в {new_msg['time']} MSK",
        parse_mode=ParseMode.HTML,
        reply_markup=get_admin_keyboard()
    )


# === Удаление рассылки ===
@router.message(AdminStates.delete_message)
async def delete_message_handler(message: Message, state: FSMContext):
    """Удаление рассылки"""
    try:
        msg_id = int(message.text.strip())
    except ValueError:
        await message.answer("❌ Введите корректный номер (только цифру)")
        return
    
    if delete_scheduled_message(msg_id):
        setup_scheduler()
        await state.set_state(AdminStates.main_menu)
        await message.answer(
            f"✅ <b>Рассылка #{msg_id} удалена!</b>",
            parse_mode=ParseMode.HTML,
            reply_markup=get_admin_keyboard()
        )
    else:
        await message.answer(
            f"❌ Рассылка #{msg_id} не найдена.",
            parse_mode=ParseMode.HTML
        )


# === Мгновенная рассылка ===
@router.message(AdminStates.instant_broadcast_text)
async def instant_broadcast_text(message: Message, state: FSMContext):
    """Получение текста мгновенной рассылки"""
    await state.update_data(broadcast_text=message.text)
    
    users = get_active_users()
    
    await state.set_state(AdminStates.instant_broadcast_confirm)
    await message.answer(
        f"📢 <b>Проверьте перед отправкой:</b>\n\n"
        f"📄 Текст:\n{message.text}\n\n"
        f"👥 Получателей: <b>{len(users)}</b>\n\n"
        f"⚠️ Сообщение будет отправлено СРАЗУ всем пользователям!",
        parse_mode=ParseMode.HTML,
        reply_markup=get_confirm_keyboard()
    )


@router.message(AdminStates.instant_broadcast_confirm, F.text == "✅ Подтвердить")
async def instant_broadcast_confirm(message: Message, state: FSMContext):
    """Запуск мгновенной рассылки"""
    data = await state.get_data()
    
    await message.answer("🚀 <b>Рассылка запущена...</b>", parse_mode=ParseMode.HTML)
    
    result = await broadcast_message(data['broadcast_text'])
    
    await state.set_state(AdminStates.main_menu)
    await message.answer(
        f"📊 <b>Рассылка завершена!</b>\n\n"
        f"✅ Успешно: {result['success']}\n"
        f"❌ Ошибки: {result['failed']}\n"
        f"🚫 Заблокировали: {result['blocked']}\n"
        f"👥 Всего: {result['total']}",
        parse_mode=ParseMode.HTML,
        reply_markup=get_admin_keyboard()
    )


# === Обработка неизвестных сообщений в админке ===
@router.message(StateFilter(AdminStates))
async def unknown_admin_command(message: Message, state: FSMContext):
    """Обработка неизвестных команд в админке"""
    current_state = await state.get_state()
    
    if current_state == AdminStates.main_menu:
        await message.answer(
            "❓ Неизвестная команда.\n"
            "Используйте кнопки меню.",
            reply_markup=get_admin_keyboard()
        )


# ============== ЗАПУСК БОТА ==============
async def on_startup():
    """Действия при запуске бота"""
    logger.info("🤖 Бот запускается...")
    
    # Создаем папку для данных
    ensure_data_dir()
    
    # Настраиваем планировщик
    setup_scheduler()
    scheduler.start()
    
    logger.info("✅ Бот успешно запущен!")
    logger.info(f"📊 Пользователей: {len(load_users())}")
    logger.info(f"📝 Запланированных рассылок: {len(get_active_scheduled_messages())}")
    
    # Уведомляем админов
    for admin_id in ADMIN_IDS:
        try:
            await bot.send_message(
                admin_id,
                "🤖 <b>Бот запущен!</b>\n\n"
                f"📊 Пользователей: {len(load_users())}\n"
                f"📝 Рассылок: {len(get_active_scheduled_messages())}\n\n"
                "Используйте /oleg_admin для управления.",
                parse_mode=ParseMode.HTML
            )
        except Exception as e:
            logger.error(f"Не удалось уведомить админа {admin_id}: {e}")


async def on_shutdown():
    """Действия при остановке бота"""
    logger.info("🛑 Бот останавливается...")
    scheduler.shutdown()


async def main():
    """Основная функция запуска"""
    dp.startup.register(on_startup)
    dp.shutdown.register(on_shutdown)
    
    # Запускаем поллинг
    await dp.start_polling(bot)


if __name__ == "__main__":
    asyncio.run(main())


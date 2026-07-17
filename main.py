# -*- coding: utf-8 -*-
"""
Телеграм-бот напоминаний.
Стек: aiogram 3.x, SQLite, HTML-разметка. Всё в одном файле.

Запуск:
    pip install aiogram
    set BOT_TOKEN=ваш_токен   (Windows)  /  export BOT_TOKEN=...  (Linux)
    python bot.py
"""

import asyncio
import calendar as cal_module
import html
import logging
import os
import sqlite3
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

from aiogram import Bot, Dispatcher, F
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ParseMode
from aiogram.filters import CommandStart
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import (
    CallbackQuery,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    KeyboardButton,
    Message,
    ReplyKeyboardMarkup,
)

BOT_TOKEN = os.getenv("BOT_TOKEN", "8979957596:AAFxbZvb3U_CIKY-touTfCiFLygVwF9tZUo")

# На хостинге база хранится в /app/data — эта папка не стирается при обновлениях.
# Локально используется файл рядом со скриптом.
DB_PATH = os.getenv("DB_PATH") or (
    "/app/data/reminders.db" if os.path.isdir("/app/data")
    else os.path.join(os.path.dirname(os.path.abspath(__file__)), "reminders.db")
)

# Ваш часовой пояс. Сервер хостинга работает в UTC, поэтому без этого
# напоминания приходили бы со сдвигом. Примеры: Europe/Moscow, Asia/Almaty.
TIMEZONE = ZoneInfo(os.getenv("TIMEZONE", "Europe/Moscow"))

CHECK_INTERVAL = 20  # секунд между проверками наступивших напоминаний


def now() -> datetime:
    """Текущее время в часовом поясе пользователя (без tzinfo)."""
    return datetime.now(TIMEZONE).replace(tzinfo=None)

BTN_CREATE = "📅 Создать напоминание"
BTN_LIST = "📋 Мои напоминания"

MONTHS = [
    "Январь", "Февраль", "Март", "Апрель", "Май", "Июнь",
    "Июль", "Август", "Сентябрь", "Октябрь", "Ноябрь", "Декабрь",
]
WEEKDAYS = ["Пн", "Вт", "Ср", "Чт", "Пт", "Сб", "Вс"]

logging.basicConfig(level=logging.INFO)
dp = Dispatcher()


# ---------------------------- База данных ----------------------------

def db() -> sqlite3.Connection:
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn


def init_db() -> None:
    with db() as conn:
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS reminders (
                id        INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id   INTEGER NOT NULL,
                text      TEXT    NOT NULL,
                remind_at TEXT    NOT NULL,          -- 'YYYY-MM-DD HH:MM'
                sent      INTEGER NOT NULL DEFAULT 0
            )
            """
        )


def add_reminder(user_id: int, text: str, remind_at: datetime) -> None:
    with db() as conn:
        conn.execute(
            "INSERT INTO reminders (user_id, text, remind_at) VALUES (?, ?, ?)",
            (user_id, text, remind_at.strftime("%Y-%m-%d %H:%M")),
        )


def get_active_reminders(user_id: int) -> list:
    now_str = now().strftime("%Y-%m-%d %H:%M")
    with db() as conn:
        return conn.execute(
            "SELECT * FROM reminders WHERE user_id = ? AND sent = 0 AND remind_at >= ? "
            "ORDER BY remind_at",
            (user_id, now_str),
        ).fetchall()


def delete_reminder(reminder_id: int, user_id: int) -> None:
    with db() as conn:
        conn.execute(
            "DELETE FROM reminders WHERE id = ? AND user_id = ?",
            (reminder_id, user_id),
        )


def get_due_reminders() -> list:
    now_str = now().strftime("%Y-%m-%d %H:%M")
    with db() as conn:
        return conn.execute(
            "SELECT * FROM reminders WHERE sent = 0 AND remind_at <= ?", (now_str,)
        ).fetchall()


def mark_sent(reminder_id: int) -> None:
    with db() as conn:
        conn.execute("UPDATE reminders SET sent = 1 WHERE id = ?", (reminder_id,))


# ---------------------------- Состояния FSM ----------------------------

class CreateReminder(StatesGroup):
    waiting_exact_time = State()
    waiting_text = State()


# ---------------------------- Клавиатуры ----------------------------

def main_keyboard() -> ReplyKeyboardMarkup:
    return ReplyKeyboardMarkup(
        keyboard=[[KeyboardButton(text=BTN_CREATE)], [KeyboardButton(text=BTN_LIST)]],
        resize_keyboard=True,
    )


def build_calendar(year: int, month: int) -> InlineKeyboardMarkup:
    """Инлайн-календарь на месяц. Прошедшие дни неактивны."""
    today = now().date()
    kb = [
        [InlineKeyboardButton(text=f"{MONTHS[month - 1]} {year}", callback_data="ignore")],
        [InlineKeyboardButton(text=d, callback_data="ignore") for d in WEEKDAYS],
    ]
    for week in cal_module.monthcalendar(year, month):
        row = []
        for day in week:
            if day == 0 or date(year, month, day) < today:
                row.append(InlineKeyboardButton(text=" ", callback_data="ignore"))
            else:
                row.append(
                    InlineKeyboardButton(
                        text=str(day), callback_data=f"day:{year}:{month}:{day}"
                    )
                )
        kb.append(row)

    nav = []
    if (year, month) > (today.year, today.month):
        p_year, p_month = (year - 1, 12) if month == 1 else (year, month - 1)
        nav.append(InlineKeyboardButton(text="⬅️", callback_data=f"cal:{p_year}:{p_month}"))
    n_year, n_month = (year + 1, 1) if month == 12 else (year, month + 1)
    nav.append(InlineKeyboardButton(text="➡️", callback_data=f"cal:{n_year}:{n_month}"))
    kb.append(nav)

    return InlineKeyboardMarkup(inline_keyboard=kb)


def build_time_keyboard(selected: date) -> InlineKeyboardMarkup:
    """Слоты с шагом 30 минут + кнопка точного времени."""
    current = now()
    slots = []
    start = datetime.combine(selected, datetime.min.time())
    for i in range(48):
        t = start + timedelta(minutes=30 * i)
        if selected == current.date() and t <= current:
            continue
        slots.append(t.strftime("%H:%M"))

    kb = []
    for i in range(0, len(slots), 4):
        kb.append(
            [InlineKeyboardButton(text=s, callback_data=f"slot:{s}") for s in slots[i:i + 4]]
        )
    kb.append([InlineKeyboardButton(text="⏰ Указать точное время", callback_data="exact")])
    kb.append([InlineKeyboardButton(text="⬅️ Назад к календарю", callback_data="backcal")])
    return InlineKeyboardMarkup(inline_keyboard=kb)


def build_list_keyboard(rows: list) -> InlineKeyboardMarkup | None:
    if not rows:
        return None
    kb, row = [], []
    for i, r in enumerate(rows, 1):
        row.append(InlineKeyboardButton(text=f"❌ {i}", callback_data=f"del:{r['id']}"))
        if len(row) == 4:
            kb.append(row)
            row = []
    if row:
        kb.append(row)
    return InlineKeyboardMarkup(inline_keyboard=kb)


def format_list(rows: list) -> str:
    if not rows:
        return "У вас пока нет актуальных напоминаний 🙂"
    lines = ["📋 <b>Ваши напоминания:</b>", ""]
    for i, r in enumerate(rows, 1):
        dt = datetime.strptime(r["remind_at"], "%Y-%m-%d %H:%M")
        lines.append(
            f"<b>{i}.</b> 🗓 <b>{dt.strftime('%d.%m.%Y %H:%M')}</b> — "
            f"<i>{html.escape(r['text'])}</i>"
        )
    lines += ["", "Нажмите ❌ с номером, чтобы удалить напоминание."]
    return "\n".join(lines)


# ---------------------------- Хендлеры ----------------------------

@dp.message(CommandStart())
async def cmd_start(message: Message, state: FSMContext):
    await state.clear()
    await message.answer(
        "👋 Привет, <b>{name}</b>!\n\n"
        "Я бот-напоминалка. Выберите действие на клавиатуре ниже.".format(
            name=html.escape(message.from_user.first_name or "друг")
        ),
        reply_markup=main_keyboard(),
    )


@dp.message(F.text == BTN_CREATE)
async def btn_create(message: Message, state: FSMContext):
    await state.clear()
    today = now().date()
    await message.answer(
        "🗓 <b>Выберите дату напоминания:</b>",
        reply_markup=build_calendar(today.year, today.month),
    )


@dp.message(F.text == BTN_LIST)
async def btn_list(message: Message, state: FSMContext):
    await state.clear()
    rows = get_active_reminders(message.from_user.id)
    await message.answer(format_list(rows), reply_markup=build_list_keyboard(rows))


@dp.callback_query(F.data == "ignore")
async def cb_ignore(callback: CallbackQuery):
    await callback.answer()


@dp.callback_query(F.data.startswith("cal:"))
async def cb_calendar_nav(callback: CallbackQuery):
    _, year, month = callback.data.split(":")
    await callback.message.edit_reply_markup(
        reply_markup=build_calendar(int(year), int(month))
    )
    await callback.answer()


@dp.callback_query(F.data == "backcal")
async def cb_back_to_calendar(callback: CallbackQuery, state: FSMContext):
    await state.set_state(None)
    today = now().date()
    await callback.message.edit_text(
        "🗓 <b>Выберите дату напоминания:</b>",
        reply_markup=build_calendar(today.year, today.month),
    )
    await callback.answer()


@dp.callback_query(F.data.startswith("day:"))
async def cb_day(callback: CallbackQuery, state: FSMContext):
    _, year, month, day = callback.data.split(":")
    selected = date(int(year), int(month), int(day))
    await state.update_data(date=selected.isoformat())
    await callback.message.edit_text(
        f"📆 Дата: <b>{selected.strftime('%d.%m.%Y')}</b>\n\n"
        "🕒 <b>Выберите время:</b>",
        reply_markup=build_time_keyboard(selected),
    )
    await callback.answer()


@dp.callback_query(F.data.startswith("slot:"))
async def cb_slot(callback: CallbackQuery, state: FSMContext):
    time_str = callback.data.split(":", 1)[1]  # "HH:MM"
    data = await state.get_data()
    if "date" not in data:
        await callback.answer("Сначала выберите дату", show_alert=True)
        return
    await state.update_data(time=time_str)
    await state.set_state(CreateReminder.waiting_text)
    selected = date.fromisoformat(data["date"])
    await callback.message.edit_text(
        f"📆 <b>{selected.strftime('%d.%m.%Y')}</b> в <b>{time_str}</b>\n\n"
        "✍️ Теперь отправьте <i>текст напоминания</i> одним сообщением."
    )
    await callback.answer()


@dp.callback_query(F.data == "exact")
async def cb_exact(callback: CallbackQuery, state: FSMContext):
    data = await state.get_data()
    if "date" not in data:
        await callback.answer("Сначала выберите дату", show_alert=True)
        return
    await state.set_state(CreateReminder.waiting_exact_time)
    await callback.message.edit_text(
        "⏰ Введите точное время в формате <b>ЧЧ:ММ</b>, например <code>20:55</code>"
    )
    await callback.answer()


@dp.message(CreateReminder.waiting_exact_time)
async def msg_exact_time(message: Message, state: FSMContext):
    raw = (message.text or "").strip()
    try:
        t = datetime.strptime(raw, "%H:%M").time()
    except ValueError:
        await message.answer(
            "❗ Неверный формат. Введите время как <b>ЧЧ:ММ</b>, например <code>20:55</code>"
        )
        return

    data = await state.get_data()
    selected = date.fromisoformat(data["date"])
    if datetime.combine(selected, t) <= now():
        await message.answer("❗ Это время уже прошло. Введите другое время.")
        return

    await state.update_data(time=t.strftime("%H:%M"))
    await state.set_state(CreateReminder.waiting_text)
    await message.answer(
        f"📆 <b>{selected.strftime('%d.%m.%Y')}</b> в <b>{t.strftime('%H:%M')}</b>\n\n"
        "✍️ Теперь отправьте <i>текст напоминания</i> одним сообщением."
    )


@dp.message(CreateReminder.waiting_text)
async def msg_reminder_text(message: Message, state: FSMContext):
    text = (message.text or "").strip()
    if not text:
        await message.answer("❗ Отправьте текст напоминания обычным сообщением.")
        return

    data = await state.get_data()
    remind_at = datetime.strptime(f"{data['date']} {data['time']}", "%Y-%m-%d %H:%M")
    add_reminder(message.from_user.id, text, remind_at)
    await state.clear()
    await message.answer(
        "✅ <b>Напоминание создано!</b>\n\n"
        f"🗓 <b>{remind_at.strftime('%d.%m.%Y %H:%M')}</b>\n"
        f"📝 <i>{html.escape(text)}</i>",
        reply_markup=main_keyboard(),
    )


@dp.callback_query(F.data.startswith("del:"))
async def cb_delete(callback: CallbackQuery):
    reminder_id = int(callback.data.split(":")[1])
    delete_reminder(reminder_id, callback.from_user.id)
    rows = get_active_reminders(callback.from_user.id)
    await callback.message.edit_text(
        format_list(rows), reply_markup=build_list_keyboard(rows)
    )
    await callback.answer("Удалено 🗑")


# ---------------------------- Рассылка напоминаний ----------------------------

async def reminder_loop(bot: Bot):
    while True:
        for r in get_due_reminders():
            try:
                await bot.send_message(
                    r["user_id"],
                    "🔔 <b>Напоминание!</b>\n\n"
                    f"📝 <i>{html.escape(r['text'])}</i>",
                )
            except Exception as e:
                logging.error("Не удалось отправить напоминание %s: %s", r["id"], e)
            mark_sent(r["id"])
        await asyncio.sleep(CHECK_INTERVAL)


# ---------------------------- Запуск ----------------------------

async def main():
    init_db()
    bot = Bot(
        token=BOT_TOKEN,
        default=DefaultBotProperties(parse_mode=ParseMode.HTML),
    )
    asyncio.create_task(reminder_loop(bot))
    await dp.start_polling(bot)


if __name__ == "__main__":
    asyncio.run(main())

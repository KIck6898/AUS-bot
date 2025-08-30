import asyncio
import logging
from zoneinfo import ZoneInfo
import aiohttp
from datetime import datetime, timedelta
from aiogram import Bot, Dispatcher, F, types
from aiogram.types import InlineKeyboardMarkup, InlineKeyboardButton, CallbackQuery
from aiogram.filters import Command
from aiogram.client.default import DefaultBotProperties
from apscheduler.schedulers.asyncio import AsyncIOScheduler

# -------------------- Конфиг -------------------- #
API_TOKEN = "8330797687:AAFcB05pkNURjeusFWTL-BW-XTaKkJ2lJ9o"
RASP_URL = "https://kabinet.kgeu.ru/api/Rasp?idStudent=13111&iCal=false"
MOSCOW_TZ = ZoneInfo("Europe/Moscow")

logging.basicConfig(level=logging.INFO)

bot = Bot(
    token=API_TOKEN,
    default=DefaultBotProperties(parse_mode="HTML")
)
dp = Dispatcher()
scheduler = AsyncIOScheduler()

# -------------------- Данные -------------------- #
RASP_DATA = {}
USERS = set()  # все, кто запустил бота
DAYS = [
    "Понедельник",
    "Вторник",
    "Среда",
    "Четверг",
    "Пятница",
    "Суббота",
    "Воскресенье"
]

# -------------------- Функции работы с расписанием -------------------- #
async def fetch_rasp():
    global RASP_DATA
    async with aiohttp.ClientSession() as session:
        async with session.get(RASP_URL) as resp:
            if resp.status == 200:
                RASP_DATA = await resp.json()
                logging.info("✅ Расписание обновлено")
            else:
                logging.warning("⚠ Не удалось скачать расписание")


def parse_day(date: datetime):
    if not RASP_DATA:
        return "❌ Расписание не загружено"
    rasp = RASP_DATA.get("data", {}).get("rasp", [])

    pairs = [
        p for p in rasp
        if datetime.fromisoformat(p["датаНачала"]).date() == date.date()
    ]

    if not pairs:
        return f"Нет пар на {date.strftime('%d.%m.%Y')}"

    text = [f"📅 {date.strftime('%A %d.%m.%Y')}:"]

    for idx, p in enumerate(pairs, start=1):
        text.append(
            f"\n<b>{idx}) {p['дисциплина']}</b>\n"
            f"⏰ {p['начало']} - {p['конец']}\n"
            f"👨‍🏫 {p['фиоПреподавателя']}\n"
            f"🏫 {p['аудитория']}"
        )
    return "\n".join(text)


def next_pair(now=None):
    if not RASP_DATA:
        return None

    now = now or datetime.now(MOSCOW_TZ)
    rasp = RASP_DATA.get("data", {}).get("rasp", [])

    for p in rasp:
        start = datetime.fromisoformat(p["датаНачала"]).astimezone(MOSCOW_TZ)
        if start > now:
            return (p, start)

    return ("Пора домой 🏠", None)


def next2_pair(now=None):
    if not RASP_DATA:
        return None

    now = now or datetime.now(MOSCOW_TZ)
    rasp = RASP_DATA.get("data", {}).get("rasp", [])

    future = [p for p in rasp if datetime.fromisoformat(p["датаНачала"]).astimezone(MOSCOW_TZ) > now]
    if len(future) >= 2:
        return (future[1], datetime.fromisoformat(future[1]["датаНачала"]).astimezone(MOSCOW_TZ))
    return ("Нет пары через одну", None)

# -------------------- Меню -------------------- #
def main_menu():
    kb = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="▶ Следующая пара", callback_data="next")],
        [InlineKeyboardButton(text="⏭ Пара через одну", callback_data="next2")],
        [
            InlineKeyboardButton(text="📘 Сегодня", callback_data="today"),
            InlineKeyboardButton(text="📗 Завтра", callback_data="tomorrow"),
            InlineKeyboardButton(text="📙 Послезавтра", callback_data="aftertomorrow")
        ],
        [InlineKeyboardButton(text="📅 Дни недели", callback_data="days_menu")]
    ])
    return kb


def days_menu(selected_week=0):
    selected_week = int(selected_week)
    today = datetime.now(MOSCOW_TZ).weekday()  # 0 = Пн, 6 = Вс
    kb = []

    for i in range(6):  # только Пн–Сб
        day_date = (datetime.now(MOSCOW_TZ) + timedelta(days=i - today + selected_week * 7)).strftime("%d.%m")
        text = f"{DAYS[i]} ({day_date})"
        if i == today and selected_week == 0:
            text = f"[ {text} ]"
        kb.append([InlineKeyboardButton(text=text, callback_data=f"day_{i}_{selected_week}")])

    if selected_week == 0:
        kb.append([InlineKeyboardButton(text="➡ Следующая неделя", callback_data="week_1")])
    else:
        kb.append([InlineKeyboardButton(text="⬅ Текущая неделя", callback_data="week_0")])

    kb.append([InlineKeyboardButton(text="🔙 Назад", callback_data="back_main")])
    return InlineKeyboardMarkup(inline_keyboard=kb)

# -------------------- Планировщик уведомлений -------------------- #
async def send_reminder(uid: int, text: str):
    try:
        await bot.send_message(uid, text)
    except Exception as e:
        logging.error(f"Ошибка при отправке {uid}: {e}")


async def plan_today_notifications():
    """Запланировать уведомления на сегодня"""
    if not RASP_DATA:
        logging.warning("❌ Нет расписания для планирования")
        return

    # Удаляем все старые задачи, кроме системных
    jobs_to_keep = {"update_rasp", "plan_daily"}
    for job in scheduler.get_jobs():
        if job.id not in jobs_to_keep:
            scheduler.remove_job(job.id)

    rasp = RASP_DATA.get("data", {}).get("rasp", [])
    today = datetime.now(MOSCOW_TZ).date()
    pairs = [p for p in rasp if datetime.fromisoformat(p["датаНачала"]).date() == today]

    if not pairs:
        logging.info("Сегодня пар нет")
        return

    pairs.sort(key=lambda p: datetime.fromisoformat(p["датаНачала"]))

    # 🔔 За 1.5 часа до первой пары
    first_start = datetime.fromisoformat(pairs[0]["датаНачала"]).astimezone(MOSCOW_TZ)
    remind_time = first_start - timedelta(minutes=90)
    if remind_time > datetime.now(MOSCOW_TZ):
        scheduler.add_job(
            lambda: [asyncio.create_task(send_reminder(uid, "⏰ Через 1.5 часа первая пара!\n\n" + parse_day(today))) for uid in USERS],
            "date", run_date=remind_time, id=f"first_reminder"
        )

    # 🔔 После каждой пары
    for idx, p in enumerate(pairs):
        end = datetime.fromisoformat(p["датаОкончания"]).astimezone(MOSCOW_TZ)
        if idx < len(pairs) - 1:
            next_p = pairs[idx + 1]
            text = (
                f"⏭ Следующая пара:\n<b>{next_p['дисциплина']}</b>\n"
                f"⏰ {next_p['начало']} - {next_p['конец']}\n"
                f"👨‍🏫 {next_p['фиоПреподавателя']}\n"
                f"🏫 {next_p['аудитория']}"
            )
        else:
            text = "✅ Пары закончились. Пора домой!"

        if end > datetime.now(MOSCOW_TZ):
            scheduler.add_job(
                lambda txt=text: [asyncio.create_task(send_reminder(uid, txt)) for uid in USERS],
                "date", run_date=end, id=f"after_{idx}"
            )

    logging.info("✅ Уведомления на сегодня перепланированы")

# -------------------- Хэндлеры -------------------- #
@dp.message(Command("start"))
async def cmd_start(message: types.Message):
    USERS.add(message.chat.id)
    await message.answer("Привет! Вот меню:", reply_markup=main_menu())


@dp.message(Command("r"))
async def cmd_reload(message: types.Message):
    await fetch_rasp()
    await message.answer("🔄 Расписание обновлено")
    await plan_today_notifications()


@dp.message(Command("d"))
async def cmd_replan(message: types.Message):
    await plan_today_notifications()
    await message.answer("📅 Уведомления на сегодня перепланированы")


@dp.callback_query(F.data == "next")
async def cb_next(callback: CallbackQuery):
    result = next_pair()

    if not result:
        await callback.message.edit_text("Расписание не загружено ❌", reply_markup=main_menu())
        return

    p, start = result
    if isinstance(p, str):  # значит "Пора домой 🏠"
        await callback.message.edit_text(p, reply_markup=main_menu())
    else:
        text = (
            f"📚 {p['дисциплина']}\n"
            f"👨‍🏫 {p['фиоПреподавателя']}\n"
            f"🏫 {p['аудитория']}\n"
            f"⏰ {p['начало']} - {p['конец']}\n"
        )
        await callback.message.edit_text(text, reply_markup=main_menu())


@dp.callback_query(F.data == "next2")
async def cb_next2(call: types.CallbackQuery):
    result = next2_pair()
    if not result:
        text = "Нет пары через одну"
    else:
        p, start = result
        if isinstance(p, str):
            text = p
        else:
            text = (
                f"⏭ <b>{p['дисциплина']}</b>\n"
                f"⏰ {p['начало']} - {p['конец']}\n"
                f"👨‍🏫 {p['фиоПреподавателя']}\n"
                f"🏫 {p['аудитория']}"
            )
    await call.message.edit_text(text, reply_markup=main_menu())


@dp.callback_query(F.data.in_(["today", "tomorrow", "aftertomorrow"]))
async def cb_days(call: types.CallbackQuery):
    offset = {"today": 0, "tomorrow": 1, "aftertomorrow": 2}[call.data]
    date = datetime.now(MOSCOW_TZ) + timedelta(days=offset)
    await call.message.edit_text(parse_day(date), reply_markup=main_menu())


@dp.callback_query(F.data == "days_menu")
async def cb_days_menu(call: types.CallbackQuery):
    await call.message.edit_text("Выбери день недели:", reply_markup=days_menu())


@dp.callback_query(F.data.startswith("day_"))
async def cb_day(call: types.CallbackQuery):
    _, day, week = call.data.split("_")
    day, week = int(day), int(week)
    today = datetime.now(MOSCOW_TZ)
    monday = today - timedelta(days=today.weekday())
    d = monday + timedelta(days=day, weeks=week)
    await call.message.edit_text(
        parse_day(d),
        reply_markup=days_menu(selected_week=week)
    )


@dp.callback_query(F.data.in_(["week_0", "week_1"]))
async def cb_week(call: types.CallbackQuery):
    selected_week = int(call.data.split("_")[1])
    await call.message.edit_text(
        "Выбери день недели:",
        reply_markup=days_menu(selected_week=selected_week)
    )


@dp.callback_query(F.data == "back_main")
async def cb_back(call: types.CallbackQuery):
    await call.message.edit_text("Главное меню:", reply_markup=main_menu())

# -------------------- MAIN -------------------- #
async def main():
    await fetch_rasp()
    await plan_today_notifications()

    # 📌 Автообновление расписания каждое воскресенье в 03:00
    scheduler.add_job(fetch_rasp, "cron", day_of_week="sun", hour=3, minute=0, id="update_rasp")

    # 📌 Автоматическое перепланирование каждый день в 03:00
    scheduler.add_job(plan_today_notifications, "cron", hour=3, minute=0, id="plan_daily")

    scheduler.start()
    await dp.start_polling(bot)


if __name__ == "__main__":
    asyncio.run(main())

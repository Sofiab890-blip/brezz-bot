"""
Бот магазина BREZZ Russia с оплатой в Telegram Stars.

Установка:  pip install -U aiogram
Токен:      положите в файл token.txt рядом с ботом (или в переменную BOT_TOKEN)
Запуск:     python brezz_bot.py
"""
import asyncio
import json
import logging
import math
import os
import re
import uuid
from html import escape
from pathlib import Path

from aiogram import Bot, Dispatcher, F
from aiogram.client.default import DefaultBotProperties
from aiogram.exceptions import TelegramBadRequest
from aiogram.filters import Command, CommandObject, CommandStart
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import (CallbackQuery, FSInputFile, InlineKeyboardButton,
                           InlineKeyboardMarkup, LabeledPrice, Message,
                           PreCheckoutQuery)

# ================= НАСТРОЙКИ (меняйте под себя) =================
ADMIN_USERNAME = "Heseey"          # кому приходят заказы (без @)

# Донат и вирты: stars звёзд за каждые per единиц
GOODS = {
    "donate": {"name": "Донат", "per": 100, "stars": 1,
               "min": 100, "max": 2_000_000,
               "presets": [10_000, 100_000]},
    "virts": {"name": "Вирты", "per": 100_000_000, "stars": 3,
              "min": 100_000_000, "max": 2_100_000_000,
              "presets": [100_000_000, 1_000_000_000]},
}

# Скины: код -> (редкость, цена в звёздах)
RARITY = {
    "rare": ("Редкий", 5),
    "epic": ("Эпический", 10),
    "legend": ("Легендарный", 20),
}
# ================================================================

BASE = Path(__file__).parent
# На Bothost между обновлениями сохраняется папка /app/data
DATA_DIR = Path("/app/data") if Path("/app").is_dir() else BASE
DATA_DIR.mkdir(exist_ok=True)
DB_FILE = DATA_DIR / "data.json"

db = {"admin_id": None, "orders": {}}
if DB_FILE.exists():
    db = json.loads(DB_FILE.read_text(encoding="utf-8"))


def save():
    DB_FILE.write_text(json.dumps(db, ensure_ascii=False, indent=2), encoding="utf-8")


def load_token() -> str:
    token = os.getenv("BOT_TOKEN")
    if not token:
        token = (BASE / "token.txt").read_text(encoding="utf-8")
    return token.strip()


dp = Dispatcher()


class Buy(StatesGroup):
    amount = State()
    skin_name = State()
    skin_check = State()
    skin_id = State()
    rarity = State()
    nick = State()


# Цвета кнопок: "primary" синий, "success" зелёный, "danger" красный
def button(text, data, style="primary"):
    return InlineKeyboardButton(text=text, callback_data=data, style=style)


def kb(*rows):
    return InlineKeyboardMarkup(inline_keyboard=[[button(t, d)] for t, d in rows]
                                + ([] if any(d == "menu" for _, d in rows)
                                   else [[button("‹ Назад", "menu")]]))


def fmt(n: int) -> str:
    return f"{n:,}".replace(",", " ")


def is_admin(user) -> bool:
    return user.id == db["admin_id"]


def main_menu():
    def item(key, emoji, text, data, style="primary"):
        icon = db.get("icons", {}).get(key)
        if not icon:
            return button(f"{emoji} {text}", data, style)
        return InlineKeyboardButton(text=text, callback_data=data, style=style,
                                    icon_custom_emoji_id=icon)

    return InlineKeyboardMarkup(inline_keyboard=[
        [item("donat", "💎", "Донат", "cat:donate", "success"),
         item("virt", "💵", "Вирты", "cat:virts", "success")],
        [item("skin", "👕", "Скины", "cat:skins", "danger")],
        [item("orders", "📦", "Мои заказы", "my")],
    ])


WELCOME = ("👋 <b>Добро пожаловать в магазин BREZZ Russia!</b>\n\n"
           "✨ Быстро и выгодно: донат, вирты и скины.\n\nВыберите раздел:")


async def show_menu(message: Message):
    banner = BASE / "banner.jpg"  # картинка над меню, если загружена
    if banner.is_file():
        await message.answer_photo(FSInputFile(banner), caption=WELCOME, reply_markup=main_menu())
    else:
        await message.answer(WELCOME, reply_markup=main_menu())


@dp.callback_query(F.data == "my")
async def my_orders(call: CallbackQuery):
    await call.answer()
    names = {"paid": "⏳ ожидает выдачи", "done": "✅ выдан", "refunded": "↩️ возврат"}
    lines = [f"<code>{oid}</code> | {escape(o['item'])} | {names[o['status']]}"
             for oid, o in db["orders"].items()
             if o["user_id"] == call.from_user.id and o["status"] in names]
    await call.message.answer("\n".join(lines[-10:]) or "У вас пока нет заказов.",
                              reply_markup=kb(("‹ Назад", "menu")))


@dp.message(CommandStart())
async def start(message: Message, state: FSMContext):
    await state.clear()
    # Первый /start от админа запоминает его ID для уведомлений
    if (db["admin_id"] is None
            and (message.from_user.username or "").lower() == ADMIN_USERNAME.lower()):
        db["admin_id"] = message.from_user.id
        save()
        await message.answer("✅ Вы подключены как администратор. Заказы будут приходить сюда.")
    await show_menu(message)


@dp.callback_query(F.data.startswith("cat:"))
async def category(call: CallbackQuery, state: FSMContext):
    await call.answer()
    await state.clear()
    cat = call.data.split(":")[1]
    if cat == "skins":
        await state.set_state(Buy.skin_name)
        await call.message.answer("Напишите название скина:",
                                  reply_markup=kb(("‹ Назад", "menu")))
        return
    g = GOODS[cat]
    await state.set_state(Buy.amount)
    await state.update_data(cat=cat)
    rows = [(fmt(a), f"amt:{a}") for a in g["presets"]]
    rows.append(("✏️ Ввести свою сумму", "custom"))
    await call.message.answer(
        f"{g['name']}: {g['stars']} ⭐ за {fmt(g['per'])}.\nВыберите сумму:",
        reply_markup=kb(*rows))


async def set_amount(message: Message, state: FSMContext, amount: int):
    g = GOODS[(await state.get_data())["cat"]]
    if not g["min"] <= amount <= g["max"]:
        await message.answer(f"Сумма должна быть от {fmt(g['min'])} до {fmt(g['max'])}.")
        return
    stars = -(-amount * g["stars"] // g["per"])  # округление вверх
    await state.update_data(item=f"{g['name']}: {fmt(amount)}", stars=stars)
    await ask_nick(message, state, stars)


async def ask_nick(message: Message, state: FSMContext, stars: int):
    await state.set_state(Buy.nick)
    await message.answer(f"К оплате: {stars} ⭐\nНапишите ваш ник в игре и сервер:")


@dp.callback_query(Buy.amount, F.data == "custom")
async def custom_amount(call: CallbackQuery, state: FSMContext):
    await call.answer()
    g = GOODS[(await state.get_data())["cat"]]
    await call.message.answer(
        f"Напишите сумму числом от {fmt(g['min'])} до {fmt(g['max'])}:")


@dp.callback_query(Buy.amount, F.data.startswith("amt:"))
async def amount_button(call: CallbackQuery, state: FSMContext):
    await call.answer()
    await set_amount(call.message, state, int(call.data.split(":")[1]))


@dp.callback_query(Buy.skin_check, F.data == "skin_ok")
async def skin_ok(call: CallbackQuery, state: FSMContext):
    await call.answer()
    await state.set_state(Buy.skin_id)
    await call.message.answer("Напишите ID скина или аксессуара:")


@dp.callback_query(Buy.rarity, F.data.startswith("rar:"))
async def rarity(call: CallbackQuery, state: FSMContext):
    await call.answer()
    name, stars = RARITY[call.data.split(":")[1]]
    data = await state.get_data()
    await state.update_data(
        item=f"Скин: {data['skin']}, ID {data['skin_id']}, {name}", stars=stars)
    await ask_nick(call.message, state, stars)


ICON_HELP = ("Отправьте команду и один премиум-эмодзи, например:\n"
             "/icon donat 💎\nКнопки: donat, virt, skin, orders")


@dp.message(Command("icon"))
async def set_icon(message: Message, command: CommandObject):
    if not is_admin(message.from_user):
        return
    words = (command.args or "").split()
    ids = [e.custom_emoji_id for e in message.entities or [] if e.type == "custom_emoji"]
    if not words or words[0] not in ("donat", "virt", "skin", "orders") or not ids:
        await message.answer(ICON_HELP)
        return
    try:  # проверяем, что Telegram разрешает этот эмодзи боту
        await message.answer("Проверка кнопки:", reply_markup=InlineKeyboardMarkup(
            inline_keyboard=[[InlineKeyboardButton(
                text="Готово", callback_data="menu", icon_custom_emoji_id=ids[0])]]))
    except TelegramBadRequest as error:
        await message.answer(f"Telegram не принял эмодзи: {escape(error.message)}")
        return
    db.setdefault("icons", {})[words[0]] = ids[0]
    save()
    await message.answer("✅ Эмодзи сохранён. Посмотреть: /start")


@dp.message(Command("paysupport"))
async def paysupport(message: Message):
    await message.answer(f"Вопросы по оплате и возвратам: @{ADMIN_USERNAME}")


@dp.message(Command("orders"))
async def orders(message: Message):
    if not is_admin(message.from_user):
        return
    lines = [f"<code>{oid}</code> | {escape(o['item'])} | {escape(o['nick'])} | {escape(o['buyer'])}"
             for oid, o in db["orders"].items() if o["status"] == "paid"]
    await message.answer("\n".join(lines[-30:]) or "Невыданных заказов нет.")


@dp.message(Command("done"))
async def done(message: Message, command: CommandObject, bot: Bot):
    if not is_admin(message.from_user):
        return
    order = db["orders"].get((command.args or "").strip())
    if not order or order["status"] != "paid":
        await message.answer("Оплаченный заказ не найден. Пример: /done a1b2c3d4")
        return
    order["status"] = "done"
    save()
    await bot.send_message(order["user_id"], f"✅ Ваш заказ выдан: {escape(order['item'])}")
    await message.answer("Отмечено как выданный.")


@dp.message(Command("refund"))
async def refund(message: Message, command: CommandObject, bot: Bot):
    if not is_admin(message.from_user):
        return
    order = db["orders"].get((command.args or "").strip())
    if not order or order["status"] not in ("paid", "done"):
        await message.answer("Заказ не найден. Пример: /refund a1b2c3d4")
        return
    await bot.refund_star_payment(order["user_id"], order["charge_id"])
    order["status"] = "refunded"
    save()
    await bot.send_message(order["user_id"], "Звёзды за заказ возвращены.")
    await message.answer("Возврат выполнен.")


@dp.message(Buy.skin_name, F.text, ~F.text.startswith("/"))
async def skin_name(message: Message, state: FSMContext, bot: Bot):
    name = message.text[:50]
    await state.update_data(skin=name)
    await state.set_state(Buy.skin_check)
    await message.answer(
        f"Напишите @{ADMIN_USERNAME} и спросите, есть ли скин «{escape(name)}».\n"
        "Если он ответит, что есть, нажмите кнопку ниже.",
        reply_markup=kb(("✅ Скин есть, продолжить", "skin_ok"),
                        ("❌ Нет, вернуться в меню", "menu")))
    if db["admin_id"]:
        user = message.from_user
        buyer = f"@{user.username}" if user.username else f"ID {user.id}"
        await bot.send_message(
            db["admin_id"], f"❓ {escape(buyer)} спрашивает про скин: {escape(name)}")


@dp.callback_query(F.data == "menu")
async def menu(call: CallbackQuery, state: FSMContext):
    await call.answer()
    await state.clear()
    await show_menu(call.message)


@dp.message(Buy.skin_id, F.text, ~F.text.startswith("/"))
async def skin_id(message: Message, state: FSMContext):
    await state.update_data(skin_id=message.text[:30])
    await state.set_state(Buy.rarity)
    rows = [(f"{n} — {p} ⭐", f"rar:{c}") for c, (n, p) in RARITY.items()]
    await message.answer("Выберите редкость:", reply_markup=kb(*rows))


@dp.message(Buy.amount, F.text)
async def amount_text(message: Message, state: FSMContext):
    text = re.sub(r"[ .,]", "", message.text)
    if not text.isdecimal() or len(text) > 12:
        await message.answer("Напишите сумму числом, например 1000000")
        return
    await set_amount(message, state, int(text))


@dp.message(Buy.nick, F.text)
async def nick(message: Message, state: FSMContext):
    data = await state.get_data()
    user = message.from_user
    order_id = uuid.uuid4().hex[:8]
    db["orders"][order_id] = {
        "user_id": user.id,
        "buyer": f"@{user.username}" if user.username else f"ID {user.id}",
        "item": data["item"],
        "stars": data["stars"],
        "nick": message.text[:64],
        "status": "new",
    }
    save()
    await state.clear()
    await message.answer_invoice(
        title="BREZZ Russia",
        description=f"{data['item']}. Ник: {message.text[:64]}"[:255],
        payload=order_id,
        currency="XTR",           # Telegram Stars
        provider_token="",        # для звёзд пустой
        prices=[LabeledPrice(label=data["item"], amount=data["stars"])],
    )


@dp.pre_checkout_query()
async def pre_checkout(query: PreCheckoutQuery):
    order = db["orders"].get(query.invoice_payload)
    ok = bool(order and order["status"] == "new"
              and order["user_id"] == query.from_user.id
              and order["stars"] == query.total_amount)
    await query.answer(ok=ok, error_message=None if ok else "Заказ устарел, нажмите /start")


@dp.message(F.successful_payment)
async def paid(message: Message, bot: Bot):
    payment = message.successful_payment
    order_id = payment.invoice_payload
    order = db["orders"][order_id]
    order["status"] = "paid"
    order["charge_id"] = payment.telegram_payment_charge_id
    save()

    await message.answer(
        "✅ Оплата получена!\nЗайдите в игру и ожидайте — администратор "
        f"выдаст покупку.\nНомер заказа: <code>{order_id}</code>\nСвязь: @{ADMIN_USERNAME}")

    if db["admin_id"]:
        await bot.send_message(
            db["admin_id"],
            "💰 <b>Новая оплата!</b>\n"
            f"Покупатель: {escape(order['buyer'])}\n"
            f"Ник и сервер: {escape(order['nick'])}\n"
            f"Товар: {escape(order['item'])}\n"
            f"Оплачено: {order['stars']} ⭐\n\n"
            f"После выдачи: <code>/done {order_id}</code>")
    else:
        logging.warning("Админ не нажал /start. Заказ %s сохранён в data.json", order_id)


async def main():
    logging.basicConfig(level=logging.INFO)
    bot = Bot(load_token(), default=DefaultBotProperties(parse_mode="HTML"))
    await dp.start_polling(bot)


if __name__ == "__main__":
    asyncio.run(main())

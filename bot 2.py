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
from aiogram.filters import Command, CommandObject, CommandStart
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import (CallbackQuery, InlineKeyboardButton,
                           InlineKeyboardMarkup, LabeledPrice, Message,
                           PreCheckoutQuery)

# ================= НАСТРОЙКИ (меняйте под себя) =================
ADMIN_USERNAME = "Heseey"          # кому приходят заказы (без @)

# Донат и вирты: stars звёзд за каждые per единиц
GOODS = {
    "donate": {"name": "Донат", "per": 1, "stars": 1,
               "min": 10, "max": 50_000, "presets": [100, 500, 1000]},
    "virts": {"name": "Вирты", "per": 100_000, "stars": 10,
              "min": 100_000, "max": 1_000_000_000,
              "presets": [10_000_000, 100_000_000, 1_000_000_000]},
}

# Авто: код -> (название, цена в звёздах)
CARS = {
    "vaz": ("ВАЗ 2107", 50),
    "camry": ("Toyota Camry", 250),
    "bmw": ("BMW M5", 500),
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


# Цены, изменённые командами, важнее тех, что в настройках выше
for key, value in db.setdefault("prices", {}).items():
    GOODS[key]["stars"] = value
CARS = db.setdefault("cars", {k: list(v) for k, v in CARS.items()})


def load_token() -> str:
    token = os.getenv("BOT_TOKEN")
    if not token:
        token = (BASE / "token.txt").read_text(encoding="utf-8")
    return token.strip()


dp = Dispatcher()


class Buy(StatesGroup):
    amount = State()
    nick = State()


def kb(*rows):
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text=t, callback_data=d)] for t, d in rows
    ])


def fmt(n: int) -> str:
    return f"{n:,}".replace(",", " ")


def is_admin(user) -> bool:
    return user.id == db["admin_id"]


MENU = kb(("💎 Донат", "cat:donate"), ("💵 Вирты", "cat:virts"), ("🚗 Авто", "cat:cars"))


@dp.message(CommandStart())
async def start(message: Message, state: FSMContext):
    await state.clear()
    # Первый /start от админа запоминает его ID для уведомлений
    if (db["admin_id"] is None
            and (message.from_user.username or "").lower() == ADMIN_USERNAME.lower()):
        db["admin_id"] = message.from_user.id
        save()
        await message.answer("✅ Вы подключены как администратор. Заказы будут приходить сюда.")
    await message.answer("Добро пожаловать в магазин BREZZ Russia!\nЧто хотите купить?",
                         reply_markup=MENU)


@dp.callback_query(F.data.startswith("cat:"))
async def category(call: CallbackQuery, state: FSMContext):
    await call.answer()
    await state.clear()
    cat = call.data.split(":")[1]
    if cat == "cars":
        rows = [(f"{name} — {price} ⭐", f"car:{code}") for code, (name, price) in CARS.items()]
        await call.message.answer("Выберите авто:", reply_markup=kb(*rows))
        return
    g = GOODS[cat]
    await state.set_state(Buy.amount)
    await state.update_data(cat=cat)
    rows = [(fmt(a), f"amt:{a}") for a in g["presets"]]
    rows.append(("✏️ Ввести свою сумму", "custom"))
    await call.message.answer(
        f"{g['name']}: {str(g['stars']).removesuffix('.0').replace('.', ',')} ⭐ за {fmt(g['per'])}.\n"
        f"Выберите или напишите сумму от {fmt(g['min'])} до {fmt(g['max'])}:",
        reply_markup=kb(*rows))


async def set_amount(message: Message, state: FSMContext, amount: int):
    g = GOODS[(await state.get_data())["cat"]]
    if not g["min"] <= amount <= g["max"]:
        await message.answer(f"Сумма должна быть от {fmt(g['min'])} до {fmt(g['max'])}.")
        return
    stars = math.ceil(round(amount * g["stars"] / g["per"], 6))  # округление вверх
    if stars > 100_000:  # слишком большой счёт
        await message.answer(
            f"За один раз можно оплатить до 100 000 ⭐. Выберите сумму меньше.")
        return
    await state.update_data(item=f"{g['name']}: {fmt(amount)}", stars=stars)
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


@dp.callback_query(F.data.startswith("car:"))
async def car(call: CallbackQuery, state: FSMContext):
    await call.answer()
    found = CARS.get(call.data.split(":")[1])
    if not found:
        await call.message.answer("Этой машины больше нет, нажмите /start")
        return
    name, stars = found
    await state.update_data(item=f"Авто: {name}", stars=stars)
    await state.set_state(Buy.nick)
    await call.message.answer(f"К оплате: {stars} ⭐\nНапишите ваш ник в игре и сервер:")


PRICE_HELP = (
    "<b>Как менять цены:</b>\n"
    "/donat 2 — звёзд за 1 донат\n"
    "/virt 15 — звёзд за 100 000 вирт\n"
    "/car 700 BMW M5 — добавить машину или изменить цену\n"
    "/delcar BMW M5 — убрать машину")


def find_car(name: str):
    return next((c for c, v in CARS.items() if v[0].lower() == name.lower()), None)


def to_price(text: str):
    ok = text.isdecimal() and len(text) <= 6 and 0 < int(text) <= 100_000
    return int(text) if ok else None


def to_rate(text: str):
    text = text.replace(",", ".")
    if not re.fullmatch(r"[0-9]{1,6}([.][0-9]{1,2})?", text):
        return None
    return float(text) if 0.1 <= float(text) <= 100 else None


def show(price) -> str:
    return f"{price:.2f}".rstrip("0").rstrip(".").replace(".", ",")


@dp.message(Command("prices"))
async def prices(message: Message):
    if not is_admin(message.from_user):
        return
    cars = "\n".join(f"🚗 {escape(n)} — {p} ⭐" for n, p in CARS.values())
    await message.answer(
        f"💎 1 донат — {show(GOODS['donate']['stars'])} ⭐\n"
        f"💵 100 000 вирт — {show(GOODS['virts']['stars'])} ⭐\n{cars}\n\n{PRICE_HELP}")


@dp.message(Command("donat", "virt"))
async def set_price(message: Message, command: CommandObject):
    if not is_admin(message.from_user):
        return
    price = to_rate((command.args or "").strip())
    if price is None:
        await message.answer(PRICE_HELP)
        return
    key = "donate" if command.command == "donat" else "virts"
    GOODS[key]["stars"] = db["prices"][key] = price
    save()
    await message.answer("✅ Цена изменена. Проверить: /prices")


@dp.message(Command("car"))
async def set_car(message: Message, command: CommandObject):
    if not is_admin(message.from_user):
        return
    parts = (command.args or "").split(maxsplit=1)
    price = to_price(parts[0]) if len(parts) == 2 else None
    if price is None:
        await message.answer(PRICE_HELP)
        return
    name = parts[1].strip()[:40]
    CARS[find_car(name) or uuid.uuid4().hex[:8]] = [name, price]
    save()
    await message.answer("✅ Машина сохранена. Проверить: /prices")


@dp.message(Command("delcar"))
async def del_car(message: Message, command: CommandObject):
    if not is_admin(message.from_user):
        return
    code = find_car((command.args or "").strip())
    if code is None:
        await message.answer("Такой машины нет. Список: /prices")
        return
    del CARS[code]
    save()
    await message.answer("✅ Машина убрана.")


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
        description=f"{data['item']}. Ник: {message.text[:64]}",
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

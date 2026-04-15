"""
╔══════════════════════════════════════════════════════════════╗
║                   TELEGRAM SUPPORT BOT                       ║
║                                                              ║
║  Бот техподдержки с системой тикетов, оценками              ║
║  и полным управлением операторами                            ║
║                                                              ║
║  Python 3.11+ | python-telegram-bot 20.x                     ║
╚══════════════════════════════════════════════════════════════╝
"""

import os
import json
import logging
import datetime
from pathlib import Path
from dataclasses import dataclass, asdict
from enum import Enum
from typing import Optional

from telegram import (
    Update,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
)
from telegram.ext import (
    Application,
    CommandHandler,
    MessageHandler,
    CallbackQueryHandler,
    ContextTypes,
    filters,
)

# ══════════════════════════════════════════════════════════════
# КОНФИГУРАЦИЯ — ЗАПОЛНИ ПЕРЕД ЗАПУСКОМ
# ══════════════════════════════════════════════════════════════

BOT_TOKEN = os.getenv("BOT_TOKEN", "СЮДА_ВСТАВЬ_ТОКЕН_БОТА")

# ID ГЛАВНОГО АДМИНИСТРАТОРА (ты). Узнай через @userinfobot
ADMIN_ID: int = 6909592339  # ← замени на свой Telegram ID

DATA_FILE = "bot_data.json"

# ══════════════════════════════════════════════════════════════
# ЛОГИРОВАНИЕ
# ══════════════════════════════════════════════════════════════

logging.basicConfig(
    format="%(asctime)s | %(name)s | %(levelname)s | %(message)s",
    level=logging.INFO,
)
logger = logging.getLogger("SupportBot")

# ══════════════════════════════════════════════════════════════
# СОСТОЯНИЯ
# ══════════════════════════════════════════════════════════════

class State(int, Enum):
    WAITING_PROBLEM = 1
    CHATTING = 2


# ══════════════════════════════════════════════════════════════
# МОДЕЛИ ДАННЫХ
# ══════════════════════════════════════════════════════════════

@dataclass
class Ticket:
    ticket_id: int
    user_id: int
    username: str
    problem: str
    operator_id: Optional[int] = None
    status: str = "open"
    created_at: str = ""
    closed_at: str = ""
    rating: Optional[int] = None
    messages_count: int = 0

    def __post_init__(self):
        if not self.created_at:
            self.created_at = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")


class BotData:
    """Хранилище данных с автосохранением в JSON."""

    def __init__(self, filepath: str = DATA_FILE):
        self.filepath = filepath
        self.tickets: dict[int, Ticket] = {}
        self.active_sessions: dict[int, int] = {}
        self.operator_sessions: dict[int, int] = {}
        self.ticket_counter: int = 0
        
        # Пользователи
        self.banned_users: set[int] = set()
        
        # Операторы (динамически управляемые)
        self.operators: set[int] = set()
        self.banned_operators: set[int] = set()
        
        self._load()

    def _load(self):
        path = Path(self.filepath)
        if not path.exists():
            return
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
            self.ticket_counter = raw.get("ticket_counter", 0)
            self.banned_users = set(raw.get("banned_users", []))
            self.operators = set(raw.get("operators", []))
            self.banned_operators = set(raw.get("banned_operators", []))
            for tid_str, tdata in raw.get("tickets", {}).items():
                self.tickets[int(tid_str)] = Ticket(**tdata)
            logger.info("Данные загружены из %s", self.filepath)
        except Exception as e:
            logger.error("Ошибка загрузки данных: %s", e)

    def save(self):
        raw = {
            "ticket_counter": self.ticket_counter,
            "banned_users": list(self.banned_users),
            "operators": list(self.operators),
            "banned_operators": list(self.banned_operators),
            "tickets": {str(k): asdict(v) for k, v in self.tickets.items()},
        }
        Path(self.filepath).write_text(
            json.dumps(raw, ensure_ascii=False, indent=2), encoding="utf-8"
        )

    def create_ticket(self, user_id: int, username: str, problem: str) -> Ticket:
        self.ticket_counter += 1
        t = Ticket(
            ticket_id=self.ticket_counter,
            user_id=user_id,
            username=username,
            problem=problem,
        )
        self.tickets[t.ticket_id] = t
        self.active_sessions[user_id] = t.ticket_id
        self.save()
        return t

    def close_ticket(self, ticket_id: int) -> Optional[Ticket]:
        t = self.tickets.get(ticket_id)
        if t:
            t.status = "closed"
            t.closed_at = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
            self.active_sessions.pop(t.user_id, None)
            for op_id, uid in list(self.operator_sessions.items()):
                if uid == t.user_id:
                    del self.operator_sessions[op_id]
            self.save()
        return t

    def get_user_ticket(self, user_id: int) -> Optional[Ticket]:
        tid = self.active_sessions.get(user_id)
        return self.tickets.get(tid) if tid else None

    # ── Управление операторами ───────────────────────────────
    
    def add_operator(self, user_id: int) -> bool:
        if user_id in self.operators:
            return False
        self.operators.add(user_id)
        self.banned_operators.discard(user_id)
        self.save()
        return True

    def remove_operator(self, user_id: int) -> bool:
        if user_id not in self.operators:
            return False
        self.operators.discard(user_id)
        self.save()
        return True

    def ban_operator(self, user_id: int) -> bool:
        if user_id not in self.operators:
            return False
        self.banned_operators.add(user_id)
        self.save()
        return True

    def unban_operator(self, user_id: int) -> bool:
        if user_id not in self.banned_operators:
            return False
        self.banned_operators.discard(user_id)
        self.save()
        return True

    def get_active_operators(self) -> set[int]:
        """Возвращает операторов, которые не забанены."""
        return self.operators - self.banned_operators


# Глобальное хранилище
db = BotData()

# ══════════════════════════════════════════════════════════════
# ВСПОМОГАТЕЛЬНЫЕ ФУНКЦИИ
# ══════════════════════════════════════════════════════════════

def is_admin(user_id: int) -> bool:
    """Проверка на главного администратора."""
    return user_id == ADMIN_ID


def is_operator(user_id: int) -> bool:
    """Проверка на оператора (включая админа)."""
    if user_id == ADMIN_ID:
        return True
    return user_id in db.operators and user_id not in db.banned_operators


def is_banned_operator(user_id: int) -> bool:
    """Проверка на заблокированного оператора."""
    return user_id in db.banned_operators


def get_username(update: Update) -> str:
    user = update.effective_user
    if user.username:
        return f"@{user.username}"
    return user.full_name or f"User#{user.id}"


async def notify_operators(context: ContextTypes.DEFAULT_TYPE, text: str,
                           reply_markup=None, include_admin: bool = True):
    """Отправить сообщение всем активным операторам."""
    recipients = db.get_active_operators()
    if include_admin:
        recipients = recipients | {ADMIN_ID}
    
    for op_id in recipients:
        try:
            await context.bot.send_message(
                chat_id=op_id,
                text=text,
                reply_markup=reply_markup,
                parse_mode="HTML",
            )
        except Exception as e:
            logger.warning("Не удалось уведомить оператора %s: %s", op_id, e)


def stars(n: int) -> str:
    return "⭐" * n + "☆" * (5 - n)


def get_role_name(user_id: int) -> str:
    """Получить название роли пользователя."""
    if is_admin(user_id):
        return "👑 Главный администратор"
    elif is_operator(user_id):
        return "👨‍💻 Оператор"
    elif is_banned_operator(user_id):
        return "🚫 Заблокированный оператор"
    else:
        return "👤 Пользователь"


# ══════════════════════════════════════════════════════════════
# ОБРАБОТЧИКИ — ПОЛЬЗОВАТЕЛЬ
# ══════════════════════════════════════════════════════════════

async def cmd_start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user = update.effective_user

    if user.id in db.banned_users:
        await update.message.reply_text("🚫 Вы заблокированы в системе поддержки.")
        return

    # ── Главный администратор ────────────────────────────────
    if is_admin(user.id):
        await update.message.reply_text(
            f"👑 Добро пожаловать, <b>Главный Администратор</b>!\n\n"
            
            "📋 <b>Управление тикетами:</b>\n"
            "/tickets — открытые тикеты\n"
            "/close — завершить диалог\n\n"
            
            "👥 <b>Управление операторами:</b>\n"
            "/addop &lt;id&gt; — добавить оператора\n"
            "/removeop &lt;id&gt; — удалить оператора\n"
            "/banop &lt;id&gt; — заблокировать оператора\n"
            "/unbanop &lt;id&gt; — разблокировать оператора\n"
            "/listops — список всех операторов\n\n"
            
            "👤 <b>Управление пользователями:</b>\n"
            "/ban &lt;id&gt; — заблокировать пользователя\n"
            "/unban &lt;id&gt; — разблокировать пользователя\n"
            "/listbans — список заблокированных\n\n"
            
            "📢 <b>Рассылки:</b>\n"
            "/broadcast &lt;текст&gt; — рассылка всем пользователям\n"
            "/opcast &lt;текст&gt; — рассылка только операторам\n\n"
            
            "/help — полная справка",
            parse_mode="HTML",
        )
        return

    # ── Заблокированный оператор ─────────────────────────────
    if is_banned_operator(user.id):
        await update.message.reply_text(
            "🚫 Ваш доступ оператора заблокирован.\n"
            "Обратитесь к администратору."
        )
        return

    # ── Обычный оператор ─────────────────────────────────────
    if is_operator(user.id):
        await update.message.reply_text(
            f"👋 Привет, оператор <b>{user.first_name}</b>!\n\n"
            "📋 <b>Доступные команды:</b>\n"
            "/tickets — открытые тикеты\n"
            "/close — завершить текущий диалог\n"
            "/help — справка",
            parse_mode="HTML",
        )
        return

    # ── Обычный пользователь ─────────────────────────────────
    keyboard = [
        [InlineKeyboardButton("📝 Написать в поддержку", callback_data="new_ticket")],
        [InlineKeyboardButton("📊 Статус моего обращения", callback_data="my_status")],
    ]
    await update.message.reply_text(
        f"👋 Здравствуйте, <b>{user.first_name}</b>!\n\n"
        "Я бот техподдержки. Чем могу помочь?\n\n"
        "Выберите действие ниже 👇",
        reply_markup=InlineKeyboardMarkup(keyboard),
        parse_mode="HTML",
    )


async def callback_handler(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()
    data = query.data

    # ── Новый тикет ──────────────────────────────────────────
    if data == "new_ticket":
        user_id = query.from_user.id

        if user_id in db.banned_users:
            await query.edit_message_text("🚫 Вы заблокированы в системе поддержки.")
            return

        existing = db.get_user_ticket(user_id)
        if existing:
            await query.edit_message_text(
                f"⏳ У вас уже есть открытое обращение <b>#{existing.ticket_id}</b>.\n"
                "Дождитесь ответа оператора или напишите сообщение прямо здесь.",
                parse_mode="HTML",
            )
            return

        await query.edit_message_text(
            "📝 <b>Опишите вашу проблему</b>\n\n"
            "Пожалуйста, расскажите максимально подробно и кратко:\n"
            "• Что произошло?\n"
            "• Когда это случилось?\n"
            "• Какие шаги вы уже предприняли?\n\n"
            "✏️ Напишите сообщение ниже 👇",
            parse_mode="HTML",
        )
        context.user_data["state"] = State.WAITING_PROBLEM
        return

    # ── Статус обращения ─────────────────────────────────────
    if data == "my_status":
        user_id = query.from_user.id
        ticket = db.get_user_ticket(user_id)

        if ticket:
            status_emoji = {"open": "🟡", "in_progress": "🟢", "closed": "⚪"}
            status_text = {"open": "Ожидает оператора", "in_progress": "В работе", "closed": "Закрыт"}
            await query.edit_message_text(
                f"📊 <b>Ваше обращение #{ticket.ticket_id}</b>\n\n"
                f"Статус: {status_emoji.get(ticket.status, '❓')} "
                f"{status_text.get(ticket.status, ticket.status)}\n"
                f"Создано: {ticket.created_at}\n"
                f"Сообщений: {ticket.messages_count}",
                parse_mode="HTML",
            )
        else:
            user_tickets = [t for t in db.tickets.values() if t.user_id == user_id]
            if user_tickets:
                last = max(user_tickets, key=lambda t: t.ticket_id)
                await query.edit_message_text(
                    f"📊 Последнее обращение <b>#{last.ticket_id}</b> — "
                    f"{'закрыто ✅' if last.status == 'closed' else last.status}\n\n"
                    "Нажмите /start чтобы создать новое обращение.",
                    parse_mode="HTML",
                )
            else:
                await query.edit_message_text(
                    "У вас пока нет обращений.\n"
                    "Нажмите /start и выберите «Написать в поддержку»."
                )
        return

    # ── Назад в главное меню ─────────────────────────────────
    if data == "back_main":
        keyboard = [
            [InlineKeyboardButton("📝 Написать в поддержку", callback_data="new_ticket")],
            [InlineKeyboardButton("📊 Статус моего обращения", callback_data="my_status")],
        ]
        await query.edit_message_text(
            "🏠 <b>Главное меню</b>\n\nВыберите действие:",
            reply_markup=InlineKeyboardMarkup(keyboard),
            parse_mode="HTML",
        )
        return

    # ── Оператор принимает тикет ─────────────────────────────
    if data.startswith("take_"):
        if not is_operator(query.from_user.id):
            await query.answer("⛔ Только для операторов!", show_alert=True)
            return

        ticket_id = int(data.split("_")[1])
        ticket = db.tickets.get(ticket_id)

        if not ticket:
            await query.edit_message_text("❌ Тикет не найден.")
            return
        if ticket.status == "closed":
            await query.edit_message_text("⚪ Тикет уже закрыт.")
            return
        if ticket.status == "in_progress" and ticket.operator_id != query.from_user.id:
            await query.edit_message_text("⚠️ Тикет уже взят другим оператором.")
            return

        ticket.status = "in_progress"
        ticket.operator_id = query.from_user.id
        db.operator_sessions[query.from_user.id] = ticket.user_id
        db.active_sessions[ticket.user_id] = ticket.ticket_id
        db.save()

        await query.edit_message_text(
            f"✅ Вы приняли тикет <b>#{ticket.ticket_id}</b>\n"
            f"👤 Пользователь: {ticket.username} (ID: <code>{ticket.user_id}</code>)\n"
            f"📝 Проблема: {ticket.problem}\n\n"
            "💬 Пишите — сообщения пересылаются пользователю.\n"
            "Завершить диалог: /close",
            parse_mode="HTML",
        )

        try:
            await context.bot.send_message(
                chat_id=ticket.user_id,
                text="✅ <b>Оператор подключился!</b>\n\n"
                     "Теперь вы общаетесь с оператором напрямую.\n"
                     "Пишите ваши сообщения прямо здесь 💬",
                parse_mode="HTML",
            )
        except Exception:
            pass
        return

    # ── Оценка ───────────────────────────────────────────────
    if data.startswith("rate_"):
        parts = data.split("_")
        ticket_id = int(parts[1])
        rating = int(parts[2])

        ticket = db.tickets.get(ticket_id)
        if ticket:
            ticket.rating = rating
            db.save()

            await query.edit_message_text(
                f"🙏 Спасибо за оценку! {stars(rating)}\n\n"
                "Будем стараться быть лучше! ❤️\n"
                "Нажмите /start для нового обращения.",
            )

            if ticket.operator_id:
                try:
                    await context.bot.send_message(
                        chat_id=ticket.operator_id,
                        text=f"📊 Тикет #{ticket.ticket_id} получил оценку: {stars(rating)}",
                    )
                except Exception:
                    pass
        return


async def handle_user_message(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user = update.effective_user
    message = update.message

    if user.id in db.banned_users:
        await message.reply_text("🚫 Вы заблокированы.")
        return

    if is_banned_operator(user.id):
        await message.reply_text("🚫 Ваш доступ оператора заблокирован.")
        return

    state = context.user_data.get("state")

    # ── Оператор пишет пользователю ──────────────────────────
    if is_operator(user.id):
        target_user_id = db.operator_sessions.get(user.id)
        if not target_user_id:
            await message.reply_text(
                "ℹ️ Вы не ведёте диалог. Используйте /tickets"
            )
            return

        ticket = db.get_user_ticket(target_user_id)
        if not (ticket and ticket.status == "in_progress"):
            await message.reply_text(
                "ℹ️ Нет активного диалога. Используйте /tickets чтобы взять тикет."
            )
            return

        ticket.messages_count += 1
        db.save()

        try:
            if message.text:
                await context.bot.send_message(
                    chat_id=target_user_id,
                    text=f"👨‍💻 <b>Оператор:</b>\n{message.text}",
                    parse_mode="HTML",
                )
            elif message.photo:
                await context.bot.send_photo(
                    chat_id=target_user_id,
                    photo=message.photo[-1].file_id,
                    caption=f"👨‍💻 Оператор: {message.caption or ''}",
                )
            elif message.document:
                await context.bot.send_document(
                    chat_id=target_user_id,
                    document=message.document.file_id,
                    caption=f"👨‍💻 Оператор: {message.caption or ''}",
                )
            elif message.sticker:
                await context.bot.send_sticker(
                    chat_id=target_user_id,
                    sticker=message.sticker.file_id,
                )
            elif message.voice:
                await context.bot.send_voice(
                    chat_id=target_user_id,
                    voice=message.voice.file_id,
                    caption="👨‍💻 Голосовое от оператора",
                )
            elif message.video_note:
                await context.bot.send_video_note(
                    chat_id=target_user_id,
                    video_note=message.video_note.file_id,
                )
            else:
                await context.bot.send_message(
                    chat_id=target_user_id,
                    text="👨‍💻 Оператор отправил сообщение (формат не поддерживается).",
                )
            await message.reply_text("✉️ Доставлено")
        except Exception as e:
            await message.reply_text(f"❌ Ошибка доставки: {e}")
        return

    # ── Пользователь описывает проблему ──────────────────────
    if state == State.WAITING_PROBLEM:
        problem_text = message.text
        if not problem_text:
            await message.reply_text("✏️ Пожалуйста, опишите проблему текстом.")
            return
        if len(problem_text) < 10:
            await message.reply_text(
                "✏️ Слишком коротко! Опишите проблему подробнее (минимум 10 символов)."
            )
            return

        username = get_username(update)
        ticket = db.create_ticket(user.id, username, problem_text)

        await message.reply_text(
            f"✅ <b>Обращение #{ticket.ticket_id} создано!</b>\n\n"
            "⏳ Ожидайте подключения оператора.\n"
            "Среднее время ответа: ~5 минут\n\n"
            "💡 Можете дополнить описание — "
            "сообщения сохранятся.",
            parse_mode="HTML",
        )
        context.user_data["state"] = State.CHATTING

        keyboard = [[InlineKeyboardButton(
            f"📥 Принять тикет #{ticket.ticket_id}",
            callback_data=f"take_{ticket.ticket_id}",
        )]]
        await notify_operators(
            context,
            f"🆕 <b>Новое обращение #{ticket.ticket_id}</b>\n\n"
            f"👤 Пользователь: {username} (ID: <code>{user.id}</code>)\n"
            f"📝 Проблема:\n<i>{problem_text}</i>\n\n"
            f"🕐 {ticket.created_at}",
            reply_markup=InlineKeyboardMarkup(keyboard),
        )
        return

    # ── Пользователь в чате с оператором ─────────────────────
    ticket = db.get_user_ticket(user.id)
    if ticket and ticket.status in ("open", "in_progress"):
        ticket.messages_count += 1
        db.save()

        if ticket.status == "open":
            await message.reply_text(
                "⏳ Оператор ещё не подключился. Ваше сообщение сохранено."
            )
            await notify_operators(
                context,
                f"💬 Новое сообщение в тикете #{ticket.ticket_id} "
                f"от {get_username(update)}:\n{message.text or '[медиа]'}",
            )
            return

        if ticket.operator_id:
            try:
                if message.text:
                    await context.bot.send_message(
                        chat_id=ticket.operator_id,
                        text=f"👤 <b>{get_username(update)}</b> "
                             f"[#{ticket.ticket_id}]:\n{message.text}",
                        parse_mode="HTML",
                    )
                elif message.photo:
                    await context.bot.send_photo(
                        chat_id=ticket.operator_id,
                        photo=message.photo[-1].file_id,
                        caption=f"👤 {get_username(update)} "
                                f"[#{ticket.ticket_id}]: {message.caption or ''}",
                    )
                elif message.document:
                    await context.bot.send_document(
                        chat_id=ticket.operator_id,
                        document=message.document.file_id,
                        caption=f"👤 {get_username(update)} "
                                f"[#{ticket.ticket_id}]: {message.caption or ''}",
                    )
                elif message.sticker:
                    await context.bot.send_sticker(
                        chat_id=ticket.operator_id,
                        sticker=message.sticker.file_id,
                    )
                    await context.bot.send_message(
                        chat_id=ticket.operator_id,
                        text=f"☝️ Стикер от {get_username(update)} [#{ticket.ticket_id}]",
                    )
                elif message.voice:
                    await context.bot.send_voice(
                        chat_id=ticket.operator_id,
                        voice=message.voice.file_id,
                        caption=f"👤 Голосовое от {get_username(update)} "
                                f"[#{ticket.ticket_id}]",
                    )
                elif message.video_note:
                    await context.bot.send_video_note(
                        chat_id=ticket.operator_id,
                        video_note=message.video_note.file_id,
                    )
                    await context.bot.send_message(
                        chat_id=ticket.operator_id,
                        text=f"☝️ Кружочек от {get_username(update)} [#{ticket.ticket_id}]",
                    )
                else:
                    await context.bot.send_message(
                        chat_id=ticket.operator_id,
                        text=f"👤 {get_username(update)} "
                             f"[#{ticket.ticket_id}]: [неподдерживаемый формат]",
                    )
            except Exception as e:
                logger.error("Ошибка пересылки оператору: %s", e)
        return

    await message.reply_text(
        "👋 Нажмите /start чтобы открыть меню и создать обращение."
    )


# ══════════════════════════════════════════════════════════════
# ОБРАБОТЧИКИ — ОПЕРАТОР
# ══════════════════════════════════════════════════════════════

async def cmd_close(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user_id = update.effective_user.id

    if not is_operator(user_id):
        await update.message.reply_text("⛔ Команда только для операторов.")
        return

    target_user_id = db.operator_sessions.get(user_id)
    if not target_user_id:
        await update.message.reply_text("ℹ️ У вас нет активного диалога.")
        return

    ticket = db.get_user_ticket(target_user_id)
    if not ticket:
        db.operator_sessions.pop(user_id, None)
        await update.message.reply_text("ℹ️ Тикет не найден. Сессия очищена.")
        return

    db.close_ticket(ticket.ticket_id)

    await update.message.reply_text(
        f"✅ Тикет <b>#{ticket.ticket_id}</b> закрыт.\n"
        f"Сообщений в диалоге: {ticket.messages_count}",
        parse_mode="HTML",
    )

    rating_keyboard = [[
        InlineKeyboardButton(f"{i}⭐", callback_data=f"rate_{ticket.ticket_id}_{i}")
        for i in range(1, 6)
    ]]
    try:
        await context.bot.send_message(
            chat_id=target_user_id,
            text="🎉 <b>Диалог завершён!</b>\n\n"
                 "Спасибо за обращение! Надеемся, что удалось решить вашу проблему 🙏\n\n"
                 "Пожалуйста, оцените работу оператора:",
            reply_markup=InlineKeyboardMarkup(rating_keyboard),
            parse_mode="HTML",
        )
    except Exception as e:
        logger.error("Не удалось отправить прощание: %s", e)

    context.user_data.pop("state", None)


async def cmd_tickets(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_operator(update.effective_user.id):
        await update.message.reply_text("⛔ Команда только для операторов.")
        return

    open_tickets = [
        t for t in db.tickets.values()
        if t.status in ("open", "in_progress")
    ]

    if not open_tickets:
        await update.message.reply_text("🎉 Нет открытых тикетов! Можно отдыхать ☕")
        return

    for t in sorted(open_tickets, key=lambda x: x.ticket_id):
        status = (
            "🟡 Ожидает" if t.status == "open"
            else f"🟢 В работе (оператор {t.operator_id})"
        )
        keyboard = []
        if t.status == "open":
            keyboard = [[InlineKeyboardButton(
                f"📥 Принять #{t.ticket_id}",
                callback_data=f"take_{t.ticket_id}",
            )]]

        await update.message.reply_text(
            f"🎫 <b>Тикет #{t.ticket_id}</b>\n"
            f"👤 {t.username} (ID: <code>{t.user_id}</code>)\n"
            f"📋 {t.problem[:200]}\n"
            f"📊 {status}\n"
            f"🕐 {t.created_at}\n"
            f"💬 Сообщений: {t.messages_count}",
            reply_markup=InlineKeyboardMarkup(keyboard) if keyboard else None,
            parse_mode="HTML",
        )


# ══════════════════════════════════════════════════════════════
# ОБРАБОТЧИКИ — ТОЛЬКО ДЛЯ АДМИНА
# ══════════════════════════════════════════════════════════════

async def cmd_addop(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Добавить оператора: /addop <id>"""
    if not is_admin(update.effective_user.id):
        await update.message.reply_text("⛔ Команда только для администратора.")
        return

    if not context.args:
        await update.message.reply_text(
            "📝 <b>Использование:</b> /addop &lt;user_id&gt;\n\n"
            "Пример: <code>/addop 123456789</code>\n\n"
            "💡 Пользователь может узнать свой ID через @userinfobot",
            parse_mode="HTML",
        )
        return

    try:
        target_id = int(context.args[0])
    except ValueError:
        await update.message.reply_text("❌ Неверный ID. Укажите числовой ID.")
        return

    if target_id == ADMIN_ID:
        await update.message.reply_text("ℹ️ Вы уже главный администратор!")
        return

    if db.add_operator(target_id):
        await update.message.reply_text(
            f"✅ Оператор <code>{target_id}</code> успешно добавлен!",
            parse_mode="HTML",
        )
        # Уведомить нового оператора
        try:
            await context.bot.send_message(
                chat_id=target_id,
                text="🎉 <b>Вы назначены оператором техподдержки!</b>\n\n"
                     "Теперь вам доступны команды:\n"
                     "/tickets — открытые тикеты\n"
                     "/close — завершить диалог\n\n"
                     "Нажмите /start для начала работы.",
                parse_mode="HTML",
            )
        except Exception:
            await update.message.reply_text(
                "⚠️ Не удалось уведомить пользователя. "
                "Возможно, он ещё не запускал бота."
            )
    else:
        await update.message.reply_text(
            f"ℹ️ Пользователь <code>{target_id}</code> уже является оператором.",
            parse_mode="HTML",
        )


async def cmd_removeop(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Удалить оператора: /removeop <id>"""
    if not is_admin(update.effective_user.id):
        await update.message.reply_text("⛔ Команда только для администратора.")
        return

    if not context.args:
        await update.message.reply_text(
            "📝 <b>Использование:</b> /removeop &lt;user_id&gt;",
            parse_mode="HTML",
        )
        return

    try:
        target_id = int(context.args[0])
    except ValueError:
        await update.message.reply_text("❌ Неверный ID.")
        return

    if db.remove_operator(target_id):
        await update.message.reply_text(
            f"✅ Оператор <code>{target_id}</code> удалён.",
            parse_mode="HTML",
        )
        try:
            await context.bot.send_message(
                chat_id=target_id,
                text="ℹ️ Вы больше не являетесь оператором техподдержки.",
            )
        except Exception:
            pass
    else:
        await update.message.reply_text(
            f"ℹ️ Пользователь <code>{target_id}</code> не найден в списке операторов.",
            parse_mode="HTML",
        )


async def cmd_banop(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Заблокировать оператора: /banop <id>"""
    if not is_admin(update.effective_user.id):
        await update.message.reply_text("⛔ Команда только для администратора.")
        return

    if not context.args:
        await update.message.reply_text(
            "📝 <b>Использование:</b> /banop &lt;user_id&gt;",
            parse_mode="HTML",
        )
        return

    try:
        target_id = int(context.args[0])
    except ValueError:
        await update.message.reply_text("❌ Неверный ID.")
        return

    if db.ban_operator(target_id):
        # Закрыть активные сессии заблокированного оператора
        if target_id in db.operator_sessions:
            user_id = db.operator_sessions.pop(target_id)
            ticket = db.get_user_ticket(user_id)
            if ticket:
                ticket.status = "open"
                ticket.operator_id = None
                db.save()

        await update.message.reply_text(
            f"🚫 Оператор <code>{target_id}</code> заблокирован.\n"
            "Его активные диалоги переведены в ожидание.",
            parse_mode="HTML",
        )
        try:
            await context.bot.send_message(
                chat_id=target_id,
                text="🚫 Ваш доступ оператора заблокирован администратором.",
            )
        except Exception:
            pass
    else:
        await update.message.reply_text(
            f"ℹ️ Пользователь <code>{target_id}</code> не найден в списке операторов.",
            parse_mode="HTML",
        )


async def cmd_unbanop(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Разблокировать оператора: /unbanop <id>"""
    if not is_admin(update.effective_user.id):
        await update.message.reply_text("⛔ Команда только для администратора.")
        return

    if not context.args:
        await update.message.reply_text(
            "📝 <b>Использование:</b> /unbanop &lt;user_id&gt;",
            parse_mode="HTML",
        )
        return

    try:
        target_id = int(context.args[0])
    except ValueError:
        await update.message.reply_text("❌ Неверный ID.")
        return

    if db.unban_operator(target_id):
        await update.message.reply_text(
            f"✅ Оператор <code>{target_id}</code> разблокирован.",
            parse_mode="HTML",
        )
        try:
            await context.bot.send_message(
                chat_id=target_id,
                text="✅ Ваш доступ оператора восстановлен!\n"
                     "Нажмите /start для начала работы.",
            )
        except Exception:
            pass
    else:
        await update.message.reply_text(
            f"ℹ️ Пользователь <code>{target_id}</code> не найден в списке заблокированных операторов.",
            parse_mode="HTML",
        )


async def cmd_listops(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Список всех операторов."""
    if not is_admin(update.effective_user.id):
        await update.message.reply_text("⛔ Команда только для администратора.")
        return

    if not db.operators:
        await update.message.reply_text(
            "📋 <b>Список операторов пуст</b>\n\n"
            "Добавьте операторов командой /addop &lt;id&gt;",
            parse_mode="HTML",
        )
        return

    lines = ["👥 <b>Список операторов:</b>\n"]
    
    for op_id in sorted(db.operators):
        status = "🚫 заблокирован" if op_id in db.banned_operators else "✅ активен"
        # Проверяем, ведёт ли оператор диалог
        in_session = "💬 в диалоге" if op_id in db.operator_sessions else ""
        lines.append(f"• <code>{op_id}</code> — {status} {in_session}")

    lines.append(f"\n📊 Всего: {len(db.operators)} операторов")
    lines.append(f"🚫 Заблокировано: {len(db.banned_operators)}")

    await update.message.reply_text("\n".join(lines), parse_mode="HTML")


async def cmd_listbans(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Список заблокированных пользователей."""
    if not is_admin(update.effective_user.id):
        await update.message.reply_text("⛔ Команда только для администратора.")
        return

    if not db.banned_users:
        await update.message.reply_text("📋 Список заблокированных пользователей пуст.")
        return

    lines = ["🚫 <b>Заблокированные пользователи:</b>\n"]
    for uid in sorted(db.banned_users):
        lines.append(f"• <code>{uid}</code>")

    lines.append(f"\n📊 Всего: {len(db.banned_users)}")
    await update.message.reply_text("\n".join(lines), parse_mode="HTML")


async def cmd_ban(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Заблокировать пользователя: /ban <id>"""
    if not is_admin(update.effective_user.id):
        await update.message.reply_text("⛔ Команда только для администратора.")
        return

    if not context.args:
        await update.message.reply_text(
            "📝 <b>Использование:</b> /ban &lt;user_id&gt;",
            parse_mode="HTML",
        )
        return

    try:
        target = int(context.args[0])
    except ValueError:
        await update.message.reply_text("❌ Неверный ID.")
        return

    if target == ADMIN_ID:
        await update.message.reply_text("🤔 Вы не можете заблокировать себя.")
        return

    db.banned_users.add(target)
    db.save()
    await update.message.reply_text(
        f"🚫 Пользователь <code>{target}</code> заблокирован.",
        parse_mode="HTML",
    )


async def cmd_unban(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Разблокировать пользователя: /unban <id>"""
    if not is_admin(update.effective_user.id):
        await update.message.reply_text("⛔ Команда только для администратора.")
        return

    if not context.args:
        await update.message.reply_text(
            "📝 <b>Использование:</b> /unban &lt;user_id&gt;",
            parse_mode="HTML",
        )
        return

    try:
        target = int(context.args[0])
    except ValueError:
        await update.message.reply_text("❌ Неверный ID.")
        return

    if target in db.banned_users:
        db.banned_users.discard(target)
        db.save()
        await update.message.reply_text(
            f"✅ Пользователь <code>{target}</code> разблокирован.",
            parse_mode="HTML",
        )
    else:
        await update.message.reply_text(
            f"ℹ️ Пользователь <code>{target}</code> не найден в списке заблокированных.",
            parse_mode="HTML",
        )


async def cmd_broadcast(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Рассылка всем пользователям: /broadcast <текст>"""
    if not is_admin(update.effective_user.id):
        await update.message.reply_text("⛔ Команда только для администратора.")
        return

    if not context.args:
        await update.message.reply_text(
            "📝 <b>Использование:</b> /broadcast &lt;текст&gt;\n\n"
            "Рассылка всем пользователям, которые обращались в поддержку.",
            parse_mode="HTML",
        )
        return

    text = " ".join(context.args)
    unique_users = set(t.user_id for t in db.tickets.values())
    unique_users -= db.banned_users  # Не отправляем забаненным
    sent, failed = 0, 0

    await update.message.reply_text(f"📢 Начинаю рассылку {len(unique_users)} пользователям...")

    for uid in unique_users:
        try:
            await context.bot.send_message(
                chat_id=uid,
                text=f"📢 <b>Объявление от поддержки</b>\n\n{text}",
                parse_mode="HTML",
            )
            sent += 1
        except Exception:
            failed += 1

    await update.message.reply_text(
        f"📢 <b>Рассылка завершена!</b>\n\n"
        f"✅ Доставлено: {sent}\n"
        f"❌ Ошибок: {failed}",
        parse_mode="HTML",
    )


async def cmd_opcast(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Рассылка только операторам: /opcast <текст>"""
    if not is_admin(update.effective_user.id):
        await update.message.reply_text("⛔ Команда только для администратора.")
        return

    if not context.args:
        await update.message.reply_text(
            "📝 <b>Использование:</b> /opcast &lt;текст&gt;\n\n"
            "Рассылка сообщения всем активным операторам.",
            parse_mode="HTML",
        )
        return

    text = " ".join(context.args)
    active_ops = db.get_active_operators()
    sent, failed = 0, 0

    for op_id in active_ops:
        try:
            await context.bot.send_message(
                chat_id=op_id,
                text=f"📣 <b>Сообщение от администратора</b>\n\n{text}",
                parse_mode="HTML",
            )
            sent += 1
        except Exception:
            failed += 1

    await update.message.reply_text(
        f"📣 <b>Рассылка операторам завершена!</b>\n\n"
        f"✅ Доставлено: {sent}\n"
        f"❌ Ошибок: {failed}",
        parse_mode="HTML",
    )


async def cmd_help(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user_id = update.effective_user.id

    if is_admin(user_id):
        text = (
            "👑 <b>Команды администратора</b>\n\n"
            
            "📋 <b>Тикеты:</b>\n"
            "/tickets — открытые тикеты\n"
            "/close — завершить диалог\n\n"
            
            "👥 <b>Операторы:</b>\n"
            "/addop &lt;id&gt; — добавить\n"
            "/removeop &lt;id&gt; — удалить\n"
            "/banop &lt;id&gt; — заблокировать\n"
            "/unbanop &lt;id&gt; — разблокировать\n"
            "/listops — список операторов\n\n"
            
            "👤 <b>Пользователи:</b>\n"
            "/ban &lt;id&gt; — заблокировать\n"
            "/unban &lt;id&gt; — разблокировать\n"
            "/listbans — список забаненных\n\n"
            
            "📢 <b>Рассылки:</b>\n"
            "/broadcast &lt;текст&gt; — всем пользователям\n"
            "/opcast &lt;текст&gt; — только операторам"
        )
    elif is_operator(user_id):
        text = (
            "👨‍💻 <b>Команды оператора</b>\n\n"
            "/tickets — открытые тикеты\n"
            "/close — завершить диалог\n"
            "/help — эта справка"
        )
    else:
        text = (
            "ℹ️ <b>Помощь</b>\n\n"
            "/start — главное меню\n"
            "/help — эта справка\n\n"
            "Нажмите /start и выберите нужное действие!"
        )

    await update.message.reply_text(text, parse_mode="HTML")


# ══════════════════════════════════════════════════════════════
# ЗАПУСК
# ══════════════════════════════════════════════════════════════

def main():
    if BOT_TOKEN == "СЮДА_ВСТАВЬ_ТОКЕН_БОТА":
        print("=" * 60)
        print("❌ ОШИБКА: Укажите токен бота!")
        print()
        print("  Вариант 1: замените BOT_TOKEN в коде")
        print("  Вариант 2: export BOT_TOKEN='ваш_токен'")
        print()
        print("  Получить токен: https://t.me/BotFather")
        print("=" * 60)
        return

    if ADMIN_ID == 123456789:
        print("=" * 60)
        print("⚠️  ВНИМАНИЕ: Укажите свой ADMIN_ID!")
        print("   Узнать ID: https://t.me/userinfobot")
        print("=" * 60)

    print("🚀 Запуск бота техподдержки...")
    print(f"   👑 Админ: {ADMIN_ID}")
    print(f"   👥 Операторов: {len(db.operators)}")
    print(f"   📁 Данные: {DATA_FILE}")

    app = Application.builder().token(BOT_TOKEN).build()

    # Общие команды
    app.add_handler(CommandHandler("start", cmd_start))
    app.add_handler(CommandHandler("help", cmd_help))
    
    # Команды оператора
    app.add_handler(CommandHandler("close", cmd_close))
    app.add_handler(CommandHandler("tickets", cmd_tickets))
    
    # Команды админа — управление операторами
    app.add_handler(CommandHandler("addop", cmd_addop))
    app.add_handler(CommandHandler("removeop", cmd_removeop))
    app.add_handler(CommandHandler("banop", cmd_banop))
    app.add_handler(CommandHandler("unbanop", cmd_unbanop))
    app.add_handler(CommandHandler("listops", cmd_listops))
    
    # Команды админа — управление пользователями
    app.add_handler(CommandHandler("ban", cmd_ban))
    app.add_handler(CommandHandler("unban", cmd_unban))
    app.add_handler(CommandHandler("listbans", cmd_listbans))
    
    # Команды админа — рассылки
    app.add_handler(CommandHandler("broadcast", cmd_broadcast))
    app.add_handler(CommandHandler("opcast", cmd_opcast))

    # Кнопки
    app.add_handler(CallbackQueryHandler(callback_handler))

    # Сообщения
    app.add_handler(MessageHandler(
        filters.TEXT | filters.PHOTO | filters.Document.ALL |
        filters.Sticker.ALL | filters.VOICE | filters.VIDEO_NOTE,
        handle_user_message,
    ))

    print("✅ Бот запущен! Ctrl+C для остановки.\n")
    app.run_polling(drop_pending_updates=True)


if __name__ == "__main__":
    main()
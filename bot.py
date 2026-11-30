import hashlib
import html
import json
import logging
import os
import re
import secrets
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from functools import partial
from pathlib import Path

from storage import Storage
from telegram import Telegram, TelegramError

ROOT = Path(__file__).resolve().parent
CHANNEL = "https://t.me/str1mer_cfg"
BUY = "https://t.me/Str1MerOFC"
REVIEWS = "https://t.me/str1merreviews"
DEFAULT_PRICES = "Рассылка поста:\n1 час — 289 ₽\n5 часов — 689 ₽\n24 часа — 999 ₽\n\nОбязательная подписка:\n1 человек — 2 ₽\nОт 50 человек"
TOKEN = re.compile(r"[0-9]+:[A-Za-z0-9_-]{20,}")
CHAT_REF = re.compile(r"(?:@[A-Za-z0-9_]{5,32}|-100[0-9]+)")
INVITE = re.compile(r"https://t\.me/(?:\+[A-Za-z0-9_-]+|joinchat/[A-Za-z0-9_-]+|[A-Za-z0-9_]{5,32})")
PAGE_SIZE = 7
LOG = logging.getLogger("str1mer")
PUBLISH_CHANNEL_ID = -1003886867506


def esc(value):
    return html.escape(str(value))


def button(text, action=None, *, url=None, style=None):
    result = {"text": text}
    result.update({"url": url} if url else {"callback_data": action})
    if style:
        result["style"] = style
    return result


def back(action="home"):
    return [button("↩ Назад", action, style="primary")]


def keyboard(rows):
    return {"inline_keyboard": rows}


def quote(text):
    return f"<blockquote>{text}</blockquote>"


def valid_admin_id(value):
    return type(value) is int and 0 < value < 2**52


def read_admin_id(number, *, other=None):
    while True:
        value = input(f"Telegram ID администратора №{number}: ").strip()
        if not re.fullmatch(r"[0-9]{1,16}", value) or not valid_admin_id(int(value)):
            print("Введи числовой Telegram ID.")
            continue
        admin_id = int(value)
        if admin_id == other:
            print("У второго администратора должен быть другой ID.")
            continue
        return admin_id


def save_config(path, config):
    temp = path.with_suffix(".tmp")
    with os.fdopen(os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w", encoding="utf-8") as file:
        json.dump(config, file, indent=2)
    temp.replace(path)


def read_bot_token(expected_bot_id=None):
    while True:
        value = input("Вставь токен бота из @BotFather и нажми Enter: ")
        token = value.strip("\ufeff \r\n\t")
        if len(token) >= 2 and token[0] in ("`", "'", '"') and token[-1] == token[0]:
            token = token[1:-1].strip()
        if not TOKEN.fullmatch(token):
            print("Неверный формат. Скопируй только строку токена из @BotFather: цифры, двоеточие и ключ.")
            continue
        try:
            info = Telegram(token).call("getMe")
        except TelegramError as error:
            if error.code not in {401, 404}:
                raise
            print("Telegram отклонил токен. Скопируй действующий токен из @BotFather и попробуй ещё раз.")
            continue
        if expected_bot_id is not None and info["id"] != expected_bot_id:
            print("Токен от другого бота. Вставь новый токен этого же бота, чтобы сохранить его базу и ссылки.")
            continue
        return token, info


def load_config(path):
    if not path.exists():
        token, bot_info = read_bot_token()
        first = read_admin_id(1)
        second = read_admin_id(2, other=first)
        config = {"token": token, "admin_ids": [first, second], "bot_id": bot_info["id"]}
        save_config(path, config)
        return config

    config = json.loads(path.read_text(encoding="utf-8"))
    changed = False
    if not TOKEN.fullmatch(config.get("token", "")):
        config["token"], _ = read_bot_token(config["bot_id"])
        changed = True
    if "admin_ids" not in config and valid_admin_id(config.get("admin_id")):
        first = config["admin_id"]
        second = read_admin_id(2, other=first)
        config["admin_ids"] = [first, second]
        del config["admin_id"]
        changed = True

    ids = config.get("admin_ids")
    if (not isinstance(ids, list) or len(ids) != 2 or not all(map(valid_admin_id, ids))
            or ids[0] == ids[1]):
        raise ValueError("В data/config.json должны быть два разных числовых ID в admin_ids.")
    if changed:
        save_config(path, config)
    return config


def clear_token(path):
    if not path.exists():
        print("Сохранённого токена нет.")
        return
    config = json.loads(path.read_text(encoding="utf-8"))
    if "token" not in config:
        print("Сохранённого токена нет.")
        return
    del config["token"]
    save_config(path, config)
    print("Токен удалён. Запусти start.bat и вставь новый токен этого бота.")


class Str1Mer:
    def __init__(self, api, db, info, admin_ids):
        self.api = api
        self.db = db
        self.info = info
        self.admin_ids = frozenset(admin_ids)
        self.photo_ids = {}
        self.requests = ThreadPoolExecutor(max_workers=5, thread_name_prefix="telegram-extra")

    def send(self, chat, text, rows=()):
        return self.api.call("sendMessage", chat_id=chat, text=text, parse_mode="HTML",
                             reply_markup=keyboard(rows), link_preview_options={"is_disabled": True})

    def photo_cache(self, art, path):
        if art not in self.photo_ids:
            digest = hashlib.sha256(path.read_bytes()).hexdigest()
            key = f"cover:{self.info['id']}:{art}"
            row = self.db.one("SELECT value FROM settings WHERE key=?", key)
            prefix = digest + ":"
            cached = row["value"][len(prefix):] if row and row["value"].startswith(prefix) else None
            self.photo_ids[art] = (key, prefix, cached)
        return self.photo_ids[art]

    def photo_screen(self, chat, text, rows, art, old):
        path = ROOT / "assets" / f"{art}.jpg"
        key, prefix, cached = self.photo_cache(art, path)
        fields = dict(chat_id=chat, reply_markup=keyboard(rows))
        editing = bool(old and old.get("photo"))

        while True:
            try:
                if editing:
                    media = {"type": "photo", "media": cached or "attach://cover", "caption": text,
                             "parse_mode": "HTML"}
                    upload = None if cached else ("cover", path)
                    result = self.api.call("editMessageMedia", upload=upload, message_id=old["message_id"],
                                           media=media, **fields)
                elif cached:
                    result = self.api.call("sendPhoto", photo=cached, caption=text, parse_mode="HTML", **fields)
                else:
                    result = self.api.call("sendPhoto", upload=("photo", path), caption=text,
                                           parse_mode="HTML", **fields)
                break
            except TelegramError as error:
                description = str(error).lower()
                if editing and "message is not modified" in description:
                    return old
                if error.code == 400 and cached and any(fragment in description for fragment in (
                        "file identifier", "file reference", "file_reference")):
                    self.photo_ids[art] = (key, prefix, None)
                    self.db.write("DELETE FROM settings WHERE key=?", key)
                    cached = None
                    continue
                if error.code != 400 or not editing:
                    raise
                editing = False

        if not cached:
            file_id = result["photo"][-1]["file_id"]
            self.db.write("INSERT INTO settings(key,value) VALUES(?,?) "
                          "ON CONFLICT(key) DO UPDATE SET value=excluded.value", key, prefix + file_id)
            self.photo_ids[art] = (key, prefix, file_id)
        if old and not editing:
            self.dismiss(chat, old["message_id"])
        return result

    def screen(self, chat, text, rows=(), art=None, old=None):
        if art:
            return self.photo_screen(chat, text, rows, art, old)
        if old and old.get("text"):
            try:
                return self.api.call("editMessageText", chat_id=chat, message_id=old["message_id"],
                                     text=text, parse_mode="HTML", reply_markup=keyboard(rows),
                                     link_preview_options={"is_disabled": True})
            except TelegramError as error:
                if "message is not modified" in str(error).lower():
                    return old
                if error.code != 400:
                    raise
        result = self.send(chat, text, rows)
        if old:
            self.dismiss(chat, old["message_id"])
        return result

    def dismiss(self, chat, message_id):
        try:
            self.api.call("deleteMessage", chat_id=chat, message_id=message_id)
        except TelegramError as error:
            LOG.info("Удаление сообщения пропущено: код %s", error.code)

    def clear(self, chat):
        self.db.write("DELETE FROM drafts WHERE user_id=?", chat)

    def draft(self, chat, step, **data):
        self.db.write(
            "INSERT INTO drafts(user_id,step,data) VALUES(?,?,?) "
            "ON CONFLICT(user_id) DO UPDATE SET step=excluded.step,data=excluded.data",
            chat, step, json.dumps(data, ensure_ascii=False),
        )

    def ask(self, chat, text, destination="a", old=None):
        return self.screen(chat, text, [[button("✖ Отмена", destination, style="danger")]], old=old)

    def link(self, file):
        return f"https://t.me/{self.info['username']}?start=f_{file['slug']}"

    def file_by_slug(self, slug):
        return self.db.one("SELECT * FROM files WHERE slug=?", slug)

    def file_caption(self, file):
        version = f"\n🏷 Версия: {esc(file['version'])}" if file["version"] else ""
        return f"📄 <b>{esc(file['title'])}</b>{version}\n\n{esc(file['description'])}"

    def user_screen(self, action, user, old=None):
        chat = user["id"]
        if action == "home":
            self.clear(chat)
            return self.screen(chat, "👋 Привет!\n📂 Я храню файлы с канала @str1mer_cfg!\n"
                               "✍️ Используй кнопки ниже для навигации", [
                [button("📢 Наш канал", url=CHANNEL, style="danger"),
                 button("📋 Команды", "help", style="danger")],
                [button("👤 Профиль", "profile", style="success"), button("📥 Предложка", "suggest")],
            ], "home", old)
        if action == "help":
            text = quote("ℹ️ <b>Помощь</b>") + "\n\n" + quote(
                "/start — Главное меню\n/profile — Мой профиль\n"
                "/ads — Реклама и сотрудничество\n/help — Эта справка")
            return self.screen(chat, text, [back()], "home", old)
        if action == "profile":
            count = self.db.one("SELECT COUNT(*) AS n FROM downloads WHERE user_id=?", chat)["n"]
            name = " ".join(filter(None, (user.get("first_name"), user.get("last_name"))))
            handle = f"@{esc(user['username'])}" if user.get("username") else "—"
            details = f"🪪 ID: <code>{chat}</code>\n👤 Имя: {esc(name)}\n📁 Username: {handle}\n📥 Файлов получено: {count}"
            return self.screen(chat, quote("👤 <b>Профиль</b>") + "\n\n" + quote(details),
                               [[button("📄 Скачанные файлы", "h:0")], back()], "profile", old)
        if action == "suggest":
            self.draft(chat, "suggest_demo")
            return self.screen(chat, "<b>Предложка</b>\n\n"
                               "1. Отправь видео-демонстрацию или фото.\n"
                               "2. Отправь файл с описанием в подписи или пришли описание следующим сообщением.",
                               [back()], "suggest", old)
        if action == "ads":
            text = quote("📣 <b>Реклама / Спонсорство</b>") + "\n\n" + quote(
                "Размести свою рекламу в нашем сообществе.\nВыбери нужный раздел ниже.")
            return self.screen(chat, text, [
                [button("Цены", "prices")], [button("Купить", url=BUY)],
                [button("Отзывы", url=REVIEWS)], [button("Закрыть", "close")],
            ], old=old)
        if action == "prices":
            prices = self.db.one("SELECT value FROM settings WHERE key='prices'")
            total = self.db.one("SELECT COUNT(*) AS n FROM users")["n"]
            text = quote("🤖 <b>Реклама в боте</b>") + "\n\n" + quote(
                esc(prices["value"] if prices else DEFAULT_PRICES)) + "\n\n" + quote(
                f"👤 Открыли бота: {total}\nОтзывы: <a href=\"{REVIEWS}\">@str1merreviews</a>")
            return self.screen(chat, text, [[button("Купить", url=BUY)],
                                           back("ads"), [button("Закрыть", "close")]], old=old)

    def page(self, chat, prefix, requested, old):
        sources = {
            "h": ("SELECT f.* FROM downloads d JOIN files f ON f.id=d.file_id WHERE d.user_id=? "
                  "ORDER BY d.received_at DESC, f.id DESC", (chat,)),
            "af": ("SELECT * FROM files ORDER BY id DESC", ()),
            "ac": ("SELECT * FROM channels ORDER BY rowid", ()),
            "as": ("SELECT * FROM submissions WHERE status='pending' ORDER BY id", ()),
        }
        sql, args = sources[prefix]
        count = self.db.one(f"SELECT COUNT(*) AS n FROM ({sql})", *args)["n"]
        pages = max(1, (count + PAGE_SIZE - 1) // PAGE_SIZE)
        page = min(requested, pages - 1)
        items = self.db.rows(sql + " LIMIT ? OFFSET ?", *args, PAGE_SIZE, page * PAGE_SIZE)
        rows = []
        if prefix in {"h", "af"}:
            for item in items:
                label = item["title"] if item["active"] else "⏸ " + item["title"]
                action = f"view:{item['slug']}" if prefix == "h" else f"manage:{item['id']}"
                rows.append([button(label, action)])
        elif prefix == "ac":
            rows = [[button(ch["title"][:60], f"channel:{ch['id']}")] for ch in items]
            rows.append([button("➕ Добавить канал", "a:addchannel")])
        else:
            rows = [[button(f"#{s['id']} · {s['original'][:45]}", f"review:{s['id']}")] for s in items]
        controls = []
        if page:
            controls.append(button("←", f"{prefix}:{page - 1}"))
        if page + 1 < pages:
            controls.append(button("→", f"{prefix}:{page + 1}"))
        if controls:
            rows.append(controls)
        titles = {"h": "📥 Скачанные файлы", "af": "📂 Файлы", "ac": "🔔 Обязательные подписки", "as": "📬 Заявки"}
        action = "Выбери файл, чтобы открыть описание и действия." if prefix == "h" else "Выбери запись."
        text = f"<b>{titles[prefix]}</b>\n\n{action if count else 'Здесь пока пусто.'}\nСтраница {page + 1}/{pages}."
        rows.append(back("profile" if prefix == "h" else "a"))
        return self.screen(chat, text, rows, "history" if prefix == "h" else None, old)

    def is_subscribed(self, chat, channel):
        member = self.api.call("getChatMember", chat_id=channel["id"], user_id=chat)
        return (member["status"] in {"creator", "administrator", "member"} or
                (member["status"] == "restricted" and member.get("is_member")))

    def issue(self, chat, slug, old=None):
        file = self.file_by_slug(slug)
        if not file or not file["active"]:
            return self.screen(chat, "Этот файл скрыт или ссылка недействительна.", [back()], old=old)
        channels = self.db.rows("SELECT * FROM channels")
        try:
            results = self.requests.map(partial(self.is_subscribed, chat), channels)
            missing = [channel for channel, subscribed in zip(channels, results) if not subscribed]
        except TelegramError:
            return self.screen(chat, "Проверка подписок временно недоступна. Попробуй ещё раз.",
                               [[button("Повторить", f"get:{slug}", style="primary")], back()], "gate", old)
        if missing:
            rows = [[button(ch["title"][:60], url=ch["url"])] for ch in missing]
            rows.extend([[button("☑ Проверить условия", f"get:{slug}", style="danger")], back()])
            return self.screen(chat, "<b>Доступ ограничен</b>\n\n"
                               "Для получения файла подпишись на каналы ниже.", rows, "gate", old)

        try:
            self.api.call("sendDocument", chat_id=chat, document=file["file_id"], caption=self.file_caption(file),
                          parse_mode="HTML", reply_markup=keyboard([
                              [button("📥 Скачанные файлы", "h:0")], back(),
                          ]))
        except TelegramError as error:
            if error.code != 400:
                raise
            return self.screen(chat, "Telegram не смог отправить файл. Напиши администратору.",
                               [[button("Написать", url=BUY)], back()], old=old)
        self.db.write("INSERT OR IGNORE INTO downloads(user_id,file_id) VALUES(?,?)", chat, file["id"])
        if old and not old.get("document"):
            self.dismiss(chat, old["message_id"])

    def stats(self, chat, old):
        row = self.db.one("SELECT (SELECT COUNT(*) FROM users) AS users, "
                          "(SELECT COUNT(*) FROM files WHERE active=1) AS files, "
                          "(SELECT COUNT(*) FROM downloads) AS downloads, "
                          "(SELECT COUNT(*) FROM channels) AS channels, "
                          "(SELECT COUNT(*) FROM submissions WHERE status='pending') AS pending, "
                          "(SELECT COUNT(*) FROM broadcasts WHERE reported=0) AS broadcasts")
        text = (f"<b>📊 Статистика</b>\n\nПользователи: {row['users']}\nАктивные файлы: {row['files']}\n"
                f"Выдано пользователям (без повторов): {row['downloads']}\n"
                f"Каналы подписки: {row['channels']}\nЗаявки на проверке: {row['pending']}\n"
                f"Рассылки в очереди или без отчёта: {row['broadcasts']}")
        self.screen(chat, text, [back("a")], old=old)

    def show_admin(self, chat, old=None):
        self.clear(chat)
        return self.screen(chat, "<b>⚙ Админ-панель Str1Mer Files</b>", [
            [button("➕ Добавить файл", "a:add", style="success")],
            [button("📂 Файлы", "af:0"), button("📬 Заявки", "as:0")],
            [button("🔔 Обязательные подписки", "ac:0")],
            [button("👤 Выдать админку в канале", "a:grantpost")],
            [button("📢 Рассылка", "a:broadcast"), button("📊 Статистика", "a:stats")],
            [button("💵 Изменить цены", "a:prices")], back(),
        ], old=old)

    def manage_file(self, chat, file_id, old=None):
        item = self.db.one("SELECT * FROM files WHERE id=?", file_id)
        if not item:
            return self.page(chat, "af", 0, old)
        text = self.file_caption(item) + f"\n\n{'🟢 Активен' if item['active'] else '⏸ Скрыт'}\n<code>{self.link(item)}</code>"
        return self.screen(chat, text, [
            [button("🔗 Открыть ссылку", url=self.link(item))],
            [button("✏ Изменить карточку", f"edit:{file_id}"), button("📎 Заменить файл", f"replace:{file_id}")],
            [button("⏸ Скрыть" if item["active"] else "▶ Включить", f"toggle:{file_id}")],
            back("af:0"),
        ], old=old)

    def review(self, chat, ref, old):
        item = self.db.one("SELECT * FROM submissions WHERE id=? AND status='pending'", ref)
        if not item:
            return self.screen(chat, "Заявка уже обработана.", [back("as:0")], old=old)
        if old and old.get("text"):
            self.dismiss(chat, old["message_id"])
        kind = item["demo_type"]
        self.api.call("sendPhoto" if kind == "photo" else "sendVideo",
                      chat_id=chat, **{kind: item["demo_id"]})
        self.api.call("sendDocument", chat_id=chat, document=item["file_id"])
        self.send(chat, f"<b>Заявка #{ref}</b>\nАвтор: <code>{item['user_id']}</code>\n"
                  f"Файл: {esc(item['original'][:160])}\n\n{esc(item['description'])}", [
            [button("✅ Одобрить и оформить", f"approve:{ref}", style="success")],
            [button("Отклонить", f"reject:{ref}", style="danger")], back("as:0"),
        ])

    def packet(self, message, document):
        return {"file_id": document["file_id"], "original": document.get("file_name") or "Файл",
                "source": message["message_id"]}

    def publish(self, chat, data):
        slug = secrets.token_urlsafe(12)
        ref = data.get("submission")
        file_id = data.get("edit")
        with self.db.connection() as db:
            if ref:
                claimed = db.execute("UPDATE submissions SET status='approved' WHERE id=? AND status='pending'", (ref,))
                if not claimed.rowcount:
                    db.execute("DELETE FROM drafts WHERE user_id=?", (chat,))
                    return self.send(chat, "Заявка уже обработана.", [back("as:0")])
            if file_id:
                db.execute("UPDATE files SET title=?,description=?,version=? WHERE id=?",
                           (data["title"], data["description"], data["version"], file_id))
            else:
                file_id = db.execute(
                    "INSERT INTO files(slug,file_id,original,title,description,version) VALUES(?,?,?,?,?,?)",
                    (slug, data["file_id"], data["original"], data["title"], data["description"], data["version"]),
                ).lastrowid
            db.execute("DELETE FROM drafts WHERE user_id=?", (chat,))
        item = self.db.one("SELECT * FROM files WHERE id=?", file_id)
        self.send(chat, f"✅ <b>{esc(item['title'])}</b>\n\nСсылка для выдачи\n<code>{self.link(item)}</code>", [
            [button("🔗 Открыть ссылку", url=self.link(item))], back("a"),
        ])
        if ref:
            author = self.db.one("SELECT user_id FROM submissions WHERE id=?", ref)["user_id"]
            self.notify(author, f"✅ Заявка #{ref} одобрена.\n{self.link(item)}")

    def notify(self, chat, text):
        try:
            self.send(chat, text)
        except TelegramError as error:
            LOG.info("Уведомление не отправлено: код %s", error.code)

    def add_channel(self, chat, text):
        parts = text.split()
        if (len(parts) not in {1, 2} or not CHAT_REF.fullmatch(parts[0])
                or (len(parts) == 2 and not INVITE.fullmatch(parts[1]))):
            return self.send(chat, "Введи @username или -100… и, через пробел, ссылку приглашения.")
        target = parts[0] if parts[0].startswith("@") else int(parts[0])
        try:
            info = self.api.call("getChat", chat_id=target)
            member = self.api.call("getChatMember", chat_id=info["id"], user_id=self.info["id"])
        except TelegramError:
            return self.send(chat, "Канал недоступен. Проверь ID и добавь бота в администраторы.")
        if info["type"] != "channel" or member["status"] not in {"administrator", "creator"}:
            return self.send(chat, "Добавь бота в администраторы канала и повтори ввод.")
        handle = info.get("username")
        url = parts[1] if len(parts) == 2 else f"https://t.me/{handle}" if handle else None
        if not url:
            return self.send(chat, "Для закрытого канала укажи ссылку приглашения после числового ID.")
        existing = self.db.one("SELECT id FROM channels WHERE id=?", info["id"])
        if not existing and self.db.one("SELECT COUNT(*) AS n FROM channels")["n"] >= 25:
            return self.send(chat, "Достигнут лимит в 25 каналов. Удали один канал перед добавлением.")
        self.db.write(
            "INSERT INTO channels(id,title,url) VALUES(?,?,?) "
            "ON CONFLICT(id) DO UPDATE SET title=excluded.title,url=excluded.url",
            info["id"], info["title"], url,
        )
        self.clear(chat)
        return self.send(chat, f"✅ Канал «{esc(info['title'])}» добавлен.", [back("ac:0")])

    def save_submission(self, chat, data, description):
        with self.db.connection() as db:
            ref = db.execute(
                "INSERT INTO submissions(user_id,demo_type,demo_id,file_id,original,description) VALUES(?,?,?,?,?,?)",
                (chat, data["demo_type"], data["demo_id"], data["file_id"], data["original"], description),
            ).lastrowid
            db.execute("DELETE FROM drafts WHERE user_id=?", (chat,))
        self.send(chat, f"✅ Заявка #{ref} отправлена на проверку.", [back()])
        for admin_id in self.admin_ids:
            try:
                self.send(admin_id, f"📬 Новая заявка #{ref}.", [
                    [button("Открыть заявку", f"review:{ref}")],
                ])
            except TelegramError as error:
                LOG.info("Уведомление администратору пропущено: код %s", error.code)

    def grant_channel_publishing(self, chat, text):
        if not re.fullmatch(r"[0-9]{1,16}", text) or not valid_admin_id(int(text)):
            return self.ask(chat, "Введи числовой Telegram ID пользователя.")
        user_id = int(text)
        channel = PUBLISH_CHANNEL_ID
        try:
            target = self.api.call("getChat", chat_id=channel)
            if target["type"] != "channel":
                return self.ask(chat, "Указанный чат не является каналом.")
            bot = self.api.call("getChatMember", chat_id=channel, user_id=self.info["id"])
            if bot["status"] != "administrator" or not (
                    bot.get("can_promote_members") and bot.get("can_post_messages")):
                return self.ask(chat, "Дай боту в канале права «Добавление администраторов» и «Публикация сообщений».")
            member = self.api.call("getChatMember", chat_id=channel, user_id=user_id)
            status = member["status"]
            if status == "creator" or (status == "administrator" and member.get("can_post_messages")):
                return self.ask(chat, "У этого пользователя уже есть право публиковать сообщения.")
            if status == "administrator":
                return self.ask(chat, "Пользователь уже администратор. Включи ему публикацию в настройках канала, "
                                "чтобы сохранить остальные права.")
            if status != "member":
                return self.send(chat, "Пользователь должен сначала вступить в канал. Затем отправь его ID ещё раз.", [
                    back("a"),
                ])
            result = self.api.call("promoteChatMember", chat_id=channel, user_id=user_id,
                                   can_post_messages=True, can_promote_members=False,
                                   can_edit_messages=False, can_delete_messages=False,
                                   can_change_info=False, can_invite_users=False)
        except TelegramError as error:
            return self.ask(chat, f"Telegram отклонил операцию.\n{esc(error)}")
        if result is not True:
            return self.ask(chat, "Telegram не подтвердил выдачу прав.")
        self.clear(chat)
        LOG.info("Выдано право публикации: админ %s, пользователь %s, канал %s", chat, user_id, channel)
        return self.send(chat, f"✅ Пользователь <code>{user_id}</code> получил право публикации "
                         f"в канале «{esc(target['title'])}».", [back("a")])

    def handle_draft(self, chat, message, draft):
        step = draft["step"]
        data = json.loads(draft["data"])
        text = message.get("text", "").strip()
        document = message.get("document")
        if not step.startswith("suggest_") and chat not in self.admin_ids:
            self.clear(chat)
            return
        if step == "admin_grantpost":
            return self.grant_channel_publishing(chat, text)
        if step == "suggest_demo":
            if message.get("photo"):
                kind, file_id = "photo", message["photo"][-1]["file_id"]
            elif message.get("video"):
                kind, file_id = "video", message["video"]["file_id"]
            else:
                return self.ask(chat, "Сначала отправь обычное фото или видео.", "home")
            self.draft(chat, "suggest_file", demo_type=kind, demo_id=file_id)
            return self.ask(chat, "Теперь отправь файл как документ. Можно добавить описание в подпись.", "home")
        if step == "suggest_file":
            if not document:
                return self.ask(chat, "Отправь файл как документ.", "home")
            data.update(self.packet(message, document))
            caption = message.get("caption", "").strip()
            if 0 < len(caption) <= 650:
                return self.save_submission(chat, data, caption)
            self.draft(chat, "suggest_description", **data)
            return self.ask(chat, "Отправь описание текстом до 650 символов.", "home")
        if step == "suggest_description":
            if not 1 <= len(text) <= 650:
                return self.ask(chat, "Отправь описание текстом до 650 символов.", "home")
            return self.save_submission(chat, data, text)
        if step == "admin_document":
            if not document:
                return self.ask(chat, "Пришли файл как документ.")
            data.update(self.packet(message, document))
            self.draft(chat, "admin_title", **data)
            return self.ask(chat, "Введи название файла для карточки (до 60 символов).")
        if step == "admin_title":
            text = " ".join(text.split())
            if not 1 <= len(text) <= 60:
                return self.ask(chat, "Введи название текстом до 60 символов.")
            data["title"] = text
            self.draft(chat, "admin_description", **data)
            return self.ask(chat, "Введи описание (до 650 символов).")
        if step == "admin_description":
            if not 1 <= len(text) <= 650:
                return self.ask(chat, "Введи описание текстом до 650 символов.")
            data["description"] = text
            self.draft(chat, "admin_version", **data)
            return self.ask(chat, "Введи версию (до 50 символов) или отправь «-», чтобы пропустить.")
        if step == "admin_version":
            if not 1 <= len(text) <= 50:
                return self.ask(chat, "Введи версию текстом до 50 символов или «-».")
            data["version"] = "" if text == "-" else text
            return self.publish(chat, data)
        if step == "admin_replace":
            if not document:
                return self.ask(chat, "Отправь новый файл как документ.")
            packet = self.packet(message, document)
            self.db.write("UPDATE files SET file_id=?, original=? WHERE id=?",
                          packet["file_id"], packet["original"], data["id"])
            self.clear(chat)
            self.send(chat, "✅ Файл заменён. Ссылка сохранена.")
            return self.manage_file(chat, data["id"])
        if step == "admin_channel":
            return self.add_channel(chat, text)
        if step == "admin_prices":
            if not 1 <= len(text) <= 3000:
                return self.ask(chat, "Введи текст прайса до 3000 символов.")
            self.db.write("INSERT INTO settings(key,value) VALUES('prices',?) "
                          "ON CONFLICT(key) DO UPDATE SET value=excluded.value", text)
            self.clear(chat)
            return self.send(chat, "✅ Прайс обновлён.", [back("a")])
        if step == "admin_broadcast":
            if not any(message.get(key) for key in ("text", "photo", "video", "document",
                                                   "animation", "audio", "voice", "sticker")):
                return self.ask(chat, "Пришли текст, фото, видео, документ, аудио, GIF или стикер.")
            source = message["message_id"]
            self.api.call("copyMessage", chat_id=chat, from_chat_id=chat, message_id=source)
            self.draft(chat, "admin_broadcast_confirm", source=source)
            count = self.db.one("SELECT COUNT(*) AS n FROM users WHERE id != ?", chat)["n"]
            return self.send(chat, f"Предпросмотр выше. Получателей: {count}.", [
                [button("📢 Запустить рассылку", f"broadcast:{source}", style="danger")], back("a"),
            ])
        if step == "admin_broadcast_confirm":
            return self.send(chat, "Подтверди рассылку кнопкой под предпросмотром или выбери «Назад».")

    def queue_broadcast(self, chat, message_id, old):
        with self.db.connection() as db:
            draft = db.execute("SELECT step,data FROM drafts WHERE user_id=?", (chat,)).fetchone()
            if (not draft or draft["step"] != "admin_broadcast_confirm"
                    or json.loads(draft["data"])["source"] != message_id):
                return self.screen(chat, "Этот предпросмотр уже закрыт.", [back("a")], old=old)
            ref = db.execute("INSERT INTO broadcasts(admin_id,message_id) VALUES(?,?)",
                             (chat, message_id)).lastrowid
            db.execute("INSERT INTO deliveries(broadcast_id,user_id) SELECT ?,id FROM users WHERE id != ?",
                       (ref, chat))
            db.execute("DELETE FROM drafts WHERE user_id=?", (chat,))
        return self.screen(chat, f"Рассылка #{ref} добавлена в очередь.", [back("a")], old=old)

    def admin_action(self, action, chat, old):
        if action == "a":
            return self.show_admin(chat, old)
        forms = {
            "a:grantpost": ("admin_grantpost", "Введи числовой Telegram ID пользователя, которому нужно "
                            "выдать право публикации в закрытом канале."),
            "a:add": ("admin_document", "Отправь файл как документ."),
            "a:addchannel": ("admin_channel", "Пришли <code>@username</code> публичного канала. Для закрытого "
                             "пришли <code>-100… https://t.me/+…</code> одним сообщением."),
            "a:broadcast": ("admin_broadcast", "Пришли сообщение для рассылки. Перед отправкой покажу предпросмотр."),
            "a:prices": ("admin_prices", "Пришли новый прайс текстом."),
        }
        if action in forms:
            step, prompt = forms[action]
            self.draft(chat, step)
            return self.ask(chat, prompt, old=old)
        if action == "a:stats":
            return self.stats(chat, old)
        prefix, _, value = action.partition(":")
        if not re.fullmatch(r"-?[0-9]{1,19}", value):
            return
        ref = int(value)
        if abs(ref) > 2**63 - 1:
            return
        if prefix in {"af", "ac", "as"} and ref >= 0:
            self.clear(chat)
            return self.page(chat, prefix, ref, old)
        if prefix == "manage":
            self.clear(chat)
            return self.manage_file(chat, ref, old)
        if prefix == "toggle":
            self.db.write("UPDATE files SET active=1-active WHERE id=?", ref)
            return self.manage_file(chat, ref, old)
        if prefix in {"edit", "replace"}:
            if not self.db.one("SELECT id FROM files WHERE id=?", ref):
                return self.page(chat, "af", 0, old)
            if prefix == "edit":
                self.draft(chat, "admin_title", edit=ref)
                return self.ask(chat, "Введи новое название (до 60 символов).", f"manage:{ref}", old)
            self.draft(chat, "admin_replace", id=ref)
            return self.ask(chat, "Отправь новый файл как документ.", f"manage:{ref}", old)
        if prefix == "channel":
            channel = self.db.one("SELECT * FROM channels WHERE id=?", ref)
            if not channel:
                return self.page(chat, "ac", 0, old)
            return self.screen(chat, f"<b>{esc(channel['title'])}</b>\n<code>{ref}</code>", [
                [button("Открыть канал", url=channel["url"])],
                [button("Удалить из условий", f"rmchannel:{ref}", style="danger")], back("ac:0"),
            ], old=old)
        if prefix == "rmchannel":
            self.db.write("DELETE FROM channels WHERE id=?", ref)
            return self.page(chat, "ac", 0, old)
        if prefix == "review":
            return self.review(chat, ref, old)
        if prefix in {"approve", "reject"}:
            item = self.db.one("SELECT * FROM submissions WHERE id=? AND status='pending'", ref)
            if not item:
                return self.page(chat, "as", 0, old)
            if prefix == "approve":
                self.draft(chat, "admin_title", submission=ref, file_id=item["file_id"],
                           original=item["original"])
                return self.ask(chat, "Введи название файла. После оформления получишь ссылку.", "as:0", old)
            self.db.write("UPDATE submissions SET status='rejected' WHERE id=? AND status='pending'", ref)
            self.notify(item["user_id"], f"Заявка #{ref} отклонена.")
            return self.page(chat, "as", 0, old)
        if prefix == "broadcast":
            return self.queue_broadcast(chat, ref, old)

    def register(self, user):
        name = " ".join(filter(None, (user.get("first_name"), user.get("last_name"))))
        self.db.write("INSERT INTO users(id,name,username) VALUES(?,?,?) "
                      "ON CONFLICT(id) DO UPDATE SET name=excluded.name,username=excluded.username",
                      user["id"], name, user.get("username"))

    def message(self, message):
        user = message.get("from")
        if not user or message["chat"]["type"] != "private":
            return
        self.register(user)
        chat = user["id"]
        text = message.get("text", "")
        if text.startswith("/"):
            head, _, arg = text.partition(" ")
            command = head.split("@")[0]
            if command in {"/start", "/help", "/profile", "/ads", "/cancel", "/admin"}:
                if command == "/admin":
                    if chat in self.admin_ids:
                        return self.show_admin(chat)
                    return self.send(chat, "Админ-панель недоступна.")
                self.clear(chat)
                if command == "/start" and arg.strip().startswith("f_"):
                    slug = arg.strip()[2:]
                    if re.fullmatch(r"[A-Za-z0-9_-]{16}", slug):
                        return self.issue(chat, slug)
                    return self.send(chat, "Ссылка на файл недействительна.", [back()])
                screens = {"/help": "help", "/profile": "profile", "/ads": "ads"}
                return self.user_screen(screens.get(command, "home"), user)
        draft = self.db.one("SELECT step,data FROM drafts WHERE user_id=?", chat)
        if draft:
            return self.handle_draft(chat, message, draft)
        return self.send(chat, "Открой /start для навигации или перейди по ссылке на файл из канала.")

    def acknowledge(self, callback_id, **options):
        try:
            self.api.call("answerCallbackQuery", callback_query_id=callback_id, **options)
        except TelegramError as error:
            if error.code != 400:
                LOG.info("Подтверждение кнопки: Telegram API %s", error.code)

    def callback(self, callback):
        user = callback["from"]
        old = callback.get("message")
        chat = user["id"]
        action = callback.get("data", "")
        if not old or old["chat"]["type"] != "private" or old["chat"]["id"] != chat:
            return self.acknowledge(callback["id"])
        public = {"home", "profile", "help", "suggest", "ads", "prices", "close"}
        public_action = action in public or action.startswith(("h:", "get:", "view:"))
        if not public_action and chat not in self.admin_ids:
            return self.acknowledge(callback["id"], text="Админ-панель недоступна.", show_alert=True)
        self.requests.submit(self.acknowledge, callback["id"])
        self.register(user)
        if action == "close":
            return self.dismiss(chat, old["message_id"])
        if action in public:
            return self.user_screen(action, user, old)
        if re.fullmatch(r"h:[0-9]{1,10}", action):
            return self.page(chat, "h", int(action[2:]), old)
        if re.fullmatch(r"(get|view):[A-Za-z0-9_-]{16}", action):
            prefix, slug = action.split(":")
            if prefix == "get":
                return self.issue(chat, slug, old)
            item = self.db.one("SELECT f.* FROM downloads d JOIN files f ON f.id=d.file_id "
                               "WHERE d.user_id=? AND f.slug=?", chat, slug)
            if not item:
                return self.page(chat, "h", 0, old)
            if not item["active"]:
                return self.screen(chat, self.file_caption(item) + "\n\n⏸ Выдача приостановлена.",
                                   [back("h:0")], "history", old)
            return self.screen(chat, self.file_caption(item), [
                [button("⬇ Скачать снова", f"get:{slug}", style="success")],
                [button("🔗 Ссылка на файл", url=self.link(item))], back("h:0"),
            ], "history", old)
        if not public_action:
            return self.admin_action(action, chat, old)

    def deliver_broadcast(self):
        delivery = self.db.one(
            "SELECT d.*, b.admin_id, b.message_id FROM deliveries d JOIN broadcasts b ON b.id=d.broadcast_id "
            "WHERE d.status='pending' ORDER BY d.broadcast_id,d.user_id LIMIT 1")
        if not delivery:
            return False
        keys = delivery["broadcast_id"], delivery["user_id"]
        update = "UPDATE deliveries SET status=? WHERE broadcast_id=? AND user_id=?"
        self.db.write(update, "sending", *keys)
        try:
            self.api.call("copyMessage", chat_id=delivery["user_id"], from_chat_id=delivery["admin_id"],
                          message_id=delivery["message_id"])
        except TelegramError as error:
            if error.code == 429:
                self.db.write(update, "pending", *keys)
                time.sleep(max(1, error.retry_after))
            else:
                status = "unknown" if error.code == 0 or error.code >= 500 else "failed"
                self.db.write(update, status, *keys)
        else:
            self.db.write(update, "sent", *keys)
        return True

    def report_broadcast(self):
        job = self.db.one(
            "SELECT b.* FROM broadcasts b WHERE b.reported=0 AND NOT EXISTS "
            "(SELECT 1 FROM deliveries d WHERE d.broadcast_id=b.id AND d.status IN ('pending','sending')) "
            "ORDER BY b.id LIMIT 1")
        if not job:
            return
        statuses = {row["status"]: row["n"] for row in self.db.rows(
            "SELECT status,COUNT(*) AS n FROM deliveries WHERE broadcast_id=? GROUP BY status", job["id"])}
        text = (f"<b>📢 Рассылка #{job['id']} завершена</b>\n\n"
                f"Доставлено: {statuses.get('sent', 0)}\n"
                f"Не доставлено: {statuses.get('failed', 0)}\n"
                f"Статус неизвестен: {statuses.get('unknown', 0)}")
        self.send(job["admin_id"], text)
        self.db.write("UPDATE broadcasts SET reported=1 WHERE id=?", job["id"])

    def broadcast_loop(self, stop):
        while not stop.is_set():
            try:
                sent = self.deliver_broadcast()
                self.report_broadcast()
                stop.wait(0.10 if sent else 1)
            except TelegramError as error:
                LOG.warning("Рассылка: Telegram API %s", error.code)
                stop.wait(max(5, error.retry_after))
            except Exception:
                LOG.exception("Ошибка очереди рассылок")
                stop.wait(5)

    def run(self):
        self.api.call("setMyCommands", commands=[
            {"command": "start", "description": "Главное меню"}, {"command": "profile", "description": "Мой профиль"},
            {"command": "ads", "description": "Реклама и сотрудничество"}, {"command": "help", "description": "Помощь"},
        ])
        stop = threading.Event()
        worker = threading.Thread(target=self.broadcast_loop, args=(stop,), daemon=True)
        worker.start()
        current = self.db.one("SELECT value FROM settings WHERE key='update_offset'")
        offset = int(current["value"]) if current else 0
        try:
            while True:
                try:
                    updates = self.api.call("getUpdates", offset=offset, timeout=25,
                                            allowed_updates=["message", "callback_query"])
                except TelegramError as error:
                    if error.code in {401, 409}:
                        raise
                    LOG.warning("Ожидание обновлений: Telegram API %s", error.code)
                    time.sleep(max(3, error.retry_after))
                    continue
                for update in updates:
                    try:
                        if "message" in update:
                            self.message(update["message"])
                        elif "callback_query" in update:
                            self.callback(update["callback_query"])
                    except TelegramError as error:
                        LOG.warning("Обработка сообщения: Telegram API %s · %s", error.code, error)
                    except Exception:
                        LOG.exception("Ошибка обработки события")
                    offset = update["update_id"] + 1
                    self.db.write("INSERT INTO settings(key,value) VALUES('update_offset',?) "
                                  "ON CONFLICT(key) DO UPDATE SET value=excluded.value", str(offset))
        finally:
            stop.set()
            worker.join(timeout=2)
            self.requests.shutdown(cancel_futures=True)


def instance_lock(path):
    file = path.open("a+b")
    try:
        if os.name == "nt":
            import msvcrt
            if path.stat().st_size == 0:
                file.write(b"0")
                file.flush()
            file.seek(0)
            msvcrt.locking(file.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(file.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        file.close()
        raise ValueError("Бот уже запущен или папка data недоступна.") from None
    return file


def cloud_settings(on_railway):
    mount_variable = "RAILWAY_VOLUME_MOUNT_PATH" if on_railway else "STR1MER_DATA_DIR"
    mount_path = os.environ.get(mount_variable, "").strip()
    if not mount_path or not Path(mount_path).is_absolute():
        raise ValueError("Подключи постоянный Volume, например по пути /data, и проверь путь к нему.")
    token = os.environ.get("BOT_TOKEN", "").strip()
    if not TOKEN.fullmatch(token):
        raise ValueError("В переменных окружения укажи BOT_TOKEN из @BotFather.")
    raw_ids = [os.environ.get(f"ADMIN_ID_{number}", "").strip() for number in (1, 2)]
    if not all(re.fullmatch(r"[0-9]{1,16}", value) for value in raw_ids):
        raise ValueError("В Variables укажи числовые ADMIN_ID_1 и ADMIN_ID_2.")
    ids = [int(value) for value in raw_ids]
    if not all(map(valid_admin_id, ids)) or ids[0] == ids[1]:
        raise ValueError("Для ADMIN_ID_1 и ADMIN_ID_2 укажи два разных положительных Telegram ID.")
    return Path(mount_path), {"token": token, "admin_ids": ids, "bot_id": int(token.split(":", 1)[0])}


def main():
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    on_railway = bool(os.environ.get("RAILWAY_ENVIRONMENT_ID"))
    in_cloud = on_railway or any(
        key in os.environ for key in ("STR1MER_DATA_DIR", "BOT_TOKEN", "ADMIN_ID_1", "ADMIN_ID_2")
    )
    if in_cloud:
        data, config = cloud_settings(on_railway)
    else:
        data = ROOT / "data"
    data.mkdir(mode=0o700, exist_ok=True)
    with instance_lock(data / "bot.lock"):
        if not in_cloud:
            config_path = data / "config.json"
            if sys.argv[1:] == ["--clear-token"]:
                clear_token(config_path)
                return
            config = load_config(config_path)
        api = Telegram(config["token"])
        info = api.call("getMe")
        if info["id"] != config["bot_id"]:
            raise ValueError("Этот токен принадлежит другому боту. Используй исходный токен или отдельную копию проекта.")
        db = Storage(data / "bot.sqlite3")
        db.write("INSERT OR IGNORE INTO settings(key,value) VALUES('telegram_bot_id',?)", str(info["id"]))
        owner = db.one("SELECT value FROM settings WHERE key='telegram_bot_id'")
        if owner["value"] != str(info["id"]):
            raise ValueError("Эта база принадлежит другому Telegram-боту. Укажи токен исходного бота.")
        LOG.info("@%s запущен. Открой его в Telegram. Админ-панель: /admin", info["username"])
        Str1Mer(api, db, info, config["admin_ids"]).run()


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        print("\nБот остановлен.")
    except (TelegramError, ValueError, OSError, KeyError, EOFError) as error:
        LOG.error("%s", error)
        sys.exit(1)

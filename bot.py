"""Книги и тесты в личном чате Telegram. Хранилище не требуется."""
import asyncio
import logging
import os
import secrets
from collections import OrderedDict
from contextlib import suppress
from dataclasses import dataclass, replace
from html import escape
from pathlib import Path
from typing import Annotated, Literal

from aiogram import Bot, Dispatcher, F
from aiogram.enums import ParseMode
from aiogram.exceptions import TelegramBadRequest
from aiogram.types import CallbackQuery, CopyTextButton, FSInputFile, InlineKeyboardButton, InlineKeyboardMarkup, Message
from pydantic import BaseModel, ConfigDict, Field, TypeAdapter, field_validator, model_validator

from library import BOOKS_PER_PAGE, COLLECTION, find_books

ImageName = Annotated[str, Field(pattern=r"^[a-z0-9_-]+[.]jpg$")]
Text = Annotated[str, Field(min_length=1, max_length=400)]
LABELS = {
    "correct": "Выбери верный ответ",
    "incorrect": "Выбери неверное утверждение",
    "error": "Найди ошибку",
}
LETTERS = "АБВГ"


class BaseQuestion(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True, strict=True)
    topic: str = Field(default="", max_length=32)
    scene: Text | None = None
    photo: ImageName | None = None
    text: Text
    options: list[Text] = Field(min_length=4, max_length=4)
    answer: int = Field(ge=0, le=3)
    why: Text
    notes: dict[str, Text] = Field(default_factory=dict)

    @model_validator(mode="after")
    def check_notes(self):
        if not self.notes.keys() <= set(LETTERS) - {LETTERS[self.answer]}:
            raise ValueError("Для пояснений нужны русские буквы неверных вариантов")
        return self

    @field_validator("options")
    @classmethod
    def unique_options(cls, options):
        if len(set(s.casefold() for s in options)) != 4:
            raise ValueError("Повтор варианта ответа")
        return options


class Question(BaseQuestion):
    type: Literal["correct", "incorrect", "error"]


class TwoStep(BaseQuestion):
    type: Literal["two-step"]
    yes: bool
    reason: Text
    comic: ImageName


Item = Annotated[Question | TwoStep, Field(discriminator="type")]
Answer = int | tuple[bool, int]


class Quiz(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    section: str = Field(min_length=1, max_length=40)
    book: str = Field(min_length=1, max_length=48)
    author: str = Field(min_length=1, max_length=80)
    icon: str = Field(default="📖", max_length=4)
    title: str = Field(min_length=1, max_length=40)
    questions: list[Item] = Field(min_length=15, max_length=15)


QUIZZES = TypeAdapter(Annotated[list[Quiz], Field(min_length=1, max_length=20)]).validate_json(
    Path(__file__).with_name("quizzes.json").read_bytes()
)


PAGE_SIZE = 5


def prompt(q):
    intro = f"{escape(q.scene)}\n\n" if q.scene else ""
    return f"{intro}<b>{escape(q.text)}</b>"


def grade(q: Item, answer: Answer) -> str:
    if isinstance(q, TwoStep):
        decision, reason = answer
        if decision != q.yes:
            return "❌"
        return "✅" if reason == q.answer else "🟡"
    return "✅" if answer == q.answer else "❌"


def yes_no(value):
    return "Да" if value else "Нет"


def two_step_feedback(q: TwoStep, answer: tuple[bool, int]):
    decision, reason = answer
    verdict = {
        "✅": "✅ Оба ответа верны",
        "🟡": "🟡 Вывод верный, причина другая",
        "❌": "❌ Ошибка в первом ответе",
    }[grade(q, answer)]
    lines = [f"<b>{verdict}</b>", f"Твой ответ — <b>{yes_no(decision)}</b>"]
    if decision != q.yes:
        lines[-1] += f" · Верный — <b>{yes_no(q.yes)}</b>"
    lines.append(f"<b>Твоё обоснование</b>\n{escape(q.options[reason])}")
    if reason != q.answer:
        note = q.notes.get(LETTERS[reason])
        if note:
            lines.append(f"<i>{escape(note)}</i>")
        lines.append(f"<b>Верное обоснование</b>\n{escape(q.options[q.answer])}")
    elif decision != q.yes:
        lines.append("<i>Обоснование выбрано верно.</i>")
    lines.append(f"<blockquote>{escape(q.why)}</blockquote>")
    return "\n\n".join(lines)


def explanation(q, choice):
    if isinstance(q, TwoStep):
        return two_step_feedback(q, choice)
    key = LETTERS[q.answer]
    correct = f"<b>{key}</b> · {escape(q.options[q.answer])}"
    if choice == q.answer:
        verdict = "Верно" if q.type == "correct" else "Ошибка найдена"
        lines = [f"✅ <b>{verdict}</b>\n{correct}"]
    else:
        letter = LETTERS[choice]
        lines = [f"❌ <b>Твой ответ</b>\n<b>{letter}</b> · {escape(q.options[choice])}"]
        if letter in q.notes:
            lines.append(f"<i>{escape(q.notes[letter])}</i>")
        label = "Верный ответ" if q.type == "correct" else "Ошибка здесь"
        lines.append(f"✅ <b>{label}</b>\n{correct}")
    lines.append(f"<blockquote>{escape(q.why)}</blockquote>")
    return "\n\n".join(lines)


@dataclass(frozen=True)
class Home:
    def image(self):
        return None

    def render(self):
        return ("<b>Книги и тесты</b>\n\nВыбери книгу для чтения или проверь свои знания.",
                [[("📚 Книги", Library())], [("📝 Тесты", Catalog())]])


@dataclass(frozen=True)
class Library:
    query: str = ""
    page: int = 0

    def image(self):
        return None

    def render(self):
        keys = find_books(self.query)
        title = "📚 <b>Книги</b>"
        if self.query:
            title += f"\nПоиск по запросу «{escape(self.query)}»"
        if not keys:
            text = title + "\n\nВ каталоге совпадений нет. Попробуй фамилию автора или поищи в папке на Google Диске."
        else:
            text = (f"{title}  ·  {len(keys)}\n\nВыбери книгу из списка или напиши в чат название, автора или тему."
                    "\n<i>Например, «Арнольд», «Liquid» или «лёд».</i>")
        start = self.page * BOOKS_PER_PAGE
        rows = [[(COLLECTION.books[key].title, BookCard(key, self))]
                for key in keys[start:start + BOOKS_PER_PAGE]]
        pages = (len(keys) + BOOKS_PER_PAGE - 1) // BOOKS_PER_PAGE
        if pages > 1:
            text += f"\n\nСтраница {self.page + 1} из {pages}"
            rows.append([(label, replace(self, page=p)) for label, p in
                         (("← Назад", self.page - 1), ("Далее →", self.page + 1)) if 0 <= p < pages])
        if self.query:
            rows.append([("Все книги", Library())])
        rows.append([InlineKeyboardButton(text="📂 Все книги на Google Диске", url=COLLECTION.folder)])
        rows.append([("← В главное меню", Home())])
        return text, rows


@dataclass(frozen=True)
class BookCard:
    key: str
    back: Library = Library()

    def image(self):
        cover = COLLECTION.books[self.key].cover
        return Path(__file__).with_name("images") / cover if cover else None

    def render(self):
        book = COLLECTION.books[self.key]
        label = "📖 Открыть на Google Диске" if book.drive else "📂 Все книги на Google Диске"
        rows = [[InlineKeyboardButton(text=label, url=book.drive or COLLECTION.folder)]]
        if book.extra_folders:
            rows = [[InlineKeyboardButton(text=f"📂 Google Диск · № {n}", url=url)]
                    for n, url in {book.number: book.drive, **book.extra_folders}.items()]
        if any(q.section == book.section and q.book == book.title for q in QUIZZES):
            rows.append([("📝 Пройти тесты по книге", Catalog(book.section, book.title, self))])
        rows.append([("← К списку книг", self.back)])
        return book.caption(), rows


@dataclass(frozen=True)
class Catalog:
    section: str | None = None
    book: str | None = None
    origin: BookCard | None = None

    def image(self):
        return None

    def render(self):
        if self.section is None:
            sections = dict.fromkeys(q.section for q in QUIZZES)
            rows = [[(name, Catalog(name))] for name in sections]
            rows.append([("← В главное меню", Home())])
            return "📝 <b>Тесты по книгам</b>\n\nВыбери раздел.", rows

        quizzes = [(i, q) for i, q in enumerate(QUIZZES) if q.section == self.section]
        if self.book is None:
            books = dict.fromkeys(q.book for _, q in quizzes)
            rows = [[(name, Catalog(self.section, name))] for name in books]
            rows.append([("← К разделам", Catalog())])
            return f"<b>{escape(self.section)}</b>\n\nВыбери книгу.", rows

        tests = [(i, q) for i, q in quizzes if q.book == self.book]
        author = tests[0][1].author
        rows = [[(f"{q.icon}  {q.title}", Screen(i, origin=self.origin))] for i, q in tests]
        if self.origin:
            rows.append([("← К описанию книги", self.origin)])
        else:
            rows.append([("← К книгам", Catalog(self.section))])
        return (f"📖 <b>{escape(self.book)}</b>\n<i>{escape(author)}</i>\n\n"
                "В каждом тесте <b>15 вопросов</b>. После каждого ответа увидишь объяснение. "
                "В конце можно вернуться к любому вопросу.\n\n<b>Выбери тест</b>", rows)


@dataclass(frozen=True)
class Screen:
    quiz: int
    answers: tuple[Answer, ...] = ()
    view: Literal["question", "feedback", "summary", "review"] = "question"
    index: int = 0  # номер вопроса в разборе или начало страницы итогов

    decision: bool | None = None  # Ответ первого шага до выбора обоснования
    origin: BookCard | None = None

    def image(self):
        if self.view == "summary":
            return None
        index = self.index if self.view == "review" else len(self.answers) - int(self.view == "feedback")
        q = QUIZZES[self.quiz].questions[index]
        if isinstance(q, TwoStep) and self.view in ("feedback", "review"):
            filename = q.comic
        else:
            filename = q.photo if self.view != "feedback" else None
        return Path(__file__).with_name("images") / filename if filename else None

    def render(self):
        quiz = QUIZZES[self.quiz]
        size = len(quiz.questions)
        title = f"{escape(quiz.icon)} <b>{escape(quiz.title)}</b>"
        menu = [("К тестам", Catalog(quiz.section, quiz.book, self.origin))]
        if self.view == "summary":
            return self.summary(quiz, title, menu)

        if self.view == "review":
            i = self.index
            q = quiz.questions[i]
            text = (f"{title}  ·  <i>Разбор {i + 1}/{size}</i>\n\n"
                    f"{prompt(q)}\n\n{explanation(q, self.answers[i])}")
            nav = [(label, replace(self, index=j))
                   for label, j in (("← Назад", i - 1), ("Дальше →", i + 1)) if 0 <= j < size]
            back = replace(self, view="summary", index=i - i % PAGE_SIZE)
            return text, ([nav] if nav else []) + [[("К итогам", back)]]

        done = len(self.answers)
        if self.view == "feedback":
            q = quiz.questions[done - 1]
            text = (f"{title}  ·  <i>{done} из {size}</i>\n\n"
                    f"{explanation(q, self.answers[-1])}")
            action = ("Итоги и разбор →", replace(self, view="summary")) if done == size else (
                "Дальше →", replace(self, view="question"))
            return text, [[action], menu]

        q = quiz.questions[done]
        header = f"{title}  ·  <i>{done + 1} из {size}</i>"
        if isinstance(q, TwoStep):
            if self.decision is None:
                text = f"{header}\n<i>Шаг 1 из 2 · Ответ</i>\n\n{prompt(q)}"
                buttons = [(yes_no(v), replace(self, decision=v)) for v in (True, False)]
                return text, [buttons, menu]
            text = (f"{header}\n<i>Шаг 2 из 2 · Обоснование</i>\n\n{prompt(q)}"
                    f"\nТвой ответ — <b>{yes_no(self.decision)}</b>\n\n<b>{escape(q.reason)}</b>")
        else:
            text = f"{header}\n<i>{LABELS[q.type]}</i>\n\n{prompt(q)}"

        buttons = []
        for i, (letter, option) in enumerate(zip(LETTERS, q.options)):
            text += f"\n\n<b>{letter}</b>  {escape(option)}"
            answer = i if self.decision is None else (self.decision, i)
            buttons.append((letter, replace(self, answers=self.answers + (answer,),
                                            view="feedback", decision=None)))
        return text, [buttons, menu]

    def summary(self, quiz, title, menu):
        size = len(quiz.questions)
        marks = [grade(q, a) for q, a in zip(quiz.questions, self.answers, strict=True)]
        right = marks.count("✅")
        result = "Всё верно!" if right == size else (
            f"🟡 Ошибка только в обосновании — {marks.count('🟡')}\n"
            f"❌ Ошибки в ответах — {marks.count('❌')}"
        )
        start = self.index
        text = (f"{title}\n\n<b>Верных ответов — {right} из {size}</b>\n{result}\n\n"
                f"<b>Разбор</b>  ·  <i>Вопросы {start + 1}–{min(start + PAGE_SIZE, size)}</i>\n"
                "<i>Нажми на тему, чтобы увидеть свой ответ и объяснение.</i>")
        rows = []
        for i in range(start, min(start + PAGE_SIZE, size)):
            mark = marks[i]
            topic = quiz.questions[i].topic or f"Вопрос {i + 1}"
            rows.append([(f"{mark}  {i + 1}. {topic}", replace(self, view="review", index=i))])
        nav = [(label, replace(self, index=j)) for label, j in
               (("← Назад", start - PAGE_SIZE), ("Далее →", start + PAGE_SIZE)) if 0 <= j < size]
        if nav:
            rows.append(nav)
        return text, rows + [[("Пройти ещё раз", Screen(self.quiz, origin=self.origin))], menu]


def prepare(screen, username=None):
    """Каждый экран принимает только нажатия со своей клавиатуры."""
    text, rows = screen.render()
    if isinstance(screen, BookCard) and username:
        url = f"https://t.me/{username}?start=book_{screen.key}"
        rows.insert(-1, [InlineKeyboardButton(text="🔗 Скопировать ссылку на карточку",
                                             copy_text=CopyTextButton(text=url))])
    actions = {}
    keyboard = []
    for row in rows:
        buttons = []
        for entry in row:
            if isinstance(entry, InlineKeyboardButton):
                buttons.append(entry)
                continue
            label, destination = entry
            key = secrets.token_urlsafe(12)
            actions[key] = destination
            buttons.append(InlineKeyboardButton(text=label, callback_data=key))
        keyboard.append(buttons)
    return text, InlineKeyboardMarkup(inline_keyboard=keyboard), actions


async def show(message: Message, screen: Home | Library | BookCard | Screen | Catalog, *, new=False):
    username = (await message.bot.me()).username if isinstance(screen, BookCard) else None
    text, keyboard, actions = prepare(screen, username)
    kwargs = dict(parse_mode=ParseMode.HTML, reply_markup=keyboard)
    photo = screen.image()
    # Все условия самодостаточны, даже если Telegram не примет картинку.
    sent = None
    if photo and photo.is_file() and len(text.encode("utf-16-le")) // 2 <= 1024:
        with suppress(TelegramBadRequest):
            sent = await message.answer_photo(
                FSInputFile(photo), caption=text, disable_notification=True, **kwargs
            )
    if sent is None and not new and not message.photo:
        await message.edit_text(text, **kwargs)
        return message.message_id, actions
    # В Telegram нельзя превратить фотографию обратно в обычный текст.
    if sent is None:
        sent = await message.answer(text, disable_notification=True, **kwargs)
    if not new:
        with suppress(TelegramBadRequest):
            await message.delete()
    return sent.message_id, actions


def dispatcher():
    dp = Dispatcher()
    active = OrderedDict()

    @dp.message(F.chat.type == "private", F.text)
    async def start(message: Message):
        text = message.text.strip()
        command, _, arg = text.partition(" ")
        command = command.split("@", 1)[0].lower()
        if command == "/start" and arg.startswith("book_"):
            key = arg.removeprefix("book_")
            if key.isdecimal():
                key = next(iter(find_books(key)), "")
            screen = BookCard(key) if key in COLLECTION.books else Library()
        elif command == "/tests" or (command == "/start" and arg == "tests"):
            screen = Catalog()
        elif command == "/start" and arg == "books":
            screen = Library()
        elif command == "/books":
            screen = Library(arg.strip()[:100])
        elif not text.startswith("/") and text:
            screen = Library(text[:100])
        else:
            screen = Home()
        active[message.chat.id] = await show(message, screen, new=True)
        active.move_to_end(message.chat.id)
        if len(active) > 5000:
            active.popitem(last=False)

    @dp.callback_query()
    async def click(query: CallbackQuery):
        message = query.message
        uid = query.from_user.id
        mid, actions = active.get(uid, (None, {}))
        if (not isinstance(message, Message) or message.chat.id != uid
                or message.message_id != mid or query.data not in actions):
            await query.answer("Эта кнопка устарела. Нажми /start для главного меню.")
            return
        try:
            await query.answer()
        except TelegramBadRequest:
            return  # Telegram уже закрыл старый запрос
        active[uid] = await show(message, actions[query.data])
        active.move_to_end(uid)

    return dp


async def run(bot: Bot, dp: Dispatcher):
    if (await bot.get_webhook_info()).url:
        raise SystemExit("Для этого бота активен webhook. Используйте отдельного бота для polling.")
    # Последовательная обработка защищает от двойных нажатий.
    await dp.start_polling(bot, handle_as_tasks=False, close_bot_session=False)


async def main():
    token = os.environ.get("BOT_TOKEN", "").strip()
    if not token:
        raise SystemExit("Укажите BOT_TOKEN в окружении.")
    async with Bot(token) as bot:
        await run(bot, dispatcher())


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    asyncio.run(main())

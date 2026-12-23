"""Тесты в личном чате Telegram. Хранилище не требуется."""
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
from aiogram.types import CallbackQuery, FSInputFile, InlineKeyboardButton, InlineKeyboardMarkup, Message
from pydantic import BaseModel, ConfigDict, Field, TypeAdapter, field_validator, model_validator

Text = Annotated[str, Field(min_length=1, max_length=400)]
LABELS = {
    "correct": "Выбери верный ответ",
    "incorrect": "Выбери неверное утверждение",
    "error": "Найди ошибку",
}
LETTERS = "АБВГ"


class Question(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True, strict=True)
    type: Literal["correct", "incorrect", "error"]
    topic: str = Field(default="", max_length=32)
    scene: Text | None = None
    photo: str | None = Field(default=None, pattern=r"^[a-z0-9_-]+[.]jpg$")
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


class Quiz(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    icon: str = Field(default="📖", max_length=4)
    title: str = Field(min_length=1, max_length=40)
    questions: list[Question] = Field(min_length=15, max_length=15)


QUIZZES = TypeAdapter(Annotated[list[Quiz], Field(min_length=1, max_length=20)]).validate_json(
    Path(__file__).with_name("quizzes.json").read_bytes()
)


PAGE_SIZE = 5


def prompt(q):
    intro = f"{escape(q.scene)}\n\n" if q.scene else ""
    return f"{intro}<b>{escape(q.text)}</b>"


def explanation(q, choice):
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
class Screen:
    quiz: int | None = None
    answers: tuple[int, ...] = ()
    view: Literal["question", "feedback", "summary", "review"] = "question"
    index: int = 0  # номер вопроса в разборе или начало страницы итогов

    def image(self):
        if self.quiz is None or self.view not in ("question", "review"):
            return None
        index = self.index if self.view == "review" else len(self.answers)
        filename = QUIZZES[self.quiz].questions[index].photo
        return Path(__file__).with_name("images") / filename if filename else None

    def render(self):
        if self.quiz is None:
            rows = [[(f"{q.icon}  {q.title}  ·  {len(q.questions)}", Screen(i))]
                    for i, q in enumerate(QUIZZES)]
            return ("📖 <b>Жидкий интеллект</b>\n<i>По книге Дэйва Арнольда</i>\n\n"
                    "В каждом тесте <b>15 вопросов</b>. Выбери тему и нажми на букву ответа.\n\n"
                    "После ответа увидишь объяснение, а в конце сможешь разобрать весь тест.", rows)

        quiz = QUIZZES[self.quiz]
        size = len(quiz.questions)
        title = f"{escape(quiz.icon)} <b>{escape(quiz.title)}</b>"
        menu = [("К тестам", Screen())]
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
        options = "\n\n".join(f"<b>{letter}</b>  {escape(opt)}"
                              for letter, opt in zip(LETTERS, q.options))
        text = (f"{title}  ·  <i>{done + 1} из {size}</i>\n"
                f"<i>{LABELS[q.type]}</i>\n\n{prompt(q)}\n\n{options}")
        buttons = [(letter, replace(self, answers=self.answers + (i,), view="feedback"))
                   for i, letter in enumerate(LETTERS)]
        return text, [buttons, menu]

    def summary(self, quiz, title, menu):
        size = len(quiz.questions)
        hits = [q.answer == a for q, a in zip(quiz.questions, self.answers, strict=True)]
        right = sum(hits)
        result = "Всё верно!" if right == size else f"Ошибок — {size - right}"
        start = self.index
        text = (f"{title}\n\n<b>Верных ответов — {right} из {size}</b>\n{result}\n\n"
                f"<b>Разбор</b>  ·  <i>Вопросы {start + 1}–{min(start + PAGE_SIZE, size)}</i>\n"
                "<i>Нажми на тему, чтобы увидеть свой ответ и объяснение.</i>")
        rows = []
        for i in range(start, min(start + PAGE_SIZE, size)):
            mark = "✅" if hits[i] else "❌"
            topic = quiz.questions[i].topic or f"Вопрос {i + 1}"
            rows.append([(f"{mark}  {i + 1}. {topic}", replace(self, view="review", index=i))])
        nav = [(label, replace(self, index=j)) for label, j in
               (("← Назад", start - PAGE_SIZE), ("Далее →", start + PAGE_SIZE)) if 0 <= j < size]
        if nav:
            rows.append(nav)
        return text, rows + [[("Пройти ещё раз", Screen(self.quiz))], menu]


def prepare(screen):
    """Каждый экран принимает только нажатия со своей клавиатуры."""
    text, rows = screen.render()
    actions = {}
    keyboard = []
    for row in rows:
        buttons = []
        for label, destination in row:
            key = secrets.token_urlsafe(12)
            actions[key] = destination
            buttons.append(InlineKeyboardButton(text=label, callback_data=key))
        keyboard.append(buttons)
    return text, InlineKeyboardMarkup(inline_keyboard=keyboard), actions


async def show(message: Message, screen: Screen):
    text, keyboard, actions = prepare(screen)
    kwargs = dict(parse_mode=ParseMode.HTML, reply_markup=keyboard)
    photo = screen.image()
    # Все условия самодостаточны, даже если Telegram не примет картинку.
    sent = None
    if photo and photo.is_file() and len(text.encode("utf-16-le")) // 2 <= 1024:
        with suppress(TelegramBadRequest):
            sent = await message.answer_photo(
                FSInputFile(photo), caption=text, disable_notification=True, **kwargs
            )
    if sent is None and not message.photo:
        await message.edit_text(text, **kwargs)
        return message.message_id, actions
    # В Telegram нельзя превратить фотографию обратно в обычный текст.
    if sent is None:
        sent = await message.answer(text, disable_notification=True, **kwargs)
    with suppress(TelegramBadRequest):
        await message.delete()
    return sent.message_id, actions


def dispatcher():
    dp = Dispatcher()
    active = OrderedDict()

    @dp.message(F.chat.type == "private", F.text)
    async def start(message: Message):
        text, keyboard, actions = prepare(Screen())
        sent = await message.answer(text, parse_mode=ParseMode.HTML, reply_markup=keyboard)
        active[message.chat.id] = (sent.message_id, actions)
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
            await query.answer("Эта кнопка устарела. Нажми /start для нового теста.")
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

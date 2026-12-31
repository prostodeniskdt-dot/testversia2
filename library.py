"""Каталог книг и поиск в локальном списке."""
import re
import unicodedata
from html import escape
from pathlib import Path
from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field

DriveURL = Annotated[str, Field(pattern=r"^https://drive\.google\.com/(drive/(u/\d+/)?folders/|file/d/|open\?id=)[\w-]+[^\s]*$")]
BookID = Annotated[str, Field(pattern=r"^[a-z0-9_-]{1,59}$")]
Short = Annotated[str, Field(min_length=1, max_length=80)]
Paragraph = Annotated[str, Field(min_length=1, max_length=400)]
BOOKS_PER_PAGE = 6


class Book(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    title: Short
    author: Short
    original: Short | None = None
    aliases: list[Short] = Field(default_factory=list)
    topics: list[Short] = Field(default_factory=list)
    section: Short
    cover: str | None = Field(default=None, pattern=r"^[a-z0-9_-]+[.]jpg$")
    drive: DriveURL | None = None
    number: int | None = None
    extra_folders: dict[int, DriveURL] = Field(default_factory=dict)
    about: Paragraph
    useful: Paragraph
    limits: Paragraph

    def caption(self):
        heading = f"<b>{escape(self.title)}</b>\n{escape(self.author)}"
        if self.original and self.original != self.title:
            heading += f"  ·  <i>{escape(self.original)}</i>"
        return (f"{heading}\n\n📖 <b>О чём книга</b>\n{escape(self.about)}\n\n"
                f"💡 <b>Чем полезна</b>\n{escape(self.useful)}\n\n"
                f"⚠️ <b>Недостатки</b>\n{escape(self.limits)}")


class Collection(BaseModel):
    model_config = ConfigDict(extra="forbid")
    folder: DriveURL
    books: dict[BookID, Book] = Field(min_length=1)


COLLECTION = Collection.model_validate_json(Path(__file__).with_name("books.json").read_bytes())


def normalize(text):
    text = "".join(c for c in unicodedata.normalize("NFD", text) if not unicodedata.combining(c))
    return " ".join(re.findall(r"\w+", text.casefold().replace("ё", "е")))


def find_books(query):
    words = normalize(query).split()
    if query and not words:
        return []
    if query.isdecimal() and len(query) <= 5:
        return [key for key, book in COLLECTION.books.items()
                if book.number == int(query) or int(query) in book.extra_folders]
    matches = []
    for key, book in COLLECTION.books.items():
        fields = [book.title, book.original or "", book.author, book.section, *book.aliases, *book.topics]
        index = normalize(" ".join(fields))
        details = normalize(" ".join((book.about, book.useful, book.limits)))
        if all(word in index or (len(word) >= 4 and word in details) for word in words):
            matches.append(key)
    return sorted(matches, key=lambda key: normalize(COLLECTION.books[key].title))

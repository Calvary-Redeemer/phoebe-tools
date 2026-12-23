"""The ChurchCo editor and the public pages, driven with Playwright. A fixed script, no AI.

Every element is found by what it is (its block type, its label, its own text), and each must
be found the expected number of times. Anything else raises LayoutChanged before a click that
could change something. Nothing is retried or guessed.

The editor keeps changes in the browser until its Save button is pressed (to be confirmed on
the test page); this module presses it once per page and then reloads to read the page back.
"""
from __future__ import annotations

import hashlib
import re
from pathlib import Path

from shared import website

TIMEOUT = 45_000
BIG_FILE_TIMEOUT = 300_000      # sending or fetching a slides file of 50 MB or more
HEADING = '[data-editor-block-type="heading"] [contenteditable="true"]'


# Text is read with text_content: the theme capitalizes headings on screen, and inner_text
# would return what is drawn rather than what was typed.


class LayoutChanged(RuntimeError):
    """A page doesn't look the way this script knows it. Message is safe to show in Slack."""


def _one(locator, what: str):
    try:
        locator.first.wait_for(state="attached", timeout=TIMEOUT)
    except Exception as exc:
        raise LayoutChanged(f"I couldn't find {what}.") from exc
    count = locator.count()
    if count != 1:
        raise LayoutChanged(f"I expected one {what} and found {count}.")
    return locator


class Site:
    def __init__(self, page, settings: dict, email: str = "", password: str = ""):
        self.page, self.settings = page, settings
        self._email, self._password = email, password
        page.set_default_timeout(TIMEOUT)

    # ---- public pages, no sign-in ----

    def _public(self, key: str) -> None:
        self.page.goto(self.settings["public"] + self.settings["pages"][key]["path"], wait_until="domcontentloaded")

    def public_slides(self, key: str) -> str:
        self._public(key)
        link = self.page.get_by_role("link", name=re.compile(rf"^\s*{self.settings['slides_button']}\s*$", re.I))
        return _one(link, f"slides link on the public {key} page").get_attribute("href") or ""

    def public_questions(self) -> tuple[str, list[str]]:
        self._public("questions")
        heading = _one(self.page.locator("header h3"), "heading on the public questions page")
        items = self.page.locator("section.block-basic h3")
        _one(items.first, "question on the public questions page")
        return website.flat(heading.text_content()), [website.flat(t) for t in items.all_text_contents()]

    def current(self) -> dict:
        """What the public site shows now. These are the "old" values of a proposal."""
        heading, questions = self.public_questions()
        return {"slides_sunday": self.public_slides("sunday"), "slides_sermons": self.public_slides("sermons"),
                "heading": heading, "questions": questions}

    def file_hash(self, url: str) -> str:
        response = self.page.context.request.get(url, timeout=BIG_FILE_TIMEOUT)
        if not response.ok:
            raise LayoutChanged(f"The slides link answered HTTP {response.status}.")
        return hashlib.sha256(response.body()).hexdigest()

    # ---- the editor ----

    def open_editor(self, key: str) -> None:
        url = f"{self.settings['editor']}/admin/website/pages/{self.settings['pages'][key]['id']}"
        self.page.goto(url, wait_until="domcontentloaded")
        editor = self.page.locator("[data-editor-block]").first
        sign_in = self.page.get_by_role("button", name="Sign in", exact=True)
        # Signed out, ChurchCo shows "There's nothing here" at this address instead of asking to sign in.
        nothing = self.page.get_by_text(re.compile(r"There.s nothing here"))
        try:
            editor.or_(sign_in).or_(nothing).first.wait_for(state="attached")
            if not editor.count():
                if not sign_in.count():
                    self.page.goto(self.settings["editor"] + "/admin/login", wait_until="domcontentloaded")
                    sign_in.wait_for(state="attached")    # never comes if already signed in
                self._reject_cookies()
                self._sign_in()
                self.page.goto(url, wait_until="domcontentloaded")
            editor.wait_for(state="attached")
        except LayoutChanged:
            raise
        except Exception as exc:
            raise LayoutChanged(f"The {key} editor didn't open. This login may not be allowed "
                                "to edit that page.") from exc
        self._reject_cookies()

    def _reject_cookies(self) -> None:
        reject = self.page.get_by_role("button", name="Reject All")
        if reject.count():
            reject.first.click()

    def _sign_in(self) -> None:
        if not (self._email and self._password):
            raise LayoutChanged("ChurchCo asked for a sign-in and no password is set.")
        _one(self.page.get_by_label("Email address"), "email box").fill(self._email)
        _one(self.page.get_by_label("Password"), "password box").fill(self._password)
        remember = self.page.get_by_label("Remember me for 30 days")
        if remember.count():
            remember.check()
        self.page.get_by_role("button", name="Sign in", exact=True).click()
        try:
            self.page.wait_for_url(lambda u: "/login" not in u)
        except Exception as exc:
            raise LayoutChanged("The ChurchCo sign-in didn't go through. It may be asking for a code, "
                                "or the password is wrong.") from exc

    def _button(self):
        name = self.settings["slides_button"]
        return _one(self.page.locator(f'[data-editor-block-type="buttonrepeater"][text="{name}"]'),
                    f"{name} button in the editor")

    def editor_slides(self) -> str:
        return self._button().get_attribute("url") or ""

    def _headings(self, section: str):
        return self.page.locator(f'[data-editor-block-layer="section"][data-editor-block-type="{section}"] {HEADING}')

    def editor_questions(self) -> tuple[str, list[str]]:
        hero = self._headings("hero")
        _one(self.page.locator('[data-editor-block-layer="section"][data-editor-block-type="basic"]'),
             "questions block")
        hero.first.wait_for()
        if hero.count() != 2 or website.flat(hero.nth(0).text_content()) != website.PAGE_TITLE:
            raise LayoutChanged("The top of the questions page isn't the title and one heading under it.")
        items = [website.flat(t) for t in self._headings("basic").all_text_contents()]
        if not items or not all(re.match(rf"{n}\s*[.)]", t) for n, t in enumerate(items, 1)):
            raise LayoutChanged("The questions block isn't a numbered list, one question to each line.")
        return website.flat(hero.nth(1).text_content()), items

    # ---- changes (in the editor until save()) ----

    def _replace_text(self, locator, text: str) -> None:
        locator.click()
        locator.select_text()
        self.page.keyboard.insert_text(text)
        if website.flat(locator.text_content()) != website.flat(text):
            raise LayoutChanged("A text box didn't take the new text.")

    def set_questions(self, heading: str, items: list[str]) -> None:
        self.editor_questions()
        boxes = self._headings("basic")
        if boxes.count() != len(items):
            _one(self.page.get_by_role("button", name="Layers view"), "Layers view button").click()
            while boxes.count() != len(items):
                before = boxes.count()
                verb = "Duplicate" if before < len(items) else "Delete"
                _one(self.page.get_by_role("button", name=re.compile(rf"^{verb} {before}\s*[.)]")),
                     f"{verb} button for question {before}").click()
                after = before + (1 if verb == "Duplicate" else -1)
                self.page.wait_for_function(
                    "([selector, n]) => document.querySelectorAll(selector).length === n",
                    arg=[f'[data-editor-block-layer="section"][data-editor-block-type="basic"] {HEADING}', after])
                if verb == "Duplicate":       # renumber the copy so the next one can be told apart
                    self._replace_text(boxes.nth(before), f"{after}. …")
        for index, text in enumerate(items):
            self._replace_text(boxes.nth(index), text)
        self._replace_text(self._headings("hero").nth(1), heading)

    def _dialog(self, title: str):
        panel = self.page.locator('[id^="headlessui-dialog-panel"]')
        return _one(panel.filter(has=self.page.get_by_role("heading", name=title, exact=True)), f"\"{title}\" window")

    def _open_slides_dialog(self):
        self._button().locator("span").first.click()
        dialog = self._dialog("Edit button")
        kind = dialog.locator('select:has(option[value="media"])')
        if _one(kind, "content type list").input_value() != "media":
            raise LayoutChanged("The slides button no longer links to a media file.")
        return dialog, _one(dialog.locator('input[placeholder="https://google.com"]'), "link box")

    def set_slides(self, url: str) -> None:
        dialog, box = self._open_slides_dialog()
        box.fill(url)
        dialog.get_by_role("button", name="Save", exact=True).click()
        dialog.wait_for(state="hidden")
        if self.editor_slides() != url:
            raise LayoutChanged("The slides button didn't take the new link.")

    def upload_slides(self, path: Path) -> str:
        """Add the PDF to the media library and set this page's button to it. Returns its address.
        The file's name carries its hash, so the address picked can only be this file."""
        dialog, box = self._open_slides_dialog()
        dialog.get_by_role("button", name="Select Media", exact=True).click()
        picker = self._dialog("Select or Upload Media")
        picker.get_by_role("button", name="Upload", exact=True).click()
        _one(picker.locator('input[type="file"]'), "upload box").set_input_files(path)
        chosen = ("name => [...document.querySelectorAll('input[placeholder=\"https://google.com\"]')]"
                  ".some(i => i.value.endsWith(name))")
        try:                                       # some uploads select the file themselves
            # Allow a big file time to finish sending before touching the window again.
            self.page.wait_for_function(chosen, arg=path.name, timeout=8_000 + path.stat().st_size // 200)
        except Exception:                          # otherwise pick it from the library by its name
            picker.get_by_role("button", name="Library", exact=True).click()
            _one(picker.get_by_text(path.name), "uploaded file in the media library").click()
            self.page.wait_for_function(chosen, arg=path.name)
        url = box.input_value()
        dialog.get_by_role("button", name="Save", exact=True).click()
        dialog.wait_for(state="hidden")
        return url

    def upload_and_link(self, path: Path) -> str:
        try:
            url = self.upload_slides(path)
        except LayoutChanged:
            raise
        except Exception as exc:
            raise LayoutChanged("The upload didn't end with the new file selected.") from exc
        if not url.endswith(path.name) or self.editor_slides() != url:
            raise LayoutChanged("The slides button didn't take the uploaded file.")
        return url

    def save(self) -> None:
        button = _one(self.page.locator('button[type="button"]').filter(has_text=re.compile(r"^\s*Save\s*$")),
                      "Save button")
        button.click()
        self.page.wait_for_load_state("networkidle")

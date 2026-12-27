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

import httpx

from shared import website

TIMEOUT = 45_000
SETTLE = 1_500          # between looks at a list that is still loading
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
        # Streamed: the browser's own request holds the whole file in memory more than once.
        digest = hashlib.sha256()
        with httpx.stream("GET", url, timeout=BIG_FILE_TIMEOUT / 1000, follow_redirects=True) as response:
            if not response.is_success:
                raise LayoutChanged(f"The slides link answered HTTP {response.status_code}.")
            for chunk in response.iter_bytes(1 << 20):
                digest.update(chunk)
        return digest.hexdigest()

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

    # The media library, as seen on the real site: a card per file, newest first, 32 to a page,
    # each showing its name twice (under the icon and again on hover), and a search box. A
    # card gives no address until it is chosen, and choosing one closes the window.

    def _open_picker(self, dialog, box):
        box.fill("")                              # so a filled box can only mean a new choice
        dialog.get_by_role("button", name="Select Media", exact=True).click()
        return self._dialog("Select or Upload Media")

    def _cards(self, picker, name: str):
        """The library's cards for this name, once the search has settled."""
        picker.get_by_role("button", name="Library", exact=True).click()
        _one(picker.locator('input[placeholder^="Search"]'), "media search box").fill(name)
        label = self.page.get_by_text(re.compile(rf"^(\./)?{re.escape(name)}$"))
        cards = picker.locator('button[data-media-card="true"]').filter(has=label)
        count = -1
        for _ in range(10):
            self.page.wait_for_timeout(SETTLE)
            if cards.count() == count:
                break
            count = cards.count()
        return cards

    def _chosen(self, name: str, timeout: float) -> bool:
        try:
            self.page.wait_for_function(
                "name => [...document.querySelectorAll('input[placeholder=\"https://google.com\"]')]"
                ".some(i => i.value.endsWith(name))", arg=name, timeout=timeout)
        except Exception:
            return False
        return True

    def _sent(self, name: str, timeout: float) -> bool:
        """Wait after handing over a file. True if it selected itself; raises if ChurchCo refused it."""
        try:
            outcome = self.page.wait_for_function(
                """name => {
                    if ([...document.querySelectorAll('input[placeholder="https://google.com"]')]
                        .some(i => i.value.endsWith(name))) return 'chosen';
                    const panels = [...document.querySelectorAll('[id^="headlessui-dialog-panel"]')];
                    const refused = panels.map(p => p.innerText.match(/File is larger than [^\\n]*/)).find(Boolean);
                    return refused ? refused[0] : false;
                }""", arg=name, timeout=timeout).json_value()
        except Exception:
            return False
        if outcome != "chosen":
            raise LayoutChanged(f"ChurchCo refused the slides file: {outcome.strip().rstrip('.')}.")
        return True

    def _choose_from_library(self, dialog, box, path: Path, digest: str) -> str | None:
        """Choose a library file with this name AND these exact bytes. None if there isn't one.
        Leaves the media window closed either way."""
        index = 0
        while True:
            picker = self._open_picker(dialog, box)
            cards = self._cards(picker, path.name)
            if index >= cards.count():
                self.page.keyboard.press("Escape")
                picker.wait_for(state="hidden")
                return None
            cards.nth(index).click()
            if not self._chosen(path.name, TIMEOUT):
                raise LayoutChanged("Choosing a file in the media library didn't fill in its address.")
            picker.wait_for(state="hidden")
            url = box.input_value()
            if self.file_hash(url) == digest:
                return url
            index += 1                            # same name, different file: leave it alone

    def upload_slides(self, path: Path) -> str:
        """Set this page's button to the library's copy of the PDF, adding it only if the
        library doesn't have these exact bytes already, so a retry never adds another. Returns
        its address."""
        digest = hashlib.sha256(path.read_bytes()).hexdigest()
        dialog, box = self._open_slides_dialog()
        url = self._choose_from_library(dialog, box, path, digest)
        if url is None:
            picker = self._open_picker(dialog, box)
            picker.get_by_role("button", name="Upload", exact=True).click()
            _one(picker.locator('input[type="file"]'), "upload box").set_input_files(path)
            # Allow a big file time to finish sending before touching the window again.
            sending = path.stat().st_size // 200
            if self._sent(path.name, 8_000 + sending):            # some uploads select themselves
                url = box.input_value()
                if self.file_hash(url) != digest:
                    raise LayoutChanged("The upload selected a different file from the one I sent.")
            else:
                for _ in range(max(3, (TIMEOUT + sending) // 5_000)):
                    if self._cards(picker, path.name).count():
                        break
                    picker.get_by_role("button", name="Upload", exact=True).click()   # reloads the list
                    self.page.wait_for_timeout(SETTLE)
                self.page.keyboard.press("Escape")
                picker.wait_for(state="hidden")
                url = self._choose_from_library(dialog, box, path, digest)
                if url is None:
                    raise LayoutChanged("I uploaded the slides but can't find them in the media library.")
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

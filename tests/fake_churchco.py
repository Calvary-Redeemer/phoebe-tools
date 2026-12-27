"""A stand-in for the ChurchCo editor and the public site, served to a real browser.

It copies what the real pages showed on Dec 23, 2026: block attributes, the slides button,
the button and media windows, the layers buttons, and the public headings. Behaviour after an
upload or a Save is partly an assumption the test page still has to confirm.
"""
from __future__ import annotations

import base64
import hashlib
import html
import json
from urllib.parse import urlparse

EDITOR, PUBLIC = "https://app.thechurchco.com", "https://www.redeemer.faith"
MEDIA = "https://media.thechurchcoassets.com/accounts/1"
SETTINGS = {"editor": EDITOR, "public": PUBLIC, "slides_button": "Sermon Slides",
            "pages": {"sunday": {"id": "id-sunday", "path": "/sunday/"},
                      "sermons": {"id": "id-sermons", "path": "/sermons/"},
                      "questions": {"id": "id-questions", "path": "/sermon-application-questions/"}}}


class FakeSite:
    def __init__(self):
        old = f"{MEDIA}/aaa-./old.pdf"
        self.files = {old: b"%PDF-old"}
        self.pages = {"sunday": old, "sermons": old}
        self.heading = 'Isaiah 11.1-16: "The Reign"'
        self.questions = ["1. One?", "2. Two?", "3. Three?"]
        self.saves: list[str] = []
        self.uploads = 0
        self.signed_in, self.password = True, "pw"
        self.upload_selects = True          # False: the upload only lands in the library
        self.broken: set[str] = set()       # "button", "save-ignored", "two-buttons", "too-large"

    def route(self, context):
        context.route("**/*", self._serve)

    def _serve(self, route, request):
        url = urlparse(request.url)
        base = f"{url.scheme}://{url.netloc}"
        if base == EDITOR:
            return self._editor(route, request, url.path)
        if base == PUBLIC:
            return route.fulfill(content_type="text/html", body=self._public(url.path))
        if base == "https://media.thechurchcoassets.com":
            key = next((k for k in self.files if urlparse(k).path.replace("/./", "/") == url.path.replace("/./", "/")), None)
            if key:
                return route.fulfill(content_type="application/pdf", body=self.files[key])
        return route.fulfill(status=404, body="no")

    def _public(self, path):
        e = html.escape
        if path == "/sermon-application-questions/":
            items = "".join(f"<h3>{e(q)}</h3>" for q in self.questions)
            return (f"<style>h1,h3{{text-transform:capitalize}}</style><header><h1>Sermon Application Questions</h1><h3>{e(self.heading)}</h3></header>"
                    f"<section class='tcc-block block-basic'>{items}</section>")
        key = "sunday" if path == "/sunday/" else "sermons"
        return f"<a href='{e(self.pages[key])}'>Sermon Slides</a>"

    def _editor(self, route, request, path):
        if path == "/api/upload":
            self.uploads += 1
            data = request.post_data_json
            url = f"{MEDIA}/{len(self.files)}-./{data['name']}"
            self.files[url] = base64.b64decode(data["data"])
            return route.fulfill(json={"url": url})
        if path == "/api/save":
            data = request.post_data_json
            self.saves.append(data["page"])
            if "save-ignored" not in self.broken:
                if data["page"] == "questions":
                    self.heading, self.questions = data["heading"], data["questions"]
                else:
                    self.pages[data["page"]] = data["url"]
            return route.fulfill(json={})
        if path == "/api/signin":
            self.signed_in = request.post_data_json["password"] == self.password
            return route.fulfill(json={"ok": self.signed_in})
        if path.endswith("/login"):
            body = "<h1>Dashboard</h1>" if self.signed_in else LOGIN
            return route.fulfill(content_type="text/html", body=body)
        if not self.signed_in:           # as ChurchCo does: no redirect to the sign-in page
            return route.fulfill(content_type="text/html", body="<h1>So Sorry</h1><p>There's nothing here.</p>")
        page = path.rsplit("/", 1)[-1].removeprefix("id-")
        return route.fulfill(content_type="text/html", body=self._editor_page(page))

    def _editor_page(self, page):
        state = {"page": page, "heading": self.heading, "questions": self.questions,
                 "url": self.pages.get(page, ""), "library": list(self.files),
                 "selects": self.upload_selects, "broken": sorted(self.broken)}
        return EDITOR_PAGE.replace("__STATE__", json.dumps(state))


LOGIN = """<label>Email address<input id=e></label><label>Password<input id=p type=password></label>
<label><input type=checkbox> Remember me for 30 days</label><button id=b>Sign in</button>
<script>
b.onclick=async()=>{const r=await (await fetch('/api/signin',{method:'POST',body:JSON.stringify({password:p.value})})).json();
if(r.ok)location.href='/admin'}</script>"""

EDITOR_PAGE = """<!doctype html><meta charset=utf-8><style>h1,h3{text-transform:capitalize}</style><div id=top><button type=button aria-label="Layers view">L</button>
<button type=button id=save>Save</button></div><div id=canvas></div><div id=layers hidden></div><div id=modal></div>
<script>
const S=__STATE__, $=(h)=>{const d=document.createElement('div');d.innerHTML=h;return d.firstElementChild};
const head=(tag,text)=>`<div data-editor-block data-editor-block-layer="rich" data-editor-block-type="heading"><${tag} contenteditable="true"></${tag}></div>`;
const section=(type)=>$(`<div data-editor-block data-editor-block-layer="section" data-editor-block-type="${type}"></div>`);
function addHeading(sec,tag,text){const el=$(head(tag));el.firstElementChild.textContent=text;sec.appendChild(el);return el}
let basic;
if(S.page==='questions'){
  const hero=section('hero');canvas.appendChild(hero);addHeading(hero,'h1','Sermon Application Questions');addHeading(hero,'h3',S.heading);
  basic=section('basic');canvas.appendChild(basic);S.questions.forEach(q=>addHeading(basic,'h3',q));
}else if(!S.broken.includes('button')){
  const n=S.broken.includes('two-buttons')?2:1;
  for(let i=0;i<n;i++){const a=$(`<a data-editor-block data-editor-block-layer="item" data-editor-block-type="buttonrepeater" text="Sermon Slides"><span>Sermon Slides</span></a>`);
    a.setAttribute('url',S.url);canvas.appendChild(a);a.onclick=(e)=>{e.preventDefault();editButton(a)}}
}else canvas.appendChild(section('hero'));
canvas.addEventListener('input',()=>{if(!layers.hidden)draw()});
document.querySelector('[aria-label="Layers view"]').onclick=()=>{layers.hidden=false;draw()};
function draw(){layers.innerHTML='';[...basic.children].forEach((el)=>{const name=el.textContent.slice(0,30);
  for(const verb of ['Duplicate','Delete']){const b=document.createElement('button');b.setAttribute('aria-label',verb+' '+name);b.textContent=verb[0];
    b.onclick=()=>{verb==='Delete'?el.remove():el.after(el.cloneNode(true));draw()};layers.appendChild(b)}})}
function dialog(title,body){const d=$(`<div id="headlessui-dialog-panel-${Math.random().toString(36).slice(2)}"><h3>${title}</h3>${body}</div>`);modal.appendChild(d);return d}
function editButton(a){
  const d=dialog('Edit button',`<select><option value=linking>Linking</option></select><input value="Sermon Slides">
  <select><option value=url>Url</option><option value=media selected>Media</option></select>
  <input placeholder="https://google.com"><button type=button>Select Media</button><button type=button>Cancel</button><button type=submit>Save</button>`);
  const box=d.querySelector('input[placeholder]');box.value=a.getAttribute('url');
  const b=[...d.querySelectorAll('button')];b[0].onclick=()=>picker(box);b[1].onclick=()=>d.remove();b[2].onclick=()=>{a.setAttribute('url',box.value);d.remove()}}
function picker(box){
  const d=dialog('Select or Upload Media','<button type=button>Library</button><button type=button>Upload</button><div></div>');
  const [lib,up]=d.querySelectorAll('button'), area=d.querySelector('div');
  d.tabIndex=0;d.focus();
  d.addEventListener('keydown',e=>{if(e.key==='Escape')d.remove()});
  function show(){area.innerHTML='<input placeholder="Search..."><section></section>';
    const search=area.firstChild, list=area.lastChild;
    const draw=()=>{list.innerHTML='';[...S.library].reverse().forEach(u=>{const name='./'+u.split('/').pop();
      if(!name.includes(search.value))return;
      const t=$('<button type=button data-media-card="true"><div><p></p></div><p></p></button>');
      t.querySelectorAll('p').forEach(p=>p.textContent=name);
      t.onclick=()=>{box.value=u;d.remove()};list.appendChild(t)})};
    search.oninput=()=>setTimeout(draw,150);draw()}
  lib.onclick=show;show();
  up.onclick=()=>{area.innerHTML='<input type=file>';area.firstChild.onchange=async(e)=>{const f=e.target.files[0];
    if(S.broken.includes('too-large')){area.innerHTML='<p>x.pdf - 175 MB</p><p>File is larger than 150 MB</p>';return}
    const data=btoa(String.fromCharCode(...new Uint8Array(await f.arrayBuffer())));
    const {url}=await (await fetch('/api/upload',{method:'POST',body:JSON.stringify({name:f.name,data})})).json();
    S.library.push(url);if(S.selects){box.value=url;d.remove()}else area.innerHTML='uploaded'}};}
save.onclick=()=>{const hs=[...document.querySelectorAll('[data-editor-block-type=heading] [contenteditable]')].map(h=>h.textContent);
  const a=document.querySelector('a[url]');
  fetch('/api/save',{method:'POST',body:JSON.stringify({page:S.page,heading:hs[1]||'',questions:hs.slice(2),url:a&&a.getAttribute('url')})})};
</script>"""


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()

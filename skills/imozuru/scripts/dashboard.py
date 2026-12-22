#!/usr/bin/env python3
"""調べものの履歴を1枚のページ（index.html）にする。調査の置き場（既定 ~/research）を走査する。

ホームに最近の調査と全体の集計、各調査に文書・論点・調査記録を表示する。
記録のない項目と、記録上の0件は区別する。

使い方:
    dashboard.py [research_dir] [--runs runs.md] [--out index.html]
        research_dir … 調査の置き場（既定 ~/research）。直下のフォルダを1件の調査として読む
        --runs       … 回した記録の台帳（任意）。「調査を区切った理由」「感覚と合った？」の列を読む
        --out        … 書き出す先（既定 <research_dir>/index.html）
        --bundle DIR … ページと各調査の文書（詳細レポート・抜き書き・map.md・log.md）だけを DIR に写す。
                       原文（sources/）は写さない。スマホで見るためにどこかへ載せる束で、入れたファイルの一覧を出す
        --serve [PORT] … ページと文書を 127.0.0.1:PORT（既定 8765）で配る。読み取り専用で、合言葉つきの URL を出す。
                       合言葉は IMOZURU_SERVE_TOKEN で固定できる（スマホのブックマークを保つため）
"""

import argparse
import base64
import hashlib
import html
import json
import os
import re
import shutil
import sys
import tempfile
from collections import Counter
from pathlib import Path
from urllib.parse import urlsplit

sys.path.insert(0, str(Path(__file__).resolve().parent))
import palette  # noqa: E402
from palette import THEMES  # noqa: E402
import skin  # noqa: E402  文書（md の表示）の見た目

esc = lambda s: html.escape(str(s), quote=True)  # noqa: E731

REASON_COLOR = {"論点充足": 1, "一部充足": 2, "期限到達": 3, "取得不可": 4}
REASON_RULES = (
    ("期限到達", ("約束", "打ち切", "試験運転", "上限")),
    ("取得不可", ("ログイン", "有料", "壁", "ボット", "CAPTCHA", "取れない", "取得できな", "購読")),
    ("情報飽和", ("飽和",)),
    ("周回上限", ("4周",)),
    ("論点充足", ("被覆", "根拠あり", "全部に原文", "全部付いた", "原文が付いた", "原文の場所が付いた")),
    ("一部充足", ("一部", "区切", "停止", "まで", "打ち止め", "判断")),
)
# 「論点6/6に原文」のように分子と分母が同じなら、全部そろったとみなす
ALL_ATTACHED = re.compile(r"(\d+)\s*/\s*\1\s*に原文")
ROUND_HEAD = re.compile(r"^#{2,4}\s*(\d+)\s*周目", re.M)
CHECK_ITEM = re.compile(r"^\s*-\s*\[([ xX])\]\s*(.+)$", re.M)
SOURCE_ROW = re.compile(r"^\|(.+)\|\s*$", re.M)
URL = re.compile(r"https?://[^\s|)>\]]+")
# 日本語のフォルダ名を残しつつ、CSS の構文になる文字を一覧に入れない
SLUG = re.compile(r"[\w-]+")


def classify(reason: str) -> str:
    if ALL_ATTACHED.search(reason) and not any(w in reason for w in REASON_RULES[0][1] + REASON_RULES[1][1]):
        return "論点充足"
    for label, words in REASON_RULES:
        if any(w in reason for w in words):
            return label
    return "その他"


def section(text: str, heading: str) -> str:
    """map.md の「## 見出し」から次の「## 」までを返す。無ければ空。"""
    m = re.search(rf"^##\s*{re.escape(heading)}\s*$", text, re.M)
    if not m:
        return ""
    rest = text[m.end():]
    n = re.search(r"^##\s", rest, re.M)
    return rest[:n.start()] if n else rest


def section_prefix(text: str, heading: str) -> str:
    """section() の、見出しの後ろに「（説明）」が付いていても拾う版。古い map.md は「## 場（学会・雑誌…）」と書いた"""
    m = re.search(rf"^##\s*{re.escape(heading)}\s*(?:[（(].*)?$", text, re.M)
    if not m:
        return ""
    rest = text[m.end():]
    n = re.search(r"^##\s", rest, re.M)
    return rest[:n.start()] if n else rest


# 一覧の検索で探す map.md の節。古い map.md は媒体を「場」と書いた
WORD_SECTIONS = (("用語", ("用語",)), ("人", ("人",)), ("媒体", ("媒体", "場")))
TITLE_MAX = 20
WORD_MAX = 120  # 1項目の長さ。説明の続きや場所の注記まで入れると、関係の無い語にも当たる


def map_words(map_text: str) -> list[tuple[str, str]]:
    """map.md の用語・人・媒体の箇条を（種類, 文）で返す。文は「 — 」より前（場所の注記は外す）"""
    words = []
    for kind, headings in WORD_SECTIONS:
        body = next((s for h in headings if (s := section_prefix(map_text, h))), "")
        for line in re.findall(r"^\s*-\s+(.+)$", body, re.M):
            head = re.split(r"\s+—\s*|\s*—\s+", line, maxsplit=1)[0].strip()
            if head:
                words.append((kind, head[:WORD_MAX]))
    return words


def topic_file(path: Path) -> bool:
    # 記録も文書も置き場の外を読ませない。内向きでもリンクは配らない
    try:
        if path.is_symlink() or path.parent.is_symlink():
            return False
        path.resolve().relative_to(path.parent.resolve())
        return path.is_file()
    except (OSError, ValueError, RuntimeError):
        return False


def read(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8", errors="replace") if topic_file(path) else ""
    except OSError:
        return ""


def load_jsonl(path: Path) -> list[dict]:
    rows = []
    for line in read(path).splitlines():
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if isinstance(row, dict):
            rows.append(row)
    return rows


def load_runs(path: Path | None) -> list[dict]:
    """回した記録の台帳の表を読む。列の名前で引くので、列が増えても読める。"""
    if not path:
        return []
    rows, header = [], None
    for line in read(path).splitlines():
        if not line.startswith("|"):
            continue
        cells = [c.strip() for c in line.strip().strip("|").split("|")]
        if header is None:
            header = cells
            continue
        if set(line.replace("|", "").strip()) <= set("-: "):
            continue
        # 途中から「回した人」の列を省いて書いた行がある。列が1つ足りなければ、その列を空として読む
        if len(cells) == len(header) - 1 and "回した人" in header:
            cells.insert(header.index("回した人"), "")
        rows.append(dict(zip(header, cells)))
    return rows


def match_run(slug: str, runs: list[dict]) -> dict | None:
    """台帳の行を話題のフォルダ名で探す。名前が書かれていない行とは結び付けない（取り違えるより記録なしのほうがよい）。
    同じ話題を何度か回したときは最後の行を使う。見張り（新着の確認）の行より、掘った行を優先する。"""
    hits = [r for r in runs if re.search(rf"(?<![\w-]){re.escape(slug)}(?![\w-])", r.get("話題", ""))]
    dug = [r for r in hits if "掘り" in r.get("型", "")]
    return (dug or hits or [None])[-1]


def count_sources(src: Path) -> int:
    """原文の本数。同じ名前の .pdf と .txt は1本と数える。"""
    if not src.is_dir():
        return 0
    stems = {p.stem for p in src.iterdir() if p.is_file() or p.is_symlink()}
    return len(stems)


def source_hosts(map_text: str) -> list[str]:
    """map.md の原文の表から、元の URL のホストを1行1つ拾う。"""
    hosts = []
    for row in SOURCE_ROW.findall(section(map_text, "原文（sources/）") or section(map_text, "原文")):
        if set(row.replace("|", "").strip()) <= set("-: "):
            continue
        m = URL.search(row)
        if m:
            # 外部由来の壊れた URL で、ほかの調査まで表示不能にしない
            try:
                host = urlsplit(m.group(0)).hostname
            except ValueError:
                continue
            if host:
                hosts.append(host.removeprefix("www."))
    return hosts


def topic_info(d: Path, runs: list[dict]) -> dict:
    map_text, log_text = read(d / "map.md"), read(d / "log.md")
    info: dict = {"slug": d.name, "has_map": bool(map_text)}
    q = re.search(r"^問い[:：]\s*(.+)$", map_text, re.M)
    info["question"] = q.group(1).strip() if q else ""
    # 一覧の検索で、漢字の語をひらがなやローマ字でも当てるための読み。調べるときに問いの主な語の読みを書く。
    # 読みの辞書は外部のデータしか無く（Migemo も Sudachi も）、標準ライブラリだけでは付けられない
    r = re.search(r"^読み[:：]\s*(.+)$", map_text, re.M)
    info["reading"] = r.group(1).strip() if r else ""
    # 一覧と詳細の見出しに出す短い題。問いは調べる範囲を決める文で長くなるので、見出しは別に持つ

    ti = re.search(r"^題[:：]\s*(.+)$", map_text, re.M)
    info["title"] = ti.group(1).strip() if ti else ""
    date = re.search(r"(20\d\d-\d\d-\d\d)", log_text) or re.search(r"(20\d\d-\d\d-\d\d)", map_text)
    info["date"] = date.group(1) if date else ""
    rounds = [int(n) for n in ROUND_HEAD.findall(log_text)]
    records = load_jsonl(d / "queries.jsonl")
    if records:
        rounds += [r.get("round", 0) for r in records if isinstance(r.get("round"), int)]
    # 周は SKILL.md の定義どおり、1周目以降にたどった周の数（0周目は地図づくりなので数えない）。
    # 台帳（runs.md）は行によって 0周目を数えたり数えなかったりするので、台帳の値は別に原文のまま見せる
    info["rounds"] = len({r for r in rounds if r >= 1}) if rounds else None
    info["sources"] = count_sources(d / "sources")
    info["hosts"] = source_hosts(map_text)
    info["words"] = map_words(map_text)

    claims = []
    for path in (d / "digest.json", d / "extracts.json"):
        try:
            data = json.loads(read(path) or "null")
        except ValueError:
            data = None
        if not isinstance(data, dict):
            continue
        reason = data.get("stopped")
        if isinstance(reason, str) and reason.strip():
            info.setdefault("stopped", reason.strip())
        if not claims and isinstance(data.get("claims"), list):
            for item in data["claims"]:
                if not isinstance(item, dict):
                    continue
                claim, status = item.get("claim"), item.get("status")
                if isinstance(claim, str) and claim.strip():
                    label = status.strip() if isinstance(status, str) else ""
                    claims.append((claim.strip(), label or "未確認"))
    if not claims:
        claims = [(text.strip(), "根拠あり" if mark.lower() == "x" else "未確認")
                  for mark, text in CHECK_ITEM.findall(section(map_text, "調査の論点"))]
    old = {"付いた": "根拠あり", "一部だけ": "一部のみ", "付かなかった": "根拠なし"}
    info["claims"] = [(c, old.get(s, s)) for c, s in claims]

    run = match_run(d.name, runs)
    info["run"] = run
    reason = (run or {}).get("調査を区切った理由") or info.get("stopped") or ""
    info["reason"] = reason
    info["reason_class"] = classify(reason) if reason else "記録欠落"

    info["searches"] = len(records) if records else None
    results = [r["hits"] for r in records if isinstance(r.get("hits"), list)]
    info["queries_with_results"] = len(results)
    info["hits"] = sum(map(len, results)) if results else None
    fetches = [f["status"] for f in load_jsonl(d / "fetch-log.jsonl") if f.get("status") in ("OK", "FAIL")]
    info["fetch_ok"] = fetches.count("OK") if fetches else None
    info["fetch_ng"] = fetches.count("FAIL") if fetches else None
    info["docs"] = [(name, label) for name, label in (("digest.html", "詳細レポート"), ("report.html", "抜き書き"),
                                                       ("map.md", "調査の地図"), ("log.md", "調査ログ"))
                    if topic_file(d / name)]
    return info


def write_bundle(topics: list[dict], root: Path, dest: Path) -> int:
    """ページと文書だけを dest に写す。文書の中の相対リンクは同じ並びのまま動く。
    束は調査の中身そのもの（原文からの引用を含む）なので、何を入れたかを1件ずつ出す"""
    # 途中まで書いてからリンクに気付くと、既存の束も壊すので先に全出力先を調べる
    paths = [dest / "index.html", dest / ICON.name]
    paths += [dest / t["slug"] for t in topics]
    pages = []
    for topic in topics:
        docs = []
        for name, label in topic["docs"]:
            paths.append(dest / topic["slug"] / name)
            if name.endswith(".md"):
                name += ".html"
                paths.append(dest / topic["slug"] / name)
            docs.append((name, label))
        pages.append({**topic, "docs": docs})
    for path in paths:
        for p in (path, *path.parents):
            if p.is_symlink():
                raise ValueError(f"束の出力先にシンボリックリンクは使えない: {p}")
    if dest.resolve() == root.resolve() or root.resolve() in dest.resolve().parents:
        print(f"束の置き場は調査の置き場の外にする: {dest}", file=sys.stderr)
        return 2
    dest.mkdir(parents=True, exist_ok=True)
    (dest / "index.html").write_text(render(pages, root), encoding="utf-8")
    files = ["index.html"]
    if ICON.is_file():
        shutil.copyfile(ICON, dest / ICON.name)
        files.append(ICON.name)
    for t in topics:
        for name, _ in t["docs"]:
            (dest / t["slug"]).mkdir(exist_ok=True)
            src = root / t["slug"] / name
            if not topic_file(src):
                continue
            content = src.read_bytes()
            page = with_back(name, content, t["slug"], bundle=True)
            if name.endswith(".md"):
                (dest / t["slug"] / name).write_bytes(content)
                files.append(f'{t["slug"]}/{name}')
                name += ".html"
            (dest / t["slug"] / name).write_bytes(page)
            files.append(f'{t["slug"]}/{name}')
    size = sum((dest / f).stat().st_size for f in files)
    for f in files:
        print(f)
    print(f"→ {dest}（{len(files)} ファイル・{size / 1e6:.1f} MB。原文は入れていない）")
    print("注意: 詳細レポートと抜き書きには原文からの引用が入る。束を人に渡すときや公開の場所へ置くときは中身を確かめる")
    return 0


# 戻るボタンの色は palette.HUD_LIGHT・HUD_DARK。文書の地（象牙の紙・暗い設定では胡桃材）の明暗の反対側を当てる
HUD_ICON = ('<svg viewBox="0 0 24 24" width="22" height="22" aria-hidden="true" fill="none" stroke="currentColor" '
            'stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M15 5l-7 7 7 7"/></svg>')


def hud_css(scheme: str) -> str:
    """scheme は "auto"（文書の明暗の切り替えに合わせる）か "dark"（暗い地に固定したページ）"""
    def vars_(k):
        return palette.css_vars(palette.HUD_DARK if k == "dark" else palette.HUD_LIGHT)
    css = (f'.imz-hud{{{vars_("dark" if scheme == "dark" else "light")};position:fixed;z-index:2147483647;'
           'left:max(14px,env(safe-area-inset-left));bottom:max(14px,env(safe-area-inset-bottom));'
           'width:46px;height:46px;border-radius:50%;display:grid;place-items:center;'
           'background:var(--hud-bg);color:var(--hud-fg);box-shadow:0 0 0 1px color-mix(in oklch,var(--hud-fg) 35%,transparent),0 6px 16px -6px color-mix(in oklch,var(--hud-umbra) 60%,transparent);'
           'transition:transform .15s}.imz-hud:active{transform:scale(.92)}'
           '.imz-hud:focus-visible{outline:2px solid var(--hud-fg);outline-offset:3px}')
    if scheme == "auto":
        css += f'@media (prefers-color-scheme:dark){{.imz-hud{{{vars_("dark")}}}}}'
    return css


# iPhone の Safari は iframe を指定しても画面全体を印刷するため、文書を単独で開く。
# 再読み込み時に印刷を繰り返さないよう、ダイアログを開く前に ?print=1 を外す。
PRINT_NOW_JS = ("(function(){function go(){document.querySelectorAll('details.s:not([open]),details.ans:not([open])').forEach(function(d){d.open=true});"
                "try{history.replaceState(null,'',location.pathname)}catch(x){}setTimeout(function(){window.print()},250)}"
                "function ready(){(document.fonts&&document.fonts.ready?document.fonts.ready:Promise.resolve()).then(go)}"
                "if(document.readyState==='complete')ready();else addEventListener('load',ready)})();")


def allow_script(text: str, js: str) -> str:
    """書き出し済みの文書の CSP（meta）に、差し込むスクリプトのハッシュを足す。ほかの許可は変えない"""
    h = "'sha256-" + base64.b64encode(hashlib.sha256(js.encode()).digest()).decode() + "'"
    m = re.search(r'(<meta http-equiv="Content-Security-Policy" content=")([^"]*)(")', text)
    if not m:
        return text
    csp = m.group(2)
    csp = csp.replace("script-src ", f"script-src {h} ", 1) if "script-src " in csp else f"{csp}; script-src {h}"
    return text[:m.start(2)] + csp + text[m.end(2):]


def with_back(name: str, data: bytes, slug: str, hud: bool = True, print_now: bool = False,
              *, bundle: bool = False) -> bytes:
    """文書を単独で開くときの戻るリンクと、必要なら印刷処理を追加する。"""
    scripts = []
    if print_now:
        scripts.append(PRINT_NOW_JS)
    elif bundle:
        scripts.append('if(self!==top){document.querySelector(".imz-hud").remove()}'
                       'else if(location.protocol==="file:"&&location.search==="?print=1"){'
                       + PRINT_NOW_JS + '}')

    hud = (f'<style>{hud_css("dark")}</style>'
           f'<a class="imz-hud" href="../index.html#t-{esc(slug)}" target="_top" aria-label="調査記録へ戻る">{HUD_ICON}</a>') if hud else ""
    text = data.decode("utf-8", errors="replace")
    if name.endswith(".md"):
        # map.md・log.md は、見出し・箇条書き・表などに組んで象牙の紙に載せる。
        # 中身は他人が書いた文を含むので、skin.md_html が全部エスケープしてから組む
        body = f'<article class="sheet md">{skin.md_html(text)}</article>{hud}'
        return skin.page(f"{slug} {name}", body, extra_head=f"<style>{skin.CSS}</style>",
                         scripts=tuple(scripts)).encode()
    # 前に書き出した文書は印刷の見た目（skin.PRINT_CSS）を持たないので、配るときに足す。文書の CSP は style を許している
    hud += f"<style>{skin.PRINT_CSS}</style>"
    for script in scripts:
        text = allow_script(text, script)
        hud += f"<script>{script}</script>"
    i = text.lower().rfind("</body>")
    return (text[:i] + hud + text[i:] if i >= 0 else text + hud).encode()


def make_handler(root: Path, runs: list[dict], token: str):
    """ページと文書だけを返す読み取り専用の窓口。返す先は collect() の文書の一覧に在るものに限る＝
    パスを組み立てて開かないので、sources/ や置き場の外へは届かない。
    合言葉は最初に ?k= で受け取り、以後は cookie で通す（Tailscale の外へ出す道具で開いたときの最後の鍵）"""
    import secrets
    from http.server import BaseHTTPRequestHandler
    from urllib.parse import parse_qs, unquote

    extra_hosts = {h.strip().lower() for h in os.environ.get("IMOZURU_SERVE_HOSTS", "").split(",") if h.strip()}

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            # DNS rebinding で敵のドメインを 127.0.0.1 に向けさせない。鍵があっても、cookie を持つブラウザの入口を制限する
            host = self.headers.get("Host", "").lower()
            if not (re.fullmatch(r"[a-z0-9_.-]+(?::[0-9]+)?", host) and (
                    host in (f"127.0.0.1:{self.server.server_port}", f"localhost:{self.server.server_port}")
                    or host.partition(":")[0].endswith(".ts.net")
                    or host in extra_hosts or host.partition(":")[0] in extra_hosts)):
                return self.reply(403, "text/plain; charset=utf-8", "許可されていない Host".encode())
            path, _, query = self.path.partition("?")
            # 日本語名も一覧と照合できるよう復号する。復号した文字列からファイルを開かない
            path = unquote(path)
            # ホーム画面のアイコンは合言葉なしで返す。iPhone はアイコンを取りに来るときに cookie を送らないことがある。
            # 中身はロゴの紋だけで、調査の中身は含まない
            if path in ("/apple-touch-icon.png", "/apple-touch-icon-precomposed.png") and ICON.is_file():
                return self.reply(200, "image/png", ICON.read_bytes())
            # アプリとして入れたときのアイコンも同じ。ブラウザは入れるときに cookie を付けずに取りに来ることがある
            if path in APP_ICONS and APP_ICONS[path].is_file():
                return self.reply(200, "image/png", APP_ICONS[path].read_bytes())
            given = parse_qs(query).get("k", [""])[0]
            cookie = dict(c.strip().split("=", 1) for c in self.headers.get("Cookie", "").split(";") if "=" in c)
            # 非 ASCII の鍵も認証失敗として返し、比較の例外で接続を落とさない
            if token and not any(secrets.compare_digest(token.encode("utf-8", errors="surrogateescape"),
                                                       s.encode("utf-8", errors="surrogateescape"))
                                 for s in (given, cookie.get("imozuru", ""))):
                return self.reply(403, "text/plain; charset=utf-8", "合言葉が要る（起動したときに出た URL で開く）".encode())
            if path == "/manifest.webmanifest":
                return self.reply(200, "application/manifest+json", json.dumps(manifest(token), ensure_ascii=False).encode())
            topics = collect(root, runs)
            if path in ("/", "/index.html"):
                body = render(topics, root, served=True).encode()
                ctype = "text/html; charset=utf-8"
            else:
                slug, _, name = path.strip("/").partition("/")
                docs = {(t["slug"], n): root / t["slug"] / n for t in topics for n, _ in t["docs"]}
                src = docs.get((slug, name))
                if src is None or not topic_file(src):
                    return self.reply(404, "text/plain; charset=utf-8", "無い".encode())
                q = parse_qs(query)
                body = with_back(name, src.read_bytes(), slug, hud="embed" not in q, print_now="print" in q)
                ctype = "text/html; charset=utf-8"
            extra = {"Set-Cookie": f"imozuru={token}; Path=/; HttpOnly; SameSite=Strict"} if token and given else {}
            self.reply(200, ctype, body, extra)

        def reply(self, code, ctype, body, extra=None):
            self.send_response(code)
            for k, v in {"Content-Type": ctype, "Cache-Control": "no-store", "X-Content-Type-Options": "nosniff",
                         "Referrer-Policy": "no-referrer", **(extra or {})}.items():
                self.send_header(k, v)
            self.send_header("Content-Length", str(len(body)))
            try:
                self.end_headers()
                self.wfile.write(body)
            except (BrokenPipeError, ConnectionResetError):
                self.close_connection = True

        def log_message(self, fmt, *a):
            # 既定の記録は ?k= の合言葉ごと URL を書き出す
            print(f"{getattr(self, 'command', '-')} {getattr(self, 'path', '').split('?')[0]} → {a[1] if len(a) > 1 else ''}", file=sys.stderr)

    return Handler


def manifest(token: str) -> dict:
    """アプリとして入れるための指定。
    合言葉を持つ相手にだけ返し（窓口の合言葉の確認を通ったあと）、起動の URL に合言葉を入れる。
    iPhone のホーム画面のアプリは Safari と cookie を分けて持つので、合言葉の無い URL から起動すると開けない。
    id は合言葉を含まない / にして、合言葉を変えても同じアプリとして扱われるようにする。
    theme_color は置かない。iPhone で見た目の指定を足したとき、ホーム画面から開くと下に帯が出た"""
    bg = palette.hex_of(palette.SWATCH[palette.DASH["side-bg"]])
    return {"name": "imozuru 調査記録", "short_name": "imozuru", "id": "/", "start_url": f"/?k={token}" if token else "/",
            "scope": "/", "display": "standalone", "lang": "ja", "background_color": bg,
            "icons": [{"src": p, "sizes": f"{n}x{n}", "type": "image/png", "purpose": "any"}
                      for p, n in zip(APP_ICONS, (192, 512)) if APP_ICONS[p].is_file()]}


def serve(root: Path, runs: list[dict], port: int) -> int:
    """自分の PC の中（127.0.0.1）だけで開く。スマホへは Tailscale serve などで中継する。
    開くたびに置き場を読み直すので、調べものが増えても立て直さなくてよい"""
    import secrets
    from http.server import ThreadingHTTPServer
    token = os.environ.get("IMOZURU_SERVE_TOKEN")
    # 固定の短い鍵は総当たりできるので、生成する鍵と同様に十分な長さを求める
    if token is not None and len(token) < 16:
        print("IMOZURU_SERVE_TOKEN は16文字以上にしてください", file=sys.stderr)
        return 2
    token = token if token is not None else secrets.token_urlsafe(16)
    server = ThreadingHTTPServer(("127.0.0.1", port), make_handler(root, runs, token))
    print(f"→ http://127.0.0.1:{port}/?k={token}", flush=True)
    print("この PC の中だけで開いている。スマホへは Tailscale serve で中継する（SKILL.md）。止めるときは Ctrl+C", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0


def collect(root: Path, runs: list[dict]) -> list[dict]:
    topics = [topic_info(d, runs) for d in sorted(root.iterdir())
              if not d.is_symlink() and d.is_dir() and SLUG.fullmatch(d.name)]
    return sorted(topics, key=lambda t: (t["date"] or "0000", t["slug"]), reverse=True)


def main() -> int:
    parser = argparse.ArgumentParser(description="調査フォルダの一覧を作成します。", allow_abbrev=False)
    parser.add_argument("root", type=Path, nargs="?", default=Path("~/research"), help="調査の置き場（既定 ~/research）")
    parser.add_argument("--runs", type=Path, help="周回の記録を読める台帳")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--out", type=Path, help="出力する HTML（既定は調査フォルダの index.html）")
    mode.add_argument("--bundle", type=Path, help="ページと文書を指定したフォルダにコピー")
    mode.add_argument("--serve", type=int, nargs="?", const=8765, metavar="PORT",
                      help="この端末だけで開く（既定ポート 8765）")
    mode.add_argument("--dump", action="store_true", help="集計を表示し、ファイルを書き込まない")
    args = parser.parse_args()
    if args.serve is not None and not 1 <= args.serve <= 65535:
        parser.error("--serve のポートは 1〜65535 で指定してください")
    root = args.root.expanduser()
    if not root.is_dir():
        parser.error("調査の置き場に既存のフォルダを指定してください")
    runs_path = args.runs.expanduser() if args.runs else None
    if runs_path and not topic_file(runs_path):
        parser.error("--runs に読み取れる台帳ファイルを指定してください")
    try:
        return run(root, load_runs(runs_path), args)
    except OSError as error:
        print(f"ダッシュボードを開けません。{error.strerror}", file=sys.stderr)
        return 2


def run(root: Path, runs: list[dict], args: argparse.Namespace) -> int:
    if args.serve is not None:
        return serve(root, runs, args.serve)
    topics = collect(root, runs)
    for t in topics:
        if len(t["title"]) > TITLE_MAX:
            print(f"{t['slug']}/map.md の題は{len(t['title'])}字です。一覧での目安は{TITLE_MAX}字です。", file=sys.stderr)
    if args.dump:
        for t in topics:
            run_info = t["run"] or {}
            values = (t["slug"], t["date"], t["rounds"], t["sources"], len(t["hosts"]),
                      t["reason_class"], run_info.get("周"), run_info.get("原文"))
            print("\t".join("-" if value is None or value == "" else str(value) for value in values))
        return 0
    if args.bundle:
        try:
            return write_bundle(topics, root, args.bundle.expanduser())
        except (OSError, ValueError) as e:
            print(f"束を書き出せない: {e}", file=sys.stderr)
            return 2
    out = args.out.expanduser() if args.out else root / "index.html"
    fd, tmp = tempfile.mkstemp(dir=out.parent, prefix="." + out.name + ".", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(render(topics, root))
        os.replace(tmp, out)
    finally:
        Path(tmp).unlink(missing_ok=True)
    print(f"→ {out}（調査 {len(topics)}件）")
    return 0


LOGO = Path(__file__).resolve().parent.parent / "assets" / "logo.svg"
SHOWN_HOSTS = 12

LOGO_LIGHT = LOGO.with_name("logo-light.svg")
# ホーム画面に追加したときのアイコン（ロゴの紋を胡桃材の地に置いた 180px 角）。make_textures.py が作る
ICON = LOGO.with_name("apple-touch-icon.png")

# 色はすべて palette.py に置く。ここでは役割の名前（CSS の変数）だけを使う
# IMOZURU_DASH_THEME は見た目を見比べるための開発用の切り替え。知らない値なら既定の 1 に戻す（起動の時点で落とさない）
THEME = THEMES.get(os.environ.get("IMOZURU_DASH_THEME", "1"), THEMES["1"])

# 引っぱって更新の札。弧（pathLength=1 で描いた量を CSS の dashoffset で決める）と、描き上がったときに付く矢じり。
# 矢じりは弧の終わり (4.4,9.5) を先端に、時計回りの接線の逆向きへ ±40° で開く（make の計算: 中心 (12,12)・長さ 3.4）
PTR_ICON = ('<div class="ptr" aria-hidden="true"><svg viewBox="0 0 24 24" width="22" height="22" fill="none" stroke="currentColor" '
            'stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path class="arc" pathLength="1" d="M12 4a8 8 0 1 1-7.6 5.5"/>'
            '<path class="head" d="M1.5 11.3L4.4 9.5L5.7 12.7"/></svg></div>')
HELP_ICON = ('<svg viewBox="0 0 24 24" width="20" height="20" aria-hidden="true" fill="none" stroke="currentColor" '
             'stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M9.2 9a2.9 2.9 0 0 1 5.6 1c0 2-2.8 2.6-2.8 4.3"/>'
             '<circle cx="12" cy="18" r=".6" fill="currentColor"/></svg>')


def line_icon(paths: str, size: int = 20) -> str:
    """ヘルプのボタンと同じ太さの線で描くアイコン"""
    return (f'<svg viewBox="0 0 24 24" width="{size}" height="{size}" aria-hidden="true" fill="none" stroke="currentColor" '
            f'stroke-width="2" stroke-linecap="round" stroke-linejoin="round">{paths}</svg>')


# アプリとして入れる（下向きの矢印が受け皿に入る）・感想と要望を送る（吹き出し）・PDF で保存（紙に下向きの矢印）
INSTALL_ICON = line_icon('<path d="M12 4v10"/><path d="M8 10.5l4 4 4-4"/><path d="M5 15.5V18a2 2 0 0 0 2 2h10a2 2 0 0 0 2-2v-2.5"/>')
FEEDBACK_ICON = line_icon('<path d="M5 5h14a1 1 0 0 1 1 1v9a1 1 0 0 1-1 1h-7l-4 3.2V16H5a1 1 0 0 1-1-1V6a1 1 0 0 1 1-1z"/>'
                          '<path d="M8 9.5h8M8 12.5h5"/>')
PRINT_ICON = line_icon('<path d="M7 3h7l4 4v14H7z"/><path d="M14 3v4h4"/><path d="M12.5 10.5v6"/><path d="M10 14l2.5 2.5L15 14"/>')
CLOSE_ICON = line_icon('<path d="M7 7l10 10M17 7L7 17"/>', 18)

# アプリとして入れたときのアイコン（Chrome・Edge は 192px と 512px を求める）。ホーム画面のアイコンと同じ絵で、make_textures.py が作る
APP_ICONS = {f"/icon-{n}.png": LOGO.with_name(f"icon-{n}.png") for n in (192, 512)}


def imozuru_version() -> str:
    """変更履歴の一番上の版の番号（2.0.0 など）。フィードバックに添えて、どの版の話かを分かるようにする。
    スキルだけを写して入れた環境には変更履歴が無いので「不明」"""
    try:
        text = (LOGO.parents[3] / "CHANGELOG.md").read_text(encoding="utf-8")
    except OSError:
        return "不明"
    m = re.search(r"^## \[(\d+\.\d+\.\d+)\]", text, re.M)
    return m.group(1) if m else "不明"


FEEDBACK_FORM = ""
FEEDBACK_KINDS = ("不具合", "要望", "感想")


def feedback_form() -> dict | None:
    """事前入力のリンクから、送り先（formResponse）と各項目の番号を取り出す。読めなければ None（ボタンを出さない）"""
    from urllib.parse import parse_qsl, urlsplit
    link = os.environ.get("IMOZURU_FEEDBACK_FORM", FEEDBACK_FORM).strip()
    if not link or link == "off":
        return None
    u = urlsplit(link)
    m = re.fullmatch(r"/forms/d/e/([A-Za-z0-9_-]+)/viewform", u.path)
    if u.scheme != "https" or u.hostname != "docs.google.com" or not m:
        return None
    fields = {"BODY": "body", "VERSION": "version", "ENV": "env", "5": "rating"}
    out = {"action": f"https://docs.google.com/forms/d/e/{m.group(1)}/formResponse"}
    for k, v in parse_qsl(u.query):
        if re.fullmatch(r"entry\.\d+", k):
            out[fields.get(v, "kind" if v in FEEDBACK_KINDS else "")] = k
    out.pop("", None)
    return out if {"kind", "body"} <= out.keys() else None


def cork_svg() -> str:
    """Safariの背景合成に依存しないよう、粒と陰影だけを半透明のタイルにする。"""

    gray ="1 0 0 0 0  1 0 0 0 0  1 0 0 0 0  0 0 0 0 1"

    def steps(values):
        return "".join(f"<feFunc{c} type='discrete' tableValues='{values}'/>" for c in "RGB")
    svg = ("<svg xmlns='http://www.w3.org/2000/svg' width='240' height='240'>"
           "<filter id='c' x='0' y='0' width='100%' height='100%' color-interpolation-filters='sRGB'>"
           "<feTurbulence type='fractalNoise' baseFrequency='.16' numOctaves='2' seed='3' stitchTiles='stitch'/>"
           f"<feColorMatrix type='matrix' values='{gray}'/>"
           f"<feComponentTransfer result='g'>{steps('.62 .8 .95 1 .88 .72')}</feComponentTransfer>"
           "<feTurbulence type='fractalNoise' baseFrequency='.75' numOctaves='1' seed='11' stitchTiles='stitch'/>"
           f"<feColorMatrix type='matrix' values='{gray}'/>"
           f"<feComponentTransfer result='p'>{steps('1 1 1 1 1 1 1 1 .5')}</feComponentTransfer>"
           "<feBlend in='g' in2='p' mode='multiply' result='m'/>"
           "<feDiffuseLighting in='g' lighting-color='white' surfaceScale='1.4' result='l'><feDistantLight azimuth='235' elevation='65'/></feDiffuseLighting>"
           "<feBlend in='m' in2='l' mode='multiply' result='t'/>"
           # 明るさを透けに直す: 黒の上の不透明度＝1−明るさ。黒を透けで重ねるのは掛け合わせと同じ見た目になる
           "<feColorMatrix in='t' type='matrix' values='0 0 0 0 0  0 0 0 0 0  0 0 0 0 0  -1 0 0 0 1'/>"
           "</filter><rect width='100%' height='100%' filter='url(#c)'/></svg>")
    return svg


def paper_svg() -> str:
    """象牙の台紙の繊維。横に長いノイズで紙の筋を出し、焦げ茶をごく薄く透かす"""
    return ("<svg xmlns='http://www.w3.org/2000/svg' width='180' height='180'><filter id='f'>"
            "<feTurbulence type='fractalNoise' baseFrequency='.012 .55' numOctaves='3' seed='9'/>"
            "<feColorMatrix values='0 0 0 0 .35 0 0 0 0 .27 0 0 0 0 .18 0 0 0 .08 0'/></filter>"
            "<rect width='100%' height='100%' filter='url(#f)'/></svg>")


# 質感の絵は make_textures.py が SVG から一度だけ描いた PNG（2倍の解像度）を埋め込む。
# SVG のフィルタのままだと、スマホで一覧を開くたびに本体が動き出す所でブラウザが絵を計算し直し、
# 一瞬だけ質感の無い面が見えてチラついた。PNG が無いときだけ SVG をそのまま使う
TEXTURES = {"cork": (LOGO.with_name("cork.png"), cork_svg, 240), "paper": (LOGO.with_name("paper.png"), paper_svg, 180)}


def texture_url(name: str) -> str:
    png, svg, _ = TEXTURES[name]
    if png.is_file():
        return 'url("data:image/png;base64,' + base64.b64encode(png.read_bytes()).decode() + '")'
    from urllib.parse import quote
    return "url(\"data:image/svg+xml," + quote(svg(), safe="/:=' ") + "\")"


CORK_CSS = f"""
html{{background:var(--cork)}}
body,main{{background-color:var(--cork);background-image:{texture_url("cork")};background-size:240px 240px;background-repeat:repeat}}
.topic,.home .card{{--ink:var(--ivory-ink);--sub:var(--ivory-sub);--line:var(--ivory-line);
--r1:var(--p-r1);--r2:var(--p-r2);--r3:var(--p-r3);--r4:var(--p-r4);--bar:var(--p-bar);--src:var(--p-src)}}
.home .card{{margin:0 0 28px;padding:24px 28px 18px}}
.home .card>h2{{margin-top:0}}
.home .card summary{{color:var(--ivory-sub)}}
.home .tally{{margin:0 0 28px;padding:18px 28px 20px}}
.tally .plate-name{{margin:0 0 16px;padding-bottom:10px;border-bottom:1px solid var(--line);font-family:var(--head);
font-size:13px;font-weight:500;letter-spacing:.24em;color:var(--sub)}}
.plate-name span{{font-family:"EB Garamond",serif;font-size:15px;letter-spacing:.08em;margin-right:.3em}}
.tally dl{{display:grid;grid-template-columns:1fr 1fr;margin:0}}
.tally dl>div+div{{border-left:1px solid var(--line);padding-left:28px}}
.tally dt{{font-family:var(--head);font-size:15px;letter-spacing:.12em;color:var(--sub)}}
.tally dd{{margin:4px 0 0;font-family:var(--head);font-size:16px;color:var(--sub)}}
.tally b{{font-family:"EB Garamond",serif;font-weight:500;font-size:clamp(44px,5vw,64px);line-height:1;color:var(--ink);
font-variant-numeric:lining-nums tabular-nums;margin-right:6px}}
@media (max-width:760px){{.home .tally{{padding:14px 16px 14px}}.tally dl>div+div{{padding-left:16px}}.tally .plate-name{{margin-bottom:12px}}}}
aside{{overscroll-behavior:contain;scrollbar-width:thin;scrollbar-color:{palette.mix("sub", 30)} transparent}}
aside:hover{{scrollbar-color:{palette.mix("sub", 60)} transparent}}
aside::-webkit-scrollbar{{width:8px}}
aside::-webkit-scrollbar-track{{background:transparent}}
aside::-webkit-scrollbar-thumb{{background:{palette.mix("sub", 30)};border-radius:4px;border:2px solid transparent;background-clip:padding-box}}
aside:hover::-webkit-scrollbar-thumb{{background-color:{palette.mix("sub", 60)}}}
.tools{{position:fixed;z-index:6;top:max(14px,env(safe-area-inset-top,0px));right:max(16px,env(safe-area-inset-right,0px));
display:flex;gap:10px;transition:opacity .2s}}
.tbtn{{position:relative;flex:none;width:40px;height:40px;padding:0;border:0;border-radius:50%;display:grid;place-items:center;text-decoration:none;cursor:pointer;
background:var(--ivory);color:var(--ivory-ink);box-shadow:0 0 0 1px var(--ivory-line),0 6px 14px -6px {palette.mix("umbra", 70)};
transition:transform .15s}}
.tbtn[hidden]{{display:none}}
.tbtn:hover{{color:var(--brass-dark)}}
.tbtn:active{{transform:scale(.94)}}
.tbtn:focus-visible{{outline:2px solid var(--ivory);outline-offset:3px}}
body.open .tools{{opacity:0;pointer-events:none}}
@media (max-width:760px){{.home .card{{padding:18px 14px 14px}}
 main{{background-attachment:local}}
 .tools{{top:max(10px,env(safe-area-inset-top,0px));transform:translateX(var(--x,0px));transition:transform .25s cubic-bezier(.2,.8,.2,1)}}
 body.open .tools{{opacity:1}}
 body.dragging .tools{{transition:none}}}}
@media (min-width:761px){{
 .grip::after{{content:"";position:absolute;top:50%;left:3px;width:10px;height:46px;margin-top:-23px;border-radius:3px;
  background:radial-gradient(circle at 50% 9px,var(--brass-dark) 1.5px,transparent 2.2px),
   radial-gradient(circle at 50% 37px,var(--brass-dark) 1.5px,transparent 2.2px),var(--brass);
  box-shadow:inset 0 0 0 1px var(--brass-dark),0 2px 4px {palette.mix("umbra", 60)}}}
 .grip:hover::after,body.dragging .grip::after{{filter:brightness(1.08)}}
}}
@media (min-width:761px){{
 body{{font-size:17px}}
 aside .q{{font-size:15.5px}}
 aside .m,aside .m .chip{{font-size:13px}}
 .chip,.st{{font-size:12.5px;padding:.05em .6em}}
 thead th{{font-size:13.5px}}
 td.lbl,td.n,.topic td{{font-size:15.5px}}
 .hosts span{{font-size:13.5px}}
 dl.facts dt,.topic .note,summary{{font-size:14.5px}}
 .docs a{{font-size:15px}}
 .topic .card>h3{{font-size:18px}}
}}
"""

CSS = """
:root{@@DASH_VARS@@
--serif:"Noto Serif JP","Hiragino Mincho ProN","Yu Mincho",serif;--latin:"EB Garamond",Georgia,serif;color-scheme:dark}
*{box-sizing:border-box}
html,body{overflow-x:clip}
body{margin:0;background:var(--paper);color:var(--ink);font-family:var(--serif);font-size:16px;line-height:1.7}
a{color:var(--ink)}
header{display:flex;align-items:center;gap:16px;flex-wrap:wrap;padding:16px max(16px,env(safe-area-inset-right,0px)) 12px max(16px,env(safe-area-inset-left,0px));border-bottom:1px solid var(--line);background:var(--paper2)}
header .ttl{font-family:var(--head);font-weight:500;letter-spacing:.04em;font-size:1.15rem}
header .help{flex:none;width:30px;height:30px;border:1px solid var(--line);border-radius:50%;display:grid;place-items:center;color:var(--sub);text-decoration:none;font-size:.85rem}
header .help:hover,header .help:focus-visible{color:var(--ink);border-color:var(--sub)}
header .menu{display:none;position:relative;width:40px;height:40px;flex:none;border:1px solid var(--line);background:var(--card);border-radius:8px;padding:0;cursor:pointer}
header .menu span,header .menu span::before{position:absolute;left:11px;width:18px;height:2px;border-radius:1px;background:var(--ink)}
header .menu span{top:15px;transition:transform .2s ease-out}
header .menu span::before{content:"";left:0;top:8px;transition:transform .2s ease-out}
body.open header .menu span{transform:translateY(4px) rotate(45deg)}
body.open header .menu span::before{transform:translateY(-8px) rotate(-90deg)}
header .menu:focus-visible{outline:2px solid var(--src);outline-offset:2px}
.layout{display:grid;grid-template-columns:var(--side,18rem) minmax(0,1fr);min-height:calc(100vh - 72px)}
.layout>*{min-width:0}
.side{position:sticky;top:0;align-self:start;height:100vh;background:var(--paper2);border-right:1px solid var(--line)}
body.collapsed .layout{grid-template-columns:0 minmax(0,1fr)}
body.collapsed aside{visibility:hidden}
aside{height:100%;overflow-y:auto;overflow-x:hidden;padding:12px 10px}
aside h2{font-family:var(--head);font-size:.8rem;color:var(--sub);font-weight:500;letter-spacing:.08em;margin:4px 6px 8px}
aside ol{list-style:none;margin:0;padding:0;display:grid;grid-template-columns:minmax(0,1fr);gap:6px}
aside li{min-width:0}
aside a{display:block;padding:8px 10px;text-decoration:none;background:var(--paper);border:1px solid var(--line);border-left:3px solid var(--line);border-radius:6px}
aside a:hover,aside a:focus-visible{background:var(--card);border-color:var(--sub)}
aside .q{display:block;overflow-wrap:anywhere;font-size:.9rem;line-height:1.5}
aside .m{display:flex;gap:6px;align-items:center;font-size:.72rem;color:var(--sub);margin-top:2px;min-width:0}
.grip{position:absolute;top:50%;right:-15px;transform:translateY(-50%);width:14px;height:72px;padding:0;border:1px solid var(--line);border-left:none;border-radius:0 8px 8px 0;background:var(--paper2);cursor:ew-resize;touch-action:none;z-index:5}
.grip::before{content:"";position:absolute;left:5px;top:22px;bottom:22px;width:2px;border-left:1px solid var(--sub);border-right:1px solid var(--sub)}
.grip:focus-visible{outline:2px solid var(--src);outline-offset:2px}
body.dragging,body.dragging *{cursor:ew-resize!important;user-select:none}
.shade{display:none}
.card{background:var(--card);border:1px solid var(--line);border-radius:10px;padding:4px 16px 14px;margin:16px 0}
.card>h3{margin-top:10px}
.chip{display:inline-block;font-size:.7rem;border:1px solid var(--sub);border-radius:99px;padding:0 .5em;white-space:nowrap;color:var(--sub)}
.chip.none{border-style:dashed}
main{padding:24px max(16px,env(safe-area-inset-right,0px)) 64px 24px;max-width:60rem}
main h2{font-family:var(--head);font-weight:500;letter-spacing:.04em;font-size:1.4rem;margin:0 0 8px;text-wrap:balance}
main h3{font-family:var(--head);font-weight:500;font-size:1.05rem;letter-spacing:.04em;margin:32px 0 4px;border-bottom:1px solid var(--line);padding-bottom:4px}
.note{color:var(--sub);font-size:.85rem;margin:4px 0}
.tablewrap{overflow-x:auto}
table{border-collapse:collapse;width:100%;font-size:.88rem;font-variant-numeric:tabular-nums}
th,td{padding:5px 8px;text-align:left;vertical-align:middle}
thead th{font-weight:400;color:var(--sub);border-bottom:1px solid var(--line);font-size:.78rem}
td.n,th.n{text-align:right;width:3.5em;white-space:nowrap}
td.bar{width:45%;min-width:5rem}
td.bar span{display:block;height:10px;background:var(--bar);border-radius:0 4px 4px 0}
td.bar.src span{background:var(--src)}
td.lbl{overflow-wrap:anywhere}
.topic{display:none}
.topic{scroll-margin-top:100vh;overflow-wrap:anywhere}
.topic:target{display:block}
main:has(.topic:target) .home{display:none}
/* スクリプトが動くとき（body.js）は、出す札を # ではなく印（.on）で決める。iPhone の録画で、札を切り替えるときに
   一瞬ホームが映った。# の書き換えの途中で、どの札も :target でないコマが描かれたと見ている。
   印は # の書き換えと同じ処理の中で付け替えるので、札の無いコマが描かれない。スクリプトが動かないときは # のまま */
body.js .topic:target{display:none}
body.js .topic.on{display:block}
body.js main:has(.topic:target) .home{display:block}
body.js main:has(.topic.on) .home{display:none}
.docview{display:none}
body.js .docview.on{display:block}
body.js main:has(.docview.on) .home{display:none}
.docview iframe{display:block;width:100%;border:0;background:transparent}
.dochud,.docprint{display:none!important}
.docprint{border:0;padding:0;cursor:pointer}
body.doc .imz-hud{z-index:7;display:grid!important;top:max(8px,env(safe-area-inset-top,0px));bottom:auto;
 width:44px;height:44px;transform:translateX(var(--x,0px));transition:opacity .2s}
body.doc .dochud{left:var(--doc-left)}
body.doc .docprint{left:calc(var(--doc-left) + 52px)}
body.doc{--doc-left:calc(max(16px,env(safe-area-inset-left,0px)) + 50px)}
body.doc .tools :is(.inst,.fb),body.doc.open .imz-hud,body.doc.dragging .imz-hud{visibility:hidden;pointer-events:none}
@media (min-width:761px){
 body.doc{--doc-left:calc(var(--side,18rem) + 18px)}
 body.doc.collapsed{--doc-left:18px}
 body.doc main{padding:62px 0 0;height:100vh;overflow:hidden}
 body.doc .view{max-width:none}
 .docview iframe{height:calc(100vh - 62px)}
}

@media (max-width:760px){body.doc main{padding:0;overflow:hidden}body.doc .view{height:100%}
 .docview iframe{position:absolute;left:0;right:0;top:calc(max(10px,env(safe-area-inset-top,0px)) + 51px);
  height:calc(100% - max(10px,env(safe-area-inset-top,0px)) - 51px)}}
dl.facts{display:grid;grid-template-columns:minmax(0,9rem) minmax(0,1fr);gap:0;margin:8px 0}
dl.facts dt,dl.facts dd{padding:9px 0;border-bottom:1px solid var(--line)}
dl.facts dt:last-of-type,dl.facts dd:last-of-type{border-bottom:0}
dl.facts dt{color:var(--sub);font-size:.85rem;padding-right:16px}
dl.facts dd{margin:0;overflow-wrap:anywhere}
ul.claims{list-style:none;padding:0;margin:8px 0}
ul.claims li{display:flex;gap:8px;align-items:baseline;margin:6px 0}
.st{flex:none;max-width:42%;overflow-wrap:anywhere;font-size:.7rem;border:1px solid var(--ink);border-radius:99px;padding:0 .5em}
.st.part{border-style:dotted}
.st.no{border-style:dashed;color:var(--sub);border-color:var(--sub)}
.docs{display:flex;gap:8px;flex-wrap:wrap;margin:8px 0}
.docs a{display:inline-flex;align-items:center;min-height:44px;border:1px solid var(--ink);border-radius:6px;padding:4px 12px;text-decoration:none;font-size:.9rem;background:var(--card)}
.docs a:hover,.docs a:focus-visible{background:var(--paper2)}
.hosts{display:flex;flex-wrap:wrap;gap:6px;margin:8px 0}
.hosts span{font-size:.78rem;border:1px solid var(--line);border-radius:4px;padding:0 6px;overflow-wrap:anywhere}
.hosts b{color:var(--src);font-weight:600;margin-left:4px}
details{margin:8px 0;font-size:.85rem}
summary{cursor:pointer;color:var(--sub)}
footer{color:var(--sub);font-size:.78rem;margin-top:48px;border-top:1px solid var(--line);padding-top:12px}
@media (max-width:760px){
 .layout{grid-template-columns:minmax(0,1fr)}
 .side{position:fixed;left:0;top:env(safe-area-inset-top,0px);bottom:0;height:auto;align-self:stretch;width:84vw;z-index:0;border-right:none}
 header,main{position:relative;z-index:1;transform:translateX(var(--x,0px));transition:transform .25s cubic-bezier(.2,.8,.2,1),border-radius .25s cubic-bezier(.2,.8,.2,1)}
 header{position:fixed;top:0;left:0;right:0;z-index:5;flex-wrap:nowrap;
  padding:max(10px,env(safe-area-inset-top,0px)) 68px 10px max(16px,env(safe-area-inset-left,0px))}
 /* 文書はスクロールさせず、本体を画面いっぱいの箱にして中でスクロールさせる。
    前は文書のスクロールのまま、開くたびに body を固定し直し、ページの高さの本体を画面の座標で切り抜いていた。
    iPhone の Safari で、閉じた直後の約0.3秒、本体と一覧の上半分が描かれず黒く見えた。
    箱にすると、開閉でスクロール位置に触れず、角丸も箱の border-radius で切れる。代わりに Safari のツールバーはスクロールで縮まない。
    開いている間のスクロールは、本体を覆う暗い面（touch-action:none）が受け止める */
 /* 文書がずれる余地を残さない。iPhone の Safari は body の overflow:hidden では指のスクロールを止めず、
    外枠（.layout）の min-height（100vh はツールバーを畳んだ大きいほうの高さ）が見えている範囲より長いぶん、ページ全体が上へずれて
    ロゴが切れ、下にコルクの帯が出た。body は開閉にかかわらず常に画面へ固定し、バウンドも止める */
 html,body{height:100%;overflow:hidden;overscroll-behavior:none}
 body{position:fixed;inset:0}
 .layout{min-height:0}
 main{position:fixed;inset:0;overflow-y:auto;overscroll-behavior:none}
 .view{transform:translateY(var(--pull,0px));transition:transform .3s cubic-bezier(.2,.8,.2,1)}
 body.pulling .view{transition:none}
 .ptr{display:grid;place-items:center;position:fixed;z-index:2;left:50%;top:calc(max(10px,env(safe-area-inset-top,0px)) + 62px);
  width:40px;height:40px;margin-left:-20px;border-radius:50%;background:var(--ivory);color:var(--ivory-ink);
  box-shadow:0 0 0 1px var(--ivory-line),0 6px 14px -6px color-mix(in oklch,var(--umbra) 70%,transparent);pointer-events:none;
  opacity:var(--pp,0);transform:translateX(var(--x,0px)) translateY(calc(var(--pull,0px) - 52px)) scale(calc(.6 + var(--pp,0) * .4));
  transition:opacity .3s,transform .3s cubic-bezier(.2,.8,.2,1)}
 body.pulling .ptr{transition:none}
 .ptr svg{transform:rotate(calc(var(--pp,0) * 270deg))}
 .ptr .arc{stroke-dasharray:1;stroke-dashoffset:calc(1 - var(--pp,0))}
 .ptr .head{opacity:0;transition:opacity .12s}
 body.ready .ptr .head{opacity:1}
 body.ready .ptr{color:var(--brass-dark)}
 body.refreshing .ptr svg{animation:ptr-spin .8s linear infinite}
 @keyframes ptr-spin{to{rotate:360deg}}
 body.open main,body.dragging main{border-radius:34px 0 0 34px;transition-property:transform}
 body.open header,body.dragging header{border-top-left-radius:34px;transition-property:transform}
 /* 縦にスクロールする要素には、その要素自身に pan-y を宣言する。ブラウザは触れた所から最寄りの
    スクロールする祖先までしか touch-action を見ず、無いと横の操作をブラウザが取って中断する */
 html,body,header,main,aside,.tablewrap,pre{touch-action:pan-y}
 /* 表の箱は、はみ出していなくても横にスクロールする箱として扱われ、横の操作をブラウザが取った（20px で中断）。
    本当にはみ出す表だけスクリプトが横スクロールを戻し、そこから始めた操作は表に譲る */
 body.dragging header,body.dragging main,body.dragging .shade{transition:none}
 body.open{--x:84vw;--p:1;overflow:hidden}
 body.collapsed .layout,.layout{grid-template-columns:minmax(0,1fr)}
 body.collapsed aside{visibility:inherit}
 .side{visibility:hidden;transition:visibility 0s .3s}
 body.open .side,body.dragging .side{visibility:visible;transition-delay:0s}
 .side-in{opacity:var(--p,0);filter:blur(calc((1 - var(--p,0)) * 6px));transform:scale(calc(.94 + var(--p,0) * .06));transform-origin:30% 45%;
  transition:opacity .22s cubic-bezier(.4,0,1,1),filter .22s cubic-bezier(.4,0,1,1),transform .22s cubic-bezier(.4,0,1,1)}
 body.open .side-in{transition-duration:.34s;transition-timing-function:cubic-bezier(.2,.8,.2,1)}
 body.dragging .side-in{transition:none}
 @media (prefers-reduced-motion:reduce){.side-in{filter:none;transform:none;transition:none}}
 .grip{display:none}
 .shade{display:block;position:fixed;inset:0;z-index:2;touch-action:none;background:rgba(72,36,4,.25);transform:translateX(var(--x,0px));transition:transform .25s cubic-bezier(.2,.8,.2,1),opacity .25s cubic-bezier(.2,.8,.2,1);opacity:var(--p,0);pointer-events:none;border:0;padding:0}
 body.open .shade,body.dragging .shade{pointer-events:auto}
 header .menu{display:inline-block}
 @media (prefers-reduced-motion:reduce){header .menu span,header .menu span::before{transition:none}}
 header{gap:10px 12px;padding-bottom:10px}
 td.bar{width:35%}
 main{padding:calc(66px + max(10px,env(safe-area-inset-top,0px))) max(16px,env(safe-area-inset-right,0px)) calc(48px + env(safe-area-inset-bottom,0px)) max(16px,env(safe-area-inset-left,0px))}
 dl.facts{grid-template-columns:minmax(0,7.8rem) minmax(0,1fr)}  /* 「ユーザーの反応」が1行に収まる幅 */
 dl.facts dt{padding-right:10px}
 main h2{font-size:1.15rem}
}
@media (prefers-reduced-motion:reduce){header,main,.shade,.view,.ptr{transition:none!important}body.refreshing .ptr svg{animation:none}}
.brand{position:absolute;top:0;left:0;right:0;height:var(--brand-h);z-index:2;pointer-events:none;display:flex;flex-direction:column;align-items:flex-start;padding:18px 18px 0}
.find{position:relative;display:flex;align-items:center;align-self:stretch;margin-top:12px;pointer-events:auto}
.find .lens{position:absolute;left:11px;color:var(--sub);pointer-events:none}
.find input{width:100%;height:38px;margin:0;padding:0 34px;border:1px solid var(--line);border-radius:8px;
background:color-mix(in oklch,var(--glass) 6%,transparent);color:var(--ink);font:inherit;font-size:14.5px;-webkit-appearance:none;appearance:none}
.find input::placeholder{color:var(--sub);opacity:.85}
.find input:focus{outline:none;border-color:var(--sub);background:color-mix(in oklch,var(--glass) 10%,transparent)}
.find input::-webkit-search-cancel-button{-webkit-appearance:none;display:none}
.find .clear{position:absolute;right:4px;width:30px;height:30px;padding:0;border:0;border-radius:6px;background:none;color:var(--sub);cursor:pointer;display:none;place-items:center}
.find.has .clear{display:grid}
.find .clear:hover,.find .clear:focus-visible{color:var(--ink)}
@media (max-width:760px){.find input{font-size:16px}}
aside .hit{display:block;white-space:nowrap;overflow:hidden;text-overflow:ellipsis;font-size:.74rem;line-height:1.5;color:var(--sub);margin-top:2px}
aside .hit b{font-weight:600;color:var(--ink);margin-right:.6em}
aside li.off{display:none}
.find-none{margin:12px 10px 0 16px;color:var(--ink);font-size:.88rem}
.find-none[hidden]{display:none}
.find-none p{margin:0 0 4px}
.find-none button{min-height:44px;margin-top:10px;padding:6px 12px;border:1px solid var(--line);border-radius:8px;background:var(--card2);color:var(--ink);font:inherit;font-size:.82rem;cursor:pointer}
.find-none button:focus-visible{outline:2px solid var(--src);outline-offset:2px}
aside mark{background:color-mix(in oklch,var(--bar) 30%,transparent);color:inherit;border-radius:2px;box-shadow:inset 0 -2px 0 color-mix(in oklch,var(--bar) 85%,transparent)}
.sr{position:absolute;width:1px;height:1px;overflow:hidden;clip-path:inset(50%);white-space:nowrap}
.pager{display:flex;align-items:center;gap:6px;color:var(--sub);font-family:var(--latin);font-variant-numeric:lining-nums tabular-nums}
.pager button{width:36px;height:36px;display:grid;place-items:center;padding:0;border:1px solid var(--line);border-radius:8px;background:var(--card2);color:var(--ink);cursor:pointer}
.pager button:disabled{opacity:.35;cursor:default}
.pager button:focus-visible,.pager input:focus-visible{outline:2px solid var(--src);outline-offset:2px}
.pager input{width:2.4em;height:34px;margin:0;padding:0;text-align:center;border:1px solid transparent;border-radius:6px;background:none;color:var(--ink);font:inherit;font-size:18px}
.pager input:focus{outline:none;border-color:var(--sub);background:color-mix(in oklch,var(--glass) 8%,transparent)}
.pager .t{font-size:16px}
.pager.sp{display:none}
.pager.pc{position:absolute;left:0;right:0;bottom:0;height:64px;justify-content:center;z-index:2;padding-top:8px}
aside{padding-bottom:66px}
body.collapsed .pager.pc{visibility:hidden}
body.pg-one .pager{display:none}
@media (max-width:760px){
 .pager.pc{display:none}
 aside{padding-bottom:calc(12px + env(safe-area-inset-bottom,0px))}
 .pager.sp{display:flex;flex-direction:column;gap:2px;position:absolute;left:max(16px,env(safe-area-inset-left,0px));top:calc(100% + 12px);width:40px;
  padding:0 0 2px;border:1px solid var(--line);border-radius:10px;background:var(--paper2);
  box-shadow:0 8px 18px -8px color-mix(in oklch,var(--umbra) 80%,transparent);opacity:0;pointer-events:none;transition:opacity .2s}
 .pager.sp button{border:0;background:none}
 body.open .pager.sp{opacity:1;pointer-events:auto}
 body.open.pg-one .pager.sp{display:none}
 .pager.sp button{width:40px;height:40px}
 .pager.sp input{width:40px}
 .pager.sp .rule{width:16px;height:1px;background:var(--sub)}
}
@media (prefers-reduced-motion:reduce){.pager.sp{transition:none}}
.brand .home-link>svg{height:58px;width:auto;max-width:100%;pointer-events:auto}
.brand .home-link{pointer-events:auto;display:inline-flex;border-radius:6px}
.brand .home-link:focus-visible{outline:2px solid var(--src);outline-offset:4px}
.brand .ttl{font-family:var(--head);font-size:1.5rem;letter-spacing:.06em;display:block}
aside{padding-top:calc(var(--brand-h) - 22px)}
body.collapsed .brand{visibility:hidden}
@media (max-width:760px){body.collapsed .brand{visibility:inherit}}
@media (max-width:760px){.side{box-shadow:48px 0 0 var(--side-bg)}}
@media (max-width:760px){.side{top:0;padding-top:env(safe-area-inset-top,0px)}}
.side-in{position:relative;height:100%}
@media (max-width:760px){
 :root:has(body.app),body.app{background:var(--paper2)}
 body.app .side{border-top-left-radius:47px;overflow:hidden}
 body.app .side::before{content:"";position:absolute;inset:0;z-index:3;border-radius:inherit;pointer-events:none;
  box-shadow:inset 6px 6px 3px color-mix(in oklch,var(--umbra) 85%,transparent)}
}
.side{background:var(--side-bg)}
:root{--brand-h:172px;}
details.more>.more-body{overflow:hidden}
summary{list-style:none;cursor:pointer}summary::-webkit-details-marker{display:none}
summary::before{content:"";display:inline-block;width:0;height:0;margin-right:.5em;vertical-align:.08em;border-style:solid;
border-width:.32em 0 .32em .5em;border-color:transparent transparent transparent currentColor;transition:transform .25s cubic-bezier(.2,.8,.2,1)}
details[open]:not(.closing)>summary::before{transform:rotate(90deg)}
@media (prefers-reduced-motion:reduce){summary::before{transition:none}}
header{background:var(--paper2);border-bottom:1px solid var(--line)}
main h2,main h3,aside h2{font-family:var(--head);font-weight:700}
summary,.note{color:var(--sub)}
a{color:var(--ink)}

aside ol{gap:0}
aside a{background:none;border:0;border-radius:0;box-shadow:none;padding:9px 10px 9px 16px;position:relative}
aside a::after{content:"";position:absolute;left:0;right:0;bottom:0;height:1px;background:linear-gradient(90deg,var(--line) 40%,transparent)}
aside a::before{content:"";position:absolute;left:2px;top:9px;bottom:9px;width:5px;border-radius:3px;background:var(--c,transparent);box-shadow:0 0 8px -1px var(--c,transparent)}
aside a.none::before{background:none;border:1px dashed var(--line);width:3px}
aside a:hover,aside a:focus-visible{background:color-mix(in oklch,var(--glass) 5%,transparent)}
aside .m .chip{border:0;background:none;padding:0;color:var(--sub)}
aside .m .chip::before{display:none}

.home .card{background:none;border:0;box-shadow:none;padding:0;margin:36px 0 44px}
.home .card>h2{font-size:1.25rem;margin:0 0 6px;border-bottom:1px solid var(--line);padding-bottom:6px}
td.bar span{height:14px;border-radius:0 3px 3px 0;background:var(--bar)}
td.bar.src span{background:var(--src)}
td.bar.rc1 span,td.bar.rc2 span,td.bar.rc3 span,td.bar.rc4 span{background:var(--c)}
thead th{border-bottom-color:var(--line)}

.chip,.st{border:1px solid var(--line);color:var(--ink);background:color-mix(in oklch,var(--paper2) 45%,transparent)}
.chip::before,.st::before{content:"";display:inline-block;width:.6em;height:.6em;border-radius:50%;margin-right:.35em;vertical-align:.02em;background:var(--c,var(--sub))}
.chip.none,.st.no{border-style:dashed;color:var(--sub)}
.rc1{--c:var(--r1)}.rc2{--c:var(--r2)}.rc3{--c:var(--r3)}.rc4{--c:var(--r4)}
.st{--c:var(--r1)}.st.part{--c:var(--r3);border-style:solid}.st.no{--c:transparent}

.topic,.home .card{position:relative;background-color:var(--ivory);color:var(--ivory-ink);border-radius:3px;padding:30px 30px 24px;margin-top:8px;
background-image:@@PAPER@@;
box-shadow:0 1px 0 color-mix(in oklch,var(--glass) 50%,transparent) inset,0 0 0 1px color-mix(in oklch,var(--umbra) 16%,transparent),0 1px 2px color-mix(in oklch,var(--umbra) 45%,transparent)}
.home .card{--c:var(--brass)}
.recent-head{display:flex;flex-wrap:wrap;align-items:center;justify-content:space-between;gap:0 1rem;margin-top:1.1rem;padding-top:.5rem;border-top:1px solid var(--line)}
.plate-name+.recent-head{border-top:0;padding-top:0;margin-top:0}
.recent-head h2{font:600 1rem/1.6 var(--head);margin:0;padding:0;border:0}
.recent-head button,.home-back{font:inherit;font-size:.9rem;color:inherit;background:none;border:0;cursor:pointer;padding:0;min-height:44px;text-decoration:underline;text-underline-offset:.25em}
.home-back{display:inline-flex;align-items:center;margin-bottom:.6rem}
.recent{padding:0;list-style:none;margin:0}
.recent li{margin:0}
.recent li+li{border-top:1px solid var(--line)}
.recent a{display:grid;grid-template-columns:minmax(0,1fr) auto;align-items:center;gap:.35rem 1rem;padding:.65rem 0;color:inherit;text-decoration:none;overflow-wrap:anywhere}
.recent a::after{content:"";grid-column:2;grid-row:1/3;width:.55rem;height:.55rem;border:solid currentColor;border-width:1.5px 1.5px 0 0;transform:rotate(45deg);margin-right:.35rem}
.recent strong{font:650 1.16rem/1.55 var(--head)}
.recent a:hover strong,.recent a:focus-visible strong{text-decoration:underline;text-underline-offset:.2em}
.recent span{font-size:.9rem;color:var(--ivory-sub)}
.tally>.claims{border-top:1px solid var(--line);padding-top:.7rem;overflow-wrap:anywhere}
.record{margin-top:1rem;border-top:1px solid var(--line);overflow-wrap:anywhere}
.record summary{min-height:44px;padding:.65rem 0;font-weight:600}
.record p{margin:0}
.record summary:focus-visible{outline:2px solid currentColor;outline-offset:2px}
.tally .st{font-size:.8rem}
.recent a:focus-visible,.home-back:focus-visible,#find-topics:focus-visible{outline:2px solid currentColor;outline-offset:2px}
.topic::before,.home .card::before{content:"";position:absolute;top:8px;left:50%;width:16px;height:16px;margin-left:-8px;border-radius:50%;z-index:1;
background:radial-gradient(circle at 35% 30%,color-mix(in oklch,var(--glass) 80%,transparent),var(--c,var(--ivory-sub)) 45%,var(--paper2) 100%);
box-shadow:1px 2px 2px color-mix(in oklch,var(--umbra) 55%,transparent)}
.topic::after,.home .card::after{content:"";position:absolute;left:3px;right:3px;top:100%;height:9px;pointer-events:none;
background:radial-gradient(farthest-side at 0 0,color-mix(in oklch,var(--umbra) 50%,transparent),transparent) left top/44px 9px no-repeat,
radial-gradient(farthest-side at 100% 0,color-mix(in oklch,var(--umbra) 50%,transparent),transparent) right top/44px 9px no-repeat}
.topic h2,.topic a{color:var(--ivory-ink)}
.topic .question{margin:.1rem 0 .3rem;font-size:.95rem;line-height:1.75;color:var(--ivory-ink)}
.topic .note,.topic dt,.topic summary{color:var(--ivory-sub)}
.topic .card{background:none;border:0;box-shadow:none;padding:0;margin:22px 0 0}
.topic .card>h3{border-bottom-color:var(--ivory-line);font-size:1.02rem}
.topic .chip,.topic .st,.tally .st{border-color:var(--ivory-line);color:var(--ivory-ink);background:color-mix(in oklch,var(--glass) 45%,transparent)}
.docs a{background:color-mix(in oklch,var(--glass) 50%,transparent);border:1px solid var(--ivory-line);color:var(--ivory-ink)}
.docs a:hover,.docs a:focus-visible{border-color:var(--ivory-ink)}
.topic .hosts span{border-color:var(--ivory-line);background:color-mix(in oklch,var(--glass) 40%,transparent)}
.topic .hosts b{color:var(--ivory-sub)}
.guide td{vertical-align:top;padding:6px 8px;border-bottom:1px solid var(--ivory-line)}.guide td:first-child{white-space:nowrap}
.guide p,.guide li{line-height:1.8}.guide table{font-size:.85rem}.topic.guide::before{display:none}
.guide .lead{font-size:1.06rem;margin:6px 0 4px}
.guide ol.flow{list-style:none;padding:0;margin:12px 0 4px;counter-reset:step -1}
.guide ol.flow li{counter-increment:step;display:grid;grid-template-columns:auto minmax(0,1fr);gap:12px;align-items:start;
 margin:8px 0;padding:11px 14px 12px 12px;border:1px solid var(--ivory-line);border-radius:10px;
 background:color-mix(in oklch,var(--glass) 30%,transparent)}
.guide ol.flow li::before{content:counter(step);width:1.7em;height:1.7em;border-radius:50%;display:grid;place-items:center;margin-top:.1em;
 font:700 .85rem/1 var(--head),serif;color:var(--ivory);background:var(--ivory-ink)}
.guide ol.flow .to{display:block;margin-top:4px;font-size:.84rem;color:var(--sub)}.guide ol.flow .to::before{content:"→ "}
.guide ul.parts{list-style:none;padding:0}.guide ul.parts li{margin:.35em 0}
.guide ul.parts b{display:inline-block;min-width:3.2em;margin-right:.6em;font-family:var(--head)}
.guide details.more{margin-top:10px}.guide details.more .more-body{padding:4px 0 2px 1.1em}
.guide code{overflow-wrap:anywhere}
a[data-href]{cursor:pointer}
@media (hover:hover){.tbtn::after{content:attr(data-tip);position:absolute;top:calc(100% + 8px);right:0;white-space:nowrap;
 padding:4px 10px;border-radius:6px;background:var(--side-bg);color:var(--ivory);font:500 12.5px/1.5 var(--head),serif;letter-spacing:.08em;
 box-shadow:0 4px 12px -4px color-mix(in oklch,var(--umbra) 70%,transparent);opacity:0;transform:translateY(-3px);
 transition:opacity .15s,transform .15s;pointer-events:none}
 .tbtn:hover::after,.tbtn:focus-visible::after{opacity:1;transform:none}}
.inst-bar{position:fixed;z-index:7;left:max(16px,env(safe-area-inset-left,0px));right:max(16px,env(safe-area-inset-right,0px));
 bottom:max(16px,env(safe-area-inset-bottom,0px));margin-inline:auto;max-width:34rem;display:flex;align-items:center;gap:12px;
 padding:12px 10px 12px 14px;border-radius:10px;background:var(--ivory);color:var(--ivory-ink);
 box-shadow:0 0 0 1px var(--ivory-line),0 16px 32px -14px color-mix(in oklch,var(--umbra) 85%,transparent)}
.inst-bar[hidden],body.doc .inst-bar,body.open .inst-bar{display:none}
.inst-bar .ic{flex:none;width:38px;height:38px;border-radius:50%;display:grid;place-items:center;background:var(--side-bg);color:var(--ivory)}
.inst-bar .tx{flex:1;min-width:0}
.inst-bar h2{margin:0;font:600 .95rem/1.5 var(--head),serif;letter-spacing:.04em}
.inst-bar p{margin:0;font-size:.8rem;line-height:1.55;color:var(--ivory-sub)}
.inst-bar .x{flex:none;width:36px;height:36px;padding:0;border:0;border-radius:50%;display:grid;place-items:center;background:none;color:var(--ivory-sub);cursor:pointer}
.inst-bar .x:hover{color:var(--ivory-ink)}
.inst-bar .x:focus-visible{outline:2px solid var(--beni);outline-offset:1px}
.btn{flex:none;min-height:40px;padding:0 18px;border-radius:99px;border:1px solid var(--ivory-line);background:transparent;color:var(--ivory-ink);
 font:600 .92rem/1 var(--head),serif;letter-spacing:.06em;cursor:pointer;transition:transform .15s}
.btn.pri{background:var(--side-bg);border-color:var(--side-bg);color:var(--ivory)}
.btn:active{transform:scale(.96)}
.btn:focus-visible{outline:2px solid var(--beni);outline-offset:2px}
dialog.dlg{width:min(31rem,calc(100vw - 32px));max-height:calc(100dvh - 48px);padding:0;border:0;border-radius:10px;overflow:auto;overscroll-behavior:contain;
 background-color:var(--ivory);background-image:@@PAPER@@;color:var(--ivory-ink);
 box-shadow:0 0 0 1px var(--ivory-line),0 24px 60px -20px color-mix(in oklch,var(--umbra) 90%,transparent)}
dialog.dlg::backdrop{background:color-mix(in oklch,var(--umbra) 55%,transparent)}
.dlg .in{position:relative;padding:22px 22px 18px}
.dlg h2{margin:0 40px 6px 0;font:600 1.15rem/1.5 var(--head),serif;letter-spacing:.05em}
.dlg .lead{margin:0 0 16px;font-size:.88rem;color:var(--ivory-sub)}
.dlg .x{position:absolute;top:12px;right:12px;width:40px;height:40px;padding:0;border:0;border-radius:50%;display:grid;place-items:center;background:none;color:var(--ivory-sub);cursor:pointer}
.dlg .x:hover{color:var(--ivory-ink)}
.dlg .x:focus-visible{outline:2px solid var(--beni);outline-offset:1px}
.dlg fieldset{border:0;padding:0;margin:0 0 16px;min-width:0}
.dlg legend,.dlg .lbl{padding:0;margin-bottom:6px;font:600 .9rem/1.5 var(--head),serif;letter-spacing:.04em}
.dlg legend small,.dlg .lbl small{font:400 .78rem var(--serif);color:var(--ivory-sub);margin-left:.4em}
.chips{display:flex;flex-wrap:wrap;gap:8px}
.chips label{position:relative}
.chips input{position:absolute;inset:0;margin:0;opacity:0;cursor:pointer}
.chips span{display:block;min-width:44px;min-height:36px;padding:6px 14px;text-align:center;border:1px solid var(--ivory-line);border-radius:99px;font-size:.9rem;line-height:1.5;
 transition:background-color .15s,border-color .15s,color .15s,transform .12s}
.chips input:checked+span{background:var(--side-bg);border-color:var(--side-bg);color:var(--ivory)}
dialog.dlg *,.inst-bar *{-webkit-tap-highlight-color:transparent}
.chips input:active+span{transform:scale(.95)}
@media (prefers-reduced-motion:reduce){.chips span{transition:none}.chips input:active+span{transform:none}}
.chips input:focus-visible+span{outline:2px solid var(--beni);outline-offset:2px}
.dlg textarea{display:block;width:100%;min-height:8.5rem;resize:vertical;padding:10px 12px;border:1px solid var(--ivory-line);border-radius:8px;
 background:color-mix(in oklch,var(--glass) 30%,transparent);color:var(--ivory-ink);font:16px/1.7 var(--serif)}
.dlg textarea:focus-visible{outline:2px solid var(--beni);outline-offset:1px}
.dlg .what{margin:12px 0 0;font-size:.8rem;line-height:1.6;color:var(--ivory-sub)}
.dlg .acts{display:flex;justify-content:flex-end;gap:10px;margin-top:18px}
.dlg .done{display:none}
.dlg.sent form{display:none}
.dlg.sent .done{display:block}
.dlg ol.how{margin:0;padding-left:1.4em}
.dlg ol.how li{margin:.35em 0}
.dlg [data-plat][hidden]{display:none}

@media (max-width:760px){.inst-bar{gap:10px;padding:10px 8px 10px 12px}.inst-bar .ic{display:none}}
@media print{
 html,body,main{background:none!important}
 .side,header,.tools,.inst-bar,.imz-hud,body.doc .dochud,body.doc .docprint,.ptr,.grip,.shade,.frame,.pager{display:none!important}
 .layout{display:block!important}
 body.doc main{height:auto!important;overflow:visible!important;padding:0!important}
}
.guide figure.shot{margin:14px 0 18px}.guide figure.shot img{display:block;width:auto;max-width:min(100%,560px);max-height:560px;height:auto;border-radius:8px;
 box-shadow:0 0 0 1px var(--ivory-line),0 4px 10px -6px color-mix(in oklch,var(--umbra) 60%,transparent)}
.guide figure.shot figcaption{margin:0 0 8px;font-family:var(--head);font-weight:700;font-size:1.12rem;letter-spacing:.06em}
.guide figure.shot img{margin-bottom:8px}
.guide ol.legend{list-style:none;padding:0;margin:0}.guide ol.legend li{display:flex;gap:8px;align-items:baseline;margin:.3em 0}
.guide ol.legend .n{flex:none;width:1.45em;height:1.45em;border-radius:50%;background:var(--beni);color:var(--glass);font:700 .78rem/1.45em system-ui,sans-serif;text-align:center}
.guide ol.legend .n.only{background:none;color:var(--beni);box-shadow:inset 0 0 0 1.5px var(--beni)}

.grip{background:var(--paper2);border-color:var(--line)}
.grip::before{border-color:var(--sub)}
header .menu{background:var(--card2);border-color:var(--line)}
.shade{background:color-mix(in oklch,var(--umbra) 38%,transparent)!important}
@media (max-width:760px){.shade{border-radius:34px 0 0 34px}}
.frame{display:none}
@media (min-width:761px){.ptr{display:none}}
@media (max-width:760px){
 .frame{display:block;position:fixed;inset:0;z-index:4;pointer-events:none;opacity:0;transform:translateX(var(--x,0px));
 transition:transform .25s cubic-bezier(.2,.8,.2,1),opacity .25s cubic-bezier(.2,.8,.2,1);border-radius:34px 0 0 34px;
 box-shadow:inset 14px 0 22px -14px color-mix(in oklch,var(--umbra) 90%,transparent)}
 body.open .frame,body.dragging .frame{opacity:1}
 body.dragging .frame{transition:none}
}
@media (max-width:760px){.topic{padding:24px 16px 18px}.topic h2{font-size:1.05rem;font-weight:600;line-height:1.55}}
@media (min-width:761px){
 header{display:none}
 .layout{min-height:100vh}
 main{max-width:none;padding:74px 28px 64px 24px}
 .view{max-width:60rem;margin-inline:auto}
 .grip{top:0;right:-20px;transform:none;width:28px;height:100%;border:0;border-radius:0;background:none}
 .grip::before{left:7px;top:0;bottom:0;width:0;border:0;border-left:2px solid transparent;transition:border-color .15s}
 .grip:hover::before,.grip:focus-visible::before,body.dragging .grip::before{border-left-color:var(--sub)}
 body.collapsed .grip{right:-28px}
}
"""
CSS = CSS.replace("@@DASH_VARS@@", palette.css_vars(palette.DASH))
CSS += CORK_CSS
CSS = CSS.replace("@@PAPER@@", texture_url("paper"))


# 一覧の開閉。広い画面は一覧の右端のつまみをドラッグして幅を変える・畳む（押すだけでも開閉）。
# 横スワイプは本文内に限定し、画面の両端をブラウザの戻る操作に残す。

SIDE_JS = """(function(){var b=document.body,s=document.getElementById('side'),g=s.querySelector('.grip'),
app=b.classList.toggle('app',navigator.standalone===true||matchMedia('(display-mode: standalone)').matches),
m=matchMedia('(max-width:760px)'),K='imozuru-side',LOCK=15,RATIO=1.5,EDGE=24,FLICK=0.3,COMMIT=72,last=288,pushed=false;
function st(v){try{localStorage.setItem(K,v)}catch(e){}}
try{var v=localStorage.getItem(K);if(v==='0')b.classList.add('collapsed');else if(v){last=+v;b.style.setProperty('--side',v+'px')}}catch(e){}
function W(){return s.getBoundingClientRect().width}
var mb=document.querySelector('header .menu'),mn=document.querySelector('main');
// スマホでは本体が画面いっぱいの箱で、その中がスクロールする。開閉は class を付け替えるだけで、スクロール位置にも角にも触れない
// 一覧を開くと履歴を1つ積み、閉じると戻る。iPhone は履歴を戻ったとき、#t-… の札の位置まで本体を自分でスクロールし直し、
try{history.scrollRestoration='manual'}catch(x){}
var keep=null;function hold(){if(!keep||keep.h!==location.hash)return;var y=keep.y;mn.scrollTop=y;
requestAnimationFrame(function(){requestAnimationFrame(function(){mn.scrollTop=y})})}
var restoreFocus;
function setOpen(o,fromPop) {
  if (o === b.classList.contains('open')) return;
  b.classList.toggle('open',o);
  mb.setAttribute('aria-expanded',String(o));
  mn.inert = o;
  if (o) {
    restoreFocus = document.activeElement;
    keep = m.matches ? {h:location.hash,y:mn.scrollTop,t:0} : null;
    history.pushState({imozuruPane:1},'');
    pushed = true;
  } else {
    if (keep) {keep.t=Date.now();hold()}
    if (pushed && !fromPop) history.back();
    pushed = false;
    if (restoreFocus && restoreFocus.isConnected) restoreFocus.focus({preventScroll:true});
    restoreFocus = null;
  }
}

addEventListener('popstate',function(){if(b.classList.contains('open'))setOpen(false,true);else if(keep&&Date.now()-keep.t<800)hold()});
var PULL=64,pl=null;function pset(d){b.style.setProperty('--pull',d+'px');b.style.setProperty('--pp',Math.min(1,d/PULL).toFixed(3));b.classList.toggle('ready',d>=PULL)}
function pclear(){b.classList.remove('pulling','ready');b.style.removeProperty('--pull');b.style.removeProperty('--pp')}
mn.addEventListener('touchstart',function(e){pl=null;if(!m.matches||b.classList.contains('open')||b.classList.contains('refreshing')||mn.scrollTop>0||e.touches.length!==1)return;
pl={x:e.touches[0].clientX,y:e.touches[0].clientY,d:0,on:false}},{passive:true});
mn.addEventListener('touchmove',function(e){if(!pl)return;var dx=e.touches[0].clientX-pl.x,dy=e.touches[0].clientY-pl.y;
if(!pl.on){if(Math.hypot(dx,dy)<10)return;if(dy<=0||Math.abs(dx)>=Math.abs(dy)||mn.scrollTop>0){pl=null;return}pl.on=true;pl.y0=pl.y+dy;b.classList.add('pulling')}
if(e.cancelable)e.preventDefault();pl.d=Math.max(0,Math.min(PULL*1.6,(e.touches[0].clientY-pl.y0)*.5));pset(pl.d)},{passive:false});
function pend(){if(!pl)return;var g2=pl;pl=null;if(!g2.on)return;b.classList.remove('pulling');
if(g2.d>=PULL){b.classList.add('refreshing');pset(PULL);setTimeout(function(){location.reload()},450)}else pclear()}
mn.addEventListener('touchend',pend);mn.addEventListener('touchcancel',pend);
m.addEventListener('change',function(e){if(!e.matches&&b.classList.contains('open'))setOpen(false)});
document.querySelector('header .menu').addEventListener('click',function(){setOpen(!b.classList.contains('open'))});
document.querySelector('.shade').addEventListener('click',function(e){if(e.detail>0&&e.timeStamp-endAt<250)return;setOpen(false)});
var vw=document.querySelector('.view'),RM=matchMedia('(prefers-reduced-motion:reduce)').matches,busy=null,ours=false;
function top0(){if(m.matches)mn.scrollTop=0;else scrollTo(0,0)}
function enter(){if(!RM&&vw.animate)vw.animate([{opacity:0,transform:'translateY(-8px)'},{opacity:1,transform:'none'}],{duration:240,easing:'cubic-bezier(.2,.8,.2,1)'})}
// #doc/<調査>/<文書> は、文書を本体の枠（iframe）に開く。ヘッダーと一覧を残したまま読める。
var dv=document.getElementById('docview'),fr=dv.querySelector('iframe'),cur='';
// ページの中を移るリンク（調査・ヘルプ・ホーム・文書）は、行き先を data-href へ移して href を外す。href があると、
// マウスを乗せたときにブラウザが左下に行き先を出し、そこに合言葉つきの URL も見えた。
document.querySelectorAll('a[href^="#"],a[data-doc]').forEach(function(a){a.setAttribute('data-href',a.getAttribute('href'));a.removeAttribute('href');
a.setAttribute('role','link');a.tabIndex=0});
document.addEventListener('keydown',function(e){var a=e.target.closest&&e.target.closest('a[data-href]');if(a&&e.key==='Enter'){e.preventDefault();a.click()}});
function show(){
var h,el=null,doc=null;
try{h=decodeURIComponent(location.hash)}catch(e){h=''}
if(h.indexOf('#doc/')===0){doc=h.slice(5);if(!document.querySelector('a[data-doc="'+CSS.escape(doc)+'"]'))doc=null}
else el=h.length>1&&document.getElementById(h.slice(1));
document.querySelectorAll('.topic.on').forEach(function(t){if(t!==el)t.classList.remove('on')});if(el&&el.classList.contains('topic'))el.classList.add('on');
dv.classList.toggle('on',!!doc);b.classList.toggle('doc',!!doc);
if(doc)document.querySelector('.dochud').setAttribute('data-href','#t-'+doc.split('/')[0]);
if(doc){fr.dataset.document=doc;var u=doc+(location.protocol.indexOf('http')===0?'?embed=1':'');if(u!==cur){try{if(cur)fr.contentWindow.location.replace(u);else fr.src=u}catch(x){fr.src=u}cur=u}}}
b.classList.add('js');show();
function viewFocus() {
  var target = document.querySelector('.topic.on h2') || (b.classList.contains('doc') ? fr : document.querySelector('.plate-name'));
  if (target !== fr) target.tabIndex = -1;
  target.focus({preventScroll:true});
}
function swap(hash,closing) {
  function apply() {
    if (closing) {
      if (location.hash === hash) {setOpen(false);return}
      history.replaceState(null,'',hash || '#');
      pushed = false;
      restoreFocus = null;
      setOpen(false);
      follow();
    } else if (location.hash !== hash) {
      ours = true;
      location.hash = hash;
    }
    show();
    top0();
    marks();
    viewFocus();
    enter();
  }
  if (RM || !vw.animate) {apply();return}
  if (busy) busy.cancel();
  busy=vw.animate([{opacity:1},{opacity:0}],{duration:110,easing:'ease-in',fill:'forwards'});
  busy.onfinish=function(){busy.cancel();busy=null;apply()};
}
document.addEventListener('click',function(e) {
  var a=e.target.closest && e.target.closest('a[data-href]');
  if (!a || e.defaultPrevented) return;
  var h=a.hasAttribute('data-doc') ? '#doc/'+a.getAttribute('data-doc') : a.getAttribute('data-href');
  e.preventDefault();
  swap(h==='#' ? '' : h, m.matches && b.classList.contains('open'));
});

var openedForPrint=[];
addEventListener('beforeprint',function(){
  document.querySelectorAll('.record:not([open])').forEach(function(record){
    record.open=true;
    openedForPrint.push(record);
  });
});
addEventListener('afterprint',function(){
  openedForPrint.forEach(function(record){record.open=false});
  openedForPrint=[];
});
addEventListener('hashchange',function(){show();top0();if(ours){ours=false;return}viewFocus();enter()});
// 文書の戻るボタンなど、#t-… つきで開いたときも、ブラウザが節の位置まで送るので読み込み後に先頭へ戻す。
addEventListener('load',function(){if(!location.hash)return;top0();requestAnimationFrame(function(){requestAnimationFrame(top0)})});
var t=null,endAt=-1e9;
function wide(el){var w=el&&el.closest&&el.closest('.tablewrap,pre');return w&&w.scrollWidth>w.clientWidth}
function marks(){document.querySelectorAll('.tablewrap,pre').forEach(function(w){w.style.touchAction=w.scrollWidth>w.clientWidth?'auto':''})}
marks();addEventListener('resize',marks);addEventListener('hashchange',marks);document.addEventListener('toggle',marks,true);
function pdown(e){if(!m.matches||e.button>0)return;
if(e.target.closest&&e.target.closest('header .menu,summary,input,.pager,.find,dialog,.inst-bar,.tools'))return;
if(wide(e.target))return;
var open=b.classList.contains('open');if(!open&&(e.clientX<EDGE||e.clientX>innerWidth-EDGE))return;
var f=open?W():0;t={id:e.pointerId,x:e.clientX,y:e.clientY,axis:'p',v:null,lx:e.clientX,lt:e.timeStamp,from:f,cur:f};
if(e.pointerType==='mouse')e.preventDefault()}
document.addEventListener('pointerdown',pdown);
function pmove(e){if(!t||e.pointerId!==t.id)return;var dx=e.clientX-t.x,dy=e.clientY-t.y;
if(t.axis==='p'){if(Math.hypot(dx,dy)<LOCK)return;var ax=Math.abs(dx),ay=Math.abs(dy);
t.axis=ay>=RATIO*ax?'y':(ax>ay?'x':'p');if(t.axis==='y'){t=null;return}if(t.axis!=='x')return;
try{b.setPointerCapture(t.id)}catch(x){}b.classList.add('dragging');t.kx=e.clientX;t.kt=e.timeStamp}
var dt=e.timeStamp-t.lt;if(dt>0){var inst=(e.clientX-t.lx)/dt;t.v=t.v===null?inst:0.5*inst+0.5*t.v}t.lx=e.clientX;t.lt=e.timeStamp;
t.cur=Math.min(W(),Math.max(0,t.from+dx));b.style.setProperty('--x',t.cur+'px');b.style.setProperty('--p',(t.cur/W()).toFixed(3))}
addEventListener('pointermove',pmove);
// iOS では指のドラッグが「放した」ではなく「中断」や「握りを失った」で終わることが多い。
function end(e){if(!t||e.pointerId!==t.id)return;var g0=t;t=null;if(g0.axis!=='x')return;
b.classList.remove('dragging');b.style.removeProperty('--x');b.style.removeProperty('--p');endAt=e.timeStamp;
var moved=g0.cur-g0.from,v=g0.v,open;
if(v===null)v=(g0.lx-g0.kx)/Math.max(1,g0.lt-g0.kt);
if(Math.abs(v)>=FLICK)open=v>0;else open=g0.from>0?moved>-COMMIT:moved>=COMMIT;setOpen(open)}
addEventListener('pointerup',end);addEventListener('pointercancel',end);
// iframe 内のタッチは親へ伝わらないため、表示中の文書から受け取った座標を親の座標に直す。
addEventListener('message',function(e){var d=e.data;if(e.source!==fr.contentWindow||!d||d.imz!=='touch')return;var r=fr.getBoundingClientRect();
var ev={pointerId:'frame',pointerType:'touch',button:0,target:fr,timeStamp:performance.now(),clientX:r.left+d.x,clientY:r.top+d.y,preventDefault:function(){}};
if(d.type==='down')pdown(ev);else if(d.type==='move')pmove(ev);
else if(d.type==='pull'){if(!m.matches||b.classList.contains('open')||b.classList.contains('refreshing'))return;
b.classList.add('pulling');fp=Math.max(0,Math.min(PULL*1.6,d.dy*.5));pset(fp)}
else if(d.type==='pullend'){if(!b.classList.contains('pulling'))return;b.classList.remove('pulling');
if(fp>=PULL){b.classList.add('refreshing');pset(PULL);setTimeout(function(){location.reload()},450)}else pclear();fp=0}
else end(ev)});var fp=0;
document.addEventListener('click',function(e){if(e.detail>0&&e.timeStamp-endAt<250){e.preventDefault();e.stopPropagation()}},true);
b.addEventListener('lostpointercapture',function(e){if(e.target===b)end(e)});
var drag=null,skipClick=false;
function setSidebar(width){
  b.classList.toggle('collapsed',!width);
  g.setAttribute('aria-expanded',String(!!width));
  if(width){
    last=width;
    b.style.setProperty('--side',width+'px');
  }else b.style.removeProperty('--side');
  st(String(width));
}
g.setAttribute('aria-expanded',String(!b.classList.contains('collapsed')));
g.addEventListener('click',function(e){
  if(m.matches||skipClick&&e.detail)return;
  setSidebar(b.classList.contains('collapsed')?last:0);
});
g.addEventListener('pointerdown',function(e){
  if(m.matches||e.button!==0||drag)return;
  skipClick=false;
  drag={id:e.pointerId,x:e.clientX,w:b.classList.contains('collapsed')?0:W()};
  g.setPointerCapture(e.pointerId);
});
g.addEventListener('pointermove',function(e){
  if(!drag||drag.id!==e.pointerId)return;
  var dx=e.clientX-drag.x;
  if(!skipClick&&Math.abs(dx)<=4)return;
  skipClick=true;
  b.classList.add('dragging');
  b.classList.remove('collapsed');
  b.style.setProperty('--side',Math.min(520,Math.max(0,drag.w+dx))+'px');
});
g.addEventListener('pointerup',function(e){
  if(!drag||drag.id!==e.pointerId)return;
  var start=drag.w,dx=e.clientX-drag.x,w=Math.min(520,start+dx);
  drag=null;
  if(!skipClick)return;
  b.classList.remove('dragging');
  var close=start===0?dx<COMMIT:(w<120||(dx<=-COMMIT&&w<200));
  setSidebar(close?0:Math.max(200,w));
});
g.addEventListener('lostpointercapture',function(e){
  if(!drag||drag.id!==e.pointerId)return;
  b.classList.remove('dragging');
  setSidebar(drag.w);
  drag=null;
});
document.querySelectorAll('#guide details[data-dev]').forEach(function(d){if(d.getAttribute('data-dev')!==(matchMedia('(max-width:760px)').matches?'sp':'pc'))d.open=false});
document.querySelectorAll('details.more').forEach(function(dt){var sm=dt.querySelector('summary'),bd=dt.querySelector('.more-body'),an=null;
function visible(){return Math.max(1,Math.min(bd.offsetHeight,innerHeight-bd.getBoundingClientRect().top))}
function clip(px){return 'inset(0 0 '+Math.max(0,bd.offsetHeight-px)+'px 0)'}
sm.addEventListener('click',function(e){if(matchMedia('(prefers-reduced-motion:reduce)').matches||!bd.animate)return;e.preventDefault();
var opening=!dt.open||dt.classList.contains('closing');if(an)an.cancel();
if(opening){dt.classList.remove('closing');dt.open=true;var v=visible();
an=bd.animate([{clipPath:clip(0),opacity:0,transform:'translateY(-6px)'},{opacity:1,offset:.5},{clipPath:clip(v),opacity:1,transform:'none'}],
{duration:520,easing:'cubic-bezier(.33,1,.68,1)'});an.onfinish=function(){an=null}}
else{dt.classList.add('closing');var v=visible();
an=bd.animate([{clipPath:clip(v),opacity:1},{clipPath:clip(0),opacity:0}],{duration:340,easing:'cubic-bezier(.65,0,.35,1)',fill:'forwards'});
an.onfinish=function(){if(dt.classList.contains('closing')){dt.open=false;dt.classList.remove('closing')}an.cancel();an=null}}})});
// 題名で当たった所は光らせ、読み・用語・人・媒体で当たったら、その文を項目の下に1行添える（NN/g: 途中で当たる候補は、打った文字のほうを強調する）。
var as=s.querySelector('aside'),ol=as.querySelector('ol'),fi=document.getElementById('find'),fl=fi.parentNode,
none=as.querySelector('.find-none'),live=document.getElementById('find-n'),pgs=[].slice.call(document.querySelectorAll('.pager'));
function fold(v){v=String(v).toLowerCase();var o='';for(var i=0;i<v.length;i++){var c=v.charCodeAt(i);
if(c>=0x30a1&&c<=0x30f6)c-=0x60;else if(c>=0xff01&&c<=0xff5e)c-=0xfee0;o+=String.fromCharCode(c)}return o}
// ローマ字の表。ヘボン式・訓令式・IME の打ち方（Google 日本語入力・MS-IME）を同じかなへ寄せる（Migemo もヘボン式と訓令式の両方を展開する）
var RK={};("a:あ i:い u:う e:え o:お ka:か ki:き ku:く ke:け ko:こ ca:か cu:く co:こ sa:さ si:し shi:し su:す se:せ so:そ ta:た ti:ち chi:ち tu:つ tsu:つ te:て to:と "+
"na:な ni:に nu:ぬ ne:ね no:の ha:は hi:ひ hu:ふ fu:ふ he:へ ho:ほ ma:ま mi:み mu:む me:め mo:も ya:や yu:ゆ yo:よ ra:ら ri:り ru:る re:れ ro:ろ "+
"wa:わ wi:うぃ we:うぇ wo:を ga:が gi:ぎ gu:ぐ ge:げ go:ご za:ざ zi:じ ji:じ zu:ず ze:ぜ zo:ぞ da:だ di:ぢ du:づ de:で do:ど "+
"ba:ば bi:び bu:ぶ be:べ bo:ぼ pa:ぱ pi:ぴ pu:ぷ pe:ぺ po:ぽ kya:きゃ kyu:きゅ kyo:きょ sya:しゃ sha:しゃ syu:しゅ shu:しゅ syo:しょ sho:しょ she:しぇ "+
"tya:ちゃ cha:ちゃ cya:ちゃ tyu:ちゅ chu:ちゅ cyu:ちゅ tyo:ちょ cho:ちょ cyo:ちょ che:ちぇ nya:にゃ nyu:にゅ nyo:にょ hya:ひゃ hyu:ひゅ hyo:ひょ "+
"mya:みゃ myu:みゅ myo:みょ rya:りゃ ryu:りゅ ryo:りょ gya:ぎゃ gyu:ぎゅ gyo:ぎょ zya:じゃ ja:じゃ jya:じゃ zyu:じゅ ju:じゅ jyu:じゅ zyo:じょ jo:じょ jyo:じょ "+
"je:じぇ dya:ぢゃ dyu:ぢゅ dyo:ぢょ bya:びゃ byu:びゅ byo:びょ pya:ぴゃ pyu:ぴゅ pyo:ぴょ fa:ふぁ fi:ふぃ fe:ふぇ fo:ふぉ va:ゔぁ vi:ゔぃ vu:ゔ ve:ゔぇ vo:ゔぉ "+
"thi:てぃ dhi:でぃ twu:とぅ xa:ぁ la:ぁ xi:ぃ li:ぃ xu:ぅ lu:ぅ xe:ぇ le:ぇ xo:ぉ lo:ぉ xya:ゃ lya:ゃ xyu:ゅ lyu:ゅ xyo:ょ lyo:ょ "+
"xtu:っ ltu:っ xtsu:っ ltsu:っ xwa:ゎ lwa:ゎ nn:ん xn:ん").split(' ').forEach(function(p){var i=p.indexOf(':');RK[p.slice(0,i)]=p.slice(i+1)});
var ALT={},VOW={'ゃ':'a','ゅ':'u','ょ':'o'};Object.keys(RK).forEach(function(k){for(var l=1;l<k.length;l++){var p=k.slice(0,l);(ALT[p]=ALT[p]||[]).push(RK[k])}
var v=k.charAt(k.length-1);if(RK[k].length===1&&'aiueo'.indexOf(v)>=0)VOW[RK[k]]=v});
function kana(q){var out='',i=0,lat=false;while(i<q.length){var c=q.charAt(i),c2=q.charAt(i+1);
if(c<'a'||c>'z'){out+=c==='-'?'ー':c;i++;continue}lat=true;
if(c==='n'&&c2&&((c2<'a'||c2>'z')||"aiueoyn".indexOf(c2)<0)){out+='ん';i++;continue}
var c3=q.charAt(i+2);if(c==='n'&&c2==='n'&&c3&&"aiueoy".indexOf(c3)>=0){out+='ん';i++;continue}
if(c===c2&&'aiueon'.indexOf(c)<0){out+='っ';i++;continue}
var L=4,hit=false;for(;L>0;L--){var key=q.substr(i,L);if(RK[key]){out+=RK[key];i+=L;hit=true;break}}if(hit)continue;
var rest=q.slice(i);if(ALT[rest])return {k:out,p:rest};out+=c;i++}return lat?{k:out,p:''}:null}
function flat(v){var o='';for(var i=0;i<v.length;i++){var c=v.charAt(i),pv=VOW[o.charAt(o.length-1)];if(c==='ー'||(c==='う'&&(pv==='u'||pv==='o'))||(c==='お'&&pv==='o'))continue;o+=c}return o}
function find(h,k,kv){var i=h.indexOf(k);if(i>=0)return [i,k.length];if(!kv||!kv.k)return null;
var al=kv.p?ALT[kv.p]:[''];for(var j=0;j<al.length;j++){i=h.indexOf(kv.k+al[j]);if(i>=0)return [i,kv.k.length+al[j].length]}
var fh=flat(h);for(j=0;j<al.length;j++){var fk=flat(kv.k+al[j]);if(fk.length>1&&fh.indexOf(fk)>=0)return [-1,0]}return null}
var items=[].slice.call(ol.children).map(function(li){var w=[];try{w=JSON.parse(li.getAttribute('data-w')||'[]')}catch(x){}
var q=li.querySelector('.q'),t=q.textContent,r=li.getAttribute('data-r')||'';
return {li:li,a:li.querySelector('a'),q:q,t:t,f:fold(t),s:fold(li.getAttribute('data-s')||''),r:r,rf:fold(r),
w:w.map(function(p){return [p[0],p[1],fold(p[1])]})}}),shown=items,pages=[items],pi=0,seq=0,running=[];
function mark(el,txt,rs){el.textContent='';rs.sort(function(x,y){return x[0]-y[0]});var at=0;rs.forEach(function(r){if(r[0]<at)return;
if(r[0]>at)el.appendChild(document.createTextNode(txt.slice(at,r[0])));var m=document.createElement('mark');m.textContent=txt.slice(r[0],r[0]+r[1]);el.appendChild(m);at=r[0]+r[1]});
if(at<txt.length)el.appendChild(document.createTextNode(txt.slice(at)))}
function setHit(it,h){var el=it.a.querySelector('.hit');if(!h){if(el)el.remove();return}
if(!el){el=document.createElement('span');el.className='hit';it.a.appendChild(el)}
var txt=h[1],at=h[2],len=h[3];if(at>16){txt='…'+txt.slice(at-8);at=9}
el.textContent='';var k=document.createElement('b');k.textContent=h[0];el.appendChild(k);var body=document.createElement('span');el.appendChild(body);
mark(body,txt,at>=0&&len?[[at,len]]:[])}
function filter(){var q=fold(fi.value.normalize('NFKC')).split(' ').filter(Boolean);shown=[];
items.forEach(function(it){var hit=null,rs=[],ok=q.every(function(k){var kv=kana(k),m=find(it.f,k,kv);if(m){if(m[0]>=0)rs.push(m);return true}
if(find(it.s,k,kv))return true;
m=find(it.rf,k,kv);if(m){if(!hit)hit=['読み',it.r,m[0],m[1]];return true}
for(var i=0;i<it.w.length;i++){m=find(it.w[i][2],k,kv);if(m){if(!hit)hit=[it.w[i][0],it.w[i][1],m[0],m[1]];return true}}return false});
mark(it.q,it.t,ok?rs:[]);setHit(it,ok&&hit);if(ok)shown.push(it)});
none.hidden=shown.length>0;live.textContent=q.length?shown.length+'件':'';fl.classList.toggle('has',fi.value!=='')}
function room(){var cs=getComputedStyle(as);return as.clientHeight-parseFloat(cs.paddingTop)-parseFloat(cs.paddingBottom)}
function paginate(keep){if(as.clientWidth<120)return;var H=room();stop();
items.forEach(function(it){it.li.classList.add('off')});shown.forEach(function(it){it.li.classList.remove('off')});
// 高さは端数まで測る。offsetHeight は整数に丸めるので、11件で合計が 2px 足りず、一覧がはみ出した
var sc=as.getBoundingClientRect().height/(as.offsetHeight||1)||1;
pages=[[]];var h=0;shown.forEach(function(it){var x=it.li.getBoundingClientRect().height/sc;if(h+x>H&&pages[pages.length-1].length){pages.push([]);h=0}pages[pages.length-1].push(it);h+=x});
if(keep)pages.forEach(function(p,i){if(p.indexOf(keep)>=0)pi=i});pi=Math.min(pi,pages.length-1);place();bar()}
function place(){items.forEach(function(it){it.li.classList.add('off')});pages[pi].forEach(function(it){it.li.classList.remove('off')})}
function bar(){b.classList.toggle('pg-one',pages.length<2);pgs.forEach(function(p){var n=p.querySelector('.pg-n');
if(document.activeElement!==n)n.value=pi+1;p.querySelector('.pg-t').textContent=pages.length;
p.querySelector('[data-step="-1"]').disabled=pi<=0;p.querySelector('[data-step="1"]').disabled=pi>=pages.length-1})}
function stop(){running.forEach(function(a){a.cancel()});running=[]}
function go(n,dir){n=Math.max(0,Math.min(pages.length-1,n));if(running.length){seq++;stop();place()}if(n===pi){bar();return}
var my=++seq,old=pages[pi]||[];
if(RM||!ol.animate||!dir){pi=n;place();bar();return}
var out=old.map(function(it,i){return it.li.animate([{opacity:1,transform:'none'},{opacity:0,transform:'translateY('+(-dir*14)+'px)'}],
{duration:160,delay:Math.min(i,8)*14,easing:'cubic-bezier(.4,0,1,1)',fill:'forwards'})});running=out.slice();pi=n;bar();
Promise.all(out.map(function(a){return a.finished})).then(function(){if(my!==seq)return;stop();place();
running=pages[pi].map(function(it,i){return it.li.animate([{opacity:0,transform:'translateY('+(dir*18)+'px)'},{opacity:1,transform:'none'}],
{duration:380,delay:Math.min(i,8)*22,easing:'cubic-bezier(.33,1,.68,1)',fill:'backwards'})})},function(){})}
function refilter(){filter();pi=0;paginate();if(!RM&&ol.animate)running=pages[0].map(function(it,i){return it.li.animate([{opacity:0,transform:'translateY(6px)'},{opacity:1,transform:'none'}],
{duration:220,delay:Math.min(i,8)*12,easing:'cubic-bezier(.33,1,.68,1)',fill:'backwards'})})}
// 変換中も打つたびに絞る（欄の打ちかけのローマ字は kana() が続きの候補へ広げる）。Firefox は確定の input を compositionend より先に出すので、確定でも絞り直す
fi.addEventListener('input',refilter);fi.addEventListener('compositionend',refilter);
// Enter で先頭の調査を開き、Esc で検索語を消す。ただし変換中の Enter と Esc は IME のもの（確定・取り消し）なので触らない。
// Obsidian で、変換を確定する Enter が先頭の候補を開く不具合があった（ja-incremental-search の obsidian-ime-search.md）。Safari は keyCode 229 で見分ける
fi.addEventListener('keydown',function(e){if(e.isComposing||e.keyCode===229)return;
if(e.key==='Enter'&&shown.length){e.preventDefault();fi.blur();shown[0].a.click()}
else if(e.key==='Escape'&&fi.value){e.preventDefault();fi.value='';refilter()}});
document.addEventListener('keydown',function(e) {
  if (e.key === 'Escape' && !e.defaultPrevented && !e.isComposing && b.classList.contains('open') && !document.querySelector('dialog[open]')) {
    e.preventDefault();
    setOpen(false);
  }
});
var findTopics = document.getElementById('find-topics');
if (findTopics) {
  findTopics.hidden = false;
  findTopics.addEventListener('click',function() {
    if (m.matches) setOpen(true);
    else if (b.classList.contains('collapsed')) setSidebar(last);
    fi.focus({preventScroll:true});
    fi.select();
  });
}
function clearFind(){fi.value='';refilter();fi.focus()}
fl.querySelector('.clear').addEventListener('click',clearFind);none.querySelector('button').addEventListener('click',clearFind);
pgs.forEach(function(p){var n=p.querySelector('.pg-n');
p.addEventListener('click',function(e){var bt=e.target.closest('[data-step]');if(bt&&!bt.disabled){var d=+bt.getAttribute('data-step');go(pi+d,d)}});
// 番号は押すと全部選んだ状態になり、そのまま打ち替えられる。範囲の外の数は端のページに丸める
n.addEventListener('focus',function(){n.select()});
n.addEventListener('keydown',function(e){if(e.key==='Enter'){e.preventDefault();n.blur()}else if(e.key==='Escape'){n.value=pi+1;n.blur()}});
n.addEventListener('change',function(){var v=parseInt(String(n.value).normalize('NFKC'),10);if(isNaN(v)){n.value=pi+1;return}
var to=Math.max(0,Math.min(pages.length-1,v-1));go(to,to>pi?1:to<pi?-1:0);n.value=to+1});
n.addEventListener('blur',function(){n.value=pi+1})});
var wacc=0,wat=0;as.addEventListener('wheel',function(e){if(m.matches)return;e.preventDefault();if(e.timeStamp-wat<350)return;
wacc+=e.deltaY;if(Math.abs(wacc)<40)return;var d=wacc>0?1:-1;wacc=0;wat=e.timeStamp;go(pi+d,d)},{passive:false});
var sw=null;as.addEventListener('touchstart',function(e){sw=e.touches.length===1?{x:e.touches[0].clientX,y:e.touches[0].clientY}:null},{passive:true});
as.addEventListener('touchend',function(e){if(!sw||!m.matches)return;var c=e.changedTouches[0],dx=c.clientX-sw.x,dy=c.clientY-sw.y;sw=null;
if(Math.abs(dy)>48&&Math.abs(dy)>1.5*Math.abs(dx)){var d=dy<0?1:-1;go(pi+d,d)}});
function current(){var h=location.hash;for(var i=0;i<shown.length;i++)if(shown[i].a.getAttribute('data-href')===h)return shown[i];return null}
// 選んでいる調査が今のページに無いとき（直接 #t-… で開いた・戻るで戻った）は、それが載るページへ移る
function follow(){var c=current();if(!c||pages[pi].indexOf(c)>=0)return;for(var i=0;i<pages.length;i++)if(pages[i].indexOf(c)>=0){go(i,i>pi?1:-1);return}}
addEventListener('hashchange',follow);
filter();paginate(current());
if(window.ResizeObserver)new ResizeObserver(function(){var k=current()||(pages[pi]||[])[0];paginate(k)}).observe(as);
if(document.fonts&&document.fonts.ready)document.fonts.ready.then(function(){paginate(current()||(pages[pi]||[])[0])});
})();"""

# アプリとして入れる・感想と要望を送る・文書を PDF で保存する。SIDE_JS とは別に置き、同じくハッシュで許す
FEATURE_JS = r"""(function(){var b=document.body,RM=matchMedia('(prefers-reduced-motion:reduce)');
function rise(el,out,done){if(RM.matches||!el.animate){if(done)done();return}
var a=el.animate(out?[{opacity:1,transform:'none'},{opacity:0,transform:'translateY(10px)'}]:[{opacity:0,transform:'translateY(16px) scale(.97)'},{opacity:1,transform:'none'}],
{duration:out?200:300,easing:out?'cubic-bezier(.55,0,1,.45)':'cubic-bezier(.2,.8,.2,1)'});if(done)a.onfinish=done}
function openD(d){d._from=document.activeElement;d.showModal();rise(d,false)}
function closeD(d){if(d.open&&!d._closing){d._closing=true;rise(d,true,function(){d._closing=false;d.close()})}}
document.querySelectorAll('dialog.dlg').forEach(function(d){
d.addEventListener('cancel',function(e){e.preventDefault();closeD(d)});
d.addEventListener('close',function(){var f=d._from;d._from=null;if(f&&f.focus)f.focus()});
d.addEventListener('click',function(e){if(e.target!==d)return;var r=d.getBoundingClientRect();
if(e.clientX<r.left||e.clientX>r.right||e.clientY<r.top||e.clientY>r.bottom)closeD(d)});
d.querySelectorAll('[data-close]').forEach(function(x){x.addEventListener('click',function(){closeD(d)})})});
var ib=document.getElementById('inst'),bar=document.getElementById('inst-bar'),idl=document.getElementById('inst-dlg'),K='imozuru-install',ev=null,
web=/^https?:$/.test(location.protocol),ua=navigator.userAgent,ios=/iPhone|iPad|iPod/.test(ua)||(/Macintosh/.test(ua)&&navigator.maxTouchPoints>1),
plat=ios?'ios':/Android/.test(ua)?'android':/Firefox\//.test(ua)?'firefox':(/Safari\//.test(ua)&&!/Chrome\/|Chromium|Edg\//.test(ua))?'safari':'chromium';
function gone(){ib.hidden=true;bar.hidden=true}
if(!web||b.classList.contains('app'))gone();
else{ib.hidden=false;idl.querySelectorAll('[data-plat]').forEach(function(p){p.hidden=p.getAttribute('data-plat')!==plat});
var seen=null;try{seen=localStorage.getItem(K)}catch(x){}
if(!seen)setTimeout(function(){bar.hidden=false;rise(bar,false)},1200)}
addEventListener('beforeinstallprompt',function(e){e.preventDefault();ev=e});
addEventListener('appinstalled',function(){gone();try{localStorage.setItem(K,'installed')}catch(x){}});
function install(){if(!ev){openD(idl);return}var e=ev;ev=null;e.prompt();e.userChoice.then(function(c){if(c.outcome==='accepted')gone()})}
ib.addEventListener('click',install);bar.querySelector('.go').addEventListener('click',install);
bar.querySelector('.x').addEventListener('click',function(){try{localStorage.setItem(K,'closed')}catch(x){}rise(bar,true,function(){bar.hidden=true})});
// 感想・要望を送る。送り先は作者の Google フォームで、送ると受付の画面が別のタブに開く。
// 送るのは書いた内容・版・ブラウザの名乗りだけ。ページの URL（合言葉を含む）と調査の題は入れない
var fb=document.getElementById('fb'),fd=document.getElementById('fb-dlg');
if(fb&&fd){var fm=fd.querySelector('form'),envf=fm.querySelector('[data-env]');
fb.addEventListener('click',function(){fd.classList.remove('sent');openD(fd)});
fm.addEventListener('submit',function(){if(envf)envf.value=ua;
setTimeout(function(){fm.reset();fd.classList.add('sent');var c=fd.querySelector('.done .btn');if(c)c.focus()},0)})}
// 文書を PDF で保存する。枠（iframe）の文書に印刷の見た目を差し込み、文の根拠と問いの答えを開いてから印刷の画面を出し、終わったら閉じ直す。
var pb=document.querySelector('.docprint'),fr=document.querySelector('#docview iframe'),PCSS=@@PRINT_CSS@@;
if(pb&&fr)pb.addEventListener('click',function(){var w=fr.contentWindow,d=null;try{d=w.document;if(!d.body)d=null}catch(x){d=null}
if(!d){
  var path=fr.dataset.document;
  if(path) window.open(path+'?print=1','_blank','noopener');
  return;
}
if(web&&(ios||plat==='safari')){location.href=w.location.pathname+'?print=1';return}
if(!d.getElementById('imz-print')){var s=d.createElement('style');s.id='imz-print';s.textContent=PCSS;d.head.appendChild(s)}
var op=[];d.querySelectorAll('details.s:not([open]),details.ans:not([open])').forEach(function(x){x.open=true;op.push(x)});
w.addEventListener('afterprint',function(){op.forEach(function(x){x.open=false})},{once:true});
w.focus();w.print()});
})();""".replace("@@PRINT_CSS@@", json.dumps(skin.PRINT_CSS))


def bars(rows: list[tuple[str, int]], cls: str = "", head: str = "", unit: str = "", colors: dict | None = None) -> str:
    """横棒。共通の目盛り（最大値を全幅）で、値は棒の横に数字でも出す。
    colors を渡すと行ごとに標本の色（.rc1〜.rc4）で塗る＝一覧のチップと同じ色で対応させる。ラベルは必ず文字で出す"""
    if not rows:
        return '<p class="note">記録なし</p>'
    peak = max(v for _, v in rows) or 1
    body = "".join(
        f'<tr><td class="lbl">{esc(k)}</td><td class="bar {cls} {("rc%d" % colors[k]) if colors and k in colors else ""}"><span style="width:{v / peak * 100:.1f}%" '
        f'title="{esc(k)}: {v}{unit}"></span></td><td class="n">{v}</td></tr>' for k, v in rows)
    return (f'<div class="tablewrap"><table><thead><tr><th>{esc(head)}</th><th></th><th class="n">{esc(unit)}</th></tr></thead>'
            f"<tbody>{body}</tbody></table></div>")


def reason_cls(t: dict) -> str:
    n = REASON_COLOR.get(t["reason_class"])
    return f"rc{n}" if n else "none"


def status_chip(status: str) -> str:
    cls = {"根拠あり": "", "一部のみ": " part", "根拠なし": " no"}.get(status, " no")
    return f'<span class="st{cls}">{esc(status)}</span>'


def title_of(t: dict) -> str:
    """一覧と詳細の見出しに出す名前。map.md の「題:」、無ければ問い、それも無ければ slug"""
    return t.get("title") or t["question"] or t["slug"]


def claim_list(claims: list[tuple[str, str]]) -> str:
    return '<ul class="claims">' + "".join(
        f"<li>{status_chip(status)}<span>{esc(text)}</span></li>" for text, status in claims
    ) + "</ul>"


def topic_html(t: dict) -> str:
    run = t["run"] or {}
    rounds = "記録なし" if t["rounds"] is None else f"{t['rounds']} 周"
    # 台帳の値は、数えた値と食い違うときだけ短く添える（説明は #guide の節に置く）。
    # 台帳は「2周」「原文32本」のように単位つきで書かれることがあるので、最初の数どうしで比べる
    def differs(ledger: str, counted) -> bool:
        m = re.search(r"\d+", ledger)
        return not m or int(m.group()) != counted
    if run.get("周") and differs(run["周"], t["rounds"]):
        rounds += f'<span class="note">（台帳 {esc(run["周"])}）</span>'
    srcs = f"{t['sources']} 本"
    if run.get("原文") and differs(run["原文"], t["sources"]):
        srcs += f'<span class="note">（台帳 {esc(run["原文"])}）</span>'
    facts = []
    if t["date"]:
        facts.append(("日付", esc(t["date"])))
    if t["rounds"] is not None or run.get("周"):
        facts.append(("周回数", rounds))
    facts.append(("原文", srcs))
    if t["reason"]:
        facts.append(("終了理由", f'<span class="chip {reason_cls(t)}">{esc(t["reason_class"])}</span> {esc(t["reason"])}'))

    if run.get("感覚と合った？"):
        facts.append(("ユーザーの反応", esc(run["感覚と合った？"])))
    activity = []
    if t["searches"] is not None:
        activity.append(f"検索 {t['searches']} 本")
        if t["hits"] is None:
            activity.append("ヒット数の記録なし")
        elif t["queries_with_results"] < t["searches"]:
            activity.append(f"結果が残る {t['queries_with_results']} 本でヒット {t['hits']} 件")
        else:
            activity.append(f"ヒット {t['hits']} 件")
    if t["fetch_ok"] is not None:
        activity.append(f"保存 {t['fetch_ok']}・取得失敗 {t['fetch_ng']}")
    if activity:
        facts.append(("検索と取得", "・".join(activity)))
    missing = [field for field in ("日付", "周回数", "終了理由", "検索と取得")
               if not any(key == field for key, _ in facts)]
    if missing:
        facts.append(("記録なし", "、".join(missing)))

    title = title_of(t)
    out = [f'<section class="topic {reason_cls(t)}" id="t-{esc(t["slug"])}">',
           '<a class="home-back" href="#">← 一覧</a>',
           f"<h2>{esc(title)}</h2>"]
    if t["question"] and t["question"] != title:
        out.append(f'<p class="question">{esc(t["question"])}</p>')
    if t["docs"]:
        links = []
        for name, label in t["docs"]:
            path = esc(t["slug"] + "/" + name)
            links.append(f'<a href="{path}" data-doc="{path}">{esc(label)}</a>')
        out.append('<div class="docs">' + "".join(links) + "</div>")

    if t["claims"]:
        out.append('<div class="card"><h3>調査の論点</h3>' + claim_list(t["claims"]) + "</div>")
    expanded = "" if t["claims"] or t["docs"] else " open"
    out.append(f'<details class="record"{expanded}><summary>調査の記録</summary><dl class="facts">'
               + "".join(f"<dt>{k}</dt><dd>{v}</dd>" for k, v in facts)
               + "</dl>")
    if t["hosts"]:
        out.append('<div class="card"><h3>取得元</h3><div class="hosts">'
                   + "".join(f"<span>{esc(h)}<b>{n}</b></span>" for h, n in Counter(t["hosts"]).most_common()) + "</div></div>")
    out.append("</details></section>")
    return "\n".join(out)


# 画面の図と凡例は同じ番号を使う。最後の欄が空なら両方の端末に載せる。

GUIDE_SCREENS = [
    ("home", "ホーム", [(".inst", "1", "アプリとして入れる。配信した画面（--serve）で開いたときに表示します", ""),
                       (".fb", "2", "作者へ感想・要望を送る。送り先のフォームがあるときに表示します", ""), (".help", "3", "ヘルプを表示", ""),
                       (".card.tally", "4", "最近の調査。1件なら論点、複数なら件数と原文の総数を表示", ""),
                       (".menu", "A", "サイドバーを表示", "sp")]),
    ("side", "サイドバー", [(".home-link", "5", "ロゴ。押すとホームへ移動します", ""), (".find", "6", "検索欄", ""),
                           (".pager.{dev}", "7", "ページ送り", ""),
                           ("aside li:first-child a", "8", "トピック1件。題名と日付。左端の色は終了理由の分類", ""),
                           (".menu", "B", "サイドバーを閉じる", "sp"),
                           (".grip", "A", "サイドバーの幅を調整するつまみ。押すと折り畳みます", "pc")]),
    ("topic", "トピック詳細", [("{t} .docs", "9", "文書を開く", ""),
                      ("{t} ul.claims", "10", "論点と根拠の有無", ""),
                      ("{t} .record summary", "11", "終了理由や取得元を確認", "")]),
    ("doc", "文書閲覧", [(".docview iframe", "12", "表示中の文書", ""), (".dochud", "13", "トピック詳細へ戻る", ""),
                     (".docprint", "14", "この文書を PDF で保存（印刷）", "")]),
]


def screen_parts(legend: list[tuple[str, str, str, str]], dev: str) -> list[tuple[str, str, str, str]]:
    """画面の部品のうち、その端末の図に載るもの（両方にある部品と、その端末にだけある部品）"""
    return [x for x in legend if x[3] in ("", dev)]


def shot_html(name: str, caption: str, legend: list[tuple[str, str, str, str]]) -> str:
    """図を1枚、番号の説明と一緒に出す。絵が無ければ（make_guide_shots.py を回す前など）何も出さない"""
    png = LOGO.with_name(name)
    if not png.is_file():
        return ""
    src = "data:image/webp;base64," + base64.b64encode(png.read_bytes()).decode()
    items = "".join(f'<li><span class="n{"" if n.isdigit() else " only"}">{esc(n)}</span>{esc(t)}</li>' for _, n, t, _ in legend)

    return (f'<figure class="shot"><figcaption>{esc(caption)}</figcaption>'
            f'<img src="{src}" alt="{esc(caption)}。番号の印は下の説明と対応しています" loading="lazy"><ol class="legend">{items}</ol></figure>')


# 分類の意味。画面には名前だけを出し、意味は説明のページに置く
REASON_MEANING = {
    "論点充足": "全論点に原文が付いて終了",
    "一部充足": "一部の論点を残して終了",
    "期限到達": "依頼の時間・回数の上限に到達して終了",
    "取得不可": "残りの原文がログイン・有料・ボット対策の先にあり、取得できずに終了",
    "情報飽和": "新規に挙がる人物・資料の大半が、既に地図に存在",
    "周回上限": "4周追跡して終了",
}


def sentence_lines(markup: str) -> str:
    """文ごとに改行する。画像の属性と番号付きの凡例は分割しない。"""

    markup = re.sub(r"([^。>\s])</li>", r"\1。</li>", markup)
    out, skip = [], False
    for part in re.split(r"(<[^>]+>)", markup):
        if part.startswith("<"):
            skip = True if part.startswith('<ol class="legend"') else False if part == "</ol>" and skip else skip
            out.append(part)
        else:
            out.append(part if skip else re.sub(r"。(?=\S)", "。<br>", part))
    return "".join(out)


def guide_html(topics: list[dict]) -> str:
    """手元の記録に合わせて操作例と集計方法を示す。"""

    n = len(topics)
    with_reason = sum(1 for t in topics if t["reason_class"] != "記録欠落")
    with_hosts = sum(1 for t in topics if t["hosts"])
    with_rounds = sum(1 for t in topics if t["rounds"] is not None)
    fetch_topics = [t for t in topics if t["fetch_ok"] is not None]
    # 分類と状態は、画面に出ているのと同じ札（.chip・status_chip）で見せる。名前の文字だけだと、画面のどれのことか照らし合わせにくい

    def reason_chip(label: str) -> str:
        return f'<span class="chip {reason_cls({"reason_class": label})}">{esc(label)}</span>'
    rules = "".join(f"<tr><td>{reason_chip(label)}</td><td>{esc(REASON_MEANING.get(label, ''))}</td><td>{esc('・'.join(words))}</td></tr>"
                    for label, words in REASON_RULES)
    rules += f"<tr><td>{reason_chip('その他')}</td><td>どの判定語にも一致しない</td><td>—</td></tr>"
    rules += f"<tr><td>{reason_chip('記録欠落')}</td><td>終了理由が残っていない</td><td>—</td></tr>"
    fetch = (f"取得の成否の記録は {len(fetch_topics)}件にあります。" if fetch_topics else "取得の成否の記録があるトピックはまだありません。")

    # 画面構成は、図があれば図で見せる。図が無いときだけ文字の3行で書く。
    # スマホとパソコンの図を1組ずつ畳みに入れる。両方とも開いた状態で書き、スクリプトが見ている端末の組だけを開いたまま残す
    # （スクリプトが動かないときは両方開いたまま）。見ていない端末の図まで読ませない
    shots_sp, shots_pc = ("".join(shot_html(f"guide-{dev}-{key}.webp", title, screen_parts(legend, dev)) for key, title, legend in GUIDE_SCREENS)
                          for dev in ("sp", "pc"))
    shots = "".join(f'<details class="more" data-dev="{dev}" open><summary>{label}</summary><div class="more-body">{html_}</div></details>'
                    for dev, label, html_ in (("sp", "スマホの画面", shots_sp), ("pc", "パソコンの画面", shots_pc)) if html_)
    parts = ('<ul class="parts"><li><b>ホーム</b>最近の調査と全体の集計を表示します。記録のある項目だけを集計します</li>'
             '<li><b>サイドバー</b>トピックを新しい順に並べます。パソコンでは常に表示し、スマホでは左上のボタンで表示します。左端の色の帯は終了理由の分類です</li>'
             '<li><b>トピック詳細</b>サイドバーで選択したトピックの記録と文書です</li></ul>')

    def more(summary: str, body: str) -> str:
        return f'<details class="more"><summary>{summary}</summary><div class="more-body">{body}</div></details>'

    # 段は SKILL.md の「流れ」の 0〜4 と同じ番号と順にする。あとで SKILL.md を読む人が対応を取れるように

    flow = "".join(f"<li><div class=\"flow-step\">{esc(step)}。<span class=\"to\">{esc(item)}</span></div></li>" for step, item in (
        ("調査する疑問と、回答に必要な論点を3〜6個決定します。論点は「定番の手法は何か」「どこで失敗するか」のように、疑問を分割した小さな設問です", "調査の論点"),
        ("その分野の用語・人物・媒体を探索し、地図（map.md）に記録します。ここまでを0周目と呼びます", "文書の map.md"),
        ("引用・リンク・著者を追跡して原文を保存し、地図に追記します。一巡を1周と数えます", "周回数・原文・取得元"),
        ("各周の終了時に、継続か終了かを判断します。全論点に原文が付く、新規の資料が出現しなくなる、などの条件で終了します", "終了理由"),
        ("原文の抜き書きと、解説付きの詳細レポートを作成して提出し、結果が感覚と合致したかを依頼者に確認します", "文書・ユーザーの反応")))
    ops_sp = ("<li>サイドバーは、左上のボタンを押すか、本文を右へスワイプすると表示されます。左へスワイプするか、暗転した本文を押すと閉じます</li>"
              "<li>サイドバー上部の検索欄は、題名・疑問・用語・人物・媒体を対象に検索します。ひらがなやローマ字でも一致します</li>"
              "<li>サイドバーのページは、サイドバー表示中の右端の帯にある、× の下のボタンで送ります。サイドバーを上下にスワイプしても送れます（上へスワイプで次のページ）。番号を押すと直接入力できます</li>"
              "<li>画面の最上部で下へ引くと、記録を再読み込みします</li>"
              "<li>文書はトピック詳細の枠内に表示されます。画面上部の戻るボタンでトピック詳細へ戻ります</li>")
    ops_pc = ("<li>サイドバー右端のつまみをドラッグすると幅を調整でき、押すと折り畳みます</li>"
              "<li>サイドバーのページは、サイドバー下端のボタンか、サイドバーの上でのホイール操作で送ります。番号を押すと直接入力できます</li>"
              "<li>サイドバー上部のロゴを押すと、ホームへ移動します</li>"
              "<li>配信した画面（<code>--serve</code>）を Chrome か Edge で開くと、右上の入れるボタンでアプリとして入れられます。タスクバーやスタートメニューから、ブラウザを開かずに起動できます</li>")
    # 両方の端末に共通の操作
    ops_both = ("<li>文書を開いたら、画面上部の戻るボタンの隣から印刷や PDF 保存ができます。根拠の引用は開いた状態で印刷されます</li>"
                + ("<li>右上の吹き出しのボタンから、作者へ感想・要望を送れます。送るのは書いた内容とバージョン・ブラウザの種類だけです</li>" if feedback_form() else ""))
    ops_sp += ops_both
    ops_pc += ops_both
    phone = ("<ol><li>PC で <code>dashboard.py --serve</code> を実行します。合言葉付きの URL が表示されます</li>"
             "<li>PC とスマホに Tailscale（自分の機器同士だけを接続する VPN）を導入して同じアカウントで接続し、PC で <code>tailscale serve --bg 8765</code> を実行します</li>"
             "<li>スマホで <code>https://&lt;PC の名前&gt;.&lt;tailnet&gt;.ts.net/?k=&lt;合言葉&gt;</code> を開きます</li>"
             "<li>右上の入れるボタン（下向きの矢印）を押し、表示された手順でホーム画面に追加すると、ロゴのアイコンから起動できます</li></ol>"
             "<p>配信用の窓口は PC 内部（127.0.0.1）でのみ待ち受け、Tailscale が自分の機器にだけ中継します。"
             "合言葉は <code>IMOZURU_SERVE_TOKEN</code> で固定できます。固定しないと起動ごとに変化し、ホーム画面のアイコンから開けなくなります。</p>")
    claims = '<ul class="claims">' + "".join(f"<li>{status_chip(st)}<span>{esc(text)}</span></li>" for st, text in (
        ("根拠あり", "論点に原文の場所が付いています。"), ("一部のみ", "論点の一部にのみ原文が付いています。"),
        ("根拠なし", "探索したものの、原文が付いていません。"), ("未確認", "抜き書きが未作成のトピックで、地図の論点にまだ印がありません。"))) + "</ul>"
    counts = (f"<ul><li>トピック: 調査の保存先（既定 <code>~/research</code>）直下のフォルダ1つを1件と数えます</li>"
              f"<li>原文: <code>sources/</code> のファイルを、拡張子を除いた名前で集計します（PDF とその文字起こしは1本）</li>"
              f"<li>周回数: <code>log.md</code> の「N周目」の見出しと検索の記録から集計します。0周目（地図作成）は含みません。{n}件中 {with_rounds}件に記録があります</li>"
              f"<li>取得元: <code>map.md</code> の原文の表の URL を、媒体ごとに集計します。ホームには上位{SHOWN_HOSTS}件を表示します。{n}件中 {with_hosts}件に記録があります</li>"
              f"<li>検索と取得: <code>queries.jsonl</code> と <code>fetch-log.jsonl</code> から集計します。{fetch}</li>"
              f"<li>終了理由は <code>--runs</code> で指定した台帳、<code>digest.json</code>、<code>extracts.json</code> の順に探します。{n}件中 {with_reason}件に記録があります。ユーザーの反応は台帳から読み取ります。</li>"
              "<li>台帳記載の周回数・原文数が集計値と異なる場合のみ、括弧で台帳の値を併記します</li>"
              "<li>「記録なし」は、0 と区別するための表示です</li></ul>")
    return sentence_lines(f"""<h2><span lang="en">imozuru</span> 調査記録とは</h2>
<p class="lead">題名を選んで開きます。古い調査は「調査を検索」から。抜き書きで「前後を読む」を選ぶと、引用の前後が開きます。</p>
<div class="card"><h3>調査の手順</h3>
<p>それぞれの手順で残る記録と、画面上の表示名を示します。</p>
<ol class="flow" start="0">{flow}</ol></div>
<div class="card"><h3>画面構成</h3>
{shots or parts}
{more("スマホでの操作", f"<ul>{ops_sp}</ul>")}
{more("パソコンでの操作", f"<ul>{ops_pc}</ul>")}</div>
<div class="card"><h3>スマホでの閲覧</h3>
<p>PC で配信した画面を、スマホのブラウザで閲覧できます。</p>
{more("手順", phone)}</div>
<div class="card"><h3>分類と状態</h3>
{more("終了理由の分類", f'<p>終了理由に含まれる語から分類を推定します。上の行ほど優先します。「6/6に原文」のように全件そろった記録は、期限や取得の制約がなければ「論点充足」に分類します。元の文は各調査の「調査の記録」で読めます。</p><div class="tablewrap"><table><thead><tr><th>分類</th><th>意味</th><th>判定語</th></tr></thead><tbody>{rules}</tbody></table></div>')}
{more("調査の論点の状態", "<p>トピック詳細の「調査の論点」で、各論点の先頭に付く印です。</p>" + claims)}</div>
<div class="card"><h3>集計方法</h3>
<p>数値はすべて、各トピックのフォルダの記録から機械的に集計しています。</p>
{more("項目別の集計方法", counts)}</div>""")


def home_html(topics: list[dict]) -> str:
    out = ['<section class="home">',
           '<div class="card tally"><h1 class="plate-name"><span lang="en">imozuru</span> 調査記録</h1>']
    if not topics:
        out.append('<p>調査はまだありません。調査ごとにフォルダを作り、map.md を置いてください。</p></div></section>')
        return "\n".join(out)

    single = len(topics) == 1
    if not single:
        total = sum(t["sources"] for t in topics)
        out.append(f'<dl><div><dt>トピック</dt><dd><b>{len(topics)}</b>件</dd></div>'
                   f'<div><dt>原文</dt><dd><b>{total}</b>本</dd></div></dl>')
    out.append('<div class="recent-head"><h2>最近の調査</h2>'
               '<button type="button" id="find-topics" hidden>調査を検索</button></div><ul class="recent">')
    for t in topics[:5]:
        info = [t["date"], f'原文 {t["sources"]}本']
        if t["claims"]:
            info.append(f'論点 {len(t["claims"])}件')
        if single and t["rounds"] is not None:
            info.append(f'{t["rounds"]} 周')
        out.append(f'<li><a href="#t-{esc(t["slug"])}"><strong>{esc(title_of(t))}</strong>'
                   f'<span>{esc(" · ".join(filter(None, info)))}</span></a></li>')
    out.append('</ul>')
    if single:
        study = topics[0]
        if study["claims"]:
            out.append(claim_list(study["claims"][:3]))
        for name, label in study["docs"]:
            if name in {"report.html", "digest.html"}:
                path = esc(study["slug"] + "/" + name)
                out.append(f'<div class="docs"><a href="{path}" data-doc="{path}">{esc(label)}を読む</a></div>')
                break
        if study["reason"]:
            expanded = "" if study["claims"] else " open"
            out.append(f'<details class="record"{expanded}><summary>終了理由</summary>'
                       f'<p>{esc(study["reason"])}</p></details>')
    out.append('</div>')

    reasons = Counter(t["reason_class"] for t in topics if t["reason_class"] != "記録欠落")
    if not single and reasons:
        out.extend(['<div class="card"><h2>終了理由</h2>',
                    bars(reasons.most_common(), head="分類", unit="件", colors=REASON_COLOR), '</div>'])
    hosts = Counter(h for t in topics for h in t["hosts"]).most_common()
    if hosts:
        out.extend(['<div class="card"><h2>取得元</h2>',
                    bars(hosts[:SHOWN_HOSTS], cls="src", head="媒体", unit="本")])
        if len(hosts) > SHOWN_HOSTS:
            out.append(f'<details class="more"><summary>ほか {len(hosts) - SHOWN_HOSTS} 媒体</summary><div class="more-body">'
                       + bars(hosts[SHOWN_HOSTS:], cls="src", head="媒体", unit="本") + "</div></details>")
        out.append('</div>')
    rounds = Counter(t["rounds"] for t in topics if t["rounds"] is not None)
    if not single and rounds:
        out.extend(['<div class="card"><h2>周回数</h2>',
                    bars([(f"{n} 周", count) for n, count in sorted(rounds.items())], head="周", unit="件"),
                    '</div>'])
    out.append("</section>")
    return "\n".join(out)

def chevron(d: str) -> str:
    """ページ送りの矢印。d は SVG の線の形"""
    return (f'<svg viewBox="0 0 24 24" width="18" height="18" aria-hidden="true" fill="none" stroke="currentColor" '
            f'stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="{d}"/></svg>')


FIND_HTML = ('<label class="find"><svg class="lens" viewBox="0 0 24 24" width="16" height="16" aria-hidden="true" fill="none" '
             'stroke="currentColor" stroke-width="2" stroke-linecap="round"><circle cx="11" cy="11" r="6.5"/><path d="M16 16l4.5 4.5"/></svg>'
             '<input type="search" id="find" placeholder="トピック・用語・人・媒体" aria-label="サイドバーを検索" autocomplete="off" '
             'enterkeyhint="search" spellcheck="false">'
             f'<button type="button" class="clear" aria-label="検索語を消す">{chevron("M7 7l10 10M17 7L7 17")}</button></label>')


FIND_NONE = ('<div class="find-none" hidden><p>該当する調査はありません</p>'
             '<button type="button">検索語を消す</button></div>')


def pager_html(kind: str) -> str:
    """一覧のページ送り。PC は一覧の底に横並び（‹ 2 / 4 ›）、スマホは開いた一覧の右の細い帯に、
    × の下へ縦に並べる。番号は押すと打ち込める。中身はスクリプトが入れる"""
    prev, nxt = ("M15 6l-6 6 6 6", "M9 6l6 6-6 6") if kind == "pc" else ("M6 15l6-6 6 6", "M6 9l6 6 6-6")
    sep = '<span class="t">/ <span class="pg-t">1</span></span>' if kind == "pc" else '<span class="rule"></span><span class="t pg-t">1</span>'
    return (f'<nav class="pager {kind}" aria-label="サイドバーのページ"><button type="button" data-step="-1" aria-label="前のページ">{chevron(prev)}</button>'
            '<input class="pg-n" type="text" inputmode="numeric" aria-label="ページ番号" value="1" autocomplete="off">'
            f'{sep}<button type="button" data-step="1" aria-label="次のページ">{chevron(nxt)}</button></nav>')


def install_html() -> str:
    """アプリとして入れる帯と、入れ方の手順の小窓。どちらもスクリプトが窓口で開いたときだけ出す（hidden で書いておく）。
    手順はブラウザごとに書き、スクリプトが見ている端末の組だけを残す。Chrome と Edge の項目の名前は版で変わるので、名前は書きすぎない"""
    steps = {
        "ios": "<ol class=\"how\"><li>Safari の共有ボタン（四角から上向きの矢印）を押します</li><li>「ホーム画面に追加」を選び、「追加」を押します</li></ol>",
        "android": "<ol class=\"how\"><li>Chrome の右上のメニュー（︙）を押します</li><li>「アプリをインストール」か「ホーム画面に追加」を選びます</li></ol>",
        "chromium": ("<ol class=\"how\"><li>アドレスバーの右端にあるインストールのアイコンを押すか、ブラウザのメニューからアプリのインストールの項目を選びます</li>"
                     "<li>見当たらない場合は、30秒ほどこの画面を操作してから、もう一度右上の入れるボタンを押します</li></ol>"),
        "safari": "<ol class=\"how\"><li>メニューバーの「ファイル」を開きます</li><li>「Dock に追加」を選びます</li></ol>",
        "firefox": "<p>Firefox はアプリとしての追加に対応していません。Chrome か Edge でこの画面を開くと入れられます。</p>",
    }
    plats = "".join(f'<div data-plat="{k}">{v}</div>' for k, v in steps.items())
    return (f'<section class="inst-bar" id="inst-bar" aria-labelledby="inst-h" hidden><span class="ic">{INSTALL_ICON}</span>'
            '<div class="tx"><h2 id="inst-h">アプリとして入れる</h2><p>アイコンから、ブラウザを開かずに起動できます</p></div>'
            f'<button class="btn pri go" type="button">入れる</button><button class="x" type="button" aria-label="この案内を閉じる">{CLOSE_ICON}</button></section>'
            '<dialog class="dlg" id="inst-dlg" aria-labelledby="inst-dh"><div class="in"><h2 id="inst-dh">アプリとして入れる</h2>'
            '<p class="lead">入れると、ホーム画面やタスクバーのアイコンから、この調査記録をすぐに開けます。合言葉の入力は要りません。</p>'
            f'{plats}<div class="acts"><button class="btn" type="button" data-close>閉じる</button></div>'
            f'<button class="x" type="button" aria-label="閉じる" data-close>{CLOSE_ICON}</button></div></dialog>')


def feedback_html(form: dict) -> str:
    """感想・要望を送る小窓。フォームの送り先へ別のタブで直接送る（このページの CSP の form-action で、送り先をそのフォームだけに絞る）。
    送るものを小窓の中に書いておく。調査の題や中身、ページの URL は送らない"""
    kinds = "".join(f'<label><input type="radio" name="{form["kind"]}" value="{k}" required><span>{k}</span></label>' for k in FEEDBACK_KINDS)
    rating = ("<fieldset><legend>評価<small>任意・5 が最高</small></legend><div class=\"chips\">"
              + "".join(f'<label><input type="radio" name="{form["rating"]}" value="{n}"><span>{n}</span></label>' for n in range(1, 6))
              + "</div></fieldset>") if "rating" in form else ""
    version = imozuru_version()
    hidden = (f'<input type="hidden" name="{form["version"]}" value="{esc(version)}">' if "version" in form else "") + \
             (f'<input type="hidden" name="{form["env"]}" value="" data-env>' if "env" in form else "")
    return ('<dialog class="dlg" id="fb-dlg" aria-labelledby="fb-h"><div class="in"><h2 id="fb-h">感想・要望を送る</h2>'
            '<p class="lead">imozuru の作者に届きます。不具合の報告、ほしい機能、使ってみた感想をお寄せください。</p>'
            f'<form method="post" action="{esc(form["action"])}" target="_blank" rel="noopener noreferrer">'
            f'<fieldset><legend>種類</legend><div class="chips">{kinds}</div></fieldset>{rating}'
            '<label class="lbl" for="fb-body">内容</label><textarea id="fb-body" name="' + form["body"] + '" required maxlength="4000"></textarea>'
            f'{hidden}<p class="what">送るのは、ここに書いた内容と、imozuru のバージョン（{esc(version)}）・ブラウザの種類だけです。調査の題や中身は送りません。'
            '送ると、Google フォームの受付画面が別のタブで開きます。</p>'
            '<div class="acts"><button class="btn" type="button" data-close>取消</button><button class="btn pri" type="submit">送る</button></div></form>'
            '<div class="done" role="status"><p>受付の画面を別のタブで開きました。そこに「回答を記録しました」と出ていれば届いています。ありがとうございます。</p>'
            '<div class="acts"><button class="btn pri" type="button" data-close>閉じる</button></div></div>'
            f'<button class="x" type="button" aria-label="閉じる" data-close>{CLOSE_ICON}</button></div></dialog>')


def render(topics: list[dict], root: Path, served: bool = False) -> str:
    """served は窓口（--serve）から返すとき。アプリとして入れる指定（manifest）を付ける。ファイルに書き出すページは入れられないので付けない"""
    form = feedback_form()
    try:
        logo = (LOGO_LIGHT if LOGO_LIGHT.is_file() else LOGO).read_text(encoding="utf-8")
        logo = logo.replace("<svg ", '<svg role="img" aria-label="imozuru" ', 1)
    except OSError:
        logo = '<span class="ttl">imozuru</span>'  # 公開版の外で動かしたときなど、ロゴが無ければ文字で出す
    # 検索の索引は項目ごとの属性に持たせる。data-s は題名の側（問い・slug・日付・理由・媒体のホスト）、
    # data-w は map.md の用語・人・媒体の箇条（当たったときに項目の下へ何で当たったかを出す）。map.md の文は他人が書いたものなので必ず esc を通す
    items = "".join(
        f'<li data-s="{esc(" ".join([t["slug"], title_of(t), t["question"], t["date"], t["reason_class"], *sorted(set(t["hosts"]))]))}" '
        f'data-w="{esc(json.dumps(t.get("words", []), ensure_ascii=False))}" data-r="{esc(t.get("reading", ""))}">'
        f'<a class="{reason_cls(t)}" href="#t-{esc(t["slug"])}"><span class="q">{esc(title_of(t))}</span>'
        f'<span class="m">{esc(t["date"] or "日付なし")}<span class="chip {reason_cls(t)}">'
        f'{esc(t["reason_class"])}</span></span></a></li>' for t in topics)
    # 選んでいる調査を一覧で示す。開いている札（スクリプトが動くときは印 .on、動かないときは :target）を :has() で一覧へ伝える
    current = "".join(f'body:not(.js) .layout:has(#t-{t["slug"]}:target) aside a[href="#t-{t["slug"]}"],'
                      f'body.js .layout:has(#t-{t["slug"]}.on) aside a[data-href="#t-{t["slug"]}"]'
                      "{background:color-mix(in oklch,var(--glass) 9%,transparent)}" for t in topics if SLUG.fullmatch(t["slug"]))
    body = [f'<header><button class="menu" type="button" aria-controls="side" aria-expanded="false" aria-label="サイドバー"><span></span></button>'
            f'{pager_html("sp")}</header>',

            '<div class="tools">'
            f'<button class="tbtn inst" id="inst" type="button" hidden aria-haspopup="dialog" aria-label="アプリとして入れる" data-tip="アプリとして入れる">{INSTALL_ICON}</button>'
            + (f'<button class="tbtn fb" id="fb" type="button" aria-haspopup="dialog" aria-label="感想・要望を送る" data-tip="感想・要望を送る">{FEEDBACK_ICON}</button>' if form else "")
            + f'<a class="tbtn help" href="#guide" aria-label="ヘルプ" data-tip="ヘルプ">{HELP_ICON}</a></div>',


            f'<a class="imz-hud dochud" href="#" aria-label="このトピックの記録へ戻る">{HUD_ICON}</a>',
            f'<button class="imz-hud docprint" type="button" aria-label="この文書を PDF で保存（印刷）">{PRINT_ICON}</button>', PTR_ICON,
            '<div class="layout">',

            f'<div class="side" id="side"><div class="side-in" id="side-content"><div class="brand"><a class="home-link" href="#" aria-label="ホームへ">{logo}</a>{FIND_HTML}</div>'
            f'<aside><ol>{items}</ol>{FIND_NONE}<p class="sr" id="find-n" aria-live="polite"></p></aside></div>'
            f'{pager_html("pc")}<button class="grip" type="button" aria-controls="side-content" aria-expanded="true" aria-label="サイドバー"></button></div>',
            '<button class="shade" type="button" aria-label="サイドバーを閉じる" tabindex="-1"></button><div class="frame" aria-hidden="true"></div>',
            '<main><div class="view">', home_html(topics), *[topic_html(t) for t in topics],
            f'<section class="topic guide" id="guide">{guide_html(topics)}</section>',
            '<section class="docview" id="docview" aria-label="文書"><iframe title="文書"></iframe></section>',
            "</div></main></div>", install_html(), feedback_html(form) if form else ""]
    # スクリプトは中身のハッシュで許可する。'unsafe-inline' にすると、調査の記録から紛れ込んだ文字列も動きうる
    hashes = " ".join("'sha256-" + base64.b64encode(hashlib.sha256(js.encode()).digest()).decode() + "'" for js in (SIDE_JS, FEATURE_JS))
    # フォームの送り先は感想のフォームだけに絞る（form-action は default-src を引き継がないので、書かないと全部の宛先へ送れる）。
    image_sources = "data: 'self'" if served else "data:"
    csp = (f"default-src 'none'; style-src 'unsafe-inline'; img-src {image_sources}; "
           f"frame-src 'self' file:; script-src {hashes}; form-action {'https://docs.google.com' if form else chr(39) + 'none' + chr(39)}"
           + ("; manifest-src 'self'" if served else ""))
    icon_link = ""
    if ICON.is_file():
        icon_url = ICON.name if served else "data:image/png;base64," + base64.b64encode(ICON.read_bytes()).decode("ascii")
        icon_link = f'<link rel="apple-touch-icon" href="{icon_url}">'
    if served:
        icon_link += '<link rel="manifest" href="manifest.webmanifest" crossorigin="use-credentials">'
    return f"""<!doctype html>
<html lang="ja"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1,viewport-fit=cover">
<meta http-equiv="Content-Security-Policy" content="{csp}">
<title>imozuru 調査記録</title>{skin.HEAD_META}{icon_link}
<style>{CSS}{hud_css("dark")}:root{{--bar:{THEME["bar"]};--src:{THEME["src"]};--r1:{THEME["r1"]};--r2:{THEME["r2"]};--r3:{THEME["r3"]};--r4:{THEME["r4"]};--p-r1:{THEME["p-r1"]};--p-r2:{THEME["p-r2"]};--p-r3:{THEME["p-r3"]};--p-r4:{THEME["p-r4"]};--p-bar:{THEME["p-bar"]};--p-src:{THEME["p-src"]};--head:{THEME["head"]},"Hiragino Mincho ProN","Yu Mincho",serif}}{current}</style></head>
<body>
{chr(10).join(body)}
<script>{SIDE_JS}</script>
<script>{FEATURE_JS}</script>
</body></html>
"""


if __name__ == "__main__":
    sys.stdout.reconfigure(errors="replace")
    sys.exit(main())

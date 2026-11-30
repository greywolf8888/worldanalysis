"""Pure, bounded discovery projections. No network, browser, credentials or writes.

Inputs must be actually observed HTML; a public entry is not a transfer receipt.
Restricted pay-entry queries stay connector-private and must not enter reports.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from html.parser import HTMLParser
import re
from urllib.parse import parse_qsl, urljoin, urlsplit, urlunsplit

_SITE_HOSTS = frozenset(("wangzjk.com", "www.wangzjk.com"))
_VOID = frozenset("area base br col embed hr img input link meta param source track wbr".split())
_BLOCK = frozenset("article section main div p li ul ol dl dt dd table tr td th blockquote h1 h2 h3 h4 h5 h6 header footer br hr".split())
_ARTICLE_PATH = re.compile(r"/([1-9][0-9]{0,23})[.]html")
_SHARE_PATH = re.compile(r"/s/([A-Za-z0-9_-]{3,128})/?")
_TEXT_SHARE = re.compile(r"(?<![A-Za-z0-9:/?=&%])https?://pan[.]baidu[.]com/s/[A-Za-z0-9_-]{3,128}(?:[?][^\s<>\"'，。；）)]+)?")
_CODE = re.compile(r"(?:提取码|提取代码|访问码|网盘密码|(?<!解压)(?<!压缩)(?<!登录)(?<!登陆)密码)\s*[:：=]?\s*([A-Za-z0-9]{4})(?![A-Za-z0-9])", re.I)
_CARD_CLASSES = frozenset(("posts-item", "post-item", "post-card", "entry-card", "archive-item", "post", "entry"))
_CONTENT_CLASSES = frozenset(("entry-content", "article-content", "post-content", "single-content", "post-body", "article-body"))
_EXCLUDED_CLASSES = frozenset(("sidebar", "widget", "widgets", "related", "relates", "recommend", "recommendations", "recommended", "advertisement", "advert", "ads", "ad", "banner", "swiper", "swiper-container", "swiper-wrapper", "site-header", "site-footer", "post-navigation", "post-nav", "menu", "navbar", "skeleton", "placeholder", "comments", "comment-list", "post-comments", "author-box"))


@dataclass(eq=False)
class _Node:
    tag: str
    attrs: dict[str, str] = field(default_factory=dict)
    children: list = field(default_factory=list)
    parent: _Node | None = None


class _Document(HTMLParser):
    def __init__(self, html):
        super().__init__(convert_charrefs=True)
        if not isinstance(html, str):
            raise TypeError("HTML must be observed text")
        if len(html.encode("utf-8")) > 8 * 1024 * 1024:
            raise ValueError("HTML_BUDGET_EXCEEDED")
        self.root = _Node("document")
        self.stack = [self.root]
        self.nodes = 0
        self.feed(html)
        self.close()

    def handle_starttag(self, tag, attrs):
        self.nodes += 1
        if self.nodes > 100000 or len(self.stack) > 256:
            raise ValueError("HTML_STRUCTURE_BUDGET_EXCEEDED")
        allowed = {"class", "id", "href", "role", "rel", "aria-label", "aria-hidden", "hidden", "style", "title", "data-clipboard-tag", "data-clipboard-text"}
        attributes = {key: value or "" for key, value in attrs if key in allowed}
        names = [key for key, _ in attrs if key in allowed]
        if len(names) != len(set(names)):
            attributes["hidden"] = ""  # Duplicate identity attributes are ambiguous.
        node = _Node(tag, attributes, parent=self.stack[-1])
        self.stack[-1].children.append(node)
        if tag not in _VOID:
            self.stack.append(node)

    def handle_startendtag(self, tag, attrs):
        self.handle_starttag(tag, attrs)
        if tag not in _VOID:
            self.handle_endtag(tag)

    def handle_endtag(self, tag):
        for index in range(len(self.stack) - 1, 0, -1):
            if self.stack[index].tag == tag:
                del self.stack[index:]
                return

    def handle_data(self, data):
        self.stack[-1].children.append(data)


def _classes(node):
    return set(node.attrs.get("class", "").lower().split())


def _pagination_context(node):
    while node:
        classes = _classes(node)
        label = node.attrs.get("aria-label", "").lower()
        if classes.intersection({"pagination", "paging", "pagenavi", "page-numbers", "ajaxpager", "load-more", "ajax-load-more"}) or "pagination" in label or "分页" in label:
            return True
        node = node.parent
    return False


def _excluded(node):
    if node.tag in {"script", "style", "noscript", "template", "svg", "aside", "footer"}:
        return True
    if node.tag == "nav" and not _pagination_context(node):
        return True
    if "hidden" in node.attrs or node.attrs.get("aria-hidden", "").lower() == "true":
        return True
    style = re.sub(r"\s+", "", node.attrs.get("style", "").lower())
    if "display:none" in style or "visibility:hidden" in style:
        return True
    role = node.attrs.get("role", "").lower()
    if role in {"complementary", "banner"} or (role == "navigation" and not _pagination_context(node)):
        return True
    if "tab-pane" in _classes(node) and "active" not in _classes(node):
        return True
    tokens = _classes(node) | {node.attrs.get("id", "").lower()}
    if tokens.intersection(_EXCLUDED_CLASSES):
        return True
    return any(re.search(r"(?:^|[-_])(?:related|relates|recommend|sidebar|advertisement|ads|ad|swiper|skeleton)(?:$|[-_])", token) for token in tokens)


def _walk(node):
    if _excluded(node):
        return
    yield node
    for child in node.children:
        if isinstance(child, _Node):
            yield from _walk(child)


def _raw_text(node):
    if _excluded(node):
        return ""
    parts = []
    for child in node.children:
        if isinstance(child, str):
            parts.append(child)
        else:
            text = _raw_text(child)
            parts.append(("\n" + text + "\n") if child.tag in _BLOCK else text)
    return "".join(parts)


def _text(node):
    return re.sub(r"\s+", " ", _raw_text(node)).strip()


def _split_url(href, base):
    if not isinstance(href, str) or not href or len(href) > 8192 or any(ord(c) < 32 or ord(c) == 127 for c in href) or "\\" in href:
        return None
    try:
        result = urlsplit(urljoin(base, href.strip()))
        if result.username is not None or result.password is not None:
            return None
        _ = result.port
        return result
    except ValueError:
        return None


def _site_url(href, base):
    parsed = _split_url(href, base)
    if not parsed or parsed.scheme != "https" or parsed.hostname not in _SITE_HOSTS or parsed.port not in (None, 443):
        return None
    return urlunsplit(("https", parsed.hostname, parsed.path or "/", parsed.query, ""))


def _required_site(url):
    result = _site_url(url, url)
    if result is None:
        raise ValueError("SITE_URL_NOT_AUTHORIZED")
    return result


def _article_url(href, base):
    result = _site_url(href, base)
    if not result:
        return None
    parsed = urlsplit(result)
    match = _ARTICLE_PATH.fullmatch(parsed.path)
    if not match:
        return None
    # Only tracking variants are discarded; signed/login URLs are never converted
    # into an apparently public article by deleting their credentials.
    for key, _ in parse_qsl(parsed.query, keep_blank_values=True):
        if not key.lower().startswith("utm_") and key.lower() not in {"from", "ref", "spm"}:
            return None
    return match.group(1), urlunsplit(("https", parsed.hostname, parsed.path, "", ""))


def _share_url(href, base):
    parsed = _split_url(href, base)
    if not parsed or parsed.hostname != "pan.baidu.com" or parsed.scheme not in {"https", "http"} or parsed.port not in (None, 443 if parsed.scheme == "https" else 80):
        return None
    match = _SHARE_PATH.fullmatch(parsed.path)
    if not match:
        return None
    pairs = parse_qsl(parsed.query, keep_blank_values=True)
    if any(key.lower() in {"token", "cookie", "password", "sign", "access_token", "bdstoken"} for key, _ in pairs):
        return None
    passwords = [value for key, value in pairs if key.lower() == "pwd"]
    code = passwords[0] if len(passwords) == 1 and re.fullmatch(r"[A-Za-z0-9]{4}", passwords[0]) else None
    return {"url": "https://pan.baidu.com/s/" + match.group(1), "url_code": code, "code_conflict": bool(passwords) and code is None}


def _category_values(node, base):
    categories = []
    for candidate in _walk(node):
        if candidate.tag != "a":
            continue
        url = _site_url(candidate.attrs.get("href"), base)
        if not url:
            continue
        path = urlsplit(url).path
        rel = set(candidate.attrs.get("rel", "").lower().split())
        ancestor = candidate
        marked = False
        while ancestor is not None and ancestor is not node.parent:
            if _classes(ancestor).intersection({"item-tags", "post-categories", "cat-links", "entry-category", "post-category", "meta-category"}):
                marked = True
            ancestor = ancestor.parent
        if rel.intersection({"category"}) or marked or path.startswith(("/category/", "/archives/category/")):
            value = _text(candidate)
            if value and len(value) <= 100 and value not in categories:
                categories.append(value)
    return categories


def _card(node):
    return node.tag in {"article", "posts"} or bool(_classes(node).intersection(_CARD_CLASSES))


def _heading_anchor(anchor, card):
    current = anchor.parent
    while current is not None and current is not card.parent:
        if current.tag in {"h1", "h2", "h3", "h4"} or _classes(current).intersection({"item-heading", "post-title", "entry-title"}):
            return True
        current = current.parent
    return False


def _page_number(url):
    parsed = urlsplit(url)
    match = re.search(r"/page/([1-9][0-9]*)/?$", parsed.path)
    if match:
        return int(match.group(1))
    values = [value for key, value in parse_qsl(parsed.query) if key == "paged"]
    return int(values[0]) if len(values) == 1 and values[0].isdigit() else 1


def _next_page(href, base):
    result = _site_url(href, base)
    if not result:
        return None
    parsed, origin = urlsplit(result), urlsplit(base)
    if _ARTICLE_PATH.fullmatch(parsed.path):
        return None
    path_page = re.fullmatch(r"(?P<prefix>/(?:category/[^?#]+?/|tag/[^?#]+?/)?)(?:page/(?P<page>[1-9][0-9]*)/?)", parsed.path)
    base_prefix = re.sub(r"/page/[1-9][0-9]*/?$", "/", origin.path)
    if path_page:
        if parsed.query or path_page.group("prefix").rstrip("/") != base_prefix.rstrip("/"):
            return None
        return result if int(path_page.group("page")) > _page_number(base) else None
    pairs = parse_qsl(parsed.query, keep_blank_values=True)
    paged = [value for key, value in pairs if key == "paged"]
    if parsed.path == origin.path and len(paged) == 1 and paged[0].isdigit() and int(paged[0]) > _page_number(base) and all(key == "paged" or key == "cat" and value.isdigit() for key, value in pairs):
        return result
    return None


def parse_listing(html, base_url):
    """Return only article-card identities and observed forward pagination hrefs."""
    base = _required_site(base_url)
    document = _Document(html).root
    nodes = list(_walk(document))
    cards = [node for node in nodes if _card(node)]
    # Conservative fallback: recognized main content and actual heading links.
    if not cards:
        cards = [node for node in nodes if node.tag == "main" or node.attrs.get("id") in {"main", "content"} or "posts-row" in _classes(node)]
    articles, positions = [], {}
    for card in cards:
        candidates = []
        for anchor in _walk(card):
            if anchor.tag != "a":
                continue
            identity = _article_url(anchor.attrs.get("href"), base)
            if not identity:
                continue
            title = _text(anchor) or anchor.attrs.get("title", "").strip()
            heading = _heading_anchor(anchor, card)
            if not title or title in {"阅读更多", "阅读全文", "查看全文", "详情", "下载"} or (not _card(card) and not heading):
                continue
            candidates.append((0 if heading else 1, identity, title))
        candidates.sort(key=lambda item: item[0])
        headings = [item for item in candidates if item[0] == 0]
        candidates = headings if headings else candidates[:1]
        values = _category_values(card, base)
        for _, (article_id, url), title in candidates:
            if article_id in positions:
                existing = articles[positions[article_id]]
                existing["categories"] = list(dict.fromkeys(existing["categories"] + values))
                continue
            positions[article_id] = len(articles)
            articles.append({"article_id": article_id, "url": url, "title": title, "categories": values})
    pages = []
    for node in nodes:
        if node.tag not in {"a", "link"}:
            continue
        rel = node.attrs.get("rel", "").lower().split()
        if "next" not in rel and not _pagination_context(node):
            continue
        page = _next_page(node.attrs.get("href"), base)
        if page and page not in pages:
            pages.append(page)
    return {"articles": articles, "next_pages": pages}


def _body(document):
    nodes = list(_walk(document))
    articles = [node for node in nodes if node.tag == "article"]
    if articles:
        outer = next((node for node in articles if any(child.tag == "h1" for child in _walk(node))), articles[0])
    else:
        outer = next((node for node in nodes if node.tag == "main"), None)
    if articles:
        # Real download modules may be siblings of entry-content within article.
        # Related/comments/sidebar areas are still pruned independently.
        return outer, outer
    contents = [node for node in _walk(outer or document) if _classes(node).intersection(_CONTENT_CLASSES) or node.attrs.get("id") in {"post-content", "article-content"}]
    if contents:
        return contents[0], outer or contents[0]
    return outer, outer


def _share_projection(body, base):
    chunks, occurrences = [], []
    size = 0

    def append(text):
        nonlocal size
        chunks.append(text); size += len(text)

    def visit(node, in_share=False):
        if _excluded(node):
            return
        if node.tag in _BLOCK:
            append("\n")
        share = _share_url(node.attrs.get("href"), base) if node.tag == "a" else None
        if node.attrs.get("data-clipboard-tag", "").strip() in {"百度网盘", "百度云盘"}:
            clipboard = _share_url(node.attrs.get("data-clipboard-text"), base)
            if clipboard:
                if share and share != clipboard:
                    # Contradictory button targets are not a usable source.
                    share = None
                else:
                    share = clipboard
        if share:
            occurrences.append({**share, "offset": size})
        for child in node.children:
            if isinstance(child, str):
                if not (in_share or share):
                    for match in _TEXT_SHARE.finditer(child):
                        direct = _share_url(match.group(), base)
                        if direct:
                            occurrences.append({**direct, "offset": size + match.start()})
                append(child)
            else:
                visit(child, in_share or bool(share))
        if node.tag in _BLOCK:
            append("\n")

    visit(body)
    text = "".join(chunks)
    by_line = {}
    for occurrence in occurrences:
        start = text.rfind("\n", 0, occurrence["offset"]) + 1
        end = text.find("\n", occurrence["offset"])
        if end < 0:
            end = len(text)
        by_line.setdefault((start, end), []).append(occurrence)
    for (start, end), members in by_line.items():
        codes = list(_CODE.finditer(text, start, end))
        # A code-only immediately following line is public nearby evidence, but
        # never scan arbitrary following paragraphs for an unrelated password.
        if not codes and len(members) == 1:
            following = re.match(r"\s*([^\n]+)", text[end:])
            if following and len(following.group(1).strip()) <= 80:
                candidate = following.group(1).strip()
                match = _CODE.fullmatch(candidate)
                if match:
                    codes = [match]
        if len(members) == 1:
            nearby = [match.group(1) for match in codes] if len(codes) == 1 and end - start <= 1000 else []
            member = members[0]
            if nearby:
                if member["url_code"] and member["url_code"] != nearby[0]:
                    member["code_conflict"] = True
                elif not member["code_conflict"]:
                    member["url_code"] = nearby[0]
            elif len(codes) > 1:
                member["code_conflict"] = True
        elif len(codes) == len(members):
            # Multiple shares on one line require exactly one explicit code after
            # every link and before the next link. Otherwise do not guess.
            bounds = [member["offset"] for member in members] + [end]
            pairs = [[match.group(1) for match in codes if left <= match.start() < right] for left, right in zip(bounds, bounds[1:])]
            if all(len(pair) == 1 for pair in pairs):
                for member, pair in zip(members, pairs):
                    if member["url_code"] and member["url_code"] != pair[0]:
                        member["code_conflict"] = True
                    elif not member["code_conflict"]:
                        member["url_code"] = pair[0]
    collected = {}
    for member in occurrences:
        value = collected.setdefault(member["url"], {"codes": set(), "conflict": False})
        if member["url_code"]:
            value["codes"].add(member["url_code"])
        value["conflict"] |= member["code_conflict"]
    result = []
    for url, value in collected.items():
        item = {"url": url}
        if len(value["codes"]) == 1 and not value["conflict"]:
            item["code"] = next(iter(value["codes"]))
        result.append(item)
    return result


def parse_article(html, article_url):
    """Project visible, actually authorized body entries; never fetch pay routes."""
    identity = _article_url(article_url, article_url)
    if not identity:
        raise ValueError("ARTICLE_URL_NOT_AUTHORIZED")
    article_id, url = identity
    document = _Document(html).root
    body, outer = _body(document)
    title_nodes = [node for node in _walk(outer or document) if node.tag == "h1"]
    if not title_nodes:
        title_nodes = [node for node in _walk(document) if node.tag == "title"]
    title = _text(title_nodes[0]) if title_nodes else ""
    result = {"article_id": article_id, "url": url, "title": title, "categories": _category_values(outer, url) if outer else [], "pay_entries": [], "shares": [], "access_state": "unknown", "reason": "未识别文章正文；不从导航或推荐区推断入口"}
    if body is None:
        return result
    for node in _walk(body):
        if node.tag != "a":
            continue
        pay = _site_url(node.attrs.get("href"), url)
        if not pay:
            continue
        parsed = urlsplit(pay)
        if re.fullmatch(r"/pay-download/" + re.escape(article_id) + r"/?", parsed.path) and pay not in result["pay_entries"]:
            result["pay_entries"].append(pay)
    result["shares"] = _share_projection(body, url)
    text = _text(body)
    if re.search(r"请.{0,8}(?:完成|通过).{0,8}(?:人机验证|验证码)|访问过于频繁|Just a moment", text, re.I):
        result.update(access_state="blocked", reason="正文出现访问验证或限流；停止自动操作")
    elif re.search(r"请先登[录陆]|登[录陆]后.{0,10}(?:下载|查看|阅读|可见)|登[录陆](?:即可|才能).{0,8}(?:下载|查看|阅读)", text):
        result.update(access_state="needs_login", reason="正文下载或阅读区要求正常登录授权")
    elif re.search(r"(?:购买|付费|支付)后.{0,10}(?:下载|查看|阅读)|(?:仅限|限)(?:VIP|SVIP|会员).{0,10}(?:下载|查看|阅读)|(?:此|该)(?:资源|内容|文章).{0,16}(?:需要|仅限|限).{0,12}(?:付费|购买|VIP|会员)", text, re.I):
        result.update(access_state="needs_access", reason="正文明确需要购买或会员权限；仅能通过正常授权页面继续")
    elif result["shares"]:
        result.update(access_state="public", reason="当前可见正文已有公开分享；不代表分享可访问或已转存")
    elif result["pay_entries"]:
        result.update(access_state="public", reason="正文仅公开正常下载入口；须打开实际页面核对授权，不猜测其响应")
    else:
        result["reason"] = "已识别正文但未见可用下载入口；不从广告或历史记录补造链接"
    if result["access_state"] in {"blocked", "needs_login", "needs_access"}:
        result["shares"] = []  # HTML presence must not bypass an explicit access gate.
    return result


_TOPICS = {
    "AI与自动化": ("AI", "人工智能", "大模型", "智能体", "自动化", "工作流", "n8n", "Dify", "Coze", "扣子", "提示词", "ChatGPT", "ComfyUI", "AIGC", "Midjourney", "RPA", "数字人"),
    "短视频与自媒体": ("短视频", "自媒体", "抖音", "快手", "视频号", "小红书", "拍摄", "剪辑", "起号", "爆款选题", "涨粉", "口播"),
    "电商与带货": ("电商", "带货", "淘宝", "天猫", "拼多多", "闲鱼", "跨境", "亚马逊", "Temu", "TikTok小店", "Shopify", "独立站", "无货源", "选品", "橱窗", "店铺", "抖店", "小店", "京东", "淘客"),
    "私域与营销": ("私域", "营销", "获客", "引流", "社群", "朋友圈", "成交", "裂变", "销售", "微信", "公众号"),
    "技能与软件": ("软件", "工具", "编程", "Python", "Excel", "PPT", "Photoshop", "办公", "设计", "剪映", "数据分析", "操作系统", "建站", "开发", "技能"),
}


def _keyword_in(keyword, text):
    keyword, text = keyword.casefold(), re.sub(r"\s+", "", text).casefold()
    if re.fullmatch(r"[a-z0-9]+", keyword):
        return re.search(r"(?<![a-z0-9])" + re.escape(keyword) + r"(?![a-z0-9])", text) is not None
    return keyword in text


_FOLDERS = {name: prefix + "_" + name for prefix, name in zip(("01", "02", "03", "04", "05"), _TOPICS)}
_PENDING_FOLDER = "99_综合与待分类"


def classify(title, categories):
    """Classify observed title/category facts only; ambiguous topics stay pending."""
    if not isinstance(title, str) or not isinstance(categories, (list, tuple)) or any(not isinstance(value, str) for value in categories):
        raise TypeError("Observed title and category strings required")
    # Specific destination/use takes precedence over an incidental AI modifier.
    commerce = ("淘宝", "天猫", "拼多多", "闲鱼", "TikTok小店", "抖店", "电商", "带货", "Shopify", "Temu")
    purpose = [word for word in commerce if _keyword_in(word, title)]
    if purpose:
        return {"folder": _FOLDERS["电商与带货"], "reason": "主用途为电商或带货：" + "、".join(purpose)}
    compact = re.sub(r"\s+", "", title)
    if "短剧" in compact:
        return {"folder":_FOLDERS["短视频与自媒体"],"reason":"主用途为短剧内容创作，AI为制作方法"}
    if re.search(r"微付费|暗价团|投放|拉新",compact):
        return {"folder":_FOLDERS["私域与营销"],"reason":"主用途为付费推广投放及营销投产优化"}
    if ("公众号" in compact and re.search(r"贴图|图文|爆文|流量主|赞赏",compact)) or "今日头条" in compact:
        return {"folder":_FOLDERS["短视频与自媒体"],"reason":"主用途为公众号/头条内容生产与流量收益，AI作为制作方法"}
    if re.search(r"Rhino|KeyShot|NURBS|SubD|Procreate|Github|GitHub|Cursor|编程|建模|插画|渲染",compact,re.I):
        return {"folder":_FOLDERS["技能与软件"],"reason":"主用途为软件开发、建模渲染或创意技能教学"}
    if re.search(r"(?:公众号|小红书|抖音|快手|视频号|自媒体|短视频).{0,18}(?:起号|运营|涨粉|账号)|(?:起号|运营).{0,18}(?:公众号|小红书|抖音|快手|视频号)", compact):
        return {"folder": _FOLDERS["短视频与自媒体"], "reason": "主用途为内容账号起号或运营，AI仅为方法修饰"}
    scored = []
    for folder, keywords in _TOPICS.items():
        category_hits = [word for word in keywords if any(_keyword_in(word, category) for category in categories)]
        title_hits = [word for word in keywords if _keyword_in(word, title)]
        score = 8 * len(category_hits) + len(title_hits)
        scored.append((score, folder, category_hits, title_hits))
    scored.sort(key=lambda item: -item[0])
    best = scored[0]
    if not best[0]:
        return {"folder": _PENDING_FOLDER, "reason": "文章标题及站点分类没有明确主题证据"}
    if scored[1][0] == best[0]:
        tied = [item[1] for item in scored if item[0] == best[0]]
        return {"folder": _PENDING_FOLDER, "reason": "主题证据并列，需复核：" + "、".join(tied)}
    evidence = "分类：" + "、".join(best[2]) if best[2] else "标题：" + "、".join(best[3])
    return {"folder": _FOLDERS[best[1]], "reason": evidence}

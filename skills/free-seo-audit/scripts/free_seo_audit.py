"""SEO-аудит страницы и домена. Страницу читает сам, на PR-CY тратит 1–2 лимита."""
import argparse
import gzip
import re
import urllib.error
import urllib.parse
import urllib.request
from html.parser import HTMLParser

from prcy_free import Prcy, PrcyError, cli

AGENT = "Mozilla/5.0 (compatible; prcy-free-skills)"


class Page(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.title, self.meta, self.canonical, self.headings = "", {}, "", []
        self.images = self.no_alt = self.words = 0
        self.open, self.skip = None, 0

    def handle_starttag(self, tag, attrs):
        attrs = {name: value or "" for name, value in attrs}
        if tag in ("script", "style", "noscript", "svg"):
            self.skip += 1
        elif tag == "title" and not self.title and not self.skip:
            self.open = "title"
        elif re.fullmatch("h[1-3]", tag):
            self.open = tag
            self.headings.append([tag, ""])
        elif tag == "meta" and attrs.get("name"):
            self.meta[attrs["name"].lower()] = attrs.get("content", "")
        elif tag == "link" and "canonical" in attrs.get("rel", "").lower().split():
            self.canonical = attrs.get("href", "")
        elif tag == "img":
            self.images += 1
            self.no_alt += "alt" not in attrs

    def handle_endtag(self, tag):
        if tag in ("script", "style", "noscript", "svg"):
            self.skip = max(self.skip - 1, 0)
        elif tag == self.open:
            self.open = None

    def handle_data(self, data):
        if self.skip:
            return
        if self.open == "title":
            self.title += data
            return
        if self.open:
            self.headings[-1][1] += data
        self.words += len(re.findall(r"\w+", data))


def ascii_url(url):
    parts = urllib.parse.urlsplit(url if "://" in url else "https://" + url)
    if parts.scheme not in ("http", "https") or not parts.hostname:
        raise PrcyError("Нужен адрес страницы, например https://example.com/page/")
    host = parts.hostname.encode("idna").decode() + (f":{parts.port}" if parts.port else "")
    path = urllib.parse.quote(parts.path or "/", safe="/%:@!$&'()*+,;=~-._")
    query = urllib.parse.quote(parts.query, safe="=&%/:@!$'()*+,;~-._?")
    return urllib.parse.urlunsplit((parts.scheme, host, path, query, ""))


def fetch(url):
    request = urllib.request.Request(url, headers={"User-Agent": AGENT, "Accept-Encoding": "gzip"})
    try:
        response = urllib.request.urlopen(request, timeout=30)
    except urllib.error.HTTPError as error:
        response = error
    except (urllib.error.URLError, TimeoutError, ConnectionError) as error:
        return None, url, {}, str(error)
    with response:
        raw = response.read(5_000_000)
        if response.headers.get("Content-Encoding") == "gzip":
            raw = gzip.decompress(raw)
        charset = response.headers.get_content_charset()
        if not charset:
            found = re.search(rb"charset=[\"']?([\w-]+)", raw[:3000])
            charset = found.group(1).decode() if found else "utf-8"
        try:
            text = raw.decode(charset, "replace")
        except LookupError:
            text = raw.decode("utf-8", "replace")
        return response.status, response.url, response.headers, text


def squeeze(text):
    return " ".join(text.split())


def show_page(url):
    status, final, headers, text = fetch(url)
    if status is None:
        print(f"Страница не открылась: {text}")
        return final
    print(f"Страница: код {status}, {final}" + (" (был редирект)" if final != url else ""))
    page = Page()
    page.feed(text)
    title, description = squeeze(page.title), squeeze(page.meta.get("description", ""))
    print(f"  title ({len(title)}): {title or 'нет'}")
    print(f"  description ({len(description)}): {description or 'нет'}")
    h1 = [squeeze(value) for tag, value in page.headings if tag == "h1"]
    print(f"  h1 ({len(h1)}): {' | '.join(h1) or 'нет'}")
    robots = "; ".join(filter(None, (
        page.meta.get("robots"), page.meta.get("yandex"), page.meta.get("googlebot"), headers.get("X-Robots-Tag"),
    )))
    print(f"  запрет индексации: {'ЕСТЬ, ' + robots if re.search('noindex|none', robots, re.I) else 'не найден'}")
    canonical = urllib.parse.urljoin(final, page.canonical) if page.canonical else ""
    print(f"  canonical: {canonical or 'нет'}" + (" (другой адрес)" if canonical and canonical != final else ""))
    print(f"  слов в HTML: {page.words}, картинок: {page.images}, без атрибута alt: {page.no_alt}")
    for tag, value in [heading for heading in page.headings if heading[0] != "h1"][:25]:
        print(f"  {tag}: {squeeze(value)}")
    if page.words < 100:
        print("  Текста в HTML мало: страница может собираться скриптами. Проверьте её в браузере.")
    return final


def show_robots(url):
    root = "{0.scheme}://{0.netloc}".format(urllib.parse.urlsplit(url))
    status, _, _, text = fetch(root + "/robots.txt")
    print(f"robots.txt: код {status or 'нет ответа'}")
    if status == 200 and "<html" not in text[:500].lower():
        lines = [line.strip() for line in text.splitlines() if line.strip() and not line.strip().startswith("#")]
        maps = [line for line in lines if line.lower().startswith("sitemap:")]
        print("  " + ("; ".join(maps[:3]) if maps else "ссылки на sitemap нет"))
        if any(re.fullmatch(r"(?i)disallow:\s*/", line) for line in lines):
            print("  Есть правило «Disallow: /». Проверьте, для какого робота оно написано.")


def show_domain(prcy, domain):
    tests = prcy.run("trust", {"domain": domain})
    names = {
        "yandexIndex": "страниц в индексе Яндекса", "googleIndex": "страниц в индексе Google",
        "whoisCreationDate": "домен создан", "certValidTo": "SSL действует до",
        "yandexSafeBrowsing": "Яндекс считает сайт безопасным", "googleSafeBrowsing": "Google считает сайт безопасным",
        "roskomnadzorDomainForbidden": "домен в реестре Роскомнадзора", "roskomnadzorIpForbidden": "IP в реестре Роскомнадзора",
        "publicStatisticsVisitsMonthly": "посещений в месяц, оценка",
    }
    print("Домен:")
    for test in tests.values():
        for field, title in names.items():
            value = (test.get("results") or {}).get(field)
            if value is None:
                continue
            value = {True: "да", False: "нет"}[value] if isinstance(value, bool) else value
            if field in ("whoisCreationDate", "certValidTo"):
                value = str(value)[:10]
            old = f" (данные от {test['updated'][:10]})" if test.get("isExpired") else ""
            print(f"  {title}: {value}{old}")


def show_serp(prcy, keyword, engine, region):
    tests = prcy.run("checkKeywords", {
        "engine": engine, "keywords": [keyword], "language": "ru", "device": "desktop", "region": region, "top": 10,
    })
    if "checkKeywordsSerpsTool" not in tests:
        print("Выдача не пришла. Повторите запуск позже.")
        return
    print(f"Топ-10 {'Яндекса' if engine == 'yandexLive' else 'Google'} по запросу «{keyword}»:")
    for number, row in enumerate(tests["checkKeywordsSerpsTool"]["results"]["checkKeywordsSerps"][0]["serp"][:10], 1):
        print(f"  {number}. {row.get('title') or ''} | {row['url']}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("url")
    parser.add_argument("--keyword", help="главный запрос страницы, добавит топ-10 выдачи за 1 лимит")
    parser.add_argument("--engine", choices=["yandex", "google"], default="yandex")
    parser.add_argument("--region", type=int, help="код региона, по умолчанию Россия")
    parser.add_argument("--no-domain", action="store_true", help="не проверять домен, сэкономит 1 лимит")
    parser.add_argument("--max", type=float, default=2, help="сколько лимитов можно потратить")
    args = parser.parse_args()
    url = ascii_url(args.url)
    final = show_page(url)
    show_robots(final)
    if args.no_domain and not args.keyword:
        return
    prcy = Prcy(args.max)
    try:
        if args.keyword:
            engine = "yandexLive" if args.engine == "yandex" else "google"
            show_serp(prcy, args.keyword, engine, args.region or (225 if args.engine == "yandex" else 2643))
        if not args.no_domain:
            show_domain(prcy, urllib.parse.urlsplit(final).hostname.removeprefix("www."))
    finally:
        print(prcy.report())


if __name__ == "__main__":
    cli(main)

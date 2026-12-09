#!/usr/bin/env python3
"""Weekly Saint Petersburg digest bot for Telegram channels (v2).

Features:
- Collects fresh posts (with real photo URLs) from 22 verified public SPb
  Telegram channels + Peterburg2 RSS + Google News RSS + Bing Web Search RSS.
- Runs 4 specialized Gemini category passes (festivals, gastro/soft openings,
  theatre, deals) + 1 weekend overview pass for magazine-grade depth.
- Publishes each section to Telegram with a real photo album (sendMediaGroup /
  sendPhoto via multipart upload) + clean Telegram HTML post.
- Zero third-party dependencies (Python 3.12 stdlib only).

Environment variables (loaded from .env next to this script if present):
  TG_BOT_TOKEN    Telegram Bot API token from @BotFather
  TG_CHAT_ID      Target channel ID (e.g. -1001234567890) or @username
  GEMINI_API_KEY  Google AI Studio API key
  GEMINI_MODELS   Comma-separated model fallback list
                  (default: gemini-3.5-flash-lite,gemini-4-hydrogen,gemini-3.1-flash-lite)
"""

from __future__ import annotations

import argparse
import concurrent.futures
import datetime as dt
import email.utils
import html
import json
import logging
import os
import pathlib
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
import xml.etree.ElementTree as ET
from zoneinfo import ZoneInfo

MSK = ZoneInfo("Europe/Moscow")
UA = "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0 Safari/537.36"

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s: %(message)s",
)
log = logging.getLogger("spb-digest")

# (handle, label, categories) — 44 verified public SPb Telegram channels
TG_CHANNELS: list[tuple[str, str, tuple[str, ...]]] = [
    # Gastro, soft openings, coffee & foodhalls
    ("sysoevfmspb", "СысоевFM в Петербурге — тех. открытия, бары, спешлы", ("gastro", "deals")),
    ("chtogdeestvpeterburge", "Что Где Есть в Петербурге — гастрогид и открытия Собака.ru", ("gastro", "deals")),
    ("newinspb", "Новые рестораны, кафе и кофейни СПб", ("gastro",)),
    ("spb_rest", "В Питере есть — новинки кафе, баров и ресторанов СПб", ("gastro",)),
    ("restoclub", "Restoclub Петербург — обзоры, спешлы и гастрособытия", ("gastro",)),
    ("vkusonomikapeterburg", "ВКУСОНОМИКА • Петербург — открытия и поп-апы", ("gastro",)),
    ("pitercoffee", "питер.кофе — спешелти-кофейни и каппинги СПб", ("gastro",)),
    ("vokzal_1853_official", "Vokzal 1853 — корнеры, маркеты и события", ("gastro", "festivals")),
    ("vomskmrkt", "Василеостровский рынок — поп-апы и маркеты", ("gastro", "festivals")),
    ("v_poiskax_chuda", "Кофе и билеты в Петербурге", ("gastro", "festivals")),
    ("sobaka_ru", "Собака.ru — открытия, культура, события СПб", ("gastro", "festivals", "deals")),
    # City events, spaces, markets, concerts, vinyl & exhibitions
    ("kudagospb", "KudaGo СПб — афиша, фестивали, акции", ("festivals", "deals")),
    ("sevcableport", "Севкабель Порт", ("festivals", "deals")),
    ("newhollandsp", "Новая Голландия", ("festivals", "deals")),
    ("brusnitsyn_spb", "Культурный квартал Брусницын", ("festivals", "gastro", "deals")),
    ("elaginpark", "Елагин остров — ЦПКиО им. Кирова", ("festivals", "deals")),
    ("flagshtock", "Пространство Флагшток", ("festivals", "deals")),
    ("spbmanege", "ЦВЗ «Манеж» — главные выставки СПб", ("festivals",)),
    ("thirdplaceru", "Third Place — выставки, перформансы и кино на Литейном", ("festivals",)),
    ("marketmum", "Маркет у Моря — дизайн-маркет в Севкабеле", ("festivals",)),
    ("spb_conc", "Фестивали и концерты в Питере", ("festivals",)),
    ("korobka_vinyla", "Коробка винила — музыкальные лекции, вечеринки и релизы", ("festivals",)),
    ("paperpaper_ru", "Бумага — новости и события Петербурга", ("festivals", "gastro", "deals")),
    ("fontankaspb", "Фонтанка SPB Online", ("festivals", "deals")),
    ("spb_kuda", "Куда сходить в СПб", ("festivals", "deals")),
    ("afishadaily", "Афиша Daily — культура и события", ("festivals", "theatre")),
    # Museums
    ("hermitage_museum", "Государственный Эрмитаж", ("festivals", "deals")),
    ("rusmuseum", "Русский музей", ("festivals", "deals")),
    ("erarta_museum", "Музей Эрарта", ("festivals", "theatre")),
    # Theatres & cinema
    ("bdtspb", "БДТ им. Товстоногова", ("theatre",)),
    ("alexandrinsky", "Александринский театр", ("theatre",)),
    ("mdt_dodin", "МДТ – Театр Европы", ("theatre",)),
    ("lensovet_theatre", "Театр им. Ленсовета", ("theatre",)),
    ("pkteatr", "Театр на Садовой (Приют комедианта)", ("theatre",)),
    ("nvdmyttr", "Невидимый театр", ("theatre",)),
    ("mariinsky", "Мариинский театр", ("theatre",)),
    ("mikhailovskytheatre", "Михайловский театр", ("theatre",)),
    ("karlssonhaus", "Театр Karlsson Haus", ("theatre",)),
    ("avrora_cinema_spb", "Кинотеатр «Аврора» — премьеры и спецпоказы", ("festivals", "deals")),
    ("outcinema", "Out Cinema — авторское и фестивальное кино", ("festivals",)),
    # Deals & free events
    ("gorbilet", "Горбилет Петербург — скидки, подборки и акции", ("deals", "festivals")),
    ("rsdbonus", "КультГуру — промокоды и льготные билеты в театры СПб", ("deals", "theatre")),
    ("ekpcard", "Единая карта петербуржца — скидки и бесплатные сеансы", ("deals",)),
    ("afishapeterburga", "Афиша бесплатных событий Петербурга", ("deals", "festivals")),
]

RUSSIAN_MONTHS_NOM = [
    "", "январь", "февраль", "март", "апрель", "май", "июнь",
    "июль", "август", "сентябрь", "октябрь", "ноябрь", "декабрь",
]
RUSSIAN_MONTHS_GEN = [
    "", "января", "февраля", "марта", "апреля", "мая", "июня",
    "июля", "августа", "сентября", "октября", "ноября", "декабря",
]


def load_dotenv(env_path: pathlib.Path) -> None:
    if not env_path.exists():
        return
    for raw_line in env_path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        os.environ.setdefault(k.strip(), v.strip().strip('"').strip("'"))


def http_get_bytes(url: str, timeout: int = 12) -> tuple[bytes, str]:
    req = urllib.request.Request(
        url,
        headers={"User-Agent": UA, "Accept-Language": "ru-RU,ru;q=0.9"},
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        ctype = resp.headers.get("Content-Type", "")
        return resp.read(), ctype


def http_get(url: str, timeout: int = 12) -> str:
    data, _ = http_get_bytes(url, timeout=timeout)
    return data.decode("utf-8", errors="ignore")


def strip_html(fragment: str) -> str:
    text = re.sub(r"<br\s*/?>", "\n", fragment, flags=re.IGNORECASE)
    text = re.sub(r"</p\s*>", "\n", text, flags=re.IGNORECASE)
    text = re.sub(r"<[^>]+>", "", text)
    text = html.unescape(text)
    text = re.sub(r"[ \t]+", " ", text)
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()


def fetch_telegram_channel(
    handle: str, label: str, cats: tuple[str, ...], cutoff: dt.datetime
) -> list[dict]:
    url = f"https://t.me/s/{handle}"
    try:
        page = http_get(url, timeout=9)
    except Exception as exc:
        log.warning("TG fetch failed for @%s: %s", handle, exc)
        return []

    blocks = page.split('<div class="tgme_widget_message_wrap')
    posts: list[dict] = []
    for blk in blocks[1:]:
        post_m = re.search(r'data-post="([^"]+)"', blk)
        time_m = re.search(r'datetime="([^"]+)"', blk)
        text_m = re.search(
            r'<div class="tgme_widget_message_text[^"]*"[^>]*>(.*?)</div>',
            blk,
            re.DOTALL,
        )
        if not text_m:
            continue
        post_id = post_m.group(1) if post_m else handle
        post_url = f"https://t.me/{post_id}"
        date_str = ""
        if time_m:
            try:
                ts = dt.datetime.fromisoformat(time_m.group(1).replace("Z", "+00:00"))
                if ts < cutoff:
                    continue
                date_str = ts.astimezone(MSK).strftime("%Y-%m-%d")
            except ValueError:
                pass
        clean = strip_html(text_m.group(1))
        if len(clean) < 25 or "ownership on the blockchain" in clean:
            continue
        if len(clean) > 520:
            clean = clean[:520].rstrip() + "…"
        photo_m = re.search(
            r"tgme_widget_message_photo_wrap[^>]+background-image:url\(['\"]?(https://[^'\")]+)",
            blk,
        )
        photo_url = photo_m.group(1) if photo_m else None
        posts.append(
            {
                "source": f"TG @{handle} ({label})",
                "categories": cats,
                "date": date_str,
                "text": clean,
                "url": post_url,
                "photo_url": photo_url,
            }
        )

    selected = posts[-6:]
    if selected:
        log.info("TG @%s: %d fresh posts (%d with photo)", handle, len(selected), sum(1 for p in selected if p["photo_url"]))
    return selected


def fetch_rss_items(
    source_name: str,
    url: str,
    cats: tuple[str, ...],
    cutoff: dt.datetime | None = None,
    limit: int = 15,
) -> list[dict]:
    try:
        xml_text = http_get(url, timeout=10)
        root = ET.fromstring(xml_text)
    except Exception as exc:
        log.warning("RSS fetch failed for %s: %s", source_name, exc)
        return []

    out: list[dict] = []
    for item in root.findall(".//item"):
        title = (item.findtext("title") or "").strip()
        link = (item.findtext("link") or "").strip()
        pub_raw = (item.findtext("pubDate") or "").strip()
        desc = strip_html(item.findtext("description") or "")
        date_str = ""
        if pub_raw:
            try:
                ts = email.utils.parsedate_to_datetime(pub_raw)
                if ts.tzinfo is None:
                    ts = ts.replace(tzinfo=dt.timezone.utc)
                if cutoff and ts < cutoff:
                    continue
                date_str = ts.astimezone(MSK).strftime("%Y-%m-%d")
            except Exception:
                pass
        if not title:
            continue
        if len(desc) > 260:
            desc = desc[:260].rstrip() + "…"
        text = title
        if desc and desc != title and "Google News" not in desc:
            text += f" — {desc}"
        enclosure = item.find("enclosure")
        photo_url = None
        if enclosure is not None and (enclosure.attrib.get("type", "").startswith("image/")):
            photo_url = enclosure.attrib.get("url")
        out.append(
            {
                "source": source_name,
                "categories": cats,
                "date": date_str,
                "text": text,
                "url": link,
                "photo_url": photo_url,
            }
        )
        if len(out) >= limit:
            break
    if out:
        log.info("Feed %s: %d items", source_name, len(out))
    return out


def collect_all(now_msk: dt.datetime) -> tuple[dict[str, list[dict]], dict[str, str]]:
    """Collect sources grouped by category plus a photo_id -> url registry."""
    cutoff_tg = now_msk - dt.timedelta(days=18)
    cutoff_rss = now_msk - dt.timedelta(days=22)
    month_nom = RUSSIAN_MONTHS_NOM[now_msk.month]
    year = now_msk.year

    gnews_queries = [
        ("GNews: Фестивали и выставки СПб", f"Санкт-Петербург фестиваль маркет ярмарка выставка when:14d", ("festivals",)),
        ("GNews: Технические открытия СПб", 'Санкт-Петербург "техническое открытие" OR "технический режим" ресторан бар кафе when:21d', ("gastro",)),
        ("GNews: Новые рестораны и бары СПб", "Санкт-Петербург открылся новый ресторан бар бистро кофейня when:21d", ("gastro",)),
        ("GNews: Театры и премьеры СПб", "Санкт-Петербург театр премьера спектакль афиша when:14d", ("theatre",)),
        ("GNews: Акции и бесплатный вход СПб", "Санкт-Петербург бесплатный вход музей каток скидки акция when:14d", ("deals",)),
    ]
    bing_queries = [
        ("Bing: Фестивали и маркеты СПб", f"Санкт-Петербург фестивали маркеты ярмарки {month_nom} {year}", ("festivals",)),
        ("Bing: Выставки СПб", f"главные выставки Санкт-Петербург {month_nom} {year}", ("festivals",)),
        ("Bing: Технические открытия СПб", f"Санкт-Петербург техническое открытие ресторан бар {month_nom} {year}", ("gastro",)),
        ("Bing: Новые рестораны СПб", f"новые рестораны и бары Санкт-Петербурга {month_nom} {year} restoclub OR sobaka", ("gastro",)),
        ("Bing: Спектакли и премьеры СПб", f"Санкт-Петербург театр премьеры афиша {month_nom} {year}", ("theatre",)),
        ("Bing: Бесплатные дни и акции СПб", f"Санкт-Петербург бесплатные дни музеи катки скидки {month_nom} {year}", ("deals",)),
    ]

    all_items: list[dict] = []
    with concurrent.futures.ThreadPoolExecutor(max_workers=20) as pool:
        futs = []
        for handle, label, cats in TG_CHANNELS:
            futs.append(pool.submit(fetch_telegram_channel, handle, label, cats, cutoff_tg))
        futs.append(
            pool.submit(
                fetch_rss_items,
                "Peterburg2 RSS",
                "https://peterburg2.ru/rss/",
                ("festivals", "gastro", "theatre", "deals"),
                cutoff_rss,
                25,
            )
        )
        for label, q, cats in gnews_queries:
            u = f"https://news.google.com/rss/search?q={urllib.parse.quote(q)}&hl=ru&gl=RU&ceid=RU:ru"
            futs.append(pool.submit(fetch_rss_items, label, u, cats, cutoff_rss, 14))
        for label, q, cats in bing_queries:
            u = f"https://www.bing.com/search?format=rss&q={urllib.parse.quote(q)}"
            futs.append(pool.submit(fetch_rss_items, label, u, cats, None, 10))

        for fut in futs:
            all_items.extend(fut.result())

    # Assign compact photo IDs
    photo_registry: dict[str, str] = {}
    url_to_pid: dict[str, str] = {}
    for item in all_items:
        purl = item.get("photo_url")
        if purl:
            if purl not in url_to_pid:
                pid = f"P{len(photo_registry) + 1:02d}"
                url_to_pid[purl] = pid
                photo_registry[pid] = purl
            item["photo_id"] = url_to_pid[purl]
        else:
            item["photo_id"] = None

    by_cat: dict[str, list[dict]] = {"festivals": [], "gastro": [], "theatre": [], "deals": []}
    for item in all_items:
        for cat in item["categories"]:
            if cat in by_cat:
                by_cat[cat].append(item)

    log.info(
        "Collected items by cat: festivals=%d, gastro=%d, theatre=%d, deals=%d | photos=%d",
        len(by_cat["festivals"]),
        len(by_cat["gastro"]),
        len(by_cat["theatre"]),
        len(by_cat["deals"]),
        len(photo_registry),
    )
    return by_cat, photo_registry


def format_date_range(now_msk: dt.datetime) -> tuple[str, str]:
    start = now_msk.date()
    end = start + dt.timedelta(days=7)
    if start.month == end.month:
        week_str = f"{start.day}–{end.day} {RUSSIAN_MONTHS_GEN[end.month]} {end.year}"
    else:
        week_str = f"{start.day} {RUSSIAN_MONTHS_GEN[start.month]} – {end.day} {RUSSIAN_MONTHS_GEN[end.month]} {end.year}"
    days_to_sat = (5 - start.weekday()) % 7
    sat = start + dt.timedelta(days=days_to_sat)
    sun = sat + dt.timedelta(days=1)
    if sat.month == sun.month:
        weekend_str = f"{sat.day}–{sun.day} {RUSSIAN_MONTHS_GEN[sun.month]}"
    else:
        weekend_str = f"{sat.day} {RUSSIAN_MONTHS_GEN[sat.month]} – {sun.day} {RUSSIAN_MONTHS_GEN[sun.month]}"
    return week_str, weekend_str


def spb_calendar_hints(now_msk: dt.datetime) -> str:
    """Compute exact recurring SPb free museum/skate days inside the target 7-day window."""
    start = now_msk.date()
    hints: list[str] = []
    for delta in range(8):
        d = start + dt.timedelta(days=delta)
        # Thursday = 3
        if d.weekday() == 3:
            nth = (d.day - 1) // 7 + 1
            d_str = f"{d.day} {RUSSIAN_MONTHS_GEN[d.month]}"
            if nth == 3:
                if d.month in (9, 10, 11, 12, 1, 2, 3, 4):
                    hints.append(
                        f"- {d_str} — 3-й четверг месяца: в Кунсткамере бесплатный вход для всех индивидуальных посетителей (https://www.kunstkamera.ru/); "
                        f"в Эрмитаже бесплатные билеты для студентов, пенсионеров и многодетных (https://tickets.hermitagemuseum.org/); "
                        f"в Русском музее — День пожилого посетителя (https://rusmuseum.ru/)."
                    )
                else:
                    hints.append(
                        f"- {d_str} — 3-й четверг месяца: льготные бесплатные билеты в Эрмитаже (https://tickets.hermitagemuseum.org/) и Русском музее."
                    )
            else:
                hints.append(
                    f"- {d_str} — четверг: в Эрмитаже бесплатный вход для студентов и пенсионеров по онлайн-билету (https://tickets.hermitagemuseum.org/)."
                )
    hints.append("- Эрмитаж: вход бесплатный в любой рабочий день для всех младше 18 лет (по онлайн-билету, https://tickets.hermitagemuseum.org/).")
    if start.month in (11, 12, 1, 2, 3):
        hints.append("- Зимний сезон в СПб: вход в Нижний парк Петергофа зимой бесплатный ежедневно 9:00–18:00 (https://peterhofmuseum.ru/).")
        hints.append("- Зимние катки (проверяй детали в источниках): утренние сеансы за 1 ₽ по пн–ср в «Брусницыне» (https://brusnitsyn.spb.ru/), бесплатные утренние квоты у «Флагштока» (https://flagshtock.ru/katok) и на Елагином острове (https://elaginpark.org/).")
    return "\n".join(hints)


def format_items_for_prompt(items: list[dict], max_chars: int = 46_000) -> str:
    # Sort newest first so every channel's latest posts are always included
    ordered = sorted(items, key=lambda x: x.get("date") or "", reverse=True)
    lines: list[str] = []
    total = 0
    for it in ordered:
        ptag = f" [PHOTO:{it['photo_id']}]" if it.get("photo_id") else ""
        entry = f"[{it['date']} | {it['source']}]{ptag}\n{it['text']}\nURL: {it['url']}"
        if total + len(entry) + 5 > max_chars:
            break
        lines.append(entry)
        total += len(entry) + 5
    return "\n---\n".join(lines)


def call_gemini_json(api_key: str, prompt: str, models: list[str]) -> dict:
    last_err: Exception | None = None
    for model in models:
        url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent?key={api_key}"
        payload = {
            "contents": [{"parts": [{"text": prompt}]}],
            "generationConfig": {
                "temperature": 0.35,
                "maxOutputTokens": 4096,
                "responseMimeType": "application/json",
            },
        }
        body = json.dumps(payload).encode("utf-8")
        for attempt in range(2):
            req = urllib.request.Request(url, data=body, headers={"Content-Type": "application/json"})
            try:
                log.info("Calling %s (attempt %d)…", model, attempt + 1)
                with urllib.request.urlopen(req, timeout=90) as resp:
                    data = json.loads(resp.read().decode("utf-8"))
                parts = (data.get("candidates") or [{}])[0].get("content", {}).get("parts", [])
                text = "".join(p.get("text", "") for p in parts if not p.get("thought")).strip()
                text = re.sub(r"^```(?:json)?\s*", "", text)
                text = re.sub(r"\s*```$", "", text)
                parsed = json.loads(text)
                if not isinstance(parsed, dict) or not parsed.get("html"):
                    raise RuntimeError(f"Invalid JSON structure from {model}")
                return parsed
            except urllib.error.HTTPError as exc:
                err_body = exc.read().decode("utf-8", errors="ignore")[:240]
                log.warning("HTTP %d from %s: %s", exc.code, model, err_body)
                last_err = exc
                if exc.code in (429, 500, 503) and attempt == 0:
                    time.sleep(4)
                    continue
                break
            except Exception as exc:
                log.warning("Error from %s: %s", model, exc)
                last_err = exc
                if attempt == 0:
                    time.sleep(2)
                    continue
                break
    raise RuntimeError(f"All Gemini models failed: {last_err}")


def generate_section(
    api_key: str,
    models: list[str],
    now_msk: dt.datetime,
    section_key: str,
    title: str,
    instructions: str,
    items: list[dict],
    extra_context: str = "",
) -> dict:
    week_str, weekend_str = format_date_range(now_msk)
    sources_blob = format_items_for_prompt(items)
    prompt = f"""Ты — редактор Telegram-канала «Питерский дайджест» о Санкт-Петербурге.
Сегодня: {now_msk.strftime('%Y-%m-%d')}. Целевая неделя: {week_str} (выходные: {weekend_str}).

Собери один раздел дайджеста: {title}

ЗАДАНИЕ РАЗДЕЛА:
{instructions}

ПРАВИЛА:
1. Используй ТОЛЬКО реальные факты, даты, адреса, цены и URL из переданных ниже источников (и календарных подсказок, если есть). Ничего не выдумывай и не бери московские события!
2. Исключай уже прошедшие события (до {now_msk.strftime('%Y-%m-%d')}), криминал и политику.
3. Пиши живо, коротко и понятно, как другу.
4. Поле "html" — готовый текст поста в валидном Telegram HTML (ТОЛЬКО <b>, </b>, <i>, </i>, <a href="URL">текст</a>; никакого Markdown!). Начни с заголовка <b>{title}</b>. Длина "html" — от 1100 до 3200 символов (строго меньше 3700).
5. Поле "photo_ids" — массив из 2–4 кодов фото (например ["P03", "P11", "P18"]), которые отмечены как [PHOTO:P..] у САМЫХ ЯРКИХ событий/мест, реально упомянутых тобой в этом разделе! Выбирай только те ID, которые точно есть в источниках ниже (не выдумывай ID).
6. Верни СТРОГО JSON вида: {{"album_caption": "короткая подпись к фотоальбому до 80 символов", "html": "...", "photo_ids": ["P.."]}}

{extra_context}

ИСТОЧНИКИ:
{sources_blob}
"""
    res = call_gemini_json(api_key, prompt, models)
    log.info("Section '%s' generated: %d chars, photos=%s", section_key, len(res.get("html", "")), res.get("photo_ids"))
    return res


def generate_overview(
    api_key: str,
    models: list[str],
    now_msk: dt.datetime,
    sections: dict[str, dict],
) -> dict:
    week_str, weekend_str = format_date_range(now_msk)
    summary_blob = "\n\n".join(
        f"=== {k.upper()} (photo_ids={v.get('photo_ids')}) ===\n{strip_html(v.get('html', ''))[:1600]}"
        for k, v in sections.items()
    )
    prompt = f"""Ты — редактор Telegram-канала «Питерский дайджест».
Сегодня: {now_msk.strftime('%Y-%m-%d')}. Целевая неделя: {week_str} (выходные: {weekend_str}).

На основе 4 готовых разделов дайджеста ниже напиши открывающий Пост 1:
- Заголовок: <b>🧭 Питерский дайджест: {week_str}</b>
- Короткое живое вступление (2–3 предложения про главные события недели).
- Блок <b>⚡ Готовые маршруты на выходные ({weekend_str})</b>: 3 конкретных, продуманных маршрута (днём + вечером), комбинируя реальные события, выставки, катки, театры и новые заведения из 4 разделов ниже.
- В поле "photo_ids" выбери 3 самых ярких и разных photo_id из тех, что уже встречаются в разделах ниже (для обложки недели).
- Длина "html" — 850–1500 символов, строго валидный Telegram HTML (<b>, <i>, <a>).
- Верни СТРОГО JSON: {{"album_caption": "📸 Главные кадры недели в Петербурге", "html": "...", "photo_ids": ["P.."]}}

ГОТОВЫЕ РАЗДЕЛЫ:
{summary_blob}
"""
    return call_gemini_json(api_key, prompt, models)


def sanitize_tg_html(text: str) -> str:
    text = re.sub(r"^```(?:html)?\s*", "", text.strip())
    text = re.sub(r"\s*```$", "", text.strip())
    text = re.sub(r"<br\s*/?>", "\n", text, flags=re.IGNORECASE)
    text = re.sub(r"</p\s*>", "\n\n", text, flags=re.IGNORECASE)
    text = re.sub(r"<p[^>]*>", "", text, flags=re.IGNORECASE)
    text = re.sub(r"\n{3,}", "\n\n", text)
    text = re.sub(r"\*\*(.+?)\*\*", r"<b>\1</b>", text)
    tokens: list[str] = []

    def _keep(m: re.Match) -> str:
        tokens.append(m.group(0))
        return f"\x00TAG{len(tokens) - 1}\x00"

    allowed = re.compile(r"</?(?:b|i|u|s|code|pre)>|<a\s+href=\"https?://[^\"]+\">|</a>", re.IGNORECASE)
    masked = allowed.sub(_keep, text)
    masked = html.escape(masked, quote=False)
    for idx, tag in enumerate(tokens):
        masked = masked.replace(f"\x00TAG{idx}\x00", tag)
    return masked.strip()


def split_message(text: str, max_len: int = 3850) -> list[str]:
    if len(text) <= max_len:
        return [text]
    chunks: list[str] = []
    cur: list[str] = []
    cur_len = 0
    for para in text.split("\n\n"):
        add = len(para) + (2 if cur else 0)
        if cur_len + add > max_len and cur:
            chunks.append("\n\n".join(cur))
            cur = [para]
            cur_len = len(para)
        else:
            cur.append(para)
            cur_len += add
    if cur:
        chunks.append("\n\n".join(cur))
    return chunks


def download_valid_photos(urls: list[str], max_photos: int = 4) -> list[tuple[str, bytes]]:
    """Download image bytes for Telegram multipart upload, skipping broken/tiny files."""
    seen: set[str] = set()
    result: list[tuple[str, bytes]] = []
    for u in urls:
        if not u or u in seen:
            continue
        seen.add(u)
        try:
            data, ctype = http_get_bytes(u, timeout=12)
            if len(data) < 8_000 or len(data) > 9_500_000:
                continue
            ext = ".jpg"
            if data[:8] == b"\x89PNG\r\n\x1a\n":
                ext = ".png"
            elif data[:2] != b"\xff\xd8" and "image/" not in ctype.lower():
                continue
            result.append((f"photo_{len(result) + 1}{ext}", data))
            if len(result) >= max_photos:
                break
        except Exception as exc:
            log.warning("Photo download skipped (%s): %s", u[:60], exc)
    return result


def tg_multipart_post(bot_token: str, method: str, fields: dict[str, str], files: dict[str, tuple[str, bytes]]) -> dict:
    boundary = f"----SpbDigest{uuid.uuid4().hex}"
    body = bytearray()
    for k, v in fields.items():
        body.extend(f"--{boundary}\r\n".encode())
        body.extend(f'Content-Disposition: form-data; name="{k}"\r\n\r\n'.encode())
        body.extend(v.encode("utf-8"))
        body.extend(b"\r\n")
    for field_name, (filename, data) in files.items():
        ctype = "image/png" if filename.endswith(".png") else "image/jpeg"
        body.extend(f"--{boundary}\r\n".encode())
        body.extend(f'Content-Disposition: form-data; name="{field_name}"; filename="{filename}"\r\n'.encode())
        body.extend(f"Content-Type: {ctype}\r\n\r\n".encode())
        body.extend(data)
        body.extend(b"\r\n")
    body.extend(f"--{boundary}--\r\n".encode())

    url = f"https://api.telegram.org/bot{bot_token}/{method}"
    req = urllib.request.Request(
        url,
        data=bytes(body),
        headers={"Content-Type": f"multipart/form-data; boundary={boundary}"},
    )
    with urllib.request.urlopen(req, timeout=30) as resp:
        return json.loads(resp.read().decode("utf-8"))


def tg_send_text(bot_token: str, chat_id: str, text: str) -> int:
    url = f"https://api.telegram.org/bot{bot_token}/sendMessage"
    for mode in ("HTML", None):
        payload: dict[str, object] = {
            "chat_id": chat_id,
            "text": text if mode == "HTML" else strip_html(text),
            "disable_web_page_preview": True,
        }
        if mode:
            payload["parse_mode"] = mode
        req = urllib.request.Request(
            url,
            data=json.dumps(payload).encode("utf-8"),
            headers={"Content-Type": "application/json"},
        )
        try:
            with urllib.request.urlopen(req, timeout=20) as resp:
                data = json.loads(resp.read().decode("utf-8"))
                if data.get("ok"):
                    return data["result"]["message_id"]
                raise RuntimeError(f"Telegram API error: {data}")
        except urllib.error.HTTPError as exc:
            err = exc.read().decode("utf-8", errors="ignore")
            log.warning("Telegram send (mode=%s) HTTP %d: %s", mode, exc.code, err)
            if mode == "HTML" and exc.code == 400:
                continue
            raise
    raise RuntimeError("Failed to send Telegram text")


def publish_bundle(bot_token: str, chat_id: str, posts: list[dict], dry_run: bool = False) -> list[int]:
    msg_ids: list[int] = []
    for idx, post in enumerate(posts, 1):
        clean_html = sanitize_tg_html(post["html"])
        photo_urls = post.get("photos") or []
        album_caption = sanitize_tg_html(post.get("album_caption") or "")

        if dry_run:
            print(f"\n{'=' * 20} POST {idx} ({len(clean_html)} chars, {len(photo_urls)} photos) {'=' * 20}")
            if photo_urls:
                print("PHOTOS:", photo_urls)
            print(clean_html)
            continue

        downloaded = download_valid_photos(photo_urls, max_photos=4)
        # If text fits inside Telegram's 1024-char media caption, attach it directly!
        embed_text_in_media = bool(downloaded) and len(clean_html) <= 980

        if len(downloaded) >= 2:
            media = []
            files = {}
            for i, (fname, fbytes) in enumerate(downloaded):
                attach_key = f"file{i}"
                files[attach_key] = (fname, fbytes)
                entry: dict[str, object] = {"type": "photo", "media": f"attach://{attach_key}"}
                if i == 0:
                    cap = clean_html if embed_text_in_media else album_caption
                    if cap:
                        entry["caption"] = cap[:1020]
                        entry["parse_mode"] = "HTML"
                media.append(entry)
            try:
                res = tg_multipart_post(
                    bot_token,
                    "sendMediaGroup",
                    {"chat_id": chat_id, "media": json.dumps(media, ensure_ascii=False)},
                    files,
                )
                if res.get("ok"):
                    ids = [m["message_id"] for m in res["result"]]
                    msg_ids.extend(ids)
                    log.info("Published media group %d (%d photos) -> %s", idx, len(downloaded), ids)
                    time.sleep(1.2)
                else:
                    log.warning("sendMediaGroup not ok: %s", res)
                    embed_text_in_media = False
            except Exception as exc:
                log.warning("sendMediaGroup failed for post %d: %s", idx, exc)
                embed_text_in_media = False
        elif len(downloaded) == 1:
            fname, fbytes = downloaded[0]
            cap = clean_html if embed_text_in_media else album_caption
            fields = {"chat_id": chat_id}
            if cap:
                fields["caption"] = cap[:1020]
                fields["parse_mode"] = "HTML"
            try:
                res = tg_multipart_post(bot_token, "sendPhoto", fields, {"photo": (fname, fbytes)})
                if res.get("ok"):
                    mid = res["result"]["message_id"]
                    msg_ids.append(mid)
                    log.info("Published photo %d -> %d", idx, mid)
                    time.sleep(1.2)
                else:
                    embed_text_in_media = False
            except Exception as exc:
                log.warning("sendPhoto failed for post %d: %s", idx, exc)
                embed_text_in_media = False

        if not embed_text_in_media:
            for chunk in split_message(clean_html):
                mid = tg_send_text(bot_token, chat_id, chunk)
                msg_ids.append(mid)
                log.info("Published post %d text -> message_id=%d (%d chars)", idx, mid, len(chunk))
                time.sleep(1.2)

    return msg_ids


def main() -> None:
    parser = argparse.ArgumentParser(description="SPb Weekly Telegram Digest Bot v2")
    parser.add_argument("--dry-run", action="store_true", help="Generate and print without sending to Telegram")
    parser.add_argument("--send-json", type=str, help="Publish pre-rendered JSON bundle of posts with photos")
    args = parser.parse_args()

    script_dir = pathlib.Path(__file__).resolve().parent
    load_dotenv(script_dir / ".env")

    bot_token = os.environ.get("TG_BOT_TOKEN", "").strip()
    chat_id = os.environ.get("TG_CHAT_ID", "").strip()
    api_key = os.environ.get("GEMINI_API_KEY", "").strip()
    models = [
        m.strip()
        for m in os.environ.get(
            "GEMINI_MODELS",
            "gemini-3.5-flash-lite,gemini-4-hydrogen,gemini-3.1-flash-lite",
        ).split(",")
        if m.strip()
    ]

    if not args.dry_run and (not bot_token or not chat_id):
        log.error("TG_BOT_TOKEN and TG_CHAT_ID are required unless --dry-run is set")
        sys.exit(1)

    if args.send_json:
        posts = json.loads(pathlib.Path(args.send_json).read_text(encoding="utf-8"))
        ids = publish_bundle(bot_token, chat_id, posts, dry_run=args.dry_run)
        log.info("Done (--send-json). Published %d messages: %s", len(ids), ids)
        return

    if not api_key:
        log.error("GEMINI_API_KEY is required")
        sys.exit(1)

    now_msk = dt.datetime.now(MSK)
    by_cat, photo_registry = collect_all(now_msk)

    specs = [
        (
            "festivals",
            "🎉 Фестивали, маркеты, выставки и концерты",
            "Отбери 6–8 самых интересных событий недели в Санкт-Петербурге: фестивали, ярмарки, маркеты, громкие выставки, концерты и городские пространства (Севкабель, Новая Голландия, Брусницын, Эрмитаж, Русский музей, Эрарта и др.). Для каждого пункта: название, даты/время, локация, 1–2 предложения почему стоит пойти, цена/бесплатно и ссылка.",
            "",
        ),
        (
            "gastro",
            "🍽 Новые рестораны, бары и технические открытия",
            "Отбери 6–8 самых свежих гастрономических мест Петербурга. В самом начале обязательно выдели технические открытия (soft opening) и самые свежие запуски последних недель, если они есть в источниках (если конкретных soft opening мало — честно отметь это одной строкой). Для каждого места: формат, статус/дата, адрес/район, фишка и кухня, средний чек (если есть) и ссылка.",
            "",
        ),
        (
            "theatre",
            "🎭 Интересные спектакли и премьеры",
            "Отбери 6–8 сильных спектаклей, премьер и сценических событий недели в Петербурге (БДТ, Александринка, Театр на Садовой, Мариинский, Karlsson Haus, Эрарта Сцена и др.). Укажи точную дату и время показа, театр/сцену, 1–2 предложения о чём и почему стоит пойти, ориентир цены (если есть) и ссылку на афишу.",
            "",
        ),
        (
            "deals",
            "💸 Акции, скидки и бесплатные события",
            "Отбери 6–8 реально полезных акций, бесплатных дней в музеях, скидок на катки/кино и бесплатных мероприятий этой недели (обязательно проверь календарные подсказки ниже!). Укажи когда, где, конкретную выгоду/условия и ссылку. В конце добавь курсивом короткое напоминание проверять билеты и режим работы перед выходом.",
            "КАЛЕНДАРНЫЕ ПОДСКАЗКИ ПО САНКТ-ПЕТЕРБУРГУ НА ЭТУ НЕДЕЛЮ:\n" + spb_calendar_hints(now_msk),
        ),
    ]

    generated: dict[str, dict] = {}
    for key, title, instr, extra in specs:
        generated[key] = generate_section(
            api_key, models, now_msk, key, title, instr, by_cat[key], extra_context=extra
        )
        time.sleep(1.5)

    overview = generate_overview(api_key, models, now_msk, generated)

    def resolve_photos(raw_ids: list[str] | None) -> list[str]:
        urls: list[str] = []
        for pid in (raw_ids or []):
            u = photo_registry.get(str(pid).strip())
            if u and u not in urls:
                urls.append(u)
        return urls[:4]

    bundle: list[dict] = [
        {
            "key": "overview",
            "album_caption": overview.get("album_caption") or "📸 Главные кадры недели в Петербурге",
            "html": overview["html"],
            "photos": resolve_photos(overview.get("photo_ids")),
        }
    ]
    for key, title, _, _ in specs:
        sec = generated[key]
        bundle.append(
            {
                "key": key,
                "album_caption": sec.get("album_caption") or title,
                "html": sec["html"],
                "photos": resolve_photos(sec.get("photo_ids")),
            }
        )

    out_file = script_dir / "last_digest.json"
    out_file.write_text(json.dumps(bundle, ensure_ascii=False, indent=2), encoding="utf-8")
    log.info("Saved bundle to %s", out_file)

    ids = publish_bundle(bot_token, chat_id, bundle, dry_run=args.dry_run)
    log.info("Finished! Published %d Telegram messages: %s", len(ids), ids)


if __name__ == "__main__":
    main()

#!/usr/bin/env python3
"""Weekly Saint Petersburg digest bot for Telegram channels.

Collects fresh events, restaurant/bar soft openings, theatre premieres, and
deals from live SPb Telegram channels + RSS feeds, synthesizes a structured
Russian weekly digest via Gemini API, and posts it to a Telegram channel.

Zero third-party dependencies (Python 3.12 stdlib only).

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
import xml.etree.ElementTree as ET
from zoneinfo import ZoneInfo

MSK = ZoneInfo("Europe/Moscow")
UA = "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0 Safari/537.36"

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s: %(message)s",
)
log = logging.getLogger("spb-digest")

# Public SPb Telegram channels grouped by focus
TG_CHANNELS: list[tuple[str, str]] = [
    # Gastro & soft openings
    ("newinspb", "Гастро / новые места и открытия СПб"),
    ("sysoevfm", "Гастро / рестораны и бары (СысоевFM)"),
    ("v_poiskax_chuda", "Гастро и афиша СПб (Кофе и билеты)"),
    ("sobaka_ru", "Собака.ru — открытия, культура, события СПб"),
    # City events, markets, spaces, deals
    ("kudagospb", "Афиша, фестивали и акции СПб (KudaGo)"),
    ("sevcableport", "Севкабель Порт"),
    ("newhollandsp", "Новая Голландия"),
    ("brusnitsyn_spb", "Культурный квартал Брусницын"),
    ("paperpaper_ru", "Бумага — новости и события Петербурга"),
    ("spb_kuda", "Куда сходить в СПб"),
    ("afishadaily", "Афиша Daily — культура и события"),
    # Museums & exhibitions
    ("hermitage_museum", "Государственный Эрмитаж"),
    ("rusmuseum", "Русский музей"),
    ("erarta_museum", "Музей Эрарта"),
    # Theatres
    ("bdtspb", "БДТ им. Товстоногова"),
    ("alexandrinsky", "Александринский театр"),
]

GOOGLE_NEWS_QUERIES: list[tuple[str, str]] = [
    ("Фестивали, маркеты и выставки СПб", "Санкт-Петербург фестиваль маркет ярмарка выставка when:14d"),
    ("Технические открытия ресторанов и баров СПб", 'Санкт-Петербург "техническое открытие" OR "технический режим" ресторан бар кафе when:21d'),
    ("Новые рестораны и бары СПб", "Санкт-Петербург открылся новый ресторан бар бистро кофейня when:21d"),
    ("Спектакли и премьеры театров СПб", "Санкт-Петербург театр премьера спектакль афиша when:14d"),
    ("Акции, скидки и бесплатный вход СПб", "Санкт-Петербург бесплатный вход музей каток скидки акция when:14d"),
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
        k = k.strip()
        v = v.strip().strip('"').strip("'")
        os.environ.setdefault(k, v)


def http_get(url: str, timeout: int = 12) -> str:
    req = urllib.request.Request(url, headers={"User-Agent": UA})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.read().decode("utf-8", errors="ignore")


def strip_html(fragment: str) -> str:
    text = re.sub(r"<br\s*/?>", "\n", fragment, flags=re.IGNORECASE)
    text = re.sub(r"</p\s*>", "\n", text, flags=re.IGNORECASE)
    text = re.sub(r"<[^>]+>", "", text)
    text = html.unescape(text)
    text = re.sub(r"[ \t]+", " ", text)
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()


def fetch_telegram_channel(handle: str, label: str, cutoff: dt.datetime) -> str:
    url = f"https://t.me/s/{handle}"
    try:
        page = http_get(url, timeout=10)
    except Exception as exc:
        log.warning("TG fetch failed for @%s: %s", handle, exc)
        return ""

    blocks = page.split('<div class="tgme_widget_message_wrap')
    items: list[str] = []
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
        if len(clean) < 25:
            continue
        if len(clean) > 480:
            clean = clean[:480].rstrip() + "…"
        items.append(f"[{date_str}] {clean}\nURL: {post_url}")

    if not items:
        return ""
    # Keep up to 10 most recent posts per channel
    selected = items[-10:]
    log.info("TG @%s: %d fresh posts", handle, len(selected))
    return f"=== Telegram @{handle} ({label}) ===\n" + "\n---\n".join(selected)


def fetch_rss(name: str, url: str, cutoff: dt.datetime, limit: int = 18) -> str:
    try:
        xml_text = http_get(url, timeout=12)
        root = ET.fromstring(xml_text)
    except Exception as exc:
        log.warning("RSS fetch failed for %s: %s", name, exc)
        return ""

    items: list[str] = []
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
                if ts < cutoff:
                    continue
                date_str = ts.astimezone(MSK).strftime("%Y-%m-%d")
            except Exception:
                pass
        if not title:
            continue
        if len(desc) > 220:
            desc = desc[:220].rstrip() + "…"
        # Avoid echoing Google News's raw redirect boilerplate in desc
        entry = f"[{date_str}] {title}"
        if desc and desc != title and "Google News" not in desc:
            entry += f" — {desc}"
        if link:
            entry += f"\nURL: {link}"
        items.append(entry)
        if len(items) >= limit:
            break

    if not items:
        return ""
    log.info("RSS %s: %d fresh items", name, len(items))
    return f"=== RSS: {name} ===\n" + "\n---\n".join(items)


def collect_sources(now_msk: dt.datetime) -> str:
    cutoff_tg = now_msk - dt.timedelta(days=16)
    cutoff_rss = now_msk - dt.timedelta(days=21)

    sections: list[str] = []
    with concurrent.futures.ThreadPoolExecutor(max_workers=10) as pool:
        futures = []
        for handle, label in TG_CHANNELS:
            futures.append(pool.submit(fetch_telegram_channel, handle, label, cutoff_tg))
        futures.append(
            pool.submit(fetch_rss, "Peterburg2 (афиша и новости СПб)", "https://peterburg2.ru/rss/", cutoff_rss, 25)
        )
        for label, query in GOOGLE_NEWS_QUERIES:
            rss_url = (
                "https://news.google.com/rss/search?q="
                + urllib.parse.quote(query)
                + "&hl=ru&gl=RU&ceid=RU:ru"
            )
            futures.append(pool.submit(fetch_rss, f"Google News: {label}", rss_url, cutoff_rss, 15))

        for fut in futures:
            res = fut.result()
            if res:
                sections.append(res)

    combined = "\n\n".join(sections)
    # Cap safely so we stay well within token/rate limits on free tier
    max_chars = 75_000
    if len(combined) > max_chars:
        combined = combined[:max_chars]
    log.info("Collected %d sections, %d chars total", len(sections), len(combined))
    return combined


def format_date_range(now_msk: dt.datetime) -> tuple[str, str]:
    start = now_msk.date()
    end = start + dt.timedelta(days=7)
    if start.month == end.month:
        week_str = f"{start.day}–{end.day} {RUSSIAN_MONTHS_GEN[end.month]} {end.year}"
    else:
        week_str = (
            f"{start.day} {RUSSIAN_MONTHS_GEN[start.month]} – "
            f"{end.day} {RUSSIAN_MONTHS_GEN[end.month]} {end.year}"
        )

    # Upcoming Saturday & Sunday within this 7-day window
    days_to_sat = (5 - start.weekday()) % 7
    sat = start + dt.timedelta(days=days_to_sat)
    sun = sat + dt.timedelta(days=1)
    if sat.month == sun.month:
        weekend_str = f"{sat.day}–{sun.day} {RUSSIAN_MONTHS_GEN[sun.month]}"
    else:
        weekend_str = f"{sat.day} {RUSSIAN_MONTHS_GEN[sat.month]} – {sun.day} {RUSSIAN_MONTHS_GEN[sun.month]}"
    return week_str, weekend_str


def build_prompt(now_msk: dt.datetime, sources_text: str) -> str:
    week_str, weekend_str = format_date_range(now_msk)
    today_iso = now_msk.strftime("%Y-%m-%d")
    return f"""Ты — редактор стильного и полезного Telegram-канала «Питерский дайджест» о том, куда сходить в Санкт-Петербурге.

Сегодня: {today_iso}.
Целевая неделя дайджеста: {week_str} (выходные: {weekend_str}).

Твоя задача — на основе ТОЛЬКО свежих материалов ниже собрать живой, полезный и красиво оформленный еженедельный дайджест по Санкт-Петербургу.

КРИТИЧЕСКИЕ ПРАВИЛА:
1. Используй ТОЛЬКО реальные события, открытия, спектакли, адреса, цены и ссылки из переданных ниже источников. Ничего не выдумывай и не домысливай.
2. Отбрасывай новости, не относящиеся к Санкт-Петербургу (например, чисто московские новости из общих каналов), криминал, политику и уже прошедшие события.
3. Пиши живым, понятным русским языком — коротко, без канцелярита и воды, как для друга.
4. Формат вывода — строго валидный Telegram HTML: разрешены ТОЛЬКО теги <b>, </b>, <i>, </i>, <a href="URL">текст</a>. Никакого Markdown (** или # или []()), никаких <ul>/<li>/<br>/<p>.
5. Раздели дайджест на ровно 5 отдельных постов строкой-разделителем ===POST=== на отдельной строке. Каждый пост должен быть 1000–3200 символов (строго меньше 3800 символов!).

СТРУКТУРА 5 ПОСТОВ:

Пост 1:
<b>🧭 Питерский дайджест: {week_str}</b>
Короткое вступление (2–3 предложения про главные фишки недели) + блок <b>⚡ Идеи на выходные ({weekend_str})</b>: 2–3 готовых маршрута (например: «кофе/маркет + новое бистро», «выставка/каток + бар», «театр/концерт + ужин»).

===POST===

Пост 2:
<b>🎉 Фестивали, маркеты, выставки и концерты</b>
5–7 лучших событий недели. Для каждого пункта:
• <b>Название</b> — когда, где (адрес/площадка), 1–2 предложения почему стоит пойти, цена/бесплатно, <a href="URL">подробнее</a>.

===POST===

Пост 3:
<b>🍽 Новые рестораны, бары и технические открытия</b>
Особое внимание удели <b>техническим открытиям (soft opening)</b> и самым свежим открытиям последних 2–3 недель! Если технических открытий в источниках мало, честно так и напиши в 1 строчке и дай лучшие свежие открытия.
4–7 мест: формат, адрес/район, в чём фишка, чек (если есть), <a href="URL">подробнее</a>.

===POST===

Пост 4:
<b>🎭 Интересные спектакли и премьеры</b>
4–6 интересных спектаклей, премьер, показов или культурных вечеров из источников. Дата/время (если указаны), театр/площадка, чем цепляет, <a href="URL">афиша</a>.

===POST===

Пост 5:
<b>💸 Акции, скидки и бесплатные события</b>
4–6 реально полезных бесплатных поводов, скидок, акций на катках/в музеях/кино/заведениях на эту неделю. Когда, где, условия, <a href="URL">источник</a>.
В конце короткая строка-напоминание: <i>Перед выходом проверяйте билеты и время работы в соцсетях площадок.</i>

Вот свежие собранные источники (посты Telegram и новости за последние 2–3 недели):

{sources_text}
"""


def call_gemini(api_key: str, prompt: str, models: list[str]) -> str:
    last_err: Exception | None = None
    for model in models:
        url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent?key={api_key}"
        payload = {
            "contents": [{"parts": [{"text": prompt}]}],
            "generationConfig": {
                "temperature": 0.4,
                "maxOutputTokens": 8192,
            },
        }
        body = json.dumps(payload).encode("utf-8")
        for attempt in range(2):
            req = urllib.request.Request(
                url,
                data=body,
                headers={"Content-Type": "application/json"},
            )
            try:
                log.info("Calling Gemini model %s (attempt %d)…", model, attempt + 1)
                with urllib.request.urlopen(req, timeout=120) as resp:
                    data = json.loads(resp.read().decode("utf-8"))
                candidates = data.get("candidates") or []
                if not candidates:
                    raise RuntimeError(f"Empty candidates from {model}: {data}")
                parts = candidates[0].get("content", {}).get("parts", [])
                text = "".join(p.get("text", "") for p in parts if not p.get("thought"))
                if not text.strip():
                    raise RuntimeError(f"Empty text from {model}")
                log.info("Model %s succeeded (%d chars)", model, len(text))
                return text.strip()
            except urllib.error.HTTPError as exc:
                err_body = exc.read().decode("utf-8", errors="ignore")[:300]
                log.warning("HTTP %d from %s: %s", exc.code, model, err_body)
                last_err = exc
                if exc.code in (429, 500, 503) and attempt == 0:
                    time.sleep(5)
                    continue
                break
            except Exception as exc:
                log.warning("Error from %s: %s", model, exc)
                last_err = exc
                if attempt == 0:
                    time.sleep(3)
                    continue
                break
    raise RuntimeError(f"All Gemini models failed. Last error: {last_err}")


def sanitize_tg_html(text: str) -> str:
    """Keep only Telegram-safe HTML tags and escape stray angle brackets/amps."""
    # Remove accidental markdown code fences
    text = re.sub(r"^```(?:html)?\s*", "", text.strip())
    text = re.sub(r"\s*```$", "", text.strip())
    # Convert accidental markdown bold **text** if model slipped
    text = re.sub(r"\*\*(.+?)\*\*", r"<b>\1</b>", text)

    # Protect allowed tags temporarily
    tokens: list[str] = []

    def _keep(match: re.Match) -> str:
        tokens.append(match.group(0))
        return f"\x00TAG{len(tokens) - 1}\x00"

    allowed = re.compile(
        r"</?(?:b|i|u|s|code|pre)>|<a\s+href=\"https?://[^\"]+\">|</a>",
        re.IGNORECASE,
    )
    masked = allowed.sub(_keep, text)
    # Escape everything else
    masked = html.escape(masked, quote=False)
    # Restore protected tags
    for idx, tag in enumerate(tokens):
        masked = masked.replace(f"\x00TAG{idx}\x00", tag)
    return masked.strip()


def split_message(text: str, max_len: int = 3850) -> list[str]:
    if len(text) <= max_len:
        return [text]
    chunks: list[str] = []
    current: list[str] = []
    cur_len = 0
    for para in text.split("\n\n"):
        add_len = len(para) + (2 if current else 0)
        if cur_len + add_len > max_len and current:
            chunks.append("\n\n".join(current))
            current = [para]
            cur_len = len(para)
        else:
            current.append(para)
            cur_len += add_len
    if current:
        chunks.append("\n\n".join(current))
    return chunks


def send_telegram_post(bot_token: str, chat_id: str, text: str) -> int:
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
                log.warning("Falling back to plain text for this chunk")
                continue
            raise
    raise RuntimeError("Failed to send Telegram message")


def publish_posts(bot_token: str, chat_id: str, raw_digest: str, dry_run: bool = False) -> list[int]:
    sections = [s.strip() for s in raw_digest.split("===POST===") if s.strip()]
    msg_ids: list[int] = []
    for idx, section in enumerate(sections, 1):
        clean_html = sanitize_tg_html(section)
        for chunk in split_message(clean_html):
            if dry_run:
                print(f"\n{'=' * 20} POST {idx} ({len(chunk)} chars) {'=' * 20}\n{chunk}")
            else:
                mid = send_telegram_post(bot_token, chat_id, chunk)
                msg_ids.append(mid)
                log.info("Published post %d -> message_id=%d (%d chars)", idx, mid, len(chunk))
                time.sleep(1.2)
    return msg_ids


def main() -> None:
    parser = argparse.ArgumentParser(description="SPb Weekly Telegram Digest Bot")
    parser.add_argument("--dry-run", action="store_true", help="Generate and print without sending to Telegram")
    parser.add_argument("--send-file", type=str, help="Publish pre-rendered ===POST===-delimited HTML file")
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

    if args.send_file:
        raw = pathlib.Path(args.send_file).read_text(encoding="utf-8")
        ids = publish_posts(bot_token, chat_id, raw, dry_run=args.dry_run)
        log.info("Done (--send-file). Published %d messages: %s", len(ids), ids)
        return

    if not api_key:
        log.error("GEMINI_API_KEY is required")
        sys.exit(1)

    now_msk = dt.datetime.now(MSK)
    sources = collect_sources(now_msk)
    if not sources:
        log.error("No sources collected; aborting")
        sys.exit(1)

    prompt = build_prompt(now_msk, sources)
    raw_digest = call_gemini(api_key, prompt, models)

    # Save latest generated digest locally for debugging/history
    out_file = script_dir / "last_digest.html"
    out_file.write_text(raw_digest, encoding="utf-8")
    log.info("Saved digest to %s", out_file)

    ids = publish_posts(bot_token, chat_id, raw_digest, dry_run=args.dry_run)
    log.info("Finished! Sent %d Telegram messages: %s", len(ids), ids)


if __name__ == "__main__":
    main()

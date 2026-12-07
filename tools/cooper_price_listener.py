"""Always-on visible Cooper price listener for Power House Flow.

First install:
    python3 -m pip install playwright

Run once and leave the terminal open:
    python3 cooper_price_listener.py

On first run, enter the one-time token shown under Settings -> Local Cooper
Updater plus the Cooper username and password. They are stored only in the
local config file beside this script. The listener then waits for Update Prices
commands from the website. Chrome opens only while a scan is running. Results
always require review and approval in Power House Flow; this program never
applies prices directly. Product pictures are sent as each item is scanned, and for Update from Cooper (and lights without
lumens) the product's own page is read too: lumens, watts, color temperature and whatever else Cooper lists. A job's
"Add all items to the Cooper cart" puts its materials in the Cooper cart and saves the cart as Lastname-MAT-JobNumber.

Options:
    --tabs 3           how many Cooper tabs scan at once (1-6, default 3)
    --once             process one command, or exit if none is queued
    --reset-config     forget the saved token and Cooper login
    --poll-seconds 5   how often to ask the website for work

Version 2.1 can also read Cooper's whole catalog ("Add all items from Cooper" on the Pricing Sheet): it walks
Cooper's product categories and sends every part number the Pricing Sheet does not have yet. It remembers
which categories are finished, so a stopped run carries on where it left off.

Version 2 is much faster than version 1: no artificial slow-down, the cookie
banner is handled once, several tabs scan at once, pictures/fonts/trackers are
not downloaded for search pages, and an existing Cooper login is reused.
"""

from datetime import datetime
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import quote_plus, urljoin, urlparse
from urllib.request import Request, urlopen
import argparse
import asyncio
import base64
import json
import math
import os
import re
import socket
import sys
import time
import traceback
from getpass import getpass

LISTENER_VERSION = "2.11"
SCRIPT_DIRECTORY = Path(__file__).resolve().parent
CONFIG_PATH = SCRIPT_DIRECTORY / "cooper_updater_config.json"
PROFILE_DIRECTORY = SCRIPT_DIRECTORY / "cooper_chrome_profile"
COOPER_HOME = os.environ.get("COOPER_HOME", "https://www.cooper-electric.com/")
BROWSER_CHANNEL = os.environ.get("COOPER_BROWSER_CHANNEL", "chrome")      # "" = Playwright's own Chromium
MAX_IMAGE_BYTES = 3 * 1024 * 1024
PRICE_WAIT_SECONDS = 30
BLOCKED_TYPES = {"image", "media", "font"}
BLOCKED_HOSTS = ("google-analytics.", "googletagmanager.", "doubleclick.", "facebook.", "hotjar.", "clarity.ms", "bing.com",
                 "linkedin.", "tiktok.", "pinterest.", "hubspot.", "adservice.", "youtube.")


def log(message: str) -> None:
    print(f"{datetime.now().strftime('%H:%M:%S')} — {message}", flush=True)


# --------------------------------------------------------------------------- config and the website
def load_or_create_config(reset: bool = False) -> dict:
    if reset and CONFIG_PATH.exists():
        CONFIG_PATH.unlink()
        log("Saved updater connection removed.")
    config = {}
    if CONFIG_PATH.exists():
        config = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))

    config["base_url"] = os.environ.get("POWERHOUSE_URL", config.get("base_url") or "https://www.powerhouseflow.com").rstrip("/")
    if not config.get("token"):
        print("\nPower House Flow connection setup")
        print("Generate a token under Settings -> Local Cooper Updater first.\n")
        config["token"] = input("Local Cooper Updater token: ").strip()
    if not config.get("cooper_username"):
        config["cooper_username"] = input("Cooper username: ").strip()
    if not config.get("cooper_password"):
        config["cooper_password"] = getpass("Cooper password: ")
    if not config["token"] or not config["cooper_username"] or not config["cooper_password"]:
        raise ValueError("The Power House token and Cooper username/password are required.")
    CONFIG_PATH.write_text(json.dumps(config, indent=2), encoding="utf-8")
    try:
        os.chmod(CONFIG_PATH, 0o600)
    except OSError:
        pass
    log(f"Connection saved locally in {CONFIG_PATH.name}.")
    return config


# A blip on the office connection (a DNS hiccup, Wi-Fi dropping, the site reloading after an update) must not end a scan:
# every call to the website is tried again after these pauses before it counts as failed.
RETRY_DELAYS = (3, 8, 15, 30)
RESULT_RETRY_DELAYS = (5, 15, 30, 60, 120)
RETRY_HTTP = {502, 503, 504}


class SiteUnreachable(RuntimeError):
    """The website could not be reached at all (no answer, as opposed to an answer saying no)."""


def unreachable_words(config: dict, reason) -> str:
    host = urlparse(config["base_url"]).hostname or config["base_url"]
    words = f"Could not reach Power House Flow at {config['base_url']}: {reason}"
    if "getaddrinfo" in str(reason) or "Name or service not known" in str(reason) or "nodename nor servname" in str(reason):
        words += (f" (this computer could not look up {host}: check its internet connection, or run 'nslookup {host}'."
                  " If that address is wrong, run this script with --reset-config.)")
    return words


def api_request(config: dict, path: str, method: str = "GET", payload=None, delays=None) -> dict:
    data = None if payload is None else json.dumps(payload).encode("utf-8")
    delays = RETRY_DELAYS if delays is None else delays
    for attempt in range(len(delays) + 1):
        request = Request(
            f"{config['base_url']}{path}",
            data=data,
            method=method,
            headers={
                "Authorization": f"Bearer {config['token']}",
                "Accept": "application/json",
                "Content-Type": "application/json",
                "User-Agent": f"PowerHouseFlow-LocalCooperUpdater/{LISTENER_VERSION}",
            },
        )
        try:
            with urlopen(request, timeout=60) as response:
                return json.loads(response.read().decode("utf-8"))
        except HTTPError as error:
            body = error.read().decode("utf-8", errors="replace")
            try:
                detail = json.loads(body).get("error", body)
            except json.JSONDecodeError:
                detail = body[:300]
            if error.code not in RETRY_HTTP or attempt == len(delays):
                raise RuntimeError(f"Power House Flow returned HTTP {error.code}: {detail}") from error
            problem = f"HTTP {error.code}"
        except (URLError, socket.timeout, ConnectionError) as error:
            reason = getattr(error, "reason", error)
            if attempt == len(delays):
                raise SiteUnreachable(unreachable_words(config, reason)) from error
            problem = str(reason)
        log(f"Power House Flow did not answer ({problem}); trying again in {delays[attempt]} seconds.")
        time.sleep(delays[attempt])
    raise SiteUnreachable(unreachable_words(config, "no answer"))


def save_unsent(command_id, payload) -> Path:
    """Results that could not be uploaded are kept beside the script, never thrown away."""
    path = CONFIG_PATH.parent / f"unsent_results_{command_id}.json"
    path.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    return path


# --------------------------------------------------------------------------- reading Cooper's pages
def parse_source_quantity_and_unit(uom_text: str) -> tuple:
    packaged = re.search(
        r"\(?\s*([0-9,]+(?:\.\d+)?)\s*(ft|feet|foot|ea|each|pc|piece|pieces|box|roll|lb|pound)\s*\)?",
        uom_text,
        re.IGNORECASE,
    )
    aliases = {
        "feet": "ft", "foot": "ft", "ft": "ft",
        "each": "ea", "ea": "ea", "pc": "ea", "piece": "ea", "pieces": "ea",
        "box": "box", "roll": "roll", "lb": "lb", "pound": "lb",
    }
    if packaged:
        return float(packaged.group(1).replace(",", "")), aliases[packaged.group(2).casefold()]

    slash_unit = re.search(r"/(ea|each|ft|box|roll|lb)\b", uom_text, re.IGNORECASE)
    if slash_unit:
        return 1.0, aliases[slash_unit.group(1).casefold()]
    raise ValueError(f"Could not determine Cooper package quantity/unit from {uom_text!r}.")


def picture_url(card_html_attrs: dict, page_url: str) -> str:
    """The product picture's address from an <img>'s attributes (lazy-loaded pictures keep it in data-src or srcset)."""
    for key in ("data-src", "data-original", "data-lazy-src", "src"):
        value = (card_html_attrs.get(key) or "").strip()
        if value and not value.startswith("data:"):
            return urljoin(page_url, value)
    srcset = (card_html_attrs.get("srcset") or card_html_attrs.get("data-srcset") or "").strip()
    if srcset:
        return urljoin(page_url, srcset.split(",")[-1].strip().split(" ")[0])
    return ""


# The "are you human" puzzle is pictures from these services: never blocked, or the person cannot see what to click.
CHALLENGE_HOSTS = ("recaptcha", "gstatic.com", "hcaptcha", "_Incapsula_Resource", "incapsula", "imperva", "perimeterx", "px-cdn",
                   "px-cloud", "px-captcha", "arkoselabs", "funcaptcha", "geetest", "challenges.cloudflare")
HUMAN_WAITING = False            # while a person answers Cooper's check nothing at all is blocked


async def block_extras(route):
    """Search pages do not need pictures, fonts, video or trackers: skipping them is most of the page weight.
    Never while a person is answering Cooper's check, and never the check's own pictures."""
    request = route.request
    if HUMAN_WAITING or any(host in request.url.lower() for host in CHALLENGE_HOSTS):
        await route.continue_()
    elif request.resource_type in BLOCKED_TYPES or any(host in request.url for host in BLOCKED_HOSTS):
        await route.abort()
    else:
        await route.continue_()


HUMAN_WORDS = ("verify you are human", "verify you're human", "verify you are a human", "verify you're a human", "verify that you are human",
               "are you a robot", "are you human", "are you a human", "i am human", "i'm not a robot", "not a robot", "human verification",
               "additional security check", "pardon our interruption", "press & hold", "press and hold",
               "request unsuccessful", "checking your browser", "unusual traffic", "incapsula incident")
SELF_CLEAR_SECONDS = 3           # a flash of Cooper's automatic browser check is let through; anything still showing pauses for a person
STILL_WAITING_SECONDS = 300      # while waiting for a person, the website hears "still waiting" this often (so the run never times out)
NOTIFY = None                    # set per command: NOTIFY(message) puts a line in the website's live status
HUMAN_LOCK = None                # one question to the person at a time, however many tabs hit the check
# The keyboard. Nothing holds it in the background (on Windows a thread waiting on the keyboard can stop Chrome from
# starting): Enter is read only while the listener is waiting for a person, and between pages a key press already made is
# picked up without waiting (msvcrt on Windows, select elsewhere) to pause the scan.
class _Flag:
    def __init__(self):
        self.on = False

    def set(self):
        self.on = True

    def clear(self):
        self.on = False

    def is_set(self):
        return self.on


PAUSE_REQUESTED = _Flag()


def enter_was_pressed() -> bool:
    """True when Enter was pressed since the last look. Never waits."""
    try:
        if os.name == "nt":
            import msvcrt
            pressed = False
            while msvcrt.kbhit():
                pressed = msvcrt.getwch() in ("\r", "\n") or pressed
            return pressed
        import select
        if sys.stdin is None or not sys.stdin.isatty():
            return False
        if select.select([sys.stdin], [], [], 0)[0]:
            sys.stdin.readline()
            return True
    except Exception:  # noqa: BLE001  (no keyboard: no manual pause)
        return False
    return False


def wait_for_enter(prompt: str) -> str:
    """Block until the person presses Enter. EOFError when there is no keyboard."""
    if sys.stdin is None:
        raise EOFError
    return input(prompt)


PROMPT = wait_for_enter          # tests replace this
HEADLESS = False                 # set by each scan


# Cooper's ordinary pages: anything showing these is the real site, never a human check (Incapsula's script and Google's
# invisible reCAPTCHA badge sit on ordinary pages too, so neither counts on its own).
REAL_SITE = ('a[href*="/product/category/"], [data-product-id], .productCard, #productSearchResults, input[name="q"], '
             'input[type="search"], input[type="password"], form[action*="search" i], a[href*="logout" i], a[href*="/account" i]')


async def verification_page_is_present(page) -> bool:
    """Cooper's "are you human" page: Incapsula's challenge frame, or a page with none of Cooper's own content that shows a
    visible captcha or asks whether this is a person."""
    if await page.locator("iframe#main-iframe").count():            # Incapsula's challenge page is this frame and nothing else
        return True
    try:
        if await page.locator(REAL_SITE).count():
            return False
    except Exception:  # noqa: BLE001
        pass
    for frame in page.frames:                       # the question is often inside a frame
        try:
            text = (await frame.locator("body").inner_text(timeout=2_000))[:4000].lower()
        except Exception:  # noqa: BLE001
            continue
        if any(words in text for words in HUMAN_WORDS):
            return True
    widgets = page.locator('iframe[src*="hcaptcha"], iframe[src*="recaptcha"]:not([src*="size=invisible"]), iframe[title*="challenge" i], #px-captcha')
    for index in range(await widgets.count()):
        try:
            box = await widgets.nth(index).bounding_box()
        except Exception:  # noqa: BLE001
            box = None
        if box and box["width"] > 60 and box["height"] > 40:
            return True
    return False


async def paused_by_person(page) -> None:
    """Enter was pressed during the scan: hold every tab until Enter is pressed again."""
    global HUMAN_LOCK
    HUMAN_LOCK = HUMAN_LOCK or asyncio.Lock()
    async with HUMAN_LOCK:
        if not PAUSE_REQUESTED.is_set():
            return                                 # another tab already waited it out
        try:
            await page.bring_to_front()
        except Exception:  # noqa: BLE001
            pass
        log("=" * 60)
        log("PAUSED BY YOU. Do what you need in Chrome, then press Enter here to carry on.")
        log("=" * 60)
        notify("Paused at the office computer. Press Enter in the listener to carry on.")
        try:
            await asyncio.to_thread(PROMPT, "Press Enter to carry on... ")
        except EOFError:
            pass
        PAUSE_REQUESTED.clear()
        log("Carrying on.")
        notify("Carrying on.")


async def close_quietly(context) -> None:
    """Close Chrome; a Chrome that never opened or already went away is not an error."""
    if context is None:
        return
    try:
        await context.close()
    except Exception as error:  # noqa: BLE001
        log(f"Chrome was already closed ({type(error).__name__}).")


ERROR_LOG = Path(__file__).resolve().parent / "listener_error.log"


def keep_error() -> str:
    """Write the whole traceback beside the script, for whoever fixes it."""
    details = traceback.format_exc()
    try:
        with ERROR_LOG.open("a", encoding="utf-8") as handle:
            handle.write(f"\n===== {datetime.now():%Y-%m-%d %H:%M:%S} listener v{LISTENER_VERSION}\n{details}")
    except OSError:
        pass
    return details


def notify(message: str) -> None:
    if NOTIFY:
        try:
            NOTIFY(message)
        except Exception as error:  # noqa: BLE001  (the status line is a courtesy; the scan goes on)
            log(f"Status not sent ({error}).")


async def wait_for_verification(page, headless=None) -> None:
    """Let Cooper's browser check finish by itself; when it asks for a person, pause until they finish it and press Enter."""
    global HUMAN_LOCK
    headless = HEADLESS if headless is None else headless
    if enter_was_pressed():
        PAUSE_REQUESTED.set()
        log("Pause requested.")
    if PAUSE_REQUESTED.is_set():
        await paused_by_person(page)
    if not await verification_page_is_present(page):
        return
    log("Cooper is checking the browser. Giving it a moment to finish by itself.")
    for _ in range(SELF_CLEAR_SECONDS):
        await page.wait_for_timeout(1_000)
        if not await verification_page_is_present(page):
            return
    if headless:
        raise RuntimeError("Cooper is asking whether this is a person. Run the listener without --headless so you can answer it in Chrome.")
    global HUMAN_WAITING
    HUMAN_LOCK = HUMAN_LOCK or asyncio.Lock()
    async with HUMAN_LOCK:                     # another tab may have just answered it for everyone
        if not await verification_page_is_present(page):
            return
        HUMAN_WAITING = True                   # show the whole puzzle: pictures included
        try:
            await page.reload(wait_until="domcontentloaded", timeout=60_000)
        except Exception:  # noqa: BLE001
            pass
        try:
            await _ask_person(page)
        finally:
            HUMAN_WAITING = False
        log("Thanks: carrying on.")
        notify("Cooper's check is done; the scan carries on.")


async def _ask_person(page) -> None:
    """Hold until the check is gone and the person has pressed Enter."""
    while await verification_page_is_present(page):
        try:
            await page.bring_to_front()
        except Exception:  # noqa: BLE001
            pass
        print("\a", end="", flush=True)
        log("=" * 60)
        log("COOPER IS ASKING IF YOU'RE HUMAN. The scan is paused.")
        log("Finish the check in the Chrome window that just came to the front,")
        log("then come back here and press Enter.")
        log("=" * 60)
        notify("Paused: Cooper is asking if this is a person. Finish the check in Chrome on the office computer, then press Enter in the listener.")
        answer = asyncio.ensure_future(asyncio.to_thread(PROMPT, "Press Enter once Cooper's check is done... "))
        while True:
            done, _ = await asyncio.wait({answer}, timeout=STILL_WAITING_SECONDS)
            if done:
                break
            notify("Still paused: waiting for someone at the office computer to finish Cooper's check and press Enter.")
        try:
            answer.result()
        except EOFError:                   # no keyboard (running as a service): watch the page instead
            log("No keyboard to press Enter on; watching the page until the check is gone.")
            while await verification_page_is_present(page):
                await page.wait_for_timeout(5_000)
        await page.wait_for_timeout(1_500)
        if await verification_page_is_present(page):
            log("Cooper's check is still showing. Finish it in Chrome, then press Enter again.")


async def accept_cookies(page, wait_seconds: float = 0) -> bool:
    """Click Cooper's cookie banner if it is showing. Waits only when asked (the first page of a run)."""
    deadline = time.monotonic() + wait_seconds
    while True:
        for selector in ('button:text-is("Accept All")', 'button:text-is("Accept all")', 'button:text-is("Allow all")', 'button:has-text("Accept All")'):
            button = page.locator(selector).first
            if await button.count() and await button.is_visible():
                await button.click(force=True)
                log("Cookie banner accepted.")
                return True
        if time.monotonic() >= deadline:
            return False
        await page.wait_for_timeout(250)


async def login_trigger(page):
    for selector in ('button.dropdown-toggle:has-text("Log In")', 'button.dropdown-toggle:has-text("Login")',
                     'a.dropdown-toggle:has-text("Log In")', 'a.dropdown-toggle:has-text("Login")'):
        found = page.locator(selector).first
        if await found.count() and await found.is_visible():
            return found
    for role in ("button", "link"):
        found = page.get_by_role(role, name=re.compile(r"^(log in|login|sign in)$", re.I)).first
        if await found.count() and await found.is_visible():
            return found
    return None


async def login_to_cooper(page, config: dict) -> None:
    """Sign in through Cooper's login dropdown, unless the saved Chrome profile is still signed in."""
    trigger = await login_trigger(page)
    if trigger is None:
        log("Already signed in to Cooper (saved browser session). Skipping login.")
        return
    log("Signing in to Cooper.")
    await trigger.click(force=True)
    username_input = page.locator("#UserName, input[name='UserName']").first
    password_input = page.locator("#Password, input[name='Password']").first
    await username_input.wait_for(state="visible", timeout=20_000)
    await username_input.fill(config["cooper_username"])
    await password_input.fill(config["cooper_password"])
    # The header also has a search submit button: only use the submit inside the login form.
    form = username_input.locator("xpath=ancestor::form[1]")
    if not await form.count():
        raise RuntimeError("Cooper's username field is visible, but its login form was not found.")
    submit = form.get_by_role("button", name=re.compile(r"^(login|log in|sign in|submit)$", re.I)).first
    if not await submit.count():
        submit = form.locator('button[type="submit"], input[type="submit"]').first
    if not await submit.count():
        raise RuntimeError("Cooper's login form appeared, but its submit button was not found.")
    await submit.click(force=True)
    try:
        await page.wait_for_load_state("domcontentloaded", timeout=20_000)
        await password_input.wait_for(state="hidden", timeout=15_000)
    except Exception:  # noqa: BLE001
        await page.wait_for_timeout(1_000)
    await accept_cookies(page)
    if await password_input.count() and await password_input.is_visible():
        raise RuntimeError("Cooper login did not complete. Check the saved username and password (run with --reset-config).")
    log("Signed in. Account pricing is available.")


async def scan_item(page, item: dict, label: str) -> dict:
    part_number = str(item["part_number"]).strip()
    await page.goto(f"{COOPER_HOME.rstrip('/')}/product/search?q={quote_plus(part_number)}", wait_until="domcontentloaded", timeout=60_000)
    await wait_for_verification(page)
    await accept_cookies(page)

    cards = page.locator("#productSearchResults div.product.productCard")
    await cards.first.wait_for(state="attached", timeout=45_000)
    exact_card, returned_ids = None, []
    for index in range(await cards.count()):
        candidate = cards.nth(index)
        candidate_id = ((await candidate.get_attribute("data-product-id")) or "").strip()
        if candidate_id:
            returned_ids.append(candidate_id)
        if candidate_id.casefold() == part_number.casefold():
            exact_card = candidate
            break
    if exact_card is None:
        raise RuntimeError(f"No exact product ID match. Returned IDs included {returned_ids[:10]}.")

    price_node = exact_card.locator("span.pricerPerQty, span.pricePerQty, [data-analytics-price]").first
    await price_node.wait_for(state="attached", timeout=PRICE_WAIT_SECONDS * 1000)
    raw_price = ""
    for _ in range(PRICE_WAIT_SECONDS * 5):
        raw_price = ((await price_node.get_attribute("data-analytics-price")) or "").strip()
        if raw_price:
            break
        await page.wait_for_timeout(200)
    if not raw_price:
        raise RuntimeError(f"The product appeared, but its price stayed blank for {PRICE_WAIT_SECONDS} seconds.")

    source_price = float(raw_price.replace(",", ""))
    source_uom = " ".join(text.strip() for text in await exact_card.locator("small.priceUOM").all_text_contents() if text.strip())
    source_quantity, source_unit = parse_source_quantity_and_unit(source_uom)
    name_node = exact_card.locator("[data-analytics-description]").first
    matched_name = (await name_node.get_attribute("data-analytics-description")) if await name_node.count() else item["name"]
    product_url = ""
    for link in await exact_card.locator("a[href]").all():
        href = (await link.get_attribute("href")) or ""
        if "/product/" in href and "/category/" not in href and "search" not in href:
            product_url = urljoin(page.url, href)
            break
    image = ""
    img = exact_card.locator("img").first
    if await img.count():
        attrs = await img.evaluate("e => Object.fromEntries(Array.from(e.attributes).map(a => [a.name, a.value]))")
        image = picture_url(attrs, page.url)
    log(f"{label} {part_number}: ${source_price:,.2f} {source_uom} → ${source_price / source_quantity:,.4f}/{source_unit}")
    return {
        "item_id": item["id"],
        "part_number": part_number,
        "name": matched_name,
        "status": "matched",
        "source_price": source_price,
        "source_quantity": source_quantity,
        "source_unit": source_unit,
        "source_uom": source_uom,
        "image_url": image,
        "product_url": product_url,
    }


# Every label/value pair a product page shows: table rows (th + td, or two td), definition lists, and "Label: value" lines in
# anything whose class or id mentions spec / attribute / feature / detail. Kept short; the website decides what it keeps.
SPECS_JS = r"""() => {
  const clean = t => (t || '').replace(/\s+/g, ' ').trim();
  const out = {};
  const put = (k, v) => { k = clean(k).replace(/:$/, ''); v = clean(v); if (k && v && k.length <= 80 && v.length <= 300 && !(k in out) && Object.keys(out).length < 80) out[k] = v; };
  document.querySelectorAll('tr').forEach(tr => { const cells = tr.querySelectorAll('th, td'); if (cells.length === 2) put(cells[0].innerText, cells[1].innerText); });
  document.querySelectorAll('dl').forEach(dl => { dl.querySelectorAll('dt').forEach(dt => { const dd = dt.nextElementSibling; if (dd && dd.tagName === 'DD') put(dt.innerText, dd.innerText); }); });
  document.querySelectorAll('[class*="spec" i], [id*="spec" i], [class*="attribute" i], [class*="feature" i], [class*="detail" i]').forEach(box => {
    box.querySelectorAll('li, p, div').forEach(line => { if (line.children.length > 3) return; const m = clean(line.innerText).match(/^([^:]{2,60}):\s*(.{1,300})$/); if (m) put(m[1], m[2]); });
  });
  const meta = n => { const e = document.querySelector('meta[name="' + n + '"], meta[property="' + n + '"]'); return e ? e.content : ''; };
  const title = clean((document.querySelector('h1') || {}).innerText) || meta('og:title');
  const description = clean((document.querySelector('[itemprop="description"], .product-description, #description') || {}).innerText) || meta('description');
  const brand = clean((document.querySelector('[itemprop="brand"], .brand, .manufacturer') || {}).innerText);
  return {specs: out, title: title.slice(0, 300), description: description.slice(0, 600), manufacturer: brand.slice(0, 120)};
}"""
SPECS_DEBUG_LIMIT = 3


async def read_specs(page, url: str) -> dict:
    """Open a product's page and read what it lists (lumens, watts, color temperature, ...). A page with nothing readable is
    copied into catalog_debug/ (the first few), so the reader can be fitted to Cooper's pages."""
    await page.goto(url, wait_until="domcontentloaded", timeout=60_000)
    await wait_for_verification(page)
    await accept_cookies(page)
    await page.wait_for_timeout(600)
    found = await page.evaluate(SPECS_JS)
    found["url"] = page.url
    if not found.get("specs"):
        global SPECS_DEBUG_LIMIT
        if SPECS_DEBUG_LIMIT > 0:
            SPECS_DEBUG_LIMIT -= 1
            DEBUG_DIRECTORY.mkdir(exist_ok=True)
            (DEBUG_DIRECTORY / f"product-{SPECS_DEBUG_LIMIT}.html").write_text(await page.content(), encoding="utf-8")
    return found


async def fetch_picture(context, url: str, referer: str) -> bytes:
    """Download the product picture with the browser's own session (pictures are blocked on the search pages)."""
    if not url:
        return b""
    try:
        response = await context.request.get(url, headers={"Referer": referer}, timeout=20_000)
        body = await response.body()
        if response.ok and 0 < len(body) <= MAX_IMAGE_BYTES:
            return body
    except Exception as error:  # noqa: BLE001 — a missing picture never stops a price check
        log(f"Picture not downloaded ({type(error).__name__}).")
    return b""


async def scan_all_items(items: list, config: dict, progress=None, send_picture=None, tabs: int = 3, headless: bool = False, send_specs=None) -> list:
    """Scan every item with up to `tabs` Cooper tabs at once. Results come back in the items' order."""
    from playwright.async_api import async_playwright
    global HEADLESS, HUMAN_LOCK
    HEADLESS, HUMAN_LOCK = headless, None

    results = [None] * len(items)
    done = 0
    queue = asyncio.Queue()
    for index, item in enumerate(items):
        queue.put_nowait((index, item))

    async with async_playwright() as playwright:
        options = {"user_data_dir": str(PROFILE_DIRECTORY), "headless": headless, "no_viewport": not headless}
        if BROWSER_CHANNEL:
            options["channel"] = BROWSER_CHANNEL
        executable = os.environ.get("COOPER_BROWSER_PATH")
        if executable:
            options["executable_path"] = executable
        context = await playwright.chromium.launch_persistent_context(**options)
        try:
            first = context.pages[0] if context.pages else await context.new_page()
            log(f"Opening {COOPER_HOME}")
            await first.goto(COOPER_HOME, wait_until="domcontentloaded", timeout=60_000)
            await wait_for_verification(first, headless)
            await accept_cookies(first, wait_seconds=8)
            await login_to_cooper(first, config)
            await context.route("**/*", block_extras)       # after login, so the sign-in page loads normally

            total = len(items)
            tab_count = max(1, min(tabs, 6, total or 1))
            pages = [first] + [await context.new_page() for _ in range(tab_count - 1)]
            log(f"Scanning {total} item(s) in {tab_count} tab(s).")
            started = time.monotonic()

            async def worker(page, tab_number):
                nonlocal done
                while True:
                    try:
                        index, item = queue.get_nowait()
                    except asyncio.QueueEmpty:
                        return
                    label = f"[{index + 1}/{total} tab {tab_number}]"
                    try:
                        result = await scan_item(page, item, label)
                        if send_picture and result.get("image_url"):
                            picture = await fetch_picture(context, result["image_url"], page.url)
                            if picture:
                                await asyncio.to_thread(send_picture, item, picture)
                        if send_specs and item.get("want_specs") and result.get("product_url"):
                            try:
                                details = await read_specs(page, result["product_url"])
                                await asyncio.to_thread(send_specs, item, details)
                                log(f"{label} {item['part_number']}: {len(details.get('specs') or {})} detail(s) read from its product page")
                            except Exception as error:  # noqa: BLE001 — details never stop a price check
                                log(f"{label} {item['part_number']}: details not read ({type(error).__name__}: {error})")
                    except Exception as error:  # noqa: BLE001 — one item's problem never stops the others
                        log(f"{label} {item['part_number']}: could not scan ({type(error).__name__}: {error})")
                        result = {"item_id": item["id"], "part_number": item["part_number"], "status": "error",
                                  "error": f"{type(error).__name__}: {error}"[:500]}
                    results[index] = result
                    done += 1
                    if progress:
                        try:
                            await asyncio.to_thread(progress, done, total, f"Finished {done}/{total}: Cooper #{item['part_number']}")
                        except Exception as error:  # noqa: BLE001
                            log(f"Progress update not sent ({error}).")

            await asyncio.gather(*(worker(page, number) for number, page in enumerate(pages, 1)))
            seconds = time.monotonic() - started
            log(f"Scanned {total} item(s) in {seconds:,.0f}s ({seconds / max(total, 1):.1f}s per item).")
        finally:
            log("Scanning finished. Closing Chrome.")
            await close_quietly(context)
    return results


# --------------------------------------------------------------------------- Cooper's whole catalog
DEBUG_DIRECTORY = SCRIPT_DIRECTORY / "catalog_debug"
MAX_PAGES_PER_CATEGORY = 200
BATCH_SIZE = 40
READ_CARDS = """() => Array.from(document.querySelectorAll('div.productCard[data-product-id], div.product[data-product-id]')).map(card => {
  const price = card.querySelector('span.pricerPerQty, span.pricePerQty, [data-analytics-price]');
  const named = card.querySelector('[data-analytics-description]');
  const title = card.querySelector('h2, h3, h4, .product-title, .productTitle, a[title]');
  return {id: (card.getAttribute('data-product-id') || '').trim(),
          price: price ? (price.getAttribute('data-analytics-price') || '').trim() : '',
          name: named ? named.getAttribute('data-analytics-description') : (title ? (title.getAttribute('title') || title.textContent || '').trim() : ''),
          uom: Array.from(card.querySelectorAll('small.priceUOM')).map(e => e.textContent.trim()).filter(Boolean).join(' ')};
})"""
NEXT_PAGE = """() => {
  const pick = document.querySelector('a[rel="next"], link[rel="next"], li.next:not(.disabled) > a, a[aria-label*="Next" i], a[title*="Next" i]')
    || Array.from(document.querySelectorAll('.pagination a, nav a')).find(a => /^(next|›|»|>)$/i.test(a.textContent.trim()));
  return pick && pick.getAttribute('href') ? new URL(pick.getAttribute('href'), location.href).href : '';
}"""


def category_code(url: str) -> str:
    found = re.search(r"/product/category/US_(\d*)", url)
    return found.group(1) if found else ""


def leaf_categories(urls: list) -> list:
    """Only the most specific categories (a parent lists its children's products again)."""
    codes = {url: category_code(url).rstrip("0") for url in urls}
    leaves = []
    for url, prefix in codes.items():
        if prefix and any(other != url and code != prefix and code.startswith(prefix) for other, code in codes.items()):
            continue
        leaves.append(url)
    return sorted(set(leaves))


async def read_category_page(page) -> list:
    """Every product on the page once its prices have arrived (they come a moment after the page)."""
    try:
        await page.locator("div.productCard[data-product-id], div.product[data-product-id]").first.wait_for(state="attached", timeout=12_000)
    except Exception:  # noqa: BLE001 — an empty category is fine
        return []
    cards = []
    for _ in range(50):                     # up to 10 seconds for the prices
        cards = await page.evaluate(READ_CARDS)
        if cards and all(card["price"] for card in cards if card["id"]):
            break
        await page.wait_for_timeout(200)
    return [card for card in cards if card["id"]]


def card_to_product(card: dict, category: str):
    try:
        quantity, unit = parse_source_quantity_and_unit(card["uom"])
        price = float(card["price"].replace(",", ""))
    except (ValueError, AttributeError):
        return None
    return {"part_number": card["id"], "name": " ".join((card.get("name") or card["id"]).split()), "source_price": price,
            "source_quantity": quantity, "source_unit": unit, "source_uom": card["uom"], "category": category}


READ_SEARCH = """() => Array.from(document.querySelectorAll('#productSearchResults div.productCard[data-product-id], #productSearchResults div.product[data-product-id]')).map(card => {
  const price = card.querySelector('span.pricerPerQty, span.pricePerQty, [data-analytics-price]');
  const named = card.querySelector('[data-analytics-description]');
  const title = card.querySelector('h2, h3, h4, .product-title, .productTitle, a[title]');
  const link = Array.from(card.querySelectorAll('a[href]')).map(a => a.href).find(h => h.includes('/product/') && !h.includes('/category/') && !h.includes('search')) || '';
  const img = card.querySelector('img');
  return {id: (card.getAttribute('data-product-id') || '').trim(),
          price: price ? (price.getAttribute('data-analytics-price') || '').trim() : '',
          name: named ? named.getAttribute('data-analytics-description') : (title ? (title.getAttribute('title') || title.textContent || '').trim() : ''),
          uom: Array.from(card.querySelectorAll('small.priceUOM')).map(e => e.textContent.trim()).filter(Boolean).join(' '),
          link: link, img: img ? Object.fromEntries(Array.from(img.attributes).map(a => [a.name, a.value])) : {}};
})"""


async def search_cooper(config: dict, query: str, send, send_picture=None, limit: int = 30, headless: bool = False) -> dict:
    """1.59.0 / v2.11: Cooper's own search for what was typed on a quote, signed in (the office's prices). Every product on the first
    page goes to the website at once (send(products, skipped, message, finished) -> {"items": {part: item id}}), then each one's
    picture (send_picture(item_id, part, bytes)), then send([], ..., finished=True)."""
    from playwright.async_api import async_playwright
    global HEADLESS, HUMAN_LOCK
    HEADLESS, HUMAN_LOCK = headless, None
    async with async_playwright() as playwright:
        options = {"user_data_dir": str(PROFILE_DIRECTORY), "headless": headless, "no_viewport": not headless}
        if BROWSER_CHANNEL:
            options["channel"] = BROWSER_CHANNEL
        if os.environ.get("COOPER_BROWSER_PATH"):
            options["executable_path"] = os.environ["COOPER_BROWSER_PATH"]
        context = await playwright.chromium.launch_persistent_context(**options)
        try:
            page = context.pages[0] if context.pages else await context.new_page()
            await page.goto(COOPER_HOME, wait_until="domcontentloaded", timeout=60_000)
            await wait_for_verification(page, headless)
            await accept_cookies(page, wait_seconds=4)
            await login_to_cooper(page, config)
            await context.route("**/*", block_extras)
            await page.goto(f"{COOPER_HOME.rstrip('/')}/product/search?q={quote_plus(query)}", wait_until="domcontentloaded", timeout=60_000)
            await wait_for_verification(page, headless)
            await accept_cookies(page)
            cards = []
            try:
                await page.locator("#productSearchResults div.productCard[data-product-id], #productSearchResults div.product[data-product-id]").first.wait_for(state="attached", timeout=15_000)
                priced, steady = -1, 0
                for _ in range(50):                     # up to 10 seconds for the prices (they come a moment after the page)
                    cards = [card for card in await page.evaluate(READ_SEARCH) if card["id"]]
                    if cards and all(card["price"] for card in cards):
                        break
                    now = sum(1 for card in cards if card["price"])
                    steady = steady + 1 if now == priced and now else 0
                    if steady >= 10:                    # prices stopped arriving: the rest are "call for price"
                        break
                    priced = now
                    await page.wait_for_timeout(200)
            except Exception:  # noqa: BLE001 — no results is an answer too
                cards = []
            products, skipped = [], 0
            for card in cards[:limit]:
                product = card_to_product(card, "")
                if product is None:
                    skipped += 1                        # no price on the card (call for price): not offered
                    continue
                product.update({"product_url": card.get("link") or "", "image_url": picture_url(card.get("img") or {}, page.url)})
                products.append(product)
            log(f"Cooper search “{query}”: {len(products)} product(s)" + (f", {skipped} without a price" if skipped else "") + ".")
            reply = send([{k: v for k, v in p.items() if k != "image_url"} for p in products], skipped,
                         f"Cooper showed {len(products)} product(s) for “{query}”." if products else f"Cooper found nothing priced for “{query}”.", False) or {}
            ids = reply.get("items") or {}
            for product in products:
                item_id = ids.get(product["part_number"])
                if item_id and product.get("image_url") and send_picture:
                    data = await fetch_picture(context, product["image_url"], page.url)
                    if data:
                        send_picture(item_id, product["part_number"], data)
            send([], skipped, "", True)
            return {"found": len(products), "skipped": skipped}
        finally:
            await context.close()


async def crawl_catalog(config: dict, known_parts: set, skip: set, send, tabs: int = 3, headless: bool = False) -> dict:
    """Walk Cooper's categories and send every product whose part number is not known yet.
    send(products, categories_done, categories_total, message, finished) posts a batch to the website and returns its reply;
    a reply with "stop" (this run's batch is full) ends the walk."""
    from playwright.async_api import async_playwright
    global HEADLESS, HUMAN_LOCK
    HEADLESS, HUMAN_LOCK = headless, None
    stop = asyncio.Event()

    known = {re.sub(r"[^a-z0-9]", "", part.lower()) for part in known_parts}
    totals = {"seen": 0, "sent": 0, "empty": 0, "pages": 0, "categories": 0}
    pending, finished_categories = [], []
    lock = asyncio.Lock()

    async def flush(final=False, message=""):
        nonlocal pending, finished_categories
        products, done_now = pending, finished_categories
        pending, finished_categories = [], []
        if stop.is_set() and not final:
            return
        if products or done_now or final or message:
            reply = await asyncio.to_thread(send, products, done_now, total_categories, message, final)
            totals["sent"] += len(products)
            if isinstance(reply, dict) and reply.get("stop") and not stop.is_set():
                stop.set()
                log(f"This run's batch is full ({reply.get('total_added', '?')} new items added). Stopping; the next run carries on.")

    async with async_playwright() as playwright:
        options = {"user_data_dir": str(PROFILE_DIRECTORY), "headless": headless, "no_viewport": not headless}
        if BROWSER_CHANNEL:
            options["channel"] = BROWSER_CHANNEL
        if os.environ.get("COOPER_BROWSER_PATH"):
            options["executable_path"] = os.environ["COOPER_BROWSER_PATH"]
        context = await playwright.chromium.launch_persistent_context(**options)
        try:
            first = context.pages[0] if context.pages else await context.new_page()
            await first.goto(COOPER_HOME, wait_until="domcontentloaded", timeout=60_000)
            await wait_for_verification(first, headless)
            await accept_cookies(first, wait_seconds=8)
            await login_to_cooper(first, config)
            links = await first.evaluate("() => Array.from(document.querySelectorAll('a[href*=\"/product/category/\"]')).map(a => a.href)")
            categories = [url for url in leaf_categories(links) if url not in skip]
            total_categories = len(categories) + len(skip)
            log(f"Cooper lists {len(set(links))} categories; {len(categories)} to read ({len(skip)} finished before).")
            if not categories:
                await flush(final=True, message="Every category was already finished. Tick Start over to read them again.")
                return totals
            await context.route("**/*", block_extras)
            queue = asyncio.Queue()
            for url in categories:
                queue.put_nowait(url)
            tab_count = max(1, min(tabs, 6, len(categories)))
            pages = [first] + [await context.new_page() for _ in range(tab_count - 1)]

            async def worker(page, number):
                while not stop.is_set():
                    try:
                        url = queue.get_nowait()
                    except asyncio.QueueEmpty:
                        return
                    name = url.rstrip("/").rsplit("/", 1)[-1].replace("-", " ")
                    found = 0
                    visited, target = set(), url
                    try:
                        while target and target not in visited and len(visited) < MAX_PAGES_PER_CATEGORY and not stop.is_set():
                            visited.add(target)
                            await page.goto(target, wait_until="domcontentloaded", timeout=60_000)
                            await wait_for_verification(page, headless)
                            await accept_cookies(page)
                            cards = await read_category_page(page)
                            totals["pages"] += 1
                            found += len(cards)
                            async with lock:
                                for card in cards:
                                    key = re.sub(r"[^a-z0-9]", "", card["id"].lower())
                                    if key in known:
                                        continue
                                    product = card_to_product(card, name)
                                    if product:
                                        known.add(key)
                                        pending.append(product)
                                if len(pending) >= BATCH_SIZE:
                                    await flush()
                            target = await page.evaluate(NEXT_PAGE) if cards else ""
                    except Exception as error:  # noqa: BLE001 — one category's problem never stops the run
                        log(f"[tab {number}] {name}: {type(error).__name__}: {error}")
                        continue
                    if stop.is_set():
                        return                    # a category cut short is read again next run (known parts are skipped)
                    async with lock:
                        totals["categories"] += 1
                        totals["seen"] += found
                        if not found:
                            totals["empty"] += 1
                            if totals["empty"] <= 3:
                                DEBUG_DIRECTORY.mkdir(exist_ok=True)
                                (DEBUG_DIRECTORY / f"empty-{totals['empty']}.html").write_text(await page.content(), encoding="utf-8")
                        finished_categories.append(url)
                        log(f"[{totals['categories']}/{len(categories)} tab {number}] {name}: {found} products on {len(visited)} page(s)")
                        if totals["categories"] >= 8 and totals["seen"] == 0:
                            raise RuntimeError("Read 8 categories and found no products: Cooper's category pages look different from what this "
                                               f"listener expects. Copies of those pages are in {DEBUG_DIRECTORY.name}/; send them to whoever maintains Power House.")
                        await flush(message=f"{totals['categories']} of {len(categories)} categories read.")

            await asyncio.gather(*(worker(page, number) for number, page in enumerate(pages, 1)))
            async with lock:
                if stop.is_set():
                    pending.clear()            # past the batch: found again next run
                await flush(final=True, message=f"Read {totals['categories']} categories ({totals['pages']} pages, {totals['seen']} products seen)"
                                                + (": stopped at this run's batch limit." if stop.is_set() else "."))
        finally:
            await close_quietly(context)
    return totals


# --------------------------------------------------------------------------- the Cooper cart (a job's materials)
# "Add all items to the Cooper cart" on a job: every material with a Cooper part number goes in the cart at its quantity, and
# the cart is saved under the job's name (Lastname-MAT-JobNumber). Cooper's cart pages were not seen when this was written, so
# every step looks for the usual controls, and when one cannot be found the listener asks the person at the office to do that
# step in Chrome (then press Enter) instead of guessing. Pages it cannot work with are copied to catalog_debug/.
QTY_INPUT = ('input[type="number"], input[name*="qty" i], input[name*="quantity" i], input[id*="qty" i], input[id*="quantity" i], '
             'input[class*="qty" i], input[class*="quantity" i]')
ADD_BUTTON = re.compile(r"^\s*(add to cart|add to order|add)\s*$", re.IGNORECASE)
SAVE_CART = re.compile(r"(save|stash)\s*(this\s*)?(cart|for later|as)|saved cart|save to list", re.IGNORECASE)
CONFIRM_SAVE = re.compile(r"^\s*(save|ok|submit|create|continue|confirm|save cart)\s*$", re.IGNORECASE)
EMPTY_CART = re.compile(r"(cart|basket) is (currently )?empty|no items in (your|the) (cart|basket)|empty cart", re.IGNORECASE)


async def debug_copy(page, name: str) -> None:
    try:
        DEBUG_DIRECTORY.mkdir(exist_ok=True)
        (DEBUG_DIRECTORY / f"{name}.html").write_text(await page.content(), encoding="utf-8")
    except Exception:  # noqa: BLE001
        pass


async def ask_person(page, words: str, status: str) -> bool:
    """Pause for the person at the office: bring Chrome forward, say what to do, wait for Enter. False when nobody can answer."""
    if HEADLESS:
        return False
    try:
        await page.bring_to_front()
    except Exception:  # noqa: BLE001
        pass
    print("\a", end="", flush=True)
    log("=" * 60)
    log(words)
    log("=" * 60)
    notify(status)
    try:
        await asyncio.to_thread(PROMPT, "Press Enter when that is done... ")
        return True
    except EOFError:
        return False


async def open_cart(page) -> str:
    """Go to Cooper's cart page (/cart: the cart icon's own address). Returns the cart page's address."""
    await page.goto(f"{COOPER_HOME.rstrip('/')}/cart", wait_until="domcontentloaded", timeout=60_000)
    await wait_for_verification(page)
    await accept_cookies(page)
    await page.wait_for_timeout(800)
    return page.url


async def cart_text(page) -> str:
    try:
        return (await page.locator("body").inner_text(timeout=5_000)).lower()
    except Exception:  # noqa: BLE001
        return ""


async def cart_count(page):
    """The number on Cooper's cart icon (span.cartCount), or None."""
    try:
        node = page.locator("span.cartCount").first
        if await node.count():
            digits = re.sub(r"[^0-9]", "", await node.inner_text(timeout=2_000))
            return int(digits) if digits else 0
    except Exception:  # noqa: BLE001
        pass
    return None


async def set_quantity(box, value: int) -> bool:
    """Type a quantity the way a person does, so Cooper's page takes it: click, replace, fire change, leave the box."""
    text = str(value)
    for _ in range(2):
        try:
            await box.click()
            await box.fill(text)
            await box.dispatch_event("input")
            await box.dispatch_event("change")
            await box.press("Tab")
        except Exception:  # noqa: BLE001
            pass
        try:
            if (await box.input_value()).strip() == text:
                return True
            await box.click(click_count=3)
            await box.page.keyboard.type(text)
            await box.press("Tab")
            if (await box.input_value()).strip() == text:
                return True
        except Exception:  # noqa: BLE001
            pass
    return False


async def find_add(scope):
    """(quantity box or None, Add to cart button or None) inside a listing or a product page."""
    box = None
    for candidate in await scope.locator(QTY_INPUT).all():     # the visible quantity box (a hidden one is never the one used)
        try:
            if await candidate.is_visible():
                box = candidate
                break
        except Exception:  # noqa: BLE001
            continue
    for candidate in await scope.locator('button, a, input[type="submit"], input[type="button"]').all():
        try:
            is_input = await candidate.evaluate("e => e.tagName === 'INPUT'")
            label = ((await candidate.get_attribute("value")) if is_input else (await candidate.inner_text())) or ""
        except Exception:  # noqa: BLE001
            continue
        cls = ((await candidate.get_attribute("class")) or "") + " " + ((await candidate.get_attribute("data-action")) or "")
        if ADD_BUTTON.match(label.strip()) or re.search(r"add.?to.?cart", cls, re.IGNORECASE):
            return box, candidate
    return box, None


async def add_line(page, line: dict) -> dict:
    """Find the item by its Cooper part number, set the quantity (in Cooper's packages when it sells in them) and add it."""
    part = str(line["part_number"]).strip()
    await page.goto(f"{COOPER_HOME.rstrip('/')}/product/search?q={quote_plus(part)}", wait_until="domcontentloaded", timeout=60_000)
    await wait_for_verification(page)
    await accept_cookies(page)
    cards = page.locator("#productSearchResults div.product.productCard")
    await cards.first.wait_for(state="attached", timeout=45_000)
    card = None
    for index in range(await cards.count()):
        candidate = cards.nth(index)
        if ((await candidate.get_attribute("data-product-id")) or "").strip().casefold() == part.casefold():
            card = candidate
            break
    if card is None:
        return {"status": "error", "message": f"Cooper has no exact match for {part}"}
    quantity = float(line.get("quantity") or 1)
    uom = " ".join(text.strip() for text in await card.locator("small.priceUOM").all_text_contents() if text.strip())
    package, package_unit = parse_source_quantity_and_unit(uom) if uom else (1.0, "")
    if package > 1 and package_unit == line.get("unit"):
        to_add, note = max(1, math.ceil(quantity / package)), f"{max(1, math.ceil(quantity / package))} x {package:g} {package_unit} for {quantity:g} {package_unit}"
    else:
        to_add, note = max(1, math.ceil(quantity)), ""
    box, button = await find_add(card)
    if button is None:                    # no Add on the search listing: the product's own page
        link = None
        for candidate in await card.locator("a[href]").all():
            href = (await candidate.get_attribute("href")) or ""
            if "/product/" in href and "/category/" not in href and "search" not in href:
                link = urljoin(page.url, href)
                break
        if link:
            await page.goto(link, wait_until="domcontentloaded", timeout=60_000)
            await wait_for_verification(page)
            await accept_cookies(page)
            box, button = await find_add(page.locator("body"))
    if button is None:
        await debug_copy(page, f"cart-add-{re.sub(r'[^A-Za-z0-9]', '', part)}")
        return {"status": "error", "message": "No Add to cart button on Cooper's listing (a copy is in catalog_debug)", "added_quantity": 0}
    if box is not None:
        if not await set_quantity(box, to_add):
            return {"status": "error", "message": f"Cooper's quantity box would not take {to_add}", "added_quantity": 0}
    elif to_add != 1:
        return {"status": "error", "message": f"No quantity box on Cooper's listing (needed {to_add})", "added_quantity": 0}
    before = await cart_count(page)
    await button.click()
    for _ in range(40):                    # wait for Cooper to take it (the cart icon's number changes) before the next page
        await page.wait_for_timeout(250)
        after = await cart_count(page)
        if before is None or (after is not None and after != before):
            break
    await page.wait_for_timeout(500)
    return {"status": "added", "message": note, "added_quantity": to_add, "part_number": part}


CART_ROWS_JS = r"""(wanted) => {
  const squash = t => (t || '').toLowerCase().replace(/[^0-9a-z]/g, '');
  const boxes = Array.from(document.querySelectorAll('input')).filter(i => /qty|quantity/i.test(i.name + ' ' + i.id + ' ' + i.className) || i.type === 'number')
                     .filter(i => i.offsetParent !== null);
  const out = {};
  boxes.forEach((box, index) => {
    let row = box.parentElement;
    while (row && row !== document.body) {
      const inside = Array.from(row.querySelectorAll('input')).filter(i => boxes.includes(i)).length;
      if (inside > 1) return;                       // grew past this item's own row
      const words = squash(row.innerText);
      const part = wanted.find(p => words.includes(squash(p)));
      if (part) { if (!(part in out)) out[part] = {index, value: box.value}; return; }
      row = row.parentElement;
    }
  });
  return out;
}"""
UPDATE_BUTTON = re.compile(r"^\s*(update( cart| quantities| qty)?|recalculate)\s*$", re.IGNORECASE)


async def check_cart_quantities(page, wanted: dict) -> list:
    """On Cooper's cart page, every part's quantity box against what was added; any that differs is set again.
    Returns sentences for the parts it changed or could not find. A copy of the cart page is kept for fitting."""
    await open_cart(page)
    await debug_copy(page, "cart-page")
    found = await page.evaluate(CART_ROWS_JS, list(wanted))
    boxes = page.locator("input")
    notes, changed = [], False
    all_boxes = [b for b in await boxes.all()]
    visible = []
    for b in all_boxes:
        try:
            attrs = await b.evaluate("i => (i.name + ' ' + i.id + ' ' + i.className + ' ' + i.type)")
            if re.search(r"qty|quantity|number", attrs, re.IGNORECASE) and await b.is_visible():
                visible.append(b)
        except Exception:  # noqa: BLE001
            continue
    for part, quantity in wanted.items():
        row = found.get(part)
        if row is None:
            notes.append(f"{part}: not found on the cart page to check its quantity")
            continue
        try:
            current = float(str(row["value"]).strip() or 0)
        except ValueError:
            current = 0
        if current == quantity or row["index"] >= len(visible):
            continue
        if await set_quantity(visible[row["index"]], quantity):
            changed = True
            notes.append(f"{part}: was {current:g} in the cart, set to {quantity:g}")
        else:
            notes.append(f"{part}: is {current:g} in the cart, should be {quantity:g} (fix it in Cooper)")
    if changed:
        for candidate in await page.locator('button:visible, input[type="submit"]:visible, a:visible').all():
            try:
                label = ((await candidate.inner_text()) if await candidate.evaluate("e => e.tagName !== 'INPUT'") else (await candidate.get_attribute("value"))) or ""
            except Exception:  # noqa: BLE001
                continue
            if UPDATE_BUTTON.match(label):
                await candidate.click()
                break
        await page.wait_for_timeout(2_000)
    return notes


async def save_cart(page, name: str) -> tuple:
    """Save (stash) the cart under this name with Cooper's own "Stash Cart for Later" (#saveCartDropdown, #CartName,
    #saveCartBtn), then make sure it is listed on /cart/stashed. Other pages: the usual controls, else the person. Returns (saved, how)."""
    await open_cart(page)
    if await page.locator("#saveCartDropdown, #CartName").count():
        try:
            toggle = page.locator("#saveCartDropdown").first
            if await toggle.count():
                await toggle.click()
            field = page.locator("#CartName").first
            try:
                await field.wait_for(state="visible", timeout=4_000)
                await field.fill(name)
                await page.locator("#saveCartBtn").first.click()
            except Exception:  # noqa: BLE001  (the dropdown did not open: fill and send its form directly)
                await field.evaluate("(box, name) => { box.value = name; const form = box.closest('form'); form.requestSubmit ? form.requestSubmit() : form.submit(); }", name)
            try:
                await page.wait_for_load_state("domcontentloaded", timeout=20_000)
            except Exception:  # noqa: BLE001
                pass
            await page.wait_for_timeout(1_500)
            await wait_for_verification(page)
            await page.goto(f"{COOPER_HOME.rstrip('/')}/cart/stashed", wait_until="domcontentloaded", timeout=60_000)
            await wait_for_verification(page)
            if name.lower() in await cart_text(page):
                return True, "stashed by the listener"
            log(f"Pressed Save, but {name} is not on Cooper's stashed carts yet.")
            await debug_copy(page, "cart-stashed")
        except Exception as error:  # noqa: BLE001
            log(f"Stashing the cart did not work ({type(error).__name__}: {error}).")
        await open_cart(page)
    trigger = None
    for candidate in await page.locator('button, a, input[type="submit"], input[type="button"]').all():
        try:
            if not await candidate.is_visible():
                continue
            label = ((await candidate.inner_text()) if await candidate.evaluate("e => e.tagName !== 'INPUT'") else (await candidate.get_attribute("value"))) or ""
        except Exception:  # noqa: BLE001
            continue
        if SAVE_CART.search(label):
            trigger = candidate
            break
    if trigger is not None:
        await trigger.click()
        await page.wait_for_timeout(1_000)
        scope = page.locator('[role="dialog"]:visible, .modal:visible, .modal.show, dialog[open]').first
        if not await scope.count():
            scope = page.locator("body")
        field = scope.locator('input[type="text"]:visible, input:not([type]):visible, input[name*="name" i]:visible, input[placeholder*="name" i]:visible').first
        if await field.count():
            await field.fill(name)
            confirm = None
            for candidate in await scope.locator('button:visible, input[type="submit"]:visible').all():
                label = ((await candidate.inner_text()) if await candidate.evaluate("e => e.tagName !== 'INPUT'") else (await candidate.get_attribute("value"))) or ""
                if CONFIRM_SAVE.match(label.strip()) or SAVE_CART.search(label):
                    confirm = candidate
            if confirm is not None:
                await confirm.click()
                await page.wait_for_timeout(1_500)
                text = await cart_text(page)
                if "error" not in text or name.lower() in text:
                    return True, "saved by the listener"
    await debug_copy(page, "cart-save")
    if await ask_person(page, f"SAVE THE CART: Cooper's 'save cart' could not be worked automatically. In Chrome, save this cart as\n"
                              f"      {name}\nthen come back here and press Enter.",
                        f"Paused: save the Cooper cart as {name} in Chrome on the office computer, then press Enter in the listener."):
        return True, "saved by hand at the office"
    return False, f"Could not save the cart (a copy of Cooper's cart page is in catalog_debug). Save it in Cooper as {name}."


async def fill_cart(config: dict, command: dict, report, headless: bool = False) -> dict:
    """The whole cart run. report(results, message, finished, saved) sends progress to the website."""
    from playwright.async_api import async_playwright
    global HEADLESS, HUMAN_LOCK
    HEADLESS, HUMAN_LOCK = headless, None
    name, lines = command.get("cart_name") or "Power House cart", command.get("items") or []
    summary = {"added": 0, "errors": 0, "saved": False}
    async with async_playwright() as playwright:
        options = {"user_data_dir": str(PROFILE_DIRECTORY), "headless": headless, "no_viewport": not headless}
        if BROWSER_CHANNEL:
            options["channel"] = BROWSER_CHANNEL
        if os.environ.get("COOPER_BROWSER_PATH"):
            options["executable_path"] = os.environ["COOPER_BROWSER_PATH"]
        context = await playwright.chromium.launch_persistent_context(**options)
        try:
            page = context.pages[0] if context.pages else await context.new_page()
            await page.goto(COOPER_HOME, wait_until="domcontentloaded", timeout=60_000)
            await wait_for_verification(page)
            await accept_cookies(page, wait_seconds=8)
            await login_to_cooper(page, config)
            await open_cart(page)
            if not EMPTY_CART.search(await cart_text(page)):
                if not await ask_person(page, "THE COOPER CART ALREADY HAS ITEMS (or it could not be told empty). Empty it, or save it first, in Chrome,\n"
                                              f"so only this job's materials end up in {name}. Then press Enter.",
                                        "Paused: the Cooper cart already has items. Empty or save it in Chrome on the office computer, then press Enter."):
                    log("The cart may not be empty; carrying on (nobody at the keyboard).")
            report([], f"Adding {len(lines)} item(s) to the Cooper cart for {name}.", False, False)
            all_results = []
            for number, line in enumerate(lines, 1):
                try:
                    result = await add_line(page, line)
                except Exception as error:  # noqa: BLE001  (one item's problem never stops the cart)
                    result = {"status": "error", "message": f"{type(error).__name__}: {str(error)[:120]}"}
                result["order_item_id"] = line.get("order_item_id")
                all_results.append(result)
                summary["added" if result["status"] == "added" else "errors"] += 1
                log(f"[{number}/{len(lines)}] {line['part_number']}: {result['status']}" + (f" ({result['message']})" if result.get("message") else ""))
                report([result], f"{number} of {len(lines)}: {line['name']} ({line['part_number']}) {'added' if result['status'] == 'added' else 'NOT added: ' + result.get('message', '')}", False, False)
            added = {}
            for result in all_results:
                if result.get("status") == "added" and result.get("part_number"):
                    added[result["part_number"]] = added.get(result["part_number"], 0) + result["added_quantity"]
            if added:
                notes = await check_cart_quantities(page, added)
                for note in notes:
                    log(f"Cart check: {note}")
                if notes:
                    report([], "Checked the quantities in Cooper's cart: " + "; ".join(notes[:8]), False, False)
            saved, how = await save_cart(page, name) if summary["added"] else (False, "Nothing was added, so the cart was not saved.")
            summary["saved"] = saved
            report([], (f"Cart saved as {name} ({how}). " if saved else how + " ") + f"{summary['added']} added, {summary['errors']} not added.", True, saved)
        finally:
            await close_quietly(context)
    return summary


# --------------------------------------------------------------------------- the loop
def main() -> None:
    global NOTIFY
    parser = argparse.ArgumentParser(description="Listen for Power House Flow Cooper price commands.")
    parser.add_argument("--reset-config", action="store_true", help="Forget the saved token and Cooper login.")
    parser.add_argument("--once", action="store_true", help="Process one command, or exit if none is queued.")
    parser.add_argument("--poll-seconds", type=int, default=5, help="Seconds between command checks (default: 5).")
    parser.add_argument("--tabs", type=int, default=3, help="Cooper tabs that scan at once, 1-6 (default: 3).")
    parser.add_argument("--headless", action="store_true", help="Scan without showing Chrome (Cooper may ask for verification more often).")
    args = parser.parse_args()
    config = load_or_create_config(reset=args.reset_config)

    poll_seconds = max(args.poll_seconds, 2)
    log(f"Listener v{LISTENER_VERSION} connected to {config['base_url']}. Checking for Update Prices commands every {poll_seconds} seconds.")
    log("If Cooper asks whether you're human, the scan pauses until you finish it in Chrome and press Enter here.")
    log("Press Enter at any time to pause a scan yourself (it stops before its next page); press Enter again to carry on.")
    waiting = 0
    while True:
        command_id = None
        try:
            response = api_request(config, "/api/local-cooper/commands/next")
            if waiting:
                log("Power House Flow is answering again.")
                waiting = 0
            command = response.get("command")
            if not command:
                if args.once:
                    log("No price update is queued.")
                    return
                time.sleep(poll_seconds)
                continue
            command_id = command["id"]

            def NOTIFY(message, command_id=command_id):  # noqa: N802  (a line in the website's live status)
                api_request(config, f"/api/local-cooper/commands/{command_id}/heartbeat", method="POST", payload={"message": message}, delays=(2, 5))
            if command.get("mode") == "cart":
                log(f"Received cart #{command_id}: {len(command.get('items') or [])} item(s), to be saved as {command.get('cart_name')}.")

                def report(results, message, finished, saved):
                    api_request(config, f"/api/local-cooper/commands/{command_id}/cart", method="POST",
                                payload={"results": results, "message": message, "finished": finished, "saved": saved})

                done = asyncio.run(fill_cart(config, command, report, headless=args.headless))
                log(f"Cart #{command_id} finished: {done['added']} added, {done['errors']} not added, " + ("saved." if done["saved"] else "NOT saved."))
                if args.once:
                    return
                continue
            if command.get("mode") == "search":
                query = str(command.get("q") or "").strip()
                log(f"Received search #{command_id}: “{query}” on Cooper.")

                def send_search(products, skipped, message, finished):
                    return api_request(config, f"/api/local-cooper/commands/{command_id}/search", method="POST",
                                       payload={"products": products, "skipped": skipped, "message": message, "finished": finished})

                def send_search_picture(item_id, part, data):
                    try:
                        api_request(config, f"/api/local-cooper/commands/{command_id}/image", method="POST",
                                    payload={"item_id": item_id, "part_number": part, "data": base64.b64encode(data).decode("ascii")})
                    except RuntimeError as error:
                        log(f"Picture for {part} not saved: {error}")

                found = asyncio.run(search_cooper(config, query, send_search, send_search_picture, limit=int(command.get("limit") or 30), headless=args.headless))
                log(f"Search #{command_id} done: {found['found']} product(s) sent.")
                if args.once:
                    return
                continue
            if command.get("mode") == "catalog":
                log(f"Received catalog run #{command_id}: adding up to {command.get('limit') or 'all the'} Cooper items the Pricing Sheet does not have yet.")

                def send_catalog(products, done, total, message, finished):
                    reply = api_request(config, f"/api/local-cooper/commands/{command_id}/catalog", method="POST",
                                        payload={"products": products, "categories_done": done, "categories_total": total,
                                                 "message": message, "finished": finished})
                    if products:
                        log(f"Sent {len(products)} new item(s); {reply.get('added', 0)} added ({reply.get('total_added', 0)} this run).")
                    return reply

                totals = asyncio.run(crawl_catalog(config, set(command.get("known_parts") or []), set(command.get("skip_categories") or []),
                                                   send_catalog, tabs=args.tabs, headless=args.headless))
                log(f"Catalog run #{command_id} finished: {totals['categories']} categories, {totals['sent']} new item(s) sent.")
                if args.once:
                    return
                continue
            items = command.get("items", [])
            log(f"Received price check #{command_id} with {len(items)} Cooper item(s).")
            if not items:
                raise RuntimeError("The queued command did not contain any Cooper items.")

            def heartbeat(current, total, message):
                try:                       # progress only: a missed one never stops the scan
                    api_request(config, f"/api/local-cooper/commands/{command_id}/heartbeat", method="POST",
                                payload={"current": current, "total": total, "message": message}, delays=(2, 5))
                except Exception as error:  # noqa: BLE001
                    log(f"Progress not sent ({error}); the scan carries on.")

            def send_picture(item, data):
                try:
                    api_request(config, f"/api/local-cooper/commands/{command_id}/image", method="POST",
                                payload={"item_id": item["id"], "part_number": item["part_number"], "data": base64.b64encode(data).decode("ascii")})
                except RuntimeError as error:
                    log(f"Picture for {item['part_number']} not saved: {error}")

            def send_specs(item, details):
                try:
                    api_request(config, f"/api/local-cooper/commands/{command_id}/specs", method="POST",
                                payload={"item_id": item["id"], "part_number": item["part_number"], **details})
                except RuntimeError as error:
                    log(f"Details for {item['part_number']} not saved: {error}")

            results = asyncio.run(scan_all_items(items, config, heartbeat, send_picture, tabs=args.tabs, headless=args.headless, send_specs=send_specs))
            log("Uploading results for website review.")
            payload = {"results": [{k: v for k, v in r.items() if k != "image_url"} for r in results]}
            try:
                uploaded = api_request(config, f"/api/local-cooper/commands/{command_id}/results", method="POST",
                                       payload=payload, delays=RESULT_RETRY_DELAYS)
            except Exception:
                kept = save_unsent(command_id, payload)
                log(f"The scan finished but could not be uploaded; the results are kept in {kept.name}.")
                raise
            log(f"Check #{command_id} ready: {uploaded.get('matched', 0)} matched, {uploaded.get('errors', 0)} errors.")
            log(f"Review it in Power House Flow: {uploaded['preview_url']}")
            if args.once:
                return
        except KeyboardInterrupt:
            raise
        except SiteUnreachable as error:
            if command_id is None:        # nothing was running: keep waiting for the site to come back
                waiting = min(waiting * 2 if waiting else poll_seconds, 300)
                log(f"{error} Waiting {waiting} seconds, then trying again.")
                if args.once:
                    raise
                time.sleep(waiting)
                continue
            log(f"Price check failed: {error}")
            if args.once:
                raise
            time.sleep(poll_seconds)
        except Exception as error:  # noqa: BLE001
            message = f"{type(error).__name__}: {error}"
            keep_error()
            log(f"Price check failed: {message} (the full error is in {ERROR_LOG.name})")
            if command_id is not None:
                try:
                    api_request(config, f"/api/local-cooper/commands/{command_id}/failed", method="POST", payload={"error": message})
                except Exception as report_error:  # noqa: BLE001
                    log(f"Could not report failure to Power House Flow: {report_error}")
            if args.once:
                raise
            time.sleep(poll_seconds)


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        log("Stopped by user.")
    except Exception as error:  # noqa: BLE001
        keep_error()
        log(f"Updater stopped: {type(error).__name__}: {error} (the full error is in {ERROR_LOG.name})")
        if "401" in str(error):
            print("Run again with --reset-config and enter a newly generated token.")

import os
import re
import json
import time
from datetime import datetime, timedelta, timezone
from PIL import Image

if not hasattr(Image, "ANTIALIAS"):
    Image.ANTIALIAS = Image.Resampling.LANCZOS

import ddddocr
from playwright.sync_api import sync_playwright

RAW_SECRET = (os.environ.get("AICTE_COOKIES") or os.environ.get("AICTE_TOKEN") or "").strip()
EMAIL = (os.environ.get("AICTE_EMAIL") or "").strip()
PASSWORD = (os.environ.get("AICTE_PASSWORD") or "").strip()

MEETING_URL = "https://beeskilled.in/"
DOCUMENTS_REQ = "NA"
INTERVIEW_REMARKS = """Dear Student,

Congratulations! You have been shortlisted for the BeeSkilled Internship Program through our assessment-based selection process.

IMPORTANT: PLEASE READ THE FOLLOWING INSTRUCTIONS CAREFULLY.

There is NO INTERVIEW PROCESS for this internship. Your shortlisting is based on the assessment conducted through the website. Therefore, you do not need to wait for any interview link or interview call.

How to Proceed:

Visit our official website: https://beeskilled.in
Select your interested internship domain.
Click on Apply Now.
Choose your preferred internship pathway.
Follow the on-screen instructions to complete the application and joining process.

Important Clarifications:

No interview will be conducted.
No interview link will be shared.
You can directly proceed through the website.
Complete the process to proceed with your internship onboarding.

Please follow the above instructions carefully.

Best Regards,
Team BeeSkilled"""

_OCR_BETA = None
_OCR_STD = None


def get_ocr_engines():
    global _OCR_BETA, _OCR_STD
    if _OCR_BETA is None:
        _OCR_BETA = ddddocr.DdddOcr(show_ad=False, beta=True)
    if _OCR_STD is None:
        _OCR_STD = ddddocr.DdddOcr(show_ad=False)
    return _OCR_BETA, _OCR_STD


def get_tomorrow_date():
    ist = timezone(timedelta(hours=5, minutes=30))
    tomorrow = datetime.now(ist) + timedelta(days=1)
    return tomorrow.strftime("%Y-%m-%d")


def build_storage_script(raw_data):
    if not raw_data:
        return ""
    try:
        parsed = json.loads(raw_data)
        if isinstance(parsed, dict) and ("ls" in parsed or "ss" in parsed):
            ls_data = json.dumps(parsed.get("ls", {}))
            ss_data = json.dumps(parsed.get("ss", {}))
            return f"""
                try {{
                    if (!window.name.includes('__AICTE_SEED_DONE__')) {{
                        window.name += '__AICTE_SEED_DONE__';
                        if (!window.sessionStorage.getItem('nip:access')) {{
                            const ls = {ls_data};
                            const ss = {ss_data};
                            for (const [k, v] of Object.entries(ls)) window.localStorage.setItem(k, v);
                            for (const [k, v] of Object.entries(ss)) window.sessionStorage.setItem(k, v);
                        }}
                    }}
                }} catch (e) {{}}
            """
    except Exception:
        pass

    clean_token = raw_data.strip('"').strip("'")
    token_js = json.dumps(clean_token)
    return f"""
        try {{
            if (!window.name.includes('__AICTE_SEED_DONE__')) {{
                window.name += '__AICTE_SEED_DONE__';
                if (!window.sessionStorage.getItem('nip:access')) {{
                    window.sessionStorage.setItem('nip:access', {token_js});
                    window.localStorage.setItem('nip:access', {token_js});
                }}
            }}
        }} catch (e) {{}}
    """


def handle_session_warning_modal(page):
    try:
        for label in ["Stay Logged In", "Stay Signed In", "Continue Session", "Keep Me Logged In", "Extend Session", "Continue"]:
            btn = page.get_by_role("button", name=re.compile(label, re.I)).first
            if btn.count() > 0 and btn.is_visible():
                btn.click(timeout=3000)
                print(f">> Inactivity popup handle kiya: {label}", flush=True)
                time.sleep(0.5)
                return True
    except Exception:
        pass
    return False


def is_logged_out(page):
    try:
        if "auth/login" in page.url:
            return True
        pwd = page.locator("input[type='password']").first
        if pwd.count() > 0 and pwd.is_visible():
            return True
        login_btn = page.get_by_text("LOGIN TO DASHBOARD").first
        if login_btn.count() > 0 and login_btn.is_visible():
            return True
    except Exception:
        pass
    return False


def close_open_modal(page):
    if handle_session_warning_modal(page):
        return
    try:
        modal_backdrop = page.locator("div.fixed.inset-0")
        if modal_backdrop.count() == 0:
            return
        if not modal_backdrop.first.is_visible():
            return
        cancel_btn = page.get_by_role("button", name="Cancel", exact=True).first
        if cancel_btn.count() > 0 and cancel_btn.is_visible():
            cancel_btn.click(timeout=2000)
        else:
            page.keyboard.press("Escape")
        time.sleep(0.8)
        if modal_backdrop.first.is_visible():
            page.locator("div.fixed.inset-0 button").first.click(timeout=2000)
            time.sleep(0.8)
    except Exception:
        pass


def tag_captcha_elements(page):
    return page.evaluate("""() => {
        document.querySelectorAll('[data-bot-captcha]').forEach(el => el.removeAttribute('data-bot-captcha'));
        document.querySelectorAll('[data-bot-captcha-refresh]').forEach(el => el.removeAttribute('data-bot-captcha-refresh'));

        const input = document.querySelector("input[placeholder*='code' i], input[placeholder*='captcha' i]");
        if (!input) return { found: false, svgText: '' };

        let container = input.parentElement;
        for (let i = 0; i < 5 && container; i++) {
            const candidates = Array.from(container.querySelectorAll('canvas, img, svg')).filter(el => {
                const r = el.getBoundingClientRect();
                return r.width >= 65 && r.height >= 22 && r.width <= 450 && r.height <= 180;
            });
            if (candidates.length > 0) {
                const visual = candidates[0];
                visual.setAttribute('data-bot-captcha', '1');
                const buttons = Array.from(container.querySelectorAll('button')).filter(b => b.type !== 'submit');
                if (buttons.length > 0) {
                    buttons[0].setAttribute('data-bot-captcha-refresh', '1');
                }
                let svgText = '';
                if (visual.tagName.toLowerCase() === 'svg') {
                    svgText = Array.from(visual.querySelectorAll('text')).map(t => t.textContent || '').join('');
                }
                return { found: true, tag: visual.tagName.toLowerCase(), svgText };
            }
            container = container.parentElement;
        }
        return { found: false, svgText: '' };
    }""")


def read_captcha_code(page, attempt):
    hooked = page.evaluate("() => (window.__captcha_items || []).map(x => x.c).join('')")
    hooked = re.sub(r"[^A-Za-z0-9]", "", hooked)
    if 4 <= len(hooked) <= 8:
        return (hooked[-6:] if len(hooked) > 6 else hooked), "canvas-hook"

    info = tag_captcha_elements(page)
    svg_text = re.sub(r"[^A-Za-z0-9]", "", info.get("svgText", ""))
    if 4 <= len(svg_text) <= 8:
        return svg_text, "svg-text"

    if info.get("found"):
        try:
            img_bytes = page.locator("[data-bot-captcha='1']").first.screenshot()
            ocr_beta, ocr_std = get_ocr_engines()
            engine_name = "ocr-beta" if attempt % 2 == 1 else "ocr-std"
            raw = ocr_beta.classification(img_bytes) if attempt % 2 == 1 else ocr_std.classification(img_bytes)
            code = re.sub(r"[^A-Za-z0-9]", "", raw or "")
            return code, f"{engine_name}:{info.get('tag')}"
        except Exception as err:
            print(f"OCR read error: {err}", flush=True)

    return "", "none"


def refresh_captcha(page):
    page.evaluate("() => { window.__captcha_items = []; }")
    try:
        refresh_btn = page.locator("[data-bot-captcha-refresh='1']").first
        if refresh_btn.count() > 0 and refresh_btn.is_visible():
            refresh_btn.click(timeout=3000)
            time.sleep(2)
            return
    except Exception:
        pass
    try:
        captcha_section = page.locator("text=SECURITY CHECK").locator("..").locator("..")
        captcha_section.locator("button").first.click(timeout=3000)
        time.sleep(2)
    except Exception:
        page.reload(timeout=60000)
        page.wait_for_selector("input[type='password']", timeout=30000)
        time.sleep(2.5)


def auto_login_renew_session(page):
    print(">> Token expire ho gaya hai! Auto-Login se naya session bana raha hu...", flush=True)
    if not EMAIL or not PASSWORD:
        print("ERROR: AICTE_EMAIL ya AICTE_PASSWORD GitHub Secret mein nahi mila!", flush=True)
        return False

    try:
        page.evaluate("() => { window.localStorage.clear(); window.sessionStorage.clear(); window.__captcha_items = []; }")
    except Exception:
        pass

    page.goto("https://internship.aicte-india.org/auth/login?role=employer&next=%2Femployer%2Fdashboard", timeout=60000)
    page.wait_for_selector("input[type='password']", timeout=30000)
    time.sleep(2.5)

    for attempt in range(1, 16):
        print(f"--- Session Renew Attempt #{attempt} ---", flush=True)
        email_box = page.locator("input[type='email'], input[placeholder*='email' i], input[name*='email' i], input[type='text']").first
        pass_box = page.locator("input[type='password']").first

        email_box.fill(EMAIL)
        pass_box.fill(PASSWORD)
        time.sleep(0.4)

        captcha_code, method = read_captcha_code(page, attempt)
        print(f"Captcha Read ({method}): '{captcha_code}'", flush=True)

        if len(captcha_code) < 4:
            print("Captcha clear nahi mila, refresh kar raha hu...", flush=True)
            refresh_captcha(page)
            continue

        captcha_input = page.locator("input[placeholder*='CODE' i], input[placeholder*='CAPTCHA' i]").first
        if captcha_input.count() > 0:
            captcha_input.fill(captcha_code)
        time.sleep(0.5)

        page.evaluate("""() => {
            const btn = document.querySelector("button[type='submit']");
            if (btn) btn.removeAttribute('disabled');
        }""")
        login_btn = page.locator("button:has-text('LOGIN TO DASHBOARD'), button[type='submit']").first
        try:
            login_btn.click(timeout=5000)
        except Exception:
            pass

        try:
            page.get_by_text("Interview Management").first.wait_for(state="visible", timeout=10000)
            print("SUCCESS: Naya Session Token ban gaya aur Dashboard khul gaya!", flush=True)
            return True
        except Exception:
            print("Captcha refresh kar raha hu...", flush=True)
            refresh_captcha(page)

    return False


def ensure_interview_management(page):
    close_open_modal(page)

    if is_logged_out(page):
        if not auto_login_renew_session(page):
            raise Exception("Auto-Login fail hua")

    pending_tab = page.get_by_text("Pending Applications").first
    if not pending_tab.is_visible():
        try:
            page.get_by_text("Interview Management").first.click(timeout=10000)
            pending_tab.wait_for(state="visible", timeout=10000)
            time.sleep(1)
        except Exception:
            page.goto("https://internship.aicte-india.org/employer/dashboard", timeout=60000)
            time.sleep(3)
            if is_logged_out(page) or not page.get_by_text("Interview Management").first.is_visible():
                if not auto_login_renew_session(page):
                    raise Exception("Session renew nahi ho paya")
            page.get_by_text("Interview Management").first.click(timeout=15000)
            pending_tab.wait_for(state="visible", timeout=15000)
            time.sleep(1)


def set_max_rows_per_page(page):
    try:
        selects = page.locator("select")
        if selects.count() >= 2:
            row_select = selects.nth(1)
            options = row_select.locator("option").all_inner_texts()
            for val in ["100", "50", "25"]:
                if val in [o.strip() for o in options]:
                    row_select.select_option(label=val)
                    time.sleep(1)
                    break
    except Exception:
        pass


def wait_15_mins_keep_alive(page):
    print("Waiting 15 minutes for new students (Anti-Logout Keep-Alive Active)...", flush=True)
    for i in range(20):
        time.sleep(45)
        try:
            handle_session_warning_modal(page)
            if is_logged_out(page):
                print(">> Wait ke dauran auto-logout detect hua! Turant re-login kar raha hu...", flush=True)
                ensure_interview_management(page)
                continue

            close_open_modal(page)
            x = 400 + (i % 5) * 45
            y = 300 + (i % 4) * 35
            page.mouse.move(x, y)
            page.mouse.wheel(0, 80 if i % 2 == 0 else -80)
            page.evaluate("() => { document.dispatchEvent(new Event('mousemove')); window.dispatchEvent(new Event('focus')); }")

            if i % 2 == 0:
                if (i // 2) % 2 == 0 and page.get_by_text("Pending Applications").first.is_visible():
                    page.get_by_text("Pending Applications").first.click(timeout=5000)
                elif page.get_by_text("Shortlisted Applicants").first.is_visible():
                    page.get_by_text("Shortlisted Applicants").first.click(timeout=5000)
                else:
                    ensure_interview_management(page)
        except Exception:
            try:
                if is_logged_out(page):
                    ensure_interview_management(page)
            except Exception:
                pass


def process_all_students(page, iso_date):
    ensure_interview_management(page)

    print(">> Pending Applications check kar raha hu...", flush=True)
    page.get_by_text("Pending Applications").first.click(timeout=15000)
    time.sleep(1)
    set_max_rows_per_page(page)

    shortlisted_count = 0
    skip_shortlist_idx = 0
    empty_checks = 0

    while True:
        handle_session_warning_modal(page)
        if is_logged_out(page):
            print(">> Pending process ke beech auto-logout hua! Re-login karke resume kar raha hu...", flush=True)
            ensure_interview_management(page)
            page.get_by_text("Pending Applications").first.click(timeout=15000)
            time.sleep(1)
            set_max_rows_per_page(page)
            continue

        close_open_modal(page)
        shortlist_btns = page.get_by_role("button", name="Shortlist", exact=True)
        count = shortlist_btns.count()

        if count <= skip_shortlist_idx:
            empty_checks += 1
            if empty_checks >= 2:
                print(f"Pending check done! Total {shortlisted_count} shortlisted (Skipped stuck: {skip_shortlist_idx}).", flush=True)
                break
            time.sleep(1)
            page.get_by_text("Pending Applications").first.click(timeout=15000)
            time.sleep(1)
            continue

        empty_checks = 0
        try:
            prev_count = count
            shortlist_btns.nth(skip_shortlist_idx).click(timeout=5000)
            time.sleep(0.7)

            new_count = page.get_by_role("button", name="Shortlist", exact=True).count()
            if new_count < prev_count:
                shortlisted_count += 1
                print(f"[SUCCESS] Student #{shortlisted_count} Shortlisted!", flush=True)
            else:
                print(f"[SKIP] Pending Student #{skip_shortlist_idx + 1} portal par stuck hai, skip kiya.", flush=True)
                skip_shortlist_idx += 1
        except Exception:
            if is_logged_out(page):
                continue
            skip_shortlist_idx += 1
            time.sleep(1)

    print(">> Shortlisted Applicants tab khol raha hu...", flush=True)
    close_open_modal(page)
    page.get_by_text("Shortlisted Applicants").first.click(timeout=15000)
    time.sleep(1)
    set_max_rows_per_page(page)

    called_count = 0
    skip_call_idx = 0
    empty_call_checks = 0

    while True:
        handle_session_warning_modal(page)
        if is_logged_out(page):
            print(">> Interview call process ke beech auto-logout hua! Re-login karke resume kar raha hu...", flush=True)
            ensure_interview_management(page)
            page.get_by_text("Shortlisted Applicants").first.click(timeout=15000)
            time.sleep(1)
            set_max_rows_per_page(page)
            continue

        close_open_modal(page)
        call_btns = page.get_by_role("button", name="Call for Interview", exact=True)
        count = call_btns.count()

        if count <= skip_call_idx:
            empty_call_checks += 1
            if empty_call_checks >= 2:
                print(f"Shortlisted tab done! Total {called_count} calls sent (Skipped stuck: {skip_call_idx}).", flush=True)
                break
            time.sleep(1)
            page.get_by_text("Shortlisted Applicants").first.click(timeout=15000)
            time.sleep(1)
            continue

        empty_call_checks = 0
        try:
            call_btns.nth(skip_call_idx).click(timeout=5000)

            url_input = page.locator("input[placeholder*='meet.google.com' i]").first
            url_input.wait_for(state="visible", timeout=5000)

            try:
                date_input = page.locator("input[type='date']").first
                if date_input.count() > 0 and date_input.is_visible():
                    date_input.fill(iso_date)
                else:
                    alt_date = page.locator("text=DATE OF INTERVIEW").locator("..").locator("input").first
                    alt_date.fill(iso_date)
            except Exception:
                pass

            try:
                time_input = page.locator("input[type='time']").first
                if time_input.count() > 0 and time_input.is_visible():
                    if not time_input.input_value():
                        time_input.fill("11:00")
            except Exception:
                pass

            page.locator("input[placeholder*='Resume' i]").first.fill(DOCUMENTS_REQ)
            url_input.fill(MEETING_URL)
            page.locator("textarea[placeholder*='Anything the candidate' i], textarea").first.fill(INTERVIEW_REMARKS)
            time.sleep(0.3)

            send_btn = page.get_by_role("button", name="Send Interview Call & Link", exact=True).first
            send_btn.click(timeout=5000)

            try:
                send_btn.wait_for(state="hidden", timeout=6000)
                called_count += 1
                print(f"[SUCCESS] Student #{called_count} ko Interview Call bhej diya!", flush=True)
                time.sleep(0.4)
            except Exception:
                print(f"[SKIP] Student #{skip_call_idx + 1} portal par stuck hai, skip kar raha hu...", flush=True)
                close_open_modal(page)
                skip_call_idx += 1

        except Exception:
            if is_logged_out(page):
                continue
            print(f"[SKIP] Student #{skip_call_idx + 1} ka button disabled/stuck hai, agle student par ja raha hu...", flush=True)
            close_open_modal(page)
            skip_call_idx += 1
            time.sleep(1)

    return shortlisted_count, called_count


def run_bot():
    print("--- AICTE 24/7 AUTO BOT START (15-MIN INTERVAL) ---", flush=True)

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        context = browser.new_context(viewport={"width": 1440, "height": 900})

        context.add_init_script("""
            window.__captcha_items = [];
            function recordText(text, type) {
                const t = String(text || '').trim();
                if (!/^[A-Za-z0-9]+$/.test(t)) return;
                if (t.length > 1) {
                    window.__captcha_items = t.split('').map(c => ({ c, fill: type === 'fill', stroke: type === 'stroke' }));
                    return;
                }
                const items = window.__captcha_items;
                const last = items[items.length - 1];
                if (last && last.c === t && !last[type]) {
                    last[type] = true;
                } else {
                    const item = { c: t, fill: false, stroke: false };
                    item[type] = true;
                    items.push(item);
                }
            }
            const origClear = CanvasRenderingContext2D.prototype.clearRect;
            CanvasRenderingContext2D.prototype.clearRect = function(x, y, w, h) {
                if (w > 50 && h > 20) window.__captcha_items = [];
                return origClear.apply(this, [x, y, w, h]);
            };
            const origFill = CanvasRenderingContext2D.prototype.fillText;
            CanvasRenderingContext2D.prototype.fillText = function(text, ...args) {
                recordText(text, 'fill');
                return origFill.apply(this, [text, ...args]);
            };
            const origStroke = CanvasRenderingContext2D.prototype.strokeText;
            CanvasRenderingContext2D.prototype.strokeText = function(text, ...args) {
                recordText(text, 'stroke');
                return origStroke.apply(this, [text, ...args]);
            };
        """)

        storage_script = build_storage_script(RAW_SECRET)
        if storage_script:
            context.add_init_script(storage_script)

        page = context.new_page()

        print("1. Employer Dashboard khol raha hu...", flush=True)
        page.goto("https://internship.aicte-india.org/employer/dashboard", timeout=60000)

        try:
            page.get_by_text("Interview Management").first.wait_for(state="visible", timeout=12000)
            print("SUCCESS: Token se seedha Dashboard khul gaya!", flush=True)
        except Exception:
            print("Initial Token expire ho chuka hai, Auto-Login se naya session bana raha hu...", flush=True)
            if not auto_login_renew_session(page):
                print("ERROR: Login nahi ho paya.", flush=True)
                browser.close()
                return

        start_time = time.time()
        cycle = 1
        while (time.time() - start_time) < 330 * 60:
            iso_date = get_tomorrow_date()
            print(f"\n=== AUTO-CHECK CYCLE #{cycle} (Interview Date: {iso_date}) ===", flush=True)

            try:
                process_all_students(page, iso_date)
            except Exception as cycle_err:
                print(f"Cycle #{cycle} recovery: {cycle_err}", flush=True)

            wait_15_mins_keep_alive(page)
            cycle += 1

            try:
                handle_session_warning_modal(page)
                if is_logged_out(page):
                    ensure_interview_management(page)
                else:
                    close_open_modal(page)
                    page.get_by_text("Dashboard").first.click(timeout=10000)
                    time.sleep(1)
                    page.get_by_text("Interview Management").first.click(timeout=10000)
                    time.sleep(1.5)
            except Exception:
                pass

        browser.close()
        print("--- 5.5 HOUR SHIFT COMPLETE (AUTO-STARTING NEXT SHIFT NOW) ---", flush=True)


if __name__ == "__main__":
    run_bot()

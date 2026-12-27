import sys
from playwright.sync_api import sync_playwright

URL = sys.argv[1]
seen = []

with sync_playwright() as p:
    browser = p.chromium.launch()
    page = browser.new_page(viewport={"width": 1200, "height": 2000})

    def on_response(r):
        try:
            if r.request.resource_type in ("xhr", "fetch"):
                try:
                    body = r.text()
                except Exception:
                    body = "(could not read body)"
                seen.append((r.request.method, r.status, r.url, r.headers.get("content-type", ""), body))
        except Exception:
            pass

    page.on("response", on_response)
    try:
        page.goto(URL, wait_until="networkidle", timeout=60000)
    except Exception as e:
        print("Page load problem:", e)
    page.wait_for_timeout(4000)
    print("TITLE:", page.title())
    print("\n===== VISIBLE TEXT (first 4000 characters) =====")
    print(page.inner_text("body")[:4000])
    print("\n===== BEHIND-THE-SCENES REQUESTS =====")
    for method, status, url, ctype, body in seen:
        print(f"\n--- {method} {status} {url}\n    type: {ctype}")
        print(body[:2000])
    browser.close()

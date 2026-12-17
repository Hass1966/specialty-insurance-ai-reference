"""Re-record the workbench demo and screenshots.

    specialty-ai web --port 8765          # in one terminal, with a fresh SAI_VAR_DIR
    pip install playwright && playwright install chromium
    python docs/demo/capture_demo.py OUT_DIR

Screenshots go to OUT_DIR; Playwright writes the video as webm to OUT_DIR/video.
"""

import sys
import time

from playwright.sync_api import sync_playwright

URL = "http://127.0.0.1:8765"
SIZE = {"width": 1440, "height": 900}


def scroll(pg, top: int) -> None:
    pg.evaluate(f"document.querySelector('section.detail').scrollTo({{top: {top}, behavior: 'smooth'}})")


def main(out: str) -> None:
    with sync_playwright() as p:
        browser = p.chromium.launch()
        ctx = browser.new_context(viewport=SIZE, record_video_dir=f"{out}/video", record_video_size=SIZE)
        pg = ctx.new_page()
        pg.goto(URL)
        pg.wait_for_selector("text=Twelve broker submissions")
        time.sleep(2.5)
        pg.click("text=Run submissions through the agents")
        pg.wait_for_selector(".row.on")
        time.sleep(2.5)

        pg.click("text=Ashdown Machine Tools Ltd")
        pg.wait_for_selector("text=Rationale for the broker")
        time.sleep(3.5)
        pg.screenshot(path=f"{out}/workbench-auto-quote.png")
        scroll(pg, 900)
        time.sleep(3)

        pg.click("text=Needs underwriter >> nth=0")
        time.sleep(1.5)
        pg.click(".row:has(.r-decline) >> nth=0")
        pg.wait_for_selector("text=Underwriter decision required")
        time.sleep(3)
        pg.click("text=Approve recommendation")
        pg.wait_for_selector(".msg.err.show")
        time.sleep(3)
        pg.screenshot(path=f"{out}/workbench-decline-guardrail.png")

        pg.select_option("#role", "senior_underwriter")
        pg.fill("#approver", "Sam Okafor")
        pg.fill("#note", "Outside appetite, agreed")
        time.sleep(1.5)
        pg.click("text=Approve recommendation")
        pg.wait_for_selector("text=Human decision")
        time.sleep(2)
        scroll(pg, 2000)
        time.sleep(3)
        pg.screenshot(path=f"{out}/workbench-audit-trail.png")

        pg.click("#tab-ask")
        time.sleep(1.2)
        pg.click("text=What is the minimum deductible for flood claims?")
        pg.wait_for_selector(".answer")
        time.sleep(3.5)
        pg.screenshot(path=f"{out}/workbench-ask.png")
        pg.click("text=Do you cover satellites in orbit?")
        pg.wait_for_selector("text=Not answered")
        time.sleep(3)

        pg.click("#tab-cases")
        time.sleep(1)
        pg.click("#kill-btn")
        time.sleep(3)
        pg.click("#kill-btn")
        time.sleep(1.5)
        ctx.close()
        browser.close()


if __name__ == "__main__":
    main(sys.argv[1])

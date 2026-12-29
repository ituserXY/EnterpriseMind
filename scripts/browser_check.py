"""Opt-in end-to-end smoke test against the local synthetic demo."""

import os
from pathlib import Path
from playwright.sync_api import sync_playwright

base = "http://127.0.0.1:8765"
out = Path("data/browser")
out.mkdir(parents=True, exist_ok=True)
with sync_playwright() as p:
    browser = p.chromium.launch(
        channel="msedge" if os.name == "nt" else None, headless=True
    )
    record = os.getenv("RECORD_DEMO") == "1"
    viewport = {"width": 1360, "height": 850}
    options = (
        dict(record_video_dir=str(out), record_video_size=viewport) if record else {}
    )
    page = browser.new_page(viewport=viewport, **options)
    page.set_default_timeout(9000)
    errors = []
    page.on("pageerror", lambda exc: errors.append(str(exc)))
    page.goto(base)

    def shot(n):
        page.wait_for_timeout(3200 if record else 350)
        page.screenshot(path=out / (n + ".png"))

    a, b = Path("data/first-login.txt").read_text().split()
    page.fill("input[autocomplete=username]", a)
    page.fill("input[type=password]", b)
    page.get_by_role("button", name="登录").click()
    page.get_by_text("想了解什么？").wait_for()
    shot("home")
    page.locator(".starters button").first.click()
    page.locator("article .answer").first.wait_for()
    shot("answer")
    page.locator(".refs button").first.click()
    page.locator(".source").wait_for()
    shot("source")
    page.locator(".source button").click()
    page.fill("textarea", "那杭州呢？")
    page.locator("textarea").press("Enter")
    page.locator("article .answer").nth(1).wait_for()
    assert "400元" in page.locator("article .answer").nth(1).inner_text()
    shot("follow")
    page.get_by_text("文档管理", exact=True).click()
    page.locator(".doclist button").first.wait_for()
    page.get_by_text("预览", exact=True).first.click()
    page.get_by_text("关闭预览", exact=True).wait_for()
    shot("documents")
    page.get_by_text("系统管理", exact=True).click()
    page.get_by_text("保存权限").first.wait_for()
    shot("permissions")
    page.get_by_text("运行与审计").click()
    page.get_by_text("最近操作").wait_for()
    shot("audit")
    page.get_by_text("新建会话", exact=True).click()
    page.set_viewport_size({"width": 390, "height": 844})
    shot("mobile")
    assert page.evaluate("document.documentElement.scrollWidth<=innerWidth")
    page.get_by_text("想了解什么？").wait_for()
    assert not errors, errors
    page.close()
    if record:
        page.video.save_as(out / "demo.webm")
    browser.close()
    print("Browser workflow passed")

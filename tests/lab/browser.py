"""A person at one machine's console, in a real browser.

    python browser.py invite            # prints the invitation the page shows
    python browser.py join INVITATION   # prints what the page answers

Run by `world.Machine.browse` inside a lab machine. A script error on the page
fails the run: a page that works by luck does not work.
"""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", ".."))

from playwright.sync_api import sync_playwright  # noqa: E402

from tests.tools.ui_walk import launch  # noqa: E402


def main(action: str, *given: str) -> int:
    with sync_playwright() as pw:
        browser = launch(pw)
        page = browser.new_context(ignore_https_errors=True).new_page()
        page.set_default_timeout(30_000)
        broken: list[str] = []
        page.on("pageerror", lambda error: broken.append(str(error)))
        page.goto("https://127.0.0.1:8787")
        page.fill("#password", os.environ["NMESH_CONSOLE_PASSWORD"])
        page.press("#password", "Enter")
        page.wait_for_selector("#shell:not(.hidden)")
        # By the menu, as a person goes there: Machines, Add a machine.
        page.click('#nav [data-tab="machines"]')
        page.click('section[data-panel="machines"] a[href="#machines/add"]')
        page.click('[data-add="%s"]' % ("invite" if action == "invite" else "use"))
        if action == "invite":
            page.click("#invite-long")
            page.wait_for_selector("#invite-made", state="visible")
            print(page.input_value("#invite-text"))
        else:
            page.fill("#join-text", given[0])
            page.click("#join-go")
            # The button is busy for as long as the page is still working on it.
            page.wait_for_selector("#join-go:not([disabled])")
            page.wait_for_function("document.getElementById('join-result').innerText.trim()")
            print(page.inner_text("#join-result"))
        browser.close()
    if broken:
        print("script error: " + "; ".join(broken), file=sys.stderr)
    return 1 if broken else 0


if __name__ == "__main__":
    sys.exit(main(*sys.argv[1:]))

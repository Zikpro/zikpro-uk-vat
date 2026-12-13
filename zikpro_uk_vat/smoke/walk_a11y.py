"""Accessibility walk: every tab of the UK VAT page, at phone and laptop width, with axe-core.

    VAT_USER=... VAT_PASSWORD=... AXE_JS=/path/to/axe.min.js python3 walk_a11y.py http://localhost:8078

Run it as a single-role user (Preparer, then Approver) and as a System Manager. The tabs are read from
the page itself. It fails on any WCAG 2.2 A/AA rule axe reports inside the page, on a tab that is wider
than the screen, on a tab that the keyboard cannot open, and on a tab it did not reach.
"""

import os
import sys

from playwright.sync_api import sync_playwright

ROOT = ".vat-cockpit"
TAGS = ["wcag2a", "wcag2aa", "wcag21a", "wcag21aa", "wcag22aa", "best-practice"]
# Forms and panels that only exist after a press. Pressed when the tab offers them.
OPENERS = ("Add schedule", "Advanced")

MOUSE_ONLY = """root => [...document.querySelectorAll(root + ' *')].filter(e => {
	if (!e.offsetParent || getComputedStyle(e).cursor !== 'pointer') return false;
	if (e.closest('a[href], button, input, select, textarea, summary, [tabindex="0"]')) return false;
	if (e.closest('label')?.control || e.querySelector('a[href], button, input, select, [tabindex="0"]')) return false;
	return getComputedStyle(e.parentElement).cursor !== 'pointer';
}).map(e => e.outerHTML.slice(0, 140))"""


def scan(page, axe, where, found):
	page.evaluate(axe)
	result = page.evaluate(
		"([root, tags]) => axe.run(document.querySelector(root), {runOnly: {type: 'tag', values: tags}})", [ROOT, TAGS])
	assert result["passes"], f"axe checked nothing on {where}"
	for v in result["violations"]:
		for n in v["nodes"]:
			found.setdefault((v["id"], v["impact"], v["help"]), {}).setdefault(n["html"][:140], set()).add(where)
	# axe does not see a mouse-only control: it looks pressable (hand cursor) and Tab never reaches it.
	for html in page.evaluate(MOUSE_ONLY, ROOT):
		found.setdefault(("mouse-only", "critical", "A control must be reachable with the keyboard"), {}).setdefault(html, set()).add(where)


def walk(browser, axe, base, width, height):
	found, wide, unreached, done = {}, [], [], 0
	page = browser.new_context(viewport={"width": width, "height": height}).new_page()
	login = page.request.post(f"{base}/api/method/login", data={"usr": os.environ["VAT_USER"], "pwd": os.environ["VAT_PASSWORD"]})
	assert login.status == 200, f"login {login.status}"
	page.goto(f"{base}/app/vat-cockpit")
	page.wait_for_selector(f"{ROOT} .vc-tab")
	page.wait_for_load_state("networkidle")
	tabs = page.locator(f"{ROOT} .vc-tab").all_inner_texts()
	for tab in tabs:
		where = f"{tab} {width}px"
		button = page.locator(f"{ROOT} .vc-tab", has_text=tab)
		button.focus()
		page.keyboard.press("Enter")  # a person without a mouse opens it this way
		page.wait_for_load_state("networkidle")
		page.wait_for_timeout(1500)
		if page.locator(f"{ROOT} .vc-tab.active").inner_text() != tab:
			unreached.append(where)
			continue
		scan(page, axe, where, found)
		for name in OPENERS:
			opener = page.locator(f"{ROOT} .vc-body button:visible", has_text=name)
			if opener.count():
				opener.first.click()
				page.wait_for_timeout(1000)
				scan(page, axe, f"{where} + {name}", found)
		period = page.locator(f"{ROOT} .vc-body .vc-period:visible")
		if tab == "Prepare Return" and period.count():
			period.first.focus()
			page.keyboard.press("Enter")
			page.wait_for_load_state("networkidle")
			page.wait_for_timeout(3000)
			scan(page, axe, f"{where} + figures", found)
			for name in ("Calculation notes", "Add adjustment"):
				opener = page.locator(f"{ROOT} .vc-body button:visible", has_text=name)
				if opener.count():
					opener.first.click()
					page.wait_for_timeout(2500)
					scan(page, axe, f"{where} + {name}", found)
		over = page.evaluate("document.documentElement.scrollWidth") - width
		if over > 1:
			wide.append(f"{where}: {over}px too wide")
		done += 1
	return found, wide, unreached, done, len(tabs)


def main():
	base = sys.argv[1]
	with open(os.environ["AXE_JS"]) as f:
		axe = f.read()
	bad = False
	with sync_playwright() as p:
		browser = p.chromium.launch()
		for width, height in ((390, 844), (1366, 860)):
			found, wide, unreached, done, expected = walk(browser, axe, base, width, height)
			print(f"{width}px: walked {done} of {expected} tabs")
			for (rule, impact, text), places in sorted(found.items()):
				print(f"  {rule} [{impact}] {text}: {len(places)} element(s)")
				for html, where in places.items():
					print(f"      {html}   <- {', '.join(sorted(where))[:120]}")
			for line in wide + [f"not reached: {u}" for u in unreached]:
				print(" ", line)
			bad = bad or bool(found or wide or unreached) or not expected or done != expected
		browser.close()
	print("FAILED" if bad else "PASSED")
	sys.exit(1 if bad else 0)


if __name__ == "__main__":
	main()

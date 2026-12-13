"""Company walk: choose each company at the top of the UK VAT page and read what every screen then shows.

    WALK_PASSWORD=... python3 walk_companies.py http://localhost:8078 "<default company>"

Needs _two_company_site.py set up and serving. Walks as Preparer, Approver, a user limited to the second company
and a System Manager: dashboard, reports, schedules, nine boxes, prepare, approve, history, VAT Return report.
The expected figures are worked by hand: 1,000 sale and 400 purchase; 300 sale, 100 credit note, 50 purchase.
"""

import os
import re
import sys

from playwright.sync_api import sync_playwright

BASE, FIRST, SECOND = sys.argv[1], sys.argv[2], "Zikpro Second UK"
REPORT = f"{BASE}/app/query-report/VAT%20Return"
BOXES = {FIRST: ("200.00", "0.00", "200.00", "87.00", "113.00", "1,000.00", "400.00", "0.00", "0.00"),
		 SECOND: ("40.00", "0.00", "40.00", "13.00", "27.00", "200.00", "50.00", "0.00", "0.00")}
HMRC = {FIRST: ("1,111.00", "111.00", "1,111.50", "1 of 4"), SECOND: ("2,222.00", "1,222.00", "2,222.50", "2 of 4")}
SALE = {FIRST: "1,000.00", SECOND: "300.00"}
SCHEDULE = {FIRST: "77.00", SECOND: "33.00"}
EXPECTED_CHECKS = 51
results, errors = [], []


def check(label, passed, seen=""):
	results.append(bool(passed))
	print("ok  " if passed else "FAIL", label, "" if passed else str(seen)[:1200], flush=True)


def other(company):
	return SECOND if company == FIRST else FIRST


def settle(page, ms=1800):
	page.wait_for_load_state("networkidle")
	page.wait_for_timeout(ms)


def has(text, amount):
	return re.search(rf"(?<![\d,.]){re.escape(amount)}(?!\d)", text)


def login(browser, user):
	page = browser.new_context(viewport={"width": 1366, "height": 900}, locale="en-GB").new_page()
	answer = page.request.post(f"{BASE}/api/method/login", data={"usr": f"{user}@example.com", "pwd": os.environ["WALK_PASSWORD"]})
	assert answer.status == 200, f"login {answer.status}"
	# "Filter missing" is Frappe's own way of saying no return is chosen yet; this server has no socket.io
	page.on("pageerror", lambda e: "Filter missing" in str(e) or errors.append(f"{user}: {e}"))
	page.on("response", lambda r: r.status < 400 or "/socket.io/" in r.url or errors.append(f"{user}: {r.status} {r.url[:160]}"))
	page.goto(f"{BASE}/app/vat-cockpit")
	page.wait_for_selector(".vat-cockpit .vc-tab")
	settle(page)
	return page


def body(page):
	return page.locator(".vat-cockpit .vc-body").inner_text()


def tab(page, name):
	page.locator(".vat-cockpit .vc-tab", has_text=name).click()
	settle(page)
	return body(page)


def choose(page, company):
	page.select_option("#vc-company", company)
	settle(page)


def open_period(page):
	tab(page, "Prepare Return")
	page.locator(".vc-period").first.click()
	settle(page, 2500)
	return [re.search(r"£([\d,.]+)", row)[1] for row in re.findall(r"^[1-9]\t.*£.*$", body(page), re.M)]


def screens(page, who, company):
	text = tab(page, "Dashboard")
	check(f"{who}, {company}: HMRC's charges, what is owed, payments and penalty points",
		  all(has(text, v) for v in HMRC[company]) and not any(has(text, v) for v in HMRC[other(company)]), text)
	tab(page, "Reports")
	dates = page.locator(".vc-body input[type=date]")
	dates.nth(0).fill("2017-10-01")
	dates.nth(1).fill("2017-12-31")
	page.locator(".vc-body button", has_text="Apply").click()
	settle(page)
	text = body(page)
	for what, values in (("transactions report", SALE), ("adjustment schedules", SCHEDULE)):
		check(f"{who}, {company}: {what}", has(text, values[company]) and not has(text, values[other(company)]), text)
	boxes = open_period(page)
	check(f"{who}, {company}: nine boxes", tuple(boxes) == BOXES[company], boxes)


def file_second_company(preparer, approver):
	choose(preparer, SECOND)
	open_period(preparer)
	preparer.locator(".vc-body button:visible", has_text="send for approval").click()
	settle(preparer, 2500)
	choose(approver, FIRST)
	text = tab(approver, "Prepare Return")
	approve = approver.locator("button", has_text="Approve & file")
	check(f"approver, {FIRST}: nothing waits for approval", approve.count() == 0, text)
	choose(approver, SECOND)
	text = tab(approver, "Prepare Return")
	check(f"approver, {SECOND}: its return waits", approve.count() == 1 and has(text, "27.00"), text)
	approve.click()
	dialog = approver.locator(".modal.show")
	dialog.wait_for()
	check("the declaration names the company", SECOND in dialog.inner_text() and FIRST not in dialog.inner_text(), dialog.inner_text())
	dialog.get_by_role("button", name="Yes").click()
	settle(approver, 3000)
	check("approved and filed", "Approved and filed" in body(approver), body(approver))
	text = tab(approver, "History")
	check(f"approver, {SECOND}: history shows it filed", "Fulfilled" in text, text)
	approver.locator("button", has_text="View return").first.click()
	settle(approver)
	text = body(approver)
	check("the return HMRC holds", all(has(text, v) for v in ("40.00", "13.00", "27.00")), text)
	second = re.search(r"software as\s+(\S+)", text)[1]
	choose(approver, FIRST)
	text = tab(approver, "History")
	check(f"approver, {FIRST}: history shows nothing filed", "Open" in text and "Fulfilled" not in text, text)
	choose(preparer, FIRST)
	open_period(preparer)
	preparer.locator(".vc-body button:visible", has_text="send for approval").click()
	settle(preparer, 2500)
	first = re.search(r"VAT-RET-\d+-\d+", preparer.evaluate(
		"async c => JSON.stringify(await frappe.db.get_list('UK MTD VAT Return', {filters: {company: c, reference_key: 'TC17'}}))", FIRST))[0]
	return {FIRST: first, SECOND: second}


def report(page, who, companies, names):
	def value(field):
		return page.evaluate("f => frappe.query_report.get_filter_value(f)", field)

	def shows(company):
		return tuple(re.findall(r"£ ?([\d,.]+)", page.locator(".report-summary").inner_text())) == BOXES[company] and not messages.count()

	messages, choice = page.locator(".modal.show"), page.locator(".page-form select").first
	page.goto(REPORT)
	settle(page, 2500)
	offered = choice.locator("option").all_inner_texts()
	check(f"{who}: report offers their companies and no message", offered == companies and value("company") == companies[0] and not messages.count(),
		  f"{offered} {messages.all_inner_texts()}")
	for company in companies:
		choice.focus()
		choice.select_option(company)
		settle(page, 800)
		page.locator('.page-form input[data-fieldname="vat_return"]').click()
		options = page.locator(".awesomplete [role=option]:visible")
		options.first.wait_for()
		settle(page, 800)
		listed = " ".join(options.all_inner_texts())
		check(f"{who}, {company}: report lists its returns", names[company] in listed and names[other(company)] not in listed, listed)
		options.filter(has_text=names[company]).first.click()
		settle(page, 2500)
		check(f"{who}, {company}: report shows its boxes", shows(company), page.locator(".report-summary").inner_text())
	page.goto(f"{REPORT}?vat_return={names[SECOND]}")
	settle(page, 3500)
	check(f"{who}: report opened from a link", value("company") == SECOND and shows(SECOND), value("company"))


def main():
	with sync_playwright() as p:
		browser = p.chromium.launch()
		pages = {who: login(browser, user) for who, user in (
			("preparer", "tc_prep"), ("approver", "tc_appr"), ("limited", "tc_second"), ("manager", "tc_sysm"))}
		for who in ("preparer", "manager"):
			for company in (SECOND, FIRST):
				choose(pages[who], company)
				screens(pages[who], who, company)
		limited = pages["limited"]
		check("limited: one company, nothing to choose", limited.locator("#vc-company").count() == 0
			  and SECOND in limited.locator(".vc-company").inner_text())
		screens(limited, "limited", SECOND)
		refused = limited.request.get(f"{BASE}/api/method/zikpro_uk_vat.cockpit.get_return_figures", params={
			"from_date": "2017-10-01", "to_date": "2017-12-31", "company": FIRST})
		check("limited: refused the other company's boxes", refused.status == 403, refused.status)
		names = file_second_company(pages["preparer"], pages["approver"])
		for who, page in pages.items():
			report(page, who, [SECOND] if who == "limited" else [FIRST, SECOND], names)
		browser.close()
	print(f"{sum(results)} of {len(results)} checks passed, {EXPECTED_CHECKS} expected; page errors: {errors or 'none'}")
	sys.exit(0 if all(results) and len(results) == EXPECTED_CHECKS and not errors else 1)


if __name__ == "__main__":
	main()

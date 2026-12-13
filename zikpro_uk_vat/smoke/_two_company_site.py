"""Two companies with different figures on a LOCAL test site, served with HMRC answered from here by VAT number.

    cd <bench>/sites
    WALK_PASSWORD=... ../env/bin/python <app>/smoke/_two_company_site.py setup <site>
    ../env/bin/python <app>/smoke/_two_company_site.py serve <site> 8078      (then run walk_companies.py)
    ../env/bin/python <app>/smoke/_two_company_site.py clean <site>

It writes test invoices and users: never run it on a site that holds real books. Nothing reaches HMRC.
"""

import json
import os
import re
import sys

import frappe

from frappe.utils.password import update_password

from zikpro_uk_vat import cockpit
from zikpro_uk_vat.tests import test_companies as t

SYSM, FIRST_VRN = "tc_sysm@example.com", "166804280"
USERS = {
	t.PREP: cockpit.PREPARER_ROLE, t.APPR: cockpit.APPROVER_ROLE, t.ONLY_SECOND: cockpit.PREPARER_ROLE, SYSM: "System Manager"}


def _token(company):
	return "walk-token-" + company.replace(" ", "")


def _sign_in(on):
	for company in (FIRST, t.SECOND):
		doc = frappe.get_doc(cockpit.VAT_SETTINGS, {"company": company})
		doc.access_token = _token(company) if on else None
		doc.flags.clear_stored_secrets = not on
		doc.save(ignore_permissions=True)


def setup():
	t._clean()
	t._second_company()
	assert not frappe.db.get_value("Company", FIRST, "uk_vat_registration_number"), "this site has a real VAT number"
	frappe.db.set_value("Company", FIRST, "uk_vat_registration_number", FIRST_VRN)
	for user, role in USERS.items():
		t._user(user, [role])
		frappe.db.set_value("User", user, "enabled", 1)
		update_password(user, os.environ["WALK_PASSWORD"])
	t._only(t.ONLY_SECOND, t.SECOND)
	for company, sale, refund, purchase, adjustment in ((FIRST, 1000, 0, 400, 7), (t.SECOND, 300, 100, 50, 3)):
		sold = t._invoice(company, sale)
		if refund:
			t._invoice(company, refund, returns=sold)
		t._invoice(company, purchase, doctype=cockpit.PURCHASE_INVOICE)
		frappe.get_doc({
			"doctype": cockpit.VAT_ADJUSTMENT_SCHEDULE, "company": company, "schedule_type": "Bad Debt Relief",
			"trigger_date": t.DAY, "vat_box": "Box 4", "amount": adjustment * 11, "reason": t.TAG,
		}).insert(ignore_permissions=True)
		cockpit.create_adjustment(t.DAY, "Other", "Box 4", adjustment, t.TAG, company=company)
	_sign_in(True)


def clean():
	_sign_in(False)
	t._clean()
	frappe.db.set_value("Company", FIRST, "uk_vat_registration_number", None)
	for user in USERS:
		frappe.db.set_value("User", user, "enabled", 0)


class Answer:
	headers, request = {}, None

	def __init__(self, status_code, body):
		self.status_code, self.body, self.text = status_code, body, json.dumps(body)

	def json(self):
		return self.body


def serve():
	"""HMRC's answers differ per VAT number, and a call made with the other company's sign-in fails."""
	known = {FIRST_VRN: (FIRST, 1111), frappe.db.get_value("Company", t.SECOND, "uk_vat_registration_number"): (t.SECOND, 2222)}
	filed = {}
	period = {"from": t.PERIOD[0], "to": t.PERIOD[1]}

	def hmrc(method, url, headers=None, params=None, json=None, **kwargs):
		vrn, what = re.search(r"/organisations/vat/(\d+)/([a-z]+)", url).groups()
		company, amount = known[vrn]
		if headers["Authorization"] != f"Bearer {_token(company)}":
			return Answer(403, {"code": "CLIENT_OR_AGENT_NOT_AUTHORISED"})
		if what == "obligations":
			row = {"periodKey": t.KEY, "start": t.PERIOD[0], "end": t.PERIOD[1], "due": "2018-02-07", "status": "F" if vrn in filed else "O"}
			wanted = (params or {}).get("status")
			return Answer(200, {"obligations": [row] if wanted in (None, row["status"]) else []})
		if what == "liabilities":
			return Answer(200, {"liabilities": [{"taxPeriod": period, "type": "VAT Return Debit Charge", "due": "2018-02-07",
												  "originalAmount": amount, "outstandingAmount": amount - 1000}]})
		if what == "payments":
			return Answer(200, {"payments": [{"amount": amount + 0.5, "received": "2018-01-05"}]})
		if what == "penalties":
			return Answer(200, {"lateSubmissionPenalty": {"summary": {"activePenaltyPoints": amount // 1111, "regimeThreshold": 4}}})
		if method.upper() == "POST":
			filed[vrn] = json
			return Answer(201, {"processingDate": "2018-01-20T10:00:00Z", "formBundleNumber": "999990000001", "paymentIndicator": "BANK"})
		return Answer(200, filed[vrn]) if vrn in filed else Answer(404, {"code": "NOT_FOUND"})

	frappe.destroy()
	cockpit.requests.request = hmrc
	from frappe.app import serve as run
	run(port=int(sys.argv[3]), no_reload=True, site=SITE, sites_path=".")


if __name__ == "__main__":
	action, SITE = sys.argv[1], sys.argv[2]
	frappe.init(SITE, sites_path=".")
	frappe.connect()
	FIRST = frappe.db.get_single_value("Global Defaults", "default_company")
	{"setup": setup, "serve": serve, "clean": clean}[action]()
	if action != "serve":
		frappe.db.commit()
		print(action, "done; default company:", FIRST)

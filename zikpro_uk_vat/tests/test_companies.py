"""One site, several companies: each has its own VAT number and files its own return.

* prove_each_company_has_its_own_return   figures, lists, ledger, report, draft and filing never mix
* prove_every_figure_is_the_companys_own  nine boxes, notes and HMRC calls; its own financial year and currency
* prove_company_access                    a user limited to one company can reach no other by any method
* prove_every_request_names_its_company   no method or screen can quietly fall back to the default company
"""

import ast
import inspect
import re

import frappe

from zikpro_uk_vat import cockpit
from zikpro_uk_vat.tests.test_live_filing_gates import _user

TAG = "TWOCOMPANIES"
SECOND = "Zikpro Second UK"
PERIOD = ("2017-10-01", "2017-12-31")
DAY = "2017-11-11"
KEY = "TC17"
RETURN = cockpit.UK_MTD_VAT_RETURN
ONLY_SECOND, PREP, APPR = "tc_second@example.com", "tc_prep@example.com", "tc_appr@example.com"

# Whitelisted methods that take no company, each with its reason.
NO_COMPANY = {
	"user_vat_roles": "about the user",
	"adjustment_options": "fixed lists",
	"schedule_options": "fixed lists",
	"compute_schedule_amount": "arithmetic on the numbers it is given",
	"cgs_preview": "arithmetic on the numbers it is given",
	"confirm_adjustment": "uses the document's own company",
	"cancel_adjustment": "uses the document's own company",
	"confirm_schedule": "uses the document's own company",
	"cancel_schedule": "uses the document's own company",
	"approve_and_submit": "uses the return's own company",
}


def _methods():
	"""{name: function} of every whitelisted method the cockpit module defines."""
	return {
		name: fn for name, fn in vars(cockpit).items()
		if inspect.isfunction(fn) and fn.__module__ == cockpit.__name__ and fn in frappe.whitelisted
	}


def _done(label, res):
	failed = [k for k, v in res.items() if not v]
	print(f"{label} {len(res) - len(failed)}/{len(res)}: {failed}", flush=True)
	return res


def _refused(fn, *args, **kwargs):
	"""Why it was refused, or False."""
	try:
		fn(*args, **kwargs)
	except frappe.PermissionError as e:
		return str(e) or "refused"
	finally:
		frappe.clear_messages()
	return False


def _refused_for_the_company(fn, **kwargs):
	# a method may also refuse this user for their role; only the company refusal counts here
	return "do not have access to the VAT of company" in (_refused(fn, **kwargs) or "")


def _second_company():
	if not frappe.db.exists("Company", SECOND):
		frappe.get_doc({
			"doctype": "Company", "company_name": SECOND, "abbr": "ZSU", "default_currency": "GBP",
			"country": "United Kingdom", "create_chart_of_accounts_based_on": "Standard Template",
		}).insert(ignore_permissions=True)
	frappe.db.set_value("Company", SECOND, "uk_vat_registration_number", "567643604")
	if not frappe.db.exists(cockpit.VAT_SETTINGS, {"company": SECOND}):
		# the way a user does it: choose the company, open Settings, press Save, set up the accounts
		assert cockpit.save_settings(vat_accounting_scheme=cockpit.ACCRUAL, company=SECOND)["ok"]
	assert cockpit.setup_vat_defaults(company=SECOND)["ok"]
	frappe.db.commit()


def _invoice(company, net, doctype="Sales Invoice", returns=None):
	"""`net` plus 20% VAT: a sale, a purchase, or with `returns` the credit note of that invoice."""
	sale = doctype == "Sales Invoice"
	account, sign = {"company": company, "is_group": 0}, -1 if returns else 1
	centre = frappe.db.get_value("Cost Center", account, "name")
	with cockpit.working_on(company):
		vat_account = cockpit.vat_accounts(cockpit.OUTPUT_VAT if sale else cockpit.INPUT_VAT)[0]
	party = "Customer" if sale else "Supplier"
	doc = frappe.get_doc({
		"doctype": doctype, "company": company, "set_posting_time": 1, "posting_date": DAY, "remarks": TAG,
		party.lower(): frappe.db.get_value(party, {"disabled": 0}, "name"),
		"is_return": 1 if returns else 0, "return_against": returns, "bill_no": frappe.generate_hash(length=8),
		"debit_to" if sale else "credit_to": frappe.db.get_value(
			"Account", {**account, "account_type": "Receivable" if sale else "Payable"}, "name"),
		"items": [{"item_name": TAG, "description": TAG, "qty": sign, "rate": net, "uom": "Nos", "cost_center": centre,
				   "income_account" if sale else "expense_account": frappe.db.get_value(
					   "Account", {**account, "root_type": "Income" if sale else "Expense"}, "name")}],
		"taxes": [{"charge_type": "Actual", "account_head": vat_account, "description": "VAT 20%",
				   "tax_amount": sign * net * 0.2, "cost_center": centre}],
	})
	doc.set_missing_values()
	doc.insert(ignore_permissions=True)
	doc.submit()
	return doc.name


def _clean(settings_too=True):
	frappe.set_user("Administrator")
	frappe.flags.uk_vat_company = None
	for name in frappe.get_all(RETURN, filters={"reference_key": KEY}, pluck="name"):
		frappe.db.delete("VAT Ledger Entry", {"vat_return": name})
		frappe.db.set_value(RETURN, name, "docstatus", 0)
		frappe.delete_doc(RETURN, name, force=True, ignore_permissions=True)
	for dt in (cockpit.VAT_ADJUSTMENT_SCHEDULE, cockpit.VAT_ADJUSTMENT):
		for name in frappe.get_all(dt, filters={"reason": TAG}, pluck="name"):
			doc = frappe.get_doc(dt, name)
			if doc.docstatus == 1:
				doc.cancel()
			frappe.delete_doc(dt, name, force=True, ignore_permissions=True)
	for dt in ("Sales Invoice", "Purchase Invoice"):
		# credit notes first: an invoice with one cannot be cancelled
		for name in frappe.get_all(dt, filters={"remarks": TAG}, order_by="is_return desc", pluck="name"):
			doc = frappe.get_doc(dt, name)
			if doc.docstatus == 1:
				doc.cancel()
			frappe.delete_doc(dt, name, force=True, ignore_permissions=True)
	frappe.db.delete("User Permission", {"user": ["in", [ONLY_SECOND, PREP, APPR]]})
	if settings_too and frappe.db.exists(cockpit.VAT_SETTINGS, {"company": SECOND}):
		frappe.delete_doc(cockpit.VAT_SETTINGS, SECOND, force=True, ignore_permissions=True)
	frappe.clear_cache()
	frappe.db.commit()


def _only(user, company):
	frappe.get_doc({"doctype": "User Permission", "user": user, "allow": "Company",
					"for_value": company, "apply_to_all_doctypes": 1}).insert(ignore_permissions=True)
	frappe.clear_cache(user=user)


def prove_each_company_has_its_own_return():
	first = frappe.db.get_single_value("Global Defaults", "default_company")
	res, filed = {}, []
	_clean()
	_second_company()
	_user(PREP, [cockpit.PREPARER_ROLE])
	_user(APPR, [cockpit.APPROVER_ROLE])
	saved = {n: getattr(cockpit, n) for n in ("get_return", "_connection", "_file_to_hmrc")}

	def figures(company=None):
		return cockpit.get_return_figures(*PERIOD, company=company)["boxes"]

	try:
		before = {c: figures(c) for c in (first, SECOND)}
		invoices = {first: _invoice(first, 1000), SECOND: _invoice(SECOND, 300)}
		moved = {c: figures(c)["box1"] - before[c]["box1"] for c in (first, SECOND)}
		res["first_company_counts_only_its_own_sale"] = moved[first] == 200
		res["second_company_counts_only_its_own_sale"] = moved[SECOND] == 60
		res["no_company_named_means_the_default_one"] = figures() == figures(first)
		# through Frappe's own argument filter, as the browser's request goes
		res["a_request_can_name_the_company"] = frappe.call(
			"zikpro_uk_vat.cockpit.get_return_figures", from_date=PERIOD[0], to_date=PERIOD[1],
			company=SECOND, cmd="x")["boxes"] == figures(SECOND)
		res["nothing_is_remembered_after_a_request"] = not frappe.flags.get("uk_vat_company")

		listed = {r["name"] for r in cockpit.get_vat_transactions(*PERIOD, company=SECOND)["rows"]}
		res["transactions_list_one_company"] = invoices[SECOND] in listed and invoices[first] not in listed
		rows = cockpit.reconcile_period(*PERIOD, company=SECOND)["rows"]
		res["reconciles_to_its_own_ledger_accounts"] = all(r["diff"] == 0 for r in rows)
		res["ledger_uses_the_invoices_own_vat_account"] = frappe.db.get_value(
			"VAT Ledger Entry", {"source_name": invoices[SECOND], "event_type": "Accrued"}, "vat_amount") == 60

		start = figures(first)["box4"], figures(SECOND)["box4"]
		made = cockpit.create_adjustment(DAY, "Other", "Box 4", 10, TAG, company=SECOND)["name"]
		res["adjustment_belongs_to_the_chosen_company"] = (
			frappe.db.get_value(cockpit.VAT_ADJUSTMENT, made, "company") == SECOND
			and (figures(first)["box4"], figures(SECOND)["box4"]) == (start[0], start[1] + 10))
		# submitted from its own form, where no company has been chosen, and the default one is on Cash
		scheme = frappe.db.get_value(cockpit.VAT_SETTINGS, {"company": first}, "vat_accounting_scheme")
		frappe.db.set_value(cockpit.VAT_SETTINGS, {"company": first}, "vat_accounting_scheme", cockpit.CASH)
		from zikpro_uk_vat import vat_ledger
		vat_ledger.record_adjustment(frappe.get_doc(cockpit.VAT_ADJUSTMENT, made))
		frappe.db.set_value(cockpit.VAT_SETTINGS, {"company": first}, "vat_accounting_scheme", scheme)
		res["adjustment_entry_has_its_companys_basis"] = frappe.db.get_value(
			"VAT Ledger Entry", {"source_name": made}, "basis") == "Accrual"
		due = {c: cockpit.create_schedule(cockpit.CAPITAL_GOODS_SCHEME, DAY, "Box 4", 5, TAG, company=c)["name"]
			   for c in (first, SECOND)}
		cockpit.run_schedule_generation(company=SECOND)
		status = {c: frappe.db.get_value(cockpit.VAT_ADJUSTMENT_SCHEDULE, n, "status") for c, n in due.items()}
		res["generate_due_acts_on_one_company"] = status == {first: "Pending", SECOND: "Claimed"}

		# HMRC gives every business the same period keys, so a key alone never identifies a return.
		cockpit.get_return = lambda period_key: {"ok": True, "filed": False}
		def connected(company=None):
			conn = saved["_connection"](company)
			return {**conn, "connected": True, "vrn_mismatch": False, "vrn": conn["vrn"] or "567643603"}

		cockpit._connection = connected
		cockpit._file_to_hmrc = lambda c, key, boxes: filed.append((c["company"], c["vrn"], c["settings"], boxes)) or {
			"ok": True, "receipt": {"formBundleNumber": "TC-BUNDLE"}, "header_warning": "TC warning"}
		frappe.set_user(PREP)
		draft = {c: cockpit.prepare_return(KEY, *PERIOD, company=c)["return_name"] for c in (first, SECOND)}
		res["same_period_key_makes_two_drafts"] = draft[first] != draft[SECOND] and {
			frappe.db.get_value(RETURN, n, "company") for n in draft.values()} == {first, SECOND}
		frappe.set_user(APPR)
		waiting = {r["name"] for r in cockpit.list_pending_approvals(company=SECOND)["rows"]}
		res["approver_sees_the_chosen_companys_drafts"] = draft[SECOND] in waiting and draft[first] not in waiting
		# the page is on the first company; the return is the second's
		with cockpit.working_on(first):
			done = cockpit.approve_and_submit(draft[SECOND], finalised=True)
		res["filed_with_the_returns_own_company"] = done["ok"] and filed == [
			(SECOND, "567643604", SECOND, figures(SECOND))]
		res["approver_is_shown_the_header_warning"] = done["header_warning"] == "TC warning"
		frappe.set_user("Administrator")
		res["an_approved_return_marks_its_invoices_as_claimed"] = frappe.db.get_value(
			"Sales Invoice", invoices[SECOND], "vat_status") == "Claimed" and frappe.db.get_value(
			"VAT Ledger Entry", {"vat_return": draft[SECOND], "source_name": invoices[SECOND]}, "vat_amount") == 60
		res["and_no_other_companys"] = frappe.db.get_value(
			"Sales Invoice", invoices[first], "vat_status") == "Not claimed"
		res["an_approved_return_keeps_its_rate_summary"] = frappe.db.count(
			"VAT Return Rate Summary", {"parent": draft[SECOND]}) > 0
		res["the_other_draft_is_untouched"] = frappe.db.get_value(RETURN, draft[first], "docstatus") == 0
		res["filed_list_shows_it_for_its_company_only"] = (
			KEY in cockpit.get_filed_returns(company=SECOND)["by_key"]
			and KEY not in cockpit.get_filed_returns(company=first)["by_key"])

		from zikpro_uk_vat.zikpro_uk_vat.report.vat_return.vat_return import execute
		printed = execute({"vat_return": draft[SECOND]})
		res["report_prints_the_returns_own_company"] = (
			printed[4][0]["value"] == figures(SECOND)["box1"]
			and {r["invoice"] for r in printed[1]} & set(invoices.values()) == {invoices[SECOND]})
		res["a_filed_return_prints_as_filed"] = "as filed" in printed[2] and "no longer add up" not in printed[2]
		_invoice(SECOND, 50)  # posted into the period after filing
		later = execute({"vat_return": draft[SECOND]})
		res["still_as_filed_after_a_late_invoice"] = (
			[b["value"] for b in later[4]] == [b["value"] for b in printed[4]] and "no longer add up" in later[2])
	finally:
		for name, fn in saved.items():
			setattr(cockpit, name, fn)
		frappe.db.rollback()
		_clean()
	return _done("TWO COMPANIES PROOF", res)


class _Answer:
	status_code, headers, text, request = 200, {}, "{}", None

	def json(self):
		return {"obligations": [], "liabilities": [], "payments": []}


def prove_every_figure_is_the_companys_own():
	first = frappe.db.get_single_value("Global Defaults", "default_company")
	res, extra = {}, []
	_clean()
	_second_company()
	vrn = {first: frappe.db.get_value("Company", first, "uk_vat_registration_number"), SECOND: "567643604"}
	saved = cockpit._connection, cockpit.requests.request

	def boxes(company):
		return cockpit.get_return_figures(*PERIOD, company=company)["boxes"]

	try:
		before = {c: boxes(c) for c in (first, SECOND)}
		for company, sale, refund, purchase in ((first, 1000, 0, 400), (SECOND, 300, 100, 50)):
			sold = _invoice(company, sale)
			if refund:
				_invoice(company, refund, returns=sold)
			_invoice(company, purchase, doctype=cockpit.PURCHASE_INVOICE)
		for company, expected in (
			(first, {"box1": 200, "box3": 200, "box4": 80, "box6": 1000, "box7": 400}),
			(SECOND, {"box1": 40, "box3": 40, "box4": 10, "box6": 200, "box7": 50}),
		):
			now = boxes(company)
			moved = {k: round(now[k] - before[company][k], 2) for k in now if k != "box5"}
			res[f"nine_boxes:{company}"] = moved == {"box2": 0, "box8": 0, "box9": 0, **expected} and (
				now["box5"] == round(abs(now["box3"] - now["box4"]), 2))
		notes = cockpit.calculation_notes(*PERIOD, company=SECOND)
		res["notes_count_its_own_documents"] = notes["identity"]["company"] == SECOND and [
			notes["counts"][k] for k in ("sales_invoices", "sales_credit_notes", "purchase_invoices")] == [1, 1, 1]

		# what is asked of HMRC: this company's VAT number, with this company's own sign-in
		asked = []
		cockpit.requests.request = lambda method, url, **k: asked.append((url, k["headers"]["Authorization"])) or _Answer()
		for company in (first, SECOND):
			doc = frappe.get_doc(cockpit.VAT_SETTINGS, {"company": company})
			doc.access_token = f"token of {company}"
			doc.save(ignore_permissions=True)
		cockpit._connection = lambda company=None: {
			**saved[0](company), "connected": True, "vrn": vrn[saved[0](company)["company"]] or "999999999"}
		for company in (first, SECOND):
			asked.clear()
			for method in ("get_obligations", "get_liabilities", "get_payments", "get_penalties"):
				getattr(cockpit, method)(company=company)
			cockpit.get_return(KEY, company=company)
			res[f"asks_hmrc_about:{company}"] = len(asked) == 5 and all(
				f"/vat/{vrn[company] or '999999999'}/" in url and bearer == f"Bearer token of {company}"
				for url, bearer in asked)
		cockpit._connection, cockpit.requests.request = saved

		year = frappe.get_doc({
			"doctype": "Fiscal Year", "year": TAG, "companies": [{"company": SECOND}],
			"year_start_date": frappe.utils.add_days(frappe.utils.nowdate(), -100),
			"year_end_date": frappe.utils.add_days(frappe.utils.add_years(
				frappe.utils.add_days(frappe.utils.nowdate(), -100), 1), -1)})
		extra.append(year.insert(ignore_permissions=True))
		res["uses_its_own_financial_year"] = cockpit.get_settings(company=SECOND)["current_vat_year"] == TAG
		res["and_not_another_companys"] = cockpit.get_settings(company=first)["current_vat_year"] != TAG

		theirs = frappe.db.get_value("Sales Invoice", {"company": first, "remarks": TAG}, "name")
		for label, doc in (
			("schedule", {"doctype": cockpit.VAT_ADJUSTMENT_SCHEDULE, "schedule_type": "Bad Debt Relief",
						  "trigger_date": DAY, "reference_doctype": "Sales Invoice", "reference_name": theirs}),
			("adjustment", {"doctype": cockpit.VAT_ADJUSTMENT, "adjustment_type": "Other", "posting_date": DAY,
							"origin_doctype": "Sales Invoice", "origin_name": theirs}),
		):
			for company in (first, SECOND):
				try:
					frappe.get_doc({**doc, "company": company, "vat_box": "Box 4", "amount": 5, "reason": TAG}).insert(
						ignore_permissions=True)
					allowed = True
				except frappe.ValidationError as e:
					allowed = "belongs to" not in str(e)
				finally:
					frappe.clear_messages()
				res[f"{label}_about_the_first_companys_invoice:{company}"] = allowed == (company == first)
		template = frappe.db.get_value("Item Tax Template", {"company": first}, "name")
		res["takes_no_template_of_another_company"] = first != SECOND and bool(template) and "is not a template of" in (
			cockpit.save_vat_treatments([{"item_tax_template": template, "vat_treatment": "Exempt"}], company=SECOND)["message"])

		frappe.db.set_value("Company", SECOND, "default_currency", "EUR")
		frappe.clear_cache()
		refused = cockpit.get_return_figures(*PERIOD, company=SECOND)
		res["books_in_euros_are_not_filed_as_pounds"] = not refused["ok"] and "EUR" in refused["message"]
		cockpit._connection = lambda company=None: {**saved[0](company), "connected": True}
		cockpit._file_to_hmrc, filing = (lambda *a: asked.append("FILED")), cockpit._file_to_hmrc
		cockpit.get_return, view = (lambda period_key: {"ok": True, "filed": False}), cockpit.get_return
		asked.clear()
		try:
			res["nor_prepared_or_submitted"] = not asked and not any(out["ok"] for out in (
				cockpit.submit_return(KEY, *PERIOD, finalised=True, company=SECOND),
				cockpit.prepare_return(KEY, *PERIOD, company=SECOND)))
		finally:
			cockpit._file_to_hmrc, cockpit.get_return = filing, view
		res["the_other_company_is_unaffected"] = cockpit.get_return_figures(*PERIOD, company=first)["ok"]
	finally:
		cockpit._connection, cockpit.requests.request = saved
		frappe.db.rollback()
		frappe.db.set_value("Company", SECOND, "default_currency", "GBP")
		doc = frappe.get_doc(cockpit.VAT_SETTINGS, {"company": first})
		doc.access_token, doc.flags.clear_stored_secrets = None, True
		doc.save(ignore_permissions=True)
		_clean()
		for doc in extra:
			frappe.delete_doc(doc.doctype, doc.name, force=True, ignore_permissions=True)
		frappe.db.commit()
	return _done("COMPANY FIGURES PROOF", res)


def _report_opens(run):
	"""Run the VAT Return report as Desk does. With no return chosen it must ask for one, not refuse the user."""
	try:
		run("VAT Return", {})
	except frappe.ValidationError as e:
		if isinstance(e, frappe.PermissionError) or "select a VAT Return" not in str(e):
			raise frappe.PermissionError(str(e)) from e


def prove_company_access():
	first = frappe.db.get_single_value("Global Defaults", "default_company")
	res = {}
	_clean()
	_second_company()
	_user(ONLY_SECOND, [cockpit.PREPARER_ROLE, cockpit.APPROVER_ROLE])
	_user(PREP, [cockpit.PREPARER_ROLE])
	_only(ONLY_SECOND, SECOND)
	with cockpit.working_on(first):
		adjustment = cockpit.create_adjustment(DAY, "Other", "Box 4", 10, TAG)["name"]
	dummy = {"from_date": PERIOD[0], "to_date": PERIOD[1], "period_key": KEY, "accounts": [], "treatments": [],
			 "posting_date": DAY, "adjustment_type": "Other", "vat_box": "Box 4", "amount": 10, "reason": TAG,
			 "schedule_type": cockpit.CAPITAL_GOODS_SCHEME, "trigger_date": DAY, "total_input_vat": 1,
			 "intervals": 5, "acquisition_date": DAY, "baseline_use_pct": 100}
	try:
		frappe.set_user(PREP)
		names = [c["name"] for c in cockpit.get_companies()["companies"]]
		res["unlimited_user_chooses_between_both"] = names[0] == first and SECOND in names
		res["and_starts_on_the_default"] = cockpit.get_companies()["current"] == first
		# a Link filter asks the server for the record: a user who may not read it gets a refusal over the report
		with open(frappe.get_app_path("zikpro_uk_vat", "zikpro_uk_vat", "report", "vat_return", "vat_return.js")) as f:
			linked = re.findall(r'fieldtype: "Link",\s*options: "([^"]+)"', f.read())
		res["can_use_every_filter_of_the_report"] = bool(linked) and all(frappe.has_permission(d) for d in linked)

		frappe.set_user(ONLY_SECOND)
		mine = cockpit.get_companies()
		res["limited_user_sees_one"] = [c["name"] for c in mine["companies"]] == [SECOND]
		res["and_starts_on_it"] = mine["current"] == SECOND
		res["and_gets_it_when_none_is_named"] = cockpit.get_settings()["company"] == SECOND
		res["and_can_work_on_it"] = cockpit.get_return_figures(*PERIOD, company=SECOND)["ok"]
		tried = 0
		for name, fn in _methods().items():
			signature = inspect.signature(fn).parameters
			if "company" not in signature:
				continue
			args = {k: v for k, v in dummy.items() if k in signature}
			res[f"refused:{name}"] = _refused_for_the_company(fn, company=first, **args)
			res[f"unknown_refused:{name}"] = _refused_for_the_company(fn, company="No Such Company", **args)
			tried += 1
		res["tried_every_method_with_a_company"] = tried == len(_methods()) - len(NO_COMPANY) and tried >= 30
		from frappe.desk.query_report import run

		res["can_run_the_report"] = not _refused(_report_opens, run)
		waiting = {}
		frappe.set_user("Administrator")
		for doctype, date, kind in (
			(cockpit.VAT_ADJUSTMENT, "posting_date", {"adjustment_type": "Other"}),
			(cockpit.VAT_ADJUSTMENT_SCHEDULE, "trigger_date", {"schedule_type": "Bad Debt Relief"}),
		):
			waiting[doctype] = frappe.get_doc({
				"doctype": doctype, "company": first, date: DAY, "vat_box": "Box 4", "amount": 10, "reason": TAG, **kind,
			}).insert(ignore_permissions=True).name
		for scope in ("every document", "VAT Settings only"):  # the two ways to set the limit
			if scope != "every document":
				frappe.set_user("Administrator")
				frappe.db.set_value("User Permission", {"user": ONLY_SECOND}, {
					"apply_to_all_doctypes": 0, "applicable_for": cockpit.VAT_SETTINGS})
				frappe.clear_cache(user=ONLY_SECOND)
			frappe.set_user(ONLY_SECOND)
			for fn, name in (
				(cockpit.confirm_adjustment, waiting[cockpit.VAT_ADJUSTMENT]),
				(cockpit.cancel_adjustment, adjustment),
				(cockpit.confirm_schedule, waiting[cockpit.VAT_ADJUSTMENT_SCHEDULE]),
				(cockpit.cancel_schedule, waiting[cockpit.VAT_ADJUSTMENT_SCHEDULE]),
			):
				res[f"limit on {scope}: refused {fn.__name__}"] = _refused_for_the_company(fn, name=name)
			if scope == "every document":
				for doctype in (cockpit.VAT_SETTINGS, RETURN, cockpit.VAT_ADJUSTMENT, cockpit.VAT_ADJUSTMENT_SCHEDULE,
								"VAT Ledger Entry", "HMRC Request Log"):
					res[f"lists_only_its_own:{doctype}"] = not frappe.get_list(doctype, filters={"company": first}, limit=1)
	finally:
		_clean()
	return _done("COMPANY ACCESS PROOF", res)


def prove_every_request_names_its_company():
	res = {}
	methods = _methods()
	without = {n for n, fn in methods.items() if "company" not in inspect.signature(fn).parameters}
	res["every_method_takes_a_company_or_has_a_reason"] = without == set(NO_COMPANY)
	res["scanned_the_module"] = len(methods) >= 40

	with open(inspect.getsourcefile(cockpit), encoding="utf-8") as f:
		tree = ast.parse(f.read())
	readers = {
		fn.name for fn in ast.walk(tree) if isinstance(fn, ast.FunctionDef)
		if any(isinstance(n, ast.Constant) and n.value == "default_company" for n in ast.walk(fn))
	}
	res["only_the_resolver_reads_the_default_company"] = readers == {"_vat_companies", "_company"}

	with open(frappe.get_app_path("zikpro_uk_vat", "public", "js", "vat_cockpit.bundle.js"), encoding="utf-8") as f:
		source = f.read()
	res["the_screen_has_one_way_to_call_the_server"] = source.count("frappe.call(") == 1
	res["and_it_sends_the_company"] = "return frappe.call({ ...opts, args: { ...opts.args, company: this.company" in source
	declaration = "__('<strong>UK HMRC Legal Declaration</strong>"
	res["both_declarations_say_whose_return_it_is"] = source.count(declaration) == 2 == sum(
		"this.whoseReturn(" in line for line in source.splitlines() if declaration in line)
	return _done("COMPANY ON EVERY REQUEST PROOF", res)

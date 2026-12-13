"""One site, several companies: each has its own VAT number and files its own return.

* prove_each_company_has_its_own_return   figures, lists, ledger, report, draft and filing never mix
* prove_company_access                    a user limited to one company can reach no other by any method
* prove_every_request_names_its_company   no method or screen can quietly fall back to the default company
"""

import ast
import inspect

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


def _invoice(company, net):
	account = {"company": company, "is_group": 0}
	with cockpit.working_on(company):
		vat_account = cockpit.vat_accounts(cockpit.OUTPUT_VAT)[0]
	doc = frappe.get_doc({
		"doctype": "Sales Invoice", "company": company, "set_posting_time": 1, "posting_date": DAY,
		"customer": frappe.db.get_value("Customer", {"disabled": 0}, "name"), "remarks": TAG,
		"debit_to": frappe.db.get_value("Account", {**account, "account_type": "Receivable"}, "name"),
		"items": [{"item_name": TAG, "description": TAG, "qty": 1, "rate": net, "uom": "Nos",
				   "income_account": frappe.db.get_value("Account", {**account, "root_type": "Income"}, "name"),
				   "cost_center": frappe.db.get_value("Cost Center", {"company": company, "is_group": 0}, "name")}],
		"taxes": [{"charge_type": "Actual", "account_head": vat_account, "description": "VAT 20%",
				   "tax_amount": net * 0.2,
				   "cost_center": frappe.db.get_value("Cost Center", {"company": company, "is_group": 0}, "name")}],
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
	for name in frappe.get_all("Sales Invoice", filters={"remarks": TAG}, pluck="name"):
		doc = frappe.get_doc("Sales Invoice", name)
		if doc.docstatus == 1:
			doc.cancel()
		frappe.delete_doc("Sales Invoice", name, force=True, ignore_permissions=True)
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
		res["the_other_draft_is_untouched"] = frappe.db.get_value(RETURN, draft[first], "docstatus") == 0
		res["filed_list_shows_it_for_its_company_only"] = (
			KEY in cockpit.get_filed_returns(company=SECOND)["by_key"]
			and KEY not in cockpit.get_filed_returns(company=first)["by_key"])

		from zikpro_uk_vat.zikpro_uk_vat.report.vat_return.vat_return import execute
		printed = execute({"vat_return": draft[SECOND]})
		res["report_prints_the_returns_own_company"] = (
			printed[4][0]["value"] == figures(SECOND)["box1"]
			and {r["invoice"] for r in printed[1]} & set(invoices.values()) == {invoices[SECOND]})
	finally:
		for name, fn in saved.items():
			setattr(cockpit, name, fn)
		frappe.db.rollback()
		_clean()
	return _done("TWO COMPANIES PROOF", res)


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
		res["cannot_remove_the_other_companys_adjustment"] = bool(_refused(cockpit.cancel_adjustment, adjustment))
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

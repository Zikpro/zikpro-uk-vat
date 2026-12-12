"""Server-side protection of the stored HMRC connection, and of adjustment entries.

* prove_settings_save_keeps_tokens   a save through the API that leaves a password field out (or
                                     blank) must not delete it and disconnect the business.
* prove_adjustment_entries           amounts are refused in words, the form does not choose a box
                                     for the user, and a cancelled schedule says so.
* prove_bad_debt_relief_repaid_once  a schedule acts once even when two payments pick it up, and
                                     a payment's submit is never committed half way through.
"""

import frappe
from frappe.utils.password import get_decrypted_password

from zikpro_uk_vat import cockpit, vat_adjustment_schedule
from zikpro_uk_vat.tests import test_ledger_lifecycle as ledger

TAG = "ADJTEST"


def _done(label, res):
	print(f"{label} {sum(map(bool, res.values()))}/{len(res)}: {res}", flush=True)
	return res


def prove_settings_save_keeps_tokens():
	from frappe.client import save

	res = {}
	name = cockpit._connection()["settings"]
	doc = frappe.get_doc(cockpit.VAT_SETTINGS, name)
	fields = [df.fieldname for df in doc.meta.get("fields", {"fieldtype": "Password"})]
	res["all_five_password_fields_covered"] = len(fields) == 5

	def stored():
		return {f: get_decrypted_password(cockpit.VAT_SETTINGS, name, f, raise_exception=False) for f in fields}

	try:
		want = {f: f"{TAG}-{f}" for f in fields}
		doc.update(want)
		doc.save(ignore_permissions=True)
		res["stored_to_start_with"] = stored() == want

		for label, blank in (("left_out", None), ("sent_blank", "")):
			payload = frappe.get_doc(cockpit.VAT_SETTINGS, name).as_dict()
			for f in fields:
				payload.pop(f, None) if blank is None else payload.update({f: blank})
			save(frappe.parse_json(frappe.as_json(payload)))
			res[f"kept_when_{label}"] = stored() == want

		doc = frappe.get_doc(cockpit.VAT_SETTINGS, name)
		doc.refresh_token = f"{TAG}-new"
		doc.save(ignore_permissions=True)
		res["a_new_value_still_replaces"] = stored()["refresh_token"] == f"{TAG}-new"

		# The connect step clears tokens HMRC did not authorise; that must still work.
		doc = frappe.get_doc(cockpit.VAT_SETTINGS, name)
		doc.access_token = doc.refresh_token = None
		doc.flags.clear_stored_secrets = True
		doc.save(ignore_permissions=True)
		left = stored()
		res["a_deliberate_clear_still_clears"] = not left["access_token"] and not left["refresh_token"]
	finally:
		frappe.db.rollback()
	return _done("SETTINGS KEEP TOKENS", res)


def _adjustment(**values):
	doc = frappe.new_doc(cockpit.VAT_ADJUSTMENT)
	doc.update({"company": frappe.db.get_single_value("Global Defaults", "default_company"),
				"posting_date": "2017-05-15", "adjustment_type": "Other", "vat_box": "Box 4",
				"amount": 10, "reason": TAG, **values})
	return doc


def _refusal(fn):
	try:
		fn()
		return ""
	except frappe.ValidationError as e:
		return str(e)


def prove_adjustment_entries():
	res = {}
	try:
		for label, amount, words in (("too_large", 10**15, "too large"), ("zero", 0, "cannot be zero")):
			res[f"form_refuses_{label}"] = words in _refusal(_adjustment(amount=amount).insert)
			res[f"cockpit_refuses_{label}"] = words in cockpit.create_adjustment(
				"2017-05-15", "Other", "Box 4", amount, TAG)["message"]
		for bad in ("nan", "inf"):
			res[f"cockpit_refuses_{bad}"] = "must be a number" in cockpit.create_adjustment(
				"2017-05-15", "Other", "Box 4", bad, TAG)["message"]
		res["hmrcs_largest_figure_is_accepted"] = cockpit.amount_problem(99999999999.99) is None

		# The form must not answer for the user: with no choice made, the save is refused.
		res["no_box_chosen_for_the_user"] = not frappe.new_doc(cockpit.VAT_ADJUSTMENT).vat_box
		res["missing_box_is_refused"] = bool(_refusal(_adjustment(vat_box=None).insert))
		res["no_treatment_chosen_for_the_user"] = not frappe.new_doc("MTD VAT Treatment").vat_treatment
		res["no_account_type_chosen_for_the_user"] = not frappe.new_doc("MTD VAT Account").vat_type

		sched = frappe.new_doc(cockpit.VAT_ADJUSTMENT_SCHEDULE)
		res["schedule_box_not_chosen"] = not sched.vat_box
		sched.update({"company": frappe.db.get_single_value("Global Defaults", "default_company"),
					  "trigger_date": "2099-01-01", "vat_box": "Box 4", "amount": 10, "reason": TAG})
		sched.insert()
		sched.submit()
		sched.cancel()
		res["cancelled_schedule_says_so"] = (
			frappe.db.get_value(cockpit.VAT_ADJUSTMENT_SCHEDULE, sched.name, "status") == "Cancelled")
	finally:
		frappe.db.rollback()
	return _done("ADJUSTMENT ENTRIES", res)


def prove_bad_debt_relief_repaid_once():
	res, commits = {}, []
	real_commit, real_get_all = frappe.db.commit, frappe.get_all
	schedule = cockpit.VAT_ADJUSTMENT_SCHEDULE
	ledger._cleanup()
	try:
		inv = ledger._mk_invoice(cockpit.SALES_INVOICE, "2017-05-15", 100).name
		sched = frappe.new_doc(schedule)
		sched.update({"company": ledger._company(), "schedule_type": "Bad Debt Relief", "trigger_date": "2017-06-01",
					  "vat_box": "Box 4", "amount": 20, "reason": TAG, "reference_doctype": cockpit.SALES_INVOICE,
					  "reference_name": inv})
		sched.insert()
		sched.submit()

		def adjustments():
			return frappe.db.count(cockpit.VAT_ADJUSTMENT, {"origin_name": inv, "docstatus": 1})

		def status():
			return frappe.db.get_value(schedule, sched.name, "status")

		def stale_get_all(doctype, *args, **kwargs):
			"""What a second, simultaneous run was told before the first one finished."""
			if doctype == schedule and kwargs.get("pluck") == "name":
				return [sched.name]
			return real_get_all(doctype, *args, **kwargs)

		frappe.db.commit = lambda *a, **k: commits.append(1)
		vat_adjustment_schedule.generate_due_adjustments("2017-06-01")
		res["relief_claimed"] = (adjustments(), status()) == (1, "Claimed")
		frappe.get_all = stale_get_all
		vat_adjustment_schedule.generate_due_adjustments("2017-06-01")
		res["second_generation_run_claims_nothing"] = adjustments() == 1
		frappe.get_all = real_get_all

		frappe.db.set_value(cockpit.SALES_INVOICE, inv, "outstanding_amount", 0)
		payment = frappe._dict(doctype="Payment Entry", references=[
			frappe._dict(reference_doctype=cockpit.SALES_INVOICE, reference_name=inv)])
		commits.clear()
		vat_adjustment_schedule.reverse_bad_debt_on_recovery(payment)
		res["relief_repaid"] = (adjustments(), status()) == (2, "Reversed")
		frappe.get_all = stale_get_all
		vat_adjustment_schedule.reverse_bad_debt_on_recovery(payment)
		res["second_payment_repays_nothing"] = adjustments() == 2
		res["payment_submit_is_not_committed_half_way"] = not commits
	finally:
		frappe.db.commit, frappe.get_all = real_commit, real_get_all
		frappe.db.rollback()
	return _done("BAD DEBT RELIEF", res)

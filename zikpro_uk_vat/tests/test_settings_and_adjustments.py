"""Server-side protection of the stored HMRC connection, and of adjustment entries.

* prove_settings_save_keeps_tokens   a save through the API that leaves a password field out (or
                                     blank) must not delete it and disconnect the business.
* prove_adjustment_entries           amounts are refused in words, the form does not choose a box
                                     for the user, and a cancelled schedule says so.
"""

import frappe
from frappe.utils.password import get_decrypted_password

from zikpro_uk_vat import cockpit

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

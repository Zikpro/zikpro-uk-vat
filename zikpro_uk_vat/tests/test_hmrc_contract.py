"""The return we send, checked against HMRC's own published examples and rules.

The reference is tests/hmrc_vat_api_1_0.json, copied from HMRC's VAT API specification. The
expected values are HMRC's, never ours.

* prove_return_body_is_hmrcs   field by field, both ways: nothing missing, nothing extra.
* prove_totals_follow_hmrc     Box 3 and Box 5 agree with the pence sent. HMRC rejects the whole
                               return (VAT_TOTAL_VALUE / VAT_NET_VALUE) when they are 1p out.
* prove_part_payment_return    the same, for real invoices part-paid under Cash Accounting.
"""

import json
import os
import random
from decimal import Decimal

import frappe

from zikpro_uk_vat import cockpit
from zikpro_uk_vat.tests import test_ledger_lifecycle as ledger

SPEC = json.load(open(os.path.join(os.path.dirname(__file__), "hmrc_vat_api_1_0.json"), encoding="utf-8"))


def _done(label, res):
	print(f"{label} {sum(map(bool, res.values()))}/{len(res)}: {res}", flush=True)
	return res


def _breaks_hmrc_rules(b):
	"""HMRC's two arithmetic rules, in exact decimal pence, on the figures as sent."""
	d = {k: Decimal(str(v)) for k, v in b.items()}
	return d["box3"] != d["box1"] + d["box2"] or d["box5"] != abs(d["box3"] - d["box4"])


def _fits_schema(body):
	for name, value in body.items():
		rule = SPEC["fields"][name]
		if rule["type"] == "number":
			v = Decimal(str(value))
			if not Decimal(str(rule["minimum"])) <= v <= Decimal(str(rule["maximum"])):
				return False
			# Boxes 1-5 to the penny; boxes 6-9 whole pounds ("2 zeroed decimal places").
			if v % (Decimal("0.01") if "multipleOf" in rule else 1):
				return False
		elif rule["type"] == "string" and not rule["minLength"] <= len(value) <= rule["maxLength"]:
			return False
	return True


def _ours(example):
	"""The body we would send for the figures in an HMRC example, with Boxes 3 and 5 worked out
	by us rather than copied from the example."""
	b = cockpit._vat_boxes(example["vatDueSales"], example["vatDueAcquisitions"], example["vatReclaimedCurrPeriod"])
	b.update(box6=cockpit._r0(example["totalValueSalesExVAT"]), box7=cockpit._r0(example["totalValuePurchasesExVAT"]),
			 box8=cockpit._r0(example["totalValueGoodsSuppliedExVAT"]), box9=cockpit._r0(example["totalAcquisitionsExVAT"]))
	return cockpit._hmrc_return_payload(example["periodKey"], b)


def prove_return_body_is_hmrcs():
	res = {}
	for name, example in SPEC["submit_examples"].items():
		ours = _ours(example)
		res[f"{name}_identical_to_hmrcs"] = ours == example
		res[f"{name}_within_hmrcs_limits"] = _fits_schema(ours)
	# Nine different figures, so that two swapped boxes cannot hide behind equal values.
	b = {**cockpit._vat_boxes(900.11, 30.22, 400.33), "box6": 6000, "box7": 7000, "box8": 8000, "box9": 9000}
	sent = cockpit._hmrc_return_payload("18A1", b)
	res["no_field_missing"] = not set(SPEC["required"]) - set(sent)
	res["no_field_extra"] = not set(sent) - set(SPEC["fields"])
	res["each_box_under_hmrcs_name"] = [sent[k] for k in (
		"vatDueSales", "vatDueAcquisitions", "totalVatDue", "vatReclaimedCurrPeriod", "netVatDue",
		"totalValueSalesExVAT", "totalValuePurchasesExVAT", "totalValueGoodsSuppliedExVAT",
		"totalAcquisitionsExVAT")] == [900.11, 30.22, 930.33, 400.33, 530.0, 6000, 7000, 8000, 9000]

	# Read back what HMRC holds: the boxes shown must be the boxes sent.
	class _Resp:
		status_code = 200

		def __init__(self, body):
			self.body = body

		def json(self):
			return self.body

	saved = cockpit._connection, cockpit._sandbox_get
	conn = {**cockpit._connection(), "connected": True, "vrn": "567643603"}
	try:
		cockpit._connection = lambda *a, **k: conn
		cockpit._sandbox_get = lambda *a, **k: _Resp({k: v for k, v in sent.items() if k != "finalised"})
		res["read_back_equals_sent"] = cockpit.get_return("18A1")["boxes"] == b
		for name, example in SPEC["view_examples"].items():
			cockpit._sandbox_get = lambda *a, _e=example, **k: _Resp(_e)
			got = cockpit.get_return(example["periodKey"])
			res[f"view_{name}_every_box_read"] = got["filed"] and None not in got["boxes"].values()
	finally:
		cockpit._connection, cockpit._sandbox_get = saved
	return _done("HMRC RETURN BODY", res)


def prove_totals_follow_hmrc():
	res = {}
	rnd = random.Random(1)
	broken = 0
	for _ in range(5000):
		part = rnd.random()  # a part-payment leaves fractions of a penny
		sales, purchases = ([{"net": rnd.uniform(1, 900) * part, "vat": rnd.uniform(0, 200) * part}] for _ in "12")
		b = cockpit.compute_boxes(sales, purchases, eu={"box2": rnd.uniform(0, 50) * part})
		broken += _breaks_hmrc_rules(b)
	res["5000_part_payments_all_accepted"] = broken == 0

	real_all, real_exists = frappe.get_all, frappe.db.exists
	adj = [frappe._dict(name="X", vat_box=box, amount=amount) for box, amount in (("Box 1", 10.005), ("Box 4", 3.0049))]
	try:
		frappe.get_all = lambda dt, *a, **k: adj if dt == cockpit.VAT_ADJUSTMENT else real_all(dt, *a, **k)
		frappe.db.exists = lambda dt, *a, **k: True if dt == "DocType" else real_exists(dt, *a, **k)
		start = cockpit.compute_boxes([{"net": 100, "vat": 20.004}], [{"net": 50, "vat": 10.004}])
		b, _ = cockpit._apply_adjustments(start, "2017-04-01", "2017-06-30")
		res["with_adjustments"] = not _breaks_hmrc_rules(b) and (b["box1"], b["box4"]) == (30.01, 13.0)
	finally:
		frappe.get_all, frappe.db.exists = real_all, real_exists

	saved = cockpit._flat_rate_pct, cockpit._frs_gross_turnover
	try:
		cockpit._flat_rate_pct = lambda *a: 10.0
		cockpit._frs_gross_turnover = lambda *a: -1000.0  # a quarter with only credit notes
		b = cockpit._flat_rate_figures("2001-01-01", "2001-03-31")["boxes"]
		res["flat_rate_refund_has_positive_box5"] = (b["box1"], b["box5"]) == (-100.0, 100.0)
	finally:
		cockpit._flat_rate_pct, cockpit._frs_gross_turnover = saved
	return _done("HMRC TOTALS", res)


def prove_part_payment_return():
	"""Sale of 1,000 + 200 VAT, 100.04 received. Purchase of 500 + 100 VAT, 50.02 paid.
	By hand (one sixth of each payment is VAT): Box 1 = 16.67, Box 4 = 8.34, so Box 5 = 8.33.
	Rounding the unrounded difference instead gives 8.34, which HMRC refuses."""
	from erpnext.accounts.doctype.payment_entry.payment_entry import get_payment_entry

	res, day, period = {}, "2017-11-15", ("2017-11-01", "2017-11-30")
	settings = cockpit._connection()["settings"]
	scheme = frappe.db.get_value(cockpit.VAT_SETTINGS, settings, "vat_accounting_scheme")
	payments = []
	ledger._cleanup()
	try:
		frappe.db.set_value(cockpit.VAT_SETTINGS, settings, "vat_accounting_scheme", cockpit.CASH)
		for dt, net, paid in ((cockpit.SALES_INVOICE, 1000, 100.04), (cockpit.PURCHASE_INVOICE, 500, 50.02)):
			inv = ledger._mk_invoice(dt, day, net)
			pe = get_payment_entry(dt, inv.name)
			pe.posting_date = pe.reference_date = day
			pe.reference_no = ledger.TAG
			cash = frappe.db.get_value("Account", {"company": inv.company, "is_group": 0, "root_type": "Asset",
												   "account_type": ["in", ["Cash", "Bank"]]}, "name")
			pe.set("paid_to" if dt == cockpit.SALES_INVOICE else "paid_from", cash)
			pe.paid_amount = pe.received_amount = pe.references[0].allocated_amount = paid
			pe.insert(ignore_permissions=True)
			pe.submit()
			payments.append(pe.name)
		fig = cockpit.get_return_figures(*period)
		b = fig["boxes"]
		res["cash_accounting_was_used"] = fig.get("basis") == "cash"
		res["hand_worked_boxes"] = (b["box1"], b["box4"], b["box5"]) == (16.67, 8.34, 8.33)
		res["hmrc_would_accept_the_totals"] = not _breaks_hmrc_rules(b)
	finally:
		for name in payments:
			pe = frappe.get_doc("Payment Entry", name)
			pe.cancel()
			frappe.delete_doc("Payment Entry", name, force=True, ignore_permissions=True)
		ledger._cleanup()
		frappe.db.set_value(cockpit.VAT_SETTINGS, settings, "vat_accounting_scheme", scheme)
		frappe.db.commit()
	return _done("PART-PAYMENT RETURN", res)

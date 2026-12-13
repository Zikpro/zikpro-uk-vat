"""Cash accounting counts money on the day it moves, however ERPNext was told about it.

VAT Notice 731, 4.4 and 4.5: output tax is due in the period the customer pays, input tax is reclaimed
in the period the supplier is paid, by cash, card, cheque or transfer. Each case below is worked out by
hand from an invoice of 100 plus 20 VAT; a sale and a purchase of the same size are paid together.
"""

import frappe

from zikpro_uk_vat import cockpit as c
from zikpro_uk_vat import vat_ledger as vl
from zikpro_uk_vat.tests.test_companies import PERIOD, SECOND, TAG, _clean, _second_company

INVOICED, PAID = "2017-10-05", "2017-11-11"
MODE = "VAT test till"
SALE, BILL = c.SALES_INVOICE, c.PURCHASE_INVOICE


def _account(**filters):
	return frappe.db.get_value("Account", {"company": SECOND, "is_group": 0, **filters}, "name")


def _invoice(doctype, day=INVOICED, returns=None, paid=None):
	"""100 plus 20 VAT. `returns` makes it the credit note of that invoice; `paid` pays it on the invoice."""
	sale = doctype == SALE
	centre = frappe.db.get_value("Cost Center", {"company": SECOND, "is_group": 0}, "name")
	with c.working_on(SECOND):
		vat_account = c.vat_accounts(c.OUTPUT_VAT if sale else c.INPUT_VAT)[0]
	party = "Customer" if sale else "Supplier"
	doc = frappe.get_doc({
		"doctype": doctype, "company": SECOND, "set_posting_time": 1, "posting_date": day, "due_date": day,
		party.lower(): frappe.db.get_value(party, {"disabled": 0}, "name"), "remarks": TAG,
		"currency": "GBP", "conversion_rate": 1, "bill_no": frappe.generate_hash(length=8),
		"debit_to" if sale else "credit_to": _account(account_type="Receivable" if sale else "Payable"),
		"is_return": 1 if returns else 0, "return_against": returns,
		"items": [{"item_name": TAG, "description": TAG, "qty": -1 if returns else 1, "rate": 100, "uom": "Nos",
				   "cost_center": centre, "income_account" if sale else "expense_account":
				   _account(root_type="Income" if sale else "Expense")}],
		"taxes": [{"charge_type": "On Net Total", "rate": 20, "account_head": vat_account,
				   "description": "VAT 20%", "cost_center": centre}],
	})
	doc.set_missing_values()
	if paid and sale:
		doc.is_pos = 1
		doc.payments = []
		doc.append("payments", {"mode_of_payment": MODE, "amount": paid, "account": _account(account_type="Cash")})
		doc.account_for_change_amount = _account(account_type="Cash")
		doc.write_off_account = _account(root_type="Expense")
		doc.write_off_cost_center = centre
	elif paid:
		doc.update({"is_paid": 1, "mode_of_payment": MODE, "cash_bank_account": _account(account_type="Cash"),
					"paid_amount": paid, "base_paid_amount": paid})
	doc.insert(ignore_permissions=True)
	doc.submit()
	return doc


def _pay(invoice, share=1.0, day=PAID):
	from erpnext.accounts.doctype.payment_entry.payment_entry import get_payment_entry

	pe = get_payment_entry(invoice.doctype, invoice.name, bank_account=_account(account_type="Cash"))
	pe.posting_date = pe.reference_date = day
	pe.reference_no = TAG
	if share != 1.0:
		pe.paid_amount = pe.received_amount = abs(invoice.grand_total) * share
		pe.references[0].allocated_amount = invoice.grand_total * share
	pe.insert(ignore_permissions=True)
	pe.submit()
	return pe


def _journal(invoice, other_account, amount=120, voucher_type="Journal Entry", back=False):
	"""`other_account` pays or is paid `amount` for the invoice; `back` takes it back (a returned cheque)."""
	sale = invoice.doctype == SALE
	settle, against = ("credit", "debit") if sale != back else ("debit", "credit")
	centre = frappe.db.get_value("Cost Center", {"company": SECOND, "is_group": 0}, "name")
	doc = frappe.get_doc({
		"doctype": "Journal Entry", "company": SECOND, "posting_date": PAID, "voucher_type": voucher_type,
		"user_remark": TAG, "cheque_no": TAG, "cheque_date": PAID,
		"accounts": [
			{"account": invoice.debit_to if sale else invoice.credit_to, "cost_center": centre,
			 "party_type": "Customer" if sale else "Supplier", "party": invoice.customer if sale else invoice.supplier,
			 "reference_type": invoice.doctype, "reference_name": invoice.name,
			 f"{settle}_in_account_currency": amount},
			{"account": other_account, "cost_center": centre, f"{against}_in_account_currency": amount},
		],
	})
	doc.insert(ignore_permissions=True)
	doc.submit()
	return doc


def _sweep():
	frappe.set_user("Administrator")
	for dt, field in (("Payment Entry", "reference_no"), ("Journal Entry", "user_remark")):
		for name in frappe.get_all(dt, filters={field: TAG}, pluck="name"):
			doc = frappe.get_doc(dt, name)
			if doc.docstatus == 1:
				doc.cancel()
			frappe.delete_doc(dt, name, force=True, ignore_permissions=True)
	for dt in (SALE, BILL):
		# credit notes first: an invoice with one cannot be cancelled
		for name in frappe.get_all(dt, filters={"remarks": TAG}, order_by="is_return desc", pluck="name"):
			doc = frappe.get_doc(dt, name)
			if doc.docstatus == 1:
				doc.cancel()
			frappe.delete_doc(dt, name, force=True, ignore_permissions=True)
	_clean()
	if frappe.db.exists("Mode of Payment", MODE):
		frappe.delete_doc("Mode of Payment", MODE, force=True, ignore_permissions=True)
	frappe.db.commit()


def prove_cash_counts_every_way_of_paying():
	_sweep()
	_second_company()
	res = {}
	frappe.get_doc({
		"doctype": "Mode of Payment", "mode_of_payment": MODE, "type": "Cash",
		"accounts": [{"company": SECOND, "default_account": _account(account_type="Cash")}],
	}).insert(ignore_permissions=True)
	frappe.db.set_value(c.VAT_SETTINGS, {"company": SECOND}, "vat_accounting_scheme", c.CASH)
	frappe.clear_cache()

	def figures(period=PERIOD):
		return c.get_return_figures(*period, company=SECOND)

	def boxes(period=PERIOD):
		b = figures(period)["boxes"]
		return [b["box1"], b["box4"], b["box6"], b["box7"]]

	def moved(before):
		return [round(a - b, 2) for a, b in zip(boxes(), before, strict=True)]

	def realised(doc):
		rows = frappe.get_all(vl.LEDGER, filters={"source_name": doc.name, "event_type": "Realised"}, pluck="vat_amount")
		return round(sum(rows), 2)

	try:
		start = boxes()
		pair = [_invoice(SALE), _invoice(BILL)]
		res["unpaid counts nothing"] = moved(start) == [0, 0, 0, 0]
		for doc in pair:
			_pay(doc, 0.25)
		res["a quarter paid by payment entry"] = moved(start) == [5, 5, 25, 25]

		start = boxes()
		till = [_invoice(SALE, PAID, paid=120), _invoice(BILL, PAID, paid=120)]
		res["paid on the invoice itself"] = moved(start) == [20, 20, 100, 100]
		res["paid on the invoice: ledger agrees"] = [realised(d) for d in till] == [20, 20]
		res["paid on the invoice: status"] = {
			frappe.db.get_value(d.doctype, d.name, "vat_status") for d in till} == {"Claimed"}
		start = boxes()
		change = _invoice(SALE, PAID, paid=150)
		res["change given at the till is not a payment"] = moved(start) == [20, 0, 100, 0] and realised(change) == 20

		start = boxes()
		pair = [_invoice(SALE), _invoice(BILL)]
		journals = [_journal(d, _account(account_type="Cash"), 60) for d in pair]
		res["half paid by journal"] = moved(start) == [10, 10, 50, 50]
		res["half paid by journal: ledger agrees"] = [realised(d) for d in pair] == [10, 10]
		journals[0].reload()
		journals[0].cancel()
		res["a cancelled journal counts nothing"] = moved(start) == [0, 10, 0, 50] and realised(pair[0]) == 0

		start = boxes()
		bounced = _invoice(SALE)
		_journal(bounced, _account(account_type="Cash"))
		_journal(bounced, _account(account_type="Cash"), back=True)
		res["a returned cheque takes the VAT back"] = moved(start) == [0, 0, 0, 0]

		start = boxes()
		for doctype in (SALE, BILL):
			paid = _invoice(doctype)
			_pay(paid)
			_pay(_invoice(doctype, returns=paid.name))
		res["a refund is taken off"] = moved(start) == [0, 0, 0, 0]

		start = boxes()
		bad = _journal(_invoice(SALE), _account(root_type="Expense"))
		written = _journal(_invoice(SALE), _account(root_type="Expense"), voucher_type="Write Off Entry")
		said = " ".join(figures()["warnings"])
		res["no money moved: not counted"] = moved(start) == [0, 0, 0, 0]
		res["no money moved: the preparer is told"] = bad.name in said and "5.9" in said
		res["a write-off is not queried"] = written.name not in said

		loose = _pay(_invoice(SALE))
		res["a matched payment is not queried"] = loose.name not in " ".join(figures()["warnings"])
		frappe.db.set_value("Payment Entry", loose.name, "unallocated_amount", 10)
		res["money with no invoice: the preparer is told"] = loose.name in " ".join(figures()["warnings"])
		frappe.db.set_value("Payment Entry", loose.name, "unallocated_amount", 0)

		start = boxes()
		for doctype in (SALE, BILL):
			flagged = _invoice(doctype, PAID, paid=120)
			frappe.db.set_value(doctype, flagged.name, "vat_cash_excluded", 1)
		res["an excluded supply paid at once counts once"] = moved(start) == [20, 20, 100, 100]
		taken, kept = c._reverse_charge_invoice_names, _invoice(BILL)
		_pay(kept)
		c._reverse_charge_invoice_names = lambda dt, *a: {kept.name} if dt == BILL else set()
		start = boxes()
		kept_once = [r["net"] for r in figures()["purchases"] if r["name"] == kept.name]
		c._reverse_charge_invoice_names = taken
		res["a paid reverse charge bill counts once"] = kept_once == [100]

		# what is written as filed is what the boxes hold, not every invoice dated in the period
		rows = {(dt, name): vat for dt, name, vat, _, _ in vl._cash_rows(SECOND, *PERIOD)}
		res["filed rows add up to the boxes"] = [
			round(sum(v for (dt, _), v in rows.items() if dt == side), 2) for side in (SALE, BILL)] == boxes()[:2]
		unpaid = _invoice(SALE)
		res["an unpaid invoice is not marked as filed"] = (SALE, unpaid.name) not in {
			(dt, name) for dt, name, *_ in vl._cash_rows(SECOND, *PERIOD)}
	finally:
		frappe.db.rollback()
		_sweep()
	failed = [k for k, v in res.items() if not v]
	print(f"CASH PAYMENTS PROOF {len(res) - len(failed)}/{len(res)}: {failed}", flush=True)
	return res

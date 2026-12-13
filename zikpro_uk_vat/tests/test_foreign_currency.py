"""Cash accounting when the customer's or supplier's account is in a foreign currency.

VAT Notice 731, 5.10 and 5.11: declare the sterling VAT shown on the invoice; on a part payment, the
proportion of the foreign currency total that was paid, applied to that sterling VAT. ERPNext keeps
what is paid and what is owed in the currency of the party's account, so the total it is compared
with has to be in that currency too.
"""

import frappe

from zikpro_uk_vat import cockpit as c
from zikpro_uk_vat import vat_ledger as vl

MIXED = "allow_multi_currency_invoices_against_single_party_account"  # a USD invoice on a sterling account
TAG = "LEDGERTEST FX"  # run_proofs clears anything left behind under LEDGERTEST
PERIOD = ("2017-10-01", "2017-12-31")
RATE = 0.8  # 1 USD = 80p


def _company():
	return frappe.db.get_single_value("Global Defaults", "default_company")


def _account(kind, currency):
	"""A Receivable / Payable account in this currency."""
	company = _company()
	found = frappe.db.get_value(
		"Account", {"company": company, "is_group": 0, "account_type": kind, "account_currency": currency}, "name")
	if found:
		return found
	sterling = frappe.db.get_value(
		"Account", {"company": company, "is_group": 0, "account_type": kind}, "parent_account")
	return frappe.get_doc({
		"doctype": "Account", "account_name": f"VAT test {kind} {currency}", "company": company,
		"parent_account": sterling, "account_type": kind, "account_currency": currency,
	}).insert(ignore_permissions=True).name


def _party(doctype, currency):
	name = f"VAT FX test {doctype} {currency}"
	if not frappe.db.exists(doctype, name):
		doc = frappe.get_doc({"doctype": doctype, f"{doctype.lower()}_name": name, "default_currency": "USD"})
		for link, dt in (("customer_group", "Customer Group"), ("supplier_group", "Supplier Group"), ("territory", "Territory")):
			if doc.meta.has_field(link):
				doc.set(link, frappe.db.get_value(dt, {"is_group": 0}, "name"))
		doc.insert(ignore_permissions=True)
	return name


def _invoice(doctype, account_currency, day):
	"""$1,000 plus $200 VAT at 0.8: £800 and £160."""
	company, sale = _company(), doctype == c.SALES_INVOICE
	party = "Customer" if sale else "Supplier"
	centre = frappe.db.get_value("Cost Center", {"company": company, "is_group": 0}, "name")
	root, side = ("Income", "income_account") if sale else ("Expense", "expense_account")
	doc = frappe.get_doc({
		"doctype": doctype, "company": company, "set_posting_time": 1, "posting_date": day, "due_date": day,
		party.lower(): _party(party, account_currency), "currency": "USD", "conversion_rate": RATE,
		"ignore_pricing_rule": 1, "remarks": TAG,
		"debit_to" if sale else "credit_to": _account("Receivable" if sale else "Payable", account_currency),
		"items": [{"item_name": TAG, "description": TAG, "qty": 1, "rate": 1000, "uom": "Nos", "cost_center": centre,
				   side: frappe.db.get_value("Account", {"company": company, "is_group": 0, "root_type": root}, "name")}],
		"taxes": [{"charge_type": "On Net Total", "rate": 20, "description": "VAT 20%", "cost_center": centre,
				   "account_head": c.vat_accounts(c.OUTPUT_VAT if sale else c.INPUT_VAT)[0]}],
	})
	if not sale:
		doc.bill_no = frappe.generate_hash(length=8)
	doc.set_missing_values()
	doc.conversion_rate = RATE
	doc.insert(ignore_permissions=True)
	doc.submit()
	assert (doc.base_net_total, doc.base_grand_total, doc.grand_total) == (800, 960, 1200), "not the invoice this proof needs"
	assert doc.party_account_currency == account_currency
	return doc


def _pay(invoice, allocated, day):
	"""Pay `allocated`, in the currency of the party's account, from a sterling bank account. The rate
	has moved since the invoice, which must make no difference."""
	from erpnext.accounts.doctype.payment_entry.payment_entry import get_payment_entry

	bank = frappe.db.get_value("Account", {"company": invoice.company, "is_group": 0, "account_type": ["in", ["Bank", "Cash"]],
										   "account_currency": "GBP"}, "name")
	pe = get_payment_entry(invoice.doctype, invoice.name, bank_account=bank)
	rate = 0.75 if invoice.party_account_currency == "USD" else 1
	pe.posting_date = pe.reference_date = day
	pe.reference_no = TAG
	receive = pe.payment_type == "Receive"
	party_side, bank_side = ("source", "target") if receive else ("target", "source")
	pe.set(f"{party_side}_exchange_rate", rate)
	pe.set(f"{bank_side}_exchange_rate", 1)
	pe.set("paid_amount" if receive else "received_amount", allocated)
	pe.set("received_amount" if receive else "paid_amount", allocated * rate)
	pe.references[0].allocated_amount = allocated
	pe.set("deductions", [])
	pe.setup_party_account_field()
	pe.set_amounts()
	if pe.difference_amount:
		pe.append("deductions", {
			"account": frappe.db.get_value("Company", invoice.company, "exchange_gain_loss_account")
			or frappe.db.get_value("Account", {"company": invoice.company, "is_group": 0, "root_type": "Expense"}, "name"),
			"cost_center": frappe.db.get_value("Cost Center", {"company": invoice.company, "is_group": 0}, "name"),
			"amount": pe.difference_amount})
	pe.insert(ignore_permissions=True)
	pe.submit()
	assert pe.references[0].allocated_amount == allocated, "ERPNext changed the allocation"


def _clean():
	frappe.set_user("Administrator")
	for name in frappe.get_all("Payment Entry", filters={"reference_no": TAG}, pluck="name"):
		doc = frappe.get_doc("Payment Entry", name)
		if doc.docstatus == 1:
			doc.cancel()
		frappe.delete_doc("Payment Entry", name, force=True, ignore_permissions=True)
	for dt in (c.SALES_INVOICE, c.PURCHASE_INVOICE):
		for name in frappe.get_all(dt, filters={"remarks": TAG}, pluck="name"):
			doc = frappe.get_doc(dt, name)
			if doc.docstatus == 1:
				doc.cancel()
			frappe.delete_doc(dt, name, force=True, ignore_permissions=True)
	# Other proofs take the first customer or debtors account they find, so none of these may stay.
	for party in ("Customer", "Supplier"):
		for name in frappe.get_all(party, filters={"name": ["like", "VAT FX test %"]}, pluck="name"):
			frappe.delete_doc(party, name, force=True, ignore_permissions=True)
	for account in frappe.get_all("Account", filters={"account_name": ["like", "VAT test %"]}, pluck="name"):
		for entries in ("GL Entry", "Payment Ledger Entry"):
			frappe.db.delete(entries, {"account": account})
		frappe.delete_doc("Account", account, force=True, ignore_permissions=True)
	frappe.db.commit()


def _left_behind():
	return [n for dt, field, like in (("Customer", "name", "VAT FX test %"), ("Supplier", "name", "VAT FX test %"),
									  ("Account", "account_name", "VAT test %"))
			for n in frappe.get_all(dt, filters={field: ["like", like]}, pluck="name")]


def prove_cash_figures_in_foreign_currency():
	if not (c.vat_accounts(c.OUTPUT_VAT) and c.vat_accounts(c.INPUT_VAT)):
		c.setup_default_vat_accounts()
	_clean()
	res, settings = {}, c._connection()["settings"]
	scheme = frappe.db.get_value(c.VAT_SETTINGS, settings, "vat_accounting_scheme")
	mixed = frappe.db.get_single_value("Accounts Settings", MIXED)
	boxes = ("box1", "box4", "box6", "box7")

	def figures():
		got = c.get_return_figures(*PERIOD)["boxes"]
		return [round(float(got[b]), 2) for b in boxes]

	def moved(before):
		return [round(a - b, 2) for a, b in zip(figures(), before, strict=True)]

	try:
		frappe.db.set_value(c.VAT_SETTINGS, settings, "vat_accounting_scheme", c.CASH)
		frappe.db.set_single_value("Accounts Settings", MIXED, 1)
		frappe.clear_cache()
		for currency, full in (("USD", 1200), ("GBP", 960)):  # what ERPNext says is owed on the invoice
			start = figures()
			sale = _invoice(c.SALES_INVOICE, currency, "2017-10-05")
			buy = _invoice(c.PURCHASE_INVOICE, currency, "2017-10-06")
			owed = [c._outstanding_vat_net(dt, "2017-12-01", sale.company) for dt in (c.SALES_INVOICE, c.PURCHASE_INVOICE)]
			res[f"{currency}: unpaid counts nothing"] = moved(start) == [0, 0, 0, 0]
			_pay(sale, full / 4, "2017-11-01")
			_pay(buy, full / 4, "2017-11-01")
			res[f"{currency}: a quarter paid is a quarter of the sterling figures"] = moved(start) == [40, 40, 200, 200]
			left = [c._outstanding_vat_net(dt, "2017-12-01", sale.company) for dt in (c.SALES_INVOICE, c.PURCHASE_INVOICE)]
			res[f"{currency}: a scheme change moves the unpaid part"] = [
				(round(a[0] - b[0], 2), round(a[1] - b[1], 2)) for a, b in zip(owed, left, strict=True)
			] == [(40, 200), (40, 200)]
			_pay(frappe.get_doc(sale.doctype, sale.name), full * 3 / 4, "2017-12-01")
			_pay(frappe.get_doc(buy.doctype, buy.name), full * 3 / 4, "2017-12-01")
			res[f"{currency}: paid in full is the sterling VAT on the invoice"] = moved(start) == [160, 160, 800, 800]
			for doc in (sale, buy):
				realised = frappe.get_all(vl.LEDGER, filters={"source_name": doc.name, "event_type": "Realised"},
										  fields=["vat_amount", "net_amount"])
				res[f"{currency}: {doc.doctype} ledger agrees"] = (
					len(realised), round(sum(r.vat_amount for r in realised), 2), round(sum(r.net_amount for r in realised), 2)
				) == (2, 160, 800)
	finally:
		_clean()
		frappe.db.set_value(c.VAT_SETTINGS, settings, "vat_accounting_scheme", scheme)
		frappe.db.set_single_value("Accounts Settings", MIXED, mixed or 0)
		frappe.clear_cache()
		frappe.db.commit()
	res["leaves nothing behind"] = not _left_behind()
	print(f"FOREIGN CURRENCY {sum(map(bool, res.values()))}/{len(res)}: {[k for k, v in res.items() if not v]}", flush=True)
	return res

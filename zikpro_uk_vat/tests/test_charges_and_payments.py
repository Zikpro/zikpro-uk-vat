"""What HMRC says is owed and paid is shown as HMRC says it.

The answers below are HMRC's own sandbox answers (VAT API 1.0, liabilities and payments), read on
13 December 2026 with Gov-Test-Scenario MULTIPLE_LIABILITIES_2018_19, MULTIPLE_PAYMENTS_2018_19 and
INSOLVENT_TRADER.

* prove_every_charge_for_a_period_counts   two charges for one period are both owed; the last one used to win
* prove_a_missing_amount_is_not_paid       HMRC may leave outstandingAmount out; that was shown as paid
* prove_money_hmrc_owes_is_not_unpaid      a credit was shown as unpaid and overdue
* prove_hmrc_answers_reach_the_screen      the lists arrive complete, with no data and with a refusal
"""

import re
from pathlib import Path

from zikpro_uk_vat import cockpit
from zikpro_uk_vat.tests.test_sign_in_again import _done, _hmrc, _Response

PERIOD = {"from": "2018-01-01", "to": "2018-03-31"}
OBLIGATION = {"start": "2018-01-01", "end": "2018-03-31", "due": "2018-05-07", "status": "F", "periodKey": "18A1"}
LIABILITIES = [
	{"taxPeriod": {"from": "2018-01-01", "to": "2018-04-30"}, "type": "VAT Return Debit Charge",
	 "originalAmount": 463872, "outstandingAmount": 463872, "due": "2018-06-07"},
	{"taxPeriod": {"from": "2018-04-01", "to": "2018-04-30"}, "type": "VAT Return Debit Charge",
	 "originalAmount": 15, "outstandingAmount": 0, "due": "2018-06-07"},
	{"taxPeriod": {"from": "2018-08-01", "to": "2018-08-31"}, "type": "VAT CA Charge",
	 "originalAmount": 8493.38, "outstandingAmount": 7493.38, "due": "2018-10-07"},
	{"taxPeriod": {"from": "2018-10-01", "to": "2018-10-31"}, "type": "VAT OA Debit Charge",
	 "originalAmount": 3000, "outstandingAmount": 2845, "due": "2018-12-07"},
]
PAYMENTS = [
	{"amount": 5, "received": "2018-02-11"}, {"amount": 50, "received": "2018-03-11"},
	{"amount": 1000, "received": "2018-03-12"}, {"amount": 321, "received": "2018-08-05"},
	{"amount": 91}, {"amount": 5, "received": "2018-09-12"},
]


def _period(*charges):
	"""The Dashboard's row for one filed period with these (charged, outstanding) pairs."""
	answers = {
		"get_obligations": {"ok": True, "obligations": [OBLIGATION]},
		"get_payments": {"ok": True, "items": []},
		"get_liabilities": {"ok": True, "items": [
			{"taxPeriod": PERIOD, "type": "VAT", "originalAmount": charged,
			 **({} if owed is None else {"outstandingAmount": owed})}
			for charged, owed in charges
		]},
	}
	saved = {name: getattr(cockpit, name) for name in answers}
	try:
		for name, answer in answers.items():
			setattr(cockpit, name, lambda a=answer: a)
		return cockpit.get_period_status()["periods"][0]
	finally:
		for name, fn in saved.items():
			setattr(cockpit, name, fn)


def _is(row, **expected):
	return all(row[k] == v for k, v in expected.items())


def prove_every_charge_for_a_period_counts():
	return _done("CHARGES PROOF", {
		"both_owed": _is(_period((100.10, 100.10), (15.20, 15.20)), amount_due=115.30, outstanding=115.30, paid=False),
		"first_owed_last_settled": _is(
			_period((100, 40), (15, 0)), amount_due=115.0, outstanding=40.0, paid=False, payment_overdue=True),
		"both_settled": _is(_period((100, 0), (15, 0)), outstanding=0.0, paid=True, payment_overdue=False),
		"nothing_charged": _is(_period(), amount_due=None, outstanding=None, paid=None, payment_overdue=False),
	})


def prove_a_missing_amount_is_not_paid():
	return _done("MISSING AMOUNT PROOF", {
		"not_called_paid": _is(_period((100, None)), amount_due=100.0, outstanding=None, paid=None, payment_overdue=False),
		"another_charge_is_owed": _is(_period((100, None), (15, 15)), outstanding=None, paid=False, payment_overdue=True),
	})


def prove_money_hmrc_owes_is_not_unpaid():
	return _done("CREDIT PROOF", {
		"credit": _is(_period((-250, -250)), outstanding=-250.0, paid=True, payment_overdue=False),
		"a_credit_does_not_hide_a_debt": _is(_period((-250, -250), (100, 100)), outstanding=-150.0, paid=False),
	})


def prove_hmrc_answers_reach_the_screen():
	res = {}
	for label, fn, key, items in (
		("charges", cockpit.get_liabilities, "liabilities", LIABILITIES),
		("payments", cockpit.get_payments, "payments", PAYMENTS),
	):
		with _hmrc(_Response(200, {key: items}), True):
			res[f"{label}_complete"] = fn() == {"ok": True, "vrn": "999999999", "items": items}
		with _hmrc(_Response(404, {"code": "NOT_FOUND", "message": "no data"}), True):
			res[f"{label}_none"] = fn() == {"ok": True, "vrn": "999999999", "items": []}
		with _hmrc(_Response(403, {"code": "RULE_INSOLVENT_TRADER", "message": "Trader is insolvent"}), True):
			out = fn()
			res[f"{label}_insolvent"] = out["ok"] is False and "insolvent" in out["message"] and "contact HMRC" in out["message"]
	source = (Path(cockpit.__file__).parent / "public/js/vat_cockpit.bundle.js").read_text()
	res["charged_is_never_shown_as_owed"] = "l.outstandingAmount : l.originalAmount" not in source
	res["missing_amount_is_said"] = "Not given by HMRC" in source
	return _done("HMRC ANSWERS PROOF", res)


def prove_the_page_works_without_a_mouse_or_a_screen():
	"""Every field has a name and every press is on a real control (smoke/walk_a11y.py is the full walk)."""
	source = (Path(cockpit.__file__).parent / "public/js/vat_cockpit.bundle.js").read_text()
	page = source[source.index("template: `"):]
	tied = set(re.findall(r'<label for="([^"]+)"', page))
	unnamed, fields = [], 0
	for m in re.finditer(r"<(?:input|select|textarea)\b[^>]*>", page):
		fields += 1
		before, own_id = page[:m.start()], re.search(r'\bid="([^"]+)"', m[0])
		wrapped = before.rfind("<label") > before.rfind("</label>")
		if not (wrapped or "aria-label" in m[0] or (own_id and own_id[1] in tied)):
			unnamed.append(" ".join(m[0].split())[:80])
	pressed = re.findall(r"<(\w+)(?:\s[^>]*)?\s@click(?:\.\w+)*=", page)
	mouse_only = [tag for tag in pressed if tag not in ("button", "a", "tr")]
	rows = re.findall(r'<tr[^>]*@click="(\w+)\(', page)
	return _done("PAGE ACCESS PROOF", {
		"fields_found": fields > 30,
		f"every_field_has_a_name {unnamed}": not unnamed,
		f"no_mouse_only_control {mouse_only}": len(pressed) > 25 and not mouse_only,
		"a_row_that_opens_has_a_button": rows == ["toggleDrill"] and page.count('@click.stop="toggleDrill(d)"') == 1,
	})
